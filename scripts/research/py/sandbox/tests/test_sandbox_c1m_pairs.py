"""Tests for sandbox.checks.c1m_pairs: the pairs list from `pairs.csv` and the exchangeInfo copy (build brief 30g).

Every file here is synthetic and lives under `tmp_path`. No real pull, export or data folder is read.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import stat
from pathlib import Path
from typing import Any

import pytest

from sandbox.checks import c1m_pairs as cp

HEADER = list(cp.PAIRS_HEADER)


def row(
    perp: str,
    spot: str,
    kind: str,
    multiplier: str = "1",
    overlap_1d: str = "400",
) -> list[str]:
    return [perp, spot, kind, multiplier, "9000", "380", "9000", overlap_1d, "2022-01-01", "2024-12-31"]


def csv_bytes(rows: list[list[str]], header: list[str] | None = None) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER if header is None else header)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def info_bytes(entries: list[dict[str, Any]]) -> bytes:
    return json.dumps({"symbols": entries}).encode("utf-8")


def entry(symbol: str, base: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"symbol": symbol, "onboardDate": 1_600_000_000_000, "status": "TRADING"}
    if base is not None:
        out["baseAsset"] = base
    return out


ROWS = [
    row("ZZZUSDT", "ZZZUSDT", "same"),
    row("BTCUSDT", "BTCUSDT", "same"),
    row("GONEUSDT", "GONEUSDT", "same"),
    row("1000SHIBUSDT", "SHIBUSDT", "stripped", "1000"),
    row("1000PEPEUSDT", "PEPEUSDT", "stripped", "1000"),
    row("1000000MOGUSDT", "MOGUSDT", "stripped", "1000000"),
    row("1MBABYDOGEUSDT", "BABYDOGEUSDT", "stripped", "1000000"),
    row("1000DELISTUSDT", "DELISTUSDT", "stripped", "1000"),
    row("NOSPOTUSDT", "", "none", ""),
    row("NONEKINDUSDT", "", "none", "", overlap_1d=""),
    row("NOOVERLAPUSDT", "NOOVERLAPUSDT", "same", "1", overlap_1d="0"),
]

ENTRIES = [
    entry("BTCUSDT", "BTC"),
    entry("ZZZUSDT", "ZZZ"),
    entry("1000SHIBUSDT", "1000SHIB"),
    entry("1000PEPEUSDT", "1000PEPEWRONG"),
    entry("1000000MOGUSDT", "1000000MOG"),
    entry("1MBABYDOGEUSDT", "1MBABYDOGE"),
    entry("NOBASEUSDT"),
    entry("GONEUSDT"),
    entry("NOSPOTUSDT", "NOSPOT"),
]


def write_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rows: list[list[str]] | None = None,
    entries: list[dict[str, Any]] | None = None,
    header: list[str] | None = None,
) -> tuple[Path, Path, Path]:
    pairs_path = tmp_path / "pairs.csv"
    info_path = tmp_path / "exchange-info.json"
    pairs_path.write_bytes(csv_bytes(ROWS if rows is None else rows, header))
    data = info_bytes(ENTRIES if entries is None else entries)
    info_path.write_bytes(data)
    monkeypatch.setattr(cp, "EXCHANGE_INFO_SHA256_PREFIX", hashlib.sha256(data).hexdigest()[:8])
    return pairs_path, info_path, tmp_path / "out" / "c1m_pairs.json"


def run(pairs_path: Path, info_path: Path, out: Path) -> int:
    out.parent.mkdir(exist_ok=True)
    return cp.main(["--pairs-csv", str(pairs_path), "--exchange-info", str(info_path), "--out", str(out)])


def build() -> dict[str, Any]:
    return cp.build_pairs(cp.read_pairs_rows(csv_bytes(ROWS)), ENTRIES)


def pair_of(document: dict[str, Any], perp: str) -> dict[str, Any]:
    return next(entry for entry in document["pairs"] if entry["perp"] == perp)


def reason_of(document: dict[str, Any], perp: str) -> str:
    return next(entry["reason"] for entry in document["unpaired"] if entry["perp"] == perp)


def test_same_pair_present_and_absent_in_the_copy() -> None:
    document = build()
    assert pair_of(document, "BTCUSDT") == {
        "perp": "BTCUSDT",
        "spot": "BTCUSDT",
        "multiplier": 1,
        "kind": "same",
        "nameOnly": False,
    }
    # GONEUSDT is in the copy without a baseAsset, which reads as absent, so it is paired by name only.
    assert pair_of(document, "GONEUSDT")["nameOnly"] is True
    assert pair_of(document, "GONEUSDT")["kind"] == "same"


def test_prefix_pair_with_matching_base_asset() -> None:
    shib = pair_of(build(), "1000SHIBUSDT")
    assert shib == {
        "perp": "1000SHIBUSDT",
        "spot": "SHIBUSDT",
        "multiplier": 1000,
        "kind": "prefix",
        "nameOnly": False,
    }


def test_prefix_pair_with_mismatching_base_asset_is_unpaired() -> None:
    document = build()
    assert reason_of(document, "1000PEPEUSDT") == cp.REASON_BASE_MISMATCH
    assert all(entry["perp"] != "1000PEPEUSDT" for entry in document["pairs"])


def test_million_prefixes() -> None:
    document = build()
    mog = pair_of(document, "1000000MOGUSDT")
    baby = pair_of(document, "1MBABYDOGEUSDT")
    assert (mog["multiplier"], mog["kind"], mog["nameOnly"]) == (1_000_000, "prefix", False)
    assert (baby["multiplier"], baby["kind"], baby["nameOnly"]) == (1_000_000, "prefix", False)


def test_prefix_perp_absent_from_the_copy_is_name_only() -> None:
    delisted = pair_of(build(), "1000DELISTUSDT")
    assert delisted["nameOnly"] is True
    assert delisted["multiplier"] == 1000


def test_perp_with_no_spot_is_unpaired() -> None:
    document = build()
    assert reason_of(document, "NOSPOTUSDT") == cp.REASON_NO_SPOT
    assert reason_of(document, "NONEKINDUSDT") == cp.REASON_NO_SPOT


def test_perp_with_zero_overlap_is_unpaired() -> None:
    assert reason_of(build(), "NOOVERLAPUSDT") == cp.REASON_NO_OVERLAP


def test_lists_are_sorted_by_perp() -> None:
    document = build()
    for name in ("pairs", "unpaired"):
        perps = [entry["perp"] for entry in document[name]]
        assert perps == sorted(perps)
    assert [entry["perp"] for entry in document["pairs"]][:2] == ["1000000MOGUSDT", "1000DELISTUSDT"]


def test_counts() -> None:
    counts = build()["counts"]
    assert counts["pairs"] == 7
    assert counts["same"] == 3
    assert counts["prefix"] == 4
    assert counts["nameOnly"] == 2
    assert counts["unpaired"] == 4
    assert counts["unpairedByReason"] == {
        cp.REASON_NO_SPOT: 2,
        cp.REASON_NO_OVERLAP: 1,
        cp.REASON_BASE_MISMATCH: 1,
    }
    assert counts["pairs"] + counts["unpaired"] == len(ROWS)


def test_document_keys_and_rule_text() -> None:
    document = build()
    assert set(document) == {"rule", "perpExchangeInfoSha256", "pairsCsvSha256", "pairs", "unpaired", "counts"}
    assert document["rule"] == "names and dates only, see C1m brief draft 4, section Pairs of perp and spot"
    assert set(document["pairs"][0]) == {"perp", "spot", "multiplier", "kind", "nameOnly"}
    assert set(document["unpaired"][0]) == {"perp", "reason"}


def test_duplicate_perp_is_refused() -> None:
    data = csv_bytes([row("BTCUSDT", "BTCUSDT", "same"), row("BTCUSDT", "BTCUSDT", "same")])
    with pytest.raises(cp.BadInput, match="duplicate perp BTCUSDT"):
        cp.read_pairs_rows(data)
    with pytest.raises(cp.BadInput, match="duplicate perp BTCUSDT"):
        cp.build_pairs(
            [dict(zip(HEADER, row("BTCUSDT", "BTCUSDT", "same"), strict=True))] * 2,
            ENTRIES,
        )


def test_wrong_header_is_refused() -> None:
    swapped = [HEADER[1], HEADER[0], *HEADER[2:]]
    with pytest.raises(cp.BadInput, match="header"):
        cp.read_pairs_rows(csv_bytes([], swapped))
    with pytest.raises(cp.BadInput, match="header"):
        cp.read_pairs_rows(csv_bytes([], HEADER[:-1]))
    with pytest.raises(cp.BadInput, match="empty"):
        cp.read_pairs_rows(b"")


def test_wrong_field_count_is_refused() -> None:
    short = row("BTCUSDT", "BTCUSDT", "same")[:-1]
    with pytest.raises(cp.BadInput, match="9 fields"):
        cp.read_pairs_rows(csv_bytes([short]))
    with pytest.raises(cp.BadInput, match="11 fields"):
        cp.read_pairs_rows(csv_bytes([[*row("BTCUSDT", "BTCUSDT", "same"), "x"]]))


def test_multiplier_that_disagrees_with_the_prefix_is_refused() -> None:
    rows = cp.read_pairs_rows(csv_bytes([row("1000SHIBUSDT", "SHIBUSDT", "stripped", "1")]))
    with pytest.raises(cp.BadInput, match="1000SHIBUSDT"):
        cp.build_pairs(rows, ENTRIES)
    rows = cp.read_pairs_rows(csv_bytes([row("1MBABYDOGEUSDT", "BABYDOGEUSDT", "stripped", "1000")]))
    with pytest.raises(cp.BadInput, match="1MBABYDOGEUSDT"):
        cp.build_pairs(rows, ENTRIES)
    rows = cp.read_pairs_rows(csv_bytes([row("BTCUSDT", "BTCUSDT", "same", "1000")]))
    with pytest.raises(cp.BadInput, match="BTCUSDT"):
        cp.build_pairs(rows, ENTRIES)


def test_name_that_disagrees_with_the_map_kind_is_refused() -> None:
    rows = cp.read_pairs_rows(csv_bytes([row("BTCUSDT", "ETHUSDT", "same")]))
    with pytest.raises(cp.BadInput, match="BTCUSDT"):
        cp.build_pairs(rows, ENTRIES)
    rows = cp.read_pairs_rows(csv_bytes([row("SHIBUSDT", "SHIBUSDT", "stripped", "1000")]))
    with pytest.raises(cp.BadInput, match="SHIBUSDT"):
        cp.build_pairs(rows, ENTRIES)


def test_unknown_map_kind_and_bad_numbers_are_refused() -> None:
    rows = cp.read_pairs_rows(csv_bytes([row("BTCUSDT", "BTCUSDT", "prefix")]))
    with pytest.raises(cp.BadInput, match="mapKind"):
        cp.build_pairs(rows, ENTRIES)
    rows = cp.read_pairs_rows(csv_bytes([row("BTCUSDT", "BTCUSDT", "same", overlap_1d="many")]))
    with pytest.raises(cp.BadInput, match="overlap1dBars"):
        cp.build_pairs(rows, ENTRIES)


def test_stripped_spot_without_usdt_suffix_is_refused_when_the_perp_is_in_the_copy() -> None:
    rows = cp.read_pairs_rows(csv_bytes([row("1000SHIBUSDT", "SHIB", "stripped", "1000")]))
    # perp "1000SHIBUSDT" is not prefix + "SHIB", so the name check refuses first.
    with pytest.raises(cp.BadInput, match="1000SHIBUSDT"):
        cp.build_pairs(rows, ENTRIES)
    rows = cp.read_pairs_rows(csv_bytes([row("1000SHIB", "SHIB", "stripped", "1000")]))
    with pytest.raises(cp.BadInput, match="does not end in USDT"):
        cp.build_pairs(rows, [entry("1000SHIB", "1000SHIB")])


def test_exchange_entries_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(cp.BadInput, match="no `symbol`"):
        cp.build_pairs([], [{"baseAsset": "BTC"}])
    with pytest.raises(cp.BadInput, match="twice"):
        cp.build_pairs([], [entry("BTCUSDT", "BTC"), entry("BTCUSDT", "BTC")])
    for document in ({"symbols": {}}, [], {"symbols": [{"baseAsset": "BTC"}]}):
        data = json.dumps(document).encode()
        monkeypatch.setattr(cp, "EXCHANGE_INFO_SHA256_PREFIX", hashlib.sha256(data).hexdigest()[:8])
        with pytest.raises(cp.BadInput, match="symbols"):
            cp.read_exchange_entries(data)


def test_exchange_info_hash_must_start_with_the_constant(monkeypatch: pytest.MonkeyPatch) -> None:
    data = info_bytes(ENTRIES)
    monkeypatch.setattr(cp, "EXCHANGE_INFO_SHA256_PREFIX", "0" * 8)
    with pytest.raises(cp.BadInput, match="sha256"):
        cp.read_exchange_entries(data)
    monkeypatch.setattr(cp, "EXCHANGE_INFO_SHA256_PREFIX", hashlib.sha256(data).hexdigest()[:8])
    assert len(cp.read_exchange_entries(data)) == len(ENTRIES)


def test_the_real_constant_is_the_one_the_brief_names() -> None:
    assert cp.EXCHANGE_INFO_SHA256_PREFIX == "d06adf13"


def test_main_refuses_a_wrong_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pairs_path, info_path, out = write_inputs(tmp_path, monkeypatch)
    monkeypatch.setattr(cp, "EXCHANGE_INFO_SHA256_PREFIX", "0" * 8)
    assert run(pairs_path, info_path, out) == 2
    assert not out.exists()
    assert "sha256" in capsys.readouterr().err


def test_main_writes_the_file_and_prints_counts_and_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pairs_path, info_path, out = write_inputs(tmp_path, monkeypatch)
    assert run(pairs_path, info_path, out) == 0
    data = out.read_bytes()
    assert data.endswith(b"}\n")
    assert not data.endswith(b"\n\n")
    assert stat.S_IMODE(out.stat().st_mode) == 0o444
    document = json.loads(data)
    assert document["perpExchangeInfoSha256"] == hashlib.sha256(info_path.read_bytes()).hexdigest()
    assert document["pairsCsvSha256"] == hashlib.sha256(pairs_path.read_bytes()).hexdigest()
    assert data == (json.dumps(document, sort_keys=True, indent=1) + "\n").encode("utf-8")
    printed = capsys.readouterr().out
    assert f"sha256 {hashlib.sha256(data).hexdigest()}" in printed
    assert "pairs 7" in printed
    assert "unpaired 4" in printed
    assert "2022-01-01" not in printed


def test_same_inputs_give_identical_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pairs_path, info_path, out = write_inputs(tmp_path, monkeypatch)
    assert run(pairs_path, info_path, out) == 0
    second = tmp_path / "second.json"
    assert run(pairs_path, info_path, second) == 0
    assert out.read_bytes() == second.read_bytes()
    # The row order of the CSV and the entry order of the copy do not change the bytes.
    pairs_path.write_bytes(csv_bytes(list(reversed(ROWS))))
    third = tmp_path / "third.json"
    assert run(pairs_path, info_path, third) == 0
    first_doc = json.loads(out.read_bytes())
    third_doc = json.loads(third.read_bytes())
    first_doc.pop("pairsCsvSha256")
    third_doc.pop("pairsCsvSha256")
    assert first_doc == third_doc


def test_existing_out_is_refused_and_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pairs_path, info_path, out = write_inputs(tmp_path, monkeypatch)
    out.parent.mkdir()
    out.write_bytes(b"keep me")
    assert run(pairs_path, info_path, out) == 2
    assert out.read_bytes() == b"keep me"
    assert "already exists" in capsys.readouterr().err


def test_main_refuses_a_wrong_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pairs_path, info_path, out = write_inputs(tmp_path, monkeypatch, header=[*HEADER[:-1], "other"])
    assert run(pairs_path, info_path, out) == 2
    assert not out.exists()
    assert "header" in capsys.readouterr().err


def test_main_refuses_a_missing_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pairs_path, info_path, out = write_inputs(tmp_path, monkeypatch)
    pairs_path.unlink()
    assert run(pairs_path, info_path, out) == 2
    assert not out.exists()
