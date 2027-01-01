use fast_image_resize::images::{Image, ImageRef};
use fast_image_resize::{FilterType, PixelType, ResizeAlg, ResizeOptions, Resizer};

use crate::error::{Error, Result};

pub const MAX_PIXELS: u64 = 1 << 28;

/// An owned, tightly packed 8-bit RGB or RGBA image. Never empty.
#[derive(Clone, Debug)]
pub struct Pixels {
    width: u32,
    height: u32,
    channels: usize,
    data: Vec<u8>,
}

pub fn check_size(width: u32, height: u32) -> Result<()> {
    if width == 0 || height == 0 {
        return Err(Error::invalid(format!(
            "image dimensions must be positive, got {width}x{height}"
        )));
    }
    if u64::from(width) * u64::from(height) > MAX_PIXELS {
        return Err(Error::invalid(format!(
            "{width}x{height} exceeds the {MAX_PIXELS} pixel limit"
        )));
    }
    Ok(())
}

/// Zeroed buffer that reports exhaustion as an error rather than aborting.
pub fn try_zeroed<T: Clone + Default>(len: Option<usize>) -> Result<Vec<T>> {
    let len = len.ok_or_else(|| Error::invalid("requested output is too large"))?;
    let mut v = Vec::new();
    v.try_reserve_exact(len)
        .map_err(|_| Error::invalid(format!("not enough memory for {len} elements")))?;
    v.resize(len, T::default());
    Ok(v)
}

impl Pixels {
    pub fn new(width: u32, height: u32, channels: usize, data: Vec<u8>) -> Result<Self> {
        check_size(width, height)?;
        if !(channels == 3 || channels == 4)
            || data.len() != width as usize * height as usize * channels
        {
            return Err(Error::invalid("pixel buffer does not match its dimensions"));
        }
        Ok(Self {
            width,
            height,
            channels,
            data,
        })
    }

    fn blank(width: u32, height: u32, channels: usize) -> Result<Self> {
        check_size(width, height)?;
        let data = try_zeroed(Some(width as usize * height as usize * channels))?;
        Self::new(width, height, channels, data)
    }

    pub fn width(&self) -> u32 {
        self.width
    }
    pub fn height(&self) -> u32 {
        self.height
    }
    pub fn channels(&self) -> usize {
        self.channels
    }
    pub fn data(&self) -> &[u8] {
        &self.data
    }
    pub fn data_mut(&mut self) -> &mut [u8] {
        &mut self.data
    }
    pub fn stride(&self) -> usize {
        self.width as usize * self.channels
    }
}

pub fn parse_filter(name: &str) -> Result<ResizeAlg> {
    Ok(match name {
        "nearest" => ResizeAlg::Nearest,
        "bilinear" => ResizeAlg::Convolution(FilterType::Bilinear),
        "bicubic" => ResizeAlg::Convolution(FilterType::CatmullRom),
        "lanczos3" => ResizeAlg::Convolution(FilterType::Lanczos3),
        _ => {
            return Err(Error::invalid(format!(
            "unknown filter {name:?}; use \"nearest\", \"bilinear\", \"bicubic\" or \"lanczos3\""
        )))
        }
    })
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fit {
    Stretch,
    Cover,
}

impl Fit {
    pub fn parse(name: &str) -> Result<Self> {
        match name {
            "stretch" => Ok(Fit::Stretch),
            "cover" => Ok(Fit::Cover),
            _ => Err(Error::invalid(format!(
                "unknown fit {name:?}; use \"stretch\" or \"cover\""
            ))),
        }
    }
}

/// Source region, in fractional source pixels.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Region {
    pub left: f64,
    pub top: f64,
    pub width: f64,
    pub height: f64,
}

/// Largest centred region of the source with the target's aspect ratio.
pub fn cover_region(src: (u32, u32), dst: (u32, u32)) -> Region {
    let (sw, sh) = (f64::from(src.0), f64::from(src.1));
    let (dw, dh) = (f64::from(dst.0), f64::from(dst.1));
    let scale = (dw / sw).max(dh / sh);
    let width = (dw / scale).min(sw);
    let height = (dh / scale).min(sh);
    Region {
        left: (sw - width) / 2.0,
        top: (sh - height) / 2.0,
        width,
        height,
    }
}

pub fn filled(width: u32, height: u32, color: &[u8]) -> Result<Pixels> {
    let mut out = Pixels::blank(width, height, color.len())?;
    for px in out.data.chunks_exact_mut(color.len()) {
        px.copy_from_slice(color);
    }
    Ok(out)
}

/// Linear gradient. `angle` is in degrees: 0 runs left to right, 90 top to
/// bottom. The end colours land on the outermost corners.
pub fn gradient(width: u32, height: u32, from: &[u8], to: &[u8], angle: f32) -> Result<Pixels> {
    if from.len() != to.len() {
        return Err(Error::invalid(
            "both gradient colours need the same number of channels",
        ));
    }
    if !angle.is_finite() {
        return Err(Error::invalid("angle must be a finite number"));
    }
    let ch = from.len();
    let mut out = Pixels::blank(width, height, ch)?;
    let (dy, dx) = angle.to_radians().sin_cos();
    let (cx, cy) = ((width - 1) as f32 / 2.0, (height - 1) as f32 / 2.0);
    let reach = (cx * dx.abs() + cy * dy.abs()).max(f32::EPSILON);
    let stride = out.stride();
    for (y, row) in out.data.chunks_exact_mut(stride).enumerate() {
        for (x, px) in row.chunks_exact_mut(ch).enumerate() {
            let along = (x as f32 - cx) * dx + (y as f32 - cy) * dy;
            let t = (along / reach * 0.5 + 0.5).clamp(0.0, 1.0);
            for ((d, &a), &b) in px.iter_mut().zip(from).zip(to) {
                *d = (f32::from(a) + (f32::from(b) - f32::from(a)) * t).round() as u8;
            }
        }
    }
    Ok(out)
}

/// One box-filter pass over `len` items of `k` floats each. The window reaches
/// `r` items either way at full weight plus one more at weight `edge`.
fn box_pass(src: &[f32], dst: &mut [f32], sum: &mut [f64], k: usize, r: usize, edge: f32) {
    let last = src.len() / k - 1;
    let item = |i: usize| &src[i.min(last) * k..][..k];
    let norm = 1.0 / (2.0 * r as f64 + 1.0 + 2.0 * f64::from(edge));
    sum.fill(0.0);
    for i in 0..=2 * r {
        for (s, v) in sum.iter_mut().zip(item(i.saturating_sub(r))) {
            *s += f64::from(*v);
        }
    }
    for (i, out) in dst.chunks_exact_mut(k).enumerate() {
        let before = item(i.saturating_sub(r + 1));
        let after = item(i + r + 1);
        let leaving = item(i.saturating_sub(r));
        for j in 0..k {
            let rim = f64::from(edge * (before[j] + after[j]));
            out[j] = ((sum[j] + rim) * norm) as f32;
            sum[j] += f64::from(after[j]) - f64::from(leaving[j]);
        }
    }
}

/// Gaussian blur with standard deviation `sigma`, approximated by three box
/// filters whose fractional width gives exactly the right variance.
pub fn blur(src: &Pixels, sigma: f32) -> Result<Pixels> {
    const PASSES: usize = 3;
    if !(0.0..=1000.0).contains(&sigma) {
        return Err(Error::invalid("blur radius must be between 0 and 1000"));
    }
    if sigma == 0.0 {
        return Ok(src.clone());
    }
    let var = sigma * sigma / PASSES as f32;
    let r = (((12.0 * var + 1.0).sqrt() - 1.0) / 2.0).floor();
    let edge = (2.0 * r + 1.0) * (r * (r + 1.0) - 3.0 * var) / (6.0 * (var - (r + 1.0).powi(2)));
    let r = r as usize;

    // One channel at a time keeps the working memory to a few floats per pixel.
    let (ch, width) = (src.channels, src.width as usize);
    let count = width * src.height as usize;
    let mut a = try_zeroed::<f32>(Some(count))?;
    let mut b = try_zeroed::<f32>(Some(count))?;
    let mut sum = try_zeroed::<f64>(Some(width))?;
    let mut smooth = |a: &mut Vec<f32>| {
        for _ in 0..PASSES {
            for (s, d) in a.chunks_exact(width).zip(b.chunks_exact_mut(width)) {
                box_pass(s, d, &mut sum[..1], 1, r, edge);
            }
            box_pass(&b, a, &mut sum, width, r, edge);
        }
    };

    let mut out = Pixels::blank(src.width, src.height, ch)?;
    let mut alpha = Vec::new();
    if ch == 4 {
        for (d, s) in a.iter_mut().zip(src.data.as_chunks::<4>().0) {
            *d = f32::from(s[3]);
        }
        smooth(&mut a);
        for (d, s) in out.data.as_chunks_mut::<4>().0.iter_mut().zip(&a) {
            d[3] = s.round() as u8;
        }
        alpha = std::mem::replace(&mut a, try_zeroed(Some(count))?);
    }
    for c in 0..3 {
        // Colour is weighted by alpha so transparent areas do not tint the blur.
        for (d, s) in a.iter_mut().zip(src.data.chunks_exact(ch)) {
            let weight = s.get(3).map_or(1.0, |v| f32::from(*v) / 255.0);
            *d = f32::from(s[c]) * weight;
        }
        smooth(&mut a);
        for (i, (d, s)) in out.data.chunks_exact_mut(ch).zip(&a).enumerate() {
            let scale = match alpha.get(i) {
                Some(v) if *v > 0.0 => 255.0 / v,
                _ => 1.0,
            };
            d[c] = (s * scale).round() as u8;
        }
    }
    Ok(out)
}

/// Resize into a caller-owned buffer of `width * height * src.channels()` bytes.
pub fn resize_into(
    src: &Pixels,
    dst: &mut [u8],
    width: u32,
    height: u32,
    alg: ResizeAlg,
    fit: Fit,
) -> Result<()> {
    let fail = |e: &dyn std::fmt::Display| Error::invalid(format!("resize failed: {e}"));
    let kind = if src.channels == 4 {
        PixelType::U8x4
    } else {
        PixelType::U8x3
    };
    let input = ImageRef::new(src.width, src.height, &src.data, kind).map_err(|e| fail(&e))?;
    let mut output = Image::from_slice_u8(width, height, dst, kind).map_err(|e| fail(&e))?;
    // Premultiplying keeps hidden colours from bleeding in at transparent edges.
    let mut opts = ResizeOptions::new()
        .resize_alg(alg)
        .use_alpha(alg != ResizeAlg::Nearest);
    if fit == Fit::Cover {
        let r = cover_region((src.width, src.height), (width, height));
        opts = opts.crop(r.left, r.top, r.width, r.height);
    }
    Resizer::new()
        .resize(&input, &mut output, &opts)
        .map_err(|e| fail(&e))
}

pub fn resize(src: &Pixels, width: u32, height: u32, alg: ResizeAlg, fit: Fit) -> Result<Pixels> {
    let mut out = Pixels::blank(width, height, src.channels)?;
    resize_into(src, &mut out.data, width, height, alg, fit)?;
    Ok(out)
}

/// Index of the bucket whose aspect ratio is closest to the source, measured on
/// a log scale so that 2:1 and 1:2 are equally far from square. Equal ratios are
/// settled by the closest pixel count.
pub fn choose_bucket(src: (u32, u32), buckets: &[(u32, u32)]) -> Result<(u32, u32)> {
    let ratio = |(w, h): (u32, u32)| (f64::from(w) / f64::from(h)).ln();
    let area = |(w, h): (u32, u32)| (f64::from(w) * f64::from(h)).ln();
    let mut best: Option<((u32, u32), f64, f64)> = None;
    for &b in buckets {
        check_size(b.0, b.1)?;
        let dr = (ratio(b) - ratio(src)).abs();
        let da = (area(b) - area(src)).abs();
        let wins = match best {
            None => true,
            Some((_, r, a)) => dr < r - 1e-9 || (dr <= r + 1e-9 && da < a),
        };
        if wins {
            best = Some((b, dr, da));
        }
    }
    best.map(|(b, _, _)| b)
        .ok_or_else(|| Error::invalid("buckets must not be empty"))
}

/// Extend to the next multiple on the right and bottom, so existing pixel
/// coordinates stay valid.
pub fn pad_to_multiple(src: &Pixels, multiple: u32, fill: [u8; 4]) -> Result<Pixels> {
    if multiple == 0 {
        return Err(Error::invalid("multiple must be positive"));
    }
    let up = |v: u32| {
        v.checked_next_multiple_of(multiple)
            .ok_or_else(|| Error::invalid("padded image is too large"))
    };
    let (w, h) = (up(src.width)?, up(src.height)?);
    let mut out = Pixels::blank(w, h, src.channels)?;
    for px in out.data.chunks_exact_mut(src.channels) {
        px.copy_from_slice(&fill[..src.channels]);
    }
    let stride = out.stride();
    for (d, s) in out
        .data
        .chunks_exact_mut(stride)
        .zip(src.data.chunks_exact(src.stride()))
    {
        d[..s.len()].copy_from_slice(s);
    }
    Ok(out)
}

pub fn crop(src: &Pixels, x: u32, y: u32, width: u32, height: u32) -> Result<Pixels> {
    let inside = x.checked_add(width).is_some_and(|r| r <= src.width)
        && y.checked_add(height).is_some_and(|b| b <= src.height);
    if !inside {
        return Err(Error::invalid(format!(
            "crop ({x}, {y}, {width}, {height}) falls outside the {}x{} image",
            src.width, src.height
        )));
    }
    let mut out = Pixels::blank(width, height, src.channels)?;
    let (stride, skip) = (out.stride(), x as usize * src.channels);
    for (d, s) in out
        .data
        .chunks_exact_mut(stride)
        .zip(src.data.chunks_exact(src.stride()).skip(y as usize))
    {
        d.copy_from_slice(&s[skip..skip + stride]);
    }
    Ok(out)
}

/// Drop alpha, or flatten onto `background` when one is given.
pub fn to_rgb(src: &Pixels, background: Option<[u8; 3]>) -> Result<Pixels> {
    if src.channels == 3 {
        return Ok(src.clone());
    }
    let mut out = Pixels::blank(src.width, src.height, 3)?;
    for (d, s) in out
        .data
        .as_chunks_mut::<3>()
        .0
        .iter_mut()
        .zip(src.data.as_chunks::<4>().0)
    {
        match background {
            None => d.copy_from_slice(&s[..3]),
            Some(bg) => {
                d.copy_from_slice(&bg);
                blend(d, [s[0], s[1], s[2]], s[3]);
            }
        }
    }
    Ok(out)
}

/// Source-over for one straight-alpha pixel. `dst` is RGB or RGBA.
#[inline]
pub fn blend(dst: &mut [u8], rgb: [u8; 3], alpha: u8) {
    let a = u32::from(alpha);
    if a == 0 {
        return;
    }
    let inv = 255 - a;
    if let [r, g, b, da] = dst {
        let under = u32::from(*da) * inv;
        let total = a * 255 + under;
        for (d, s) in [r, g, b].into_iter().zip(rgb) {
            let v = u32::from(s) * a * 255 + u32::from(*d) * under;
            *d = ((v + total / 2) / total) as u8;
        }
        *da = ((total + 127) / 255) as u8;
    } else {
        for (d, s) in dst.iter_mut().zip(rgb) {
            *d = ((u32::from(s) * a + u32::from(*d) * inv + 127) / 255) as u8;
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub enum Normalize {
    ZeroOne,
    NegOneOne,
}

impl Normalize {
    pub fn parse(name: &str) -> Result<Self> {
        match name {
            "zero_one" => Ok(Normalize::ZeroOne),
            "neg_one_one" => Ok(Normalize::NegOneOne),
            _ => Err(Error::invalid(format!(
                "unknown normalize {name:?}; use \"zero_one\" or \"neg_one_one\""
            ))),
        }
    }

    pub fn table(self) -> [f32; 256] {
        std::array::from_fn(|i| match self {
            Normalize::ZeroOne => i as f32 / 255.0,
            Normalize::NegOneOne => i as f32 / 127.5 - 1.0,
        })
    }
}

/// Interleaved u8 to planar f32. `dst` holds the same number of elements.
pub fn to_planar(src: &[u8], channels: usize, table: &[f32; 256], dst: &mut [f32]) {
    let plane = src.len() / channels;
    for (c, out) in dst.chunks_exact_mut(plane).enumerate() {
        for (d, px) in out.iter_mut().zip(src.chunks_exact(channels)) {
            *d = table[usize::from(px[c])];
        }
    }
}
