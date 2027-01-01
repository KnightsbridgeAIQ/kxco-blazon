"""Compare Blazon with Pillow on synthetic photos.

    pip install kxco-blazon pillow
    python benchmarks/bench_vs_pillow.py

Pillow releases the GIL while decoding and resizing, so the batch section also
times it on a thread pool. That row, not the plain loop, is the fair comparison.
"""

from __future__ import annotations

import argparse
import os
import platform
import statistics
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import PIL
from PIL import Image

import kxco_blazon as blazon

LANCZOS = Image.Resampling.LANCZOS


def make_photo(rng: np.random.Generator, width: int, height: int) -> Image.Image:
    """Smooth shapes plus a little grain, which compresses much like a photo."""
    coarse = rng.integers(0, 256, (height // 64, width // 64, 3), dtype=np.uint8)
    base = np.asarray(Image.fromarray(coarse).resize((width, height), Image.Resampling.BICUBIC))
    grain = rng.normal(0, 6, (height, width, 1))
    return Image.fromarray(np.clip(base + grain, 0, 255).astype(np.uint8))


def measure(fn: Callable[[], object], repeats: int) -> float:
    """Median wall time in milliseconds, after one warm-up call."""
    fn()
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        fn()
        times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times)


def report(title: str, rows: list[tuple[str, float]]) -> None:
    baseline = rows[0][1]
    print(f"\n### {title}\n")
    print("| Implementation | Median | Speed-up |")
    print("|---|---:|---:|")
    for name, ms in rows:
        print(f"| {name} | {ms:.1f} ms | {baseline / ms:.1f}x |")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--images", type=int, default=50)
    parser.add_argument("--source", type=int, nargs=2, default=(2048, 1536), metavar=("W", "H"))
    parser.add_argument("--target", type=int, nargs=2, default=(1024, 768), metavar=("W", "H"))
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    width, height = args.target
    cores = os.cpu_count() or 1

    print(f"Blazon {blazon.__version__}, Pillow {PIL.__version__}, NumPy {np.__version__}")
    print(f"Python {platform.python_version()}, {platform.system()}, {cores} logical CPUs")
    print(f"JPEG {args.source[0]}x{args.source[1]} -> {width}x{height}, Lanczos")

    with tempfile.TemporaryDirectory() as folder:
        rng = np.random.default_rng(0)
        paths = []
        for i in range(args.images):
            path = Path(folder) / f"{i:04}.jpg"
            make_photo(rng, *args.source).save(path, quality=90)
            paths.append(path)

        def pillow_array(path: Path) -> np.ndarray:
            with Image.open(path) as im:
                return np.asarray(im.convert("RGB").resize((width, height), LANCZOS))

        with Image.open(paths[0]) as im:
            pil = im.convert("RGB")
        ours = blazon.open(paths[0])
        many = args.repeats * 4

        report(
            "Single image: resize only",
            [
                ("Pillow", measure(lambda: pil.resize((width, height), LANCZOS), many)),
                ("Blazon", measure(lambda: ours.resize(width, height), many)),
            ],
        )
        report(
            "Single image: decode, resize, to NumPy",
            [
                ("Pillow", measure(lambda: pillow_array(paths[0]), many)),
                (
                    "Blazon",
                    measure(lambda: blazon.open(paths[0]).resize(width, height).to_numpy(), many),
                ),
            ],
        )

        def planar(batch: np.ndarray) -> np.ndarray:
            return np.ascontiguousarray(batch.transpose(0, 3, 1, 2), dtype=np.float32) / 127.5 - 1

        with ThreadPoolExecutor(cores) as threads:

            def loop() -> np.ndarray:
                return np.stack([pillow_array(p) for p in paths])

            def threaded() -> np.ndarray:
                return np.stack(list(threads.map(pillow_array, paths)))

            report(
                f"{args.images} images: decode, resize, to one NHWC uint8 array",
                [
                    ("Pillow, loop", measure(loop, args.repeats)),
                    (f"Pillow, {cores} threads", measure(threaded, args.repeats)),
                    (
                        "blazon.batch_to_numpy",
                        measure(
                            lambda: blazon.batch_to_numpy(paths, width, height), args.repeats
                        ),
                    ),
                ],
            )
            report(
                f"{args.images} images: decode, resize, to NCHW float32 in [-1, 1]",
                [
                    (
                        f"Pillow, {cores} threads + NumPy",
                        measure(lambda: planar(threaded()), args.repeats),
                    ),
                    (
                        "blazon.batch_to_nchw",
                        measure(
                            lambda: blazon.batch_to_nchw(paths, width, height, "neg_one_one"),
                            args.repeats,
                        ),
                    ),
                ],
            )


if __name__ == "__main__":
    main()
