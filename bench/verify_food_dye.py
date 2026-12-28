# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["opentrons==10.1.0"]
# ///
"""Verify the Flex simulation. Run with `uv run --script bench/verify_food_dye.py`."""

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

PLATE, RESERVOIR = "B2", "D2"
RACKS = ("A2", "B3")
DECK = {
    PLATE: "nest_96_wellplate_200ul_flat",
    RESERVOIR: "nest_12_reservoir_15ml",
    **{slot: "opentrons_flex_96_filtertiprack_200ul" for slot in RACKS},
}
ROWS = "ABCDEFGH"
COLUMNS = range(1, 13)
ANCHORS = {f"A{n}" for n in COLUMNS}


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass
class Well:
    volume: Fraction = Fraction(0)
    dye: Fraction = Fraction(0)  # µL of undiluted stock represented in this well.

    def transfer_to(self, destination, volume, capacity):
        require(0 < volume <= self.volume, "Aspirated more liquid than the source holds")
        dye = volume * self.dye / self.volume
        self.volume -= volume
        self.dye -= dye
        destination.volume += volume
        destination.dye += dye
        require(destination.volume <= capacity, "Dispensed above destination capacity")

    def result(self):
        return {
            "volume_ul": float(self.volume),
            "stock_fraction": float(self.dye / self.volume) if self.volume else None,
        }


def physical_wells(slot, anchor):
    require(anchor in ANCHORS, f"Unsupported 8-channel anchor {slot}:{anchor}")
    if slot == RESERVOIR:
        return [(slot, anchor)] * 8  # All nozzles reach the same trough.
    require(slot == PLATE, f"Unexpected liquid-handling slot {slot}")
    return [(slot, f"{row}{anchor[1:]}") for row in ROWS]


def verify(analysis):
    require(analysis["result"] == "ok" and not analysis["errors"], "Simulation failed")
    require(analysis["robotType"] == "OT-3 Standard", "Simulation requires the Flex")
    labware = analysis["labware"]
    require(
        len(labware) == len(DECK)
        and {x["location"]["slotName"]: x["loadName"] for x in labware} == DECK,
        "Unexpected labware or deck layout",
    )
    slots = {x["id"]: x["location"]["slotName"] for x in labware}
    require(
        [(p["pipetteName"], p["mount"]) for p in analysis["pipettes"]]
        == [("p1000_multi_flex", "left")],
        "Expected left Flex 8-channel 1000 µL",
    )
    liquids = {x["id"]: x["displayName"] for x in analysis["liquids"]}
    wells = {(PLATE, f"{row}{n}"): Well() for row in ROWS for n in COLUMNS}
    wells.update({(RESERVOIR, name): Well() for name in ANCHORS})

    remaining_loads = {("Water", "A1"): 12000, ("Dye stock", "A2"): 5000}
    used_tips = set()
    sessions = []
    steps = None
    source = None
    at_trash = False
    for cmd in analysis["commands"]:
        action, p = cmd["commandType"], cmd["params"]
        require(cmd["status"] == "succeeded", f"Unsuccessful command {action}")
        if action in {"home", "loadLabware", "loadPipette", "comment"}:
            continue
        if action == "loadLiquid":
            require(slots[p["labwareId"]] == RESERVOIR and not used_tips, "Unexpected liquid preload")
            liquid = liquids[p["liquidId"]]
            for name, value in p["volumeByWell"].items():
                require(
                    remaining_loads.pop((liquid, name), None) == value,
                    f"Unexpected {liquid} preload in {name}",
                )
                wells[RESERVOIR, name] = Well(
                    Fraction(value), Fraction(value if liquid == "Dye stock" else 0)
                )
        elif action == "pickUpTip":
            rack, anchor = slots[p["labwareId"]], p["wellName"]
            require(steps is None and not remaining_loads, "Invalid starting state for tip pickup")
            require(
                rack in RACKS and anchor in ANCHORS and (rack, anchor) not in used_tips,
                "Tip column reused or picked from wrong location",
            )
            require(cmd["result"]["tipVolume"] == 200, "Unexpected tip capacity")
            used_tips.add((rack, anchor))
            steps = []
            at_trash = False
        elif action in {"aspirate", "dispense"}:
            require(steps is not None and not at_trash, "Liquid handling without usable tips")
            address = (slots[p["labwareId"]], p["wellName"])
            volume = Fraction(cmd["result"]["volume"])
            require(
                volume == Fraction(p["volume"]) and 0 < volume <= 200, "Unexpected per-channel volume"
            )
            if action == "aspirate":
                require(source is None, "Expected an empty pipette")
                source = (address, volume)
            else:
                require(
                    source is not None and source[1] == volume, "Dispense does not match aspiration"
                )
                origin = source[0]
                for src, dst in zip(physical_wells(*origin), physical_wells(*address)):
                    wells[src].transfer_to(wells[dst], volume, 200 if dst[0] == PLATE else 15000)
                steps.append((origin, address, volume))
                source = None
        elif action == "moveToAddressableAreaForDropTip":
            require(p["addressableAreaName"] == "movableTrashA3", "Tip disposal requires trash in A3")
            at_trash = True
        elif action == "dropTipInPlace":
            require(
                at_trash and steps and source is None,
                "Tips discarded at wrong location or with liquid remaining",
            )
            sessions.append(tuple(steps))
            steps = None
            at_trash = False
        else:
            raise ValueError(f"Unmodeled command {action}")

    require(steps is None and len(used_tips) == 23, "Expected 23 disposed full tip columns (184 tips)")
    transfers = []
    for transfer, *mix_strokes in sessions:
        origin, dest, _volume = transfer
        expected_mix = [(dest, dest, 100)] * 4 if origin[0] == dest[0] == PLATE else []
        require(mix_strokes == expected_mix, f"Incorrect destination mixing at {dest}")
        transfers.append(transfer)

    expected = [((RESERVOIR, "A1"), (PLATE, f"A{n}"), 80) for n in range(2, 13)]
    expected.append(((RESERVOIR, "A2"), (PLATE, "A1"), 160))
    for n in range(1, 11):
        expected.append(((PLATE, f"A{n}"), (PLATE, f"A{n + 1}"), 80))
    expected.append(((PLATE, "A11"), (RESERVOIR, "A12"), 80))
    require(Counter(transfers) == Counter(expected), "Unexpected transfers or tip grouping")

    target_fractions = [Fraction(1, 2**i) for i in range(11)] + [Fraction(0)]
    for n in COLUMNS:
        vol = 80
        for row in ROWS:
            name = f"{row}{n}"
            require(
                wells[PLATE, name] == Well(vol, vol * target_fractions[n - 1]),
                f"Incorrect endpoint at {name}",
            )
    reservoir_targets = {
        "A1": Well(4960, 0),
        "A2": Well(3720, 3720),
        "A12": Well(640, Fraction(640, 1024)),
    }
    for name in ANCHORS:
        require(
            wells[RESERVOIR, name] == reservoir_targets.get(name, Well()),
            f"Incorrect trough balance at {name}",
        )
    require(
        sum(w.volume for w in wells.values()) == 17000 and sum(w.dye for w in wells.values()) == 5000,
        "Mass balance failed",
    )
    return {
        "status": "passed",
        "opentrons_version": version("opentrons"),
        "mode": "simulation",
        "tips_used": len(used_tips) * 8,
        "tips_remaining": len(RACKS) * 96 - len(used_tips) * 8,
        "tips_used_by_slot": {slot: sum(rack == slot for rack, _ in used_tips) * 8 for slot in RACKS},
        "mix_cycles_per_dilution": 4,
        "mix_volume_ul": 100,
        "plate": {name: state.result() for (slot, name), state in wells.items() if slot == PLATE},
        "reservoir": {name: wells[RESERVOIR, name].result() for name in reservoir_targets},
    }


def main():
    parser = argparse.ArgumentParser(description="Audit the simulated Studio 45 food-dye dilution.")
    parser.add_argument(
        "protocol",
        nargs="?",
        type=Path,
        default=Path(__file__).with_name("food_dye_serial_dilution_flex.py"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write JSON with modeled volumes and stock fractions for all 96 wells.",
    )
    args = parser.parse_args()
    if args.output and args.output.resolve() == args.protocol.resolve():
        parser.error("Choose an audit output path different from the input protocol.")
    digest = hashlib.sha256(args.protocol.read_bytes()).hexdigest()
    with TemporaryDirectory() as temp:
        analysis = Path(temp) / "analysis.json"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "opentrons.cli",
                "analyze",
                "--check",
                f"--json-output={analysis}",
                str(args.protocol),
            ],
            check=True,
        )
        report = verify(json.loads(analysis.read_text()))
    require(
        hashlib.sha256(args.protocol.read_bytes()).hexdigest() == digest,
        "Protocol changed during simulation",
    )
    report["protocol_sha256"] = digest
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    print("PASS | 11 twofold dye levels + blank | 96 wells at 80 µL | 184 tips used, 8 remaining")
    print("Trough endpoints (µL): A1 water 4960, A2 stock 3720, A12 waste 640.")


if __name__ == "__main__":
    main()
