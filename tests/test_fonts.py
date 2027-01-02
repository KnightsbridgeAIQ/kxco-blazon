from __future__ import annotations

import re
from pathlib import Path

import pytest

from kxco_blazon import AIImage, _fonts, measure_text, missing_characters
from kxco_blazon.brand import Brand
from kxco_blazon.pdf import Paper
from kxco_blazon.scene import SceneError, render

ROOT = Path(__file__).parents[1]
LATIN = "AÉÑØŁŐğşž ßæœ ABCXYZ abcxyz 0123456789 .,:;!?&@#%()“”‘’–—…•·°©®™ €£$¥ +−×="


def page(font: str, text: str = "Hello") -> dict[str, object]:
    el = {"type": "text", "text": text, "box": [20, 20, 360, 160], "size": 48, "color": "#FFFFFF"}
    return {"size": [400, 200], "background": "#000000", "elements": [{**el, "font": font}]}


def test_names_and_files_agree() -> None:
    assert {p.stem for p in _fonts.FOLDER.glob("*.ttf")} == set(_fonts.FONTS)
    assert "SIL OPEN FONT LICENSE" in (_fonts.FOLDER / "OFL.txt").read_text("utf-8")


@pytest.mark.parametrize("name", _fonts.BUILT_IN)
def test_every_font_has_the_latin_letters(name: str) -> None:
    # Amiri has no trade mark sign, which a scene is warned about.
    assert missing_characters(LATIN, font=name) == ("™" if "amiri" in name else "")


@pytest.mark.parametrize("name", _fonts.FONTS)
def test_every_font_draws(name: str) -> None:
    out = render(page(name), paper=Paper())
    assert out.warnings == []
    assert out.image.to_numpy().max() > 200
    assert out.pdf and out.pdf.startswith(b"%PDF")
    # It is that font, not a stand-in.
    assert measure_text("Hamburg", 60, font=name) != measure_text("Hamburg", 60)


@pytest.mark.parametrize("name", ["cairo", "cairo-bold", "amiri", "amiri-bold"])
def test_arabic(name: str) -> None:
    words = "افتتاح المعرض ١٢ مارس، السَّلامُ"
    assert missing_characters(words, font=name) == ""
    letters = sum(measure_text(c, 60, font=name)[0] for c in "افتتاح")
    assert measure_text("افتتاح", 60, font=name)[0] < letters  # joined


def test_names_work_in_python_too() -> None:
    img = AIImage.new(200, 100).draw_text("Hi", 10, 10, 50, font="anton")
    assert img.to_numpy().max() == 255


def test_a_near_miss_is_pointed_out() -> None:
    with pytest.raises(SceneError, match="did you mean 'fraunces-bold'"):
        render(page("Fraunces-Bol"))


def test_a_brand_kit_can_name_them(tmp_path: Path) -> None:
    (tmp_path / "brand.json").write_text(
        '{"name": "A", "fonts": {"heading": "cinzel"}, "rules": {"fonts": true}}', "utf-8"
    )
    kit = Brand.load(tmp_path)
    assert render(page("$heading"), brand=kit).warnings == []
    with pytest.raises(SceneError, match="not a A font"):
        render(page("inter"), brand=kit)


def test_the_guide_names_every_font_and_no_other() -> None:
    guide = (ROOT / "python" / "kxco_blazon" / "guide.md").read_text("utf-8")
    section = guide.split("## Fonts\n")[1].split("\n## ")[0]
    assert set(re.findall(r"`([a-z-]+)`", section)) == set(_fonts.FONTS)
