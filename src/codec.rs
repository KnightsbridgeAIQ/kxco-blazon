use std::io::Cursor;
use std::path::Path;

use image::codecs::jpeg::JpegEncoder;
use image::codecs::webp::WebPEncoder;
use image::metadata::Orientation;
use image::{DynamicImage, ExtendedColorType, ImageDecoder, ImageFormat, ImageReader, Limits};

use crate::error::{guard, Error, Result};
use crate::meta::{self, Metadata};
use crate::ops::{check_size, Pixels};

const MAX_DECODE_ALLOC: u64 = 4 << 30;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Png,
    Jpeg,
    WebP,
}

impl Format {
    pub fn parse(name: &str) -> Result<Self> {
        match name.to_ascii_lowercase().as_str() {
            "png" => Ok(Format::Png),
            "jpg" | "jpeg" => Ok(Format::Jpeg),
            "webp" => Ok(Format::WebP),
            _ => Err(Error::invalid(format!(
                "unsupported format {name:?}; use \"png\", \"jpeg\" or \"webp\""
            ))),
        }
    }

    pub fn from_path(path: &Path) -> Result<Self> {
        match path.extension().and_then(|e| e.to_str()) {
            Some(ext) => Self::parse(ext),
            None => Err(Error::invalid(
                "cannot infer the format from a path without an extension; pass format=",
            )),
        }
    }
}

fn codec_error(e: image::ImageError) -> Error {
    Error::invalid(format!("cannot decode image: {e}"))
}

/// The JPEG decoder fills missing data with grey instead of failing, which would
/// let half-downloaded files into a dataset unnoticed. Walk the markers and make
/// sure the end-of-image one is there. Anything after it is ignored.
fn jpeg_is_complete(bytes: &[u8]) -> bool {
    let mut at = 2;
    loop {
        // Entropy-coded data only contains 0xFF followed by 0x00 or RSTn.
        while bytes.get(at).is_some_and(|&b| b != 0xff) {
            at += 1;
        }
        match bytes.get(at + 1) {
            None => return false,
            Some(0xd9) => return true,
            Some(0xff) => at += 1,
            Some(0x00 | 0x01 | 0xd0..=0xd8) => at += 2,
            Some(_) => match bytes.get(at + 2..at + 4) {
                Some(&[hi, lo]) => at += 2 + usize::from(u16::from_be_bytes([hi, lo])),
                _ => return false,
            },
        }
    }
}

/// Decode to 8-bit RGB, or RGBA when the source has alpha and `force_rgb` is off.
/// `max_pixels` also caps the memory of the decoded picture, at 4 bytes a pixel.
pub fn decode(
    bytes: &[u8],
    auto_orient: bool,
    force_rgb: bool,
    max_pixels: Option<u64>,
) -> Result<Pixels> {
    guard("decoding", || {
        let mut reader = ImageReader::new(Cursor::new(bytes)).with_guessed_format()?;
        if reader.format().is_none() {
            return Err(Error::invalid(
                "not a recognised image; supported formats are PNG, JPEG and WebP",
            ));
        }
        if reader.format() == Some(ImageFormat::Jpeg) && !jpeg_is_complete(bytes) {
            return Err(Error::invalid("JPEG data is truncated"));
        }
        let mut limits = Limits::default();
        limits.max_alloc = Some(MAX_DECODE_ALLOC);
        reader.limits(limits);

        let mut decoder = reader.into_decoder().map_err(codec_error)?;
        let (w, h) = decoder.dimensions();
        check_size(w, h)?;
        if let Some(max) = max_pixels {
            if u64::from(w) * u64::from(h) > max || decoder.total_bytes() > max.saturating_mul(4) {
                return Err(Error::invalid(format!(
                    "{w}x{h} picture is too large; the limit is {max} pixels"
                )));
            }
        }
        let orientation = if auto_orient {
            // Broken EXIF should not make an otherwise good image unreadable.
            decoder.orientation().unwrap_or(Orientation::NoTransforms)
        } else {
            Orientation::NoTransforms
        };

        let mut img = DynamicImage::from_decoder(decoder).map_err(codec_error)?;
        img.apply_orientation(orientation);
        let (w, h) = (img.width(), img.height());
        if img.color().has_alpha() && !force_rgb {
            Pixels::new(w, h, 4, img.into_rgba8().into_raw())
        } else {
            Pixels::new(w, h, 3, img.into_rgb8().into_raw())
        }
    })
}

pub fn load(path: &Path, auto_orient: bool, force_rgb: bool) -> Result<Pixels> {
    std::fs::read(path)
        .map_err(Error::from)
        .and_then(|bytes| decode(&bytes, auto_orient, force_rgb, None))
        .map_err(|e| e.at(path))
}

pub fn encode(px: &Pixels, format: Format, quality: u8, metadata: &Metadata) -> Result<Vec<u8>> {
    if !(1..=100).contains(&quality) {
        return Err(Error::invalid("quality must be between 1 and 100"));
    }
    let color = if px.channels() == 4 {
        ExtendedColorType::Rgba8
    } else {
        ExtendedColorType::Rgb8
    };
    let fail = |e: image::ImageError| Error::invalid(format!("cannot encode image: {e}"));
    let mut out = Vec::new();
    match format {
        Format::Png => return meta::encode_png(px, metadata),
        Format::Jpeg => {
            if px.channels() == 4 {
                return Err(Error::invalid(
                    "JPEG has no alpha channel; call to_rgb() before saving",
                ));
            }
            JpegEncoder::new_with_quality(&mut out, quality)
                .encode(px.data(), px.width(), px.height(), color)
                .map_err(fail)?;
        }
        Format::WebP => WebPEncoder::new_lossless(&mut out)
            .encode(px.data(), px.width(), px.height(), color)
            .map_err(fail)?,
    }
    Ok(out)
}
