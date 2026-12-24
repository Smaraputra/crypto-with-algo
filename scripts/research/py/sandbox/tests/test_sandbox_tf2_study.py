"""Tests for sandbox.studies.tf2_taker_flow_spot (build brief 65, part C, and its addendum 1).

Every panel and pull here is made up. The seeds lie from 51000 to 51899, and a test that goes through `run`, the runner
or `main` replaces the seed constant of the module.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import math
import shutil
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import HISTORY_END, book, causality, pulls, runlog, runner, tf2_compare, tf2_market, xs2_features
from sandbox.calibrate_xs2 import SHARE_PROCESS, VOLUME_FACTOR, ar1_matrix, flow_from_draws
from sandbox.studies import tf2_taker_flow_spot as m
from sandbox.tf2_market import day_number, iso_day

DAY = 86_400_000
NAMES = tf2_market.PAIRS[:13]
ENDING = NAMES[1]
END_DAY = "2018-04-20"
STUDY = "sandbox.studies.tf2_taker_flow_spot"
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
COMMIT = "a" * 40
LOOKBACKS = (1, 3, 7, 14, 30)
COUNTS = ("PASS", "NOT DECIDED", "AGAINST")

# Addendum 1, point 7, typed again here so that a changed word of the module fails.
LIMITS = (
    "A PASS is no claim and opens no book. It lets the lead draft one amendment for one sealed read, and nothing else.",
    "The test ends in 2019. It does not show whether the effect is there today.",
    "Half of the book could not be sold short on spot then.",
    "These years are not fresh for the idea. A published study of 2018 to mid 2022 supports the direction. So a "
    "useless rule with this origin passes more often than one chosen blind, which passes about one time in "
    "twenty-five.",
    "Line 2 is no figure of what spot trading cost then. It takes the cost of the rule on perpetuals.",
    "The funding of the rule on perpetuals, about a fifth of its net there, is not in this test.",
    "Prices were coarse. For a cheap coin one price step can be a move of several percent.",
    "In early 2018 some books hold only two to four coins on each side, so single coins weigh much.",
    "The score does not see a coin's whole flow. In 2019 a growing part of the trading in large coins was in USDT "
    "pairs.",
    "One coin is missing: CTR (Centra), removed on 2018-04-08 after a fraud charge, has no file in the archive. If all "
    "five books had held it on the wrong side, it alone could have cost about 8 to 30 of the about 50 points that a "
    "pass needs over the two years.",
    "On 2019-05-08 Binance reported irregular trading on some APIs. The notice names no pair, no time and no reversal. "
    "So no day was taken out, and nobody can tell which pair it was.",
    "The result counts only after the rebuild agrees.",
)


def dates(first: str, last: str) -> list[str]:
    return [iso_day(n) for n in range(day_number(first), day_number(last) + 1)]


def made_frames(seed: int, first: str, last: str, names: Sequence[str] = NAMES) -> dict[str, pd.DataFrame]:
    """Pairs with drawn prices and taker shares and distinct volumes. `ENDING` has its last bar on `END_DAY` when the
    days reach it, and always buys more than the others, so every book that holds it is long."""
    rng = np.random.default_rng(seed)
    out = {}
    for j, pair in enumerate(names):
        days = dates(first, min(last, END_DAY) if pair == ENDING and first < END_DAY else last)
        n = len(days)
        close = 10.0 * np.cumprod(1.0 + rng.normal(0.0, 0.03, n))
        opens = np.concatenate([[10.0], close[:-1]])
        share = np.full(n, 0.95) if pair == ENDING else rng.uniform(0.2, 0.8, n)
        quote = (20_000.0 - 1_000.0 * j) * np.exp(rng.normal(0.0, 0.01, n))
        volume = quote / close
        out[pair] = pd.DataFrame(
            {
                "openTime": np.array([day_number(d) * DAY for d in days], dtype=np.int64),
                "open": opens,
                "high": np.maximum(opens, close) * 1.01,
                "low": np.minimum(opens, close) * 0.99,
                "close": close,
                "volume": volume,
                "quoteVolume": quote,
                "takerBuyVolume": volume * share,
            }
        )
    return out


@pytest.fixture(scope="module")
def market() -> tf2_market.SpotMarket:
    return tf2_market.market_from_frames(made_frames(51011, "2017-10-01", "2018-06-30"))


@pytest.fixture(scope="module")
def made_books(market: tf2_market.SpotMarket) -> tuple[np.ndarray, np.ndarray, tf2_market.Books]:
    R, last_bar = book.daily_returns(market.panel)
    return R, last_bar, tf2_market.run_books(market, R, last_bar)


@pytest.fixture(scope="module")
def figures(market: tf2_market.SpotMarket) -> m.Figures:
    return m.compute(market, draws=200, rng=np.random.default_rng(51012))


# compute


def test_compute_matches_a_loop_over_days_and_coins(
    market: tf2_market.SpotMarket,
    made_books: tuple[np.ndarray, np.ndarray, tf2_market.Books],
    figures: m.Figures,
) -> None:
    R, last_bar, books = made_books
    t_len, n = market.panel.open.shape
    first = max(books.start.values())
    weight = sum(books.cells[length].W for length in LOOKBACKS) / 5.0
    stale = [b.W for length in LOOKBACKS for b in books.stale[length]]
    assert len(stale) == 15
    # The account holds weights on the day before the first judged day, and a held pair ends inside the span.
    assert np.abs(weight[first - 1]).sum() > 0.0
    j_end = market.panel.symbols.index(ENDING)
    end = day_number(END_DAY) - int(market.panel.days[0]) // DAY
    assert end > first and last_bar[end, j_end] and weight[end, j_end] != 0.0

    line1, line2, line3 = [], [], []
    for d in range(first, t_len):
        one = netted = old = 0.0
        for i in range(n):
            w = float(weight[d, i])
            r = float(R[d, i]) if math.isfinite(R[d, i]) else 0.0
            before = 0.0
            if not last_bar[d - 1, i]:
                r_before = float(R[d - 1, i]) if math.isfinite(R[d - 1, i]) else 0.0
                before = float(weight[d - 1, i]) * (1.0 + r_before)
            trade = abs(w - before)
            if last_bar[d, i] and d != t_len - 1:
                trade += abs(w * (1.0 + r))
            one += w * r
            netted += trade * float(books.cost[d - 1, i])
            old += sum(float(W[d, i]) for W in stale) / 15.0 * r
        line1.append(one)
        line2.append(one - netted)
        line3.append(one - old - netted)

    lines = figures.lines
    assert lines.first == first and len(lines.line1) == t_len - first
    np.testing.assert_array_equal(lines.days, market.panel.days[first:])
    np.testing.assert_allclose(lines.line1, line1, rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(lines.line2, line2, rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(lines.line3, line3, rtol=0.0, atol=1e-12)


def test_the_books_by_name_are_those_of_the_engine(
    made_books: tuple[np.ndarray, np.ndarray, tf2_market.Books], figures: m.Figures
) -> None:
    _, _, books = made_books
    first = figures.lines.first
    assert set(figures.lines.weights) == set(tf2_compare.BOOKS)
    for length in LOOKBACKS:
        np.testing.assert_array_equal(figures.lines.weights[f"L{length}"], books.cells[length].W[first:])
        for number in (1, 2, 3):
            np.testing.assert_array_equal(
                figures.lines.weights[f"L{length}-s{number}"], books.stale[length][number - 1].W[first:]
            )


def test_the_indices_are_drawn_once_for_lines_1_and_3(
    market: tf2_market.SpotMarket, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn, used = [], []
    real_indices, real_p = book.bootstrap_indices, book.bootstrap_p

    def indices(T: int, n: int, rng: np.random.Generator, *, mean_block: float = 5.0) -> np.ndarray:
        out = real_indices(T, n, rng, mean_block=mean_block)
        drawn.append((n, mean_block, out))
        return out

    def p(x: np.ndarray, index: np.ndarray) -> tuple[float, float]:
        used.append((x, index))
        return real_p(x, index)

    monkeypatch.setattr(book, "bootstrap_indices", indices)
    monkeypatch.setattr(book, "bootstrap_p", p)
    got = m.compute(market, draws=150, rng=np.random.default_rng(51013))
    assert len(drawn) == 1 and drawn[0][:2] == (150, 5.0)
    assert [x is line for (x, _), line in zip(used, (got.lines.line1, got.lines.line3), strict=True)] == [True, True]
    assert used[0][1] is drawn[0][2] and used[1][1] is drawn[0][2]
    again = real_indices(len(got.lines.line1), 150, np.random.default_rng(51013), mean_block=5.0)
    assert (got.p1, got.t1) == real_p(got.lines.line1, again)
    assert (got.p3, got.t3) == real_p(got.lines.line3, again)


def test_without_a_generator_the_bootstrap_takes_the_seed_of_the_module(
    market: tf2_market.SpotMarket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "BOOT_SEED", 51014)
    default = m.compute(market, draws=300)
    given = m.compute(market, draws=300, rng=np.random.default_rng(51014))
    assert (default.p1, default.p3) == (given.p1, given.p3)


def test_a_book_that_never_invests_is_not_readable() -> None:
    nine = tf2_market.market_from_frames(made_frames(51015, "2018-01-01", "2018-03-15", NAMES[:9]))
    with pytest.raises(m.NotReadable, match="^NOT READABLE: book L1 never invests$"):
        m.compute(nine, draws=100, rng=np.random.default_rng(51015))


def test_a_failed_check_of_tf1_is_not_readable(market: tf2_market.SpotMarket, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tf2_market, "cost_per_coin", lambda one, cost: np.zeros_like(one.traded))
    with pytest.raises(m.NotReadable, match="^NOT READABLE: check 1, the coin cost of cell L1 "):
        m.compute(market, draws=100, rng=np.random.default_rng(51016))


def test_two_tranches_that_cancel_and_end_on_one_day_are_an_exit_day() -> None:
    """A coin is bought by one tranche and sold short by the next at the same price, and ends on that day.

    Its weight in the cell is zero then, and both tranches still pay for their exit.
    """
    days = dates("2018-01-01", "2018-01-31")
    frames = {}
    for pair in NAMES[:12]:
        own = days[:12] if pair == ENDING else days
        flat = {name: np.full(len(own), value) for name, value in (("open", 10.0), ("high", 11.0), ("low", 9.0))}
        frames[pair] = pd.DataFrame(
            {
                "openTime": np.array([day_number(d) * DAY for d in own], dtype=np.int64),
                **flat,
                "close": flat["open"],
                "volume": np.full(len(own), 100.0),
                "quoteVolume": np.full(len(own), 1000.0),
                "takerBuyVolume": np.full(len(own), 50.0),
            }
        )
    panel = tf2_market.market_from_frames(frames).panel
    R, last_bar = book.daily_returns(panel)
    j = panel.symbols.index(ENDING)
    score = np.full(panel.open.shape, np.nan)
    score[9] = -np.arange(12.0)
    score[9, j] = 100.0  # bought at the open of day 10
    score[10] = -score[9]  # sold short at the open of day 11, its last bar
    rank = np.ones(panel.open.shape)
    rate = np.zeros(panel.open.shape)
    one = book.run_book(
        panel, R, last_bar, score, rank, book.cost_of_side(panel, rank), rate, rate, H=7, U=30, weights="q5", delay=0
    )
    assert one.W[10, j] > 0.0 and one.W[11, j] == 0.0 and last_bar[11, j]
    assert one.exits[11] == 2 and one.traded[11, j] > 0.0
    # TF1's function alone refuses this sound book.
    with pytest.raises(m.NotReadable, match="check 2"):
        m.check_turnover("L1", one.W, R, last_bar, one.traded, 10)
    m._check_turnover("L1", one, R, last_bar, 10)
    # A wrong turnover is still found, on the days around the exit too.
    for day in (10, 12):
        traded = one.traded.copy()
        traded[day, 0] += 1e-6
        with pytest.raises(m.NotReadable, match="check 2"):
            m._check_turnover("L1", dataclasses.replace(one, traded=traded), R, last_bar, 10)


def test_the_lines_give_check_2_the_exit_days_of_the_engine(
    market: tf2_market.SpotMarket,
    made_books: tuple[np.ndarray, np.ndarray, tf2_market.Books],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, books = made_books
    seen: dict[str, np.ndarray] = {}
    monkeypatch.setattr(m, "check_turnover", lambda name, W, *rest: seen.update({name: W[:, -1]}))
    m._lines(market)
    assert list(seen) == [f"L{length}" for length in LOOKBACKS]
    for length in LOOKBACKS:
        np.testing.assert_array_equal(seen[f"L{length}"] > 0.0, books.cells[length].exits > 0)
    assert (seen["L1"] > 0.0).any()


@pytest.mark.parametrize(
    ("p1", "mean1", "mean3", "expected"),
    [
        (0.001, 0.0, 1.0, "AGAINST"),
        (0.001, -1e-12, 1.0, "AGAINST"),
        (0.05, 1e-12, 1e-12, "PASS"),
        (0.05, 1.0, 0.0, "NOT DECIDED"),
        (0.050001, 1.0, 1.0, "NOT DECIDED"),
    ],
)
def test_the_outcomes_at_their_edges(p1: float, mean1: float, mean3: float, expected: str) -> None:
    assert m.outcome(p1, mean1, mean3) == expected


@pytest.mark.parametrize("position", [0, 1, 2])
def test_a_nan_in_an_outcome_figure_is_not_readable(position: int) -> None:
    values = [0.01, 1.0, 1.0]
    values[position] = math.nan
    with pytest.raises(m.NotReadable):
        m.outcome(*values)


def test_the_parts_are_sums_and_shares_of_line_1() -> None:
    days = np.array([day_number(d) * DAY for d in ("2018-03-31", "2018-04-01", "2019-01-01")], dtype=np.int64)
    line1 = np.array([1.0, -0.25, 0.75])
    contrib = np.zeros((3, 6))
    contrib[0] = [0.25, 0.5, 0.5, 0.1, 0.1, 0.05]
    parts = m._parts(days, line1, contrib, ("A", "B", "C", "D", "E", "F"))
    assert parts["years"] == [
        {"year": 2018, "days": 2, "sum": 0.75, "share": 0.5},
        {"year": 2019, "days": 1, "sum": 0.75, "share": 0.5},
    ]
    assert [(q["quarter"], q["days"], q["sum"]) for q in parts["quarters"]] == [
        ("2018Q1", 1, 1.0),
        ("2018Q2", 1, -0.25),
        ("2019Q1", 1, 0.75),
    ]
    assert [q["share"] for q in parts["quarters"]] == pytest.approx([2.0 / 3.0, -1.0 / 6.0, 0.5])
    assert [c["pair"] for c in parts["topCoins"]] == ["B", "C", "A", "D", "E"]
    assert parts["topCoins"][0] == {"pair": "B", "sum": 0.5, "share": pytest.approx(1.0 / 3.0)}
    lost = m._parts(days[:1], np.array([-1.0]), contrib[:1], ("A", "B", "C", "D", "E", "F"))
    assert lost["years"][0]["share"] is None and lost["topCoins"][0]["share"] is None


# The look-ahead case


def mean_book_case() -> causality.CausalCase:
    cases = m.causal_cases()
    assert [c.name for c in cases][0] == "xs2-causal-scores" and len(cases) == 10
    return cases[-1]


def test_the_mean_book_reads_no_later_row() -> None:
    case = mean_book_case()
    assert case.name == "tf2-causal-mean-book"
    built = case.build(case.frame.copy())
    # The weights before the first cut are not empty, so the check has something to compare.
    assert (built.iloc[:150].to_numpy() != 0.0).any()
    causality.check_causal(case, seed=51017)


def test_the_mean_book_case_catches_a_score_of_a_later_day(monkeypatch: pytest.MonkeyPatch) -> None:
    case = mean_book_case()
    real = xs2_features.signal_matrix

    def ahead(scores: xs2_features.FlowScores, name: str, length: int) -> np.ndarray:
        matrix = real(scores, name, length)
        return np.concatenate([matrix[2:], np.full((2, matrix.shape[1]), np.nan)])

    monkeypatch.setattr(xs2_features, "signal_matrix", ahead)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(case, seed=51017)


# The study for the runner


def write_pull(root: Path, frames: dict[str, pd.DataFrame]) -> Path:
    root.mkdir(parents=True)
    plan = {"dataset": "spot-1d-btc", "historyEnd": HISTORY_END, "symbols": [{"symbol": s} for s in frames]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    manifest = []
    for symbol, frame in frames.items():
        texts: dict[str, list[str]] = {}
        for row in frame.itertuples(index=False):
            t = int(row.openTime)
            quote, volume, taker = float(row.quoteVolume), float(row.volume), float(row.takerBuyVolume)
            fields = [t, float(row.open), float(row.high), float(row.low), float(row.close), volume, t + DAY - 1]
            fields += [quote, 7, taker, quote * taker / volume, 0]
            texts.setdefault(iso_day(t // DAY)[:7], []).append(",".join(str(f) for f in fields) + "\n")
        for month, lines in texts.items():
            key = f"data/spot/monthly/klines/{symbol}/1d/{symbol}-1d-{month}.zip"
            path = root.joinpath("zips", *key.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr(f"{symbol}-1d-{month}.csv", "".join(lines))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    (root / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in manifest), encoding="utf-8")
    (root / "SHA256SUMS").write_text("made up\n", encoding="utf-8")
    return root


@pytest.fixture(scope="module")
def pull_folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_pull(tmp_path_factory.mktemp("tf2") / "pull", made_frames(51018, "2019-05-01", "2019-12-31"))


def config_of(folder: Path, seed: int) -> dict[str, Any]:
    return {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": seed,
        "datasets": [{"id": "spot-1d-btc", "path": str(folder), "kind": "sums"}],
        "fingerprint": hashlib.sha256((folder / "SHA256SUMS").read_bytes()).hexdigest(),
    }


@pytest.fixture(scope="module")
def ran(pull_folder: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[runner.RunRecord, Path]:
    """One run through the runner, with the seed of the module replaced."""
    root = tmp_path_factory.mktemp("run")
    revision = root / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tf2_market, "PAIRS", NAMES)
        patch.setattr(m, "BOOT_SEED", 51019)
        patch.setattr(m, "DRAWS", 300)
        record = runner.run_study(
            m, STUDY, config_of(pull_folder, 51019), root / "out", revision_file=revision, now=lambda: NOW
        )
    return record, root / "out"


def test_a_run_logs_three_records_without_a_p(ran: tuple[runner.RunRecord, Path]) -> None:
    record, out = ran
    daily = pd.read_csv(record.run_dir / "tf2-daily.csv", float_precision="round_trip")
    one, two, three = (float(daily[name].sum()) for name in ("line1", "line2", "line3"))
    assert [row["recordId"] for row in record.rows] == [
        "tf2-line1-before-costs",
        "tf2-line2-after-cost",
        "tf2-line3-fresh-less-stale",
    ]
    for position, (row, gross, net) in enumerate(zip(record.rows, (one, one, three), (one, two, three), strict=True)):
        assert (row["status"], row["kind"], row["configurations"]) == ("ok", "control", 1)
        assert row["input"] == "volume-taker-flow" and row["horizon"] == "1d"
        assert row["span"] == [day_number("2018-01-01") * DAY, day_number("2020-01-01") * DAY]
        figure = row["figures"][0]
        assert (figure["p"], figure["observed"], figure["nullDraws"]) == (None, None, None)
        assert figure["gross"] == pytest.approx(gross, abs=1e-12) and figure["net"] == pytest.approx(net, abs=1e-12)
        assert [y["year"] for y in figure["years"]] == [2019]
        assert (figure["years"][0]["gross"] is None) == (position > 0) == (figure["years"][0]["net"] is None)
    assert "Gross and net hold the same sum" in record.rows[0]["notes"]
    assert "Gross holds the sum of line 1, net the sum of line 2" in record.rows[1]["notes"]
    assert "Gross and net hold the same sum" in record.rows[2]["notes"]
    assert runlog.ledger_count(out, "2026-12").control_configurations == 3


def test_the_three_files_are_those_that_the_comparison_reads(
    ran: tuple[runner.RunRecord, Path],
    pull_folder: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record, _ = ran
    outputs = tf2_compare.read_outputs(record.run_dir, "study")
    document = json.loads((record.run_dir / "tf2.json").read_text(encoding="utf-8"))
    assert set(document) == {
        "firstDay",
        "lastDay",
        "days",
        "line1",
        "line2",
        "line3",
        "outcome",
        "outcomeRule",
        "parts",
        "chargedLines",
    }
    assert document["chargedLines"] == 3 and document["outcome"] in COUNTS
    assert set(document["parts"]) == {"years", "quarters", "topCoins"} and len(document["parts"]["topCoins"]) == 5
    assert document["lastDay"] == "2019-12-31"
    daily = pd.read_csv(record.run_dir / "tf2-daily.csv", float_precision="round_trip")
    for name in ("line1", "line2", "line3"):
        assert document[name]["yearlyAverage"] == pytest.approx(float(daily[name].mean()) * 365, abs=1e-12)

    monkeypatch.setattr(tf2_market, "PAIRS", NAMES)
    market = tf2_market.load_market(pulls.open_pull(pull_folder))
    R, last_bar = book.daily_returns(market.panel)
    books = tf2_market.run_books(market, R, last_bar)
    first = max(books.start.values())
    assert document["firstDay"] == iso_day(int(market.panel.days[first]) // DAY)
    expected = []
    for d in range(first, len(market.panel.days)):
        for length in LOOKBACKS:
            stale = [(f"L{length}-s{n}", books.stale[length][n - 1]) for n in (1, 2, 3)]
            named = [(f"L{length}", books.cells[length]), *stale]
            for name, one in named:
                for j, pair in enumerate(market.panel.symbols):
                    if one.W[d, j] != 0.0:
                        day = iso_day(int(market.panel.days[d]) // DAY)
                        expected.append(f"{day},{name},{pair},{float(one.W[d, j])!r}")
    written = (record.run_dir / "tf2-weights.csv").read_text(encoding="utf-8").splitlines()
    assert written == ["day,book,symbol,weight", *expected]
    assert len(outputs.weights) > 0

    plain = tmp_path / "plain"
    plain.mkdir()
    for name in ("tf2-daily.csv", "tf2-weights.csv"):
        shutil.copy(record.run_dir / name, plain / name)
    kept = copy.deepcopy(document)
    for name in ("outcome", "outcomeRule", "parts", "chargedLines"):
        del kept[name]
    (plain / "tf2.json").write_text(json.dumps(kept), encoding="utf-8")
    assert tf2_compare.main(["--study", str(record.run_dir), "--rebuild", str(plain)]) == 0
    assert all(line.endswith(" equal") and "not equal" not in line for line in capsys.readouterr().out.splitlines())


def test_the_report_holds_the_limits_and_no_side_and_no_stale_average(ran: tuple[runner.RunRecord, Path]) -> None:
    record, _ = ran
    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    document = json.loads((record.run_dir / "tf2.json").read_text(encoding="utf-8"))
    for text in LIMITS:
        assert f"- {text}\n" in report
    assert len(m.LIMITS) == len(LIMITS)
    # The missing coin is named beside the outcome too.
    beside = report.index("One coin is missing: CTR (Centra)")
    assert report.index("## Outcome: ") < beside < report.index("## tf2-line1-before-costs")
    places = [report.index(head) for head in ("## Lines", "## Parts of line 1", "## Limits")]
    assert places == sorted(places)
    for words in ("long side", "short side"):
        assert words not in report.lower()
    daily = pd.read_csv(record.run_dir / "tf2-daily.csv", float_precision="round_trip")
    stale = daily["line2"] - daily["line3"]
    for value in (float(stale.mean()) * 365, float(stale.sum()), float(stale.mean())):
        assert f"{value:.6g}" not in report
        assert repr(value) not in (record.run_dir / "tf2.json").read_text(encoding="utf-8")
    assert f"{document['line3']['yearlyAverage']:.6g}" in report


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda c: c.pop("fingerprint"), "missing"),
        (lambda c: c.__setitem__("extra", 1), "unknown"),
        (lambda c: c.__setitem__("include_lockbox", False), "include_lockbox"),
        (lambda c: c.__setitem__("seed", 51021), "seed"),
        (lambda c: c["datasets"][0].__setitem__("id", "spot-1d"), "datasets"),
        (lambda c: c["datasets"][0].__setitem__("kind", "file"), "datasets"),
        (lambda c: c.__setitem__("fingerprint", "A" * 64), "fingerprint"),
        (lambda c: c.__setitem__("fingerprint", "0" * 63), "fingerprint"),
    ],
)
def test_the_config_is_refused(change: Any, match: str, pull_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "BOOT_SEED", 51020)
    config = config_of(pull_folder, 51020)
    m.parse_config(config)
    change(config)
    with pytest.raises(m.ConfigError, match=match):
        m.parse_config(config)


def context_of(folder: Path, run_dir: Path, seed: int) -> runner.Context:
    config = config_of(folder, seed)
    return runner.Context(
        config=config,
        study=STUDY,
        commit=COMMIT,
        config_hash="0" * 64,
        datasets=({"id": "spot-1d-btc", "sha256": config["fingerprint"]},),
        paths={"spot-1d-btc": folder},
        include_holdout_a=True,
        include_lockbox=True,
        seed=seed,
        run_dir=run_dir,
    )


def test_plan_compares_the_fingerprint(pull_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "BOOT_SEED", 51022)
    context = context_of(pull_folder, tmp_path, 51022)
    assert [p.record_id for p in m.plan(context)] == list(m.RECORD_IDS)
    context.config["fingerprint"] = "0" * 64
    with pytest.raises(m.ConfigError, match="fingerprint"):
        m.plan(context)


def test_an_error_leaves_run_with_its_type_and_line_and_without_its_text(
    pull_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(pull: pulls.Pull) -> tf2_market.SpotMarket:
        # numpy raises inside its own files, and its text holds the numbers.
        return np.reshape(np.arange(987), 654)

    monkeypatch.setattr(m, "BOOT_SEED", 51023)
    context = context_of(pull_folder, tmp_path / "run", 51023)
    planned = m.plan(context)
    monkeypatch.setattr(tf2_market, "load_market", boom)
    with pytest.raises(m.StudyError) as caught:
        m.run(context, planned)
    line = boom.__code__.co_firstlineno + 2
    assert str(caught.value) == f"ValueError at test_sandbox_tf2_study.py:{line}"
    assert caught.value.__suppress_context__ and caught.value.__cause__ is None


def test_a_refusal_of_the_loader_is_not_readable(
    pull_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(pull: pulls.Pull) -> tf2_market.SpotMarket:
        raise tf2_market.LoaderError("ADABTC 2019-05-01: two rows of one day")

    monkeypatch.setattr(m, "BOOT_SEED", 51024)
    context = context_of(pull_folder, tmp_path / "run", 51024)
    planned = m.plan(context)
    monkeypatch.setattr(tf2_market, "load_market", refuse)
    with pytest.raises(m.NotReadable) as caught:
        m.run(context, planned)
    assert str(caught.value) == "NOT READABLE: ADABTC 2019-05-01: two rows of one day"
    assert not (tmp_path / "run").exists()


def test_a_panel_that_ends_before_the_last_day_is_not_readable(
    market: tf2_market.SpotMarket, pull_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "BOOT_SEED", 51025)
    context = context_of(pull_folder, tmp_path / "run", 51025)
    planned = m.plan(context)
    monkeypatch.setattr(tf2_market, "load_market", lambda pull: market)
    with pytest.raises(m.NotReadable, match="^NOT READABLE: the panel ends on 2018-06-30 and not on 2019-12-31$"):
        m.run(context, planned)
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("word", COUNTS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_a_run_ends_the_same_way_whatever_the_rule_earned(
    word: str, sign: float, figures: m.Figures, pull_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fault that only a losing rule meets would change the exit code and so tell the sign of line 1."""
    old = figures.lines
    lines = dataclasses.replace(old, line1=sign * np.abs(old.line1), contrib=sign * np.abs(old.contrib))
    made = dataclasses.replace(figures, lines=lines, outcome=word)
    monkeypatch.setattr(m, "BOOT_SEED", 51026)
    context = context_of(pull_folder, tmp_path / "run", 51026)
    planned = m.plan(context)
    monkeypatch.setattr(tf2_market, "PAIRS", NAMES)
    monkeypatch.setattr(m, "compute", lambda market, draws: made)
    output = m.run(context, planned)
    runner.validate_results(planned, output.results)
    assert output.artifacts == ["tf2.json", "tf2-daily.csv", "tf2-weights.csv"]
    assert output.header[0].startswith(f"## Outcome: {word}\n")
    assert ("| n/a |" in output.sections[1]) == (sign < 0.0)


def test_the_constants_are_those_of_the_study_brief_and_the_addendum() -> None:
    assert (m.DRAWS, m.MEAN_BLOCK, m.P_PASS, m.YEAR_DAYS, m.BOOT_SEED) == (10_000, 5.0, 0.05, 365, 20270321)
    assert (m.SYNTH_DRAWS, m.SYNTH_PANELS, m.SYNTH_SHARPE, m.SYNTH_SEED) == (2_000, 400, 2.0, 20270322)


# The made-up check


def test_a_made_up_panel_follows_the_draws_of_the_addendum() -> None:
    """The `lasting` panel rebuilt by hand, draw by draw. Its generator must stand where the bootstrap begins."""
    got, rng = m.synthetic_market(51002, "lasting", 3)
    hand = np.random.default_rng([51002, 2, 3])
    start = np.concatenate([hand.integers(0, 121, 40), hand.integers(0, 781, 80)])
    ending = hand.choice(120, 20, replace=False)
    lives = hand.integers(120, 721, 20)
    end = np.full(120, 900)
    end[ending] = np.minimum(start[ending] + lives, 900)
    returns = np.clip(hand.normal(0.0, 0.04, (900, 120)), -0.5, 1.0)
    size = np.exp(1.5 * hand.standard_normal(120))
    noise = np.exp(0.5 * hand.standard_normal((900, 120)))
    wick = np.abs(hand.normal(0.0, 0.01, (2, 900, 120)))
    log_factor = ar1_matrix(hand, 900, start, VOLUME_FACTOR)
    y = ar1_matrix(hand, 900, start, SHARE_PROCESS)
    level = hand.normal(0.0, 0.04, 120)
    assert rng.random() == hand.random()

    day = np.arange(900)[:, None]
    bar = (day >= start) & (day < end)
    close = np.where(bar, np.cumprod(np.where(bar, 1.0 + returns, 1.0), axis=0), np.nan)
    opens = np.where(bar, close / (1.0 + returns), np.nan)
    opens[start, np.arange(120)] = 1.0
    quote = close * size * noise
    base = book.Panel(
        days=(day_number("2017-07-15") + np.arange(900, dtype=np.int64)) * DAY,
        symbols=tuple(f"C{i:03d}BTC" for i in range(120)),
        open=opens,
        high=np.maximum(opens, close) * (1.0 + wick[0]),
        low=np.minimum(opens, close) * (1.0 - np.minimum(wick[1], 0.5)),
        close=close,
        volume=quote / close,
        quote_volume=quote,
    )
    flow = flow_from_draws(base, start, end, log_factor, y + level)
    panel = got.panel
    assert panel.symbols == base.symbols and iso_day(int(panel.days[-1]) // DAY) == "2019-12-31"
    np.testing.assert_array_equal(book.has_bar(panel), bar)
    # Volume, quote volume and taker-buy volume are those of the plain panel.
    np.testing.assert_allclose(panel.volume, flow.volume, rtol=1e-9)
    np.testing.assert_allclose(panel.quote_volume, flow.quote_volume, rtol=1e-9)
    np.testing.assert_allclose(got.taker_buy, flow.taker_buy, rtol=1e-9)
    assert (panel.open[start, np.arange(120)] == 1.0).all()
    # The return of each day is the drawn one plus one c times the level of the coin.
    R, _ = book.daily_returns(panel)
    c = ((R - returns) / level)[bar]
    assert c.min() > 0.0
    np.testing.assert_allclose(c, np.median(c), rtol=1e-6)
    np.testing.assert_allclose((panel.high / np.maximum(panel.open, panel.close) - 1.0)[bar], wick[0][bar], atol=1e-12)


def test_fresh_adds_the_score_of_the_day_before_and_keeps_the_flow() -> None:
    plain, _ = m.synthetic_market(51003, "fresh", 0, strength=0.0)
    got, _ = m.synthetic_market(51003, "fresh", 0)
    for name in ("volume", "quote_volume"):
        np.testing.assert_array_equal(getattr(got.panel, name), getattr(plain.panel, name))
    np.testing.assert_array_equal(got.taker_buy, plain.taker_buy)
    bar = book.has_bar(plain.panel)
    flow = xs2_features.scores_from_flow(plain.panel, plain.taker_buy, signals=("tbi",), lookbacks=(7,))
    score = xs2_features.signal_matrix(flow, "tbi", 7)
    added = book.daily_returns(got.panel)[0] - book.daily_returns(plain.panel)[0]
    before = np.full_like(score, np.nan)
    before[1:] = score[:-1]
    held = bar & np.isfinite(before) & (np.abs(before) > 0.01)
    c = added[held] / before[held]
    assert c.min() > 0.0
    np.testing.assert_allclose(c, np.median(c), rtol=1e-6)
    np.testing.assert_allclose(added[bar & ~np.isfinite(before)], 0.0, atol=1e-12)


def test_c_gives_the_wanted_gain_at_the_weights_of_the_plain_panel() -> None:
    rng = np.random.default_rng([51005, 1, 0])
    draws = m._draw(rng, "fresh")
    plain = m._plain(draws)
    lines = m._lines(plain)
    one = m._added_at_one(plain, draws, "fresh")
    c = m._effect_size(lines, one)
    effect = dataclasses.replace(plain.panel, **m._prices(draws, c * one))
    change = book.daily_returns(effect)[0] - book.daily_returns(plain.panel)[0]
    gain = float((lines.W_mean * np.nan_to_num(change[lines.first :])).sum(axis=1).mean())
    wanted = 2.0 * float(np.std(lines.line1, ddof=1)) / math.sqrt(365)
    assert abs(gain - wanted) < 1e-12
    with pytest.raises(m.SyntheticError):
        m._effect_size(lines, np.zeros_like(one))


def test_fresh_gives_a_positive_line_1_and_the_mirrored_truth_a_negative_one() -> None:
    plain, _ = m.synthetic_market(51006, "fresh", 0, strength=0.0)
    mean = float(m._lines(plain).line1.mean())
    for strength in (1.0, -1.0):
        got, _ = m.synthetic_market(51006, "fresh", 0, strength=strength)
        assert np.sign(float(m._lines(got).line1.mean()) - mean) == strength
    # At four times the effect the sign of the average itself is that of the truth.
    for strength in (4.0, -4.0):
        got, _ = m.synthetic_market(51006, "fresh", 0, strength=strength)
        assert np.sign(float(m._lines(got).line1.mean())) == np.sign(strength)


def test_an_effect_that_takes_a_price_to_zero_is_refused() -> None:
    with pytest.raises(m.SyntheticError, match="a price to zero or below"):
        m.synthetic_market(51006, "fresh", 0, strength=1e4)


def test_a_truth_outside_the_three_is_refused() -> None:
    with pytest.raises(m.SyntheticError, match="truth"):
        m.synthetic_market(51000, "both", 0)


def holding_table() -> dict[str, dict[str, int]]:
    row = {"PASS": 20, "AGAINST": 200, "line3Above": 100, "NOT DECIDED": 180}
    table = {truth: dict(row) for truth in ("nothing", "fresh", "lasting")}
    table["fresh"].update({"PASS": 340, "AGAINST": 2})
    return table


@pytest.mark.parametrize(
    ("line", "truth", "key", "keeps", "breaks"),
    [
        (1, "nothing", "PASS", 33, 34),
        (2, "nothing", "AGAINST", 170, 169),
        (2, "nothing", "AGAINST", 230, 231),
        (3, "fresh", "PASS", 280, 279),
        (4, "fresh", "AGAINST", 12, 13),
        (5, "lasting", "line3Above", 230, 231),
    ],
)
def test_each_line_with_a_table_that_just_keeps_and_just_breaks_it(
    line: int, truth: str, key: str, keeps: int, breaks: int
) -> None:
    table = holding_table()
    assert m.verdict_lines(table) == [True] * 5
    table[truth][key] = keeps
    assert m.verdict_lines(table) == [True] * 5
    table[truth][key] = breaks
    assert m.verdict_lines(table) == [n != line for n in range(1, 6)]


def test_one_worker_and_two_give_the_same_table(tmp_path: Path) -> None:
    one, holds = m.run_synthetic(1, 51004, 1, tmp_path / "one", draws=100)
    two, _ = m.run_synthetic(1, 51004, 2, tmp_path / "two", draws=100)
    assert one == two and holds is None
    assert one.splitlines()[-1] == "no verdict" and "LINE " not in one
    for name in ("tf2-synthetic.json", "tf2-synthetic.md"):
        assert (tmp_path / "one" / name).read_bytes() == (tmp_path / "two" / name).read_bytes()
    truths = json.loads((tmp_path / "one" / "tf2-synthetic.json").read_text(encoding="utf-8"))["truths"]
    for row in truths.values():
        assert sum(row[name] for name in COUNTS) == row["panels"] == 1
        assert 0 < row["minDays"] <= row["maxDays"] <= 730
    with pytest.raises(m.SyntheticError, match="exists already"):
        m.run_synthetic(1, 51004, 1, tmp_path / "one", draws=100)


@pytest.mark.parametrize(
    "extra",
    [
        ["--panels", "2"],
        ["--panels", "2", "--seed", "50999"],
        ["--panels", "2", "--seed", "52000"],
        ["--panels", "400", "--seed", "51000"],
        ["--panels", "0", "--seed", "51000"],
        ["--panels", "2", "--seed", "51000", "--workers", "0"],
    ],
)
def test_the_command_refuses_bad_input(
    extra: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def never(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the check was started")

    monkeypatch.setattr(m, "SYNTH_SEED", 51007)
    monkeypatch.setattr(m, "run_synthetic", never)
    assert m.main(["--synthetic", "--out", str(tmp_path), *extra]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("bad input: ")


@pytest.mark.parametrize(("holds", "code"), [([True] * 5, 0), ([True, True, False, True, True], 1), (None, 0)])
def test_the_exit_of_the_command_follows_the_lines(
    holds: list[bool] | None, code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def fake(panels: int, seed: int, workers: int, out: Path) -> tuple[str, list[bool] | None]:
        seen.append((panels, seed, workers))
        return "table", holds

    monkeypatch.setattr(m, "SYNTH_SEED", 51008)
    monkeypatch.setattr(m, "run_synthetic", fake)
    assert m.main(["--synthetic", "--panels", "400", "--workers", "3", "--out", str(tmp_path)]) == code
    assert seen == [(400, 51008, 3)]
