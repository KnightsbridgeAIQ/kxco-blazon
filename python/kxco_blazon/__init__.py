"""Draw images from JSON scenes and prepare images for AI pipelines, in Rust."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from os import PathLike
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeAlias, final

import numpy as np

from . import _core, _fonts, _path
from ._core import AIImage as _CoreImage
from ._core import __version__

if TYPE_CHECKING:
    import torch
    from numpy.typing import NDArray
    from PIL import Image as PILImage

__all__ = [
    "BUCKETS",
    "AIImage",
    "BucketPlan",
    "__version__",
    "batch_resize",
    "batch_to_nchw",
    "batch_to_numpy",
    "measure_text",
    "missing_characters",
    "open",
    "plan_bucket",
    "read_metadata",
]

StrPath: TypeAlias = "str | PathLike[str]"
Color: TypeAlias = "tuple[int, int, int] | tuple[int, int, int, int]"
Filter = Literal["nearest", "bilinear", "bicubic", "lanczos3"]
Fit = Literal["stretch", "cover"]
Align = Literal["left", "center", "right"]
Format = Literal["png", "jpeg", "jpg", "webp"]
Normalize = Literal["zero_one", "neg_one_one"]
Buckets: TypeAlias = "Literal['sdxl', 'flux'] | Iterable[tuple[int, int]]"

#: Named ``(width, height)`` sets. "sdxl" is the usual ~1 MP list; "flux" is the
#: list of preferred resolutions published with FLUX.1 Kontext.
BUCKETS: dict[str, tuple[tuple[int, int], ...]] = {
    "sdxl": (
        (640, 1536),
        (768, 1344),
        (832, 1216),
        (896, 1152),
        (1024, 1024),
        (1152, 896),
        (1216, 832),
        (1344, 768),
        (1536, 640),
    ),
    "flux": (
        (672, 1568),
        (688, 1504),
        (720, 1456),
        (752, 1392),
        (800, 1328),
        (832, 1248),
        (880, 1184),
        (944, 1104),
        (1024, 1024),
        (1104, 944),
        (1184, 880),
        (1248, 832),
        (1328, 800),
        (1392, 752),
        (1456, 720),
        (1504, 688),
        (1568, 672),
    ),
}


def _buckets(spec: Buckets) -> list[tuple[int, int]]:
    if isinstance(spec, str):
        try:
            return list(BUCKETS[spec])
        except KeyError:
            known = ", ".join(map(repr, BUCKETS))
            raise ValueError(f"unknown bucket set {spec!r}; known sets: {known}") from None
    return [(int(w), int(h)) for w, h in spec]


def _metadata(values: Mapping[str, Any]) -> dict[str, str]:
    """Strings are stored as they are, everything else as JSON."""
    return {k: v if isinstance(v, str) else json.dumps(v) for k, v in values.items()}


class BucketPlan(NamedTuple):
    """How an image maps onto a bucket. Sizes are ``(width, height)``."""

    original_size: tuple[int, int]
    bucket: tuple[int, int]
    #: ``(left, top, width, height)`` kept from the source, in source pixels.
    region: tuple[float, float, float, float]

    @property
    def crop_top_left(self) -> tuple[int, int]:
        """``(top, left)`` of the crop, measured after scaling to the bucket."""
        left, top, width, height = self.region
        return round(top * self.bucket[1] / height), round(left * self.bucket[0] / width)

    def sdxl_time_ids(self) -> tuple[int, int, int, int, int, int]:
        """SDXL micro-conditioning: original size, crop offset and target size,
        each in ``(height, width)`` order."""
        (w, h), (bw, bh) = self.original_size, self.bucket
        top, left = self.crop_top_left
        return h, w, top, left, bh, bw


@final
class AIImage:
    """An immutable 8-bit RGB or RGBA image.

    Operations return new images and release the GIL. Text metadata read from a
    PNG follows the image through every operation and is written back by
    :meth:`save`; pass ``metadata={}`` there to leave it out.
    """

    __slots__ = ("_core",)
    _core: _CoreImage

    def __init__(self, core: _CoreImage) -> None:
        if not isinstance(core, _CoreImage):
            raise TypeError("use AIImage.open(), from_bytes(), from_numpy() or from_pil()")
        self._core = core

    @classmethod
    def new(cls, width: int, height: int, color: Color = (0, 0, 0)) -> AIImage:
        """A blank canvas. A four-value colour makes it RGBA, so
        ``(0, 0, 0, 0)`` gives a transparent layer to draw on."""
        return cls(_core.AIImage.new(width, height, color))

    @classmethod
    def gradient(
        cls, width: int, height: int, start: Color, end: Color, angle: float = 90.0
    ) -> AIImage:
        """A linear gradient. 0 degrees runs left to right, 90 top to bottom."""
        return cls(_core.AIImage.gradient(width, height, start, end, angle))

    @classmethod
    def open(
        cls, path: StrPath, *, auto_orient: bool = True, max_pixels: int | None = None
    ) -> AIImage:
        """Read a PNG, JPEG or WebP file. EXIF rotation is applied by default.

        A small file can hold a huge picture. For files you do not trust, set
        ``max_pixels``, which also limits the decoded size to 4 bytes a pixel.
        """
        return cls(_core.AIImage.open(path, auto_orient, max_pixels))

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray,
        *,
        auto_orient: bool = True,
        max_pixels: int | None = None,
    ) -> AIImage:
        """Decode an in-memory PNG, JPEG or WebP file. See :meth:`open`."""
        return cls(_core.AIImage.from_bytes(data, auto_orient, max_pixels))

    @classmethod
    def from_numpy(cls, arr: NDArray[np.uint8]) -> AIImage:
        """Copy a ``uint8`` array of shape ``(H, W, 3)`` or ``(H, W, 4)``."""
        return cls(_core.AIImage.from_numpy(arr))

    @classmethod
    def from_torch(cls, tensor: torch.Tensor, *, normalize: Normalize = "zero_one") -> AIImage:
        """Convert a ``(C, H, W)`` or ``(1, C, H, W)`` tensor with 3 or 4 channels.

        ``normalize`` names the range floating-point values are in. Out-of-range
        values are clamped and NaN becomes 0. ``uint8`` tensors are taken as is.
        """
        import torch

        t = tensor.detach()
        if t.ndim == 4 and t.shape[0] == 1:
            t = t[0]
        if t.ndim != 3 or t.shape[0] not in (3, 4):
            raise ValueError(
                f"expected a tensor of shape (3|4, H, W), got {tuple(tensor.shape)}"
            )
        if normalize not in ("zero_one", "neg_one_one"):
            raise ValueError(f"unknown normalize {normalize!r}")
        if t.is_floating_point():
            t = t.to(torch.float32)
            if normalize == "neg_one_one":
                t = (t + 1.0) / 2.0
            t = torch.nan_to_num(t, nan=0.0).clamp(0.0, 1.0).mul(255.0).round()
            t = t.to(torch.uint8)
        elif t.dtype != torch.uint8:
            raise ValueError(f"expected a floating-point or uint8 tensor, got {t.dtype}")
        return cls.from_numpy(t.permute(1, 2, 0).cpu().numpy())

    @classmethod
    def from_pil(cls, image: PILImage.Image) -> AIImage:
        """Convert a Pillow image. Text entries in ``image.info`` become metadata."""
        alpha = image.mode in ("RGBA", "LA", "PA", "La", "RGBa") or "transparency" in image.info
        arr = np.asarray(image.convert("RGBA" if alpha else "RGB"))
        info = {k: str(v) for k, v in image.info.items() if isinstance(k, str) and isinstance(v, str)}
        return cls.from_numpy(arr).with_metadata(info)

    @property
    def width(self) -> int:
        return self._core.width

    @property
    def height(self) -> int:
        return self._core.height

    @property
    def size(self) -> tuple[int, int]:
        """``(width, height)``"""
        return self._core.width, self._core.height

    @property
    def channels(self) -> int:
        """3 for RGB, 4 for RGBA."""
        return self._core.channels

    def read_metadata(self) -> dict[str, str]:
        """Text metadata carried by this image."""
        return self._core.read_metadata()

    def with_metadata(self, metadata: Mapping[str, Any]) -> AIImage:
        """Replace the metadata. Values that are not strings are stored as JSON."""
        return AIImage(self._core.with_metadata(_metadata(metadata)))

    def save(
        self,
        path: StrPath,
        format: Format | None = None,
        quality: int = 90,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        """Write a PNG, JPEG or WebP file, chosen by extension unless given.

        ``quality`` applies to JPEG; WebP is always lossless. ``metadata``
        replaces what the image carries and can only be written to PNG.
        """
        meta = None if metadata is None else _metadata(metadata)
        self._core.save(path, format, quality, meta)

    def to_bytes(
        self,
        format: Format = "png",
        quality: int = 90,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> bytes:
        """Encode in memory. Takes the same options as :meth:`save`."""
        meta = None if metadata is None else _metadata(metadata)
        return self._core.to_bytes(format, quality, meta)

    def to_numpy(self, *, copy: bool = True) -> NDArray[np.uint8]:
        """``(H, W, C)`` array. ``copy=False`` gives a read-only view instead."""
        return self._core.to_numpy(copy)

    def to_chw(self, normalize: Normalize = "zero_one") -> NDArray[np.float32]:
        """``(C, H, W)`` float32 array scaled to [0, 1] or [-1, 1]."""
        return self._core.to_chw(normalize)

    def to_torch(self, normalize: Normalize = "zero_one") -> torch.Tensor:
        """``(C, H, W)`` float32 CPU tensor scaled to [0, 1] or [-1, 1]."""
        import torch

        return torch.from_numpy(self._core.to_chw(normalize))

    def to_pil(self) -> PILImage.Image:
        """Convert to a Pillow image, with the metadata in ``.info``."""
        from PIL import Image

        image = Image.fromarray(self._core.to_numpy(False))
        image.info.update(self.read_metadata())
        return image

    def resize(
        self,
        width: int,
        height: int,
        filter: Filter = "lanczos3",
        *,
        fit: Fit = "stretch",
    ) -> AIImage:
        """Resize to exactly ``width`` x ``height``.

        ``fit="cover"`` keeps the aspect ratio by cropping around the centre.
        """
        return AIImage(self._core.resize(width, height, filter, fit))

    def snap_to_bucket(self, buckets: Buckets = "sdxl", filter: Filter = "lanczos3") -> AIImage:
        """Centre-crop and resize to the bucket with the closest aspect ratio."""
        return AIImage(self._core.snap_to_bucket(_buckets(buckets), filter))

    def plan_bucket(self, buckets: Buckets = "sdxl") -> BucketPlan:
        """The crop :meth:`snap_to_bucket` would make."""
        return plan_bucket(self.width, self.height, buckets)

    def pad_to_multiple(self, multiple: int = 64, fill: Color = (0, 0, 0)) -> AIImage:
        """Pad right and bottom so both sides are divisible by ``multiple``.

        ``crop(0, 0, width, height)`` with the original size undoes it.
        """
        return AIImage(self._core.pad_to_multiple(multiple, fill))

    def crop(self, x: int, y: int, width: int, height: int) -> AIImage:
        return AIImage(self._core.crop(x, y, width, height))

    def to_rgb(self, background: tuple[int, int, int] | None = None) -> AIImage:
        """Drop the alpha channel, or flatten onto ``background`` if given."""
        return AIImage(self._core.to_rgb(background))

    def alpha_composite(self, overlay: AIImage, x: int = 0, y: int = 0) -> AIImage:
        """Lay ``overlay`` on top at ``(x, y)``. Parts outside are clipped."""
        return AIImage(self._core.alpha_composite(overlay._core, x, y))

    def blur(self, radius: float) -> AIImage:
        """Gaussian blur; ``radius`` is the standard deviation in pixels."""
        return AIImage(self._core.blur(radius))

    def draw_line(
        self,
        points: Sequence[tuple[float, float]],
        color: Color = (0, 0, 0),
        width: float = 1.0,
    ) -> AIImage:
        """Draw an anti-aliased line through two or more points."""
        return AIImage(self._core.draw_line(points, color, width))

    def draw_polygon(
        self, points: Sequence[tuple[float, float]], color: Color = (0, 0, 0)
    ) -> AIImage:
        """Draw a filled, anti-aliased shape through three or more points."""
        return AIImage(self._core.draw_polygon(points, color))

    def draw_path(
        self, d: str, color: Color = (0, 0, 0), *, x: float = 0, y: float = 0, scale: float = 1
    ) -> AIImage:
        """Fill a shape given as SVG path data, made ``scale`` times as large, then
        moved by ``(x, y)``."""
        placed = _path.moved(_path.parse(d), scale, x, y)
        return AIImage(self._core.draw_path(_path.operators(placed), color))

    def draw_circle(
        self, x: float, y: float, radius: float, color: Color = (0, 0, 0)
    ) -> AIImage:
        """Draw a filled, anti-aliased circle centred on ``(x, y)``."""
        return AIImage(self._core.draw_circle(x, y, radius, color))

    def draw_rounded_rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        radius: float = 0.0,
        color: Color = (0, 0, 0),
    ) -> AIImage:
        """Draw a filled, anti-aliased rectangle with rounded corners."""
        return AIImage(self._core.draw_rounded_rect(x, y, width, height, radius, color))

    def draw_text(
        self,
        text: str,
        x: int,
        y: int,
        size: float = 24.0,
        color: Color = (255, 255, 255),
        *,
        font: StrPath = "sans",
        max_width: float | None = None,
        line_height: float = 1.0,
        tracking: float = 0.0,
        align: Align = "left",
    ) -> AIImage:
        """Draw text with its top-left corner at ``(x, y)``.

        ``font`` is one of the bundled fonts, such as "sans", "bold" or "inter", or the
        path of a TTF or OTF file. Lines wrap between words at ``max_width`` pixels.
        ``line_height`` scales the spacing between lines and ``tracking`` adds
        pixels between letters. ``align`` works within ``max_width``, or within
        the longest line if there is none.

        Letters are kerned and joined as the font asks, and right-to-left scripts
        run right to left. A character the font lacks is drawn as an empty box;
        :func:`missing_characters` finds those.
        """
        return AIImage(
            self._core.draw_text(
                text, x, y, size, color, _fonts.file(font), max_width, line_height, tracking, align
            )
        )

    def __array__(self, dtype: Any = None, copy: bool | None = None) -> NDArray[Any]:
        if dtype is not None and np.dtype(dtype) != np.uint8:
            if copy is False:
                raise ValueError("converting the dtype requires a copy")
            return self._core.to_numpy(False).astype(dtype)
        return self._core.to_numpy(bool(copy))

    def __reduce__(self) -> tuple[Any, ...]:
        return _restore, (self._core.to_numpy(False), self.read_metadata())

    def __repr__(self) -> str:
        mode = "RGBA" if self.channels == 4 else "RGB"
        return f"<blazon.AIImage {self.width}x{self.height} {mode}>"


def _restore(arr: NDArray[np.uint8], metadata: dict[str, str]) -> AIImage:
    return AIImage.from_numpy(arr).with_metadata(metadata)


def open(
    path: StrPath, *, auto_orient: bool = True, max_pixels: int | None = None
) -> AIImage:
    """Shorthand for :meth:`AIImage.open`."""
    return AIImage.open(path, auto_orient=auto_orient, max_pixels=max_pixels)


def read_metadata(path: StrPath) -> dict[str, str]:
    """Read the text metadata of a PNG file without decoding its pixels."""
    return _core.read_metadata(path)


def plan_bucket(width: int, height: int, buckets: Buckets = "sdxl") -> BucketPlan:
    """Work out which bucket an image of this size goes to, and how it is cropped."""
    bucket, region = _core.plan_bucket(width, height, _buckets(buckets))
    return BucketPlan((width, height), bucket, region)


def measure_text(
    text: str,
    size: float = 24.0,
    *,
    font: StrPath = "sans",
    max_width: float | None = None,
    line_height: float = 1.0,
    tracking: float = 0.0,
) -> tuple[int, int]:
    """``(width, height)`` that :meth:`AIImage.draw_text` needs for ``text``."""
    return _core.measure_text(text, size, _fonts.file(font), max_width, line_height, tracking)


def missing_characters(text: str, *, font: StrPath = "sans") -> str:
    """The characters of ``text`` that ``font`` cannot draw, each listed once."""
    return _core.missing_characters(text, _fonts.file(font))


def batch_resize(
    paths: Sequence[StrPath],
    width: int,
    height: int,
    filter: Filter = "lanczos3",
    *,
    fit: Fit = "stretch",
) -> list[AIImage]:
    """Load and resize files on all cores, in order.

    Metadata is not read. An unreadable file raises an error that names it.
    """
    return [AIImage(c) for c in _core.batch_resize(paths, width, height, filter, fit)]


def batch_to_numpy(
    paths: Sequence[StrPath],
    width: int,
    height: int,
    filter: Filter = "lanczos3",
    *,
    fit: Fit = "stretch",
) -> NDArray[np.uint8]:
    """Load files into one ``(N, H, W, 3)`` uint8 array. Alpha is dropped."""
    return _core.batch_to_numpy(paths, width, height, filter, fit)


def batch_to_nchw(
    paths: Sequence[StrPath],
    width: int,
    height: int,
    normalize: Normalize = "zero_one",
    filter: Filter = "lanczos3",
    *,
    fit: Fit = "stretch",
) -> NDArray[np.float32]:
    """Load files into one ``(N, 3, H, W)`` float32 array, ready for
    ``torch.from_numpy``. Alpha is dropped."""
    return _core.batch_to_nchw(paths, width, height, normalize, filter, fit)
