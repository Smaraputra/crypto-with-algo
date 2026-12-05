"""Tests for sandbox.xs2_declaration (build brief 32b, draft 3): the grid, the ids, the stale lags, the verdict files,
the declaration, its command line and the readers of a written declaration.

Every file here is synthetic and lives under `tmp_path`. No real pull, export, verdict file or data folder is read, and
no reserved seed is passed to anything: the seeds are only compared with the constants of the module. Each test name
carries the number of the test table of the brief (`test_NN_...`).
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
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sandbox import book, runner
from sandbox import c1m_declaration as c1m
from sandbox import x1_declaration as x1
from sandbox import xs2_declaration as xs2
from sandbox.checks import xs2_flow_coverage as stage0
from sandbox.x1_universe import REQUIRED_COINS, Classes, load_classes
from sandbox.xs2_declaration import DeclarationError, Stage0Pins, XS2Cell

SANDBOX_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = SANDBOX_DIR / "xs2_declaration.py"

# The sha256 of the code that the registered calibration certifies (the pins of the C1m declaration test, recomputed
# at head bb1b85fd by the brief's author).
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
BARS_FP = HEX_A
FINGERPRINTS = {"um-1d": BARS_FP, "um-funding": HEX_B}
MONTHS = stage0.MONTHS
PRICE_COUNTS = {
    "includedSymbols": 60,
    "symbolsWithAnyBar": 60,
    "barDays": 1000,
    "closeOutsideRange": 0,
    "flatRangeDays": 0,
    "symbolsWithAnyOutside": 0,
}

# 2020-01 to 2020-08 have no symbol with bars, so the first usable month of every signal is 2020-09.
DEFAULT_COLUMN = [0] * 8 + [60] * 52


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


def _verdict_document(rule: stage0.SignalRule) -> dict[str, Any]:
    return {"enters": rule.enters, "reason": rule.reason, "firstMonth": rule.first_month, "masked": list(rule.masked)}


def rule_document(
    classes_sha: str,
    *,
    bars: list[int] | None = None,
    tbi: list[int] | None = None,
    clv: list[int] | None = None,
    not_confirming: int = 0,
    bar_rows: int = 1000,
) -> dict[str, Any]:
    """The document of section 7, built the way the producer builds it, by running the Stage 0 rule on a table."""
    bars_, tbi_, clv_ = _column(bars), _column(tbi), _column(clv)
    counts = [
        stage0.MonthCounts(m, b, {"tbi": t, "clv": c}) for m, b, t, c in zip(MONTHS, bars_, tbi_, clv_, strict=True)
    ]
    verdicts = stage0.apply_input_rule(counts, not_confirming, bar_rows)
    return {
        "marking": stage0.MARKING,
        "schema": stage0.SCHEMA,
        "inputs": {
            "monthlyBySymbolSha256": MONTHLY_HASH,
            "coverageSha256": COVERAGE_HASH,
            "classesSha256": classes_sha,
        },
        "field9": {
            "notConfirming": not_confirming,
            "barRows": bar_rows,
            "confirmed": stage0.field9_confirmed(not_confirming, bar_rows),
        },
        "monthly": [
            {"month": m, "symbolsWithBars": b, "tbiInput": t, "clvInput": c}
            for m, b, t, c in zip(MONTHS, bars_, tbi_, clv_, strict=True)
        ],
        "signals": {signal: _verdict_document(verdicts[signal]) for signal in stage0.SIGNALS},
    }


def price_document(
    classes_sha: str,
    *,
    bars: list[int] | None = None,
    clv: list[int] | None = None,
    fingerprint: str = BARS_FP,
) -> dict[str, Any]:
    bars_, clv_ = _column(bars), _column(clv)
    counts = [stage0.MonthCounts(m, b, {"tbi": c, "clv": c}) for m, b, c in zip(MONTHS, bars_, clv_, strict=True)]
    verdict = stage0.apply_input_rule(counts, 0, 1)["clv"]
    return {
        "marking": stage0.MARKING,
        "schema": xs2.PRICE_TEST_SCHEMA,
        "inputs": {"barsFingerprint": fingerprint, "classesSha256": classes_sha},
        "counts": dict(PRICE_COUNTS),
        "monthly": [
            {"month": m, "symbolsWithBars": b, "clvInput": c} for m, b, c in zip(MONTHS, bars_, clv_, strict=True)
        ],
        "verdict": _verdict_document(verdict),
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
    price_path: Path
    price_hash: str
    pins: Stage0Pins
    rule: xs2.InputRuleVerdict
    price: xs2.PriceTestVerdict


def build_world(
    tmp_path: Path,
    *,
    tag: str = "",
    exchange_info: str = HEX_C,
    rule_kwargs: dict[str, Any] | None = None,
    price_kwargs: dict[str, Any] | None = None,
    price_classes: str | None = None,
) -> World:
    classes_path = write_classes(tmp_path / f"classes{tag}.json", exchange_info=exchange_info)
    classes = load_classes(classes_path)
    rule_path = tmp_path / f"input_rule{tag}.json"
    rule_hash = write_doc(rule_path, rule_document(classes.file_sha256, **(rule_kwargs or {})))
    pins = Stage0Pins(rule_hash, COVERAGE_HASH, MONTHLY_HASH, classes.file_sha256)
    price_path = tmp_path / f"price_test{tag}.json"
    price_hash = write_doc(price_path, price_document(price_classes or classes.file_sha256, **(price_kwargs or {})))
    return World(
        classes,
        classes_path,
        rule_path,
        rule_hash,
        price_path,
        price_hash,
        pins,
        xs2.load_input_rule(rule_path, pins=pins),
        xs2.load_price_test(price_path, price_hash),
    )


@pytest.fixture
def world(tmp_path: Path) -> World:
    return build_world(tmp_path)


def build(w: World, fingerprints: dict[str, str] | None = None, code_digest: str = HEX_D) -> xs2.Declaration:
    return xs2.build_declaration(
        w.classes, w.rule, w.price, FINGERPRINTS if fingerprints is None else fingerprints, code_digest, pins=w.pins
    )


def make(w: World, **overrides: object) -> xs2.Declaration:
    kept = xs2.derive_kept(w.rule, w.price)
    values: dict[str, object] = {
        "module_seed": xs2.MODULE_SEED,
        "sign_seed": xs2.SIGN_SEED,
        "calibration_seed": xs2.CALIBRATION_SEED,
        "kept": kept,
        "counts": dict(xs2.COUNTS_BY_KEPT[kept]),
        "input_rule": w.rule,
        "price_test": w.price,
        "classes_sha256": w.classes.file_sha256,
        "exchange_info_sha256": w.classes.exchange_info_sha256,
        "constants_source": w.classes.constants_source,
        "constants_source_sha256": w.classes.constants_source_sha256,
        "fingerprints": dict(FINGERPRINTS),
        "code_digest": HEX_D,
    }
    values.update(overrides)
    return xs2.Declaration(**values)  # type: ignore[arg-type]


def use_pins(monkeypatch: pytest.MonkeyPatch, pins: Stage0Pins) -> None:
    """`main` uses the default pins and has no option for others, so a test swaps the defaults of the two functions."""
    for function in (xs2.load_input_rule, xs2.build_declaration):
        monkeypatch.setattr(function, "__kwdefaults__", {"pins": pins})


def cli_args(
    w: World, out: Path, *, price_sha: str | None = None, fingerprints: dict[str, str] | None = None
) -> list[str]:
    args = [
        "--classes",
        str(w.classes_path),
        "--input-rule",
        str(w.rule_path),
        "--price-test",
        str(w.price_path),
        "--price-test-sha256",
        w.price_hash if price_sha is None else price_sha,
        "--code-digest",
        HEX_D,
        "--out",
        str(out),
    ]
    for name, value in (FINGERPRINTS if fingerprints is None else fingerprints).items():
        args += ["--fingerprint", f"{name}={value}"]
    return args


def declaration_text(w: World) -> str:
    return xs2.declaration_json(build(w))


# 1. The grid


def test_01_the_grid_counts() -> None:
    combos = list(
        itertools.product(("tbi", "clv"), (1, 3, 7, 14, 30), ("mom", "rev"), (1, 7, 28), (30, 50, 100), ("q5",))
    )
    kept = [c for c in combos if not (c[4] == 100 and c[3] == 1)]
    assert len(combos) == 180
    assert len(combos) - len(kept) == 20
    assert len(kept) == 160
    cells = xs2.expand_cells()
    assert len(cells) == 160
    assert [(c.signal, c.L, c.direction, c.H, c.U, c.weights) for c in cells] == kept
    assert all(c.delay == 0 for c in cells)
    lines = xs2.trial_lines()
    assert len(lines) == 320
    assert len(xs2.control_ids()) == 9
    assert len(lines) + len(xs2.control_ids()) == 329 == xs2.PLANNED_CHARGED
    row = xs2.COUNTS_BY_KEPT[("tbi", "clv")]
    assert dict(row) == {
        "pairs": 10,
        "combinations": 180,
        "excluded": 20,
        "cells": 160,
        "trialLines": 320,
        "controls": 9,
        "charged": 329,
        "planned": 329,
        "unrun": 0,
    }


# 2. The counts of the one-signal cases


@pytest.mark.parametrize("signal", ["clv", "tbi"])
def test_02_one_signal_counts(signal: str) -> None:
    assert len(xs2.expand_cells((signal,))) == 80
    assert len(xs2.trial_lines((signal,))) == 160
    assert {c.signal for c in xs2.trial_lines((signal,))} == {signal}
    row = xs2.COUNTS_BY_KEPT[(signal,)]
    assert (row["pairs"], row["cells"], row["trialLines"], row["controls"]) == (5, 80, 160, 9)
    assert (row["charged"], row["planned"], row["unrun"]) == (169, 329, 160)
    assert len(xs2.registry_ids((signal,))) == 169


def test_02_signal_arguments_are_refused_when_unknown_or_empty() -> None:
    with pytest.raises(ValueError, match="signal"):
        xs2.expand_cells(("tbi", "avol"))
    with pytest.raises(ValueError, match="at least one"):
        xs2.expand_cells(())
    with pytest.raises(ValueError, match="sequence"):
        xs2.expand_cells("tbi")
    # The order is the order of SIGNALS, whatever the order given.
    assert xs2.expand_cells(("clv", "tbi")) == xs2.expand_cells(("tbi", "clv"))


# 3. The excluded combination


def test_03_the_excluded_combination() -> None:
    with pytest.raises(ValueError, match="excluded"):
        XS2Cell("tbi", 7, "mom", 1, 100, "q5", 0)
    XS2Cell("tbi", 7, "mom", 7, 100, "q5", 0)
    XS2Cell("tbi", 7, "mom", 1, 50, "q5", 0)
    assert not any(c.U == 100 and c.H == 1 for c in xs2.trial_lines())
    absent = list(itertools.product(("tbi", "clv"), (1, 3, 7, 14, 30), ("mom", "rev")))
    assert len(absent) == 20
    present = {(c.signal, c.L, c.direction, c.H, c.U) for c in xs2.expand_cells()}
    assert all((s, L, d, 1, 100) not in present for s, L, d in absent)


# 4. Axis refusals

GOOD_CELL = {"signal": "tbi", "L": 7, "direction": "mom", "H": 7, "U": 50, "weights": "q5", "delay": 0}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("signal", "avol"),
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
    XS2Cell(**GOOD_CELL)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=name):
        XS2Cell(**{**GOOD_CELL, name: value})  # type: ignore[arg-type]


# 5. Ids


def test_05_ids() -> None:
    assert xs2.line_id(XS2Cell("tbi", 7, "mom", 7, 50, "q5", 0)) == "xs2-tbi-L7-mom-H7-U50-q5-d0"
    lines = xs2.trial_lines()
    ids = [xs2.line_id(c) for c in lines]
    assert len(ids) == len(set(ids)) == 320
    assert not set(ids) & set(xs2.control_ids())
    pattern = re.compile(r"^xs2-(tbi|clv)-L(1|3|7|14|30)-(mom|rev)-H(1|7|28)-U(30|50|100)-q5-d[01]$")
    assert all(pattern.fullmatch(i) for i in ids)
    for early, late in zip(lines[:160], lines[160:], strict=True):
        assert late.delay == 1
        assert xs2.line_id(late) == xs2.line_id(early).removesuffix("-d0") + "-d1"
    assert ids[0] == "xs2-tbi-L1-mom-H1-U30-q5-d0"


# 6. Controls


def test_06_the_controls() -> None:
    assert xs2.control_ids() == (
        "xs2-eqw-H1-U30",
        "xs2-eqw-H7-U30",
        "xs2-eqw-H28-U30",
        "xs2-eqw-H1-U50",
        "xs2-eqw-H7-U50",
        "xs2-eqw-H28-U50",
        "xs2-eqw-H7-U100",
        "xs2-eqw-H28-U100",
        "xs2-baseline-flat",
    )
    assert "xs2-eqw-H1-U100" not in xs2.control_ids()
    assert xs2.BASELINE_FLAT_ID == "xs2-baseline-flat"


# 7. Registry ids


def test_07_the_registry_ids() -> None:
    ids = xs2.registry_ids()
    assert len(ids) == len(set(ids)) == 329 == 160 + 160 + 1 + 8
    assert set(ids) == {xs2.line_id(c) for c in xs2.trial_lines()} | set(xs2.control_ids())
    assert ids.count(xs2.BASELINE_FLAT_ID) == 1
    assert sum(i.startswith("xs2-eqw-") for i in ids) == 8
    assert len(xs2.registry_ids(("clv",))) == 169 == 80 + 80 + 1 + 8


# 8. The stale lags, by hand


def test_08_the_stale_lags_by_hand() -> None:
    assert xs2.stale_lags(XS2Cell("tbi", 7, "mom", 1, 50, "q5", 1)) == (10, 17, 24)
    assert xs2.stale_lags(XS2Cell("tbi", 1, "mom", 1, 30, "q5", 0)) == (3, 4, 5)
    assert xs2.stale_lags(XS2Cell("clv", 30, "rev", 28, 30, "q5", 0)) == (59, 89, 119)
    assert xs2.stale_lags(XS2Cell("clv", 30, "rev", 28, 30, "q5", 1)) == (60, 90, 120)
    assert xs2.stale_lag_values(XS2Cell("tbi", 7, "mom", 1, 50, "q5", 1)) == (10, 17, 24)


# 9. The stale lags, tied


def test_09_the_two_formulas_agree_on_every_line(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    real = book.stale_lags

    def spy(cell: book.Cell) -> tuple[int, ...]:
        called.append(cell.signal)
        return real(cell)

    monkeypatch.setattr(book, "stale_lags", spy)
    lines = xs2.trial_lines()
    assert len(lines) == 320
    for cell in lines:
        lags = xs2.stale_lags(cell)
        assert lags == xs2.stale_lag_values(cell)
        assert len(lags) == 3
    assert called == ["placebo"] * 320


# 10. The warm-up


def test_10_the_warmup_days() -> None:
    lines = xs2.trial_lines()
    assert max(xs2.warmup_days(c) for c in lines if c.delay == 0) == 148
    assert max(xs2.warmup_days(c) for c in lines if c.delay == 1) == 149
    assert xs2.parameters()["maxWarmupDays"] == {"delay0": 148, "delay1": 149}
    assert xs2.warmup_days(XS2Cell("clv", 30, "rev", 28, 30, "q5", 0)) == 148


# 11. The carrier is shared


def test_11_the_carrier_is_shared_and_never_a_key(world: World) -> None:
    a = XS2Cell("tbi", 7, "mom", 7, 50, "q5", 0)
    b = XS2Cell("clv", 7, "mom", 7, 50, "q5", 0)
    assert xs2.carrier(a) == xs2.carrier(b)
    assert xs2.carrier(a).signal == "placebo"
    assert xs2.carrier(a).S == 0
    carrier_id = book.cell_id(xs2.carrier(a))
    body = json.loads(declaration_text(world))
    assert carrier_id not in body["staleLags"]
    assert carrier_id not in body["axes"]["controls"]
    assert all(key.startswith("xs2-") for key in body["staleLags"])


# 12. The line id is the key


def test_12_the_line_id_is_the_key(world: World) -> None:
    text = declaration_text(world)
    body = json.loads(text)
    kept = body["axes"]["keptSignals"]
    assert set(body["staleLags"]) == {xs2.line_id(c) for c in xs2.trial_lines(kept)}
    assert len(body["staleLags"]) == 320
    assert not any(key.startswith("x1-") for key in body["staleLags"])
    assert "cell_id" not in text
    assert body["staleLags"]["xs2-tbi-L1-mom-H1-U30-q5-d0"] == [3, 4, 5]
    assert body["staleLags"]["xs2-tbi-L7-mom-H1-U50-q5-d1"] == [10, 17, 24]


# 13. The input rule loader accepts a good file


def test_13_the_input_rule_loader_accepts_the_good_file(world: World) -> None:
    rule = world.rule
    assert rule.file_sha256 == world.rule_hash
    assert rule.coverage_sha256 == COVERAGE_HASH
    assert rule.monthly_by_symbol_sha256 == MONTHLY_HASH
    assert rule.classes_sha256 == world.classes.file_sha256
    assert rule.confirmed is True
    assert (rule.not_confirming, rule.bar_rows) == (0, 1000)
    assert set(rule.signals) == {"tbi", "clv"}
    assert rule.signals["tbi"] == xs2.SignalVerdict(True, None, "2020-09", ())
    assert rule.signals["clv"].first_month == "2020-09"
    with pytest.raises(TypeError):
        rule.signals["tbi"] = rule.signals["clv"]  # type: ignore[index]


# 14. Input rule hash refusals


def test_14_a_changed_byte_is_refused_before_parsing(world: World, tmp_path: Path) -> None:
    raw = world.rule_path.read_bytes()
    changed = tmp_path / "changed.json"
    changed.write_bytes(b"[" + raw[1:])
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        xs2.load_input_rule(changed, pins=world.pins)
    other = Stage0Pins(HEX_E, COVERAGE_HASH, MONTHLY_HASH, world.classes.file_sha256)
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        xs2.load_input_rule(world.rule_path, pins=other)
    with pytest.raises(DeclarationError, match="64 lowercase hex"):
        xs2.load_price_test(world.price_path, "nothex")


# 15. Input rule structure refusals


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
    ("missing top-level key", _delete(("field9",)), "exactly the keys"),
    ("wrong marking", _set(("marking",), "other"), "marking"),
    ("wrong schema", _set(("schema",), "xs2-input-rule-2"), "schema"),
    ("inputs extra key", _set(("inputs", "extra"), HEX_A), "exactly the keys"),
    ("inputs bad hex", _set(("inputs", "coverageSha256"), "XYZ"), "64 lowercase hex"),
    ("coverage differs from its pin", _set(("inputs", "coverageSha256"), HEX_E), "differs from its pin"),
    ("monthly differs from its pin", _set(("inputs", "monthlyBySymbolSha256"), HEX_E), "differs from its pin"),
    ("classes differs from its pin", _set(("inputs", "classesSha256"), HEX_E), "differs from its pin"),
    ("field9 extra key", _set(("field9", "extra"), 1), "exactly the keys"),
    ("field9 string count", _set(("field9", "barRows"), "1000"), "non-negative integer"),
    ("field9 negative count", _set(("field9", "notConfirming"), -1), "non-negative integer"),
    ("field9 bool count", _set(("field9", "notConfirming"), True), "non-negative integer"),
    ("field9 confirmed not a bool", _set(("field9", "confirmed"), 1), "bool"),
    ("59 months", _drop_last_month, "list of 60 rows"),
    ("month out of order", _swap_months, "in order"),
    ("month row extra key", _set(("monthly", 5, "extra"), 1), "exactly the keys"),
    ("a string where an int is", _set(("monthly", 20, "symbolsWithBars"), "60"), "non-negative integer"),
    ("a float count", _set(("monthly", 20, "clvInput"), 60.0), "non-negative integer"),
    ("a negative count", _set(("monthly", 20, "tbiInput"), -1), "non-negative integer"),
    ("tbiInput above the symbols with bars", _set(("monthly", 20, "tbiInput"), 61), "above the symbols with bars"),
    ("clvInput above the symbols with bars", _set(("monthly", 20, "clvInput"), 61), "above the symbols with bars"),
    ("signals extra key", _set(("signals", "avol"), {}), "exactly the keys"),
    ("signals missing clv", _delete(("signals", "clv")), "exactly the keys"),
    ("signal missing a key", _delete(("signals", "tbi", "masked")), "exactly the keys"),
    ("enters not a bool", _set(("signals", "tbi", "enters"), 1), "bool"),
    ("reason not a string", _set(("signals", "tbi", "reason"), 5), "string or null"),
    ("first month not a month", _set(("signals", "tbi", "firstMonth"), "2019-12"), "months of Stage 0"),
    ("masked not a list", _set(("signals", "tbi", "masked"), "2020-01"), "masked must be a list"),
    ("masked not months", _set(("signals", "tbi", "masked"), ["nope"]), "months of Stage 0"),
    ("masked not ascending", _set(("signals", "tbi", "masked"), ["2020-04", "2020-03"]), "ascending"),
    ("entering with a reason", _set(("signals", "tbi", "reason"), "field 9 not confirmed"), "has a reason"),
    ("entering without a first month", _set(("signals", "tbi", "firstMonth"), None), "first month"),
    ("entering with a late first month", _set(("signals", "tbi", "firstMonth"), "2021-11"), "first month"),
    (
        "leaving without a reason",
        lambda doc: doc["signals"]["clv"].update({"enters": False, "firstMonth": None}),
        "needs a reason",
    ),
]


@pytest.mark.parametrize(("label", "edit", "match"), RULE_REFUSALS, ids=[r[0] for r in RULE_REFUSALS])
def test_15_input_rule_structure_refusals(
    tmp_path: Path, label: str, edit: Callable[[dict[str, Any]], None], match: str
) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    doc = rule_document(classes.file_sha256)
    edit(doc)
    path = tmp_path / "input_rule.json"
    pins = Stage0Pins(write_doc(path, doc), COVERAGE_HASH, MONTHLY_HASH, classes.file_sha256)
    with pytest.raises(DeclarationError, match=match):
        xs2.load_input_rule(path, pins=pins)


def test_15_a_duplicate_key_and_a_nan_token_are_refused(tmp_path: Path) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    text = dump(rule_document(classes.file_sha256))
    duplicate = text.replace(
        '"schema": "xs2-input-rule-1",', '"schema": "xs2-input-rule-1",\n "schema": "xs2-input-rule-1",'
    )
    assert duplicate != text
    nan = text.replace('"barRows": 1000', '"barRows": NaN')
    assert nan != text
    infinity = text.replace('"barRows": 1000', '"barRows": -Infinity')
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
            xs2.load_input_rule(path, pins=pins)


# 16. Input rule re-derivation


def test_16_a_hand_edited_verdict_is_refused(tmp_path: Path) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    sha = classes.file_sha256

    def refused(doc: dict[str, Any], name: str) -> None:
        path = tmp_path / f"{name}.json"
        pins = Stage0Pins(write_doc(path, doc), COVERAGE_HASH, MONTHLY_HASH, sha)
        with pytest.raises(DeclarationError, match="differs from its own"):
            xs2.load_input_rule(path, pins=pins)

    # The monthly table says clv enters. The edit says it leaves, with a reason, which is well formed.
    doc = rule_document(sha)
    doc["signals"]["clv"] = {"enters": False, "reason": stage0.REASON_NO_MONTH, "firstMonth": None, "masked": []}
    refused(doc, "enters")
    # The share part fails in 2021-01: the re-derived first month is 2021-02 and the file still says 2020-09.
    doc = rule_document(sha)
    doc["monthly"][12]["clvInput"] = 50
    refused(doc, "share")
    # A masked month the table does not support.
    doc = rule_document(sha)
    doc["signals"]["tbi"]["masked"] = ["2020-03"]
    refused(doc, "masked")
    # field9.confirmed against its own counts.
    doc = rule_document(sha)
    doc["field9"]["confirmed"] = False
    refused(doc, "field9")
    # The unedited document is accepted by the same code path.
    path = tmp_path / "good.json"
    pins = Stage0Pins(write_doc(path, rule_document(sha)), COVERAGE_HASH, MONTHLY_HASH, sha)
    assert xs2.load_input_rule(path, pins=pins).signals["clv"].enters is True


# 17. Rule parameters are hashed


def test_17_a_rule_constant_moves_the_hash(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    base = xs2.declaration_hash(build(world))
    # 51 is at most the 60 symbols with input of every month with bars, so the re-derived verdict does not change and
    # only the hash moves. A value above 60 would make the loader refuse before any hash is compared.
    monkeypatch.setattr(stage0, "MIN_SYMBOLS", 51)
    assert xs2.parameters()["inputRule"]["minSymbols"] == 51
    assert xs2.declaration_hash(build(world)) != base
    assert xs2.load_input_rule(world.rule_path, pins=world.pins).signals["tbi"].first_month == "2020-09"


# 18. The price test loader


def test_18_the_price_test_loader_accepts_the_good_file(world: World) -> None:
    price = world.price
    assert price.file_sha256 == world.price_hash
    assert price.bars_fingerprint == BARS_FP
    assert price.classes_sha256 == world.classes.file_sha256
    assert dict(price.counts) == PRICE_COUNTS
    assert len(price.monthly) == 60
    assert price.monthly[0] == ("2020-01", 0, 0)
    assert price.monthly[-1] == ("2024-12", 60, 60)
    assert price.verdict == xs2.SignalVerdict(True, None, "2020-09", ())
    with pytest.raises(TypeError):
        price.counts["barDays"] = 0  # type: ignore[index]


PRICE_REFUSALS: list[tuple[str, Callable[[dict[str, Any]], None], str]] = [
    ("wrong marking", _set(("marking",), "other"), "marking"),
    ("wrong schema", _set(("schema",), "xs2-clv-price-test-2"), "schema"),
    ("extra top-level key", _set(("extra",), 1), "exactly the keys"),
    ("missing top-level key", _delete(("counts",)), "exactly the keys"),
    ("inputs extra key", _set(("inputs", "extra"), HEX_A), "exactly the keys"),
    ("bars fingerprint bad hex", _set(("inputs", "barsFingerprint"), "XYZ"), "64 lowercase hex"),
    ("classes bad hex", _set(("inputs", "classesSha256"), HEX_A.upper()), "64 lowercase hex"),
    ("counts missing key", _delete(("counts", "barDays")), "exactly the keys"),
    ("counts negative", _set(("counts", "barDays"), -1), "non-negative integer"),
    ("counts string", _set(("counts", "barDays"), "1000"), "non-negative integer"),
    ("59 months", _drop_last_month, "list of 60 rows"),
    ("month out of order", _swap_months, "in order"),
    ("monthly extra key", _set(("monthly", 5, "tbiInput"), 1), "exactly the keys"),
    ("clvInput above the symbols with bars", _set(("monthly", 20, "clvInput"), 61), "above the symbols with bars"),
    ("verdict extra key", _set(("verdict", "extra"), 1), "exactly the keys"),
    ("verdict enters not a bool", _set(("verdict", "enters"), "yes"), "bool"),
]


@pytest.mark.parametrize(("label", "edit", "match"), PRICE_REFUSALS, ids=[r[0] for r in PRICE_REFUSALS])
def test_18_price_test_structure_refusals(
    tmp_path: Path, label: str, edit: Callable[[dict[str, Any]], None], match: str
) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    doc = price_document(classes.file_sha256)
    edit(doc)
    path = tmp_path / "price_test.json"
    with pytest.raises(DeclarationError, match=match):
        xs2.load_price_test(path, write_doc(path, doc))


def test_18_price_test_rederivation_and_hash_refusals(tmp_path: Path) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    sha = classes.file_sha256
    path = tmp_path / "price_test.json"
    doc = price_document(sha)
    doc["verdict"] = {"enters": False, "reason": stage0.REASON_NO_MONTH, "firstMonth": None, "masked": []}
    with pytest.raises(DeclarationError, match="differs from its own monthly table"):
        xs2.load_price_test(path, write_doc(path, doc))
    doc = price_document(sha)
    doc["verdict"]["firstMonth"] = "2020-10"
    with pytest.raises(DeclarationError, match="differs from its own monthly table"):
        xs2.load_price_test(path, write_doc(path, doc))
    good = write_doc(path, price_document(sha))
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        xs2.load_price_test(path, HEX_E)
    assert xs2.load_price_test(path, good).file_sha256 == good
    text = dump(price_document(sha))
    for label, body, match in (
        ("dup", text.replace('"schema":', '"schema": "x",\n "schema":', 1), "duplicate key"),
        ("nan", text.replace('"barDays": 1000', '"barDays": NaN'), "not valid JSON"),
    ):
        broken = tmp_path / f"{label}.json"
        with pytest.raises(DeclarationError, match=match):
            xs2.load_price_test(broken, write_text(broken, body))


def _set_all(*edits: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    def edit(doc: dict[str, Any]) -> None:
        for one in edits:
            one(doc)

    return edit


# Each case breaks one relation of the counts block (ruling A72) and keeps the other four, and no value is quoted.
PRICE_RELATION_REFUSALS: list[tuple[str, Callable[[dict[str, Any]], None], str]] = [
    (
        "outside above any bar",
        _set_all(_set(("counts", "symbolsWithAnyOutside"), 61), _set(("counts", "closeOutsideRange"), 1)),
        "symbolsWithAnyOutside must not be above",
    ),
    ("any bar above included", _set(("counts", "symbolsWithAnyBar"), 61), "symbolsWithAnyBar must not be above"),
    ("outside plus flat above bar days", _set(("counts", "flatRangeDays"), 1001), "plus"),
    ("outside days without outside symbols", _set(("counts", "closeOutsideRange"), 3), "zero together"),
    ("outside symbols without outside days", _set(("counts", "symbolsWithAnyOutside"), 2), "zero together"),
    ("a month above any bar", _set(("counts", "symbolsWithAnyBar"), 59), "monthly symbolsWithBars must not be above"),
]


@pytest.mark.parametrize(
    ("label", "edit", "match"), PRICE_RELATION_REFUSALS, ids=[r[0] for r in PRICE_RELATION_REFUSALS]
)
def test_18_price_test_count_relations_are_refused(
    tmp_path: Path, label: str, edit: Callable[[dict[str, Any]], None], match: str
) -> None:
    classes = load_classes(write_classes(tmp_path / "classes.json"))
    path = tmp_path / "price_test.json"
    good = price_document(classes.file_sha256)
    assert xs2.load_price_test(path, write_doc(path, good)).counts["symbolsWithAnyBar"] == 60
    doc = price_document(classes.file_sha256)
    edit(doc)
    with pytest.raises(DeclarationError, match=match) as caught:
        xs2.load_price_test(path, write_doc(path, doc))
    message = str(caught.value)
    assert not re.search(r"\d{3,}", message)


# 19. The filler arguments


def test_19_the_filler_arguments_do_not_touch_clv() -> None:
    bars = list(DEFAULT_COLUMN)
    clv = [0] * 8 + [60] * 2 + [50] * 3 + [60] * 47
    counts = [stage0.MonthCounts(m, b, {"tbi": c, "clv": c}) for m, b, c in zip(MONTHS, bars, clv, strict=True)]
    a = stage0.apply_input_rule(counts, 0, 1)
    b = stage0.apply_input_rule(counts, 50, 1000)
    assert a["clv"] == b["clv"]
    assert a["clv"].enters is True
    # Field 9 does decide tbi (50 of 1000 is not 0.1 percent), which is why the fillers are fixed at (0, 1).
    assert a["tbi"].enters is True
    assert b["tbi"].enters is False


# 20. derive_kept


def test_20_derive_kept(tmp_path: Path) -> None:
    both = build_world(tmp_path, tag="a")
    assert xs2.derive_kept(both.rule, both.price) == ("tbi", "clv")
    stage0_drops_clv = build_world(tmp_path, tag="b", rule_kwargs={"clv": [0] * 60})
    assert stage0_drops_clv.rule.signals["clv"].enters is False
    assert xs2.derive_kept(stage0_drops_clv.rule, stage0_drops_clv.price) == ("tbi",)
    price_drops_clv = build_world(tmp_path, tag="c", price_kwargs={"clv": [0] * 60})
    assert price_drops_clv.rule.signals["clv"].enters is True
    assert price_drops_clv.price.verdict.enters is False
    assert xs2.derive_kept(price_drops_clv.rule, price_drops_clv.price) == ("tbi",)
    both_drop = build_world(tmp_path, tag="d", rule_kwargs={"clv": [0] * 60, "not_confirming": 5})
    assert both_drop.rule.signals["tbi"].reason == stage0.REASON_FIELD9
    with pytest.raises(DeclarationError, match="closed unrun"):
        xs2.derive_kept(both_drop.rule, both_drop.price)
    with pytest.raises(DeclarationError, match="closed unrun"):
        build(both_drop)
    # A drop of tbi alone leaves clv.
    tbi_drop = build_world(tmp_path, tag="e", rule_kwargs={"not_confirming": 5})
    assert xs2.derive_kept(tbi_drop.rule, tbi_drop.price) == ("clv",)
    assert dict(build(tbi_drop).counts) == dict(xs2.COUNTS_BY_KEPT[("clv",)])


# 21. Effective windows


def _masked_price_columns() -> dict[str, list[int]]:
    bars = list(DEFAULT_COLUMN)
    clv = list(DEFAULT_COLUMN)
    # 2020-03 and 2020-07: 60 symbols with bars and only 50 with the input, so the share part fails.
    for i in (2, 6):
        bars[i], clv[i] = 60, 50
    # 2021-01: under the floor of 50 symbols but a full share, so it blocks an earlier first month and is not masked.
    bars[12], clv[12] = 45, 45
    return {"bars": bars, "clv": clv}


def test_21_the_effective_clv_window_is_the_price_tests(tmp_path: Path) -> None:
    w = build_world(tmp_path, price_kwargs=_masked_price_columns())
    assert w.rule.signals["clv"].first_month == "2020-09"
    assert w.price.verdict.first_month == "2021-02"
    assert w.price.verdict.masked == ("2020-03", "2020-07")
    windows = xs2.effective_windows(w.rule, w.price)
    assert windows == {"tbi": ("2020-09", ()), "clv": ("2021-02", ("2020-03", "2020-07"))}
    body = json.loads(declaration_text(w))
    assert body["effective"] == {
        "tbi": {"firstMonth": "2020-09", "masked": []},
        "clv": {"firstMonth": "2021-02", "masked": ["2020-03", "2020-07"]},
    }
    assert body["inputRule"]["signals"]["clv"]["firstMonth"] == "2020-09"
    assert body["priceTest"]["verdict"]["firstMonth"] == "2021-02"


# 22. Declaration refusals


def test_22_stage0_pins_refuse_a_bad_hash() -> None:
    Stage0Pins(HEX_A, HEX_B, HEX_C, HEX_D)
    for field in ("input_rule_file", "coverage", "monthly_by_symbol", "classes"):
        for bad in ("nothex", HEX_A.upper(), HEX_A[:-1]):
            values = {"input_rule_file": HEX_A, "coverage": HEX_B, "monthly_by_symbol": HEX_C, "classes": HEX_D}
            values[field] = bad
            with pytest.raises(DeclarationError, match=field):
                Stage0Pins(**values)
    pins = xs2.STAGE0_PINS
    assert pins.input_rule_file == "edb015c9bda3c559022f86990fad9806331979bd2ec140b13a94d66eaa673dc4"
    assert pins.coverage == "3fcf31d2540230890500d8317bccc2edbb58a92a3666819449bc477f400cd883"
    assert pins.monthly_by_symbol == "f9631ad302e2674af54a8034d1b766d1da69e4c92d98ed5a09caecd032552ec9"
    assert pins.classes == "99bc64f1ec0148080ab1e91a7045d0c1b1340ff4bb4b6f43d6c8b0c7cbf993f8"


def test_22_the_declaration_refuses(world: World, tmp_path: Path) -> None:
    make(world)
    for name, bad in (
        ("module_seed", xs2.MODULE_SEED + 1),
        ("sign_seed", xs2.SIGN_SEED + 1),
        ("calibration_seed", xs2.CALIBRATION_SEED + 1),
        ("module_seed", True),
    ):
        with pytest.raises(DeclarationError, match=name):
            make(world, **{name: bad})
    with pytest.raises(DeclarationError, match="module_seed"):
        make(world, module_seed=float(xs2.MODULE_SEED))
    with pytest.raises(DeclarationError, match="counts must be integers"):
        make(world, counts={k: float(v) for k, v in xs2.COUNTS_BY_KEPT[("tbi", "clv")].items()})
    with pytest.raises(DeclarationError, match="kept differs"):
        make(world, kept=("tbi",))
    with pytest.raises(DeclarationError, match="kept differs"):
        make(world, kept=("clv", "tbi"))
    with pytest.raises(DeclarationError, match="counts differ"):
        make(world, counts={"pairs": 10})
    with pytest.raises(DeclarationError, match="counts differ"):
        make(world, counts={**xs2.COUNTS_BY_KEPT[("tbi", "clv")], "charged": 330})
    with pytest.raises(DeclarationError, match="counts differ"):
        make(world, counts=dict(xs2.COUNTS_BY_KEPT[("clv",)]))
    with pytest.raises(DeclarationError, match="classes_sha256 differs"):
        make(world, classes_sha256=HEX_E)
    other = build_world(tmp_path, tag="x", price_classes=HEX_E)
    assert other.price.classes_sha256 == HEX_E
    with pytest.raises(DeclarationError, match="classes_sha256 differs"):
        make(other)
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
    with pytest.raises(DeclarationError, match="fingerprint um-1d differs"):
        make(world, fingerprints={**FINGERPRINTS, "um-1d": HEX_E})
    with pytest.raises(DeclarationError, match="loaded verdict files"):
        make(world, input_rule="rule")


def test_22_seeds_in_use_and_repeated_seeds_are_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (
        ("SIGN_SEED", 20261208),
        ("MODULE_SEED", 20270125),
        ("CALIBRATION_SEED", 60351),
        ("TIMING_SEED", 777),
        ("TRIAL_SEED", 515154),
        ("SIGN_SEED", xs2.MODULE_SEED),
        ("TIMING_SEED", xs2.TRIAL_SEED),
        ("TRIAL_SEED", xs2.CALIBRATION_SEED),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(xs2, name, value)
            with pytest.raises(DeclarationError, match="seed in use or repeats"):
                make(world)


def test_22_the_generator_must_agree_with_the_table(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (
        ("LOOKBACKS", (1, 3, 7, 14)),
        ("HOLDS", (7, 28)),
        ("UNIVERSES", (30, 50)),
        ("DIRECTIONS", ("mom",)),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(xs2, name, value)
            with pytest.raises(DeclarationError, match="generator disagrees"):
                make(world)


def test_22_duplicate_ids_and_carrier_ids_are_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(xs2, "BASELINE_FLAT_ID", "xs2-eqw-H1-U30")
        with pytest.raises(DeclarationError, match="not distinct"):
            make(world)
    with monkeypatch.context() as patch:
        carrier_id = book.cell_id(xs2.carrier(XS2Cell("tbi", 1, "mom", 1, 30, "q5", 0)))
        patch.setattr(xs2, "BASELINE_FLAT_ID", carrier_id)
        with pytest.raises(DeclarationError, match="id of a carrier"):
            make(world)


def test_22_build_declaration_refuses_another_classes_file(world: World, tmp_path: Path) -> None:
    other_classes = load_classes(write_classes(tmp_path / "other.json", exchange_info=HEX_E))
    with pytest.raises(DeclarationError, match="pinned classes file"):
        xs2.build_declaration(other_classes, world.rule, world.price, FINGERPRINTS, HEX_D, pins=world.pins)
    assert build(world).kept == ("tbi", "clv")


INPUT_RULE_HASH_FIELDS = ("file_sha256", "coverage_sha256", "monthly_by_symbol_sha256", "classes_sha256")
PRICE_TEST_HASH_FIELDS = ("file_sha256", "bars_fingerprint", "classes_sha256")


@pytest.mark.parametrize(
    ("verdict", "field"),
    [("input_rule", f) for f in INPUT_RULE_HASH_FIELDS] + [("price_test", f) for f in PRICE_TEST_HASH_FIELDS],
)
def test_22_a_verdict_built_by_hand_with_a_bad_hash_is_refused(world: World, verdict: str, field: str) -> None:
    make(world)
    bad = dataclasses.replace(getattr(world, "rule" if verdict == "input_rule" else "price"), **{field: "not-a-hash"})
    with pytest.raises(DeclarationError, match=f"{verdict}.{field}"):
        make(world, **{verdict: bad})


def _earlier_price_world(tmp_path: Path, tag: str = "") -> World:
    """The world of review note 3: Stage 0's `clv` first month is 2021-04 and the price test's is 2020-09."""
    clv = [0] * 8 + [30] * 7 + [60] * 45
    w = build_world(tmp_path, tag=tag, rule_kwargs={"clv": clv})
    assert w.rule.signals["clv"].first_month == "2021-04"
    assert w.rule.signals["clv"].masked[0] == "2020-09"
    assert w.price.verdict.first_month == "2020-09"
    return w


def test_22_a_price_test_first_month_earlier_than_stage_0s_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = _earlier_price_world(tmp_path)
    with pytest.raises(DeclarationError, match="earlier than") as caught:
        xs2.effective_windows(w.rule, w.price)
    assert "2020-09" in str(caught.value)
    assert "2021-04" in str(caught.value)
    with pytest.raises(DeclarationError, match="earlier than"):
        build(w)
    use_pins(monkeypatch, w.pins)
    out = tmp_path / "declaration.json"
    assert xs2.main(cli_args(w, out)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "earlier than" in captured.err
    assert not out.exists()
    # The same first month is accepted, and so is a later one (test 21).
    same = build_world(tmp_path, tag="same")
    assert xs2.effective_windows(same.rule, same.price)["clv"][0] == "2020-09"


def test_22_a_signal_named_twice_is_refused() -> None:
    with pytest.raises(ValueError, match="twice"):
        xs2.expand_cells(("tbi", "tbi"))
    with pytest.raises(ValueError, match="twice"):
        xs2.trial_lines(("clv", "clv"))
    with pytest.raises(ValueError, match="twice"):
        xs2.registry_ids(("tbi", "clv", "tbi"))


# 23. Seeds


def test_23_the_seeds() -> None:
    own = (xs2.CALIBRATION_SEED, xs2.MODULE_SEED, xs2.SIGN_SEED, xs2.TIMING_SEED, xs2.TRIAL_SEED)
    assert own == (20270111, 20270112, 20270113, 20270114, 60341)
    assert len(set(own)) == 5
    assert not set(own) & set(xs2.SEEDS_IN_USE)
    expected = {
        *range(20261201, 20261214),
        *range(20261220, 20261223),
        20261230,
        *range(20270125, 20270130),
        515151,
        515152,
        515153,
        515154,
        515160,
        515161,
        5150707,
        424242,
        20260904,
        777,
        778,
        779,
        60331,
        60351,
        60353,
    }
    assert set(xs2.SEEDS_IN_USE) == expected
    assert len(xs2.SEEDS_IN_USE) == len(expected)
    assert set(c1m.SEEDS_IN_USE) <= set(xs2.SEEDS_IN_USE)


# 24. Determinism


def test_24_the_json_is_canonical_and_deterministic(world: World) -> None:
    one = build(world)
    text = xs2.declaration_json(one)
    assert text == xs2.declaration_json(build(world))
    assert xs2.declaration_hash(one) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert not text.endswith("\n")
    reversed_fingerprints = dict(reversed(FINGERPRINTS.items()))
    assert xs2.declaration_hash(build(world, reversed_fingerprints)) == xs2.declaration_hash(one)
    assert xs2.declaration_hash(make(world)) == xs2.declaration_hash(one)


# 25. The hash moves


def test_25_the_hash_changes_with_each_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = build_world(tmp_path, tag="base")
    base = xs2.declaration_hash(build(w))
    seen = {base}

    def check(value: str) -> None:
        assert value not in seen
        seen.add(value)

    check(xs2.declaration_hash(build(w, {**FINGERPRINTS, "um-funding": HEX_D})))
    check(xs2.declaration_hash(build(w, code_digest=HEX_E)))
    check(xs2.declaration_hash(make(w, exchange_info_sha256=HEX_E)))
    check(xs2.declaration_hash(make(w, constants_source_sha256=HEX_E)))
    other_classes = build_world(tmp_path, tag="classes", exchange_info=HEX_E)
    check(xs2.declaration_hash(build(other_classes)))
    masked = build_world(tmp_path, tag="masked", price_kwargs=_masked_price_columns())
    check(xs2.declaration_hash(build(masked)))
    bars = list(DEFAULT_COLUMN)
    clv = list(DEFAULT_COLUMN)
    bars[2], clv[2] = 60, 50
    one_masked = build_world(tmp_path, tag="one", price_kwargs={"bars": bars, "clv": clv})
    check(xs2.declaration_hash(build(one_masked)))
    for name, value in (
        ("STALE_LAG_STEPS", 2),
        ("STALE_LAG_MAX_WINDOW", 29),
        ("FEE", 0.0006),
        ("TAIL_BPS", 51.0),
        ("VIEW_TAIL_BPS", (10.0, 26.0)),
        ("NULL_RESAMPLES", 1999),
        ("SIGN_DRAWS", 1999),
        ("NULL_MEAN_BLOCK", 6.0),
        ("EQW_ID_FORM", "xs2-eqw-U{U}-H{H}"),
        ("PLANNED_CHARGED", 330),
        ("BASELINE_FLAT_ID", "xs2-flat"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(xs2, name, value)
            if name == "PLANNED_CHARGED":
                # The planned count is in the hash through `parameters`, and the table disagrees with it too.
                assert xs2.parameters()["plannedCharged"] == 330
                continue
            check(xs2.declaration_hash(build(w)))
    for name, value in (("MIN_CANDIDATES", 9), ("LAM_LAGS", 11), ("SIGN_BLOCK_DAYS", 6), ("MIN_STAT_DAYS", 31)):
        with monkeypatch.context() as patch:
            patch.setattr(book, name, value)
            check(xs2.declaration_hash(build(w)))
    for name, value in (
        ("BAR_DAYS_MIN", 19),
        ("MAX_UNUSABLE_DAYS", 2),
        ("SHARE_PERCENT", 94),
        ("LATEST_FIRST_MONTH", "2021-11"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(stage0, name, value)
            check(xs2.declaration_hash(build(w)))


@pytest.mark.parametrize("name", ["MIN_CANDIDATES", "LAM_LAGS", "SIGN_BLOCK_DAYS", "MIN_STAT_DAYS"])
def test_25_a_missing_book_parameter_is_refused(world: World, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.delattr(book, name)
    with pytest.raises(DeclarationError, match=name):
        xs2.declaration_json(build(world))


# 26. The JSON layout


def test_26_the_json_layout(world: World) -> None:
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
        "priceTest",
        "effective",
        "exclusion",
        "fingerprints",
        "codeDigest",
    }
    assert body["study"] == "xs2-flow-activity"
    assert body["label"] == "SANDBOX, exploration, no claim"
    assert xs2.LABEL == stage0.MARKING
    assert set(body["counts"]) == {
        "pairs",
        "combinations",
        "excluded",
        "cells",
        "trialLines",
        "controls",
        "charged",
        "planned",
        "unrun",
    }
    assert body["counts"]["charged"] == 329
    axes = body["axes"]
    assert set(axes) == {
        "signals",
        "keptSignals",
        "lookbacks",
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
    assert axes["eqwIdForm"] == "xs2-eqw-H{H}-U{U}"
    assert axes["idForm"] == "xs2-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>"
    assert axes["pairs"][:2] == [["tbi", 1], ["tbi", 3]]
    assert len(axes["pairs"]) == 10
    assert set(body["effective"]) == set(axes["keptSignals"])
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
        "maxWarmupDays",
        "inputRule",
        "plannedKey",
        "plannedCharged",
    }
    assert body["parameters"]["plannedKey"] == "xs2_flow_activity"
    assert body["parameters"]["inputRule"] == {
        "barDaysMin": 20,
        "maxUnusableDays": 1,
        "minSymbols": 50,
        "sharePercent": 95,
        "latestFirstMonth": "2021-10",
    }
    assert body["seeds"] == {"module": 20270112, "sign": 20270113, "calibration": 20270111}
    assert set(body["inputRule"]) == {
        "schema",
        "fileSha256",
        "coverageSha256",
        "monthlyBySymbolSha256",
        "classesSha256",
        "field9",
        "signals",
    }
    assert set(body["priceTest"]) == {
        "schema",
        "fileSha256",
        "barsFingerprint",
        "classesSha256",
        "counts",
        "verdict",
    }
    assert body["exclusion"]["handExcluded"] == ["BTCDOMUSDT", "DEFIUSDT"]
    assert body["fingerprints"] == FINGERPRINTS
    assert body["codeDigest"] == HEX_D


def test_26_the_blocks_carry_the_values_of_the_verdict_files(tmp_path: Path) -> None:
    w = build_world(tmp_path, rule_kwargs={"not_confirming": 1, "bar_rows": 5000})
    body = json.loads(declaration_text(w))
    assert body["priceTest"]["counts"] == PRICE_COUNTS
    assert body["priceTest"]["fileSha256"] == w.price_hash
    assert body["priceTest"]["barsFingerprint"] == BARS_FP
    assert body["inputRule"]["fileSha256"] == w.rule_hash
    assert body["inputRule"]["coverageSha256"] == COVERAGE_HASH
    assert body["inputRule"]["monthlyBySymbolSha256"] == MONTHLY_HASH
    assert body["inputRule"]["field9"] == {"notConfirming": 1, "barRows": 5000, "confirmed": True}


# 27. Shared constants


def test_27_shared_constants_equal_the_calibrated_ones() -> None:
    defaults = {k: v.default for k, v in inspect.signature(book.cost_of_side).parameters.items()}
    assert defaults["fee"] == xs2.FEE == x1.FEE == c1m.FEE
    assert defaults["tail_bps"] == xs2.TAIL_BPS == x1.TAIL_BPS == c1m.TAIL_BPS
    assert xs2.VIEW_TAIL_BPS == x1.VIEW_TAIL_BPS == c1m.VIEW_TAIL_BPS
    assert xs2.NULL_RESAMPLES == x1.NULL_RESAMPLES == c1m.NULL_RESAMPLES
    assert xs2.SIGN_DRAWS == x1.SIGN_DRAWS == c1m.SIGN_DRAWS
    assert xs2.NULL_MEAN_BLOCK == x1.NULL_MEAN_BLOCK == c1m.NULL_MEAN_BLOCK
    assert xs2.SIGNALS == stage0.SIGNALS
    assert xs2.DELAYS == x1.DELAYS
    assert xs2.DIRECTIONS == x1.DIRECTIONS
    assert xs2.HOLDS == x1.HOLDS


# 28. The command


def test_28_the_command(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_pins(monkeypatch, world.pins)
    out = tmp_path / "declaration.json"
    assert xs2.main(cli_args(world, out)) == 0
    captured = capsys.readouterr()
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert captured.out.splitlines() == [
        f"sha256 {digest}",
        "signals tbi,clv",
        "first_month tbi 2020-09",
        "first_month clv 2020-09",
        "masked_months tbi 0",
        "masked_months clv 0",
        "pairs 10",
        "cells 160",
        "trial_lines 320",
        "controls 9",
        "charged 329",
        "planned 329",
        "unrun 0",
    ]
    assert captured.err == ""
    assert out.read_text(encoding="utf-8") == declaration_text(world)
    assert not out.read_bytes().endswith(b"\n")
    before = out.read_bytes()
    assert xs2.main(cli_args(world, out)) == 2
    again = capsys.readouterr()
    assert again.out == ""
    assert again.err != ""
    assert out.read_bytes() == before
    refused = tmp_path / "refused.json"
    assert xs2.main(cli_args(world, refused, price_sha=HEX_E)) == 2
    bad = capsys.readouterr()
    assert bad.out == ""
    assert "differs from the expected hash" in bad.err
    assert not refused.exists()
    for argv in (
        cli_args(world, refused, fingerprints={"um-1d": BARS_FP}),
        cli_args(world, refused, fingerprints={"um-1d": HEX_E, "um-funding": HEX_B}),
        [*cli_args(world, refused), "--fingerprint", "broken"],
        [*cli_args(world, refused), "--fingerprint", f"um-1d={HEX_A}"],
    ):
        assert xs2.main(argv) == 2
        assert capsys.readouterr().out == ""
        assert not refused.exists()


def test_28_the_command_with_one_signal_and_the_constants_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = build_world(tmp_path, price_kwargs={"clv": [0] * 60})
    use_pins(monkeypatch, w.pins)
    out = tmp_path / "declaration.json"
    assert xs2.main(cli_args(w, out)) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1:] == [
        "signals tbi",
        "first_month tbi 2020-09",
        "masked_months tbi 0",
        "pairs 5",
        "cells 80",
        "trial_lines 160",
        "controls 9",
        "charged 169",
        "planned 329",
        "unrun 160",
    ]
    source = tmp_path / "universe-source.ts"
    source.write_text("export const X = 1\n", encoding="utf-8")
    refused = tmp_path / "refused.json"
    assert xs2.main([*cli_args(w, refused), "--constants-source", str(source)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "constants source" in captured.err
    assert not refused.exists()


def test_28_the_command_prints_the_effective_clv_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = build_world(tmp_path, price_kwargs=_masked_price_columns())
    use_pins(monkeypatch, w.pins)
    assert xs2.main(cli_args(w, tmp_path / "declaration.json")) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[2:6] == [
        "first_month tbi 2020-09",
        "first_month clv 2021-02",
        "masked_months tbi 0",
        "masked_months clv 2",
    ]


def test_28_the_command_prints_the_hash_of_the_text_it_wrote(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_pins(monkeypatch, world.pins)
    # Whatever `declaration_hash` returns, the printed hash is that of the bytes of the written file.
    monkeypatch.setattr(xs2, "declaration_hash", lambda declaration: HEX_E)
    out = tmp_path / "declaration.json"
    assert xs2.main(cli_args(world, out)) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == f"sha256 {hashlib.sha256(out.read_bytes()).hexdigest()}"
    assert first != f"sha256 {HEX_E}"


def test_28_a_run_with_no_signal_entering_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = build_world(tmp_path, rule_kwargs={"clv": [0] * 60, "not_confirming": 5})
    use_pins(monkeypatch, w.pins)
    out = tmp_path / "declaration.json"
    assert xs2.main(cli_args(w, out)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "closed unrun" in captured.err
    assert not out.exists()


# 29. Nothing printed but counts

STDOUT_FORMS = [
    re.compile(r"^sha256 [0-9a-f]{64}$"),
    re.compile(r"^signals (tbi|clv)(,clv)?$"),
    re.compile(r"^first_month (tbi|clv) \d{4}-\d{2}$"),
    re.compile(r"^masked_months (tbi|clv) \d+$"),
    re.compile(r"^(pairs|cells|trial_lines|controls|charged|planned|unrun) \d+$"),
]


def test_29_only_counts_are_printed(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_pins(monkeypatch, world.pins)
    assert xs2.main(cli_args(world, tmp_path / "declaration.json")) == 0
    for line in capsys.readouterr().out.splitlines():
        assert any(form.fullmatch(line) for form in STDOUT_FORMS), line


def test_29_a_refusal_does_not_quote_a_value_of_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    classes_path = write_classes(tmp_path / "classes.json")
    classes = load_classes(classes_path)
    sha = classes.file_sha256

    def run(name: str, doc: dict[str, Any]) -> str:
        path = tmp_path / f"{name}.json"
        pins = Stage0Pins(write_doc(path, doc), COVERAGE_HASH, MONTHLY_HASH, sha)
        price = tmp_path / "price_test.json"
        price_hash = write_doc(price, price_document(sha))
        use_pins(monkeypatch, pins)
        args = [
            "--classes",
            str(classes_path),
            "--input-rule",
            str(path),
            "--price-test",
            str(price),
            "--price-test-sha256",
            price_hash,
            "--code-digest",
            HEX_D,
            "--out",
            str(tmp_path / f"{name}-out.json"),
            "--fingerprint",
            f"um-1d={BARS_FP}",
            "--fingerprint",
            f"um-funding={HEX_B}",
        ]
        assert xs2.main(args) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert not (tmp_path / f"{name}-out.json").exists()
        return captured.err

    above = rule_document(sha)
    above["monthly"][20].update({"symbolsWithBars": 5, "tbiInput": 12345})
    err = run("above", above)
    assert "above the symbols with bars" in err
    assert "12345" not in err
    assert "12346" not in err
    edited = rule_document(sha, bars=[0] * 8 + [12345] * 52, tbi=[0] * 8 + [12345] * 52, clv=[0] * 8 + [12345] * 52)
    edited["signals"]["clv"] = {"enters": False, "reason": stage0.REASON_NO_MONTH, "firstMonth": None, "masked": []}
    err = run("edited", edited)
    assert "differs from its own monthly table" in err
    assert "12345" not in err
    assert stage0.REASON_NO_MONTH not in err


# 30. No data is read


def test_30_the_module_reads_no_data() -> None:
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
                assert {alias.name for alias in node.names} == {"book"}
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
    assert not re.search(r"\b(book|x1_universe|stage0)\._[a-z]", source)
    for name in ("EXPLORE_END", "explore_end", "exploreEnd"):
        assert name not in source


# 31. The calibrated code


def test_31_calibrated_code_is_unchanged() -> None:
    for name, expected in sorted(CALIBRATED.items()):
        digest = hashlib.sha256((SANDBOX_DIR / name).read_bytes()).hexdigest()
        assert digest == expected, f"{name} differs from the code the calibration certifies"
    assert runner.r4_digest() == R4_DIGEST, "the r4 package differs from the code the calibration certifies"


# 32. No second id function


def test_32_no_name_cell_id_but_the_carriers() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert not re.search(r"(?<!book\.)cell_id", source)
    assert source.count("book.cell_id") == 1
    assert "x1-placebo" not in source
    tree = ast.parse(source)
    inside: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Attribute) and sub.attr == "cell_id":
                    inside.append(node.name)
    assert inside == ["_check_line_ids"]
    assert not hasattr(xs2, "cell_id")
    assert "cell_id" not in xs2.__all__


# 33. Reading back


def test_33_reading_back(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_pins(monkeypatch, world.pins)
    out = tmp_path / "declaration.json"
    assert xs2.main(cli_args(world, out)) == 0
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    mapping = xs2.read_declaration(out, digest)
    assert mapping == json.loads(out.read_bytes())
    assert mapping["study"] == "xs2-flow-activity"
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        xs2.read_declaration(out, HEX_E)
    changed = tmp_path / "changed.json"
    changed.write_bytes(out.read_bytes().replace(b"tbi", b"tbj", 1))
    with pytest.raises(DeclarationError, match="differs from the expected hash"):
        xs2.read_declaration(changed, digest)
    extra = copy.deepcopy(mapping)
    extra["extra"] = 1
    path = tmp_path / "extra.json"
    with pytest.raises(DeclarationError, match="exactly the keys"):
        xs2.read_declaration(path, write_text(path, json.dumps(extra, sort_keys=True)))
    wrong_study = copy.deepcopy(mapping)
    wrong_study["study"] = "xs2-other"
    path = tmp_path / "study.json"
    with pytest.raises(DeclarationError, match="study"):
        xs2.read_declaration(path, write_text(path, json.dumps(wrong_study, sort_keys=True)))
    missing = copy.deepcopy(mapping)
    del missing["effective"]
    path = tmp_path / "missing.json"
    with pytest.raises(DeclarationError, match="exactly the keys"):
        xs2.read_declaration(path, write_text(path, json.dumps(missing, sort_keys=True)))
    duplicate = tmp_path / "duplicate.json"
    body = out.read_text(encoding="utf-8").replace('"study":"xs2-flow-activity"', '"study":"a","study":"a"', 1)
    with pytest.raises(DeclarationError, match="duplicate key"):
        xs2.read_declaration(duplicate, write_text(duplicate, body))


# 34. The readers of the kept set


def test_34_declared_kept_and_windows(tmp_path: Path) -> None:
    w = build_world(tmp_path, price_kwargs=_masked_price_columns())
    mapping = json.loads(declaration_text(w))
    assert xs2.declared_kept(mapping) == ("tbi", "clv")
    assert xs2.declared_windows(mapping) == {
        "tbi": ("2020-09", ()),
        "clv": ("2021-02", ("2020-03", "2020-07")),
    }
    # A masked month at or after the first month, or the first month itself, is refused.
    for bad in (["2021-02"], ["2021-03"], ["2020-07", "2020-03"], ["2020-03", "2020-03"]):
        edited = copy.deepcopy(mapping)
        edited["effective"]["clv"]["masked"] = bad
        with pytest.raises(DeclarationError, match="masked"):
            xs2.declared_windows(edited)
    # An effective entry for a signal that is not kept is refused, and so is a kept signal without one.
    one_kept = copy.deepcopy(mapping)
    one_kept["axes"]["keptSignals"] = ["clv"]
    with pytest.raises(DeclarationError, match="exactly the kept signals"):
        xs2.declared_windows(one_kept)
    no_entry = copy.deepcopy(mapping)
    del no_entry["effective"]["tbi"]
    with pytest.raises(DeclarationError, match="exactly the kept signals"):
        xs2.declared_windows(no_entry)
    late = copy.deepcopy(mapping)
    late["effective"]["tbi"]["firstMonth"] = "2021-11"
    with pytest.raises(DeclarationError, match="later than"):
        xs2.declared_windows(late)
    unknown = copy.deepcopy(mapping)
    unknown["effective"]["tbi"]["firstMonth"] = "2019-12"
    with pytest.raises(DeclarationError, match="months of Stage 0"):
        xs2.declared_windows(unknown)
    for bad_kept in ([], ["clv", "tbi"], ["avol"], ["tbi", "tbi"], "tbi", None):
        edited = copy.deepcopy(mapping)
        edited["axes"]["keptSignals"] = bad_kept
        with pytest.raises(DeclarationError, match="keptSignals"):
            xs2.declared_kept(edited)
    with pytest.raises(DeclarationError, match="keptSignals"):
        xs2.declared_kept({})
    clv_only = build_world(tmp_path, tag="b", rule_kwargs={"not_confirming": 5})
    mapping_clv = json.loads(declaration_text(clv_only))
    assert xs2.declared_kept(mapping_clv) == ("clv",)
    assert xs2.declared_windows(mapping_clv) == {"clv": ("2020-09", ())}
    assert list(mapping_clv["effective"]) == ["clv"]


def test_34_the_latest_allowed_first_month_is_accepted(tmp_path: Path) -> None:
    late = [0] * 21 + [60] * 39
    w = build_world(
        tmp_path,
        tag="late",
        rule_kwargs={"bars": late, "tbi": late, "clv": late},
        price_kwargs={"bars": late, "clv": late},
    )
    assert w.rule.signals["tbi"].first_month == "2021-10"
    assert xs2.declared_windows(json.loads(declaration_text(w)))["tbi"] == ("2021-10", ())
