# Studio 45 · 11-point sim-to-real benchmark

**Question.** Given public measurements and the same verified simulation, how accurately can Opus 5.5 and Astra 6.2 predict the first physical plate? If a plate fails, how much time and how many real starts does each arm need to reach the same accuracy target using ordinary troubleshooting? Use an independent plate per arm and leave reinforcement learning off.

## Before the studio

```sh
RUN=generated/studio45
sh bench/prepare_plate_race.sh "$RUN"
uv run --no-project --python 3.12 --with Pillow==11.3.0 python -m unittest discover -s bench
```

Give each model **only** the identical `public-start/` folder in a fresh session. Agree the same tools, time budget, three-start cap, and operator assistance. Save the two forecasts privately as `$RUN/opus.txt` and `$RUN/astra.txt` before disclosing any site measurements. Keep the dated forecasts and exact provider model IDs. [Public evidence and identical forecast prompt](public_transfer_prior.md)

**Passing rule.** The proposed engineering gate requires eight quantified wells at each of the 11 levels, median absolute relative concentration error ≤15% and within-level sample CV ≤15% at each level, plus eight blanks within 1/2048 of working stock. These thresholds are benchmark choices. Freeze them before either model forecasts. Report quantifiable coverage, per-level error and CV, and mean absolute relative error across all 88 dye wells when all are measurable. Below-range signals stay in the denominator. Physical volume accuracy would require a separate measurement.

## What to bring and load

| Position | Item | Setup |
| --- | --- | --- |
| Left mount | Flex 8-channel 1000 µL pipette | Check mount and calibration |
| A2 and B3 | Two full racks of Flex 200 µL filter tips | 184 tips per physical plate |
| B2 | Standard 96-well plate | Clear, flat-bottom, unlidded, empty. A1 at the marked corner |
| D2 | 12-well reservoir | Trough A1: 12 mL water. A2: 5 mL mixed working dye stock. A12: empty for 640 µL waste |
| A3 | Flex trash bin | Installed |
| Off deck | Deep-well plate | Optional working-stock prep and staging |

The simulation uses the NEST 200 µL flat plate and 12 × 15 mL reservoir definitions. Check the physical labware fit and well depth **on arrival** with Labware Position Check. If definitions differ, match them, update the verifier's deck expectation, re-simulate once and issue the same new baseline to both arms. Peak plate volume is 160 µL per well. The reservoir trough must accommodate all eight channels and the starting fill.

For one attempt per arm bring **two run plates, four full tip racks and one additional matching plate for standards**, plus water, a single dye color, manual pipette and tips, camera, fixed mount and uniform backlight. Budget 12 full tip racks and six run plates if both arms use all three starts. At each run reset the deck, use fresh tips and restore the specified reservoir loads.

| Plate columns across each of A–H | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Fraction of working stock | 1 | 1/2 | 1/4 | 1/8 | 1/16 | 1/32 | 1/64 | 1/128 | 1/256 | 1/512 | 1/1024 | Water |

## Common optical qualification

1. Use the generated `standards-map.csv` to load **a separate plate** at 80 µL per assigned well. It assigns 58 wells across two independently prepared sets. Each set includes water, 1.25× working stock, 1× through 1/1024, and 1/2048. Make the working stock from a stronger parent so the upper guard can be prepared independently. Make the holdout set separately from the fit set. Record preparation IDs, volumes, stock recipe and plate orientation.
2. Lock plate position, illumination, image encoding, focus, exposure and white balance for all photos. Use unsaturated images; a phone photo may resolve only part of the range. Use the red channel for blue dye if the standards support that choice. Monochrome 16-bit PNG/TIFF from a suitable camera is also supported (`--channel gray16`). Save original images, camera settings and labeled overlays. A shifted plate requires realignment to the registered position before measuring.
3. Set four pixel-center coordinates from the reference image in EXIF-corrected orientation. In the following commands, `A1`, `A12`, `H12`, `H1` are shell variables containing the observed `x,y` values. `REF` points to the reference image. No example coordinates are built in.

```sh
uv run --script bench/plate_photo.py register "$REF" --corners "$A1" "$A12" "$H12" "$H1" \
  --channel R --output "$RUN/layout.json"
uv run --script bench/plate_photo.py extract "$REF" --layout "$RUN/layout.json" \
  --standards-map "$RUN/standards-map.csv" --output "$RUN/standards.csv" --overlay "$RUN/reference-overlay.png"
OPTICS=$(shasum -a 256 "$RUN/layout.json" | cut -d' ' -f1)
python3 bench/dye_calibration.py fit "$RUN/standards.csv" --optics-id "$OPTICS" --output "$RUN/calibration.json"
```

Inspect the overlay against all assigned wells. Calibration fits a blank-anchored line to the references, checks independent holdout recovery and evaluates blank noise. If calibration fails, keep the images and record which levels failed. A documented, standards-only narrower calibration can describe readable levels; the registered 11-level gate still applies. If the optics cannot qualify at all, record the shared setup time and the measurement limitation. A physical dye demonstration can proceed, but it earns no quantitative pass.

## Time and score each physical slot

Measure shared setup and calibration time separately. Set `OPUS_ID` and `ASTRA_ID` to the actual provider IDs and `SETUP_SECONDS` to the measured common setup time. After both forecasts are sealed:

```sh
DB="$RUN/race.sqlite"
python3 bench/plate_race.py init "$DB" --protocol "$RUN/public-start/food_dye_serial_dilution_flex.py" \
  --simulation "$RUN/public-start/simulation.json" --policy "$RUN/public-start/policy.json" \
  --calibration "$RUN/calibration.json" --opus-model-id "$OPUS_ID" --astra-model-id "$ASTRA_ID" \
  --opus-forecast "$RUN/opus.txt" --astra-forecast "$RUN/astra.txt" --common-setup-seconds "$SETUP_SECONDS" --cap 3
python3 bench/plate_race.py packet "$DB" "$RUN/opus-start"
python3 bench/plate_race.py packet "$DB" "$RUN/astra-start"
```

Use the randomized slot order printed by `init`. Counterbalance order across independent blocks. Keep the ledger with the operator; each participant receives its own copy of the common packet and only its own run feedback. `ARM` is `opus-5.5` or `astra-6.2`. Assign a unique operator run ID, e.g. `ID=plate-001`. Start the slot when the bench becomes available, before arm-specific preparation. At each physical start, including one that later aborts, register the attempt.

```sh
python3 bench/plate_race.py start "$DB" "$ARM"
python3 bench/plate_race.py attempt "$DB" "$ARM" --run-id "$ID"
# Operator runs the frozen protocol in the Opentrons App and saves the endpoint image in PHOTO.
uv run --script bench/plate_photo.py extract "$PHOTO" --layout "$RUN/layout.json" \
  --output "$RUN/$ID-signals.csv" --overlay "$RUN/$ID-overlay.png"
python3 bench/plate_race.py finish "$DB" "$ARM" --run-id "$ID" --optics-id "$OPTICS" --signals "$RUN/$ID-signals.csv"
python3 bench/plate_race.py report "$DB" --arm "$ARM"
```

Inspect alignment before finishing QC. If the run or readout cannot be completed, close that start with `finish "$DB" "$ARM" --run-id "$ID" --abort "reason"`. For a retry leave the slot clock running, use a new run ID, and record the arm's conventional adjustment. For changed settings in the protocol, run `uv run --script bench/verify_food_dye.py revised.py --output revised-sim.json` and pass `--protocol revised.py --simulation revised-sim.json --note "change and rationale"` to `attempt`. The shared first attempt and endpoints stay fixed.

After both slots close, run `python3 bench/plate_race.py report "$DB" > "$RUN/results.json"`. Compare the forecasts against the fully quantified level count, individual adjacent dilution factors, column-11 bias, elapsed time through passing QC, and physical starts including aborts. A capped arm with no pass has no time-to-pass value. If both first plates pass unchanged, their measured times describe the shared workflow and operator. More independent blocks are needed to rank model-driven adaptation.

Keep the run ledger, original photos, standards records, QC files, and protocol changes together in the corresponding private Google Drive run folder. Verify that copy before removing local evidence.
