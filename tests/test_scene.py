from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kxco_blazon import AIImage
from kxco_blazon.__main__ import main
from kxco_blazon.scene import OPTIONAL, REQUIRED, SceneError, render

ROOT = Path(__file__).parent.parent
SKILL = ROOT / "plugin" / "skills" / "blazon" / "SKILL.md"


def scene(*elements: dict[str, Any], size: tuple[int, int] = (400, 300)) -> dict[str, Any]:
    return {"size": list(size), "background": "#000000", "elements": list(elements)}


def text(**over: Any) -> dict[str, Any]:
    base = {"type": "text", "text": "Hello", "box": [20, 20, 360, 80], "size": 40}
    return {**base, "color": "#FFFFFF", **over}


def ink(image: AIImage) -> tuple[int, int, int, int]:
    """Bounding box of everything that is not black: left, top, right, bottom."""
    ys, xs = np.nonzero(image.to_numpy()[..., :3].max(axis=2) > 40)
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def test_every_element_type_draws() -> None:
    elements = [
        {"type": "rect", "box": [10, 10, 50, 50], "color": "#FF0000", "radius": 8},
        {"type": "circle", "center": [100, 40], "radius": 20, "color": "#00FF00"},
        {"type": "star", "center": [160, 40], "radius": 20, "color": "#0000FF"},
        {"type": "polygon", "points": [[200, 60], [240, 60], [220, 20]], "color": "#FFFF00"},
        {"type": "line", "points": [[260, 20], [300, 60]], "color": "#FF00FF", "width": 6},
        {"type": "pills", "items": ["A", "B"], "at": [20, 100], "size": 16}
        | {"fill": "#FFFFFF", "color": "#000000"},
        text(box=[20, 180, 360, 60]),
    ]
    out = render(scene(*elements))
    assert out.warnings == []
    arr = out.image.to_numpy()
    np.testing.assert_array_equal(arr[35, 35], (255, 0, 0))
    np.testing.assert_array_equal(arr[40, 100], (0, 255, 0))
    np.testing.assert_array_equal(arr[40, 160], (0, 0, 255))
    np.testing.assert_array_equal(arr[50, 220], (255, 255, 0))
    np.testing.assert_array_equal(arr[40, 280], (255, 0, 255))


def test_background_gradient() -> None:
    spec = scene()
    spec["background"] = {"from": "#000000", "to": "#FFFFFF"}
    arr = render(spec).image.to_numpy()
    assert arr[0, 0, 0] == 0 and arr[-1, 0, 0] == 255
    assert arr.shape[2] == 3
    spec["background"] = "#00000000"
    assert render(spec).image.to_numpy()[0, 0, 3] == 0


def test_shape_gradient_blur_and_stroke() -> None:
    fade = {"type": "rect", "box": [100, 50, 100, 200], "color": "#FF0000", "to": "#0000FF"}
    arr = render(scene(fade)).image.to_numpy()
    assert arr[52, 150, 0] > 245 and arr[247, 150, 2] > 245 and arr[150, 50].max() == 0
    glow = {"type": "circle", "center": [200, 150], "radius": 30, "color": "#FFFFFF", "blur": 10}
    arr = render(scene(glow)).image.to_numpy()
    assert 0 < arr[150, 240, 0] < 255
    ring = {"type": "circle", "center": [200, 150], "radius": 50, "color": "#00000000"}
    arr = render(scene(ring | {"stroke": "#FFFFFF", "stroke_width": 6})).image.to_numpy()
    assert arr[150, 200, 0] == 0 and arr[150, 153, 0] == 255


@pytest.mark.parametrize("align", ["left", "center", "right"])
def test_text_alignment(align: str) -> None:
    out = render(scene(text(text="One\nlonger line", align=align, box=[50, 20, 300, 150])))
    left, _, right, _ = ink(out.image)
    gaps = left - 50, 350 - right
    if align == "left":
        assert gaps[0] < 8 < gaps[1]
    elif align == "right":
        assert gaps[1] < 8 < gaps[0]
    else:
        assert abs(gaps[0] - gaps[1]) <= 6


def test_vertical_alignment() -> None:
    tops = [
        ink(render(scene(text(valign=v, box=[20, 20, 360, 260]))).image)[1]
        for v in ("top", "middle", "bottom")
    ]
    assert tops[0] + 50 < tops[1] < tops[2] - 50


def test_text_shrinks_to_fit_and_says_so() -> None:
    words = "a headline that is much too long for the little box it was given"
    out = render(scene(text(text=words, box=[20, 20, 200, 60], size=60)))
    left, top, right, bottom = ink(out.image)
    assert left >= 19 and top >= 19 and right <= 221 and bottom <= 81
    assert len(out.warnings) == 1 and "shrank from 60" in out.warnings[0]
    # Words are never broken to make them fit.
    out = render(scene(text(text="Incomprehensibilities", box=[20, 20, 200, 200], size=60)))
    assert ink(out.image)[3] < 80


def test_small_shrinkage_is_listed_without_a_warning() -> None:
    fitted = render(scene(text(size=40, box=[20, 20, 98, 80])))
    assert "(asked 40)" in fitted.layout[0] and fitted.warnings == []
    assert "asked" not in render(scene(text())).layout[0]


def test_blur_near_edges_matches_blurring_the_whole_picture() -> None:
    for cx, cy, r, blur in [(200, 150, 30, 9), (5, 290, 40, 20), (420, -10, 50, 6.5)]:
        el = {"type": "circle", "center": [cx, cy], "radius": r, "color": "#FF8040"}
        got = render(scene(el | {"blur": blur})).image.to_numpy()
        layer = AIImage.new(400, 300, (0, 0, 0, 0)).draw_circle(cx, cy, r, (255, 128, 64))
        want = AIImage.new(400, 300, (0, 0, 0)).alpha_composite(layer.blur(blur)).to_numpy()
        assert np.abs(got.astype(int) - want[..., :3]).max() <= 1


def test_smooth_shapes_pass_through_their_points() -> None:
    corners = [[100, 50], [300, 50], [300, 250], [100, 250]]
    blob = {"type": "polygon", "points": corners, "color": "#FFFFFF", "smooth": True}
    left, top, right, bottom = ink(render(scene(blob)).image)
    assert left < 95 and top < 45 and right > 305 and bottom > 255
    wave = {"type": "line", "points": [[50, 150], [200, 60], [350, 150]], "width": 6}
    arr = render(scene(wave | {"color": "#FFFFFF", "smooth": True})).image.to_numpy()
    assert all(arr[y, x, 0] == 255 for x, y in [(51, 150), (200, 60), (349, 150)])
    with pytest.raises(SceneError, match="true or false"):
        render(scene(blob | {"smooth": "yes"}))


def test_notes_appear_in_warnings() -> None:
    lost = {"type": "circle", "center": [900, 900], "radius": 9, "color": "#FFFFFF"}
    assert "'left ear'" in render(scene(lost | {"note": "left ear"})).warnings[0]


def test_tracking_widens_text() -> None:
    plain = ink(render(scene(text(box=[20, 20, 370, 80]))).image)
    spaced = ink(render(scene(text(box=[20, 20, 370, 80], tracking=10))).image)
    assert spaced[2] - plain[2] == 40


def test_layout_problems_are_reported() -> None:
    cases = {
        "overlaps": [text(), text(text="World", box=[40, 30, 360, 80])],
        "hard to read": [text(color="#222222")],
        "runs off the edge": [
            {"type": "pills", "items": ["Label"], "at": [370, 20], "size": 20}
            | {"fill": "#FFFFFF", "color": "#000000", "max_width": 10}
        ],
        "outside the picture": [
            {"type": "circle", "center": [900, 900], "radius": 10, "color": "#FFFFFF"}
        ],
    }
    for expected, elements in cases.items():
        warnings = render(scene(*elements)).warnings
        assert any(expected in w for w in warnings), (expected, warnings)
    stacked = [text(), text(text="World", box=[20, 100, 360, 80])]
    assert render(scene(*stacked)).warnings == []


def test_contrast_uses_what_is_behind_the_text() -> None:
    panel = {"type": "rect", "box": [0, 0, 400, 300], "color": "#FFFFFF"}
    assert any("hard to read" in w for w in render(scene(panel, text())).warnings)
    assert render(scene(panel, text(color="#000000"))).warnings == []


def test_pills_wrap() -> None:
    pills = {"type": "pills", "items": ["word"] * 8, "at": [20, 20], "size": 20}
    pills |= {"fill": "#FFFFFF", "color": "#000000", "max_width": 300}
    out = render(scene(pills))
    left, _, right, bottom = ink(out.image)
    assert out.warnings == [] and left >= 19 and right <= 321 and bottom > 100


def test_images(tmp_path: Path) -> None:
    AIImage.new(40, 20, (255, 0, 0)).save(tmp_path / "logo.png")
    el = {"type": "image", "path": "logo.png", "box": [100, 100, 100, 100]}
    arr = render(scene(el), base=tmp_path).image.to_numpy()
    np.testing.assert_array_equal(arr[150, 150], (255, 0, 0))
    assert arr[110, 150].max() == 0
    cover = el | {"fit": "cover", "radius": 50, "opacity": 0.5}
    arr = render(scene(cover), base=tmp_path).image.to_numpy()
    assert abs(int(arr[110, 150, 0]) - 128) <= 2 and arr[101, 101].max() == 0
    with pytest.raises(SceneError, match="missing.png"):
        render(scene(el | {"path": "missing.png"}), base=tmp_path)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ([], "scene: expected an object"),
        ({"size": [10, 10], "elements": []}, "missing 'background'"),
        ({"size": [0, 10], "background": "#000000", "elements": []}, "size"),
        ({"size": [10, 10], "background": "black", "elements": []}, "#RRGGBB"),
        (scene({"type": "blob"}), r"elements\[0\]: unknown type 'blob'"),
        (scene(text(colour="#FFFFFF")), "did you mean 'color'"),
        (scene(text(size="big")), "'size' must be a number"),
        (scene(text(size=float("nan"))), "out of range"),
        (scene(text(size=True)), "must be a number"),
        (scene(text(box=[1, 2, 3])), "list of 4 numbers"),
        (scene(text(align="middle")), "'align' must be one of"),
        (scene(text(font="comic.ttf")), "font 'comic.ttf'"),
        (scene({"type": "line", "points": [[1, 1]], "color": "#FFFFFF"}), "at least 2"),
        (scene({"type": "circle", "center": [1, 1], "color": "#FFFFFF"}), "missing 'radius'"),
        (scene(*[text()] * 1001), "at most 1000"),
    ],
)
def test_malformed_scenes(bad: Any, message: str) -> None:
    with pytest.raises(SceneError, match=message):
        render(bad)


def test_command_line(tmp_path: Path) -> None:
    def run(*args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(args))
        return code, out.getvalue()

    source, target = tmp_path / "a.scene.json", tmp_path / "a.png"
    source.write_text(json.dumps(scene(text(text="Grüße"))), encoding="utf-8-sig")
    code, said = run(str(source), str(target))
    assert code == 0 and "no layout problems" in said and "Grüße" in said
    assert AIImage.open(target).size == (400, 300)
    assert run(str(source), str(tmp_path / "a.jpg"))[0] == 0

    source.write_text(json.dumps(scene(text(color="#111111"))))
    code, said = run(str(source), str(target))
    assert code == 0 and "warning: elements[0] (text) 'Hello': hard to read" in said
    source.write_text("{ not json")
    code, said = run(str(source), str(target))
    assert code == 1 and said.startswith("error:")
    assert run(str(tmp_path / "none.json"), str(target))[0] == 1


def test_skill_matches_the_code() -> None:
    doc = SKILL.read_text(encoding="utf-8")
    for kind, required in REQUIRED.items():
        row = next(line for line in doc.splitlines() if line.startswith(f"| `{kind}` |"))
        _, _, must, may, _ = row.split("|")
        assert all(f"`{k}`" in must for k in required), kind
        assert all(f"`{k}`" in may for k in OPTIONAL[kind]), kind
    example = doc.split("```json\n")[1].split("```")[0]
    assert render(json.loads(example)).warnings == []


def test_guide_is_the_skill_without_its_header() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit):
        main(["--guide"])
    assert out.getvalue().strip() == SKILL.read_text("utf-8").split("---\n", 2)[2].strip()


def test_plugin_manifests_agree() -> None:
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text("utf-8"))
    plugin = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text("utf-8"))
    assert [p["name"] for p in market["plugins"]] == [plugin["name"]]
    assert (ROOT / market["plugins"][0]["source"]).is_dir()
