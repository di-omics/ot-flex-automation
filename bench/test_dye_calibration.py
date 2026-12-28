"""Offline calibration regressions using constructed signals, independent of the robot."""

import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bench import dye_calibration as cal
from bench import plate_accuracy


def standards(*, direction=1, offset=0.1, biased=None, blank_shift=0, nonlinear=False):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(("split", "known_fraction", "signal", "preparation_id"))
    for split in ("fit", "holdout"):
        for x in [0] + [2**-n for n in range(11, -1, -1)] + [1.25]:
            for replicate in range(3 if x == 0 else 2):
                y = offset + direction * (x**2 if nonlinear else x)
                if split == "holdout" and x == biased:
                    y += 0.2 * x
                if split == "holdout" and x == 0:
                    y += blank_shift
                writer.writerow((split, x, y, f"{split}-{replicate}"))
    return out.getvalue().encode()


def signals(y):
    return ("well,signal\n" + "".join(f"{w},{y(w)}\n" for w in cal.WELLS)).encode()


class CalibrationTests(unittest.TestCase):
    def test_cli_calibration_to_blinded_scorer(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            standards_csv, raw, frozen, measured, evidence = [
                folder / name
                for name in ("std.csv", "signals.csv", "cal.json", "measured.csv", "evidence.json")
            ]
            standards_csv.write_bytes(standards())
            raw.write_bytes(signals(lambda w: 0.1 + (2 ** (1 - int(w[1:])) if int(w[1:]) <= 11 else 0)))
            runner = [sys.executable, cal.__file__]
            subprocess.run([*runner, "fit", standards_csv, "--output", frozen], check=True)
            subprocess.run(
                [*runner, "measure", frozen, raw, "--output", measured, "--evidence", evidence],
                check=True,
            )
            self.assertTrue(plate_accuracy.evaluate(measured, plate_accuracy.DEFAULT_POLICY)["passed"])
            self.assertEqual(
                json.loads(evidence.read_bytes())["measurement_sha256"],
                cal.digest(measured.read_bytes()),
            )

    def test_recovery_and_signed_blank_with_guard_standards(self):
        model = cal.freeze(standards(), optics_id="locked-camera")
        values = {"A1": 1, "H11": 1 / 1024, "H12": -0.0001, "B12": 0.003, "A2": 1.3, "A3": -0.01}
        raw = signals(lambda w: 0.1 + values.get(w, 0.25))
        records = {w: (v, s) for w, v, s in cal.measure(model, raw, "locked-camera")}
        for well in ("A1", "H11", "B12"):
            self.assertAlmostEqual(records[well][0], values[well])
            self.assertEqual(records[well][1], "quantified")
        self.assertAlmostEqual(records["H12"][0], -0.0001)
        self.assertEqual(records["H12"][1], "below_range")
        self.assertEqual(records["A2"], (None, "above_range"))
        self.assertEqual(records["A3"], (None, "below_range"))
        with self.assertRaisesRegex(ValueError, "optics"):
            cal.measure(model, raw, "auto-exposure")
        model["slope"] = 2
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            cal.measure(model, raw, "locked-camera")

    def test_negative_direction_and_duplicate_missing_wells(self):
        model = cal.freeze(standards(direction=-1, offset=2), direction="decreasing")
        raw = signals(lambda w: 1.75)
        self.assertAlmostEqual(cal.measure(model, raw)[0][1], 0.25)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            cal.measure(model, raw.replace(b"H12,", b"A1,"))
        with self.assertRaisesRegex(ValueError, "96 wells"):
            cal.measure(model, raw[: raw.rindex(b"H12,")])

    def test_holdouts_noise_prep_overlap_and_frozen_subrange(self):
        with self.assertRaisesRegex(ValueError, "holdouts"):
            cal.freeze(standards(biased=1 / 1024))
        with self.assertRaisesRegex(ValueError, "holdouts"):
            cal.freeze(standards(nonlinear=True))
        with self.assertRaisesRegex(ValueError, "blank"):
            cal.freeze(standards(blank_shift=0.003))
        with self.assertRaisesRegex(ValueError, "share"):
            cal.freeze(standards().replace(b"holdout-0", b"fit-0"))
        m = cal.freeze(standards(biased=1 / 1024), low=1 / 64)
        self.assertIn(1 / 1024, m["excluded_positive_levels"])
        self.assertEqual(m["range"], [1 / 64, 1.25])
        self.assertEqual(cal.measure(m, signals(lambda w: 0.1 + 1 / 1024))[0][2], "below_range")


if __name__ == "__main__":
    unittest.main()
