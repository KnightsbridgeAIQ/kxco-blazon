use tiny_skia::{FillRule, LineCap, LineJoin, Mask, PathBuilder, Stroke, Transform};

use crate::error::{guard, Error, Result};
use crate::ops::{blend, Pixels};

/// The rasteriser loses track of shapes much larger than this.
const MAX_RECT: f64 = 1e7;

/// Overlap of a `w`x`h` box at (`x`, `y`) with the image: `(x0, y0, x1, y1)`.
pub fn visible(px: &Pixels, x: i64, y: i64, w: i64, h: i64) -> Option<(i64, i64, i64, i64)> {
    let x0 = x.max(0);
    let y0 = y.max(0);
    let x1 = x.saturating_add(w).min(i64::from(px.width()));
    let y1 = y.saturating_add(h).min(i64::from(px.height()));
    (x0 < x1 && y0 < y1).then_some((x0, y0, x1, y1))
}

/// Blend `color` through an 8-bit coverage bitmap placed at (`x`, `y`).
pub fn stamp(dst: &mut Pixels, cover: &[u8], w: usize, h: usize, x: i64, y: i64, color: [u8; 4]) {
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
    (x, y): (f64, f64),
    (w, h): (f64, f64),
    radius: f32,
    color: [u8; 4],
) -> Result<()> {
    if !radius.is_finite() || radius < 0.0 {
        return Err(Error::invalid("radius must be a non-negative number"));
    }
    if ![x, y, w, h].iter().all(|v| v.is_finite()) || w < 0.0 || h < 0.0 {
        return Err(Error::invalid(
            "rectangle needs finite coordinates and a size that is not negative",
        ));
    }
    let (cx, cy) = (x.floor() as i64, y.floor() as i64);
    let (cw, ch) = ((x + w).ceil() as i64 - cx, (y + h).ceil() as i64 - cy);
    let Some((x0, y0, x1, y1)) = visible(dst, cx, cy, cw, ch) else {
        return Ok(());
    };
    if [x, y, w, h].iter().any(|v| v.abs() > MAX_RECT) {
        return Err(Error::invalid("rectangle is too large to draw"));
    }
    // Only the visible part is rasterised, so the path is shifted to match.
    let (left, top) = ((x - x0 as f64) as f32, (y - y0 as f64) as f32);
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
    // A rectangle without area has nothing to fill.
    let Some(path) = p.finish() else {
        return Ok(());
    };

    let (mw, mh) = ((x1 - x0) as u32, (y1 - y0) as u32);
    let mut mask = Mask::new(mw, mh).ok_or_else(|| Error::invalid("rectangle cannot be drawn"))?;
    guard("shape drawing", || {
        mask.fill_path(&path, FillRule::Winding, true, Transform::identity());
        Ok(())
    })?;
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
    guard("shape drawing", || {
        mask.fill_path(path, FillRule::Winding, true, shift);
        Ok(())
    })?;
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

/// Fill a shape given as PDF path operators (m, l, c and h), with y downwards.
pub fn path(dst: &mut Pixels, operators: &str, color: [u8; 4]) -> Result<()> {
    let wrong = || Error::invalid("not a valid path");
    let mut p = PathBuilder::new();
    let mut n: Vec<f32> = Vec::with_capacity(6);
    for word in operators.split_ascii_whitespace() {
        match (word, n.as_slice()) {
            ("m", &[x, y]) => p.move_to(x, y),
            ("l", &[x, y]) if !p.is_empty() => p.line_to(x, y),
            ("c", &[a, b, c, d, x, y]) if !p.is_empty() => p.cubic_to(a, b, c, d, x, y),
            ("h", &[]) => p.close(),
            _ => {
                let value: f32 = word.parse().map_err(|_| wrong())?;
                if value.is_nan() || value.abs() > 1e7 || n.len() == 6 {
                    return Err(wrong());
                }
                n.push(value);
                continue;
            }
        }
        n.clear();
    }
    if !n.is_empty() {
        return Err(wrong());
    }
    match p.finish() {
        Some(path) => fill(dst, &path, color),
        None => Ok(()),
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
