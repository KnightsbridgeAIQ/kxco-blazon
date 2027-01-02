from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kxco_blazon import AIImage, seal, template
from kxco_blazon.__main__ import main
from kxco_blazon.brand import Brand, BrandError
from kxco_blazon.scene import SceneError, render

ROOT = Path(__file__).parent.parent
RULES = {"colors": True, "fonts": True, "logo": True, "min_text": 20}


def write(folder: Path, **over: Any) -> Path:
    spec = {
        "name": "Acme",
        "colors": {"paper": "#FFFFFF", "ink": "#101010", "accent": "#AA0000", "muted": "#505050"},
        "fonts": {"heading": "fonts/head.ttf", "body": "sans"},
        "images": {"logo": "logo.png"},
        "rules": {},
    }
    (folder / "fonts").mkdir(parents=True, exist_ok=True)
    (folder / "fonts" / "head.ttf").write_bytes((ROOT / "assets/DejaVuSans-Bold.ttf").read_bytes())
    AIImage.new(40, 20, (170, 0, 0)).save(folder / "logo.png")
    (folder / "brand.json").write_text(json.dumps({**spec, **over}))
    return folder


def scene(*elements: dict[str, Any], background: Any = "$paper") -> dict[str, Any]:
    return {"size": [400, 300], "background": background, "elements": list(elements)}


TEXT = {"type": "text", "text": "Hello", "box": [20, 20, 360, 80], "size": 40, "color": "$ink"}
LOGO = {"type": "image", "path": "$logo", "box": [300, 240, 80, 40]}


def test_names_stand_for_the_kit(tmp_path: Path) -> None:
    kit = Brand.load(write(tmp_path))
    box = {"type": "rect", "box": [0, 200, 100, 100], "color": "$accent"}
    half = {"type": "rect", "box": [100, 200, 100, 100], "color": "$accent@80"}
    out = render(scene({**TEXT, "font": "$heading"}, LOGO, box, half), brand=kit)
    arr = out.image.to_numpy()
    assert out.warnings == []
    np.testing.assert_array_equal(arr[250, 50], (170, 0, 0))
    np.testing.assert_allclose(arr[250, 150], (212, 127, 127), atol=1)
    np.testing.assert_array_equal(arr[260, 340], (170, 0, 0))
    fade = scene(background={"from": "$accent", "to": "$ink"})
    assert tuple(render(fade, brand=kit).image.to_numpy()[0, 0]) == (170, 0, 0)


def test_unknown_names_get_a_hint(tmp_path: Path) -> None:
    kit = Brand.load(write(tmp_path))
    for change, why in (
        ({"color": "$acent"}, r"did you mean '\$accent'"),
        ({"font": "$title"}, "no font"),
        ({"color": "$"}, "#RRGGBB"),
    ):
        with pytest.raises(SceneError, match=why):
            render(scene({**TEXT, **change}), brand=kit)


def test_rules_are_enforced_and_listed_together(tmp_path: Path) -> None:
    kit = Brand.load(write(tmp_path, rules=RULES))
    assert render(scene({**TEXT, "font": "$heading"}, LOGO), brand=kit).warnings == []
    off = {**TEXT, "color": "#123456", "font": "mono", "size": 12}
    code = {"type": "qr", "text": "x", "box": [0, 150, 120, 120]}
    with pytest.raises(SceneError) as e:
        render(scene(off, code, background="#000000"), brand=kit)
    for part in ("#123456", "'mono' is not a", "12 px", "logo is missing", "'background' is #000000"):
        assert part in str(e.value), part
    assert "give it a 'color'" in str(e.value)
    clear = {"type": "rect", "box": [5, 5, 50, 50], "color": "#00000000", "stroke": "$accent"}
    render(scene(clear, LOGO), brand=kit)


@pytest.mark.parametrize(
    "over",
    [
        {"name": ""},
        {"extra": 1},
        {"colors": []},
        {"colors": {"ink": "red"}},
        {"colors": {"Bad Name": "#000000"}},
        {"colors": {"ink": 5}},
        {"fonts": {"heading": "missing.ttf"}},
        {"fonts": {"heading": "../outside.ttf"}},
        {"images": {"logo": "/etc/passwd"}},
        {"images": {"logo": "//server/share/x.png"}},
        {"images": {}, "rules": {"logo": True}},
        {"rules": {"colors": 1}},
        {"rules": {"min_text": -1}},
        {"rules": {"loud": True}},
    ],
)
def test_bad_kits_are_refused(tmp_path: Path, over: dict[str, Any]) -> None:
    (tmp_path / "outside.ttf").write_bytes(b"x")
    write(tmp_path / "kit", **over)
    with pytest.raises(BrandError):
        Brand.load(tmp_path / "kit")


def test_a_link_cannot_lead_out_of_the_kit(tmp_path: Path) -> None:
    write(tmp_path / "kit")
    (tmp_path / "secret.png").write_bytes(b"x")
    (tmp_path / "kit" / "logo.png").unlink()
    try:
        os.symlink(tmp_path / "secret.png", tmp_path / "kit" / "logo.png")
    except OSError:
        pytest.skip("links are not allowed here")
    with pytest.raises(BrandError, match="outside"):
        Brand.load(tmp_path / "kit")


def test_signed_kits(tmp_path: Path) -> None:
    key, other = seal.Key.generate(), seal.Key.generate()
    write(tmp_path)
    with pytest.raises(BrandError, match="not signed"):
        Brand.load(tmp_path, signer=key.fingerprint)
    Brand.load(tmp_path).sign(key)
    assert Brand.load(tmp_path, signer=key.fingerprint).name == "Acme"
    with pytest.raises(BrandError, match="someone else"):
        Brand.load(tmp_path, signer=other.fingerprint)
    for name in ("logo.png", "brand.json", "fonts/head.ttf"):
        before = (tmp_path / name).read_bytes()
        (tmp_path / name).write_bytes(before + b" ")
        with pytest.raises(BrandError, match="changed"):
            Brand.load(tmp_path, signer=key.fingerprint)
        (tmp_path / name).write_bytes(before)
    # The seal of a picture is not the signature of a kit.
    made = seal.seal(AIImage.new(4, 4).to_bytes(), key)
    (tmp_path / "brand.seal.json").write_text(json.dumps(made))
    with pytest.raises(BrandError, match="wrong"):
        Brand.load(tmp_path, signer=key.fingerprint)


# Templates

#: What the other templates are filled in with.
VALUES = json.loads((Path(__file__).parent / "templates.json").read_text("utf-8"))
LONG = {
    "title": "Certificate of completion",
    "name": "Alexandra Papadopoulou",
    "reason": "has completed the twelve-week course in post-quantum cryptography with distinction",
    "issuer": "Example Training Ltd",
    "date": "1 January 2027",
    "quote": "We changed one thing at a time, and wrote down what happened",
    "who": "Sample Speaker",
    "role": "Head of research, Example Labs",
    "label": "Announcement",
    "headline": "A new office opens in Lisbon",
    "detail": "Twelve people start in March, working on tools for museums and archives.",
    "footer": "example.com/lisbon",
    "section": "Science",
    "credit": "Photo: Example Agency",
    "photo": "photo.png",
    "check": "https://example.com/check/{id}",
}

LONG_COVER = {k: LONG[k] for k in ("section", "headline", "credit")}


@pytest.mark.parametrize("name", template.included())
def test_included_templates_draw_cleanly(tmp_path: Path, name: str) -> None:
    AIImage.gradient(800, 420, (255, 255, 255), (230, 220, 200)).save(tmp_path / "photo.png")
    scene = template.load(name)
    values = VALUES.get(name, LONG)
    filled = template.fill(scene, {k: values[k] for k in template.fields(scene) if k in values})
    kits: list[Brand | None] = [None]
    for accent in ("#AA0000", "#FFD400"):
        colors = {"paper": "#FFFFFF", "ink": "#101010", "accent": accent, "muted": "#505050"}
        kits.append(Brand.load(write(tmp_path / accent[1:], colors=colors)))
    for size, version in template.versions(filled).items():
        for brand in kits:
            out = render(version, base=tmp_path, brand=brand, seal_id="0123456789abcdef")
            assert out.warnings == [], size


@pytest.mark.parametrize("name", template.included())
def test_templates_do_without_their_optional_fields(tmp_path: Path, name: str) -> None:
    AIImage.new(800, 420, (230, 220, 200)).save(tmp_path / "photo.png")
    scene = template.load(name)
    asked = template.fields(scene)
    values = VALUES.get(name, LONG)
    filled = template.fill(scene, {k: values[k] for k, v in asked.items() if "default" not in v})
    for size, version in template.versions(filled).items():
        assert render(version, base=tmp_path, seal_id="0123456789abcdef").warnings == [], size


@pytest.mark.parametrize("name", [n for n in template.included() if "photo" in template.load(n)["fields"]])
def test_templates_with_a_photo(tmp_path: Path, name: str) -> None:
    AIImage.new(800, 420, (20, 90, 20)).save(tmp_path / "photo.png")
    filled = template.fill(template.load(name), {**VALUES.get(name, LONG_COVER), "photo": "photo.png"})
    for size, version in template.versions(filled).items():
        out = render(version, base=tmp_path)
        assert out.warnings == [], size
        assert (out.image.to_numpy() == (20, 90, 20)).all(axis=2).mean() > 0.02


def test_accents_stay_readable(tmp_path: Path) -> None:
    for accent, on, on_ink, on_paper in (
        ("#AA0000", "#FFFFFF", "#FFFFFF", "#AA0000"),
        ("#FFD400", "#101010", "#FFD400", "#101010"),
    ):
        colors = {"paper": "#FFFFFF", "ink": "#101010", "accent": accent}
        names = ("on-accent", "accent-on-ink", "accent-on-paper")
        boxes = [{"type": "rect", "box": [100 * i, 0, 100, 300], "color": f"${n}"} for i, n in enumerate(names)]
        kit = Brand.load(write(tmp_path, colors=colors, rules={"colors": True}))
        row = render(scene(*boxes), brand=kit).image.to_numpy()[150]
        assert ["#%02X%02X%02X" % tuple(row[100 * i + 50]) for i in range(3)] == [on, on_ink, on_paper]
        own = Brand.load(write(tmp_path, colors={**colors, "on-accent": "#123456"}))
        assert tuple(render(scene(*boxes), brand=own).image.to_numpy()[150, 50]) == (18, 52, 86)


def test_every_template_says_what_it_is_for() -> None:
    lines = template.listing()
    assert len(lines) == len(template.included()) >= 30
    assert all(line.split("): ")[1] for line in lines)
    assert "event (1200x1600; also story): Poster" in "\n".join(lines)


def test_a_look_gives_way_to_a_kit(tmp_path: Path) -> None:
    look = {"accent": "#00AA00", "heading": "anton"}
    box = {"type": "rect", "box": [0, 0, 400, 300], "color": "$accent"}
    spec = {**scene(box, {**TEXT, "font": "$heading"}), "look": look}
    assert tuple(render(spec).image.to_numpy()[290, 10]) == (0, 170, 0)
    plain = render({**spec, "look": {"accent": "#00AA00"}})
    assert (render(spec).image.to_numpy() != plain.image.to_numpy()).any()
    kit = Brand.load(write(tmp_path))
    assert tuple(render(spec, brand=kit).image.to_numpy()[290, 10]) == (170, 0, 0)
    for bad, why in (
        ({"acent": "#00AA00"}, "no 'acent'"),
        ({"accent": "green"}, "must be a colour"),
        ({"heading": "$body"}, "must name a font"),
        ({"accent": 5}, "must be an object"),
        ([], "must be an object"),
    ):
        for brand in (None, kit):
            with pytest.raises(SceneError, match=why):
                render({**spec, "look": bad}, brand=brand)


def test_empty_fields_take_their_elements_with_them() -> None:
    def word(text: str) -> dict[str, Any]:
        return {"type": "text", "text": text}

    def row(*items: dict[str, Any], **more: Any) -> dict[str, Any]:
        return {"type": "stack", "direction": "across", "items": list(items), **more}

    def left(*elements: dict[str, Any], **more: Any) -> dict[str, Any]:
        spec = {"fields": {"a": {"default": ""}, "b": {"default": "B"}}, "elements": list(elements)}
        return template.fill({**spec, **more}, {})

    tick, rule = {"type": "icon", "name": "check"}, {"type": "rect", "height": 2}
    down = {"type": "stack", "items": [rule, word("{{a}}")]}
    assert left(word("{{a}}"), word("x{{a}}"), word(""))["elements"] == [word("x"), word("")]
    assert left({"type": "image", "path": "{{a}}"}, {"type": "icon", "name": "{{a}}"})["elements"] == []
    # A tick, a number or a rule goes too, but not what stands by itself.
    assert left(row(tick, word("{{a}}")), row(word("5"), word("{{a}}")), down)["elements"] == []
    assert left(row(tick, word("{{b}}"), word("{{a}}")))["elements"] == [row(tick, word("B"))]
    assert left({"type": "stack", "items": [word("Hours"), word("{{a}}")]})["elements"] == [
        {"type": "stack", "items": [word("Hours")]}
    ]
    assert left(row(tick, tick))["elements"] == [row(tick, tick)]
    pills = {"type": "pills", "items": ["{{a}}", "{{b}}"]}
    assert left(pills, {**pills, "items": ["{{a}}"]})["elements"] == [{**pills, "items": ["B"]}]
    # Versions no longer mention what is gone, and lose what is empty only in them.
    out = left(
        {**word("{{a}}"), "id": "one"},
        {**word("{{b}}"), "id": "two"},
        versions={"wide": {"elements": {"one": {"size": 9}, "two": {"text": "{{a}}"}}}},
    )
    assert out["versions"]["wide"]["elements"] == {"two": None}
    assert template.versions(out)["wide"]["elements"] == []


def test_filling_in() -> None:
    spec = {"fields": {"a": "First", "b": {"default": "B"}}, "elements": [{"text": "{{a}}-{{ b }}"}]}
    assert template.fill(spec, {"a": "{{b}}"}) == {"elements": [{"text": "{{b}}-B"}]}
    assert template.fill(spec, {"a": '","x":"'})["elements"][0]["text"] == '","x":"-B'
    for values, change, why in (
        ({}, {}, "no value for: a"),
        ({"a": "1", "c": "2"}, {}, "no field 'c'"),
        ({"a": "1"}, {"size": "{{z}}"}, "not listed"),
        ({"a": "1"}, {"fields": []}, "must be an object"),
        ({"a": "1"}, {"fields": {"a": 5}}, "field 'a'"),
        ({"a": "1"}, {"fields": {"a b": "x"}}, "field 'a b'"),
    ):
        with pytest.raises(template.TemplateError, match=why):
            template.fill({**spec, **change}, values)
    with pytest.raises(SceneError, match="template"):
        render({"size": [9, 9], "background": "#000000", "elements": [], "fields": {}})


def test_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    kit, key = write(tmp_path / "kit"), tmp_path / "key"
    spec, out = tmp_path / "a.scene.json", tmp_path / "a.png"
    assert main(["new"]) == 0
    assert all(name in capsys.readouterr().out for name in ["certificate"])
    assert main(["new", "announcement", str(spec)]) == 0
    assert main(["new", "announcement", str(spec)]) == 1
    draw = [str(spec), str(out), "--brand", str(kit)]
    fill = [a for k in ("headline", "detail", "footer") for a in ("--set", f"{k}={LONG[k]}")]
    assert main(draw) == 1
    assert "no value for: headline, detail, footer" in capsys.readouterr().err
    assert main([*draw, *fill]) == 0
    assert main(["keygen", str(key)]) == 0
    signed = ["--brand-signer", str(key)]
    assert main([*draw, *fill, *signed]) == 1
    assert main(["brand", str(kit), "--sign", str(key)]) == 0
    assert main(["brand", str(kit), "--signer", str(key)]) == 0
    assert "unchanged since" in capsys.readouterr().out
    assert main([*draw, *fill, *signed]) == 0
    with pytest.raises(SystemExit):
        main([*draw, "--set", "headline"])
