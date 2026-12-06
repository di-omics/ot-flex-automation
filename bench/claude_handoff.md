# Claude pre-studio handoff

Paste the following into Claude Code. This is the shared engineering preparation, ahead of the scored model sessions.

> Work from `di-omics/ot-flex-automation`, PR #3, branch `codex/flex-dye-dilution`. Read `bench/studio45.md` and `bench/public_transfer_prior.md`. Prepare the Studio 45 food-dye benchmark so the operator can arrive with a standard 96-well plate, deep-well plate and 12-well reservoir, check the physical fit on site, and run the agreed protocol. Keep all preparation offline.
>
> First, run `sh bench/prepare_plate_race.sh generated/claude-preflight` and the tests in the operator guide. Verify eight rows of eleven twofold levels from stock to 1/1024, a column-12 water blank, and 80 µL in every well. Confirm that both arms will receive the same protocol hash, simulation, public papers and pass policy.
>
> Review public experimental data for aqueous serial dilutions. Identify the closest instrument, volumes, tips, mixing and readout, and record where each differs from ours. Reproduce the published dilution-factor sensitivity example. Find any independent Flex data at 80 µL that would change the prediction. Use citations and keep manufacturer specifications, measurements and extrapolations identifiable. State what observations on the real plate would falsify the transfer hypothesis.
>
> Rehearse the full measurement path on synthetic images, including a first-plate pass, a missed low-end level and an aborted run. Verify that camera saturation and missing evidence cannot produce a pass, aborts count, and time-to-pass stays empty until QC passes. Identify the smallest remaining preparation gap, implement it on a separate branch, and report the exact command, test result and any remaining physical dependency.
>
> Prepare a one-page bench card with an A1 orientation sketch, deck loading, quantities for both arms, independent reference preparation, fixed camera settings, and the order of operator commands. The deep-well plate is for off-deck prep. Resolve physical fit on arrival. Preserve model blinding, identical budgets, private forecasts and isolated feedback. Start without reinforcement learning; report real results only from operator-recorded physical runs.
>
> Finish with the commands to run on arrival and a clear list of items the studio needs to supply. Keep actual participant forecasts, run logs and photos private. Hold the two scored model sessions fresh so neither receives private context from development.

The separate [competitor prompt](public_transfer_prior.md#private-forecast-for-each-model) is identical for Opus 5.5 and Astra 6.2.
