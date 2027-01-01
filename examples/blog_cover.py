"""Draw a 1000x420 blog cover using nothing but blazon.

    python examples/blog_cover.py cover.png --title "Hello, world" --chips one two
"""

from __future__ import annotations

import argparse
import random

import kxco_blazon as blazon
from kxco_blazon import AIImage

W, H = 1000, 420
TOP, BOTTOM = (10, 14, 26), (16, 24, 44)
TEAL, INDIGO = (94, 234, 212), (129, 140, 248)
TEXT, MUTED, CHIP = (241, 245, 249), (148, 163, 184), (36, 48, 78)
MARGIN = 56


def lattice(seed: int) -> AIImage:
    """Skewed grid of faint dots with one short path lit up."""
    rnd = random.Random(seed)
    layer = AIImage.new(W, H, (0, 0, 0, 0))
    points = {}
    for i in range(-10, 30):
        for j in range(-2, 14):
            x, y = 520 + i * 46 + j * 18, j * 40 - 10
            if 0 <= x <= W and 0 <= y <= H:
                points[i, j] = (x, y)
    for (i, j), (x, y) in points.items():
        alpha = int(70 * min(1, max(0, (x - 480) / 260)))
        for step in ((1, 0), (0, 1)):
            other = points.get((i + step[0], j + step[1]))
            if other and rnd.random() < 0.55:
                layer = layer.draw_line([(x, y), other], (*INDIGO, int(alpha * 0.6)))
        layer = layer.draw_circle(x, y, 2.2, (*TEAL, int(alpha * 1.6)))

    at = rnd.choice([k for k, (x, y) in points.items() if 700 < x < 860 and 60 < y < 300])
    path = [points[at]]
    for _ in range(7):
        steps = [(at[0] + dx, at[1] + dy) for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1))]
        at = rnd.choice([s for s in steps if s in points])
        path.append(points[at])
    glow = AIImage.new(W, H, (0, 0, 0, 0)).draw_line(path, (*TEAL, 180), 6).blur(8)
    layer = layer.alpha_composite(glow).draw_line(path, (*TEAL, 230), 2)
    for x, y in path:
        layer = layer.draw_circle(x, y, 4, TEAL)
    return layer


def pill(
    img: AIImage, x: int, y: int, text: str, font: str, fg: tuple, bg: tuple
) -> tuple[AIImage, int]:
    """Label on a rounded background. Returns the image and the right edge."""
    w, h = blazon.measure_text(text, 15, font=font)
    width, height = w + 28, 27
    img = img.draw_rounded_rect(x, y, width, height, height / 2, bg)
    return img.draw_text(text, x + 14, y + (height - h) // 2, 15, fg, font=font), x + width


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output")
    parser.add_argument("--title", default="Your first post-quantum signature and key exchange")
    parser.add_argument("--label", default="POST-QUANTUM CRYPTO IN NODE.JS  ·  PART 1")
    parser.add_argument("--chips", nargs="*", default=["ML-DSA · FIPS 204", "ML-KEM · FIPS 203"])
    parser.add_argument("--code", default="$ node sign.mjs   →   valid: true")
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--bold", default="bold", help="font name or path for the title")
    parser.add_argument("--semibold", default="bold", help="font name or path for labels")
    parser.add_argument("--mono", default="mono", help="font name or path for the code line")
    args = parser.parse_args()

    img = AIImage.gradient(W, H, TOP, BOTTOM).alpha_composite(lattice(args.seed))
    img, _ = pill(img, MARGIN, 48, args.label, args.semibold, TOP, TEAL)

    title = dict(font=args.bold, max_width=600)
    size = 46
    while size > 20 and blazon.measure_text(args.title, size, **title)[1] > 190:
        size -= 1
    img = img.draw_text(args.title, MARGIN, 104, size, TEXT, **title)
    y = 104 + blazon.measure_text(args.title, size, **title)[1]

    x = MARGIN
    for chip in args.chips:
        img, right = pill(img, x, y + 16, chip, args.semibold, TEXT, CHIP)
        x = right + 10
    img.draw_text(args.code, MARGIN, H - 52, 17, MUTED, font=args.mono).save(args.output)


if __name__ == "__main__":
    main()
