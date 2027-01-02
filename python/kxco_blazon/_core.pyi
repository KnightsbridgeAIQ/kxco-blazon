from collections.abc import Sequence
from os import PathLike
from typing import final

import numpy as np
from numpy.typing import NDArray

__version__: str

_Path = str | PathLike[str]
_Color = tuple[int, int, int] | tuple[int, int, int, int]

@final
class AIImage:
    @staticmethod
    def new(width: int, height: int, color: _Color = (0, 0, 0)) -> AIImage: ...
    @staticmethod
    def gradient(
        width: int, height: int, start: _Color, end: _Color, angle: float = 90.0
    ) -> AIImage: ...
    @staticmethod
    def open(
        path: _Path, auto_orient: bool = True, max_pixels: int | None = None
    ) -> AIImage: ...
    @staticmethod
    def from_bytes(
        data: bytes | bytearray, auto_orient: bool = True, max_pixels: int | None = None
    ) -> AIImage: ...
    @staticmethod
    def from_numpy(array: NDArray[np.uint8]) -> AIImage: ...
    @property
    def width(self) -> int: ...
    @property
    def height(self) -> int: ...
    @property
    def channels(self) -> int: ...
    def read_metadata(self) -> dict[str, str]: ...
    def with_metadata(self, metadata: dict[str, str]) -> AIImage: ...
    def save(
        self,
        path: _Path,
        format: str | None = None,
        quality: int = 90,
        metadata: dict[str, str] | None = None,
    ) -> None: ...
    def to_bytes(
        self,
        format: str = "png",
        quality: int = 90,
        metadata: dict[str, str] | None = None,
    ) -> bytes: ...
    def to_numpy(self, copy: bool = True) -> NDArray[np.uint8]: ...
    def to_chw(self, normalize: str = "zero_one") -> NDArray[np.float32]: ...
    def resize(
        self,
        width: int,
        height: int,
        filter: str = "lanczos3",
        fit: str = "stretch",
    ) -> AIImage: ...
    def snap_to_bucket(
        self, buckets: Sequence[tuple[int, int]], filter: str = "lanczos3"
    ) -> AIImage: ...
    def pad_to_multiple(self, multiple: int = 64, fill: _Color = (0, 0, 0)) -> AIImage: ...
    def crop(self, x: int, y: int, width: int, height: int) -> AIImage: ...
    def to_rgb(self, background: tuple[int, int, int] | None = None) -> AIImage: ...
    def alpha_composite(self, overlay: AIImage, x: int = 0, y: int = 0) -> AIImage: ...
    def blur(self, radius: float) -> AIImage: ...
    def draw_line(
        self,
        points: Sequence[tuple[float, float]],
        color: _Color = (0, 0, 0),
        width: float = 1.0,
    ) -> AIImage: ...
    def draw_polygon(
        self, points: Sequence[tuple[float, float]], color: _Color = (0, 0, 0)
    ) -> AIImage: ...
    def draw_path(self, operators: str, color: _Color = (0, 0, 0)) -> AIImage: ...
    def draw_circle(
        self, x: float, y: float, radius: float, color: _Color = (0, 0, 0)
    ) -> AIImage: ...
    def draw_rounded_rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        radius: float = 0.0,
        color: _Color = (0, 0, 0),
    ) -> AIImage: ...
    def draw_text(
        self,
        text: str,
        x: int,
        y: int,
        size: float = 24.0,
        color: _Color = (255, 255, 255),
        font: _Path | None = None,
        max_width: float | None = None,
        line_height: float = 1.0,
        tracking: float = 0.0,
        align: str = "left",
        mark_font: _Path | None = None,
        mark_color: _Color | None = None,
        balance: bool = False,
    ) -> AIImage: ...

def batch_resize(
    paths: Sequence[_Path],
    width: int,
    height: int,
    filter: str = "lanczos3",
    fit: str = "stretch",
) -> list[AIImage]: ...
def batch_to_numpy(
    paths: Sequence[_Path],
    width: int,
    height: int,
    filter: str = "lanczos3",
    fit: str = "stretch",
) -> NDArray[np.uint8]: ...
def batch_to_nchw(
    paths: Sequence[_Path],
    width: int,
    height: int,
    normalize: str = "zero_one",
    filter: str = "lanczos3",
    fit: str = "stretch",
) -> NDArray[np.float32]: ...
def read_metadata(path: _Path) -> dict[str, str]: ...
def plan_bucket(
    width: int, height: int, buckets: Sequence[tuple[int, int]]
) -> tuple[tuple[int, int], tuple[float, float, float, float]]: ...
def measure_text(
    text: str,
    size: float = 24.0,
    font: _Path | None = None,
    max_width: float | None = None,
    line_height: float = 1.0,
    tracking: float = 0.0,
    mark_font: _Path | None = None,
    balance: bool = False,
) -> tuple[int, int]: ...
def missing_characters(text: str, font: _Path | None = None) -> str: ...
def text_outline(
    text: str,
    x: float,
    y: float,
    size: float,
    font: _Path | None = None,
    max_width: float | None = None,
    line_height: float = 1.0,
    tracking: float = 0.0,
    align: str = "left",
    mark_font: _Path | None = None,
    marked: bool | None = None,
    balance: bool = False,
) -> str: ...

def mldsa_keygen() -> tuple[bytes, bytes]: ...
def mldsa_public_key(secret: bytes) -> bytes: ...
def mldsa_sign(secret: bytes, message: bytes) -> bytes: ...
def mldsa_verify(public: bytes, message: bytes, signature: bytes) -> bool: ...
def keccak256(data: bytes) -> bytes: ...
def qr_modules(text: str) -> tuple[int, bytes]: ...

@final
class Movie:
    def __init__(self, samples: Sequence[AIImage], forever: bool = True) -> None: ...
    def add(self, image: AIImage, hold: int) -> None: ...
    def finish(self) -> bytes: ...
