//! Animated GIFs. All frames share one palette, and each stores only the part of
//! the picture that changed.

use std::borrow::Cow;
use std::collections::HashMap;

use color_quant::NeuQuant;
use gif::{DisposalMethod, Encoder, Frame, Repeat};
use rayon::prelude::*;

use crate::error::{guard, Error, Result};
use crate::ops::Pixels;

/// The last of 256 entries marks a pixel that stays as it was.
const SAME: u8 = 255;
const COLORS: usize = 255;
/// How many of the most common colours are kept exactly, and the places set aside
/// for those that are unlike the rest.
const KEPT: usize = 400;
const SPARE: usize = 24;
const CLOSE: i32 = 300;
const SAMPLE: usize = 1 << 20;

type Rgb = [u8; 3];

fn rgb(p: &[u8]) -> Rgb {
    [p[0], p[1], p[2]]
}

/// Up to 255 colours that serve all of `samples`.
fn choose(samples: &[&Pixels]) -> Vec<Rgb> {
    let total: usize = samples.iter().map(|s| s.data().len() / s.channels()).sum();
    // An odd step does not fall in line with the columns of most pictures.
    let step = (total / SAMPLE + 1) | 1;
    let mut counts: HashMap<Rgb, usize> = HashMap::new();
    let mut flat = Vec::new();
    for s in samples {
        for p in s.data().chunks_exact(s.channels()).step_by(step) {
            *counts.entry(rgb(p)).or_default() += 1;
            flat.extend_from_slice(&[p[0], p[1], p[2], 255]);
        }
    }
    let mut common: Vec<(Rgb, usize)> = counts.into_iter().collect();
    common.sort_unstable_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    if common.len() <= COLORS {
        return common.into_iter().map(|c| c.0).collect();
    }
    let mut palette: Vec<Rgb> = NeuQuant::new(3, COLORS - SPARE, &flat)
        .color_map_rgb()
        .as_chunks::<3>()
        .0
        .to_vec();
    // The colours of letters and flat areas are kept exactly. Each takes the place
    // of the entry next to it, or one of the spare places.
    let least = flat.len() / 4 / 1000;
    let mut fixed = vec![false; palette.len()];
    for (c, _) in common.iter().take(KEPT).take_while(|c| c.1 > least) {
        let nearest = (0..palette.len()).min_by_key(|i| distance(&palette[*i], c));
        match nearest {
            Some(i) if distance(&palette[i], c) <= CLOSE => {
                if !fixed[i] {
                    (palette[i], fixed[i]) = (*c, true);
                }
            }
            _ if palette.len() < COLORS => {
                palette.push(*c);
                fixed.push(true);
            }
            _ => {}
        }
    }
    palette
}

/// The eye weighs green most and blue least.
fn distance(a: &Rgb, b: &Rgb) -> i32 {
    let d = |i: usize| (i32::from(a[i]) - i32::from(b[i])).pow(2);
    3 * d(0) + 6 * d(1) + d(2)
}

/// A fixed pattern of small offsets, so that what does not move does not shimmer.
fn nudge(x: usize, y: usize) -> i32 {
    const PATTERN: [[i32; 4]; 4] = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]];
    (PATTERN[y % 4][x % 4] * 2 - 15) / 3
}

struct Matcher {
    palette: Vec<Rgb>,
    exact: HashMap<Rgb, u8>,
    /// Nearest entry for every colour, at 6 bits a channel.
    near: Vec<u8>,
}

impl Matcher {
    fn new(palette: Vec<Rgb>) -> Self {
        let mut exact = HashMap::new();
        for (i, c) in palette.iter().enumerate() {
            exact.entry(*c).or_insert(i as u8);
        }
        let near = (0..1usize << 18)
            .into_par_iter()
            .map(|key| {
                let part = |shift: usize| (((key >> shift) & 63) * 255 / 63) as u8;
                let want = [part(12), part(6), part(0)];
                let best = palette
                    .iter()
                    .enumerate()
                    .min_by_key(|(_, c)| distance(c, &want));
                best.map_or(0, |(i, _)| i as u8)
            })
            .collect();
        Self {
            palette,
            exact,
            near,
        }
    }

    fn index(&self, c: Rgb, x: usize, y: usize) -> u8 {
        if let Some(i) = self.exact.get(&c) {
            return *i;
        }
        let n = nudge(x, y);
        let part = |v: u8| ((i32::from(v) + n).clamp(0, 255) * 63 + 127) as usize / 255;
        self.near[part(c[0]) << 12 | part(c[1]) << 6 | part(c[2])]
    }
}

pub struct Movie {
    out: Encoder<Vec<u8>>,
    matcher: Matcher,
    size: (u32, u32),
    shown: Vec<u8>,
}

impl Movie {
    /// `samples` are frames that between them show every colour.
    pub fn new(samples: &[&Pixels], forever: bool) -> Result<Self> {
        let first = samples
            .first()
            .ok_or_else(|| Error::invalid("an animation needs a frame"))?;
        let size = (first.width(), first.height());
        let (Ok(w), Ok(h)) = (u16::try_from(size.0), u16::try_from(size.1)) else {
            return Err(Error::invalid("too large for a GIF"));
        };
        let palette = guard("choosing colours", || Ok(choose(samples)))?;
        let mut table: Vec<u8> = palette.iter().flatten().copied().collect();
        table.resize(256 * 3, 0);
        let mut out = Encoder::new(Vec::new(), w, h, &table).map_err(fault)?;
        if forever {
            out.set_repeat(Repeat::Infinite).map_err(fault)?;
        }
        Ok(Self {
            out,
            matcher: Matcher::new(palette),
            size,
            shown: Vec::new(),
        })
    }

    /// Show `px` for `hold` hundredths of a second.
    pub fn add(&mut self, px: &Pixels, hold: u16) -> Result<()> {
        if (px.width(), px.height()) != self.size {
            return Err(Error::invalid("every frame must have the same size"));
        }
        let width = self.size.0 as usize;
        let mut next = vec![0u8; width * self.size.1 as usize];
        next.par_chunks_mut(width)
            .zip(px.data().par_chunks(px.stride()))
            .enumerate()
            .for_each(|(y, (to, from))| {
                let pixels = from.chunks_exact(px.channels());
                for (x, (to, p)) in to.iter_mut().zip(pixels).enumerate() {
                    *to = self.matcher.index(rgb(p), x, y);
                }
            });
        let first = self.shown.is_empty();
        let (mut left, mut top, mut right, mut bottom) = (width, usize::MAX, 0, 0);
        if first {
            (left, top, right, bottom) = (0, 0, width, self.size.1 as usize);
        } else {
            let rows = next.chunks_exact(width).zip(self.shown.chunks_exact(width));
            for (y, (a, b)) in rows.enumerate() {
                let differs = |(i, (a, b)): (usize, (&u8, &u8))| (a != b).then_some(i);
                let mut changed = a.iter().zip(b).enumerate().filter_map(differs);
                if let Some(from) = changed.next() {
                    left = left.min(from);
                    right = right.max(changed.next_back().unwrap_or(from) + 1);
                    top = top.min(y);
                    bottom = y + 1;
                }
            }
            if bottom == 0 {
                // Nothing changed, but the time still has to pass.
                (left, top, right, bottom) = (0, 0, 1, 1);
            }
        }
        let mut part = Vec::with_capacity((right - left) * (bottom - top));
        for y in top..bottom {
            let at = y * width;
            let new = &next[at + left..at + right];
            if first {
                part.extend_from_slice(new);
            } else {
                let old = &self.shown[at + left..at + right];
                part.extend(
                    new.iter()
                        .zip(old)
                        .map(|(n, o)| if n == o { SAME } else { *n }),
                );
            }
        }
        let frame = Frame {
            left: left as u16,
            top: top as u16,
            width: (right - left) as u16,
            height: (bottom - top) as u16,
            delay: hold,
            dispose: DisposalMethod::Keep,
            transparent: (!first).then_some(SAME),
            buffer: Cow::Owned(part),
            ..Frame::default()
        };
        self.out.write_frame(&frame).map_err(fault)?;
        self.shown = next;
        Ok(())
    }

    pub fn finish(self) -> Result<Vec<u8>> {
        debug_assert!(self.matcher.palette.len() <= COLORS);
        self.out.into_inner().map_err(fault)
    }
}

fn fault(e: gif::EncodingError) -> Error {
    Error::invalid(format!("cannot write the GIF: {e}"))
}
