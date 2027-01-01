use std::path::PathBuf;
use std::sync::{Arc, Mutex, PoisonError};

use fast_image_resize::ResizeAlg;
use rayon::prelude::*;
use rayon::{ThreadPool, ThreadPoolBuilder};

use crate::codec;
use crate::error::{guard, Error, Result};
use crate::ops::{self, check_size, try_zeroed, Fit, Normalize, Pixels};

#[derive(Clone, Copy)]
pub struct Target {
    pub width: u32,
    pub height: u32,
    pub alg: ResizeAlg,
    pub fit: Fit,
}

/// Worker threads do not survive fork(), and a job sent to rayon's global pool
/// from a forked child (a PyTorch DataLoader worker on Linux, say) would wait
/// forever. The pool is therefore tied to the process that created it.
fn pool() -> Result<Arc<ThreadPool>> {
    static POOL: Mutex<Option<(u32, Arc<ThreadPool>)>> = Mutex::new(None);
    let pid = std::process::id();
    let mut slot = POOL.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((owner, pool)) = slot.as_ref() {
        if *owner == pid {
            return Ok(pool.clone());
        }
    }
    let pool = ThreadPoolBuilder::new()
        .thread_name(|i| format!("blazon-{i}"))
        .build()
        .map(Arc::new)
        .map_err(|e| Error::invalid(format!("cannot start worker threads: {e}")))?;
    // Dropping the parent's pool here would try to signal threads that are gone.
    std::mem::forget(slot.replace((pid, pool.clone())));
    Ok(pool)
}

pub fn resize(paths: &[PathBuf], t: Target) -> Result<Vec<Pixels>> {
    check_size(t.width, t.height)?;
    pool()?.install(|| {
        paths
            .par_iter()
            .map(|p| {
                let src = codec::load(p, true, false)?;
                ops::resize(&src, t.width, t.height, t.alg, t.fit).map_err(|e| e.at(p))
            })
            .collect()
    })
}

fn element_count(n: usize, t: Target) -> Option<usize> {
    n.checked_mul(t.width as usize)?
        .checked_mul(t.height as usize)?
        .checked_mul(3)
}

/// Decode and resize straight into one contiguous NHWC buffer.
pub fn to_nhwc(paths: &[PathBuf], t: Target) -> Result<Vec<u8>> {
    check_size(t.width, t.height)?;
    let mut out = try_zeroed::<u8>(element_count(paths.len(), t))?;
    let frame = t.width as usize * t.height as usize * 3;
    pool()?.install(|| {
        out.par_chunks_exact_mut(frame)
            .zip(paths)
            .try_for_each(|(dst, p)| {
                let src = codec::load(p, true, true)?;
                ops::resize_into(&src, dst, t.width, t.height, t.alg, t.fit).map_err(|e| e.at(p))
            })
    })?;
    Ok(out)
}

/// Same as `to_nhwc`, but normalised f32 in NCHW order.
pub fn to_nchw(paths: &[PathBuf], t: Target, norm: Normalize) -> Result<Vec<f32>> {
    check_size(t.width, t.height)?;
    let mut out = try_zeroed::<f32>(element_count(paths.len(), t))?;
    let frame = t.width as usize * t.height as usize * 3;
    let table = norm.table();
    pool()?.install(|| {
        out.par_chunks_exact_mut(frame)
            .zip(paths)
            .try_for_each(|(dst, p)| {
                guard("batch conversion", || {
                    let src = codec::load(p, true, true)?;
                    let small =
                        ops::resize(&src, t.width, t.height, t.alg, t.fit).map_err(|e| e.at(p))?;
                    ops::to_planar(small.data(), 3, &table, dst);
                    Ok(())
                })
            })
    })?;
    Ok(out)
}
