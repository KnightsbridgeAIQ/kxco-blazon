//! Fonts, text shaping and line layout.
//!
//! HarfRust picks and places the glyphs, which gives kerning, ligatures and
//! joined Arabic letters. Lines mixing directions are ordered by the Unicode
//! bidirectional algorithm.

use std::collections::{HashMap, VecDeque};
use std::io::Read;
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock, PoisonError};
use std::time::{Duration, Instant, SystemTime};

use harfrust::font::glyph::outline::{DrawMemory, DrawOptions, OutlineGlyphs, PathSink};
use harfrust::{Buffer, Direction, Feature, Font, GlyphId, ShapeOptions, ShaperFont, Tag};
use tiny_skia::{FillRule, Mask, PathBuilder, PathSegment, Point, Transform};
use unicode_bidi::{Level, ParagraphBidiInfo};
use unicode_script::{Script, UnicodeScript};

use crate::draw::{stamp, visible};
use crate::error::{guard, Error, Result};
use crate::ops::Pixels;

const MAX_FONT_SIZE: f32 = 2048.0;
const MAX_FONT_BYTES: u64 = 128 << 20;
const MAX_CACHED_FONTS: usize = 32;
/// How long a font file is taken to be unchanged.
const RECHECK: Duration = Duration::from_millis(100);
/// Glyph coordinates past this are a broken font, not a design.
const MAX_REACH: f32 = 1e6;
/// Longer texts are not headlines, and equal lines do nothing for them.
const MAX_BALANCED: usize = 8;

const BUILTIN_FONTS: [(&str, &[u8]); 3] = [
    ("sans", include_bytes!("../assets/DejaVuSans.ttf")),
    ("bold", include_bytes!("../assets/DejaVuSans-Bold.ttf")),
    ("mono", include_bytes!("../assets/DejaVuSansMono.ttf")),
];

#[derive(PartialEq)]
struct FontKey(PathBuf, u64, Option<SystemTime>);

/// A font in memory, and when its file was last seen to be unchanged.
struct Kept {
    key: FontKey,
    font: Font,
    checked: Instant,
}

fn parse_font(data: impl Into<harfrust::font::Source>) -> Result<Font> {
    guard("font parsing", || {
        let font = Font::new(data, 0).ok_or_else(|| Error::invalid("not a usable font file"))?;
        if font.num_glyphs() == 0 {
            return Err(Error::invalid("the font has no glyphs"));
        }
        Ok(font)
    })
}

fn read_font(path: &Path) -> Result<Vec<u8>> {
    let too_big = || Error::invalid(format!("font is larger than {} MiB", MAX_FONT_BYTES >> 20));
    let mut bytes = Vec::new();
    std::fs::File::open(path)?
        .take(MAX_FONT_BYTES + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_FONT_BYTES {
        return Err(too_big());
    }
    Ok(bytes)
}

/// Load a font, keeping the most recently used ones in memory.
fn load_font(path: Option<&Path>) -> Result<Font> {
    static BUILTIN: [OnceLock<Font>; 3] = [const { OnceLock::new() }; 3];
    static CUSTOM: Mutex<VecDeque<Kept>> = Mutex::new(VecDeque::new());

    let path = path.unwrap_or(Path::new("sans"));
    for ((name, bytes), slot) in BUILTIN_FONTS.iter().zip(&BUILTIN) {
        if path == Path::new(name) {
            if let Some(font) = slot.get() {
                return Ok(font.clone());
            }
            let font = parse_font(*bytes)?;
            return Ok(slot.get_or_init(|| font).clone());
        }
    }

    // Fitting a text measures it hundreds of times, and asking the disk about the font
    // file can take far longer than the measuring.
    {
        let cache = CUSTOM.lock().unwrap_or_else(PoisonError::into_inner);
        let kept = cache.iter().find(|k| k.key.0 == path);
        if let Some(kept) = kept.filter(|k| k.checked.elapsed() < RECHECK) {
            return Ok(kept.font.clone());
        }
    }

    let stat = std::fs::metadata(path).map_err(|e| Error::from(e).at(path))?;
    if !stat.is_file() {
        return Err(Error::invalid("not a font file").at(path));
    }
    let key = FontKey(path.to_path_buf(), stat.len(), stat.modified().ok());
    {
        let mut cache = CUSTOM.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(i) = cache.iter().position(|k| k.key == key) {
            if let Some(mut hit) = cache.remove(i) {
                hit.checked = Instant::now();
                let font = hit.font.clone();
                cache.push_back(hit);
                return Ok(font);
            }
        }
    }
    let font = read_font(path)
        .and_then(parse_font)
        .map_err(|e| e.at(path))?;
    let mut cache = CUSTOM.lock().unwrap_or_else(PoisonError::into_inner);
    // An older version of the same file would be found first.
    cache.retain(|k| k.key.0 != key.0);
    cache.push_back(Kept {
        key,
        font: font.clone(),
        checked: Instant::now(),
    });
    let held = |c: &VecDeque<Kept>| c.iter().map(|k| k.key.1).sum::<u64>();
    while cache.len() > 1 && (cache.len() > MAX_CACHED_FONTS || held(&cache) > MAX_FONT_BYTES) {
        cache.pop_front();
    }
    Ok(font)
}

/// Starts and ends a marked stretch. Unicode promises never to make it a character.
pub const MARK: char = '\u{fdd0}';

/// How a block of text is set.
pub struct Style<'a> {
    pub size: f32,
    pub font: Option<&'a Path>,
    pub max_width: Option<f32>,
    pub line_height: f32,
    /// Extra space between letters, in pixels.
    pub tracking: f32,
    /// 0 for left, 0.5 for centre, 1 for right.
    pub align: f32,
    /// Font of the stretches between [`MARK`]s. Without one, those are not looked for.
    pub mark: Option<&'a Path>,
    /// Make the lines of wrapped text about equally long.
    pub balance: bool,
}

/// One paragraph, cut into stretches that share a script and a direction.
struct Paragraph<'t> {
    text: &'t str,
    bidi: ParagraphBidiInfo<'t>,
    scripts: Vec<(Range<usize>, Script)>,
    /// Marked stretches, in order.
    marks: Vec<Range<usize>>,
}

struct Piece {
    range: Range<usize>,
    script: Script,
    rtl: bool,
    marked: bool,
}

struct ShapedGlyph {
    id: GlyphId,
    marked: bool,
    /// Byte offset in the paragraph of the character it came from.
    cluster: usize,
    advance: f32,
    /// The part of `advance` that is tracking.
    gap: f32,
    dx: f32,
    dy: f32,
}

fn clean(source: &str) -> String {
    source
        .chars()
        .map(|c| match c {
            '\t' | '\u{2028}' | '\u{2029}' => ' ',
            c => c,
        })
        .filter(|c| !c.is_control())
        .collect()
}

/// Take the marks out of a line, and say which parts they enclosed. `on` carries a
/// stretch over to the next line.
fn unmark(source: &str, on: &mut bool) -> (String, Vec<Range<usize>>) {
    let (mut text, mut marks) = (String::with_capacity(source.len()), Vec::new());
    for (i, part) in source.split(MARK).enumerate() {
        if i > 0 {
            *on = !*on;
        }
        let start = text.len();
        text.push_str(part);
        if *on && start < text.len() {
            marks.push(start..text.len());
        }
    }
    (text, marks)
}

impl<'t> Paragraph<'t> {
    fn new(text: &'t str, marks: Vec<Range<usize>>) -> Self {
        // Punctuation, digits and spaces go along with the letters around them.
        let mut scripts: Vec<(Range<usize>, Script)> = Vec::new();
        for (at, c) in text.char_indices() {
            let end = at + c.len_utf8();
            let script = match c.script() {
                Script::Inherited => Script::Common,
                s => s,
            };
            match scripts.last_mut() {
                Some((range, last)) if script == Script::Common || *last == script => {
                    range.end = end;
                }
                Some((range, last)) if *last == Script::Common => {
                    range.end = end;
                    *last = script;
                }
                _ => scripts.push((at..end, script)),
            }
        }

        Self {
            text,
            bidi: ParagraphBidiInfo::new(text, None),
            scripts,
            marks,
        }
    }

    fn pieces(&self, line: Range<usize>, visual: bool) -> Vec<Piece> {
        let mut out = Vec::new();
        let runs = if line.is_empty() {
            Vec::new()
        } else if !self.bidi.has_rtl() {
            vec![line]
        } else if visual {
            self.bidi.visual_runs(line).1
        } else {
            level_runs(&self.bidi.levels, line)
        };
        for run in runs {
            let rtl = self.bidi.levels.get(run.start).is_some_and(Level::is_rtl);
            let first = out.len();
            let from = self.scripts.partition_point(|(r, _)| r.end <= run.start);
            for (range, script) in &self.scripts[from..] {
                if range.start >= run.end {
                    break;
                }
                let (mut at, end) = (range.start.max(run.start), range.end.min(run.end));
                while at < end {
                    let next = self.marks.iter().find(|m| m.end > at);
                    let marked = next.is_some_and(|m| m.start <= at);
                    let stop = next.map_or(end, |m| if marked { m.end } else { m.start });
                    out.push(Piece {
                        range: at..stop.min(end),
                        script: *script,
                        rtl,
                        marked,
                    });
                    at = stop.min(end);
                }
            }
            if visual && rtl {
                out[first..].reverse();
            }
        }
        out
    }
}

/// Stretches of equal direction, in reading order.
fn level_runs(levels: &[Level], line: Range<usize>) -> Vec<Range<usize>> {
    let mut out: Vec<Range<usize>> = Vec::new();
    for at in line {
        match out.last_mut() {
            Some(r) if levels.get(r.start) == levels.get(at) => r.end = at + 1,
            _ => out.push(at..at + 1),
        }
    }
    out
}

/// Scripts whose letters join, so they cannot be spaced apart.
fn is_cursive(script: Script) -> bool {
    matches!(
        script,
        Script::Arabic
            | Script::Syriac
            | Script::Nko
            | Script::Mongolian
            | Script::Mandaic
            | Script::Phags_Pa
            | Script::Adlam
            | Script::Hanifi_Rohingya
    )
}

/// Characters that are not supposed to leave a mark.
fn is_blank(c: char) -> bool {
    c.is_whitespace()
        || c.is_control()
        || matches!(c,
            '\u{ad}' | '\u{34f}' | '\u{61c}' | '\u{115f}' | '\u{1160}' | '\u{17b4}' | '\u{17b5}'
            | '\u{180b}'..='\u{180f}' | '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}'
            | '\u{2060}'..='\u{206f}' | '\u{2800}' | '\u{3164}' | '\u{fe00}'..='\u{fe0f}'
            | '\u{feff}' | '\u{ffa0}' | '\u{e0000}'..='\u{e0fff}')
}

struct Face<'a> {
    font: ShaperFont<'a, 'static>,
    outlines: OutlineGlyphs<'a>,
    scale: f32,
}

/// Fonts at one size, ready to measure and place text.
struct Setter<'a> {
    plain: Face<'a>,
    /// For marked text, if it differs.
    marked: Option<Face<'a>>,
    tracking: f32,
}

impl<'a> Setter<'a> {
    fn new(font: &'a Font, mark: Option<&'a Font>, size: f32, tracking: f32) -> Self {
        let face = |font: &'a Font| Face {
            font: ShaperFont::new(font),
            outlines: font.outline_glyphs(),
            scale: size / f32::from(font.units_per_em().max(1)),
        };
        Self {
            plain: face(font),
            marked: mark.map(face),
            tracking,
        }
    }

    fn face(&self, marked: bool) -> &Face<'a> {
        match &self.marked {
            Some(face) if marked => face,
            _ => &self.plain,
        }
    }

    /// Glyphs of a stretch of text, left to right.
    fn shape(&self, p: &Paragraph, piece: &Piece) -> Result<Vec<ShapedGlyph>> {
        let face = self.face(piece.marked);
        let mut buffer = Buffer::new();
        buffer.set_pre_context(&p.text[..piece.range.start]);
        buffer.push_str(&p.text[piece.range.clone()]);
        buffer.set_post_context(&p.text[piece.range.end..]);
        buffer.set_direction(if piece.rtl {
            Direction::RightToLeft
        } else {
            Direction::LeftToRight
        });
        buffer.set_script(piece.script.short_name().parse().ok());
        // Letters that are being spaced apart should not be fused together.
        let apart = [
            Feature::new(Tag::new(b"liga"), 0, ..),
            Feature::new(Tag::new(b"clig"), 0, ..),
        ];
        let features: &[Feature] = if self.tracking == 0.0 { &[] } else { &apart };
        harfrust::shape(
            &face.font,
            &mut buffer,
            ShapeOptions::new().features(features),
        )
        .map_err(|e| Error::invalid(format!("cannot lay out text with this font: {e}")))?;

        let spacing = if is_cursive(piece.script) {
            0.0
        } else {
            self.tracking
        };
        let (infos, places) = (buffer.glyph_infos(), buffer.glyph_positions());
        let mut out = Vec::with_capacity(infos.len());
        for (i, (info, at)) in infos.iter().zip(places).enumerate() {
            let last = infos.get(i + 1).is_none_or(|n| n.cluster != info.cluster);
            let gap = if last { spacing } else { 0.0 };
            out.push(ShapedGlyph {
                id: GlyphId::new(info.glyph_id),
                marked: piece.marked,
                cluster: piece.range.start + info.cluster as usize,
                advance: at.x_advance as f32 * face.scale + gap,
                gap,
                dx: at.x_offset as f32 * face.scale,
                dy: at.y_offset as f32 * face.scale,
            });
        }
        Ok(out)
    }

    /// Space a stretch takes up, with tracking after every letter.
    fn run_width(&self, p: &Paragraph, range: Range<usize>) -> Result<f32> {
        let mut width = 0.0;
        for piece in p.pieces(range, false) {
            width += self
                .shape(p, &piece)?
                .iter()
                .map(|g| g.advance)
                .sum::<f32>();
        }
        Ok(width)
    }

    /// Break at spaces only, so names like "ML-DSA" stay whole. A single word
    /// wider than the limit is split wherever it has to be.
    fn wrap(&self, p: &Paragraph, limit: f32) -> Result<Vec<Range<usize>>> {
        let limit = limit + self.tracking + 0.01;
        let mut lines = Vec::new();
        let (mut start, mut used, mut at) = (0, 0.0, 0);
        for word in p.text.split_inclusive(' ') {
            let (begin, end) = (at, at + word.len());
            at = end;
            let letters = begin + word.trim_end().len();
            let width = self.run_width(p, begin..letters)?;
            if begin > start && used + width > limit {
                // Some fonts set words closer together than their widths add up to.
                let whole = self.run_width(p, start..letters)?;
                if whole > limit {
                    lines.push(start..begin);
                    (start, used) = (begin, 0.0);
                } else {
                    used = whole - width;
                }
            }
            if used + width > limit {
                let mut steps = Vec::new();
                for piece in p.pieces(begin..letters, false) {
                    for g in self.shape(p, &piece)? {
                        steps.push((g.cluster, g.advance));
                    }
                }
                steps.sort_by_key(|s| s.0);
                let mut i = 0;
                while let Some(&(cluster, _)) = steps.get(i) {
                    let n = steps[i..].iter().take_while(|s| s.0 == cluster).count();
                    let step: f32 = steps[i..i + n].iter().map(|s| s.1).sum();
                    if cluster > start && used + step > limit {
                        lines.push(start..cluster);
                        (start, used) = (cluster, 0.0);
                    }
                    used += step;
                    i += n;
                }
            } else {
                used += width;
            }
            if letters < end {
                used += self.run_width(p, letters..end)?;
            }
        }
        lines.push(start..p.text.len());
        Ok(lines)
    }

    /// [`wrap`](Self::wrap) within the least width that takes no more lines.
    fn balance(&self, p: &Paragraph, limit: f32) -> Result<Vec<Range<usize>>> {
        let mut best = self.wrap(p, limit)?;
        if best.len() < 2 || best.len() > MAX_BALANCED {
            return Ok(best);
        }
        // Never so narrow that a word has to be split.
        let (mut low, mut high, mut at) = (0.0_f32, limit, 0);
        for word in p.text.split_inclusive(' ') {
            let end = at + word.trim_end().len();
            low = low.max(self.run_width(p, at..end)? - self.tracking);
            at += word.len();
        }
        while high - low > 1.0 {
            let middle = (low + high) / 2.0;
            let lines = self.wrap(p, middle)?;
            if lines.len() > best.len() {
                low = middle;
            } else {
                (best, high) = (lines, middle);
            }
        }
        Ok(best)
    }

    /// Right edge of a glyph's ink, measured from its origin.
    fn ink_right(&self, (marked, id): (bool, GlyphId)) -> f32 {
        let face = self.face(marked);
        face.font
            .glyph_metrics()
            .extents(id)
            .map_or(0.0, |e| (e.x_bearing + e.width) * face.scale)
    }

    fn path(&self, (marked, id): (bool, GlyphId)) -> Option<tiny_skia::Path> {
        let face = self.face(marked);
        let mut sink = Sink {
            path: PathBuilder::new(),
            scale: face.scale,
        };
        face.outlines
            .get(id)?
            .draw(&DrawOptions::new(), DrawMemory::Scratch, &mut sink)
            .ok()?;
        let path = sink.path.finish()?;
        let b = path.bounds();
        let far = [b.left(), b.top(), b.right(), b.bottom()]
            .iter()
            .any(|v| v.abs() > MAX_REACH);
        (!far).then_some(path)
    }
}

/// Turns font units with y upwards into pixels with y downwards.
struct Sink {
    path: PathBuilder,
    scale: f32,
}

impl PathSink for Sink {
    fn move_to(&mut self, x: f32, y: f32) {
        self.path.move_to(x * self.scale, -y * self.scale);
    }
    fn line_to(&mut self, x: f32, y: f32) {
        self.path.line_to(x * self.scale, -y * self.scale);
    }
    fn quad_to(&mut self, cx: f32, cy: f32, x: f32, y: f32) {
        let s = self.scale;
        self.path.quad_to(cx * s, -cy * s, x * s, -y * s);
    }
    fn curve_to(&mut self, ax: f32, ay: f32, bx: f32, by: f32, x: f32, y: f32) {
        let s = self.scale;
        self.path
            .cubic_to(ax * s, -ay * s, bx * s, -by * s, x * s, -y * s);
    }
    fn close(&mut self) {
        self.path.close();
    }
}

struct Placed {
    /// Whether it is marked, and which one it is in that font.
    glyph: (bool, GlyphId),
    x: f32,
    y: f32,
}

struct Block {
    glyphs: Vec<Placed>,
    width: f32,
    height: f32,
}

fn lay_out(font: &Font, setter: &Setter, text: &str, style: &Style) -> Result<Block> {
    let line = font
        .metrics()
        .h_line()
        .ok_or_else(|| Error::invalid("font has no horizontal metrics"))?;
    let ascent = line.ascender.to_f32() * setter.plain.scale;
    let descent = line.descender.to_f32() * setter.plain.scale;
    let pitch =
        (ascent - descent + line.line_gap.to_f32() * setter.plain.scale) * style.line_height;

    let mut block = Block {
        glyphs: Vec::new(),
        width: 0.0,
        height: 0.0,
    };
    let mut lines: Vec<(Vec<ShapedGlyph>, f32)> = Vec::new();
    let mut on = false;
    for source in text.split('\n') {
        let source = clean(source);
        let (source, marks) = match style.mark {
            Some(_) => unmark(&source, &mut on),
            None => (source, Vec::new()),
        };
        let p = Paragraph::new(&source, marks);
        let ranges = match style.max_width {
            Some(limit) if style.balance => setter.balance(&p, limit)?,
            Some(limit) => setter.wrap(&p, limit)?,
            None => std::iter::once(0..p.text.len()).collect(),
        };
        for range in ranges {
            let end = range.start + p.text[range.clone()].trim_end().len();
            let mut glyphs = Vec::new();
            for piece in p.pieces(range.start..end, true) {
                glyphs.extend(setter.shape(&p, &piece)?);
            }
            // Tracking goes between letters, not after the last one.
            let width = glyphs.iter().map(|g| g.advance).sum::<f32>()
                - glyphs.last().map_or(0.0, |g| g.gap);
            lines.push((glyphs, width));
        }
    }
    block.height = pitch * lines.len() as f32;

    // Lines are aligned within max_width, or within the longest line without one.
    let field = style
        .max_width
        .unwrap_or_else(|| lines.iter().map(|l| l.1).fold(0.0, f32::max));
    for (i, (glyphs, width)) in lines.into_iter().enumerate() {
        let baseline = (ascent + pitch * i as f32).round();
        let mut pen = (field - width) * style.align;
        block.width = block.width.max(width);
        let tail = glyphs.len().saturating_sub(2);
        for (n, g) in glyphs.into_iter().enumerate() {
            let x = pen + g.dx;
            if n >= tail {
                block.width = block.width.max(x + setter.ink_right((g.marked, g.id)));
            }
            block.glyphs.push(Placed {
                glyph: (g.marked, g.id),
                x,
                y: baseline - g.dy,
            });
            pen += g.advance;
        }
    }
    let sane = |v: f32| v.is_finite() && v.abs() < 1e9;
    if !sane(block.width) || !sane(block.height) {
        return Err(Error::invalid("font has unusable metrics"));
    }
    Ok(block)
}

/// The fonts for plain and for marked text.
fn fonts(style: &Style) -> Result<(Font, Option<Font>)> {
    let mark = style.mark.map(|path| load_font(Some(path))).transpose()?;
    Ok((load_font(style.font)?, mark))
}

fn check_style(style: &Style) -> Result<()> {
    if !(style.size > 0.0 && style.size <= MAX_FONT_SIZE) {
        return Err(Error::invalid(format!(
            "font size must be between 0 and {MAX_FONT_SIZE}"
        )));
    }
    if style.max_width.is_some_and(|w| !(w > 0.0 && w.is_finite())) {
        return Err(Error::invalid("max_width must be a positive number"));
    }
    if !(style.line_height > 0.0 && style.line_height <= 10.0) {
        return Err(Error::invalid("line_height must be between 0 and 10"));
    }
    if !(-MAX_FONT_SIZE..=MAX_FONT_SIZE).contains(&style.tracking) {
        return Err(Error::invalid("tracking is out of range"));
    }
    Ok(())
}

/// Draw `text` with its top-left corner at (`x`, `y`). `\n` starts a new line.
pub fn draw(
    dst: &mut Pixels,
    text: &str,
    (x, y): (i64, i64),
    style: &Style,
    color: [u8; 4],
    mark_color: [u8; 4],
) -> Result<()> {
    check_style(style)?;
    let (font, mark) = fonts(style)?;
    guard("text rendering", || {
        let setter = Setter::new(&font, mark.as_ref(), style.size, style.tracking);
        let mut paths: HashMap<(bool, GlyphId), Option<tiny_skia::Path>> = HashMap::new();
        let mut shown = Vec::new();
        let (mut left, mut top, mut right, mut bottom) = (i64::MAX, i64::MAX, 0, 0);
        for g in lay_out(&font, &setter, text, style)?.glyphs {
            let path = paths.entry(g.glyph).or_insert_with(|| setter.path(g.glyph));
            let Some(b) = path.as_ref().map(tiny_skia::Path::bounds) else {
                continue;
            };
            let gx = x + (g.x + b.left()).floor() as i64;
            let gy = y + (g.y + b.top()).floor() as i64;
            let (w, h) = (b.width().ceil() as i64 + 2, b.height().ceil() as i64 + 2);
            if let Some((x0, y0, x1, y1)) = visible(dst, gx, gy, w, h) {
                (left, top) = (left.min(x0), top.min(y0));
                (right, bottom) = (right.max(x1), bottom.max(y1));
                shown.push(g);
            }
        }
        if shown.is_empty() {
            return Ok(());
        }
        // One mask for all letters of a colour, so letters that touch or overlap do not
        // show a seam in translucent colours.
        let (w, h) = ((right - left) as u32, (bottom - top) as u32);
        for (marked, color) in [(false, color), (true, mark_color)] {
            if !shown.iter().any(|g| g.glyph.0 == marked) {
                continue;
            }
            let mut mask = Mask::new(w, h).ok_or_else(|| Error::invalid("text cannot be drawn"))?;
            for g in shown.iter().filter(|g| g.glyph.0 == marked) {
                if let Some(Some(path)) = paths.get(&g.glyph) {
                    let to =
                        Transform::from_translate((x - left) as f32 + g.x, (y - top) as f32 + g.y);
                    mask.fill_path(path, FillRule::Winding, true, to);
                }
            }
            stamp(dst, mask.data(), w as usize, h as usize, left, top, color);
        }
        Ok(())
    })
}

/// The letters [`draw`] would fill, as PDF path operators with y downwards. `part` picks
/// only the marked ones, or only the others.
pub fn outline(
    text: &str,
    (x, y): (f32, f32),
    style: &Style,
    part: Option<bool>,
) -> Result<String> {
    check_style(style)?;
    let (font, mark) = fonts(style)?;
    guard("text layout", || {
        let setter = Setter::new(&font, mark.as_ref(), style.size, style.tracking);
        let mut paths: HashMap<(bool, GlyphId), Option<tiny_skia::Path>> = HashMap::new();
        let mut out = String::new();
        for g in lay_out(&font, &setter, text, style)?.glyphs {
            if part.is_some_and(|marked| marked != g.glyph.0) {
                continue;
            }
            let path = paths.entry(g.glyph).or_insert_with(|| setter.path(g.glyph));
            let Some(path) = path else { continue };
            let (dx, dy) = (x + g.x, y + g.y);
            let mut put = |points: &[Point], op: &str| {
                for p in points {
                    out.push_str(&format!("{:.3} {:.3} ", p.x + dx, p.y + dy));
                }
                out.push_str(op);
                out.push('\n');
            };
            let mut at = Point::zero();
            for part in path.segments() {
                match part {
                    PathSegment::MoveTo(p) => put(&[p], "m"),
                    PathSegment::LineTo(p) => put(&[p], "l"),
                    PathSegment::QuadTo(c, p) => {
                        // PDF only has cubic curves.
                        let toward = |e: Point| {
                            let part = |e: f32, c: f32| e + (c - e) * 2.0 / 3.0;
                            Point::from_xy(part(e.x, c.x), part(e.y, c.y))
                        };
                        put(&[toward(at), toward(p), p], "c");
                    }
                    PathSegment::CubicTo(a, b, p) => put(&[a, b, p], "c"),
                    PathSegment::Close => put(&[], "h"),
                }
                match part {
                    PathSegment::MoveTo(p)
                    | PathSegment::LineTo(p)
                    | PathSegment::QuadTo(_, p)
                    | PathSegment::CubicTo(_, _, p) => at = p,
                    PathSegment::Close => {}
                }
            }
        }
        Ok(out)
    })
}

/// Size of the box `text` would occupy, in whole pixels.
pub fn measure(text: &str, style: &Style) -> Result<(u32, u32)> {
    check_style(style)?;
    let (font, mark) = fonts(style)?;
    guard("text layout", || {
        let setter = Setter::new(&font, mark.as_ref(), style.size, style.tracking);
        let block = lay_out(&font, &setter, text, style)?;
        // Kerning sums like 149.00001 should not cost a pixel.
        let whole = |v: f32| (v - 0.01).ceil().max(0.0) as u32;
        Ok((whole(block.width), whole(block.height)))
    })
}

/// Characters of `text` that `font` has no picture for, each once, in order.
pub fn missing(text: &str, font: Option<&Path>) -> Result<String> {
    let font = load_font(font)?;
    guard("text layout", || {
        let setter = Setter::new(&font, None, 16.0, 0.0);
        let mut drawn: HashMap<GlyphId, bool> = HashMap::new();
        let mut out = String::new();
        for source in text.split('\n') {
            let source = clean(source);
            let p = Paragraph::new(&source, Vec::new());
            for piece in p.pieces(0..p.text.len(), false) {
                let mut glyphs = setter.shape(&p, &piece)?;
                glyphs.sort_by_key(|g| g.cluster);
                let mut groups = glyphs.chunk_by(|a, b| a.cluster == b.cluster).peekable();
                while let Some(group) = groups.next() {
                    let from = group.first().map_or(0, |g| g.cluster);
                    let to = groups
                        .peek()
                        .and_then(|g| g.first())
                        .map_or(piece.range.end, |g| g.cluster);
                    let letters = || p.text[from..to].chars().filter(|c| !is_blank(*c));
                    let absent = group.iter().any(|g| g.id == GlyphId::new(0));
                    let ink = group.iter().any(|g| {
                        *drawn
                            .entry(g.id)
                            .or_insert_with(|| setter.path((false, g.id)).is_some())
                    });
                    if !absent && ink {
                        continue;
                    }
                    let unknown =
                        |c: &char| setter.plain.font.nominal_glyph(u32::from(*c)).is_none();
                    let culprit = letters().find(unknown).or_else(|| letters().next());
                    out.extend(culprit.filter(|c| !out.contains(*c)));
                }
            }
        }
        Ok(out)
    })
}
