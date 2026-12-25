"""Piano roll: the selected custom shape's box (resize, turn) and placing custom shapes.
Worked out in screen units (beats * sx, pitch * sy, no scroll offset), so turning looks right on screen."""

import copy
import math
import tkinter as tk

from notes.basics import seg_dist
from notes.custom import box_drawn, box_pts, even_on, frame_from_box
from roll.roll_shared import SELECT_CURSOR, SHIFT
from window import look


def tidy(pts):
    """Frame points with float noise rounded off (else stray 1-tick notes, user)."""
    return [[round(b, 9) + 0.0, round(p, 9) + 0.0] for b, p in pts]


class CustomBox:
    """Mixed into PianoRoll."""

    @staticmethod
    def inside_strokes(strokes, b, p):
        """Even-odd test: is (b, p) inside the outlines."""
        inside = False
        for poly in strokes:
            for (xa, ya), (xb, yb) in zip(poly, poly[1:]):
                if (ya <= p) != (yb <= p) and b < xa + (xb - xa) * (p - ya) / (yb - ya):
                    inside = not inside
        return inside

    @staticmethod
    def row_box(a, b, shift=False):
        """Box corners from a to b, on the lines between keys (both keys whole inside; user 2026-11-20). Same key = flat
        (nothing made). Shift / free keys: as given."""
        if shift or not (float(a[1]).is_integer() and float(b[1]).is_integer()):
            return list(a), list(b)
        if a[1] == b[1]:
            return [a[0], a[1]], [b[0], b[1]]
        lo, hi = min(a[1], b[1]) - 0.5, max(a[1], b[1]) + 0.5
        return ([a[0], lo], [b[0], hi]) if a[1] < b[1] else ([a[0], hi], [b[0], lo])

    def to_su(self, b, p):
        return b * self.sx, p * self.sy

    def from_su(self, x, y):
        return [x / self.sx, y / self.sy]

    def custom_corners(self, sh):
        """The four box corners (beats, pitch) going round: u0v0, u1v0, u1v1, u0v1."""
        (b0, p0), (b1, p1), (b2, p2) = box_pts(sh)
        return [(b0, p0), (b1, p1), (b1 + b2 - b0, p1 + p2 - p0), (b2, p2)]

    def custom_hit(self, x, y):
        """Hit under (x, y) on the selected custom shape: ("corner" / "side" / "skew" / "turn", k), ("inside",) or None.
        Select and Custom tools only; sides 0 bottom, 1 right, 2 top, 3 left."""
        sh = self.point_shape()
        if not sh or sh["kind"] != "custom" or self.draft or self.tool_now() not in ("select", "custom"):
            return None
        corners = [(self.t2x(b), self.p2y(p)) for b, p in self.custom_corners(sh)]
        s = self.scale
        k = min(range(4), key=lambda i: math.hypot(corners[i][0] - x, corners[i][1] - y))
        d = math.hypot(corners[k][0] - x, corners[k][1] - y)
        if d <= 9 * s:
            return ("corner", k)
        for side in range(4):
            (ax, ay), (bx, by) = corners[side], corners[(side + 1) % 4]
            if seg_dist(x, y, ax, ay, bx, by) <= 7 * s:
                return ("side", side)
        inside = self.inside_box(corners, x, y)
        if inside and "notes" in sh and self.big_on_screen(sh) and self.note_owner(x, y, [self.app.sel]) is None:
            return None  # big pasted notes: gaps are empty, so no hit
        if not inside and even_on(sh):  # Even steps: no free turn or skew (user).
            return None
        if not inside:
            mids = [((corners[i][0] + corners[(i + 1) % 4][0]) / 2, (corners[i][1] + corners[(i + 1) % 4][1]) / 2)
                    for i in range(4)]
            m = min(range(4), key=lambda i: math.hypot(mids[i][0] - x, mids[i][1] - y))
            dm = math.hypot(mids[m][0] - x, mids[m][1] - y)
            if dm <= 20 * s and dm < d:
                return ("skew", m)
        if d <= 24 * s and not inside:
            return ("turn", k)
        return ("inside",) if inside else None

    def frame_for_box(self, box):
        """Frame for the box dragged to box; with a fitted box (inside_fit) the drawing keeps its place in it."""
        return frame_from_box(box, self.inside_fit) if self.inside_fit else box

    @staticmethod
    def inside_box(corners, x, y):
        (ax, ay), (bx, by), _, (dx, dy) = corners
        ux, uy, vx, vy = bx - ax, by - ay, dx - ax, dy - ay
        det = ux * vy - uy * vx
        if abs(det) < 1e-9:
            return False
        u = ((x - ax) * vy - (y - ay) * vx) / det
        v = (ux * (y - ay) - uy * (x - ax)) / det
        return 0 <= u <= 1 and 0 <= v <= 1

    def custom_cursor(self, hit):
        kind = hit[0] if hit else None
        if kind == "turn":
            return "exchange"
        if kind in ("corner", "side", "skew"):
            c = [(self.t2x(b), self.p2y(p)) for b, p in self.custom_corners(self.app.selected())]
            k = hit[1]
            if kind == "corner":  # out from the corner, between its two sides (diagonal even when long)
                dx = dy = 0
                for n in (c[(k - 1) % 4], c[(k + 1) % 4]):
                    ll = math.hypot(c[k][0] - n[0], c[k][1] - n[1]) or 1
                    dx, dy = dx + (c[k][0] - n[0]) / ll, dy + (c[k][1] - n[1]) / ll
                return self.arrow_cursor(dx, dy)
            elif kind == "skew":
                (ax, ay), (bx, by) = c[k], c[(k + 1) % 4]
            else:  # a side moves along the neighbouring side
                (ax, ay), (bx, by) = c[(k + 1) % 4], c[(k + 2) % 4]
            return self.arrow_cursor(bx - ax, by - ay)
        if kind == "inside" and self.tool_now() == "select":
            return "fleur"
        return {"select": SELECT_CURSOR, "text": "xterm"}.get(self.tool_now(), "crosshair")

    @staticmethod
    def arrow_cursor(dx, dy):
        """Double-arrow cursor name closest to the screen direction (dx, dy)."""
        a = math.degrees(math.atan2(-dy, dx)) % 180
        return ("size_we", "size_ne_sw", "size_ns", "size_nw_se")[int((a + 22.5) // 45) % 4]

    def set_cursor(self, name):
        if getattr(self, "_cursor", None) != name:
            self._cursor = name
            try:
                self.config(cursor=name)
            except tk.TclError:  # select pointer file unreadable: plain arrow
                self.config(cursor="arrow" if name == SELECT_CURSOR else "fleur")

    @staticmethod
    def grid_aligned(pts):
        """True when the box is not turned or skewed (corners can sit on the grid)."""
        (b0, p0), (b1, p1), (b2, p2) = pts
        flat = lambda db, dp: abs(db) < 1e-9 or abs(dp) < 1e-9
        return flat(b1 - b0, p1 - p0) and flat(b2 - b0, p2 - p0)

    def row_lines(self, sh, orig):
        """(box, on_lines) when a resize starts: on_lines is True for an upright custom box (top and bottom stay on the
        lines; off-line ones get their dragged side snapped, user 2026-11-24); live drawings, text, pasted notes and Hz
        bass stay as they are."""
        if (not sh or sh.get("kind") != "custom" or sh.get("text") or "notes" in sh or sh.get("hz")
                or not self.grid_aligned(orig)):
            return orig, False
        ps = sorted({p for _, p in orig})
        if len(ps) != 2:
            return orig, False
        if all(abs(p - math.floor(p) - 0.5) < 1e-9 for p in ps) or even_on(sh):
            return orig, True  # Even steps: sides go on the lines anyway.
        # Off the lines (key middles or Shift-moved): only the dragged side snaps to a line (user 2026-11-24).
        return orig, box_drawn(sh)

    def keep_rows(self, orig, k, box):
        """Ctrl corner resize of a box on the lines: height snaps to whole keys (keep_aspect), width follows."""
        c0, c1 = self.custom_corners({"pts": orig}), self.custom_corners({"pts": box})
        stay, moved = c0[(k + 2) % 4], c1[k]
        w, h = abs(c0[1][0] - c0[0][0]) * self.sx, abs(c0[3][1] - c0[0][1]) * self.sy
        if w < 1e-9 or h < 1e-9:
            return box
        return self.resize_custom(orig, k, self.keep_aspect(stay, moved, w / h), False)

    def row_edge(self, orig, k, side, e):
        """Line past the mouse's key for a dragged top or bottom (at least one key tall); None if not a top or
        bottom."""
        c = self.custom_corners({"pts": orig})
        hp = c[k][1] if not side else (c[k][1] + c[(k + 1) % 4][1]) / 2
        ps = sorted({p for _, p in orig})
        if not any(abs(hp - p) < 1e-9 for p in ps):
            return None
        stay = ps[1] if abs(hp - ps[0]) < 1e-9 else ps[0]
        key = self.event_pt(e)[1]  # key middle, snapped
        return key + 0.5 if key > stay else key - 0.5

    def resize_point(self, orig, k, side, start, e):
        """New (beat, pitch) of the dragged corner or side; grid boxes snap, turned or skewed ones move by whole steps;
        Shift = free. Pasted notes / images: top and bottom snap between key rows (on a row's middle its notes came and
        went, user)."""
        if self.grid_aligned(orig):
            pt = self.event_pt(e)
            sh = self.app.selected()
            if sh and sh.get("kind") == "custom" and "notes" in sh and self.app.snap_beats() and not e.state & SHIFT:
                y = min(max(e.y, self.ruler_h), self.winfo_height())
                _, lo, hi = self.room_edges()
                pt[1] = min(max(round(self.y2p(y) - 0.5) + 0.5, lo - 0.5), hi + 0.5)
            elif getattr(self, "resize_rows", False) and self.app.snap_beats() and not e.state & SHIFT:
                edge = self.row_edge(orig, k, side, e)  # a line-bound box stays on its lines
                if edge is not None:
                    pt[1] = edge
            return pt
        c = self.custom_corners({"pts": orig})
        b, p = c[k] if not side else [(c[k][i] + c[(k + 1) % 4][i]) / 2 for i in (0, 1)]
        db, dp = self.drag_steps(start, e)
        return [b + db, p + dp]

    def drag_steps(self, start, e):
        """Mouse move since start (beats, keys): whole grid steps / keys unless Shift is held."""
        pt = self.event_pt(e, snap=False)
        db, dp = pt[0] - start[0], pt[1] - start[1]
        sb = self.app.snap_beats()
        if sb and not e.state & SHIFT:
            db, dp = round(db / sb) * sb, round(dp)
        return db, dp

    def resize_custom(self, orig, k, pt, keep_shape, side=False):
        """Frame with corner k (or side k: 0 bottom, 1 right, 2 top, 3 left) dragged to pt (beats, pitch); keep_shape
        keeps the width and height."""
        if side:
            cu, cv, lock = ((0, 0, "u"), (1, 0, "v"), (0, 1, "u"), (0, 0, "v"))[k]
        else:
            cu, cv, lock = (0, 1, 1, 0)[k], (0, 0, 1, 1)[k], None
        return self._resize(orig, cu, cv, lock, pt, keep_shape and not side)

    def _resize(self, orig, cu, cv, lock, pt, keep_shape):
        """Frame from the dragged corner (cu, cv: 0 or 1 in the box); lock "u" / "v" keeps that size."""
        p0, pu, pv = (self.to_su(*q) for q in orig)
        U, V = (pu[0] - p0[0], pu[1] - p0[1]), (pv[0] - p0[0], pv[1] - p0[1])
        lu, lv = math.hypot(*U), math.hypot(*V)
        eu = (U[0] / lu, U[1] / lu) if lu > 1e-9 else (1.0, 0.0)
        ev = (V[0] / lv, V[1] / lv) if lv > 1e-9 else (-eu[1], eu[0])
        ou, ov = 1 - cu, 1 - cv
        opp = (p0[0] + ou * U[0] + ov * V[0], p0[1] + ou * U[1] + ov * V[1])
        m = self.to_su(*pt)
        d = (m[0] - opp[0], m[1] - opp[1])
        # d in steps along the box's sides (not at right angles when skewed)
        det = eu[0] * ev[1] - eu[1] * ev[0]
        if abs(det) < 1e-9:
            return copy.deepcopy(orig)
        a = (d[0] * ev[1] - d[1] * ev[0]) / det * (cu - ou)  # new width, signed: dragging past the other side mirrors
        # it
        b = (eu[0] * d[1] - eu[1] * d[0]) / det * (cv - ov)
        if lock == "u":
            a = lu
        elif lock == "v":
            b = lv
        if keep_shape and lu > 1e-9 and lv > 1e-9:
            ratio = lu / lv
            if abs(a) > abs(b) * ratio:
                b = math.copysign(abs(a) / ratio, b or 1)
            else:
                a = math.copysign(abs(b) * ratio, a or 1)
        nu, nv = (eu[0] * a, eu[1] * a), (ev[0] * b, ev[1] * b)
        n0 = (opp[0] - ou * nu[0] - ov * nv[0], opp[1] - ou * nu[1] - ov * nv[1])
        return tidy([self.from_su(*n0), self.from_su(n0[0] + nu[0], n0[1] + nu[1]),
                     self.from_su(n0[0] + nv[0], n0[1] + nv[1])])

    def skew_custom(self, orig, k, db, dp):
        """Frame with side k slid along itself by the part of (db, dp) running along it, on screen; the opposite side
        stays."""
        corners = [self.to_su(*q) for q in self.custom_corners({"pts": orig})]
        (ax, ay), (bx, by) = corners[k], corners[(k + 1) % 4]
        ll = math.hypot(bx - ax, by - ay)
        if ll < 1e-9:
            return copy.deepcopy(orig)
        mx, my = self.to_su(db, dp)
        t = (mx * (bx - ax) + my * (by - ay)) / ll / ll
        d = self.from_su(t * (bx - ax), t * (by - ay))
        moved = ((0, 1), (1,), (2,), (0, 2))[k]  # frame points on side k
        return tidy([[b + d[0], p + d[1]] if i in moved else list(orig[i]) for i, (b, p) in enumerate(orig)])

    def turn_custom(self, orig, angle):
        """Frame turned by angle (radians, clockwise on screen) around the box middle."""
        pts = [self.to_su(*q) for q in orig]
        (x0, y0), (x1, y1), (x2, y2) = pts
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        c, s = math.cos(-angle), math.sin(-angle)  # screen y points down, pitch up
        return tidy([self.from_su(cx + (x - cx) * c - (y - cy) * s, cy + (x - cx) * s + (y - cy) * c)
                     for x, y in pts])

    def screen_angle(self, sh_pts, x, y):
        """Mouse angle around the box middle, clockwise on screen."""
        (b1, p1), (b2, p2) = sh_pts[1], sh_pts[2]
        return math.atan2(y - self.p2y((p1 + p2) / 2), x - self.t2x((b1 + b2) / 2))

    def keep_aspect(self, start, pt, aspect):
        """pt moved so the box from start keeps the drawing's aspect on screen; a start on a key line rounds the height
        OUT to whole keys, so the top lands on a line (a top off the line grazed a row: stray notes, 2026-11-20)."""
        dx, dy = (pt[0] - start[0]) * self.sx, (pt[1] - start[1]) * self.sy
        if abs(dx) > abs(dy) * aspect:
            dy = math.copysign(abs(dx) / aspect, dy or 1)
        else:
            dx = math.copysign(abs(dy) * aspect, dx or 1)
        b0, lo, hi = self.room_edges()  # beat 0 and the keys, or the Space past them
        if abs(start[1] - math.floor(start[1]) - 0.5) < 1e-9:
            keys = max(1, math.ceil(abs(dy) / self.sy - 1e-6))
            top = start[1] + math.copysign(keys, dy or 1)
            top = min(max(top, lo - 0.5), hi + 0.5)  # at the keys' ends: their outer lines
            keys = abs(top - start[1])
            dx = math.copysign(keys * self.sy * aspect, dx or 1)
            return [max(b0, start[0] + dx / self.sx), top]
        return [max(b0, start[0] + dx / self.sx), min(max(start[1] + dy / self.sy, lo), hi)]

    def draw_custom_box(self, sh):
        """Draw the selected custom shape's box: dashed outline, side and corner handles."""
        corners = [(self.t2x(b), self.p2y(p)) for b, p in self.custom_corners(sh)]
        self.create_polygon(*[c for pt in corners for c in pt], fill="", outline=look.HANDLE, dash=(4, 3))
        r, m = 4 * self.scale, 3 * self.scale
        for k, (x, y) in enumerate(corners):
            nx, ny = corners[(k + 1) % 4]
            mx, my = (x + nx) / 2, (y + ny) / 2  # side handles: drag to move that side
            self.create_rectangle(mx - m, my - m, mx + m, my + m, fill=look.HANDLE_FILL, outline=look.HANDLE)
        for x, y in corners:
            self.create_rectangle(x - r, y - r, x + r, y + r, fill=look.HANDLE_FILL, outline=look.HANDLE, width=2)
