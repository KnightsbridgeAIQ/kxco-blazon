# KXCO Blazon

![A coat of arms with a knight's helmet, three stars and the motto "Drawn as written", beside the words "Describe it. See it drawn."](https://raw.githubusercontent.com/KnightsbridgeAIQ/kxco-blazon/main/docs/banner.png)

*Drawn with Blazon.*

**Describe it. See it drawn.** A drawing tool for AI agents: banners, covers, social
posts and cards from a plain-language request.

> Make an Instagram post announcing our Friday opening, dark blue and gold.

A *blazon* is the medieval written description of a coat of arms, precise enough for
an artist to draw it. This works the same way: your AI writes a description,
Blazon draws it.

- **No image model, no API key, no cost per picture.** The agent you already use does
  the thinking. Drawing happens on your machine, in Rust.
- **Text is exact.** It is set from real fonts, so it is sharp and spelled as
  written, with Arabic and Hebrew joined and ordered correctly. If a font lacks a
  character, you are told.
- **It checks its own work.** Overlapping or covered text, poor contrast and anything
  off the edge are reported to the agent, which fixes them before you see the picture.
- **Changes stay small.** Each picture has a scene file, so "make the title red"
  changes the title and nothing else.

It works with any AI that can write a file and run a command. There is a one-step
add-on for Claude Code, which is the agent it has been tested with so far, and a connector
for chat apps.

It does not make photographs, people or realistic scenes. Those need an image model.

## Install

### Any agent

```bash
pip install kxco-blazon
```

Then tell your agent, in the chat or in its instructions file (`AGENTS.md`,
`GEMINI.md`, Cursor rules and so on):

> To draw a picture, run `python -m kxco_blazon --guide` and follow it.

### Claude Code

```
/plugin install blazon --marketplace KnightsbridgeAIQ/kxco-blazon
```

Then ask for a picture. Claude installs the Python package the first time.

### Chat apps

An app that cannot run commands but takes MCP connectors, such as Claude Desktop, can use
Blazon too. Install the package, make a folder for the pictures, and add this to the app's
connector settings:

```json
{ "mcpServers": { "blazon": {
  "command": "kxco-blazon", "args": ["connect", "C:\\Users\\you\\Pictures\\Blazon"]
} } }
```

The connector runs on your machine and reads and writes only in that folder (fonts aside).
It does not replace a file it did not make unless the assistant is told to. `--brand FOLDER` draws with your brand kit
and `--seal KEY` seals every picture, without showing the key to the assistant.

All of these need Python 3.10 or later.

## What it looks like

The agent writes a scene and runs one command:

```bash
python -m kxco_blazon poster.scene.json poster.png
```

```json
{
  "size": [1080, 1080],
  "background": { "from": "#061121", "to": "#0D203A" },
  "elements": [
    { "type": "star", "center": [540, 330], "radius": 120, "color": "#F0D890", "to": "#B8923C" },
    { "type": "text", "text": "Opening Friday", "box": [90, 520, 900, 240], "size": 100,
      "font": "bold", "color": "#F6F1E6", "align": "center" }
  ]
}
```

```
wrote poster.png (1080x1080)
  elements[1] (text) 'Opening Friday': 100 px at x=112 y=540 855x73
no layout problems found
```

The [guide](https://github.com/KnightsbridgeAIQ/kxco-blazon/blob/main/python/kxco_blazon/guide.md) documents the whole format. From Python, `kxco_blazon.scene.render(scene)`
returns the image and the list of warnings.

### Scenes you did not write

A scene can only use files in its own folder, plus the system's fonts. `--allow FOLDER`
(`allow=` in Python) opens up another one. Size, text, points, picture files and total
drawing work are all capped, so a hostile scene ends in an error. To serve strangers,
still run Blazon with a time and memory limit: the heaviest scenes allowed take around
half a minute and 1 GB.

## Layout

A `stack` places its items one after another, down or across, and stacks go inside stacks:
enough for a price list, a menu, steps, cards and buttons. Blazon measures the text, so a
longer name moves everything below it along instead of running into it.

## Fonts

![The twenty-four fonts that come with Blazon, each setting a short line of text](https://raw.githubusercontent.com/KnightsbridgeAIQ/kxco-blazon/main/docs/fonts.png)

Twenty-four fonts come with Blazon and are used by name, so a scene looks the same on every
machine. Any other TTF or OTF file works too.

## Icons and drawings

Over 1,400 icons come with Blazon. `kxco-blazon icons coffee` finds them by what they show, and
an `icon` element draws one in any colour and size. A `path` element draws SVG path data, such
as a logo of your own.

## Brand kits and templates

![Twenty-two of the included templates, filled in with sample text: posters, menus, price lists, charts, covers and more](https://raw.githubusercontent.com/KnightsbridgeAIQ/kxco-blazon/main/docs/templates.png)

Thirty designs are included, each with its own colours and fonts. A brand kit replaces those with
yours, and keeps text readable whether your accent colour is light or dark.

```bash
kxco-blazon new certificate award.scene.json     # copy a template; `new` alone lists them all
kxco-blazon award.scene.json award.png --brand ourbrand \
  --set name="Sample Person" --set reason="has completed the course" \
  --set issuer="Example Ltd" --set date="1 January 2027"
```

A brand kit is a folder with a `brand.json`: colours, fonts, logo and rules. One design
then serves any brand, and a picture that breaks the rules is not drawn. Sign the kit and
an altered one is refused too. The guide has the format.

## Charts, tables and languages

`bars`, `lines` and `table` elements draw from the figures you give, with each amount
written on the chart. They follow the brand kit, and bars always start at zero.

`versions` holds one design in several sizes or languages, all drawn by one command.
`"mirror": true` turns a layout round for Arabic and Hebrew.

## Print

```bash
kxco-blazon poster.scene.json poster.pdf --width 420mm --bleed 3mm
```

A PDF keeps shapes, letters and QR codes as outlines, sharp at any size. Blazon warns where
something stops at the edge instead of running into the bleed. Colours are RGB. A PDF can be
sealed too, and only that exact file passes: any change, or saving it again, is noticed.

## Animation

```bash
kxco-blazon post.scene.json post.gif
```

Elements with an `"enter"` come in one after another, and the last frame is the finished
picture. The same scene still draws the still. GIF has 255 colours: flat designs keep their
exact colours, photographs do not.

## Sealed pictures

A seal proves which key vouched for a picture and that not one byte has changed since.
It is a post-quantum signature, ML-DSA-87 (NIST FIPS 204), so it is built to hold up
against quantum computers as well. Sealing and checking work offline and need no
account.

```bash
kxco-blazon keygen mykey                                   # once; publish the fingerprint
kxco-blazon poster.scene.json poster.png --seal mykey      # draw and seal
kxco-blazon verify poster.png --signer mykey/public-key.hex
```

```
GENUINE: exactly the file that was sealed
```

- The seal travels inside a PNG and is also written to `poster.png.seal.json`. Keep that
  file: social media and most editors drop the seal inside. It can still prove a copy
  that was saved again without loss, but not one that was compressed again.
- A copy must also be plain. One with an animation, a colour profile or gamma, EXIF or XMP
  data, or anything after the end of the picture is reported as changed, even if its pixels
  match, because a viewer could show something else. If the picture you seal has any of
  these, only that exact file passes.
- Always name the signer you expect. Anyone can seal any picture with their own key.
- `--record` also puts the seal's SHA-256 on Armature, KXCO's public ledger, which
  proves that the sealed picture existed by then. `verify --chain` looks it up, through KXCO's
  server or your own (`--rpc`). Recording needs a registered key and a relay licence:
  [admin@kxco.ai](mailto:admin@kxco.ai). The picture itself never leaves your machine.
  Recording is new and has not been tried on the live network yet, only against a test server.
- A `seal` element draws a visible mark with a QR code to a page of yours. The mark can
  be copied onto another picture, so that page should show the original.
- A seal does not prove who designed a picture or who owns it.

Seals are `kxco-pq-attest` version 2 envelopes, so the
[other KXCO tools](https://www.npmjs.com/package/kxco-pq) can check the signature too.

### Certificates in bulk

```bash
kxco-blazon new sealed-certificate award.scene.json
kxco-blazon batch award.scene.json people.csv awards --label name --seal mykey --pages
```

Each row of the table becomes a sealed picture with its own QR code, and `--pages` writes
the web page each code leads to, ready for your site. `--record` adds one Armature record
for the whole batch, and every picture can still be checked alone.

## The image library underneath

Scenes are drawn by `AIImage`, which is also useful by itself for preparing images for
AI models:

```python
import kxco_blazon as blazon

batch = blazon.batch_to_nchw(paths, 1024, 1024, "neg_one_one", fit="cover")
# float32, (N, 3, 1024, 1024), decoded and resized on all cores

img = blazon.open("photo.jpg").snap_to_bucket("sdxl")     # nearest SDXL size
img.to_torch("neg_one_one")                               # needs PyTorch
img.save("out.png", metadata={"prompt": "...", "seed": 42})
blazon.read_metadata("out.png")["seed"]                   # "42"
```

- PNG text metadata follows an image through every operation. Save with `metadata={}`
  to leave it out.
- Truncated JPEGs raise an error instead of decoding to half a picture.
- Batches work in PyTorch `DataLoader` workers, including after `fork()`. Set
  `RAYON_NUM_THREADS=1` there so workers do not compete.
- Images are 8-bit RGB or RGBA, immutable, and limited to 268 megapixels. ICC profiles
  are ignored. WebP is written losslessly. For files you do not trust, pass
  `max_pixels` to `open` or `from_bytes`.
- Unreadable files raise `OSError`, bad contents or arguments raise `ValueError`.

JPEG 2048x1536 to 1024x768, Lanczos, 6 logical CPUs, Windows 10, Pillow 12.2:

| Task | Pillow | Pillow, 6 threads | Blazon |
|---|---:|---:|---:|
| Resize one image | 37.6 ms | | **6.8 ms** |
| 50 images to NHWC uint8 | 3165 ms | 984 ms | **378 ms** |
| 50 images to NCHW float32 | | 1382 ms | **567 ms** |

Measure your own machine with `python benchmarks/bench_vs_pillow.py`.

## Development

Needs Rust 1.89 or later.

```bash
pip install maturin mypy pytest pillow
maturin develop --release
pytest
mypy
cargo fmt --check && cargo clippy -- -D warnings
```

To try the add-on from a checkout: `claude --plugin-dir ./plugin`

## License

Copyright KXCO. MIT or Apache-2.0, at your option. The bundled fonts have their
own: DejaVu a permissive one, in `assets/LICENSE-DejaVu.txt`, and the others the SIL Open Font
License, in `python/kxco_blazon/fonts/OFL.txt`. The icons are from Phosphor, under the
MIT licence in `assets/LICENSE-Phosphor.txt`. Pictures made with them are yours.
