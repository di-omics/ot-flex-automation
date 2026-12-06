# /// script
# requires-python = ">=3.10"
# dependencies = ["Pillow==11.3.0"]
# ///
"""Extract central-well optical signals from an existing fixed-camera plate photo."""

import argparse
import csv
import hashlib
import json
import math
import random
import statistics
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

WELLS = [f"{row}{col}" for row in "ABCDEFGH" for col in range(1, 13)]


def point(text):
    try:
        x, y = (float(value) for value in text.split(","))
        if not all(map(math.isfinite, (x, y))):
            raise ValueError
        return x, y
    except ValueError:
        raise argparse.ArgumentTypeError("Use finite pixel coordinates X,Y") from None


def centers(corners):
    """Map the plate to the image by a four-corner projective transform."""
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = corners
    turns = []
    for i in range(4):
        a, b, c = (corners[(i + j) % 4] for j in range(3))
        turns.append((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]))
    if not (min(turns) > 0 or max(turns) < 0):
        raise ValueError("Corners must follow the well centers A1, A12, H12, H1")
    dx1, dx2, dx3 = x1 - x2, x3 - x2, x0 - x1 + x2 - x3
    dy1, dy2, dy3 = y1 - y2, y3 - y2, y0 - y1 + y2 - y3
    det = dx1 * dy2 - dx2 * dy1
    g = (dx3 * dy2 - dx2 * dy3) / det
    h = (dx1 * dy3 - dx3 * dy1) / det
    grid = {}
    for well in WELLS:
        u, v = (int(well[1:]) - 1) / 11, (ord(well[0]) - ord("A")) / 7
        scale = 1 + g * u + h * v
        grid[well] = (
            (x0 + (x1 - x0 + g * x1) * u + (x3 - x0 + h * x3) * v) / scale,
            (y0 + (y1 - y0 + g * y1) * u + (y3 - y0 + h * y3) * v) / scale,
        )
    return grid


def standard_map():
    # Independent fit and holdout preparations share the same known levels.
    levels = [1.25] + [2.0**-i for i in range(12)]
    labels = [
        (split, level)
        for split in ("fit", "holdout")
        for level in levels
        for _ in range(2)
    ]
    labels += [(split, 0.0) for split in ("fit", "holdout") for _ in range(3)]
    rng = random.Random(45)
    wells = rng.sample(WELLS, len(labels))
    return sorted(zip(wells, labels), key=lambda pair: WELLS.index(pair[0]))


def open_photo(path):
    with Image.open(path) as photo:
        return ImageOps.exif_transpose(photo).copy()


def optical_band(photo, channel):
    if channel == "gray16":
        if photo.mode not in {"I;16", "I;16B", "I;16L"}:
            raise ValueError("gray16 requires an unsigned 16-bit grayscale image")
        return photo, 65535
    if photo.mode not in {"RGB", "RGBA"}:
        raise ValueError("R, G and B require an 8-bit RGB image")
    return photo.getchannel(channel), 255


def extract(args):
    photo = open_photo(args.image)
    layout = json.loads(args.layout.read_text())
    if list(photo.size) != layout["size"]:
        raise ValueError(
            "Image dimensions differ from the registered, oriented reference"
        )
    band, ceiling = optical_band(photo, layout["channel"])
    grid = centers(layout["corners"])
    std = {}
    if args.standards_map:
        with args.standards_map.open(newline="") as stream:
            for row in csv.DictReader(stream):
                well = row["well"]
                if (
                    well in std
                    or well not in grid
                    or row["split"] not in {"fit", "holdout"}
                ):
                    raise ValueError("Invalid or duplicate standards-map entry")
                std[well] = [row["split"], row["known_fraction"]]
        if not std:
            raise ValueError("Empty standards map")
    overlay = (
        band.point(lambda v: v / 256).convert("L").convert("RGB")
        if layout["channel"] == "gray16"
        else photo.convert("RGB")
    )
    draw = ImageDraw.Draw(overlay)
    output = []
    for well, (cx, cy) in grid.items():
        if args.standards_map and well not in std:
            continue
        pitch = min(math.dist((cx, cy), p) for key, p in grid.items() if key != well)
        radius = int(0.2 * pitch)
        x, y = round(cx), round(cy)
        if (
            radius < 2
            or x - radius < 0
            or y - radius < 0
            or x + radius >= photo.width
            or y + radius >= photo.height
        ):
            raise ValueError(
                f"{well}: central well region too small or outside the image"
            )
        pixel_values = [
            band.getpixel((x + i, y + j))
            for i in range(-radius, radius + 1)
            for j in range(-radius, radius + 1)
            if i * i + j * j <= radius * radius
        ]
        # Trim reflections and isolated dark pixels while preserving sub-code averages.
        pixel_values.sort()
        trim = len(pixel_values) // 10
        central = pixel_values[trim:-trim]
        if central[0] <= 0 or central[-1] >= ceiling:
            raise ValueError(
                f"{well}: clipped central signal; this exposure cannot quantify this plate"
            )
        signal = -math.log10(statistics.mean(central) / ceiling)
        output.append(std.get(well, [well]) + [signal])
        draw.ellipse(
            (x - radius, y - radius, x + radius, y + radius), outline="lime", width=1
        )
        draw.text((x + radius, y - radius), well, fill="red")
    if args.overlay and args.overlay.exists():
        raise ValueError("Choose a new overlay path")
    with args.output.open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["split", "known_fraction", "signal"] if std else ["well", "signal"]
        )
        writer.writerows(output)
    if args.overlay:
        overlay.save(args.overlay)
    print(f"Optics ID {hashlib.sha256(args.layout.read_bytes()).hexdigest()}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    mapping = commands.add_parser(
        "standards-map", help="Prepare the 58-well reference plate map"
    )
    mapping.add_argument("--output", required=True, type=Path)
    register = commands.add_parser(
        "register", help="Record fixed camera geometry from a plate image"
    )
    register.add_argument("image", type=Path)
    register.add_argument(
        "--corners",
        required=True,
        nargs=4,
        type=point,
        metavar="X,Y",
        help="Pixel centers in EXIF-oriented image, in order A1 A12 H12 H1",
    )
    register.add_argument("--channel", choices=["R", "G", "B", "gray16"], default="R")
    register.add_argument("--output", required=True, type=Path)
    extract_cli = commands.add_parser("extract")
    extract_cli.add_argument("image", type=Path)
    extract_cli.add_argument("--layout", required=True, type=Path)
    extract_cli.add_argument("--output", required=True, type=Path)
    extract_cli.add_argument(
        "--overlay", type=Path, help="Save a labeled PNG for alignment checks"
    )
    extract_cli.add_argument("--standards-map", type=Path)
    args = cli.parse_args()
    try:
        if args.command == "standards-map":
            with args.output.open("x", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["well", "split", "known_fraction"])
                writer.writerows((well, *label) for well, label in standard_map())
        elif args.command == "register":
            photo = open_photo(args.image)
            size = photo.size
            optical_band(photo, args.channel)
            centers(args.corners)
            if any(
                not (0 <= x < size[0] and 0 <= y < size[1]) for x, y in args.corners
            ):
                raise ValueError("A corner falls outside the image")
            with args.output.open("x") as stream:
                json.dump(
                    {"size": size, "corners": args.corners, "channel": args.channel},
                    stream,
                    indent=2,
                )
                stream.write("\n")
        else:
            extract(args)
    except (OSError, KeyError, ValueError) as exc:
        cli.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()
