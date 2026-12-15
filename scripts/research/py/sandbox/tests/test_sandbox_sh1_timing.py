"""Tests for sandbox.sh1_timing, the timing command of study SH1 (brief 57f).

Every test runs on two coins (BTCUSDT and DOGEUSDT, so that a scaled late start is covered), a panel of 30 days and
four trial lines: a time stop at both delays, a trailing stop and a flow entry. `SHIFT_COUNT` is 5 and `DRAWS` 3. No
real pull is read, and no test reads a file of real bars. Tests draw only with `numpy.random.default_rng` and an
integer literal of 45,700 to 45,799, and an autouse fixture replaces every reserved seed of `sh1_declaration` and the
study's `CASE_SEED` by a seed of that range.
"""

from __future__ import annotations

import ast
import contextlib
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from sandbox import (
    EXPLORE_END_MS,
    pulls,
    scan,
    scan_t1,
    sh1_declaration,
    sh1_frames,
    sh1_scoring,
    sh1_timing,
    t1_bars,
)
from sandbox.bars import BAR_COLUMNS, DAY_MS
from sandbox.studies import sh1_short_holds, t1_time_series

t = sh1_timing
STEP = sh1_scoring.STEP_MS
EIGHT_HOURS = 8 * 3_600_000
TWO = ("BTCUSDT", "DOGEUSDT")
# One time stop at both delays, one dynamic exit (a trailing stop) and one flow entry.
LINES = (
    "sh1-tsm12-t3-5m-f-d0",
    "sh1-tsm12-t3-5m-f-d1",
    "sh1-don12-tr2-5m-f-d1",
    "sh1-tb1c-t12-5m-f-d0",
)
BASELINE = sh1_declaration.BASELINE_ID
# The reserved seeds as they are when this file is imported, before the autouse fixture replaces them.
RESERVED = (
    sh1_declaration.REGISTERED_NULL_SEED,
    sh1_declaration.SIGN_NULL_SEED,
    sh1_declaration.SHIFT_VIEW_SEED,
    sh1_declaration.CAUSAL_CASES_SEED,
    sh1_declaration.TIMING_SEED,
)
REAL_COUNTS = {
    "BTCUSDT": 526_176,
    "ETHUSDT": 526_176,
    "XRPUSDT": 524_636,
    "LINKUSDT": 521_472,
    "ADAUSDT": 517_440,
    "BNBUSDT": 514_560,
    "DOGEUSDT": 471_060,
    "DOTUSDT": 458_700,
    "SOLUSDT": 452_076,
    "AVAXUSDT": 449_484,
}
SENTINEL = 0.123456789
COUNT_KEYS = ("trades", "longTrades", "shortTrades", "openAtEnd", "droppedEntries")
BIG_CAP = "1000000"
ARGUMENTS = ("--cap-gib", BIG_CAP, "--days", "30")


def patch_seeds(mp: pytest.MonkeyPatch) -> None:
    """Every reserved seed of the declaration and the study's own `CASE_SEED`, replaced by a seed of the range."""
    mp.setattr(sh1_declaration, "REGISTERED_NULL_SEED", 45_701)
    mp.setattr(sh1_declaration, "SIGN_NULL_SEED", 45_702)
    mp.setattr(sh1_declaration, "SHIFT_VIEW_SEED", 45_703)
    mp.setattr(sh1_declaration, "CAUSAL_CASES_SEED", 45_704)
    mp.setattr(sh1_declaration, "TIMING_SEED", 45_705)
    mp.setattr(sh1_short_holds, "CASE_SEED", 45_706)


def patch_small(mp: pytest.MonkeyPatch) -> None:
    """Two coins, four lines, five offsets and three draws."""
    mp.setattr(sh1_short_holds, "COINS", TWO)
    mp.setattr(sh1_short_holds, "TRIAL_LINES", LINES)
    mp.setattr(sh1_short_holds, "SHIFT_COUNT", 5)
    mp.setattr(sh1_short_holds, "DRAWS", 3)


@pytest.fixture(autouse=True)
def seeds_of_the_range(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_seeds(monkeypatch)


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_small(monkeypatch)


@dataclass
class Ran:
    code: int
    text: str
    out: Path

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()


@pytest.fixture(scope="module")
def ran(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Ran]:
    """One whole run of the command on the small panel, kept for several tests (the patches are undone after it)."""
    mp = pytest.MonkeyPatch()
    try:
        patch_seeds(mp)
        patch_small(mp)
        mp.setattr(t, "HOURS_LIMIT", 1e12)
        mp.setattr(t, "PROGRESS_EVERY", 2)
        out = tmp_path_factory.mktemp("sh1_timing") / "out"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = t.main(["--out", str(out), *ARGUMENTS])
        yield Ran(code=code, text=buffer.getvalue(), out=out)
    finally:
        mp.undo()


def fail_if_called(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("this function must not be called")


def run_lines(out: Path, cap_gib: float = 1_000_000.0) -> tuple[int, list[str]]:
    """The command's run on the small panel, its lines kept."""
    lines: list[str] = []
    code = t.run_timing(out, 30, cap_gib, lines.append)
    return code, lines


def stops(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("STOP")]


def scaled_start(symbol: str, days: int) -> int:
    distance = (t.TIMING_FIRST_OPENS[symbol] - t.TIMING_START_MS) // STEP
    return round(distance * days / 1827)


# 1. The synthetic panel


def test_the_bar_counts_of_the_real_panel_come_from_the_first_opens_without_building_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sh1_short_holds, "COINS", t1_time_series.SIGNAL_COINS)
    monkeypatch.setattr(t, "_simulate", fail_if_called)

    counts = t.timing_bar_counts(1827)

    assert counts == REAL_COUNTS
    assert list(counts) == list(t1_time_series.SIGNAL_COINS)
    assert sum(counts.values()) == 4_961_780
    assert t.REAL_BARS == 4_961_780 - 993


def test_the_first_opens_are_on_the_grid_and_the_panel_ends_where_exploration_ends() -> None:
    for first in t.TIMING_FIRST_OPENS.values():
        assert (first - t.TIMING_START_MS) % STEP == 0
        assert first >= t.TIMING_START_MS
    assert t.TIMING_START_MS + t.TIMING_DAYS * DAY_MS == EXPLORE_END_MS
    last_open = EXPLORE_END_MS - STEP
    frame = pd.DataFrame(
        {name: np.ones(3) for name in BAR_COLUMNS} | {"openTime": last_open - STEP * np.arange(2, -1, -1)}
    )
    assert int(frame["openTime"].iloc[-1]) + STEP == EXPLORE_END_MS
    sh1_scoring._check_bars("X", frame)


def test_the_frames_of_30_days_have_the_grid_the_ranges_the_flow_and_the_drops(small: None) -> None:
    market = t.timing_market(30)
    counts = t.timing_bar_counts(30)
    end = t.TIMING_START_MS + 30 * DAY_MS

    assert list(market) == list(TWO)
    assert counts == {symbol: 30 * 288 - scaled_start(symbol, 30) for symbol in TWO}
    assert scaled_start("DOGEUSDT", 30) > 0
    for symbol, coin in market.items():
        frame = coin.frame.frame
        times = frame["openTime"].to_numpy(dtype=np.int64)
        first = t.TIMING_START_MS + scaled_start(symbol, 30) * STEP
        assert list(frame.columns) == list(BAR_COLUMNS)
        assert frame["openTime"].dtype == np.int64
        assert (times % STEP == 0).all()
        assert (np.diff(times) > 0).all()
        assert times[0] == first
        assert times[-1] + STEP == end
        assert len(frame) == counts[symbol] - t.DROPPED_BARS
        assert (times[-1] - times[0]) // STEP + 1 - len(times) == t.DROPPED_BARS
        assert coin.frame.missing_steps == t.DROPPED_BARS
        assert (frame["high"] >= np.maximum(frame["open"], frame["close"])).all()
        assert (frame["low"] <= np.minimum(frame["open"], frame["close"])).all()
        assert (frame["takerBuyVolume"] > 0).all()
        assert (frame["takerBuyVolume"] < frame["volume"]).all()
        assert (frame["quoteVolume"] == frame["volume"] * frame["close"]).all()
        assert (frame["trades"] == 100.0).all()
        funding = coin.funding
        assert list(funding.columns) == list(t1_bars.FUNDING_COLUMNS)
        settled = funding["time"].to_numpy(dtype=np.int64)
        assert (settled % EIGHT_HOURS == 0).all()
        assert np.isin(settled, times).all()
        assert len(settled) == int((times % EIGHT_HOURS == 0).sum())
        assert (funding["intervalHours"] == 8.0).all()


def test_the_same_seed_gives_the_same_frames_and_another_seed_of_the_range_gives_other_frames(
    small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = t.timing_market(30)
    again = t.timing_market(30)
    for symbol in TWO:
        pd.testing.assert_frame_equal(first[symbol].frame.frame, again[symbol].frame.frame)
        pd.testing.assert_frame_equal(first[symbol].funding, again[symbol].funding)

    monkeypatch.setattr(sh1_declaration, "TIMING_SEED", 45_707)
    other = t.timing_market(30)

    for symbol in TWO:
        assert not np.array_equal(first[symbol].frame.frame["close"], other[symbol].frame.frame["close"])
        assert not np.array_equal(first[symbol].funding["rate"], other[symbol].funding["rate"])


def test_the_panel_refuses_a_coin_it_has_no_first_open_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sh1_short_holds, "COINS", ("BTCUSDT", "NOTACOIN"))

    with pytest.raises(ValueError, match="NOTACOIN"):
        t.timing_bar_counts(30)


def test_a_category_is_by_the_exit_of_the_line() -> None:
    assert t.category_of("sh1-tsm12-t3-5m-f-d0") == t.CATEGORY_TIME
    assert t.category_of("sh1-tb1c-t48-5m-f-d1") == t.CATEGORY_TIME
    assert t.category_of("sh1-don12-tr2-5m-f-d1") == t.CATEGORY_DYNAMIC
    assert t.category_of("sh1-zs48-2-s2sig-5m-f-d0") == t.CATEGORY_DYNAMIC
    assert t.category_of(BASELINE) == t.CATEGORY_BASELINE


# 2. The projection


def test_the_projection_by_hand() -> None:
    draw_core, serial, hours = t.projection(3.0, 5.0, 100.0, 50.0, 2.0, 200, 6)

    assert draw_core == pytest.approx(3200.0)
    assert serial == pytest.approx(300.0)
    assert hours == pytest.approx(833.3333333333334 / 3600.0)
    assert hours == pytest.approx(0.2314814814814815)


# 3. The arguments


def test_days_outside_the_floor_and_the_end_of_the_panel_are_refused_before_anything_is_built(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(t, "timing_market", fail_if_called)
    for days in ("1828", "7"):
        out = tmp_path / f"o{days}"

        assert t.main(["--out", str(out), "--cap-gib", "1", "--days", days]) == 2

        assert "--days must be" in capsys.readouterr().err
        assert not out.exists()


def test_a_folder_that_holds_a_file_and_a_file_are_refused_before_anything_is_built(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(t, "timing_market", fail_if_called)
    folder = tmp_path / "held"
    folder.mkdir()
    (folder / "keep").write_text("x", encoding="utf-8")
    file = tmp_path / "file"
    file.write_text("x", encoding="utf-8")

    for out in (folder, file):
        assert t.main(["--out", str(out), *ARGUMENTS]) == 2
        assert "empty folder" in capsys.readouterr().err

    assert (folder / "keep").read_text(encoding="utf-8") == "x"
    assert file.read_text(encoding="utf-8") == "x"


@pytest.mark.parametrize("cap", ["0", "-1", "nan", "inf"])
def test_a_cap_that_is_not_a_finite_number_above_zero_is_refused_with_exit_2(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], cap: str
) -> None:
    monkeypatch.setattr(t, "timing_market", fail_if_called)

    assert t.main(["--out", str(tmp_path / "o"), "--cap-gib", cap, "--days", "30"]) == 2

    assert "--cap-gib" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_a_missing_cap_or_out_or_a_bad_number_is_an_argparse_exit_2(tmp_path: Path) -> None:
    for arguments in (
        ["--out", str(tmp_path / "o"), "--days", "30"],
        ["--cap-gib", "1"],
        ["--out", str(tmp_path / "o"), "--cap-gib", "many"],
        ["--out", str(tmp_path / "o"), "--cap-gib", "1", "--days", "x"],
    ):
        with pytest.raises(SystemExit) as raised:
            t.main(arguments)
        assert raised.value.code == 2
    assert {action.dest for action in t.build_parser()._actions} == {"help", "out", "cap_gib", "days"}
    assert t.build_parser().parse_args(["--out", "x", "--cap-gib", "2"]).days == 1827


# 4. A whole run


def test_the_run_ends_with_exit_0_and_leaves_the_folder_empty(ran: Ran) -> None:
    assert ran.code == 0
    assert ran.out.is_dir()
    assert list(ran.out.iterdir()) == []
    assert ran.lines[0] == "SANDBOX, exploration, no claim."
    assert stops(ran.lines) == []
    assert not any(line.startswith("RECHECK") for line in ran.lines)


def test_the_output_holds_every_item_of_the_measure_the_memory_and_the_projection(ran: Ran) -> None:
    text = ran.text
    for needle in (
        "panel: 2 made-up coins, 30 days",
        "factor ",
        "one draw, every trial line re-run: joint-sign-flip-keep-drift",
        "joint-sign-flip ",
        "split of one draw of ",
        "surrogate frames ",
        "time-stop lines only ",
        "dynamic lines only ",
        "upper bound of one draw",
        "real pass of 4 trial lines and the baseline",
        "`check_files` of both files",
        "time-stop lines: 3 lines",
        "dynamic lines: 1 lines",
        "baseline: 1 lines",
        "trades made in all: ",
        "the most of one line: ",
        "files: trades.parquet ",
        "daily.parquet ",
        "the line with the most trade rows is ",
        "row groups",
        "scan reader, per-bar rebuild",
        "not of the reader itself",
        "57e states the cost of anything its reader adds",
        "lower bound",
        "centered series of A6.2",
        "times factor ",
        "peak resident memory of this process (MiB): P_base ",
        "P_draw ",
        "P_all ",
        "P_all + 6 * P_draw",
        "not scaled",
        "projection of 3 draws of each null on 6 workers",
        "core-hours",
        "the whole run ",
        "real pass, time-stop lines: ",
        "real pass, dynamic lines: ",
        "real pass, baseline: ",
        "draws, time-stop lines: ",
        "draws, dynamic lines: ",
        "stands for both nulls",
        "do not slow each other",
        "the load of the real bars",
        "6 workers put 1 draws on the slowest worker",
        "projected artifacts",
        "free disk",
    ):
        assert needle in text, needle


def test_the_progress_lines_come_after_every_tenth_line_and_each_draw(ran: Ran) -> None:
    progress = [line for line in ran.lines if line.startswith("progress:")]

    assert sum(line.startswith("progress: real pass") for line in progress) == 2
    assert sum(line.startswith("progress: draw of") for line in progress) == 2
    assert sum(line.startswith("progress: split") for line in progress) == 1
    for line in progress:
        assert line.endswith(" s elapsed")


def test_the_output_holds_no_date_from_the_sealed_span(ran: Ran) -> None:
    for line in ran.lines:
        assert not re.search(r"\b(202[5-9]|20[3-9]\d)-\d{2}-\d{2}", line), line


def test_the_most_trades_of_a_line_are_named_with_its_record_id(ran: Ran) -> None:
    most = next(line for line in ran.lines if line.startswith("trades made in all"))

    assert any(f"({line})" in most for line in (*LINES, BASELINE))


# 5. No figure of a line


def test_no_figure_of_a_line_or_a_draw_reaches_the_output_even_when_every_figure_is_a_sentinel(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorded: list[float] = []
    real_draw = sh1_scoring.surrogate_draw
    real_figures = sh1_scoring.draw_figures
    real_score = sh1_scoring.score_real

    def draw(inputs: Any, registered: int, sign: int, task: Any) -> Any:
        result = real_draw(inputs, registered, sign, task)
        recorded.extend(result.figures.values())
        return replace(result, figures=dict.fromkeys(result.figures, SENTINEL))

    def figures(*args: Any, **kwargs: Any) -> Any:
        found = real_figures(*args, **kwargs)
        recorded.extend(figure for figure, _ in found.values())
        return {line: (SENTINEL, count) for line, (_, count) in found.items()}

    def score(prep: Any, lines: Any, *, offsets: Any, baseline: bool = True) -> Iterator[Any]:
        for record_id, result in real_score(prep, lines, offsets=offsets, baseline=baseline):
            recorded.extend([result.figure, result.net])
            years = tuple((row[0], row[1], *([SENTINEL] * (len(row) - 2))) for row in result.years)
            extras = {key: value if key in COUNT_KEYS else SENTINEL for key, value in result.extras.items()}
            views = dict.fromkeys(result.views, SENTINEL)
            yield record_id, replace(result, years=years, extras=extras, views=views)

    monkeypatch.setattr(sh1_scoring, "surrogate_draw", draw)
    monkeypatch.setattr(sh1_scoring, "draw_figures", figures)
    monkeypatch.setattr(sh1_scoring, "score_real", score)
    monkeypatch.setattr(t, "HOURS_LIMIT", 1e12)

    code, lines = run_lines(tmp_path / "out")

    text = "\n".join(lines)
    assert code in (0, 1)
    assert "projection of 3 draws" in text
    assert recorded
    assert any(value != 0.0 for value in recorded)
    for needle in (str(SENTINEL), "0.12345", "1.23456789e-01"):
        assert needle not in text
    for value in recorded:
        if value != 0.0:
            assert repr(value) not in text
            assert f"{value:.6e}" not in text
    assert list((tmp_path / "out").iterdir()) == []


# 6. The stop lines


def test_the_first_stop_line_is_the_hours_one(small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(t, "HOURS_LIMIT", 0.0)

    code, lines = run_lines(tmp_path / "out")

    assert code == 1
    assert stops(lines)[0] == (
        "STOP: the projection exceeds 0 hours on 6 cores with T1's engine. By the study brief, a second engine is "
        "built for the time-stop lines and the whole is timed again before anything starts."
    )
    assert list((tmp_path / "out").iterdir()) == []


def test_the_second_stop_line_is_the_memory_one(small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(t, "HOURS_LIMIT", 1e12)

    code, lines = run_lines(tmp_path / "out", cap_gib=0.0001)

    assert code == 1
    assert stops(lines)[0] == (
        "STOP: the projected memory exceeds the stated cap. Nothing starts until the research lead decides."
    )
    assert list((tmp_path / "out").iterdir()) == []


def test_the_third_stop_line_counts_the_line_and_coin_pairs_that_the_recheck_refused(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(t, "HOURS_LIMIT", 1e12)
    asked: list[str] = []

    def refuse(where: str, bars: Any, trades: Any, rule: Any, delay: int) -> None:
        asked.append(where)
        raise scan.ScanError(f"reconstruction: {where}: a level is touched before the exit bar")

    monkeypatch.setattr(scan_t1, "recheck_exits", refuse)

    code, lines = run_lines(tmp_path / "out")

    refused = [line for line in lines if line.startswith("RECHECK")]
    assert code == 1
    assert refused
    assert len(refused) == len(asked)
    assert all(line.startswith(f"RECHECK {where}") for line, where in zip(refused, asked, strict=True))
    assert stops(lines) == [
        f"STOP: the exit recheck refused {len(refused)} line and coin pairs. Nothing starts until the research lead "
        "decides."
    ]
    assert not any(where.startswith(BASELINE) for where in asked)
    assert list((tmp_path / "out").iterdir()) == []


# 7. Seeds, pulls, failures


def test_every_generator_the_timing_makes_starts_with_the_replaced_timing_seed(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seed = sh1_declaration.TIMING_SEED
    assert seed == 45_705
    seen: list[Any] = []
    streams: list[list[int]] = []
    real_rng = np.random.default_rng
    real_stream = sh1_scoring.draw_stream

    def recording_rng(entropy: Any = None, *args: Any, **kwargs: Any) -> Any:
        seen.append(entropy)
        return real_rng(entropy, *args, **kwargs)

    def recording_stream(seed_of_null: int, draw: int) -> list[int]:
        found = real_stream(seed_of_null, draw)
        streams.append(list(found))
        return found

    monkeypatch.setattr(np.random, "default_rng", recording_rng)
    monkeypatch.setattr(sh1_scoring, "draw_stream", recording_stream)
    monkeypatch.setattr(t, "HOURS_LIMIT", 1e12)

    run_lines(tmp_path / "out")

    wanted = {(seed, 0), (seed, 1), (seed, 5)} | {(seed, kind, i) for kind in (2, 3, 4) for i in range(len(TWO))}
    assert {tuple(entropy) for entropy in seen} == wanted
    assert all(isinstance(entropy, list) and entropy[0] == seed for entropy in seen)
    assert streams
    assert all(stream[0] == seed and len(stream) == 2 for stream in streams)
    assert {tuple(stream) for stream in streams} == {(seed, 0), (seed, 1)}


def test_no_pull_and_no_file_of_real_bars_is_read(small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for owner, name in (
        (sh1_short_holds, "load_market"),
        (pulls, "Pull"),
        (pulls, "open_pull"),
        (pulls, "load_bars"),
        (pulls, "load_funding"),
        (t1_bars, "Pull"),
        (t1_bars, "load_bars"),
        (t1_bars, "load_funding"),
        (t1_bars, "load_funding_rows"),
        (sh1_frames, "read_treated_missing"),
        (sh1_frames, "load_coin_frame"),
    ):
        monkeypatch.setattr(owner, name, fail_if_called)
    monkeypatch.setattr(t, "HOURS_LIMIT", 1e12)

    code, lines = run_lines(tmp_path / "out")

    assert code == 0
    assert lines


def test_a_failure_inside_the_real_pass_ends_with_exit_2_a_message_without_a_value_and_an_empty_folder(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def failing(basis: Any, record_id: str, trades: Any, daily: Any, figure: float | None = None) -> None:
        seen.append(record_id)
        if len(seen) == 2:
            raise sh1_short_holds.ArtifactError("the figure of x is 0.5 and not 0.25")

    monkeypatch.setattr(sh1_short_holds, "check_line", failing)
    out = tmp_path / "out"

    assert t.main(["--out", str(out), *ARGUMENTS]) == 2

    err = capsys.readouterr().err
    assert err.strip() == "scoring or artifact consistency check failed"
    assert "0.5" not in err and "bad input" not in err
    assert len(seen) == 2
    assert out.is_dir()
    assert list(out.iterdir()) == []


def test_any_exception_removes_the_four_names_and_is_raised_again(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "out"

    def failing(*args: Any, **kwargs: Any) -> Any:
        # The folder holds the partial files of the real pass by now, and a final name is planted too.
        assert sorted(path.name for path in out.iterdir()) == ["daily.parquet.partial", "trades.parquet.partial"]
        (out / "trades.parquet").write_bytes(b"planted")
        raise KeyboardInterrupt

    monkeypatch.setattr(sh1_short_holds, "check_files", failing)

    with pytest.raises(KeyboardInterrupt):
        t.run_timing(out, 30, 1_000_000.0, lambda line: None)

    assert list(out.iterdir()) == []


def test_a_refused_run_removes_nothing_that_it_did_not_make(
    small: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "trades.parquet").write_bytes(b"held")

    with pytest.raises(ValueError, match="empty folder"):
        t.run_timing(out, 30, 1_000_000.0, lambda line: None)

    assert (out / "trades.parquet").read_bytes() == b"held"


# 8. The shared helper


def test_run_calls_the_shared_helper_with_no_callable_and_the_timing_with_one() -> None:
    tree = ast.parse(Path(sh1_short_holds.__file__).read_text(encoding="utf-8"))
    (run_node,) = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_run"]
    (call,) = [
        node
        for node in ast.walk(run_node)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_real_pass"
    ]
    assert isinstance(call.args[-1], ast.Constant) and call.args[-1].value is None
    timing = ast.parse(Path(t.__file__).read_text(encoding="utf-8"))
    (called,) = [
        node
        for node in ast.walk(timing)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "_real_pass"
    ]
    assert isinstance(called.args[-1], ast.Name) and called.args[-1].id == "on_line"


def test_the_helper_gives_the_callable_the_line_its_seconds_its_summary_and_its_row_counts(
    small: None, tmp_path: Path
) -> None:
    market = t.timing_market(30)
    prep = sh1_short_holds.prepare(market)
    basis = sh1_short_holds.basis_of(market)
    offsets = sh1_scoring.shift_offsets(prep.calendar_length, np.random.default_rng(45_710), count=5)
    expected = [*LINES, BASELINE]
    rows = dict.fromkeys(sh1_short_holds.ARTIFACT_FILES, 0)
    summaries: list[Any] = []
    got: list[tuple[Any, ...]] = []

    with (
        pq.ParquetWriter(tmp_path / "t.parquet", sh1_short_holds.TRADES_SCHEMA) as trades_writer,
        pq.ParquetWriter(tmp_path / "d.parquet", sh1_short_holds.DAILY_SCHEMA) as daily_writer,
    ):
        sh1_short_holds._real_pass(
            prep,
            basis,
            offsets,
            expected,
            trades_writer,
            daily_writer,
            rows,
            summaries,
            lambda *found: got.append(found),
        )

    assert [found[0] for found in got] == expected
    assert [summary.record_id for summary in summaries] == expected
    assert [found[3] for found in got] == summaries
    assert all(found[1] >= 0.0 and found[2] >= 0.0 for found in got)
    assert sum(found[4] for found in got) == rows[sh1_short_holds.TRADES_FILE]
    assert sum(found[5] for found in got) == rows[sh1_short_holds.DAILY_FILE]
    assert [found[4] for found in got] == [summary.trades_count for summary in summaries]


# 9. Source tests


def call_name(node: ast.Call) -> str:
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def imported_names(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            found.update(alias.name for alias in node.names)
            if node.module:
                found.add(node.module)
    return found


def is_timing_seed(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "TIMING_SEED"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sh1_declaration"
    )


def test_the_study_imports_neither_the_timing_nor_the_scan_reader() -> None:
    names = imported_names(ast.parse(Path(sh1_short_holds.__file__).read_text(encoding="utf-8")))

    assert names
    for name in names:
        assert name.split(".")[-1] not in ("sh1_timing", "scan_t1"), name


def test_the_timing_draws_only_through_default_rng_streams_that_start_with_the_timing_seed() -> None:
    source = Path(t.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    reserved = set(RESERVED)
    made = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = call_name(node)
            assert name not in ("Generator", "SeedSequence", "RandomState", "seed"), node.lineno
            if name == "default_rng":
                made += 1
                (argument,) = node.args
                assert isinstance(argument, ast.List), node.lineno
                assert is_timing_seed(argument.elts[0]), node.lineno
            if name == "surrogate_draw":
                assert is_timing_seed(node.args[1]) and is_timing_seed(node.args[2]), node.lineno
            if name == "surrogate_frames":
                assert is_timing_seed(node.args[2]), node.lineno
        if isinstance(node, ast.Import):
            assert "random" not in {alias.name for alias in node.names}
        if isinstance(node, ast.ImportFrom):
            assert node.module != "random"
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert node.value not in reserved, node.lineno
    assert made >= 4
    for number in reserved:
        assert str(number) not in source


def test_the_seeds_of_this_file_are_those_of_the_range_and_none_is_reserved() -> None:
    path = Path(__file__)
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    reserved = set(RESERVED)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and call_name(node) == "default_rng":
            (argument,) = node.args
            assert isinstance(argument, ast.Constant) and not isinstance(argument.value, bool), node.lineno
            assert isinstance(argument.value, int) and 45_700 <= argument.value <= 45_799, node.lineno
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert node.value not in reserved, node.lineno
    for number in reserved:
        assert str(number) not in source


def test_any_other_failure_of_the_run_prints_its_class_and_never_its_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Gate 102: a failure that is neither a bad argument nor a scoring or artifact error, raised inside the run with a
    # value in its text, ends with exit 2, the class name only, and an empty `--out`.
    def failing(n_days: int) -> None:
        raise ValueError("return 0.123")

    monkeypatch.setattr(t, "timing_market", failing)
    out = tmp_path / "out"

    assert t.main(["--out", str(out), *ARGUMENTS]) == 2

    err = capsys.readouterr().err
    assert err.strip() == "the timing run failed: ValueError"
    assert "0.123" not in err and "bad input" not in err
    assert out.is_dir()
    assert list(out.iterdir()) == []
