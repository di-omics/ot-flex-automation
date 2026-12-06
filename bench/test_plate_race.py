"""Offline regression tests with synthetic input. No robot or model is contacted."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from bench import dye_calibration, plate_accuracy
from bench import plate_race as race


class PlateRaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.db = self.path / "race.sqlite"
        self.baseline = self.file("baseline.py", b"# synthetic fixture protocol\n")
        self.targets = {
            well: 2 ** (1 - int(well[1:])) if well[1:] != "12" else 0
            for well in dye_calibration.WELLS
        }
        self.receipt = {
            "status": "passed",
            "mode": "simulation",
            "protocol_sha256": race.digest(self.baseline.read_bytes()),
            "plate": {
                w: {"volume_ul": 80, "stock_fraction": v}
                for w, v in self.targets.items()
            },
        }
        self.sim = self.file("sim.json", race.encoded(self.receipt))
        self.policy = self.file(
            "policy.json", race.encoded(plate_accuracy.DEFAULT_POLICY)
        )
        self.set_cal()
        self.signals = self.file(
            "plate.csv",
            (
                "well,signal\n" + "".join(f"{w},{v}\n" for w, v in self.targets.items())
            ).encode(),
        )
        self.a, self.b = race.ARMS
        self.forecast_a = self.file("a.txt", b"private opus forecast")
        self.forecast_b = self.file("b.txt", b"private astra forecast")
        self.t = 0
        tick = patch.object(race, "now", self.now)
        tick.start()
        self.addCleanup(tick.stop)

    def file(self, name, data):
        path = self.path / name
        path.write_bytes(data)
        return path

    def set_cal(self, low=1 / 2048, high=1.25):
        standards = ["split,known_fraction,signal"]
        values = sorted(
            {low, high, 0, *[2**-i for i in range(11) if low <= 2**-i <= high]}
        )
        for split in ("fit", "holdout"):
            for x in values:
                standards.extend([f"{split},{x},{x}"] * 3)
        data = dye_calibration.freeze(
            ("\n".join(standards) + "\n").encode(), optics_id="test-optics"
        )
        self.calibration = self.file("calibration.json", race.encoded(data))

    def now(self):
        moment = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=self.t)
        return moment.isoformat(), self.t * 1_000_000_000, "test-boot"

    def cli(self, cmd, *args):
        return race.main([cmd, str(self.db), *map(str, args)])

    def init(self, cap=2, *extra):
        return self.cli(
            "init",
            "--protocol",
            self.baseline,
            "--simulation",
            self.sim,
            "--policy",
            self.policy,
            "--calibration",
            self.calibration,
            "--cap",
            cap,
            "--first-arm",
            self.a,
            "--opus-model-id",
            "opus-provider-id",
            "--astra-model-id",
            "astra-provider-id",
            "--opus-forecast",
            self.forecast_a,
            "--astra-forecast",
            self.forecast_b,
            *extra,
        )

    def attempt(self, arm, run_id, *extra):
        return self.cli("attempt", arm, "--run-id", run_id, *extra)

    def finish(self, arm, run_id, *extra):
        return self.cli("finish", arm, "--run-id", run_id, *extra)

    def test_fair_slots_snapshots_abort_retry_and_outcomes(self):
        self.init()
        original = self.baseline.read_bytes()
        self.baseline.write_text("# changed on disk")
        self.forecast_a.write_text("changed forecast on disk")
        first = self.cli("packet", self.path / "packet1")
        second = self.cli("packet", self.path / "packet2")
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual((self.path / "packet1/protocol.py").read_bytes(), original)
        self.assertNotIn("forecast", " ".join(first["sha256"]))
        with self.assertRaisesRegex(ValueError, "preceding"):
            self.cli("start", self.b)
        self.t = 10
        self.cli("start", self.a)
        self.t = 20
        self.assertEqual(
            self.cli("start", self.a)["slot_started_utc"],
            self.cli("report", "--arm", self.a)["arms"][0]["slot_started_utc"],
        )
        with self.assertRaisesRegex(ValueError, "exact common"):
            self.attempt(
                self.a, "run-1", "--protocol", self.baseline, "--simulation", self.sim
            )
        self.attempt(self.a, "run-1")
        self.assertEqual(self.attempt(self.a, "run-1")["number"], 1)
        self.assertIsNone(
            self.cli("report", "--arm", self.a)["arms"][0]["time_to_pass_seconds"]
        )
        with self.assertRaisesRegex(ValueError, "pending"):
            self.attempt(self.a, "premature")
        self.t = 30
        self.finish(self.a, "run-1", "--abort", "tip pickup failed")
        self.finish(self.a, "run-1", "--abort", "tip pickup failed")
        with self.assertRaisesRegex(ValueError, "frozen"):
            self.finish(self.a, "run-1", "--abort", "reworded")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.attempt(
                self.a,
                "run-2",
                "--protocol",
                self.baseline,
                "--simulation",
                self.sim,
                "--note",
                "revised",
            )
        revised = self.file(
            "revised-sim.json",
            race.encoded(
                {
                    **self.receipt,
                    "protocol_sha256": race.digest(self.baseline.read_bytes()),
                }
            ),
        )
        self.attempt(
            self.a,
            "run-2",
            "--protocol",
            self.baseline,
            "--simulation",
            revised,
            "--note",
            "revised mix",
        )
        with self.assertRaisesRegex(ValueError, "optics"):
            self.finish(
                self.a, "run-2", "--signals", self.signals, "--optics-id", "other"
            )
        self.t = 70
        self.finish(
            self.a, "run-2", "--signals", self.signals, "--optics-id", "test-optics"
        )
        self.assertEqual(
            self.finish(
                self.a, "run-2", "--signals", self.signals, "--optics-id", "test-optics"
            )["state"],
            "pass",
        )
        result = self.cli("report", "--arm", self.a)["arms"][0]
        self.assertEqual(
            (
                result["time_to_pass_seconds"],
                result["runs_to_pass"],
                result["runs_used"],
            ),
            (60, 2, 2),
        )
        self.assertEqual(result["attempts"][-1]["qc"]["quantified_wells"], 88)
        self.assertEqual(result["preregistered_forecast"], "private opus forecast")
        self.assertNotIn("private astra forecast", json.dumps(result))
        with self.assertRaisesRegex(ValueError, "blinded"):
            self.cli("report")
        self.t = 600
        self.cli("start", self.b)
        self.attempt(self.b, "run-3")
        self.t = 605
        self.finish(self.b, "run-3", "--abort", "jam")
        self.attempt(self.b, "run-4")
        self.t = 610
        self.finish(self.b, "run-4", "--abort", "second jam")
        with self.assertRaisesRegex(ValueError, "closed|Closed"):
            self.attempt(self.b, "run-5")
        other = self.cli("report")["arms"][1]
        self.assertEqual(other["status"], "cap_exhausted")
        self.assertIsNone(other["time_to_pass_seconds"])
        self.assertEqual(other["attempts"][-1]["elapsed_seconds"], 10)
        with race.ledger(self.db) as db:
            stored = db.execute(
                "SELECT raw,signals FROM attempt WHERE run_id='run-2'"
            ).fetchone()
            self.assertEqual(stored["signals"], self.signals.read_bytes())
            self.assertIn(b"stock_fraction,range_status", stored["raw"])

    def test_calibration_range_warning_and_failing_scored_plate(self):
        self.set_cal(low=1 / 16)
        manifest = self.init(1)
        self.assertEqual(
            manifest["calibration_capability"]["required_targets_outside_range"],
            [6, 7, 8, 9, 10, 11],
        )
        self.cli("start", self.a)
        self.attempt(self.a, "narrow")
        wrong = self.file("wrong.csv", b"incompatible-measured-evidence")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.finish(
                self.a,
                "narrow",
                "--signals",
                self.signals,
                "--measurements",
                wrong,
                "--optics-id",
                "test-optics",
            )
        result = self.finish(
            self.a, "narrow", "--signals", self.signals, "--optics-id", "test-optics"
        )
        self.assertEqual(result["state"], "fail")
        self.assertFalse(result["qc"]["full_curve_passed"])
        self.assertEqual(result["qc"]["quantified_wells"], 40)
        status = self.cli("report", "--arm", self.a)["arms"][0]
        self.assertIsNone(status["time_to_pass_seconds"])

    def test_narrow_objective_and_incomplete_receipt(self):
        reduced = {**plate_accuracy.DEFAULT_POLICY, "required_levels": [1, 2, 3]}
        self.policy.write_bytes(race.encoded(reduced))
        with self.assertRaisesRegex(ValueError, "Narrower"):
            self.init()
        del self.receipt["plate"]["H12"]
        self.sim.write_bytes(race.encoded(self.receipt))
        with self.assertRaisesRegex(ValueError, "96 wells"):
            self.init(1, "--objective", "columns 1-3")
        self.assertFalse(self.db.exists())

    def test_inside_range_observations_cannot_mask_out_of_range_target(self):
        low = 1.05 / 1024
        self.set_cal(low=low)
        self.init(1)
        self.signals.write_text(
            "well,signal\n"
            + "".join(
                f"{w},{low if w[1:] == '11' else value}\n"
                for w, value in self.targets.items()
            )
        )
        self.cli("start", self.a)
        self.attempt(self.a, "edge")
        trial = self.finish(
            self.a, "edge", "--signals", self.signals, "--optics-id", "test-optics"
        )
        self.assertTrue(trial["qc"]["measurement_gate_passed"])
        self.assertTrue(trial["qc"]["measurement_full_curve_passed"])
        self.assertFalse(trial["qc"]["passed"])
        self.assertFalse(trial["qc"]["full_curve_passed"])
        self.assertEqual(trial["state"], "fail")


if __name__ == "__main__":
    unittest.main()
