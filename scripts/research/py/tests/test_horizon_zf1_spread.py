"""Tests for horizon.zf1.spread and the horizon.zf1.run command line, on synthetic fold and archive files."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import data, lock, run, spread
from horizon.zf1.data import DataError
from tests.test_horizon_zf1_a0_support import field_argv
from tests.test_horizon_zf1_checks import SCHEMA, write_day

MONTH_TEXT = re.compile(r"^\d{4}-\d{2}$")

W1_FRI = dt.date(2025, 1, 17)
W2_MON = dt.date(2025, 1, 20)
W3_MON = dt.date(2025, 1, 27)
SELL = 1_000_000

MARKETS = {1: ("BTC", "perp"), 2: ("ETH", "perp"), 3: ("SOL", "perp"), 4: ("FOO", "perp"), 5: ("BTC", "spot")}


def y_of(d: int) -> float:
    return 10_000.0 * d / (SELL + d / 2)


def day_ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


# one entry per minute: None for no print, else (buy minus sell price, gap in ms between the two prints)
Minutes = list[tuple[int, int] | None]


def blocks(*parts: tuple[int, int, int]) -> Minutes:
    out: Minutes = []
    for count, d, gap in parts:
        out.extend([(d, gap)] * count)
    return out


def btc_minutes() -> Minutes:
    return blocks((600, 100, 0), (400, 200, 0), (440, 400, 0))


def eth_minutes() -> Minutes:
    return blocks((100, 50, 2000), (600, 50, 0), (740, 9999, 2001))


def sol_minutes() -> Minutes:
    return [*blocks((499, 100, 0)), *([None] * 941)]


def foo_minutes() -> Minutes:
    return [*blocks((500, 5000, 0)), *([None] * 940)]


def write_fold_day(
    root: Path,
    day: dt.date,
    per_market: dict[int, Minutes],
    sell: int = SELL,
    repeats: dict[int, int] | None = None,
    shift_ms: int = 0,
) -> Path:
    """One fold day. `repeats` writes each row of a market that many times, `shift_ms` moves every minute."""
    cols: dict[str, list[Any]] = {
        k: [] for k in ("market_id", "minute", "last_buy_px", "last_sell_px", "last_buy_ts", "last_sell_ts")
    }
    for market, minutes in per_market.items():
        for k, entry in enumerate(minutes):
            minute = day_ms(day) + 60_000 * k + shift_ms
            for _ in range((repeats or {}).get(market, 1)):
                cols["market_id"].append(market)
                cols["minute"].append(minute)
                if entry is None:
                    cols["last_buy_px"].append(None)
                    cols["last_sell_px"].append(None)
                    cols["last_buy_ts"].append(None)
                    cols["last_sell_ts"].append(None)
                else:
                    d, gap = entry
                    cols["last_buy_px"].append(sell + d)
                    cols["last_sell_px"].append(sell)
                    cols["last_buy_ts"].append(minute + 5_000 + gap)
                    cols["last_sell_ts"].append(minute + 5_000)
    table = pa.table(
        {
            "market_id": pa.array(cols["market_id"], pa.int16()),
            "minute": pa.array(cols["minute"], pa.int64()),
            "last_buy_px": pa.array(cols["last_buy_px"], pa.int64()),
            "last_sell_px": pa.array(cols["last_sell_px"], pa.int64()),
            "last_buy_ts": pa.array(cols["last_buy_ts"], pa.int64()),
            "last_sell_ts": pa.array(cols["last_sell_ts"], pa.int64()),
            "ask_account_id": pa.array([4_242_424_242] * len(cols["minute"]), pa.int64()),
            "taker_fee": pa.array([3] * len(cols["minute"]), pa.int64()),
            "buy_usd": pa.array([1.5] * len(cols["minute"])),
        }
    )
    path = root / "v1" / f"date={day.isoformat()}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path)
    return path


def write_manifest(root: Path, days: list[dt.date]) -> tuple[Path, str]:
    lines = [
        json.dumps(
            {
                "date": d.isoformat(),
                "output_sha256": hashlib.sha256(
                    (root / "v1" / f"date={d.isoformat()}.parquet").read_bytes()
                ).hexdigest(),
            }
        )
        for d in days
    ]
    path = root / "manifest.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def write_markets(root: Path) -> Path:
    path = root / "markets.json"
    path.write_text(
        json.dumps({"order_books": [{"market_id": i, "symbol": s, "market_type": t} for i, (s, t) in MARKETS.items()]})
    )
    return path


def standard_week(root: Path) -> tuple[list[dt.date], Path, str, Path]:
    """Friday 17 (the end of an unjudged week), the whole judged week Monday 20 to Sunday 26, and Monday 27."""
    huge = blocks((1440, 900_000, 0))
    base = {
        1: btc_minutes(),
        2: eth_minutes(),
        3: sol_minutes(),
        4: foo_minutes(),
        5: blocks((1440, 900_000, 0)),
        77: huge,
    }
    days = [W1_FRI + dt.timedelta(days=i) for i in range((W3_MON - W1_FRI).days + 1)]
    for day in days:
        if day == W1_FRI:
            write_fold_day(root, day, {1: huge})
        elif day == W2_MON:
            write_fold_day(root, day, base)
        elif day == W3_MON:
            write_fold_day(root, day, {1: blocks((1440, 100, 0))})
        else:
            write_fold_day(root, day, {1: [None]})
    manifest, sha = write_manifest(root, days)
    return days, manifest, sha, write_markets(root)


def week_of(root: Path, monday: dict[int, Minutes], sell: int = SELL) -> tuple[list[dt.date], Path, str, Path]:
    """A full Monday to Sunday week of fold files: the Monday holds `monday`, the other days hold one empty minute."""
    days = [W2_MON + dt.timedelta(days=i) for i in range(7)]
    write_fold_day(root, days[0], monday, sell=sell)
    for day in days[1:]:
        write_fold_day(root, day, {1: [None]}, sell=sell)
    manifest, sha = write_manifest(root, days)
    return days, manifest, sha, write_markets(root)


def build(root: Path, out: Path, **override: Any) -> tuple[Path, str]:
    days, manifest, sha, markets = standard_week(root)
    args: dict[str, Any] = {"manifest_sha256": sha, "span_first": W2_MON, "days": days, "excluded_months": ()}
    args.update(override)
    return spread.run_spread(root, manifest, markets, out, **args)


def by_week(record: dict[str, Any]) -> dict[tuple[int, str], dict[str, Any]]:
    return {(w["market_id"], w["week_start"]): w for w in record["market_weeks"]}


def test_spread_record_on_a_hand_computed_week(tmp_path: Path) -> None:
    out = tmp_path / "out" / "spread.json"
    path, digest = build(tmp_path, out)
    assert path == out and digest == hashlib.sha256(out.read_bytes()).hexdigest()
    record = json.loads(out.read_text())
    weeks = by_week(record)
    btc = weeks[(1, "2025-01-20")]
    assert btc["minutes"] == 1440 and btc["S_kv"] == pytest.approx(y_of(200))
    eth = weeks[(2, "2025-01-20")]
    assert eth["minutes"] == 700 and eth["S_kv"] == pytest.approx(y_of(50))
    sol = weeks[(3, "2025-01-20")]
    assert sol["minutes"] == 499 and sol["S_kv"] is None and sol["S_star_kv"] is None
    foo = weeks[(4, "2025-01-20")]
    assert foo["minutes"] == 500 and foo["S_kv"] == pytest.approx(y_of(5000))
    s_ref = (y_of(200) + y_of(50)) / 2
    assert record["S_ref"] == pytest.approx(s_ref)
    assert record["SHARE"] == pytest.approx(0.10 / s_ref)
    assert record["S_ref_market_weeks"] == 2
    assert eth["S_star_kv"] == pytest.approx(0.5 * s_ref)
    assert foo["S_star_kv"] == pytest.approx(10 * s_ref)
    assert btc["S_star_kv"] == pytest.approx(y_of(200))
    assert (
        btc["judged_week"]
        and not weeks[(1, "2025-01-27")]["judged_week"]
        and not weeks[(1, "2025-01-13")]["judged_week"]
    )
    assert record["market_weeks_at_floor_judged"] == 1 and record["market_weeks_at_cap_judged"] == 1
    assert record["market_weeks_at_floor_all"] == 1 and record["market_weeks_at_cap_all"] == 2
    assert {w["market_id"] for w in record["market_weeks"]} == {1, 2, 3, 4}
    assert (
        record["arguments"]["span_first"] == "2025-01-20" and record["arguments"]["last_judged_sunday"] == "2025-01-26"
    )
    assert record["arguments"]["fold_columns"] == list(data.FOLD_COLUMNS)
    assert record["markets_sha256"] == hashlib.sha256((tmp_path / "markets.json").read_bytes()).hexdigest()
    assert record["fold_manifest_sha256"] == hashlib.sha256((tmp_path / "manifest.jsonl").read_bytes()).hexdigest()
    assert "4242424242" not in out.read_text()


def test_the_2000_ms_rule_is_inclusive_and_the_500_minute_floor_is_exact(tmp_path: Path) -> None:
    record = json.loads(build(tmp_path, tmp_path / "s.json")[0].read_text())
    weeks = by_week(record)
    # 100 minutes at a gap of exactly 2,000 ms count, 740 at 2,001 ms do not
    assert weeks[(2, "2025-01-20")]["minutes"] == 700
    # 500 minutes measure a spread, 499 do not
    assert weeks[(4, "2025-01-20")]["S_kv"] is not None and weeks[(3, "2025-01-20")]["S_kv"] is None


def test_s_ref_uses_only_btc_eth_and_sol_perps_in_judged_weeks(tmp_path: Path) -> None:
    record = json.loads(build(tmp_path, tmp_path / "s.json")[0].read_text())
    # FOO, the spot market that is also called BTC, an unlisted market and the unjudged weeks do not move S_ref
    s_ref = (y_of(200) + y_of(50)) / 2
    assert record["S_ref"] == pytest.approx(s_ref)
    assert 5 not in {w["market_id"] for w in record["market_weeks"]}
    assert 77 not in {w["market_id"] for w in record["market_weeks"]}


def test_the_spread_reads_exactly_the_six_fold_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []
    original = pq.ParquetFile.read

    def spy(self: pq.ParquetFile, columns: Any = None, *args: Any, **kwargs: Any) -> pa.Table:
        asked.append(columns)
        return original(self, columns, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read", spy)
    build(tmp_path, tmp_path / "s.json")
    assert asked and all(
        c == ["market_id", "minute", "last_buy_px", "last_sell_px", "last_buy_ts", "last_sell_ts"] for c in asked
    )
    assert not any("account" in str(c) or "fee" in str(c) for c in asked)


def test_stop_on_a_manifest_hash_that_differs(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    days, manifest, sha, markets = standard_week(tmp_path)
    with pytest.raises(DataError, match="manifest's sha256 differs"):
        spread.run_spread(
            tmp_path, manifest, markets, out, manifest_sha256="0" * 64, span_first=W2_MON, days=days, excluded_months=()
        )
    assert not out.exists()
    # the pinned hash is compared case-insensitively
    spread.run_spread(
        tmp_path, manifest, markets, out, manifest_sha256=sha.upper(), span_first=W2_MON, days=days, excluded_months=()
    )
    assert out.exists()


def test_stop_on_a_fold_day_file_that_differs_from_its_manifest_line(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    days, manifest, sha, markets = standard_week(tmp_path)
    victim = tmp_path / "v1" / f"date={W3_MON.isoformat()}.parquet"
    victim.write_bytes(victim.read_bytes() + b"0")
    with pytest.raises(DataError, match="differs from its manifest line"):
        spread.run_spread(
            tmp_path, manifest, markets, out, manifest_sha256=sha, span_first=W2_MON, days=days, excluded_months=()
        )
    assert not out.exists()


def test_stop_on_a_missing_fold_day(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    days, manifest, sha, markets = standard_week(tmp_path)
    with pytest.raises(DataError, match="no manifest line"):
        spread.run_spread(
            tmp_path,
            manifest,
            markets,
            out,
            manifest_sha256=sha,
            span_first=W2_MON,
            days=[*days, days[-1] + dt.timedelta(days=1)],
            excluded_months=(),
        )
    assert not out.exists()
    (tmp_path / "v1" / f"date={W2_MON.isoformat()}.parquet").unlink()
    with pytest.raises(DataError, match="missing"):
        spread.run_spread(
            tmp_path, manifest, markets, out, manifest_sha256=sha, span_first=W2_MON, days=days, excluded_months=()
        )
    assert not out.exists()


def test_stop_on_a_day_after_the_hard_last(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    days, manifest, sha, markets = standard_week(tmp_path)
    with pytest.raises(DataError, match="after the hard last day"):
        spread.run_spread(
            tmp_path,
            manifest,
            markets,
            out,
            manifest_sha256=sha,
            span_first=W2_MON,
            days=[*days, dt.date(2026, 7, 1)],
            excluded_months=(),
        )
    assert not out.exists()


@pytest.mark.parametrize("d", [0, -100])
def test_stop_when_s_ref_is_at_or_below_zero(tmp_path: Path, d: int) -> None:
    out = tmp_path / "s.json"
    days, manifest, sha, markets = week_of(tmp_path, {1: blocks((1440, d, 0)), 2: blocks((1440, d, 0))})
    with pytest.raises(DataError, match="S_ref is not finite or at or below zero"):
        spread.run_spread(
            tmp_path, manifest, markets, out, manifest_sha256=sha, span_first=W2_MON, days=days, excluded_months=()
        )
    assert not out.exists()


def test_stop_when_the_reference_markets_have_no_measured_spread(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    days, manifest, sha, markets = week_of(tmp_path, {1: sol_minutes(), 4: foo_minutes()})
    with pytest.raises(DataError, match="S_ref is undefined"):
        spread.run_spread(
            tmp_path, manifest, markets, out, manifest_sha256=sha, span_first=W2_MON, days=days, excluded_months=()
        )
    assert not out.exists()


def test_stop_on_a_price_at_or_below_zero_and_on_a_span_first_that_is_not_a_monday(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    days, manifest, sha, markets = week_of(tmp_path, {1: btc_minutes()}, sell=0)
    with pytest.raises(DataError, match="price at or below zero"):
        spread.run_spread(
            tmp_path, manifest, markets, out, manifest_sha256=sha, span_first=W2_MON, days=days, excluded_months=()
        )
    with pytest.raises(DataError, match="not a Monday"):
        spread.run_spread(
            tmp_path,
            manifest,
            markets,
            out,
            manifest_sha256=sha,
            span_first=dt.date(2025, 1, 21),
            days=days,
            excluded_months=(),
        )
    assert not out.exists()


def test_week_helpers() -> None:
    assert spread.week_start(dt.date(2026, 6, 30)) == dt.date(2026, 6, 29)
    assert spread.last_judged_sunday(dt.date(2026, 6, 30)) == dt.date(2026, 6, 28)
    assert spread.last_judged_sunday(dt.date(2025, 1, 26)) == dt.date(2025, 1, 26)
    assert spread.last_judged_sunday(dt.date(2025, 1, 27)) == dt.date(2025, 1, 26)


# ---------------------------------------------------------------- the command line


def run_cli(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    code = run.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def assert_path_and_hash_only(stdout: str, out: Path) -> None:
    lines = stdout.splitlines()
    assert len(lines) == 1
    path, digest = lines[0].split("\t")
    assert path == str(out)
    assert digest == hashlib.sha256(out.read_bytes()).hexdigest()


def spread_argv(root: Path, manifest: Path, sha: str, markets: Path, out: Path) -> list[str]:
    return [
        "spread", "--fold-root", str(root), "--manifest", str(manifest), "--manifest-sha256", sha,
        "--markets", str(markets), "--span-first", "2025-01-20", "--days", "2025-01-20:2025-01-26", "--out", str(out),
        "--excluded-months", "NONE",
    ]  # fmt: skip


def test_cli_spread_prints_only_a_path_and_a_hash(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _days, manifest, sha, markets = week_of(
        tmp_path, {1: btc_minutes(), 2: eth_minutes(), 3: sol_minutes(), 4: foo_minutes()}
    )
    out = tmp_path / "rec" / "spread.json"
    code, stdout, stderr = run_cli(capsys, spread_argv(tmp_path, manifest, sha, markets, out))
    assert code == 0 and stderr == ""
    assert_path_and_hash_only(stdout, out)
    assert json.loads(out.read_text())["S_ref"] == pytest.approx((y_of(200) + y_of(50)) / 2)


def test_cli_spread_error_prints_nothing_on_stdout_and_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _days, manifest, _sha, markets = week_of(tmp_path, {1: btc_minutes()})
    out = tmp_path / "spread.json"
    code, stdout, stderr = run_cli(capsys, spread_argv(tmp_path, manifest, "f" * 64, markets, out))
    assert code == 2 and stdout == "" and stderr.startswith("horizon-zf1: ") and not out.exists()


def test_cli_checks_print_only_a_path_and_a_hash(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    archive = tmp_path / "archive"
    write_day(archive, W2_MON, [{}, {"maker_fee": 2}, {}])
    markets = write_markets(tmp_path)
    days = "2025-01-20:2025-01-20"
    for name in ("fees", "clock", "accounts"):
        out = tmp_path / f"{name}.json"
        required = field_argv(tmp_path) if name == "accounts" else []
        code, stdout, stderr = run_cli(
            capsys,
            [name, "--archive-root", str(archive), "--markets", str(markets), "--days", days, *required]
            + ["--out", str(out)],
        )
        assert code == 0 and stderr == ""
        assert_path_and_hash_only(stdout, out)
        record = json.loads(out.read_text())
        assert record["study"] == "horizon-zf1" and record["stage"] == "A"
        assert record["arguments"]["markets_sha256"] == hashlib.sha256(markets.read_bytes()).hexdigest()
    out = tmp_path / "schema.json"
    code, stdout, stderr = run_cli(
        capsys, ["schema", "--archive-root", str(archive), "--days", days, "--out", str(out)]
    )
    assert code == 0 and stderr == ""
    assert_path_and_hash_only(stdout, out)


def test_cli_copy_exits_non_zero_but_still_writes_its_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = tmp_path / "archive"
    write_day(archive, W2_MON, [{}])
    path = archive / f"date={W2_MON.isoformat()}.trades.parquet"
    listing = tmp_path / "l.tsv"
    listing.write_text(
        "date\tbytes\tsha256\n"
        f"2025-01-20\t{path.stat().st_size}\t{hashlib.sha256(path.read_bytes()).hexdigest()}\n"
        "2025-01-21\t10\tab\n"
    )
    out = tmp_path / "copy.json"
    argv = ["copy", "--archive-root", str(archive), "--listing", str(listing), "--out", str(out)]
    code, stdout, _ = run_cli(capsys, [*argv, "--days", "2025-01-20:2025-01-21"])
    assert code == 1
    assert_path_and_hash_only(stdout, out)
    assert json.loads(out.read_text())["result"]["missing_in_copy"] == ["2025-01-21"]
    code, stdout, _ = run_cli(capsys, [*argv, "--days", "2025-01-20:2025-01-20"])
    assert code == 0
    assert_path_and_hash_only(stdout, out)


def test_cli_refuses_a_day_after_the_hard_last_and_an_absent_column(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = tmp_path / "archive"
    schema = pa.schema([f for f in SCHEMA if f.name != "maker_fee"])
    write_day(archive, W2_MON, [{}], schema=schema)
    markets = write_markets(tmp_path)
    out = tmp_path / "x.json"
    code, stdout, stderr = run_cli(
        capsys, ["schema", "--archive-root", str(archive), "--days", "2026-06-30:2026-07-01", "--out", str(out)]
    )
    assert code == 2 and stdout == "" and "after the hard last day" in stderr and not out.exists()
    code, stdout, stderr = run_cli(
        capsys,
        [
            "fees", "--archive-root", str(archive), "--markets", str(markets), "--days", "2025-01-20:2025-01-20",
            "--out", str(out),
        ],
    )  # fmt: skip
    assert code == 2 and stdout == "" and "maker_fee" in stderr and "transaction_time" in stderr and not out.exists()


def test_the_command_set_is_stage_a_part_a2_and_part_c_only() -> None:
    parser = run.build_parser()
    sub = next(a for a in parser._actions if getattr(a, "choices", None))
    assert set(sub.choices) == {
        "schema", "foldmarkets", "fees", "clock", "types", "clocknull", "accounts", "copy", "spread", "density",
        "share", "pattern",
    }  # fmt: skip
    for banned in ("run", "dry-run"):
        with pytest.raises(SystemExit):
            parser.parse_args([banned])


# ---------------------------------------------------------------- EXCLUDED_MONTHS (A5)

W_A = dt.date(2025, 1, 20)  # Monday to Sunday 2025-01-20 to 2025-01-26, all January
W_B = dt.date(2025, 1, 27)  # 2025-01-27 to 2025-02-02, January and February
W_C = dt.date(2025, 2, 3)  # 2025-02-03 to 2025-02-09, all February


def three_weeks(root: Path) -> tuple[list[dt.date], Path, str, Path]:
    """Three whole weeks of BTC with a different spread each (d = 100, 200, 400 on the Monday of the week)."""
    days = [W_A + dt.timedelta(days=i) for i in range(21)]
    level = {W_A: 100, W_B: 200, W_C: 400}
    for day in days:
        write_fold_day(root, day, {1: blocks((1440, level[day], 0)) if day in level else [None]})
    manifest, sha = write_manifest(root, days)
    return days, manifest, sha, write_markets(root)


def test_excluded_months_is_an_argument_of_spread() -> None:
    # the module constant is gone, the months are the argument, and the bracket of the lock is filled at S14
    assert not hasattr(spread, "EXCLUDED_MONTHS")
    assert lock.EXCLUDED_MONTHS == tuple(f"2025-{m:02d}" for m in range(1, 13))
    for months in ((), ("2025-02",), ("2025-01", "2025-02")):
        assert isinstance(spread._excluded(months), tuple)
        assert all(MONTH_TEXT.match(m) for m in spread._excluded(months))
    assert spread._excluded(["2025-02"]) == ("2025-02",)


def test_a_week_with_a_day_in_an_excluded_month_is_not_judged_and_leaves_s_ref(tmp_path: Path) -> None:
    days, manifest, sha, markets = three_weeks(tmp_path)

    def record(excluded: Any) -> dict[str, Any]:
        out = tmp_path / "s.json"
        spread.run_spread(
            tmp_path, manifest, markets, out, manifest_sha256=sha, span_first=W_A, days=days, excluded_months=excluded
        )
        return json.loads(out.read_text())

    free = record(())
    assert free["S_ref"] == pytest.approx(y_of(200)) and free["S_ref_market_weeks"] == 3
    assert [w["judged_week"] for w in free["market_weeks"]] == [True, True, True]
    assert free["arguments"]["excluded_months"] == []
    feb = record(("2025-02",))  # W_B has two February days, W_C is all February
    assert [w["judged_week"] for w in feb["market_weeks"]] == [True, False, False]
    assert feb["S_ref"] == pytest.approx(y_of(100)) and feb["S_ref_market_weeks"] == 1
    assert feb["arguments"]["excluded_months"] == ["2025-02"]
    jan = record(["2025-01"])  # W_A and W_B each have a January day
    assert [w["judged_week"] for w in jan["market_weeks"]] == [False, False, True]
    assert jan["S_ref"] == pytest.approx(y_of(400))
    # the spread of an unjudged week is still computed and written
    assert [w["S_kv"] for w in feb["market_weeks"]] == pytest.approx([y_of(100), y_of(200), y_of(400)])
    # both months excluded: no judged week is left to set S_ref
    with pytest.raises(DataError, match="S_ref is undefined"):
        record(("2025-01", "2025-02"))
    for bad in (("2025-1",), ("2025-13",), ("January",), (202502,)):
        with pytest.raises(DataError, match="EXCLUDED_MONTHS"):
            record(bad)


def test_a_call_without_the_months_is_a_type_error_and_none_is_a_data_error(tmp_path: Path) -> None:
    days, manifest, sha, markets = three_weeks(tmp_path)
    out = tmp_path / "s.json"
    base: dict[str, Any] = {"manifest_sha256": sha, "span_first": W_A, "days": days}
    with pytest.raises(TypeError, match="excluded_months"):
        spread.run_spread(tmp_path, manifest, markets, out, **base)
    with pytest.raises(TypeError, match="excluded_months"):
        spread.build_spread_record(tmp_path, manifest, markets, **base)
    with pytest.raises(DataError, match="not filled"):
        spread.run_spread(tmp_path, manifest, markets, out, excluded_months=None, **base)
    with pytest.raises(DataError, match="not filled"):
        spread.build_spread_record(tmp_path, manifest, markets, excluded_months=None, **base)
    assert not out.exists()


def test_week_has_excluded_month_looks_at_all_seven_days() -> None:
    assert spread.week_has_excluded_month(W_B, ("2025-02",)) and spread.week_has_excluded_month(W_B, ("2025-01",))
    assert not spread.week_has_excluded_month(W_A, ("2025-02",)) and not spread.week_has_excluded_month(W_A, ())
    assert spread.week_has_excluded_month(dt.date(2025, 12, 29), ("2026-01",))


# ---------------------------------------------------------------- whole weeks and distinct minutes (A6)


def _refuse(tmp_path: Path, days: list[dt.date], span_first: dt.date = W2_MON) -> ValueError:
    with pytest.raises(ValueError) as info:
        spread.build_spread_record(
            tmp_path,
            tmp_path / "m.jsonl",
            tmp_path / "k.json",
            manifest_sha256="0" * 64,
            span_first=span_first,
            days=days,
            excluded_months=(),
        )
    return info.value


def test_a_judged_week_without_all_seven_days_a_duplicate_and_a_stray_day_are_refused(tmp_path: Path) -> None:
    week = [W2_MON + dt.timedelta(days=i) for i in range(7)]
    problems = {
        "a day missing inside the week": [*week[:2], *week[3:]],
        "the first judged week starts late": week[1:] + [W3_MON],
        "a duplicate date": [*week, week[-1], W3_MON],
        "a day that is outside the week": [*week, W3_MON + dt.timedelta(days=7)],
        "days out of order": [week[1], week[0], *week[2:], W3_MON],
    }
    for name, days in problems.items():
        error = _refuse(tmp_path, days)
        assert isinstance(error, data.DayListError), name
        assert "2025" not in str(error), name
    with pytest.raises(DataError, match="after the hard last day"):
        _refuse(tmp_path, [*week, dt.date(2026, 7, 1)])
    assert "more than once" in str(_refuse(tmp_path, [*week, week[-1], W3_MON]))
    assert "whole" in str(_refuse(tmp_path, week[1:] + [W3_MON]))


def test_the_command_line_refuses_a_partial_judged_week_without_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _days, manifest, sha, markets = week_of(tmp_path, {1: btc_minutes(), 2: eth_minutes()})
    out = tmp_path / "rec" / "spread.json"
    argv = spread_argv(tmp_path, manifest, sha, markets, out)
    argv[argv.index("2025-01-20:2025-01-26")] = "2025-01-21:2025-01-26"
    code, stdout, stderr = run_cli(capsys, argv)
    assert code == 2 and stdout == "" and "start after --span-first" in stderr and not out.exists()


def test_the_500_minute_threshold_counts_distinct_minutes_not_rows(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    days = [W2_MON + dt.timedelta(days=i) for i in range(7)]
    per_market = {1: btc_minutes(), 4: blocks((250, 100, 0)), 3: blocks((499, 100, 0))}
    write_fold_day(tmp_path, days[0], per_market, repeats={4: 2, 3: 3})  # 500 rows for FOO, 1,497 for SOL
    for day in days[1:]:
        write_fold_day(tmp_path, day, {1: [None]})
    manifest, sha = write_manifest(tmp_path, days)
    markets = write_markets(tmp_path)
    spread.run_spread(
        tmp_path, manifest, markets, out, manifest_sha256=sha, span_first=W2_MON, days=days, excluded_months=()
    )
    weeks = by_week(json.loads(out.read_text()))
    assert weeks[(4, "2025-01-20")]["minutes"] == 250 and weeks[(4, "2025-01-20")]["S_kv"] is None
    assert weeks[(3, "2025-01-20")]["minutes"] == 499 and weeks[(3, "2025-01-20")]["S_kv"] is None
    assert weeks[(1, "2025-01-20")]["minutes"] == 1440 and weeks[(1, "2025-01-20")]["S_kv"] is not None


def test_two_rows_of_one_market_and_minute_that_disagree_stop_the_command(tmp_path: Path) -> None:
    day = W2_MON
    minute = day_ms(day)
    table = pa.table(
        {
            "market_id": pa.array([1, 1], pa.int16()),
            "minute": pa.array([minute, minute], pa.int64()),
            "last_buy_px": pa.array([SELL + 100, SELL + 200], pa.int64()),
            "last_sell_px": pa.array([SELL, SELL], pa.int64()),
            "last_buy_ts": pa.array([minute + 1, minute + 1], pa.int64()),
            "last_sell_ts": pa.array([minute + 1, minute + 1], pa.int64()),
        }
    )
    with pytest.raises(DataError, match="disagree"):
        spread._minute_spreads(table, np.array([1]), day)
    same = table.set_column(2, "last_buy_px", pa.array([SELL + 100, SELL + 100], pa.int64()))
    assert spread._minute_spreads(same, np.array([1]), day)[1].tolist() == pytest.approx([y_of(100)])


@pytest.mark.parametrize("shift_ms", [-60_000, 86_400_000 - 60_000 * 1439])
def test_a_fold_minute_outside_its_files_utc_day_stops_the_command(tmp_path: Path, shift_ms: int) -> None:
    days = [W2_MON + dt.timedelta(days=i) for i in range(7)]
    write_fold_day(tmp_path, days[0], {1: btc_minutes()}, shift_ms=shift_ms)
    for day in days[1:]:
        write_fold_day(tmp_path, day, {1: [None]})
    manifest, sha = write_manifest(tmp_path, days)
    out = tmp_path / "s.json"
    with pytest.raises(DataError, match="minute outside its file's UTC day"):
        spread.run_spread(
            tmp_path,
            manifest,
            write_markets(tmp_path),
            out,
            manifest_sha256=sha,
            span_first=W2_MON,
            days=days,
            excluded_months=(),
        )
    assert not out.exists()
