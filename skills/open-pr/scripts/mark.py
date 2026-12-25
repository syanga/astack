import argparse
import base64
from pathlib import Path
import struct


def capture(path):
    data = path.read_bytes()
    if len(data) < 33 or not data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"):
        raise ValueError(f"Expected a PNG screenshot at {path}")
    width, height = struct.unpack(">II", data[16:24])
    if not width or not height:
        raise ValueError(f"Empty screenshot at {path}")
    return width, height, base64.b64encode(data).decode("ascii")


def panel(title, image, left, boxes):
    width, height, data = image
    yield f'<text x="{left}" y="42" font-size="30">{title}</text>'
    yield (f'<image x="{left}" y="64" width="{width}" height="{height}" '
           f'xlink:href="data:image/png;base64,{data}"/>')
    for number, box in enumerate(boxes, 1):
        if box == "-":
            continue
        x, y, w, h = map(int, box.split(","))
        if not (0 <= x < x + w <= width and 0 <= y < y + h <= height):
            raise ValueError(f"{title} box {number} must fit within {width}x{height} pixels")
        x += left
        y += 64
        for color, thickness in [("white", 8), ("#bf1642", 4)]:
            yield (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="none" '
                   f'stroke="{color}" stroke-width="{thickness}"/>')
        cx = x - 18
        yield f'<circle cx="{cx}" cy="{y}" r="17" fill="#bf1642" stroke="white" stroke-width="2"/>'
        yield f'<text x="{cx}" y="{y + 7}" text-anchor="middle" fill="white">{number}</text>'


def comparison(before, after, boxes):
    if ["-", "-"] in boxes:
        raise ValueError("Each --box needs at least one rectangle")
    after_x = max(120, before[0]) + 88
    width = after_x + max(120, after[0]) + 32
    height = max(before[1], after[1]) + 88
    left, right = zip(*boxes)
    return "\n".join([
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'font-family="sans-serif" font-size="20" font-weight="bold">',
        '<rect width="100%" height="100%" fill="white"/>',
        *panel("Before", before, 40, left),
        *panel("After", after, after_x, right),
        '</svg>',
    ])


def main():
    parser = argparse.ArgumentParser(description="Compare two PNG screenshots in a new SVG file.")
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--box", nargs=2, action="append", required=True, metavar=("BEFORE", "AFTER"),
                        help="Give x,y,width,height in pixels from the top left, or - for a missing side.")
    args = parser.parse_args()
    try:
        svg = comparison(capture(args.before), capture(args.after), args.box)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(svg)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
