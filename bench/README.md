# bench - ready-to-run protocols for the Opentrons App

The generated examples from `orchestration/portable` are committed here so they can be
**downloaded and imported into the Opentrons App directly** (no terminal,
no Python). Regenerate with, e.g.:

```bash
python -m orchestration.portable.render --target opentrons --example hello --mount left --out bench/hello_water_flex.py
```

## Food-dye serial dilution

[Download the standalone Flex protocol](food_dye_serial_dilution_flex.py). It makes an 11-point, twofold dilution in each of eight replicate rows. Column 12 is a separate water blank. The simulator and the robot use this exact file.

| Column | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Fraction of working stock | 1 | 1/2 | 1/4 | 1/8 | 1/16 | 1/32 | 1/64 | 1/128 | 1/256 | 1/512 | 1/1024 | 0 |

All 96 wells finish at 80 µL. Each row has ten 80 µL transfers between dye levels.

### Simulate and prepare the comparison

Run this from the repository root with [uv](https://docs.astral.sh/uv/) installed. Use a new output directory for each run.

```sh
sh bench/run_food_dye.sh generated/dye-run-01
```

The command runs the Opentrons engine on the importable file, audits volumes and dye fractions, and creates a blinded packet of synthetic plate readings with a separate grading key. It also scores a deterministic reference method. Physical dispensing accuracy requires a bench measurement.

### Studio 45 setup

| Position | Load | Starting condition |
| --- | --- | --- |
| Left mount | Flex 8-channel 1000 µL pipette | Installed and calibrated |
| A2 and B3 | Opentrons Flex 200 µL **filter** tips | Two full 96-tip racks, 184 tips used |
| B2 | NEST 96-well 200 µL flat plate, 701011 | Empty and unlidded |
| D2 | NEST 12-well 15 mL reservoir, 360102 | 12 mL water in A1, 5 mL mixed working dye stock in A2, A12 empty for liquid waste |
| A3 | Flex trash bin | Installed |

Use one food color. Record how you made the working stock. Choose a shade that keeps the stock within the camera or reader's measurable range. The plate fractions above are relative to that working stock. Check the physical plate and reservoir against the listed definitions before importing the file and completing Labware Position Check. This protocol uses the pipette only.

Film the plate with A1 visible and lock the viewpoint, lighting and exposure. Capture an empty-plate image and a final image under the same settings. Record the run ID, protocol hash, dye preparation and the filenames together. To quantify the curve, measure independently prepared reference dilutions at the same volume with the same optics. Use the separate water blank to estimate background. Report low-end readings that overlap the blank as below the measurement limit, even when the simulated concentrations are distinct.

### Opus 5.5 versus Astra 6.2

The first head-to-head tests whether a model can detect a partial transfer and locate the affected row and column step. Each packet mixes clean plates with simulated faults. A fault changes one transfer on one row and propagates through its downstream wells. Hardware always runs the intended dilution.

Give only `challenge/packet.json` to each model in a fresh session with the same instructions, tools, token limit and attempt count. Keep the grading key, generator and reference score outside those sessions. Save the original JSON replies as separate files and record the exact model identifiers, settings and elapsed times. From the repository root, score the pair with:

```sh
python3 bench/dye_benchmark.py score \
  --packet generated/dye-run-01/challenge/packet.json \
  --key generated/dye-run-01/challenge/private/key.json \
  --opus opus-response.json --astra astra-response.json
```

The report gives each model's clean classifications, detected faults, exact localizations and paired wins. Treat the eight replicates on a physical plate as one run when reporting bench repeatability. Keep physical measurements and their reference labels separate from simulated challenge scores.

## hello_water_flex.py - Phase-0 motion test

The smallest real test: pick up tips, move 50 uL water from reservoir A1 into
column 1 of the sample plate, drop tips. No reagents, no pauses. Simulates clean.

**Deck:**
| Slot | Labware |
|------|---------|
| A2 | Opentrons Flex 1000 uL tip rack |
| B2 | NEST 96-well PCR plate, full skirt (empty destination) |
| D2 | NEST 12-well reservoir - **water in A1** (use dyed water to see it) |
| A3 | trash |

**Pipette mount:** this artifact is rendered for the **left mount**. Re-render
for a different mount with `--mount right`.

**Run:** import in the App -> Labware Position Check -> Run. Success = it completes
and water visibly lands in the 8 wells of column 1.

> Labware is NEST (`nest_96_wellplate_100ul_pcr_full_skirt`,
> `nest_12_reservoir_15ml`). If your physical plate/reservoir differ, the import
> will mismatch - swap the load names in the spec and re-render.

## whole_genome_seq_full_flex.py - synthetic WGS choreography

This generated artifact uses water only and uniform synthetic transfers. It
exercises generic input-preparation, genome-amplification,
library-construction, PCR-enrichment, cleanup, and output-transfer boundaries.
It contains no biological method volume, thermal program, cleanup ratio, or QC
threshold. Render a controlled local spec instead of modifying this artifact
for biological work.
