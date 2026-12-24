"""Tests for sandbox.tf2_market (build brief 65, part B). Every frame and pull here is made up, without any draw."""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from r4.costs import COIN_SLIPPAGE_BPS
from sandbox import HISTORY_END, book, pulls, tf2_market
from sandbox.tf2_market import LoaderError, day_number, iso_day, market_from_frames

DAY = 86_400_000
PAIRS_SHA256 = "208d892e083dad4eec78ccd05bc18a85e3b0b7759ddf20cb6f7dfab30a2580c2"
NAMES = (
    "ADABTC", "ADXBTC", "AEBTC", "AGIBTC", "AIONBTC", "AMBBTC", "ARKBTC", "ARNBTC", "ASTBTC", "BATBTC", "BLZBTC",
    "BNBBTC", "BNTBTC", "BQXBTC",
)  # fmt: skip


def dates(first: str, last: str) -> list[str]:
    return [iso_day(n) for n in range(day_number(first), day_number(last) + 1)]


def frame(
    days: Sequence[str],
    *,
    price: float | Sequence[float] = 10.0,
    volume: float = 100.0,
    quote: float | Sequence[float] = 1000.0,
    share: float = 0.5,
    offsets: Sequence[int] | None = None,
) -> pd.DataFrame:
    n = len(days)
    opens = np.broadcast_to(np.asarray(price, dtype=np.float64), (n,)).copy()
    off = np.zeros(n, dtype=np.int64) if offsets is None else np.asarray(offsets, dtype=np.int64)
    return pd.DataFrame(
        {
            "openTime": np.array([day_number(d) * DAY for d in days], dtype=np.int64) + off,
            "open": opens,
            "high": opens * 1.1,
            "low": opens * 0.9,
            "close": opens,
            "volume": np.full(n, volume),
            "quoteVolume": np.broadcast_to(np.asarray(quote, dtype=np.float64), (n,)).copy(),
            "takerBuyVolume": np.full(n, volume * share),
        }
    )


def bar_dates(market: tf2_market.SpotMarket, pair: str) -> list[str]:
    j = market.panel.symbols.index(pair)
    has = book.has_bar(market.panel)[:, j]
    return [iso_day(int(d) // DAY) for d in market.panel.days[has]]


def flowing(n_pairs: int, days: Sequence[str]) -> dict[str, pd.DataFrame]:
    """`n_pairs` pairs with distinct volumes and taker shares and prices that move from day to day."""
    out = {}
    for j, pair in enumerate(NAMES[:n_pairs]):
        price = [10.0 * (1 + 0.02 * ((i + j) % 5)) for i in range(len(days))]
        out[pair] = frame(days, price=price, quote=5000.0 - 100.0 * j, share=0.2 + 0.04 * j)
    return out


def run(market: tf2_market.SpotMarket) -> tf2_market.Books:
    R, last_bar = book.daily_returns(market.panel)
    return tf2_market.run_books(market, R, last_bar)


def at(market: tf2_market.SpotMarket, date: str) -> int:
    return day_number(date) - int(market.panel.days[0]) // DAY


# Constants


def test_pairs_are_the_188_names_of_the_list() -> None:
    assert len(tf2_market.PAIRS) == 188
    assert list(tf2_market.PAIRS) == sorted(set(tf2_market.PAIRS))
    joined = "".join(name + "\n" for name in tf2_market.PAIRS)
    assert hashlib.sha256(joined.encode()).hexdigest() == PAIRS_SHA256


def test_the_named_pairs_are_in_the_list_and_none_has_a_coin_slippage() -> None:
    named = {*tf2_market.LAST_TRADE_DAY, *tf2_market.LATE_ROWS, *tf2_market.REMOVED_DAYS}
    assert named <= set(tf2_market.PAIRS)
    assert len(tf2_market.LAST_TRADE_DAY) == 20
    # So the tier of the rank alone decides the slippage of every pair.
    assert not set(tf2_market.PAIRS) & set(COIN_SLIPPAGE_BPS)


def test_the_cost_is_the_fee_and_the_tier() -> None:
    market = market_from_frames(flowing(12, dates("2018-01-01", "2018-03-15")))
    books = run(market)
    t = at(market, "2018-03-10")
    assert books.rank[t, 0] == 1 and books.cost[t, 0] == pytest.approx(0.0005 + 2.0 / 10_000)
    assert books.rank[t, 11] == 12 and books.cost[t, 11] == pytest.approx(0.0005 + 5.0 / 10_000)


# The rules of the loader


def test_a_row_off_the_full_hour_is_dropped_and_its_neighbour_kept() -> None:
    market = market_from_frames(
        {"ETHBTC": frame(["2018-01-01", "2018-01-02", "2018-01-03"], offsets=[0, 9 * 3_600_000, 0])}
    )
    assert market.off_midnight == {"ETHBTC": ("2018-01-02",)}
    assert bar_dates(market, "ETHBTC") == ["2018-01-01", "2018-01-03"]


def test_a_late_row_is_dropped_only_for_its_pair_and_day() -> None:
    days = ["2018-10-12", "2018-10-19"]
    market = market_from_frames({"BCNBTC": frame(days), "ETHBTC": frame(days)})
    assert market.late_rows == {"BCNBTC": ("2018-10-19",)}
    assert bar_dates(market, "BCNBTC") == ["2018-10-12"]
    assert bar_dates(market, "ETHBTC") == days


def test_the_removed_days_go_for_sys_alone() -> None:
    days = dates("2018-07-02", "2018-07-05")
    market = market_from_frames({"ETHBTC": frame(days), "SYSBTC": frame(days)})
    assert market.removed_days == {"SYSBTC": ("2018-07-03", "2018-07-04")}
    assert bar_dates(market, "SYSBTC") == ["2018-07-02", "2018-07-05"]
    assert bar_dates(market, "ETHBTC") == days


@pytest.mark.parametrize(
    ("pair", "last", "after"),
    [("CLOAKBTC", "2019-02-22", "2019-02-23"), ("VENBTC", "2018-07-23", "2018-10-19")],
)
def test_any_other_row_after_the_end_stops_the_loader(pair: str, last: str, after: str) -> None:
    market_from_frames({pair: frame([last])})
    with pytest.raises(LoaderError) as caught:
        market_from_frames({pair: frame([last, after])})
    assert str(caught.value) == f"{pair} {after}: a row after the end of trading"


def test_an_off_hour_row_after_the_end_is_dropped_and_not_refused() -> None:
    market = market_from_frames({"CLOAKBTC": frame(["2019-02-22", "2019-02-23"], offsets=[0, 3_600_000])})
    assert market.off_midnight == {"CLOAKBTC": ("2019-02-23",)}


def test_a_row_after_the_last_day_is_refused() -> None:
    market_from_frames({"ETHBTC": frame(["2019-12-31"])})
    with pytest.raises(LoaderError, match="^ETHBTC 2020-01-01: "):
        market_from_frames({"ETHBTC": frame(["2019-12-31", "2020-01-01"])})


def test_two_rows_of_one_day_are_refused_with_pair_and_date_only() -> None:
    twice = frame(["2018-01-01", "2018-01-01"])
    for low in (9.0, 0.0):  # with zero one of the two is no bar by erratum 5, and they are refused all the same
        twice.loc[1, "low"] = low
        with pytest.raises(LoaderError, match="^ETHBTC 2018-01-01: two rows of one day$"):
            market_from_frames({"ETHBTC": twice})


@pytest.mark.parametrize("price", [10.0, 0.0])
def test_an_empty_row_is_no_bar_and_has_no_taker_volume(price: float) -> None:
    rows = frame(["2018-01-01", "2018-01-02"])
    rows.loc[1, ["open", "high", "low", "close"]] = price
    rows.loc[1, ["volume", "takerBuyVolume"]] = 0.0
    market = market_from_frames({"ETHBTC": rows})
    assert market.unusable_rows == {}  # an empty row is not counted under erratum 5
    assert bar_dates(market, "ETHBTC") == ["2018-01-01"]
    assert market.taker_buy[0, 0] == 50.0 and np.isnan(market.taker_buy[1, 0])


@pytest.mark.parametrize("name", ["dropped_rows", "after_end_rows", "sealed_rows", "sealed_files"])
def test_rows_that_the_reader_left_out_stop_the_loader(name: str) -> None:
    rows = frame(["2018-01-01"])
    rows.attrs[name] = 0
    market_from_frames({"ETHBTC": rows})
    rows.attrs[name] = 2
    with pytest.raises(LoaderError) as caught:
        market_from_frames({"ETHBTC": rows})
    assert str(caught.value) == "ETHBTC: the reader left out 2 rows or files"


def test_differing_rows_are_counted_by_pair() -> None:
    one, two = frame(["2018-01-01"]), frame(["2018-01-01"])
    one.attrs["conflicts"] = 2
    two.attrs["conflicts"] = 0
    assert market_from_frames({"ETHBTC": one, "LTCBTC": two}).differing_rows == {"ETHBTC": 2}


# Erratum 5: a row that is no bar


PRICES = ("open", "high", "low", "close")


def spoiled(rows: pd.DataFrame, at_row: int, column: str = "low", value: float = 0.0) -> pd.DataFrame:
    out = rows.copy()
    out.loc[at_row, column] = value
    return out


def emptied(rows: pd.DataFrame, at_row: int) -> pd.DataFrame:
    out = rows.copy()
    out.loc[at_row, list(PRICES)] = 10.0
    out.loc[at_row, ["volume", "quoteVolume", "takerBuyVolume"]] = 0.0
    return out


@pytest.mark.parametrize("value", [1e-8, 0.0, -1e-8, np.nan, np.inf])
@pytest.mark.parametrize("column", [*PRICES, "volume", "quoteVolume"])
def test_a_price_or_a_volume_that_cannot_be_makes_a_row_no_bar(column: str, value: float) -> None:
    rows = frame(["2018-01-01", "2018-01-02", "2018-01-03"])
    rows.loc[1, column] = value
    market = market_from_frames({"ETHBTC": rows, "LTCBTC": frame(["2018-01-02"])})
    is_bar = value == 1e-8 or (value == 0.0 and column not in PRICES)
    assert market.unusable_rows == ({} if is_bar else {"ETHBTC": ("2018-01-02",)})
    assert bar_dates(market, "ETHBTC") == ["2018-01-01", *(["2018-01-02"] if is_bar else []), "2018-01-03"]
    assert bar_dates(market, "LTCBTC") == ["2018-01-02"]
    assert bool(np.isfinite(market.taker_buy[1, 0])) is is_bar


@pytest.mark.parametrize(
    "spots",
    [
        [(NAMES[0], "2018-01-01")],
        [(NAMES[0], "2018-06-20")],
        [(NAMES[0], "2018-07-20")],
        [(NAMES[0], "2018-06-20"), (NAMES[11], "2018-06-20")],
    ],
    ids=["first day", "inside a holding", "last day", "two pairs at once"],
)
def test_such_a_row_does_to_the_books_what_an_empty_row_does(spots: list[tuple[str, str]]) -> None:
    days = dates("2018-01-01", "2018-07-20")  # long enough for the 30-day book, which needs 128 days
    frames = flowing(12, days)
    one, other = dict(frames), dict(frames)
    for pair, date in spots:
        one[pair] = spoiled(frames[pair], days.index(date), "volume", -100.0)
        other[pair] = emptied(frames[pair], days.index(date))
    market, with_empty = market_from_frames(one), market_from_frames(other)
    assert market.unusable_rows == {pair: (date,) for pair, date in spots}
    assert with_empty.unusable_rows == {}
    for name in ("days", "open", "high", "low", "close", "volume", "quote_volume"):
        np.testing.assert_array_equal(getattr(market.panel, name), getattr(with_empty.panel, name))
    np.testing.assert_array_equal(market.taker_buy, with_empty.taker_buy)
    got, wanted, plain = run(market), run(with_empty), run(market_from_frames(frames))
    np.testing.assert_array_equal(got.rank, wanted.rank)
    np.testing.assert_array_equal(got.cost, wanted.cost)
    assert got.start == wanted.start
    for length in tf2_market.LOOKBACKS:
        np.testing.assert_array_equal(got.scores[length], wanted.scores[length])
        assert not np.array_equal(got.scores[length], plain.scores[length], equal_nan=True)
        assert (got.cells[length].W != 0.0).any()
        for mine, its in zip(
            (got.cells[length], *got.stale[length]), (wanted.cells[length], *wanted.stale[length]), strict=True
        ):
            for name in ("gross", "cost", "funding", "W", "traded", "exits"):
                np.testing.assert_array_equal(getattr(mine, name), getattr(its, name))
            assert mine.first_invested == its.first_invested


def test_a_first_day_that_is_no_bar_makes_the_pair_a_candidate_one_day_later() -> None:
    frames = flowing(12, dates("2018-01-01", "2018-03-31"))
    pair = NAMES[0]
    first = []
    for rows in (frames[pair], spoiled(frames[pair], 0, "open")):
        scores = run(market_from_frames({**frames, pair: rows})).scores
        first.append([int(np.flatnonzero(np.isfinite(scores[length][:, 0]))[0]) for length in (1, 3, 7, 14)])
    assert first[1] == [day + 1 for day in first[0]]


def test_a_holding_ends_with_the_last_close_before_such_a_row() -> None:
    days = dates("2018-01-01", "2018-03-31")
    frames = flowing(12, days)
    pair, gap = NAMES[0], days.index("2018-02-20")
    plain = run(market_from_frames(frames)).cells[1].W[:, 0]
    got = run(market_from_frames({**frames, pair: spoiled(frames[pair], gap)})).cells[1].W[:, 0]
    assert (plain[gap - 1 : gap + 2] != 0.0).all()
    np.testing.assert_array_equal(got[:gap], plain[:gap])
    assert got[gap] == 0.0


def test_a_zero_price_in_a_file_is_no_bar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tf2_market, "PAIRS", ("ETHBTC",))
    files = {("ETHBTC", "2018-01"): line("2018-01-01") + line("2018-01-02", "0.00000000") + line("2018-01-03")}
    market = tf2_market.load_market(pulls.open_pull(write_pull(tmp_path / "pull", files)))
    assert market.unusable_rows == {"ETHBTC": ("2018-01-02",)}
    assert bar_dates(market, "ETHBTC") == ["2018-01-01", "2018-01-03"]


def test_such_a_row_is_found_behind_rows_that_other_rules_drop() -> None:
    days = dates("2018-07-01", "2018-07-06")
    rows = spoiled(spoiled(frame(days, offsets=[0, 3_600_000, 0, 0, 0, 0]), 4), 5)
    market = market_from_frames({"ETHBTC": frame(days), "SYSBTC": rows})
    assert market.off_midnight == {"SYSBTC": ("2018-07-02",)}
    assert market.removed_days == {"SYSBTC": ("2018-07-03", "2018-07-04")}
    assert market.unusable_rows == {"SYSBTC": ("2018-07-05", "2018-07-06")}
    assert bar_dates(market, "SYSBTC") == ["2018-07-01"]
    assert bar_dates(market, "ETHBTC") == days


def test_erratum_5_takes_no_row_that_another_rule_takes_first() -> None:
    late = spoiled(frame(["2018-10-12", "2018-10-19"]), 1)
    off = spoiled(frame(["2018-01-01", "2018-01-02"], offsets=[0, 3_600_000]), 1)
    removed = spoiled(frame(["2018-07-02", "2018-07-03"]), 1)
    market = market_from_frames({"BCNBTC": late, "ETHBTC": off, "SYSBTC": removed})
    assert market.unusable_rows == {}
    assert market.late_rows == {"BCNBTC": ("2018-10-19",)}
    assert market.off_midnight == {"ETHBTC": ("2018-01-02",)}
    assert market.removed_days == {"SYSBTC": ("2018-07-03",)}
    after = spoiled(frame(["2019-02-22", "2019-02-23"]), 1)
    with pytest.raises(LoaderError, match="^CLOAKBTC 2019-02-23: a row after the end of trading$"):
        market_from_frames({"CLOAKBTC": after})


# The late row


def test_the_late_row_would_be_ranked_in_the_one_day_book(monkeypatch: pytest.MonkeyPatch) -> None:
    days = dates("2018-08-25", "2018-10-25")
    frames = flowing(11, days)
    frames["BCNBTC"] = frame([*dates("2018-08-25", "2018-10-12"), "2018-10-19"], quote=9000.0, share=0.9)

    def weight_on_the_late_day() -> float:
        market = market_from_frames(frames)
        books = run(market)
        target = book.target_weights(books.scores[1], books.rank, book.has_bar(market.panel), U=30, weights="q5")
        return float(target[at(market, "2018-10-19"), market.panel.symbols.index("BCNBTC")])

    assert weight_on_the_late_day() == 0.0
    monkeypatch.setattr(tf2_market, "LATE_ROWS", {})
    monkeypatch.setattr(tf2_market, "LAST_TRADE_DAY", {})
    assert weight_on_the_late_day() > 0.0


# The pull


def write_pull(root: Path, files: Mapping[tuple[str, str], str], dataset: str = "spot-1d-btc") -> Path:
    root.mkdir(parents=True)
    plan = {"dataset": dataset, "historyEnd": HISTORY_END, "symbols": [{"symbol": s} for s in {s for s, _ in files}]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    manifest = []
    for (symbol, period), text in files.items():
        cadence = "monthly" if len(period) == 7 else "daily"
        key = f"data/spot/{cadence}/klines/{symbol}/1d/{symbol}-1d-{period}.zip"
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(f"{symbol}-1d-{period}.csv", text)
        manifest.append({"key": key, "symbol": symbol, "period": period})
    (root / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest), encoding="utf-8")
    return root


def line(date: str, price: str = "10.0") -> str:
    t = day_number(date) * DAY
    return f"{t},{price},11,9,10,100,{t + DAY - 1},1000,7,50,500,0\n"


def test_the_reader_takes_the_dataset_from_this_module_and_its_file_does_not_name_it(tmp_path: Path) -> None:
    assert "spot-1d-btc" not in Path(pulls.__file__).read_text(encoding="utf-8")
    files = {("ETHBTC", "2018-01"): line("2018-01-01")}
    pull = pulls.open_pull(write_pull(tmp_path / "btc", files))
    assert pull.dataset == "spot-1d-btc"
    assert pulls.load_bars(pull, "ETHBTC")["openTime"].tolist() == [day_number("2018-01-01") * DAY]
    with pytest.raises(ValueError, match="unknown dataset"):
        pulls.open_pull(write_pull(tmp_path / "unknown", files, "spot-1d-eth"))
    with pytest.raises(ValueError, match="daily_panel requires"):
        pulls.daily_panel(pull)


def test_load_market_reads_the_pull_and_counts_a_differing_daily_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tf2_market, "PAIRS", ("ETHBTC", "LTCBTC"))
    files = {
        ("ETHBTC", "2018-01"): line("2018-01-01"),
        ("ETHBTC", "2018-01-01"): line("2018-01-01", "10.5"),
        ("LTCBTC", "2018-01"): line("2018-01-02"),
    }
    market = tf2_market.load_market(pulls.open_pull(write_pull(tmp_path / "pull", files)))
    assert market.differing_rows == {"ETHBTC": 1}
    assert market.panel.open[0, 0] == 10.0
    assert bar_dates(market, "LTCBTC") == ["2018-01-02"]


def test_load_market_refuses_another_dataset_and_another_set_of_pairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tf2_market, "PAIRS", ("ETHBTC", "LTCBTC"))
    both = {("ETHBTC", "2018-01"): line("2018-01-01"), ("LTCBTC", "2018-01"): line("2018-01-01")}
    with pytest.raises(LoaderError, match="spot-1d-btc"):
        tf2_market.load_market(pulls.open_pull(write_pull(tmp_path / "other", both, "spot-1d")))
    lacking = {("ETHBTC", "2018-01"): line("2018-01-01")}
    with pytest.raises(LoaderError, match="LTCBTC"):
        tf2_market.load_market(pulls.open_pull(write_pull(tmp_path / "lacking", lacking)))
    extra = {**both, ("XRPBTC", "2018-01"): line("2018-01-01")}
    with pytest.raises(LoaderError, match="XRPBTC"):
        tf2_market.load_market(pulls.open_pull(write_pull(tmp_path / "extra", extra)))


def test_a_file_that_cannot_be_read_is_refused_without_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tf2_market, "PAIRS", ("ETHBTC",))
    files = {("ETHBTC", "2018-01"): line("2018-01-01") + "987.654,1,1,1,1,1\n"}
    pull = pulls.open_pull(write_pull(tmp_path / "pull", files))
    with pytest.raises(LoaderError) as caught:
        tf2_market.load_market(pull)
    assert "987.654" not in str(caught.value) and str(caught.value).startswith("ETHBTC: ")


def test_a_row_without_a_price_in_a_file_stops_the_loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tf2_market, "PAIRS", ("ETHBTC",))
    files = {("ETHBTC", "2018-01"): line("2018-01-01") + line("2018-01-02", "")}
    with pytest.raises(LoaderError, match="^ETHBTC: the reader left out 1 rows or files$"):
        tf2_market.load_market(pulls.open_pull(write_pull(tmp_path / "pull", files)))


# The books


def test_the_start_is_that_of_build_series_and_not_before_2018() -> None:
    market = market_from_frames(flowing(12, dates("2017-11-01", "2018-04-30")))
    books = run(market)
    assert books.start[1] == at(market, "2018-01-01")
    # 128 days of history: the decision of day 127, the fill of day 128.
    assert books.start[30] == 128
    for length in tf2_market.LOOKBACKS:
        series = book.build_series(books.cells[length], books.stale[length], judge_from=at(market, "2018-01-01"))
        assert books.start[length] == series.start
        assert len(books.stale[length]) == 3


def test_a_book_that_never_invests_starts_at_the_number_of_days() -> None:
    market = market_from_frames(flowing(9, dates("2018-01-01", "2018-03-15")))
    books = run(market)
    assert set(books.start.values()) == {len(market.panel.days)}


def test_the_coin_costs_add_up_to_the_cost_of_the_book() -> None:
    days = dates("2018-07-20", "2018-11-10")
    frames = flowing(12, days)
    # ADABTC has the highest taker share after this change, so every invested book is long it. Its last bar is at a
    # month end and its rank falls from 1 to the second tier between the two month ends.
    to_month_end = dates("2018-07-20", "2018-09-30")
    quote = [9000.0 if d < "2018-09-01" else 1.0 for d in to_month_end]
    frames["ADABTC"] = frame(to_month_end, quote=quote, share=0.95)
    frames["ADXBTC"] = frame(dates("2018-07-20", "2018-10-12"), quote=4900.0, share=0.9)
    market = market_from_frames(frames)
    books = run(market)
    end, j = at(market, "2018-09-30"), market.panel.symbols.index("ADABTC")
    assert books.cost[end - 1, j] != books.cost[end, j]
    assert books.cells[1].exits[end] > 0
    assert books.cells[1].exits[at(market, "2018-10-12")] > 0
    for length in tf2_market.LOOKBACKS:
        one = books.cells[length]
        per_coin = tf2_market.cost_per_coin(one, books.cost)
        assert not per_coin[0].any()
        np.testing.assert_allclose(per_coin.sum(axis=1), one.cost, rtol=0.0, atol=1e-12)


def test_invested_tranches_fill_one_a_day_and_end_with_the_last_bars() -> None:
    frames = flowing(12, dates("2018-01-01", "2018-03-01"))
    # This pair has only buys, so it is never a candidate. It carries the panel past the end of the others.
    frames["ZRXBTC"] = frame(dates("2018-01-01", "2018-03-10"), share=1.0)
    market = market_from_frames(frames)
    books = run(market)
    count = tf2_market.invested_tranches(books, market.panel)
    first = books.cells[1].first_invested
    assert first is not None
    assert not count[1][:first].any()
    assert list(count[1][first : first + 7]) == [1, 2, 3, 4, 5, 6, 7]
    end = at(market, "2018-03-01")
    assert count[1][end] == 7
    assert not count[1][end + 1 :].any()
    for length in tf2_market.LOOKBACKS:
        np.testing.assert_array_equal(count[length] > 0, (books.cells[length].W != 0.0).any(axis=1))
