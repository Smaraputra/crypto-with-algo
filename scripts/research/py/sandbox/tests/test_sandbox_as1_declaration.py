"""Tests for sandbox.as1_declaration (build brief 62c, draft 4): the grid, the ids, the stale lags, the Stage 0 verdict
file, the declaration, its command line and the readers of a written declaration.

Every file here is synthetic and lives under `tmp_path`. No real pull, export, verdict file or data folder is read, and
no test asserts any count of the real data. No reserved seed is passed to anything that could draw: the seeds are only
compared with the constants of the module, and the reserved values appear as data for `seed_is_reserved` and for the
refusal of the declaration. Each test name carries the number of the test table of the brief (`test_NN_...`).
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import inspect
import itertools
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sandbox import as1_declaration as as1
from sandbox import book, k1_seeds, runner
from sandbox import c1m_declaration as c1m
from sandbox import x1_declaration as x1
from sandbox import xs2_declaration as xs2
from sandbox.as1_declaration import AS1Cell, DeclarationError, Stage0Pins
from sandbox.checks import as1_activity_coverage as stage0
from sandbox.x1_universe import REQUIRED_COINS, Classes, load_classes

SANDBOX_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = SANDBOX_DIR / "as1_declaration.py"

# The sha256 of the code that the registered calibration certifies (the pins of the XS2 declaration test, recomputed by
# the author of the build brief at head 65377494).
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
R4_DIGEST = "4c4f25f9a1f779359e37ecf98bfdd26a592352809e7bd590270f10362eeadf6e"

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64
HEX_E = "e" * 64
# The hashes the synthetic Stage 0 file names inside its `inputs`, and the fingerprints of the two pulls.
COVERAGE_HASH = HEX_B
MONTHLY_HASH = HEX_C
FINGERPRINTS = {"um-1d": as1.UM_1D_FINGERPRINT, "um-funding": HEX_B}
MONTHS = stage0.MONTHS

# 2020-01 to 2020-08 have no symbol with bars, so the first usable month of every signal is 2020-09.
DEFAULT_COLUMN = [0] * 8 + [60] * 52

LOOKBACKS = {"avol": (1, 3, 7, 14, 30), "ats": (1, 3, 7, 14, 30), "vret": (7, 14, 30)}
# The study brief's table of stale lags before H and the delay are added (section 6 of the build brief).
LAGS_BEFORE_HOLD = {
    1: (62, 63, 64),
    3: (64, 67, 70),
    7: (68, 75, 82),
    14: (75, 89, 103),
    30: (91, 121, 151),
}
COUNT_KEYS = {"pairs", "combinations", "excluded", "cells", "trialLines", "controls", "charged", "planned", "unrun"}


# Fixtures and helpers


def write_classes(path: Path, *, exchange_info: str = HEX_C) -> Path:
    perp = {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False}
    folders: dict[str, dict[str, object]] = {s: dict(perp) for s in REQUIRED_COINS}
    folders["BTCDOMUSDT"] = {"include": False, "reason": "unclassified-absent", "excluded": False}
    folders["USDCUSDT"] = {"include": False, "reason": "exchange:stable-or-gold", "excluded": True}
    body = {
        "exchangeInfoSha256": exchange_info,
        "constantsSource": "scripts/research/universe-source.ts",
        "constantsSourceSha256": HEX_D,
        "folders": folders,
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def _column(values: list[int] | None) -> list[int]:
    return list(DEFAULT_COLUMN) if values is None else list(values)


def _column_with(index: int, value: int) -> list[int]:
    column = list(DEFAULT_COLUMN)
    column[index] = value
    return column


def _verdict_document(rule: stage0.SignalRule) -> dict[str, Any]:
    return {"enters": rule.enters, "reason": rule.reason, "firstMonth": rule.first_month, "masked": list(rule.masked)}


def rule_document(
    classes_sha: str,
    *,
    bars: list[int] | None = None,
    avol: list[int] | None = None,
    ats: list[int] | None = None,
    vret: list[int] | None = None,
) -> dict[str, Any]:
    """The document of section 7, built the way the producer builds it, by running the Stage 0 rule on a table."""
    bars_, avol_, ats_, vret_ = _column(bars), _column(avol), _column(ats), _column(vret)
    counts = [
        stage0.MonthCounts(m, b, {"avol": a, "ats": t, "vret": v})
        for m, b, a, t, v in zip(MONTHS, bars_, avol_, ats_, vret_, strict=True)
    ]
    verdicts = stage0.apply_input_rule(counts)
    return {
        "marking": stage0.MARKING,
        "schema": stage0.SCHEMA,
        "inputs": {
            "monthlyBySymbolSha256": MONTHLY_HASH,
            "coverageSha256": COVERAGE_HASH,
            "classesSha256": classes_sha,
        },
        "monthly": [
            {"month": m, "symbolsWithBars": b, "avolInput": a, "atsInput": t, "vretInput": v}
            for m, b, a, t, v in zip(MONTHS, bars_, avol_, ats_, vret_, strict=True)
        ],
        "signals": {signal: _verdict_document(verdicts[signal]) for signal in stage0.SIGNALS},
    }


def write_text(path: Path, text: str) -> str:
    data = text.encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def dump(doc: dict[str, Any]) -> str:
    """The producer's serialisation of Stage 0 (`run_rule`): sorted keys, indent 1, a trailing newline."""
    return json.dumps(doc, sort_keys=True, indent=1, allow_nan=False) + "\n"


def write_doc(path: Path, doc: dict[str, Any]) -> str:
    return write_text(path, dump(doc))


@dataclass
class World:
    classes: Classes
    classes_path: Path
    rule_path: Path
    rule_hash: str
    pins: Stage0Pins
    rule: as1.InputRuleVerdict


def build_world(
    tmp_path: Path,
    *,
    tag: str = "",
    exchange_info: str = HEX_C,
    rule_kwargs: dict[str, Any] | None = None,
) -> World:
    classes_path = write_classes(tmp_path / f"classes{tag}.json", exchange_info=exchange_info)
    classes = load_classes(classes_path)
    rule_path = tmp_path / f"input_rule{tag}.json"
    rule_hash = write_doc(rule_path, rule_document(classes.file_sha256, **(rule_kwargs or {})))
    pins = Stage0Pins(rule_hash, COVERAGE_HASH, MONTHLY_HASH, classes.file_sha256)
    return World(classes, classes_path, rule_path, rule_hash, pins, as1.load_input_rule(rule_path, pins=pins))


@pytest.fixture
def world(tmp_path: Path) -> World:
    return build_world(tmp_path)


def build(w: World, fingerprints: dict[str, str] | None = None, code_digest: str = HEX_D) -> as1.Declaration:
    return as1.build_declaration(
        w.classes, w.rule, FINGERPRINTS if fingerprints is None else fingerprints, code_digest, pins=w.pins
    )


def make(w: World, **overrides: object) -> as1.Declaration:
    values: dict[str, object] = {
        "module_seed": as1.MODULE_SEED,
        "sign_seed": as1.SIGN_SEED,
        "calibration_seed": as1.CALIBRATION_SEED,
        "kept": as1.derive_kept(w.rule),
        "counts": dict(as1.COUNTS),
        "input_rule": w.rule,
        "classes_sha256": w.classes.file_sha256,
        "exchange_info_sha256": w.classes.exchange_info_sha256,
        "constants_source": w.classes.constants_source,
        "constants_source_sha256": w.classes.constants_source_sha256,
        "fingerprints": dict(FINGERPRINTS),
        "code_digest": HEX_D,
    }
    values.update(overrides)
    return as1.Declaration(**values)  # type: ignore[arg-type]


def use_pins(monkeypatch: pytest.MonkeyPatch, pins: Stage0Pins) -> None:
    """`main` uses the default pins and has no option for others, so a test swaps the defaults of the two functions."""
    for function in (as1.load_input_rule, as1.build_declaration):
        monkeypatch.setattr(function, "__kwdefaults__", {"pins": pins})


def cli_args(w: World, out: Path, *, fingerprints: dict[str, str] | None = None) -> list[str]:
    args = [
        "--classes",
        str(w.classes_path),
        "--input-rule",
        str(w.rule_path),
        "--code-digest",
        HEX_D,
        "--out",
        str(out),
    ]
    for name, value in (FINGERPRINTS if fingerprints is None else fingerprints).items():
        args += ["--fingerprint", f"{name}={value}"]
    return args


def declaration_text(w: World) -> str:
    return as1.declaration_json(build(w))


def _masked_columns() -> dict[str, list[int]]:
    """The columns of test 21: `ats` fails its share part in 2020-03, 2020-07 and 2021-01 (index 2, 6 and 12)."""
    bars = list(DEFAULT_COLUMN)
    avol = list(DEFAULT_COLUMN)
    ats = list(DEFAULT_COLUMN)
    vret = list(DEFAULT_COLUMN)
    for i in (2, 6):
        bars[i], avol[i], ats[i], vret[i] = 60, 60, 50, 60
    ats[12] = 45
    return {"bars": bars, "avol": avol, "ats": ats, "vret": vret}


# 1. The grid


def test_01_the_grid_counts() -> None:
    pairs = [(signal, L) for signal, lookbacks in LOOKBACKS.items() for L in lookbacks]
    combos = list(itertools.product(pairs, ("mom", "rev"), (1, 7, 28), (30, 50, 100), ("q5",)))
    kept = [c for c in combos if not (c[3] == 100 and c[2] == 1)]
    assert len(pairs) == 13
    assert len(combos) == 234
    assert len(combos) - len(kept) == 26
    assert len(kept) == 208
    cells = as1.expand_cells()
    assert len(cells) == 208
    assert [((c.signal, c.L), c.direction, c.H, c.U, c.weights) for c in cells] == kept
    assert all(c.delay == 0 for c in cells)
    assert Counter(c.signal for c in cells) == {"avol": 80, "ats": 80, "vret": 48}
    lines = as1.trial_lines()
    assert len(lines) == 416
    assert len(as1.control_ids()) == 9
    assert len(lines) + len(as1.control_ids()) == 425 == as1.PLANNED_CHARGED
    assert dict(as1.COUNTS) == {
        "pairs": 13,
        "combinations": 234,
        "excluded": 26,
        "cells": 208,
        "trialLines": 416,
        "controls": 9,
        "charged": 425,
        "planned": 425,
        "unrun": 0,
    }
    assert {signal: tuple(as1.LOOKBACKS_BY_SIGNAL[signal]) for signal in as1.SIGNALS} == LOOKBACKS


# 2. Subset counts and refusals


def test_02_subset_counts() -> None:
    assert len(as1.expand_cells(("vret",))) == 48
    assert len(as1.trial_lines(("vret",))) == 96
    assert len(as1.registry_ids(("avol",))) == 169
    # The order is the order of SIGNALS, whatever the order given.
    assert as1.expand_cells(("vret", "avol")) == as1.expand_cells(("avol", "vret"))


def test_02_signal_arguments_are_refused() -> None:
    with pytest.raises(ValueError, match="signal"):
        as1.expand_cells(("avol", "tbi"))
    with pytest.raises(ValueError, match="at least one"):
        as1.expand_cells(())
    with pytest.raises(ValueError, match="sequence"):
        as1.expand_cells("avol")
    with pytest.raises(ValueError, match="twice"):
        as1.expand_cells(("avol", "avol"))
    with pytest.raises(ValueError, match="twice"):
        as1.trial_lines(("ats", "vret", "ats"))
    with pytest.raises(ValueError, match="twice"):
        as1.registry_ids(("vret", "vret"))


# 3. The excluded combination


def test_03_the_excluded_combination() -> None:
    with pytest.raises(ValueError, match="excluded"):
        AS1Cell("avol", 7, "mom", 1, 100, "q5", 0)
    AS1Cell("avol", 7, "mom", 7, 100, "q5", 0)
    AS1Cell("avol", 7, "mom", 1, 50, "q5", 0)
    assert not any(c.U == 100 and c.H == 1 for c in as1.trial_lines())
    absent = list(itertools.product([(s, L) for s, lookbacks in LOOKBACKS.items() for L in lookbacks], ("mom", "rev")))
    assert len(absent) == 26
    present = {(c.signal, c.L, c.direction, c.H, c.U) for c in as1.expand_cells()}
    assert all((s, L, d, 1, 100) not in present for (s, L), d in absent)


# 4. Axis refusals

GOOD_CELL = {"signal": "avol", "L": 7, "direction": "mom", "H": 7, "U": 50, "weights": "q5", "delay": 0}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("signal", "tbi"),
        ("L", 2),
        ("L", True),
        ("direction", "follow"),
        ("H", 14),
        ("H", True),
        ("U", 40),
        ("U", True),
        ("weights", "rk"),
        ("delay", 2),
        ("delay", True),
        ("delay", -1),
    ],
)
def test_04_a_value_outside_its_axis_is_refused(name: str, value: object) -> None:
    AS1Cell(**GOOD_CELL)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=name):
        AS1Cell(**{**GOOD_CELL, name: value})  # type: ignore[arg-type]


def test_04_the_lookbacks_belong_to_the_signal() -> None:
    with pytest.raises(ValueError, match="L"):
        AS1Cell("vret", 1, "mom", 7, 50, "q5", 0)
    with pytest.raises(ValueError, match="L"):
        AS1Cell("vret", 3, "mom", 7, 50, "q5", 0)
    AS1Cell("avol", 1, "mom", 7, 50, "q5", 0)
    AS1Cell("vret", 7, "mom", 7, 50, "q5", 0)


# 5. Ids


def test_05_ids() -> None:
    assert as1.line_id(AS1Cell("ats", 14, "rev", 7, 50, "q5", 1)) == "as1-ats-L14-rev-H7-U50-q5-d1"
    lines = as1.trial_lines()
    ids = [as1.line_id(c) for c in lines]
    assert len(ids) == len(set(ids)) == 416
    assert not set(ids) & set(as1.control_ids())
    pattern = re.compile(r"^as1-(avol|ats|vret)-L(1|3|7|14|30)-(mom|rev)-H(1|7|28)-U(30|50|100)-q5-d[01]$")
    assert all(pattern.fullmatch(i) for i in ids)
    for early, late in zip(lines[:208], lines[208:], strict=True):
        assert early.delay == 0
        assert late.delay == 1
        assert as1.line_id(late) == as1.line_id(early).removesuffix("-d0") + "-d1"
    assert ids[0] == "as1-avol-L1-mom-H1-U30-q5-d0"


# 6. Controls


def test_06_the_controls() -> None:
    assert as1.control_ids() == (
        "as1-eqw-H1-U30",
        "as1-eqw-H7-U30",
        "as1-eqw-H28-U30",
        "as1-eqw-H1-U50",
        "as1-eqw-H7-U50",
        "as1-eqw-H28-U50",
        "as1-eqw-H7-U100",
        "as1-eqw-H28-U100",
        "as1-baseline-flat",
    )
    assert len(as1.control_ids()) == 9
    assert "as1-eqw-H1-U100" not in as1.control_ids()
    assert as1.BASELINE_FLAT_ID == "as1-baseline-flat"


# 7. Registry ids


def test_07_the_registry_ids() -> None:
    ids = as1.registry_ids()
    assert len(ids) == len(set(ids)) == 425 == 208 + 208 + 8 + 1
    assert set(ids) == {as1.line_id(c) for c in as1.trial_lines()} | set(as1.control_ids())
    assert ids.count(as1.BASELINE_FLAT_ID) == 1
    assert sum(i.startswith("as1-eqw-") for i in ids) == 8
    assert len(as1.registry_ids(("avol",))) == 169 == 80 + 80 + 8 + 1


# 8. The stale lags, by hand


def test_08_the_stale_lags_by_hand() -> None:
    assert as1.stale_lags(AS1Cell("avol", 7, "mom", 1, 50, "q5", 1)) == (70, 77, 84)
    assert as1.stale_lags(AS1Cell("avol", 1, "mom", 1, 30, "q5", 0)) == (63, 64, 65)
    assert as1.stale_lags(AS1Cell("avol", 30, "rev", 28, 30, "q5", 0)) == (119, 149, 179)
    assert as1.stale_lags(AS1Cell("avol", 30, "rev", 28, 30, "q5", 1)) == (120, 150, 180)
    assert as1.stale_lags(AS1Cell("vret", 7, "mom", 28, 30, "q5", 0)) == (96, 103, 110)
    assert as1.stale_lag_values(AS1Cell("avol", 7, "mom", 1, 50, "q5", 1)) == (70, 77, 84)
    assert as1.stale_lag_values(AS1Cell("vret", 7, "mom", 28, 30, "q5", 0)) == (96, 103, 110)


# 9. The stale lags, tied


def test_09_the_two_formulas_agree_on_every_line(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    real = book.stale_lags

    def spy(cell: book.Cell) -> tuple[int, ...]:
        called.append(cell.signal)
        return real(cell)

    monkeypatch.setattr(book, "stale_lags", spy)
    lines = as1.trial_lines()
    assert len(lines) == 416
    for cell in lines:
        lags = as1.stale_lags(cell)
        assert lags == as1.stale_lag_values(cell)
        assert len(lags) == 3
        assert as1.carrier(cell).signal == "res"
        if cell.H == 1 and cell.delay == 0:
            assert tuple(lag - cell.H - cell.delay for lag in lags) == LAGS_BEFORE_HOLD[cell.L]
    assert called == ["res"] * 416


# 10. The warm-up


def test_10_the_warmup_days() -> None:
    lines = as1.trial_lines()
    assert min(as1.warmup_days(c) for c in lines if c.delay == 0) == 125
    assert max(as1.warmup_days(c) for c in lines if c.delay == 0) == 268
    assert min(as1.warmup_days(c) for c in lines if c.delay == 1) == 126
    assert max(as1.warmup_days(c) for c in lines if c.delay == 1) == 269
    assert as1.parameters()["maxWarmupDays"] == {"delay0": 268, "delay1": 269}
    assert as1.parameters()["minWarmupDays"] == {"delay0": 125, "delay1": 126}
    assert as1.warmup_days(AS1Cell("avol", 1, "mom", 1, 30, "q5", 0)) == 125
    assert as1.warmup_days(AS1Cell("avol", 30, "rev", 28, 30, "q5", 0)) == 268


# 11. The reference window


def test_11_the_reference_window(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    assert as1.REFERENCE_WINDOW_DAYS == book.BETA_DAYS == 60
    make(world)
    monkeypatch.setattr(book, "BETA_DAYS", 61)
    with pytest.raises(DeclarationError, match="reference window"):
        make(world)


# 12. The carrier is shared


def test_12_the_carrier_is_shared_and_never_a_key(world: World) -> None:
    a = AS1Cell("avol", 7, "mom", 7, 50, "q5", 0)
    b = AS1Cell("ats", 7, "mom", 7, 50, "q5", 0)
    c = AS1Cell("vret", 7, "mom", 7, 50, "q5", 0)
    assert as1.carrier(a) == as1.carrier(b) == as1.carrier(c)
    assert as1.carrier(a).signal == "res"
    assert as1.carrier(a).S == 0
    assert as1.carrier(a).L == 7
    carrier_id = book.cell_id(as1.carrier(a))
    body = json.loads(declaration_text(world))
    assert carrier_id not in body["staleLags"]
    assert carrier_id not in body["axes"]["controls"]
    assert all(key.startswith("as1-") for key in body["staleLags"])


# 13. The line id is the key


def test_13_the_line_id_is_the_key(world: World) -> None:
    text = declaration_text(world)
    body = json.loads(text)
    kept = body["axes"]["keptSignals"]
    assert set(body["staleLags"]) == {as1.line_id(c) for c in as1.trial_lines(kept)}
    assert len(body["staleLags"]) == 416
    assert not any(key.startswith("x1-") for key in body["staleLags"])
    assert "cell_id" not in text
    assert body["staleLags"]["as1-avol-L1-mom-H1-U30-q5-d0"] == [63, 64, 65]
    assert body["staleLags"]["as1-avol-L7-mom-H1-U50-q5-d1"] == [70, 77, 84]


# 14. The verdict loader accepts a good file


def test_14_the_loader_accepts_the_good_file(world: World) -> None:
    rule = world.rule
    assert rule.file_sha256 == world.rule_hash
    assert rule.coverage_sha256 == COVERAGE_HASH
    assert rule.monthly_by_symbol_sha256 == MONTHLY_HASH
    assert rule.classes_sha256 == world.classes.file_sha256
    assert set(rule.signals) == {"avol", "ats", "vret"}
    for signal in as1.SIGNALS:
        assert rule.signals[signal] == as1.SignalVerdict(True, None, "2020-09", ())
    with pytest.raises(TypeError):
        rule.signals["avol"] = rule.signals["ats"]  # type: ignore[index]


# 15. Hash refusals


def test_15_a_changed_byte_is_refused_before_parsing(world: World, tmp_path: Path) -> None:
    raw = world.rule_path.read_bytes()
    changed = tmp_path / "changed.json"
    changed.write_bytes(b"[" + raw[1:])
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        as1.load_input_rule(changed, pins=world.pins)
    other = Stage0Pins(HEX_E, COVERAGE_HASH, MONTHLY_HASH, world.classes.file_sha256)
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        as1.load_input_rule(world.rule_path, pins=other)
    with pytest.raises(DeclarationError, match="64 lowercase hex"):
        as1.read_declaration(world.rule_path, "nothex")


# 16. Structure refusals


def _set(path: tuple[Any, ...], value: object) -> Callable[[dict[str, Any]], None]:
    def edit(doc: dict[str, Any]) -> None:
        target: Any = doc
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return edit


def _delete(path: tuple[Any, ...]) -> Callable[[dict[str, Any]], None]:
    def edit(doc: dict[str, Any]) -> None:
        target: Any = doc
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return edit


def _swap_months(doc: dict[str, Any]) -> None:
    rows = doc["monthly"]
    rows[3], rows[4] = rows[4], rows[3]


def _drop_last_month(doc: dict[str, Any]) -> None:
    del doc["monthly"][-1]


RULE_REFUSALS: list[tuple[str, Callable[[dict[str, Any]], None], str]] = [
    ("extra top-level key", _set(("extra",), 1), "exactly the keys"),
    ("missing top-level key", _delete(("signals",)), "exactly the keys"),
    ("field9 as an extra key", _set(("field9",), {}), "exactly the keys"),
    ("wrong marking", _set(("marking",), "other"), "marking"),
    ("wrong schema", _set(("schema",), "as1-input-rule-2"), "schema"),
    ("inputs extra key", _set(("inputs", "extra"), HEX_A), "exactly the keys"),
    ("inputs bad hex", _set(("inputs", "coverageSha256"), "XYZ"), "64 lowercase hex"),
    ("coverage differs from its pin", _set(("inputs", "coverageSha256"), HEX_E), "differs from its pin"),
    ("monthly differs from its pin", _set(("inputs", "monthlyBySymbolSha256"), HEX_E), "differs from its pin"),
    ("classes differs from its pin", _set(("inputs", "classesSha256"), HEX_E), "differs from its pin"),
    ("59 months", _drop_last_month, "list of 60 rows"),
    ("month out of order", _swap_months, "in order"),
    ("month row extra key", _set(("monthly", 5, "extra"), 1), "exactly the keys"),
    ("a string where an int is", _set(("monthly", 20, "symbolsWithBars"), "60"), "non-negative integer"),
    ("a float count", _set(("monthly", 20, "vretInput"), 60.0), "non-negative integer"),
    ("a negative count", _set(("monthly", 20, "atsInput"), -1), "non-negative integer"),
    ("avolInput above the symbols with bars", _set(("monthly", 20, "avolInput"), 61), "above the symbols with bars"),
    ("atsInput above the symbols with bars", _set(("monthly", 20, "atsInput"), 61), "above the symbols with bars"),
    ("vretInput above the symbols with bars", _set(("monthly", 20, "vretInput"), 61), "above the symbols with bars"),
    ("signal missing", _delete(("signals", "vret")), "exactly the keys"),
    ("signal extra", _set(("signals", "tbi"), {}), "exactly the keys"),
    ("signal missing a key", _delete(("signals", "avol", "masked")), "exactly the keys"),
    ("enters not a bool", _set(("signals", "avol", "enters"), 1), "bool"),
    ("reason not a string", _set(("signals", "avol", "reason"), 5), "string or null"),
    ("first month not a month", _set(("signals", "avol", "firstMonth"), "2019-12"), "months of Stage 0"),
    ("masked not a list", _set(("signals", "avol", "masked"), "2020-01"), "masked must be a list"),
    ("masked not months", _set(("signals", "avol", "masked"), ["nope"]), "months of Stage 0"),
    ("masked not ascending", _set(("signals", "avol", "masked"), ["2020-04", "2020-03"]), "ascending"),
    ("entering with a reason", _set(("signals", "avol", "reason"), "no first usable month"), "has a reason"),
    ("entering without a first month", _set(("signals", "avol", "firstMonth"), None), "first month"),
    ("entering with a late first month", _set(("signals", "avol", "firstMonth"), "2021-11"), "first month"),
    (
        "leaving without a reason",
        lambda doc: doc["signals"]["vret"].update({"enters": False, "firstMonth": None}),
        "needs a reason",
    ),
]


@pytest.mark.parametrize(("label", "edit", "match"), RULE_REFUSALS, ids=[r[0] for r in RULE_REFUSALS])
def test_16_verdict_structure_refusals(
    tmp_path: Path, label: str, edit: Callable[[dict[str, Any]], None], match: str
) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    doc = rule_document(classes.file_sha256)
    edit(doc)
    path = tmp_path / "input_rule.json"
    pins = Stage0Pins(write_doc(path, doc), COVERAGE_HASH, MONTHLY_HASH, classes.file_sha256)
    with pytest.raises(DeclarationError, match=match):
        as1.load_input_rule(path, pins=pins)


def test_16_a_duplicate_key_and_a_nan_token_are_refused(tmp_path: Path) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    text = dump(rule_document(classes.file_sha256))
    duplicate = text.replace(
        '"schema": "as1-input-rule-1",', '"schema": "as1-input-rule-1",\n "schema": "as1-input-rule-1",'
    )
    assert duplicate != text
    nan = text.replace('"atsInput": 0,', '"atsInput": NaN,')
    assert nan != text
    infinity = text.replace('"atsInput": 0,', '"atsInput": -Infinity,')
    assert infinity != text
    for label, body, match in (
        ("duplicate", duplicate, "duplicate key"),
        ("nan", nan, "not valid JSON"),
        ("infinity", infinity, "not valid JSON"),
        ("garbage", "{not json", "not valid JSON"),
        ("list", "[]", "exactly the keys"),
    ):
        path = tmp_path / f"{label}.json"
        pins = Stage0Pins(write_text(path, body), COVERAGE_HASH, MONTHLY_HASH, classes.file_sha256)
        with pytest.raises(DeclarationError, match=match):
            as1.load_input_rule(path, pins=pins)


# 17. The three relations of the monthly table


def test_17_the_relations_of_the_monthly_table(tmp_path: Path) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    sha = classes.file_sha256

    def load(name: str, **columns: list[int]) -> as1.InputRuleVerdict:
        path = tmp_path / f"{name}.json"
        pins = Stage0Pins(write_doc(path, rule_document(sha, **columns)), COVERAGE_HASH, MONTHLY_HASH, sha)
        return as1.load_input_rule(path, pins=pins)

    # avolInput 59, atsInput 59 and vretInput 60 in 2021-09: relation 2 refuses.
    with pytest.raises(DeclarationError, match="avolInput differs from vretInput"):
        load("relation2", avol=_column_with(20, 59), ats=_column_with(20, 59))
    # atsInput 60 above avolInput 59 (and vretInput 59): relation 3 refuses.
    with pytest.raises(DeclarationError, match="atsInput is above avolInput"):
        load("relation3", avol=_column_with(20, 59), vret=_column_with(20, 59))
    # atsInput below avolInput is accepted.
    below = load("below", ats=_column_with(20, 59))
    assert below.signals["ats"].enters is True
    assert below.signals["avol"].enters is True


# 18. The verdict is re-derived


def test_18_a_hand_edited_verdict_is_refused(tmp_path: Path) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    sha = classes.file_sha256

    def refused(doc: dict[str, Any], name: str) -> None:
        path = tmp_path / f"{name}.json"
        pins = Stage0Pins(write_doc(path, doc), COVERAGE_HASH, MONTHLY_HASH, sha)
        with pytest.raises(DeclarationError, match="differs from its own monthly table"):
            as1.load_input_rule(path, pins=pins)

    # The monthly table says ats enters. The edit says it leaves, with a reason, which is well formed.
    doc = rule_document(sha)
    doc["signals"]["ats"] = {"enters": False, "reason": stage0.REASON_NO_MONTH, "firstMonth": None, "masked": []}
    refused(doc, "enters")
    # The share part of ats fails in 2021-01 (50 of 60 symbols): the re-derived first month is 2021-02 and the file
    # still says 2020-09. Neither avolInput nor vretInput is edited, because relation 2 would refuse first.
    doc = rule_document(sha)
    doc["monthly"][12]["atsInput"] = 50
    refused(doc, "share")
    # A masked month the table does not support.
    doc = rule_document(sha)
    doc["signals"]["avol"]["masked"] = ["2020-03"]
    refused(doc, "masked")
    # The unedited document is accepted by the same code path.
    path = tmp_path / "good.json"
    pins = Stage0Pins(write_doc(path, rule_document(sha)), COVERAGE_HASH, MONTHLY_HASH, sha)
    assert as1.load_input_rule(path, pins=pins).signals["ats"].enters is True


# 19. The rule parameters are hashed


def test_19_a_rule_constant_moves_the_hash(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    base = as1.declaration_hash(build(world))
    # 51 is at most the 60 symbols with input of every month with bars, so the re-derived verdict does not change and
    # only the hash moves. A value above 60 would make the loader refuse before any hash is compared.
    monkeypatch.setattr(stage0, "MIN_SYMBOLS", 51)
    assert as1.parameters()["inputRule"]["minSymbols"] == 51
    assert as1.declaration_hash(build(world)) != base
    assert as1.load_input_rule(world.rule_path, pins=world.pins).signals["avol"].first_month == "2020-09"


# 20. derive_kept and the all-three rule


def test_20_derive_kept_and_the_all_three_rule(tmp_path: Path) -> None:
    every = build_world(tmp_path, tag="a")
    assert as1.derive_kept(every.rule) == ("avol", "ats", "vret")
    assert build(every).kept == ("avol", "ats", "vret")
    late = build_world(tmp_path, tag="b", rule_kwargs={"ats": [0] * 22 + [60] * 38})
    assert late.rule.signals["ats"].enters is False
    assert late.rule.signals["ats"].first_month == "2021-11"
    assert late.rule.signals["ats"].reason == stage0.REASON_LATE
    assert as1.derive_kept(late.rule) == ("avol", "vret")
    with pytest.raises(DeclarationError, match="all three signals"):
        build(late)
    absent = build_world(tmp_path, tag="c", rule_kwargs={"ats": [0] * 60})
    assert absent.rule.signals["ats"].reason == stage0.REASON_NO_MONTH
    assert as1.derive_kept(absent.rule) == ("avol", "vret")
    with pytest.raises(DeclarationError, match="all three signals"):
        build(absent)
    none = build_world(tmp_path, tag="d", rule_kwargs={"avol": [0] * 60, "ats": [0] * 60, "vret": [0] * 60})
    with pytest.raises(DeclarationError, match="closed unrun"):
        as1.derive_kept(none.rule)
    with pytest.raises(DeclarationError, match="closed unrun"):
        build(none)
    latest = build_world(tmp_path, tag="e", rule_kwargs={"ats": [0] * 21 + [60] * 39})
    assert latest.rule.signals["ats"].enters is True
    assert latest.rule.signals["ats"].first_month == "2021-10"
    assert as1.derive_kept(latest.rule) == ("avol", "ats", "vret")
    assert as1.effective_windows(latest.rule)["ats"][0] == "2021-10"


# 21. Effective windows


def test_21_each_kept_signal_takes_its_own_window(tmp_path: Path) -> None:
    w = build_world(tmp_path, rule_kwargs=_masked_columns())
    windows = as1.effective_windows(w.rule)
    assert windows == {
        "avol": ("2020-09", ()),
        "ats": ("2021-02", ("2020-03", "2020-07", "2021-01")),
        "vret": ("2020-09", ()),
    }
    body = json.loads(declaration_text(w))
    assert body["effective"] == {
        "avol": {"firstMonth": "2020-09", "masked": []},
        "ats": {"firstMonth": "2021-02", "masked": ["2020-03", "2020-07", "2021-01"]},
        "vret": {"firstMonth": "2020-09", "masked": []},
    }
    assert body["inputRule"]["signals"]["ats"]["firstMonth"] == "2021-02"
    floor = [0] * 8 + [60] * 4 + [45] + [60] * 47
    second = build_world(
        tmp_path,
        tag="floor",
        rule_kwargs={"bars": floor, "avol": floor, "ats": floor, "vret": floor},
    )
    assert as1.effective_windows(second.rule) == {
        "avol": ("2021-02", ()),
        "ats": ("2021-02", ()),
        "vret": ("2021-02", ()),
    }


# 22. The pins


def test_22_stage0_pins_refuse_a_bad_hash() -> None:
    Stage0Pins(HEX_A, HEX_B, HEX_C, HEX_D)
    for field in ("input_rule_file", "coverage", "monthly_by_symbol", "classes"):
        for bad in ("nothex", HEX_A.upper(), HEX_A[:-1]):
            values = {"input_rule_file": HEX_A, "coverage": HEX_B, "monthly_by_symbol": HEX_C, "classes": HEX_D}
            values[field] = bad
            with pytest.raises(DeclarationError, match=field):
                Stage0Pins(**values)
    pins = as1.STAGE0_PINS
    assert pins.input_rule_file == "02fb18b860c21530b8197ae20e75bd7eff345861af649efe40aa1a887e88f63c"
    assert pins.classes == "99bc64f1ec0148080ab1e91a7045d0c1b1340ff4bb4b6f43d6c8b0c7cbf993f8"
    assert pins.coverage == "699e771cddb75ce66521195b80d540a0bda2943d730916075dbd82e7e8a64092"
    assert pins.monthly_by_symbol == "cf6e751000c72832db4dac9587791779d3b1078f1eb2ec556db609995dd8c1b9"


# 23. Declaration refusals


def test_23_the_declaration_refuses(world: World) -> None:
    make(world)
    for name, bad in (
        ("module_seed", as1.MODULE_SEED + 1),
        ("sign_seed", as1.SIGN_SEED + 1),
        ("calibration_seed", as1.CALIBRATION_SEED + 1),
        ("module_seed", True),
        ("sign_seed", float(as1.SIGN_SEED)),
        ("calibration_seed", False),
    ):
        with pytest.raises(DeclarationError, match=name):
            make(world, **{name: bad})
    with pytest.raises(DeclarationError, match="loaded verdict file"):
        make(world, input_rule="rule")
    with pytest.raises(DeclarationError, match="kept differs"):
        make(world, kept=("avol", "ats"))
    with pytest.raises(DeclarationError, match="kept differs"):
        make(world, kept=("vret", "ats", "avol"))
    with pytest.raises(DeclarationError, match="counts must be integers"):
        make(world, counts={k: float(v) for k, v in as1.COUNTS.items()})
    with pytest.raises(DeclarationError, match="counts differ"):
        make(world, counts={"pairs": 13})
    with pytest.raises(DeclarationError, match="counts differ"):
        make(world, counts={**as1.COUNTS, "charged": 426})
    with pytest.raises(DeclarationError, match="classes_sha256 differs"):
        make(world, classes_sha256=HEX_E)
    with pytest.raises(DeclarationError, match="constants_source"):
        make(world, constants_source="elsewhere.ts")
    for field in ("classes_sha256", "exchange_info_sha256", "constants_source_sha256", "code_digest"):
        with pytest.raises(DeclarationError, match=field):
            make(world, **{field: "A" * 64})
    missing = dict(FINGERPRINTS)
    del missing["um-funding"]
    with pytest.raises(DeclarationError, match="missing fingerprints"):
        make(world, fingerprints=missing)
    with pytest.raises(DeclarationError, match="unexpected fingerprints"):
        make(world, fingerprints={**FINGERPRINTS, "um-1h": HEX_A})
    with pytest.raises(DeclarationError, match="fingerprint um-funding"):
        make(world, fingerprints={**FINGERPRINTS, "um-funding": "xyz"})
    with pytest.raises(DeclarationError, match="pinned pull"):
        make(world, fingerprints={**FINGERPRINTS, "um-1d": HEX_E})


def test_23_kept_of_two_signals_is_refused_with_the_all_three_message(tmp_path: Path) -> None:
    w = build_world(tmp_path, rule_kwargs={"ats": [0] * 60})
    assert as1.derive_kept(w.rule) == ("avol", "vret")
    with pytest.raises(DeclarationError, match="all three signals"):
        make(w)


@pytest.mark.parametrize("field", ["file_sha256", "coverage_sha256", "monthly_by_symbol_sha256", "classes_sha256"])
def test_23_a_verdict_built_by_hand_with_a_bad_hash_is_refused(world: World, field: str) -> None:
    make(world)
    bad = dataclasses.replace(world.rule, **{field: "not-a-hash"})
    with pytest.raises(DeclarationError, match=f"input_rule.{field}"):
        make(world, input_rule=bad)


def test_23_build_declaration_refuses_another_classes_file(world: World, tmp_path: Path) -> None:
    other_classes = load_classes(write_classes(tmp_path / "other.json", exchange_info=HEX_E))
    with pytest.raises(DeclarationError, match="pinned classes file"):
        as1.build_declaration(other_classes, world.rule, FINGERPRINTS, HEX_D, pins=world.pins)
    assert build(world).kept == ("avol", "ats", "vret")


# 24. Seeds in use and repeats


def test_24_seeds_in_use_and_repeated_seeds_are_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (
        ("MODULE_SEED", 20270125),
        ("SIGN_SEED", 20261208),
        ("CALIBRATION_SEED", 60351),
        ("CALIBRATION_TIMING_SEED", 20270111),
        ("STUDY_TIMING_SEED", 20270261),
        ("VIEW_SEED", 20270295),
        ("TRIAL_SEED", 38500),
        ("SIGN_SEED", as1.MODULE_SEED),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(as1, name, value)
            with pytest.raises(DeclarationError, match="seed in use or repeats"):
                make(world)


# 25. The generator must agree with the table


def test_25_the_generator_must_agree_with_the_table(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    shorter = {"avol": (1, 3, 7, 14, 30), "ats": (1, 3, 7, 14, 30), "vret": (7, 14)}
    for name, value in (
        ("LOOKBACKS_BY_SIGNAL", shorter),
        ("HOLDS", (7, 28)),
        ("UNIVERSES", (30, 50)),
        ("DIRECTIONS", ("mom",)),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(as1, name, value)
            with pytest.raises(DeclarationError, match="generator disagrees"):
                make(world)


# 26. Duplicate and carrier ids


def test_26_duplicate_ids_and_carrier_ids_are_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(as1, "BASELINE_FLAT_ID", "as1-eqw-H1-U30")
        with pytest.raises(DeclarationError, match="not distinct"):
            make(world)
    with monkeypatch.context() as patch:
        carrier_id = book.cell_id(as1.carrier(AS1Cell("avol", 1, "mom", 1, 30, "q5", 0)))
        patch.setattr(as1, "BASELINE_FLAT_ID", carrier_id)
        with pytest.raises(DeclarationError, match="id of a carrier"):
            make(world)


# 27. The seeds

LATER = {
    20270201,
    20270202,
    20270203,
    515171,
    20270211,
    20270212,
    20270213,
    20270214,
    515181,
    515182,
    515183,
    20270221,
    20270231,
    20270232,
    20270241,
    20270242,
    20270243,
    20270244,
    20270251,
    20270252,
    20270261,
    20270262,
    20270263,
    20270264,
    515191,
    20270271,
    20270272,
    20270281,
    20270282,
    20270283,
    20270291,
    20270292,
    20270293,
    20270294,
    20270295,
    20270296,
}


def test_27_the_seeds() -> None:
    assert as1.OWN_SEEDS == (20270301, 20270302, 20270303, 20270304, 20270305, 20270306, 49001)
    assert len(set(as1.OWN_SEEDS)) == 7
    assert not any(as1.seed_is_reserved(seed) for seed in as1.OWN_SEEDS)
    assert as1.SEEDS_IN_USE == (*k1_seeds.RESERVED_SEEDS, *as1.LATER_STUDY_SEEDS)
    assert set(as1.SEEDS_IN_USE) == set(k1_seeds.RESERVED_SEEDS) | LATER
    assert len(as1.SEEDS_IN_USE) == len(set(as1.SEEDS_IN_USE))
    assert set(xs2.SEEDS_IN_USE) | set(c1m.SEEDS_IN_USE) <= set(as1.SEEDS_IN_USE)
    assert as1.TEST_SEED_FLOOR == 49100
    assert as1.RESERVED_BLOCK == (35000, 49000)
    for reserved in (35000, 48999, 20270111, 20270296):
        assert as1.seed_is_reserved(reserved), reserved
    for free in (34999, 49000, 49001, 49100, 20270301, 20270306):
        assert not as1.seed_is_reserved(free), free
    assert not as1.seed_is_reserved(True)
    assert not as1.seed_is_reserved(20270111.0)


# 28. Determinism


def test_28_the_json_is_canonical_and_deterministic(world: World) -> None:
    one = build(world)
    text = as1.declaration_json(one)
    assert text == as1.declaration_json(build(world))
    assert as1.declaration_hash(one) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert not text.endswith("\n")
    reversed_fingerprints = dict(reversed(FINGERPRINTS.items()))
    assert as1.declaration_hash(build(world, reversed_fingerprints)) == as1.declaration_hash(one)
    assert as1.declaration_hash(make(world)) == as1.declaration_hash(one)


# 29. The hash moves


def test_29_the_hash_changes_with_each_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = build_world(tmp_path, tag="base")
    base = as1.declaration_hash(build(w))
    seen = {base}

    def check(value: str) -> None:
        assert value not in seen
        seen.add(value)

    check(as1.declaration_hash(build(w, {**FINGERPRINTS, "um-funding": HEX_D})))
    check(as1.declaration_hash(build(w, code_digest=HEX_E)))
    check(as1.declaration_hash(make(w, exchange_info_sha256=HEX_E)))
    check(as1.declaration_hash(make(w, constants_source_sha256=HEX_E)))
    other_classes = build_world(tmp_path, tag="classes", exchange_info=HEX_E)
    check(as1.declaration_hash(build(other_classes)))
    masked = build_world(tmp_path, tag="masked", rule_kwargs=_masked_columns())
    check(as1.declaration_hash(build(masked)))
    for name, value in (
        ("STALE_LAG_STEPS", 2),
        ("STALE_LAG_MAX_WINDOW", 29),
        ("FEE", 0.0006),
        ("TAIL_BPS", 51.0),
        ("VIEW_TAIL_BPS", (10.0, 26.0)),
        ("NULL_RESAMPLES", 1999),
        ("SIGN_DRAWS", 1999),
        ("NULL_MEAN_BLOCK", 6.0),
        ("EQW_ID_FORM", "as1-eqw-U{U}-H{H}"),
        ("BASELINE_FLAT_ID", "as1-flat"),
        ("BRIEF_SHA256", HEX_A),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(as1, name, value)
            check(as1.declaration_hash(build(w)))
    with monkeypatch.context() as patch:
        # The planned count is in the hash through `parameters`, and the table of counts disagrees with it too.
        patch.setattr(as1, "PLANNED_CHARGED", 426)
        assert as1.parameters()["plannedCharged"] == 426
    for name, value in (("MIN_CANDIDATES", 9), ("LAM_LAGS", 11), ("SIGN_BLOCK_DAYS", 6), ("MIN_STAT_DAYS", 31)):
        with monkeypatch.context() as patch:
            patch.setattr(book, name, value)
            check(as1.declaration_hash(build(w)))
    for name, value in (
        ("BAR_DAYS_MIN", 19),
        ("MAX_UNUSABLE_DAYS", 2),
        ("SHARE_PERCENT", 94),
        ("LATEST_FIRST_MONTH", "2021-11"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(stage0, name, value)
            check(as1.declaration_hash(build(w)))


# 30. A missing book parameter


@pytest.mark.parametrize("name", ["MIN_CANDIDATES", "LAM_LAGS", "SIGN_BLOCK_DAYS", "MIN_STAT_DAYS"])
def test_30_a_missing_book_parameter_is_refused(world: World, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.delattr(book, name)
    with pytest.raises(DeclarationError, match=name):
        as1.declaration_json(build(world))


# 31. The JSON layout


def test_31_the_json_layout(world: World) -> None:
    text = declaration_text(world)

    def refuse(name: str) -> object:
        raise AssertionError(f"the JSON holds {name}")

    body = json.loads(text, parse_constant=refuse)
    assert set(body) == {
        "study",
        "label",
        "axes",
        "counts",
        "staleLags",
        "parameters",
        "seeds",
        "inputRule",
        "effective",
        "exclusion",
        "fingerprints",
        "record",
        "codeDigest",
    }
    assert body["study"] == "as1-activity-states"
    assert body["label"] == "SANDBOX, exploration, no claim"
    assert as1.LABEL == stage0.MARKING
    assert set(body["counts"]) == COUNT_KEYS
    assert body["counts"]["charged"] == 425
    assert len(body["staleLags"]) == 416
    axes = body["axes"]
    assert set(axes) == {
        "signals",
        "keptSignals",
        "lookbacksBySignal",
        "directions",
        "holds",
        "universes",
        "weights",
        "delays",
        "excluded",
        "carrierSignal",
        "baselineFlatId",
        "eqwIdForm",
        "idForm",
        "pairs",
        "controls",
    }
    assert len(axes["controls"]) == 9
    assert axes["excluded"] == {"universe": 100, "hold": 1}
    assert axes["carrierSignal"] == "res"
    assert axes["eqwIdForm"] == "as1-eqw-H{H}-U{U}"
    assert axes["idForm"] == "as1-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>"
    assert axes["lookbacksBySignal"] == {
        "avol": [1, 3, 7, 14, 30],
        "ats": [1, 3, 7, 14, 30],
        "vret": [7, 14, 30],
    }
    assert len(axes["pairs"]) == 13
    assert axes["pairs"][:2] == [["avol", 1], ["avol", 3]]
    assert axes["pairs"][10:] == [["vret", 7], ["vret", 14], ["vret", 30]]
    assert body["effective"] == {
        signal: {"firstMonth": entry["firstMonth"], "masked": entry["masked"]}
        for signal, entry in body["inputRule"]["signals"].items()
    }
    assert set(body["effective"]) == {"avol", "ats", "vret"}
    assert set(body["parameters"]) == {
        "minCandidates",
        "lamLags",
        "signBlockDays",
        "minTestedDays",
        "fee",
        "tailBps",
        "viewTailBps",
        "nullResamples",
        "signDraws",
        "nullMeanBlock",
        "controlIdForm",
        "staleLagMaxWindow",
        "staleLagSteps",
        "referenceWindowDays",
        "maxWarmupDays",
        "minWarmupDays",
        "inputRule",
        "plannedKey",
        "plannedCharged",
    }
    assert body["parameters"]["plannedKey"] == "as1_activity_states"
    assert body["parameters"]["referenceWindowDays"] == 60
    assert body["parameters"]["inputRule"] == {
        "barDaysMin": 20,
        "maxUnusableDays": 1,
        "minSymbols": 50,
        "sharePercent": 95,
        "latestFirstMonth": "2021-10",
    }
    assert body["seeds"] == {"module": 20270302, "sign": 20270303, "calibration": 20270301}
    assert set(body["inputRule"]) == {
        "schema",
        "fileSha256",
        "coverageSha256",
        "monthlyBySymbolSha256",
        "classesSha256",
        "signals",
    }
    assert body["exclusion"]["handExcluded"] == ["BTCDOMUSDT", "DEFIUSDT"]
    assert body["fingerprints"] == FINGERPRINTS
    assert body["record"] == {"studyBriefSha256": "26b4407f9767cdef36ef9ad49a251b3bc3793e233d0281f706df47d37e5fc290"}
    assert body["codeDigest"] == HEX_D


# 32. Shared constants


def test_32_shared_constants_equal_the_calibrated_ones() -> None:
    defaults = {k: v.default for k, v in inspect.signature(book.cost_of_side).parameters.items()}
    assert defaults["fee"] == as1.FEE == x1.FEE == c1m.FEE == xs2.FEE
    assert defaults["tail_bps"] == as1.TAIL_BPS == x1.TAIL_BPS == c1m.TAIL_BPS == xs2.TAIL_BPS
    assert as1.VIEW_TAIL_BPS == x1.VIEW_TAIL_BPS == c1m.VIEW_TAIL_BPS == xs2.VIEW_TAIL_BPS
    assert as1.NULL_RESAMPLES == x1.NULL_RESAMPLES == c1m.NULL_RESAMPLES == xs2.NULL_RESAMPLES
    assert as1.SIGN_DRAWS == x1.SIGN_DRAWS == c1m.SIGN_DRAWS == xs2.SIGN_DRAWS
    assert as1.NULL_MEAN_BLOCK == x1.NULL_MEAN_BLOCK == c1m.NULL_MEAN_BLOCK == xs2.NULL_MEAN_BLOCK
    assert as1.SIGNALS == stage0.SIGNALS
    assert as1.DELAYS == xs2.DELAYS
    assert as1.DIRECTIONS == xs2.DIRECTIONS
    assert as1.HOLDS == xs2.HOLDS
    assert as1.UNIVERSES == xs2.UNIVERSES
    assert as1.FINGERPRINT_NAMES == xs2.FINGERPRINT_NAMES


# 33. The command


def test_33_the_command(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_pins(monkeypatch, world.pins)
    out = tmp_path / "declaration.json"
    assert as1.main(cli_args(world, out)) == 0
    captured = capsys.readouterr()
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert captured.out.splitlines() == [
        f"sha256 {digest}",
        "signals avol,ats,vret",
        "first_month avol 2020-09",
        "first_month ats 2020-09",
        "first_month vret 2020-09",
        "masked_months avol 0",
        "masked_months ats 0",
        "masked_months vret 0",
        "pairs 13",
        "cells 208",
        "trial_lines 416",
        "controls 9",
        "charged 425",
        "planned 425",
        "unrun 0",
    ]
    assert captured.err == ""
    assert out.read_text(encoding="utf-8") == declaration_text(world)
    assert not out.read_bytes().endswith(b"\n")
    before = out.read_bytes()
    assert as1.main(cli_args(world, out)) == 2
    again = capsys.readouterr()
    assert again.out == ""
    assert again.err != ""
    assert out.read_bytes() == before
    refused = tmp_path / "refused.json"
    for argv in (
        cli_args(world, refused, fingerprints={"um-1d": as1.UM_1D_FINGERPRINT}),
        cli_args(world, refused, fingerprints={"um-1d": HEX_E, "um-funding": HEX_B}),
        cli_args(world, refused, fingerprints={"um-1d": as1.UM_1D_FINGERPRINT, "um-funding": "xyz"}),
        [*cli_args(world, refused), "--fingerprint", "broken"],
        [*cli_args(world, refused), "--fingerprint", f"um-1d={HEX_A}"],
        [*cli_args(world, refused), "--fingerprint", f"={HEX_A}"],
    ):
        assert as1.main(argv) == 2
        assert capsys.readouterr().out == ""
        assert not refused.exists()


def test_33_a_source_file_that_is_not_the_classes_files(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_pins(monkeypatch, world.pins)
    source = tmp_path / "universe-source.ts"
    source.write_text("export const X = 1\n", encoding="utf-8")
    refused = tmp_path / "refused.json"
    assert as1.main([*cli_args(world, refused), "--constants-source", str(source)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "constants source" in captured.err
    assert not refused.exists()


def test_33_a_verdict_that_does_not_let_all_three_enter_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = build_world(tmp_path, rule_kwargs={"ats": [0] * 60})
    use_pins(monkeypatch, w.pins)
    out = tmp_path / "declaration.json"
    assert as1.main(cli_args(w, out)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "all three signals" in captured.err
    assert not out.exists()
    none = build_world(tmp_path, tag="none", rule_kwargs={"avol": [0] * 60, "ats": [0] * 60, "vret": [0] * 60})
    use_pins(monkeypatch, none.pins)
    assert as1.main(cli_args(none, out)) == 2
    closed = capsys.readouterr()
    assert closed.out == ""
    assert "closed unrun" in closed.err
    assert not out.exists()


def test_33_the_command_prints_the_masked_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = build_world(tmp_path, rule_kwargs=_masked_columns())
    use_pins(monkeypatch, w.pins)
    assert as1.main(cli_args(w, tmp_path / "declaration.json")) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[2:8] == [
        "first_month avol 2020-09",
        "first_month ats 2021-02",
        "first_month vret 2020-09",
        "masked_months avol 0",
        "masked_months ats 3",
        "masked_months vret 0",
    ]


# 34. The printed hash


def test_34_the_command_prints_the_hash_of_the_text_it_wrote(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_pins(monkeypatch, world.pins)
    # Whatever `declaration_hash` returns, the printed hash is that of the bytes of the written file.
    monkeypatch.setattr(as1, "declaration_hash", lambda declaration: HEX_E)
    out = tmp_path / "declaration.json"
    assert as1.main(cli_args(world, out)) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == f"sha256 {hashlib.sha256(out.read_bytes()).hexdigest()}"
    assert first != f"sha256 {HEX_E}"


# 35. Nothing printed but counts

STDOUT_FORMS = [
    re.compile(r"^sha256 [0-9a-f]{64}$"),
    re.compile(r"^signals avol,ats,vret$"),
    re.compile(r"^first_month (avol|ats|vret) \d{4}-\d{2}$"),
    re.compile(r"^masked_months (avol|ats|vret) \d+$"),
    re.compile(r"^(pairs|cells|trial_lines|controls|charged|planned|unrun) \d+$"),
]


def test_35_only_counts_are_printed(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_pins(monkeypatch, world.pins)
    assert as1.main(cli_args(world, tmp_path / "declaration.json")) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 15
    for line in lines:
        assert any(form.fullmatch(line) for form in STDOUT_FORMS), line


def test_35_a_refusal_does_not_quote_a_value_of_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    classes_path = write_classes(tmp_path / "classes.json")
    classes = load_classes(classes_path)
    sha = classes.file_sha256

    def run(name: str, doc: dict[str, Any]) -> str:
        path = tmp_path / f"{name}.json"
        pins = Stage0Pins(write_doc(path, doc), COVERAGE_HASH, MONTHLY_HASH, sha)
        use_pins(monkeypatch, pins)
        out = tmp_path / f"{name}-out.json"
        args = [
            "--classes",
            str(classes_path),
            "--input-rule",
            str(path),
            "--code-digest",
            HEX_D,
            "--out",
            str(out),
            "--fingerprint",
            f"um-1d={as1.UM_1D_FINGERPRINT}",
            "--fingerprint",
            f"um-funding={HEX_B}",
        ]
        assert as1.main(args) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert not out.exists()
        return captured.err

    above = rule_document(sha)
    above["monthly"][20].update({"symbolsWithBars": 5, "avolInput": 12345})
    err = run("above", above)
    assert "above the symbols with bars" in err
    assert "12345" not in err
    assert "12346" not in err
    big = [0] * 8 + [12345] * 52
    edited = rule_document(sha, bars=big, avol=big, ats=big, vret=big)
    edited["signals"]["ats"] = {"enters": False, "reason": stage0.REASON_NO_MONTH, "firstMonth": None, "masked": []}
    err = run("edited", edited)
    assert "differs from its own monthly table" in err
    assert "12345" not in err
    assert "12346" not in err
    assert stage0.REASON_NO_MONTH not in err


# 36. No data is read


def test_36_the_module_reads_no_data() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden_modules = {"pandas", "numpy", "sandbox.pulls", "sandbox.bars", "pulls", "bars"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module is not None
            assert node.module not in forbidden_modules
            assert not node.module.startswith("sandbox.studies")
            assert all(not alias.name.startswith("_") for alias in node.names)
            if node.module == "sandbox":
                assert {alias.name for alias in node.names} == {"book", "k1_seeds"}
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_modules
                assert "studies" not in alias.name
        if isinstance(node, ast.Call):
            func = node.func
            assert not (isinstance(func, ast.Name) and func.id == "open")
            if isinstance(func, ast.Attribute) and func.attr == "open":
                first = node.args[0] if node.args else None
                assert isinstance(first, ast.Constant) and first.value == "x"
    # The one import of Stage 0 outside a function sits under `if TYPE_CHECKING:`, so it cannot run.
    type_checking = [
        stmt
        for stmt in tree.body
        if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Name) and stmt.test.id == "TYPE_CHECKING"
    ]
    allowed = [stmt for block in type_checking for stmt in block.body]
    checks_imports = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("sandbox.checks")
    ]
    assert checks_imports
    assert all(node in allowed for node in checks_imports)
    assert not re.search(r"\b(book|x1_universe|stage0)\._[a-z]", source)
    for name in ("EXPLORE_END", "explore_end", "exploreEnd"):
        assert name not in source


# 37. The calibrated code


def test_37_calibrated_code_is_unchanged() -> None:
    for name, expected in sorted(CALIBRATED.items()):
        digest = hashlib.sha256((SANDBOX_DIR / name).read_bytes()).hexdigest()
        assert digest == expected, f"{name} differs from the code the calibration certifies"
    assert runner.r4_digest() == R4_DIGEST, "the r4 package differs from the code the calibration certifies"


# 38. No name cell_id but the carrier's


def test_38_no_name_cell_id_but_the_carriers() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert not re.search(r"(?<!book\.)cell_id", source)
    assert source.count("book.cell_id") == 1
    assert "x1-res" not in source
    assert "x1-placebo" not in source
    tree = ast.parse(source)
    inside: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Attribute) and sub.attr == "cell_id":
                    inside.append(node.name)
    assert inside == ["_check_line_ids"]
    assert not hasattr(as1, "cell_id")
    assert "cell_id" not in as1.__all__


# 39. Reading back


def test_39_reading_back(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_pins(monkeypatch, world.pins)
    out = tmp_path / "declaration.json"
    assert as1.main(cli_args(world, out)) == 0
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    mapping = as1.read_declaration(out, digest)
    assert mapping == json.loads(out.read_bytes())
    assert mapping["study"] == "as1-activity-states"
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        as1.read_declaration(out, HEX_E)
    changed = tmp_path / "changed.json"
    changed.write_bytes(out.read_bytes().replace(b"avol", b"avoj", 1))
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        as1.read_declaration(changed, digest)
    extra = copy.deepcopy(mapping)
    extra["extra"] = 1
    path = tmp_path / "extra.json"
    with pytest.raises(DeclarationError, match="exactly the keys"):
        as1.read_declaration(path, write_text(path, json.dumps(extra, sort_keys=True)))
    wrong_study = copy.deepcopy(mapping)
    wrong_study["study"] = "as1-other"
    path = tmp_path / "study.json"
    with pytest.raises(DeclarationError, match="study"):
        as1.read_declaration(path, write_text(path, json.dumps(wrong_study, sort_keys=True)))
    missing = copy.deepcopy(mapping)
    del missing["effective"]
    path = tmp_path / "missing.json"
    with pytest.raises(DeclarationError, match="exactly the keys"):
        as1.read_declaration(path, write_text(path, json.dumps(missing, sort_keys=True)))
    duplicate = tmp_path / "duplicate.json"
    body = out.read_text(encoding="utf-8").replace('"study":"as1-activity-states"', '"study":"a","study":"a"', 1)
    with pytest.raises(DeclarationError, match="duplicate key"):
        as1.read_declaration(duplicate, write_text(duplicate, body))


# 40. The readers of the kept set


def test_40_declared_kept_and_windows(tmp_path: Path) -> None:
    w = build_world(tmp_path, rule_kwargs=_masked_columns())
    mapping = json.loads(declaration_text(w))
    assert as1.declared_kept(mapping) == ("avol", "ats", "vret")
    assert as1.declared_windows(mapping) == {
        "avol": ("2020-09", ()),
        "ats": ("2021-02", ("2020-03", "2020-07", "2021-01")),
        "vret": ("2020-09", ()),
    }
    # A masked month at or after the first month is refused, and so is a list that is not ascending or repeats.
    for bad in (["2021-02"], ["2021-03"], ["2020-07", "2020-03"], ["2020-03", "2020-03"]):
        edited = copy.deepcopy(mapping)
        edited["effective"]["ats"]["masked"] = bad
        with pytest.raises(DeclarationError, match="masked"):
            as1.declared_windows(edited)
    # An effective entry for a signal that is not kept is refused, and so is a kept signal without one.
    one_kept = copy.deepcopy(mapping)
    one_kept["axes"]["keptSignals"] = ["ats"]
    with pytest.raises(DeclarationError, match="exactly the kept signals"):
        as1.declared_windows(one_kept)
    no_entry = copy.deepcopy(mapping)
    del no_entry["effective"]["avol"]
    with pytest.raises(DeclarationError, match="exactly the kept signals"):
        as1.declared_windows(no_entry)
    late = copy.deepcopy(mapping)
    late["effective"]["avol"]["firstMonth"] = "2021-11"
    with pytest.raises(DeclarationError, match="later than"):
        as1.declared_windows(late)
    unknown = copy.deepcopy(mapping)
    unknown["effective"]["avol"]["firstMonth"] = "2019-12"
    with pytest.raises(DeclarationError, match="months of Stage 0"):
        as1.declared_windows(unknown)
    for bad_kept in (["avol", "ats", "ats"], ["ats", "avol"], ["tbi"], [], "avol", None):
        edited = copy.deepcopy(mapping)
        edited["axes"]["keptSignals"] = bad_kept
        with pytest.raises(DeclarationError, match="keptSignals"):
            as1.declared_kept(edited)
    with pytest.raises(DeclarationError, match="keptSignals"):
        as1.declared_kept({})


def test_40_the_latest_allowed_first_month_is_accepted(tmp_path: Path) -> None:
    late = [0] * 21 + [60] * 39
    w = build_world(tmp_path, tag="late", rule_kwargs={"bars": late, "avol": late, "ats": late, "vret": late})
    assert w.rule.signals["avol"].first_month == "2021-10"
    assert as1.declared_windows(json.loads(declaration_text(w)))["avol"] == ("2021-10", ())
