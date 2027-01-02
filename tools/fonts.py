"""Rebuild the fonts in python/kxco_blazon/fonts from Google Fonts.

    pip install fonttools && python tools/fonts.py

Each is cut to one weight and to the scripts Blazon advertises. All are under the
SIL Open Font License, and none reserves its name, so cut versions may keep it.
"""

import sys
import urllib.parse
import urllib.request
from io import BytesIO
from pathlib import Path

from fontTools.subset import Options, Subsetter
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

COMMIT = "d50d12f162efc7bde4ce60f64b03949c56c9f317"
SOURCE = f"https://raw.githubusercontent.com/google/fonts/{COMMIT}/ofl"
OUT = Path(__file__).parents[1] / "python" / "kxco_blazon" / "fonts"

LATIN = [
    *range(0x20, 0x250), *range(0x2B0, 0x370), *range(0x1E00, 0x1F00),
    *range(0x2000, 0x2070), *range(0x2070, 0x20D0), *range(0x2100, 0x2200),
    0x2202, 0x2206, 0x220F, 0x2211, 0x2212, 0x2215, 0x2219, 0x221A, 0x221E, 0x222B,
    0x2248, 0x2260, 0x2264, 0x2265, 0x25CA, 0x25CF, 0x2605, 0x2713, 0xFB01, 0xFB02,
]  # fmt: skip
EAST = [*range(0x370, 0x530)]  # Greek and Cyrillic
ARABIC = [*range(0x600, 0x700), *range(0x750, 0x780), *range(0x8A0, 0x900), *range(0xFB50, 0xFE00), *range(0xFE70, 0xFF00)]

#: name: (folder, file, axes)
FONTS = {
    "inter": ("inter", "Inter[opsz,wght].ttf", {"wght": 400, "opsz": 20}),
    "inter-bold": ("inter", "Inter[opsz,wght].ttf", {"wght": 700, "opsz": 32}),
    "archivo-black": ("archivo", "Archivo[wdth,wght].ttf", {"wght": 900, "wdth": 100}),
    "archivo-wide": ("archivo", "Archivo[wdth,wght].ttf", {"wght": 800, "wdth": 125}),
    "bebas": ("bebasneue", "BebasNeue-Regular.ttf", None),
    "anton": ("anton", "Anton-Regular.ttf", None),
    "fraunces": ("fraunces", "Fraunces[SOFT,WONK,opsz,wght].ttf", {"wght": 400, "opsz": 24, "SOFT": 0, "WONK": 0}),
    "fraunces-bold": ("fraunces", "Fraunces[SOFT,WONK,opsz,wght].ttf", {"wght": 700, "opsz": 144, "SOFT": 0, "WONK": 0}),
    "cormorant": ("cormorantgaramond", "CormorantGaramond[wght].ttf", {"wght": 500}),
    "cormorant-bold": ("cormorantgaramond", "CormorantGaramond[wght].ttf", {"wght": 700}),
    "cormorant-italic": ("cormorantgaramond", "CormorantGaramond-Italic[wght].ttf", {"wght": 500}),
    "cinzel": ("cinzel", "Cinzel[wght].ttf", {"wght": 600}),
    "space-grotesk": ("spacegrotesk", "SpaceGrotesk[wght].ttf", {"wght": 500}),
    "space-grotesk-bold": ("spacegrotesk", "SpaceGrotesk[wght].ttf", {"wght": 700}),
    "nunito": ("nunito", "Nunito[wght].ttf", {"wght": 600}),
    "nunito-black": ("nunito", "Nunito[wght].ttf", {"wght": 900}),
    "caveat": ("caveat", "Caveat[wght].ttf", {"wght": 700}),
    "pacifico": ("pacifico", "Pacifico-Regular.ttf", None),
    "great-vibes": ("greatvibes", "GreatVibes-Regular.ttf", None),
    "jetbrains-mono": ("jetbrainsmono", "JetBrainsMono[wght].ttf", {"wght": 500}),
    "cairo": ("cairo", "Cairo[slnt,wght].ttf", {"wght": 500, "slnt": 0}),
    "cairo-bold": ("cairo", "Cairo[slnt,wght].ttf", {"wght": 800, "slnt": 0}),
    "amiri": ("amiri", "Amiri-Regular.ttf", None),
    "amiri-bold": ("amiri", "Amiri-Bold.ttf", None),
}


def fetch(path: str, cache: dict[str, bytes]) -> bytes:
    if path not in cache:
        with urllib.request.urlopen(f"{SOURCE}/{urllib.parse.quote(path)}", timeout=60) as r:
            cache[path] = r.read()
    return cache[path]


def main() -> None:
    OUT.mkdir(exist_ok=True)
    cache: dict[str, bytes] = {}
    for name, (folder, file, axes) in FONTS.items():
        font = TTFont(BytesIO(fetch(f"{folder}/{file}", cache)), recalcTimestamp=False)
        if axes:
            font = instantiateVariableFont(font, axes)
        options = Options()
        options.hinting = False
        options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14]
        options.drop_tables += ["DSIG", "meta"]
        keep = Subsetter(options)
        keep.populate(unicodes=LATIN + EAST + (ARABIC if folder in ("cairo", "amiri") else []))
        keep.subset(font)
        font.save(OUT / f"{name}.ttf")
        print(f"{name:20} {(OUT / f'{name}.ttf').stat().st_size >> 10} KB", file=sys.stderr)
    parts = ["The fonts in this folder are cut-down versions of the following, each under the licence below."]
    licence = ""
    for folder in sorted({f for f, _, _ in FONTS.values()}):
        lines = fetch(f"{folder}/OFL.txt", cache).decode("utf-8-sig").replace("\r\n", "\n")
        owner, _, rest = lines.partition("\n")
        if "with reserved font name" in lines.lower():
            raise SystemExit(f"{folder} reserves its name")
        parts.append(f"- {owner.strip()}")
        if not licence:
            licence = rest.strip()
    (OUT / "OFL.txt").write_text("\n".join(parts) + "\n\n" + licence + "\n", "utf-8", newline="\n")


if __name__ == "__main__":
    main()
