#!/bin/sh
# Prepare identical public inputs; no hardware connection or competitive clock.
set -eu
if [ "$#" -ne 1 ]; then
    echo "Usage: sh bench/prepare_plate_race.sh NEW_DIRECTORY" >&2
    exit 2
fi
command -v uv >/dev/null || { echo "Install uv to run the pinned Flex simulator." >&2; exit 2; }
scripts=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1
umask 077
mkdir -p -- "$(dirname -- "$out")"
mkdir -- "$out"
public=$out/public-start
mkdir -- "$public"
cp "$scripts/food_dye_serial_dilution_flex.py" "$scripts/public_transfer_prior.md" "$public/"
uv run --script "$scripts/verify_food_dye.py" "$public/food_dye_serial_dilution_flex.py" --output "$public/simulation.json"
python3 "$scripts/plate_accuracy.py" policy-template --out "$public/policy.json"
uv run --script "$scripts/plate_photo.py" standards-map --output "$out/standards-map.csv"
python3 - "$public" <<'PY'
import hashlib
from pathlib import Path
import sys

directory = Path(sys.argv[1])
files = sorted(directory.iterdir())
with (directory / "SHA256SUMS").open("x") as manifest:
    for path in files:
        manifest.write(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n")
PY
echo "Ready. Give both models the contents of $public and a common cap of three real attempts per arm."
echo "The standards map is for the operator. The physical clock has not started."
