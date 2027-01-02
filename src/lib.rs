//! Native half of the `kxco_blazon` Python package.

mod batch;
mod codec;
mod draw;
mod error;
mod meta;
mod motion;
mod ops;
mod pq;
mod text;

use std::borrow::Cow;
use std::fs::File;
use std::io::{BufReader, Cursor};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use numpy::ndarray::ArrayView3;
use numpy::{
    PyArray1, PyArray3, PyArray4, PyArrayMethods, PyReadonlyArray3, PyUntypedArray,
    PyUntypedArrayMethods,
};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::{PyBytes, PyDict};

use batch::Target;
use codec::Format;
use error::{Error, Result};
use meta::Metadata;
use ops::{Fit, Normalize, Pixels};
use text::Style;

#[derive(FromPyObject)]
enum Color {
    Rgba((u8, u8, u8, u8)),
    Rgb((u8, u8, u8)),
}

impl Color {
    fn channels(self) -> Vec<u8> {
        match self {
            Color::Rgba((r, g, b, a)) => vec![r, g, b, a],
            Color::Rgb((r, g, b)) => vec![r, g, b],
        }
    }

    fn rgba(self) -> [u8; 4] {
        match self {
            Color::Rgba((r, g, b, a)) => [r, g, b, a],
            Color::Rgb((r, g, b)) => [r, g, b, 255],
        }
    }
}

/// An immutable 8-bit RGB or RGBA image. Every operation returns a new one,
/// which is what makes it safe to release the GIL while reading the pixels.
#[pyclass(frozen, module = "kxco_blazon._core")]
struct AIImage {
    px: Arc<Pixels>,
    meta: Metadata,
}

impl AIImage {
    fn plain(px: Pixels) -> Self {
        Self {
            px: Arc::new(px),
            meta: Metadata::new(),
        }
    }

    fn derive(&self, px: Pixels) -> Self {
        Self {
            px: Arc::new(px),
            meta: self.meta.clone(),
        }
    }

    fn encode(
        &self,
        format: Format,
        quality: u8,
        metadata: Option<Bound<'_, PyDict>>,
        py: Python<'_>,
    ) -> PyResult<Vec<u8>> {
        let meta = match metadata {
            Some(d) => {
                let m = pairs(&d)?;
                if format != Format::Png && !m.is_empty() {
                    return Err(Error::invalid("metadata can only be written to PNG").into());
                }
                Cow::Owned(m)
            }
            None => Cow::Borrowed(&self.meta),
        };
        Ok(py.detach(|| codec::encode(&self.px, format, quality, &meta))?)
    }
}

fn pairs(dict: &Bound<'_, PyDict>) -> PyResult<Metadata> {
    dict.iter()
        .map(|(k, v)| Ok((k.extract()?, v.extract()?)))
        .collect()
}

fn to_dict<'py>(py: Python<'py>, meta: &Metadata) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (k, v) in meta {
        d.set_item(k, v)?;
    }
    Ok(d)
}

fn from_bytes_impl(bytes: &[u8], auto_orient: bool, max_pixels: Option<u64>) -> Result<AIImage> {
    let px = codec::decode(bytes, auto_orient, false, max_pixels)?;
    // A damaged text chunk is no reason to refuse the picture itself.
    let meta = meta::read_text(Cursor::new(bytes)).unwrap_or_default();
    Ok(AIImage {
        px: Arc::new(px),
        meta,
    })
}

#[pymethods]
impl AIImage {
    #[staticmethod]
    #[pyo3(signature = (width, height, color = Color::Rgb((0, 0, 0))))]
    fn new(py: Python<'_>, width: u32, height: u32, color: Color) -> PyResult<Self> {
        let color = color.channels();
        let px = py.detach(|| ops::filled(width, height, &color))?;
        Ok(Self::plain(px))
    }

    #[staticmethod]
    #[pyo3(signature = (width, height, start, end, angle = 90.0))]
    fn gradient(
        py: Python<'_>,
        width: u32,
        height: u32,
        start: Color,
        end: Color,
        angle: f32,
    ) -> PyResult<Self> {
        let (a, b) = (start.channels(), end.channels());
        let px = py.detach(|| ops::gradient(width, height, &a, &b, angle))?;
        Ok(Self::plain(px))
    }

    fn blur(&self, py: Python<'_>, radius: f32) -> PyResult<Self> {
        let px = py.detach(|| ops::blur(&self.px, radius))?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (points, color = Color::Rgb((0, 0, 0)), width = 1.0))]
    fn draw_line(
        &self,
        py: Python<'_>,
        points: Vec<(f32, f32)>,
        color: Color,
        width: f32,
    ) -> PyResult<Self> {
        let color = color.rgba();
        let px = py.detach(|| -> Result<Pixels> {
            let mut out = Pixels::clone(&self.px);
            draw::line(&mut out, &points, width, color)?;
            Ok(out)
        })?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (points, color = Color::Rgb((0, 0, 0))))]
    fn draw_polygon(
        &self,
        py: Python<'_>,
        points: Vec<(f32, f32)>,
        color: Color,
    ) -> PyResult<Self> {
        let color = color.rgba();
        let px = py.detach(|| -> Result<Pixels> {
            let mut out = Pixels::clone(&self.px);
            draw::polygon(&mut out, &points, color)?;
            Ok(out)
        })?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (operators, color = Color::Rgb((0, 0, 0))))]
    fn draw_path(&self, py: Python<'_>, operators: &str, color: Color) -> PyResult<Self> {
        let color = color.rgba();
        let px = py.detach(|| -> Result<Pixels> {
            let mut out = Pixels::clone(&self.px);
            draw::path(&mut out, operators, color)?;
            Ok(out)
        })?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (x, y, radius, color = Color::Rgb((0, 0, 0))))]
    fn draw_circle(
        &self,
        py: Python<'_>,
        x: f32,
        y: f32,
        radius: f32,
        color: Color,
    ) -> PyResult<Self> {
        let color = color.rgba();
        let px = py.detach(|| -> Result<Pixels> {
            let mut out = Pixels::clone(&self.px);
            draw::circle(&mut out, x, y, radius, color)?;
            Ok(out)
        })?;
        Ok(self.derive(px))
    }

    #[staticmethod]
    #[pyo3(signature = (path, auto_orient = true, max_pixels = None))]
    fn open(
        py: Python<'_>,
        path: PathBuf,
        auto_orient: bool,
        max_pixels: Option<u64>,
    ) -> PyResult<Self> {
        Ok(py.detach(|| {
            std::fs::read(&path)
                .map_err(Error::from)
                .and_then(|b| from_bytes_impl(&b, auto_orient, max_pixels))
                .map_err(|e| e.at(&path))
        })?)
    }

    #[staticmethod]
    #[pyo3(signature = (data, auto_orient = true, max_pixels = None))]
    fn from_bytes(
        py: Python<'_>,
        data: PyBackedBytes,
        auto_orient: bool,
        max_pixels: Option<u64>,
    ) -> PyResult<Self> {
        Ok(py.detach(|| from_bytes_impl(&data, auto_orient, max_pixels))?)
    }

    #[staticmethod]
    fn from_numpy(array: &Bound<'_, PyAny>) -> PyResult<Self> {
        let Ok(view) = array.extract::<PyReadonlyArray3<'_, u8>>() else {
            let got = match array.cast::<PyUntypedArray>() {
                Ok(a) => format!("{} array with shape {:?}", a.dtype(), a.shape()),
                Err(_) => array.get_type().to_string(),
            };
            return Err(Error::invalid(format!(
                "expected a uint8 array of shape (H, W, 3) or (H, W, 4), got {got}"
            ))
            .into());
        };
        let &[h, w, c] = view.shape() else {
            return Err(Error::invalid("expected a 3-dimensional array").into());
        };
        if c != 3 && c != 4 {
            return Err(Error::invalid(format!("expected 3 or 4 channels, got {c}")).into());
        }
        let side = |v: usize| u32::try_from(v).map_err(|_| Error::invalid("array is too large"));
        let (w, h) = (side(w)?, side(h)?);
        ops::check_size(w, h)?;
        let data = match view.as_slice() {
            Ok(s) => s.to_vec(),
            Err(_) => view.as_array().iter().copied().collect(),
        };
        Ok(Self {
            px: Arc::new(Pixels::new(w, h, c, data)?),
            meta: Metadata::new(),
        })
    }

    #[getter]
    fn width(&self) -> u32 {
        self.px.width()
    }

    #[getter]
    fn height(&self) -> u32 {
        self.px.height()
    }

    #[getter]
    fn channels(&self) -> usize {
        self.px.channels()
    }

    fn read_metadata<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        to_dict(py, &self.meta)
    }

    fn with_metadata(&self, metadata: &Bound<'_, PyDict>) -> PyResult<Self> {
        Ok(Self {
            px: self.px.clone(),
            meta: pairs(metadata)?,
        })
    }

    #[pyo3(signature = (path, format = None, quality = 90, metadata = None))]
    fn save(
        &self,
        py: Python<'_>,
        path: PathBuf,
        format: Option<&str>,
        quality: u8,
        metadata: Option<Bound<'_, PyDict>>,
    ) -> PyResult<()> {
        let format = match format {
            Some(f) => Format::parse(f)?,
            None => Format::from_path(&path)?,
        };
        // Encoding first means a failure never truncates an existing file.
        let bytes = self.encode(format, quality, metadata, py)?;
        py.detach(|| std::fs::write(&path, bytes))
            .map_err(|e| Error::from(e).at(&path).into())
    }

    #[pyo3(signature = (format = "png", quality = 90, metadata = None))]
    fn to_bytes<'py>(
        &self,
        py: Python<'py>,
        format: &str,
        quality: u8,
        metadata: Option<Bound<'_, PyDict>>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let bytes = self.encode(Format::parse(format)?, quality, metadata, py)?;
        Ok(PyBytes::new(py, &bytes))
    }

    #[pyo3(signature = (copy = true))]
    fn to_numpy<'py>(slf: &Bound<'py, Self>, copy: bool) -> PyResult<Bound<'py, PyArray3<u8>>> {
        let px = &slf.get().px;
        let shape = [px.height() as usize, px.width() as usize, px.channels()];
        if copy {
            return PyArray1::from_slice(slf.py(), px.data()).reshape(shape);
        }
        let view =
            ArrayView3::from_shape(shape, px.data()).map_err(|e| Error::invalid(e.to_string()))?;
        // SAFETY: the pixels are never mutated or freed while `slf` is alive, and
        // the array holds a reference to it. Writes are ruled out just below.
        let array = unsafe { PyArray3::borrow_from_array(&view, slf.clone().into_any()) };
        array.readwrite().make_nonwriteable();
        Ok(array)
    }

    #[pyo3(signature = (normalize = "zero_one"))]
    fn to_chw<'py>(&self, py: Python<'py>, normalize: &str) -> PyResult<Bound<'py, PyArray3<f32>>> {
        let table = Normalize::parse(normalize)?.table();
        let px = &self.px;
        let data = py.detach(|| -> Result<Vec<f32>> {
            let mut out = ops::try_zeroed(Some(px.data().len()))?;
            ops::to_planar(px.data(), px.channels(), &table, &mut out);
            Ok(out)
        })?;
        let shape = [px.channels(), px.height() as usize, px.width() as usize];
        PyArray1::from_vec(py, data).reshape(shape)
    }

    #[pyo3(signature = (width, height, filter = "lanczos3", fit = "stretch"))]
    fn resize(
        &self,
        py: Python<'_>,
        width: u32,
        height: u32,
        filter: &str,
        fit: &str,
    ) -> PyResult<Self> {
        let (alg, fit) = (ops::parse_filter(filter)?, Fit::parse(fit)?);
        let px = py.detach(|| ops::resize(&self.px, width, height, alg, fit))?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (buckets, filter = "lanczos3"))]
    fn snap_to_bucket(
        &self,
        py: Python<'_>,
        buckets: Vec<(u32, u32)>,
        filter: &str,
    ) -> PyResult<Self> {
        let alg = ops::parse_filter(filter)?;
        let (w, h) = ops::choose_bucket((self.px.width(), self.px.height()), &buckets)?;
        let px = py.detach(|| ops::resize(&self.px, w, h, alg, Fit::Cover))?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (multiple = 64, fill = Color::Rgb((0, 0, 0))))]
    fn pad_to_multiple(&self, py: Python<'_>, multiple: u32, fill: Color) -> PyResult<Self> {
        let fill = fill.rgba();
        let px = py.detach(|| ops::pad_to_multiple(&self.px, multiple, fill))?;
        Ok(self.derive(px))
    }

    fn crop(&self, py: Python<'_>, x: u32, y: u32, width: u32, height: u32) -> PyResult<Self> {
        let px = py.detach(|| ops::crop(&self.px, x, y, width, height))?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (background = None))]
    fn to_rgb(&self, py: Python<'_>, background: Option<(u8, u8, u8)>) -> PyResult<Self> {
        let bg = background.map(|(r, g, b)| [r, g, b]);
        let px = py.detach(|| ops::to_rgb(&self.px, bg))?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (overlay, x = 0, y = 0))]
    fn alpha_composite(&self, py: Python<'_>, overlay: &Self, x: i32, y: i32) -> Self {
        let top = &overlay.px;
        let px = py.detach(|| {
            let mut out = Pixels::clone(&self.px);
            draw::composite(&mut out, top, x.into(), y.into());
            out
        });
        self.derive(px)
    }

    #[pyo3(signature = (x, y, width, height, radius = 0.0, color = Color::Rgb((0, 0, 0))))]
    #[allow(clippy::too_many_arguments)]
    fn draw_rounded_rect(
        &self,
        py: Python<'_>,
        x: f64,
        y: f64,
        width: f64,
        height: f64,
        radius: f32,
        color: Color,
    ) -> PyResult<Self> {
        let color = color.rgba();
        let px = py.detach(|| -> Result<Pixels> {
            let mut out = Pixels::clone(&self.px);
            draw::rounded_rect(&mut out, (x, y), (width, height), radius, color)?;
            Ok(out)
        })?;
        Ok(self.derive(px))
    }

    #[pyo3(signature = (text, x, y, size = 24.0, color = Color::Rgb((255, 255, 255)), font = None, max_width = None, line_height = 1.0, tracking = 0.0, align = "left", mark_font = None, mark_color = None, balance = false))]
    #[allow(clippy::too_many_arguments)]
    fn draw_text(
        &self,
        py: Python<'_>,
        text: &str,
        x: i32,
        y: i32,
        size: f32,
        color: Color,
        font: Option<PathBuf>,
        max_width: Option<f32>,
        line_height: f32,
        tracking: f32,
        align: &str,
        mark_font: Option<PathBuf>,
        mark_color: Option<Color>,
        balance: bool,
    ) -> PyResult<Self> {
        let color = color.rgba();
        let marked = mark_color.map_or(color, Color::rgba);
        let style = Style {
            size,
            font: font.as_deref(),
            max_width,
            line_height,
            tracking,
            align: parse_align(align)?,
            mark: mark_font.as_deref(),
            balance,
        };
        let px = py.detach(|| -> Result<Pixels> {
            let mut out = Pixels::clone(&self.px);
            let at = (x.into(), y.into());
            text::draw(&mut out, text, at, &style, color, marked)?;
            Ok(out)
        })?;
        Ok(self.derive(px))
    }
}

fn parse_align(name: &str) -> Result<f32> {
    match name {
        "left" => Ok(0.0),
        "center" => Ok(0.5),
        "right" => Ok(1.0),
        _ => Err(Error::invalid(format!(
            "unknown align {name:?}; use \"left\", \"center\" or \"right\""
        ))),
    }
}

fn target(width: u32, height: u32, filter: &str, fit: &str) -> Result<Target> {
    Ok(Target {
        width,
        height,
        alg: ops::parse_filter(filter)?,
        fit: Fit::parse(fit)?,
    })
}

#[pyfunction]
#[pyo3(signature = (paths, width, height, filter = "lanczos3", fit = "stretch"))]
fn batch_resize(
    py: Python<'_>,
    paths: Vec<PathBuf>,
    width: u32,
    height: u32,
    filter: &str,
    fit: &str,
) -> PyResult<Vec<AIImage>> {
    let t = target(width, height, filter, fit)?;
    let images = py.detach(|| batch::resize(&paths, t))?;
    Ok(images
        .into_iter()
        .map(|px| AIImage {
            px: Arc::new(px),
            meta: Metadata::new(),
        })
        .collect())
}

#[pyfunction]
#[pyo3(signature = (paths, width, height, filter = "lanczos3", fit = "stretch"))]
fn batch_to_numpy<'py>(
    py: Python<'py>,
    paths: Vec<PathBuf>,
    width: u32,
    height: u32,
    filter: &str,
    fit: &str,
) -> PyResult<Bound<'py, PyArray4<u8>>> {
    let t = target(width, height, filter, fit)?;
    let data = py.detach(|| batch::to_nhwc(&paths, t))?;
    PyArray1::from_vec(py, data).reshape([paths.len(), height as usize, width as usize, 3])
}

#[pyfunction]
#[pyo3(signature = (paths, width, height, normalize = "zero_one", filter = "lanczos3", fit = "stretch"))]
fn batch_to_nchw<'py>(
    py: Python<'py>,
    paths: Vec<PathBuf>,
    width: u32,
    height: u32,
    normalize: &str,
    filter: &str,
    fit: &str,
) -> PyResult<Bound<'py, PyArray4<f32>>> {
    let t = target(width, height, filter, fit)?;
    let norm = Normalize::parse(normalize)?;
    let data = py.detach(|| batch::to_nchw(&paths, t, norm))?;
    PyArray1::from_vec(py, data).reshape([paths.len(), 3, height as usize, width as usize])
}

/// Read PNG text metadata from a file without decoding it.
#[pyfunction]
fn read_metadata(py: Python<'_>, path: PathBuf) -> PyResult<Bound<'_, PyDict>> {
    let read = |p: &Path| meta::read_text(BufReader::new(File::open(p)?));
    let meta = py.detach(|| read(&path).map_err(|e| e.at(&path)))?;
    to_dict(py, &meta)
}

/// Returns `(bucket, (left, top, width, height))`, the region in source pixels.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn plan_bucket(
    width: u32,
    height: u32,
    buckets: Vec<(u32, u32)>,
) -> PyResult<((u32, u32), (f64, f64, f64, f64))> {
    ops::check_size(width, height)?;
    let bucket = ops::choose_bucket((width, height), &buckets)?;
    let r = ops::cover_region((width, height), bucket);
    Ok((bucket, (r.left, r.top, r.width, r.height)))
}

#[pyfunction]
#[pyo3(signature = (text, size = 24.0, font = None, max_width = None, line_height = 1.0, tracking = 0.0, mark_font = None, balance = false))]
#[allow(clippy::too_many_arguments)]
fn measure_text(
    py: Python<'_>,
    text: &str,
    size: f32,
    font: Option<PathBuf>,
    max_width: Option<f32>,
    line_height: f32,
    tracking: f32,
    mark_font: Option<PathBuf>,
    balance: bool,
) -> PyResult<(u32, u32)> {
    let style = Style {
        size,
        font: font.as_deref(),
        max_width,
        line_height,
        tracking,
        align: 0.0,
        mark: mark_font.as_deref(),
        balance,
    };
    Ok(py.detach(|| text::measure(text, &style))?)
}

/// The letters `draw_text` would fill, as PDF path operators with y downwards.
#[pyfunction]
#[pyo3(signature = (text, x, y, size, font = None, max_width = None, line_height = 1.0, tracking = 0.0, align = "left", mark_font = None, marked = None, balance = false))]
#[allow(clippy::too_many_arguments)]
fn text_outline(
    py: Python<'_>,
    text: &str,
    x: f32,
    y: f32,
    size: f32,
    font: Option<PathBuf>,
    max_width: Option<f32>,
    line_height: f32,
    tracking: f32,
    align: &str,
    mark_font: Option<PathBuf>,
    marked: Option<bool>,
    balance: bool,
) -> PyResult<String> {
    let style = Style {
        size,
        font: font.as_deref(),
        max_width,
        line_height,
        tracking,
        align: parse_align(align)?,
        mark: mark_font.as_deref(),
        balance,
    };
    Ok(py.detach(|| text::outline(text, (x, y), &style, marked))?)
}

/// Characters of `text` that `font` cannot draw, each once, in order.
#[pyfunction]
#[pyo3(signature = (text, font = None))]
fn missing_characters(py: Python<'_>, text: &str, font: Option<PathBuf>) -> PyResult<String> {
    Ok(py.detach(|| text::missing(text, font.as_deref()))?)
}

/// A new ML-DSA-87 key pair, `(secret, public)`.
#[pyfunction]
fn mldsa_keygen(py: Python<'_>) -> PyResult<(Bound<'_, PyBytes>, Bound<'_, PyBytes>)> {
    let (secret, public) = py.detach(pq::keygen)?;
    Ok((PyBytes::new(py, &secret), PyBytes::new(py, &public)))
}

#[pyfunction]
fn mldsa_public_key<'py>(py: Python<'py>, secret: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    Ok(PyBytes::new(py, &pq::public_key(secret)?))
}

#[pyfunction]
fn mldsa_sign<'py>(
    py: Python<'py>,
    secret: &[u8],
    message: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    Ok(PyBytes::new(py, &pq::sign(secret, message)?))
}

#[pyfunction]
fn mldsa_verify(public: &[u8], message: &[u8], signature: &[u8]) -> bool {
    pq::verify(public, message, signature)
}

#[pyfunction]
fn keccak256<'py>(py: Python<'py>, data: &[u8]) -> Bound<'py, PyBytes> {
    PyBytes::new(py, &pq::keccak256(data))
}

/// A QR code as `(side, modules)`, one byte a module, 1 for dark, row by row.
#[pyfunction]
fn qr_modules<'py>(py: Python<'py>, text: &str) -> PyResult<(i32, Bound<'py, PyBytes>)> {
    let code = qrcodegen::QrCode::encode_text(text, qrcodegen::QrCodeEcc::Medium)
        .map_err(|_| Error::invalid("too much text for a QR code"))?;
    let side = code.size();
    let dark: Vec<u8> = (0..side)
        .flat_map(|y| (0..side).map(move |x| (x, y)))
        .map(|(x, y)| u8::from(code.get_module(x, y)))
        .collect();
    Ok((side, PyBytes::new(py, &dark)))
}

/// Writes an animated GIF, one frame at a time.
#[pyclass(module = "kxco_blazon._core")]
struct Movie {
    inner: Option<motion::Movie>,
}

#[pymethods]
impl Movie {
    /// `samples` are frames that between them show every colour.
    #[new]
    #[pyo3(signature = (samples, forever = true))]
    fn new(py: Python<'_>, samples: Vec<Py<AIImage>>, forever: bool) -> PyResult<Self> {
        let held: Vec<Arc<Pixels>> = samples.iter().map(|s| s.get().px.clone()).collect();
        let inner = py.detach(|| {
            let all: Vec<&Pixels> = held.iter().map(Arc::as_ref).collect();
            motion::Movie::new(&all, forever)
        })?;
        Ok(Self { inner: Some(inner) })
    }

    /// Show `image` for `hold` hundredths of a second.
    fn add(&mut self, py: Python<'_>, image: &AIImage, hold: u16) -> PyResult<()> {
        let px = image.px.clone();
        let inner = self.inner.as_mut().ok_or_else(finished)?;
        Ok(py.detach(|| inner.add(&px, hold))?)
    }

    /// The finished file. Nothing can be added afterwards.
    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let inner = self.inner.take().ok_or_else(finished)?;
        Ok(PyBytes::new(py, &inner.finish()?))
    }
}

fn finished() -> Error {
    Error::invalid("the animation is already finished")
}

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_class::<AIImage>()?;
    m.add_class::<Movie>()?;
    m.add_function(wrap_pyfunction!(batch_resize, m)?)?;
    m.add_function(wrap_pyfunction!(batch_to_numpy, m)?)?;
    m.add_function(wrap_pyfunction!(batch_to_nchw, m)?)?;
    m.add_function(wrap_pyfunction!(read_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(plan_bucket, m)?)?;
    m.add_function(wrap_pyfunction!(measure_text, m)?)?;
    m.add_function(wrap_pyfunction!(text_outline, m)?)?;
    m.add_function(wrap_pyfunction!(missing_characters, m)?)?;
    m.add_function(wrap_pyfunction!(mldsa_keygen, m)?)?;
    m.add_function(wrap_pyfunction!(mldsa_public_key, m)?)?;
    m.add_function(wrap_pyfunction!(mldsa_sign, m)?)?;
    m.add_function(wrap_pyfunction!(mldsa_verify, m)?)?;
    m.add_function(wrap_pyfunction!(keccak256, m)?)?;
    m.add_function(wrap_pyfunction!(qr_modules, m)?)?;
    Ok(())
}
