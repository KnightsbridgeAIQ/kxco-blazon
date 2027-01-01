from __future__ import annotations

import contextlib
import io
import multiprocessing
import pickle
import struct
import sys
import zlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter, PngImagePlugin

import kxco_blazon as blazon
from kxco_blazon import AIImage


def gradient(width: int, height: int, channels: int = 3) -> np.ndarray:
    y, x = np.mgrid[0:height, 0:width]
    planes = [
        x * 255 // max(width - 1, 1),
        y * 255 // max(height - 1, 1),
        (x + y) * 255 // max(width + height - 2, 1),
        np.full_like(x, 255),
    ]
    return np.stack(planes[:channels], axis=-1).astype(np.uint8)


def solid(width: int, height: int, color: tuple[int, ...]) -> np.ndarray:
    return np.full((height, width, len(color)), color, dtype=np.uint8)


def write_batch(folder: Path, count: int) -> list[Path]:
    paths = []
    for i in range(count):
        path = folder / f"{i}.png"
        Image.fromarray(solid(40 + i, 30, (i * 10, 100, 200))).save(path)
        paths.append(path)
    return paths


# NumPy


@pytest.mark.parametrize("channels", [3, 4])
def test_numpy_round_trip(channels: int) -> None:
    arr = gradient(37, 23, channels)
    img = AIImage.from_numpy(arr)
    assert img.size == (37, 23)
    assert img.channels == channels
    out = img.to_numpy()
    assert out.dtype == np.uint8
    np.testing.assert_array_equal(out, arr)


def test_from_numpy_accepts_non_contiguous_views() -> None:
    arr = gradient(40, 30)[::-1, ::2]
    np.testing.assert_array_equal(AIImage.from_numpy(arr).to_numpy(), arr)


def test_from_numpy_is_independent_of_the_source() -> None:
    arr = gradient(8, 8)
    img = AIImage.from_numpy(arr)
    before = arr.copy()
    arr[:] = 0
    np.testing.assert_array_equal(img.to_numpy(), before)


def test_numpy_view_is_read_only_and_outlives_the_image() -> None:
    arr = gradient(64, 64)
    img = AIImage.from_numpy(arr)
    view = img.to_numpy(copy=False)
    del img
    np.testing.assert_array_equal(view, arr)
    with pytest.raises(ValueError):
        view[0, 0, 0] = 1
    with pytest.raises(ValueError):
        view.flags.writeable = True


@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((4, 4), np.uint8),
        np.zeros((4, 4, 2), np.uint8),
        np.zeros((4, 4, 3), np.float32),
        np.zeros((0, 4, 3), np.uint8),
        "nope",
    ],
)
def test_from_numpy_rejects_unsupported_input(bad: object) -> None:
    with pytest.raises(ValueError):
        AIImage.from_numpy(bad)  # type: ignore[arg-type]


def test_to_chw_ranges() -> None:
    img = AIImage.from_numpy(gradient(5, 4))
    hwc = img.to_numpy().astype(np.float32)
    unit = img.to_chw("zero_one")
    assert unit.shape == (3, 4, 5) and unit.dtype == np.float32
    np.testing.assert_allclose(unit, hwc.transpose(2, 0, 1) / 255, atol=1e-6)
    signed = img.to_chw("neg_one_one")
    np.testing.assert_allclose(signed, hwc.transpose(2, 0, 1) / 127.5 - 1, atol=1e-6)
    with pytest.raises(ValueError):
        img.to_chw("imagenet")  # type: ignore[arg-type]


def test_array_protocol_and_pickle() -> None:
    img = AIImage.from_numpy(gradient(9, 7, 4)).with_metadata({"seed": 7})
    np.testing.assert_array_equal(np.asarray(img), img.to_numpy())
    assert np.asarray(img, dtype=np.float32).dtype == np.float32
    clone = pickle.loads(pickle.dumps(img))
    np.testing.assert_array_equal(clone.to_numpy(), img.to_numpy())
    assert clone.read_metadata() == {"seed": "7"}


# Files


@pytest.mark.parametrize("name", ["a.png", "a.webp", "a.jpg", "a.jpeg"])
def test_save_and_open(tmp_path: Path, name: str) -> None:
    arr = gradient(64, 48)
    path = tmp_path / name
    AIImage.from_numpy(arr).save(path, quality=95)
    for back in (blazon.open(path), AIImage.from_bytes(path.read_bytes())):
        tolerance = 12 if "jp" in name else 0
        assert np.abs(back.to_numpy().astype(int) - arr).max() <= tolerance
    with Image.open(path) as pil:
        assert pil.size == (64, 48)


def test_format_overrides_extension(tmp_path: Path) -> None:
    path = tmp_path / "picture.bin"
    img = AIImage.from_numpy(gradient(8, 8))
    img.save(path, format="png")
    assert path.read_bytes().startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        img.save(path)
    with pytest.raises(ValueError):
        img.save(tmp_path / "x.png", quality=0)


def test_jpeg_quality_changes_size() -> None:
    rng = np.random.default_rng(0)
    img = AIImage.from_numpy(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8))
    assert len(img.to_bytes("jpeg", 30)) < len(img.to_bytes("jpeg", 95))


def test_jpeg_refuses_alpha_and_keeps_the_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "a.jpg"
    path.write_bytes(b"precious")
    img = AIImage.from_numpy(gradient(8, 8, 4))
    with pytest.raises(ValueError, match="to_rgb"):
        img.save(path)
    assert path.read_bytes() == b"precious"
    img.to_rgb().save(path)


def test_exif_orientation(tmp_path: Path) -> None:
    path = tmp_path / "phone.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.fromarray(gradient(60, 40)).save(path, exif=exif)
    assert blazon.open(path).size == (40, 60)
    assert blazon.open(path, auto_orient=False).size == (60, 40)


@pytest.mark.parametrize("mode", ["L", "1", "P", "I;16", "CMYK"])
def test_other_colour_modes_become_rgb(tmp_path: Path, mode: str) -> None:
    path = tmp_path / ("x.jpg" if mode == "CMYK" else "x.png")
    if mode == "I;16":
        Image.fromarray(np.full((8, 8), 0x8080, np.uint16)).save(path)
    else:
        grey = Image.new("RGB", (8, 8), (128, 128, 128))
        (grey.quantize(4) if mode == "P" else grey.convert(mode)).save(path)
    img = blazon.open(path)
    assert img.channels == 3
    if mode != "1":
        assert np.abs(img.to_numpy().astype(int) - 128).max() <= 3


# Malformed input


def test_missing_file_is_an_os_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="nope.png"):
        blazon.open(tmp_path / "nope.png")
    with pytest.raises(FileNotFoundError):
        blazon.batch_to_numpy([tmp_path / "nope.png"], 8, 8)


@pytest.mark.parametrize("data", [b"", b"x", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFF" * 9])
def test_junk_is_a_value_error(data: bytes) -> None:
    with pytest.raises(ValueError):
        AIImage.from_bytes(data)


@pytest.mark.parametrize("fmt", ["png", "jpeg", "webp"])
def test_truncated_files_are_rejected(fmt: str) -> None:
    rng = np.random.default_rng(1)
    arr = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    data = AIImage.from_numpy(arr).to_bytes(fmt)  # type: ignore[arg-type]
    for cut in (len(data) // 4, len(data) // 2, len(data) * 9 // 10):
        with pytest.raises(ValueError):
            AIImage.from_bytes(data[:cut])


def test_data_after_the_end_of_a_jpeg_is_ignored() -> None:
    data = AIImage.from_numpy(gradient(16, 16)).to_bytes("jpeg")
    assert AIImage.from_bytes(data + b"\xff\xda trailing video").size == (16, 16)


@pytest.mark.parametrize("fmt", ["png", "jpeg", "webp"])
def test_corrupted_bytes_never_escape_as_a_panic(fmt: str) -> None:
    rng = np.random.default_rng(2)
    base = np.frombuffer(
        AIImage.from_numpy(gradient(48, 48)).to_bytes(fmt),  # type: ignore[arg-type]
        dtype=np.uint8,
    )
    for _ in range(400):
        data = base.copy()
        at = rng.integers(0, len(data), 4)
        data[at] = rng.integers(0, 256, 4)
        try:
            AIImage.from_bytes(data.tobytes())
        except ValueError:
            pass


def test_decompression_bomb_is_refused() -> None:
    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(kind + body)
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", 100_000, 100_000, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
    data += chunk(b"IDAT", zlib.compress(b"\0" * 1000)) + chunk(b"IEND", b"")
    with pytest.raises(ValueError, match="limit"):
        AIImage.from_bytes(data)


# Metadata


def test_metadata_persists(tmp_path: Path) -> None:
    path = tmp_path / "gen.png"
    meta = {
        "prompt": "a café at dusk",
        "negative": "猫, 🚀",
        "seed": 1234567890123,
        "workflow": {"nodes": [1, 2]},
    }
    expected = {
        "prompt": "a café at dusk",
        "negative": "猫, 🚀",
        "seed": "1234567890123",
        "workflow": '{"nodes": [1, 2]}',
    }
    AIImage.from_numpy(gradient(16, 16)).save(path, metadata=meta)
    assert blazon.open(path).read_metadata() == expected
    assert blazon.read_metadata(path) == expected
    with Image.open(path) as pil:
        assert pil.text == expected
    raw = path.read_bytes()
    assert b"tEXtprompt" in raw and b"iTXtnegative" in raw


def test_metadata_follows_operations_and_can_be_stripped(tmp_path: Path) -> None:
    img = AIImage.from_numpy(gradient(100, 80)).with_metadata({"seed": 42})
    out = img.resize(50, 40).pad_to_multiple(64).draw_text("hi", 0, 0)
    assert out.read_metadata() == {"seed": "42"}
    out.save(tmp_path / "kept.png")
    out.save(tmp_path / "bare.png", metadata={})
    assert blazon.read_metadata(tmp_path / "kept.png") == {"seed": "42"}
    assert blazon.read_metadata(tmp_path / "bare.png") == {}


def test_reads_every_kind_of_text_chunk_pillow_writes(tmp_path: Path) -> None:
    path = tmp_path / "pil.png"
    info = PngImagePlugin.PngInfo()
    info.add_text("plain", "one")
    info.add_text("packed", "two" * 500, zip=True)
    info.add_itxt("wide", "三", zip=True)
    Image.new("P", (4, 4)).save(path, pnginfo=info)
    got = blazon.read_metadata(path)
    assert got["plain"] == "one"
    assert got["packed"] == "two" * 500
    assert got["wide"] == "三"


def test_text_after_the_image_data_is_found(tmp_path: Path) -> None:
    body = b"late\0hello"
    chunk = struct.pack(">I", len(body)) + b"tEXt" + body
    chunk += struct.pack(">I", zlib.crc32(b"tEXt" + body))
    data = AIImage.from_numpy(gradient(8, 8)).to_bytes()
    path = tmp_path / "late.png"
    path.write_bytes(data[:-12] + chunk + data[-12:])
    assert blazon.read_metadata(path) == {"late": "hello"}


def test_metadata_errors(tmp_path: Path) -> None:
    img = AIImage.from_numpy(gradient(8, 8))
    for key in ("", "k" * 80, " padded", "日本"):
        with pytest.raises(ValueError):
            img.save(tmp_path / "a.png", metadata={key: "v"})
    with pytest.raises(ValueError, match="PNG"):
        img.save(tmp_path / "a.jpg", metadata={"seed": 1})
    img.save(tmp_path / "b.jpg")
    assert blazon.read_metadata(tmp_path / "b.jpg") == {}


# Geometry


@pytest.mark.parametrize("name", ["nearest", "bilinear", "bicubic", "lanczos3"])
def test_resize_shape(name: str) -> None:
    img = AIImage.from_numpy(gradient(100, 60))
    for size in ((50, 30), (233, 17), (1, 1)):
        assert img.resize(*size, filter=name).size == size  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("name", "pil_filter"),
    [
        ("bilinear", Image.Resampling.BILINEAR),
        ("bicubic", Image.Resampling.BICUBIC),
        ("lanczos3", Image.Resampling.LANCZOS),
    ],
)
def test_resize_matches_pillow(name: str, pil_filter: Image.Resampling) -> None:
    rng = np.random.default_rng(3)
    for low, high in ((64, 192), (0, 256)):
        arr = rng.integers(low, high, (97, 131, 3), dtype=np.uint8)
        pil = Image.fromarray(arr)
        for w, h in ((64, 48), (200, 160)):
            ours = AIImage.from_numpy(arr).resize(w, h, filter=name).to_numpy()  # type: ignore[arg-type]
            # Pillow scales rows first and we scale columns first. That shows once
            # the first pass clips, so full-range noise is compared pass by pass.
            if high == 256:
                theirs = pil.resize((131, h), pil_filter).resize((w, h), pil_filter)
            else:
                theirs = pil.resize((w, h), pil_filter)
            assert np.abs(ours.astype(int) - np.asarray(theirs)).max() <= 2


def test_resize_does_not_bleed_hidden_colour() -> None:
    arr = solid(64, 64, (255, 0, 0, 255))
    arr[:, 32:] = (0, 255, 0, 0)
    out = AIImage.from_numpy(arr).resize(17, 17).to_numpy()
    assert out[out[..., 3] > 8][:, 1].max() <= 2


@pytest.mark.parametrize("size", [(0, 10), (10, 0), (100_000, 100_000)])
def test_resize_rejects_bad_sizes(size: tuple[int, int]) -> None:
    with pytest.raises(ValueError):
        AIImage.from_numpy(gradient(8, 8)).resize(*size)


def test_resize_rejects_unknown_options() -> None:
    img = AIImage.from_numpy(gradient(8, 8))
    with pytest.raises(ValueError):
        img.resize(4, 4, filter="magic")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        img.resize(4, 4, fit="magic")  # type: ignore[arg-type]


def test_cover_keeps_the_centre() -> None:
    arr = solid(300, 100, (255, 0, 0))
    arr[:, 100:200] = (0, 0, 255)
    out = AIImage.from_numpy(arr).resize(50, 50, fit="cover").to_numpy()
    # The filter samples slightly past the crop, so leave the outer columns out.
    np.testing.assert_array_equal(out[:, 3:-3], solid(44, 50, (0, 0, 255)))


@pytest.mark.parametrize(
    ("size", "bucket"),
    [
        ((2000, 2000), (1024, 1024)),
        ((1920, 1080), (1344, 768)),
        ((1080, 1920), (768, 1344)),
        ((4000, 1000), (1536, 640)),
        ((3000, 2000), (1216, 832)),
    ],
)
def test_snap_to_bucket(size: tuple[int, int], bucket: tuple[int, int]) -> None:
    img = AIImage.from_numpy(solid(*size, (10, 20, 30)))
    out = img.snap_to_bucket("sdxl")
    assert out.size == bucket == img.plan_bucket("sdxl").bucket
    np.testing.assert_array_equal(out.to_numpy()[0, 0], (10, 20, 30))


def test_snap_to_bucket_custom_and_invalid() -> None:
    img = AIImage.from_numpy(gradient(200, 100))
    assert img.snap_to_bucket([(64, 64), (128, 64)]).size == (128, 64)
    # Same ratio twice: the one nearer in size wins.
    assert img.snap_to_bucket([(1024, 512), (256, 128)]).size == (256, 128)
    assert img.snap_to_bucket("flux").size in blazon.BUCKETS["flux"]
    for bad in ([], [(0, 64)], "sd99"):
        with pytest.raises(ValueError):
            img.snap_to_bucket(bad)  # type: ignore[arg-type]


def test_bucket_plan_gives_sdxl_conditioning() -> None:
    plan = blazon.plan_bucket(2048, 1024, [(512, 512)])
    assert plan.region == (512.0, 0.0, 1024.0, 1024.0)
    assert plan.crop_top_left == (0, 256)
    assert plan.sdxl_time_ids() == (1024, 2048, 0, 256, 512, 512)


@pytest.mark.parametrize("channels", [3, 4])
def test_pad_to_multiple(channels: int) -> None:
    arr = gradient(100, 65, channels)
    img = AIImage.from_numpy(arr)
    out = img.pad_to_multiple(64, fill=(1, 2, 3))
    assert out.size == (128, 128)
    np.testing.assert_array_equal(out.to_numpy()[:65, :100], arr)
    np.testing.assert_array_equal(out.to_numpy()[-1, -1], (1, 2, 3, 255)[:channels])
    np.testing.assert_array_equal(out.crop(0, 0, 100, 65).to_numpy(), arr)
    assert AIImage.from_numpy(gradient(128, 64)).pad_to_multiple(64).size == (128, 64)
    with pytest.raises(ValueError):
        img.pad_to_multiple(0)


def test_crop_bounds() -> None:
    arr = gradient(20, 10)
    img = AIImage.from_numpy(arr)
    np.testing.assert_array_equal(img.crop(3, 2, 5, 4).to_numpy(), arr[2:6, 3:8])
    for bad in ((16, 0, 5, 1), (0, 0, 0, 1), (2**32 - 1, 0, 2, 1)):
        with pytest.raises(ValueError):
            img.crop(*bad)


# Drawing


def test_alpha_composite_matches_pillow() -> None:
    rng = np.random.default_rng(4)
    base = rng.integers(0, 256, (50, 60, 4), dtype=np.uint8)
    top = rng.integers(0, 256, (50, 60, 4), dtype=np.uint8)
    ours = AIImage.from_numpy(base).alpha_composite(AIImage.from_numpy(top)).to_numpy()
    theirs = np.asarray(Image.alpha_composite(Image.fromarray(base), Image.fromarray(top)))
    solid_enough = theirs[..., 3] > 0
    assert np.abs(ours.astype(int) - theirs)[solid_enough].max() <= 1


def test_alpha_composite_values_and_clipping() -> None:
    base = AIImage.from_numpy(solid(10, 10, (0, 0, 0)))
    half = AIImage.from_numpy(solid(4, 4, (255, 255, 255, 128)))
    out = base.alpha_composite(half, 8, -2).to_numpy()
    expected = solid(10, 10, (0, 0, 0))
    expected[0:2, 8:10] = 128
    np.testing.assert_array_equal(out, expected)
    assert base.to_numpy().max() == 0
    for x, y in ((100, 0), (-100, 0), (2**31 - 1, -(2**31))):
        np.testing.assert_array_equal(
            base.alpha_composite(half, x, y).to_numpy(), base.to_numpy()
        )


def test_transparent_overlay_changes_nothing() -> None:
    arr = np.random.default_rng(5).integers(0, 256, (16, 16, 4), dtype=np.uint8)
    clear = AIImage.from_numpy(solid(16, 16, (9, 9, 9, 0)))
    out = AIImage.from_numpy(arr).alpha_composite(clear)
    np.testing.assert_array_equal(out.to_numpy(), arr)


def test_to_rgb() -> None:
    img = AIImage.from_numpy(solid(4, 4, (200, 0, 0, 0)))
    np.testing.assert_array_equal(img.to_rgb().to_numpy(), solid(4, 4, (200, 0, 0)))
    flat = img.to_rgb(background=(255, 255, 255)).to_numpy()
    np.testing.assert_array_equal(flat, solid(4, 4, (255, 255, 255)))


def test_rounded_rect() -> None:
    base = AIImage.from_numpy(solid(60, 60, (0, 0, 0)))
    out = base.draw_rounded_rect(10, 10, 40, 40, radius=12, color=(255, 255, 255)).to_numpy()
    assert out[30, 30, 0] == 255 and out[10, 30, 0] == 255
    assert out[10, 10, 0] == 0 and out[9, 30, 0] == 0
    assert ((out > 0) & (out < 255)).any()
    assert np.abs(out.astype(int) - out[::-1, ::-1]).max() <= 1
    square = base.draw_rounded_rect(-5, 50, 15, 99, color=(255, 255, 255)).to_numpy()
    assert (square[50:, :10] == 255).all() and square.sum() == 10 * 10 * 3 * 255
    with pytest.raises(ValueError):
        base.draw_rounded_rect(0, 0, 9, 9, radius=float("nan"))


def test_draw_text_stays_inside_the_measured_box() -> None:
    base = AIImage.from_numpy(solid(300, 120, (0, 0, 0)))
    w, h = blazon.measure_text("Blazon\nline two", 32)
    out = base.draw_text("Blazon\nline two", 20, 10, 32, (255, 0, 0)).to_numpy()
    ys, xs = np.nonzero(out[..., 0])
    assert out[..., 0].max() == 255 and out[..., 1].max() == 0
    assert xs.min() >= 20 and xs.max() < 20 + w
    assert ys.min() >= 10 and ys.max() < 10 + h


def test_draw_text_edge_cases(tmp_path: Path) -> None:
    base = AIImage.from_numpy(solid(40, 40, (0, 0, 0)))
    for text, x, y in (("", 0, 0), ("far", 9999, -9999), ("中🚀\x00\t", -5, -5)):
        assert base.draw_text(text, x, y).size == (40, 40)
    for size in (0, -3, float("nan"), float("inf"), 1e9):
        with pytest.raises(ValueError):
            base.draw_text("x", 0, 0, size)
    with pytest.raises(FileNotFoundError):
        base.draw_text("x", 0, 0, font=tmp_path / "none.ttf")
    broken = tmp_path / "broken.ttf"
    broken.write_bytes(b"not a font" * 50)
    with pytest.raises(ValueError, match="broken.ttf"):
        base.draw_text("x", 0, 0, font=broken)


def test_new_and_gradient() -> None:
    np.testing.assert_array_equal(
        AIImage.new(5, 4, (1, 2, 3)).to_numpy(), solid(5, 4, (1, 2, 3))
    )
    assert AIImage.new(2, 2, (0, 0, 0, 0)).channels == 4
    down = AIImage.gradient(3, 101, (0, 0, 0), (200, 100, 50)).to_numpy()
    np.testing.assert_array_equal(down[0, 0], (0, 0, 0))
    np.testing.assert_array_equal(down[50, 1], (100, 50, 25))
    np.testing.assert_array_equal(down[100, 2], (200, 100, 50))
    across = AIImage.gradient(101, 3, (0, 0, 0), (200, 100, 50), angle=0).to_numpy()
    np.testing.assert_array_equal(across, down.transpose(1, 0, 2))
    assert AIImage.gradient(1, 1, (9, 9, 9), (9, 9, 9), angle=45).size == (1, 1)
    with pytest.raises(ValueError):
        AIImage.new(0, 5)
    with pytest.raises(ValueError):
        AIImage.gradient(4, 4, (0, 0, 0), (0, 0, 0, 0))


@pytest.mark.parametrize("radius", [0.3, 1.0, 2.5, 8.0, 40.0])
def test_blur_matches_pillow(radius: float) -> None:
    arr = np.random.default_rng(6).integers(0, 256, (80, 90, 3), dtype=np.uint8)
    arr[20:60, 30:70] = 255
    ours = AIImage.from_numpy(arr).blur(radius).to_numpy().astype(int)
    theirs = np.asarray(Image.fromarray(arr).filter(ImageFilter.GaussianBlur(radius)))
    assert np.abs(ours - theirs).max() <= 3


def test_blur_keeps_colour_at_transparent_edges() -> None:
    arr = solid(40, 40, (0, 255, 0, 0))
    arr[10:30, 10:30] = (255, 0, 0, 255)
    out = AIImage.from_numpy(arr).blur(4).to_numpy()
    assert out[10, 10, 3] not in (0, 255)
    assert out[out[..., 3] > 0][:, 1].max() == 0
    img = AIImage.from_numpy(arr)
    np.testing.assert_array_equal(img.blur(0).to_numpy(), arr)
    for bad in (-1, float("nan"), 1e6):
        with pytest.raises(ValueError):
            img.blur(bad)


def test_lines_and_circles() -> None:
    base = AIImage.new(60, 60)
    white = (255, 255, 255)
    bar = base.draw_line([(10, 30), (50, 30)], white, width=4).to_numpy()[..., 0]
    assert (bar[28:32, 10:50] == 255).all()
    assert bar[:27].max() == 0 and bar[33:].max() == 0
    disc = base.draw_circle(30, 30, 20, white).to_numpy()[..., 0]
    assert disc[30, 30] == 255 and disc[11, 11] == 0
    assert abs(disc.sum() / 255 - np.pi * 400) < 10
    for shape in (
        base.draw_line([(-500, -500), (-400, -300), (-500, -500)], white),
        base.draw_circle(1e6, 1e6, 5, white),
    ):
        assert shape.to_numpy().max() == 0
    nan = float("nan")
    for points, width in (([], 1), ([(1, 1)], 1), ([(0, 0), (nan, 1)], 1), ([(0, 0), (1, 1)], 0)):
        with pytest.raises(ValueError):
            base.draw_line(points, white, width)
    with pytest.raises(ValueError):
        base.draw_circle(5, 5, 0)


def test_polygon() -> None:
    base = AIImage.new(60, 60)
    white = (255, 255, 255)
    box = base.draw_polygon([(10, 20), (40, 20), (40, 50), (10, 50)], white).to_numpy()
    assert (box[20:50, 10:40] == 255).all() and box.sum() == 30 * 30 * 3 * 255
    half = base.draw_polygon([(0, 0), (60, 0), (0, 60)], white).to_numpy()[..., 0]
    assert abs(half.sum() / 255 - 1800) < 10
    for bad in ([], [(0, 0), (1, 1)], [(0, 0), (1, 1), (float("inf"), 2)]):
        with pytest.raises(ValueError):
            base.draw_polygon(bad)


def test_text_wrapping_and_builtin_fonts() -> None:
    text = "several words that need more than one line"
    wide, one = blazon.measure_text(text, 20)
    narrow, many = blazon.measure_text(text, 20, max_width=150)
    assert wide > 150 >= narrow and many >= 3 * one
    assert blazon.measure_text(text, 20, max_width=150, line_height=1.5)[1] > many
    assert blazon.measure_text(text, 20, font="bold")[0] > wide
    # Breaks at spaces only, unless one word is too long by itself.
    limit = blazon.measure_text("signed ML-", 20)[0] + 2
    assert blazon.measure_text("signed ML-DSA", 20, max_width=limit) == (
        blazon.measure_text("signed\nML-DSA", 20)
    )
    w, h = blazon.measure_text("x" * 50, 20, max_width=100)
    assert w <= 100 and h > 5 * one
    with pytest.raises(ValueError):
        blazon.measure_text(text, 20, max_width=0)
    with pytest.raises(ValueError):
        blazon.measure_text(text, 20, line_height=0)


# Batches


def test_batch_matches_single_image_results(tmp_path: Path) -> None:
    paths = write_batch(tmp_path, 12)
    images = blazon.batch_resize(paths, 32, 24)
    stacked = blazon.batch_to_numpy([str(p) for p in paths], 32, 24)
    assert stacked.shape == (12, 24, 32, 3) and stacked.dtype == np.uint8
    for path, img, row in zip(paths, images, stacked):
        single = blazon.open(path).resize(32, 24).to_numpy()
        np.testing.assert_array_equal(img.to_numpy(), single)
        np.testing.assert_array_equal(row, single)
    planar = blazon.batch_to_nchw(paths, 32, 24, "neg_one_one", fit="cover")
    assert planar.shape == (12, 3, 24, 32) and planar.dtype == np.float32
    first = blazon.open(paths[0]).resize(32, 24, fit="cover").to_chw("neg_one_one")
    np.testing.assert_array_equal(planar[0], first)


def test_batch_mixes_alpha_and_rgb(tmp_path: Path) -> None:
    Image.fromarray(gradient(20, 20, 4)).save(tmp_path / "a.png")
    Image.fromarray(gradient(20, 20, 3)).save(tmp_path / "b.png")
    out = blazon.batch_to_numpy([tmp_path / "a.png", tmp_path / "b.png"], 10, 10)
    np.testing.assert_array_equal(out[0], out[1])


def test_empty_batch() -> None:
    assert blazon.batch_resize([], 8, 8) == []
    assert blazon.batch_to_numpy([], 8, 8).shape == (0, 8, 8, 3)


def test_batch_names_the_bad_file(tmp_path: Path) -> None:
    paths = write_batch(tmp_path, 3)
    bad = tmp_path / "broken.png"
    bad.write_bytes(paths[0].read_bytes()[:40])
    for call in (blazon.batch_resize, blazon.batch_to_numpy, blazon.batch_to_nchw):
        with pytest.raises(ValueError, match="broken.png"):
            call([*paths, bad], 8, 8)
        with pytest.raises(ValueError):
            call(paths, 0, 8)


def _batch_sum(paths: list[Path]) -> int:
    return int(blazon.batch_to_numpy(paths, 16, 16).sum())


@pytest.mark.skipif(sys.platform != "linux", reason="needs fork()")
def test_batches_work_in_a_forked_child(tmp_path: Path) -> None:
    paths = write_batch(tmp_path, 4)
    expected = _batch_sum(paths)
    with multiprocessing.get_context("fork").Pool(1) as workers:
        assert workers.apply_async(_batch_sum, (paths,)).get(timeout=30) == expected


# Interop


def test_pil_round_trip() -> None:
    src = Image.fromarray(gradient(12, 9, 4))
    src.info["seed"] = "5"
    img = AIImage.from_pil(src)
    assert img.channels == 4 and img.read_metadata() == {"seed": "5"}
    back = img.to_pil()
    assert back.mode == "RGBA" and back.info["seed"] == "5"
    np.testing.assert_array_equal(np.asarray(back), np.asarray(src))
    assert AIImage.from_pil(Image.new("L", (3, 3), 7)).channels == 3
    buf = io.BytesIO()
    back.save(buf, "PNG")


def test_torch_round_trip() -> None:
    torch = pytest.importorskip("torch")
    img = AIImage.from_numpy(gradient(11, 6))
    for mode, low in (("zero_one", 0.0), ("neg_one_one", -1.0)):
        t = img.to_torch(mode)  # type: ignore[arg-type]
        assert t.shape == (3, 6, 11) and t.dtype == torch.float32
        assert t.min().item() == low and t.max().item() == 1.0
        back = AIImage.from_torch(t[None], normalize=mode)  # type: ignore[arg-type]
        np.testing.assert_array_equal(back.to_numpy(), img.to_numpy())
    wild = torch.tensor([float("nan"), 9.0, -9.0]).reshape(3, 1, 1)
    np.testing.assert_array_equal(AIImage.from_torch(wild).to_numpy()[0, 0], (0, 255, 0))
    with pytest.raises(ValueError):
        AIImage.from_torch(torch.zeros(5, 4, 4))


def test_kerning_and_joined_scripts() -> None:
    def width(text: str) -> int:
        return blazon.measure_text(text, 200)[0]

    assert width("AV") < width("A") + width("V") - 10
    # Joined letters are narrower than the same letters standing apart.
    beh = "\u0628"
    assert width(beh * 3) < width("\u200c".join(beh * 3)) - 50


def test_right_to_left_text_runs_right_to_left() -> None:
    def columns(text: str) -> np.ndarray:
        image = AIImage.new(400, 90).draw_text(text, 0, 0, 60)
        return image.to_numpy()[..., 0].max(axis=0) > 128

    alef, shin = "\u05d0", "\u05e9"
    first = int(np.flatnonzero(columns(alef)).max() - np.flatnonzero(columns(alef)).min())
    both = np.flatnonzero(columns(alef + shin))
    both_reversed = np.flatnonzero(columns(shin + alef))
    assert first > 0 and both.size and both_reversed.size
    # The second letter of the word is the one at the left.
    left = AIImage.new(400, 90).draw_text(alef + shin, 0, 0, 60).crop(0, 0, 30, 90).to_numpy()
    want = AIImage.new(400, 90).draw_text(shin, 0, 0, 60).crop(0, 0, 30, 90).to_numpy()
    assert np.abs(left.astype(int) - want).mean() < 3


def test_missing_characters() -> None:
    assert blazon.missing_characters("Hello, \u00fc\u03a9\u0416 \u0645") == ""
    assert blazon.missing_characters("a\u958bb\u696d\u958b\n\U0001f680") == "\u958b\u696d\U0001f680"


def test_overlapping_letters_leave_no_seam() -> None:
    image = AIImage.new(300, 90).draw_text("HHHH", 0, 0, 60, (255, 255, 255, 100), tracking=-20)
    assert image.to_numpy().max() <= 101


def test_unusable_fonts(tmp_path: Path) -> None:
    for name, data in {"empty": b"", "junk": b"\0\1\0\0" + b"x" * 900}.items():
        (tmp_path / name).write_bytes(data)
        with pytest.raises(ValueError, match=name):
            AIImage.new(9, 9).draw_text("x", 0, 0, font=tmp_path / name)
    with pytest.raises((ValueError, OSError)):
        AIImage.new(9, 9).draw_text("x", 0, 0, font=tmp_path)


def test_damaged_fonts_never_escape_as_a_panic(tmp_path: Path) -> None:
    good = (Path(__file__).parent.parent / "assets" / "DejaVuSansMono.ttf").read_bytes()
    rng = np.random.default_rng(5)
    for i in range(150):
        data = bytearray(good)
        for at in rng.integers(0, 2000 if i % 2 else len(data), 8):
            data[at] = rng.integers(0, 256)
        path = tmp_path / f"{i}.ttf"
        path.write_bytes(data)
        with contextlib.suppress(ValueError):
            AIImage.new(120, 40).draw_text("Hamburg 1", 0, 0, 24, font=path)


def test_max_pixels(tmp_path: Path) -> None:
    AIImage.new(100, 50).save(tmp_path / "a.png")
    assert blazon.open(tmp_path / "a.png", max_pixels=5000).size == (100, 50)
    with pytest.raises(ValueError, match="too large"):
        blazon.open(tmp_path / "a.png", max_pixels=4999)
    deep = io.BytesIO()
    Image.fromarray(np.zeros((50, 100), np.uint16)).save(deep, "png")
    AIImage.from_bytes(deep.getvalue(), max_pixels=5000)


def test_rounded_rect_extremes() -> None:
    image = AIImage.new(20, 20)
    with pytest.raises(ValueError, match="too large"):
        image.draw_rounded_rect(-(2.0**31), -(2.0**31), 2.0**32, 2.0**32, 1e30)
    for bad in [(0, 0, -1, 5), (float("nan"), 0, 5, 5), (0, 0, float("inf"), 5)]:
        with pytest.raises(ValueError, match="rectangle needs"):
            image.draw_rounded_rect(*bad)
    half = image.draw_rounded_rect(5.5, 5, 5, 5, color=(255, 255, 255)).to_numpy()
    assert 110 < half[7, 5, 0] < 145 and half[7, 7, 0] == 255
