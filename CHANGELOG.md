# Changelog

## 0.4.0 - 2027-01-02

### Added

- Twenty-four fonts, used by name, such as `"font": "fraunces-bold"`. The guide says which
  suit what. All are under the SIL Open Font License.
- `icon` element with over 1,400 icons (Phosphor, MIT licence), and an `icons` command and
  connector tool that find one by what it shows.
- `path` element, and `AIImage.draw_path`, for SVG path data.
- Text: `mark` gives the words between `**` another colour or font, `fit` fills the box,
  `lines` limits how many there are, `balance` evens out the lines, and `trim` places text by its letters.
- `stack` element: items placed one after another, down or across, with even gaps, and inside
  each other for rows, buttons and cards. Positions no longer have to be worked out.
- Twenty-five more templates, thirty in all: event, invitation, party, opening, menu, price list,
  product, sale, job, report, book, podcast, talk, thumbnail, steps, comparison, two charts,
  listing, banner, business card, milestone, appeal, carousel and notice.
- `look` gives a scene or template its own colours and fonts, until a brand kit takes over.
- Optional fields: what an empty field would have filled is left out of the picture.
- `rotate` for text, shapes, icons and pictures; `focus` and `duotone` for photographs.

### Changed

- `new` lists one line for each template; `new <name>` shows its fields.
- The certificate, quote and news cover templates have looks of their own, and the certificates
  larger text.
- Without a brand kit, `$heading` and `$body` are now Inter instead of DejaVu Sans.
- Text positions are now reported from the top of the capitals to the last baseline. Empty
  space around letters no longer counts as an overlap or as running off the edge.
- Large pictures with rounded corners or `opacity` need about a third of the memory.
- Text in a font file is measured up to a hundred times faster where the disk is slow, and
  measuring counts towards the limit on drawing work.

### Fixed

- Contrast is judged behind the letters themselves instead of the whole line, so that text on a
  shape of about its own size is no longer called hard to read, and one letter that runs onto
  another colour is noticed. Letters that hang down into other text are reported.
- The layout report says when a stack has made a text smaller, even slightly.
- Elements outside the picture are reported in one line.
- The axis of a `lines` chart no longer has decimals that it does not need.
- Text in a few fonts could wrap in a box that was exactly wide enough for it.

## 0.3.0 - 2027-01-01

### Added

- Seals: a post-quantum signature (ML-DSA-87, FIPS 204) over a finished picture, kept
  inside a PNG and in a file next to any format. `keygen`, `seal` and `verify` commands,
  `--seal` when drawing, and `kxco_blazon.seal` in Python. Envelopes and key folders
  are those of `kxco-pq-attest` and `kxco-pq-cli`.
- `--record` puts a seal's hash on Armature, and `verify --chain` looks it up. Recording has
  not been tried on the live network yet, only against a test server.
- `qr` element for QR codes, and `seal` element for a visible mark on sealed pictures.
- Brand kits: a folder with colours, fonts, logo and rules, used with `--brand`. Scenes say
  `$accent`, `$heading` or `$logo`, and a picture that breaks the rules is refused. Kits
  can be signed (`brand --sign`, `--brand-signer`).
- Templates with `{{fields}}`, filled in with `--set`. `new` lists and copies the five
  that are included.
- `versions`: one scene in several sizes, each with its own layout. `--only` draws one.
- `"mirror": true` turns a version round for right-to-left languages.
- `bars`, `lines` and `table` elements, with exact figures on the marks.
- PDF output for print, with shapes and letters as outlines: `--width 210mm` sets the printed
  size and `--bleed 3mm` the part that is trimmed off. PDFs can be sealed too.
- `connect`: a connector (MCP server) for chat apps that cannot run commands. It works in one
  folder, and can draw with a brand kit and seal every picture.
- Animated GIFs: elements with an `enter` arrive one after another.
- `batch` draws a picture for each row of a CSV file, seals each, writes a page for checking
  it (`--pages`), and puts one record on Armature for all of them (`--record`).

### Changed

- Building from source needs Rust 1.89, as the libraries used already did.

## 0.2.0 - 2027-01-01

### Changed

- A scene can only use pictures and fonts in its own folder, plus the system's font
  folders. Allow others with `--allow FOLDER` or `render(..., allow=[...])`.
- Scenes are limited to 33 megapixels, 20,000 points and 10,000 characters an element,
  200,000 points, 50,000 characters and 1000 pill labels in all, 67-megapixel picture
  files, and a ceiling on total drawing work.
- Text is set with HarfRust instead of fontdue. Glyphs may sit a fraction of a pixel
  from where they did.
- Saving a scene with a transparent background as JPEG fills it with white.

### Added

- Arabic and Hebrew run right to left, and Arabic and Indian scripts are joined.
- Kerning from a font's GPOS table, and ligatures.
- Warnings for characters the font lacks, text covered by something drawn later,
  pictures outside the canvas, `stroke_width` without `stroke`, and colliding letters.
- `missing_characters()`, and `max_pixels` for `open()` and `from_bytes()`.
- `draw_rounded_rect()` takes fractional positions and sizes.

### Fixed

- Rectangle outlines keep fractional widths; thin ones used to vanish.
- Text on a transparent background was judged against black.
- Huge numbers and deeply nested JSON gave a traceback.
- Enormous rectangles raised a panic that `except Exception` did not catch.
- Fonts are far smaller in memory, and only recent ones are kept. Some damaged fonts
  took half a minute to draw.
- Blurring uses less memory.
