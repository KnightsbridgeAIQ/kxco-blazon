//! PNG text chunks: where generation tools keep prompts, seeds and workflows.

use std::io::{Cursor, ErrorKind, Read, Seek, SeekFrom};

use crate::error::{guard, Error, Result};
use crate::ops::Pixels;

/// Key/value pairs in file order.
pub type Metadata = Vec<(String, String)>;

const SIGNATURE: [u8; 8] = *b"\x89PNG\r\n\x1a\n";
const MAX_TEXT_BYTES: u64 = 64 << 20;

// A 1x1 greyscale IHDR and an empty IDAT, both with their CRCs.
const STUB_IHDR: &[u8] = b"\0\0\0\x0dIHDR\0\0\0\x01\0\0\0\x01\x08\0\0\0\0\x3a\x7e\x9b\x55";
const STUB_IDAT: &[u8] = b"\0\0\0\0IDAT\x35\xaf\x06\x1e";

/// Collect the text chunks of a PNG without inflating any pixel data. Chunks
/// placed after the image data are found too. Other formats yield nothing.
pub fn read_text<R: Read + Seek>(mut src: R) -> Result<Metadata> {
    let mut sig = [0u8; 8];
    match src.read_exact(&mut sig) {
        Ok(()) if sig == SIGNATURE => {}
        Ok(()) => return Ok(Vec::new()),
        Err(e) if e.kind() == ErrorKind::UnexpectedEof => return Ok(Vec::new()),
        Err(e) => return Err(e.into()),
    }

    // Splice just the text chunks into a stub PNG and let the png crate handle
    // decompression, charsets and checksums.
    let mut stub = Vec::with_capacity(1024);
    stub.extend_from_slice(&SIGNATURE);
    stub.extend_from_slice(STUB_IHDR);
    let bare = stub.len();
    let mut budget = MAX_TEXT_BYTES;

    let mut head = [0u8; 8];
    loop {
        match src.read_exact(&mut head) {
            Ok(()) => {}
            Err(e) if e.kind() == ErrorKind::UnexpectedEof => break,
            Err(e) => return Err(e.into()),
        }
        let [a, b, c, d, kind @ ..] = head;
        let body = u64::from(u32::from_be_bytes([a, b, c, d])) + 4;
        match &kind {
            b"IEND" => break,
            b"tEXt" | b"zTXt" | b"iTXt" => {
                budget = budget
                    .checked_sub(body)
                    .ok_or_else(|| Error::invalid("PNG text metadata exceeds 64 MiB"))?;
                stub.extend_from_slice(&head);
                let got = src.by_ref().take(body).read_to_end(&mut stub)? as u64;
                if got != body {
                    return Err(Error::invalid("PNG text chunk is truncated"));
                }
            }
            _ => {
                src.seek(SeekFrom::Current(body as i64))?;
            }
        }
    }
    if stub.len() == bare {
        return Ok(Vec::new());
    }
    stub.extend_from_slice(STUB_IDAT);
    guard("reading PNG metadata", || parse_stub(&stub))
}

fn parse_stub(stub: &[u8]) -> Result<Metadata> {
    let fail = |e: png::DecodingError| Error::invalid(format!("cannot read PNG metadata: {e}"));
    let limits = png::Limits {
        bytes: MAX_TEXT_BYTES as usize,
    };
    let reader = png::Decoder::new_with_limits(Cursor::new(stub), limits)
        .read_info()
        .map_err(fail)?;
    let info = reader.info();
    let mut out = Metadata::new();
    for t in &info.uncompressed_latin1_text {
        out.push((t.keyword.clone(), t.text.clone()));
    }
    for t in &info.compressed_latin1_text {
        let mut t = t.clone();
        t.decompress_text_with_limit(MAX_TEXT_BYTES as usize)
            .map_err(fail)?;
        out.push((t.keyword.clone(), t.get_text().map_err(fail)?));
    }
    for t in &info.utf8_text {
        let mut t = t.clone();
        t.decompress_text_with_limit(MAX_TEXT_BYTES as usize)
            .map_err(fail)?;
        out.push((t.keyword.clone(), t.get_text().map_err(fail)?));
    }
    Ok(out)
}

fn check_entry(key: &str, value: &str) -> Result<()> {
    let n = key.chars().count();
    let printable = key
        .chars()
        .all(|c| matches!(c, ' '..='~' | '\u{a1}'..='\u{ff}'));
    if !(1..=79).contains(&n) || !printable || key.trim() != key {
        return Err(Error::invalid(format!(
            "invalid metadata key {key:?}: PNG keys are 1-79 printable Latin-1 characters"
        )));
    }
    if value.contains('\0') {
        return Err(Error::invalid(format!(
            "metadata value for {key:?} contains a NUL character"
        )));
    }
    Ok(())
}

pub fn encode_png(px: &Pixels, metadata: &Metadata) -> Result<Vec<u8>> {
    let fail = |e: png::EncodingError| Error::invalid(format!("cannot encode PNG: {e}"));
    let mut out = Vec::new();
    let mut enc = png::Encoder::new(&mut out, px.width(), px.height());
    enc.set_color(if px.channels() == 4 {
        png::ColorType::Rgba
    } else {
        png::ColorType::Rgb
    });
    enc.set_depth(png::BitDepth::Eight);
    enc.set_compression(png::Compression::Fast);
    for (key, value) in metadata {
        check_entry(key, value)?;
        // tEXt is Latin-1 only, so anything wider has to go in an iTXt chunk.
        if value.chars().all(|c| u32::from(c) < 256) {
            enc.add_text_chunk(key.clone(), value.clone())
        } else {
            enc.add_itxt_chunk(key.clone(), value.clone())
        }
        .map_err(fail)?;
    }
    let mut writer = enc.write_header().map_err(fail)?;
    writer.write_image_data(px.data()).map_err(fail)?;
    writer.finish().map_err(fail)?;
    Ok(out)
}
