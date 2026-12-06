"""Optical integration tests use synthetic images held only in a temporary directory."""

import csv
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bench import dye_calibration, plate_accuracy

try:
    from PIL import Image
except ImportError:
    Image = None


PHOTO = Path(__file__).with_name("plate_photo.py")
SIZE = (300, 200)


def center(well):
    """Independent perspective-grid fixture with mild skew and nonuniform pitch."""
    col, row = int(well[1:]) - 1, ord(well[0]) - ord("A")
    divisor = 1 + 0.006 * col + 0.003 * row
    return ((20 + 24 * col + row) / divisor, (18 + 1.2 * col + 23 * row) / divisor)


CORNERS = [",".join(map(str, center(w))) for w in ("A1", "A12", "H12", "H1")]


def synthetic_photo(path, fractions):
    plate = Image.new("I;16", SIZE, 3000)
    for well, concentration in fractions.items():
        x, y = map(round, center(well))
        intensity = round(65535 * 10 ** -(0.08 + 0.6 * concentration))
        for dx in range(-7, 8):
            for dy in range(-7, 8):
                if dx * dx + dy * dy <= 49:
                    plate.putpixel((x + dx, y + dy), intensity)
    plate.save(path)


@unittest.skipIf(Image is None, "Requires Pillow for synthetic plate-photo integration")
class PlatePhotoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def cli(self, *args, error=None):
        run = subprocess.run(
            [sys.executable, PHOTO, *args], cwd=self.directory, capture_output=True, text=True, check=False
        )
        if error:
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertIn(error, run.stderr)
        else:
            self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def test_projective_gray16_from_frozen_standards_to_accuracy(self):
        folder = self.directory
        self.cli("standards-map", "--output", "map.csv")
        with (folder / "map.csv").open(newline="") as stream:
            mapping = list(csv.DictReader(stream))
        self.assertEqual(len({row["well"] for row in mapping}), 58)
        synthetic_photo(
            folder / "reference.png", {r["well"]: float(r["known_fraction"]) for r in mapping}
        )
        targets = {w: 2 ** (1 - int(w[1:])) if int(w[1:]) <= 11 else 0 for w in dye_calibration.WELLS}
        synthetic_photo(folder / "sample.png", targets)
        self.cli(
            "register",
            "reference.png",
            "--corners",
            *CORNERS,
            "--channel",
            "gray16",
            "--output",
            "layout.json",
        )
        optics_id = hashlib.sha256((folder / "layout.json").read_bytes()).hexdigest()
        output = self.cli(
            "extract",
            "reference.png",
            "--layout",
            "layout.json",
            "--standards-map",
            "map.csv",
            "--overlay",
            "reference-overlay.png",
            "--output",
            "standards.csv",
        )
        self.assertIn(optics_id, output)
        with Image.open(folder / "reference-overlay.png") as overlay:
            self.assertEqual((overlay.mode, overlay.size), ("RGB", SIZE))
        calibration = dye_calibration.freeze(
            (folder / "standards.csv").read_bytes(), optics_id=optics_id
        )
        self.assertEqual(calibration["range"], [1 / 2048, 1.25])
        output = self.cli("extract", "sample.png", "--layout", "layout.json", "--output", "signal.csv")
        self.assertIn(optics_id, output)
        readings = dye_calibration.measure(calibration, (folder / "signal.csv").read_bytes(), optics_id)
        with (folder / "measured.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(plate_accuracy.FIELDS)
            writer.writerows(readings)
        result = plate_accuracy.evaluate(folder / "measured.csv", plate_accuracy.DEFAULT_POLICY)
        self.assertTrue(result["full_curve_passed"], result)
        self.assertEqual(result["quantified_wells"], 88)
        self.assertTrue(result["blank"]["passed"])

    def test_saturated_rgb_and_incorrect_geometry_do_not_generate_signals(self):
        path = self.directory / "white.png"
        Image.new("RGB", SIZE, (255, 64, 64)).save(path)
        wrong_order = [CORNERS[n] for n in (0, 2, 1, 3)]
        self.cli(
            "register", path, "--corners", *wrong_order, "--output", "bad-layout.json", error="Corners"
        )
        self.assertFalse((self.directory / "bad-layout.json").exists())
        self.cli("register", path, "--corners", *CORNERS, "--output", "layout.json")
        self.cli("extract", path, "--layout", "layout.json", "--output", "bad.csv", error="clipped")
        self.assertFalse((self.directory / "bad.csv").exists())
        Image.new("RGB", (SIZE[0] - 1, SIZE[1]), (128, 64, 64)).save(path)
        self.cli("extract", path, "--layout", "layout.json", "--output", "bad.csv", error="dimensions")
        self.assertFalse((self.directory / "bad.csv").exists())


if __name__ == "__main__":
    unittest.main()
