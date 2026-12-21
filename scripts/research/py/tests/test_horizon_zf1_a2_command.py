"""Tests of the commands `density` and `share` of horizon.zf1.run (Part A2): the options, the records they write, what
they print, what they refuse, and that no spread value and no account id reaches a record, stdout or stderr. The fixture
is a small archive written under `tmp_path` (see the support module for its chains and their hand-computed counts).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import data, density, fields, lock, run, skeleton
from tests.test_horizon_zf1_a0_support import RULE6_SETS, write_sets
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, assert_no_account_id, micros, pr, write_files
from tests.test_horizon_zf1_a2_support import (
    CMD_WEEK,
    Fixture,
    argv_of,
    assert_native,
    assert_path_and_hash_only,
    command_fixture,
    command_spread_rows,
    density_options,
    floats_of,
    make_parameters,
    make_spread_record,
    run_cli,
    run_density,
    spread_values,
    units,
    write_json,
)

ENVELOPE_KEYS = {"study", "stage", "check", "arguments", "result", "run"}
RESULT_KEYS = {
    "parameters",
    "perp_markets",
    "eligible_count",
    "spread_without_prints",
    "skeleton_counts",
    "entries",
    "c5",
}
ARGUMENT_KEYS = {
    "archive_root",
    "markets",
    "sets",
    "span_first",
    "clock_column",
    "clock_unit",
    "maker_fee_column",
    "taker_fee_column",
    "event_rule",
    "d_z_us",
    "d_p_by_fee",
    "excluded_months",
    "spread_record",
    "spread_record_sha256",
    "out",
}
ENTRY_KEYS = {
    "market_id",
    "symbol",
    "week_start",
    "judged_prints",
    "covered",
    "coverage_ok",
    "spread_minutes",
    "eligible",
    "legs",
}
LEG_KEYS = {"n_def_z", "n_def_p", "n_undef_z", "n_undef_p", "cells", "units_by_class", "W"}
C5_KEYS = {
    "trade_rows",
    "perp",
    "other_types",
    "unlisted",
    "null_rows",
    "other_pass",
    "clause_b",
    "fee_rows_by_day",
}
SHARE_ENVELOPE_KEYS = {"study", "stage", "check", "arguments", "result"}
SHARE_ARGUMENT_KEYS = {"density_record", "density_record_sha256", "non_crypto", "non_crypto_sha256", "out"}
SHARE_RESULT_KEYS = {"non_crypto", "non_crypto_source", "lock_non_crypto", "min_cells_week", "min_weeks", "legs"}
SHARE_LEG_KEYS = {
    "weeks",
    "kept_weeks",
    "kept_week_count",
    "meets_min_weeks",
    "markets_ever_eligible",
    "units_by_class",
    "kept_weight",
    "share_reason",
    "share_btc",
    "share_eth",
    "share_non_crypto",
    "largest_markets",
    "mean_week_share",
}
WEEK_START = "2026-06-22"


def leg(n_def_z: int, n_def_p: int, cells: int, by_class: dict[str, int], weight: float) -> dict[str, Any]:
    return {
        "n_def_z": n_def_z,
        "n_def_p": n_def_p,
        "n_undef_z": 0,
        "n_undef_p": 0,
        "cells": cells,
        "units_by_class": by_class,
        "W": weight,
    }


@pytest.fixture
def fix(tmp_path: Path) -> Fixture:
    return command_fixture(tmp_path)


def fresh(tmp_path: Path, name: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    return folder


# ---------------------------------------------------------------- the record the command writes


def test_the_density_command_writes_the_record_worked_out_by_hand(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    envelope, out, digest, spread_record = run_density(capsys, fix, "a")
    assert set(envelope) == ENVELOPE_KEYS
    assert (envelope["study"], envelope["stage"], envelope["check"]) == ("horizon-zf1", "B", "C5 and rule 2 item 6")
    result = envelope["result"]
    assert set(result) == RESULT_KEYS
    assert result["perp_markets"] == [[1, "BTC"], [2, "ETH"]]
    assert result["entries"] == [
        {
            "market_id": 1,
            "symbol": "BTC",
            "week_start": WEEK_START,
            "judged_prints": 20,
            "covered": 16,
            "coverage_ok": True,
            "spread_minutes": 9_001,
            "eligible": True,
            "legs": {
                "M": leg(8, 8, 1, units(z=8, p=8, other=4), 4.0),
                "T": leg(10, 6, 1, units(z=10, p=6, other=4), 3.75),
            },
        },
        {
            "market_id": 2,
            "symbol": "ETH",
            "week_start": WEEK_START,
            "judged_prints": 16,
            "covered": 12,
            "coverage_ok": False,
            "spread_minutes": 8_002,
            "eligible": False,
            "legs": {
                "M": leg(0, 0, 0, units(other=16), 0.0),
                "T": leg(0, 0, 0, units(other=16), 0.0),
            },
        },
    ]
    assert result["eligible_count"] == 1
    # the spread row of market 2 in the week of 2026-06-29 has no print in the perp pass
    assert result["spread_without_prints"] == 1
    assert result["skeleton_counts"]["market_scope"] == "perp"
    assert result["skeleton_counts"]["complete"] is True
    assert result["skeleton_counts"]["files_read"] == 10
    assert density.eligible_market_weeks(result) == frozenset({(1, CMD_WEEK)})
    assert json.loads(out.read_text()) == envelope
    assert hashlib.sha256(out.read_bytes()).hexdigest() == digest
    assert_native(envelope)
    assert spread_record["market_weeks"]


def test_the_parameters_of_the_record_hold_the_values_of_the_run(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    envelope, _, _, _ = run_density(capsys, fix, "a")
    parameters = envelope["result"]["parameters"]
    assert set(parameters) == set(make_parameters())
    spread_sha = envelope["arguments"]["spread_record_sha256"]
    assert parameters["span_first"] == "2026-06-22"
    assert (parameters["first_day"], parameters["last_day"]) == ("2026-06-21", "2026-06-30")
    assert parameters["excluded_months"] == []
    assert (parameters["event_rule"], parameters["d_z_us"]) == ("order", 300_000)
    # the hold map comes from rule 6 of the lock (the taker P key "200"), no option names a hold
    assert parameters["d_p_by_fee"] == {"200": 150_000}
    assert (parameters["clock_column"], parameters["clock_unit"]) == ("transaction_time", "us")
    assert (parameters["maker_fee_column"], parameters["taker_fee_column"]) == ("maker_fee", "taker_fee")
    assert parameters["spread_record_sha256"] == spread_sha
    assert parameters["markets_sha256"] == fix.markets_sha
    assert parameters["fee_sets"]["maker"] == {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]}
    assert parameters["fee_sets"]["taker"] == {"P": ["200"], "PLUS": ["50"], "ADV": ["7"]}
    assert parameters["spread_min_minutes"] == 500
    assert parameters["cover_min"] == "4/5"
    for name in ("sets_sha256", "package_digest"):
        assert len(parameters[name]) == 64 and set(parameters[name]) <= set("0123456789abcdef")
    # the package digest is built as the lock text's header builds `lock_digest()`
    digest = hashlib.sha256()
    for path in sorted(Path(run.__file__).resolve().parent.glob("*.py"), key=lambda p: p.name):
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    assert parameters["package_digest"] == digest.hexdigest() == run.package_digest()


def test_the_arguments_hold_file_names_and_values_and_no_folder(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    envelope, _, _, _ = run_density(capsys, fix, "a")
    arguments = envelope["arguments"]
    assert set(arguments) == ARGUMENT_KEYS
    assert arguments["archive_root"] == "archive"
    assert (arguments["markets"], arguments["sets"]) == ("markets.json", "sets.json")
    assert arguments["spread_record"] == "spread_a.json" and arguments["out"] == "density_a.json"
    assert arguments["excluded_months"] == "NONE"
    assert (arguments["d_z_us"], arguments["d_p_by_fee"]) == (300_000, {"200": 150_000})
    assert not any("/" in v for v in arguments.values() if isinstance(v, str))
    assert str(fix.root) not in json.dumps(envelope)


def test_the_run_block_names_the_platform_the_unit_and_the_two_passes(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    envelope, _, _, _ = run_density(capsys, fix, "a")
    block = envelope["run"]
    assert set(block) == {"platform", "max_rss_unit", "passes"}
    assert block["platform"] == sys.platform
    assert block["max_rss_unit"] == ("bytes" if sys.platform == "darwin" else "KiB")
    assert set(block["passes"]) == {"perp", "other"}
    for part in block["passes"].values():
        assert set(part) == {"wall_seconds", "max_rss", "files_read"}
        assert isinstance(part["wall_seconds"], float) and part["wall_seconds"] >= 0.0
        assert type(part["max_rss"]) is int and part["max_rss"] > 0
        assert part["files_read"] == 10


def test_check_c5_holds_the_launch_counts_of_the_days_that_have_no_file_as_missing(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    envelope, _, _, _ = run_density(capsys, fix, "a")
    launch = envelope["result"]["c5"]["fee_rows_by_day"]
    assert set(launch) == {"days_read", "days_missing", "flat_fee_keys", "days"}
    assert launch["flat_fee_keys"] == {"maker": "20", "taker": "200"}
    # the fixture's archive ends before the launch days, so none is read and the record says so
    assert launch["days_read"] == 0 and launch["days"] == {}
    assert launch["days_missing"] == [f"2026-02-{day:02d}" for day in range(1, 16)]


def test_check_c5_counts_the_launch_days_by_fee_key_and_does_not_change_the_walk(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    plain, _, _, _ = run_density(capsys, fix, "plain")
    first, last = dt.date(2026, 2, 1), dt.date(2026, 2, 15)
    write_files(
        fix.archive,
        {
            first: [
                pr(first, 1, micros(first, 12), market=1, maker_fee=20, taker_fee=200),
                pr(first, 2, micros(first, 12, 1), market=1, maker_fee=20, taker_fee=200),
                pr(first, 3, micros(first, 12, 2), market=1, maker_fee=0, taker_fee=0),
                pr(first, 4, micros(first, 12, 3), market=3, maker_fee=20, taker_fee=200),  # a spot market: not counted
            ],
            last: [pr(last, 5, micros(last, 12), market=2, maker_fee=0, taker_fee=None)],
        },
    )
    record, _, _, _ = run_density(capsys, fix, "launch")
    launch = record["result"]["c5"]["fee_rows_by_day"]
    assert launch["days_read"] == 2
    assert launch["days_missing"] == [f"2026-02-{day:02d}" for day in range(2, 15)]
    assert launch["days"]["2026-02-01"] == {
        "maker": {"20": 2, "null": 0},
        "taker": {"200": 2, "null": 0},
        "flat": {"maker": 2, "taker": 2},
        "tier": {"maker": 0, "taker": 0},
    }
    assert launch["days"]["2026-02-15"] == {
        "maker": {"20": 0, "null": 0},
        "taker": {"200": 0, "null": 1},
        "flat": {"maker": 0, "taker": 0},
        "tier": {"maker": 0, "taker": 0},
    }
    # the launch days are a count of the record and no input of the walk: the rest of the record does not change, and
    # the density comparison of Part D2 ignores the whole section
    for name in ("entries", "skeleton_counts", "parameters", "eligible_count"):
        assert record["result"][name] == plain["result"][name], name
    assert density.density_problems(record["result"], plain["result"]) == ()


def test_check_c5_counts_the_trade_rows_and_the_clause_a_of_the_other_markets(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    envelope, _, _, _ = run_density(capsys, fix, "a")
    c5 = envelope["result"]["c5"]
    assert set(c5) == C5_KEYS
    assert c5["trade_rows"] == 84
    assert c5["perp"] == {"rows": 36, "markets": {"1": 20, "2": 16}}
    assert c5["other_types"] == {
        "spot": {
            "rows": 28,
            "markets": {"3": 20, "4": 8},
            "above_one_percent": True,
            "markets_above_one_percent": [3, 4],
        }
    }
    assert c5["unlisted"] == {
        "rows": 20,
        "markets": {"77": 20},
        "above_one_percent": True,
        "markets_above_one_percent": [77],
    }
    assert c5["null_rows"] == 0
    assert c5["clause_b"] == "not testable: the spread record holds perp markets only"
    assert c5["other_pass"] == {
        "stopped": False,
        "market_weeks": [
            {
                "market_id": 3,
                "market_type": "spot",
                "week_start": WEEK_START,
                "judged_prints": 20,
                "covered": 16,
                "coverage_ok": True,
            },
            {
                "market_id": 4,
                "market_type": "spot",
                "week_start": WEEK_START,
                "judged_prints": 6,
                "covered": 0,
                "coverage_ok": False,
            },
            {
                "market_id": 77,
                "market_type": "unlisted",
                "week_start": WEEK_START,
                "judged_prints": 20,
                "covered": 16,
                "coverage_ok": True,
            },
        ],
        "markets_meeting_clause_a": [3, 77],
    }


def test_a_stop_of_the_other_pass_is_written_into_the_record_and_the_perp_part_is_whole(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    stopped = command_fixture(tmp_path, null_id_in_spot=True)
    envelope, _, _, _ = run_density(capsys, stopped, "stop")
    result = envelope["result"]
    other = result["c5"]["other_pass"]
    assert other["stopped"] is True and set(other) == {"stopped", "text"}
    assert "required-field stop of the other scope" in other["text"] and "null id" in other["text"]
    assert envelope["run"]["passes"]["other"]["files_read"] is None
    assert envelope["run"]["passes"]["perp"]["files_read"] == 10
    assert [e["market_id"] for e in result["entries"]] == [1, 2]
    assert result["entries"][0]["legs"]["M"] == leg(8, 8, 1, units(z=8, p=8, other=4), 4.0)
    assert result["eligible_count"] == 1
    assert_no_account_id(json.dumps(envelope))


# ---------------------------------------------------------------- the same inputs, the same record


def test_two_runs_on_the_same_inputs_write_the_same_result_and_density_problems_finds_nothing(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    first, _, _, _ = run_density(capsys, fix, "one")
    second, _, _, _ = run_density(capsys, fix, "two")
    # the spread record is the same, so `parameters.spread_record_sha256` is the same too
    assert first["result"] == second["result"]
    assert density.density_problems(first["result"], second["result"]) == ()
    assert density.density_problems(second["result"], first["result"]) == ()


# ---------------------------------------------------------------- no spread value in the record (check 6)


def test_no_float_of_the_record_is_a_spread_value_and_a_changed_spread_changes_nothing_but_the_hash(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    base, _, _, spread_a = run_density(capsys, fix, "a")
    # every value the spread record derives from the spreads is different in the second record
    other, _, _, spread_b = run_density(
        capsys,
        fix,
        "b",
        scale=1.7,
        S_ref_market_weeks=11,
        market_weeks_at_floor_judged=5,
        market_weeks_at_cap_judged=6,
        market_weeks_at_floor_all=7,
        market_weeks_at_cap_all=8,
    )
    assert spread_values(spread_a) & spread_values(spread_b) == set()
    for envelope, record in ((base, spread_a), (other, spread_b)):
        assert not set(floats_of(envelope)) & spread_values(record)
        text = json.dumps(envelope)
        for value in spread_values(record):
            assert repr(value) not in text
        for name in ("S_kv", "S_star_kv", "S_ref", "SHARE", "S_ref_market_weeks", "market_weeks_at"):
            assert name not in text
    first, second = json.loads(json.dumps(base)), json.loads(json.dumps(other))
    hashes = [envelope["result"]["parameters"]["spread_record_sha256"] for envelope in (first, second)]
    assert hashes[0] != hashes[1]
    # the envelopes differ only in that parameter, in `arguments` (the spread record's name and hash) and in `run`
    for envelope in (first, second):
        del envelope["result"]["parameters"]["spread_record_sha256"], envelope["arguments"], envelope["run"]
    assert first == second
    assert density.density_problems(base["result"], other["result"]) == ()


def test_the_record_holds_only_the_whitelisted_keys_at_every_level(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    envelope, _, _, _ = run_density(capsys, fix, "a")
    result = envelope["result"]
    assert set(envelope) == ENVELOPE_KEYS and set(result) == RESULT_KEYS
    assert set(result["skeleton_counts"]) == set(skeleton.SkeletonCounts(market_scope="perp").as_dict())
    assert set(result["parameters"]) == set(make_parameters())
    for entry in result["entries"]:
        assert set(entry) == ENTRY_KEYS
        for part in entry["legs"].values():
            assert set(part) == LEG_KEYS
            assert set(part["units_by_class"]) == set(units())
    assert set(result["c5"]) == C5_KEYS
    assert set(result["c5"]["other_pass"]) == {"stopped", "market_weeks", "markets_meeting_clause_a"}
    for row in result["c5"]["other_pass"]["market_weeks"]:
        assert set(row) == {"market_id", "market_type", "week_start", "judged_prints", "covered", "coverage_ok"}


# ---------------------------------------------------------------- the command line (check 19)


def test_stdout_is_one_line_with_the_path_and_the_hash_and_nothing_goes_to_stderr(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    spread = make_spread_record(fix.markets_sha, command_spread_rows())
    path = fix.root / "spread.json"
    sha = write_json(path, spread)
    out = fix.root / "out.json"
    code, stdout, stderr = run_cli(capsys, argv_of("density", density_options(fix, path, sha, out)))
    assert (code, stderr) == (0, "")
    assert_path_and_hash_only(stdout, out)
    assert stdout.endswith("\n") and stdout.count("\n") == 1


def test_every_option_of_density_is_required_and_there_is_no_days_option(fix: Fixture) -> None:
    spread = make_spread_record(fix.markets_sha, command_spread_rows())
    path = fix.root / "spread.json"
    sha = write_json(path, spread)
    options = density_options(fix, path, sha, fix.root / "out.json")
    assert len(options) == 14
    assert "--d-p-us" not in options
    for name in options:
        fewer = {k: v for k, v in options.items() if k != name}
        with pytest.raises(SystemExit):
            run.build_parser().parse_args(argv_of("density", fewer))
    with pytest.raises(SystemExit):
        run.build_parser().parse_args(argv_of("density", {**options, "--days": "2026-06-21:2026-06-30"}))
    with pytest.raises(SystemExit):
        run.build_parser().parse_args(argv_of("density", {**options, "--event-rule": "other"}))
    parsed = run.build_parser().parse_args(argv_of("density", options))
    assert (parsed.command, parsed.d_z_us) == ("density", 300_000)
    assert not hasattr(parsed, "days") and not hasattr(parsed, "d_p_us")
    with pytest.raises(SystemExit):
        run.build_parser().parse_args(argv_of("density", {**options, "--d-p-us": "140000"}))


def test_the_hold_map_is_rule_6_restricted_to_the_taker_p_keys_of_the_sets() -> None:
    sets = fields.parse_sets(
        {"maker": {"P": ["20"]}, "taker": {"P": ["280", "196", "200"], "PLUS": ["50"], "ADV": ["7"]}}
    )
    assert run.hold_map(sets) == {"196": 140_000, "200": 150_000, "280": 200_000}
    assert type(run.hold_map(sets)) is dict
    # a taker P class with no key holds no hold, and so does a role with no P class
    assert run.hold_map(fields.parse_sets({"maker": {"P": ["20"]}, "taker": {"PLUS": ["50"]}})) == {}


def test_a_taker_p_key_that_rule_6_gives_no_hold_stops_the_command_before_any_archive_file_is_opened(
    capsys: pytest.CaptureFixture[str], fix: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def opened(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("an archive file was opened")

    monkeypatch.setattr(data, "read_day", opened)
    write_sets(fix.root, {"maker": RULE6_SETS["maker"], "taker": {"P": ["200", "555"], "PLUS": ["50"], "ADV": ["7"]}})
    spread = make_spread_record(fix.markets_sha, command_spread_rows())
    path = fix.root / "spread.json"
    sha = write_json(path, spread)
    out = fix.root / "out.json"
    code, stdout, stderr = run_cli(capsys, argv_of("density", density_options(fix, path, sha, out)))
    assert (code, stdout) == (2, "")
    assert stderr == "horizon-zf1: the taker fee key 555 of class P has no hold in rule 6 of the lock, refused\n"
    assert not out.exists()


def test_every_option_of_share_is_required() -> None:
    options = {
        "--density-record": "d.json",
        "--density-record-sha256": "0" * 64,
        "--non-crypto": "n.json",
        "--out": "o.json",
    }
    for name in options:
        with pytest.raises(SystemExit):
            run.build_parser().parse_args(argv_of("share", {k: v for k, v in options.items() if k != name}))
    assert run.build_parser().parse_args(argv_of("share", options)).command == "share"


def test_stage_a_commands_still_write_stage_a_and_stage_b_commands_write_stage_b() -> None:
    assert run.STAGE == "A" and run.STAGE_B == "B"
    assert run._envelope("C1", {}, {})["stage"] == "A"
    assert run._envelope("C5", {}, {}, stage=run.STAGE_B)["stage"] == "B"
    assert set(run._envelope("C1", {}, {})) == {"study", "stage", "check", "arguments", "result"}


def test_a_refused_input_writes_no_record_and_prints_the_text_only(
    capsys: pytest.CaptureFixture[str], fix: Fixture
) -> None:
    spread = make_spread_record(fix.markets_sha, command_spread_rows())
    path = fix.root / "spread.json"
    sha = write_json(path, spread)
    out = fix.root / "out.json"
    options = density_options(fix, path, sha, out)
    code, stdout, stderr = run_cli(capsys, argv_of("density", {**options, "--spread-record-sha256": "0" * 64}))
    assert (code, stdout) == (2, "")
    assert stderr == "horizon-zf1: spread record: the sha256 differs from the given sha256\n"
    assert not out.exists()
    code, stdout, stderr = run_cli(capsys, argv_of("density", {**options, "--span-first": "2026-06-15"}))
    assert (code, stdout, out.exists()) == (2, "", False)
    code, stdout, stderr = run_cli(capsys, argv_of("density", {**options, "--excluded-months": "2026-05"}))
    assert (code, stdout, out.exists()) == (2, "", False)
    assert stderr == "horizon-zf1: spread record: arguments.excluded_months differs from --excluded-months\n"


# ---------------------------------------------------------------- the share command


def write_non_crypto(folder: Path, content: Any, name: str = "non_crypto.json") -> tuple[Path, str]:
    path = folder / name
    return path, write_json(path, content)


def run_share(
    capsys: pytest.CaptureFixture[str], density_path: Path, density_sha: str, non_crypto: Path, out: Path
) -> tuple[int, str, str]:
    options = {
        "--density-record": str(density_path),
        "--density-record-sha256": density_sha,
        "--non-crypto": str(non_crypto),
        "--out": str(out),
    }
    return run_cli(capsys, argv_of("share", options))


def test_the_share_command_writes_the_table_of_the_density_record(
    capsys: pytest.CaptureFixture[str], fix: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope, density_path, density_sha, _ = run_density(capsys, fix, "a")
    non_crypto, non_crypto_sha = write_non_crypto(fix.root, {"2": "ETH"})
    out = fix.root / "share.json"
    monkeypatch.setattr(lock, "NON_CRYPTO", None)
    code, stdout, stderr = run_share(capsys, density_path, density_sha, non_crypto, out)
    assert (code, stderr) == (0, "")
    assert_path_and_hash_only(stdout, out)
    written = json.loads(out.read_text())
    assert set(written) == SHARE_ENVELOPE_KEYS
    assert (written["study"], written["stage"], written["check"]) == ("horizon-zf1", "B", "C8")
    assert written["arguments"] == {
        "density_record": "density_a.json",
        "density_record_sha256": density_sha,
        "non_crypto": "non_crypto.json",
        "non_crypto_sha256": non_crypto_sha,
        "out": "share.json",
    }
    table = written["result"]
    assert set(table) == SHARE_RESULT_KEYS
    assert table == density.build_share_table(envelope["result"], non_crypto={2: "ETH"})
    assert table["non_crypto"] == {"2": "ETH"} and table["lock_non_crypto"] == "unfilled"
    # one eligible market-week, one usable cell: the week is not kept
    for name, weight, by_class in (
        ("M", 4.0, units(z=8, p=8, other=4)),
        ("T", 3.75, units(z=10, p=6, other=4)),
    ):
        part = table["legs"][name]
        assert set(part) == SHARE_LEG_KEYS
        assert part["weeks"] == [
            {
                "week_start": WEEK_START,
                "eligible_markets": {"count": 1, "ids": [1]},
                "usable_cells": 1,
                "kept": False,
                "weight": weight,
                "market_shares": [[1, 1.0]],
                "btc_eth_share": 1.0,
                "share_reason": None,
            }
        ]
        assert part["kept_weeks"] == [] and part["meets_min_weeks"] is False
        assert part["units_by_class"] == {"kept_weeks": units(), "all_eligible": by_class}
        assert part["kept_weight"] == 0.0 and part["share_reason"] == "no weight"
        assert (part["share_btc"], part["share_eth"], part["share_non_crypto"]) == (None, None, None)
        assert part["largest_markets"] == []
        assert part["mean_week_share"] is None
    assert_native(written)
    assert not set(floats_of(written)) & spread_values(
        make_spread_record(fix.markets_sha, command_spread_rows(), scale=1.0)
    )


def test_the_share_command_reads_a_density_record_whose_bytes_are_hashed(
    capsys: pytest.CaptureFixture[str], fix: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, density_path, density_sha, _ = run_density(capsys, fix, "a")
    non_crypto, _ = write_non_crypto(fix.root, {})
    out = fix.root / "share.json"
    monkeypatch.setattr(lock, "NON_CRYPTO", None)
    code, stdout, stderr = run_share(capsys, density_path, "0" * 64, non_crypto, out)
    assert (code, stdout, out.exists()) == (2, "", False)
    assert stderr == "horizon-zf1: the density record's sha256 differs from --density-record-sha256\n"
    # an upper-case hash with a space around it is the same hash
    code, stdout, stderr = run_share(capsys, density_path, f" {density_sha.upper()} ", non_crypto, out)
    assert (code, stderr) == (0, "")
    assert json.loads(out.read_text())["result"]["lock_non_crypto"] == "unfilled"


@pytest.mark.parametrize(
    "payload",
    [
        {"study": "horizon-zf1", "stage": "A", "check": "C5 and rule 2 item 6", "result": {}},
        {"study": "horizon-zf1", "stage": "B", "check": "C8", "result": {}},
        {"study": "other", "stage": "B", "check": "C5 and rule 2 item 6", "result": {}},
        {"study": "horizon-zf1", "stage": "B", "check": "C5 and rule 2 item 6", "result": []},
        [],
    ],
)
def test_the_share_command_refuses_a_file_that_is_not_a_stage_b_density_envelope(
    capsys: pytest.CaptureFixture[str], fix: Fixture, payload: Any
) -> None:
    path = fix.root / "not_density.json"
    sha = write_json(path, payload)
    non_crypto, _ = write_non_crypto(fix.root, {})
    out = fix.root / "share.json"
    code, stdout, stderr = run_share(capsys, path, sha, non_crypto, out)
    assert (code, stdout, out.exists()) == (2, "", False)
    assert stderr == "horizon-zf1: the density record is not a stage B envelope of the check C5\n"


@pytest.mark.parametrize(
    ("content", "text"),
    [
        ([], "the non-crypto file must be a JSON object of market ids to symbols"),
        ({"x": "BTC"}, "the non-crypto file holds a key that is not a decimal market id"),
        ({"-1": "BTC"}, "the non-crypto file holds a key that is not a decimal market id"),
        ({"1": ""}, "the non-crypto file holds a symbol that is not a non-empty string"),
        ({"1": 5}, "the non-crypto file holds a symbol that is not a non-empty string"),
        ({"1": "BTC", "01": "BTC"}, "the non-crypto file names one market id twice"),
        (
            {"7": "SOL"},
            "the share table is refused: non_crypto holds a market id that is not a perp market of the density record",
        ),
        (
            {"1": "ETH"},
            "the share table is refused: non_crypto holds a symbol that differs from the symbol of its perp market",
        ),
    ],
)
def test_the_share_command_refuses_a_non_crypto_file_that_is_wrong_and_the_text_holds_no_value(
    capsys: pytest.CaptureFixture[str], fix: Fixture, content: Any, text: str
) -> None:
    _, density_path, density_sha, _ = run_density(capsys, fix, "a")
    non_crypto, _ = write_non_crypto(fix.root, content)
    out = fix.root / "share.json"
    code, stdout, stderr = run_share(capsys, density_path, density_sha, non_crypto, out)
    assert (code, stdout, out.exists()) == (2, "", False)
    assert stderr == f"horizon-zf1: {text}\n"


# ---------------------------------------------------------------- no account id anywhere (check 22)


def written_text(fix: Fixture) -> str:
    return "".join(path.read_text() for path in sorted(fix.root.glob("*.json")) if path.parent == fix.root)


def test_no_account_id_reaches_stdout_stderr_or_a_written_file_on_the_success_paths(
    capsys: pytest.CaptureFixture[str], fix: Fixture, tmp_path: Path
) -> None:
    envelope, density_path, density_sha, _ = run_density(capsys, fix, "a")
    non_crypto, _ = write_non_crypto(fix.root, {"2": "ETH"})
    code, stdout, stderr = run_share(capsys, density_path, density_sha, non_crypto, fix.root / "share.json")
    assert code == 0
    for text in (stdout, stderr, written_text(fix), json.dumps(envelope)):
        assert_no_account_id(text)
    # the accounts of the fixture exist in the archive only, in the form that `assert_no_account_id` looks for
    assert str(ACCOUNT + 1) not in written_text(fix)
    stopped = command_fixture(fresh(tmp_path, "stopped"), null_id_in_spot=True)
    run_density(capsys, stopped, "stop")
    assert_no_account_id(written_text(stopped))


def test_an_error_of_another_class_is_reported_by_its_class_name_and_never_by_its_text(
    capsys: pytest.CaptureFixture[str], fix: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise KeyError(ACCOUNT + 1)

    monkeypatch.setattr(skeleton, "_taker_events", fail)
    spread = make_spread_record(fix.markets_sha, command_spread_rows())
    path = fix.root / "spread.json"
    sha = write_json(path, spread)
    out = fix.root / "out.json"
    code, stdout, stderr = run_cli(capsys, argv_of("density", density_options(fix, path, sha, out)))
    assert (code, stdout, stderr) == (2, "", "horizon-zf1: KeyError\n")
    assert not out.exists()
    assert_no_account_id(stdout + stderr)


def test_an_error_of_another_class_in_the_second_pass_is_not_written_into_the_record_and_names_its_class_only(
    capsys: pytest.CaptureFixture[str], fix: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check 7: only a DataError of the other pass is the record's business. The perp pass runs unchanged, the same
    function raises a KeyError that holds an account id only for the scope other (the pass's counts carry the scope of
    its config)."""
    real = skeleton._taker_events
    raised: list[str] = []

    def fail_in_other(prints: Any, centre: int, rule: str, counts: Any, month: str) -> Any:
        if counts.market_scope == "other":
            raised.append(counts.market_scope)
            raise KeyError(ACCOUNT + 1)
        return real(prints, centre, rule, counts, month)

    monkeypatch.setattr(skeleton, "_taker_events", fail_in_other)
    spread = make_spread_record(fix.markets_sha, command_spread_rows())
    path = fix.root / "spread.json"
    sha = write_json(path, spread)
    out = fix.root / "out.json"
    code, stdout, stderr = run_cli(capsys, argv_of("density", density_options(fix, path, sha, out)))
    assert raised, "the second pass never reached the forced error"
    assert (code, stdout, stderr) == (2, "", "horizon-zf1: KeyError\n")
    assert not out.exists()
    assert_no_account_id(stdout)
    assert_no_account_id(stderr)
