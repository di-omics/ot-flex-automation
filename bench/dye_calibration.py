"""Freeze an independent dye calibration and convert a blinded 96-well signal CSV.

Standards columns: split (fit or holdout), known_fraction, signal. Optional
preparation_id identifies an independently made solution or series; fit and holdout
must use distinct IDs. Other columns can record source image, settings, or well. Fit and holdout
data must come from independent preparations, at the test volume and locked optics.
Preselect the signal, its direction, the concentration interval and QC limits
before reading the blinded test plate. The camera extractor supplies
-log10(mean central intensity / digital maximum) in the selected channel.

Each included positive level needs two fit and two holdout wells. Use three or
more wells per split for water blanks. For the full plate include guard standards
at 1/2048 and 1.25, and each twofold test target (1/1024 through 1). Prepare
1.25 from a more concentrated parent than the working stock designated 1.
Freeze a narrower interval only if it was declared before measuring test plates.
"""

import argparse
import csv
import hashlib
import io
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

WELLS = tuple(f"{row}{col}" for row in "ABCDEFGH" for col in range(1, 13))
SCHEMA = "dye-calibration-v1"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(data):
    return (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def rows(data, required):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    fields = reader.fieldnames or []
    check(
        len(fields) == len(set(fields)) and set(required) <= set(fields),
        f"CSV must contain unique headers including {', '.join(required)}",
    )
    for record in reader:
        check(
            None not in record and None not in record.values(), f"Malformed CSV row {reader.line_num}"
        )
        yield record


def number(value, label):
    result = float(value)
    check(math.isfinite(result), f"{label} must be finite")
    return result


def freeze(
    standards,
    *,
    direction="increasing",
    low=None,
    high=None,
    max_relative_error=0.10,
    blank_limit=1 / 2048,
    optics_id=None,
):
    """Fit a blank-anchored line, weighting each positive level equally in relative signal."""
    check(direction in ("increasing", "decreasing"), "Invalid signal direction")
    check(0 < max_relative_error < 1 and 0 < blank_limit < math.inf, "Invalid QC limits")
    groups = {"fit": defaultdict(list), "holdout": defaultdict(list)}
    preparations = {"fit": set(), "holdout": set()}
    for row in rows(standards, ("split", "known_fraction", "signal")):
        split = row["split"].strip().lower()
        x = number(row["known_fraction"], "known_fraction")
        check(split in groups and x >= 0, "Choose fit or holdout and a nonnegative known_fraction")
        if "preparation_id" in row:
            identifier = row["preparation_id"].strip()
            check(identifier, "Fill every preparation_id when that column is present")
            preparations[split].add(identifier)
        groups[split][x].append(number(row["signal"], "signal"))
    check(not preparations["fit"] & preparations["holdout"], "Fit and holdout share a preparation_id")
    fit, holdout = groups["fit"], groups["holdout"]
    candidates = sorted(x for x in set(fit) | set(holdout) if x > 0)
    check(candidates, "No positive standards")
    low = candidates[0] if low is None else low
    high = candidates[-1] if high is None else high
    check(
        low in candidates and high in candidates and 0 < low < high,
        "Bounds must be observed positive levels",
    )
    levels = [x for x in candidates if low <= x <= high]
    check(
        len(levels) >= 3 and all(b / a <= 2.000000001 for a, b in zip(levels, levels[1:])),
        "Need at least three positive levels with no greater than twofold gaps",
    )
    check(min(len(fit[0]), len(holdout[0])) >= 3, "Need at least three water blanks in each split")
    for x in levels:
        check(
            min(len(fit[x]), len(holdout[x])) >= 2,
            f"Need two fit and two independent holdout wells at {x:g}",
        )

    background = statistics.mean(fit[0])
    means = [statistics.mean(fit[x]) for x in levels]
    sign = 1 if direction == "increasing" else -1
    check(
        all(sign * (b - a) > 0 for a, b in zip([background] + means, means)),
        "Fit standard means are not strictly monotonic in the selected direction",
    )
    slope = statistics.mean((mean - background) / x for x, mean in zip(levels, means))
    check(math.isfinite(slope) and sign * slope > 0, "Invalid calibration slope")
    blanks = [(y - background) / slope for y in fit[0] + holdout[0]]
    blank_sd = statistics.stdev(blanks)
    max_blank = max(map(abs, blanks))
    check(
        max(max_blank, 3 * blank_sd) <= blank_limit,
        "Independent blank residual/noise exceeds blank limit",
    )
    check(10 * blank_sd <= low, "Lowest standard is below ten blank standard deviations")

    qc = []
    for x in levels:
        recovered = [(y - background) / slope for y in holdout[x]]
        errors = [abs(value / x - 1) for value in recovered]
        check(
            max(errors) <= max_relative_error,
            f"Independent holdouts fail relative-error limit at {x:g}",
        )
        qc.append(
            {
                "fraction": x,
                "fit_n": len(fit[x]),
                "fit_mean_signal": statistics.mean(fit[x]),
                "holdout_n": len(recovered),
                "holdout_recovery_min": min(recovered),
                "holdout_recovery_max": max(recovered),
                "max_relative_error": max(errors),
            }
        )

    model = {
        "schema": SCHEMA,
        "frozen_utc": datetime.now(timezone.utc).isoformat(),
        "method": "blank-anchored linear; equal-weight mean level gain",
        "standards_sha256": digest(standards),
        "optics_id": optics_id,
        "direction": direction,
        "preparations_by_split": {split: sorted(ids) for split, ids in preparations.items()},
        "slope": slope,
        "background": background,
        "range": [low, high],
        "qc_limits": {"max_relative_error": max_relative_error, "blank_limit": blank_limit},
        "blank_qc": {
            "fit_n": len(fit[0]),
            "holdout_n": len(holdout[0]),
            "max_abs_residual": max_blank,
            "sd_stock_fraction": blank_sd,
        },
        "level_qc": qc,
        "excluded_positive_levels": [x for x in candidates if x < low or x > high],
    }
    model["calibration_id"] = digest(json_bytes(model))
    return model


def measure(model, signals, optics_id=None):
    calibration_id = model["calibration_id"]
    check(
        model["schema"] == SCHEMA
        and calibration_id
        == digest(json_bytes({key: value for key, value in model.items() if key != "calibration_id"})),
        "Calibration fingerprint mismatch",
    )
    check(optics_id == model["optics_id"], "Measurement optics ID must match the frozen calibration")
    low, high = model["range"]
    wells = {}
    for row in rows(signals, ("well", "signal")):
        well = row["well"].strip().upper()
        check(well in WELLS and well not in wells, f"Invalid or duplicate well {well}")
        value = (number(row["signal"], "signal") - model["background"]) / model["slope"]
        check(math.isfinite(value), f"Invalid recovered fraction at {well}")
        if value < low and not math.isclose(value, low, rel_tol=1e-12):
            # Blank diagnostics retain signed residuals about independent water.
            # Far-negative signals have no interpretable concentration or blank score.
            status = "below_range"
            if value < -model["qc_limits"]["blank_limit"]:
                value = None
        elif value > high and not math.isclose(value, high, rel_tol=1e-12):
            status, value = "above_range", None
        else:
            status = "quantified"
        wells[well] = (well, value, status)
    check(set(wells) == set(WELLS), "Measurement must contain each of the 96 wells")
    return [wells[well] for well in WELLS]


def write_new(path, content):
    with path.open("xb") as output:
        output.write(content)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    fit = modes.add_parser("fit", help="Fit and validate independent standards")
    fit.add_argument("standards", type=Path)
    fit.add_argument("--min-fraction", type=float)
    fit.add_argument("--max-fraction", type=float)
    fit.add_argument("--direction", choices=("increasing", "decreasing"), default="increasing")
    fit.add_argument("--max-relative-error", type=float, default=0.10)
    fit.add_argument("--blank-limit", type=float, default=1 / 2048)
    read = modes.add_parser("measure", help="Convert a blind sample without refitting")
    read.add_argument("calibration", type=Path)
    read.add_argument("signals", type=Path)
    read.add_argument(
        "--evidence", type=Path, help="New JSON file linking calibration, input and output hashes"
    )
    for command in (fit, read):
        command.add_argument(
            "--optics-id", help="Identical locked optics/settings identifier for both stages"
        )
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.mode == "fit":
            model = freeze(
                args.standards.read_bytes(),
                direction=args.direction,
                low=args.min_fraction,
                high=args.max_fraction,
                max_relative_error=args.max_relative_error,
                blank_limit=args.blank_limit,
                optics_id=args.optics_id,
            )
            write_new(args.output, json_bytes(model))
        else:
            calibration = args.calibration.read_bytes()
            signals = args.signals.read_bytes()
            model = json.loads(calibration)
            observations = measure(model, signals, args.optics_id)
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(("well", "stock_fraction", "range_status"))
            writer.writerows(observations)
            result = stream.getvalue().encode()
            evidence = {
                "calibration_id": model["calibration_id"],
                "calibration_file_sha256": digest(calibration),
                "signals_sha256": digest(signals),
                "measurement_sha256": digest(result),
                "status_counts": dict(Counter(row[2] for row in observations)),
            }
            if args.evidence:
                check(
                    args.evidence.resolve() != args.output.resolve() and not args.evidence.exists(),
                    "Evidence needs a separate, new path",
                )
            write_new(args.output, result)
            if args.evidence:
                write_new(args.evidence, json_bytes(evidence))
    except (ValueError, OSError, KeyError, TypeError, OverflowError, csv.Error) as exc:
        parser.exit(2, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
