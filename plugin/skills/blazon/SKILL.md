---
name: blazon
description: Draw designed images (banners, blog covers, social posts, Instagram and LinkedIn graphics, ads, title cards, certificates, announcement cards) as PNG, JPEG or WebP files. Use when the user asks to make, generate or redesign such a picture, or to change one made earlier. Not for photographs, people or realistic scenes, which need an image-generation model.
---

# Blazon

You describe a picture as a JSON scene. Blazon sizes the text, draws it and tells
you what looks wrong. It is exact: text is always spelled as written.

## Setup

Check with `python -c "import kxco_blazon"`. If that fails, install it with
`python -m pip install kxco-blazon`.

## Workflow

1. Settle the facts. Use the brand's real colours, logo and wording if they can be
   found in the project or on its website. Never invent prices, statistics, quotes,
   awards or customer names.
2. Pick the size if the user did not (table below).
3. Write the scene to `<name>.scene.json`, next to where the picture goes.
4. Run `python -m kxco_blazon <name>.scene.json <name>.png`. Fix every `warning:`,
   or be able to say why it is fine. An `error:` names the element at fault. Read the
   listed text sizes too: `88 px (asked 112)` means the text had to shrink.
5. **Open the picture and look at it.** The checks catch collisions and faint text,
   not ugliness. Look for lopsided spacing, a weak focal point and cramped edges,
   seams and notches where shapes meet, and go round again until you would be happy
   to publish it. The checks do not judge spacing between things.
6. Tell the user where the picture is, and mention any wording you made up. Keep
   the scene file, and the script if one generated it: later changes are edits to
   those, not a fresh start.

If the user wants something realistic (a photo, a person, a landscape), say that
Blazon cannot do it instead of approximating it with shapes.

| For | Size |
|---|---|
| Instagram feed | 1080 x 1350 |
| Instagram or WhatsApp story | 1080 x 1920 |
| Square post | 1080 x 1080 |
| LinkedIn or link preview | 1200 x 627 |
| X header | 1500 x 500 |
| YouTube thumbnail | 1280 x 720 |
| Blog cover | 1600 x 840 |

Keep words out of the outer 60 px. In stories, also out of the top and bottom 250 px,
which the app covers with its own buttons. Artwork can run to every edge.

## Scene format

```json
{
  "size": [1080, 1350],
  "background": { "from": "#061121", "to": "#0D203A", "angle": 90 },
  "elements": [
    { "type": "circle", "center": [540, 400], "radius": 260, "color": "#C9A24A40", "blur": 90 },
    { "type": "text", "text": "Opening Friday", "box": [90, 520, 900, 220],
      "size": 110, "font": "bold", "color": "#F6F1E6", "align": "center", "valign": "middle" },
    { "type": "pills", "items": ["Coffee", "Cake"], "at": [90, 800], "size": 30,
      "fill": "#C9A24A", "color": "#061121", "max_width": 900, "align": "center" }
  ]
}
```

- The origin is the top left and units are pixels. Elements are drawn in order.
- Colours are `#RRGGBB` or `#RRGGBBAA`; the last pair is opacity, `00` to `FF`.
- `background` is a colour or a gradient. Angle 90 runs downwards, 0 to the right.
- Any element may carry a `"note"`, which is repeated in warnings about it. Unknown
  keys are errors.

| Type | Required | Optional |
|---|---|---|
| `text` | `text`, `box` [x, y, w, h], `size`, `color` | `font`, `align` (left, center, right), `valign` (top, middle, bottom), `line_height` (1), `tracking` (0), `fit`, `lines`, `trim`, `balance`, `mark`, `rotate` |
| `pills` | `items`, `at` [x, y], `size`, `fill`, `color` | `font`, `gap`, `max_width`, `align` |
| `rect` | `box`, `color` | `radius`, `to`, `blur`, `stroke`, `stroke_width`, `rotate` |
| `circle` | `center`, `radius`, `color` | `to`, `blur`, `stroke`, `stroke_width` |
| `star` | `center`, `radius`, `color` | `tips` (5), `inner` (0.4), `to`, `blur`, `rotate` |
| `polygon` | `points` [[x, y], ...], `color` | `smooth`, `to`, `blur`, `rotate` |
| `line` | `points`, `color` | `smooth`, `width` (2), `blur`, `rotate` |
| `icon` | `name`, `box`, `color` | `style` (fill, regular, bold), `to`, `blur`, `rotate` |
| `path` | `d`, `box`, `color` | `view` [x, y, w, h], `to`, `blur`, `rotate` |
| `image` | `path`, `box` | `fit` (contain, cover), `opacity`, `radius`, `focus` [x, y], `duotone` [dark, light], `rotate` |
| `qr` | `text`, `box` | `color` (#000000), `background` (#FFFFFF) |
| `seal` | `url`, `box` | `label` (Sealed), `color`, `background`, `radius` |
| `bars` | `box`, `labels`, `values`, `size`, `color`, `ink` | `direction` (across, up), `highlight`, `rest`, `prefix`, `suffix`, `decimals`, `font` |
| `lines` | `box`, `labels`, `series` [{`name`, `values`, `color`}, ...], `size`, `ink` | `zero`, `grid`, `width`, `prefix`, `suffix`, `decimals`, `font` |
| `table` | `box`, `columns`, `rows`, `size`, `ink` | `grid`, `font`, `head_font` |
| `stack` | `box`, `items` | `direction` (down, across), `gap` (24), `align`, `valign`, `fill`, `radius`, `pad` |

- **Text:** `size` is the largest size you want. The text wraps inside `box` and
  shrinks until it fits, so give each text its own box, or put them in a `stack`. `\n` forces a line break. Lines are 1.2 to 1.5 x `size` apart, depending on the font, multiplied
  by `line_height`. The listed position and height are those of the
  letters themselves, from the top of the capitals to the last baseline.
- **Headlines:** set `"fit": true` to make the text as large as the box allows, up to `size`,
  without a warning, and `"lines": 1` to keep it on one line. `"balance": true` makes wrapped lines about equally long. `"trim": true`
  places the letters themselves against the box, without the air that fonts keep above and
  below, so that `middle` is the true middle and gaps come out as you wrote them.
  In a `stack`, `trim` is on already. Headlines of more than one line look better tight:
  `"line_height": 0.85` to `0.95`, or 0.7 to 0.8 in `nunito-black` and `bebas`.
- **Accent words:** put `**` around them and say how they differ:
  `"text": "Up to **40%** off", "mark": { "color": "#FFD400", "font": "anton" }`.
- **`rotate`** turns an element clockwise about its middle, in degrees. Use it for one thing
  at most, by -8 to 8, or by 90 or -90 for text up the side.
- **Fonts:** choose from the list below by name. `sans`, `bold` and `mono` are plain and
  cover the most scripts. None has emoji. Otherwise give the path of a TTF or OTF file with
  fixed weight: use the brand's own font if there is one. Files are found next to the scene
  and in the machine's font folders. A character the font lacks is drawn as an empty box and
  reported: change the font or the wording.
- **Arabic, Hebrew and Indian scripts** are joined and ordered correctly. Write the
  text in normal reading order, never reversed, and set `align` to `right` for
  right-to-left languages.
- **Pills** are labels that size and wrap themselves. Each is twice `size` high. They
  fill the space from `at` to `at` + `max_width`, and `align` works within it. For a
  button or bar of a set width, put a centred `text` in the same box as a `rect`.
- **`smooth`** (true or false) rounds a polygon or line into a curve through its
  points. Six to ten points are enough for a wave or a hill. For a shape with a sharp tip use `path`.
- **`to`** makes a gradient from top (`color`) to bottom (`to`).
- **`blur`** makes glows and shadows. A shadow is the same shape a little lower,
  drawn first, in `#00000080` with `blur` 15. For an outline without a fill, set
  `color` to `#00000000`.
- **Icons:** over 1,400, found by what they show: `python -m kxco_blazon icons coffee` lists
  names. Use one style throughout a picture: `fill` is strongest, `regular` and `bold` are
  outlines. Use an icon rather than building a symbol from shapes. They hold no company logos.
- **`path`** fills an SVG path. `d` is the path data and is fitted into `box`, keeping its
  proportions. `view` is the SVG's `viewBox`; without it the shape itself fills the box. Use
  it for a single-colour logo or a drawing of your own. With `box` and `view` both set to the
  whole picture, such as `[0, 0, 1080, 1350]`, `d` is in the picture's own pixels: the best way
  to draw curves, ellipses (two `A` arcs) and leaves. It is filled, not outlined; `line` draws
  strokes, with round ends.
- **Images** are PNG, JPEG or WebP. A logo on a white background needs its background
  removed first.
  With `"fit": "cover"`, `focus` says which part must stay: `[0.5, 0]` keeps the top, where
  faces usually are. `duotone` redraws a photo in two colours, which ties a mixed set
  together and calms a busy background. To set text on a photo, first lay a `rect` over that
  part, from `#00000000` to `#000000CC`.
- **QR codes** are drawn exactly and keep their own white margin. Keep them dark on
  light and at least 200 px wide, and put nothing on top.
- Font and image paths are relative to the scene file. Files outside its folder are
  refused, except fonts in the system's own font folders. Copy what you need next to
  the scene. Add `--allow <folder>` only for a folder the user named.
- Limits: 33 megapixels, 1000 elements, 20,000 points or 10,000 characters in one
  element. JPEG has no transparency, so a transparent background turns white.
- Shapes that only touch show a hairline between them. Overlap them by a few pixels.

### Stacks: let Blazon do the sums

Use a `stack` whenever things follow one another: a headline with its details, a price list,
steps, a button, an icon beside text. It measures its items and places them with even gaps,
so nothing collides and a change of wording moves the rest along.

```json
{ "type": "stack", "box": [90, 120, 900, 1100], "gap": 40, "valign": "middle", "items": [
  { "type": "text", "text": "Halden Hair", "size": 110, "font": "fraunces-bold", "color": "#2B1B14" },
  { "type": "rect", "height": 4, "width": 120, "color": "#8C4A2F" },
  { "type": "stack", "direction": "across", "align": "spread", "items": [
    { "type": "text", "text": "Cut", "size": 48, "font": "fraunces", "color": "#2B1B14" },
    { "type": "text", "text": "£45", "size": 48, "font": "fraunces-bold", "color": "#8C4A2F" } ] },
  { "type": "stack", "width": "fit", "fill": "#8C4A2F", "radius": 40, "pad": [48, 28], "space": 70, "items": [
    { "type": "text", "text": "Book now", "size": 36, "font": "inter-bold", "color": "#FFFFFF" } ] }
] }
```

- Items are ordinary elements without `box`, `at` or `max_width`. Text and `pills` find their own height. Give
  anything else a `height`, and a `width` too in a stack that runs `across`. Stacks go inside
  stacks.
- `gap` is the space between items, and `space` on an item replaces the gap before it. Gaps
  are measured from the baseline to the next capitals. Letters that hang down, as in g and y,
  take some of it, so give a large headline more `space` after it.
- `align` (left, center, right) and `valign` (top, middle, bottom) say where the items sit in
  the box. `spread` pushes them apart to fill it: `valign` in a stack that runs down, `align`
  in one that runs across.
- `fill`, `radius` and `pad` (one number, or [sides, top and bottom]) put a panel behind. With
  `"width": "fit"` an inner stack is as wide as its contents, which makes a button or a tag.
- If it is all too tall, every text in it shrinks by the same share, and you are told. Text with
  `"fit": true` gives way first: set it on the headline, and ask for the largest size you want.

Generate long element lists (grids, patterns, charts, illustrations) with a short
script rather than by hand. For a figure or an animal, define half of it as flat
polygons around a centre line, mirror them, and colour the far half a shade darker. Charts have their own elements, below.

## Fonts

The font sets the mood more than anything else. Pick one pair, and use the first for the
headline only.

| Mood | Headline | Everything else |
|---|---|---|
| Clear, modern | `inter-bold` | `inter` |
| Confident, business | `archivo-black` | `inter` |
| Loud, sport, sale | `anton` or `archivo-wide` | `inter-bold` |
| Poster, music, event | `bebas` | `space-grotesk` |
| Warm, food, craft, books | `fraunces-bold` | `fraunces` or `inter` |
| Elegant, fashion, hotel, wedding | `cormorant-bold` or `cormorant-italic` | `cormorant`, at 32 px or more |
| Formal, legal, certificate | `cinzel` | `cormorant` |
| Technology, science | `space-grotesk-bold` | `space-grotesk`, `jetbrains-mono` for code |
| Friendly, children, health | `nunito-black` | `nunito` |
| Modern Arabic | `cairo-bold` | `cairo` |
| Classical Arabic | `amiri-bold` | `amiri` |

For a word or two: `caveat` (handwriting), `pacifico` (brush script), `great-vibes` (formal
script, for a name). `bebas` and `cinzel` only have capitals. Never set a script font in
capitals. Greek and Cyrillic are in `inter` and `jetbrains-mono`; check the others' warnings.

## Charts and tables

`size` is the text size throughout and `ink` the colour of text and axes.

- **`bars`** compares amounts. Bars start at zero and each carries its figure. Use `across`
  for long labels, `up` for a few short ones or for periods. To make one point, list the
  bars that matter in `highlight` and give the others a quiet colour in `rest`. Sort by
  amount unless the labels have an order of their own.
- **`lines`** shows change over time: up to four, each named at its end. `null` leaves a
  gap. `labels` must be evenly spaced in time. The scale does not start at zero unless
  `"zero": true`, so say so if a small change could look large. Colours must differ
  clearly. For two measures with different units, make two charts.
- **`table`** is for looking figures up. Numbers in a column are written alike and lined up.
- `prefix` (such as $), `suffix` (%, bn) and `decimals` set how figures are written.

Use real figures only and copy them exactly. Put a headline above that says what the chart
shows, and the source and date below. Never make up data; if it is an example, write
"Sample data" in the picture.

## Brand kits

A brand kit is a folder with a `brand.json` holding an organisation's colours, fonts, logo
and rules. If the project has one, use it: add `--brand <folder>`, and write `$accent`
for a colour (`$accent@80` with opacity), `$heading` for a font and `$logo` for an image
path instead of spelling them out. `python -m kxco_blazon brand <folder>` lists what a kit
has. Without a kit, `$paper`, `$ink`, `$accent`, `$muted`, `$heading` and `$body` still
work, with plain values. Any kit also has `$on-accent`, for text on the accent colour, and
`$accent-on-paper` and `$accent-on-ink`, for large text in the accent colour on those two: they stay readable whatever the
colours are. Without a kit, elements with path `$logo` are left out. A scene can set those
values itself: `"look": { "accent": "#B8502E", "heading": "fraunces-bold" }` beside `elements`.

```json
{
  "name": "Example Ltd",
  "colors": { "paper": "#FFFFFF", "ink": "#101820", "accent": "#0B6E4F", "muted": "#55606B" },
  "fonts": { "heading": "fonts/Heading.ttf", "body": "sans" },
  "images": { "logo": "logo.png" },
  "rules": { "colors": true, "fonts": true, "logo": true, "min_text": 24 }
}
```

Use the names above so that the templates fit any kit; others can be added. Take the
values from the brand's own material, never guess them. With `colors` or `fonts` set,
nothing outside the kit may be used; with `logo`, every picture must show it. A picture
that breaks a rule is not drawn, and the message lists every problem: fix the scene, never
the kit. `brand <folder> --sign <key folder>` signs a kit, and `--brand-signer` refuses one
that is unsigned or altered.

## Templates

Look here before you lay out a picture yourself: `python -m kxco_blazon new` lists thirty
ready-made designs, among them event, sale, menu, price list, job, product, talk, report,
invitation, steps, comparison, charts and a carousel. `new <name>` shows what one asks for, and
`new <name> x.scene.json` copies it. Draw it with `--set name="..."` for each field, leave
out the optional ones you have nothing for, and never fill them with made-up facts.

The copy is yours to edit: change `look`, the icon, the words or the layout so that it suits the
subject and two pictures do not look the same. Each template has a `look`, the colours and fonts
that `$accent`, `$heading` and the rest stand for. A brand kit takes its place.

To make a template, put `{{name}}` in any text and list it under a top-level
`"fields": { "name": "what goes there" }`. A field with `{ "about": "...", "default": "..." }`
may be left out. With an empty default it is optional: the text, picture or icon that it
would have filled is left out, along with the tick or number beside it in a row.

## Several sizes from one design

Give the elements an `"id"` and list the other versions under `"versions"`, each with its
`size` and what differs by id. `null` leaves an element out. One command then writes `x.png`,
`x-square.png` and `x-story.png`. The `announcement` template shows how.

```json
"versions": {
  "story": { "size": [1080, 1920], "elements": { "headline": { "box": [90, 400, 900, 500] }, "map": null } }
}
```

Lay each size out for its own shape rather than squeezing the first one in, and look at
every picture. `--only story` draws just that one.

A translation is a version as well: give each text element its new `text`. For Arabic or
Hebrew add `"mirror": true`, which turns the layout round; `box` values you then write are
the final ones. Have a speaker of the language check it before it is published.

```json
"versions": { "ar": { "mirror": true, "elements": { "headline": { "text": "..." } } } }
```

## Print

Write to a `.pdf` for print: `python -m kxco_blazon x.scene.json x.pdf --width 210mm`. Shapes
and letters stay sharp at any size. Photographs should have at least 300 pixels for each
inch they cover.

If anything touches the edge and the sheet will be cut, add `--bleed 3mm` and carry those
shapes and photographs past the edge, into negative coordinates and beyond `size`. Blazon
says by how many pixels. Keep text well inside. Colours are RGB, which print shops convert.
Blurred shapes are stored as pixels.

## Animation

Write to a `.gif` and the picture comes together piece by piece. Give elements an `enter`:
`{"at": 1.0, "take": 0.5, "from": "below"}`, in seconds. `from` is below, above, left, right
or none, and each part also fades in. The last frame is the finished picture, and other
formats ignore `enter`, so one scene serves for both.

- `"animation": {"seconds": 6, "loop": true}` beside `elements` sets the length. Without it,
  the finished picture stays for two and a half seconds.
- Leave the headline still: many places show only the first frame. Move three to six things,
  about 0.4 seconds apart, in the order they should be read, and allow time to read the end.
- A GIF has 255 colours, so photographs look rough. Flat shapes and text stay exact.

## Many pictures from a table

`python -m kxco_blazon batch x.scene.json people.csv <new folder> --label name` draws one
picture for each row. The first line of the CSV names the template's fields. Draw one row
first and look at it, then the longest name, then run them all. Nothing is written unless
every picture can be drawn. Add `--seal <key folder>` to seal each one.

For certificates use the `sealed-certificate` template with `--pages`, which also writes
`check/<id>/index.html` for every picture, for the user to publish at the address in its
`check` field. Those pages show names, so remind the user that publishing them makes the
names public. `--record` puts a single record on Armature for the whole batch.

## Sealing

A seal is a post-quantum signature (ML-DSA-87) showing which key vouched for a picture
and that nothing has changed since. Seal only when the user asks, and only with the
user's own key.

- `python -m kxco_blazon keygen <folder>` makes a key. Ask before making one, never
  print or copy `secret-key.hex`, and tell the user to back it up.
- Draw and seal: `python -m kxco_blazon x.scene.json x.png --seal <key folder>`. Add
  `--title "..."` for one public line that is signed too. To seal a picture that
  already exists: `python -m kxco_blazon seal x.png --key <key folder>`.
- Check: `python -m kxco_blazon verify x.png --signer <public-key.hex or fingerprint>`.
  Without `--signer` it cannot say whose seal it is.
- `--record` also puts the seal's hash on Armature, KXCO's public ledger. That is
  permanent and needs a licence, so do it only when the user asks for it. Tell them that
  it has not been tried on the live network yet.
- The seal goes inside a PNG and into `x.png.seal.json`. Social media and most editors
  drop the one inside, so tell the user to keep that file with the original.
- A copy saved again without loss still passes, but not with a colour profile, EXIF data or
  an animation added: viewers could show it differently, so it is reported as changed.
- The `seal` element is a visible mark: a QR code to a page where people can check the
  picture. `url` is the user's own https address containing `{id}`. It can only be drawn
  with `--seal`. Ask for the address; never invent one. Make the box about 2.3 times as
  wide as it is high, and at least 250 px high.
- A seal does not prove who designed a picture or who owns it. Do not say it does.

## Making it look good

- One idea per picture. One thing, a headline or a drawing, should be seen first: make
  it at least twice the size of whatever comes second.
- Few words. People glance at a post for about a second.
- Two or three colours plus neutrals. Save the accent for what matters most.
- Line things up. Use the same margin on every side and the same left edge, or
  centre everything.
- Empty space is part of the design. If it feels crowded, remove something.
- On a phone a 1080 px post shrinks to about a third, so keep text at 30 px or more.
- Draw something that carries the meaning. Scattered dots and blobs look generic.

For anything a scene cannot express, use the Python API: `kxco_blazon.scene.render(scene)`
returns `.image`, an `AIImage` with methods such as `draw_polygon`, `blur`,
`alpha_composite`, `to_numpy` and `save`.
