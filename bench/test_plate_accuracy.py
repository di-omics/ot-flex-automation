"""Synthetic unit fixtures for the physical CSV scorer."""

import csv
import tempfile
import unittest
from pathlib import Path

from bench import plate_accuracy as score


class PlateAccuracyTest(unittest.TestCase):
    def setUp(self):
        self.workdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.workdir.cleanup)
        self.path = Path(self.workdir.name) / "test.csv"
        self.rows = {
            well: [2 ** (1 - int(well[1:])) if well[1:] != "12" else 0, "quantified"]
            for well in score.WELLS
        }

    def evaluate(self, **changes):
        with self.path.open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(score.FIELDS)
            writer.writerows((well, *data) for well, data in self.rows.items())
        return score.evaluate(self.path, {**score.DEFAULT_POLICY, **changes})

    def test_complete_curve(self):
        report = self.evaluate()
        self.assertTrue(report["full_curve_passed"])
        self.assertEqual(report["quantified_wells"], 88)
        self.assertEqual(report["required_mean_abs_relative_error"], 0)
        self.assertEqual(len(report["levels"]), 11)
        self.assertEqual(report["levels"][-1]["target_stock_fraction"], 1 / 1024)

    def test_censor_both_ends_and_keep_all_levels(self):
        self.rows["A1"] = ["", "above_range"]
        self.rows["H11"] = [0.0001, "below_range"]
        report = self.evaluate()
        self.assertFalse(report["passed"])
        self.assertEqual(report["quantified_wells"], 86)
        self.assertIsNone(report["required_mean_abs_relative_error"])
        self.assertEqual(report["levels"][0]["above_range"], 1)
        self.assertEqual(report["levels"][-1]["below_range"], 1)
        narrowed = self.evaluate(required_levels=[2, 3, 4])
        self.assertTrue(narrowed["passed"])
        self.assertFalse(narrowed["full_curve_passed"])
        self.assertIn("2, 3, 4", narrowed["objective"])
        self.assertEqual(len(narrowed["levels"]), 11)
        self.assertEqual(narrowed["required_total_wells"], 24)

    def test_observed_factors_and_coverage(self):
        report = self.evaluate()
        self.assertEqual(report["fully_quantified_levels"], report["total_dye_levels"])
        self.assertEqual(report["adjacent_dilution_factors"], [
            {"from_column": col, "to_column": col + 1, "factor": 2.0} for col in range(1, 11)
        ])
        self.rows["A10"] = ["", "below_range"]
        self.rows["H11"] = ["", "below_range"]
        report = self.evaluate()
        self.assertEqual(report["fully_quantified_levels"], 9)
        self.assertIsNone(report["levels"][-1]["median_relative_bias"])
        self.assertEqual([step["factor"] for step in report["adjacent_dilution_factors"]],
                         [2.0] * 8 + [None, None])
        for row in score.ROWS:
            self.rows[f"{row}8"] = [0.0, "quantified"]
        self.assertIsNone(self.evaluate()["adjacent_dilution_factors"][6]["factor"])

    def test_absolute_error_avoids_cancellation_and_cv_uses_sample_sd(self):
        for row, value in zip(score.ROWS, [0.8] * 4 + [1.2] * 4):
            self.rows[f"{row}1"] = [value, "quantified"]
        level = self.evaluate()["levels"][0]
        self.assertAlmostEqual(level["median_relative_bias"], 0)
        self.assertAlmostEqual(level["median_abs_relative_error"], 0.2)
        self.assertAlmostEqual(level["cv"], 0.2 * (8 / 7) ** 0.5)
        self.assertFalse(level["passed"])

    def test_blank_requires_absolute_evidence(self):
        for value, status, passed in [
            (-1 / 2048, "below_range", True), ("", "below_range", False),
            (-0.001, "quantified", False), (0.0, "above_range", False),
        ]:
            with self.subTest(value=value, status=status):
                self.rows["B12"] = [value, status]
                result = self.evaluate()
                self.assertEqual(result["passed"], passed)
                self.assertEqual(result["blank"]["failed_wells"], [] if passed else ["B12"])

    def test_invalid_records(self):
        for value, status in [("NaN", "quantified"), ("Infinity", "below_range"),
                              ("", "quantified"), ("0.1", "unchecked")]:
            with self.subTest(value=value, status=status), self.assertRaises(ValueError):
                self.rows["A1"] = [value, status]
                self.evaluate()
        self.rows["A1"] = [1, "quantified"]
        self.rows["a1"] = [1, "quantified"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.evaluate()
        del self.rows["a1"], self.rows["C9"]
        with self.assertRaisesRegex(ValueError, "Missing wells: C9"):
            self.evaluate()

    def test_invalid_policies(self):
        for changes in [
            {"required_levels": []}, {"required_levels": [1, 1]}, {"required_levels": [12]},
            {"required_levels": [True]}, {"max_cv": -1}, {"blank_abs_max": float("nan")},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                score.validate_policy({**score.DEFAULT_POLICY, **changes})


if __name__ == "__main__":
    unittest.main()
