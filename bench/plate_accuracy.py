"""Score calibrated stock fractions from one physical 11-point dye plate.

Establish the quantitative interval with independent standards at the same
volume and optics. Assign range_status from that calibration. For blanks,
provide the signed residual versus an independent optical background even
when below_range. Do not zero each blank against itself.

The template limits are editable engineering choices, not instrument specs.
Choose and freeze them before seeing the test plate. CV uses sample standard
deviation divided by the mean (NIST, https://www.itl.nist.gov/div898/software/dataplot/refman2/auxillar/coefvari.htm).
"""

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

ROWS = "ABCDEFGH"
WELLS = tuple(f"{row}{col}" for row in ROWS for col in range(1, 13))
FIELDS = ("well", "stock_fraction", "range_status")
STATUSES = ("quantified", "below_range", "above_range")
DEFAULT_POLICY = {
    "required_levels": list(range(1, 12)),
    "max_median_abs_relative_error": 0.15,
    "max_cv": 0.15,
    "blank_abs_max": 1 / 2048,
}


def validate_policy(policy):
    """Return a normalized policy or raise ValueError before race registration."""
    if not isinstance(policy, dict) or set(policy) != set(DEFAULT_POLICY):
        raise ValueError(f"Policy fields must be {', '.join(DEFAULT_POLICY)}")
    levels = policy["required_levels"]
    if (not isinstance(levels, list) or not levels
            or any(type(col) is not int or not 1 <= col <= 11 for col in levels)
            or len(set(levels)) != len(levels)):
        raise ValueError("required_levels must list unique column numbers from 1 to 11")
    normalized = {"required_levels": sorted(levels)}
    for name in ("max_median_abs_relative_error", "max_cv", "blank_abs_max"):
        value = policy[name]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} must be finite and nonnegative")
        normalized[name] = float(value)
    return normalized


def read_measurements(path):
    wells = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames is None or sorted(reader.fieldnames) != sorted(FIELDS):
            raise ValueError(f"CSV header must contain {', '.join(FIELDS)}")
        for record in reader:
            if None in record or None in record.values():
                raise ValueError(f"Incorrect number of CSV fields on line {reader.line_num}")
            well = record["well"].strip().upper()
            if well not in WELLS or well in wells:
                raise ValueError(f"Unknown or duplicate well {well!r} on line {reader.line_num}")
            status = record["range_status"].strip()
            if status not in STATUSES:
                raise ValueError(f"{well}: choose one of {', '.join(STATUSES)}")
            cell = record["stock_fraction"].strip()
            try:
                value = float(cell) if cell else None
            except ValueError as exc:
                raise ValueError(f"{well}: stock_fraction must be numeric") from exc
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{well}: stock_fraction must be finite")
            if value is None and status == "quantified":
                raise ValueError(f"{well}: a quantified well requires stock_fraction")
            wells[well] = (status, value)
    absent = [well for well in WELLS if well not in wells]
    if absent:
        raise ValueError(f"Missing wells: {', '.join(absent)}")
    return wells


def within(value, limit):
    return value is not None and (value <= limit or math.isclose(value, limit, rel_tol=1e-12))


def evaluate(path, policy):
    """Return a JSON-compatible score, or raise ValueError for invalid inputs."""
    policy = validate_policy(policy)
    wells = read_measurements(path)
    required = policy["required_levels"]
    levels = []
    required_errors = []
    for col in range(1, 12):
        target = 2.0 ** (1 - col)
        cells = [wells[f"{row}{col}"] for row in ROWS]
        counts = {kind: sum(status == kind for status, _ in cells) for kind in STATUSES}
        values = [value for status, value in cells if status == "quantified"]
        signed_errors = [value / target - 1 for value in values]
        if any(not math.isfinite(error) for error in signed_errors):
            raise ValueError(f"Column {col}: measurement exceeds supported numeric range")
        abs_errors = [abs(error) for error in signed_errors]
        error = statistics.median(abs_errors) if values else None
        mean = statistics.mean(values) if values else None
        cv = statistics.stdev(values) / mean if len(values) >= 2 and mean > 0 else None
        complete = len(values) == len(ROWS)
        passed = (complete and within(error, policy["max_median_abs_relative_error"])
                  and within(cv, policy["max_cv"]))
        levels.append({
            "column": col, "target_stock_fraction": target, "required": col in required,
            **counts, "median_stock_fraction": statistics.median(values) if complete else None,
            "median_relative_bias": statistics.median(signed_errors) if complete else None,
            "median_abs_relative_error": error, "cv": cv, "passed": passed,
        })
        if col in required:
            required_errors.extend(abs_errors)

    adjacent_factors = []
    for source, destination in zip(levels, levels[1:]):
        upstream = source["median_stock_fraction"]
        downstream = destination["median_stock_fraction"]
        factor = None
        if upstream is not None and downstream is not None and downstream > 0:
            factor = upstream / downstream
            if not math.isfinite(factor):
                raise ValueError("Dilution factor exceeds supported numeric range")
        adjacent_factors.append({"from_column": source["column"], "to_column": destination["column"],
                                 "factor": factor})

    blanks = {f"{row}12": wells[f"{row}12"] for row in ROWS}
    blank_failures = [
        well for well, (status, value) in blanks.items()
        if status == "above_range" or value is None or not within(abs(value), policy["blank_abs_max"])
    ]
    blank_values = [abs(value) for _, value in blanks.values() if value is not None]
    required_count = len(required) * len(ROWS)
    full_curve = len(required) == len(levels)
    return {
        "objective": ("11-point curve" if full_curve else
                      "Prespecified columns " + ", ".join(str(col) for col in required)),
        "passed": not blank_failures and all(level["passed"] for level in levels if level["required"]),
        "full_curve_passed": full_curve and not blank_failures and all(level["passed"] for level in levels),
        "policy": policy,
        "fully_quantified_levels": sum(level["quantified"] == len(ROWS) for level in levels),
        "total_dye_levels": len(levels), "adjacent_dilution_factors": adjacent_factors,
        "quantified_wells": sum(level["quantified"] for level in levels), "total_dye_wells": 88,
        "required_quantified_wells": len(required_errors), "required_total_wells": required_count,
        "required_mean_abs_relative_error": (
            statistics.mean(required_errors) if len(required_errors) == required_count else None
        ),
        "levels": levels,
        "blank": {
            "passed": not blank_failures, "failed_wells": blank_failures,
            "max_abs_stock_fraction": max(blank_values, default=None),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("template", "Write a blank 96-well measurement CSV"),
                            ("policy-template", "Write editable example policy JSON")):
        commands.add_parser(name, help=help_text).add_argument("--out", type=Path, required=True)
    score = commands.add_parser("score", help="Evaluate a complete calibrated plate")
    score.add_argument("--measurements", type=Path, required=True)
    score.add_argument("--policy", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "template":
            with args.out.open("x", newline="", encoding="utf-8") as output:
                writer = csv.writer(output)
                writer.writerow(FIELDS)
                writer.writerows((well, "", "") for well in WELLS)
        elif args.command == "policy-template":
            with args.out.open("x", encoding="utf-8") as output:
                output.write(json.dumps(DEFAULT_POLICY, indent=2) + "\n")
        else:
            result = evaluate(args.measurements, json.loads(args.policy.read_text(encoding="utf-8")))
            print(json.dumps(result, indent=2, allow_nan=False))
            return 0 if result["passed"] else 1
    except (ValueError, OSError, csv.Error, OverflowError) as exc:
        parser.exit(2, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
