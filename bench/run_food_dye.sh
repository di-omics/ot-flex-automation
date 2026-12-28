#!/bin/sh
# Simulate the importable Flex protocol and prepare one matched model challenge.
set -eu
if [ "$#" -ne 1 ]; then
    echo "Usage: sh bench/run_food_dye.sh NEW_RUN_DIRECTORY" >&2
    exit 2
fi
command -v uv >/dev/null || { echo "Install uv to run the pinned simulator." >&2; exit 2; }
scripts=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
run_dir=$1
umask 077
mkdir -p -- "$(dirname -- "$run_dir")"
mkdir -- "$run_dir" || { echo "Choose a new run directory." >&2; exit 1; }

uv run --script "$scripts/verify_food_dye.py" --output "$run_dir/simulation.json"
python3 "$scripts/dye_benchmark.py" generate --out "$run_dir/challenge" --pairs 10
python3 "$scripts/dye_benchmark.py" baseline \
    --packet "$run_dir/challenge/packet.json" \
    --key "$run_dir/challenge/private/key.json" > "$run_dir/reference-score.json"
echo "Reference score: $run_dir/reference-score.json"
echo "Give each model only $run_dir/challenge/packet.json"
