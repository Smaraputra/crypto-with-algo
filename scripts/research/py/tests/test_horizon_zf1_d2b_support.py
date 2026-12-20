"""Shared helpers of the Part D2b tests of `horizon.zf1.run_study`. No test lives here.

THE WORLD. `make_world` builds, in a folder, everything one invocation of `run_study.main` reads: a priced copy of a
print-pattern archive of `test_horizon_zf1_c_support` (the same prints, a random walk of prices per market), the
density record of that fixture, a spread record whose rows are the fixture's (so the minutes read from it equal those of
the density record), a fold manifest, the check and dry-run records, the registration anchor with the day-file manifest
of the priced archive, a records folder and an output folder. It fills every bracket of `lock` (monkeypatched), replaces
the text of the lock by plain words, and attests the tree by two environment variables and a patched `_git_above`.

WHAT THE PRICES ARE. Prices are drawn per print in the order of the file, per market, from `default_rng([PRICE_SEED,
day number, market])`: a random walk of log steps with standard deviation `STEP`, so `U_v` differs from week to week.
`usdc_amount` stays the fixture's constant (111, so every amount is 0.000111 USD and the three upper size bands are
empty: their views read n/a). The constant-price world (`priced=False`) keeps the fixture's own archive, whose prices
are all one value: `U_v` is then equal every week and `judge_leg` raises `NonFiniteStop`.

THE MEMO. `install_memo` replaces `accumulate.run_pass` and `skeleton.collect_accounts` by wrappers that return the
result of an earlier call with the same inputs (the archive root, the days, the config's values, the eligible mapping,
the spec names and the account sets). It only saves time in the tests that need a pass result and test something after
it. The tests of `test_horizon_zf1_d2b_run.py` go through it too (`execute` installs it, and its memo is shared by the
module): the first call of each distinct input runs the real pass, a later call with the same key returns that result.
The key leaves out the contents of the account index, the spec masks (names only), the price source and `types`, which
are the same in every call of one world (gate 242 note 9). Every call is recorded in the list that `install_memo`
returns.
"""

from __future__ import annotations

import atexit
import builtins
import contextlib
import dataclasses
import datetime as dt
import hashlib
import io
import json
import shutil
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import accumulate, data, lock, run, run_study, skeleton
from tests.test_horizon_zf1_a2_support import argv_of, make_spread_record, spread_week
from tests.test_horizon_zf1_c_support import (
    JUDGED_END,
    MARKETS,
    PERP_IDS,
    SPREAD_MINUTES,
    Pattern,
    _judged_mondays,
    apply_brackets,
    small,
)
from tests.test_horizon_zf1_d1a_anchor import plain
from tests.test_horizon_zf1_data import SCHEMA

PRICE_SEED = 20_261_219
STEP = 3e-4
HEAD = "a" * 40
CHECK_NAMES = ("horizon_zf1_check_c1.json", "horizon_zf1_check_c5.json")
DRYRUN_NAMES = ("horizon_zf1_dryrun.json", "horizon_zf1_dryrun_r1.json")
FOLD_BYTES = b'{"date": "2026-06-14"}\n'
ATTEMPTS = run_study.ATTEMPTS_NAME
RESULT = run_study.RESULT_NAME
RECOVERY = 0.9
RECOVERY_BES = 0.8


def sha_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def scratch(prefix: str) -> Path:
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    atexit.register(shutil.rmtree, folder, True)
    return folder


# ---------------------------------------------------------------- the priced archive and its variants


def priced_table(table: pa.Table, day: dt.date) -> pa.Table:
    """The table with its `price` column replaced by a random walk per market, in file order."""
    market = np.asarray(table.column("market_id").to_numpy(), dtype=np.int64)
    price = np.zeros(len(market), dtype=np.int64)
    number = (day - dt.date(1970, 1, 1)).days
    for k in np.unique(market).tolist():
        mine = market == k
        rng = np.random.default_rng([PRICE_SEED, number, int(k)])
        walk = np.cumsum(rng.normal(0.0, STEP, int(mine.sum())))
        price[mine] = np.rint(1e9 * np.exp(walk)).astype(np.int64)
    index = table.schema.get_field_index("price")
    return table.set_column(index, "price", pa.array(price, type=SCHEMA.field("price").type))


def write_day(archive: Path, day: dt.date, table: pa.Table) -> None:
    archive.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, archive / f"date={day.isoformat()}.trades.parquet")


@cache
def priced_archive(pattern: Pattern) -> Path:
    """A copy of the fixture's archive with random-walk prices."""
    root = scratch("zf1-d2b-priced-")
    archive = root / "archive"
    for day in pattern.days:
        source = pq.read_table(pattern.archive / f"date={day.isoformat()}.trades.parquet")
        write_day(archive, day, priced_table(source, day))
    return archive


def copy_archive(archive: Path) -> Path:
    root = scratch("zf1-d2b-variant-")
    target = root / "archive"
    shutil.copytree(archive, target)
    return target


def edit_day(archive: Path, day: dt.date, edit: Callable[[pa.Table], pa.Table]) -> None:
    path = archive / f"date={day.isoformat()}.trades.parquet"
    pq.write_table(edit(pq.read_table(path)), path)


def with_column(table: pa.Table, name: str, values: list[Any] | np.ndarray) -> pa.Table:
    index = table.schema.get_field_index(name)
    return table.set_column(index, name, pa.array(values, type=SCHEMA.field(name).type))


def changed(table: pa.Table, name: str, row: int, value: Any) -> pa.Table:
    """The table with one value of one column replaced (`None` writes a null)."""
    values = table.column(name).to_pylist()
    values[row] = value
    return with_column(table, name, values)


def variant(pattern: Pattern, day: dt.date, edit: Callable[[pa.Table], pa.Table]) -> Path:
    """A copy of the priced archive with one day file edited."""
    archive = copy_archive(priced_archive(pattern))
    edit_day(archive, day, edit)
    return archive


# ---------------------------------------------------------------- the records of a world


def manifest_of(pattern: Pattern, archive: Path) -> list[dict[str, Any]]:
    out = []
    for day in pattern.days:
        path = archive / f"date={day.isoformat()}.trades.parquet"
        raw = path.read_bytes()
        out.append({"name": data.archive_day_name(day), "bytes": len(raw), "sha256": sha_of(raw)})
    return out


def spread_rows(pattern: Pattern) -> list[dict[str, Any]]:
    return [
        spread_week(market, monday.isoformat(), SPREAD_MINUTES, 10.0 + market, symbol=MARKETS[market][0])
        for monday in _judged_mondays(pattern.span_first)
        for market in PERP_IDS
    ]


def spread_record(pattern: Pattern, *, excluded: tuple[str, ...] = (), s_ref: float | None = None) -> dict[str, Any]:
    record = make_spread_record(
        pattern.markets_sha,
        spread_rows(pattern),
        span_first=pattern.span_first.isoformat(),
        last_judged_sunday=JUDGED_END.isoformat(),
        excluded_months=sorted(excluded),
        fold_manifest_sha256=sha_of(FOLD_BYTES),
    )
    if s_ref is not None:
        record["S_ref"] = s_ref
        record["SHARE"] = 0.10 / s_ref
    return record


@cache
def density_with_months(excluded: tuple[str, ...]) -> tuple[Path, str]:
    """The path and the sha256 of the density record of the small fixture for `excluded` months. The empty tuple is the
    fixture's own record. Another list is written by `run density` on the same archive with a spread record that names
    the months."""
    pattern = small()
    if not excluded:
        return pattern.real_path, pattern.real_sha
    root = scratch("zf1-d2b-density-")
    record = spread_record(pattern, excluded=excluded)
    raw = json.dumps(record, sort_keys=True).encode("utf-8")
    spread_path = root / "spread.json"
    spread_path.write_bytes(raw)
    out = root / "density.json"
    options = {
        "--archive-root": str(pattern.archive),
        "--markets": str(pattern.markets),
        "--sets": str(pattern.sets),
        "--span-first": pattern.span_first.isoformat(),
        "--clock-column": "transaction_time",
        "--clock-unit": "us",
        "--maker-fee-column": "maker_fee",
        "--taker-fee-column": "taker_fee",
        "--event-rule": "order",
        "--d-z-us": "300000",
        "--excluded-months": ",".join(excluded),
        "--spread-record": str(spread_path),
        "--spread-record-sha256": sha_of(raw),
        "--out": str(out),
    }
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors:
        code = run.main(argv_of("density", options))
    if code != 0:
        raise AssertionError(f"the density record was not written: {errors.getvalue()}")
    return out, data.sha256_file(out)


# ---------------------------------------------------------------- the world


@dataclass
class World:
    root: Path
    pattern: Pattern
    archive: Path
    markets: Path
    sets: Path
    fold: Path
    density: Path
    spread: Path
    anchor_path: Path
    records: Path
    output: Path
    anchor: dict[str, Any]
    spread_content: dict[str, Any]
    excluded: tuple[str, ...]

    def argv(self, **override: Any) -> list[str]:
        """The command line. `override` replaces an option by its name with underscores (`archive_root=...`)."""
        options = {
            "--archive-root": self.archive,
            "--markets": self.markets,
            "--sets": self.sets,
            "--fold-manifest": self.fold,
            "--density-record": self.density,
            "--spread-record": self.spread,
            "--anchor": self.anchor_path,
            "--records": self.records,
            "--output": self.output,
        }
        for name, value in override.items():
            options["--" + name.replace("_", "-")] = value
        return [word for pair in options.items() for word in (pair[0], str(pair[1]))]

    @property
    def attempts_path(self) -> Path:
        return self.output / ATTEMPTS

    def attempts(self) -> list[dict[str, Any]]:
        if not self.attempts_path.exists():
            return []
        return [json.loads(line) for line in self.attempts_path.read_text("utf-8").splitlines()]

    def kinds(self) -> list[str]:
        return [record["kind"] for record in self.attempts()]

    def end(self) -> dict[str, Any]:
        ends = [record for record in self.attempts() if record["kind"] == "end"]
        assert len(ends) >= 1
        return ends[-1]

    def write_anchor(self) -> None:
        self.anchor_path.write_text(json.dumps(self.anchor, indent=1), encoding="utf-8")


def fill_lock(
    patch: pytest.MonkeyPatch,
    world: World,
    *,
    registered: tuple[str, ...] = ("M", "T"),
    struck: dict[str, str] | None = None,
) -> None:
    """Every bracket of `lock` filled for `world`, the text of the lock free of placeholders."""
    pattern = world.pattern
    apply_brackets(
        patch,
        pattern.brackets,
        EXCLUDED_MONTHS=tuple(world.excluded),
        REGISTERED_LEGS=registered,
    )
    values: dict[str, Any] = {
        # the fixture's hold map holds the one key "200" at 150 ms, so the view of leg T takes 150 ms (rule 10)
        "VIEW_T_HOLDS_US": (pattern.brackets["D_Z"], min(pattern.brackets["D_P"].values())),
        "STRUCK_LEGS": {} if struck is None else struck,
        "NON_CRYPTO": {},
        "S_REF": world.spread_content["S_ref"],
        "SHARE": world.spread_content["SHARE"],
        "RECOVERY_M": RECOVERY,
        "RECOVERY_T": RECOVERY,
        "RECOVERY_M_BES": RECOVERY_BES,
        "RECOVERY_T_BES": RECOVERY_BES,
        "IMAGE_TAG": "research:test",
        "IMAGE_ID": "sha256:" + "1" * 64,
        "MEMORY_CAP": "8g",
        "ARCHIVE_PATH": str(world.archive),
        "OUTPUT_PATH": str(world.output),
    }
    for name, value in values.items():
        patch.setattr(lock, name, value)
    assert lock.__doc__ is not None
    patch.setattr(lock, "__doc__", plain(lock.__doc__))
    patch.setenv("HORIZON_GIT_HEAD", HEAD)
    patch.setenv("HORIZON_TREE_CLEAN", "1")
    patch.setattr(run_study, "_git_above", lambda folder: False)


def make_world(
    root: Path,
    patch: pytest.MonkeyPatch,
    *,
    pattern: Pattern | None = None,
    archive: Path | None = None,
    priced: bool = True,
    excluded: tuple[str, ...] = (),
    registered: tuple[str, ...] = ("M", "T"),
    struck: dict[str, str] | None = None,
    s_ref: float | None = None,
    density_edit: Callable[[dict[str, Any]], None] | None = None,
) -> World:
    """Build a world in `root` (a new folder or an empty one) and fill the lock for it. `archive` replaces the archive
    (a variant of the priced one), `priced=False` takes the fixture's own constant-price archive, `density_edit` edits
    the density record's envelope before it is written (the anchor then names the edited file)."""
    pattern = small() if pattern is None else pattern
    if archive is None:
        archive = priced_archive(pattern) if priced else pattern.archive
    root.mkdir(parents=True, exist_ok=True)
    records, output = root / "records", root / "output"
    records.mkdir()
    output.mkdir()
    fold = root / "fold_manifest.jsonl"
    fold.write_bytes(FOLD_BYTES)
    if excluded and pattern is not small():
        raise ValueError("a density record with excluded months exists for the small fixture only")
    density_source = density_with_months(excluded)[0] if pattern is small() else pattern.real_path
    density_path = root / "density.json"
    if density_edit is None:
        density_path.write_bytes(density_source.read_bytes())
    else:
        envelope = json.loads(density_source.read_text("utf-8"))
        density_edit(envelope)
        density_path.write_text(json.dumps(envelope, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    content = spread_record(pattern, excluded=excluded, s_ref=s_ref)
    spread_path = root / "spread.json"
    spread_raw = json.dumps(content, sort_keys=True).encode("utf-8")
    spread_path.write_bytes(spread_raw)
    contents = {name: f'{{"record": "{name}"}}\n'.encode() for name in (*CHECK_NAMES, *DRYRUN_NAMES)}
    for name, raw in contents.items():
        (records / name).write_bytes(raw)
    digest = lock.lock_digest()
    anchor: dict[str, Any] = {
        "study_id": "horizon-zf1",
        "lock_digest": digest,
        "check_records": {name: sha_of(contents[name]) for name in CHECK_NAMES},
        "density_record_sha256": sha_of(density_path.read_bytes()),
        "spread_record_sha256": sha_of(spread_raw),
        "fold_manifest_sha256": sha_of(FOLD_BYTES),
        "markets_sha256": pattern.markets_sha,
        "file_manifest": manifest_of(pattern, archive),
        "f1": {"lock_digest": "cd" * 32, "head": "e" * 40, "code_signature_record_exists": True},
        "dry_runs": [
            {"record": name, "sha256": sha_of(contents[name]), "seeds": seeds, "outcome": outcome}
            for name, seeds, outcome in ((DRYRUN_NAMES[0], [1, 2], "fail"), (DRYRUN_NAMES[1], [3, 4], "pass"))
        ],
        "signature": {"date": "2026-12-20", "digest": digest, "how": "the owner's message"},
        "amendments": [],
    }
    world = World(
        root=root,
        pattern=pattern,
        archive=archive,
        markets=pattern.markets,
        sets=pattern.sets,
        fold=fold,
        density=density_path,
        spread=spread_path,
        anchor_path=records / lock.ANCHOR_NAME,
        records=records,
        output=output,
        anchor=anchor,
        spread_content=content,
        excluded=tuple(excluded),
    )
    world.write_anchor()
    fill_lock(patch, world, registered=registered, struck=struck)
    return world


def invoke(world: World, capsys: pytest.CaptureFixture[str], **override: Any) -> tuple[int, str, str]:
    """One invocation of `run_study.main` on the world, its exit code, stdout and stderr."""
    code = run_study.main(world.argv(**override))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def invoke_quiet(world: World, **override: Any) -> tuple[int, str, str]:
    """As `invoke`, without the capture fixture (for the cached runs)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = run_study.main(world.argv(**override))
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------- spies


def forbid_data_files(patch: pytest.MonkeyPatch, archive: Path) -> list[str]:
    """Record, and refuse, every way a data file of the archive could be opened or hashed. The list stays empty when no
    data file is touched."""
    touched: list[str] = []
    real_open = builtins.open

    def spy_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if str(file).startswith(str(archive)):
            touched.append(str(file))
        return real_open(file, *args, **kwargs)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        touched.append("refused call")
        raise AssertionError("a data file was reached")

    patch.setattr(builtins, "open", spy_open)
    patch.setattr(data, "open_day_file", refuse)
    patch.setattr(data, "sha256_day_file", refuse)
    patch.setattr(data, "resolve_day_file", refuse)
    patch.setattr(pq, "ParquetFile", refuse)
    return touched


Memo = dict[Any, Any]
_MEMO: Memo = {}


def _config_key(config: skeleton.SkeletonConfig) -> tuple[Any, ...]:
    return (
        config.market_scope,
        config.excluded_months,
        config.event_rule,
        config.d_z_us,
        config.d_p_by_fee,
        config.extra_m_offsets_us,
        config.extra_t_offsets_us,
        config.account_index is not None,
        config.setup.sets_sha256,
        config.setup.span_first,
        repr(config.columns),
    )


@dataclass
class Call:
    name: str
    root: Any
    types: Any
    source: Any = None


def install_memo(patch: pytest.MonkeyPatch) -> list[Call]:
    """Wrap `accumulate.run_pass` and `skeleton.collect_accounts` with the memo. Returns the list of calls."""
    calls: list[Call] = []
    real_pass, real_collect = accumulate.run_pass, skeleton.collect_accounts

    def collect(archive_root: Any, types: Any, days: Any, config: Any) -> Any:
        calls.append(Call("collect_accounts", archive_root, types))
        key = ("collect", str(archive_root), tuple(days), _config_key(config))
        if key not in _MEMO:
            _MEMO[key] = real_collect(archive_root, types, days, config)
        return _MEMO[key]

    def run_pass(archive_root: Any, types: Any, days: Any, config: Any, **kwargs: Any) -> Any:
        source = kwargs.get("source")
        calls.append(Call("run_pass", archive_root, types, source))
        eligible, specs, accounts = kwargs.get("eligible"), kwargs.get("specs"), kwargs.get("accounts")
        key = (
            "pass",
            str(archive_root),
            tuple(days),
            _config_key(config),
            None if eligible is None else tuple(sorted(eligible.items())),
            source is not None,
            None if specs is None else tuple(spec.name for spec in specs),
            None if accounts is None else tuple(sorted((leg, tuple(sorted(pairs))) for leg, pairs in accounts.items())),
        )
        if key not in _MEMO:
            _MEMO[key] = real_pass(archive_root, types, days, config, **kwargs)
        return _MEMO[key]

    patch.setattr(skeleton, "collect_accounts", collect)
    patch.setattr(accumulate, "run_pass", run_pass)
    return calls


def replaced(result: accumulate.PassResult, **changes: Any) -> accumulate.PassResult:
    return dataclasses.replace(result, **changes)


def texts_of(world: World, out: str, err: str) -> str:
    """Everything a run printed or wrote that is not the result record: stdout, stderr and the attempts file."""
    return out + err + (world.attempts_path.read_text("utf-8") if world.attempts_path.exists() else "")


def all_file_texts(folder: Path) -> str:
    return "".join(p.read_text("utf-8", errors="replace") for p in sorted(folder.rglob("*")) if p.is_file())


def write_attempts(world: World, *records: Mapping[str, Any], raw: str | None = None) -> None:
    text = raw if raw is not None else "".join(json.dumps(dict(r), sort_keys=True) + "\n" for r in records)
    world.attempts_path.write_text(text, encoding="utf-8")


def mark_line(sha: str = "b" * 64) -> dict[str, Any]:
    return {"kind": "mark", "utc": "2026-12-20T00:00:00Z", "sha256": sha}


def start_line() -> dict[str, Any]:
    return {"kind": "start", "utc": "2026-12-20T00:00:00Z", "study": "horizon-zf1"}
