"""Offline, operator-owned ledger for the two independent Flex dye-plate slots."""

import argparse
import csv
import io
import json
import math
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

if __package__:
    from . import dye_calibration, plate_accuracy
else:
    import dye_calibration
    import plate_accuracy


ARMS = ("opus-5.5", "astra-6.2")
LEVELS = list(range(1, 12))
RULES = {
    "reinforcement_learning": False,
    "forecasts": "Collect both private, public-data-only forecasts before disclosing the common calibration or any wet data.",
    "first_attempt": "Run the unchanged common protocol before model-directed edits.",
    "retry": "Use only this arm's observations. Record an explanation and a verified simulation for protocol changes.",
    "clock": "Start when the bench is available for the contiguous slot, before preparation. Finish when measured QC is available.",
    "interpretation": "First-attempt timing measures the shared procedure and operator. It cannot establish a model speed advantage.",
}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def encoded(value):
    return (
        json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode()


def digest(data):
    return sha256(data).hexdigest()


def now():
    if sys.platform == "darwin":
        clock = time.CLOCK_MONOTONIC_RAW
        boot = subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True
        ).strip()
    elif sys.platform.startswith("linux"):
        clock = time.CLOCK_BOOTTIME
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    else:
        raise ValueError("This physical timing ledger supports macOS and Linux.")
    # Both platform clocks include sleep during a long physical slot.
    return datetime.now(timezone.utc).isoformat(), time.clock_gettime_ns(clock), boot


def elapsed(arm, moment):
    utc, tick, boot = moment
    if boot == arm["boot"]:
        seconds = (tick - arm["tick"]) / 1e9
        source = "monotonic"
    else:
        seconds = (
            datetime.fromisoformat(utc) - datetime.fromisoformat(arm["started"])
        ).total_seconds()
        source = "UTC after reboot"
    check(seconds >= 0, "Clock moved before slot start. Check the host clock.")
    return seconds, source


def verified(protocol, simulation):
    receipt = json.loads(simulation)
    check(
        isinstance(receipt, dict)
        and receipt.get("mode") == "simulation"
        and receipt.get("status") == "passed",
        "Expected a passed simulation receipt from verify_food_dye.py.",
    )
    check(
        receipt.get("protocol_sha256") == digest(protocol),
        "Simulation protocol hash mismatch.",
    )
    expected = {
        f"{r}{c}": (2 ** (1 - c) if c <= 11 else 0)
        for r in "ABCDEFGH"
        for c in range(1, 13)
    }
    plate = receipt.get("plate")
    check(
        isinstance(plate, dict) and plate.keys() == expected.keys(),
        "Simulation must cover all 96 wells.",
    )
    for well, fraction in expected.items():
        measurement = plate[well]
        check(
            isinstance(measurement, dict)
            and measurement.get("volume_ul") == 80
            and measurement.get("stock_fraction") == fraction,
            f"Simulation misses the target at {well}.",
        )


def validate_calibration(data, policy):
    model = json.loads(data)
    check(
        isinstance(model, dict) and model.get("schema") == dye_calibration.SCHEMA,
        "Supply a calibration created by dye_calibration.py freeze.",
    )
    fingerprint = {k: v for k, v in model.items() if k != "calibration_id"}
    check(
        model.get("calibration_id") == digest(dye_calibration.json_bytes(fingerprint)),
        "Calibration fingerprint mismatch.",
    )
    low, high = model["range"]
    check(0 < low < high and math.isfinite(high), "Invalid calibration range.")
    outside_all = [c for c in LEVELS if not low <= 2 ** (1 - c) <= high]
    outside = sorted(set(outside_all).intersection(policy["required_levels"]))
    check(
        model["qc_limits"]["blank_limit"] <= policy["blank_abs_max"],
        "Calibration blank limit is too loose for the preregistered blank criterion.",
    )
    return {
        "range": [low, high],
        "required_targets_outside_range": outside,
        "all_targets_outside_range": outside_all,
        "warning": "Some required targets fall outside the calibrated range."
        if outside
        else None,
    }


def read_forecast(path):
    text = path.read_bytes()
    check(
        text.decode("utf-8").strip(),
        "Each model must supply a nonempty UTF-8 pre-bench forecast.",
    )
    return text


SCHEMA = """
CREATE TABLE common (protocol BLOB NOT NULL, simulation BLOB NOT NULL, policy BLOB NOT NULL, calibration BLOB NOT NULL,
                     manifest BLOB NOT NULL);
CREATE TABLE arm (name TEXT PRIMARY KEY, slot INTEGER UNIQUE, started TEXT, tick INTEGER, boot TEXT,
                  forecast BLOB, status TEXT NOT NULL DEFAULT 'waiting');
CREATE TABLE attempt (run_id TEXT PRIMARY KEY, arm TEXT NOT NULL REFERENCES arm(name), number INTEGER NOT NULL,
                      started TEXT NOT NULL, start_seconds REAL NOT NULL, protocol BLOB NOT NULL,
                      simulation BLOB NOT NULL, start_note TEXT NOT NULL, state TEXT NOT NULL,
                      finished TEXT, seconds REAL, clock_source TEXT, raw BLOB, signals BLOB, score BLOB, finish_note TEXT,
                      UNIQUE(arm,number));
"""


@contextmanager
def ledger(path):
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=15)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        with db:
            yield db


def init(a):
    check(a.cap > 0, "Cap must be positive.")
    check(
        a.common_setup_seconds is None
        or math.isfinite(a.common_setup_seconds)
        and a.common_setup_seconds >= 0,
        "Common setup time must be nonnegative and finite.",
    )
    models = {ARMS[0]: a.opus_model_id.strip(), ARMS[1]: a.astra_model_id.strip()}
    check(
        all(models.values()) and len(set(models.values())) == 2,
        "Provide distinct, exact provider model IDs.",
    )
    protocol, simulation, policy = (
        p.read_bytes() for p in (a.protocol, a.simulation, a.policy)
    )
    forecasts = {
        ARMS[0]: read_forecast(a.opus_forecast),
        ARMS[1]: read_forecast(a.astra_forecast),
    }
    calibration = a.calibration.read_bytes()
    verified(protocol, simulation)
    normalized = plate_accuracy.validate_policy(json.loads(policy))
    capability = validate_calibration(calibration, normalized)
    full = sorted(normalized["required_levels"]) == LEVELS
    check(
        full or (a.objective and a.objective.strip()),
        "Narrower QC requires --objective with its calibrated scope.",
    )
    first = a.first_arm or secrets.choice(ARMS)
    order = [first, next(name for name in ARMS if name != first)]
    manifest = {
        "version": 1,
        "preregistered_utc": datetime.now(timezone.utc).isoformat(),
        "objective": (
            a.objective or "11-point twofold food-dye dilution plus water blank"
        ).strip(),
        "full_11_point_gate": full,
        "cap_per_arm": a.cap,
        "model_ids": models,
        "slot_order": order,
        "calibration_capability": capability,
        "common_setup_seconds": a.common_setup_seconds,
        "sha256": {
            "protocol.py": digest(protocol),
            "simulation.json": digest(simulation),
            "policy.json": digest(policy),
            "calibration.json": digest(calibration),
        },
        "scorer_sha256": digest(Path(plate_accuracy.__file__).read_bytes()),
        "calibrator_sha256": digest(Path(dye_calibration.__file__).read_bytes()),
        "rules": RULES,
    }
    # Publish the populated database atomically, refusing to replace an existing race.
    with tempfile.NamedTemporaryFile(dir=a.db.parent, prefix=".plate-race-") as tmp:
        with closing(sqlite3.connect(tmp.name)) as db:
            db.executescript(SCHEMA)
            with db:
                db.execute(
                    "INSERT INTO common VALUES(?,?,?,?,?)",
                    (protocol, simulation, policy, calibration, encoded(manifest)),
                )
                db.executemany(
                    "INSERT INTO arm(name,slot,forecast) VALUES(?,?,?)",
                    [(arm, i, forecasts[arm]) for i, arm in enumerate(order, 1)],
                )
        os.link(tmp.name, a.db)
    return manifest


def packet(a, common):
    files = {
        "protocol.py": common["protocol"],
        "simulation.json": common["simulation"],
        "policy.json": common["policy"],
        "calibration.json": common["calibration"],
        "manifest.json": common["manifest"],
    }
    if a.out.exists():
        check(
            a.out.is_dir()
            and {x.name for x in a.out.iterdir()} == files.keys()
            and all((a.out / n).read_bytes() == data for n, data in files.items()),
            "Packet destination exists with different contents.",
        )
    else:
        with tempfile.TemporaryDirectory(dir=a.out.parent) as staging:
            folder = Path(staging) / "packet"
            folder.mkdir(mode=0o700)
            for name, data in files.items():
                (folder / name).write_bytes(data)
            folder.rename(a.out)
    return {"packet": str(a.out), "sha256": {n: digest(b) for n, b in files.items()}}


def start(a, db, arm):
    if not arm["started"]:
        outstanding = db.execute(
            "SELECT name FROM arm WHERE slot < ? AND status IN ('active','waiting')",
            (arm["slot"],),
        ).fetchone()
        check(not outstanding, "The preceding arm still owns its contiguous slot.")
        utc, tick, boot = now()
        db.execute(
            "UPDATE arm SET started=?, tick=?, boot=?, status='active' WHERE name=?",
            (utc, tick, boot, a.arm),
        )
    else:
        utc = arm["started"]
    return {
        "arm": a.arm,
        "slot_started_utc": utc,
        "forecast_sha256": digest(arm["forecast"]),
    }


def attempt(a, db, arm, common):
    check(bool(a.run_id.strip()), "The physical run ID cannot be blank.")
    check(
        bool(a.protocol) == bool(a.simulation),
        "Supply both --protocol and --simulation for a revision.",
    )
    protocol, simulation = (
        (a.protocol.read_bytes(), a.simulation.read_bytes())
        if a.protocol
        else (common["protocol"], common["simulation"])
    )
    previous = db.execute(
        "SELECT * FROM attempt WHERE run_id=?", (a.run_id,)
    ).fetchone()
    if previous:
        check(
            (
                previous["arm"],
                previous["protocol"],
                previous["simulation"],
                previous["start_note"],
            )
            == (a.arm, protocol, simulation, a.note),
            "Run ID already registered with different inputs.",
        )
        return {
            "arm": a.arm,
            "run_id": a.run_id,
            "number": previous["number"],
            "state": previous["state"],
        }
    check(
        arm["status"] == "active",
        "Start this arm's available bench slot first. Closed slots cannot reopen.",
    )
    history = db.execute(
        "SELECT state FROM attempt WHERE arm=? ORDER BY number", (a.arm,)
    ).fetchall()
    check(
        not history or history[-1]["state"] != "pending",
        "Finish the pending attempt before another physical start.",
    )
    if not history:
        check(
            protocol == common["protocol"] and simulation == common["simulation"],
            "First physical attempt requires the exact common starting packet.",
        )
    elif protocol != common["protocol"] or simulation != common["simulation"]:
        check(a.note.strip(), "Record the reason for revised retry inputs with --note.")
        verified(protocol, simulation)
    moment = now()
    seconds, _ = elapsed(arm, moment)
    number = len(history) + 1
    db.execute(
        "INSERT INTO attempt(run_id,arm,number,started,start_seconds,protocol,simulation,start_note,state) "
        "VALUES(?,?,?,?,?,?,?,?, 'pending')",
        (a.run_id, a.arm, number, moment[0], seconds, protocol, simulation, a.note),
    )
    return {"arm": a.arm, "run_id": a.run_id, "number": number, "state": "pending"}


def finish(a, db, arm, common, manifest):
    row = db.execute(
        "SELECT * FROM attempt WHERE arm=? AND run_id=?", (a.arm, a.run_id)
    ).fetchone()
    check(row, "This arm has no physical start with that run ID.")
    signals = a.signals.read_bytes() if a.signals else None
    supplied = a.measurements.read_bytes() if a.measurements else None
    check(
        signals is not None or supplied is None and a.optics_id is None,
        "Supply --signals for a measurement, or just the abort reason.",
    )
    if signals is not None:
        check(
            a.optics_id == json.loads(common["calibration"])["optics_id"],
            "Measurement optics ID must match the common calibration.",
        )
    note = a.abort if a.abort is not None else a.note
    check(signals is not None or note.strip(), "Record the reason for aborting.")
    if row["state"] != "pending":
        check(
            (supplied is None or supplied == row["raw"])
            and signals == row["signals"]
            and note == row["finish_note"],
            "Final evidence and outcome are already frozen.",
        )
        return attempt_result(row)
    raw = None
    score = None
    outcome = "aborted"
    if signals is not None:
        check(
            manifest["scorer_sha256"]
            == digest(Path(plate_accuracy.__file__).read_bytes()),
            "The QC implementation changed after initialization. Restore the frozen scorer.",
        )
        check(
            manifest["calibrator_sha256"]
            == digest(Path(dye_calibration.__file__).read_bytes()),
            "The calibration implementation changed after initialization. Restore the frozen calibrator.",
        )
        observations = dye_calibration.measure(
            json.loads(common["calibration"]), signals, a.optics_id
        )
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(plate_accuracy.FIELDS)
        writer.writerows(observations)
        raw = stream.getvalue().encode()
        check(
            supplied is None or supplied == raw,
            "Optional measured CSV differs from the frozen calibration output.",
        )
        # Read and score the exact evidence bytes saved in this transaction.
        with tempfile.NamedTemporaryFile(suffix=".csv") as copy:
            copy.write(raw)
            copy.flush()
            score = plate_accuracy.evaluate(
                Path(copy.name), json.loads(common["policy"])
            )
        # A noisy measurement can land just inside an analytical boundary even
        # when the known target is outside it. Keep its observed metrics, and
        # qualify the official gate against the frozen calibration's range.
        coverage = manifest["calibration_capability"]
        score["measurement_gate_passed"] = score["passed"]
        score["measurement_full_curve_passed"] = score["full_curve_passed"]
        score["passed"] = (
            score["passed"] and not coverage["required_targets_outside_range"]
        )
        score["full_curve_passed"] = (
            score["full_curve_passed"] and not coverage["all_targets_outside_range"]
        )
        score["calibration_capability"] = coverage
        outcome = "pass" if score["passed"] else "fail"
    moment = now()
    seconds, clock_source = elapsed(arm, moment)
    check(
        seconds >= row["start_seconds"],
        "Finish time precedes physical start. Check the host clock.",
    )
    db.execute(
        "UPDATE attempt SET state=?, finished=?, seconds=?, clock_source=?, raw=?, signals=?, score=?, finish_note=? "
        "WHERE run_id=?",
        (
            outcome,
            moment[0],
            seconds,
            clock_source,
            raw,
            signals,
            encoded(score) if score is not None else None,
            note,
            a.run_id,
        ),
    )
    if outcome == "pass" or row["number"] >= manifest["cap_per_arm"]:
        status = "passed" if outcome == "pass" else "cap_exhausted"
        db.execute("UPDATE arm SET status=? WHERE name=?", (status, a.arm))
    return attempt_result(
        db.execute("SELECT * FROM attempt WHERE run_id=?", (a.run_id,)).fetchone()
    )


def attempt_result(row):
    return {
        "run_id": row["run_id"],
        "number": row["number"],
        "state": row["state"],
        "physical_started_utc": row["started"],
        "start_seconds": row["start_seconds"],
        "qc_or_abort_utc": row["finished"],
        "elapsed_seconds": row["seconds"],
        "clock_source": row["clock_source"],
        "protocol_sha256": digest(row["protocol"]),
        "simulation_sha256": digest(row["simulation"]),
        "measurements_sha256": digest(row["raw"]) if row["raw"] is not None else None,
        "signals_sha256": digest(row["signals"])
        if row["signals"] is not None
        else None,
        "qc": json.loads(row["score"]) if row["score"] else None,
        "start_note": row["start_note"],
        "finish_note": row["finish_note"],
    }


def report(a, db, manifest):
    arms = db.execute("SELECT * FROM arm ORDER BY slot").fetchall()
    if not a.arm:
        check(
            all(row["status"] in ("passed", "cap_exhausted") for row in arms),
            "Combined results are blinded until both slots close. Use --arm for that arm's private history.",
        )
    results = []
    for arm in arms:
        if a.arm and arm["name"] != a.arm:
            continue
        history = [
            attempt_result(row)
            for row in db.execute(
                "SELECT * FROM attempt WHERE arm=? ORDER BY number", (arm["name"],)
            )
        ]
        passed = next((r for r in history if r["state"] == "pass"), None)
        measured = any(r["qc"] is not None for r in history)
        results.append(
            {
                "arm": arm["name"],
                "provider_model_id": manifest["model_ids"][arm["name"]],
                "status": arm["status"],
                "slot_started_utc": arm["started"],
                "runs_used": len(history),
                "preregistered_forecast": arm["forecast"].decode()
                if measured
                else None,
                "forecast_sha256": digest(arm["forecast"]) if arm["forecast"] else None,
                "time_to_pass_seconds": passed["elapsed_seconds"] if passed else None,
                "runs_to_pass": passed["number"] if passed else None,
                "attempts": history,
            }
        )
    return {
        "objective": manifest["objective"],
        "full_11_point_gate": manifest["full_11_point_gate"],
        "cap_per_arm": manifest["cap_per_arm"],
        "common_setup_seconds": manifest["common_setup_seconds"],
        "calibration_sha256": manifest["sha256"]["calibration.json"],
        "calibration_capability": manifest["calibration_capability"],
        "interpretation": manifest["rules"]["interpretation"],
        "arms": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, with_arm=False):
        sub = commands.add_parser(name)
        sub.add_argument("db", type=Path)
        if with_arm:
            sub.add_argument("arm", choices=ARMS)
        return sub

    setup = command("init")
    for flag in ("protocol", "simulation", "policy", "calibration"):
        setup.add_argument("--" + flag, type=Path, required=True)
    setup.add_argument("--cap", type=int, required=True)
    setup.add_argument("--opus-model-id", required=True)
    setup.add_argument("--astra-model-id", required=True)
    setup.add_argument("--opus-forecast", required=True, type=Path)
    setup.add_argument("--astra-forecast", required=True, type=Path)
    setup.add_argument("--first-arm", choices=ARMS)
    setup.add_argument("--objective")
    setup.add_argument("--common-setup-seconds", type=float)
    command("packet").add_argument("out", type=Path)
    command("start", True)
    register = command("attempt", True)
    register.add_argument("--run-id", required=True)
    register.add_argument("--protocol", type=Path)
    register.add_argument("--simulation", type=Path)
    register.add_argument("--note", default="")
    close = command("finish", True)
    close.add_argument("--run-id", required=True)
    source = close.add_mutually_exclusive_group(required=True)
    source.add_argument("--signals", type=Path)
    source.add_argument("--abort")
    close.add_argument("--measurements", type=Path)
    close.add_argument("--optics-id")
    close.add_argument("--note", default="")
    command("report").add_argument("--arm", choices=ARMS)
    a = parser.parse_args(argv)
    if a.command == "init":
        return init(a)
    with ledger(a.db) as db:
        common = db.execute("SELECT * FROM common").fetchone()
        manifest = json.loads(common["manifest"])
        if a.command == "packet":
            return packet(a, common)
        if a.command == "report":
            return report(a, db, manifest)
        arm = db.execute("SELECT * FROM arm WHERE name=?", (a.arm,)).fetchone()
        if a.command == "start":
            return start(a, db, arm)
        if a.command == "attempt":
            return attempt(a, db, arm, common)
        return finish(a, db, arm, common, manifest)


if __name__ == "__main__":
    try:
        print(encoded(main()).decode(), end="")
    except (
        ValueError,
        KeyError,
        TypeError,
        csv.Error,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(str(error))
