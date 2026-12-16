"""Tests for sandbox.ab1_declaration: the grid, the ids, the controls, the seeds, the declaration and its CLI."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from sandbox import ab1_declaration as decl
from sandbox import ab1_profile, ab1_signals, k1_seeds, runner, scan
from sandbox import t1_declaration as t1

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64
HEX_E = "e" * 64
HEX_F = "f" * 64
FINGERPRINTS = {"um-1h": HEX_A, "um-1d": HEX_B, "um-1m": HEX_C, "um-funding": HEX_D, "research-p3c": HEX_E}

ENTRY_IDS = ("fp20", "fp55", "abs20", "abs55", "exh20", "exh55", "rt20", "rt55")
FAMILY_OF = {
    "fp20": "failed_push",
    "fp55": "failed_push",
    "abs20": "absorption",
    "abs55": "absorption",
    "exh20": "exhaustion",
    "exh55": "exhaustion",
    "rt20": "retest",
    "rt55": "retest",
}
EXIT_IDS = ("t10", "tr2", "s2tp4", "s2t40")
SEED_VALUES = (20270211, 20270212, 20270213, 20270214, 515181, 515182, 515183)
SEED_FIELDS = (
    "module_seed",
    "sign_seed",
    "calibration_seed",
    "case_seed",
    "study_timing_seed",
    "calibration_timing_seed",
    "calibration_smoke_seed",
)
SEED_CONSTANTS = (
    "MODULE_SEED",
    "SIGN_SEED",
    "CALIBRATION_SEED",
    "CASE_SEED",
    "STUDY_TIMING_SEED",
    "CALIBRATION_TIMING_SEED",
    "CALIBRATION_SMOKE_SEED",
)
COUNTS = {"cells": 96, "trialLines": 192, "controls": 3, "charged": 195}


def good_fields() -> dict[str, object]:
    return {
        "module_seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "calibration_seed": decl.CALIBRATION_SEED,
        "case_seed": decl.CASE_SEED,
        "study_timing_seed": decl.STUDY_TIMING_SEED,
        "calibration_timing_seed": decl.CALIBRATION_TIMING_SEED,
        "calibration_smoke_seed": decl.CALIBRATION_SMOKE_SEED,
        "counts": dict(COUNTS),
        "fingerprints": dict(FINGERPRINTS),
        "code_digest": HEX_A,
    }


def base_hash() -> str:
    return decl.declaration_hash(decl.build_declaration(FINGERPRINTS, HEX_A))


# 1. The axes and the grid


def test_the_axes_follow_the_grid_table() -> None:
    assert decl.TIMEFRAMES == ("1h", "4h", "1d")
    assert tuple(e for e, _ in decl.ENTRIES) == ENTRY_IDS == ab1_signals.ENTRY_IDS
    assert dict(decl.ENTRIES) == FAMILY_OF
    assert dict(decl.FAMILIES) == {"fp": "failed_push", "abs": "absorption", "exh": "exhaustion", "rt": "retest"}
    assert tuple(decl.EXITS) == EXIT_IDS
    assert decl.SIZES == ("f",)
    assert decl.DELAYS == (0, 1)


def test_the_four_exits_equal_the_exits_of_t1_key_by_key() -> None:
    for exit_id in EXIT_IDS:
        assert dict(decl.EXITS[exit_id]) == dict(t1.EXITS[exit_id])
    expected = {
        "t10": ("time", None, None, None, 10),
        "tr2": ("trail", None, None, 2, None),
        "s2tp4": ("stop+target", 2, 4, None, None),
        "s2t40": ("stop+time", 2, None, None, 40),
    }
    for exit_id, (kind, stop, target, trail, time_bars) in expected.items():
        row = decl.EXITS[exit_id]
        assert dict(row) == {"kind": kind, "stop": stop, "target": target, "trail": trail, "timeBars": time_bars}


def test_an_entry_id_with_no_family_is_refused() -> None:
    assert decl.entries_from_ids(("fp20", "rt55")) == (("fp20", "failed_push"), ("rt55", "retest"))
    for bad in ("zz20", "20", "", "FP20", "x"):
        with pytest.raises(decl.DeclarationError):
            decl.entries_from_ids((bad,))
    with pytest.raises(decl.DeclarationError):
        decl.entries_from_ids(("fp20", "zz20"))


def test_the_counts_and_the_fixed_order() -> None:
    cells = decl.expand_cells()
    lines = decl.trial_lines()
    controls = decl.control_ids()
    assert len(cells) == 96 == 3 * 8 * 4 == decl.N_CELLS
    assert len(lines) == 192 == decl.N_TRIAL_LINES
    assert len(controls) == 3 == decl.N_CONTROLS
    assert len(lines) + len(controls) == 195 == decl.N_CHARGED
    assert all(c.delay == 0 for c in cells)
    assert lines[:96] == cells
    assert all(c.delay == 1 for c in lines[96:])
    assert [(c.entry, c.exit, c.timeframe, c.size) for c in lines[96:]] == [
        (c.entry, c.exit, c.timeframe, c.size) for c in cells
    ]
    # The order, written out here: timeframes outermost, then entries, then exits.
    expected = [(tf, e, x) for tf in ("1h", "4h", "1d") for e in ENTRY_IDS for x in EXIT_IDS]
    assert [(c.timeframe, c.entry, c.exit) for c in cells] == expected
    assert cells[0] == decl.Cell("fp20", "t10", "1h", "f", 0)
    assert cells[-1] == decl.Cell("rt55", "s2t40", "1d", "f", 0)
    assert lines[96] == decl.Cell("fp20", "t10", "1h", "f", 1)
    assert lines[-1] == decl.Cell("rt55", "s2t40", "1d", "f", 1)
    assert decl.cell_id(cells[0]) == "ab1-fp20-t10-1h-f-d0"
    assert decl.cell_id(cells[-1]) == "ab1-rt55-s2t40-1d-f-d0"
    assert decl.cell_id(lines[96]) == "ab1-fp20-t10-1h-f-d1"
    assert decl.cell_id(lines[-1]) == "ab1-rt55-s2t40-1d-f-d1"
    assert decl.expand_cells() == cells
    assert decl.trial_lines() == lines
    assert controls == ("ab1-baseline-1h", "ab1-baseline-4h", "ab1-baseline-1d")
    assert controls[0] == "ab1-baseline-1h"
    assert controls[-1] == "ab1-baseline-1d"


def test_every_id_is_unique_matches_the_pattern_and_starts_with_ab1() -> None:
    ids = [decl.cell_id(c) for c in decl.trial_lines()] + list(decl.control_ids())
    assert len(ids) == len(set(ids)) == 195
    pattern = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    assert all(pattern.fullmatch(i) for i in ids)
    assert all(i.startswith("ab1-") for i in ids)
    assert not any(i.startswith(("t1-", "x1-", "m1-")) for i in ids)
    t1_ids = {t1.cell_id(c) for c in t1.trial_lines()} | set(t1.control_ids())
    assert len(t1_ids) == 675
    assert not t1_ids & set(ids)
    assert decl.cell_id(decl.Cell("abs20", "s2tp4", "4h", "f", 0)) == "ab1-abs20-s2tp4-4h-f-d0"
    assert decl.cell_id(decl.Cell("rt55", "t10", "1d", "f", 1)) == "ab1-rt55-t10-1d-f-d1"


def test_the_record_id_pattern_is_the_runners() -> None:
    source = (Path(runner.__file__)).read_text(encoding="utf-8")
    assert f're.compile(r"{decl.RECORD_ID_PATTERN}")' in source
    assert decl.RECORD_ID_PATTERN == r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"


def test_every_id_round_trips() -> None:
    for cell in decl.trial_lines():
        assert decl.parse_cell_id(decl.cell_id(cell)) == cell
    assert decl.parse_cell_id("ab1-exh55-tr2-1d-f-d1") == decl.Cell("exh55", "tr2", "1d", "f", 1)
    assert decl.parse_cell_id("ab1-abs20-s2t40-1h-f-d0") == decl.Cell("abs20", "s2t40", "1h", "f", 0)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "ab1-baseline-1h",
        "ab1-abs20-s2tp4-4h-f",
        "ab1-abs20-s2tp4-4h-f-d2",
        "ab1-abs20-s2tp4-4h-f-d00",
        "ab1-abs20-s2tp4-4h-f-d0 ",
        "AB1-abs20-s2tp4-4h-f-d0",
        "t1-abs20-s2tp4-4h-f-d0",
        "ab1-abs21-s2tp4-4h-f-d0",
        "ab1-abs20-t40-4h-f-d0",
        "ab1-abs20-s2tp4-1w-f-d0",
        "ab1-abs20-s2tp4-4h-v-d0",
        "ab1-abs20-s2tp4-4h-f-d0-extra",
        "ab1-abs20-4h-f-d0",
    ],
)
def test_parse_cell_id_refuses_what_does_not_round_trip(text: str) -> None:
    with pytest.raises(decl.DeclarationError):
        decl.parse_cell_id(text)


def test_cell_id_refuses_an_id_outside_the_record_pattern() -> None:
    with pytest.raises(decl.DeclarationError):
        decl.cell_id(decl.Cell("abs 20", "t10", "1h", "f", 0))
    with pytest.raises(decl.DeclarationError):
        decl.cell_id(decl.Cell("a" * 130, "t10", "1h", "f", 0))


# 2. The seeds


def test_the_seeds_have_the_declared_values_and_are_distinct_from_every_reserved_seed() -> None:
    values = (
        decl.MODULE_SEED,
        decl.SIGN_SEED,
        decl.CALIBRATION_SEED,
        decl.CASE_SEED,
        decl.STUDY_TIMING_SEED,
        decl.CALIBRATION_TIMING_SEED,
        decl.CALIBRATION_SMOKE_SEED,
    )
    assert values == SEED_VALUES
    assert decl.OWN_SEEDS == SEED_VALUES
    assert len(set(decl.OWN_SEEDS)) == 7
    assert decl.FAMILY_SIZE_SEEDS == (20270201, 20270202, 20270203, 515171)
    assert decl.SEEDS_OF_OTHERS == k1_seeds.RESERVED_SEEDS + decl.FAMILY_SIZE_SEEDS
    for seed in decl.OWN_SEEDS:
        assert seed not in k1_seeds.RESERVED_SEEDS
        assert seed not in decl.FAMILY_SIZE_SEEDS
        assert seed not in decl.SEEDS_OF_OTHERS
        assert seed not in (t1.MODULE_SEED, t1.SIGN_SEED, t1.CALIBRATION_SEED)
        assert not 35_000 <= seed <= 37_999


def test_refuse_reserved() -> None:
    for seed in decl.OWN_SEEDS:
        with pytest.raises(k1_seeds.SeedError):
            decl.refuse_reserved(seed)
        with pytest.raises(k1_seeds.SeedError):
            decl.refuse_reserved(seed, allow=(seed + 1,))
        decl.refuse_reserved(seed, allow=(seed,))
        decl.refuse_reserved(seed, allow=iter([1, seed]))
    for seed in (k1_seeds.RESERVED_SEEDS[0], k1_seeds.RESERVED_SEEDS[-1], *decl.FAMILY_SIZE_SEEDS):
        with pytest.raises(k1_seeds.SeedError):
            decl.refuse_reserved(seed)
        decl.refuse_reserved(seed, allow=(seed,))
    for bad in (True, False, 1.0, 37_500.0, "37500", None):
        with pytest.raises(k1_seeds.SeedError):
            decl.refuse_reserved(bad)
    decl.refuse_reserved(37_500)
    decl.refuse_reserved(37_500, allow=(1,))


def test_the_seed_table_check_refuses_a_seed_reserved_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    k1_seeds.check_seed_table(decl.OWN_SEEDS, decl.SEEDS_OF_OTHERS)
    with monkeypatch.context() as patch:
        patch.setattr(decl, "OWN_SEEDS", (*decl.OWN_SEEDS[:-1], decl.SEEDS_OF_OTHERS[0]))
        with pytest.raises(k1_seeds.SeedError):
            k1_seeds.check_seed_table(decl.OWN_SEEDS, decl.SEEDS_OF_OTHERS)
    with monkeypatch.context() as patch:
        patch.setattr(decl, "OWN_SEEDS", (*decl.OWN_SEEDS[:-1], decl.OWN_SEEDS[0]))
        with pytest.raises(k1_seeds.SeedError):
            k1_seeds.check_seed_table(decl.OWN_SEEDS, decl.SEEDS_OF_OTHERS)
    with monkeypatch.context() as patch:
        patch.setattr(decl, "OWN_SEEDS", (*decl.OWN_SEEDS[:-1], decl.FAMILY_SIZE_SEEDS[-1]))
        with pytest.raises(k1_seeds.SeedError):
            k1_seeds.check_seed_table(decl.OWN_SEEDS, decl.SEEDS_OF_OTHERS)


# 3. The declaration


def test_declaration_hash_is_stable_and_canonical() -> None:
    one = decl.build_declaration(FINGERPRINTS, HEX_A)
    two = decl.build_declaration(dict(reversed(list(FINGERPRINTS.items()))), HEX_A)
    assert decl.declaration_hash(one) == decl.declaration_hash(two)
    text = decl.declaration_json(one)
    assert ": " not in text and ", " not in text.replace("SANDBOX, exploration, no claim", "")
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"))
    assert decl.declaration_hash(one) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    body = json.loads(text)
    assert body["study"] == "ab1-absorption-retest"
    assert body["counts"] == COUNTS
    assert body["seeds"] == {
        "module": 20270211,
        "sign": 20270212,
        "calibration": 20270213,
        "case": 20270214,
        "studyTiming": 515181,
        "calibrationTiming": 515182,
        "calibrationSmoke": 515183,
    }
    assert body["fingerprints"] == FINGERPRINTS
    assert body["codeDigest"] == HEX_A
    assert body["record"] == {
        "brief": "fc7282f09def56d1f992e02d6cab3edabb4c5503f5c835aa022d428ee600ed94",
        "stage0": "ae1085f20e0d3700429099884f3166379ee6d4a134f2d1789d9905de80da11c7",
        "stage0Verdict": "f46d8407e65779f674a291cf9a7ce20aaaa0d2c39a64364a588e98bc5d4e3aec",
    }
    assert body["axes"]["timeframes"] == ["1h", "4h", "1d"]
    assert [e["id"] for e in body["axes"]["entries"]] == list(ENTRY_IDS)
    assert [e["family"] for e in body["axes"]["entries"]] == [FAMILY_OF[e] for e in ENTRY_IDS]
    assert body["axes"]["signal"] == {"lookbacks": [20, 55], "referenceMin": 30, "retestWindow": 12, "buckets": 48}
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
    for name in decl.FINGERPRINT_NAMES:
        digest = hash_with(fingerprints={**FINGERPRINTS, name: HEX_F})
        assert digest not in seen
        seen.add(digest)
    digest = hash_with(code_digest=HEX_B)
    assert digest not in seen
    seen.add(digest)

    # The axes, the exit table, the seeds, the record hashes and the signal constants are read when the JSON is made.
    changed_t10 = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_t10["t10"]["timeBars"] = 11
    changed_tr2 = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_tr2["tr2"]["trail"] = 3
    changed_target = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_target["s2tp4"]["target"] = 3
    changed_stop = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_stop["s2tp4"]["stop"] = 3
    changed_time = {k: dict(v) for k, v in decl.EXITS.items()}
    changed_time["s2t40"]["timeBars"] = 41
    changes: list[tuple[object, str, object]] = [
        (decl, "TIMEFRAMES", ("1h", "4h", "1w")),
        (decl, "ENTRIES", (("fp20", "retest"), *decl.ENTRIES[1:])),
        (decl, "ENTRIES", (("fp21", "failed_push"), *decl.ENTRIES[1:])),
        (decl, "EXITS", changed_t10),
        (decl, "EXITS", changed_tr2),
        (decl, "EXITS", changed_target),
        (decl, "EXITS", changed_stop),
        (decl, "EXITS", changed_time),
        (decl, "SIZES", ("g",)),
        (decl, "DELAYS", (0, 2)),
        (decl, "BASELINE_ID_FORM", "ab1-base-{tf}"),
        (decl, "BRIEF_SHA256", HEX_E),
        (decl, "STAGE0_SHA256", HEX_E),
        (decl, "STAGE0_VERDICT_SHA256", HEX_E),
        (ab1_signals, "M_REFERENCE", 31),
        (ab1_signals, "RETEST_WINDOW", 13),
        (ab1_signals, "LOOKBACKS", (20, 56)),
        (ab1_profile, "K", 49),
    ]
    for module, name, value in changes:
        with monkeypatch.context() as patch:
            patch.setattr(module, name, value)
            digest = decl.declaration_hash(decl.Declaration(**good_fields()))  # type: ignore[arg-type]
        assert digest != base, name
        assert digest not in seen, name
        seen.add(digest)
    for field, constant in zip(SEED_FIELDS, SEED_CONSTANTS, strict=True):
        with monkeypatch.context() as patch:
            patch.setattr(decl, constant, 7)
            fields = good_fields()
            fields[field] = 7
            digest = decl.declaration_hash(decl.Declaration(**fields))  # type: ignore[arg-type]
        assert digest not in seen, field
        seen.add(digest)
    # A count cannot differ from the grid in a declaration that is accepted, so the counts and the generator are
    # patched together and the declaration is built with the changed count.
    for key in COUNTS:
        changed = {**COUNTS, key: COUNTS[key] + 1}
        with monkeypatch.context() as patch:
            patch.setattr(decl, "_counts", lambda changed=changed: dict(changed))
            patch.setattr(decl, "_generated_counts", lambda changed=changed: dict(changed))
            fields = good_fields()
            fields["counts"] = dict(changed)
            digest = decl.declaration_hash(decl.Declaration(**fields))  # type: ignore[arg-type]
        assert digest not in seen, key
        seen.add(digest)


def test_declaration_refusals() -> None:
    decl.Declaration(**good_fields())  # type: ignore[arg-type]
    counts = dict(COUNTS)
    bad_cases: list[tuple[str, dict[str, object]]] = [
        ("module_seed", {"module_seed": 1}),
        ("sign_seed", {"sign_seed": decl.MODULE_SEED}),
        ("calibration_seed", {"calibration_seed": True}),
        ("case_seed", {"case_seed": 20270215}),
        ("study_timing_seed", {"study_timing_seed": 515182}),
        ("calibration_timing_seed", {"calibration_timing_seed": 0}),
        ("calibration_smoke_seed", {"calibration_smoke_seed": True}),
        ("counts", {"counts": {**counts, "cells": 95}}),
        ("counts", {"counts": {**counts, "charged": 196}}),
        ("counts", {"counts": {"cells": 96}}),
        ("fingerprints", {"fingerprints": {k: v for k, v in FINGERPRINTS.items() if k != "um-1h"}}),
        ("fingerprints", {"fingerprints": {k: v for k, v in FINGERPRINTS.items() if k != "um-1m"}}),
        ("fingerprints", {"fingerprints": {**FINGERPRINTS, "um-metrics": HEX_A}}),
        ("um-1d", {"fingerprints": {**FINGERPRINTS, "um-1d": "A" * 64}}),
        ("um-1m", {"fingerprints": {**FINGERPRINTS, "um-1m": "b" * 65}}),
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


def test_the_fingerprint_names_and_the_record_hashes() -> None:
    assert decl.FINGERPRINT_NAMES == ("um-1h", "um-1d", "um-1m", "um-funding", "research-p3c")
    assert decl.BRIEF_SHA256 == "fc7282f09def56d1f992e02d6cab3edabb4c5503f5c835aa022d428ee600ed94"
    assert decl.STAGE0_SHA256 == "ae1085f20e0d3700429099884f3166379ee6d4a134f2d1789d9905de80da11c7"
    assert decl.STAGE0_VERDICT_SHA256 == "f46d8407e65779f674a291cf9a7ce20aaaa0d2c39a64364a588e98bc5d4e3aec"
    for value in (decl.BRIEF_SHA256, decl.STAGE0_SHA256, decl.STAGE0_VERDICT_SHA256):
        assert re.fullmatch(r"[0-9a-f]{64}", value)


def test_the_planned_count_of_ab1_in_scan_is_the_charged_count() -> None:
    assert decl.PLANNED_KEY == "ab1_absorption_retest"
    if decl.PLANNED_KEY in scan.PLANNED_BRIEFS:
        planned = scan.PLANNED_BRIEFS[decl.PLANNED_KEY]
    else:
        planned = scan.STUDIES[decl.PLANNED_KEY].planned_cells
    assert planned == decl.N_CHARGED == 195


def test_the_sources_hold_no_generator_and_no_array_library() -> None:
    source = Path(decl.__file__).read_text(encoding="utf-8")
    forbidden = ("default" + "_rng", "num" + "py", "pan" + "das")
    for word in forbidden:
        assert word not in source, word
    # The one file the module opens is the declaration file of the command line, created exclusively.
    assert source.count("open(") == 1
    assert source.count('Path(args.out).open("x"') == 1
    own = Path(__file__).read_text(encoding="utf-8")
    assert "default" + "_rng" not in own
    assert "ran" + "dom" not in own


# 4. Command line


def run_cli(args: list[str]) -> int:
    return decl.main(args)


def full_args(out: Path) -> list[str]:
    args = ["--code-digest", HEX_F, "--out", str(out)]
    for name, value in FINGERPRINTS.items():
        args += ["--fingerprint", f"{name}={value}"]
    return args


def test_cli_prints_only_the_hash_and_the_four_counts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "declaration.json"
    assert run_cli(full_args(out)) == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    expected_hash = decl.declaration_hash(decl.build_declaration(FINGERPRINTS, HEX_F))
    assert lines == [f"sha256 {expected_hash}", "cells 96", "trial_lines 192", "controls 3", "charged 195"]
    assert captured.err == ""
    assert out.read_text(encoding="utf-8") == decl.declaration_json(decl.build_declaration(FINGERPRINTS, HEX_F))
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
        assert HEX_F not in captured.err and HEX_B not in captured.err and "zz" not in captured.err.replace(field, "")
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
