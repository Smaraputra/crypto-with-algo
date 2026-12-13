"""Tests for sandbox.depth, the reader of the DR1 depth files. SANDBOX, exploration, no claim."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END, bars
from sandbox.bars import DAY_MS
from sandbox.depth import (
    FIRST_DAY,
    KEY_PREFIX,
    LAST_DAY,
    SLOT_MS,
    CoinSlots,
    DepthError,
    DepthFile,
    DepthPull,
    FileRows,
    Snapshots,
    listing,
    load_coin,
    open_depth_pull,
    read_depth_file,
    readings,
    slots,
    snapshots,
    stop_reasons,
)
from sandbox.pulls import _zip_path

HEADER = "timestamp,percentage,depth,notional"
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
HOUR_MS = 3_600_000

Triple = tuple[int, float, float]


def _ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    dt = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    return (dt - _EPOCH_UTC) // timedelta(milliseconds=1)


def _fmt(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")


BASE = _ms(2023, 1, 1)


def _levels(t_ms: int, levels: dict[int, float]) -> list[Triple]:
    return [(t_ms, float(pct), float(value)) for pct, value in levels.items()]


def _csv_text(rows: list[Triple]) -> str:
    lines = [HEADER] + [f"{_fmt(t)},{pct:.2f},1.0,{value!r}" for t, pct, value in rows]
    return "\n".join(lines) + "\n"


def _raw_csv(lines: list[str]) -> str:
    return "\n".join([HEADER, *lines]) + "\n"


def _write_zip(path: Path, text: str, entry: str = "data.csv") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(entry, text)


def _key(symbol: str, day: str) -> str:
    return f"{KEY_PREFIX}{symbol}/{symbol}-bookDepth-{day}.zip"


def _make_pull(root: Path, files: dict[tuple[str, str], list[Triple]]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    symbols = sorted({symbol for symbol, _day in files})
    plan = {
        "dataset": "um-bookdepth",
        "historyEnd": HISTORY_END,
        "dayRange": {"first": FIRST_DAY, "last": LAST_DAY},
        "symbols": [{"symbol": s, "flags": [], "files": sum(1 for k in files if k[0] == s)} for s in symbols],
    }
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    lines = []
    for (symbol, day), rows in files.items():
        key = _key(symbol, day)
        _write_zip(_zip_path(root, key), _csv_text(rows))
        times = [t for t, _p, _v in rows]
        lines.append(
            json.dumps(
                {
                    "key": key,
                    "symbol": symbol,
                    "period": day,
                    "firstTime": min(times) if times else None,
                    "lastTime": max(times) if times else None,
                }
            )
        )
    (root / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


def _manifest(root: Path) -> list[dict]:
    text = (root / "manifest.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _write_manifest(root: Path, items: list[dict]) -> None:
    (root / "manifest.jsonl").write_text("".join(json.dumps(i) + "\n" for i in items), encoding="utf-8")


def _rewrite_plan(root: Path, fn: Callable[[dict], None]) -> None:
    plan = json.loads((root / "plan.json").read_text(encoding="utf-8"))
    fn(plan)
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")


def _add_line(root: Path, symbol: str, period: str, key: str | None = None) -> None:
    use_key = key if key is not None else _key(symbol, period)
    _write_zip(_zip_path(root, use_key), _csv_text([]))
    items = _manifest(root)
    items.append({"key": use_key, "symbol": symbol, "period": period, "firstTime": None, "lastTime": None})
    _write_manifest(root, items)


def _depth_file(
    tmp_path: Path, day: str, content: str | bytes, *, last_time: int | None = None, symbol: str = "BTCUSDT"
) -> DepthFile:
    path = tmp_path / f"{symbol}-bookDepth-{day}.zip"
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        _write_zip(path, content)
    return DepthFile(symbol=symbol, day=day, key=_key(symbol, day), path=path, first_time=None, last_time=last_time)


def _fr(day: str, triples: list[Triple]) -> FileRows:
    return FileRows(
        day=day,
        time=np.array([x[0] for x in triples], dtype=np.int64),
        percentage=np.array([x[1] for x in triples], dtype=np.float64),
        notional=np.array([x[2] for x in triples], dtype=np.float64),
        rows=len(triples),
        after_end_rows=0,
        sealed_rows=0,
        out_of_day_rows=0,
        bad_rows=0,
        opened=True,
    )


def _nan(value: float | None) -> float:
    return np.nan if value is None else value


def _snaps(entries: list[tuple[int, float | None, float | None, float | None, float | None]]) -> Snapshots:
    """Entries are (time, bid1, ask1, bid5, ask5), None for a missing level."""
    return Snapshots(
        time=np.array([e[0] for e in entries], dtype=np.int64),
        bid={1: np.array([_nan(e[1]) for e in entries]), 5: np.array([_nan(e[3]) for e in entries])},
        ask={1: np.array([_nan(e[2]) for e in entries]), 5: np.array([_nan(e[4]) for e in entries])},
        cross_file_snapshots=0,
        duplicate_snapshots=0,
    )


def _coin(entries: list[tuple[int, int, float, int, float, int]]) -> CoinSlots:
    """Entries are (start, snapshots, value1, kept1, value5, kept5)."""
    return CoinSlots(
        start=np.array([e[0] for e in entries], dtype=np.int64),
        snapshots=np.array([e[1] for e in entries], dtype=np.int64),
        value={1: np.array([e[2] for e in entries]), 5: np.array([e[4] for e in entries])},
        kept={
            1: np.array([e[3] for e in entries], dtype=np.int64),
            5: np.array([e[5] for e in entries], dtype=np.int64),
        },
    )


FULL = {-5: 50.0, -1: 10.0, 1: 12.0, 5: 60.0}


# open_depth_pull


def _good_pull(root: Path) -> Path:
    return _make_pull(
        root,
        {
            ("BTCUSDT", "2023-01-02"): _levels(_ms(2023, 1, 2, 12), FULL),
            ("BTCUSDT", "2023-01-01"): _levels(_ms(2023, 1, 1, 12), FULL),
            ("ETHUSDT", "2023-01-01"): _levels(_ms(2023, 1, 1, 6), FULL),
        },
    )


def test_01_good_pull_opens_with_files_sorted_by_day(tmp_path: Path) -> None:
    root = _good_pull(tmp_path / "pull")
    pull = open_depth_pull(root)
    assert pull.directory == root
    assert set(pull.files) == {"BTCUSDT", "ETHUSDT"}
    assert [f.day for f in pull.files["BTCUSDT"]] == ["2023-01-01", "2023-01-02"]
    first = pull.files["BTCUSDT"][0]
    assert first.key == _key("BTCUSDT", "2023-01-01")
    assert first.path == _zip_path(root, first.key)
    assert first.first_time == _ms(2023, 1, 1, 12)
    assert first.last_time == _ms(2023, 1, 1, 12)


def _mut_dataset(root: Path) -> None:
    _rewrite_plan(root, lambda p: p.update(dataset="um-metrics"))


def _mut_history_end(root: Path) -> None:
    _rewrite_plan(root, lambda p: p.update(historyEnd="2026-10-31T00:00:00Z"))


def _mut_no_day_range(root: Path) -> None:
    _rewrite_plan(root, lambda p: p.pop("dayRange"))


def _mut_day_range_last(root: Path) -> None:
    _rewrite_plan(root, lambda p: p.update(dayRange={"first": FIRST_DAY, "last": "2024-12-31"}))


def _mut_period_after(root: Path) -> None:
    _add_line(root, "BTCUSDT", "2024-12-31")


def _mut_period_before(root: Path) -> None:
    _add_line(root, "BTCUSDT", "2022-12-31")


def _mut_period_not_a_day(root: Path) -> None:
    _add_line(root, "BTCUSDT", "2023-02-30")


def _mut_key_folder(root: Path) -> None:
    items = _manifest(root)
    items[0]["key"] = "data/futures/um/daily/klines/BTCUSDT/BTCUSDT-bookDepth-2023-01-01.zip"
    _write_manifest(root, items)


def _mut_key_symbol(root: Path) -> None:
    items = _manifest(root)
    items[0]["symbol"] = "ETHUSDT"
    _write_manifest(root, items)


def _mut_duplicate_line(root: Path) -> None:
    items = _manifest(root)
    items.append(dict(items[0]))
    _write_manifest(root, items)


def _mut_last_time_true(root: Path) -> None:
    items = _manifest(root)
    items[0]["lastTime"] = True
    _write_manifest(root, items)


def _mut_zip_missing(root: Path) -> None:
    _zip_path(root, _manifest(root)[0]["key"]).unlink()


def _mut_extra_zip(root: Path) -> None:
    _write_zip(_zip_path(root, _key("BTCUSDT", "2024-12-31")), _csv_text([]))


@pytest.mark.parametrize(
    "mutate",
    [
        _mut_dataset,
        _mut_history_end,
        _mut_no_day_range,
        _mut_day_range_last,
        _mut_period_after,
        _mut_period_before,
        _mut_period_not_a_day,
        _mut_key_folder,
        _mut_key_symbol,
        _mut_duplicate_line,
        _mut_last_time_true,
        _mut_zip_missing,
        _mut_extra_zip,
    ],
)
def test_02_refusals_raise_depth_error(tmp_path: Path, mutate: Callable[[Path], None]) -> None:
    root = _good_pull(tmp_path / "pull")
    mutate(root)
    with pytest.raises(DepthError):
        open_depth_pull(root)


def test_02b_extra_zip_error_names_its_relative_path(tmp_path: Path) -> None:
    root = _good_pull(tmp_path / "pull")
    _mut_extra_zip(root)
    with pytest.raises(DepthError, match="BTCUSDT-bookDepth-2024-12-31.zip"):
        open_depth_pull(root)


def test_03_no_zip_is_opened_by_open_depth_pull(tmp_path: Path) -> None:
    root = _good_pull(tmp_path / "pull")
    for item in _manifest(root):
        _zip_path(root, item["key"]).write_bytes(b"not a zip")
    pull = open_depth_pull(root)
    assert sum(len(v) for v in pull.files.values()) == 3


# listing


def _in_memory_pull(symbol: str, days: list[str]) -> DepthPull:
    files = tuple(
        DepthFile(symbol=symbol, day=d, key=_key(symbol, d), path=Path("unused.zip"), first_time=None, last_time=None)
        for d in days
    )
    return DepthPull(directory=Path("unused"), files={symbol: files})


def test_04_listing_counts_and_missing_days() -> None:
    pull = _in_memory_pull("BTCUSDT", ["2023-01-01", "2023-01-03"])
    out = listing(pull, ["BTCUSDT", "ETHUSDT"])
    assert list(out) == ["BTCUSDT", "ETHUSDT"]
    btc = out["BTCUSDT"]
    assert btc["files"] == 2
    assert btc["firstDay"] == "2023-01-01"
    assert btc["lastDay"] == "2023-01-03"
    assert len(btc["missingDays"]) == 728
    assert btc["missingDays"][0] == "2023-01-02"
    assert btc["missingDays"][-1] == "2024-12-30"
    eth = out["ETHUSDT"]
    assert eth["files"] == 0
    assert eth["firstDay"] is None
    assert eth["lastDay"] is None
    assert len(eth["missingDays"]) == 730


# read_depth_file


def test_05_plain_file(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    rows = [
        (_ms(2023, 1, 5, 12, 0, 0), -1.0, 5.5),
        (_ms(2023, 1, 5, 12, 0, 0), 1.0, 6.5),
        (_ms(2023, 1, 5, 12, 0, 30), -5.0, 7.5),
    ]
    out = read_depth_file(_depth_file(tmp_path, "2023-01-05", _csv_text(rows)))
    assert out.day == "2023-01-05"
    assert out.opened is True
    assert out.rows == 3
    assert (out.after_end_rows, out.sealed_rows, out.out_of_day_rows, out.bad_rows) == (0, 0, 0, 0)
    assert out.time.dtype == np.int64
    assert out.time.tolist() == [t for t, _p, _v in rows]
    assert out.percentage.tolist() == [-1.0, 1.0, -5.0]
    assert out.notional.tolist() == [5.5, 6.5, 7.5]


def test_06_day_window(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    kept = [_ms(2023, 1, 5, 0, 0, 0), _ms(2023, 1, 5, 23, 59, 59), _ms(2023, 1, 6, 0, 9, 59)]
    dropped = [_ms(2023, 1, 4, 23, 59, 59), _ms(2023, 1, 6, 0, 10, 0)]
    rows = [(t, 1.0, 1.0) for t in (dropped[0], *kept, dropped[1])]
    out = read_depth_file(_depth_file(tmp_path, "2023-01-05", _csv_text(rows)))
    assert out.rows == 5
    assert out.out_of_day_rows == 2
    assert out.bad_rows == 0
    assert out.time.tolist() == kept


def test_07_manifest_gate_leaves_zip_unopened(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    file = _depth_file(tmp_path, "2024-12-30", b"not a zip", last_time=EXPLORE_END_MS)
    out = read_depth_file(file)
    assert out.opened is False
    assert len(out.time) == len(out.percentage) == len(out.notional) == 0
    assert (out.rows, out.after_end_rows, out.sealed_rows, out.out_of_day_rows, out.bad_rows) == (0, 0, 0, 0, 0)
    assert bars.sealed_files() == {str(file.path.resolve()): 1}


def test_08_sealed_rows_values_never_parsed(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    good = f"{_fmt(_ms(2024, 12, 30, 12))},-1.00,1.0,5.0"
    sealed = "2025-01-01 00:00:00,SEALED,1.0,SEALED"
    file = _depth_file(tmp_path, "2024-12-30", _raw_csv([good, sealed]), last_time=EXPLORE_END_MS - 1)
    out = read_depth_file(file)
    assert out.opened is True
    assert out.rows == 2
    assert out.sealed_rows == 1
    assert out.after_end_rows == 0
    assert len(out.time) == 0
    assert bars.sealed_rows() == {str(file.path.resolve()): 1}

    bars.reset_refused_rows()
    good_x = f"{_fmt(_ms(2024, 12, 30, 12))},-1.00,1.0,x"
    file_x = _depth_file(tmp_path, "2024-12-30", _raw_csv([good_x, sealed]), last_time=EXPLORE_END_MS - 1)
    out_x = read_depth_file(file_x)
    assert out_x.sealed_rows == 1
    assert out_x.bad_rows == 0
    assert out_x.out_of_day_rows == 0
    assert len(out_x.time) == 0


def test_09_after_end_row_is_refused(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    good = f"{_fmt(_ms(2024, 12, 30, 12))},-1.00,1.0,5.0"
    late = "2026-11-01 00:00:00,1.00,1.0,5.0"
    file = _depth_file(tmp_path, "2024-12-30", _raw_csv([good, late]), last_time=EXPLORE_END_MS - 1)
    out = read_depth_file(file)
    assert out.opened is True
    assert out.after_end_rows == 1
    assert out.sealed_rows == 0
    assert len(out.time) == 0
    assert bars.refused_rows() == {str(file.path.resolve()): 1}


def test_10_bad_rows_are_counted_and_dropped(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    stamp = _fmt(_ms(2023, 1, 5, 12))
    lines = [
        f"{stamp},-1.00,1.0,5.0",
        f"{stamp},abc,1.0,5.0",
        f"{stamp},1.00,1.0,abc",
        f"{stamp},5.00,1.0,",
        f"{stamp},-5.00,1.0,inf",
        f"{stamp},1.00,1.0,-3.0",
        f"{stamp},1.00,1.0,8.0",
    ]
    out = read_depth_file(_depth_file(tmp_path, "2023-01-05", _raw_csv(lines)))
    assert out.rows == 7
    assert out.bad_rows == 5
    assert out.out_of_day_rows == 0
    assert out.percentage.tolist() == [-1.0, 1.0]
    assert out.notional.tolist() == [5.0, 8.0]


def test_11_malformed_input_raises_value_error(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    short = _raw_csv([f"{_fmt(_ms(2023, 1, 5, 12))},1.00,1.0"])
    with pytest.raises(ValueError, match="line"):
        read_depth_file(_depth_file(tmp_path, "2023-01-05", short))

    bad_stamp = _raw_csv(["2023-01-01 25:00:00,1.00,1.0,5.0"])
    with pytest.raises(ValueError, match="invalid archive time"):
        read_depth_file(_depth_file(tmp_path, "2023-01-01", bad_stamp))

    two = tmp_path / "two.zip"
    with zipfile.ZipFile(two, "w") as zf:
        zf.writestr("a.csv", _csv_text([]))
        zf.writestr("b.csv", _csv_text([]))
    file = DepthFile(
        symbol="BTCUSDT", day="2023-01-01", key=_key("BTCUSDT", "2023-01-01"), path=two, first_time=None, last_time=None
    )
    with pytest.raises(ValueError, match="exactly one entry"):
        read_depth_file(file)


# snapshots


def test_12_snapshot_levels_and_missing_band() -> None:
    t1, t2, t3 = _ms(2023, 1, 1, 1), _ms(2023, 1, 1, 2), _ms(2023, 1, 1, 3)
    triples = (
        _levels(t1, {-5: 1.0, -1: 2.0, 1: 3.0, 5: 4.0})
        + _levels(t2, {-5: 5.0, -1: 6.0, 1: 7.0, 5: 8.0})
        + _levels(t3, {-1: 9.0, 1: 10.0})
    )
    snaps = snapshots([_fr("2023-01-01", triples)])
    assert snaps.time.tolist() == [t1, t2, t3]
    assert snaps.bid[1].tolist() == [2.0, 6.0, 9.0]
    assert snaps.ask[1].tolist() == [3.0, 7.0, 10.0]
    assert snaps.bid[5][:2].tolist() == [1.0, 5.0]
    assert snaps.ask[5][:2].tolist() == [4.0, 8.0]
    assert np.isnan(snaps.bid[5][2])
    assert np.isnan(snaps.ask[5][2])
    assert (snaps.cross_file_snapshots, snaps.duplicate_snapshots) == (0, 0)


def test_13_duplicate_rule_leaves_stamp_out() -> None:
    t1, t2, t3 = _ms(2023, 1, 1, 1), _ms(2023, 1, 1, 2), _ms(2023, 1, 1, 3)
    triples = (
        _levels(t1, {-1: 2.0, 1: 3.0})
        + [(t2, -1.0, 4.0), (t2, 1.0, 5.0), (t2, 1.0, 6.0)]
        + _levels(t3, {-1: 8.0, 1: 9.0})
    )
    snaps = snapshots([_fr("2023-01-01", triples)])
    assert snaps.time.tolist() == [t1, t3]
    assert snaps.duplicate_snapshots == 1
    assert snaps.cross_file_snapshots == 0


def test_14_cross_file_rule() -> None:
    spill = _ms(2023, 1, 2, 0, 0, 5)
    own_d = _ms(2023, 1, 1, 12)
    own_next = _ms(2023, 1, 2, 12)
    file_d = _fr("2023-01-01", _levels(own_d, {-1: 1.0, 1: 2.0}) + _levels(spill, {-1: 10.0, 1: 20.0}))
    file_next = _fr("2023-01-02", _levels(spill, {-1: 30.0, 1: 40.0}) + _levels(own_next, {-1: 5.0, 1: 6.0}))

    both = snapshots([file_next, file_d])
    assert both.time.tolist() == [own_d, spill, own_next]
    assert both.bid[1].tolist() == [1.0, 30.0, 5.0]
    assert both.ask[1].tolist() == [2.0, 40.0, 6.0]
    assert both.cross_file_snapshots == 1

    alone = snapshots([file_d])
    assert alone.time.tolist() == [own_d, spill]
    assert alone.bid[1].tolist() == [1.0, 10.0]
    assert alone.cross_file_snapshots == 0

    file_next_without = _fr("2023-01-02", _levels(own_next, {-1: 5.0, 1: 6.0}))
    without = snapshots([file_d, file_next_without])
    assert without.time.tolist() == [own_d, spill, own_next]
    assert without.bid[1].tolist() == [1.0, 10.0, 5.0]
    assert without.cross_file_snapshots == 0


def test_15_cross_file_rule_applies_before_duplicate_rule() -> None:
    spill = _ms(2023, 1, 2, 0, 0, 5)
    own_d = _ms(2023, 1, 1, 12)
    file_d = _fr("2023-01-01", _levels(own_d, {-1: 1.0, 1: 2.0}) + _levels(spill, {-1: 10.0, 1: 20.0}))
    file_next = _fr("2023-01-02", [(spill, -1.0, 30.0), (spill, 1.0, 40.0), (spill, 1.0, 41.0)])
    snaps = snapshots([file_d, file_next])
    assert snaps.time.tolist() == [own_d]
    assert snaps.cross_file_snapshots == 1
    assert snaps.duplicate_snapshots == 1


def test_16_repeated_day_raises() -> None:
    f = _fr("2023-01-01", _levels(_ms(2023, 1, 1, 1), {-1: 1.0, 1: 2.0}))
    with pytest.raises(DepthError):
        snapshots([f, f])


# slots


def test_17_slots_group_by_own_stamp_and_average() -> None:
    t1, t2, t3 = _ms(2023, 1, 1, 0, 0, 7), _ms(2023, 1, 1, 0, 4, 59), _ms(2023, 1, 1, 0, 10, 5)
    snaps = _snaps([(t1, 3.0, 1.0, None, None), (t2, 1.0, 1.0, None, None), (t3, 5.0, 3.0, None, None)])
    out = slots(snaps)
    assert out.start.tolist() == [BASE, BASE + 2 * SLOT_MS]
    assert out.snapshots.tolist() == [2, 1]
    assert out.kept[1].tolist() == [2, 1]
    assert out.value[1][0] == 0.25
    assert out.value[1][1] == 0.25
    assert out.kept[5].tolist() == [0, 0]
    assert np.isnan(out.value[5]).all()


def test_18_band_rule_leaves_snapshots_out() -> None:
    t = _ms(2023, 1, 1, 0, 0, 1)
    second_slot = _ms(2023, 1, 1, 0, 5, 1)
    snaps = _snaps(
        [
            (t, 1.0, 1.0, 4.0, None),
            (t + 1000, 1.0, 1.0, 0.0, 0.0),
            (t + 2000, 1.0, 1.0, 9.0, 1.0),
            (second_slot, 1.0, 1.0, None, 2.0),
        ]
    )
    out = slots(snaps)
    assert out.start.tolist() == [BASE, BASE + SLOT_MS]
    assert out.snapshots.tolist() == [3, 1]
    assert out.kept[1].tolist() == [3, 1]
    assert out.kept[5].tolist() == [1, 0]
    assert out.value[5][0] == 0.8
    assert np.isnan(out.value[5][1])


# readings


def _slot_entry(start: int, v1: float, v5: float, kept5: int = 1) -> tuple[int, int, float, int, float, int]:
    return (start, 1, v1, 1, v5, kept5)


def test_19_reading_is_the_latest_slot_and_no_older_one() -> None:
    noon = _ms(2023, 1, 1, 12)
    entries = [
        _slot_entry(noon, 0.1, 0.5),
        _slot_entry(noon + 10 * SLOT_MS, 0.2, 0.6),
        _slot_entry(noon + 11 * SLOT_MS, 0.3, 0.7),
    ]
    opens = np.array([noon], dtype=np.int64)
    coin = _coin(entries)
    assert readings(coin, 1, opens, HOUR_MS).tolist() == [0.3]
    assert readings(coin, 5, opens, HOUR_MS).tolist() == [0.7]

    entries[2] = _slot_entry(noon + 11 * SLOT_MS, 0.3, np.nan, kept5=0)
    coin2 = _coin(entries)
    assert readings(coin2, 1, opens, HOUR_MS).tolist() == [0.3]
    assert np.isnan(readings(coin2, 5, opens, HOUR_MS)).all()


def test_20_slot_at_the_close_is_never_used() -> None:
    noon = _ms(2023, 1, 1, 12)
    opens = np.array([noon], dtype=np.int64)
    with_open_slot = _coin([_slot_entry(noon, 0.1, 0.5), _slot_entry(noon + HOUR_MS, 0.9, 0.9)])
    assert readings(with_open_slot, 1, opens, HOUR_MS).tolist() == [0.1]
    outside = _coin([_slot_entry(noon - SLOT_MS, 0.4, 0.4), _slot_entry(noon + HOUR_MS, 0.9, 0.9)])
    assert np.isnan(readings(outside, 1, opens, HOUR_MS)).all()
    assert np.isnan(readings(outside, 5, opens, HOUR_MS)).all()


def _random_values(rng: np.random.Generator, m: int) -> np.ndarray:
    values = rng.uniform(1.0, 100.0, size=m)
    values[rng.random(m) < 0.1] = np.nan
    return values


@pytest.mark.parametrize("seed", [41001, 41002, 41003, 41004, 41005])
def test_21_no_later_data_changes_an_earlier_reading(seed: int) -> None:
    rng = np.random.default_rng(seed)
    time = np.unique(BASE + rng.integers(0, 2 * DAY_MS, size=700)).astype(np.int64)
    m = len(time)
    b1, a1, b5, a5 = (_random_values(rng, m) for _ in range(4))
    before_snaps = Snapshots(
        time=time, bid={1: b1, 5: b5}, ask={1: a1, 5: a5}, cross_file_snapshots=0, duplicate_snapshots=0
    )

    opens = BASE + np.arange(0, 576, dtype=np.int64) * SLOT_MS
    close = BASE + int(rng.integers(72, 560)) * SLOT_MS
    new_time = np.setdiff1d(close + rng.integers(0, DAY_MS, size=200), time).astype(np.int64)
    later = time >= close
    changed = [np.where(later, _random_values(rng, m), arr) for arr in (b1, a1, b5, a5)]
    added = [_random_values(rng, len(new_time)) for _ in range(4)]
    all_time = np.concatenate([time, new_time])
    order = np.argsort(all_time, kind="stable")
    merged = [np.concatenate([c, a])[order] for c, a in zip(changed, added, strict=True)]
    after_snaps = Snapshots(
        time=all_time[order],
        bid={1: merged[0], 5: merged[2]},
        ask={1: merged[1], 5: merged[3]},
        cross_file_snapshots=0,
        duplicate_snapshots=0,
    )

    before_slots = slots(before_snaps)
    after_slots = slots(after_snaps)
    for length in (HOUR_MS, 4 * HOUR_MS):
        mask = opens + length <= close
        assert mask.any()
        for band in (1, 5):
            old = readings(before_slots, band, opens, length)
            new = readings(after_slots, band, opens, length)
            np.testing.assert_array_equal(old[mask], new[mask])
            assert np.isfinite(old[mask]).any()
    old_late = readings(before_slots, 1, opens, HOUR_MS)
    new_late = readings(after_slots, 1, opens, HOUR_MS)
    late_mask = opens + HOUR_MS > close
    assert not np.array_equal(old_late[late_mask], new_late[late_mask], equal_nan=True)


def test_22_readings_validate_arguments() -> None:
    noon = _ms(2023, 1, 1, 12)
    coin = _coin([_slot_entry(noon, 0.1, 0.5)])
    opens = np.array([noon], dtype=np.int64)
    with pytest.raises(ValueError):
        readings(coin, 2, opens, HOUR_MS)
    with pytest.raises(ValueError):
        readings(coin, 1, opens, 3_600_001)
    with pytest.raises(ValueError):
        readings(coin, 1, opens + 1, HOUR_MS)


# load_coin and stop_reasons


def test_23_load_coin_report_and_slots(tmp_path: Path) -> None:
    bars.reset_refused_rows()
    spill = _ms(2023, 1, 2, 0, 0, 5)
    dup = _ms(2023, 1, 2, 0, 3, 0)
    d1 = (
        _levels(_ms(2023, 1, 1, 0, 0, 5), FULL)
        + _levels(_ms(2023, 1, 1, 12), FULL)
        + _levels(spill, {-5: 1.0, -1: 2.0, 1: 3.0, 5: 4.0})
    )
    d2 = (
        _levels(spill, {-5: 11.0, -1: 12.0, 1: 13.0, 5: 14.0})
        + [(dup, -1.0, 1.0), (dup, 1.0, 2.0), (dup, 1.0, 3.0)]
        + _levels(_ms(2023, 1, 2, 12), FULL)
    )
    d3 = _levels(_ms(2023, 1, 3, 0, 0, 30), {-1: 5.0, 1: 6.0})
    root = _make_pull(
        tmp_path / "pull",
        {("BTCUSDT", "2023-01-01"): d1, ("BTCUSDT", "2023-01-02"): d2, ("BTCUSDT", "2023-01-03"): d3},
    )
    pull = open_depth_pull(root)
    out = load_coin(pull, "BTCUSDT")
    report = out.report
    assert out.symbol == "BTCUSDT"
    assert report["files"] == 3
    assert report["unopenedSealedFiles"] == 0
    assert report["rows"] == len(d1) + len(d2) + len(d3)
    assert (report["afterEndRows"], report["sealedRows"], report["outOfDayRows"], report["badRows"]) == (0, 0, 0, 0)
    assert report["crossFileSnapshots"] == 1
    assert report["duplicateSnapshots"] == 1
    assert report["snapshots"] == 5
    assert report["slots"] == 5
    assert report["slotsWithoutBand1"] == 0
    assert report["slotsWithoutBand5"] == 1

    expected = slots(snapshots([read_depth_file(f) for f in pull.files["BTCUSDT"]]))
    np.testing.assert_array_equal(out.slots.start, expected.start)
    np.testing.assert_array_equal(out.slots.snapshots, expected.snapshots)
    for band in (1, 5):
        np.testing.assert_array_equal(out.slots.value[band], expected.value[band])
        np.testing.assert_array_equal(out.slots.kept[band], expected.kept[band])
    spill_slot = int(np.flatnonzero(out.slots.start == spill // SLOT_MS * SLOT_MS)[0])
    assert out.slots.snapshots[spill_slot] == 1


def test_24_stop_reasons() -> None:
    clean = {
        "unopenedSealedFiles": 0,
        "afterEndRows": 0,
        "sealedRows": 0,
        "outOfDayRows": 0,
        "badRows": 0,
        "crossFileSnapshots": 0,
        "duplicateSnapshots": 0,
    }
    assert stop_reasons({"BTCUSDT": dict(clean), "ETHUSDT": dict(clean)}) == []
    reports = {
        "BTCUSDT": {**clean, "outOfDayRows": 3},
        "SOLUSDT": dict(clean),
        "ETHUSDT": {**clean, "unopenedSealedFiles": 1},
    }
    assert stop_reasons(reports) == ["BTCUSDT: outOfDayRows 3", "ETHUSDT: unopenedSealedFiles 1"]
    soft = {**clean, "badRows": 4, "duplicateSnapshots": 2, "crossFileSnapshots": 1}
    assert stop_reasons({"BTCUSDT": soft}) == []


def test_25_absent_symbol(tmp_path: Path) -> None:
    root = _good_pull(tmp_path / "pull")
    pull = open_depth_pull(root)
    out = load_coin(pull, "XRPUSDT")
    assert len(out.slots.start) == 0
    assert out.report["files"] == 0
    assert out.report["slots"] == 0
    assert out.report["snapshots"] == 0
    assert out.report["slotsWithoutBand1"] == 0
    assert out.report["slotsWithoutBand5"] == 0
    for key in ("unopenedSealedFiles", "rows", "afterEndRows", "sealedRows", "outOfDayRows", "badRows"):
        assert out.report[key] == 0
    opens = np.array([BASE, BASE + HOUR_MS], dtype=np.int64)
    assert np.isnan(readings(out.slots, 1, opens, HOUR_MS)).all()
    assert np.isnan(readings(out.slots, 5, opens, HOUR_MS)).all()
