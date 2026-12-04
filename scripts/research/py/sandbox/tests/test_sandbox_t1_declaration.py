"""Tests for sandbox.t1_declaration: the grid, the ids, the controls, the declaration and its command line."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from sandbox import runner
from sandbox import t1_declaration as decl

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64
HEX_E = "e" * 64
FINGERPRINTS = {"um-1h": HEX_A, "um-1d": HEX_B, "um-funding": HEX_C, "research-p3c": HEX_D}

ENTRY_IDS = (
    "ma10-50",
    "ma20-100",
    "ma50-200",
    "don20",
    "don55",
    "don100",
    "tsm30",
    "tsm90",
    "zs20-2",
    "zs20-3",
    "zs50-2",
    "zs50-3",
    "rsi14-20",
    "rsi14-30",
)
EXIT_IDS = ("t10", "t40", "sig", "tr2", "tr4", "s2sig", "s2tp4", "s2t40")


def good_fields() -> dict[str, object]:
    return {
        "module_seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "calibration_seed": decl.CALIBRATION_SEED,
        "counts": {"cells": 336, "trialLines": 672, "controls": 3, "charged": 675},
        "fingerprints": dict(FINGERPRINTS),
        "code_digest": HEX_A,
    }


def base_hash() -> str:
    return decl.declaration_hash(decl.build_declaration(FINGERPRINTS, HEX_A))


# 1. The axes and the grid


def test_the_axes_follow_the_grid_table() -> None:
    assert decl.TIMEFRAMES == ("1h", "4h", "1d")
    assert tuple(e for e, _ in decl.ENTRIES) == ENTRY_IDS
    families = dict(decl.ENTRIES)
    assert [families[e] for e in ENTRY_IDS[:8]] == ["trend"] * 8
    assert [families[e] for e in ENTRY_IDS[8:]] == ["mean_reversion"] * 6
    assert tuple(decl.EXITS) == EXIT_IDS
    assert decl.SIZES == ("f",)
    assert decl.DELAYS == (0, 1)


def test_the_exit_table_holds_each_component_and_parameter() -> None:
    expected = {
        "t10": ("time", None, None, None, 10),
        "t40": ("time", None, None, None, 40),
        "sig": ("signal", None, None, None, None),
        "tr2": ("trail", None, None, 2, None),
        "tr4": ("trail", None, None, 4, None),
        "s2sig": ("stop+signal", 2, None, None, None),
        "s2tp4": ("stop+target", 2, 4, None, None),
        "s2t40": ("stop+time", 2, None, None, 40),
    }
    for exit_id, (kind, stop, target, trail, time_bars) in expected.items():
        row = decl.EXITS[exit_id]
        assert dict(row) == {"kind": kind, "stop": stop, "target": target, "trail": trail, "timeBars": time_bars}


def test_the_seeds_are_declared_and_distinct_from_every_seed_in_use() -> None:
    assert (decl.MODULE_SEED, decl.SIGN_SEED, decl.CALIBRATION_SEED) == (20261220, 20261221, 20261222)
    in_use = set(range(20261201, 20261209))
    in_use |= {20261210, 20261211, 20261212}
    retired = {20261209}
    for seed in (decl.MODULE_SEED, decl.SIGN_SEED, decl.CALIBRATION_SEED):
        assert seed not in in_use
        assert seed not in retired
    assert len({decl.MODULE_SEED, decl.SIGN_SEED, decl.CALIBRATION_SEED}) == 3


def test_the_counts_and_the_fixed_order() -> None:
    cells = decl.expand_cells()
    lines = decl.trial_lines()
    controls = decl.control_ids()
    assert len(cells) == 336 == decl.N_CELLS
    assert len(lines) == 672 == decl.N_TRIAL_LINES
    assert len(controls) == 3 == decl.N_CONTROLS
    assert len(lines) + len(controls) == 675 == decl.N_CHARGED
    assert all(c.delay == 0 for c in cells)
    assert lines[:336] == cells
    assert all(c.delay == 1 for c in lines[336:])
    assert [(c.entry, c.exit, c.timeframe, c.size) for c in lines[336:]] == [
        (c.entry, c.exit, c.timeframe, c.size) for c in cells
    ]
    # The order, written out here: timeframes outermost, then entries, then exits.
    expected = [(tf, e, x) for tf in ("1h", "4h", "1d") for e in ENTRY_IDS for x in EXIT_IDS]
    assert [(c.timeframe, c.entry, c.exit) for c in cells] == expected
    assert cells[0] == decl.Cell("ma10-50", "t10", "1h", "f", 0)
    assert cells[-1] == decl.Cell("rsi14-30", "s2t40", "1d", "f", 0)
    assert decl.expand_cells() == cells
    assert decl.trial_lines() == lines
    assert controls == ("t1-baseline-1h", "t1-baseline-4h", "t1-baseline-1d")


def test_every_id_is_unique_matches_the_pattern_and_starts_with_t1() -> None:
    ids = [decl.cell_id(c) for c in decl.trial_lines()] + list(decl.control_ids())
    assert len(ids) == len(set(ids)) == 675
    pattern = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    assert all(pattern.fullmatch(i) for i in ids)
    assert all(i.startswith("t1-") for i in ids)
    assert not any(i.startswith(("x1-", "m1-")) for i in ids)
    assert decl.cell_id(decl.Cell("ma20-100", "s2tp4", "4h", "f", 0)) == "t1-ma20-100-s2tp4-4h-f-d0"
    assert decl.cell_id(decl.Cell("rsi14-30", "t10", "1d", "f", 1)) == "t1-rsi14-30-t10-1d-f-d1"


def test_the_record_id_pattern_is_the_runners() -> None:
    source = (Path(runner.__file__)).read_text(encoding="utf-8")
    assert f're.compile(r"{decl.RECORD_ID_PATTERN}")' in source
    assert decl.RECORD_ID_PATTERN == r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"


def test_every_id_round_trips() -> None:
    for cell in decl.trial_lines():
        assert decl.parse_cell_id(decl.cell_id(cell)) == cell
    assert decl.parse_cell_id("t1-zs20-2-sig-1d-f-d1") == decl.Cell("zs20-2", "sig", "1d", "f", 1)
    assert decl.parse_cell_id("t1-ma50-200-s2sig-1h-f-d0") == decl.Cell("ma50-200", "s2sig", "1h", "f", 0)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "t1-baseline-1h",
        "t1-ma20-100-s2tp4-4h-f",
        "t1-ma20-100-s2tp4-4h-f-d2",
        "t1-ma20-100-s2tp4-4h-f-d00",
        "t1-ma20-100-s2tp4-4h-f-d0 ",
        "T1-ma20-100-s2tp4-4h-f-d0",
        "x1-ma20-100-s2tp4-4h-f-d0",
        "t1-ma20-101-s2tp4-4h-f-d0",
        "t1-ma20-100-t20-4h-f-d0",
        "t1-ma20-100-s2tp4-1w-f-d0",
        "t1-ma20-100-s2tp4-4h-v-d0",
        "t1-ma20-100-s2tp4-4h-f-d0-extra",
        "t1-ma20-100-4h-f-d0",
    ],
)
def test_parse_cell_id_refuses_what_does_not_round_trip(text: str) -> None:
    with pytest.raises(decl.DeclarationError):
        decl.parse_cell_id(text)


def test_cell_id_refuses_an_id_outside_the_record_pattern() -> None:
    with pytest.raises(decl.DeclarationError):
        decl.cell_id(decl.Cell("ma20 100", "t10", "1h", "f", 0))
    with pytest.raises(decl.DeclarationError):
        decl.cell_id(decl.Cell("a" * 130, "t10", "1h", "f", 0))


# 2. The declaration


def test_declaration_hash_is_stable_and_canonical() -> None:
    one = decl.build_declaration(FINGERPRINTS, HEX_A)
    two = decl.build_declaration(dict(reversed(list(FINGERPRINTS.items()))), HEX_A)
    assert decl.declaration_hash(one) == decl.declaration_hash(two)
    text = decl.declaration_json(one)
    assert ": " not in text and ", " not in text.replace("SANDBOX, exploration, no claim", "")
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"))
    assert decl.declaration_hash(one) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    body = json.loads(text)
    assert body["counts"] == {"cells": 336, "trialLines": 672, "controls": 3, "charged": 675}
    assert body["seeds"] == {"module": 20261220, "sign": 20261221, "calibration": 20261222}
    assert body["fingerprints"] == FINGERPRINTS
    assert body["codeDigest"] == HEX_A
    assert body["axes"]["timeframes"] == ["1h", "4h", "1d"]
    assert [e["id"] for e in body["axes"]["entries"]] == list(ENTRY_IDS)
    assert body["axes"]["exits"]["s2tp4"] == {
        "kind": "stop+target",
        "stop": 2,
        "target": 4,
        "trail": None,
        "timeBars": None,
    }


def test_the_hash_changes_with_each_declared_field(monkeypatch: pytest.MonkeyPatch) -> None:
    base = base_hash()
    seen = {base}

    def hash_with(**changes: object) -> str:
        fields = good_fields()
        fields.update(changes)
        return decl.declaration_hash(decl.Declaration(**fields))  # type: ignore[arg-type]

    assert hash_with() == base
    for name, other in (("um-1h", HEX_E), ("um-1d", HEX_E), ("um-funding", HEX_E), ("research-p3c", HEX_E)):
        digest = hash_with(fingerprints={**FINGERPRINTS, name: other})
        assert digest not in seen
        seen.add(digest)
    digest = hash_with(code_digest=HEX_B)
    assert digest not in seen
    seen.add(digest)

    # The axes, the exit table and the seeds are module constants, read when the JSON is made.
    changed_exits = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_exits["tr4"]["trail"] = 5
    changed_exits_target = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_exits_target["s2tp4"]["target"] = 3
    changed_exits_time = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_exits_time["t10"]["timeBars"] = 11
    changed_exits_stop = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_exits_stop["s2sig"]["stop"] = 3
    changes: list[tuple[str, object]] = [
        ("TIMEFRAMES", ("1h", "4h", "1w")),
        ("ENTRIES", (("ma10-50", "mean_reversion"), *decl.ENTRIES[1:])),
        ("ENTRIES", (("ma10-51", "trend"), *decl.ENTRIES[1:])),
        ("EXITS", changed_exits),
        ("EXITS", changed_exits_target),
        ("EXITS", changed_exits_time),
        ("EXITS", changed_exits_stop),
        ("SIZES", ("g",)),
        ("DELAYS", (0, 2)),
        ("BASELINE_ID_FORM", "t1-base-{tf}"),
    ]
    for name, value in changes:
        with monkeypatch.context() as patch:
            patch.setattr(decl, name, value)
            digest = decl.declaration_hash(decl.Declaration(**good_fields()))  # type: ignore[arg-type]
        assert digest != base, name
        assert digest not in seen, name
        seen.add(digest)
    for name in ("module_seed", "sign_seed", "calibration_seed"):
        constant = {"module_seed": "MODULE_SEED", "sign_seed": "SIGN_SEED", "calibration_seed": "CALIBRATION_SEED"}[
            name
        ]
        with monkeypatch.context() as patch:
            patch.setattr(decl, constant, 7)
            fields = good_fields()
            fields[name] = 7
            digest = decl.declaration_hash(decl.Declaration(**fields))  # type: ignore[arg-type]
        assert digest not in seen, name
        seen.add(digest)


def test_declaration_refusals() -> None:
    decl.Declaration(**good_fields())  # type: ignore[arg-type]
    counts = dict(good_fields()["counts"])  # type: ignore[arg-type]
    bad_cases: list[tuple[str, dict[str, object]]] = [
        ("module_seed", {"module_seed": 1}),
        ("sign_seed", {"sign_seed": 20261220}),
        ("calibration_seed", {"calibration_seed": True}),
        ("counts", {"counts": {**counts, "cells": 335}}),
        ("counts", {"counts": {**counts, "charged": 676}}),
        ("counts", {"counts": {"cells": 336}}),
        ("fingerprints", {"fingerprints": {k: v for k, v in FINGERPRINTS.items() if k != "um-1h"}}),
        ("fingerprints", {"fingerprints": {**FINGERPRINTS, "um-metrics": HEX_A}}),
        ("um-1d", {"fingerprints": {**FINGERPRINTS, "um-1d": "A" * 64}}),
        ("um-funding", {"fingerprints": {**FINGERPRINTS, "um-funding": "a" * 63}}),
        ("research-p3c", {"fingerprints": {**FINGERPRINTS, "research-p3c": "g" * 64}}),
        ("code_digest", {"code_digest": "abc"}),
        ("code_digest", {"code_digest": 5}),
    ]
    for field, changes in bad_cases:
        fields = good_fields()
        fields.update(changes)
        with pytest.raises(decl.DeclarationError, match=field):
            decl.Declaration(**fields)  # type: ignore[arg-type]


def test_a_grid_that_disagrees_with_the_declared_counts_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decl, "TIMEFRAMES", ("1h", "4h"))
    with pytest.raises(decl.DeclarationError, match="grid generator"):
        decl.Declaration(**good_fields())  # type: ignore[arg-type]


# 3. Command line


def run_cli(args: list[str]) -> int:
    return decl.main(args)


def full_args(out: Path) -> list[str]:
    args = ["--code-digest", HEX_E, "--out", str(out)]
    for name, value in FINGERPRINTS.items():
        args += ["--fingerprint", f"{name}={value}"]
    return args


def test_cli_prints_only_the_hash_and_the_four_counts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "declaration.json"
    assert run_cli(full_args(out)) == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    expected_hash = decl.declaration_hash(decl.build_declaration(FINGERPRINTS, HEX_E))
    assert lines == [f"sha256 {expected_hash}", "cells 336", "trial_lines 672", "controls 3", "charged 675"]
    assert captured.err == ""
    assert out.read_text(encoding="utf-8") == decl.declaration_json(decl.build_declaration(FINGERPRINTS, HEX_E))
    assert hashlib.sha256(out.read_bytes()).hexdigest() == expected_hash


def test_cli_refuses_with_exit_2_and_names_the_field(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "declaration.json"
    base = full_args(out)

    def without(option: str) -> list[str]:
        args = list(base)
        i = args.index(option)
        del args[i : i + 2]
        return args

    cases: list[tuple[list[str], str]] = [
        (without("--code-digest"), "--code-digest"),
        (without("--out"), "--out"),
        ([*without("--code-digest"), "--code-digest", "xyz"], "code_digest"),
        ([*base, "--fingerprint", "broken"], "NAME=HEX"),
        ([*base, "--fingerprint", f"um-1h={HEX_B}"], "um-1h"),
        ([*base, "--fingerprint", f"um-metrics={HEX_B}"], "um-metrics"),
    ]
    for name in decl.FINGERPRINT_NAMES:
        args = [a for pair in zip(base[::2], base[1::2], strict=True) for a in pair if name not in pair[1]]
        cases.append((args, name))
        bad = [a if not a.startswith(f"{name}=") else f"{name}=zz" for a in base]
        cases.append((bad, name))
    for args, field in cases:
        out.unlink(missing_ok=True)
        assert run_cli(args) == 2, args
        captured = capsys.readouterr()
        assert captured.out == ""
        assert len(captured.err.strip().splitlines()) == 1
        assert field in captured.err
        assert HEX_E not in captured.err and HEX_B not in captured.err and "zz" not in captured.err.replace(field, "")
        assert not out.exists()


def test_cli_never_overwrites_an_existing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "declaration.json"
    assert run_cli(full_args(out)) == 0
    capsys.readouterr()
    before = out.read_bytes()
    assert run_cli(full_args(out)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--out" in captured.err
    assert out.read_bytes() == before
