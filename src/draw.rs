use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock, PoisonError};
use std::time::SystemTime;

use fontdue::{Font, FontSettings};
use tiny_skia::{FillRule, LineCap, LineJoin, Mask, PathBuilder, Stroke, Transform};

use crate::error::{guard, Error, Result};
use crate::ops::{blend, Pixels};

const MAX_FONT_SIZE: f32 = 2048.0;
const BUILTIN_FONTS: [(&str, &[u8]); 3] = [
    ("sans", include_bytes!("../assets/DejaVuSans.ttf")),
    ("bold", include_bytes!("../assets/DejaVuSans-Bold.ttf")),
    ("mono", include_bytes!("../assets/DejaVuSansMono.ttf")),
];

/// Overlap of a `w`x`h` box at (`x`, `y`) with the image: `(x0, y0, x1, y1)`.
fn visible(px: &Pixels, x: i64, y: i64, w: i64, h: i64) -> Option<(i64, i64, i64, i64)> {
    let x0 = x.max(0);
    let y0 = y.max(0);
    let x1 = x.saturating_add(w).min(i64::from(px.width()));
    let y1 = y.saturating_add(h).min(i64::from(px.height()));
    (x0 < x1 && y0 < y1).then_some((x0, y0, x1, y1))
}

/// Blend `color` through an 8-bit coverage bitmap placed at (`x`, `y`).
fn stamp(dst: &mut Pixels, cover: &[u8], w: usize, h: usize, x: i64, y: i64, color: [u8; 4]) {
    let Some((x0, y0, x1, y1)) = visible(dst, x, y, w as i64, h as i64) else {
        return;
    };
    let (ch, stride) = (dst.channels(), dst.stride());
    let [r, g, b, a] = color;
    for row in y0..y1 {
        let from = (row - y) as usize * w;
        let cov = &cover[from + (x0 - x) as usize..from + (x1 - x) as usize];
        let at = row as usize * stride;
        let line = &mut dst.data_mut()[at + x0 as usize * ch..at + x1 as usize * ch];
        for (d, &c) in line.chunks_exact_mut(ch).zip(cov) {
            let alpha = (u32::from(c) * u32::from(a) + 127) / 255;
            blend(d, [r, g, b], alpha as u8);
        }
    }
}

pub fn composite(dst: &mut Pixels, top: &Pixels, x: i64, y: i64) {
    let (w, h) = (i64::from(top.width()), i64::from(top.height()));
    let Some((x0, y0, x1, y1)) = visible(dst, x, y, w, h) else {
        return;
    };
    let (dc, ds) = (dst.channels(), dst.stride());
    let (tc, ts) = (top.channels(), top.stride());
    for row in y0..y1 {
        let from = (row - y) as usize * ts;
        let src = &top.data()[from + (x0 - x) as usize * tc..from + (x1 - x) as usize * tc];
        let at = row as usize * ds;
        let line = &mut dst.data_mut()[at + x0 as usize * dc..at + x1 as usize * dc];
        for (d, s) in line.chunks_exact_mut(dc).zip(src.chunks_exact(tc)) {
            let alpha = if tc == 4 { s[3] } else { 255 };
            blend(d, [s[0], s[1], s[2]], alpha);
        }
    }
}

pub fn rounded_rect(
    dst: &mut Pixels,
    (x, y): (i64, i64),
    (w, h): (u32, u32),
    radius: f32,
    color: [u8; 4],
) -> Result<()> {
    if !radius.is_finite() || radius < 0.0 {
        return Err(Error::invalid("radius must be a non-negative number"));
    }
    let Some((x0, y0, x1, y1)) = visible(dst, x, y, i64::from(w), i64::from(h)) else {
        return Ok(());
    };
    let fail = || Error::invalid("rectangle cannot be drawn");

    // Only the visible part is rasterised, so the path is shifted to match.
    let (left, top) = ((x - x0) as f32, (y - y0) as f32);
    let (right, bottom) = (left + w as f32, top + h as f32);
    let r = radius.min(w as f32 / 2.0).min(h as f32 / 2.0);
    let k = r * (1.0 - 0.552_284_8);

    let mut p = PathBuilder::new();
    p.move_to(left + r, top);
    p.line_to(right - r, top);
    p.cubic_to(right - k, top, right, top + k, right, top + r);
    p.line_to(right, bottom - r);
    p.cubic_to(right, bottom - k, right - k, bottom, right - r, bottom);
    p.line_to(left + r, bottom);
    p.cubic_to(left + k, bottom, left, bottom - k, left, bottom - r);
    p.line_to(left, top + r);
    p.cubic_to(left, top + k, left + k, top, left + r, top);
    p.close();
    let path = p.finish().ok_or_else(fail)?;

    let (mw, mh) = ((x1 - x0) as u32, (y1 - y0) as u32);
    let mut mask = Mask::new(mw, mh).ok_or_else(fail)?;
    mask.fill_path(&path, FillRule::Winding, true, Transform::identity());
    stamp(dst, mask.data(), mw as usize, mh as usize, x0, y0, color);
    Ok(())
}

/// Fill an anti-aliased path given in image coordinates.
fn fill(dst: &mut Pixels, path: &tiny_skia::Path, color: [u8; 4]) -> Result<()> {
    let b = path.bounds();
    let (x, y) = (b.left().floor() as i64, b.top().floor() as i64);
    let (w, h) = (b.right().ceil() as i64 - x, b.bottom().ceil() as i64 - y);
    let Some((x0, y0, x1, y1)) = visible(dst, x, y, w, h) else {
        return Ok(());
    };
    let (mw, mh) = ((x1 - x0) as u32, (y1 - y0) as u32);
    let mut mask = Mask::new(mw, mh).ok_or_else(|| Error::invalid("shape cannot be drawn"))?;
    let shift = Transform::from_translate(-x0 as f32, -y0 as f32);
    mask.fill_path(path, FillRule::Winding, true, shift);
    stamp(dst, mask.data(), mw as usize, mh as usize, x0, y0, color);
    Ok(())
}

/// Stroke a polyline with round joins and caps.
pub fn line(dst: &mut Pixels, points: &[(f32, f32)], width: f32, color: [u8; 4]) -> Result<()> {
    if !(width > 0.0 && width.is_finite()) {
        return Err(Error::invalid("line width must be a positive number"));
    }
    if points.iter().any(|p| !p.0.is_finite() || !p.1.is_finite()) {
        return Err(Error::invalid("line points must be finite numbers"));
    }
    let [first, rest @ ..] = points else {
        return Err(Error::invalid("a line needs at least two points"));
    };
    if rest.is_empty() {
        return Err(Error::invalid("a line needs at least two points"));
    }
    let mut p = PathBuilder::new();
    p.move_to(first.0, first.1);
    for q in rest {
        p.line_to(q.0, q.1);
    }
    let stroke = Stroke {
        width,
        line_cap: LineCap::Round,
        line_join: LineJoin::Round,
        ..Stroke::default()
    };
    guard("line drawing", || {
        let outline = p.finish().and_then(|p| p.stroke(&stroke, 1.0));
        match outline {
            Some(path) => fill(dst, &path, color),
            None => Err(Error::invalid("line cannot be drawn")),
        }
    })
}

/// Fill a closed shape. Overlapping parts stay filled.
pub fn polygon(dst: &mut Pixels, points: &[(f32, f32)], color: [u8; 4]) -> Result<()> {
    if points.iter().any(|p| !p.0.is_finite() || !p.1.is_finite()) {
        return Err(Error::invalid("polygon points must be finite numbers"));
    }
    let [first, rest @ ..] = points else {
        return Err(Error::invalid("a polygon needs at least three points"));
    };
    if rest.len() < 2 {
        return Err(Error::invalid("a polygon needs at least three points"));
    }
    let mut p = PathBuilder::new();
    p.move_to(first.0, first.1);
    for q in rest {
        p.line_to(q.0, q.1);
    }
    p.close();
    match p.finish() {
        Some(path) => fill(dst, &path, color),
        None => Err(Error::invalid("polygon cannot be drawn")),
    }
}

pub fn circle(dst: &mut Pixels, x: f32, y: f32, radius: f32, color: [u8; 4]) -> Result<()> {
    if !(x.is_finite() && y.is_finite() && radius.is_finite() && radius > 0.0) {
        return Err(Error::invalid(
            "circle needs finite coordinates and a positive radius",
        ));
    }
    match PathBuilder::from_circle(x, y, radius) {
        Some(path) => fill(dst, &path, color),
        None => Err(Error::invalid("circle cannot be drawn")),
    }
}

type FontKey = (PathBuf, u64, Option<SystemTime>);

fn parse_font(bytes: &[u8]) -> Result<Arc<Font>> {
    guard("font parsing", || {
        let settings = FontSettings {
            scale: 96.0,
            ..FontSettings::default()
        };
        Font::from_bytes(bytes, settings)
            .map(Arc::new)
            .map_err(|e| Error::invalid(format!("cannot parse font: {e}")))
    })
}

fn load_font(path: Option<&Path>) -> Result<Arc<Font>> {
    static BUILTIN: [OnceLock<Arc<Font>>; 3] = [const { OnceLock::new() }; 3];
    static CUSTOM: OnceLock<Mutex<HashMap<FontKey, Arc<Font>>>> = OnceLock::new();

    let path = path.unwrap_or(Path::new("sans"));
    for ((name, bytes), slot) in BUILTIN_FONTS.iter().zip(&BUILTIN) {
        if path == Path::new(name) {
            if let Some(font) = slot.get() {
                return Ok(font.clone());
            }
            let font = parse_font(bytes)?;
            return Ok(slot.get_or_init(|| font).clone());
        }
    }

    let stat = std::fs::metadata(path).map_err(|e| Error::from(e).at(path))?;
    let key = (path.to_path_buf(), stat.len(), stat.modified().ok());
    let cache = CUSTOM.get_or_init(Mutex::default);
    if let Some(font) = cache
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(&key)
    {
        return Ok(font.clone());
    }
    let bytes = std::fs::read(path).map_err(|e| Error::from(e).at(path))?;
    let font = parse_font(&bytes).map_err(|e| e.at(path))?;
    cache
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .insert(key, font.clone());
    Ok(font)
}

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
}

struct Glyph {
    ch: char,
    x: i64,
    y: i64,
    width: usize,
    height: usize,
}

struct Block {
    glyphs: Vec<Glyph>,
    width: f32,
    height: f32,
}

/// Pen position before each character, followed by the total advance.
fn advances(font: &Font, line: &str, size: f32, tracking: f32) -> Vec<f32> {
    let mut pen = 0.0;
    let mut previous = None;
    let mut out = Vec::with_capacity(line.len() + 1);
    for c in line.chars() {
        if let Some(p) = previous {
            pen += tracking + font.horizontal_kern(p, c, size).unwrap_or(0.0);
        }
        out.push(pen);
        pen += font.metrics(c, size).advance_width;
        previous = Some(c);
    }
    out.push(pen);
    out
}

/// Break at spaces only, so names like "ML-DSA" stay whole. A single word wider
/// than the limit is split wherever it has to be.
fn wrap(font: &Font, text: &str, size: f32, tracking: f32, limit: f32) -> Vec<String> {
    let width = |s: &str| {
        advances(font, s, size, tracking)
            .last()
            .copied()
            .unwrap_or(0.0)
    };
    let mut lines = Vec::new();
    let mut line = String::new();
    for word in text.split_inclusive(' ') {
        if !line.is_empty() && width(&format!("{line}{}", word.trim_end())) > limit {
            lines.push(std::mem::take(&mut line));
        }
        line.push_str(word);
        if width(line.trim_end()) <= limit {
            continue;
        }
        let mut piece = String::new();
        let mut pen = 0.0;
        for c in std::mem::take(&mut line).chars() {
            let step = font.metrics(c, size).advance_width + tracking;
            if !piece.is_empty() && pen + step > limit && c != ' ' {
                lines.push(std::mem::take(&mut piece));
                pen = 0.0;
            }
            piece.push(c);
            pen += step;
        }
        line = piece;
    }
    lines.push(line);
    lines
}

fn lay_out(font: &Font, text: &str, style: &Style) -> Result<Block> {
    let size = style.size;
    if !(size > 0.0 && size <= MAX_FONT_SIZE) {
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
    let metrics = font
        .horizontal_line_metrics(size)
        .ok_or_else(|| Error::invalid("font has no horizontal metrics"))?;

    let mut lines = Vec::new();
    for paragraph in text.split('\n') {
        let clean: String = paragraph
            .chars()
            .map(|c| if c == '\t' { ' ' } else { c })
            .filter(|c| !c.is_control())
            .collect();
        match style.max_width {
            Some(limit) => lines.extend(wrap(font, &clean, size, style.tracking, limit)),
            None => lines.push(clean),
        }
    }

    let pitch = metrics.new_line_size * style.line_height;
    let mut block = Block {
        glyphs: Vec::new(),
        width: 0.0,
        height: pitch * lines.len() as f32,
    };
    // Lines are aligned within max_width, or within the longest line without one.
    let field = style.max_width.unwrap_or_else(|| {
        lines
            .iter()
            .filter_map(|l| advances(font, l.trim_end(), size, style.tracking).pop())
            .fold(0.0, f32::max)
    });
    for (i, line) in lines.iter().enumerate() {
        let line = line.trim_end();
        let baseline = (metrics.ascent + pitch * i as f32).round() as i64;
        let pens = advances(font, line, size, style.tracking);
        let width = pens.last().copied().unwrap_or(0.0);
        block.width = block.width.max(width);
        let indent = (field - width) * style.align;
        for (ch, pen) in line.chars().zip(pens) {
            let m = font.metrics(ch, size);
            let x = (indent + pen).round() as i64 + i64::from(m.xmin);
            block.width = block.width.max((x + m.width as i64) as f32);
            block.glyphs.push(Glyph {
                ch,
                x,
                y: baseline - i64::from(m.ymin) - m.height as i64,
                width: m.width,
                height: m.height,
            });
        }
    }
    Ok(block)
}

/// Draw `text` with its top-left corner at (`x`, `y`). `\n` starts a new line.
pub fn text(
    dst: &mut Pixels,
    text: &str,
    (x, y): (i64, i64),
    style: &Style,
    color: [u8; 4],
) -> Result<()> {
    let font = load_font(style.font)?;
    guard("text rendering", || {
        for g in lay_out(&font, text, style)?.glyphs {
            let (gx, gy) = (x + g.x, y + g.y);
            if visible(dst, gx, gy, g.width as i64, g.height as i64).is_none() {
                continue;
            }
            let (m, cover) = font.rasterize(g.ch, style.size);
            stamp(dst, &cover, m.width, m.height, gx, gy, color);
        }
        Ok(())
    })
}

/// Size of the box `text` would occupy, in whole pixels.
pub fn measure(text: &str, style: &Style) -> Result<(u32, u32)> {
    let font = load_font(style.font)?;
    guard("text layout", || {
        let block = lay_out(&font, text, style)?;
        Ok((block.width.ceil() as u32, block.height.ceil() as u32))
    })
}
