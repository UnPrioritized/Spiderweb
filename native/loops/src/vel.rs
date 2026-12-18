//! The velocity pane's bars (window/velocity.py VelocityPane.bar_arrays): fastloops' vel_bars. The very same steps
//! as the NumPy code (rint of tick x ax + bx, ys[velocity], np.minimum.at), so the same picture comes out.
use crate::maths::{f2i, rint};
use crate::{rd, NdMut};

/// A place counted from the end when below 0 (NumPy's a[-1]); None = outside (NumPy's IndexError).
#[inline(always)]
fn at(i: i64, n: usize) -> Option<usize> {
    let j = if i < 0 { i + n as i64 } else { i };
    if j < 0 || j as usize >= n {
        None
    } else {
        Some(j as usize)
    }
}

/// fastloops.vel_bars: the notes shown (ticks s / e, velocities, layers) -> each image column x n layers' highest bar
/// (lowest y) into top, and the gate caps (y, x0, x1 cut to 0 .. iw - 1, layer + half) of the bars 2+ px long into
/// out (4 rows, room len(s)) in the notes' order -> how many. A note off the picture (x1 < 0 or x0 >= iw) is left
/// out; x0 < 0 = a cap only. Velocities / places outside their tables = FAILED (NumPy raises there).
#[allow(clippy::too_many_arguments)]
#[inline(always)]
pub fn vel_bars(s: &[i64], e: &[i64], vel: &[i64], layer: &[i64], ax: f64, bx: f64, iw: i64, ys: &[i64], n: i64,
                half: i64, top: &mut [i64], out: NdMut<i64, 2>) -> i64 {
    let m = s.len();
    let room = out.sh[1];
    if e.len() < m || vel.len() < m || layer.len() < m || out.sh[0] < 4 || room < m || out.d.len() < 4 * room {
        return crate::FAILED;
    }
    let (nt, ny) = (top.len(), ys.len());
    let d = out.d;
    let mut k = 0usize;
    for i in 0..m {
        let x0 = f2i(rint(rd(s, i) as f64 * ax + bx));
        let x1 = f2i(rint(rd(e, i) as f64 * ax + bx));
        if x1 < 0 || x0 >= iw {
            continue;
        }
        let Some(v) = at(rd(vel, i), ny) else { return crate::FAILED };
        let y = rd(ys, v);
        let l = rd(layer, i).wrapping_add(half);
        if x0 >= 0 {
            let Some(p) = at(x0.wrapping_mul(n).wrapping_add(l), nt) else { return crate::FAILED };
            if y < top[p] {
                top[p] = y;
            }
        }
        if x1.wrapping_sub(x0) >= 2 {
            d[k] = y;
            d[room + k] = x0.max(0);
            d[2 * room + k] = x1.min(iw - 1);
            d[3 * room + k] = l;
            k += 1;
        }
    }
    k as i64
}
