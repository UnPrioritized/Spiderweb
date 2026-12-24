//! Stir (recolour.stir_from's middle), note by note: fastloops.stir_spots' twin.
use std::f64::consts::PI;

use rayon::prelude::*;

use crate::maths::{npmod, pmax, pmin, rint};

/// The stir's numbers (recolour.stir_numbers): floats, whole numbers (fixed sizes: no index checks inside).
type FP = [f64; 32];
type IP = [i64; 23];

/// recolour.area_spot_q of one spot (a circle / square / diamond area): 0 in its middle, 1 on its outline and past
/// it, rounded to 9 places.
#[inline(always)]
fn stir_q(x: f64, y: f64, fp: &FP, ip: &IP) -> f64 {
    let mut xx = (x - fp[9]) * fp[11] / fp[13];
    let mut yy = (y - fp[10]) * fp[12] / fp[13];
    if ip[3] != 0 {
        let (nx, ny) = (xx * fp[14] + yy * fp[15], yy * fp[14] - xx * fp[15]);
        xx = nx;
        yy = ny;
    }
    if ip[4] != 0 {
        xx = xx - fp[16] * yy;
    }
    xx = xx / fp[17];
    yy = yy / fp[18];
    let d = if ip[2] == 1 {
        pmax(xx.abs(), yy.abs())
    } else if ip[2] == 2 {
        xx.abs() + yy.abs()
    } else {
        xx.hypot(yy)
    };
    let d = rint(d * 1e9) / 1e9;
    pmin(pmax(d, 0.0), 1.0)
}

/// stir_q, reusing the last answer when the spot is the very same (to the bit): kept = (x bits, y bits, q).
#[inline(always)]
fn stir_q_kept(x: f64, y: f64, fp: &FP, ip: &IP, kept: &mut Option<(u64, u64, f64)>) -> f64 {
    if let Some((kx, ky, q)) = *kept {
        if kx == x.to_bits() && ky == y.to_bits() {
            return q;
        }
    }
    let q = stir_q(x, y, fp, ip);
    *kept = Some((x.to_bits(), y.to_bits(), q));
    q
}

/// One spot: (x, y) in the colour box -> where the stir looks (before from_unit): Bulge, the more bends, Turn /
/// Twist (+ the Area's fade), the edges' clip / tile, Squeeze.
#[inline(always)]
fn stir_one(mut px: f64, mut py: f64, fp: &FP, ip: &IP) -> (f64, f64) {
    let (cx, cy, rx, ry) = (fp[0], fp[1], fp[2], fp[3]);
    let tau = 2.0 * PI;
    let mut kept = None; // (the Area's last q: Bulge, the fade and Straight to round often ask for the same spot)
    if ip[9] != 0 {
        // Bulge
        let (mx, my, q);
        if ip[0] != 0 && ip[8] != 0 {
            mx = fp[9];
            my = fp[10];
            q = stir_q_kept(px, py, fp, ip, &mut kept);
        } else {
            mx = cx;
            my = cy;
            let (dx, dy) = (px - mx, py - my);
            let a = if dx > 0.0 { dx / pmax(1.0 - mx, 1e-12) } else { -dx / pmax(mx, 1e-12) };
            let b = if dy > 0.0 { dy / pmax(1.0 - my, 1e-12) } else { -dy / pmax(my, 1e-12) };
            q = a.hypot(b);
        }
        let mut g = 1.0;
        if q < 1.0 && q > 1e-12 {
            g = 1.0 / (fp[19] - fp[20] * q);
        }
        px = mx + (px - mx) * g;
        py = my + (py - my) * g;
    }
    let mut w = 1.0;
    let mut q = 0.0;
    let mut hard = 0.0;
    if ip[0] != 0 {
        // (the Area's fade, measured where the note is seen)
        q = stir_q_kept(px, py, fp, ip, &mut kept);
        hard = if q < 1.0 { 1.0 } else { 0.0 };
        w = if ip[1] != 0 { hard } else { 1.0 - q * q * (3.0 - 2.0 * q) };
    }
    if ip[10] != 0 {
        // Kaleidoscope
        let inside = ip[0] != 0 && ip[14] != 0;
        let (mx, my) = if inside { (fp[9], fp[10]) } else { (cx, cy) };
        let (xx, yy) = ((px - mx) * rx, (py - my) * ry);
        let mut a = npmod(yy.atan2(xx) - fp[21], fp[22]);
        if a > fp[23] {
            a = fp[22] - a;
        }
        a = a + fp[21];
        let r = xx.hypot(yy);
        let (nx, ny) = (mx + r * a.cos() / rx, my + r * a.sin() / ry);
        let f = if inside { (if ip[18] != 0 { hard } else { w }) * 1.0 } else { 1.0 };
        px = px + (nx - px) * f;
        py = py + (ny - py) * f;
    }
    if ip[11] >= 0 {
        // Ripple
        let inside = ip[0] != 0 && ip[15] != 0;
        let (mx, my) = if inside { (fp[9], fp[10]) } else { (cx, cy) };
        let (mut xx, mut yy) = ((px - mx) * rx, (py - my) * ry);
        if ip[11] == 0 {
            xx = xx + fp[24] * (tau * yy / fp[25]).sin();
        } else if ip[11] == 1 {
            yy = yy + fp[24] * (tau * xx / fp[25]).sin();
        } else {
            let r = xx.hypot(yy);
            let g = if r > 1e-12 { (r + fp[24] * (tau * r / fp[25]).sin()) / pmax(r, 1e-12) } else { 1.0 };
            xx = xx * g;
            yy = yy * g;
        }
        let (nx, ny) = (mx + xx / rx, my + yy / ry);
        let f = if inside { w * 1.0 } else { 1.0 };
        px = px + (nx - px) * f;
        py = py + (ny - py) * f;
    }
    if ip[12] != 0 {
        // Twist along a line
        let inside = ip[0] != 0 && ip[16] != 0;
        let (mx, my) = if inside { (fp[9], fp[10]) } else { (cx, cy) };
        let (xx, yy) = ((px - mx) * rx, (py - my) * ry);
        let (mut u, mut v) = (xx * fp[26] + yy * fp[27], yy * fp[26] - xx * fp[27]);
        let phi = fp[28] * u / (if inside { fp[31] } else { fp[30] });
        let (nu, nv) = (u + v * phi.sin(), v * phi.cos());
        u = nu;
        v = nv;
        let (nx, ny) = (mx + (u * fp[26] - v * fp[27]) / rx, my + (u * fp[27] + v * fp[26]) / ry);
        let f = if inside { w * 1.0 } else { 1.0 };
        px = px + (nx - px) * f;
        py = py + (ny - py) * f;
    }
    if ip[13] != 0 {
        // Straight to round
        let inside = ip[0] != 0 && ip[17] != 0;
        let (mx, my) = if inside { (fp[9], fp[10]) } else { (cx, cy) };
        let (xx, yy) = ((px - mx) * rx, (py - my) * ry);
        let across = (yy.atan2(xx) + PI) / tau;
        let up = if inside { stir_q_kept(px, py, fp, ip, &mut kept) } else { xx.hypot(yy) / fp[30] };
        let f = fp[29] * (if inside { if ip[18] != 0 { hard } else { w } } else { 1.0 });
        let npx = px + (across - px) * f;
        let npy = py + (up - py) * f;
        px = npx;
        py = npy;
    }
    let (dx, dy) = (px - cx, py - cy);
    let (ca, sa);
    if ip[20] != 0 {
        // (a turn of its own for every note)
        let mut turn = fp[4];
        if ip[0] != 0 {
            if ip[5] != 0 {
                turn = turn * w;
            }
            if fp[5] != 0.0 && ip[6] != 0 {
                turn = turn + fp[5] * q.sqrt() * w;
            }
        }
        if ip[19] != 0 {
            turn = turn + fp[5] * ((dx * rx).hypot(dy * ry) / pmax(fp[8], 1e-12)).sqrt();
        }
        let a = -2.0 * PI * turn;
        ca = a.cos();
        sa = a.sin();
    } else {
        ca = fp[6];
        sa = fp[7];
    }
    let (xx, yy) = (dx * rx, dy * ry);
    px = cx + (xx * ca - yy * sa) / rx;
    py = cy + (xx * sa + yy * ca) / ry;
    if ip[21] == 2 {
        // Wrap around: left as it is (recolour.Rows.wrapped brings it back after)
    } else if ip[21] != 0 {
        // Escape
        px = pmin(pmax(px, 0.0), 1.0);
        py = pmin(pmax(py, 0.0), 1.0);
    } else {
        if px < -1e-9 || px > 1.0 + 1e-9 {
            px = npmod(px, 1.0);
        }
        if py < -1e-9 || py > 1.0 + 1e-9 {
            py = npmod(py, 1.0);
        }
        px = pmin(pmax(px, 0.0), 1.0);
        py = pmin(pmax(py, 0.0), 1.0);
    }
    if ip[22] != 0 {
        // Squeeze
        let mut sx = if px < cx { 0.5 * px / pmax(cx, 1e-12) } else { 0.5 + 0.5 * (px - cx) / pmax(1.0 - cx, 1e-12) };
        let mut sy = if py < cy { 0.5 * py / pmax(cy, 1e-12) } else { 0.5 + 0.5 * (py - cy) / pmax(1.0 - cy, 1e-12) };
        if ip[0] != 0 && ip[7] != 0 {
            sx = px + (sx - px) * w;
            sy = py + (sy - py) * w;
        }
        px = sx;
        py = sy;
    }
    (px, py)
}

#[inline(always)]
fn range_inner(x: &[f64], y: &[f64], fp: &FP, ip: &IP, ox: &mut [f64], oy: &mut [f64]) {
    for (((&x, &y), ox), oy) in x.iter().zip(y).zip(ox.iter_mut()).zip(oy.iter_mut()) {
        (*ox, *oy) = stir_one(x, y, fp, ip);
    }
}

level_builds!(fn range(x: &[f64], y: &[f64], fp: &FP, ip: &IP, ox: &mut [f64], oy: &mut [f64]) => range_inner);

/// Every spot; many = shared out over the pool's threads (each spot on its own: the very same numbers). -> 0.
pub fn spots(x: &[f64], y: &[f64], fp: &[f64], ip: &[i64], ox: &mut [f64], oy: &mut [f64], many: bool) -> i64 {
    let n = x.len();
    // (too few numbers or outputs = a panic here, caught: never a wrong read)
    let (fp, ip): (&FP, &IP) = (fp[..32].try_into().unwrap(), ip[..23].try_into().unwrap());
    let (y, ox, oy) = (&y[..n], &mut ox[..n], &mut oy[..n]);
    match crate::pool_for(many, n, 1) {
        None => range(x, y, fp, ip, ox, oy),
        Some(pool) => {
            let chunk = (n / (pool.current_num_threads() * 8)).max(1024);
            pool.install(|| {
                (x.par_chunks(chunk), y.par_chunks(chunk), ox.par_chunks_mut(chunk), oy.par_chunks_mut(chunk))
                    .into_par_iter()
                    .for_each(|(xc, yc, oxc, oyc)| range(xc, yc, fp, ip, oxc, oyc));
            });
        }
    }
    0
}

/// shape_bend.StirBend.guess of one point: a first guess of where stir_one comes back from (x, y), each move
/// undone in turn, last one first (Turn / Twist, Straight to round all the way, Ripple, Bulge).
#[inline(always)]
fn guess_one(x: f64, y: f64, fp: &FP, ip: &IP) -> (f64, f64) {
    let (cx, cy, rx, ry) = (fp[0], fp[1], fp[2], fp[3]);
    let tau = 2.0 * PI;
    let area = ip[0] != 0;
    let (dx, dy) = (x - cx, y - cy);
    let mut turn = fp[4];
    if area {
        let q = stir_q(x, y, fp, ip);
        let w = if ip[1] != 0 {
            if q < 1.0 {
                1.0
            } else {
                0.0
            }
        } else {
            1.0 - q * q * (3.0 - 2.0 * q)
        };
        if ip[5] != 0 {
            turn = turn * w;
        }
        if fp[5] != 0.0 && ip[6] != 0 {
            turn = turn + fp[5] * q.sqrt() * w;
        }
    }
    if ip[19] != 0 {
        turn = turn + fp[5] * ((dx * rx).hypot(dy * ry) / pmax(fp[8], 1e-12)).sqrt();
    }
    let a = tau * turn;
    let (ca, sa) = (a.cos(), a.sin());
    let (xx, yy) = (dx * rx, dy * ry);
    let mut x = cx + (xx * ca - yy * sa) / rx;
    let mut y = cy + (xx * sa + yy * ca) / ry;
    if fp[29] >= 1.0 && !(area && ip[17] != 0) {
        // Straight to round, all the way: exact
        let ang = x * 2.0 * PI - PI;
        let r = y * fp[30];
        x = cx + r * ang.cos() / rx;
        y = cy + r * ang.sin() / ry;
    }
    if ip[11] >= 0 && !(area && ip[15] != 0) {
        // Ripple
        let (mut xx, mut yy) = ((x - cx) * rx, (y - cy) * ry);
        let (h, l) = (fp[24], fp[25]);
        if ip[11] == 0 {
            xx = xx - h * (tau * yy / l).sin();
        } else if ip[11] == 1 {
            yy = yy - h * (tau * xx / l).sin();
        } else {
            let r = xx.hypot(yy);
            let g = if r > 1e-12 { (r - h * (tau * r / l).sin()) / pmax(r, 1e-12) } else { 1.0 };
            xx = xx * g;
            yy = yy * g;
        }
        x = cx + xx / rx;
        y = cy + yy / ry;
    }
    if ip[9] != 0 {
        // Bulge: the lens backwards
        let (mx, my, q);
        if area && ip[8] != 0 {
            mx = fp[9];
            my = fp[10];
            q = stir_q(x, y, fp, ip);
        } else {
            mx = cx;
            my = cy;
            let (dx, dy) = (x - mx, y - my);
            let a = if dx > 0.0 { dx / pmax(1.0 - mx, 1e-12) } else { -dx / pmax(mx, 1e-12) };
            let b = if dy > 0.0 { dy / pmax(1.0 - my, 1e-12) } else { -dy / pmax(my, 1e-12) };
            q = a.hypot(b);
        }
        let mut g = 1.0;
        if q < 1.0 && q > 1e-12 {
            g = fp[19] / (1.0 + fp[20] * q);
        }
        x = mx + (x - mx) * g;
        y = my + (y - my) * g;
    }
    (x, y)
}

/// One point (qx, qy): where stir_one brings it back from. guess_one, then shape_bend.solve's Newton steps (the
/// slopes measured a hair either way, each step halved while it makes things worse; a step that never helps = the
/// best try kept). -> (x, y, how far stir_one(x, y) still is from the point).
#[inline(always)]
fn home_one(qx: f64, qy: f64, fp: &FP, ip: &IP, steps: i64, eps: f64) -> (f64, f64, f64) {
    let (mut x, mut y) = guess_one(qx, qy, fp, ip);
    let (mut fx, mut fy) = stir_one(x, y, fp, ip);
    let mut err = (fx - qx).hypot(fy - qy);
    for _ in 0..steps {
        if !(err > eps) {
            break;
        }
        let far = x.hypot(y);
        let h = 1e-7 * (if far > 1.0 || far.is_nan() { far } else { 1.0 }); // (np.maximum(1.0, far))
        let (ax, ay) = stir_one(x + h, y, fp, ip);
        let (bx, by) = stir_one(x, y + h, fp, ip);
        let (j11, j21, j12, j22) = ((ax - fx) / h, (ay - fy) / h, (bx - fx) / h, (by - fy) / h);
        let mut det = j11 * j22 - j12 * j21;
        if det.abs() < 1e-14 {
            det = 1e-14;
        }
        let (rx, ry) = (fx - qx, fy - qy);
        let (sx, sy) = (-(j22 * rx - j12 * ry) / det, -(j11 * ry - j21 * rx) / det);
        let mut lam = 1.0;
        let mut moved = false;
        for _ in 0..10 {
            let (nx, ny) = (x + lam * sx, y + lam * sy);
            let (tx, ty) = stir_one(nx, ny, fp, ip);
            let e = (tx - qx).hypot(ty - qy);
            if e < err {
                x = nx;
                y = ny;
                fx = tx;
                fy = ty;
                err = e;
                moved = true;
                break;
            }
            lam *= 0.5;
        }
        if !moved {
            break; // (the same numbers next step: the same ten tries)
        }
    }
    (x, y, err)
}

#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn home_range_inner(qx: &[f64], qy: &[f64], fp: &FP, ip: &IP, steps: i64, eps: f64, ox: &mut [f64], oy: &mut [f64],
                    err: &mut [f64]) {
    for ((((&qx, &qy), ox), oy), err) in qx.iter().zip(qy).zip(ox.iter_mut()).zip(oy.iter_mut()).zip(err.iter_mut()) {
        (*ox, *oy, *err) = home_one(qx, qy, fp, ip, steps, eps);
    }
}

level_builds!(fn home_range(qx: &[f64], qy: &[f64], fp: &FP, ip: &IP, steps: i64, eps: f64, ox: &mut [f64],
                            oy: &mut [f64], err: &mut [f64]) => home_range_inner);

/// fastloops.stir_home: every point's way back (shape_bend.StirBend's guess + Newton steps); many = shared out over
/// the pool's threads (each point on its own: the very same numbers). -> 0.
#[allow(clippy::too_many_arguments)]
pub fn home(qx: &[f64], qy: &[f64], fp: &[f64], ip: &[i64], steps: i64, eps: f64, ox: &mut [f64], oy: &mut [f64],
            err: &mut [f64], many: bool) -> i64 {
    let n = qx.len();
    // (too few numbers or outputs = a panic here, caught: never a wrong read)
    let (fp, ip): (&FP, &IP) = (fp[..32].try_into().unwrap(), ip[..23].try_into().unwrap());
    let (qy, ox, oy, err) = (&qy[..n], &mut ox[..n], &mut oy[..n], &mut err[..n]);
    match crate::pool_for(many, n, 1) {
        None => home_range(qx, qy, fp, ip, steps, eps, ox, oy, err),
        Some(pool) => {
            let chunk = (n / (pool.current_num_threads() * 8)).max(1024);
            pool.install(|| {
                (qx.par_chunks(chunk), qy.par_chunks(chunk), ox.par_chunks_mut(chunk), oy.par_chunks_mut(chunk),
                 err.par_chunks_mut(chunk))
                    .into_par_iter()
                    .for_each(|(xc, yc, oxc, oyc, ec)| home_range(xc, yc, fp, ip, steps, eps, oxc, oyc, ec));
            });
        }
    }
    0
}
