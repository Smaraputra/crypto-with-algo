"""Tests for sandbox.sh1_frames: the treated-missing list, the frame of a coin, the load from a pull, the counts.

Frames are written by hand and every expectation is worked in a comment (nothing here was run when it was written).
Every test builds its inputs in memory or under `tmp_path`: no real pull is read. Hand frames start at the open time
1_577_836_800_000 (2020-01-01 00:00 UTC) and step by 300,000 ms.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import types
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END_MS, sh1_frames
from sandbox.bars import BAR_COLUMNS
from sandbox.sh1_frames import (
    FramesError,
    counts_of,
    load_coin_frame,
    load_frames,
    prepare_frame,
    read_treated_missing,
)

T0 = 1_577_836_800_000
STEP = 300_000
TYPED_REASONS = ("flatZeroVolume", "badRange", "knownDefectHour", "hourDiffers")
TYPED_COINS = (
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
    "AVAXUSDT",
    "DOTUSDT",
    "LINKUSDT",
)
TYPED_SCHEMA = "sh1-stage0-missing-1"
TYPED_MARKING = "SANDBOX, exploration, no claim"
TYPED_HASH = "304794f5881ed00ad80b5ba0cdb22397a95967edbcab2c0cd5e94ed91c24d31d"
ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def t(k: int) -> int:
    """The open time of bar number k of a hand frame: T0 + k * STEP."""
    return T0 + k * STEP


def bar_frame(n: int, *, flat: tuple[int, ...] = (), torn: tuple[int, ...] = (), start: int = 0) -> pd.DataFrame:
    """n bars, bar k opening at t(start + k). Bar k: open 100 + k, close open + 1, high open + 2, low open - 1, volume
    10 + k. A `flat` row has open = high = low = close = 100 + k and volume 0. A `torn` row has its high at open - 5,
    below its low (open - 1), so the engine would refuse it, and it keeps its volume."""
    k = np.arange(n, dtype=np.int64)
    open_ = 100.0 + k
    close = open_ + 1.0
    high = open_ + 2.0
    low = open_ - 1.0
    volume = 10.0 + k
    for row in flat:
        open_[row] = high[row] = low[row] = close[row] = 100.0 + row
        volume[row] = 0.0
    for row in torn:
        high[row] = open_[row] - 5.0
    return pd.DataFrame(
        {
            "openTime": T0 + (start + k) * STEP,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * 100.0,
            "trades": np.full(n, 5, dtype=np.int64),
            "takerBuyVolume": volume / 2.0,
        }
    )


def make_doc(by_coin: dict[str, dict[str, list[Any]]] | None = None) -> dict[str, Any]:
    per_coin: dict[str, dict[str, list[Any]]] = {coin: {reason: [] for reason in TYPED_REASONS} for coin in TYPED_COINS}
    for coin, reasons in (by_coin or {}).items():
        per_coin[coin].update(reasons)
    return {"coins": list(TYPED_COINS), "marking": TYPED_MARKING, "perCoin": per_coin, "schema": TYPED_SCHEMA}


def write_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bytes, name: str = "list.json") -> Path:
    """Write the bytes and patch the module's hash name to their sha256, so the reader accepts them."""
    path = tmp_path / name
    path.write_bytes(data)
    monkeypatch.setattr(sh1_frames, "TREATED_MISSING_SHA256", hashlib.sha256(data).hexdigest())
    return path


def write_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    doc: dict[str, Any],
    *,
    sort_keys: bool = True,
    name: str = "list.json",
) -> Path:
    """The file as `checks/sh1_stage0._compact_json_text` writes the real one (sorted keys, compact), or unsorted."""
    text = json.dumps(doc, sort_keys=sort_keys, separators=(",", ":")) + "\n"
    return write_bytes(tmp_path, monkeypatch, text.encode("utf-8"), name)


def listing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by_coin: dict[str, dict[str, list[int]]]) -> Any:
    return read_treated_missing(write_list(tmp_path, monkeypatch, make_doc(by_coin)))


# Test 1 and 2: the list file


def test_1_read_treated_missing_reads_both_key_orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # BTCUSDT: flat at bars 3 and 5, known defect hour at bars 5 and 7, differs at bar 9. Bar 5 carries two reasons,
    # so the union is the sorted unique set {3, 5, 7, 9}.
    by_coin = {
        "BTCUSDT": {
            "flatZeroVolume": [t(3), t(5)],
            "knownDefectHour": [t(5), t(7)],
            "hourDiffers": [t(9)],
        }
    }
    doc = make_doc(by_coin)
    sorted_path = write_list(tmp_path, monkeypatch, doc, name="sorted.json")
    sorted_hash = hashlib.sha256(sorted_path.read_bytes()).hexdigest()
    # The same document with the coins and reasons in the order of COINS and REASONS (not alphabetical).
    ordered_path = write_list(tmp_path, monkeypatch, doc, sort_keys=False, name="ordered.json")
    ordered_hash = hashlib.sha256(ordered_path.read_bytes()).hexdigest()
    assert sorted_path.read_bytes() != ordered_path.read_bytes()

    for path, digest in ((sorted_path, sorted_hash), (ordered_path, ordered_hash)):
        monkeypatch.setattr(sh1_frames, "TREATED_MISSING_SHA256", digest)
        missing = read_treated_missing(path)
        assert missing.sha256 == digest
        assert isinstance(missing.per_coin, types.MappingProxyType)
        assert tuple(missing.per_coin) == TYPED_COINS
        for coin in TYPED_COINS:
            assert isinstance(missing.per_coin[coin], types.MappingProxyType)
            assert tuple(missing.per_coin[coin]) == TYPED_REASONS
            for reason in TYPED_REASONS:
                array = missing.per_coin[coin][reason]
                assert array.dtype == np.int64
                assert array.flags.writeable is False
                assert array.tolist() == doc["perCoin"][coin][reason]
        union = missing.union("BTCUSDT")
        assert union.dtype == np.int64
        assert union.tolist() == [t(3), t(5), t(7), t(9)]
        assert missing.union("ETHUSDT").tolist() == []
        with pytest.raises(FramesError):
            missing.union("XYZUSDT")


def _set(coin: str, reason: str, values: Any) -> Callable[[dict[str, Any]], None]:
    def mutate(doc: dict[str, Any]) -> None:
        doc["perCoin"][coin][reason] = values

    return mutate


def _del_top(key: str) -> Callable[[dict[str, Any]], None]:
    def mutate(doc: dict[str, Any]) -> None:
        del doc[key]

    return mutate


def _put_top(key: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def mutate(doc: dict[str, Any]) -> None:
        doc[key] = value

    return mutate


def _del_coin(doc: dict[str, Any]) -> None:
    del doc["perCoin"]["LINKUSDT"]


def _extra_coin(doc: dict[str, Any]) -> None:
    doc["perCoin"]["XYZUSDT"] = {reason: [] for reason in TYPED_REASONS}


def _del_reason(doc: dict[str, Any]) -> None:
    del doc["perCoin"]["BTCUSDT"]["badRange"]


def _extra_reason(doc: dict[str, Any]) -> None:
    doc["perCoin"]["BTCUSDT"]["other"] = []


REFUSED_DOCS = {
    "extra_top_key": _put_top("extra", 1),
    "missing_top_key": _del_top("marking"),
    "schema": _put_top("schema", "other-schema"),
    "marking": _put_top("marking", "another marking"),
    "coins_in_another_order": _put_top("coins", list(reversed(TYPED_COINS))),
    "coins_with_one_missing": _put_top("coins", list(TYPED_COINS[:-1])),
    "coin_missing_in_percoin": _del_coin,
    "coin_extra_in_percoin": _extra_coin,
    "reason_missing": _del_reason,
    "reason_extra": _extra_reason,
    "reason_not_a_list": _set("BTCUSDT", "badRange", 5),
    "float_time": _set("BTCUSDT", "flatZeroVolume", [1.5]),
    "bool_time": _set("BTCUSDT", "flatZeroVolume", [True]),
    "string_time": _set("BTCUSDT", "flatZeroVolume", ["a"]),
    "repeated_time": _set("BTCUSDT", "flatZeroVolume", [t(1), t(1)]),
    "decreasing_pair": _set("BTCUSDT", "flatZeroVolume", [t(2), t(1)]),
    "time_off_the_grid": _set("BTCUSDT", "flatZeroVolume", [t(1) + 1]),
    "time_at_the_end": _set("BTCUSDT", "flatZeroVolume", [EXPLORE_END_MS]),
}


@pytest.mark.parametrize("case", list(REFUSED_DOCS))
def test_2_a_refusals_of_the_list_content(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = make_doc({"BTCUSDT": {"flatZeroVolume": [t(1), t(2)]}})
    REFUSED_DOCS[case](doc)
    path = write_list(tmp_path, monkeypatch, doc)
    with pytest.raises(FramesError):
        read_treated_missing(path)


def test_2_b_another_hash_is_refused_with_both_hashes_in_the_message(tmp_path: Path) -> None:
    # The module's real constant is not patched, so any file the test writes has another hash.
    path = tmp_path / "list.json"
    data = (json.dumps(make_doc(), sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    path.write_bytes(data)
    with pytest.raises(FramesError) as info:
        read_treated_missing(path)
    message = str(info.value)
    assert hashlib.sha256(data).hexdigest() in message
    assert sh1_frames.TREATED_MISSING_SHA256 in message
    assert "perCoin" not in message


def test_2_c_not_json_not_an_object_and_a_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, data in (("text.json", b"this is not json\n"), ("array.json", b"[1,2]\n"), ("bytes.json", b"\xff\xfe\n")):
        path = write_bytes(tmp_path, monkeypatch, data, name)
        with pytest.raises(FramesError):
            read_treated_missing(path)
    with pytest.raises(FramesError):
        read_treated_missing(tmp_path / "absent.json")
    with pytest.raises(FramesError):
        read_treated_missing(5)  # type: ignore[arg-type]


def test_3_the_constants_are_the_typed_text() -> None:
    assert sh1_frames.TREATED_MISSING_SHA256 == TYPED_HASH
    assert sh1_frames.DATASET_5M == "um-5m"
    assert sh1_frames.STEP_MS == 300000
    assert sh1_frames.TREATED_MISSING_SCHEMA == TYPED_SCHEMA
    assert sh1_frames.REASONS == TYPED_REASONS
    assert sh1_frames.COINS == TYPED_COINS
    assert sh1_frames.MARKING == TYPED_MARKING
    assert issubclass(FramesError, ValueError)


# Test 4 to 7: the frame of a coin


def test_4_prepare_frame_on_a_hand_frame_with_two_reasons_on_one_bar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 12 bars, bar k opens at t(k). Bar 4 is flat with zero volume. Bar 6 is listed as a known defect hour. Bars 4 and 8
    # are listed as hourDiffers, so bar 4 carries two reasons. Removed rows: {4, 6, 8}, so 3 rows, each once.
    # Left: bars 0 1 2 3 5 7 9 10 11 (9 rows). Missing steps between the first and the last open: 4, 6 and 8, so 3.
    # dropped: flatZeroVolume 1, badRange 0, knownDefectHour 1, hourDiffers 2.
    raw = bar_frame(12, flat=(4,))
    raw.attrs["dropped_rows"] = 0
    raw.attrs["sealed_rows"] = 0
    before = raw.copy()
    missing = listing(
        tmp_path,
        monkeypatch,
        {
            "BTCUSDT": {
                "flatZeroVolume": [t(4)],
                "knownDefectHour": [t(6)],
                "hourDiffers": [t(4), t(8)],
            }
        },
    )
    coin = prepare_frame("BTCUSDT", raw, missing)
    assert coin.symbol == "BTCUSDT"
    assert coin.frame["openTime"].tolist() == [t(k) for k in (0, 1, 2, 3, 5, 7, 9, 10, 11)]
    assert dict(coin.dropped) == {"flatZeroVolume": 1, "badRange": 0, "knownDefectHour": 1, "hourDiffers": 2}
    assert tuple(coin.dropped) == TYPED_REASONS
    assert coin.dropped_rows == 3
    assert coin.raw_rows == 12
    assert coin.cut_rows == 0
    assert coin.missing_steps == 3
    assert coin.first_open == t(0)
    assert coin.last_open == t(11)
    assert list(coin.frame.columns) == list(BAR_COLUMNS)
    assert coin.frame["openTime"].dtype == np.int64
    for column in BAR_COLUMNS:
        assert coin.frame[column].dtype == raw[column].dtype
    assert coin.frame["trades"].dtype == np.int64
    assert isinstance(coin.frame.index, pd.RangeIndex)
    assert coin.frame.index.tolist() == list(range(9))
    assert coin.frame.attrs == {}
    # The input is unchanged, attrs included.
    pd.testing.assert_frame_equal(raw, before, check_exact=True)
    assert raw.attrs == {"dropped_rows": 0, "sealed_rows": 0}


@pytest.mark.parametrize("row", [0, 11])
def test_4_b_a_listed_first_or_last_bar_is_refused(row: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Step 6a: the drop must leave the first and the last open time of the frame as they were.
    raw = bar_frame(12, flat=(row,))
    missing = listing(tmp_path, monkeypatch, {"BTCUSDT": {"flatZeroVolume": [t(row)]}})
    with pytest.raises(FramesError):
        prepare_frame("BTCUSDT", raw, missing)


def _refused_message(raw: pd.DataFrame, missing: Any) -> str:
    with pytest.raises(FramesError) as info:
        prepare_frame("BTCUSDT", raw, missing)
    return str(info.value)


def test_5_the_tie_to_stage_0_names_the_coin_and_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = {
        # A flat bar (bar 4) that the list does not hold: listed 0, found 1.
        "flatZeroVolume": (bar_frame(12, flat=(4,)), {}),
        # A listed flat time (bar 3) whose bar is not flat: listed 1, found 0.
        "flatZeroVolume ": (bar_frame(12), {"flatZeroVolume": [t(3)]}),
        # A listed known-defect time that the frame does not hold (bar 50).
        "knownDefectHour": (bar_frame(12), {"knownDefectHour": [t(50)]}),
        # A listed hourDiffers time that the frame does not hold (bar 50).
        "hourDiffers": (bar_frame(12), {"hourDiffers": [t(50)]}),
        # A bad-range bar (bar 5, high below low, volume kept) that the list does not hold.
        "badRange": (bar_frame(12, torn=(5,)), {}),
        # A listed badRange time (bar 3) whose bar is sound.
        "badRange ": (bar_frame(12), {"badRange": [t(3)]}),
    }
    for reason, (raw, listed) in cases.items():
        missing = listing(tmp_path, monkeypatch, {"BTCUSDT": listed})
        message = _refused_message(raw, missing)
        assert "BTCUSDT" in message
        assert reason.strip() in message
        for value in raw["openTime"].tolist():
            assert str(value) not in message
        assert str(t(50)) not in message
        assert str(t(3)) not in message


def test_6_a_listed_bad_range_bar_is_dropped_and_a_flat_bar_is_classed_flat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Bar 5 is torn (high 105 - 5 = 100 below low 104) and has volume, so it is bad range, not flat: listed under
    # badRange it is dropped and the 11 other bars pass.
    missing = listing(tmp_path, monkeypatch, {"BTCUSDT": {"badRange": [t(5)]}})
    coin = prepare_frame("BTCUSDT", bar_frame(12, torn=(5,)), missing)
    assert t(5) not in coin.frame["openTime"].tolist()
    assert len(coin.frame) == 11
    assert dict(coin.dropped)["badRange"] == 1
    assert coin.dropped_rows == 1

    # Bar 4 has every price at -1 and volume 0: the engine would refuse it, but Stage 0 classes it flat (the bad-range
    # count is made on the rows that are not flat), so it is listed under flatZeroVolume only.
    negative = bar_frame(12)
    for column in ("open", "high", "low", "close"):
        negative.loc[4, column] = -1.0
    negative.loc[4, "volume"] = 0.0
    flat_only = listing(tmp_path, monkeypatch, {"BTCUSDT": {"flatZeroVolume": [t(4)]}})
    coin = prepare_frame("BTCUSDT", negative, flat_only)
    assert len(coin.frame) == 11
    assert dict(coin.dropped)["flatZeroVolume"] == 1
    assert dict(coin.dropped)["badRange"] == 0
    both = listing(tmp_path, monkeypatch, {"BTCUSDT": {"flatZeroVolume": [t(4)], "badRange": [t(4)]}})
    with pytest.raises(FramesError):
        prepare_frame("BTCUSDT", negative, both)


def test_7_a_the_cut_removes_the_bars_that_close_after_the_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Bar k opens at E - 3 * STEP + k * STEP (E is the end of exploration). It closes at or before E when
    # k + 1 - 3 <= 0, so k <= 2: bars 0 1 2 stay and bars 3 4 5 are cut (3 rows). Bar 4 is flat but cut, so it needs no
    # listing. This hand frame is the one that does not start at T0.
    raw = bar_frame(6, flat=(4,))
    raw["openTime"] = EXPLORE_END_MS - 3 * STEP + np.arange(6, dtype=np.int64) * STEP
    missing = listing(tmp_path, monkeypatch, {})
    coin = prepare_frame("BTCUSDT", raw, missing)
    assert coin.cut_rows == 3
    assert coin.raw_rows == 6
    assert coin.frame["openTime"].tolist() == [
        EXPLORE_END_MS - 3 * STEP,
        EXPLORE_END_MS - 2 * STEP,
        EXPLORE_END_MS - STEP,
    ]
    assert coin.first_open == EXPLORE_END_MS - 3 * STEP
    assert coin.last_open == EXPLORE_END_MS - STEP
    assert coin.dropped_rows == 0
    assert coin.missing_steps == 0


def _repeated() -> pd.DataFrame:
    frame = bar_frame(5)
    frame.loc[2, "openTime"] = frame.loc[1, "openTime"]
    return frame


def _decreasing() -> pd.DataFrame:
    frame = bar_frame(5)
    frame.loc[1, "openTime"], frame.loc[2, "openTime"] = frame.loc[2, "openTime"], frame.loc[1, "openTime"]
    return frame


def _off_grid() -> pd.DataFrame:
    frame = bar_frame(5)
    frame.loc[2, "openTime"] += 1
    return frame


def _float_time() -> pd.DataFrame:
    frame = bar_frame(5)
    frame["openTime"] = frame["openTime"].astype(np.float64)
    return frame


def _all_cut() -> pd.DataFrame:
    frame = bar_frame(5)
    frame["openTime"] = EXPLORE_END_MS + np.arange(5, dtype=np.int64) * STEP
    return frame


REFUSED_FRAMES: dict[str, tuple[str, Callable[[], pd.DataFrame]]] = {
    "unknown_symbol": ("XYZUSDT", lambda: bar_frame(5)),
    "missing_column": ("BTCUSDT", lambda: bar_frame(5).drop(columns=["takerBuyVolume"])),
    "float_open_time": ("BTCUSDT", _float_time),
    "empty_frame": ("BTCUSDT", lambda: bar_frame(5).iloc[0:0]),
    "repeated_open_time": ("BTCUSDT", _repeated),
    "decreasing_pair": ("BTCUSDT", _decreasing),
    "off_the_grid": ("BTCUSDT", _off_grid),
    "one_row_left": ("BTCUSDT", lambda: bar_frame(1)),
    "nothing_before_the_end": ("BTCUSDT", _all_cut),
}


@pytest.mark.parametrize("case", list(REFUSED_FRAMES))
def test_7_b_refusals_of_steps_1_3_and_7(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    symbol, build = REFUSED_FRAMES[case]
    missing = listing(tmp_path, monkeypatch, {})
    with pytest.raises(FramesError):
        prepare_frame(symbol, build(), missing)


def test_7_c_a_frame_or_a_list_of_the_wrong_type_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = listing(tmp_path, monkeypatch, {})
    with pytest.raises(FramesError):
        prepare_frame("BTCUSDT", [1, 2, 3], missing)  # type: ignore[arg-type]
    with pytest.raises(FramesError):
        prepare_frame("BTCUSDT", bar_frame(5), object())  # type: ignore[arg-type]


# Test 8: from a pull


def _stub_pull(files: dict[str, tuple[tuple[str, str], ...]], dataset: str = "um-5m") -> Any:
    return types.SimpleNamespace(dataset=dataset, files=files)


def _all_files() -> dict[str, tuple[tuple[str, str], ...]]:
    return {coin: (("2024-12", "key"),) for coin in TYPED_COINS}


def _patch_load_bars(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def fake(pull: Any, symbol: str) -> pd.DataFrame:
        calls.append(symbol)
        return bar_frame(12, flat=(4,))

    monkeypatch.setattr(sh1_frames.pulls, "load_bars", fake)
    return calls


def test_8_load_coin_frame_refuses_before_it_reads_and_loads_the_ten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _patch_load_bars(monkeypatch)
    missing = listing(tmp_path, monkeypatch, {coin: {"flatZeroVolume": [t(4)]} for coin in TYPED_COINS})

    # A symbol outside the ten is refused first, also on a pull of another dataset (the message shows which check).
    with pytest.raises(FramesError, match="not one of the ten"):
        load_coin_frame(_stub_pull(_all_files()), missing, "XYZUSDT")
    with pytest.raises(FramesError, match="not one of the ten"):
        load_coin_frame(_stub_pull(_all_files(), dataset="um-1h"), missing, "XYZUSDT")
    # A pull of another dataset is refused before load_bars is called.
    with pytest.raises(FramesError):
        load_coin_frame(_stub_pull(_all_files(), dataset="um-1h"), missing, "BTCUSDT")
    # A symbol that the pull does not hold.
    without_btc = {coin: files for coin, files in _all_files().items() if coin != "BTCUSDT"}
    with pytest.raises(FramesError):
        load_coin_frame(_stub_pull(without_btc), missing, "BTCUSDT")
    # A period that starts at or after the end of the sandbox's history: 2026-11 starts at HISTORY_END_MS exactly.
    late = {**_all_files(), "BTCUSDT": (("2024-12", "a"), ("2026-11", "b"))}
    with pytest.raises(FramesError) as info:
        load_coin_frame(_stub_pull(late), missing, "BTCUSDT")
    assert "2026" not in str(info.value)
    assert "2024" not in str(info.value)
    assert HISTORY_END_MS == 1_793_491_200_000
    # Gate 87, note 2: a pull without a file list, an entry that is not a pair and a period that is not text.
    with pytest.raises(FramesError, match="no file list"):
        load_coin_frame(types.SimpleNamespace(dataset="um-5m"), missing, "BTCUSDT")
    for bad_entry in (("2024-12",), ("2024-12", "a", "b"), 7):
        with pytest.raises(FramesError, match="wrong shape"):
            load_coin_frame(_stub_pull({**_all_files(), "BTCUSDT": (bad_entry,)}), missing, "BTCUSDT")
    with pytest.raises(FramesError, match="wrong shape"):
        load_coin_frame(_stub_pull({**_all_files(), "BTCUSDT": ((202412, "a"),)}), missing, "BTCUSDT")
    assert calls == []

    # A period inside the sealed span (2025-03) is not a late period: load_bars leaves its file unopened itself.
    sealed = {**_all_files(), "BTCUSDT": (("2024-12", "a"), ("2025-03", "b"))}
    got = load_coin_frame(_stub_pull(sealed), missing, "BTCUSDT")
    assert calls == ["BTCUSDT"]
    expected = prepare_frame("BTCUSDT", bar_frame(12, flat=(4,)), missing)
    pd.testing.assert_frame_equal(got.frame, expected.frame, check_exact=True)
    assert got.symbol == expected.symbol
    assert got.raw_rows == expected.raw_rows == 12
    assert dict(got.dropped) == dict(expected.dropped)
    assert got.dropped_rows == expected.dropped_rows == 1
    assert (got.first_open, got.last_open) == (expected.first_open, expected.last_open)

    def broken(pull: Any, symbol: str) -> pd.DataFrame:
        raise zipfile.BadZipFile("not a zip")

    with monkeypatch.context() as patch:
        patch.setattr(sh1_frames.pulls, "load_bars", broken)
        with pytest.raises(FramesError, match="cannot be loaded"):
            load_coin_frame(_stub_pull(_all_files()), missing, "BTCUSDT")

    calls.clear()
    frames = load_frames(_stub_pull(_all_files()), missing)
    assert list(frames) == list(TYPED_COINS)
    assert calls == list(TYPED_COINS)
    assert all(frames[coin].dropped_rows == 1 for coin in TYPED_COINS)


# Test 9: the counts


def _walk(value: Any) -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            assert isinstance(key, str)
            _walk(inner)
    else:
        assert not isinstance(value, float)
        assert not isinstance(value, bool)
        assert isinstance(value, int) or (isinstance(value, str) and ISO.fullmatch(value) is not None)


def test_9_counts_of_two_hand_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # BTCUSDT is the 12-bar frame of test 4: raw 12, cut 0, dropped 3 (flat 1, known 1, differs 2), rows 9, 3 missing
    # steps, first open 2020-01-01T00:00:00Z, last open t(11) = T0 + 11 * 5 min = 00:55:00.
    # ETHUSDT: 6 bars, bar 2 torn and listed under badRange: raw 6, dropped 1 (bad 1), rows 5, 1 missing step, last
    # open t(5) = 00:25:00.
    # Pooled: raw 18, cut 0, dropped rows 4, rows 14, missing steps 4, dropped flat 1, bad 1, known 1, differs 2.
    missing = listing(
        tmp_path,
        monkeypatch,
        {
            "BTCUSDT": {"flatZeroVolume": [t(4)], "knownDefectHour": [t(6)], "hourDiffers": [t(4), t(8)]},
            "ETHUSDT": {"badRange": [t(2)]},
        },
    )
    btc = prepare_frame("BTCUSDT", bar_frame(12, flat=(4,)), missing)
    eth = prepare_frame("ETHUSDT", bar_frame(6, torn=(2,)), missing)
    report = counts_of({"ETHUSDT": eth, "BTCUSDT": btc})
    assert list(report["perCoin"]) == ["ETHUSDT", "BTCUSDT"]  # type: ignore[call-overload]
    assert report["perCoin"]["BTCUSDT"] == {  # type: ignore[call-overload]
        "rawRows": 12,
        "cutRows": 0,
        "droppedRows": 3,
        "rows": 9,
        "missingSteps": 3,
        "dropped": {"flatZeroVolume": 1, "badRange": 0, "knownDefectHour": 1, "hourDiffers": 2},
        "firstOpen": "2020-01-01T00:00:00Z",
        "lastOpen": "2020-01-01T00:55:00Z",
    }
    assert report["perCoin"]["ETHUSDT"] == {  # type: ignore[call-overload]
        "rawRows": 6,
        "cutRows": 0,
        "droppedRows": 1,
        "rows": 5,
        "missingSteps": 1,
        "dropped": {"flatZeroVolume": 0, "badRange": 1, "knownDefectHour": 0, "hourDiffers": 0},
        "firstOpen": "2020-01-01T00:00:00Z",
        "lastOpen": "2020-01-01T00:25:00Z",
    }
    assert report["pooled"] == {
        "rawRows": 18,
        "cutRows": 0,
        "droppedRows": 4,
        "rows": 14,
        "missingSteps": 4,
        "dropped": {"flatZeroVolume": 1, "badRange": 1, "knownDefectHour": 1, "hourDiffers": 2},
    }
    _walk(report)


# Test 10: the source of the module


def _docstring_nodes(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.add(id(first.value))
    return found


def test_10_source_of_sh1_frames() -> None:
    path = Path(sh1_frames.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = _docstring_nodes(tree)
    reader = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "read_treated_missing")
    inside_reader = {id(inner) for inner in ast.walk(reader)}
    reads = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, int) and not isinstance(node.value, bool):
                assert abs(node.value) < 10_000, node.value
            if isinstance(node.value, str) and id(node) not in docstrings:
                assert "2025" not in node.value and "2026" not in node.value, node.value
        if isinstance(node, ast.Name):
            assert node.id not in ("random", "default_rng")
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("random", "default_rng")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] + [getattr(node, "module", None) or ""]
            assert "random" not in names
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in ("open", "read_bytes"):
                reads += 1
                assert id(node) in inside_reader
    assert reads == 1
    assert sh1_frames.__doc__ is not None
    assert "SANDBOX, exploration, no claim" in sh1_frames.__doc__
