"""The Hz bass window's Sketch tool (S; user, 2026-10-28): a note drawn and shaped as a pitch line by hand, its
points and pieces dragged, a wobble on a piece. Everything it makes is the note's own bend line (tone["bend"], see
hz_bend.py), so the Bend tool, Copy / Paste bend and presets go on working with it. Points and curve squares
work like the Bend tool's (hz_bend.BEND_TOOLS), but a press on a note's line only picks the note: a DOUBLE-click
there adds a point (sketch_double); a point goes by its right-click menu (Delete point). On empty space a press starts a new note there (grid; Shift free) and the
drag sets its end (hz_mouse's "new" drag, sketch_new_to); Ctrl+drag = a Select box.

While it's on, each note shows as a thick line where it's heard (its tune and bend; not the Pitch line / vibrato,
those are the red line's), with a dot at its start and end, a small ">" after its end and, when it bends, a faint
dashed line at its own key."""

import copy
import math
import random
import tkinter as tk

import numpy as np

from files.lang import tr, trn
from notes.hzbass import (NOTE_BEND_MOST, ON_POINT, SLIDE_BEND, WOBBLE_RATE, WOBBLE_RATE_MOST, WOBBLE_SHAPES, bend_of,
                          WOBBLE_SEED_STEP, bend_part, bends, bent_part, clean_speed, depth_at, depth_most, depth_pts,
                          fit_speed, fit_wobbles, line_at, pitch, run_copy, set_depth, speed_mean, split_wobbles, wave_end,
                          wave_start, waves_spot, wobble_keys, wobble_part, bez_piece, handles, piece_curved, side_handles,
                          split_bez, with_handles, WAVE_DRAWN)
from roll.roll_shared import ALT, CTRL, SHIFT, note_name
from window import look
from window.widgets import long_line, popup_menu
from window.hz_bend import BEND, LINE_NEAR, NEAR, follow_wobble, set_curve, tidy_bend

SKETCH_WIDE = 0.6  # share of a key's row (drawn between SKETCH_THIN and SKETCH_THICK px)
SKETCH_THIN, SKETCH_THICK = 3, 9
END_GAP = 10  # px: the '>' sits this far past a note's end
HOLD_MS = 300  # ms: a press held still this long grabs the whole note
TOP_KEY = 127  # highest key a dragged note can reach; keys go 0..127, one past is gone
# Alt+drag curves a piece; Ctrl+Shift+drag too (many Linux desktops use Alt+drag to move windows)
# untested on Linux; the tip says so
CURVE_KEYS = CTRL | SHIFT
WOBBLE_LIFT = 12  # px: depth line's height above the piece's top, at depth 0
WOBBLE_STEP = 0.1  # keys: depth step (Shift: 0.01)
SPEED_POST = 12  # px: the speed post's height above the depth line
SPEED_DOUBLE = 60  # px: dragged this far right = twice as fast (left: half)
PHASE_STEP = 0.125  # waves per Phase click: 1/8 (user 2026-11-13)
# depth shapes: [[share of run, share of deepest depth(, curve)], ...]; Decay falls fast first, Swell grows slowly first
# (user 2026-11-13: small buttons above the wobble; the plugin's five)
DEPTH_PRESETS = {"full": [[0.0, 1.0], [1.0, 1.0]], "fade_in": [[0.0, 0.0], [1.0, 1.0]],
                 "decay": [[0.0, 1.0, 0.6], [1.0, 0.0]], "triangle": [[0.0, 0.0], [0.5, 1.0], [1.0, 0.0]],
                 "swell": [[0.0, 0.0, -0.6], [1.0, 1.0]]}
PRESET_SIZE, PRESET_GAP = 13, 3  # px: preset button size and gap
DEPTH_SAMPLES = 17  # points drawn along a curved depth piece
DEPTH_CURVE_PX = 40  # px: Alt-drag this far on a depth piece = full curve
DEPTH_CURVE_STICK = 0.05  # nearer straight than this snaps to straight (Shift: free)
SPEED_STRIP_H = 30  # px: strip height; top = full speed, bottom = stopped
SPEED_STEP = 0.05  # speed point step, share of full speed (Shift: 0.01)
LOCK_SIZE, LOCK_GAP = 10, 4  # px: lock size and gap from the strip's end
EVEN_SPEED = [[0.0, 1.0], [1.0, 1.0]]  # full speed all along, when a wobble has no speed line
POST_DROP = 9  # px: end post dot's drop below the depth-0 line
POST_ROOM = 12  # px: the speed post steps this far aside from a depth point it would sit on (user 2026-11-13)
BANK_IN_MENU = 30  # drawn waves listed in the wobble menu, newest first


def curve_to(pts, j, bend, shift):
    """Bends piece j of pts in place; a near-zero bend goes straight unless shift is held."""
    a, b = pts[j], pts[j + 1]
    del a[2:]
    if abs(b[1] - a[1]) > 1e-9 and (abs(bend) > DEPTH_CURVE_STICK or shift):
        a.append(round(min(SLIDE_BEND, max(-SLIDE_BEND, bend)), 4))


def split_curve(bend, t):
    """Splits a curved piece at t (0..1): (first bend, second bend, split height 0..1), or None when flat there. Each
    bend is the nearest single curve (a power curve's cut is not exact)."""
    g = float(bent_part(np.array([t]), np.array([bend]))[0])
    if not 1e-6 < g < 1 - 1e-6:
        return None
    s = np.linspace(0.0, 1.0, 33)
    first = bent_part(t * s, np.full(s.shape, bend)) / g
    second = (bent_part(t + (1.0 - t) * s, np.full(s.shape, bend)) - g) / (1.0 - g)
    return nearest_bend(first, s), nearest_bend(second, s), g


def run_points(pts, u0, u1):
    """(j0, j1) of the points at u0 and u1 (the last at u0, the first at u1), or None."""
    j0 = max((j for j, p in enumerate(pts) if abs(p[0] - u0) < ON_POINT), default=None)
    j1 = min((j for j, p in enumerate(pts) if abs(p[0] - u1) < ON_POINT), default=None)
    if j0 is None or j1 is None or j1 <= j0 or pts[j1][0] - pts[j0][0] <= ON_POINT:
        return None
    return j0, j1


def put_point(pts, u):
    """Copy of pts with a point put at u (0..1) on the line; returns (points, its index)."""
    pts = [list(p) for p in pts]
    j = min(len(pts) - 1, max(1, sum(p[0] <= u for p in pts)))
    return pts, put_at(pts, j, u, 4)


def put_at(pts, j, u, places=4):
    """Puts a point at u between pts j - 1 and j, in place; returns j."""
    a, b = pts[j - 1], pts[j]
    if b[0] > a[0] and bez_piece(a, b):
        a_h, mid, m_h, b_h = split_bez(a, b, u)
        pts[j - 1], pts[j] = with_handles(a, a_h), with_handles(b, b_h)
        pts.insert(j, with_handles([round(u, 9), round(mid[1], places)], m_h))
        return j
    curves = (split_curve(bend_of(a), (u - a[0]) / (b[0] - a[0]))
              if bend_of(a) and a[1] != b[1] and b[0] > a[0] else None)
    if curves:
        h = handles(a)
        pts[j - 1] = a = with_handles(a[:2] + ([curves[0]] if curves[0] else []), h)
        pts.insert(j, [round(u, 9), round(a[1] + (b[1] - a[1]) * curves[2], places)] +
                   ([curves[1]] if curves[1] else []))
    else:
        pts.insert(j, [round(u, 9), round(float(line_at(pts, u)), places)])
    return j


def nearest_bend(want, s):
    """The single curve (-SLIDE_BEND..SLIDE_BEND) whose shape over s is nearest want."""
    return nearest_bends(np.asarray(want, float)[None, :], s)[0]


def nearest_bends(wants, s):
    """nearest_bend for each row of wants, all at once."""
    bs = np.linspace(-SLIDE_BEND, SLIDE_BEND, 381)
    shapes = bent_part(s[None, :], bs[:, None])
    wants = np.asarray(wants, float)
    best = np.zeros(len(wants), int)
    for c0 in range(0, len(wants), 1024):  # in chunks: one row at a time took seconds on a dense drawn wave
        best[c0:c0 + 1024] = ((wants[c0:c0 + 1024, None, :] - shapes[None]) ** 2).sum(2).argmin(1)
    lo, hi = bs[np.maximum(0, best - 1)], bs[np.minimum(len(bs) - 1, best + 1)]
    for _ in range(30):  # golden-section search between the two neighbours
        m1, m2 = hi - (hi - lo) * 0.618, lo + (hi - lo) * 0.618
        e1 = ((bent_part(s[None, :], m1[:, None]) - wants) ** 2).sum(1)
        e2 = ((bent_part(s[None, :], m2[:, None]) - wants) ** 2).sum(1)
        lo, hi = np.where(e1 < e2, lo, m1), np.where(e1 < e2, m2, hi)
    return [0.0 if abs(b) < 1e-3 else b for b in (round(float(b), 4) for b in (lo + hi) / 2)]


def put_run(n, at, run):
    """Puts run into note n's wobbles in place, replacing each wobble that overlaps it."""
    a, b = at
    n["wobble"] = sorted([w for w in n.get("wobble") or () if not (w["at"][0] < b - ON_POINT and w["at"][1] > a + ON_POINT)]
                         + [run], key=lambda w: w["at"])


BAKE_GAP = 1e-10  # bake_wobble: a jump's two sides read this far (note parts) either side of it
BAKE_THIN = 0.005  # share of depth: a drawn wave's point goes when one curve stays this near
BAKE_THIN_LEAST = 2e-4  # keys: floor for that tolerance (baked values round to 4 places)


def through(u, v):
    """Bends through v (0..1 up) at u (0..1 along): b > 0 = early bulge, b < 0 = late; held to +-SLIDE_BEND."""
    v = np.clip(np.asarray(v, float), 1e-9, 1.0 - 1e-9)
    with np.errstate(divide="ignore", invalid="ignore"):
        m = np.where(v > u, 1.0 - 0.5 ** (np.log(1.0 - v) / np.log(1.0 - u)), 0.5 ** (np.log(v) / np.log(u)))
    b = np.clip(np.nan_to_num(2.0 * m - 1.0), -SLIDE_BEND, SLIDE_BEND)
    return np.where(np.abs(b) < 1e-3, 0.0, b)


def thin_baked(out, f, tol, keep):
    """Drops points of out that one curve keeps within tol keys of f; never ends, jump pairs or keep spots."""
    keep = {round(u, 9) for u in keep}
    s = np.linspace(0.0, 1.0, 17)
    while len(out) >= 3:
        pick, last = [], -2
        for k in range(1, len(out) - 1):
            a, p, b = out[k - 1], out[k], out[k + 1]
            if (k > last + 1 and p[0] - a[0] > 1e-12 and b[0] - p[0] > 1e-12 and round(p[0], 9) not in keep
                    and len(a) <= 3 and len(p) <= 3):
                pick.append(k)
                last = k
        if not pick:
            break
        ua = np.array([out[k - 1][0] for k in pick])
        va = np.array([out[k - 1][1] for k in pick])
        ub = np.array([out[k + 1][0] for k in pick])
        vb = np.array([out[k + 1][1] for k in pick])
        want = f((ua[:, None] + (ub - ua)[:, None] * s[None, :]).ravel()).reshape(len(pick), -1)
        dv = vb - va
        flat = np.abs(dv) <= 1e-6
        share = (want - va[:, None]) / np.where(flat, 1.0, dv)[:, None]
        # tries curves through the sound at a quarter, middle and three quarters; keeps the nearest
        best, err = np.zeros(len(pick)), np.full(len(pick), np.inf)
        for i in (len(s) // 4, len(s) // 2, 3 * len(s) // 4):
            curves = np.round(through(s[i], share[:, i]), 4)
            curves[flat] = 0.0
            made = va[:, None] + dv[:, None] * bent_part(s[None, :], curves[:, None])
            e = np.abs(made - want).max(1)
            better = e < err
            best[better], err[better] = curves[better], e[better]
        curves = best
        fits = err <= tol
        if not fits.any():
            break
        for k, c, ok in reversed(list(zip(pick, curves.tolist(), fits.tolist()))):
            if ok:
                a = out[k - 1]
                del a[2:]
                if c:
                    a.append(c)
                del out[k]
    return out


def bake_wobble(n, run):
    """Returns note n's bend points with run baked in (a jump where the wave doesn't return to its line)."""
    pts = [list(p) for p in n.get("bend") or ([0.0, 0.0], [1.0, 0.0])]
    u0, u1 = run["at"]
    j, j1 = run_points(pts, u0, u1)
    span, rate, phase = n["len"], run["rate"], wave_start(run)

    def f(u):  # line + wave as heard; u is an array, all at once (a loop froze Bake)
        u = np.asarray(u, float)
        return line_at(pts, u) + wobble_keys([run], u, span)
    # sloped or speed lines bend a quarter wave out of one curve's reach: eighth waves, 1-3 % of depth off
    sloped = (any(abs(p[1] - pts[j][1]) > 1e-9 or piece_curved(pts, k) for k, p in enumerate(pts[j:j1], j))
              or abs(pts[j1][1] - pts[j][1]) > 1e-9)
    q = (2 if run.get("shape") in ("saw", "square") else 4) * (2 if run.get("speed") or sloped else 1)
    first, last = math.floor(phase * q) + 1, math.ceil(wave_end(run, span) * q)
    gs = np.arange(first, last) / q  # waves from the run's start where the baked points go
    if run.get("shape") == WAVE_DRAWN and run.get("wave"):  # drawn wave: a point at each of its own corners and jumps,
    # every wave
        end = wave_end(run, span)
        xs = sorted({p[0] % 1.0 for p in run["wave"]})
        got = [k + x for k in range(math.floor(phase), math.ceil(end) + 1) for x in xs if phase < k + x < end]
        if run.get("speed") or sloped:
            got += (np.arange(math.floor(phase * 8) + 1, math.ceil(end * 8)) / 8).tolist()
        gs = np.unique(np.array(got, float))
    if run.get("speed"):  # speed line: an eighth wave where its waves get there, and where its pace turns
        breaks = waves_spot(run, gs - phase, span)
        more = [u0 + p[0] * (u1 - u0) for p in run["speed"][1:-1]]
        breaks = np.unique(np.concatenate([breaks, [u for u in more if u0 < u < u1]]))
        breaks = breaks[(breaks > u0 + 1e-9) & (breaks < u1 - 1e-9)]
    else:
        breaks = u0 + (gs - phase) / (rate * span)
    inner = [p[0] for p in pts[j + 1:j1] if u0 + 1e-9 < p[0] < u1 - 1e-9]  # the bend's own points under the run:
    # corners and jumps on the spot
    if inner:
        breaks = np.unique(np.concatenate([breaks, inner]))
    start = j == 0  # note's own start: no jump there; its end: the end point, as heard
    lefts, rights = f(breaks - BAKE_GAP).tolist(), f(breaks + BAKE_GAP).tolist()
    a0, a1 = (float(v) for v in f([u0 + BAKE_GAP, u1 - BAKE_GAP]))
    nodes = ([(u0, a0 if start else pts[j][1], a0)] + list(zip(breaks.tolist(), lefts, rights))
             + [(u1, a1, pts[j1][1])])
    out = []
    for u, left, right in nodes:
        out.append([u, round(left, 4)])
        if abs(left - right) > 1e-4:  # a jump: two points at one spot
            out.append([u, round(right, 4)])
    # keeps the run's end point as it was (its handle back goes with the baked piece)
    out[-1] = side_handles(pts[j1], False, True)
    if sloped:  # a slope moves the wave tops off the quarter points: add a point at a piece's top or dip (a single
        # curve can't reach it)
        ua = np.array([a[0] for a in out[:-1]])
        ub = np.array([b[0] for b in out[1:]])
        hi = np.maximum([a[1] for a in out[:-1]], [b[1] for b in out[1:]])
        lo = np.minimum([a[1] for a in out[:-1]], [b[1] for b in out[1:]])
        spots = ua[:, None] + (ub - ua)[:, None] * np.linspace(0.0, 1.0, 33)[None, 1:-1]  # all at once (a loop froze on
        # a fast long one)
        v = f(spots.ravel()).reshape(spots.shape)
        more = []
        for k, a in enumerate(out[:-1]):
            more.append(a)
            if ub[k] - ua[k] > 1e-9:
                m = (int(v[k].argmax()) if v[k].max() > hi[k] + 1e-4 else
                     int(v[k].argmin()) if v[k].min() < lo[k] - 1e-4 else None)
                if m is not None:
                    more.append([float(spots[k, m]), round(float(v[k, m]), 4)])
        out = more + [out[-1]]
    if run.get("shape") == WAVE_DRAWN and run.get("wave"):  # a drawn wave's many points: those on one curve go
        out = thin_baked(out, f, max(BAKE_THIN_LEAST, BAKE_THIN * depth_most(run)), inner)
    s = np.linspace(0.0, 1.0, 17)
    pairs =[(a, b) for a, b in zip(out, out[1:]) if b[0] - a[0] > 1e-12 and abs(b[1] - a[1]) > 1e-6]
    if pairs:
        ua, ub = np.array([a[0] for a, _ in pairs]), np.array([b[0] for _, b in pairs])
        va, vb = np.array([a[1] for a, _ in pairs]), np.array([b[1] for _, b in pairs])
        got = f((ua[:, None] + (ub - ua)[:, None] * s[None, 1:-1]).ravel()).reshape(len(pairs), -1)
        wants = np.column_stack([np.zeros(len(pairs)), (got - va[:, None]) / (vb - va)[:, None], np.ones(len(pairs))])
        for (a, _), curve in zip(pairs, nearest_bends(wants, s)):
            if curve:
                a[2:] = [curve]
    first = handles(pts[j])  # the run's start handle back stays: the piece before it is unchanged
    if first and j > 0 and (first[0] or first[1]):
        out[0] = with_handles(out[0], [first[0], first[1], 0.0, 0.0] if not handles(out[0]) else
                              [first[0], first[1], *handles(out[0])[2:]])
    return pts[:j] + [[round(p[0], 9), *p[1:]] for p in out[:-1]] + [out[-1]] + pts[j1 + 1:]


class HzSketch:
    sketch_alt = False  # Alt held: each piece shows its curve square
    sketch_pick = None  # (tone id, u0, u1) of the last clicked stretch
    sketch_speed = None  # sketch_pick while its speed strip is open
    wobble_same = "cycles"  # how several notes' wobbles change alike: cycles (as many waves) or speed

    def picked_piece(self):
        """(tone number, first point's number, u0, u1) of the picked stretch, or None; forgotten once its note is
        deselected (one of several selected is fine) or its end points are gone."""
        p = self.sketch_pick
        if not p:
            return None
        i = next((k for k in sorted(self.sel) if k < len(self.tones) and self.tones[k].get("id") == p[0]), None) \
            if self.sketching() else None
        got = i is not None and run_points(self.tones[i].get("bend") or ([0.0, 0.0], [1.0, 0.0]), p[1], p[2])
        if got:
            pts = self.tones[i].get("bend") or ([0.0, 0.0], [1.0, 0.0])
            return i, got[0], pts[got[0]][0], pts[got[1]][0]
        self.sketch_pick = None
        return None

    @staticmethod
    def wobble_run(n, u0, u1):
        """Note n's wobble on the piece from u0 to u1, or None."""
        return next((w for w in n.get("wobble") or ()
                     if abs(w["at"][0] - u0) < ON_POINT and abs(w["at"][1] - u1) < ON_POINT), None)

    def depth_line(self):
        """(x0, y at start, x1, y at end, y at depth 0) of the picked piece's depth line, or None."""
        got = self.picked_piece()
        if not got:
            return None
        i, _, u0, u1 = got
        n = self.tones[i]
        pts = n.get("bend")
        if pts:  # its own points between: a jump inside reaches its top on the spot too
            j0, j1 = run_points(pts, u0, u1)
            top = pitch(n) + max(float(np.max(line_at(pts, np.linspace(u0, u1, 65)))),
                                 max(p[1] for p in pts[j0:j1 + 1]))
        else:
            top = pitch(n)
        base = self.pitch_y(top) - WOBBLE_LIFT * self.s - self.sketch_wide() / 2
        run = self.wobble_run(n, u0, u1)
        d0, d1 = run["depth"] if run else (0.0, 0.0)
        x0, x1 = self.x_of(n["t"] + u0 * n["len"]), self.x_of(n["t"] + u1 * n["len"])
        return x0, base - d0 * self.sy, x1, base - d1 * self.sy, base

    def depth_shape(self):
        """(points, their (x, y), (x, y, piece) along the drawn line) of the picked depth line, or None."""
        got, piece = self.depth_line(), self.picked_piece()
        if not got:
            return None
        x0, _, x1, _, base = got
        run = self.wobble_run(self.tones[piece[0]], piece[2], piece[3])
        pts = depth_pts(run) if run else [[0.0, 0.0], [1.0, 0.0]]

        def xy(share, d):
            return x0 + (x1 - x0) * share, base - d * self.sy
        line = []
        for j, (a, b) in enumerate(zip(pts, pts[1:])):
            s = np.linspace(0.0, 1.0, DEPTH_SAMPLES if len(a) > 2 and a[1] != b[1] else 2)
            vals = a[1] + (b[1] - a[1]) * bent_part(s, bend_of(a))
            line += [(*xy(a[0] + (b[0] - a[0]) * f, v), j) for f, v in zip(s.tolist(), vals.tolist())]
        return pts, [xy(p[0], p[1]) for p in pts], line

    def speed_post(self):
        """(x, y at foot, y at top) of the picked piece's speed post, or None without a wobble."""
        got, piece = self.depth_line(), self.picked_piece()
        run = got and self.wobble_run(self.tones[piece[0]], piece[2], piece[3])
        if not run:
            return None
        x0, _, x1, _, base = got
        x = (x0 + x1) / 2
        room = POST_ROOM * self.s
        for p in depth_pts(run)[1:-1]:  # a depth point there (a Triangle top): post just beside it (user 2026-11-13: it
        # could only be grabbed by its top)
            px = x0 + (x1 - x0) * p[0]
            if abs(px - x) < room:
                x = px + room if px + room < x1 else px - room
                break
        share = (x - x0) / (x1 - x0) if x1 > x0 else 0.5
        foot = base - float(depth_at(run, np.array([share]))[0]) * self.sy
        return x, foot, foot - SPEED_POST * self.s

    def end_posts(self):
        """[(end, x, y of its dot)] of the picked wobble's end posts, or [] without a wobble."""
        got, piece = self.depth_line(), self.picked_piece()
        if not got or not self.wobble_run(self.tones[piece[0]], piece[2], piece[3]):
            return []
        x0, _, x1, _, base = got
        y = base + POST_DROP * self.s
        return [("start", x0, y), ("end", x1, y)]

    def preset_boxes(self):
        """[(name, x0, y0, x1, y1)] of the preset buttons above the picked wobble, or []."""
        shape, post = self.depth_shape(), self.speed_post()
        if not shape or not post:
            return []
        size, gap = PRESET_SIZE * self.s, PRESET_GAP * self.s
        y1 = min(min(y for _, y, _ in shape[2]), post[2] - 4 * self.s) - 2 * gap
        y0 = max(self.ruler_h + gap, y1 - size)
        x = shape[1][0][0]
        return [(name, x + k * (size + gap), y0, x + k * (size + gap) + size, y0 + size)
                for k, name in enumerate(DEPTH_PRESETS)]

    def speed_strip(self):
        """(x0, top, x1, bottom) of the open speed strip, or None."""
        if not self.sketch_speed or self.sketch_speed != self.sketch_pick:
            return None
        boxes, shape = self.preset_boxes(), self.depth_shape()
        if not boxes or not shape:
            return None
        gap, tall = PRESET_GAP * self.s, SPEED_STRIP_H * self.s
        top = boxes[0][2] - 2 * gap - tall
        if top < self.ruler_h + gap:  # no room above near the view's top: under the note instead (user 2026-11-13: it
        # covered the preset buttons)
            i, _, u0, u1 = self.picked_piece()
            n = self.tones[i]
            pts = n.get("bend") or ([0.0, 0.0], [1.0, 0.0])
            run = self.wobble_run(n, u0, u1)
            low = pitch(n) + min(float(np.min(line_at(pts, np.linspace(u0, u1, 65)))),
                                 min(p[1] for p in pts if u0 - ON_POINT <= p[0] <= u1 + ON_POINT))
            low -= depth_most(run) if run else 0.0
            top = self.pitch_y(low) + self.sketch_wide() / 2 + 3 * gap
        return shape[1][0][0], top, shape[1][-1][0], top + tall

    def speed_shape(self):
        """(points, their (x, y), (x, y, piece) along the drawn line) of the open speed strip, or None."""
        strip, piece = self.speed_strip(), self.picked_piece()
        run = strip and self.wobble_run(self.tones[piece[0]], piece[2], piece[3])
        if not run:
            return None
        x0, top, x1, bottom = strip
        pts = run.get("speed") or EVEN_SPEED

        def xy(share, v):
            return x0 + (x1 - x0) * share, bottom - (bottom - top) * v
        line = []
        for j, (a, b) in enumerate(zip(pts, pts[1:])):
            s = np.linspace(0.0, 1.0, DEPTH_SAMPLES if len(a) > 2 and a[1] != b[1] else 2)
            vals = a[1] + (b[1] - a[1]) * bent_part(s, bend_of(a))
            line += [(*xy(a[0] + (b[0] - a[0]) * f, v), j) for f, v in zip(s.tolist(), vals.tolist())]
        return pts, [xy(p[0], p[1]) for p in pts], line

    def speed_locks(self):
        """[(end, x0, y0, x1, y1)] of the strip's two locks, just outside its ends."""
        strip = self.speed_strip()
        if not strip:
            return []
        x0, top, x1, bottom = strip
        size, gap = LOCK_SIZE * self.s, LOCK_GAP * self.s
        y0 = (top + bottom) / 2 - size / 2
        return [("start", x0 - gap - size, y0, x0 - gap, y0 + size), ("end", x1 + gap, y0, x1 + gap + size, y0 + size)]

    @staticmethod
    def locked(run, end):
        """True when this end ("start" / "end") of run's speed line is locked."""
        lock = (run or {}).get("lock")
        return lock == "both" or lock == end

    @staticmethod
    def line_hit(spots, line, x, y, r):
        """("pt", k) or ("on", j): the point or piece at (x, y) within r px, else None."""
        for k in range(len(spots) - 1, -1, -1):
            if abs(x - spots[k][0]) <= r and abs(y - spots[k][1]) <= r:
                return "pt", k
        best = None
        for (ax, ay, j), (bx, by, j2) in zip(line, line[1:]):
            if j != j2:
                continue
            dx, dy = bx - ax, by - ay
            f = min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / max(dx * dx + dy * dy, 1e-9)))
            far = math.hypot(ax + f * dx - x, ay + f * dy - y)
            if far <= r and (best is None or far < best[0]):
                best = far, j
        return ("on", best[1]) if best else None

    def depth_hit(self, x, y):
        """What is at (x, y): 'speed' (post top), ('preset', name), ('pt', k) point, ('line', j) piece, ('post', end)
        end post, ('lock', end) speed lock, ('spt', k) speed point, ('sline', j) speed piece, ('strip',) strip, or
        None."""
        shape = self.depth_shape()
        if not shape:
            return None
        r = NEAR * self.s
        for end, bx0, by0, bx1, by1 in self.speed_locks():
            if bx0 - 2 <= x <= bx1 + 2 and by0 - 2 <= y <= by1 + 2:
                return "lock", end
        strip = self.speed_strip()
        if strip:
            _, spots, line = self.speed_shape()
            got = self.line_hit(spots, line, x, y, r)
            if got:
                return ("spt" if got[0] == "pt" else "sline"), got[1]
            if strip[0] <= x <= strip[2] and strip[1] <= y <= strip[3]:
                return ("strip",)
        post = self.speed_post()
        if post and abs(x - post[0]) <= r and post[2] - r <= y <= post[2] + r:
            return "speed"
        for name, bx0, by0, bx1, by1 in self.preset_boxes():
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                return "preset", name
        _, spots, line = shape
        for k in range(len(spots) - 1, -1, -1):
            if abs(x - spots[k][0]) <= r and abs(y - spots[k][1]) <= r:
                return "pt", k
        for end, px, py in self.end_posts():  # under the line: its ends' points win just above
            if abs(x - px) <= r and py - r <= y <= py + r:
                return "post", end
        best = None
        for (ax, ay, j), (bx, by, j2) in zip(line, line[1:]):
            if j != j2:
                continue
            dx, dy = bx - ax, by - ay
            f = min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / max(dx * dx + dy * dy, 1e-9)))
            far = math.hypot(ax + f * dx - x, ay + f * dy - y)
            if far <= r and (best is None or far < best[0]):
                best = far, j
        return ("line", best[1]) if best else None

    def sketch_depth(self, e, i, which, before):
        """Press on the picked depth line (which from depth_hit): drag sets depth or speed; a preset applies at once
        (one undo step)."""
        _, _, u0, u1 = self.picked_piece()
        if which[0] == "preset":
            self.wobble_edit(i, u0, u1, "preset", which[1])
            return True
        if which[0] == "lock":  # toggles the strip's lock at that end (one undo step)
            self.wobble_edit(i, u0, u1, "lock", which[1])
            return True
        if which[0] == "strip":  # empty strip space does nothing
            self.redraw()
            return True
        if which[0] == "post":  # end post: dragged sideways
            self.drag = {"kind": "wobbleend", "i": i, "end": which[1], "before": before, "x": e.x, "y": e.y,
                         "moved": False, "at": [u0, u1], "at0": (u0, u1), "orig": copy.deepcopy(self.tones[i]),
                         "pick": (self.sketch_pick, self.sketch_speed), "name": tr("hz.step_wobble_end")}
            self.redraw()
            return True
        run = self.wobble_run(self.tones[i], u0, u1)
        if which[0] in ("spt", "sline"):
            return self.speed_press(e, i, which, before, run)
        speed = which == "speed"
        orig = copy.deepcopy(run) if run else {"at": [u0, u1], "depth": [0.0, 0.0], "rate": WOBBLE_RATE}
        if which[0] == "line" and self.curving(e.state):
            which = "curve", which[1]
        self.drag = {"kind": "wobblerate" if speed else "wobbledepth", "i": i, "which": which, "before": before,
                     "x": e.x, "y": e.y, "moved": False, "at": [u0, u1], "p0": self.pitch_at(e.y),
                     "name": tr("hz.step_wobble_speed" if speed else "hz.step_wobble_depth"),
                     "orig": orig, "pts": copy.deepcopy(depth_pts(orig))}
        self.redraw()
        return True

    def sketch_depth_to(self, d, n, e):
        """Moves the depth line held in drag d to mouse event e on note n; returns True."""
        k = self.pitch_at(e.y) - d["p0"]  # keys moved since the press, a wheel turn mid-drag counts too
        step = 0.01 if e.state & SHIFT else WOBBLE_STEP
        pts = copy.deepcopy(d["pts"])

        def depth(v):
            return max(0.0, min(NOTE_BEND_MOST, round(round(v / step) * step, 4)))
        what, j = (d["which"], None) if isinstance(d["which"], str) else d["which"]
        if what == "pt":
            pts[j][1] = depth(pts[j][1] + k)
            if abs(e.x - d["x"]) > 3:  # sideways only after a real sideways move (up / down keeps its place)
                d["side"] = True
            if 0 < j < len(pts) - 1 and d.get("side"):  # between its neighbours (equal times would jump the depth)
                u0, u1 = d["at"]
                start, beats = n["t"] + u0 * n["len"], (u1 - u0) * n["len"]
                share = (self.snap(self.beat_at(e.x), e) - start) / max(beats, 1e-12)
                pts[j][0] = round(min(pts[j + 1][0], max(pts[j - 1][0], share)), 9)
        elif what == "curve":
            a, b = pts[j], pts[j + 1]
            del a[2:]
            if abs(b[1] - a[1]) > 1e-9:  # dragged up = deeper sooner
                bend = (d["y"] - e.y) / (DEPTH_CURVE_PX * self.s) * (1.0 if b[1] > a[1] else -1.0)
                bend += bend_of(d["pts"][j])
                if abs(bend) > DEPTH_CURVE_STICK or e.state & SHIFT:
                    a.append(round(min(SLIDE_BEND, max(-SLIDE_BEND, bend)), 4))
        else:  # the whole line: its deepest point follows the mouse, the rest scale with it
            most = max(p[1] for p in pts)
            peak = depth(most + k)
            for p in pts:
                p[1] = peak if most <= 0 else round(p[1] * peak / most, 4)
        put_run(n, d["at"], set_depth(copy.deepcopy(d["orig"]), pts))
        self.spread_pick(d["i"], d["at"])  # also the other selected notes, live
        self.redraw()
        return True

    def sketch_depth_double(self, e, i, which):
        """Double-click on the depth line adds a point there and starts its drag; one undo step."""
        self.drop_drag()
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        _, _, u0, u1 = self.picked_piece()
        n = self.tones[i]
        run = self.wobble_run(n, u0, u1)
        if run is None:
            return True
        pts = [list(p) for p in depth_pts(run)]
        start, beats = n["t"] + u0 * n["len"], (u1 - u0) * n["len"]
        share = min(1.0, max(0.0, (self.snap(self.beat_at(e.x), e) - start) / max(beats, 1e-12)))
        j = min(len(pts) - 1, max(1, sum(p[0] <= share for p in pts)))
        a, b = pts[j - 1], pts[j]
        if not a[0] < share < b[0]:
            return True
        t = (share - a[0]) / (b[0] - a[0])
        curves = split_curve(bend_of(a), t) if len(a) > 2 and a[1] != b[1] else None
        if curves:  # curved piece: split its curve at the new point
            del a[2:]
            a += [curves[0]] if curves[0] else []
            pts.insert(j, [round(share, 9), round(a[1] + (b[1] - a[1]) * curves[2], 4)]
                       + ([curves[1]] if curves[1] else []))
        else:
            pts.insert(j, [round(share, 9), round(float(depth_at(run, np.array([share]))[0]), 4)])
        set_depth(run, pts)
        self.drag = {"kind": "wobbledepth", "i": i, "which": ("pt", j), "before": before, "x": e.x, "y": e.y,
                     "moved": False, "at": [u0, u1], "p0": self.pitch_at(e.y), "name": tr("hz.step_wobble_point"),
                     "orig": copy.deepcopy(run), "pts": copy.deepcopy(pts)}
        self.redraw()
        return True

    def sketch_depth_can_drop(self, i, which):
        """True when which (a depth_hit) is a point between a line's ends, so it can be deleted."""
        if which[0] not in ("pt", "spt") or self.picked_piece() is None or not 0 <= i < len(self.tones):
            return False
        _, _, u0, u1 = self.picked_piece()
        run = self.wobble_run(self.tones[i], u0, u1)
        pts = (run.get("speed") or EVEN_SPEED if which[0] == "spt" else depth_pts(run)) if run else ()
        return 0 < which[1] < len(pts) - 1

    def sketch_depth_drop(self, i, which):
        """Deletes the inner depth or speed point which (one undo step); False when it isn't one."""
        if self.drag or not self.sketch_depth_can_drop(i, which):
            return False
        _, _, u0, u1 = self.picked_piece()
        run = self.wobble_run(self.tones[i], u0, u1)
        speed = which[0] == "spt"
        pts = (run.get("speed") or EVEN_SPEED if speed else depth_pts(run)) if run else ()
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        kept = [p for k, p in enumerate(copy.deepcopy(pts)) if k != which[1]]
        if speed:
            run.pop("speed", None)
            kept = clean_speed(kept)
            if kept:
                run["speed"] = kept
        else:
            set_depth(run, kept)
        self.spread_pick(i, (u0, u1))
        self.bend_done({"i": i, "before": before}, tr("hz.step_wobble_speed_line" if speed else "hz.step_wobble_point"))
        return True

    def speed_press(self, e, i, which, before, run):
        """Press on the speed strip's line: holds it as a drag (point, whole line or curve)."""
        pts = copy.deepcopy(run.get("speed") or EVEN_SPEED)
        what = "spt" if which[0] == "spt" else "scurve" if self.curving(e.state) else "sline"
        if what == "sline" and run.get("lock") == "both" and len(pts) == 2:  # both ends locked: a middle point lets the
        # line bow
            pts.insert(1, [0.5, round(float(line_at(pts, 0.5)), 4)])
        self.drag = {"kind": "wobblespeed", "i": i, "which": (what, which[1]), "before": before, "x": e.x, "y": e.y,
                     "moved": False, "at": list(run["at"]), "orig": copy.deepcopy(run), "pts": pts,
                     "name": tr("hz.step_wobble_speed_line")}
        self.redraw()
        return True

    def sketch_speed_to(self, d, n, e):
        """Moves the speed line held in drag d to mouse event e on note n (locks limit each point); returns True."""
        strip = self.speed_strip()
        if not strip:
            return True
        tall = max(1.0, strip[3] - strip[1])
        step = 0.01 if e.state & SHIFT else SPEED_STEP
        dv = round((d["y"] - e.y) / tall / step) * step
        pts = copy.deepcopy(d["pts"])
        what, j = d["which"]

        def speed(v):
            return max(0.0, min(1.0, round(v, 4)))
        if what == "spt":
            pts[j][1] = speed(round((d["pts"][j][1] + dv) / step) * step)
            if abs(e.x - d["x"]) > 3:
                d["side"] = True
            if 0 < j < len(pts) - 1 and d.get("side"):
                u0, u1 = d["at"]
                start, beats = n["t"] + u0 * n["len"], (u1 - u0) * n["len"]
                share = (self.snap(self.beat_at(e.x), e) - start) / max(beats, 1e-12)
                pts[j][0] = round(min(pts[j + 1][0], max(pts[j - 1][0], share)), 9)
        elif what == "scurve":
            bend = (d["y"] - e.y) / (DEPTH_CURVE_PX * self.s) * (1.0 if pts[j + 1][1] > pts[j][1] else -1.0)
            curve_to(pts, j, bend + bend_of(d["pts"][j]), e.state & SHIFT)
        else:
            lock = d["orig"].get("lock")
            for p in pts:
                lift = p[0] if lock == "start" else 1.0 - p[0] if lock == "end" else \
                    4.0 * p[0] * (1.0 - p[0]) if lock == "both" else 1.0
                p[1] = speed(p[1] + dv * lift)
        run = copy.deepcopy(d["orig"])
        run.pop("speed", None)
        pts = clean_speed(pts)
        if pts:
            run["speed"] = pts
        put_run(n, d["at"], run)
        self.spread_pick(d["i"], d["at"])  # also the other selected notes, live
        self.redraw()
        return True

    def sketch_speed_double(self, e, i, which):
        """Double-click on the speed line adds a point there and starts its drag; one undo step."""
        self.drop_drag()
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        _, _, u0, u1 = self.picked_piece()
        n = self.tones[i]
        run = self.wobble_run(n, u0, u1)
        if run is None:
            return True
        pts = [list(p) for p in run.get("speed") or EVEN_SPEED]
        start, beats = n["t"] + u0 * n["len"], (u1 - u0) * n["len"]
        share = min(1.0, max(0.0, (self.snap(self.beat_at(e.x), e) - start) / max(beats, 1e-12)))
        j = min(len(pts) - 1, max(1, sum(p[0] <= share for p in pts)))
        a, b = pts[j - 1], pts[j]
        if not a[0] < share < b[0]:
            return True
        t = (share - a[0]) / (b[0] - a[0])
        curves = split_curve(bend_of(a), t) if len(a) > 2 and a[1] != b[1] else None
        if curves:
            del a[2:]
            a += [curves[0]] if curves[0] else []
            pts.insert(j, [round(share, 9), round(a[1] + (b[1] - a[1]) * curves[2], 4)]
                       + ([curves[1]] if curves[1] else []))
        else:
            pts.insert(j, [round(share, 9), round(float(line_at(pts, share)), 4)])
        run["speed"] = pts
        self.drag = {"kind": "wobblespeed", "i": i, "which": ("spt", j), "before": before, "x": e.x, "y": e.y,
                     "moved": False, "at": [u0, u1], "orig": copy.deepcopy(run), "pts": copy.deepcopy(pts),
                     "name": tr("hz.step_wobble_speed_line")}
        self.redraw()
        return True

    def speed_toggle(self):
        """Clicking the speed post (no drag) opens or closes its speed strip."""
        self.sketch_speed = None if self.sketch_speed == self.sketch_pick else self.sketch_pick

    def depth_hint(self, x, y):
        """Status line text for the mouse over the wobble controls at (x, y); "" elsewhere."""
        which = self.depth_hit(x, y) if self.sketching() else None
        if not which:
            return ""
        if which[0] == "preset":
            return "     " + tr("hz.depth_preset_hint", name=tr(f"hz.depth_{which[1]}"))
        if which == "speed":
            return "     " + tr("hz.speed_post_hint")
        if which[0] == "lock":
            return "     " + tr(f"hz.speed_lock_{which[1]}")
        if which[0] in ("spt", "sline", "strip"):
            return "     " + tr("hz.speed_strip_hint")
        if which[0] == "post":
            return "     " + tr("hz.wobble_post_hint")
        return ""

    def sketch_rate_to(self, d, n, e):
        """Sideways move of the held speed post sets the wave rate in whole half waves (Ctrl: free); returns True."""
        beats = (d["at"][1] - d["at"][0]) * n["len"]
        orig = d["orig"]
        if orig.get("speed"):  # speed line: refit it to the wanted waves
            waves = orig["rate"] * beats * speed_mean(orig) * 2.0 ** ((e.x - d["x"]) / (SPEED_DOUBLE * self.s))
            waves = max(0.01 * beats, round(waves, 2)) if e.state & CTRL else max(1.0, round(2.0 * waves)) / 2.0
            run = fit_speed(copy.deepcopy(orig), beats, waves)
            run["rate"] = round(run["rate"], 9)
        else:
            rate = orig["rate"] * 2.0 ** ((e.x - d["x"]) / (SPEED_DOUBLE * self.s))
            if e.state & CTRL:
                rate = round(rate, 2)
            else:
                rate = max(1.0, round(2.0 * rate * beats)) / (2.0 * beats)
            rate = min(WOBBLE_RATE_MOST, max(0.5 / beats, 0.01, rate))
            run = dict(copy.deepcopy(orig), rate=round(rate, 6))
        run.pop("free", None)
        if e.state & CTRL:  # free rate: kept when the piece's length changes (hz_lines.fit_wobbles)
            run["free"] = True
        put_run(n, d["at"], run)
        self.spread_pick(d["i"], d["at"])  # also the other selected notes, live
        self.redraw()
        return True

    def sketch_post_to(self, d, n, e):
        """End post held in drag d moved sideways: its bend point moves to the grid, with the other selected notes;
        returns True."""
        o = d["orig"]
        pts = o.get("bend") or ([0.0, 0.0], [1.0, 0.0])
        u0, u1 = d["at0"]
        start = d["end"] == "start"
        j0, j1 = run_points(pts, u0, u1)
        j = j0 if start else j1
        u = min(1.0, max(0.0, (self.snap(self.beat_at(e.x), e) - n["t"]) / max(n["len"], 1e-12)))
        at = self.post_move(n, o, (u0, u1), start, u)
        if at is None:
            return True
        moved = (u - pts[j][0]) * n["len"]  # in beats; the other selected notes' same point moves as far
        for k in sorted(self.sel):  # only notes with as many points and a wobble there (user 2026-11-13)
            if k == d["i"] or k >= len(d["before"]) or k >= len(self.tones):
                continue
            mo = d["before"][k]
            mp = mo.get("bend") or ([0.0, 0.0], [1.0, 0.0])
            if len(mp) != len(pts) or not self.wobble_run(mo, mp[j0][0], mp[j1][0]):
                continue
            m = self.tones[k]
            mu = min(1.0, max(0.0, mp[j][0] + moved / max(m["len"], 1e-12)))
            self.post_move(m, mo, (mp[j0][0], mp[j1][0]), start, mu)  # None: that note stays where it is
        d["at"] = at
        pick = (n.get("id"), *at)
        if self.sketch_speed == self.sketch_pick:
            self.sketch_speed = pick
        self.sketch_pick = pick
        self.redraw()
        return True

    def post_move(self, n, o, at0, start, u):
        """Moves note n's wobble at0 start (if start) or end bend point to u (o: the note at the press); returns the new
        (u0, u1) or None."""
        pts = [list(p) for p in o.get("bend") or ([0.0, 0.0], [1.0, 0.0])]
        wob = copy.deepcopy(o.get("wobble") or [])
        u0, u1 = at0
        j0, j1 = run_points(pts, u0, u1)
        j = j0 if start else j1
        if j in (0, len(pts) - 1):
            run = self.wobble_run({"wobble": wob}, u0, u1)
            u = min(u1, max(0.0, u)) if start else min(1.0, max(u0, u))
            if (u1 - u if start else u - u0) > ON_POINT and abs(u - (u0 if start else u1)) > ON_POINT:
                on = next((p[0] for p in pts if abs(p[0] - u) < ON_POINT), None)
                if on is None:
                    pts = put_point(pts, u)[0]
                    on = round(u, 9)
                run["at"] = [on, u1] if start else [u0, on]
            n["bend"] = pts
            at = list(run["at"])
        else:
            old = pts[j][0]
            pts[j][0] = round(min(pts[j + 1][0], max(pts[j - 1][0], u)), 9)
            at = [pts[j][0], u1] if start else [u0, pts[j][0]]
            if at[1] - at[0] <= ON_POINT:  # onto its other end: no wobble left, so None and nothing changes
                return None
            moved = {"bend": pts}
            follow_wobble(moved, wob, j, old)  # a wobble starting or ending on this point follows it (the start's last
            # point, the end's first)
            n["bend"], wob = pts, moved.get("wobble") or wob
        n["wobble"] = sorted(wob, key=lambda w: w["at"])
        return at

    def sketch_widen(self, d, a, b, shift):
        """Click on piece a..b of drag d's note: picks it; Shift grows the picked stretch; True when it made an undo
        step."""
        i = d["i"]
        n = self.tones[i]
        old = self.picked_piece() if shift else None
        old = old if old and old[0] == i else None
        if old:
            a, b = min(a, old[2]), max(b, old[3])
        runs = n.get("wobble") or []
        grown = True
        while grown:
            grown = False
            for w in runs:
                if w["at"][0] < b - ON_POINT and w["at"][1] > a + ON_POINT and (
                        w["at"][0] < a - ON_POINT or w["at"][1] > b + ON_POINT):
                    a, b, grown = min(a, w["at"][0]), max(b, w["at"][1]), True
        self.sketch_pick = (n.get("id"), a, b)
        inside = [w for w in runs if w["at"][0] < b - ON_POINT and w["at"][1] > a + ON_POINT]
        if not old or not inside or len(inside) == 1 and self.wobble_run(n, a, b) is inside[0]:
            return False
        keep = self.wobble_run(n, old[2], old[3]) or min(inside, key=lambda w: w["at"][0])
        merged = dict(keep, at=[a, b])
        if keep["at"][0] > a + ON_POINT:  # starts sooner: no phase carried over from before
            merged.pop("phase", None)
        n["wobble"] = sorted([w for w in runs if not any(w is v for v in inside)] + [merged], key=lambda w: w["at"])
        self.spread_pick(i, (a, b))
        self.bend_done(d, tr("hz.step_wobble_widen"))
        return True

    def spread_pick(self, i, at, gone=False):
        """Copies note i's wobble over at to the other selected notes (gone: removes theirs; waves: Same cycles or Same
        speed); returns (tone, u0, u1) for each changed."""
        if len(self.sel) < 2:
            return []
        n = self.tones[i]
        pts = n.get("bend") or ([0.0, 0.0], [1.0, 0.0])
        got = run_points(pts, *at)
        if not got:
            return []
        whole = at[0] < ON_POINT and at[1] > 1.0 - ON_POINT
        run = None if gone else self.wobble_run(n, *at)
        beats = (at[1] - at[0]) * n["len"]
        out = []
        for k in sorted(self.sel):
            if k == i or k >= len(self.tones):
                continue
            m = self.tones[k]
            mp = m.get("bend") or ([0.0, 0.0], [1.0, 0.0])
            if whole:
                a, b = 0.0, 1.0
            elif len(mp) == len(pts) and mp[got[1]][0] - mp[got[0]][0] > ON_POINT:
                a, b = mp[got[0]][0], mp[got[1]][0]
            else:
                continue
            for u in (a, b):  # a longer wobble of theirs: cut around the stretch, the rest kept
                split_wobbles(m, u)
            kept = [w for w in m.get("wobble") or () if not (w["at"][0] < b - ON_POINT and w["at"][1] > a + ON_POINT)]
            if run:
                kept.append(run_copy(run, beats, a, b, m["len"], self.wobble_same == "speed"))
            m["wobble"] = sorted(kept, key=lambda w: w["at"])
            tidy_bend(m, True)
            out.append((k, a, b))
        return out

    def sketch_depth_gone(self, d):
        """Delete on the held depth line: removes the piece's wobble."""
        n = self.tones[d["i"]]
        was = self.wobble_run(n, *d["at"])
        n["wobble"] = [w for w in n.get("wobble") or () if w is not was]

    def sketch_wobble_menu(self, e, i):
        """Right-click menu for the picked piece's wobble; False when it has none."""
        _, _, u0, u1 = self.picked_piece()
        run = self.wobble_run(self.tones[i], u0, u1)
        if not run:
            return False
        from window.hz_lfo import load_bank
        bank = list(reversed(load_bank()))[:BANK_IN_MENU]  # the shape bank's drawn waves, newest first
        now = run.get("shape", "sine")
        if now == WAVE_DRAWN:  # a drawn wave is ticked when it matches a bank wave
            now = next((f"bank{k}" for k, t in enumerate(bank) if t["points"] == run.get("wave")), WAVE_DRAWN)
        shape = tk.StringVar(self, value=now)
        flip = tk.BooleanVar(self, value=bool(run.get("flip")))
        menu = tk.Menu(self, tearoff=0)
        for kind in WOBBLE_SHAPES:
            menu.add_radiobutton(label=tr(f"hz.wobble_{kind}"), variable=shape, value=kind,
                                 command=lambda kind=kind: self.wobble_edit(i, u0, u1, "shape", kind))
        if bank or now == WAVE_DRAWN:
            menu.add_separator()
        if now == WAVE_DRAWN:  # drawn in the LFO window, not saved: shown ticked, not pickable
            menu.add_radiobutton(label=tr("hz.wobble_drawn"), variable=shape, value=WAVE_DRAWN, state="disabled")
        for k, t in enumerate(bank):
            menu.add_radiobutton(label=t["name"], variable=shape, value=f"bank{k}",
                                 command=lambda t=t: self.wobble_edit(i, u0, u1, "wave", t["points"]))
        menu.add_checkbutton(label=tr("hz.wobble_flip"), variable=flip,
                             command=lambda: self.wobble_edit(i, u0, u1, "flip", flip.get()))
        menu.add_separator()
        for key, step in (("hz.wobble_phase_back", -PHASE_STEP), ("hz.wobble_phase_on", PHASE_STEP)):
            menu.add_command(label=tr(key), command=lambda step=step: self.wobble_edit(i, u0, u1, "nudge", step))
        if run.get("speed"):  # back to full speed all along
            menu.add_command(label=tr("hz.wobble_even"), command=lambda: self.wobble_edit(i, u0, u1, "even", None))
        menu.add_separator()
        menu.add_command(label=tr("hz.wobble_whole"), command=lambda: self.wobble_edit(i, u0, u1, "whole", None),
                         state="normal" if u0 > ON_POINT or u1 < 1.0 - ON_POINT else "disabled")
        same = tk.BooleanVar(self, value=self.wobble_same == "speed")
        menu.add_checkbutton(label=tr("hz.wobble_same_speed"), variable=same,
                             command=lambda: setattr(self, "wobble_same", "speed" if same.get() else "cycles"))
        menu.add_separator()
        menu.add_command(label=tr("hz.lfo_menu"), accelerator=tr("hz.lfo_key"),
                         command=lambda: self.after_idle(lambda: self.open_lfo(i)))
        menu.add_command(label=tr("hz.wobble_bake"), command=lambda: self.wobble_edit(i, u0, u1, "bake", None))
        menu.add_command(label=tr("hz.wobble_remove"), command=lambda: self.wobble_edit(i, u0, u1, "remove", None))
        menu.vars = (shape, flip, same)  # Tk variables kept alive while the menu shows
        popup_menu(menu, self.canvas, e)  # the closing click does nothing (on_press)
        return True

    def wobble_edit(self, i, u0, u1, what, value):
        """Sets what (shape, flip, bake, remove...) to value on the wobble at note i's u0..u1; one undo step."""
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        n = self.tones[i]
        run = self.wobble_run(n, u0, u1)
        if run is None:
            return
        name = "hz.step_wobble_shape"
        if what == "bake":  # the other selected notes get it first, then are baked
            for k, a, b in self.spread_pick(i, (u0, u1)):
                m = self.tones[k]
                fit_wobbles(m)  # whole half waves, as when made
                w = self.wobble_run(m, a, b)
                if w:
                    m["wobble"] = [x for x in m["wobble"] if x is not w]
                    m["bend"] = bake_wobble(m, w)
                    tidy_bend(m, True)
        elif what == "remove":
            self.spread_pick(i, (u0, u1), gone=True)
        if what in ("bake", "remove"):
            n["wobble"] = [w for w in n["wobble"] if w is not run]
            if what == "bake":
                n["bend"] = bake_wobble(n, run)
                self.sketch_pick = None  # the piece is many pieces now
            name = f"hz.step_wobble_{what}"
        elif what == "whole":  # one wobble over the whole note, this one's settings
            n["wobble"] = [dict(run, at=[0.0, 1.0])]
            if u0 > ON_POINT:
                n["wobble"][0].pop("phase", None)
            self.sketch_pick = (n.get("id"), 0.0, 1.0)
            u0, u1 = 0.0, 1.0
            name = "hz.step_wobble_widen"
        elif what == "preset":  # as deep as its deepest point was
            most = depth_most(run)
            set_depth(run, [[p[0], round(p[1] * most, 4), *p[2:]] for p in DEPTH_PRESETS[value]])
            name = "hz.step_wobble_preset"
        elif what == "lock":  # toggles that end's lock; both ends = "both"
            ends = {e for e in ("start", "end") if self.locked(run, e)} ^ {value}
            run.pop("lock", None)
            if ends:
                run["lock"] = "both" if len(ends) == 2 else ends.pop()
            name = "hz.step_wobble_lock"
        elif what == "even":
            run.pop("speed", None)
            name = "hz.step_wobble_speed_line"
        elif what == "nudge":  # shifts within one wave (8 steps = a full turn); Random's seed kept
            run["nudge"] = round((run.get("nudge", 0.0) + value) % 1.0, 9) % 1.0
            if not run["nudge"]:
                del run["nudge"]
            name = "hz.step_wobble_phase"
        elif what == "wave":  # a drawn wave from the shape bank, kept in the wobble itself
            run.update(shape=WAVE_DRAWN, wave=copy.deepcopy(value))
        elif what == "shape" and value == "sine":
            run.pop("shape", None)
            run.pop("wave", None)
        elif what == "shape" and value == "random" and "seed" not in run:
            run.pop("wave", None)
            run.update(shape="random", seed=random.randrange(1, 1 << 14) * WOBBLE_SEED_STEP)
        elif what == "shape":
            run.pop("wave", None)
            run["shape"] = value
        elif what == "flip" and not value:
            run.pop("flip", None)
        else:
            run[what] = value
        if what not in ("bake", "remove"):
            self.spread_pick(i, (u0, u1))
        self.bend_done({"i": i, "before": before}, tr(name))

    def sketching(self):
        return self.tool.get() == "sketch"

    @staticmethod
    def curving(state):
        """True when these keys curve a piece: Alt, or Ctrl+Shift."""
        return bool(state & ALT) or state & CURVE_KEYS == CURVE_KEYS

    def sketch_near(self, n, x, y, reach, most):
        """True when (x, y) is within reach px of note n's drawn line (pieces, jumps, steep slopes too)."""
        if bends(n):
            beats, keys = self.bend_line(n, most)
            xs, ys = np.asarray(self.x_of(beats), float), np.asarray(self.pitch_y(keys), float)
        else:
            y0 = self.pitch_y(pitch(n))
            xs, ys = np.array([self.x_of(n["t"]), self.x_of(n["t"] + n["len"])]), np.array([y0, y0])
        ax, ay, dx, dy = xs[:-1], ys[:-1], np.diff(xs), np.diff(ys)
        long = dx * dx + dy * dy
        f = np.clip(((x - ax) * dx + (y - ay) * dy) / np.where(long > 0, long, 1.0), 0.0, 1.0)
        return bool((np.hypot(ax + f * dx - x, ay + f * dy - y) <= reach).any())

    def sketch_alt_to(self, held):
        """Alt pressed or let go: shows the curve squares on every piece while held."""
        if bool(held) != self.sketch_alt:
            self.sketch_alt = bool(held)
            if self.sketching() and not self.drag:
                self.redraw()

    def sketch_curve_menu(self, e, i, j):
        """Right-click menu on piece j's curve square of note i: single curve, S-curve or straight."""
        p = self.tones[i]["bend"][j]
        kind = tk.StringVar(self, value="double" if len(p) > 3 and p[3] == "s" else "single")
        menu = tk.Menu(self, tearoff=0)
        curved = "normal" if bend_of(p) else "disabled"  # a straight piece has no curve to pick
        menu.add_radiobutton(label=tr("hz.curve_single"), variable=kind, value="single", state=curved,
                             command=lambda: self.sketch_curve_kind(i, j, False))
        menu.add_radiobutton(label=tr("hz.curve_double"), variable=kind, value="double", state=curved,
                             command=lambda: self.sketch_curve_kind(i, j, True))
        menu.add_command(label=tr("hz.sketch_straight"), command=lambda: self.sketch_curve_kind(i, j, None))
        menu.kind = kind  # Tk variable kept alive while the menu shows
        popup_menu(menu, self.canvas, e)  # the closing click does nothing (on_press)

    def sketch_curve_kind(self, i, j, s):
        """Sets piece j of note i to an S (True), a curve (False) or straight (None); one undo step."""
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        pts = self.tones[i]["bend"]
        set_curve(pts, j, 0.0 if s is None else float(pts[j][2]) if len(pts[j]) > 2 else 0.0, bool(s))
        self.bend_done({"i": i, "before": before}, tr("hz.step_note_bend_curve"))

    def sketch_new_to(self, d, n, e):
        """Drag d, note n: length to the mouse's grid line (Shift: any tick), at least one step."""
        if not d.get("moved") and abs(e.x - d["x"]) < 4:
            return
        d["moved"] = True
        n["len"] = max(self.shortest(e), self.snap(self.beat_at(e.x), e) - n["t"])

    def sketch_wide(self):
        """Note line thickness (px)."""
        return max(SKETCH_THIN * self.s, min(SKETCH_THICK * self.s, SKETCH_WIDE * self.sy))

    def sketch_reach(self):
        """Press distance (px up / down) that takes a note's line."""
        return max(LINE_NEAR * self.s, self.sketch_wide() / 2 + 2 * self.s)

    def sketch_double(self, e, hit):
        """Double-click on a note's line adds a point there (one undo step); on a point, nothing (user 2026-11-23: never
        deletes)."""
        self.drop_drag()
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        i, n = hit[1], self.tones[hit[1]]
        self.sel, self.box_kept = {i}, None
        if hit[0] == "point":
            self.redraw()
            return True
        u = self.bend_spot(n, e)[0]
        pts = [list(p) for p in n.get("bend") or ([0.0, 0.0], [1.0, 0.0])]
        if any(abs(p[0] - u) < 1e-9 for p in pts):
            self.redraw()
            return True
        j = sum(p[0] <= u for p in pts)
        a, b = pts[j - 1], pts[min(j, len(pts) - 1)]
        curves = (split_curve(bend_of(a), (u - a[0]) / (b[0] - a[0]))
                  if 0 < j < len(pts) and bend_of(a) and a[1] != b[1] and b[0] > a[0] else None)
        if 0 < j < len(pts) and b[0] > a[0] and bez_piece(a, b):  # Bezier piece: split it exactly.
            put_at(pts, j, u, 6)
        elif curves:  # curved piece: each half keeps the curve nearest the old one's there.
            pts[j - 1] = a = with_handles(a[:2] + ([curves[0]] if curves[0] else []), handles(a))
            pts.insert(j, [u, a[1] + (b[1] - a[1]) * curves[2]] + ([curves[1]] if curves[1] else []))
        else:
            pts.insert(j, [u, round(float(line_at(pts, u)), 2)])
        n["bend"] = pts  # a wobble across it rides along, still one wobble
        self.drag = {"kind": "bendpt", "i": i, "j": j, "before": before, "x": e.x, "y": e.y, "moved": False,
                     "pinned": False, "name": tr("hz.step_note_bend"), "old": u,
                     "wob": copy.deepcopy(n.get("wobble") or [])}
        self.redraw()
        self.show_status(e)
        return True

    def sketch_piece(self, e, i, before):
        """Press on note i's line: holds the piece between two points, or the whole note's key if it has none."""
        n = self.tones[i]
        pts = n.get("bend")
        u = min(1.0, max(0.0, (self.beat_at(e.x) - n["t"]) / max(n["len"], 1e-12)))
        if self.curving(e.state):  # Alt: curve the piece (its square, any width); flat or jump pieces have nothing to
            # curve.
            j = min(len(pts) - 2, max(0, sum(p[0] <= u for p in pts) - 1)) if pts else 0
            square = self.piece_square(i, j, room=False) if pts else None
            if square:
                self.drag = {"kind": "bendcurve", "i": i, "j": square[3], "before": before, "x": e.x, "y": e.y,
                             "moved": False, "square": square, "name": tr("hz.step_note_bend_curve")}
            self.redraw()
            return True
        j = None if not pts or len(pts) <= 2 else min(len(pts) - 2, max(0, sum(p[0] <= u for p in pts) - 1))
        d = self.drag = {"kind": "sketchpiece", "i": i, "j": j, "before": before, "x": e.x, "y": e.y, "moved": False,
                         "orig": copy.deepcopy(pts), "key": n["key"], "p0": self.pitch_at(e.y),
                         "name": tr("hz.step_move") if j is None else tr("hz.step_note_bend")}
        self.after(HOLD_MS, lambda: self.sketch_grab(d))
        self.redraw()
        self.show_status(e)
        return True

    def sketch_grab(self, d):
        """Piece in drag d still for HOLD_MS: grab the whole note (moves in time and key, like the Pencil)."""
        if self.drag is not d or d["moved"] or not self.winfo_exists():
            return
        self.drag = {"kind": "note", "i": d["i"], "before": d["before"], "beat": self.beat_at(d["x"]),
                     "key": self.key_at(d["y"]), "orig": copy.deepcopy(self.tones), "x": d["x"], "y": d["y"],
                     "moved": False, "slide": None, "whole": False, "name": tr("hz.step_move"), "grabbed": True}
        # the 8-handle box shows round the held note(s) (hz_box.py).
        self.box8_held = frozenset(self.tones[i]["id"] for i in self.sel if i < len(self.tones))
        self.canvas.config(cursor="fleur")
        self.redraw()

    def sketch_piece_to(self, d, n, e):
        """Piece held in drag d: move its two points up / down by the mouse's keys (whole keys; Shift: cents) within the
        Range; whole note: its key."""
        k = self.pitch_at(e.y) - d["p0"]  # keys under the mouse, so a wheel turn mid-drag counts too.
        if d["j"] is None:
            n["key"] = max(0, min(TOP_KEY, d["key"] + round(k)))
        else:
            k = round(k, 2) if e.state & SHIFT else float(round(k))
            most = self.bend_most()
            for j in (d["j"], d["j"] + 1):
                n["bend"][j][1] = max(-most, min(most, d["orig"][j][1] + k))
        self.redraw()
        self.show_status(e)
        return True

    def sketch_end_hit(self, x, y):
        """The note whose '>' is at (x, y), or None; wins over the end dot, which is grabbed from its left half."""
        near, most = NEAR * self.s, self.bend_most()
        for i in range(len(self.tones) - 1, -1, -1):
            n = self.tones[i]
            end = n["t"] + n["len"]
            x1 = self.x_of(end)
            ex, ey = x1 + END_GAP * self.s, self.pitch_y(self.bent_pitch(n, end, most))
            if x1 < x <= ex + near and abs(y - ey) <= near:
                return i
        return None

    def sketch_end_to(self, d, n, e):
        """Drag the '>' held in d: ends at the grid line nearest the mouse (Shift: any tick); points stay on their
        beats."""
        was = d["orig"][d["i"]]
        n["len"] = max(self.shortest(e), self.snap(self.beat_at(e.x), e) - was["t"])
        pts = was.get("bend") or (n["len"] > was["len"] + 1e-12 and [[0.0, 0.0], [1.0, 0.0]])
        n.pop("bend", None)  # rebuilt from the original: dragged back, a plain note stays plain.
        if pts and abs(n["len"] - was["len"]) > 1e-12:
            cut = bend_part(was, was["t"], n["len"])
            if cut is None:  # flat all along: keep its pieces on their beats.
                cut = [[p[0] * was["len"] / n["len"], 0.0] for p in pts if p[0] * was["len"] < n["len"] - 1e-9]
                cut.append([1.0, 0.0])
            n["bend"] = cut
        elif pts:
            n["bend"] = copy.deepcopy(pts)
        if was.get("wobble"):  # wobbles stay on their beats too.
            n["wobble"] = wobble_part(was, was["t"], n["len"]) or []
            if not n["wobble"]:
                del n["wobble"]
        self.keep_leads(d["i"], d["orig"])
        self.redraw()
        self.show_status(e)
        return True

    def sketch_label(self):
        """(x, y, text) of the label beside what's held, e.g. 'A2 +2.0 st'; None when no point or piece is held."""
        d = self.drag
        if d and d["kind"] in ("wobbledepth", "wobblerate", "wobblespeed") and d.get("moved"):
            got = self.depth_line()  # Wobble 2.0 st; a fade shows its two ends.
            n = self.tones[d["i"]]
            run = self.wobble_run(n, *d["at"])
            if got and run and d["kind"] == "wobblespeed" and self.speed_strip():
                pts, spots, line = self.speed_shape()
                if d["which"][0] == "spt":
                    j = d["which"][1]
                    return spots[j][0], spots[j][1] - 8 * self.s, tr("hz.wobble_speed_pt",
                                                                    pct=f"{pts[j][1] * 100:.0f}")
                return ((got[0] + got[2]) / 2, min(y for _, y, _ in line) - 6 * self.s,
                        tr("hz.wobble_speed_line", a=f"{pts[0][1] * 100:.0f}", b=f"{pts[-1][1] * 100:.0f}"))
            if got and run and d["kind"] != "wobblespeed":
                if d["kind"] == "wobblerate":
                    waves = round(run["rate"] * (run["at"][1] - run["at"][0]) * n["len"] * speed_mean(run), 2)
                    text = trn("hz.wobble_speed", waves, rate=f"{run['rate']:.2f}".rstrip("0").rstrip("."),
                               waves=f"{waves:g}")
                    return (got[0] + got[2]) / 2, self.speed_post()[2] - 6 * self.s, text
                pts, spots, line = self.depth_shape()
                top = min(y for _, y, _ in line) - 6 * self.s
                if d["which"][0] == "pt":
                    j = d["which"][1]
                    return spots[j][0], spots[j][1] - 8 * self.s, tr("hz.wobble_depth", depth=f"{pts[j][1]:.1f}")
                a, b = pts[0][1], pts[-1][1]
                text = (tr("hz.wobble_depth", depth=f"{a:.1f}") if all(abs(p[1] - a) < 1e-9 for p in pts) else
                        tr("hz.wobble_fade", a=f"{a:.1f}", b=f"{b:.1f}") if len(pts) == 2 else
                        tr("hz.wobble_peak", depth=f"{max(p[1] for p in pts):.1f}"))
                return (got[0] + got[2]) / 2, top, text
        if not d or d["kind"] not in ("bendpt", "sketchpiece") or not d.get("moved"):
            return None
        n = self.tones[d["i"]]
        if d["kind"] == "sketchpiece" and d["j"] is None:
            k, u = n["key"] - d["key"], 0.5
        else:
            j = d["j"]
            pts = n["bend"]
            k = pts[j][1]
            u = pts[j][0] if d["kind"] == "bendpt" else (pts[j][0] + pts[j + 1][0]) / 2
        at = pitch(n) + (k if d["kind"] == "bendpt" or d["j"] is not None else 0.0)
        text = tr("hz.sketch_label", key=note_name(round(at)), keys=("+" if k > 0 else "") + f"{k:.1f}")
        return self.x_of(n["t"] + u * n["len"]), self.pitch_y(at) - 14 * self.s, text

    def draw_speed_strip(self, c, s):
        """Draw the open speed strip: box (top = full, bottom = stopped), speed line, padlocks past each end (shut =
        locked)."""
        strip = self.speed_strip()
        if not strip:
            return
        x0, top, x1, bottom = strip
        c.create_rectangle(x0, top, x1, bottom, fill=look.HZ_LABEL_BOX, outline=look.HZ_SPEED)
        c.create_line(x0, (top + bottom) / 2, x1, (top + bottom) / 2, fill=look.HZ_SPEED, dash=(1, 3))
        _, spots, line = self.speed_shape()
        c.create_line(*[v for x, y, _ in line for v in (x, y)], fill=look.HZ_SPEED, width=max(1, round(2 * s)))
        d = self.drag
        held = d["which"][1] if d and d["kind"] == "wobblespeed" and d["which"][0] == "spt" else None
        h = 3 * s
        for k, (hx, hy) in enumerate(spots):
            c.create_rectangle(hx - h, hy - h, hx + h, hy + h, outline=look.HZ_SPEED,
                               fill=look.HZ_DOT if held == k else look.HZ_SPEED)
        piece = self.picked_piece()
        run = self.wobble_run(self.tones[piece[0]], piece[2], piece[3])
        for end, lx0, ly0, lx1, ly1 in self.speed_locks():  # padlock: body + shackle (shut = locked).
            shut = self.locked(run, end)
            body = ly0 + (ly1 - ly0) * 0.45
            c.create_rectangle(lx0, body, lx1, ly1, outline=look.HZ_SPEED,
                               fill=look.HZ_SPEED if shut else look.HZ_LABEL_BOX, width=max(1, round(s)))
            a, b = lx0 + (lx1 - lx0) * 0.25, lx1 - (lx1 - lx0) * 0.25
            lift = 0 if shut else (ly1 - ly0) * 0.25
            c.create_line(a, body, a, ly0 - lift + 2 * s, (a + b) / 2, ly0 - lift, b, ly0 - lift + 2 * s,
                          b, body if shut else body - (ly1 - ly0) * 0.2, fill=look.HZ_SPEED,
                          width=max(1, round(1.5 * s)), smooth=True)

    def draw_sketch_notes(self, colours, selected):
        """Draw the notes in view as lines, each in its colours (selected ones in `selected`)."""
        c, s, most, w = self.paint, self.s, self.bend_most(), self.canvas.winfo_width()
        wide = self.sketch_wide()
        grabbed = self.drag and self.drag.get("grabbed")
        r = 3.5 * s
        for i, n in enumerate(self.tones):
            x0, x1 = self.x_of(n["t"]), self.x_of(n["t"] + n["len"])
            if x1 < self.kb_w or x0 > w:
                continue
            fill, edge = selected if i in self.sel else colours
            if bends(n):
                y = self.pitch_y(pitch(n))
                c.create_line(x0, y, x1, y, fill=edge, dash=(2, 4))
                beats, keys = self.bend_line(n, most)
                ys = self.pitch_y(keys)
                xy = np.column_stack([self.x_of(beats), ys]).ravel().tolist()
            else:
                y = self.pitch_y(pitch(n))
                xy, ys = [x0, y, max(x1, x0 + 1), y], [y, y]
            long_line(c, xy, fill=edge, width=wide + 2 * max(1, round(s)), capstyle="round", joinstyle="round")
            long_line(c, xy, fill=fill, width=wide, capstyle="round", joinstyle="round")
            if grabbed and i in self.sel:  # held still: the whole note moves; dashed box round it.
                pad = wide / 2 + 4 * s
                c.create_rectangle(x0 - pad, min(ys) - pad, x1 + pad, max(ys) + pad, outline=BEND, dash=(4, 3))
            for x, y in ((x0, ys[0]), (x1, ys[-1])):
                c.create_oval(x - r, y - r, x + r, y + r, fill=BEND, outline=BEND)
            x, y, a = x1 + END_GAP * s, ys[-1], 3 * s  # the '>' end: drag to lengthen / shorten.
            c.create_line(x - a / 2, y - a, x + a / 2, y, x - a / 2, y + a, fill=BEND, width=max(1, round(1.5 * s)))
        self.draw_box8(c, s)
        got = self.depth_line()
        if got:  # the picked piece's wobble depth line: points as handles; dashed = depth 0.
            x0, _, x1, _, base = got
            _, spots, line = self.depth_shape()
            if max(base - y for _, y, _ in line) > 0.5:
                c.create_line(x0, base, x1, base, fill=look.HZ_WOBBLE, dash=(2, 3))
            c.create_line(*[v for x, y, _ in line for v in (x, y)], fill=look.HZ_WOBBLE, width=max(1, round(2 * s)))
            d = self.drag
            held = d["which"][1] if d and d["kind"] == "wobbledepth" and d["which"][0] == "pt" else None
            h = 3 * s
            for k, (hx, hy) in enumerate(spots):
                c.create_rectangle(hx - h, hy - h, hx + h, hy + h, outline=look.HZ_WOBBLE,
                                   fill=look.HZ_DOT if held == k else look.HZ_WOBBLE)
            for name, bx0, by0, bx1, by1 in self.preset_boxes():  # depth presets, drawn as small shapes.
                c.create_rectangle(bx0, by0, bx1, by1, fill=look.HZ_LABEL_BOX, outline=look.HZ_WOBBLE)
                pad = 2 * s
                f = np.linspace(0.0, 1.0, 9)
                shape = DEPTH_PRESETS[name]
                v = line_at(shape, f)
                xs, ys = bx0 + pad + (bx1 - bx0 - 2 * pad) * f, by1 - pad - (by1 - by0 - 2 * pad) * v
                c.create_line(*np.column_stack([xs, ys]).ravel().tolist(), fill=look.HZ_WOBBLE,
                              width=max(1, round(1.5 * s)))
            held = d["end"] if d and d["kind"] == "wobbleend" else None
            for end, px, py in self.end_posts():  # a short stick down from each end, a dot at its foot.
                c.create_line(px, base, px, py, fill=look.HZ_WOBBLE, width=max(1, round(1.5 * s)))
                r = 3.5 * s
                c.create_oval(px - r, py - r, px + r, py + r, outline=look.HZ_WOBBLE,
                              fill=look.HZ_DOT if held == end else look.HZ_WOBBLE)
            post = self.speed_post()
            if post:  # speed post: stick with a diamond on top; dragged sideways.
                px, foot, top = post
                c.create_line(px, foot, px, top, fill=look.HZ_WOBBLE, width=max(1, round(2 * s)))
                h = 4 * s
                c.create_polygon(px, top - h, px + h, top, px, top + h, px - h, top, fill=look.HZ_WOBBLE,
                                 outline=look.HZ_WOBBLE)
            self.draw_speed_strip(c, s)
        label = self.sketch_label()
        if label:
            x, y, text = label
            how = dict(text=text, anchor="s", fill=look.LABEL, font=look.font(8, "bold"))
            real = self.canvas  # measured on the real canvas so the box fits the text.
            t = real.create_text(x, y, **how)
            box = real.bbox(t)
            real.delete(t)
            under = self.ruler_h + 2 * s - box[1]  # never under the bar numbers.
            if under > 0:
                y += under
                box = (box[0], box[1] + under, box[2], box[3] + under)
            c.create_rectangle(box[0] - 3 * s, box[1] - s, box[2] + 3 * s, box[3] + s, fill=look.HZ_LABEL_BOX,
                               outline=BEND)
            c.create_text(x, y, **how)
