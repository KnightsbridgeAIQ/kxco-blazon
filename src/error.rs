use std::any::Any;
use std::fmt;
use std::io;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;

use pyo3::exceptions::PyValueError;
use pyo3::PyErr;

pub type Result<T> = std::result::Result<T, Error>;

/// `Io` surfaces as `OSError` (or the matching subclass, e.g. `FileNotFoundError`),
/// `Invalid` as `ValueError`.
#[derive(Debug)]
pub enum Error {
    Io(io::Error),
    Invalid(String),
}

impl Error {
    pub fn invalid(msg: impl Into<String>) -> Self {
        Error::Invalid(msg.into())
    }

    /// Prefix the message with the file it came from, keeping the error kind.
    pub fn at(self, path: &Path) -> Self {
        match self {
            Error::Io(e) => Error::Io(io::Error::new(e.kind(), format!("{}: {e}", path.display()))),
            Error::Invalid(m) => Error::Invalid(format!("{}: {m}", path.display())),
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Io(e) => e.fmt(f),
            Error::Invalid(m) => f.write_str(m),
        }
    }
}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Error::Io(e)
    }
}

impl From<Error> for PyErr {
    fn from(e: Error) -> Self {
        match e {
            Error::Io(e) => e.into(),
            Error::Invalid(m) => PyValueError::new_err(m),
        }
    }
}

/// Run third-party parsing code on untrusted input. A panic inside a codec
/// becomes an ordinary error instead of a `PanicException` in the interpreter.
pub fn guard<T>(what: &str, f: impl FnOnce() -> Result<T>) -> Result<T> {
    catch_unwind(AssertUnwindSafe(f)).unwrap_or_else(|cause| {
        Err(Error::invalid(format!(
            "{what} failed: {}",
            panic_message(&*cause)
        )))
    })
}

fn panic_message(cause: &(dyn Any + Send)) -> &str {
    cause
        .downcast_ref::<&str>()
        .copied()
        .or_else(|| cause.downcast_ref::<String>().map(String::as_str))
        .unwrap_or("internal codec error")
}
