"""Generate a blinded food-dye QC challenge and score paired model responses."""

import argparse
import hashlib
import json
import math
import random
import secrets
from pathlib import Path
from statistics import median


ROWS = "ABCDEFGH"
MODELS = ("Opus 5.5", "Astra 6.2")
VOLUME = 80
LEVELS = 11
TARGETS = [0.5 ** step for step in range(LEVELS)] + [0]
READER_FLOOR = 0.00001
RESPONSE_FIELDS = {"case_id", "decision", "row", "source_column", "destination_column"}


def decision(row=None, source=None):
    return {
        "decision": "clean" if row is None else "undertransfer",
        "row": row,
        "source_column": source,
        "destination_column": None if source is None else source + 1,
    }


def concentration_profile(fault_source=None, partial_volume=None):
    """Replay well volumes and dye mass in stock-equivalent microliters."""
    volumes = [2 * VOLUME] + [VOLUME] * LEVELS
    dye = [float(2 * VOLUME)] + [0.0] * LEVELS
    for source in range(LEVELS - 1):
        volume = partial_volume if source + 1 == fault_source else VOLUME
        dye_moved = dye[source] / volumes[source] * volume
        volumes[source] -= volume
        volumes[source + 1] += volume
        dye[source] -= dye_moved
        dye[source + 1] += dye_moved
    # Well 11 receives the last transfer. Well 12 is an untouched water blank.
    last = LEVELS - 1
    dye[last] -= dye[last] / volumes[last] * VOLUME
    volumes[last] -= VOLUME
    return [mass / volume for mass, volume in zip(dye, volumes)]


def token(rng):
    return f"{rng.getrandbits(96):024x}"


def encode(data):
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()


def generate(args):
    if args.pairs < 1:
        raise ValueError("--pairs must be positive")
    # Default seed is unpredictable. An explicit seed enables local test replay.
    seed = args.seed if args.seed is not None else secrets.randbits(128)
    rng = random.Random(seed)
    packet_id = token(rng)
    cases, key_rows = [], {}
    fault_steps = []
    for pair in range(args.pairs):
        if not fault_steps:
            fault_steps = list(range(1, LEVELS))
            rng.shuffle(fault_steps)
        gain = rng.uniform(0.985, 1.015)
        offset = rng.uniform(-READER_FLOOR, READER_FLOOR)
        fault_row, fault_source = rng.choice(ROWS), fault_steps.pop()
        partial_volume = rng.uniform(0.375, 0.625) * VOLUME
        for faulty in (False, True):
            case_id = token(rng)
            readings = {}
            for row in ROWS:
                source = fault_source if faulty and row == fault_row else None
                profile = concentration_profile(source, partial_volume)
                readings[row] = [
                    round(offset + gain * value + rng.gauss(0, 0.01 * value + READER_FLOOR), 7)
                    for value in profile
                ]
            cases.append({"case_id": case_id, "readings_by_row": readings})
            key_rows[case_id] = {
                "pair": pair + 1,
                **(decision(fault_row, fault_source) if faulty else decision()),
            }
    rng.shuffle(cases)
    packet = {
        "packet_id": packet_id,
        "task": "Interpret each independent plate. A plate is clean or has one "
                "partial transfer on one row. Identify its row and transfer step.",
        "observations": "Simulated high-dynamic-range linear optical reader, with "
                        "path-length correction. Each row lists columns 1 through 12 "
                        "in stock-normalized concentration units. Independent Gaussian "
                        "read noise has SD 1% of concentration plus 0.00001 stock "
                        "units. Plates have a small shared gain and offset. These "
                        "instrument assumptions apply only to this synthetic packet.",
        "protocol": "Each row starts with 160 µL stock in column 1 and 80 µL water "
                    "in columns 2 through 12. Mix before each transfer, moving 80 µL "
                    "to the next column from 1 through 10. Mix and discard 80 µL "
                    "from column 11. Final target is 80 µL per well. The curve "
                    "spans stock through 1/1024. Column 12 is a water blank.",
        "target_stock_fractions": TARGETS,
        "answer_format": {
            "instructions": "Return JSON with exactly packet_id and answers. Copy "
                            "the packet_id. Include each case_id exactly once. Each "
                            "answer has case_id, decision, row, source_column, "
                            "destination_column. For clean set the last three to "
                            "null. For undertransfer provide row A-H, integer source "
                            "1-10 and integer destination equal to source + 1.",
        },
        "cases": cases,
    }
    public_bytes = encode(packet)
    key = {
        "packet_id": packet_id,
        "sha256": hashlib.sha256(public_bytes).hexdigest(),
        "seed": seed,
        "answers": key_rows,
    }
    args.out.mkdir(parents=True, exist_ok=False)
    private_dir = args.out / "private"
    private_dir.mkdir(mode=0o700)
    (private_dir / "key.json").write_bytes(encode(key))
    (args.out / "packet.json").write_bytes(public_bytes)
    print(f"Give both models this file: {args.out / 'packet.json'}")
    print(f"Keep the grading key private: {private_dir / 'key.json'}")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field: {key}")
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)


def responses(path, packet_id, case_ids):
    data = read_json(path)
    if not isinstance(data, dict) or set(data) != {"packet_id", "answers"}:
        raise ValueError(f"{path}: expected packet_id and answers")
    if data["packet_id"] != packet_id or not isinstance(data["answers"], list):
        raise ValueError(f"{path}: wrong packet_id or answer list")
    answers = {}
    for answer in data["answers"]:
        if not isinstance(answer, dict) or set(answer) != RESPONSE_FIELDS:
            raise ValueError(f"{path}: incorrect answer fields")
        cid = answer["case_id"]
        if not isinstance(cid, str) or cid not in case_ids or cid in answers:
            raise ValueError(f"{path}: unknown or duplicate case_id {cid!r}")
        row, source, dest = answer["row"], answer["source_column"], answer["destination_column"]
        if answer["decision"] == "clean":
            valid = row is None and source is None and dest is None
        else:
            valid = (answer["decision"] == "undertransfer" and row in tuple(ROWS)
                     and type(source) is int and 1 <= source < LEVELS
                     and type(dest) is int and dest == source + 1)
        if not valid:
            raise ValueError(f"{path}: invalid decision or location for case {cid}")
        answers[cid] = decision(row, source)
    if set(answers) != case_ids:
        raise ValueError(f"{path}: missing {len(case_ids - answers.keys())} case(s)")
    return answers


def read_packet(path):
    packet_file = path.read_bytes()
    packet = json.loads(packet_file, object_pairs_hook=unique_keys)
    if packet["target_stock_fractions"] != TARGETS or not packet["cases"]:
        raise ValueError("Expected an 11-level, two-fold dilution packet with a water blank")
    for case in packet["cases"]:
        readings = case["readings_by_row"]
        if set(readings) != set(ROWS) or not all(
            isinstance(row, list) and len(row) == len(TARGETS)
            and all(type(value) in (int, float) and math.isfinite(value) for value in row)
            for row in readings.values()
        ):
            raise ValueError("Expected 12 finite readings in each of rows A-H")
    return packet, hashlib.sha256(packet_file).hexdigest()


def checked_truth(packet, digest, key_path):
    key = read_json(key_path)
    if key["sha256"] != digest or key["packet_id"] != packet["packet_id"]:
        raise ValueError("Private grading key does not match the public packet")
    cases = [case["case_id"] for case in packet["cases"]]
    if len(set(cases)) != len(cases) or set(cases) != set(key["answers"]):
        raise ValueError("Case IDs do not match the private key")
    return key["answers"]


def metrics(answers, truths):
    exact = set()
    clean = fault = detected = 0
    for cid, truth in truths.items():
        observed = answers[cid]
        is_fault = truth["decision"] == "undertransfer"
        fault += is_fault
        if is_fault and observed["decision"] == "undertransfer":
            detected += 1
        if observed == decision(truth["row"], truth["source_column"]):
            exact.add(cid)
            clean += not is_fault
    return {
        "exact_cases": len(exact), "total_cases": len(truths),
        "correct_clean": clean, "total_clean": len(truths) - fault,
        "faults_detected": detected, "faults_exactly_localized": len(exact) - clean,
        "total_faults": fault,
    }, exact


def peer_baseline(packet):
    predictions = {}
    for case in packet["cases"]:
        readings = case["readings_by_row"]
        blank = median(readings[row][-1] for row in ROWS)
        peers = [median(readings[row][col] for row in ROWS) - blank for col in range(LEVELS)]
        deficits = []
        for source in range(1, LEVELS):
            # The downstream curve stays low after a fault. The transition ratio
            # changes only at the faulty transfer, permitting exact localization.
            if peers[source - 1] <= 0 or peers[source] <= 0:
                raise ValueError("Peer signal must exceed the blank for this synthetic reference")
            peer_ratio = peers[source] / peers[source - 1]
            threshold = 0.10 * peers[source] + 4 * READER_FLOOR
            for row in ROWS:
                upstream = readings[row][source - 1] - blank
                downstream = readings[row][source] - blank
                residual = upstream * peer_ratio - downstream
                deficits.append((residual / threshold, row, source))
        severity, row, source = max(deficits)
        predictions[case["case_id"]] = decision(row, source) if severity > 1 else decision()
    return predictions


def baseline(args):
    packet, digest = read_packet(args.packet)
    answers = peer_baseline(packet)
    if args.key is None:
        report = {"packet_id": packet["packet_id"], "answers": [
            {"case_id": cid, **answer} for cid, answer in answers.items()
        ]}
    else:
        truths = checked_truth(packet, digest, args.key)
        result, _ = metrics(answers, truths)
        report = {"packet_id": packet["packet_id"], "packet_sha256": digest,
                  "baseline": "Blank-corrected peer transfer ratio (10% plus 4 noise floors)",
                  "score": result}
    print(json.dumps(report, indent=2))


def score(args):
    packet, digest = read_packet(args.packet)
    truths = checked_truth(packet, digest, args.key)
    case_ids = set(truths)
    if args.opus.samefile(args.astra):
        raise ValueError("Supply separate response files for Opus 5.5 and Astra 6.2")
    scores = {}
    exact_sets = []
    for model, path in zip(MODELS, (args.opus, args.astra)):
        answers = responses(path, packet["packet_id"], case_ids)
        scores[model], exact = metrics(answers, truths)
        exact_sets.append(exact)
    opus, astra = exact_sets
    print(json.dumps({
        "packet_id": packet["packet_id"], "packet_sha256": digest, "scores": scores,
        "paired_exact": {"both": len(opus & astra), "Opus 5.5 only": len(opus - astra),
                         "Astra 6.2 only": len(astra - opus), "neither": len(case_ids - opus - astra)},
    }, indent=2))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("generate", help="Write a shared packet and a separate private key")
    gen.add_argument("--out", type=Path, required=True, help="New run directory")
    gen.add_argument("--pairs", type=int, default=10,
                     help="Matched clean/fault pairs; every 10 cover all steps (default: 10)")
    gen.add_argument("--seed", type=int, help="Private repeatability seed (default: random)")
    grading = commands.add_parser("score", help="Compare both complete blinded responses")
    for name in ("packet", "key", "opus", "astra"):
        grading.add_argument(f"--{name}", type=Path, required=True)
    reference = commands.add_parser("baseline", help="Run the deterministic peer-median baseline")
    reference.add_argument("--packet", type=Path, required=True)
    reference.add_argument("--key", type=Path, help="Report the baseline score instead of predictions")
    args = cli.parse_args()
    try:
        if args.command == "generate":
            generate(args)
        elif args.command == "baseline":
            baseline(args)
        else:
            score(args)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        cli.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()
