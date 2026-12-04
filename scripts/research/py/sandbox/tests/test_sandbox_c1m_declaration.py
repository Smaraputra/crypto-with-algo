"""Tests for sandbox.c1m_declaration: the grid, the controls, the stale lags, the declaration and its command line."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import re
from pathlib import Path

import pytest

from sandbox import book, runner
from sandbox import c1m_declaration as decl
from sandbox import x1_declaration as x1
from sandbox.x1_universe import REQUIRED_COINS, Classes, load_classes

SANDBOX_DIR = Path(__file__).resolve().parents[1]

# The sha256 of the code that the registered calibration certifies, at head 6fdca1a7 (the hashes of the X1 declaration
# test). C1m's engine calls `book.py` unchanged.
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
# The pairs file as the script `checks/c1m_pairs.py` wrote it (brief "Fixing after Stage 0", point 2).
PAIRS_FILE_SHA256 = "bf0771fed408ded48aec5d72470abb7b7d289f2710f8515a79c90499acff213c"
# The seeds of the brief's "Seeds in use": the scan, the X1 calibration, E2, X1, this calibration, T1.
SEEDS_OF_THE_BRIEF = (20261202, 20261203, 20261204, 20261205, 20261206, 20261207, 20261208, 20261210)
SEEDS_OF_T1 = (20261220, 20261221, 20261222, 20261230)

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64
FINGERPRINTS = {"um-1d": HEX_A, "um-funding": HEX_B, "um-1h": HEX_C, "spot-1d": HEX_D, "um-metrics": "e" * 64}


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


@pytest.fixture
def classes(tmp_path: Path) -> Classes:
    return load_classes(write_classes(tmp_path / "classes.json"))


def make(classes: Classes, **overrides: object) -> decl.Declaration:
    values: dict[str, object] = {
        "module_seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "calibration_seed": decl.CALIBRATION_SEED,
        "counts": {
            "bookCells": 576,
            "singleCells": 56,
            "cells": 632,
            "trialLines": 1264,
            "controls": 8,
            "charged": 1272,
        },
        "pairs_sha256": PAIRS_FILE_SHA256,
        "classes_sha256": classes.file_sha256,
        "exchange_info_sha256": classes.exchange_info_sha256,
        "constants_source": classes.constants_source,
        "constants_source_sha256": classes.constants_source_sha256,
        "fingerprints": dict(FINGERPRINTS),
        "code_digest": HEX_A,
    }
    values.update(overrides)
    return decl.Declaration(**values)  # type: ignore[arg-type]


# 1. The grid


def test_the_grid_counts() -> None:
    # Enumerate the axes here, independently of the generator.
    book_combos = [
        (s, L, d, H, U, w)
        for s in ("fdelta", "basis", "bchg", "doi", "oipx", "lsrTop", "lsrGlobal", "taker")
        for L in (1, 7, 30)
        for d in ("mom", "rev")
        for H in (1, 7, 28)
        for U in (30, 100)
        for w in ("q5", "rk")
    ]
    single_combos = [
        (s, L, q, d)
        for s in ("fund", "basis", "doi", "oipx", "lsrTop", "lsrGlobal", "taker")
        for L in (1, 7)
        for q in (80, 90)
        for d in ("follow", "fade")
    ]
    assert len(book_combos) == 8 * 72 == 576 == decl.N_BOOK_CELLS
    assert len(single_combos) == 7 * 8 == 56 == decl.N_SINGLE_CELLS
    book_cells = decl.expand_book_cells()
    single_cells = decl.expand_single_cells()
    assert len(book_cells) == 576
    assert len(single_cells) == 56
    assert [(c.signal, c.L, c.direction, c.H, c.U, c.weights) for c in book_cells] == book_combos
    assert [(c.signal, c.L, c.q, c.direction) for c in single_cells] == single_combos
    assert all(c.delay == 0 for c in (*book_cells, *single_cells))
    lines = decl.trial_lines()
    assert len(lines) == 2 * 632 == 1264 == decl.N_TRIAL_LINES
    assert len(decl.control_ids()) == 8 == decl.N_CONTROLS
    assert len(lines) + len(decl.control_ids()) == 1272 == decl.N_CHARGED
    assert decl.N_CELLS == 632
    # 72 cells per book signal, 8 per single-coin signal.
    for signal in decl.BOOK_SIGNALS:
        assert sum(c.signal == signal for c in book_cells) == 72
    for signal in decl.SINGLE_SIGNALS:
        assert sum(c.signal == signal for c in single_cells) == 8


def test_the_order_is_signal_window_direction_hold_universe_weights() -> None:
    first = decl.expand_book_cells()[:4]
    assert [(c.signal, c.L, c.direction, c.H, c.U, c.weights) for c in first] == [
        ("fdelta", 1, "mom", 1, 30, "q5"),
        ("fdelta", 1, "mom", 1, 30, "rk"),
        ("fdelta", 1, "mom", 1, 100, "q5"),
        ("fdelta", 1, "mom", 1, 100, "rk"),
    ]
    assert decl.expand_book_cells()[-1] == decl.C1mCell("taker", 30, "rev", 28, 100, "rk", 0)
    assert decl.expand_single_cells()[0] == decl.C1mSingleCell("fund", 1, 80, "follow", 0)
    assert decl.expand_single_cells()[1] == decl.C1mSingleCell("fund", 1, 80, "fade", 0)
    assert decl.expand_single_cells()[-1] == decl.C1mSingleCell("taker", 7, 90, "fade", 0)
    assert decl.expand_book_cells() == decl.expand_book_cells()
    assert decl.trial_lines() == decl.trial_lines()


def test_trial_lines_are_every_cell_at_delay_0_then_at_delay_1_in_the_same_order() -> None:
    lines = decl.trial_lines()
    base = (*decl.expand_book_cells(), *decl.expand_single_cells())
    assert lines[:632] == base
    assert sum(line.delay == 0 for line in lines) == 632
    assert sum(line.delay == 1 for line in lines) == 632
    for early, late in zip(lines[:632], lines[632:], strict=True):
        assert type(early) is type(late)
        assert late.delay == 1
        assert decl.line_id(early).removesuffix("-d0") == decl.line_id(late).removesuffix("-d1")


def test_ids_follow_the_forms_and_are_unique() -> None:
    lines = decl.trial_lines()
    ids = [decl.line_id(line) for line in lines]
    controls = decl.control_ids()
    assert len(set(ids)) == 1264
    assert len(set(controls)) == 8
    assert not set(ids) & set(controls)
    book_pattern = re.compile(
        r"^c1m-(fdelta|basis|bchg|doi|oipx|lsrTop|lsrGlobal|taker)"
        r"-L(1|7|30)-(mom|rev)-H(1|7|28)-U(30|100)-(q5|rk)-d[01]$"
    )
    single_pattern = re.compile(
        r"^c1m1-(fund|basis|doi|oipx|lsrTop|lsrGlobal|taker)-L(1|7)-q(80|90)-(follow|fade)-d[01]$"
    )
    for line in lines:
        pattern = book_pattern if isinstance(line, decl.C1mCell) else single_pattern
        assert pattern.fullmatch(decl.line_id(line))
    assert ids[0] == "c1m-fdelta-L1-mom-H1-U30-q5-d0"
    assert decl.cell_id(decl.C1mCell("oipx", 7, "rev", 28, 100, "rk", 1)) == "c1m-oipx-L7-rev-H28-U100-rk-d1"
    assert decl.single_cell_id(decl.C1mSingleCell("lsrTop", 7, 90, "fade", 1)) == "c1m1-lsrTop-L7-q90-fade-d1"
    assert sum(i.startswith("c1m-") for i in ids) == 1152
    assert sum(i.startswith("c1m1-") for i in ids) == 112
    with pytest.raises(TypeError):
        decl.line_id("c1m-x")  # type: ignore[arg-type]


def test_the_controls() -> None:
    controls = decl.control_ids()
    assert controls == (
        "c1m-eqw-H1-U30",
        "c1m-eqw-H7-U30",
        "c1m-eqw-H28-U30",
        "c1m-eqw-H1-U100",
        "c1m-eqw-H7-U100",
        "c1m-eqw-H28-U100",
        "c1m-baseline-flat",
        "c1m1-baseline",
    )
    assert sum(c.startswith("c1m-eqw-") for c in controls) == 6
    assert decl.BASELINE_FLAT_ID in controls
    assert decl.SINGLE_BASELINE_ID in controls


def test_a_cell_outside_the_axes_is_refused() -> None:
    good = {"signal": "fdelta", "L": 1, "direction": "mom", "H": 1, "U": 30, "weights": "q5", "delay": 0}
    decl.C1mCell(**good)  # type: ignore[arg-type]
    for name, value in (
        ("signal", "ret"),
        ("L", 3),
        ("L", True),
        ("direction", "follow"),
        ("H", 14),
        ("U", 50),
        ("weights", "ew"),
        ("delay", 2),
    ):
        with pytest.raises(ValueError, match=name):
            decl.C1mCell(**{**good, name: value})  # type: ignore[arg-type]
    single = {"signal": "fund", "L": 1, "q": 80, "direction": "follow", "delay": 0}
    decl.C1mSingleCell(**single)  # type: ignore[arg-type]
    for name, value in (("signal", "fdelta"), ("L", 30), ("q", 95), ("direction", "mom"), ("delay", -1)):
        with pytest.raises(ValueError, match=name):
            decl.C1mSingleCell(**{**single, name: value})  # type: ignore[arg-type]


# 2. The stale lags


@pytest.mark.parametrize(
    ("signal", "L", "base"),
    [
        ("fdelta", 1, (3, 5, 7)),
        ("fdelta", 7, (15, 29, 43)),
        ("fdelta", 30, (61,)),
        ("bchg", 1, (3, 5, 7)),
        ("bchg", 7, (15, 29, 43)),
        ("bchg", 30, (61,)),
        ("basis", 1, (2, 3, 4)),
        ("basis", 7, (8, 15, 22)),
        ("basis", 30, (31, 61, 91)),
        ("doi", 1, (2, 3, 4)),
        ("oipx", 7, (8, 15, 22)),
        ("lsrTop", 30, (31, 61, 91)),
        ("lsrGlobal", 1, (2, 3, 4)),
        ("taker", 7, (8, 15, 22)),
    ],
)
def test_the_stale_lags_are_the_briefs_table_plus_hold_and_delay(signal: str, L: int, base: tuple[int, ...]) -> None:
    for H in decl.HOLDS:
        for delay in decl.DELAYS:
            cell = decl.C1mCell(signal, L, "mom", H, 30, "q5", delay)
            expected = tuple(v + H + delay for v in base)
            assert decl.stale_lag_values(cell) == expected
            assert decl.stale_lags(cell) == expected


def test_the_stale_lags_equal_book_stale_lags_on_the_carrier_for_every_line() -> None:
    lines = [line for line in decl.trial_lines() if isinstance(line, decl.C1mCell)]
    assert len(lines) == 1152
    for cell in lines:
        carrier = decl.carrier(cell)
        assert isinstance(carrier, book.Cell)
        assert carrier.signal == "placebo"
        assert carrier.S == 0
        assert (carrier.direction, carrier.H, carrier.U, carrier.weights, carrier.delay) == (
            cell.direction,
            cell.H,
            cell.U,
            cell.weights,
            cell.delay,
        )
        assert book.stale_lags(carrier) == decl.stale_lag_values(cell) == decl.stale_lags(cell)


def test_the_carrier_window_is_twice_the_window_for_the_change_signals_only() -> None:
    assert decl.carrier(decl.C1mCell("fdelta", 7, "mom", 1, 30, "q5", 0)).L == 14
    assert decl.carrier(decl.C1mCell("bchg", 30, "rev", 7, 100, "rk", 1)).L == 60
    assert decl.carrier(decl.C1mCell("oipx", 30, "mom", 28, 100, "q5", 0)).L == 30
    assert decl.carrier(decl.C1mCell("basis", 1, "mom", 1, 30, "q5", 0)).L == 1
    # fdelta and bchg at L = 30 take the one-lag branch, every other signal three lags.
    assert len(decl.stale_lags(decl.C1mCell("fdelta", 30, "mom", 1, 30, "q5", 0))) == 1
    assert len(decl.stale_lags(decl.C1mCell("bchg", 30, "mom", 1, 30, "q5", 0))) == 1
    assert len(decl.stale_lags(decl.C1mCell("taker", 30, "mom", 1, 30, "q5", 0))) == 3


def test_the_declaration_writes_the_stale_lags_per_book_line(classes: Classes) -> None:
    body = json.loads(decl.declaration_json(make(classes)))
    lags = body["staleLags"]
    assert len(lags) == 1152
    for line in decl.trial_lines():
        if isinstance(line, decl.C1mCell):
            assert lags[decl.cell_id(line)] == list(decl.stale_lag_values(line))
        else:
            assert decl.single_cell_id(line) not in lags
    assert lags["c1m-fdelta-L1-mom-H1-U30-q5-d0"] == [4, 6, 8]
    assert lags["c1m-fdelta-L7-mom-H28-U100-rk-d1"] == [44, 58, 72]
    assert lags["c1m-taker-L30-rev-H28-U100-rk-d1"] == [60, 90, 120]


# 3. The pairs file


def test_the_committed_pairs_file_is_the_one_the_script_wrote() -> None:
    assert decl.PAIRS_PATH == SANDBOX_DIR / "c1m_pairs.json"
    assert decl.PAIRS_SHA256 == PAIRS_FILE_SHA256
    assert hashlib.sha256(decl.PAIRS_PATH.read_bytes()).hexdigest() == PAIRS_FILE_SHA256
    assert decl.pairs_sha256() == PAIRS_FILE_SHA256
    body = json.loads(decl.PAIRS_PATH.read_text(encoding="utf-8"))
    assert len(body["pairs"]) == 345
    assert len(body["unpaired"]) == 51
    assert body["counts"]["same"] == 338
    assert body["counts"]["prefix"] == 7


def test_the_declaration_records_the_pairs_hash_and_refuses_another_file(classes: Classes, tmp_path: Path) -> None:
    body = json.loads(decl.declaration_json(decl.build_declaration(classes, FINGERPRINTS, HEX_A)))
    assert body["pairs"] == {"file": "scripts/research/py/sandbox/c1m_pairs.json", "sha256": PAIRS_FILE_SHA256}
    altered = tmp_path / "c1m_pairs.json"
    altered.write_bytes(decl.PAIRS_PATH.read_bytes() + b"\n")
    with pytest.raises(decl.DeclarationError, match="list of pairs"):
        decl.build_declaration(classes, FINGERPRINTS, HEX_A, pairs_path=altered)
    with pytest.raises(decl.DeclarationError, match="list of pairs"):
        make(classes, pairs_sha256=HEX_A)
    with pytest.raises(decl.DeclarationError, match="pairs_sha256"):
        make(classes, pairs_sha256="nothex")


# 4. The declaration


def test_the_declaration_is_canonical_and_complete(classes: Classes) -> None:
    one = decl.build_declaration(classes, FINGERPRINTS, HEX_A)
    text = decl.declaration_json(one)
    assert text == decl.declaration_json(decl.build_declaration(classes, dict(reversed(FINGERPRINTS.items())), HEX_A))
    assert " " not in text.replace("SANDBOX, exploration, no claim", "")
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert decl.declaration_hash(one) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    body = json.loads(text)
    assert body["study"] == "c1m-carry-positioning"
    assert body["label"] == "SANDBOX, exploration, no claim"
    assert body["counts"] == {
        "bookCells": 576,
        "singleCells": 56,
        "cells": 632,
        "trialLines": 1264,
        "controls": 8,
        "charged": 1272,
    }
    assert body["seeds"] == {"module": 20261211, "sign": 20261212, "calibration": 20261210}
    assert body["axes"]["bookSignals"] == ["fdelta", "basis", "bchg", "doi", "oipx", "lsrTop", "lsrGlobal", "taker"]
    assert body["axes"]["singleSignals"] == ["fund", "basis", "doi", "oipx", "lsrTop", "lsrGlobal", "taker"]
    assert body["axes"]["bookLookbacks"] == [1, 7, 30]
    assert body["axes"]["singleLookbacks"] == [1, 7]
    assert body["axes"]["levels"] == [80, 90]
    assert body["axes"]["universes"] == [30, 100]
    assert body["axes"]["holds"] == [1, 7, 28]
    assert body["fingerprints"] == FINGERPRINTS
    assert body["codeDigest"] == HEX_A
    assert body["exclusion"]["classesSha256"] == classes.file_sha256
    assert body["exclusion"]["handExcluded"] == ["BTCDOMUSDT", "DEFIUSDT"]
    assert decl.declaration_hash(make(classes)) == decl.declaration_hash(one)


def test_the_input_rule_outcome_is_written_as_the_brief_writes_it(classes: Classes) -> None:
    rule = json.loads(decl.declaration_json(make(classes)))["inputRule"]
    assert rule["minima"] == {
        "funding": 138,
        "spot1d": 138,
        "openInterest": 135,
        "topTraderPositionRatio": 135,
        "globalAccountRatio": 135,
        "takerLongShortRatio": 135,
    }
    assert rule["rule"] == {
        "minSymbols": 30,
        "monthFrom": "2022-07",
        "monthTo": "2024-12",
        "months": 30,
        "minDaysInMonth": 20,
    }
    assert rule["inputsKept"] == 15 == len(decl.BOOK_SIGNALS) + len(decl.SINGLE_SIGNALS)
    assert rule["booksKept"] == list(decl.BOOK_SIGNALS)
    assert rule["singlesKept"] == list(decl.SINGLE_SIGNALS)
    assert all(v >= rule["rule"]["minSymbols"] for v in rule["minima"].values())


def test_the_fingerprint_names_are_the_five_pulls_read() -> None:
    assert decl.FINGERPRINT_NAMES == ("spot-1d", "um-1d", "um-1h", "um-funding", "um-metrics")
    assert set(FINGERPRINTS) == set(decl.FINGERPRINT_NAMES)


def test_the_parameters_block_holds_the_values_the_study_uses(classes: Classes) -> None:
    params = json.loads(decl.declaration_json(make(classes)))["parameters"]
    assert params["minCandidates"] == book.MIN_CANDIDATES == 10
    assert params["lamLags"] == book.LAM_LAGS
    assert params["signBlockDays"] == book.SIGN_BLOCK_DAYS == 5
    assert params["minTestedDays"] == book.MIN_STAT_DAYS == 30
    assert params["fee"] == 0.0005
    assert params["tailBps"] == 50.0
    assert params["viewTailBps"] == [10.0, 25.0]
    assert (params["nullResamples"], params["signDraws"], params["nullMeanBlock"]) == (2000, 2000, 5.0)
    assert params["controlIdForm"] == "c1m-eqw-H{H}-U{U}"
    assert params["metricsMinShare"] == 0.8
    assert params["metricsRowsPerDay"] == 288
    assert (params["metricsLagHours"], params["metricsMaxAgeHours"]) == (1, 1)
    assert (params["percentileWindow"], params["percentileMinFinite"]) == (365, 250)
    assert params["basisBound"] == pytest.approx(0.6931471805599453)
    assert params["fundingWindowsDays"] == [1, 7, 30]
    assert decl.parameters() == params


def test_the_values_equal_the_calibrated_ones() -> None:
    defaults = {k: v.default for k, v in inspect.signature(book.cost_of_side).parameters.items()}
    assert defaults["fee"] == decl.FEE
    assert defaults["tail_bps"] == decl.TAIL_BPS
    assert decl.VIEW_TAIL_BPS == x1.VIEW_TAIL_BPS
    assert decl.NULL_RESAMPLES == x1.NULL_RESAMPLES
    assert decl.SIGN_DRAWS == x1.SIGN_DRAWS
    assert decl.NULL_MEAN_BLOCK == x1.NULL_MEAN_BLOCK
    assert decl.DELAYS == x1.DELAYS
    assert decl.DIRECTIONS == x1.DIRECTIONS
    assert decl.HOLDS == x1.HOLDS
    assert decl.WEIGHTS == x1.WEIGHTS


def test_every_float_in_the_json_is_a_constant_of_the_grid(classes: Classes) -> None:
    floats: list[float] = []
    json.loads(decl.declaration_json(make(classes)), parse_float=lambda s: floats.append(float(s)) or float(s))
    allowed = {
        decl.FEE,
        decl.TAIL_BPS,
        *decl.VIEW_TAIL_BPS,
        decl.NULL_MEAN_BLOCK,
        decl.METRICS_MIN_SHARE,
        decl.BASIS_BOUND,
    }
    assert floats
    assert set(floats) <= allowed


@pytest.mark.parametrize(
    ("target", "name", "value"),
    [
        (book, "MIN_CANDIDATES", 9),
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
        (decl, "EQW_ID_FORM", "c1m-eqw-U{U}-H{H}"),
        (decl, "METRICS_ROWS_PER_DAY", 287),
        (decl, "METRICS_MIN_SHARE", 0.81),
        (decl, "METRICS_LAG_HOURS", 2),
        (decl, "METRICS_MAX_AGE_HOURS", 2),
        (decl, "PERCENTILE_WINDOW", 364),
        (decl, "PERCENTILE_MIN_FINITE", 251),
        (decl, "BASIS_BOUND", 0.7),
        (decl, "STALE_LAG_MAX_WINDOW", 31),
        (decl, "STALE_LAG_STEPS", 2),
        (decl, "DOUBLE_WINDOW_SIGNALS", ("fdelta",)),
        (decl, "BASELINE_FLAT_ID", "c1m-flat"),
        (decl, "SINGLE_BASELINE_ID", "c1m1-base"),
        (decl, "INPUTS_KEPT", 14),
        (decl, "MODULE_SEED", 20261213),
        (decl, "SIGN_SEED", 20261214),
        (decl, "CALIBRATION_SEED", 20261215),
        (decl, "LEVELS", (80, 95)),
        (decl, "HOLDS", (1, 7, 27)),
        (decl, "UNIVERSES", (30, 101)),
        (decl, "BOOK_LOOKBACKS", (1, 7, 29)),
        (decl, "SINGLE_LOOKBACKS", (1, 8)),
        (decl, "BOOK_SIGNALS", ("fdelta", "basis", "bchg", "doi", "oipx", "lsrTop", "lsrGlobal", "taker2")),
        (decl, "SINGLE_SIGNALS", ("fund", "basis", "doi", "oipx", "lsrTop", "lsrGlobal", "taker2")),
    ],
)
def test_the_hash_changes_with_each_constant(
    classes: Classes, monkeypatch: pytest.MonkeyPatch, target: object, name: str, value: object
) -> None:
    base = decl.declaration_hash(decl.build_declaration(classes, FINGERPRINTS, HEX_A))
    monkeypatch.setattr(target, name, value)
    assert decl.declaration_hash(decl.build_declaration(classes, FINGERPRINTS, HEX_A)) != base


@pytest.mark.parametrize(
    ("table", "key", "value"),
    [
        ("INPUT_RULE", "minSymbols", 31),
        ("INPUT_RULE", "monthFrom", "2022-08"),
        ("INPUT_RULE", "minDaysInMonth", 21),
        ("INPUT_MINIMA", "funding", 137),
        ("INPUT_MINIMA", "openInterest", 134),
    ],
)
def test_the_hash_changes_with_the_input_rule_outcome(
    classes: Classes, monkeypatch: pytest.MonkeyPatch, table: str, key: str, value: object
) -> None:
    base = decl.declaration_hash(decl.build_declaration(classes, FINGERPRINTS, HEX_A))
    monkeypatch.setitem(getattr(decl, table), key, value)
    assert decl.declaration_hash(decl.build_declaration(classes, FINGERPRINTS, HEX_A)) != base


@pytest.mark.parametrize("name", ["MIN_CANDIDATES", "LAM_LAGS", "SIGN_BLOCK_DAYS", "MIN_STAT_DAYS"])
def test_a_missing_book_parameter_is_refused(classes: Classes, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.delattr(book, name)
    with pytest.raises(ValueError, match=name):
        decl.declaration_json(decl.build_declaration(classes, FINGERPRINTS, HEX_A))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BOOK_LOOKBACKS", (1, 7)),
        ("HOLDS", (1, 7)),
        ("UNIVERSES", (30,)),
        ("LEVELS", (80, 90, 95)),
        ("SINGLE_LOOKBACKS", (1,)),
        ("BOOK_SIGNALS", ("fdelta", "basis", "bchg", "doi", "oipx", "lsrTop", "lsrGlobal")),
        ("SINGLE_SIGNALS", ("fund", "basis", "doi", "oipx", "lsrTop", "lsrGlobal", "taker", "extra")),
    ],
)
def test_an_axis_that_changes_a_count_is_refused(
    classes: Classes, monkeypatch: pytest.MonkeyPatch, name: str, value: object
) -> None:
    monkeypatch.setattr(decl, name, value)
    with pytest.raises(decl.DeclarationError, match="count"):
        decl.build_declaration(classes, FINGERPRINTS, HEX_A)


def test_the_declaration_refuses(classes: Classes) -> None:
    make(classes)
    for name, bad in (("module_seed", decl.MODULE_SEED + 1), ("sign_seed", decl.SIGN_SEED + 1)):
        with pytest.raises(decl.DeclarationError, match="seed"):
            make(classes, **{name: bad})
    with pytest.raises(decl.DeclarationError, match="calibration_seed"):
        make(classes, calibration_seed=20261209)
    with pytest.raises(decl.DeclarationError, match="module_seed"):
        make(classes, module_seed=True)
    with pytest.raises(decl.DeclarationError, match="count"):
        make(classes, counts={"bookCells": 576})
    bad_counts = {
        "bookCells": 576,
        "singleCells": 56,
        "cells": 632,
        "trialLines": 1264,
        "controls": 8,
        "charged": 1273,
    }
    with pytest.raises(decl.DeclarationError, match="count"):
        make(classes, counts=bad_counts)
    missing = dict(FINGERPRINTS)
    del missing["um-metrics"]
    with pytest.raises(decl.DeclarationError, match="missing fingerprints"):
        make(classes, fingerprints=missing)
    with pytest.raises(decl.DeclarationError, match="unexpected fingerprints"):
        make(classes, fingerprints={**FINGERPRINTS, "spot-1h": HEX_A})
    with pytest.raises(decl.DeclarationError, match="fingerprint um-1d"):
        make(classes, fingerprints={**FINGERPRINTS, "um-1d": "xyz"})
    for field in ("classes_sha256", "exchange_info_sha256", "constants_source_sha256", "code_digest"):
        with pytest.raises(decl.DeclarationError, match=field):
            make(classes, **{field: "A" * 64})
    with pytest.raises(decl.DeclarationError, match="constants_source"):
        make(classes, constants_source="elsewhere.ts")


def test_a_seed_that_collides_with_a_seed_in_use_is_refused(classes: Classes, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decl, "SIGN_SEED", 20261208)
    with pytest.raises(decl.DeclarationError, match="seed in use"):
        decl.build_declaration(classes, FINGERPRINTS, HEX_A)
    monkeypatch.setattr(decl, "SIGN_SEED", decl.MODULE_SEED)
    with pytest.raises(decl.DeclarationError, match="seed in use"):
        decl.build_declaration(classes, FINGERPRINTS, HEX_A)


def test_the_seeds_are_distinct_from_every_seed_in_use() -> None:
    assert (decl.MODULE_SEED, decl.SIGN_SEED, decl.CALIBRATION_SEED) == (20261211, 20261212, 20261210)
    own = {decl.MODULE_SEED, decl.SIGN_SEED}
    assert len(own) == 2
    assert not own & set(SEEDS_OF_THE_BRIEF)
    assert not own & set(SEEDS_OF_T1)
    assert not own & {decl.CALIBRATION_SEED}
    assert not own & {x1.MODULE_SEED, x1.SIGN_SEED}
    assert set(SEEDS_OF_T1) <= set(decl.SEEDS_IN_USE)
    assert set(SEEDS_OF_THE_BRIEF) - {decl.CALIBRATION_SEED} <= set(decl.SEEDS_IN_USE)
    assert decl.CALIBRATION_SEED not in decl.SEEDS_IN_USE
    assert 20261209 not in decl.SEEDS_IN_USE


# 5. The command line


def test_cli_writes_the_json_and_prints_only_the_hash_and_the_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    classes_path = write_classes(tmp_path / "classes.json")
    out = tmp_path / "declaration.json"
    args = ["--classes", str(classes_path), "--code-digest", HEX_D, "--out", str(out)]
    for name, value in FINGERPRINTS.items():
        args += ["--fingerprint", f"{name}={value}"]
    assert decl.main(args) == 0
    captured = capsys.readouterr()
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert captured.out.splitlines() == [
        f"sha256 {digest}",
        "cells 632",
        "trial_lines 1264",
        "controls 8",
        "charged 1272",
    ]
    assert captured.err == ""
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["exclusion"]["classesSha256"] == hashlib.sha256(classes_path.read_bytes()).hexdigest()
    assert body["pairs"]["sha256"] == PAIRS_FILE_SHA256
    assert out.read_text(encoding="utf-8") == decl.declaration_json(
        decl.build_declaration(load_classes(classes_path), FINGERPRINTS, HEX_D)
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
    assert decl.main([*args, "--fingerprint", f"um-1d={HEX_A}", "--fingerprint", f"um-1d={HEX_B}"]) == 2
    capsys.readouterr()
    full = [*args]
    for name, value in FINGERPRINTS.items():
        full += ["--fingerprint", f"{name}={value}"]
    assert decl.main(full) == 0
    capsys.readouterr()
    assert decl.main(full) == 2
    assert capsys.readouterr().out == ""


def test_cli_checks_the_constants_source_against_the_classes_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "universe-source.ts"
    source.write_text("export const X = 1\n", encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    base = ["--code-digest", HEX_D]
    for name, value in FINGERPRINTS.items():
        base += ["--fingerprint", f"{name}={value}"]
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
    assert decl.main(["--classes", str(classes_path), *base, "--out", str(tmp_path / "none.json")]) == 0


# 6. The calibrated code and the module's imports


def test_calibrated_code_is_unchanged() -> None:
    for name, expected in sorted(CALIBRATED.items()):
        digest = hashlib.sha256((SANDBOX_DIR / name).read_bytes()).hexdigest()
        assert digest == expected, f"{name} differs from the code the calibration certifies"
    assert runner.r4_digest() == R4_DIGEST, "the r4 package differs from the code the calibration certifies"


def test_the_module_imports_public_names_only_and_nothing_from_the_studies() -> None:
    tree = ast.parse((SANDBOX_DIR / "c1m_declaration.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module is not None
            assert not node.module.startswith("sandbox.studies")
            assert all(not alias.name.startswith("_") for alias in node.names)
        if isinstance(node, ast.Import):
            assert all("studies" not in alias.name for alias in node.names)
    source = (SANDBOX_DIR / "c1m_declaration.py").read_text(encoding="utf-8")
    assert not re.search(r"\b(book|x1_declaration|x1_universe)\._[a-z]", source)
