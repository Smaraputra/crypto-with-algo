"""Tests for sandbox.x1_declaration: the grid, the controls, the declaration and its command line."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from pathlib import Path

import pytest

from sandbox import book, runner
from sandbox import x1_declaration as decl
from sandbox.x1_universe import HAND_EXCLUDED, REQUIRED_COINS, Classes, load_classes

SANDBOX_DIR = Path(__file__).resolve().parents[1]

# The sha256 of the code that the registered calibration certifies, at head 6fdca1a7.
CALIBRATED = {
    "book.py": "e2f4e1ecbc5c9f754f7d1f5b6d0709e2ad3cc78edba2ae446a626fe18c5d4059",
    "costs.py": "d784de247397cc864e00ba1c2b5ccd041e71bfa9c883cf3440bc7760aa0be77b",
    "synth.py": "52880ebce6d6fb2123783d3aab832ec2908e412a2cb3929bc26491a9d41a114e",
    "calibrate_x1.py": "acde879c32d2afe89473a908babc6acd74d3dfad5627fba6cba5d69e4dbe1174",
    "pulls.py": "1011289e771b57794d36936e3a859af7936ce976bde1671b881fd1453c381cf7",
    "bars.py": "9e2679a6a722ceac8aced318833bb4a18f74624321014648c9fc14b513b67ac0",
    "measures.py": "dbc928edb1b1d1594d00e69bab05a61c063353d5d96cd02f8bfd7a7976fbe48e",
    "series.py": "40c0d7038a36fd72148a3474a1ca1c7572032de21ac3e54266556900f49ecc93",
    "runner.py": "fe696d36c2cd6af236782454969fc75b23255236d35b21055b849fbbfd69eb29",
}
# The whole `r4` package, as `runner.r4_digest()` hashes it. `scan.py` is not pinned: it is the owner's file.
R4_DIGEST = "4c4f25f9a1f779359e37ecf98bfdd26a592352809e7bd590270f10362eeadf6e"

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64
FINGERPRINTS = {"um-1d": HEX_A, "um-funding": HEX_B}


def write_classes(path: Path, *, extra: dict[str, bool] | None = None, exchange_info: str = HEX_C) -> Path:
    perp = {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False}
    folders: dict[str, dict[str, object]] = {s: dict(perp) for s in REQUIRED_COINS}
    folders["BTCDOMUSDT"] = {"include": False, "reason": "unclassified-absent", "excluded": False}
    folders["USDCUSDT"] = {"include": False, "reason": "exchange:stable-or-gold", "excluded": True}
    for symbol, kept in (extra or {}).items():
        folders[symbol] = {"include": kept, "reason": "x", "excluded": not kept}
    body = {
        "exchangeInfoSha256": exchange_info,
        "constantsSource": "scripts/research/universe-source.ts",
        "constantsSourceSha256": HEX_D,
        "folders": folders,
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


@pytest.fixture
def classes(tmp_path: Path) -> Classes:
    return load_classes(write_classes(tmp_path / "classes.json"))


# 1. The grid


def test_the_grid_counts_and_the_drop_rule() -> None:
    # Enumerate the axes here, independently of the generator.
    combos = [
        (s, L, S, d, H, U, w)
        for s in decl.SIGNALS
        for L in decl.LOOKBACKS
        for S in decl.skip_values(L)
        for d in decl.DIRECTIONS
        for H in decl.HOLDS
        for U in decl.UNIVERSES
        for w in decl.WEIGHTS
    ]
    assert len(combos) == 1728
    cells = decl.expand_cells()
    dropped = [
        (s, L, S, d, 1, 100, w)
        for s in decl.SIGNALS
        for L in (1, 3)
        for S in decl.skip_values(L)
        for d in decl.DIRECTIONS
        for w in decl.WEIGHTS
    ]
    assert len(dropped) == len(combos) - len(cells) == 48
    keys = {(c.signal, c.L, c.S, c.direction, c.H, c.U, c.weights) for c in cells}
    assert len(cells) == 1680 == decl.N_CELLS
    assert len(keys) == 1680
    assert not keys & set(dropped)
    assert len(keys | set(dropped)) == 1728
    assert all(c.delay == 0 for c in cells)
    # No other cell is dropped: U = 100 with H = 1 and L of 7 or more is kept, and so is U = 50 with H = 1, L = 1.
    assert ("ret", 7, 0, "mom", 1, 100, "q5") in keys
    assert ("ret", 1, 0, "mom", 1, 50, "q5") in keys
    assert ("ret", 3, 1, "rev", 7, 100, "rk") in keys


def test_skips_and_axes_follow_the_table() -> None:
    assert decl.SIGNALS == ("ret", "res", "high")
    assert decl.LOOKBACKS == (1, 3, 7, 14, 30, 60, 90, 180)
    assert decl.DIRECTIONS == ("mom", "rev")
    assert decl.HOLDS == (1, 7, 28)
    assert decl.UNIVERSES == (30, 50, 100)
    assert decl.WEIGHTS == ("q5", "rk")
    assert decl.DELAYS == (0, 1)
    for L in (1, 3, 7, 14):
        assert decl.skip_values(L) == (0, 1)
    for L in (30, 60, 90, 180):
        assert decl.skip_values(L) == (0, 7)
    skips = {(c.L, c.S) for c in decl.expand_cells()}
    assert len(skips) == 16


def test_the_order_is_signals_lookback_skip_direction_hold_universe_weights() -> None:
    first = decl.expand_cells()[:4]
    assert [(c.signal, c.L, c.S, c.direction, c.H, c.U, c.weights) for c in first] == [
        ("ret", 1, 0, "mom", 1, 30, "q5"),
        ("ret", 1, 0, "mom", 1, 30, "rk"),
        ("ret", 1, 0, "mom", 1, 50, "q5"),
        ("ret", 1, 0, "mom", 1, 50, "rk"),
    ]
    cells = decl.expand_cells()
    assert cells[-1] == book.Cell("high", 180, 7, "rev", 28, 100, "rk", 0)
    assert decl.expand_cells() == cells


def test_trial_lines_ids_and_delay_arms() -> None:
    lines = decl.trial_lines()
    assert len(lines) == 3360 == decl.N_TRIAL_LINES
    ids = [book.cell_id(c) for c in lines]
    assert len(set(ids)) == 3360
    assert sum(c.delay == 0 for c in lines) == 1680
    assert sum(c.delay == 1 for c in lines) == 1680
    assert lines[:1680] == decl.expand_cells()
    pattern = re.compile(r"^x1-(ret|res|high)-L\d+-S\d+-(mom|rev)-H\d+-U\d+-(q5|rk)-d[01]$")
    assert all(pattern.fullmatch(i) for i in ids)
    assert ids[0] == "x1-ret-L1-S0-mom-H1-U30-q5-d0"
    assert ids[1680] == "x1-ret-L1-S0-mom-H1-U30-q5-d1"


def test_control_ids_are_ten_and_distinct_from_every_cell_id() -> None:
    controls = decl.control_ids()
    assert len(controls) == 10 == decl.N_CONTROLS
    assert len(set(controls)) == 10
    assert controls[-1] == "x1-baseline-flat"
    assert sum(c.startswith("x1-ew-") for c in controls) == 9
    cell_ids = {book.cell_id(c) for c in decl.trial_lines()}
    assert not set(controls) & cell_ids
    for U in decl.UNIVERSES:
        for H in decl.HOLDS:
            assert f"x1-ew-H{H}-U{U}" in controls


def test_the_seeds_are_declared_and_distinct() -> None:
    assert decl.MODULE_SEED == 20261206
    assert decl.SIGN_SEED == 20261207
    others = {20261202, 20261203, 20261204, 20261205}
    assert not {decl.MODULE_SEED, decl.SIGN_SEED} & others
    assert decl.MODULE_SEED != decl.SIGN_SEED


# 2. The declaration


def test_declaration_hash_is_stable_and_canonical(classes: Classes) -> None:
    one = decl.build_declaration(classes, FINGERPRINTS, HEX_A)
    two = decl.build_declaration(classes, dict(reversed(list(FINGERPRINTS.items()))), HEX_A)
    assert decl.declaration_hash(one) == decl.declaration_hash(two)
    text = decl.declaration_json(one)
    assert ": " not in text and ", " not in text.replace("SANDBOX, exploration, no claim", "")
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"))
    assert decl.declaration_hash(one) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    body = json.loads(text)
    assert body["counts"] == {"combinations": 1728, "dropped": 48, "cells": 1680, "trialLines": 3360, "controls": 10}
    assert body["seeds"] == {"module": 20261206, "sign": 20261207}
    assert body["exclusion"]["handExcluded"] == list(HAND_EXCLUDED)
    assert body["exclusion"]["classesSha256"] == classes.file_sha256
    assert body["exclusion"]["exchangeInfoSha256"] == HEX_C
    assert body["fingerprints"] == FINGERPRINTS
    assert body["codeDigest"] == HEX_A
    assert body["axes"]["lookbacks"] == [1, 3, 7, 14, 30, 60, 90, 180]


def test_declaration_hash_is_sensitive_to_each_field(classes: Classes, tmp_path: Path) -> None:
    base = decl.declaration_hash(decl.build_declaration(classes, FINGERPRINTS, HEX_A))
    seen = {base}

    def hash_with(**changes: object) -> str:
        fields = {
            "module_seed": decl.MODULE_SEED,
            "sign_seed": decl.SIGN_SEED,
            "counts": {"combinations": 1728, "dropped": 48, "cells": 1680, "trialLines": 3360, "controls": 10},
            "classes_sha256": classes.file_sha256,
            "exchange_info_sha256": classes.exchange_info_sha256,
            "constants_source": classes.constants_source,
            "constants_source_sha256": classes.constants_source_sha256,
            "fingerprints": dict(FINGERPRINTS),
            "code_digest": HEX_A,
        }
        fields.update(changes)
        return decl.declaration_hash(decl.Declaration(**fields))  # type: ignore[arg-type]

    assert hash_with() == base
    for changes in (
        {"classes_sha256": HEX_D},
        {"exchange_info_sha256": HEX_A},
        {"constants_source_sha256": HEX_A},
        {"fingerprints": {"um-1d": HEX_C, "um-funding": HEX_B}},
        {"fingerprints": {"um-1d": HEX_A, "um-funding": HEX_C}},
        {"code_digest": HEX_B},
    ):
        digest = hash_with(**changes)
        assert digest not in seen
        seen.add(digest)
    other = load_classes(write_classes(tmp_path / "other.json", extra={"ETCUSDT": True}))
    assert decl.declaration_hash(decl.build_declaration(other, FINGERPRINTS, HEX_A)) not in seen


def test_declaration_refusals(classes: Classes) -> None:
    good = {
        "module_seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "counts": {"combinations": 1728, "dropped": 48, "cells": 1680, "trialLines": 3360, "controls": 10},
        "classes_sha256": classes.file_sha256,
        "exchange_info_sha256": classes.exchange_info_sha256,
        "constants_source": classes.constants_source,
        "constants_source_sha256": classes.constants_source_sha256,
        "fingerprints": dict(FINGERPRINTS),
        "code_digest": HEX_A,
    }
    decl.Declaration(**good)  # type: ignore[arg-type]
    bad_cases: list[tuple[str, dict[str, object]]] = [
        ("seed", {"module_seed": 1}),
        ("seed", {"sign_seed": 20261206}),
        ("counts", {"counts": {**good["counts"], "cells": 1679}}),  # type: ignore[dict-item]
        ("counts", {"counts": {**good["counts"], "trialLines": 3361}}),  # type: ignore[dict-item]
        ("counts", {"counts": {"cells": 1680}}),
        ("fingerprints", {"fingerprints": {"um-1d": HEX_A}}),
        ("fingerprints", {"fingerprints": {"um-funding": HEX_B}}),
        ("fingerprints", {"fingerprints": {**FINGERPRINTS, "um-1h": HEX_A}}),
        ("hex", {"fingerprints": {"um-1d": "xyz", "um-funding": HEX_B}}),
        ("hex", {"code_digest": "A" * 64}),
        ("hex", {"code_digest": "abc"}),
        ("hex", {"classes_sha256": ""}),
        ("source", {"constants_source": "other.ts"}),
    ]
    for _name, changes in bad_cases:
        with pytest.raises(ValueError):
            decl.Declaration(**{**good, **changes})  # type: ignore[arg-type]


def test_the_declaration_is_frozen(classes: Classes) -> None:
    d = decl.build_declaration(classes, FINGERPRINTS, HEX_A)
    with pytest.raises(AttributeError):
        d.module_seed = 5  # type: ignore[misc]
    with pytest.raises(TypeError):
        d.fingerprints["um-1d"] = HEX_C  # type: ignore[index]


def test_the_generator_matches_the_declared_counts() -> None:
    generated = decl._generated_counts()
    # `dropped` is the combinations less the cells actually generated, not a stored literal.
    assert generated["dropped"] == generated["combinations"] - len(decl.expand_cells())
    assert generated == {"combinations": 1728, "dropped": 48, "cells": 1680, "trialLines": 3360, "controls": 10}


# 3. Command line


def test_cli_writes_the_json_and_prints_only_the_hash_and_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    classes_path = write_classes(tmp_path / "classes.json")
    out = tmp_path / "declaration.json"
    code = decl.main(
        [
            "--classes",
            str(classes_path),
            "--fingerprint",
            f"um-1d={HEX_A}",
            "--fingerprint",
            f"um-funding={HEX_B}",
            "--code-digest",
            HEX_D,
            "--out",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert captured.out.splitlines() == [f"sha256 {digest}", "cells 1680", "trial_lines 3360", "controls 10"]
    assert captured.err == ""
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["exclusion"]["classesSha256"] == hashlib.sha256(classes_path.read_bytes()).hexdigest()
    assert out.read_text(encoding="utf-8") == decl.declaration_json(
        decl.build_declaration(load_classes(classes_path), {"um-1d": HEX_A, "um-funding": HEX_B}, HEX_D)
    )


def test_cli_refuses_without_printing_on_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    classes_path = write_classes(tmp_path / "classes.json")
    out = tmp_path / "declaration.json"
    args = ["--classes", str(classes_path), "--code-digest", HEX_D, "--out", str(out)]
    assert decl.main([*args, "--fingerprint", f"um-1d={HEX_A}"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "missing fingerprints" in captured.err
    assert not out.exists()
    assert decl.main([*args, "--fingerprint", "broken"]) == 2
    assert decl.main([*args, "--fingerprint", f"um-1d={HEX_A}", "--fingerprint", f"um-funding={HEX_B}"]) == 0
    capsys.readouterr()
    again = [*args, "--fingerprint", f"um-1d={HEX_A}", "--fingerprint", f"um-funding={HEX_B}"]
    assert decl.main(again) == 2
    assert capsys.readouterr().out == ""


# 4. The calibrated code


def test_calibrated_code_is_unchanged() -> None:
    for name, expected in sorted(CALIBRATED.items()):
        digest = hashlib.sha256((SANDBOX_DIR / name).read_bytes()).hexdigest()
        assert digest == expected, f"{name} differs from the code the calibration certifies"
    assert runner.r4_digest() == R4_DIGEST, "the r4 package differs from the code the calibration certifies"


# 5. The parameters block


BOOK_NAMES = {
    "minCandidates": "MIN_CANDIDATES",
    "betaDays": "BETA_DAYS",
    "lamLags": "LAM_LAGS",
    "signBlockDays": "SIGN_BLOCK_DAYS",
    "minTestedDays": "MIN_STAT_DAYS",
}


def test_the_parameters_block_holds_the_values_the_study_uses(classes: Classes) -> None:
    body = json.loads(decl.declaration_json(decl.build_declaration(classes, FINGERPRINTS, HEX_A)))
    params = body["parameters"]
    for key, name in BOOK_NAMES.items():
        assert params[key] == getattr(book, name)
    assert (params["minCandidates"], params["betaDays"]) == (10, 60)
    assert (params["lamLags"], params["signBlockDays"], params["minTestedDays"]) == (10, 5, 30)
    assert params["fee"] == 0.0005
    assert params["tailBps"] == 50.0
    assert params["viewTailBps"] == [10.0, 25.0]
    assert (params["nullResamples"], params["signDraws"], params["nullMeanBlock"]) == (2000, 2000, 5.0)
    assert params["controlIdForm"] == "x1-ew-H{H}-U{U}"
    assert decl.parameters() == params


def test_the_fee_and_the_tail_are_the_defaults_of_the_calibrated_cost_function() -> None:
    defaults = {k: v.default for k, v in inspect.signature(book.cost_of_side).parameters.items()}
    assert defaults["fee"] == decl.FEE
    assert defaults["tail_bps"] == decl.TAIL_BPS


@pytest.mark.parametrize(
    ("target", "name", "value"),
    [
        (book, "MIN_CANDIDATES", 9),
        (book, "BETA_DAYS", 59),
        (book, "LAM_LAGS", 11),
        (book, "SIGN_BLOCK_DAYS", 6),
        (book, "MIN_STAT_DAYS", 31),
        (decl, "FEE", 0.0006),
        (decl, "TAIL_BPS", 51.0),
        (decl, "VIEW_TAIL_BPS", (10.0, 26.0)),
        (decl, "VIEW_TAIL_BPS", (11.0, 25.0)),
        (decl, "NULL_RESAMPLES", 1999),
        (decl, "SIGN_DRAWS", 1999),
        (decl, "NULL_MEAN_BLOCK", 6.0),
        (decl, "CONTROL_ID_FORM", "x1-ew-U{U}-H{H}"),
    ],
)
def test_the_hash_changes_with_each_parameter(
    classes: Classes, monkeypatch: pytest.MonkeyPatch, target: object, name: str, value: object
) -> None:
    base = decl.declaration_hash(decl.build_declaration(classes, FINGERPRINTS, HEX_A))
    monkeypatch.setattr(target, name, value)
    assert decl.declaration_hash(decl.build_declaration(classes, FINGERPRINTS, HEX_A)) != base


@pytest.mark.parametrize("name", sorted(BOOK_NAMES.values()))
def test_a_missing_book_parameter_is_refused(classes: Classes, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.delattr(book, name)
    with pytest.raises(ValueError, match=name):
        decl.declaration_json(decl.build_declaration(classes, FINGERPRINTS, HEX_A))


# 6. The constants source option


def test_cli_checks_the_constants_source_against_the_classes_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "universe-source.ts"
    source.write_text("export const X = 1\n", encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    base = ["--fingerprint", f"um-1d={HEX_A}", "--fingerprint", f"um-funding={HEX_B}", "--code-digest", HEX_D]
    classes_path = tmp_path / "classes.json"
    write_classes(classes_path)
    body = json.loads(classes_path.read_text(encoding="utf-8"))
    body["constantsSourceSha256"] = digest
    classes_path.write_text(json.dumps(body), encoding="utf-8")
    ok = decl.main(
        ["--classes", str(classes_path), *base, "--out", str(tmp_path / "ok.json"), "--constants-source", str(source)]
    )
    assert ok == 0
    capsys.readouterr()
    source.write_text("export const X = 2\n", encoding="utf-8")
    bad_out = tmp_path / "bad.json"
    code = decl.main(["--classes", str(classes_path), *base, "--out", str(bad_out), "--constants-source", str(source)])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "constants source" in captured.err
    assert not bad_out.exists()
    # Without the option nothing is compared.
    assert decl.main(["--classes", str(classes_path), *base, "--out", str(tmp_path / "none.json")]) == 0
