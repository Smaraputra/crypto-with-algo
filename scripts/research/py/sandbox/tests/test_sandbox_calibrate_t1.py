"""Tests for sandbox.calibrate_t1, the design, per-panel compute, shards and merge of the calibration of study T1.

Everything is synthetic and small: the panels are `DAYS` days long (a documented constant of this file, patched into
the module's `PANEL_DAYS`, which the registered design never changes) and the draws are `DRAWS` per null. The seeds
here are none of the registered one: an autouse fixture makes any call of `compute_panel` with the registered seed
raise, so no test can run the registered calibration.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import calibrate_t1, calibrate_t1_lines, calibrate_x1, surrogates, t1_declaration, t1_synth
from sandbox.bars import DAY_MS, resample
from sandbox.calibrate_t1 import CalibrationError, Part
from sandbox.studies import t1_time_series as study

REGISTERED_SEED = 20_261_222
TEST_SEED = 4_242_017
DAYS = 40
DRAWS = 3
COMMIT = "a" * 40

# The table of "Calibration before the run", written here independently of the module: entry to its exits.
SPEC_TABLE = {
    "ma10-50": ("t10", "tr2"),
    "ma50-200": ("sig", "s2tp4"),
    "don20": ("s2sig", "tr4"),
    "don100": ("t40", "sig"),
    "tsm30": ("s2tp4",),
    "tsm90": ("tr2",),
    "zs20-2": ("t10", "s2t40"),
    "zs50-3": ("sig", "s2tp4"),
    "rsi14-20": ("s2sig",),
    "rsi14-30": ("tr4",),
}
SPEC_EIGHT = {
    ("ma10-50", "t10"),
    ("ma50-200", "s2tp4"),
    ("don20", "tr4"),
    ("don100", "t40"),
    ("tsm90", "tr2"),
    ("zs20-2", "s2t40"),
    ("zs50-3", "sig"),
    ("rsi14-20", "s2sig"),
}

_REAL_COMPUTE = calibrate_t1.compute_panel


class RegisteredRunBlocked(AssertionError):
    """A test reached a panel of the registered design."""


@pytest.fixture(autouse=True)
def _block_the_registered_design(monkeypatch: pytest.MonkeyPatch) -> None:
    def guard(design_: Any, kind: int, panel: int, *, registered: bool = False) -> Any:
        if registered or design_["seed"] == REGISTERED_SEED:
            raise RegisteredRunBlocked("a test reached a panel of the registered design")
        return _REAL_COMPUTE(design_, kind, panel, registered=False)

    monkeypatch.setattr(calibrate_t1, "compute_panel", guard)


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(calibrate_t1, "PANEL_DAYS", DAYS)
    return DAYS


def _revision(tmp_path: Path, sha: str = COMMIT, name: str = "REVISION") -> Path:
    path = tmp_path / name
    path.write_text(sha + "\n", encoding="utf-8")
    return path


def _part(timeframes: tuple[str, ...] = ("1d",), cells: str = "8", panels: tuple[int, int, int] = (4, 0, 0)) -> Part:
    return Part(timeframes, cells, panels)


def _run(
    tmp_path: Path,
    folder: str,
    part: Part,
    count: int,
    *,
    seed: int = TEST_SEED,
    draws: int = DRAWS,
    shards: tuple[int, ...] | None = None,
) -> Path:
    out = tmp_path / folder
    revision = _revision(tmp_path)
    for index in range(count) if shards is None else shards:
        calibrate_t1.run_trial(part, out, seed, index, count, draws=draws, revision_file=revision)
    return out


# 1. Constants, cells, the part


def test_the_constants_of_the_registered_design() -> None:
    assert calibrate_t1.CALIBRATION_SEED == REGISTERED_SEED == t1_declaration.CALIBRATION_SEED
    assert calibrate_t1.REGISTERED_DRAWS == 100
    assert calibrate_t1.PANEL_DAYS == 1_500
    assert calibrate_t1.KINDS == (0, 1, 2)
    assert calibrate_t1.NULL_CODES == {"block": 0, "sign": 1}
    assert calibrate_t1.TIMEFRAME_ORDER == ("1d", "4h", "1h")
    assert study.TIMEFRAME_CODES == {"1h": 0, "4h": 1, "1d": 2}
    assert (calibrate_t1.SIZE, calibrate_t1.DELAY) == ("f", 0)
    d = calibrate_t1.design(_part())
    assert d["seed"] == REGISTERED_SEED and d["draws"] == 100 and d["panelDays"] == 1_500
    assert d["blockBars"] == {"1h": 24, "4h": 6, "1d": 5}
    assert d["streams"] == {
        "draw": "default_rng([seed, kind code, timeframe code, panel, null code, draw])",
        "panel": "default_rng([seed, kind code, panel])",
    }
    assert d["costs"] == {symbol: study.cost_of(symbol) for symbol in t1_synth.SIGNAL_COINS}
    assert len(d["costs"]) == 10 and d["surrogateFrom"] == 1 and d["funding"] == "none" and d["baseline"] is False
    assert d["lines"]["tailChecks"] == 288 and d["lines"]["offsetChecks"] == 144
    assert d["lines"]["shiftFor1_5x"] == 0.156 and d["lines"]["alpha"] == 0.05
    assert d["codeDigest"] == calibrate_x1.code_digest()


def test_the_sixteen_cells_and_the_eight_match_the_specification() -> None:
    sixteen = [(entry, exit_id) for entry, exits in SPEC_TABLE.items() for exit_id in exits]
    assert len(sixteen) == 16
    assert list(calibrate_t1.CELLS_16) == sixteen
    assert len(calibrate_t1.CELLS_8) == 8 and set(calibrate_t1.CELLS_8) == SPEC_EIGHT
    assert SPEC_EIGHT <= set(sixteen)
    assert {exit_id for _, exit_id in calibrate_t1.CELLS_8} == set(t1_declaration.EXITS)
    assert {exit_id for _, exit_id in calibrate_t1.CELLS_16} == set(t1_declaration.EXITS)
    families = dict(t1_declaration.ENTRIES)
    assert {families[entry] for entry, _ in calibrate_t1.CELLS_8} == {"trend", "mean_reversion"}
    assert calibrate_t1.CELL_SETS == {"16": calibrate_t1.CELLS_16, "8": calibrate_t1.CELLS_8}


def test_every_cell_is_a_real_line_id_of_the_declaration() -> None:
    real = {t1_declaration.cell_id(cell): cell for cell in t1_declaration.trial_lines()}
    for cell_set in ("16", "8"):
        for timeframe in calibrate_t1.TIMEFRAME_ORDER:
            part = Part((timeframe,), cell_set, (1, 0, 0))
            ids = part.cell_ids(timeframe)
            assert len(ids) == len(set(ids)) == len(part.pairs)
            for text, cell in zip(ids, part.cells(timeframe), strict=True):
                assert text in real and real[text] == cell
                assert t1_declaration.parse_cell_id(text) == cell
                assert (cell.size, cell.delay, cell.timeframe) == ("f", 0, timeframe)


def test_a_part_is_validated() -> None:
    with pytest.raises(CalibrationError):
        Part((), "16", (1, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1h", "1d"), "16", (1, 0, 0))  # not in the canonical order
    with pytest.raises(CalibrationError):
        Part(("1d", "1d"), "16", (1, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1w",), "16", (1, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "12", (1, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "16", (0, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "16", (1, -1, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "16", (1, 0))  # type: ignore[arg-type]
    assert calibrate_t1.parse_timeframes("4h,1d") == ("1d", "4h")
    assert calibrate_t1.parse_timeframes("1h") == ("1h",)
    for bad in ("", "1d,1d", "1w", "1d,,"):
        with pytest.raises(CalibrationError):
            calibrate_t1.parse_timeframes(bad)
    assert calibrate_t1.parse_kind_panels("1000,1000,300") == (1_000, 1_000, 300)
    for bad in ("1,2", "1,2,3,4", "01,2,3", "a,b,c", "-1,2,3"):
        with pytest.raises(CalibrationError):
            calibrate_t1.parse_kind_panels(bad)
    assert Part.from_mapping(_part(("1d", "4h"), "16", (3, 2, 1)).as_mapping()) == _part(("1d", "4h"), "16", (3, 2, 1))
    with pytest.raises(CalibrationError):
        Part.from_mapping({"timeframes": ["1d"]})


def test_the_setting_rule_and_the_streams_of_a_panel(small: int, monkeypatch: pytest.MonkeyPatch) -> None:
    assert [calibrate_t1.setting_of(k) for k in range(4)] == [1, 2, 1, 2]
    seen: list[tuple[int, float]] = []
    real_make = t1_synth.make_panel

    def spy(rng: np.random.Generator, kind: int, setting: int, days: int = 1_500, coins: int = 10) -> Any:
        seen.append((setting, float(copy.deepcopy(rng).random())))
        assert days == DAYS and coins == 10
        return real_make(rng, kind, setting, days=days, coins=coins)

    monkeypatch.setattr(t1_synth, "make_panel", spy)
    des = calibrate_t1.design(_part(panels=(0, 4, 0)), TEST_SEED, DRAWS)
    for panel in range(4):
        calibrate_t1.compute_panel(des, 1, panel)
    assert [setting for setting, _ in seen] == [1, 2, 1, 2]
    # The panel stream is [seed, kind, panel], and the setting is not in it.
    expected = [float(np.random.default_rng([TEST_SEED, 1, panel]).random()) for panel in range(4)]
    assert [value for _, value in seen] == expected and len(set(expected)) == 4


# 2. The design hash


def _hash(part: Part | None = None, seed: int = TEST_SEED, draws: int = DRAWS) -> str:
    return calibrate_t1.design_hash(_part() if part is None else part, seed, draws)


def test_the_design_hash_is_stable_and_follows_the_arguments() -> None:
    base = _hash()
    assert base == _hash() and len(base) == 64
    assert (
        base
        == hashlib.sha256(
            calibrate_t1.canonical_json(calibrate_t1.design(_part(), TEST_SEED, DRAWS)).encode()
        ).hexdigest()
    )
    assert _hash(seed=TEST_SEED + 1) != base
    assert _hash(draws=DRAWS + 1) != base
    # The part: timeframes, cells and the panels of each kind.
    assert _hash(_part(("1d", "4h"))) != base
    assert _hash(_part(("4h",))) != base
    assert _hash(_part(cells="16")) != base
    for panels in ((5, 0, 0), (4, 1, 0), (4, 0, 1), (0, 4, 0)):
        assert _hash(_part(panels=panels)) != base
    assert calibrate_t1.design_hash(_part()) != base


def test_the_design_hash_changes_with_each_constant(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _hash()

    def moved(owner: Any, name: str, value: Any) -> str:
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, value)
            return _hash()

    assert moved(calibrate_t1, "PANEL_DAYS", 1_501) != base
    assert moved(calibrate_t1_lines, "TAIL_CHECKS", 289) != base
    assert moved(calibrate_t1_lines, "OFFSET_CHECKS", 145) != base
    assert moved(calibrate_t1_lines, "ALPHA", 0.04) != base
    assert moved(calibrate_t1_lines, "SHIFT_FOR_1_5X", 0.157) != base
    assert moved(calibrate_t1_lines, "TOLERANCE_FACTOR", 1.6) != base
    assert moved(calibrate_t1_lines, "SCORE_VARIANCE_SPEC", 0.986) != base
    assert moved(calibrate_t1_lines, "LEVELS", (0.01, 0.06)) != base
    assert moved(surrogates, "BLOCK_BARS", {**surrogates.BLOCK_BARS, "1d": 6}) != base
    assert moved(surrogates, "BLOCK_BARS", {**surrogates.BLOCK_BARS, "1h": 25}) != base
    assert moved(study, "cost_of", lambda symbol: 0.001) != base
    assert moved(study, "TIMEFRAME_CODES", {"1h": 0, "4h": 2, "1d": 1}) != base
    assert moved(calibrate_t1, "_synth_source_sha256", lambda: "0" * 64) != base
    assert moved(calibrate_t1, "code_digest", lambda: "0" * 64) != base
    assert moved(calibrate_t1, "CELLS_16", calibrate_t1.CELLS_16[::-1]) != base
    # Every numeric constant of the generator moves the hash, but the five that the design does not hold as such: the
    # default days and coins (the design holds `PANEL_DAYS` and the coin list) and three constants imported from
    # `bars` (the code digest covers them).
    unused = {"DEFAULT_DAYS", "DEFAULT_COINS", "HOUR_MS", "DAY_MS", "INTERVAL_MS"}
    checked = 0
    for name, value in vars(t1_synth).items():
        if not name.isupper() or name in unused:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, dict)):
            continue
        if isinstance(value, dict):
            changed: Any = {**value, 1: value[1] + 1}
        elif isinstance(value, int):
            changed = value + 1
        else:
            changed = value * 1.5 + 0.01
        assert moved(t1_synth, name, changed) != base, name
        checked += 1
    assert checked >= 20


def test_the_design_holds_the_generators_constants_and_the_source_hash() -> None:
    d = calibrate_t1.design(_part(), TEST_SEED, DRAWS)
    assert d["synthSourceSha256"] == hashlib.sha256(Path(t1_synth.__file__).read_bytes()).hexdigest()
    s = d["synth"]
    assert s["halfLifeBars"] == {"1": 240, "2": 120}
    assert s["signalCoins"] == list(t1_synth.SIGNAL_COINS) and s["kindCodes"] == [0, 1, 2]
    assert s["sigmaH"] == t1_synth.SIGMA_H and s["jumpProb"] == t1_synth.JUMP_PROB
    assert d["part"] == {"timeframes": ["1d"], "cellSet": "8", "panels": [4, 0, 0]}
    assert d["partCellIds"]["1d"] == list(_part().cell_ids("1d"))


# 3. One panel


def test_the_4h_and_1d_panels_are_the_resample_of_the_1h_panel(small: int, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, dict[str, pd.DataFrame]] = {}
    real_score = calibrate_t1._score

    def spy(bars: Any, timeframe: str, cells: Any) -> Any:
        seen.setdefault(timeframe, dict(bars))
        return real_score(bars, timeframe, cells)

    monkeypatch.setattr(calibrate_t1, "_score", spy)
    part = Part(("1d", "4h", "1h"), "8", (0, 0, 2))
    des = calibrate_t1.design(part, TEST_SEED, 1)
    calibrate_t1.compute_panel(des, 2, 1)  # panel 1 uses setting 2
    panel_1h = t1_synth.make_panel(np.random.default_rng([TEST_SEED, 2, 1]), 2, 2, days=DAYS, coins=10)
    assert list(seen) == ["1d", "4h", "1h"]
    for timeframe in ("1d", "4h", "1h"):
        assert list(seen[timeframe]) == list(t1_synth.SIGNAL_COINS)
        for symbol, frame in panel_1h.items():
            expected = frame if timeframe == "1h" else resample(frame, "1h", timeframe)[0]
            pd.testing.assert_frame_equal(seen[timeframe][symbol], expected)
    assert len(seen["1d"]["BTCUSDT"]) == DAYS and len(seen["4h"]["BTCUSDT"]) == 6 * DAYS


def test_a_draw_is_the_study_scored_on_an_independently_derived_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    days = 150  # long enough for the 50-bar average, the channels and the z-scores of the cells to trade
    monkeypatch.setattr(calibrate_t1, "PANEL_DAYS", days)
    kind, panel, draw, timeframe = 1, 3, 2, "1d"
    des = calibrate_t1.design(_part(("1d",), "16", (0, 4, 0)), TEST_SEED, DRAWS)
    record = _REAL_COMPUTE(des, kind, panel)[timeframe]
    # An independent derivation: the panel of setting 2 (panel 3 is odd) from [seed, kind, panel] and the draws from
    # [seed, kind, timeframe code, panel, null code, draw], the timeframe code of 1d being 2.
    panel_1h = t1_synth.make_panel(np.random.default_rng([TEST_SEED, kind, panel]), kind, 2, days=days, coins=10)
    bars = {symbol: resample(frame, "1h", timeframe)[0] for symbol, frame in panel_1h.items()}
    costs = {symbol: study.cost_of(symbol) for symbol in bars}
    cells = [t1_declaration.parse_cell_id(text) for text in record.cell_ids]

    def figures(frames: dict[str, pd.DataFrame]) -> list[float]:
        scored = study.score_real(frames, timeframe, costs, None, lines=cells, baseline=False)
        return [scored[text].figure for text in record.cell_ids]

    assert list(record.real) == figures(bars)
    block_rng = np.random.default_rng([TEST_SEED, kind, 2, panel, 0, draw])
    block, _ = surrogates.joint_surrogates(dict(bars), DAY_MS, 5, block_rng)
    assert list(record.block[:, draw]) == figures({symbol: block[symbol] for symbol in bars})
    sign_rng = np.random.default_rng([TEST_SEED, kind, 2, panel, 1, draw])
    signed = surrogates.joint_sign_surrogates(dict(bars), DAY_MS, sign_rng)
    assert list(record.sign[:, draw]) == figures({symbol: signed[symbol] for symbol in bars})
    # The two nulls differ, the draws differ, and the same call twice gives the same record.
    assert record.real_trades.sum() > 0 and np.abs(record.real).sum() > 0
    assert not np.array_equal(record.block[:, draw], record.sign[:, draw])
    assert not np.array_equal(record.block[:, 0], record.block[:, 1])
    again = _REAL_COMPUTE(des, kind, panel)[timeframe]
    for name in ("real", "block", "sign", "real_trades", "block_trades", "sign_trades", "skipped"):
        assert getattr(again, name).tobytes() == getattr(record, name).tobytes()
    assert record.real.dtype == record.block.dtype == record.sign.dtype == np.float64


def test_the_draw_function_is_tied_to_the_studys(small: int) -> None:
    panel_1h = t1_synth.make_panel(np.random.default_rng([TEST_SEED, 0, 0]), 0, 1, days=DAYS, coins=10)
    for timeframe in ("1d", "4h", "1h"):
        bars = t1_synth.panels_for(panel_1h)[timeframe]
        for null, study_null in (("block", study.NULL_NAME), ("sign", study.SIGN_NULL_NAME)):
            seed = 777 if null == "block" else 888
            rng = np.random.default_rng(study.draw_stream(seed, timeframe, 5))
            mine, share = calibrate_t1.draw_frames(bars, timeframe, null, rng)
            task = study.DrawTask(timeframe, study_null, 5)
            theirs, their_share = study.surrogate_frames(bars, task, 777, 888)
            assert list(mine) == list(bars) and share == their_share
            for symbol in bars:
                pd.testing.assert_frame_equal(mine[symbol], theirs[symbol])
    with pytest.raises(ValueError):
        calibrate_t1.draw_frames(bars, "1h", "other", np.random.default_rng(1))


def test_a_cell_with_no_trade_has_the_figure_zero_and_a_trade_count_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibrate_t1, "PANEL_DAYS", 60)
    des = calibrate_t1.design(_part(("1d",), "16", (2, 0, 0)), TEST_SEED, DRAWS)
    record = _REAL_COMPUTE(des, 0, 0)["1d"]
    # The slow average of `ma50-200` needs 200 bars and the panel has 60 days, so those two cells cannot trade.
    idle = [j for j, text in enumerate(record.cell_ids) if "ma50-200" in text]
    assert len(idle) == 2
    for j in idle:
        assert record.real[j] == 0.0 and record.real_trades[j] == 0
        assert (record.block[j] == 0.0).all() and (record.sign[j] == 0.0).all()
        assert record.block_trades[j] == 0.0 and record.sign_trades[j] == 0.0
    assert record.real_trades.dtype == np.int64 and (record.real_trades >= 0).all()
    assert (record.skipped == 0.0).all() and record.skipped.shape == (10,)


def test_the_registered_seed_is_refused_by_compute_panel_without_the_flag() -> None:
    des = calibrate_t1.design(_part())
    with pytest.raises(CalibrationError, match="registered mode only"):
        _REAL_COMPUTE(des, 0, 0)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_t1.compute_panel(des, 0, 0, registered=True)
    other = calibrate_t1.design(_part(), TEST_SEED, DRAWS)
    with pytest.raises(ValueError, match="kind"):
        _REAL_COMPUTE(other, 3, 0)
    with pytest.raises(ValueError, match="panel"):
        _REAL_COMPUTE(other, 0, -1)


# 4. Shards and merge


def _arrays(folder: Path, prefix: str = calibrate_t1.FILE_PREFIX) -> dict[str, np.ndarray]:
    with np.load(folder / f"{prefix}merged.npz") as data:
        return {name: np.asarray(data[name]) for name in data.files}


def test_one_shard_equals_two_shards_merged_bit_for_bit(small: int, tmp_path: Path) -> None:
    part = _part(("1d", "4h"), "8", (3, 1, 0))
    one = _run(tmp_path, "one", part, 1)
    two = _run(tmp_path, "two", part, 2)
    calibrate_t1.merge(one)
    calibrate_t1.merge(two)
    a, b = _arrays(one), _arrays(two)
    assert sorted(a) == sorted(b) and len(a) == 2 * 2 * len(calibrate_t1.FILE_ARRAYS)
    for name in a:
        assert a[name].tobytes() == b[name].tobytes() and a[name].shape == b[name].shape, name
    assert a["k0_1d_panels"].tolist() == [0, 1, 2] and a["k1_4h_panels"].tolist() == [0]
    assert a["k0_1d_block"].shape == (3, 8, DRAWS) and a["k0_4h_real"].shape == (3, 8)
    assert "k2_1d_real" not in a  # kind 2 has no panels in this part
    ja = json.loads((one / "notregistered-merged.json").read_text())
    jb = json.loads((two / "notregistered-merged.json").read_text())
    for key in ("designHash", "commit", "seed", "draws", "part", "codeDigest", "environment", "cellIds", "banner"):
        assert ja[key] == jb[key]
    assert ja["designHash"] == calibrate_t1.design_hash(part, TEST_SEED, DRAWS)
    assert ja["registered"] is False and "NOT REGISTERED" in ja["banner"]
    assert ja["cellIds"]["4h"] == list(part.cell_ids("4h")) and ja["coins"] == list(t1_synth.SIGNAL_COINS)
    assert ja["design"] == calibrate_t1.design(part, TEST_SEED, DRAWS)
    # The sha256 line per file.
    for folder in (one, two):
        lines = (folder / "notregistered-SHA256SUMS").read_text().splitlines()
        assert [line.split("  ")[1] for line in lines] == ["notregistered-merged.npz", "notregistered-merged.json"]
        for line in lines:
            sha, name = line.split("  ")
            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == sha


def test_the_provenance_of_a_shard(small: int, tmp_path: Path) -> None:
    part = _part(("1d",), "8", (3, 0, 0))
    out = _run(tmp_path, "run", part, 2)
    names = sorted(p.name for p in out.iterdir())
    assert names == [
        "notregistered-shard-0-of-2-k0-1d.npz",
        "notregistered-shard-0-of-2.json",
        "notregistered-shard-1-of-2-k0-1d.npz",
        "notregistered-shard-1-of-2.json",
    ]
    record = json.loads((out / "notregistered-shard-1-of-2.json").read_text())
    assert record["registered"] is False and "NOT REGISTERED" in record["banner"]
    assert (record["seed"], record["draws"], record["shard"], record["of"], record["commit"]) == (
        TEST_SEED,
        DRAWS,
        1,
        2,
        COMMIT,
    )
    assert record["designHash"] == calibrate_t1.design_hash(part, TEST_SEED, DRAWS)
    assert record["codeDigest"] == calibrate_x1.code_digest() and record["part"] == part.as_mapping()
    assert {"numpy", "pandas"} <= set(record["environment"])
    assert record["panelsByKind"] == {"0": [1]}
    assert list(record["files"]) == ["notregistered-shard-1-of-2-k0-1d.npz"]


def test_more_shards_than_panels_write_an_empty_file_and_merge(small: int, tmp_path: Path) -> None:
    part = _part(("1d",), "8", (1, 0, 0))
    out = _run(tmp_path, "run", part, 2)
    with np.load(out / "notregistered-shard-1-of-2-k0-1d.npz") as data:
        assert data["real"].shape == (0, 8) and data["block"].shape == (0, 8, DRAWS) and data["panels"].shape == (0,)
    record = calibrate_t1.merge(out)
    assert record["kinds"] == [0]
    assert _arrays(out)["k0_1d_panels"].tolist() == [0]


def _tamper_json(folder: Path, name: str, change: Any) -> None:
    path = folder / name
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")


def _tamper_npz(folder: Path, shard: str, npz: str, change: Any) -> None:
    path = folder / npz
    with np.load(path) as data:
        arrays = {name: np.asarray(data[name]) for name in data.files}
    change(arrays)
    np.savez(path, **arrays)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    _tamper_json(folder, shard, lambda d: d["files"].__setitem__(npz, sha))


@pytest.fixture(scope="module")
def _two_shards_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two shards of a small run, made once and copied for each test that tampers with them."""
    root = tmp_path_factory.mktemp("template")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(calibrate_t1, "PANEL_DAYS", DAYS)
        _run(root, "run", _part(("1d",), "8", (4, 0, 0)), 2)
    return root / "run"


@pytest.fixture
def two_shards(small: int, tmp_path: Path, _two_shards_template: Path) -> tuple[Path, Part, Path]:
    _revision(tmp_path)
    out = tmp_path / "run"
    shutil.copytree(_two_shards_template, out)
    return out, _part(("1d",), "8", (4, 0, 0)), tmp_path


S1_JSON = "notregistered-shard-1-of-2.json"
S1_NPZ = "notregistered-shard-1-of-2-k0-1d.npz"


def test_merge_refuses_a_missing_shard(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    (out / S1_JSON).unlink()
    with pytest.raises(CalibrationError, match="missing shards"):
        calibrate_t1.merge(out)
    empty = out.parent / "empty"
    empty.mkdir()
    with pytest.raises(CalibrationError, match="no shard"):
        calibrate_t1.merge(empty)


@pytest.mark.parametrize("key", ["designHash", "commit", "seed", "draws", "codeDigest", "banner", "format"])
def test_merge_refuses_shards_that_differ_in_a_provenance_field(two_shards: tuple[Path, Part, Path], key: str) -> None:
    out, _, _ = two_shards
    other = {
        "designHash": "b" * 64,
        "commit": "b" * 40,
        "seed": TEST_SEED + 1,
        "draws": DRAWS + 1,
        "codeDigest": "b" * 64,
        "banner": "another",
        "format": 99,
    }[key]
    _tamper_json(out, S1_JSON, lambda d: d.__setitem__(key, other))
    with pytest.raises(CalibrationError):
        calibrate_t1.merge(out)


def test_merge_refuses_a_shard_of_another_part(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, root = two_shards
    other = _run(root, "other", _part(("1d",), "8", (6, 0, 0)), 2, shards=(1,))
    shutil.copy(other / S1_JSON, out / S1_JSON)
    shutil.copy(other / S1_NPZ, out / S1_NPZ)
    with pytest.raises(CalibrationError, match="differs from shard 0 in part"):
        calibrate_t1.merge(out)
    # A shard of another timeframe set is refused the same way.
    third = _run(root, "third", _part(("4h",), "8", (4, 0, 0)), 2, shards=(1,))
    shutil.copy(third / S1_JSON, out / S1_JSON)
    with pytest.raises(CalibrationError, match="differs from shard 0 in part"):
        calibrate_t1.merge(out)


def test_merge_refuses_another_environment(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_json(out, S1_JSON, lambda d: d["environment"].__setitem__("numpy", "0.0.1"))
    with pytest.raises(CalibrationError, match="environment"):
        calibrate_t1.merge(out)


def test_merge_refuses_a_design_or_code_that_is_not_this_codes(
    two_shards: tuple[Path, Part, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    out, _, _ = two_shards
    monkeypatch.setattr(calibrate_t1, "code_digest", lambda: "c" * 64)
    with pytest.raises(CalibrationError, match="design hash"):
        calibrate_t1.merge(out)


def test_merge_refuses_a_panel_that_is_missing_or_twice(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("panels", np.array([1, 1], dtype=np.int64)))
    with pytest.raises(CalibrationError, match="does not hold exactly its panels"):
        calibrate_t1.merge(out)


def test_merge_refuses_a_data_file_that_does_not_match_its_record(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    raw = bytearray((out / S1_NPZ).read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    (out / S1_NPZ).write_bytes(bytes(raw))
    with pytest.raises(CalibrationError, match="does not match its record"):
        calibrate_t1.merge(out)


def test_merge_refuses_a_value_that_is_not_finite_or_not_a_count(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards

    def nan(a: dict[str, np.ndarray]) -> None:
        a["real"] = a["real"].copy()
        a["real"][0, 0] = np.nan

    _tamper_npz(out, S1_JSON, S1_NPZ, nan)
    with pytest.raises(CalibrationError, match="not finite"):
        calibrate_t1.merge(out)

    def negative(a: dict[str, np.ndarray]) -> None:
        a["real"] = np.nan_to_num(a["real"])
        a["real_trades"] = a["real_trades"] - 10_000

    _tamper_npz(out, S1_JSON, S1_NPZ, negative)
    with pytest.raises(CalibrationError, match="negative trade count"):
        calibrate_t1.merge(out)


def test_merge_refuses_a_wrong_shape_or_dtype_or_a_foreign_array(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("block", a["block"][:, :, :2]))
    with pytest.raises(CalibrationError, match="wrong shape"):
        calibrate_t1.merge(out)
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("block", np.zeros((2, 8, DRAWS), dtype=np.float32)))
    with pytest.raises(CalibrationError, match="wrong dtype"):
        calibrate_t1.merge(out)
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("extra", np.zeros(1)))
    with pytest.raises(CalibrationError, match="does not hold the arrays"):
        calibrate_t1.merge(out)


def test_merge_refuses_a_record_that_names_other_files_or_other_panels(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_json(out, S1_JSON, lambda d: d["files"].__setitem__("other.npz", "0" * 64))
    with pytest.raises(CalibrationError, match="exactly the data files"):
        calibrate_t1.merge(out)


def test_merge_refuses_a_file_name_of_the_other_mode_and_a_noncanonical_name(
    two_shards: tuple[Path, Part, Path],
) -> None:
    out, _, _ = two_shards
    (out / S1_JSON).rename(out / "shard-1-of-2.json")
    with pytest.raises(CalibrationError, match="mixes registered and NOT REGISTERED|other mode"):
        calibrate_t1.merge(out)
    (out / "shard-1-of-2.json").rename(out / S1_JSON)
    (out / "notregistered-shard-01-of-2.json").write_text("{}")
    with pytest.raises(CalibrationError, match="not a canonical shard file name"):
        calibrate_t1.merge(out)


def test_merge_does_not_overwrite_and_a_shard_is_not_rerun(two_shards: tuple[Path, Part, Path]) -> None:
    out, part, root = two_shards
    revision = root / "REVISION"
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_t1.run_trial(part, out, TEST_SEED, 0, 2, draws=DRAWS, revision_file=revision)
    # A crashed shard (data files, no JSON) is also refused: it is removed by hand and rerun from its start.
    (out / S1_JSON).unlink()
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_t1.run_trial(part, out, TEST_SEED, 1, 2, draws=DRAWS, revision_file=revision)
    (out / S1_NPZ).unlink()
    calibrate_t1.run_trial(part, out, TEST_SEED, 1, 2, draws=DRAWS, revision_file=revision)
    calibrate_t1.merge(out)
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_t1.merge(out)
    with pytest.raises(CalibrationError, match="merged result exists"):
        calibrate_t1.run_trial(part, out, TEST_SEED, 0, 2, draws=DRAWS, revision_file=revision)


def test_a_shard_of_another_run_is_refused_in_the_same_folder(two_shards: tuple[Path, Part, Path]) -> None:
    out, part, root = two_shards
    (out / S1_JSON).unlink()
    (out / S1_NPZ).unlink()
    revision = root / "REVISION"
    for seed, draws, rev in (
        (TEST_SEED + 1, DRAWS, revision),
        (TEST_SEED, DRAWS + 1, revision),
        (TEST_SEED, DRAWS, _revision(root, "b" * 40, "REVISION2")),
    ):
        with pytest.raises(CalibrationError, match="another run"):
            calibrate_t1.run_trial(part, out, seed, 1, 2, draws=draws, revision_file=rev)
    with pytest.raises(CalibrationError, match="another run"):
        calibrate_t1.run_trial(_part(("1d", "4h")), out, TEST_SEED, 1, 2, draws=DRAWS, revision_file=revision)


def test_a_trial_run_with_the_registered_seed_or_a_bad_shard_is_refused(tmp_path: Path) -> None:
    revision = _revision(tmp_path)
    with pytest.raises(CalibrationError, match="not a trial seed"):
        calibrate_t1.run_trial(_part(), tmp_path / "x", REGISTERED_SEED, revision_file=revision)
    with pytest.raises(CalibrationError, match="--shard"):
        calibrate_t1.run_trial(_part(), tmp_path / "x", TEST_SEED, 2, 2, revision_file=revision)
    assert not (tmp_path / "x").exists()
    with pytest.raises(calibrate_t1.RunnerError):
        calibrate_t1.run_trial(_part(), tmp_path / "x", TEST_SEED, revision_file=tmp_path / "missing")
    assert not (tmp_path / "x").exists()


def test_the_copies_of_the_atomic_writes_behave_as_calibrate_x1s(tmp_path: Path) -> None:
    for module, label in ((calibrate_x1, "x1"), (calibrate_t1, "t1")):
        folder = tmp_path / label
        folder.mkdir()
        target = folder / "final.bin"
        module._write_bytes_atomic(target, b"payload")
        assert target.read_bytes() == b"payload" and sorted(p.name for p in folder.iterdir()) == ["final.bin"]
        with pytest.raises(CalibrationError, match="already exists"):
            module._write_bytes_atomic(target, b"other")
        assert target.read_bytes() == b"payload" and sorted(p.name for p in folder.iterdir()) == ["final.bin"]


# 5. The command line and the registered mode


def _argv(out: Path, *extra: str, shard: str = "0/1") -> list[str]:
    return [
        "compute",
        "--timeframes",
        "1d",
        "--cells",
        "8",
        "--kind-panels",
        "2,0,0",
        "--shard",
        shard,
        "--out",
        str(out),
        *extra,
    ]


def test_the_registered_mode_refuses_without_the_exact_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    revision = _revision(tmp_path)
    monkeypatch.setattr(calibrate_t1, "REVISION_FILE", revision)
    part = _part(panels=(2, 0, 0))
    good_hash = calibrate_t1.design_hash(part)
    called: list[Any] = []
    monkeypatch.setattr(calibrate_t1, "_run_shard", lambda *a, **k: called.append(a) or tmp_path / "stub.json")
    out = tmp_path / "reg"
    cases: list[tuple[list[str], str]] = [
        ([], "--commit and --design-hash"),
        (["--commit", COMMIT], "--commit and --design-hash"),
        (["--design-hash", good_hash], "--commit and --design-hash"),
        (["--commit", "b" * 40, "--design-hash", good_hash], "not the commit"),
        (["--commit", COMMIT, "--design-hash", "0" * 64], "not the design hash"),
        (["--commit", "abc", "--design-hash", good_hash], "40 lowercase hex"),
        (["--commit", COMMIT, "--design-hash", "XYZ"], "64 lowercase hex"),
        (["--commit", COMMIT, "--design-hash", good_hash, "--draws", "5"], "no --draws"),
        (["--commit", COMMIT, "--design-hash", good_hash, "--revision-file", str(revision)], "no --revision-file"),
        (["--seed", str(REGISTERED_SEED), "--commit", COMMIT], "--commit and --design-hash"),
    ]
    for extra, message in cases:
        assert calibrate_t1.main(_argv(out, *extra)) == 2, extra
        assert message in capsys.readouterr().err, extra
    # A design hash of another part is refused too.
    other_hash = calibrate_t1.design_hash(_part(panels=(3, 0, 0)))
    assert calibrate_t1.main(_argv(out, "--commit", COMMIT, "--design-hash", other_hash)) == 2
    # Without a REVISION file the registered mode cannot name a commit.
    monkeypatch.setattr(calibrate_t1, "REVISION_FILE", tmp_path / "absent")
    assert calibrate_t1.main(_argv(out, "--commit", COMMIT, "--design-hash", good_hash)) == 2
    assert "not named" in capsys.readouterr().err.splitlines()[-1]
    assert called == [] and not out.exists()
    # The exact arguments pass the checks. The shard itself is a stub here: no test computes a registered panel.
    monkeypatch.setattr(calibrate_t1, "REVISION_FILE", revision)
    assert calibrate_t1.main(_argv(out, "--commit", COMMIT, "--design-hash", good_hash, shard="1/3")) == 0
    assert len(called) == 1
    path, registered, seed, got_part, draws, index, count, commit = called[0]
    assert (path, registered, seed, got_part, draws, index, count, commit) == (
        out,
        True,
        REGISTERED_SEED,
        part,
        100,
        1,
        3,
        COMMIT,
    )
    assert "shard written" in capsys.readouterr().out


def test_a_trial_seed_marks_the_run_and_refuses_the_registered_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    called: list[Any] = []
    monkeypatch.setattr(calibrate_t1, "_run_shard", lambda *a, **k: called.append(a) or tmp_path / "stub.json")
    revision = _revision(tmp_path)
    out = tmp_path / "trial"
    argv = _argv(out, "--seed", str(TEST_SEED), "--draws", "7", "--revision-file", str(revision))
    assert calibrate_t1.main(argv) == 0
    assert called[0][1:] == (False, TEST_SEED, _part(panels=(2, 0, 0)), 7, 0, 1, COMMIT)
    assert calibrate_t1.main([*argv, "--commit", COMMIT]) == 2
    assert "belong to the registered mode" in capsys.readouterr().err


def test_the_design_command_prints_the_hash_and_computes_nothing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("nothing is computed by the design command")

    monkeypatch.setattr(calibrate_t1, "_run_shard", boom)
    argv = ["design", "--timeframes", "4h,1d", "--cells", "16", "--kind-panels", "1000,1000,300"]
    assert calibrate_t1.main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    part = Part(("1d", "4h"), "16", (1_000, 1_000, 300))
    assert lines[0] == f"design hash: {calibrate_t1.design_hash(part)}"
    assert json.loads(lines[1]) == calibrate_t1.design(part)
    assert calibrate_t1.main([*argv, "--draws", "5"]) == 2
    assert "another seed" in capsys.readouterr().err
    assert calibrate_t1.main([*argv, "--seed", str(TEST_SEED), "--draws", "5"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"design hash: {calibrate_t1.design_hash(part, TEST_SEED, 5)}"


def test_the_part_arguments_are_alternatives_and_required(capsys: pytest.CaptureFixture[str]) -> None:
    base = ["design", "--timeframes", "1d", "--cells", "8"]
    assert calibrate_t1.main(base) == 2
    assert "needs --kind-panels" in capsys.readouterr().err
    assert calibrate_t1.main([*base, "--panels", "3", "--kind-panels", "1,2,3"]) == 2
    assert "alternatives" in capsys.readouterr().err
    assert calibrate_t1.main([*base, "--panels", "0"]) == 2
    assert calibrate_t1.main([*base, "--panels", "3"]) == 0
    assert calibrate_t1.design_hash(Part(("1d",), "8", (3, 3, 3))) in capsys.readouterr().out


def test_a_trial_command_line_run_writes_and_merges(
    small: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    revision = _revision(tmp_path)
    out = tmp_path / "cli"
    for shard in ("0/2", "1/2"):
        argv = _argv(out, "--seed", str(TEST_SEED), "--draws", "2", "--revision-file", str(revision), shard=shard)
        assert calibrate_t1.main(argv) == 0
    assert calibrate_t1.main(["merge", "--out", str(out)]) == 0
    assert "notregistered-merged.npz" in capsys.readouterr().out
    assert _arrays(out)["k0_1d_block"].shape == (2, 8, 2)
