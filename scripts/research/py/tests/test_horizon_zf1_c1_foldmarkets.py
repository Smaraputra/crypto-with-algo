"""Tests of check C1, the fold manifest and markets.json (`checks.check_fold_manifest_and_markets`, command
`foldmarkets`). Every fixture is written under `tmp_path`, no day file is made or read."""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import inspect
import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from horizon.zf1 import checks, data, run
from horizon.zf1.data import DataError

DAYS = data.day_range(data.FIRST_DAY, data.HARD_LAST)
FIRST = data.FIRST_DAY.isoformat()
MARKER = "# ---------------------------------------------------------------- C1, the fold manifest and markets.json"
SECRET_TEXTS = ("987654321", "zzz")
DECIMAL_KEYS = ("supported_price_decimals", "supported_size_decimals")


def d(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def sha_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def line(day: str, value: Any = 0, **extra: Any) -> str:
    return json.dumps({"date": day, "rows_size_price_mismatch": value, "output_sha256": "ab" * 32, **extra})


def manifest_lines(
    *, skip: Iterable[dt.date] = (), overrides: Mapping[dt.date, Any] | None = None, before: Iterable[str] = ()
) -> list[str]:
    """One line per day of the span (value 0 unless overridden, none for a day in `skip`), after the `before` lines."""
    skipped = set(skip)
    values = dict(overrides or {})
    return [*before, *(line(day.isoformat(), values.get(day, 0)) for day in DAYS if day not in skipped)]


def market(
    market_id: int, symbol: Any = "SYM", kind: str = "perp", price: Any = 3, size: Any = 3, drop: tuple[str, ...] = ()
) -> dict[str, Any]:
    entry = {
        "market_id": market_id,
        "symbol": symbol,
        "market_type": kind,
        "supported_price_decimals": price,
        "supported_size_decimals": size,
    }
    return {key: value for key, value in entry.items() if key not in drop}


def clean_markets() -> list[dict[str, Any]]:
    return [market(1, "BTC", price=2, size=4), market(2, "ETH", price=3, size=3), market(3, "SOL", price=1, size=5)]


class Pair(NamedTuple):
    manifest: Path
    manifest_sha: str
    markets: Path
    markets_sha: str

    def args(self) -> tuple[Path, str, Path, str]:
        return self.manifest, self.manifest_sha, self.markets, self.markets_sha


def write_pair(
    folder: Path,
    manifest: str | bytes | None = None,
    entries: list[dict[str, Any]] | None = None,
    **manifest_options: Any,
) -> Pair:
    if manifest is None:
        manifest = "\n".join(manifest_lines(**manifest_options)) + "\n"
    manifest_raw = manifest.encode("utf-8") if isinstance(manifest, str) else manifest
    markets_raw = json.dumps({"order_books": clean_markets() if entries is None else entries}).encode("utf-8")
    (folder / "manifest.jsonl").write_bytes(manifest_raw)
    (folder / "markets.json").write_bytes(markets_raw)
    return Pair(folder / "manifest.jsonl", sha_of(manifest_raw), folder / "markets.json", sha_of(markets_raw))


# ---------------------------------------------------------------- the manifest reader


def test_the_span_is_530_days() -> None:
    assert len(DAYS) == 530 and DAYS[0] == d("2025-01-17") and DAYS[-1] == d("2026-06-30")


def test_every_count_and_list_of_a_rich_manifest(tmp_path: Path) -> None:
    extras = [
        "",
        "   ",
        "not json",
        "[1, 2]",
        '{"x": 1}',
        '{"date": 5}',
        '{"date": "2025-13-01"}',
        '{"date": "20250117", "rows_size_price_mismatch": 0}',
        line("2025-01-16", "zzz"),
        line("2026-07-01", 1.5),
    ]
    earlier = [line("2025-03-04", 5), line("2025-03-05", 0)]
    overrides = {
        d("2025-03-01"): 3,
        d("2025-03-02"): True,
        d("2025-03-03"): -1,
        d("2025-03-05"): 2,
    }
    skip = [d("2025-02-01"), d("2025-02-02")]
    lines = [*extras[:4], *manifest_lines(skip=skip, overrides=overrides, before=earlier), *extras[4:]]
    pair = write_pair(tmp_path, "\n".join(lines) + "\n")
    result = checks.check_fold_manifest_and_markets(*pair.args())
    assert result == {
        "manifest_sha256": pair.manifest_sha,
        "blank_lines": 2,
        "malformed_lines": 6,
        "lines_before_first_day": 1,
        "lines_after_hard_last": 1,
        "repeated_dates": 2,
        "days_in_range": 530,
        "days_without_line": ["2025-02-01", "2025-02-02"],
        "days_bad_value": ["2025-03-02", "2025-03-03"],
        "mismatch_total": 5,
        "days_mismatch_above_zero": [{"date": "2025-03-01", "rows": 3}, {"date": "2025-03-05", "rows": 2}],
        "markets_sha256": pair.markets_sha,
        "perp_markets": 3,
        "decimal_sums": {"6": 3},
        "perp_markets_off": [],
        "fold_and_markets_clean": False,
    }


def test_the_later_line_of_a_date_wins_and_a_dropped_line_is_never_read() -> None:
    raw = "\n".join(
        [
            line("2025-01-20", 7),
            line("2025-01-20", 0),
            '{"date": "2025-01-16", "rows_size_price_mismatch": 9, "note": {"deep": [1, 2]}}',
            line("2026-07-01", "zzz"),
        ]
    ).encode("utf-8")
    read = checks.read_manifest_as_fold_does(raw, "m.jsonl")
    assert (read.blank_lines, read.malformed_lines, read.repeated_dates) == (0, 0, 1)
    assert (read.lines_before_first_day, read.lines_after_hard_last) == (1, 1)
    assert list(read.entries) == [d("2025-01-20")]
    assert read.entries[d("2025-01-20")]["rows_size_price_mismatch"] == 0


def test_a_line_that_cannot_be_parsed_is_malformed_not_an_error() -> None:
    nested = "[" * 200_000
    raw = "\n".join([nested, line("2025-01-20", 0), '{"date": "2025-1-20"}', '{"date": null}']).encode("utf-8")
    read = checks.read_manifest_as_fold_does(raw, "m.jsonl")
    assert read.malformed_lines == 3 and list(read.entries) == [d("2025-01-20")]


def test_a_manifest_that_is_not_utf8_names_the_file_and_no_byte_of_it(tmp_path: Path) -> None:
    raw = line(FIRST).encode("utf-8") + b"\n\xff\xfe leaked-content\n"
    with pytest.raises(DataError) as excinfo:
        checks.read_manifest_as_fold_does(raw, "manifest.jsonl")
    assert "manifest.jsonl" in str(excinfo.value) and "leaked-content" not in str(excinfo.value)
    pair = write_pair(tmp_path, raw)
    with pytest.raises(DataError) as excinfo:
        checks.check_fold_manifest_and_markets(*pair.args())
    assert "manifest.jsonl" in str(excinfo.value) and "leaked-content" not in str(excinfo.value)
    assert "\\xff" not in str(excinfo.value)


# ---------------------------------------------------------------- bad values never reach the record or a message


def test_bad_values_are_never_written(tmp_path: Path) -> None:
    overrides = {
        d("2025-04-01"): -987654321,
        d("2025-04-02"): 987654321.5,
        d("2025-04-03"): "987654321",
        d("2025-04-04"): "zzz",
    }
    entries = [
        market(1, "A", price=-987654321, size=5),
        market(2, "B", price=987654321.5),
        market(3, "C", size="987654321"),
        market(4, "D", size="zzz"),
        market(5, "E", price=3, size=3),
        market(6, "F", price=2, size=4),
    ]
    pair = write_pair(tmp_path, entries=entries, overrides=overrides)
    result = checks.check_fold_manifest_and_markets(*pair.args())
    text = json.dumps(result)
    for secret in SECRET_TEXTS:
        assert secret not in text
    assert result["days_bad_value"] == ["2025-04-01", "2025-04-02", "2025-04-03", "2025-04-04"]
    assert result["mismatch_total"] == 0 and result["days_mismatch_above_zero"] == []
    assert result["decimal_sums"] == {"6": 2}
    both_good = [e for e in entries if all(type(e[k]) is int and e[k] >= 0 for k in DECIMAL_KEYS)]
    assert sum(result["decimal_sums"].values()) == len(both_good) == 2
    assert result["perp_markets_off"] == [
        {"market_id": 1, "symbol": "A", "price_decimals": None, "size_decimals": 5},
        {"market_id": 2, "symbol": "B", "price_decimals": None, "size_decimals": 3},
        {"market_id": 3, "symbol": "C", "price_decimals": 3, "size_decimals": None},
        {"market_id": 4, "symbol": "D", "price_decimals": 3, "size_decimals": None},
    ]
    assert result["fold_and_markets_clean"] is False


def test_no_error_text_holds_a_bad_value(tmp_path: Path) -> None:
    overrides = {d("2025-04-01"): -987654321, d("2025-04-04"): "zzz"}
    pair = write_pair(tmp_path, entries=[market(1, "A", price="zzz", size=-987654321)], overrides=overrides)
    wrong = "0" * 64
    wrong_manifest = (pair.manifest, wrong, pair.markets, pair.markets_sha)
    wrong_markets = (pair.manifest, pair.manifest_sha, pair.markets, wrong)
    for args in (wrong_manifest, wrong_markets):
        with pytest.raises(DataError) as excinfo:
            checks.check_fold_manifest_and_markets(*args)
        for secret in SECRET_TEXTS:
            assert secret not in str(excinfo.value)


# ---------------------------------------------------------------- the two hashes and the two reads


def test_a_manifest_sha256_that_differs_raises_before_any_line_is_parsed(tmp_path: Path) -> None:
    pair = write_pair(tmp_path, "garbage\nmore garbage\n[\n")
    wrong = "f" * 64
    with pytest.raises(DataError, match="the fold manifest differs from the given sha256"):
        checks.check_fold_manifest_and_markets(pair.manifest, wrong, pair.markets, pair.markets_sha)


def test_a_markets_sha256_that_differs_raises_before_the_file_is_parsed(tmp_path: Path) -> None:
    pair = write_pair(tmp_path)
    pair.markets.write_text("this is not json", encoding="utf-8")
    with pytest.raises(DataError, match="markets.json differs from the given sha256"):
        checks.check_fold_manifest_and_markets(*pair.args())


def test_markets_that_change_between_the_two_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pair = write_pair(tmp_path)
    real = data.read_markets

    def changed(path: Path | str) -> tuple[dict[str, Any], str]:
        content, _ = real(path)
        return content, "0" * 64

    monkeypatch.setattr(data, "read_markets", changed)
    with pytest.raises(DataError, match="markets.json changed between reads"):
        checks.check_fold_manifest_and_markets(*pair.args())


def test_the_given_hashes_are_stripped_and_lowered(tmp_path: Path) -> None:
    pair = write_pair(tmp_path)
    result = checks.check_fold_manifest_and_markets(
        pair.manifest, f" {pair.manifest_sha.upper()}\n", pair.markets, f"\t{pair.markets_sha.upper()} "
    )
    assert result["manifest_sha256"] == pair.manifest_sha and result["markets_sha256"] == pair.markets_sha
    assert result["fold_and_markets_clean"] is True


def test_a_day_file_is_refused_as_the_manifest(tmp_path: Path) -> None:
    pair = write_pair(tmp_path)
    folder = tmp_path / "date=2025-01-17"
    folder.mkdir()
    (folder / "manifest.jsonl").write_bytes(pair.manifest.read_bytes())
    inside = folder / "manifest.jsonl"
    with pytest.raises(DataError, match="day file"):
        checks.check_fold_manifest_and_markets(inside, pair.manifest_sha, pair.markets, pair.markets_sha)


# ---------------------------------------------------------------- the markets


def test_decimal_sums_and_the_perp_markets_off(tmp_path: Path) -> None:
    entries = [
        market(7, price=2, size=3, drop=("symbol",)),
        market(1, "BTC", price=2, size=4),
        market(10, "XRP", price=3, size=3),
        market(9, 12, price=3, size=4),
        market(2, "ETH", price=3, size=2),
        market(8, "ETH/USDC", kind="spot", price=2, size=2),
        market(4, "BOOL", price=True, size=5),
        market(3, "SOL", price=3, drop=("supported_size_decimals",)),
        market(6, "STR", price="3", size=3),
        market(5, "FLT", price=3.0, size=3),
    ]
    pair = write_pair(tmp_path, entries=entries)
    result = checks.check_fold_manifest_and_markets(*pair.args())
    assert result["perp_markets"] == 9
    assert result["decimal_sums"] == {"5": 2, "6": 2, "7": 1}
    assert sum(result["decimal_sums"].values()) == 5
    assert result["perp_markets_off"] == [
        {"market_id": 2, "symbol": "ETH", "price_decimals": 3, "size_decimals": 2},
        {"market_id": 3, "symbol": "SOL", "price_decimals": 3, "size_decimals": None},
        {"market_id": 4, "symbol": "BOOL", "price_decimals": None, "size_decimals": 5},
        {"market_id": 5, "symbol": "FLT", "price_decimals": None, "size_decimals": 3},
        {"market_id": 6, "symbol": "STR", "price_decimals": None, "size_decimals": 3},
        {"market_id": 7, "symbol": None, "price_decimals": 2, "size_decimals": 3},
        {"market_id": 9, "symbol": None, "price_decimals": 3, "size_decimals": 4},
    ]
    assert result["fold_and_markets_clean"] is False


def test_a_spot_market_is_not_counted_whatever_it_holds(tmp_path: Path) -> None:
    entries = [*clean_markets(), market(8, "ETH/USDC", kind="spot", price=1, size="zzz")]
    result = checks.check_fold_manifest_and_markets(*write_pair(tmp_path, entries=entries).args())
    assert result["perp_markets"] == 3 and result["perp_markets_off"] == [] and result["decimal_sums"] == {"6": 3}
    assert result["fold_and_markets_clean"] is True


def test_the_expected_sum_is_six() -> None:
    assert checks.DECIMAL_SUM_EXPECTED == 6


# ---------------------------------------------------------------- the flag


def test_a_clean_pair_is_clean(tmp_path: Path) -> None:
    result = checks.check_fold_manifest_and_markets(*write_pair(tmp_path).args())
    assert result["fold_and_markets_clean"] is True
    assert result["days_without_line"] == [] and result["days_bad_value"] == [] and result["malformed_lines"] == 0
    assert result["mismatch_total"] == 0 and result["days_in_range"] == 530


def test_what_the_lock_does_not_count_as_a_defect_leaves_the_flag_true(tmp_path: Path) -> None:
    before = ["", "   ", line("2025-01-16", "zzz"), line("2026-07-01", 4), line("2025-03-04", 5)]
    result = checks.check_fold_manifest_and_markets(*write_pair(tmp_path, before=before).args())
    assert result["blank_lines"] == 2 and result["repeated_dates"] == 1
    assert result["lines_before_first_day"] == 1 and result["lines_after_hard_last"] == 1
    assert result["fold_and_markets_clean"] is True


DEFECTS: dict[str, dict[str, Any]] = {
    "a day without a line": {"skip": [d("2025-06-01")]},
    "a bool value": {"overrides": {d("2025-06-01"): True}},
    "a float value": {"overrides": {d("2025-06-01"): 0.0}},
    "a negative value": {"overrides": {d("2025-06-01"): -1}},
    "a mismatch above zero": {"overrides": {d("2025-06-01"): 1}},
    "a malformed line": {"before": ["garbage"]},
    "a sum of 5": {"entries": [*clean_markets(), market(4, "X", price=2, size=3)]},
    "a sum of 7": {"entries": [*clean_markets(), market(4, "X", price=3, size=4)]},
    "a missing field": {"entries": [*clean_markets(), market(4, "X", drop=("supported_price_decimals",))]},
    "a bool field": {"entries": [*clean_markets(), market(4, "X", size=False)]},
}


@pytest.mark.parametrize("name", list(DEFECTS))
def test_each_single_defect_makes_the_flag_false(tmp_path: Path, name: str) -> None:
    result = checks.check_fold_manifest_and_markets(*write_pair(tmp_path, **DEFECTS[name]).args())
    assert result["fold_and_markets_clean"] is False


# ---------------------------------------------------------------- the command


def foldmarkets_argv(
    pair: Pair, out: Path, manifest_sha: str | None = None, markets_sha: str | None = None
) -> list[str]:
    return [
        "foldmarkets", "--manifest", str(pair.manifest), "--manifest-sha256", manifest_sha or pair.manifest_sha,
        "--markets", str(pair.markets), "--markets-sha256", markets_sha or pair.markets_sha, "--out", str(out),
    ]  # fmt: skip


def test_the_command_prints_a_path_and_a_hash_and_exits_0_on_a_flagged_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pair = write_pair(tmp_path, skip=[d("2025-05-01")])
    out = tmp_path / "records" / "c1_foldmarkets.json"
    argv = foldmarkets_argv(pair, out, f"  {pair.manifest_sha.upper()} ", f"{pair.markets_sha.upper()}\n")
    code = run.run(argv)
    captured = capsys.readouterr()
    assert code == 0 and captured.err == ""
    lines = captured.out.splitlines()
    assert len(lines) == 1
    path, digest = lines[0].split("\t")
    assert path == str(out) and digest == sha_of(out.read_bytes())
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["study"] == "horizon-zf1" and record["stage"] == "A" and record["check"] == "C1"
    assert record["arguments"] == {
        "manifest_file": "manifest.jsonl",
        "manifest_sha256": pair.manifest_sha,
        "markets_file": "markets.json",
        "markets_sha256": pair.markets_sha,
    }
    assert str(tmp_path) not in json.dumps(record)
    assert record["result"]["fold_and_markets_clean"] is False
    assert record["result"]["days_without_line"] == ["2025-05-01"]


def test_the_command_has_no_days_and_no_archive_root(tmp_path: Path) -> None:
    pair = write_pair(tmp_path)
    argv = foldmarkets_argv(pair, tmp_path / "out.json")
    parser = run.build_parser()
    assert parser.parse_args(argv).command == "foldmarkets"
    for extra in (["--days", "2025-01-17:2025-01-18"], ["--archive-root", str(tmp_path)]):
        with pytest.raises(SystemExit):
            parser.parse_args([*argv, *extra])
    for option in ("--manifest", "--manifest-sha256", "--markets", "--markets-sha256", "--out"):
        position = argv.index(option)
        with pytest.raises(SystemExit):
            parser.parse_args(argv[:position] + argv[position + 2 :])


def test_the_command_stops_with_exit_2_on_a_wrong_hash_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pair = write_pair(tmp_path)
    out = tmp_path / "out.json"
    code = run.main(foldmarkets_argv(pair, out, "0" * 64))
    captured = capsys.readouterr()
    assert code == 2 and captured.out == "" and captured.err.startswith("horizon-zf1: ") and not out.exists()


# ---------------------------------------------------------------- static


def _section() -> str:
    text = Path(checks.__file__).read_text(encoding="utf-8")
    assert text.count(MARKER) == 1
    return text.split(MARKER)[1]


def test_the_new_section_imports_nothing_and_names_no_arrow_or_other_module() -> None:
    tree = ast.parse(_section())
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom)]
    roots = {
        node.value.id for node in ast.walk(tree) if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
    }
    # the names `checks.py` imports besides `data`, `dt`, `json`: none of them may be used by the new section
    assert not roots & {"pa", "pq", "pc", "np", "heapq", "re", "fields"}


def test_pyarrow_does_not_occur_in_the_new_functions() -> None:
    for function in (
        checks.read_manifest_as_fold_does,
        checks._manifest_line,
        checks._plain_count,
        checks.check_fold_manifest_and_markets,
    ):
        assert not re.search(r"\b(pa|pq|pc)\b", inspect.getsource(function)), function.__name__
