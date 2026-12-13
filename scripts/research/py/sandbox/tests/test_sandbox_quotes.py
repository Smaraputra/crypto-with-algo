"""Tests for sandbox.quotes: the sample pull folder, the file gates and the quote readers. SANDBOX, no claim."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END, HISTORY_END_MS, bars, quotes
from sandbox.quotes import (
    FUTURES_TRADES,
    LAYOUTS,
    QUOTES,
    SECONDS,
    SPOT_TRADES,
    SampleError,
    SampleFile,
    SealedRowsError,
    data_start,
    gate_file,
    open_member,
    open_sample_pull,
    quote_state,
    read_quote_day,
    sample_days,
    second_times,
)

DAY = "2023-06-15"
# 2023-06-15 is day 19,523 since 1970-01-01, and 19,523 x 86,400,000 ms = 1,686,787,200,000 ms
# (19,523 x 864 = 16,867,872, times 100,000).
DAY_START = 1_686_787_200_000
_MISSING = object()
QUOTE_HEADER = LAYOUTS[QUOTES].header
SYMBOL = "BTCUSDT"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _row_times(text: str) -> list[int]:
    """The transaction time of every line of a CSV that can be read as a data row, in the file's order."""
    times: list[int] = []
    for line in text.splitlines():
        fields = line.split(",")
        if len(fields) > 5 and fields[0].strip().isdigit():
            try:
                times.append(int(fields[5]))
            except ValueError:
                continue
    return times


def _write_pull(
    root: Path,
    dataset: str,
    entries: list[dict[str, Any]],
    *,
    dropped: int = 0,
    plan: dict[str, Any] | None = None,
    extra_zip: str | None = None,
) -> Path:
    """A pull folder: plan.json, zips and manifest.jsonl. An entry may override its key, its line and its bytes."""
    layout = LAYOUTS[dataset]
    root.mkdir(parents=True)
    plan_doc: dict[str, Any] = {
        "dataset": dataset,
        "historyEnd": HISTORY_END,
        "dayList": list(sample_days(dropped)),
        "droppedStressed": dropped,
    }
    for name, value in (plan or {}).items():
        if value is _MISSING:
            del plan_doc[name]
        else:
            plan_doc[name] = value
    (root / "plan.json").write_text(json.dumps(plan_doc), encoding="utf-8")
    lines: list[str] = []
    for entry in entries:
        symbol = entry.get("symbol", SYMBOL)
        period = entry.get("period", DAY)
        key = entry.get("key", f"{layout.prefix}{symbol}/{symbol}-{layout.word}-{period}.zip")
        text = entry.get("csv", "")
        if "data" in entry:
            data = entry["data"]
        elif "members" in entry:
            data = _zip_bytes(entry["members"])
        else:
            data = _zip_bytes({"member.csv": text.encode("utf-8")})
        if entry.get("write", True):
            path = root.joinpath("zips", *key.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        times = _row_times(text)
        line: dict[str, Any] = {
            "key": key,
            "symbol": symbol,
            "period": period,
            "bytes": len(data),
            "sha256": _sha(data),
            "rows": len(times),
            "badRows": 0,
            "firstTime": min(times) if times else None,
            "lastTime": max(times) if times else None,
            "rowsAfterEnd": 0,
            "rowsOutsideDay": 0,
        }
        for name, value in entry.get("line", {}).items():
            if value is _MISSING:
                del line[name]
            else:
                line[name] = value
        lines.append(json.dumps(line))
    (root / "manifest.jsonl").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    if extra_zip is not None:
        path = root.joinpath("zips", *extra_zip.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_zip_bytes({"member.csv": b""}))
    return root


def _one_file(
    tmp_path: Path,
    dataset: str,
    text: str = "",
    *,
    name: str = "pull",
    line: dict[str, Any] | None = None,
    data: bytes | None = None,
    members: dict[str, bytes] | None = None,
) -> SampleFile:
    entry: dict[str, Any] = {"csv": text}
    if line is not None:
        entry["line"] = line
    if data is not None:
        entry["data"] = data
    if members is not None:
        entry["members"] = members
    root = _write_pull(tmp_path / name, dataset, [entry])
    return open_sample_pull(root, dataset).files[SYMBOL][0]


def _qline(uid: int, bid: Any, bid_qty: Any, ask: Any, ask_qty: Any, offset: int) -> str:
    stamp = DAY_START + offset
    return f"{uid},{bid},{bid_qty},{ask},{ask_qty},{stamp},{stamp}"


def _quote_csv(rows: list[tuple[Any, ...]], *, header: bool = True) -> str:
    lines = [_qline(*row) for row in rows]
    if header:
        lines.insert(0, QUOTE_HEADER)
    return "\n".join(lines) + "\n"


def _quote_file(tmp_path: Path, rows: list[tuple[Any, ...]], *, name: str = "pull", **kwargs: Any) -> SampleFile:
    return _one_file(tmp_path, QUOTES, _quote_csv(rows), name=name, **kwargs)


ROWS_7: list[tuple[Any, ...]] = [
    (1, 100, 2, 101, 3, 0),
    (2, 100.5, 1, 101, 3, 1),
    (3, 100.5, 1, 101.5, 4, 1000),
    (4, 99, 5, 100, 6, 1001),
    (5, 98, 1, 99, 1, 5000),
]
# Three rows at one instant, update ids 7, 9, 9 with bids 1, 2, 3. The file order is set by each test.
TIE_ID9_BID2 = (9, 2, 1, 6, 1, 500)
TIE_ID7_BID1 = (7, 1, 1, 5, 1, 500)
TIE_ID9_BID3 = (9, 3, 1, 7, 1, 500)


def test_01_sample_days() -> None:
    days = sample_days(0)
    assert len(days) == 15
    assert list(days) == sorted(days)
    assert days[0] == "2023-06-15"
    assert days[-1] == "2024-03-15"
    assert "2023-10-16" in days
    assert "2023-10-23" in days
    three = sample_days(3)
    assert len(three) == 12
    assert "2023-10-23" in three
    assert "2024-03-05" in three
    for gone in ("2023-08-17", "2023-10-16", "2024-02-28"):
        assert gone not in three
    for bad in (4, -1, True):
        with pytest.raises(ValueError):
            sample_days(bad)


@pytest.mark.parametrize("dataset", [QUOTES, FUTURES_TRADES, SPOT_TRADES])
def test_02_good_pull_opens(tmp_path: Path, dataset: str) -> None:
    entries = [
        {"symbol": "ETHUSDT", "period": "2023-07-15"},
        {"symbol": SYMBOL, "period": "2023-07-15"},
        {"symbol": SYMBOL, "period": "2023-06-15"},
    ]
    root = _write_pull(tmp_path / "pull", dataset, entries)
    pull = open_sample_pull(root, dataset)
    assert pull.dataset == dataset
    assert pull.directory == root
    assert pull.days == sample_days(0)
    assert sorted(pull.files) == ["BTCUSDT", "ETHUSDT"]
    assert [file.day for file in pull.files[SYMBOL]] == ["2023-06-15", "2023-07-15"]
    first = pull.files[SYMBOL][0]
    layout = LAYOUTS[dataset]
    assert first.key == f"{layout.prefix}{SYMBOL}/{SYMBOL}-{layout.word}-2023-06-15.zip"
    assert first.path == root.joinpath("zips", *first.key.split("/"))
    assert first.dataset == dataset
    assert first.symbol == SYMBOL
    assert first.rows == 0
    assert first.first_time is None
    assert first.last_time is None
    assert len(first.sha256) == 64


_OTHER_MARKET_KEY = f"data/spot/daily/bookTicker/{SYMBOL}/{SYMBOL}-bookTicker-{DAY}.zip"
_BOOK_DEPTH_KEY = f"data/futures/um/daily/bookDepth/{SYMBOL}/{SYMBOL}-bookDepth-{DAY}.zip"
_GOOD_KEY = f"data/futures/um/daily/bookTicker/{SYMBOL}/{SYMBOL}-bookTicker-{DAY}.zip"
_REFUSALS: list[tuple[str, dict[str, Any], str]] = [
    ("plan_dataset", {"plan": {"dataset": FUTURES_TRADES}}, "plan.json dataset"),
    ("history_end", {"plan": {"historyEnd": "2026-12-01T00:00:00Z"}}, "historyEnd"),
    ("dropped_missing", {"plan": {"droppedStressed": _MISSING}}, "droppedStressed"),
    ("dropped_four", {"plan": {"droppedStressed": 4}}, "droppedStressed"),
    ("dropped_true", {"dropped": 1, "plan": {"droppedStressed": True}}, "droppedStressed"),
    (
        "day_list_one_more",
        {"plan": {"dayList": sorted([*sample_days(0), "2023-06-16"])}},
        "dayList",
    ),
    ("day_list_reordered", {"plan": {"dayList": list(reversed(sample_days(0)))}}, "dayList"),
    ("day_list_keeps_dropped_day", {"dropped": 1, "plan": {"dayList": list(sample_days(0))}}, "dayList"),
    ("period_not_a_sample_day", {"entries": [{"period": "2023-06-16"}]}, "sample day"),
    ("other_market_folder", {"entries": [{"key": _OTHER_MARKET_KEY}]}, "is not"),
    ("book_depth_word", {"entries": [{"key": _BOOK_DEPTH_KEY}]}, "is not"),
    ("symbol_differs", {"entries": [{"symbol": "ETHUSDT", "key": _GOOD_KEY}]}, "is not"),
    ("twice", {"entries": [{}, {}]}, "occurs twice"),
    ("sha_63", {"entries": [{"line": {"sha256": "a" * 63}}]}, "sha256"),
    ("sha_upper", {"entries": [{"line": {"sha256": "A" + "0" * 63}}]}, "sha256"),
    ("rows_negative", {"entries": [{"line": {"rows": -1}}]}, "rows must be"),
    ("last_time_true", {"entries": [{"line": {"lastTime": True}}]}, "lastTime"),
    ("zip_missing", {"entries": [{"write": False}]}, "missing zip"),
    (
        "extra_zip",
        {"extra_zip": f"data/futures/um/daily/bookTicker/ETHUSDT/ETHUSDT-bookTicker-{DAY}.zip"},
        "does not list",
    ),
]


@pytest.mark.parametrize(("case", "options", "fragment"), _REFUSALS, ids=[case[0] for case in _REFUSALS])
def test_03_refusals(tmp_path: Path, case: str, options: dict[str, Any], fragment: str) -> None:
    root = _write_pull(
        tmp_path / "pull",
        QUOTES,
        options.get("entries", [{}]),
        dropped=options.get("dropped", 0),
        plan=options.get("plan"),
        extra_zip=options.get("extra_zip"),
    )
    with pytest.raises(SampleError, match=fragment):
        open_sample_pull(root, QUOTES)


def test_03_unknown_dataset_and_missing_files(tmp_path: Path) -> None:
    root = _write_pull(tmp_path / "pull", QUOTES, [{}])
    with pytest.raises(ValueError, match="unknown dataset") as info:
        open_sample_pull(root, "um-klines")
    assert not isinstance(info.value, SampleError)
    (root / "manifest.jsonl").unlink()
    with pytest.raises(FileNotFoundError):
        open_sample_pull(root, QUOTES)
    (root / "plan.json").unlink()
    with pytest.raises(FileNotFoundError):
        open_sample_pull(root, QUOTES)


@pytest.mark.parametrize("dataset", [QUOTES, FUTURES_TRADES, SPOT_TRADES])
def test_04_open_sample_pull_opens_no_zip(tmp_path: Path, dataset: str) -> None:
    root = _write_pull(tmp_path / "pull", dataset, [{"period": "2023-06-15"}, {"period": "2023-07-15"}])
    for path in sorted((root / "zips").rglob("*.zip")):
        path.write_bytes(b"not a zip")
    pull = open_sample_pull(root, dataset)
    assert len(pull.files[SYMBOL]) == 2


def test_05_gate_file(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    sealed = _one_file(tmp_path, QUOTES, name="sealed", data=b"not a zip", line={"lastTime": EXPLORE_END_MS})
    assert gate_file(sealed) is False
    assert bars.sealed_files() == {str(sealed.path.resolve()): 1}
    # The manifest gate comes first: even a wrong hash is not read.
    sealed_wrong_hash = _one_file(
        tmp_path,
        QUOTES,
        name="sealed_wrong_hash",
        data=b"not a zip",
        line={"lastTime": HISTORY_END_MS, "sha256": _sha(b"other bytes")},
    )
    assert gate_file(sealed_wrong_hash) is False
    wrong = _one_file(tmp_path, QUOTES, _quote_csv(ROWS_7), name="wrong", line={"sha256": _sha(b"other bytes")})
    with pytest.raises(SampleError, match=re.escape(wrong.key)):
        gate_file(wrong)
    good = _one_file(tmp_path, QUOTES, _quote_csv(ROWS_7), name="good")
    assert gate_file(good) is True


def test_06_data_start_and_open_member(tmp_path: Path) -> None:
    with_header = _one_file(tmp_path, QUOTES, _quote_csv(ROWS_7), name="with_header")
    assert data_start(with_header) == 1
    no_header = _one_file(tmp_path, QUOTES, _quote_csv(ROWS_7, header=False), name="no_header")
    assert data_start(no_header) == 0
    empty = _one_file(tmp_path, QUOTES, "", name="empty")
    assert data_start(empty) == 0
    changed = QUOTE_HEADER.replace("update_id", "update_idx")
    renamed = _one_file(tmp_path, QUOTES, changed + "\n" + _qline(*ROWS_7[0]) + "\n", name="renamed")
    with pytest.raises(SampleError, match="unexpected header"):
        data_start(renamed)
    spot = _one_file(tmp_path, SPOT_TRADES, LAYOUTS[FUTURES_TRADES].header + "\n", name="spot")
    with pytest.raises(SampleError, match="unexpected header"):
        data_start(spot)
    two = _one_file(tmp_path, QUOTES, name="two", members={"a.csv": b"1", "b.csv": b"2"})
    with pytest.raises(SampleError, match="2 members"):
        with open_member(two):
            pass


def test_07_plain_quote_file(tmp_path: Path) -> None:
    file = _quote_file(tmp_path, ROWS_7)
    qd = read_quote_day(file)
    assert qd.opened is True
    assert (qd.symbol, qd.day) == (SYMBOL, DAY)
    assert qd.rows == 5
    assert (qd.out_of_day_rows, qd.bad_rows, qd.late_rows) == (0, 0, 0)
    # Second k is the instant DAY_START + k x 1000 ms. Row 1 (offset 0) rules second 0, row 3 (offset 1000, on the
    # second, later than row 2 at offset 1) rules second 1, row 4 (offset 1001) rules seconds 2 to 4, row 5 the rest.
    offsets = np.full(SECONDS, 5000, dtype=np.int64)
    offsets[0] = 0
    offsets[1] = 1000
    offsets[2:5] = 1001
    np.testing.assert_array_equal(qd.sec_time, DAY_START + offsets)
    assert qd.sec_time.dtype == np.int64
    assert qd.sec_bid[1] == 100.5
    assert qd.sec_ask[1] == 101.5
    assert qd.sec_bid_qty[2] == 5
    assert qd.sec_ask_qty[86_399] == 1
    assert qd.sec_bid[0] == 100
    assert qd.sec_bid[4] == 99
    assert qd.sec_bid[5] == 98
    assert qd.q_time.shape == (0,)
    assert qd.q_bid.shape == (0,)
    assert qd.q_ask.shape == (0,)
    assert second_times(DAY)[0] == DAY_START
    assert second_times(DAY)[1] == DAY_START + 1000
    assert second_times(DAY).shape == (SECONDS,)


def test_08_no_quote_yet(tmp_path: Path) -> None:
    file = _quote_file(tmp_path, [(1, 100, 2, 101, 3, 2500)])
    qd = read_quote_day(file)
    # The row at offset 2,500 is the first at or before second 3 (3,000 ms).
    assert list(qd.sec_time[:3]) == [-1, -1, -1]
    assert np.isnan(qd.sec_bid[:3]).all()
    assert np.isnan(qd.sec_ask_qty[:3]).all()
    assert qd.sec_time[3] == DAY_START + 2500
    assert qd.sec_bid[3] == 100


def test_09_ties(tmp_path: Path) -> None:
    # Second 1 is 1,000 ms and the three rows are at 500 ms. The greatest update id wins, then the later position.
    first = _quote_file(tmp_path, [TIE_ID9_BID2, TIE_ID7_BID1, TIE_ID9_BID3], name="first")
    assert read_quote_day(first).sec_bid[1] == 3
    swapped = _quote_file(tmp_path, [TIE_ID9_BID3, TIE_ID7_BID1, TIE_ID9_BID2], name="swapped")
    assert read_quote_day(swapped).sec_bid[1] == 2


def test_10_file_order_does_not_matter_beyond_ties(tmp_path: Path) -> None:
    queries = DAY_START + np.array([0, 1, 1001, 5001], dtype=np.int64)
    forward = read_quote_day(_quote_file(tmp_path, ROWS_7, name="forward"), queries)
    backward = read_quote_day(_quote_file(tmp_path, list(reversed(ROWS_7)), name="backward"), queries)
    for name in ("sec_time", "sec_bid", "sec_bid_qty", "sec_ask", "sec_ask_qty", "q_time", "q_bid", "q_ask"):
        np.testing.assert_array_equal(getattr(forward, name), getattr(backward, name))


def test_11_late_rows(tmp_path: Path) -> None:
    rows = [
        (1, 100, 2, 101, 3, 0),
        (2, 99, 1, 100, 1, 86_399_000),
        (3, 100.5, 1, 101.5, 4, 86_399_001),
    ]
    queries = DAY_START + np.array([86_399_500, 86_399_001], dtype=np.int64)
    qd = read_quote_day(_quote_file(tmp_path, rows), queries)
    # The row at 86,399,000 sits on the last whole second and is not late. The row at 86,399,001 is late.
    assert qd.late_rows == 1
    assert qd.rows == 3
    assert qd.sec_time[86_399] == DAY_START + 86_399_000
    assert qd.sec_bid[86_399] == 99
    assert qd.sec_time[86_398] == DAY_START
    assert list(qd.q_time) == [DAY_START + 86_399_001, DAY_START + 86_399_000]
    assert list(qd.q_bid) == [100.5, 99]


def test_12_out_of_day_and_bad_rows(tmp_path: Path) -> None:
    rows = [
        (1, 100, 2, 101, 3, 1000),
        (2, 100, 2, 101, 3, -1),
        (3, 100, 2, 101, 3, 86_400_000),
        (4, 0, 2, 101, 3, 2000),
        (5, 100, 2, "nan", 3, 3000),
        (6, 100, -1, 101, 3, 4000),
        (7, 100, 2, 101, "inf", 5000),
        (8, 105, 2, 104, 3, 6000),
    ]
    qd = read_quote_day(_quote_file(tmp_path, rows))
    assert qd.rows == 8
    assert qd.out_of_day_rows == 2
    assert qd.bad_rows == 4
    assert qd.late_rows == 0
    assert qd.sec_time[0] == -1
    for second in range(1, 6):
        assert qd.sec_time[second] == DAY_START + 1000
        assert qd.sec_bid[second] == 100
    # The crossed row is kept and in force, and Part 4 leaves its seconds out.
    assert qd.sec_time[6] == DAY_START + 6000
    assert qd.sec_bid[6] == 105
    assert qd.sec_ask[6] == 104
    codes = quote_state(qd.sec_time, qd.sec_bid, qd.sec_ask, second_times(DAY))
    assert (codes[0], codes[1], codes[6]) == (1, 0, 2)


def test_13_queries(tmp_path: Path) -> None:
    offsets = [1001, 0, 1, 1000, 5001, -5, 1001]
    queries = DAY_START + np.array(offsets, dtype=np.int64)
    qd = read_quote_day(_quote_file(tmp_path, ROWS_7), queries)
    # Strictly before: query 1001 gives the row at 1000, query 1000 gives the row at 1, query 1 the row at 0.
    expected_time = [1000, None, 0, 1, 5000, None, 1000]
    assert list(qd.q_time) == [-1 if value is None else DAY_START + value for value in expected_time]
    assert qd.q_time.dtype == np.int64
    expected_bid = [100.5, np.nan, 100, 100.5, 98, np.nan, 100.5]
    expected_ask = [101.5, np.nan, 101, 101, 99, np.nan, 101.5]
    np.testing.assert_array_equal(qd.q_bid, np.array(expected_bid))
    np.testing.assert_array_equal(qd.q_ask, np.array(expected_ask))


def test_14_query_ties(tmp_path: Path) -> None:
    queries = DAY_START + np.array([501, 500], dtype=np.int64)
    first = read_quote_day(_quote_file(tmp_path, [TIE_ID9_BID2, TIE_ID7_BID1, TIE_ID9_BID3], name="first"), queries)
    assert first.q_bid[0] == 3
    assert first.q_time[1] == -1
    swapped = read_quote_day(_quote_file(tmp_path, [TIE_ID9_BID3, TIE_ID7_BID1, TIE_ID9_BID2], name="swapped"), queries)
    assert swapped.q_bid[0] == 2


def _random_rows(seed: int) -> list[tuple[Any, ...]]:
    rng = np.random.default_rng(seed)
    n = 3000
    offsets = rng.integers(0, 400, size=n) * 1500
    uids = rng.integers(1, 6, size=n)
    bids = rng.integers(8, 1000, size=n) / 8.0
    asks = rng.integers(8, 1000, size=n) / 8.0
    bid_qty = rng.integers(0, 50, size=n) / 4.0
    ask_qty = rng.integers(0, 50, size=n) / 4.0
    order = rng.permutation(n)
    return [
        (int(uids[i]), float(bids[i]), float(bid_qty[i]), float(asks[i]), float(ask_qty[i]), int(offsets[i]))
        for i in order
    ]


def _reference_best(
    table: list[tuple[int, int, int, float, float, float, float]], limit: int, *, strict: bool
) -> tuple[int, int, int, float, float, float, float] | None:
    """The row with the greatest key (time, update id, position) among the rows at or before, or before, a limit."""
    best = None
    for row in table:
        qualifies = row[0] < limit if strict else row[0] <= limit
        if qualifies and (best is None or row[:3] > best[:3]):
            best = row
    return best


@pytest.mark.parametrize("seed", (42001, 42002, 42003, 42004, 42005))
def test_15_chunks_do_not_matter(tmp_path: Path, seed: int) -> None:
    rows = _random_rows(seed)
    table = [
        (DAY_START + row[5], row[0], position, row[1], row[2], row[3], row[4]) for position, row in enumerate(rows)
    ]
    rng = np.random.default_rng(seed)
    queries = DAY_START + rng.integers(-5_000, 610_000, size=500).astype(np.int64)
    seconds = [*range(700), 86_399]
    by_second = [_reference_best(table, DAY_START + k * 1000, strict=False) for k in seconds]
    by_query = [_reference_best(table, int(q), strict=True) for q in queries]
    file = _quote_file(tmp_path, rows)

    def column(best: list[Any], index: int, missing: float) -> np.ndarray:
        return np.array([missing if entry is None else entry[index] for entry in best], dtype=np.float64)

    baseline = read_quote_day(file, queries, chunk_rows=5_000_000)
    for chunk_rows in (1, 7, 1000, 5_000_000):
        qd = read_quote_day(file, queries, chunk_rows=chunk_rows)
        assert qd.rows == 3000
        assert (qd.out_of_day_rows, qd.bad_rows, qd.late_rows) == (0, 0, 0)
        for name in ("sec_time", "sec_bid", "sec_bid_qty", "sec_ask", "sec_ask_qty", "q_time", "q_bid", "q_ask"):
            np.testing.assert_array_equal(getattr(qd, name), getattr(baseline, name))
        picked = np.array(seconds)
        np.testing.assert_array_equal(qd.sec_time[picked], column(by_second, 0, -1).astype(np.int64))
        np.testing.assert_array_equal(qd.sec_bid[picked], column(by_second, 3, np.nan))
        np.testing.assert_array_equal(qd.sec_bid_qty[picked], column(by_second, 4, np.nan))
        np.testing.assert_array_equal(qd.sec_ask[picked], column(by_second, 5, np.nan))
        np.testing.assert_array_equal(qd.sec_ask_qty[picked], column(by_second, 6, np.nan))
        np.testing.assert_array_equal(qd.q_time, column(by_query, 0, -1).astype(np.int64))
        np.testing.assert_array_equal(qd.q_bid, column(by_query, 3, np.nan))
        np.testing.assert_array_equal(qd.q_ask, column(by_query, 5, np.nan))


def test_16_sealed_guard(tmp_path: Path) -> None:
    good = [_qline(*row) for row in ROWS_7]
    before_the_end = {"lastTime": DAY_START + 5000}

    def csv_with(stamp: int, *, at: int) -> str:
        sealed_row = f"9,100,2,101,3,{stamp},{stamp}"
        lines = [*good[:at], sealed_row, *good[at:]]
        return "\n".join([QUOTE_HEADER, *lines]) + "\n"

    bars.reset_refused_rows()
    sealed = _one_file(tmp_path, QUOTES, csv_with(EXPLORE_END_MS, at=2), name="sealed", line=before_the_end)
    with pytest.raises(SealedRowsError):
        read_quote_day(sealed)
    assert bars.sealed_rows() == {str(sealed.path.resolve()): 1}
    assert bars.refused_rows() == {}

    bars.reset_refused_rows()
    after = _one_file(tmp_path, QUOTES, csv_with(HISTORY_END_MS, at=2), name="after", line=before_the_end)
    with pytest.raises(SealedRowsError):
        read_quote_day(after)
    assert bars.refused_rows() == {str(after.path.resolve()): 1}
    assert bars.sealed_rows() == {}

    # Six rows in chunks of two: the sealed row is the fifth, in the third chunk.
    bars.reset_refused_rows()
    late = _one_file(tmp_path, QUOTES, csv_with(EXPLORE_END_MS, at=4), name="late", line=before_the_end)
    with pytest.raises(SealedRowsError):
        read_quote_day(late, chunk_rows=2)
    assert bars.sealed_rows() == {str(late.path.resolve()): 1}


_GOOD_TIME = DAY_START + 1000
_GOOD_ROW = f"1,100.0,2.0,101.0,3.0,{_GOOD_TIME},{_GOOD_TIME}"
_MALFORMED_ROWS = {
    "six_fields": f"1,100.0,2.0,101.0,3.0,{_GOOD_TIME}",
    "five_fields": "1,100.0,2.0,101.0,3.0",
    "eight_fields": _GOOD_ROW + ",a",
    "nine_fields": _GOOD_ROW + ",a,b",
    "ten_fields": _GOOD_ROW + ",a,b,c",
    "bid_is_text": f"1,x,2.0,101.0,3.0,{_GOOD_TIME},{_GOOD_TIME}",
    "time_is_fractional": f"1,100.0,2.0,101.0,3.0,12.5,{_GOOD_TIME}",
}


@pytest.mark.parametrize("where", ["first", "last"])
@pytest.mark.parametrize("kind", sorted(_MALFORMED_ROWS))
def test_17_malformed_rows(tmp_path: Path, kind: str, where: str) -> None:
    good = [f"{uid},100.0,2.0,101.0,3.0,{_GOOD_TIME + uid},{_GOOD_TIME + uid}" for uid in (2, 3, 4)]
    bad = _MALFORMED_ROWS[kind]
    lines = [bad, *good] if where == "first" else [*good, bad]
    file = _one_file(tmp_path, QUOTES, "\n".join([QUOTE_HEADER, *lines]) + "\n")
    with pytest.raises(SampleError):
        read_quote_day(file)


def test_18_header_only_and_empty_member(tmp_path: Path) -> None:
    for name, text in (("header_only", QUOTE_HEADER + "\n"), ("empty", "")):
        qd = read_quote_day(_one_file(tmp_path, QUOTES, text, name=name), DAY_START + np.array([5], dtype=np.int64))
        assert qd.opened is True
        assert qd.rows == 0
        assert (qd.sec_time == -1).all()
        assert np.isnan(qd.sec_bid).all()
        assert np.isnan(qd.sec_ask_qty).all()
        assert list(qd.q_time) == [-1]
        assert np.isnan(qd.q_bid).all()


def test_19_wrong_dataset_and_chunk_rows(tmp_path: Path) -> None:
    trade = _one_file(tmp_path, FUTURES_TRADES, LAYOUTS[FUTURES_TRADES].header + "\n", name="trade")
    with pytest.raises(ValueError, match="needs a um-bookticker file") as info:
        read_quote_day(trade)
    assert not isinstance(info.value, SampleError)
    quote = _quote_file(tmp_path, ROWS_7, name="quote")
    with pytest.raises(ValueError, match="chunk_rows") as info:
        read_quote_day(quote, chunk_rows=0)
    assert not isinstance(info.value, SampleError)
    with pytest.raises(ValueError, match="query_times"):
        read_quote_day(quote, np.array([1.5]))


def test_20_quote_state() -> None:
    quote_time = np.array([-1, 1000, 1000, 1000, 1000], dtype=np.int64)
    bid = np.array([np.nan, 5, 5, 4, 5])
    ask = np.array([np.nan, 5, 4, 5, 6])
    at_ms = np.array([2000, 2000, 400_000, 301_000, 301_001], dtype=np.int64)
    # Entry 3 is crossed and stale and gets 2. Entry 4 is exactly 300,000 ms old (301,000 - 1,000) and is in force.
    # Entry 5 is 300,001 ms old.
    codes = quote_state(quote_time, bid, ask, at_ms)
    assert codes.dtype == np.int8
    assert list(codes) == [1, 2, 2, 0, 3]


def test_32_sealed_guard_reads_both_time_columns(tmp_path: Path) -> None:
    good = [_qline(*row) for row in ROWS_7]
    before_the_end = {"lastTime": DAY_START + 5000}
    inside = DAY_START + 2000

    def csv_with(transaction: int, event: int) -> str:
        row = f"9,100,2,101,3,{transaction},{event}"
        return "\n".join([QUOTE_HEADER, *good[:2], row, *good[2:]]) + "\n"

    # The stamp of a quote is its transaction time. The event time is guarded as well, so a row with either of the
    # two at or after the end of exploration is refused. A row with both is counted once (test 16).
    for name, transaction, event in (
        ("transaction", EXPLORE_END_MS, inside),
        ("event", inside, EXPLORE_END_MS),
    ):
        bars.reset_refused_rows()
        file = _one_file(tmp_path, QUOTES, csv_with(transaction, event), name=name, line=before_the_end)
        with pytest.raises(SealedRowsError):
            read_quote_day(file)
        assert bars.sealed_rows() == {str(file.path.resolve()): 1}
        assert bars.refused_rows() == {}

    # The same row with both times inside the day is read: five rows of ROWS_7 and this one.
    bars.reset_refused_rows()
    plain = _one_file(tmp_path, QUOTES, csv_with(inside, inside), name="plain", line=before_the_end)
    assert read_quote_day(plain).rows == 6
    assert bars.sealed_rows() == {}
    assert bars.refused_rows() == {}


def test_33_hash_gate_runs_before_any_row(tmp_path: Path) -> None:
    good = [_qline(*row) for row in ROWS_7]
    sealed_row = f"9,100,2,101,3,{EXPLORE_END_MS},{EXPLORE_END_MS}"
    text = "\n".join([QUOTE_HEADER, *good[:2], sealed_row, *good[2:]]) + "\n"
    bars.reset_refused_rows()
    wrong = _one_file(
        tmp_path,
        QUOTES,
        text,
        name="wrong",
        line={"lastTime": DAY_START + 5000, "sha256": _sha(b"other bytes")},
    )
    with pytest.raises(SampleError, match="differ from the manifest") as caught:
        read_quote_day(wrong)
    # The hash gate refuses the file before a row is read, so the sealed row inside it is never met.
    assert type(caught.value) is SampleError
    assert bars.sealed_rows() == {}
    assert bars.refused_rows() == {}
    assert bars.sealed_files() == {}


def test_34_out_of_day_rows_answer_no_query(tmp_path: Path) -> None:
    # The row one millisecond before the day is dropped, so it is not the quote before a query at the day's start.
    rows = [(1, 100, 2, 101, 3, -1), (2, 99, 2, 100, 3, 10)]
    queries = DAY_START + np.array([0, 10, 11], dtype=np.int64)
    qd = read_quote_day(_quote_file(tmp_path, rows), queries)
    assert qd.rows == 2
    assert qd.out_of_day_rows == 1
    # Strictly before: the query at 10 does not see the row at 10, the query at 11 does.
    assert list(qd.q_time) == [-1, -1, DAY_START + 10]
    np.testing.assert_array_equal(qd.q_bid, np.array([np.nan, np.nan, 99.0]))
    np.testing.assert_array_equal(qd.q_ask, np.array([np.nan, np.nan, 100.0]))


def test_35_quote_state_refuses_a_quote_from_the_future() -> None:
    one = np.array([1.0])
    two = np.array([2.0])
    with pytest.raises(ValueError, match="after the instant"):
        quote_state(np.array([2000], dtype=np.int64), one, two, np.array([1000], dtype=np.int64))
    # A quote stamped at the instant itself is allowed: Part A reads the quote at or before the second.
    codes = quote_state(np.array([1000], dtype=np.int64), one, two, np.array([1000], dtype=np.int64))
    assert list(codes) == [0]


@pytest.mark.parametrize("update_id", ["9223372036854775808", "99999999999999999999"])
def test_36_a_whole_number_beyond_int64_is_refused(tmp_path: Path, update_id: str) -> None:
    # 9,223,372,036,854,775,808 is one above the largest int64. The second value is beyond uint64 as well.
    stamp = DAY_START + 2000
    text = "\n".join([QUOTE_HEADER, _qline(1, 100, 2, 101, 3, 1000), f"{update_id},100,2,101,3,{stamp},{stamp}"]) + "\n"
    with pytest.raises(SampleError):
        read_quote_day(_one_file(tmp_path, QUOTES, text))


def test_40_guard_refuses_a_time_column_that_is_not_int64(tmp_path: Path) -> None:
    file = _quote_file(tmp_path, [(1, 100, 2, 101, 3, 1000), (2, 100, 2, 101, 3, 2000)])
    assert gate_file(file)
    # The bid is read as float64. A guarded column of that type could hold a NaN that hides a sealed time, so the
    # file is refused before the guard reads it.
    with pytest.raises(SampleError, match="time column bid"):
        list(
            quotes.read_chunks(
                file, quotes._QUOTE_NAMES, quotes._QUOTE_DTYPES, "transaction_time", 1000, guarded=("bid",)
            )
        )


def test_41_a_quote_is_stamped_by_its_transaction_time(tmp_path: Path) -> None:
    def line(uid: int, bid: int, ask: int, transaction: int, event: int) -> str:
        return f"{uid},{bid},2,{ask},3,{DAY_START + transaction},{DAY_START + event}"

    # Each event time is its transaction time plus 700 ms.
    text = "\n".join([QUOTE_HEADER, line(1, 99, 101, 1500, 2200), line(2, 98, 102, 4000, 4700)]) + "\n"
    queries = DAY_START + np.array([2000, 4500], dtype=np.int64)
    qd = read_quote_day(_one_file(tmp_path, QUOTES, text), queries)
    assert qd.rows == 2
    assert (qd.out_of_day_rows, qd.bad_rows, qd.late_rows) == (0, 0, 0)
    # The quote before each query, by transaction time: 1,500 is before 2,000 and 4,000 is before 4,500. By event
    # time the first query (2,000 before 2,200) would find no quote and the second (4,500 before 4,700) would find
    # row 1.
    assert qd.q_time.tolist() == [DAY_START + 1500, DAY_START + 4000]
    assert qd.q_bid.tolist() == [99.0, 98.0]
    assert qd.q_ask.tolist() == [101.0, 102.0]
    # A row stamped at 1,500 ms is in force from second 2 on (1,500 ms is at or before 2,000 ms), and a row stamped at
    # 4,000 ms from second 4 on. Seconds 0 and 1 hold no quote. By event time second 2 would hold none.
    assert qd.sec_time[:2].tolist() == [-1, -1]
    assert qd.sec_time[2] == DAY_START + 1500
    assert qd.sec_time[3] == DAY_START + 1500
    assert qd.sec_time[4] == DAY_START + 4000
    assert qd.sec_bid[2] == 99.0
    assert qd.sec_bid[4] == 98.0
