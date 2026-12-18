"""Wiring of the horizon-f1 run command (rules 1, 2, 4, 5, 6, 7, 8)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import numpy as np

from horizon.f1 import data, describe, gate, lock, pipeline, report, store, tapecheck

__all__ = [
    "ATTEMPTS_FILE",
    "IDENTITY_FILE",
    "bind_work",
    "btc_range_subsets",
    "checkpoint_io",
    "clock_totals",
    "execute",
    "fee_totals",
    "move10_totals",
    "work_identity",
]

IDENTITY_FILE = "identity.json"
ATTEMPTS_FILE = "attempts.jsonl"  # written by run.cmd_run before the pipeline is entered
FEE_CLASS_NAMES = ("no_tfee", "tfee_zero", "tfee_positive")  # describe.FEE_CLASSES in order


def _sha_json(obj: object) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def work_identity(
    expect: Mapping[str, str],
    gap_lines: list[dict],
    manifest: dict | None,
    draws: int,
    span: Sequence[dt.date],
    judged: Sequence[dt.date],
) -> dict:
    """R1.13: what a work folder belongs to. The code (lock.lock_digest() and lock.spec_digest()), the data (the
    sha256 of every file the run reads, the gap lines, the manifest) and the settings. JSON values only."""
    return {
        "lock_digest": lock.lock_digest(),
        "spec_digest": lock.spec_digest(),
        "files_sha256": _sha_json(sorted([name, sha] for name, sha in expect.items())),
        "gaps_sha256": _sha_json(gap_lines),
        "manifest_sha256": None if manifest is None else _sha_json(manifest),
        "draws": int(draws),
        "span": [d.isoformat() for d in span],
        "judged": [d.isoformat() for d in judged],
    }


def bind_work(work: Path, identity: Mapping[str, object]) -> None:
    """R1.13: a work folder serves one code digest on one tape. The first start writes work/IDENTITY_FILE (the
    folder may hold nothing but ATTEMPTS_FILE and the temporary identity file a crash can leave, otherwise
    GuardError). Every later start compares: a stored
    identity that differs in any key, or cannot be read, is a GuardError that names the keys and no value."""
    work_path = Path(work)
    work_path.mkdir(parents=True, exist_ok=True)
    path = work_path / IDENTITY_FILE
    wanted = json.loads(json.dumps(dict(identity)))
    if path.exists():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            raise data.GuardError("the identity of the work folder cannot be read") from None
        if not isinstance(stored, dict):
            raise data.GuardError("the identity of the work folder cannot be read")
        keys = set(stored) | set(wanted)
        differing = sorted(k for k in keys if k not in stored or k not in wanted or stored[k] != wanted[k])
        if differing:
            raise data.GuardError(f"the work folder belongs to another run, differing: {', '.join(differing)}")
        return
    tmp_path = work_path / f".tmp_{IDENTITY_FILE}"
    if any(entry.name not in (ATTEMPTS_FILE, tmp_path.name) for entry in work_path.iterdir()):
        raise data.GuardError("the work folder holds files and no identity")
    tmp_path.write_text(json.dumps(wanted, sort_keys=True), encoding="utf-8")
    tmp_path.replace(path)


def move10_totals(notes: Mapping[str, Mapping[str, dict]], days: Sequence[dt.date]) -> dict:
    """R8.7 over the given days (the judged days): {coin: {"usable": {"mean", "n"}, "other": {"mean", "n"}}} from
    the sums and counts of the day notes ("move10"), NaN mean when n is 0. A day missing from notes adds nothing."""
    result: dict[str, dict[str, dict[str, float | int]]] = {}
    for coin in lock.COINS:
        coin_result: dict[str, dict[str, float | int]] = {}
        for group in ("usable", "other"):
            total, n = 0.0, 0
            for d in days:
                part = notes.get(d.isoformat(), {}).get(coin, {}).get("move10", {}).get(group)
                if part is not None:
                    total += float(part["sum"])
                    n += int(part["n"])
            coin_result[group] = {"mean": float(total / n) if n > 0 else float("nan"), "n": n}
        result[coin] = coin_result
    return result


def fee_totals(fee_dir: Path, days: Sequence[dt.date]) -> dict:
    """R8.10 over the given days (the judged days), from the moves the ingest stored per day and coin
    (fee_dir/<day>_<coin>.npz, arrays c0, c1, c2 = describe.FEE_CLASSES): {coin: {name: {"mean", "median", "n"}}}
    for name in FEE_CLASS_NAMES, the days joined in date order, NaN mean and median when n is 0."""
    result: dict[str, dict[str, dict[str, float | int]]] = {}
    for coin in lock.COINS:
        parts: list[list[np.ndarray]] = [[] for _ in FEE_CLASS_NAMES]
        for d in days:
            with np.load(Path(fee_dir) / f"{d.isoformat()}_{coin}.npz") as f:
                for i in range(len(FEE_CLASS_NAMES)):
                    parts[i].append(np.asarray(f[f"c{i}"], dtype=np.float64))
        coin_result: dict[str, dict[str, float | int]] = {}
        for i, name in enumerate(FEE_CLASS_NAMES):
            moves = np.concatenate(parts[i]) if parts[i] else np.empty(0, dtype=np.float64)
            n = len(moves)
            coin_result[name] = {
                "mean": float(np.mean(moves)) if n > 0 else float("nan"),
                "median": float(np.median(moves)) if n > 0 else float("nan"),
                "n": n,
            }
        result[coin] = coin_result
    return result


def checkpoint_io(
    folder: Path,
) -> tuple[Callable[[str], list[float] | None], Callable[[str, list[float]], None]]:
    """(load, save) for pipeline.fit_all, backed by one small JSON file per key in `folder` (created when missing).
    The file of a key is folder / (key.replace("/", "_") + ".json") and holds the list of floats (json.dumps with
    allow_nan=True). save writes to a temporary name in the folder and renames it (never a partly written file).
    load returns None when the file does not exist.
    """
    target_dir = Path(folder)
    target_dir.mkdir(parents=True, exist_ok=True)

    def load(key: str) -> list[float] | None:
        file_path = target_dir / (key.replace("/", "_") + ".json")
        if not file_path.is_file():
            return None
        with open(file_path, encoding="utf-8") as f:
            data_list = json.load(f)
        return [float(x) for x in data_list]

    def save(key: str, numbers: list[float]) -> None:
        target_dir.mkdir(parents=True, exist_ok=True)
        file_path = target_dir / (key.replace("/", "_") + ".json")
        tmp_path = target_dir / f".tmp_{file_path.name}"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump([float(x) for x in numbers], f, allow_nan=True)
            tmp_path.replace(file_path)
        except BaseException:
            if tmp_path.exists():
                tmp_path.unlink()
            raise

    return load, save


def btc_range_subsets(
    notes: Mapping[str, Mapping[str, dict]],
    md: Sequence[dt.date],
) -> tuple[np.ndarray, np.ndarray, float]:
    """R8.4: report.split_by_median over [notes[d.isoformat()]["BTC"]["range_bps"] for d in md] (None where a day
    has none).
    """
    values: list[float | None] = []
    for d in md:
        iso = d.isoformat()
        val: float | None = None
        if iso in notes:
            day_notes = notes[iso]
            if "BTC" in day_notes:
                btc_notes = day_notes["BTC"]
                if "range_bps" in btc_notes:
                    raw_val = btc_notes["range_bps"]
                    if raw_val is not None:
                        val = float(raw_val)
        values.append(val)
    return report.split_by_median(values)


def clock_totals(
    notes: Mapping[str, Mapping[str, dict]],
    days: Sequence[dt.date],
) -> dict:
    """R8.9 over the given days (the 28 judged days): for each coin of lock.COINS and each group of ("all", "mark",
    "rest", "h21", "not_h21"), and for "weekend" and "weekday" (the "all" group of the days whose date.weekday()
    is 5 or 6, and of the others): {"spread_mean": spread_sum / spread_n, "move_mean": move_sum / move_n,
    "spread_n": n, "move_n": n} with the sums added over the days, NaN means when n is 0. A day missing from notes
    contributes nothing. Result {coin: {group: {...}}}.
    """
    clock_groups = ("all", "mark", "rest", "h21", "not_h21")
    all_groups = ("all", "mark", "rest", "h21", "not_h21", "weekend", "weekday")

    result: dict[str, dict[str, dict[str, float | int]]] = {}
    for coin in lock.COINS:
        sums: dict[str, dict[str, float | int]] = {
            g: {"spread_sum": 0.0, "spread_n": 0, "move_sum": 0.0, "move_n": 0} for g in all_groups
        }
        for d in days:
            iso = d.isoformat()
            if iso not in notes:
                continue
            day_notes = notes[iso]
            if coin not in day_notes:
                continue
            coin_notes = day_notes[coin]
            if "clock" not in coin_notes:
                continue
            clock_data = coin_notes["clock"]

            for g in clock_groups:
                if g in clock_data:
                    c_g = clock_data[g]
                    sums[g]["spread_sum"] += float(c_g["spread_sum"])
                    sums[g]["spread_n"] += int(c_g["spread_n"])
                    sums[g]["move_sum"] += float(c_g["move_sum"])
                    sums[g]["move_n"] += int(c_g["move_n"])

            if "all" in clock_data:
                c_all = clock_data["all"]
                day_group = "weekend" if d.weekday() in (5, 6) else "weekday"
                sums[day_group]["spread_sum"] += float(c_all["spread_sum"])
                sums[day_group]["spread_n"] += int(c_all["spread_n"])
                sums[day_group]["move_sum"] += float(c_all["move_sum"])
                sums[day_group]["move_n"] += int(c_all["move_n"])

        coin_result: dict[str, dict[str, float | int]] = {}
        for g in all_groups:
            s_sum = float(sums[g]["spread_sum"])
            s_n = int(sums[g]["spread_n"])
            m_sum = float(sums[g]["move_sum"])
            m_n = int(sums[g]["move_n"])
            coin_result[g] = {
                "spread_mean": float(s_sum / s_n) if s_n > 0 else float("nan"),
                "move_mean": float(m_sum / m_n) if m_n > 0 else float("nan"),
                "spread_n": s_n,
                "move_n": m_n,
            }
        result[coin] = coin_result

    return result


def execute(
    tape: Path,
    expect: Mapping[str, str],
    gap_lines: list[dict],
    work: Path,
    *,
    draws: int = lock.FIT_NULL_DRAWS,
    manifest: dict | None = None,
    span: Sequence[dt.date] | None = None,
    judged: Sequence[dt.date] | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[dict, dict[int, pipeline.HorizonFits]]:
    """Runs the horizon-f1 pipeline on the tape."""
    tape_path = Path(tape)
    work_path = Path(work)
    span_dates = data.span_dates() if span is None else tuple(span)
    judged_dates = gate.judged_days() if judged is None else tuple(judged)

    marker = work_path / "ingest.done"
    notes_path = work_path / "notes.json"

    bind_work(work_path, work_identity(expect, gap_lines, manifest, draws, span_dates, judged_dates))

    if not marker.exists():
        # R1.13: an ingest that did not reach its marker is done again from the first day, on a clean folder
        for name in ("features", "fee", "null"):
            if (work_path / name).exists():
                shutil.rmtree(work_path / name)
        notes_path.unlink(missing_ok=True)

        if progress is not None:
            progress("ingest")
        log = data.ReadLog()
        notes: dict[str, dict] = {}

        fee_dir = work_path / "fee"
        fee_dir.mkdir(parents=True, exist_ok=True)

        def hook(grids: store.DayGrids, feats: Mapping[str, object]) -> None:
            n, moves = describe.day_notes(grids, feats)
            notes[grids.day.isoformat()] = n
            for coin in lock.COINS:
                np.savez(
                    fee_dir / f"{grids.day.isoformat()}_{coin}.npz",
                    c0=moves[coin][0],
                    c1=moves[coin][1],
                    c2=moves[coin][2],
                )

        store.ingest(
            tape_path,
            expect,
            gap_lines,
            work_path,
            log,
            on_day=hook,
            days=list(span_dates),
        )

        if progress is not None:
            progress("rows")

        if manifest is not None:
            tapecheck.check_rows(manifest, log.files, log.truncated)

        read = {
            "counts": dict(log.counts),
            "truncated": list(log.truncated),
            "files": len(log.files),
        }

        work_path.mkdir(parents=True, exist_ok=True)
        tmp_notes_path = work_path / f".tmp_{notes_path.name}"
        with open(tmp_notes_path, "w", encoding="utf-8") as f:
            json.dump({"notes": notes, "read": read}, f, allow_nan=True)
        tmp_notes_path.replace(notes_path)

        marker.write_text("")
    else:
        with open(notes_path, encoding="utf-8") as f:
            saved_data = json.load(f)
        notes = saved_data["notes"]
        read = saved_data["read"]

    if progress is not None:
        progress("kept")

    provider = store.make_provider(work_path)
    kept = gate.kept_training_days(provider, span_dates)

    if progress is not None:
        progress("fits")

    load_fn, save_fn = checkpoint_io(work_path / "null")
    fits = pipeline.fit_all(
        provider,
        kept,
        draws=draws,
        days=list(judged_dates),
        load=load_fn,
        save=save_fn,
    )

    if progress is not None:
        progress("trades")

    def decisions(d: dt.date, c: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return store.load_decisions(work_path, d, c)

    # the simulations of a killed trades stage are not continued (a CoinState lives across the days), so a sims
    # folder left behind is freed and the trades stage starts empty
    sims_dir = work_path / "sims"
    if sims_dir.exists():
        shutil.rmtree(sims_dir)

    real = {h: fits[h].real for h in lock.HORIZONS_S}
    sims = pipeline.simulate_all(
        real,
        decisions,
        store.trade_grids(tape_path, expect, data.ReadLog(), days=list(judged_dates)),
        store_dir=sims_dir,
    )

    if progress is not None:
        progress("assemble")

    md = pipeline.model_days(kept, list(judged_dates))
    usable_counts = {(d, coin): int(notes[d.isoformat()][coin]["usable"]) for d in md for coin in lock.COINS}
    res = pipeline.assemble(fits, sims, kept, usable_counts, days=list(judged_dates))

    res["notes"] = notes
    res["read"] = read
    res["draws"] = int(draws)
    res["clock"] = clock_totals(notes, list(judged_dates))
    res["move10"] = move10_totals(notes, list(judged_dates))
    res["fee_delay"] = fee_totals(work_path / "fee", [d for d in judged_dates if d in span_dates])
    res["forecast_scale"] = pipeline.forecast_scale({h: hf.real for h, hf in fits.items()}, decisions)

    above, below, med = btc_range_subsets(notes, md)
    for tid in lock.TRIAL_IDS:
        table = report.build_table(sims[tid], md)
        res["subsets"][tid]["btc_range_above"] = report.summary(report.select_days(table, above), above)
        res["subsets"][tid]["btc_range_below"] = report.summary(report.select_days(table, below), below)

    res["btc_range_median"] = float(med)

    return res, fits
