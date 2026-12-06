"""Twofold food-dye dilution for an eight-channel Flex. All volumes are in µL."""

from opentrons import protocol_api


requirements = {"robotType": "Flex", "apiLevel": "2.21"}
metadata = {
    "protocolName": "Studio 45 food-dye serial dilution",
    "description": "Eight replicate rows, eleven dye levels, and a water blank.",
}


def run(protocol: protocol_api.ProtocolContext):
    tip_racks = [
        protocol.load_labware("opentrons_flex_96_filtertiprack_200ul", slot)
        for slot in ("A2", "B3")
    ]
    plate = protocol.load_labware("nest_96_wellplate_200ul_flat", "B2")
    reservoir = protocol.load_labware("nest_12_reservoir_15ml", "D2")
    protocol.load_trash_bin("A3")
    pipette = protocol.load_instrument("flex_8channel_1000", "left", tip_racks=tip_racks)

    water = protocol.define_liquid(
        name="Water", description="Plain water for dilution and blank.", display_color="#A9DDF5"
    )
    dye = protocol.define_liquid(
        name="Dye stock", description="Food dye in water.", display_color="#385C9B"
    )
    reservoir["A1"].load_liquid(liquid=water, volume=12000)
    reservoir["A2"].load_liquid(liquid=dye, volume=5000)

    pipette.flow_rate.aspirate = 30
    pipette.flow_rate.dispense = 50

    def transfer(volume, source, destination, *, mix_after=False):
        pipette.pick_up_tip()
        pipette.aspirate(volume, source)
        pipette.dispense(volume, destination)
        if mix_after:
            pipette.mix(4, 100, destination)
        pipette.drop_tip()

    # The first channel targets row A, so each move fills all eight rows.
    # Keep the tips submerged during a 100 µL mix in a well holding 160 µL.
    for column in range(2, 13):
        transfer(80, reservoir["A1"].bottom(z=1.5), plate[f"A{column}"].bottom(z=0.8))
    transfer(160, reservoir["A2"].bottom(z=1.5), plate["A1"].bottom(z=0.8))

    for column in range(1, 11):
        transfer(
            80,
            plate[f"A{column}"].bottom(z=0.8),
            plate[f"A{column + 1}"].bottom(z=0.8),
            mix_after=True,
        )

    # Equalize column 11 to 80 µL. Column 12 stays a water-only blank.
    transfer(80, plate["A11"].bottom(z=0.8), reservoir["A12"].bottom(z=3))
