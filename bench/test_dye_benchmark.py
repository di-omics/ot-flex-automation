"""Regression tests for the eleven-level blinded QC benchmark."""

import contextlib
import io
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from bench import dye_benchmark as bench


class DilutionBenchmarkTest(unittest.TestCase):
    def test_partial_transfers_propagate_and_preserve_blank(self):
        target = [2 ** -step for step in range(11)] + [0]
        self.assertEqual(bench.concentration_profile(), target)
        for source in range(1, 11):
            with self.subTest(source=source):
                values = bench.concentration_profile(source, 40)
                self.assertEqual(values[:source], target[:source])
                # 40 µL at source concentration joins 80 µL of water.
                self.assertAlmostEqual(values[source], target[source - 1] / 3)
                for downstream in range(source + 1, 11):
                    self.assertAlmostEqual(values[downstream], values[downstream - 1] / 2)
                self.assertEqual(values[11], 0)

    def test_complete_blinded_panel_and_last_step_response(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "run"
            with contextlib.redirect_stdout(io.StringIO()):
                bench.generate(Namespace(out=root, pairs=10, seed=103))
            packet, digest = bench.read_packet(root / "packet.json")
            truth = bench.checked_truth(packet, digest, root / "private" / "key.json")
            self.assertEqual(packet["target_stock_fractions"][-2:], [1/1024, 0])
            self.assertEqual(len(packet["cases"]), 20)
            for case in packet["cases"]:
                self.assertEqual(set(case), {"case_id", "readings_by_row"})
            steps = sorted(entry["source_column"] for entry in truth.values() if entry["row"])
            self.assertEqual(steps, list(range(1, 11)))
            predictions = bench.peer_baseline(packet)
            score, _ = bench.metrics(predictions, truth)
            self.assertEqual((score["correct_clean"], score["faults_exactly_localized"]), (10, 10))
            submitted = [{"case_id": cid, **answer} for cid, answer in predictions.items()]
            path = root / "test-answer.json"
            response = {"packet_id": packet["packet_id"], "answers": submitted}
            path.write_text(json.dumps(response))
            self.assertEqual(bench.responses(path, packet["packet_id"], set(truth)), predictions)
            final_step = next(answer for answer in submitted if answer["source_column"] == 10)
            final_step.update(source_column=11, destination_column=12)
            path.write_text(json.dumps(response))
            with self.assertRaisesRegex(ValueError, "invalid decision or location"):
                bench.responses(path, packet["packet_id"], set(truth))


if __name__ == "__main__":
    unittest.main()
