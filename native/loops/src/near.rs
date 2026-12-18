//! Slice / Lasso's nearest stretch of a line (notes/cut_share.py _nearest_grid): fastloops' near_grid. The ring by
//! ring search round each point's cell, with the very same sums as the NumPy code (no fused multiply-add, hypot), so
//! the same stretch and spot come out; ties: the earlier stretch. Points don't depend on each other: shared out.
use rayon::prelude::*;

struct Grid<'a> {
    p: &'a [f64],
    ab: &'a [f64],
    l: &'a [f64],
    key: &'a [i64],
    seg: &'a [i64],
    g: i64,
    w: i64,
    cell: f64,
}

impl Grid<'_> {
    /// One point (qx, qy) in cell (cx0, cy0) -> (best stretch, its spot f); none = (number of stretches, 0).
    #[inline(always)]
    fn one(&self, qx: f64, qy: f64, cx0: i64, cy0: i64) -> (i64, f64) {
        let n = self.l.len() as i64;
        let (mut bd, mut bi, mut bf) = (f64::INFINITY, n, 0.0f64);
        let mut r = 0i64;
        loop {
            for dx in -r..=r {
                let cx = cx0 + dx;
                if cx < 0 || cx > self.g + 1 {
                    continue;
                }
                let edge = dx == -r || dx == r;
                let mut dy = -r;
                while dy <= r {
                    let cy = cy0 + dy;
                    if cy >= 0 && cy <= self.g + 1 {
                        let want = cx * self.w + cy;
                        let s = self.key.partition_point(|&k| k < want);
                        let mut j = s;
                        while j < self.key.len() && self.key[j] == want {
                            let sg = self.seg[j];
                            let i = sg as usize;
                            let (px, py, ax, ay, ll) = (self.p[2 * i], self.p[2 * i + 1], self.ab[2 * i],
                                                        self.ab[2 * i + 1], self.l[i]);
                            let f = if ll > 0.0 {
                                let t = ((qx - px) * ax + (qy - py) * ay) / ll;
                                t.max(0.0).min(1.0)
                            } else {
                                0.0
                            };
                            let d = (px + f * ax - qx).hypot(py + f * ay - qy);
                            if d < bd || (d == bd && sg < bi) {
                                bd = d;
                                bi = sg;
                                bf = f;
                            }
                            j += 1;
                        }
                    }
                    dy += if edge || dy == r { 1 } else { 2 * r }; // (inside rows: only the ring's two ends)
                }
            }
            // (done: nothing outside the cells looked at can be nearer; past the grid: all looked at)
            if bd < r as f64 * self.cell || r > self.g + 2 {
                return (bi, bf);
            }
            r += 1;
        }
    }
}

/// fastloops.near_grid: stretches (start p, step ab, squared length l; flat x, y pairs), their cells' keys sorted
/// (key, then stretch) with the stretch of each, the points q (flat pairs) and their cells qc -> each point's best
/// stretch into best_i and its spot into best_f. Sizes that don't fit = FAILED.
#[allow(clippy::too_many_arguments)]
pub fn near_grid(p: &[f64], ab: &[f64], l: &[f64], key: &[i64], seg: &[i64], q: &[f64], qc: &[i64], g: i64,
                 w: i64, cell: f64, best_i: &mut [i64], best_f: &mut [f64]) -> i64 {
    let (n, m, nq) = (l.len(), key.len(), best_i.len());
    if p.len() < 2 * n || ab.len() < 2 * n || seg.len() < m || q.len() < 2 * nq || qc.len() < 2 * nq
        || best_f.len() < nq || seg.iter().any(|&s| s < 0 || s as usize >= n)
    {
        return crate::FAILED;
    }
    let grid = Grid { p, ab, l, key, seg, g, w, cell };
    let best_f = &mut best_f[..nq];
    match crate::pool_for(true, nq, 1) {
        None => points(&grid, q, qc, 0, best_i, best_f),
        Some(pool) => {
            let chunk = (nq / (pool.current_num_threads() * 8)).max(64);
            pool.install(|| {
                best_i.par_chunks_mut(chunk).zip(best_f.par_chunks_mut(chunk)).enumerate()
                    .for_each(|(c, (bi, bf))| points(&grid, q, qc, c * chunk, bi, bf))
            });
        }
    }
    nq as i64
}

/// Points start.. (as many as bi holds) into bi / bf.
#[inline(always)]
fn points_inner(grid: &Grid<'_>, q: &[f64], qc: &[i64], start: usize, bi: &mut [i64], bf: &mut [f64]) {
    for (j, (i, f)) in bi.iter_mut().zip(bf.iter_mut()).enumerate() {
        let k = start + j;
        (*i, *f) = grid.one(q[2 * k], q[2 * k + 1], qc[2 * k], qc[2 * k + 1]);
    }
}
level_builds!(fn points(grid: &Grid<'_>, q: &[f64], qc: &[i64], start: usize, bi: &mut [i64], bf: &mut [f64])
              => points_inner);
