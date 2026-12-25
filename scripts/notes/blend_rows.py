"""Nested Blend worked out exactly on the notes' own key rows (no grid): every ring edge is where the smooth value
crosses its step's line, to the tick.

The smooth value is heat spreading from the centre point to the outline (0 there). The notes only exist on key rows,
so the rows ARE the shape: each stretch of the inside is a strip one key tall, its ends exact (0), a row with no
neighbour above / below is 0 half a row further. Along a row the heat is solved exactly (sums of exponentials);
between rows it flows by the plain neighbour average. Between two "nodes" (where some row's stretch starts or ends)
the same rows are alive, and each run of neighbouring rows has closed-form sine modes; the pieces are joined at the
nodes (value and slope carried on) by one block-tridiagonal solve, kept per outline. The centre point is a point
source on its row(s); the hot disc's level is the heat's mean on a small circle round it.

Evened out like the old grid version (before 2026-11-16): 400 heat levels, each level's average distance from
the centre point (made falling), value = 1 - level / outermost level's; the averages are sums over the exact heat
along the rows (STEP row heights apart), each sample shared between the three nearest levels.

Everything is in the view (a, c) the shape is measured in: (beats b, key p) sits at x = b + a p, y = c p.
"""
import math

import numpy as np

from files.speed import compiled

STEP = 1 / 16  # sample spacing along a row, in row heights
LEVELS = 400
MOST_ROWS = 256  # more keys than this share strips (user 2026-11-16: 512 rows took 7 s and 1.4 GB)

_outlines = {}
_solved = {}
_modes = {}


def clear():
    _outlines.clear()
    _solved.clear()
    _modes.clear()


def sine_modes(m):
    """m rows -> (mode vectors as columns, each mode's decay per row height)"""
    got = _modes.get(m)
    if got is None:
        j = np.arange(1, m + 1) - 0.5
        k = np.arange(1, m + 1)
        q = np.sqrt(2.0 / m) * np.sin(np.pi * np.outer(j, k) / m)
        q[:, -1] *= np.sqrt(0.5)
        got = _modes[m] = (q, 2 * np.sin(k * np.pi / (2 * m)))
    return got


def spd_inverse(s):
    """inverse of a symmetric positive definite matrix via Cholesky (plain inv is several times slower here)"""
    try:
        li = tri_inverse(np.linalg.cholesky(s))
    except np.linalg.LinAlgError:
        return np.linalg.inv(s)
    return li.T @ li


def tri_inverse(low):
    """inverse of a lower triangular matrix, split in halves"""
    n = len(low)
    if n <= 48:
        return np.linalg.inv(low)
    k = n // 2
    a, c = tri_inverse(low[:k, :k]), tri_inverse(low[k:, k:])
    out = np.zeros((n, n))
    out[:k, :k], out[k:, k:] = a, c
    out[k:, :k] = -(c @ low[k:, :k]) @ a
    return out


class Piece:
    """One piece between two nodes: alive rows in runs of neighbours (each run has its own sine modes), with each mode's
    decay (mu) and end weights"""

    def __init__(self, rows, dl, h):
        self.rows, self.n = rows, len(rows)
        cut = np.flatnonzero(np.diff(rows) > 1) + 1
        starts = np.concatenate([[0], cut])
        ends = np.concatenate([cut, [len(rows)]])
        self.runs = list(zip(starts.tolist(), ends.tolist()))
        self.mu = np.concatenate([sine_modes(b - a)[1] for a, b in self.runs]) / h
        z = self.mu * dl
        em = -np.expm1(-2 * z)
        self.wc = self.mu * (2 - em) / em  # slope per mode: from the value at the same end / at the other end
        self.ws = self.mu * 2 * np.exp(-z) / em

    def to_modes(self, v):
        out = np.empty(self.n)
        for a, b in self.runs:
            out[a:b] = sine_modes(b - a)[0].T @ v[a:b]
        return out

    def from_modes(self, c):
        """mode weights (n, or n x columns) -> rows"""
        out = np.empty(c.shape)
        for a, b in self.runs:
            out[a:b] = sine_modes(b - a)[0] @ c[a:b]
        return out

    def dense(self, w):
        """n x n matrix Q diag(w) Q^T, built run by run"""
        out = np.zeros((self.n, self.n))
        for a, b in self.runs:
            q = sine_modes(b - a)[0]
            out[a:b, a:b] = (q * w[a:b]) @ q.T
        return out

    def apply(self, w, v):
        """Q diag(w) Q^T v, without building the matrix"""
        return self.from_modes(self.to_modes(v) * w)


class Outline:
    """inside rows as nodes and pieces, with the block elimination done once"""

    def __init__(self, base, ppq, view):
        a, h = view
        s, e, k = base[:, 0], base[:, 1], base[:, 2]
        self.a, self.ppq = a, ppq
        self.kmin = int(k.min())
        tall = int(k.max()) - self.kmin + 1
        g = self.g = -(-tall // MOST_ROWS)  # keys per strip
        self.h = h * g  # strip height; strip r's middle line at y = h (r + off)
        self.off = (self.kmin + (g - 1) / 2) / g
        n = self.N = -(-tall // g)
        x0 = np.round((s / ppq + a * k) * 1e9) / 1e9  # rounded so equal ends on different rows meet exactly
        x1 = np.round((e / ppq + a * k) * 1e9) / 1e9
        row = (k - self.kmin) // g
        if g > 1:  # strip = its keys' stretches, joined
            order = np.lexsort((x0, row))
            row, x0, x1 = row[order], x0[order], x1[order]
            start = np.r_[True, row[1:] != row[:-1]]
            far = np.empty(len(x1))
            for i in range(len(x1)):
                far[i] = x1[i] if start[i] else max(far[i - 1], x1[i])
            new = start | (x0 > np.r_[-np.inf, far[:-1]])  # a stretch that doesn't touch the ones before it
            x0, x1, row = x0[new], np.maximum.reduceat(x1, np.flatnonzero(new)), row[new]
        self.x0, self.x1, self.row = x0, x1, row
        nodes = self.nodes = np.unique(np.concatenate([x0, x1]))
        pieces = self.E = len(nodes) - 1
        i0, i1 = np.searchsorted(nodes, x0), np.searchsorted(nodes, x1)
        d = np.zeros((n, pieces + 1), np.int32)
        np.add.at(d, (row, i0), 1)
        np.add.at(d, (row, i1), -1)
        alive = self.alive = np.cumsum(d, axis=1)[:, :pieces] > 0
        dl = self.dl = np.diff(nodes)
        self.seg = [Piece(np.flatnonzero(alive[:, j]), dl[j], self.h) if alive[:, j].any() else None
                    for j in range(pieces)]
        # (piece, row): first mode of its run, run length, place in run
        self.mode_at = np.full((pieces, n), -1, np.int64)
        self.run_m = np.ones((pieces, n), np.int64)
        self.run_p = np.zeros((pieces, n), np.int64)
        for j, p in enumerate(self.seg):
            if p is None:
                continue
            for ra, rb in p.runs:
                r = p.rows[ra:rb]
                self.mode_at[j, r], self.run_m[j, r], self.run_p[j, r] = ra, rb - ra, np.arange(rb - ra)
        self.MU = np.zeros((pieces, n))
        for j, p in enumerate(self.seg):
            if p is not None:
                self.MU[j, :p.n] = p.mu
        # unknowns at each node: rows alive on both sides (elsewhere the end is 0)
        empty = np.zeros(0, np.int64)
        self.U = [empty] + [np.flatnonzero(alive[:, i - 1] & alive[:, i]) for i in range(1, pieces)] + [empty]
        self.pa = [empty] * (pieces + 1)  # pa / pb: node i's unknowns' places in piece i - 1 / piece i
        self.pb = [empty] * (pieces + 1)  # pm: node i - 1's unknowns in piece i - 1; Lo_i = -Ks(piece i - 1)[pa, pm]
        self.pm = [empty] * (pieces + 1)
        self.Sinv = [np.zeros((0, 0))] * (pieces + 1)
        self._basis, self.depths, self._spots, self._roomy = {}, {}, None, None  # caches: basis(), depths, spots(),
        # roomy_spots()
        prev = np.zeros((0, 0))
        kept = {}  # a piece's dense Kc / Ks, built once (right piece of one node, left of the next)

        def dense(j):
            got = kept.get(j)
            if got is None:
                kept.clear()
                p = self.seg[j]
                got = kept[j] = (p.dense(p.wc), p.dense(p.ws))
            return got

        for i in range(1, pieces):
            u, um = self.U[i], self.U[i - 1]
            if not len(u):
                prev = self.Sinv[i]
                continue
            left, right = self.seg[i - 1], self.seg[i]
            pa, pb, pm = (np.searchsorted(left.rows, u), np.searchsorted(right.rows, u),
                          np.searchsorted(left.rows, um))
            self.pa[i], self.pb[i], self.pm[i] = pa, pb, pm
            kc_l, ks_l = dense(i - 1)
            dm = kc_l[np.ix_(pa, pa)] + dense(i)[0][np.ix_(pb, pb)]
            if len(um):
                lo = -ks_l[np.ix_(pa, pm)]
                dm = dm - (lo @ prev) @ lo.T
            self.Sinv[i] = prev = spd_inverse(dm)

    def basis(self, j):
        """Piece j's sample spots (t from its start) and each mode's share of its two ends there; same for every centre
        point"""
        got = self._basis.get(j)
        if got is None:
            dl = self.dl[j]
            ns = max(1, int(math.ceil(dl / (STEP * self.h))))
            t = np.linspace(0, dl, ns + 1)[None, :]
            mu = self.seg[j].mu[:, None]
            em = -np.expm1(-2 * mu * dl)
            ws = (np.exp(-mu * t) - np.exp(-mu * (2 * dl - t))) / em
            we = (np.exp(-mu * (dl - t)) - np.exp(-mu * (dl + t))) / em
            got = self._basis[j] = (t, ws, we, dl / ns)
        return got

    def spots(self):
        """every sample spot (x, y, weight with ends halved), in samples()' order"""
        if self._spots is None:
            xs_l, ys_l, ws_l = [], [], []
            for j, p in enumerate(self.seg):
                if p is None:
                    continue
                t, _, _, dx = self.basis(j)
                xs = self.nodes[j] + t[0]
                wt = np.full(len(xs), dx)
                wt[0] *= 0.5
                wt[-1] *= 0.5
                xs_l.append(np.tile(xs, p.n))
                ys_l.append(np.repeat(self.h * (p.rows + self.off), len(xs)))
                ws_l.append(np.tile(wt, p.n))
            self._spots = np.concatenate(xs_l), np.concatenate(ys_l), np.concatenate(ws_l)
        return self._spots

    def lo(self, i, v):
        """Lo_i v: node i - 1's unknowns -> node i's"""
        p = self.seg[i - 1]
        z = np.zeros(p.n)
        z[self.pm[i]] = v
        return -p.apply(p.ws, z)[self.pa[i]]

    def lo_t(self, i, v):
        """Lo_i^T v: node i's unknowns -> node i - 1's"""
        p = self.seg[i - 1]
        z = np.zeros(p.n)
        z[self.pa[i]] = v
        return -p.apply(p.ws, z)[self.pm[i]]


def outline_of(base, ppq, view):
    key = (base.tobytes(), ppq, tuple(view))
    got = _outlines.get(key)
    if got is None:
        if len(_outlines) > 3:
            _outlines.clear()
            _solved.clear()
            _modes.clear()  # row patterns of every height: up to ~45 MB on tall shapes
        got = _outlines[key] = Outline(base, ppq, view)
    return got, key


def place(o, centre, view):
    """centre point in the view and its rows ({row: share}); no live row there: nearest spot inside, half a row in"""
    a, h = view
    cx, cy = centre[0] + a * centre[1], h * centre[1]
    if o.nodes[0] < cx < o.nodes[-1]:
        r = cy / o.h - o.off
        lo = int(math.floor(r))
        f = r - lo
        j = int(np.clip(np.searchsorted(o.nodes, cx, "right") - 1, 0, o.E - 1))
        w = {rr: ww for rr, ww in ((lo, 1 - f), (lo + 1, f)) if 0 <= rr < o.N and o.alive[rr, j] and ww > 0}
        if w:
            total = sum(w.values())
            return cx, cy, {k: v / total for k, v in w.items()}
    roomy = roomy_spots(o)  # nearest spot may be a one-key tip, too tight for the hot disc
    if len(roomy):  # rings collapsed there: nearest spot with room for them instead
        i = int(np.argmin((roomy[:, 0] - cx) ** 2 + (roomy[:, 1] - cy) ** 2))
        x, y = float(roomy[i, 0]), float(roomy[i, 1])
        return x, y, {int(round(y / o.h - o.off)): 1.0}
    yk = o.h * (o.row + o.off)
    m = np.minimum(0.5 * o.h, (o.x1 - o.x0) / 2)
    px = np.clip(cx, o.x0 + m, o.x1 - m)
    i = int(np.argmin((px - cx) ** 2 + (yk - cy) ** 2))
    return float(px[i]), float(yk[i]), {int(o.row[i]): 1.0}


class Solved:
    """heat for one centre point: mode weights at each piece's ends (WS, WE), plus the source's part (j0, q, cx)"""


def solve(o, cx, cy, w):
    s = Solved()
    s.cx, s.cy, s.w = cx, cy, w
    pieces, n = o.E, o.N
    j0 = s.j0 = int(np.clip(np.searchsorted(o.nodes, cx, "right") - 1, 0, pieces - 1))
    sg = o.seg[j0]
    src = np.zeros(sg.n)
    for r, ww in w.items():
        src[np.searchsorted(sg.rows, r)] = ww
    q = sg.to_modes(src)
    mu = sg.mu
    xs, xe = o.nodes[j0], o.nodes[j0 + 1]
    es, ee = np.exp(-mu * (cx - xs)), np.exp(-mu * (xe - cx))
    ups, upe = sg.from_modes(q * es / (2 * mu)), sg.from_modes(q * ee / (2 * mu))  # the source alone, at each end
    dps, dpe = sg.from_modes(q * es / 2), -sg.from_modes(q * ee / 2)
    s.q = np.zeros(n)
    s.q[:sg.n] = q
    f = {}
    if 1 <= j0 <= pieces - 1 and len(o.U[j0]):
        f[j0] = (dps + sg.apply(sg.wc, ups) - sg.apply(sg.ws, upe))[np.searchsorted(sg.rows, o.U[j0])]
    if 1 <= j0 + 1 <= pieces - 1 and len(o.U[j0 + 1]):
        f[j0 + 1] = (-dpe - sg.apply(sg.ws, ups) + sg.apply(sg.wc, upe))[np.searchsorted(sg.rows, o.U[j0 + 1])]
    first = min(f) if f else pieces
    y = [np.zeros(len(u)) for u in o.U]
    for i in range(first, pieces):
        if len(o.U[i]):  # always an array; after a gap no row reaches across
            y[i] = f[i] if i in f else np.zeros(len(o.U[i]))
            if i > first and len(y[i - 1]):
                y[i] = y[i] - o.lo(i, o.Sinv[i - 1] @ y[i - 1])
    sol = [np.zeros(len(u)) for u in o.U]
    for i in range(pieces - 1, 0, -1):
        if not len(o.U[i]):
            continue
        rhs = y[i]
        if i + 1 <= pieces - 1 and len(o.U[i + 1]):
            rhs = rhs - o.lo_t(i + 1, sol[i + 1])
        sol[i] = o.Sinv[i] @ rhs
    at_node = np.zeros((pieces + 1, n))
    for i in range(1, pieces):
        at_node[i, o.U[i]] = sol[i]
    s.WS, s.WE = np.zeros((pieces, n)), np.zeros((pieces, n))
    for j in range(pieces):
        sg = o.seg[j]
        if sg is None:
            continue
        us, ue = at_node[j, sg.rows], at_node[j + 1, sg.rows]
        if j == j0:
            us, ue = us - ups, ue - upe
        s.WS[j, :sg.n] = sg.to_modes(us)
        s.WE[j, :sg.n] = sg.to_modes(ue)
    return s


def heat_at(o, s, ri, xs):
    """heat at (row index, x) spots, exact; 0 where the row isn't inside"""
    out = np.zeros(len(xs))
    if not len(xs):
        return out
    j = np.clip(np.searchsorted(o.nodes, xs, "right") - 1, 0, o.E - 1)
    ok = (xs >= o.nodes[0]) & (xs <= o.nodes[-1]) & (ri >= 0) & (ri < o.N)
    ok[ok] &= o.alive[ri[ok], j[ok]]
    idx = np.flatnonzero(ok)
    fast = compiled("blend_heat")
    if fast is not None and len(idx):  # the same as a compiled loop (files/fastloops.py)
        got = np.empty(len(idx))
        fast.blend_heat(o.nodes, o.dl, o.MU.ravel(), s.WS.ravel(), s.WE.ravel(), o.mode_at.ravel(), o.run_m.ravel(),
                        o.run_p.ravel(), o.N, j[idx].astype(np.int64), ri[idx].astype(np.int64),
                        np.ascontiguousarray(xs[idx], float), int(s.j0), s.q, float(s.cx), got)
        out[idx] = got
        return out
    for lo in range(0, len(idx), 4000):
        ii = idx[lo:lo + 4000]
        jj, rr, x = j[ii], ri[ii], xs[ii]
        m, p, first = o.run_m[jj, rr][:, None], o.run_p[jj, rr][:, None], o.mode_at[jj, rr][:, None]
        k = np.arange(int(m.max()))[None, :]
        use = k < m
        q = np.sqrt(2.0 / m) * np.sin(np.pi * ((p + 0.5) * (k + 1)) / m)  # as sine_modes()
        q = np.where(k == m - 1, q * np.sqrt(0.5), q) * use
        col = np.where(use, first + k, 0)
        mu = np.where(use, o.MU[jj[:, None], col], 1.0)
        t = (x - o.nodes[jj])[:, None]
        dl = o.dl[jj][:, None]
        em = -np.expm1(-2 * mu * dl)
        ws = (np.exp(-mu * t) - np.exp(-mu * (2 * dl - t))) / em
        we = (np.exp(-mu * (dl - t)) - np.exp(-mu * (dl + t))) / em
        u = (q * (s.WS[jj[:, None], col] * ws + s.WE[jj[:, None], col] * we)).sum(1)
        at = jj == s.j0
        if at.any():
            u[at] += (q[at] * (s.q[col[at]] * np.exp(-mu[at] * np.abs(x[at] - s.cx)[:, None]) / (2 * mu[at]))).sum(1)
        out[ii] = u
    return out


def circle_mean(o, s, rho):
    """heat's mean on the circle of radius rho round the centre, at the strips' middle lines"""
    h = o.h
    rr = np.arange(int(math.ceil((s.cy - rho) / h - o.off)), int(math.floor((s.cy + rho) / h - o.off)) + 1)
    rr = rr[np.abs(h * (rr + o.off) - s.cy) <= rho]
    half = np.sqrt(np.maximum(rho ** 2 - (h * (rr + o.off) - s.cy) ** 2, 0))
    ri = np.concatenate([rr, rr])
    xs = np.concatenate([s.cx - half, s.cx + half])
    g = heat_at(o, s, ri, xs)
    ok = (ri >= 0) & (ri < o.N)
    live = np.zeros(len(xs), bool)
    live[ok] = o.alive[ri[ok], np.clip(np.searchsorted(o.nodes, xs[ok], "right") - 1, 0, o.E - 1)] & (
        (xs[ok] > o.nodes[0]) & (xs[ok] < o.nodes[-1]))
    if live.any() and g[live].mean() > 0:
        return float(g[live].mean())

    # disc smaller than the gap between middle lines: read on the source's rows, rho either side
    rows = np.array(sorted(s.w), np.int64)
    side = heat_at(o, s, np.concatenate([rows, rows]), np.concatenate([np.full(len(rows), s.cx - rho),
                                                                       np.full(len(rows), s.cx + rho)]))
    side = side[side > 0]
    return float(side.mean()) if len(side) else float(max(heat_at(o, s, rows, np.full(len(rows), s.cx)).max(),
                                                          1e-300))


def hot_radius(o):
    """hot disc radius: 1/60 of the longer side, between 1.5 strips and 1/12 of the longer side"""
    longer = max(o.nodes[-1] - o.nodes[0], o.h * o.N)
    return min(max(longer / 60, 1.5 * o.h), longer / 12)


def roomy_spots(o):
    """(x, y) spots on the strips' middle lines, a quarter hot_radius apart, with room for twice the hot disc; same for
    every centre point"""
    if o._roomy is None:
        need = 2 * hot_radius(o)
        step = hot_radius(o) / 4
        xs_l, rs_l, own_l = [], [], []
        for x0, x1, r in zip(o.x0.tolist(), o.x1.tolist(), o.row.tolist()):
            n = min(400, int((x1 - x0) // step))
            if n >= 1:
                x = x0 + (np.arange(n) + 0.5) * (x1 - x0) / n
                xs_l.append(x)
                rs_l.append(np.full(n, r))
                own_l.append(np.minimum(x - x0, x1 - x))
        if not xs_l:
            o._roomy = np.zeros((0, 2))
            return o._roomy
        xs, rs, own = np.concatenate(xs_l), np.concatenate(rs_l), np.concatenate(own_l)
        j = np.clip(np.searchsorted(o.nodes, xs, "right") - 1, 0, o.E - 1)
        up, down = np.zeros((o.N, o.E)), np.zeros((o.N, o.E))  # live strips above / below in a run, per piece
        for r in range(o.N - 2, -1, -1):
            up[r] = np.where(o.alive[r + 1], up[r + 1] + 1, 0)
        for r in range(1, o.N):
            down[r] = np.where(o.alive[r - 1], down[r - 1] + 1, 0)
        room = np.minimum(own, o.h * (np.minimum(up[rs, j], down[rs, j]) + 0.5))
        keep = room >= need
        o._roomy = np.column_stack([xs[keep], o.h * (rs[keep] + o.off)])
    return o._roomy


def wall_distance(o, cx, cy):
    """distance from (cx, cy) to the nearest wall of the inside"""
    ends = np.concatenate([o.x0, o.x1])
    ys = np.tile(o.h * (o.row + o.off), 2)
    near = float(np.hypot(ends - cx, ys - cy).min())
    alive = np.zeros(o.N, bool)
    alive[o.row[(o.x0 <= cx) & (cx <= o.x1)]] = True
    r = (cy / o.h) - o.off
    lo, hi = int(math.floor(r)), int(math.ceil(r))
    if 0 <= lo < o.N and alive[lo] and 0 <= hi < o.N and alive[hi]:
        up = hi
        while up + 1 < o.N and alive[up + 1]:
            up += 1
        down = lo
        while down - 1 >= 0 and alive[down - 1]:
            down -= 1
        near = min(near, o.h * (up + 0.5 + o.off) - cy, cy - o.h * (down - 0.5 + o.off))
    else:  # between a live and a dead strip: the wall is here
        near = min(near, o.h / 2)
    return max(near, 1e-12)


def samples(o, s):
    """heat on every alive row at each sample spot: per piece (piece, xs, rows, heat[row, x], spacing)"""
    out = []
    for j in range(o.E):
        sg = o.seg[j]
        if sg is None:
            continue
        t, ws, we, dx = o.basis(j)
        m = sg.n
        wh = s.WS[j, :m, None] * ws + s.WE[j, :m, None] * we
        if j == s.j0:
            mu = sg.mu[:, None]
            wh = wh + (s.q[:m, None] * np.exp(-mu * np.abs(o.nodes[j] + t - s.cx)) / (2 * mu))
        out.append((j, o.nodes[j] + t[0], sg.rows, sg.from_modes(wh), dx))
    return out


def solved(base, ppq, centre, view):
    """evened-out Solved heat for this inside and centre point; remembered"""
    o, okey = outline_of(base, ppq, view)
    cx0, cy0 = centre[0] + view[0] * centre[1], view[1] * centre[1]
    key = (okey, round(cx0, 9), round(cy0, 9))
    got = _solved.get(key)
    if got is not None:
        return got
    if len(_solved) > 6:
        _solved.clear()
    cx, cy, w = place(o, centre, view)
    s = solve(o, cx, cy, w)
    s.o = o
    # never past half the distance to the nearest wall, nor 1/12 of the longer side (2026-11-16: thin tips made most of
    # it "middle")
    s.hot = circle_mean(o, s, min(hot_radius(o), wall_distance(o, cx, cy) / 2))
    s.sm = samples(o, s)
    u = np.concatenate([(g / s.hot).ravel() for j, xs, rows, g, dx in s.sm])
    sx, sy, wgt = o.spots()
    r = np.hypot(sx - cx, sy - cy)
    free = u < 1
    pos = u[free] * LEVELS - 0.5  # each sample shared between the three nearest levels (a smooth histogram)
    d = pos - np.round(pos)
    wf, rf = wgt[free], (wgt * r)[free]
    sums, count = np.zeros(LEVELS + 2), np.zeros(LEVELS + 2)
    for off, kw in ((-1, 0.5 * (0.5 - d) ** 2), (0, 0.75 - d ** 2), (1, 0.5 * (0.5 + d) ** 2)):
        idx = np.clip(np.round(pos).astype(np.int64) + off, 0, LEVELS - 1)
        sums += np.bincount(idx, rf * kw, LEVELS + 2)
        count += np.bincount(idx, wf * kw, LEVELS + 2)
    sums, count = sums[:LEVELS], count[:LEVELS]
    level = np.where(count > 0, sums / np.maximum(count, 1e-300), np.inf)
    level = np.minimum.accumulate(level)
    level[~np.isfinite(level)] = 0.0
    edge = level[0] if level[0] > 0 else max(float(level.max()), 1e-9)
    s.u_at = np.concatenate([(np.arange(LEVELS) + 0.5) / LEVELS, [1.0]])
    s.v_at = np.concatenate([1 - np.minimum(level, edge) / edge, [1.0]])
    _solved[key] = s
    return s


def value_of_heat(s, u):
    """evened-out value of heat u (share of the hot disc's heat)"""
    return np.where(u >= 1, 1.0, np.interp(u, s.u_at, s.v_at))


def heat_for(s, v):
    """heat (share of the hot disc's) where the evened-out value reaches v"""
    if v <= 0:
        return 0.0
    i = int(np.searchsorted(s.v_at, v, "left"))
    if i >= len(s.v_at):
        return 1.0
    if i == 0:
        return float(s.u_at[0])
    v0, v1 = s.v_at[i - 1], s.v_at[i]
    f = (v - v0) / (v1 - v0) if v1 > v0 else 1.0
    return float(s.u_at[i - 1] + f * (s.u_at[i] - s.u_at[i - 1]))


def roots(fn, x0, x1, ppq):
    """root of fn(which, x) in each bracket [x0, x1] (which = bracket numbers; the signs at the ends must differ):
    regula falsi (Illinois); stops at < 1e-7 tick (a last-digit difference between compiled and NumPy loops can't move a
    tick)"""
    every = np.arange(len(x0))
    f0, f1 = fn(every, x0), fn(every, x1)
    tol = 1e-7 / ppq
    x0, x1 = x0.copy(), x1.copy()
    xm = (x0 + x1) / 2
    act = np.arange(len(x0))
    side = np.zeros(len(x0), np.int8)
    for it in range(60):
        a0, a1, g0, g1 = x0[act], x1[act], f0[act], f1[act]
        den = g1 - g0
        den = np.where(den == 0, 1e-300, den)
        x = np.clip((a0 * g1 - a1 * g0) / den, np.minimum(a0, a1), np.maximum(a0, a1))
        if it % 8 == 7:
            x = (a0 + a1) / 2
        fx = fn(act, x)
        left = np.sign(fx) == np.sign(g0)  # the spot lies right of x: x replaces x0
        sd = side[act]
        n0, n1 = np.where(left, x, a0), np.where(left, a1, x)
        m0 = np.where(left, fx, np.where(sd == -1, g0 / 2, g0))
        m1 = np.where(left, np.where(sd == 1, g1 / 2, g1), fx)
        side[act] = np.where(left, 1, -1)
        x0[act], x1[act], f0[act], f1[act] = n0, n1, m0, m1
        moved = np.abs(x - xm[act])
        xm[act] = x
        done = ((moved < tol) & (it > 0)) | (np.abs(n1 - n0) < tol)
        act = act[~done]
        if not len(act):
            break
    return xm


def seg_dist(seg, px, py):
    """spots, segments -> distance from each spot to its nearest segment."""
    out = np.empty(len(px))
    ax, ay, bx, by = (seg[:, i][None, :] for i in range(4))
    dx, dy = bx - ax, by - ay
    ll = np.maximum(dx * dx + dy * dy, 1e-18)
    for lo in range(0, len(px), 256):
        x, y = px[lo:lo + 256, None], py[lo:lo + 256, None]
        t = np.clip(((x - ax) * dx + (y - ay) * dy) / ll, 0, 1)
        out[lo:lo + 256] = np.sqrt(((x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2).min(axis=1))
    return out


class Mixed:
    """mix slider part: blend of outline depth and evened heat."""

    def __init__(self, s, mix, seg, deepest):
        self.s, self.mix, self.seg, self.deepest = s, mix, seg, deepest

    def value(self, ri, xs, depth):
        heat = heat_at(self.s.o, self.s, ri, xs) / self.s.hot
        return (1 - self.mix) * depth / self.deepest + self.mix * value_of_heat(self.s, heat)

    def sampled(self):
        """value at each sample of s.sm: one array per piece (rows x samples)."""
        from notes.shrink import distances
        o, s = self.s.o, self.s
        key = (self.seg.tobytes(), self.deepest)
        depth = o.depths.get(key)  # distances ignore the centre point: cached per outline.
        if depth is None:
            o.depths.clear()
            depth = o.depths[key] = [distances(self.seg, xs, o.h * (rows + o.off), 1.5 * self.deepest + o.h)
                                     for j, xs, rows, g, _ in s.sm]
        return [(1 - self.mix) * d / self.deepest + self.mix * value_of_heat(s, g / s.hot)
                for d, (j, xs, rows, g, _) in zip(depth, s.sm)]

    def crossing(self, row, x0, x1, line):
        """function for roots: value minus its line, per bracket; measures only nearby segments."""
        o = self.s.o
        y = o.h * (row + o.off)
        mx = (x0 + x1) / 2
        seg = self.seg
        from notes.shrink import _could_be_nearest
        numbered = np.column_stack([seg, np.arange(len(seg))])  # keeps each segment's index through the filter.
        # brackets grouped in small squares, each checking only nearby edges (0.4 s without, on a patterned outline).
        size = max(float(np.ptp(mx)), float(np.ptp(y)), 1e-9) / 12
        cell = np.floor((mx - mx.min()) / size).astype(np.int64) * 100000 + np.floor((y - y.min()) / size).astype(
            np.int64)
        order = np.argsort(cell, kind="stable")
        cuts = np.flatnonzero(np.diff(cell[order])) + 1
        pb, ps = [], []
        for group in np.split(order, cuts):
            for lo in range(0, len(group), 256):
                idx = group[lo:lo + 256]
                near_seg = _could_be_nearest(numbered, float(x0[idx].min()), float(x1[idx].max()),
                                             float(y[idx].min()), float(y[idx].max()))
                ax, ay, bx, by = (near_seg[:, i][None, :] for i in range(4))
                dx, dy = bx - ax, by - ay
                ll = np.maximum(dx * dx + dy * dy, 1e-18)
                x, yy = mx[idx, None], y[idx, None]
                t = np.clip(((x - ax) * dx + (yy - ay) * dy) / ll, 0, 1)
                d = np.sqrt((x - ax - t * dx) ** 2 + (yy - ay - t * dy) ** 2)
                near = d <= d.min(axis=1, keepdims=True) + (x1 - x0)[idx, None] + 1e-12
                b, k = np.nonzero(near)
                pb.append(idx[b])
                ps.append(near_seg[k, 4].astype(np.int64))
        pair_b, pair_s = np.concatenate(pb), np.concatenate(ps)
        by_bracket = np.argsort(pair_b, kind="stable")
        pair_b, pair_s = pair_b[by_bracket], pair_s[by_bracket]

        def fn(which, x):
            pick = np.zeros(len(mx), np.int64) - 1
            pick[which] = np.arange(len(which))
            on = pick[pair_b] >= 0
            b, k = pick[pair_b[on]], pair_s[on]
            px, py = x[b], y[which][b]
            s4 = seg[k]
            ex, ey = s4[:, 2] - s4[:, 0], s4[:, 3] - s4[:, 1]
            t = np.clip(((px - s4[:, 0]) * ex + (py - s4[:, 1]) * ey) / np.maximum(ex * ex + ey * ey, 1e-18), 0, 1)
            d = np.sqrt((px - s4[:, 0] - t * ex) ** 2 + (py - s4[:, 1] - t * ey) ** 2)
            depth = np.full(len(which), np.inf)
            np.minimum.at(depth, b, d)
            return self.value(row[which], x, depth) - line[which]
        return fn


def _blend_steps(sizes, ppq, base, centre, view, merged_rows, mix=1.0, seg=None, deepest=None):
    """each step's (start, end, key) stretches, the inside first."""
    base = np.asarray(base, np.int64).reshape(-1, 3)
    if not len(base):
        return [base]
    s = solved(base, ppq, centre, view)
    o = s.o
    a = view[0]
    lines = [1 - sz for sz in sizes[1:]]
    mixed = Mixed(s, mix, seg, deepest) if mix < 1 else None
    if mixed:
        want = np.array(lines)
        sampled = mixed.sampled()
    else:  # no mix: value rises with heat, so brackets use the heat level (exact, cheaper).
        want = np.array([heat_for(s, t) for t in lines]) * s.hot
        sampled = [g for _, _, _, g, _ in s.sm]
    rows_l, x0_l, x1_l, which_l, up_l = [], [], [], [], []
    real = np.array([ti for ti, t in enumerate(lines) if t > 0], np.int64)
    for (j, xs, rows, _, _), g in zip(s.sm, sampled):  # brackets: neighbouring samples on opposite sides of a line; all
    # lines at once.
        if not len(real):
            break
        on = g[None] >= want[real][:, None, None]
        wi, rr, ii = np.nonzero(on[:, :, 1:] != on[:, :, :-1])
        if len(rr):
            rows_l.append(rows[rr])
            x0_l.append(xs[ii])
            x1_l.append(xs[ii + 1])
            which_l.append(real[wi])
            up_l.append(on[wi, rr, ii + 1])
    steps = [base]
    if not rows_l:
        return steps + [base if t <= 0 else np.zeros((0, 3), np.int64) for t in lines]
    row, x0, x1 = np.concatenate(rows_l), np.concatenate(x0_l), np.concatenate(x1_l)
    which, up = np.concatenate(which_l), np.concatenate(up_l)
    target = want[which]
    if mixed:
        fn = mixed.crossing(row, x0, x1, target)
    else:
        def fn(idx, x):
            return heat_at(o, s, row[idx], x) - target[idx]
    xr = roots(fn, x0, x1, ppq)
    order = np.lexsort((xr, row, which))
    row, xr, which, up = row[order], xr[order], which[order], up[order]
    for ti, t in enumerate(lines):
        if t <= 0:
            steps.append(base)
            continue
        m = which == ti
        rr, xx, uu = row[m], xr[m], up[m]
        i = np.flatnonzero(uu[:-1] & ~uu[1:] & (rr[:-1] == rr[1:]))
        xa, xb, strip = xx[i], xx[i + 1], rr[i]
        if o.g > 1:  # each strip for every key, then cut to that key's own inside.
            xa, xb = np.repeat(xa, o.g), np.repeat(xb, o.g)
            key = np.repeat(o.kmin + o.g * strip, o.g) + np.tile(np.arange(o.g), len(strip))
        else:
            key = strip + o.kmin
        st = np.floor((xa - a * key) * ppq + 0.5).astype(np.int64)
        en = np.floor((xb - a * key) * ppq + 0.5).astype(np.int64)
        keep = en > st
        got = np.column_stack([st[keep], en[keep], key[keep]])
        if o.g > 1 and len(got):
            from notes.custom import cut_out
            got = cut_out(got, cut_out(got, base))
        steps.append(merged_rows(got) if len(got) else np.zeros((0, 3), np.int64))
    return steps


def _values(base, ppq, centre, view, beats, keys, mix=1.0, seg=None, deepest=None):
    """value at (beats, key) spots; checks and tests only."""
    s = solved(np.asarray(base, np.int64).reshape(-1, 3), ppq, centre, view)
    keys = np.asarray(keys)
    xs = np.asarray(beats, float) + view[0] * keys
    ri = (np.round(keys).astype(np.int64) - s.o.kmin) // s.o.g
    if mix < 1:
        return Mixed(s, mix, seg, deepest).value(ri, xs, seg_dist(seg, xs, view[1] * keys))
    return value_of_heat(s, heat_at(s.o, s, ri, xs) / s.hot)


def _moved(base, ppq, centre, view, seg):
    """measure from the inside's first tick and lowest key -> (base, centre, seg) + the shift."""
    s0, k0 = int(base[:, 0].min()), int(base[:, 2].min())
    rel = base - np.array([s0, s0, k0], np.int64)
    centre = (centre[0] - s0 / ppq, centre[1] - k0)
    if seg is not None:
        dx, dy = s0 / ppq + view[0] * k0, view[1] * k0
        seg = seg - np.array([dx, dy, dx, dy])
    return rel, centre, seg, s0, k0


def blend_steps(sizes, ppq, base, centre, view, merged_rows, mix=1.0, seg=None, deepest=None):
    """each step's (start, end, key) stretches, the inside first; mix < 1 blends in the depth (seg, deepest)."""
    base = np.asarray(base, np.int64).reshape(-1, 3)
    if not len(base):
        return [base]
    rel, centre, seg, s0, k0 = _moved(base, ppq, centre, view, seg)
    shift = np.array([s0, s0, k0], np.int64)
    return [st + shift if len(st) else st
            for st in _blend_steps(sizes, ppq, rel, centre, view, merged_rows, mix, seg, deepest)]


def values(base, ppq, centre, view, beats, keys, mix=1.0, seg=None, deepest=None):
    """value at (beats, key) spots, for the unshifted inside."""
    base = np.asarray(base, np.int64).reshape(-1, 3)
    rel, centre, seg, s0, k0 = _moved(base, ppq, centre, view, seg)
    return _values(rel, ppq, centre, view, np.asarray(beats, float) - s0 / ppq, np.asarray(keys) - k0, mix, seg,
                   deepest)
