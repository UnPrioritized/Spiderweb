"""The piano roll's part of Recolour's Warp (notes/warp.py, window/warp_window.py; user 2026-11-09, PLAN.md stage C):
while the Warp window is open, each selected shape Recolour can change shows its grid over its colour box (flipped /
turned with the shape, like the Stir's Centre point: recolour.centre_spot). Smooth = the bent curves the colours
follow, Straight cells = straight lines between the points. A shape without a Warp shows a flat grid with the
window's picks; its first drag takes them.
Press a point + drag = that point moves (anywhere, past the shape's box too: user 2026-11-09; colours from outside
follow At the edges). The REAL new colours show while dragging, like the Liquify brush: only the notes whose colour
changed are worked out and painted (roll_liquify's Live machinery, the Warp's turned-round map standing in for a
Liquify's map); where that can't follow (a Liquify on the shape too, few notes, Single channel...) every note is made
again at most every LIVE_MS. Let go = ONE undo step (pushed at the first real move: a click alone leaves none). Esc
mid-drag = the point back, no step. Ctrl+Z mid-drag = ends as if let go, then that step is taken back. With the window
open a press on a shape off a point never moves it: an unselected shape gets selected, a selected one stays.
MIRROR (window dropdown, user 2026-11-09, PLAN C3 + C5): each drag move sets the dragged point's twins across the
grid's middle line(s) AS SHOWN ON THE PIANO ROLL (a turned shape: the box's other way; warp_axes), offsets mirrored;
Half turn = the point opposite through the middle, offsets turned round. A point on a mirror line keeps 0 across it
(slides along it only); the middle point in 4-way / Half turn is LOCKED (a cross; a press moves nothing, no step);
twins jump to the mirrored spot at the first move (a lopsided grid stays as it is until then). Look: mirror lines /
Half turn's circle-with-dot ON TOP of the grid in the accent with a dark edge, points over them, the hovered /
dragged point's twins lit in the accent (wp_hover, set by pianoroll.hover_cursor), the dragged point last.
CURVE HANDLES (PLAN.md "Warp curve handles" B, user 2026-11-09; maths in notes/warp.py): the point clicked last
(wp_pick) shows its handles + the facing handle of each neighbour, drawn like the Curve tool's (a line on a white
edge, a solid dot). Dragging one = the point's opposite handle turns along (keeps its length as seen); Alt = this
one alone, the point becomes a corner; right-click = back where it sits untouched (one undo step). The nearer of a
point and a handle is grabbed (a tie: the point). Mirror modes: the twins' handles copy the dragged point's
(warp_mirror_handles), exactly mirrored; on a mirror line the mirror wins over the pairing.
SPLIT (PLAN.md "Warp Split" B, user 2026-11-09): the window's Split button picked = the next left click on a grid adds
the line(s) through the grid spot shown there (warp_param: the bend turned round), mirrored with the Mirror pick, one
undo step, the button lets go (also after a refused click: status line). Right-click on a grid = its own short menu
(split across / down / both here, Remove this line on an inner line). Delete with a point picked = the inner lines
through it go (never the shape; a corner: nothing; only with ONE shape selected). The picked point is kept by where
its lines are, so it follows a split and comes back with an undo (warp_set_pick).
SEVERAL POINTS (PLAN.md "Warp several points + presets" A, user 2026-11-10: the piano roll's way): Ctrl+click = a point
added / taken out (let go without a move); a box dragged from an empty spot inside a grid picks its points (Ctrl: added;
a click alone = none); Esc = none (the next Esc deselects). Dragging any picked point moves them all by its amount
(warp_group: one per mirror family, the locked middle left out; warp_moved); a plain click on one of several = only it.
Handles only with ONE picked. Delete = the lines through all of them. Arrow keys (the piano roll has the keyboard) =
1 px on screen (Shift 10), presses within NUDGE_S = one undo step. Picked points drawn filled."""

import time

import numpy as np

from files.lang import tr
from notes import warp as wp_
from notes.recolour import KEEP, box_of, can_recolour, centre_at, centre_spot, clean_recolour, new_seed, ordered
from roll.roll_shared import ALT, CTRL, SHIFT, draw_boxes
from window import look

GRAB = 8  # px
STEPS = 8  # min pieces per cell of a curved line; more on big cells (PIECE_PX)
PIECE_PX = 6.0  # px on screen per straight piece of a curved line
MOST_PIECES = 2000
LIVE_MS = 30  # ms between note redraws while dragging, when not shown live
MOST_GRIDS = 8  # beyond this, only the first shapes get a grid
NUDGE_S = 1.0  # seconds: arrow nudges this close together = one undo step


def nudged_beat(b, db, ppq):
    """Beat b moved by db -> new beat; beats on a tick stay on a tick (no drift), others move as they are."""
    t = b * ppq
    if abs(t - round(t)) < 1e-6:
        return (round(t) + round(db * ppq)) / ppq + 0.0
    return round(b + db, 9) + 0.0
NUDGE_REST_MS = 300  # ms after the last arrow press: the notes catch up then


class WarpGrid:
    def warp_on(self):
        return getattr(self.app, "warp_window", None) is not None

    # ---- where things are

    def warp_grids(self):
        """Grid dicts {sh, made, wp, P} of the selected shapes Recolour can change (no Warp yet: flat grid from the
        window's picks); P = raw offsets, rows + 1 by cols + 1 by 2."""
        w = self.app.warp_window
        st = getattr(self, "wp", None)
        out = []
        for sh in self.app.recolour_targets()[:MOST_GRIDS]:
            if st and st["sh"] is sh:
                out.append(st["g"])
                continue
            made = self.stir_made(sh, "warp")
            if made is None:
                continue
            got = (made[0] or {}).get("warp")
            if got:
                g = wp_.full(got)
            else:
                g = wp_.full(dict(wp_.empty(w.cols, w.rows), smooth=w.smooth, edge=w.edge, edges=w.edges,
                                     folds=w.folds, **w.kind_picks(sh)))
            out.append({"sh": sh, "made": made, "wp": g, "P": wp_.offsets(g, strength=False)})
        return out

    @staticmethod
    def warp_factor(g):
        """Share of a point's offset the colours move by (Strength %; 0 counts as 100 %)."""
        s = g["wp"]["strength"] / 100.0
        return s if s > 0 else 1.0

    def warp_screen(self, made, u, v):
        """Box spots (u, v), 0..1 (past it too) -> screen x, y arrays."""
        rc, notes, own, _ = made
        u, v = np.asarray(u, np.float64), np.asarray(v, np.float64)
        B = box_of(notes)
        t, k = centre_spot(rc, notes, own, [100 * u, 100 * v])
        if B[3] == B[2] and not (rc.get("frame") or (1, 0))[1]:  # one-key box: v runs across the key, as the brush does
            k = B[2] - 0.5 + v
        x, y = self.to_xy((np.asarray(t, np.float64) / self.app.ppq, np.asarray(k, np.float64)))
        return np.asarray(x, np.float64), np.asarray(y, np.float64)

    def warp_unit(self, made, x, y):
        """Screen (x, y) -> (u, v) in the colour box."""
        rc, notes, own, _ = made
        b, p = self.from_xy(x, y)
        c = centre_at(rc, notes, own, b * self.app.ppq, p, one_key=True)
        return c[0] / 100.0, c[1] / 100.0

    def warp_points(self, g):
        """Screen (x, y) of every grid point, row by row from the bottom left."""
        c, r = wp_.size(g["wp"])
        jj, ii = np.mgrid[0:r + 1, 0:c + 1]
        P = g["P"] * self.warp_factor(g) if g["wp"]["strength"] > 0 else g["P"]
        X, Y = wp_.lines(g["wp"])  # split grid: lines where the split put them
        u, v = X[ii].ravel() + P[..., 0].ravel(), Y[jj].ravel() + P[..., 1].ravel()
        return self.warp_screen(g["made"], u, v)

    def warp_pieces(self, g, X, Y):
        """Pieces across and up per cell for curved lines: about one per PIECE_PX on screen (user 2026-11-09: no corners
        on zoomed-in curves); at least STEPS, at most MOST_PIECES a line."""
        c, r = wp_.size(g["wp"])
        x, y = self.warp_points(g)
        x, y = x.reshape(r + 1, c + 1), y.reshape(r + 1, c + 1)
        jj, ii = np.mgrid[0:r + 1, 0:c + 1]
        x0, y0 = self.warp_screen(g["made"], X[ii].ravel(), Y[jj].ravel())  # unbent grid, for the bulge's size too
        x0, y0 = x0.reshape(r + 1, c + 1), y0.reshape(r + 1, c + 1)
        out = []
        for ax in (1, 0):  # across along rows, up along columns
            n = c if ax == 1 else r
            far = max(float(np.hypot(np.diff(a, axis=ax), np.diff(b, axis=ax)).max()) for a, b in ((x, y), (x0, y0)))
            out.append(int(min(max(STEPS, np.ceil(far / PIECE_PX)), max(STEPS, MOST_PIECES // n))))
        return out[0], out[1]

    def warp_lines(self, g):
        """Screen lines [[x0, y0, x1, y1, ...], ...]: rows, then columns. Smooth = bent curves; Straight cells =
        straight segments."""
        c, r = wp_.size(g["wp"])
        # curve handles dragged: the bend is read from the handles, drawn like Smooth
        P, smooth = (wp_.shape_of(dict(g["wp"], pts=np.asarray(g["P"]).reshape(-1, 2).tolist()), strength=False)
                     if wp_.netted(g["wp"]) else (g["P"], g["wp"]["smooth"]))
        P = P * (self.warp_factor(g) if g["wp"]["strength"] > 0 else 1.0)
        X, Y = wp_.lines(g["wp"])
        ku, kv = self.warp_pieces(g, X, Y) if smooth else (1, 1)
        su, sv = ku * c, kv * r  # pieces along a row / a column
        tu, tv = np.linspace(0.0, 1.0, su + 1), np.linspace(0.0, 1.0, sv + 1)
        if g["wp"].get("xs") is not None:  # split grid: same piece count in each cell, wide or thin
            tu = np.append((X[:-1, None] + np.arange(ku)[None] / ku * np.diff(X)[:, None]).ravel(), 1.0)
        if g["wp"].get("ys") is not None:
            tv = np.append((Y[:-1, None] + np.arange(kv)[None] / kv * np.diff(Y)[:, None]).ravel(), 1.0)
        # rows: v fixed, u along; columns: u fixed, v along
        u = np.concatenate([np.tile(tu, r + 1), np.repeat(np.arange(c + 1) / c if g["wp"].get("xs") is None else X,
                                                          sv + 1)])
        v = np.concatenate([np.repeat(np.arange(r + 1) / r if g["wp"].get("ys") is None else Y, su + 1),
                            np.tile(tv, c + 1)])
        d = wp_.bend_at(P, u, v, smooth, wp_.uneven(g["wp"]))
        x, y = self.warp_screen(g["made"], u + d[:, 0], v + d[:, 1])
        xy = np.empty(2 * len(x))
        xy[0::2], xy[1::2] = x, y
        xy = xy.tolist()
        a, b = 2 * (su + 1), 2 * (sv + 1)
        rows = [xy[i * a:(i + 1) * a] for i in range(r + 1)]
        k = (r + 1) * a
        return rows + [xy[k + i * b:k + (i + 1) * b] for i in range(c + 1)]

    def warp_axes(self, made):
        """Box u runs sideways on screen (False: turned, u runs up / down)."""
        x, y = self.warp_screen(made, [0.0, 1.0, 0.5, 0.5], [0.5, 0.5, 0.0, 1.0])
        return abs(x[1] - x[0]) + abs(y[3] - y[2]) >= abs(y[1] - y[0]) + abs(x[3] - x[2])

    def warp_mirror(self, g):
        """(across u = 0.5, across v = 0.5, half turn) from the Mirror pick; a turned shape swaps the two lines. Half
        turn = round the middle."""
        w = getattr(self.app, "warp_window", None)
        mode = w.mirrored() if w else "off"
        if mode == "half":
            return False, False, True
        side, up = mode in ("side", "both"), mode in ("up", "both")
        if not (side or up):
            return False, False, False
        return ((side, up) if self.warp_axes(g["made"]) else (up, side)) + (False,)

    @staticmethod
    def warp_locked(c, r, j, i, mu, mv, half):
        """Point (j, i) can't move: the middle point in 4-way or Half turn."""
        return (half or (mu and mv)) and 2 * i == c and 2 * j == r

    @staticmethod
    def warp_twin_spots(c, r, j, i, mu, mv, half):
        """Twin points that move with (j, i), not itself."""
        if half:
            out = [(r - j, c - i)]
        else:
            out = ([(j, c - i)] if mu else []) + ([(r - j, i)] if mv else []) + ([(r - j, c - i)] if mu and mv else [])
        return [s for s in dict.fromkeys(out) if s != (j, i)]

    @staticmethod
    def warp_twins(P, j, i, new, mu, mv, half=False):
        """Set point (j, i) to offsets new and its mirror twins in P, in place. A point on a mirror line keeps 0 across
        it; Half turn's middle stays."""
        r, c = P.shape[0] - 1, P.shape[1] - 1
        dx, dy = new
        if half:
            if 2 * i == c and 2 * j == r:
                dx = dy = 0.0
            P[j, i] = (dx, dy)
            P[r - j, c - i] = (-dx, -dy)
            return P
        if mu and 2 * i == c:
            dx = 0.0
        if mv and 2 * j == r:
            dy = 0.0
        P[j, i] = (dx, dy)
        if mu:
            P[j, c - i] = (-dx, dy)
        if mv:
            P[r - j, i] = (dx, -dy)
        if mu and mv:
            P[r - j, c - i] = (-dx, -dy)
        return P

    def warp_point_locked(self, g, i):
        """Point i of grid g can't move under the current Mirror pick."""
        c, r = wp_.size(g["wp"])
        j, i = divmod(i, c + 1)
        return self.warp_locked(c, r, j, i, *self.warp_mirror(g))

    # ---- curve handles

    def warp_cur(self, g):
        """Grid g's Warp with its current points."""
        return dict(g["wp"], pts=np.asarray(g["P"], np.float64).reshape(-1, 2).tolist())

    def warp_shape_place(self, sh):
        """sh's index in the shape list, or None."""
        return next((n for n, s in enumerate(self.app.shapes) if s is sh), None)

    def warp_sel_sig(self):
        """Selection signature: the selected shapes' places in the list, and the shape count."""
        return tuple(sorted(self.app.sels)), len(self.app.shapes)

    def warp_set_pick(self, g, i):
        """Only point i picked (its handles show)."""
        self.warp_set_picks(g, [i])

    def warp_set_picks(self, g, ks):
        """Picks points ks of grid g (user 2026-11-10: several at once; one shows its handles). Kept as the shape's
        place, the box spots of their grid lines and the selection, so undo, redo and splits keep them. Any other
        selection or shape change, a size change, closing the window or Open / New drops them."""
        ks = [k for k in dict.fromkeys(int(k) for k in ks) if not self.warp_point_locked(g, k)]
        if not ks:
            self.wp_pick = None
            return
        c, _ = wp_.size(g["wp"])
        X, Y = wp_.lines(g["wp"])
        self.wp_pick = {"place": self.warp_shape_place(g["sh"]),
                        "ats": [(float(X[k % (c + 1)]), float(Y[k // (c + 1)])) for k in ks],
                        "sig": self.warp_sel_sig()}

    def warp_drop_pick(self):
        self.wp_pick = None

    def warp_check_pick(self):
        """Drop the pick when the selection or shape list changed since it was made."""
        p = getattr(self, "wp_pick", None)
        if p and p["sig"] != self.warp_sel_sig():
            self.wp_pick = None

    def warp_picks_of(self, g):
        """Picked point numbers of grid g ([] if none, or their lines are gone from it)."""
        self.warp_check_pick()
        p = getattr(self, "wp_pick", None)
        if not p or p["place"] is None or p["place"] != self.warp_shape_place(g["sh"]):
            return []
        X, Y = wp_.lines(g["wp"])
        out = []
        for ax, ay in p["ats"]:
            i = np.flatnonzero(np.abs(X - ax) < 1e-7)
            j = np.flatnonzero(np.abs(Y - ay) < 1e-7)
            if len(i) and len(j):
                k = int(j[0]) * len(X) + int(i[0])
                if not self.warp_point_locked(g, k):  # the locked middle is never picked
                    out.append(k)
        return out

    def warp_pick_of(self, g):
        """The one picked point of grid g, or None. Several picked = no handles (my pick, user ok 2026-11-10)."""
        ks = self.warp_picks_of(g)
        return ks[0] if len(ks) == 1 else None

    def warp_handle_list(self, g):
        """[(point, side)] of the handles shown: the picked point's own, and each neighbour's facing it."""
        k0 = self.warp_pick_of(g)
        if k0 is None:
            return []
        c, r = wp_.size(g["wp"])
        i, j = k0 % (c + 1), k0 // (c + 1)
        out = []
        for s, (di, dj) in enumerate(wp_.SIDES):
            if wp_.side_ok(i, j, s, c, r):
                out.append((k0, s))
                out.append(((j + dj) * (c + 1) + i + di, s ^ 1))
        return out

    def warp_box_spot(self, g, k):
        """Point k of grid g in box units, as shown."""
        c, r = wp_.size(g["wp"])
        f = self.warp_factor(g)
        p = np.asarray(g["P"], np.float64).reshape(-1, 2)[k]
        X, Y = wp_.lines(g["wp"])
        return np.array([X[k % (c + 1)] + p[0] * f, Y[k // (c + 1)] + p[1] * f])

    def warp_handle_spots(self, g):
        """[(point, side, handle x, y, point x, y)] on screen."""
        hl = self.warp_handle_list(g)
        if not hl:
            return []
        c, r = wp_.size(g["wp"])
        V, _ = wp_.handle_vecs(self.warp_cur(g))
        a = np.array([self.warp_box_spot(g, k) for k, s in hl])
        h = a + np.array([V[k // (c + 1), k % (c + 1), s] for k, s in hl])
        x, y = self.warp_screen(g["made"], np.concatenate([h[:, 0], a[:, 0]]), np.concatenate([h[:, 1], a[:, 1]]))
        n = len(hl)
        return [(k, s, float(x[m]), float(y[m]), float(x[n + m]), float(y[n + m])) for m, (k, s) in enumerate(hl)]

    def warp_handle_hit(self, x, y, grids=None):
        """(grid, point, side, distance) of the nearest handle within GRAB px, or None."""
        if not self.warp_on():
            return None
        best = None
        for g in (self.warp_grids() if grids is None else grids):
            for k, s, hx, hy, _, _ in self.warp_handle_spots(g):
                d = float(np.hypot(hx - x, hy - y))
                if d <= GRAB * self.scale and (best is None or d < best[3]):
                    best = (g, k, s, d)
        return best

    def warp_scale(self, made):
        """Screen px per box unit across and up (turned shapes: their own ways)."""
        x, y = self.warp_screen(made, [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
        return float(np.hypot(x[1] - x[0], y[1] - y[0])), float(np.hypot(x[2] - x[0], y[2] - y[0]))

    @staticmethod
    def warp_mirror_handles(wp, k, s, mu, mv, half):
        """wp with point k's handles copied to its mirror twins. s = the handle just moved or put back (None: a point
        drag); on a mirror line the mirror wins over the pairing. Offsets kept within MOST_MOVE."""
        c, r = wp_.size(wp)
        i, j = k % (c + 1), k // (c + 1)
        H = {(e[0], e[1]): [float(e[2]), float(e[3])] for e in wp.get("h", ())}
        corners = set(wp.get("corners", ()))
        ways = [(True, True)] if half else ([(True, False)] if mu else []) + ([(False, True)] if mv else []) + (
            [(True, True)] if mu and mv else [])

        def twin(fu, fv):
            return (r - j if fv else j) * (c + 1) + (c - i if fu else i)

        def side(q, fu, fv):
            return q ^ 1 if (fu and q < 2) or (fv and q >= 2) else q

        def flip(d, fu, fv):
            return [-d[0] if fu else d[0], -d[1] if fv else d[1]]
        if s is not None:
            for fu, fv in ways:
                if twin(fu, fv) != k:
                    continue
                for q in range(4):  # a handle that is its own twin: 0 across the line
                    if side(q, fu, fv) == q and (k, q) in H:
                        H[(k, q)] = [0.0 if fu else H[(k, q)][0], 0.0 if fv else H[(k, q)][1]]
            for fu, fv in ways:
                q = side(s, fu, fv)
                if twin(fu, fv) != k or q == s:
                    continue
                if (k, s) in H:
                    H[(k, q)] = flip(H[(k, s)], fu, fv)
                else:
                    H.pop((k, q), None)
        for fu, fv in ways:
            t = twin(fu, fv)
            if t == k:
                continue
            for q in range(4):
                H.pop((t, side(q, fu, fv)), None)
                if (k, q) in H:
                    H[(t, side(q, fu, fv))] = flip(H[(k, q)], fu, fv)
            if k in corners:
                corners.add(t)
            else:
                corners.discard(t)
        m = wp_.MOST_MOVE
        out = {key: v for key, v in wp.items() if key not in ("h", "corners")}
        if H:
            out["h"] = [[a, b] + [min(max(v, -m), m) + 0.0 for v in H[(a, b)]] for a, b in sorted(H)]
            if corners:
                out["corners"] = sorted(corners)
        return out

    def warp_right(self, e):
        """Right-click on a handle: back to untouched (one undo step, twins too). True when on a handle."""
        if not self.warp_on():
            return False
        got = self.warp_handle_hit(e.x, e.y)
        if got is None:
            return False
        g, k, s, _ = got
        if not any((h[0], h[1]) == (k, s) for h in g["wp"].get("h", ())):
            return True  # untouched already: nothing to do
        self.app.push_undo(name=tr("warp.undo_handle_back"))
        wp = wp_.reset_handle(self.warp_cur(g), k, s)
        wp = self.warp_mirror_handles(wp, k, s, *self.warp_mirror(g))
        if not any(h[0] == k for h in wp.get("h", ())) and k in wp.get("corners", ()):
            # point on a mirror line: the mirroring took its twin handle
            wp = self.warp_mirror_handles(wp_.smooth_point(wp, k), k, None, *self.warp_mirror(g))
        if wp.get("on") is False:
            wp["on"] = True
        self.warp_apply({"sh": g["sh"], "g": dict(g, wp=wp)}, now="late")  # made in the background on big projects
        self.app.sync_recolour()
        self.app.schedule_autosave()
        self.redraw()
        return True

    def warp_hover(self, x, y):
        """Mouse moved: remember the point under it, redraw when it changes (its twins light up). Returns warp_hit's
        answer."""
        grids = self.warp_grids() if self.warp_on() else []
        got = self.warp_hit(x, y, grids, dist=True) if grids else None
        hd = self.warp_handle_hit(x, y, grids) if grids else None
        if hd and (got is None or hd[3] < got[2]):
            got = None
        self.wp_hover_h = (id(hd[0]["sh"]), hd[1], hd[2]) if hd and got is None else None
        got = got[:2] if got else None
        key = (id(got[0]["sh"]), got[1]) if got else None
        self.wp_hover_locked = bool(got) and self.warp_point_locked(*got)
        if key != getattr(self, "wp_hover", None):
            self.wp_hover = key
            self.draw_warp_grid()
        return got

    def warp_leave(self, e=None):
        """Mouse left: forget the hovered point."""
        self.wp_hover_h = None
        if getattr(self, "wp_hover", None) is not None:
            self.wp_hover = None
            self.wp_hover_locked = False
            self.draw_warp_grid()

    def warp_hit(self, x, y, grids=None, dist=False):
        """(grid, point number) of the nearest point within GRAB px, or None (dist: adds the distance)."""
        if not self.warp_on():
            return None
        best = None
        for g in (self.warp_grids() if grids is None else grids):
            px, py = self.warp_points(g)
            d = np.hypot(px - x, py - y)
            i = int(np.argmin(d))
            if d[i] <= GRAB * self.scale and (best is None or d[i] < best[2]):
                best = (g, i, float(d[i]))
        return best if dist or not best else best[:2]

    def warp_grab(self, x, y, grids=None):
        """What a press grabs: ("point", grid, number), ("handle", grid, point, side) or None; a tie goes to the
        point."""
        grids = self.warp_grids() if grids is None else grids
        pt = self.warp_hit(x, y, grids, dist=True)
        hd = self.warp_handle_hit(x, y, grids)
        if hd and (pt is None or hd[3] < pt[2]):
            return ("handle",) + hd[:3]
        return ("point",) + pt[:2] if pt else None

    # ---- split (PLAN.md "Warp Split" B)

    def warp_split_mode(self):
        """Picked Split button: "across", "down", "both" or ""."""
        w = getattr(self.app, "warp_window", None)
        return w.split_mode if w else ""

    def warp_split_off(self):
        """Let go of the Split button. True when one was picked."""
        w = getattr(self.app, "warp_window", None)
        if not w or not w.split_mode:
            return False
        w.set_split("")
        return True

    def warp_param(self, g, x, y):
        """Grid spot (box units, before the bend) shown at screen (x, y), or None when off the grid."""
        u, v = self.warp_unit(g["made"], x, y)
        P, smooth = wp_.shape_of(self.warp_cur(g), strength=False)
        bx, by = wp_._solve(P * self.warp_factor(g), np.array([u], np.float64), np.array([v], np.float64), smooth,
                            None, wp_.uneven(g["wp"]))
        s = float(bx[0]), float(by[0])
        return s if 0.0 < s[0] < 1.0 and 0.0 < s[1] < 1.0 else None

    def warp_split_ways(self, g, mode):
        """"x" = a line up the box, "y" = one across it; Split mode's ways as seen on screen."""
        side = self.warp_axes(g["made"])  # u runs sideways on screen
        return {"across": ["y" if side else "x"], "down": ["x" if side else "y"], "both": ["x", "y"]}[mode]

    def warp_split_at(self, x, y, mode, say=True):
        """Split at screen (x, y): new line(s) through that spot, mirrored with the Mirror pick; one undo step; no fit =
        status line. True when a grid was there."""
        for g in self.warp_grids():
            s = self.warp_param(g, x, y)
            if s is None:
                continue
            got = self.warp_split(g, s, mode)
            if got is None:
                if say:
                    self.app.status.config(text=tr("warp.split_no"))
                return True
            self.warp_commit(g, got, tr("warp.undo_split"))
            return True
        return False

    def warp_split(self, g, s, mode):
        """Grid g's Warp with the split line(s) at spot s, or None when none fits."""
        mu, mv, half = self.warp_mirror(g)
        wp, done = self.warp_cur(g), False
        for way in self.warp_split_ways(g, mode):
            mir = half or (mu if way == "x" else mv)
            got = (wp_.split_mirrored if mir else wp_.split)(wp, way, s[0] if way == "x" else s[1])
            if got is not None:
                wp, done = got, True
        return wp if done else None

    def warp_line_at(self, g, x, y):
        """(way, line number) of the nearest inner line within GRAB px, or None. way "y" = across (a row), "x" = up;
        numbered from the left / bottom edge, 1..cells-1."""
        c, r = wp_.size(g["wp"])
        best = None
        for n, ln in enumerate(self.warp_lines(g)):
            way, k, cells = ("y", n, r) if n <= r else ("x", n - r - 1, c)
            if not 1 <= k <= cells - 1 or len(ln) < 4:
                continue
            p = np.asarray(ln, np.float64).reshape(-1, 2)
            a, ab = p[:-1], np.diff(p, axis=0)
            t = np.clip(((x - a[:, 0]) * ab[:, 0] + (y - a[:, 1]) * ab[:, 1])
                        / np.maximum((ab ** 2).sum(1), 1e-12), 0.0, 1.0)
            d = float(np.hypot(a[:, 0] + t * ab[:, 0] - x, a[:, 1] + t * ab[:, 1] - y).min())
            if d <= GRAB * self.scale and (best is None or d < best[0]):
                best = (d, way, k)
        return best[1:] if best else None

    def warp_removed(self, g, wp, way, k):
        """wp without line k of way (its mirror too): (new Warp, size); a flat grid of that size when nothing is
        left."""
        mu, mv, half = self.warp_mirror(g)
        mir = half or (mu if way == "x" else mv)
        c, r = wp_.size(wp)
        n = c if way == "x" else r
        gone = 2 if mir and n - k != k else 1
        size = (c - gone, r) if way == "x" else (c, r - gone)
        got = (wp_.remove_mirrored if mir else wp_.remove_line)(wp, way, k)
        if got is None:
            got = dict(wp_.empty(*size), **{key: wp[key] for key in ("smooth", "strength", "on", "edge", "edges",
                                                                     "folds") if key in wp})
        return got, size

    def warp_remove(self, g, way, k):
        """Right-click "Remove this line": grid g's line k of way goes (mirror too); one undo step."""
        got, _ = self.warp_removed(g, self.warp_cur(g), way, k)
        self.warp_commit(g, got, tr("warp.undo_remove"))

    def warp_delete(self):
        """Delete with a picked grid point: the inner lines through it go (mirror too); one undo step. True when a point
        was picked."""
        if not self.warp_on() or getattr(self, "wp", None) or len(self.app.sels) != 1:
            return False  # 2+ selected: Delete removes shapes instead.
        for g in self.warp_grids():
            ks = self.warp_picks_of(g)
            if not ks:
                continue
            c, r = wp_.size(g["wp"])
            X, Y = wp_.lines(g["wp"])
            # found by position: each removal renumbers the rest.
            xs = sorted({float(X[k % (c + 1)]) for k in ks if 1 <= k % (c + 1) <= c - 1})
            ys = sorted({float(Y[k // (c + 1)]) for k in ks if 1 <= k // (c + 1) <= r - 1})
            wp, done = self.warp_cur(g), False
            for way, places in (("x", xs), ("y", ys)):
                for at in places:
                    L = wp_.lines(wp)[0 if way == "x" else 1]
                    hit = np.flatnonzero(np.abs(L - at) < 1e-7)
                    if not len(hit) or not 1 <= int(hit[0]) <= len(L) - 2:
                        continue  # already gone: a mirrored twin.
                    wp, _ = self.warp_removed(g, wp, way, int(hit[0]))
                    done = True
            if done:
                self.warp_commit(g, wp, tr("warp.undo_remove"))
            return True
        return False

    def warp_commit(self, g, wp, name):
        """g's shape gets Warp wp: one undo step, the picked point kept where its lines are (no handles while one of its
        lines is removed), notes made again."""
        self.app.push_undo(name=name)
        f = wp_.full(wp)
        st = {"sh": g["sh"], "g": dict(g, wp=f, P=wp_.offsets(f, strength=False))}
        if wp_.clean_warp(wp) is None:  # nothing left moved: the Warp goes, a flat grid of that size.
            w = self.app.warp_window
            w.cols, w.rows = wp_.size(f)
        self.warp_apply(st, now="late")  # background on big projects.
        self.app.sync_recolour()
        self.app.schedule_autosave()
        self.redraw()

    def warp_menu(self, e, x, y):
        """Right-click (no drag) on a shown grid: the Warp menu (split, remove a line). True when one showed."""
        if not self.warp_on():
            return False
        for g in self.warp_grids():
            s = self.warp_param(g, x, y)
            line = self.warp_line_at(g, x, y)
            if s is None and line is None:
                continue
            import tkinter as tk
            m = tk.Menu(self, tearoff=0)
            sh = g["sh"]
            for mode, key in (("across", "warp.menu_across"), ("down", "warp.menu_down"), ("both", "warp.menu_both")):
                ok = s is not None and self.warp_split(g, s, mode) is not None
                m.add_command(label=tr(key), state="normal" if ok else "disabled",
                              command=lambda mode=mode: self.warp_menu_do(sh, x, y, mode))
            if line is not None:
                m.add_separator()
                m.add_command(label=tr("warp.menu_remove"),
                              command=lambda: self.warp_menu_do(sh, x, y, None, line))
            self.warp_menu_shown = m
            try:
                m.tk_popup(e.x_root, e.y_root)
            finally:  # release the grab, as the piano roll's other menus do.
                m.grab_release()
            return True
        return False

    def warp_menu_do(self, sh, x, y, mode, line=None):
        """A Warp menu item on sh's grid as it is now (found again by the shape after an undo)."""
        g = next((g for g in self.warp_grids() if g["sh"] is sh), None) if self.warp_on() else None
        if g is None:
            return
        if line is not None:
            self.warp_remove(g, *line)
            return
        s = self.warp_param(g, x, y)
        got = self.warp_split(g, s, mode) if s is not None else None
        if got is None:
            self.app.status.config(text=tr("warp.split_no"))
            return
        self.warp_commit(g, got, tr("warp.undo_split"))

    # ---- drawing

    def draw_warp_grid(self, in_redraw=False):
        """Draw each selected shape's grid (lines, points). in_redraw: redraw stacks it under the keyboard and ruler
        itself (lowering it here then would sink it under the box squares drawn before)."""
        self.delete("wpgrid")
        if not self.warp_on() or self.sx is None:
            return
        from roll.roll_gliss import clip_polyline, clip_polyline_many
        s = self.scale
        line = max(1, round(s))
        band = line + 2 * max(1, round(s))
        room = (-10, -10, self.winfo_width() + 10, self.winfo_height() + 10)
        st = getattr(self, "wp", None)
        hover = getattr(self, "wp_hover", None)
        for g in self.warp_grids():
            pieces = [p for ln in self.warp_lines(g) for p in clip_polyline_many(ln, room)]
            for width, col in ((band, look.ROLL_BG), (line, look.WARP_GRID)):
                for p in pieces:
                    self.create_line(*p, fill=col, width=width, tags="wpgrid")
            # Mirror lines on top of the grid, in their own colour with a dark edge (user 2026-11-09 C5).
            mu, mv, half = self.warp_mirror(g)
            accent = line + 2 * max(1, round(s))
            edge = accent + 2 * max(1, round(s))
            for on, u, v in ((mu, [0.5, 0.5], [0.0, 1.0]), (mv, [0.0, 1.0], [0.5, 0.5])):
                if on:  # solid, not dashed: Windows' 2 px dashes vanished on the grid's middle line; cut to the view
                    # first.
                    x, y = self.warp_screen(g["made"], u, v)
                    for p in clip_polyline([float(x[0]), float(y[0]), float(x[1]), float(y[1])], room):
                        self.create_line(*p, fill=look.WARP_MIRROR_EDGE, width=edge, tags="wpgrid")
                        self.create_line(*p, fill=look.WARP_MIRROR, width=accent, tags="wpgrid")
            if half:  # Half turn: a small circle with a dot at the box's middle, no lines.
                x, y = self.warp_screen(g["made"], [0.5], [0.5])
                x, y, rr, d = float(x[0]), float(y[0]), 8 * s, 2.5 * s
                if room[0] < x < room[2] and room[1] < y < room[3]:
                    self.create_oval(x - rr, y - rr, x + rr, y + rr, outline=look.WARP_MIRROR_EDGE, width=edge,
                                     tags="wpgrid")
                    self.create_oval(x - rr, y - rr, x + rr, y + rr, outline=look.WARP_MIRROR, width=accent,
                                     tags="wpgrid")
                    self.create_oval(x - d, y - d, x + d, y + d, fill=look.WARP_MIRROR,
                                     outline=look.WARP_MIRROR_EDGE, width=max(1, round(s)), tags="wpgrid")
            # like the Curve tool's: lines with a white edge under the points, dots over them.
            hs = [h for h in self.warp_handle_spots(g)
                  if not (h[2] < room[0] and h[4] < room[0] or h[2] > room[2] and h[4] > room[2]
                          or h[3] < room[1] and h[5] < room[1] or h[3] > room[3] and h[5] > room[3])]
            for width, edged in ((max(3, round(3.5 * s)), True), (max(1, round(1.5 * s)), False)):
                for _, _, hx, hy, ax, ay in hs:
                    self.create_line(ax, ay, hx, hy, fill=look.HANDLE_FILL if edged else look.HANDLE, width=width,
                                     tags="wpgrid")
            px, py = self.warp_points(g)
            px, py = px.tolist(), py.tolist()
            c, rows = wp_.size(g["wp"])
            r = 4 * s
            held = st["i"] if st and st["g"] is g else None
            lead = held if held is not None else (hover[1] if hover and hover[0] == id(g["sh"]) else None)
            lit = set()
            if lead is not None and (mu or mv or half):
                j0, i0 = divmod(lead, c + 1)
                lit = {jj * (c + 1) + ii for jj, ii in self.warp_twin_spots(c, rows, j0, i0, mu, mv, half)}
            locked = None
            if (half or (mu and mv)) and c % 2 == 0 and rows % 2 == 0:
                locked = (rows // 2) * (c + 1) + c // 2
            picked = set(self.warp_picks_of(g))  # picked points filled, like the dragged one.
            last = []  # lit twins and picked / dragged points: drawn after the other points.
            for i, (x, y) in enumerate(zip(px, py)):
                if not (room[0] < x < room[2] and room[1] < y < room[3]):
                    continue
                if i != locked and (i in lit or i == held or i in picked):
                    last.append(i)
                elif i == locked:  # locked middle: a small cross, not a square to grab.
                    for a, b in ((-1, -1), (-1, 1)):
                        self.create_line(x + a * r, y + b * r, x - a * r, y - b * r, fill=look.ROLL_BG,
                                         width=line + 2 * max(1, round(s)), tags="wpgrid")
                        self.create_line(x + a * r, y + b * r, x - a * r, y - b * r, fill=look.WARP_GRID,
                                         width=line + max(1, round(s)), tags="wpgrid")
                else:
                    self.create_rectangle(x - r, y - r, x + r, y + r, outline=look.WARP_GRID, fill=look.ROLL_BG,
                                          width=line, tags="wpgrid")
            q = r + 0.5 * s
            for _, _, hx, hy, _, _ in hs:
                if room[0] < hx < room[2] and room[1] < hy < room[3]:
                    self.create_oval(hx - q, hy - q, hx + q, hy + q, fill=look.HANDLE, outline=look.HANDLE_FILL,
                                     width=max(1, round(s)), tags="wpgrid")
            for i in sorted(last, key=lambda i: (i == held, i in picked)):
                x, y = px[i], py[i]
                if i == held or (i in picked and i not in lit):
                    self.create_rectangle(x - r, y - r, x + r, y + r, outline=look.WARP_GRID, fill=look.WARP_GRID,
                                          width=line, tags="wpgrid")
                else:
                    self.create_rectangle(x - r, y - r, x + r, y + r, outline=look.WARP_MIRROR_EDGE,
                                          fill=look.WARP_MIRROR, width=line, tags="wpgrid")
        b = getattr(self, "wp_box", None)
        if b and max(abs(b["x1"] - b["x0"]), abs(b["y1"] - b["y0"])) >= 3 * s:  # box picking points: the Select box's
        # look.
            x0, x1 = sorted((b["x0"], b["x1"]))
            y0, y1 = sorted((b["y0"], b["y1"]))
            draw_boxes(self, [(x0, y0, x1, y1)], self.kb_w, self.ruler_h, s, tags="wpgrid")
        # stacking: under the keyboard and ruler, as a full redraw leaves it.
        self.tag_raise("wpgrid")
        if not in_redraw and self.find_withtag("frame"):
            self.tag_lower("wpgrid", "frame")
            for tag in ("lqbrush", "melodylit", "sustop"):
                if self.find_withtag(tag):
                    self.tag_raise(tag, "wpgrid")

    # ---- the mouse

    def warp_shape_at(self, x, y):
        """Shape a press at (x, y) picks off the grid points (never moves); None = none Recolour can change."""
        app = self.app
        i = self.shape_at(x, y, prefer_selected=False)
        if i is None and app.sel is not None and (self.hit_handle(x, y, True) is not None or self.custom_hit(x, y)):
            i = app.sel
        return i if i is not None and can_recolour(app.shapes[i]) else None

    def warp_target(self, x, y):
        """True when a press at (x, y) is the Warp's: a grid point or a shape it picks."""
        return self.warp_grab(x, y) is not None or self.warp_shape_at(x, y) is not None

    def warp_press(self, e):
        """Left press with the Warp window open: grid point dragged, or shape picked (True; with the Liquify window open
        too, shapes go to its brush: False); else the piano roll (False)."""
        if not self.warp_on():
            return False
        app = self.app
        mode = self.warp_split_mode()
        if mode:  # Split button picked: this click adds the lines, never a drag; the button lets go.
            self.warp_split_off()
            if self.warp_split_at(e.x, e.y, mode):
                self.drag = ("warp_none",)
                return True
        got = self.warp_grab(e.x, e.y)
        ctrl = bool(e.state & CTRL)
        if got is None:
            if getattr(app, "liquify_window", None) is None:
                for g in self.warp_grids():  # inside a grid, off its points: a box picks points.
                    if self.warp_param(g, e.x, e.y) is not None:  # a click alone picks none; Ctrl kept on release.
                        before = self.warp_picks_of(g) if ctrl else []
                        self.wp_box = {"sh": g["sh"], "x0": e.x, "y0": e.y, "x1": e.x, "y1": e.y, "ctrl": ctrl,
                                       "before": before}
                        self.drag = ("warp_box",)
                        return True
            if getattr(self, "wp_pick", None) is not None:  # off the grid: the picked point's handles go.
                self.warp_drop_pick()
                self.draw_warp_grid()
            if getattr(app, "liquify_window", None) is not None:
                return False
            i = self.warp_shape_at(e.x, e.y)
            if i is None:
                return False
            if i not in app.sels:
                app.select(i)
            self.drag = ("warp_none",)  # held: nothing moves; release ends it.
            return True
        if got[0] == "handle":
            return self.warp_handle_press(e, *got[1:])
        g, i = got[1:]
        picks = self.warp_picks_of(g)
        after = None  # picks after a release without a move.
        if ctrl:  # Ctrl+click adds or takes out a picked point, like shapes; held and moved, all picked points drag.
            if i in picks:
                after = [k for k in picks if k != i]
            else:
                picks = picks + [i]
                self.warp_set_picks(g, picks)
        elif i in picks and len(picks) > 1:  # picked point of several: all drag; no move = only this one.
            after = [i]
        else:
            picks = [i]
            self.warp_set_pick(g, i)  # its handles show.
        if self.warp_point_locked(g, i):  # locked middle point (4-way / Half turn): nothing moves, no undo step.
            if after is not None:
                self.warp_set_picks(g, after)
                self.draw_warp_grid()
                self.drag = ("warp_none",)
                return True
            self.draw_warp_grid()
            self.drag = ("warp_none",)
            if np.any(np.asarray(g["P"]).reshape(-1, 2)[i]):  # locked middle moved before its mirror was picked: back
            # to its place, one undo step.
                self.warp_centre_back(g, i)
            return True
        u, v = self.warp_unit(g["made"], e.x, e.y)
        c, r = wp_.size(g["wp"])
        k = self.warp_factor(g)
        X, Y = wp_.lines(g["wp"])
        base = (float(X[i % (c + 1)]), float(Y[i // (c + 1)]))
        P = np.array(g["P"], np.float64)
        here = P.reshape(-1, 2)[i]
        # keeps the point under the mouse where it was grabbed.
        grab = (base[0] + here[0] * k - u, base[1] + here[1] * k - v)
        g = dict(g, P=P)
        self.wp = {"sh": g["sh"], "g": g, "i": i, "grab": grab, "base": base, "k": k, "pushed": False,
                   "old": clean_recolour(g["sh"].get("recolour")), "job": None, "took": 0.0, "way": None,
                   "shown": 0.0, "jobs": [{"sh": g["sh"], "made": g["made"], "warp": g["wp"], "a": None}],
                   "after": after}
        if len(picks) > 1 and i in picks:  # several picked: all move by the same amount.
            self.wp["group"] = self.warp_group(g, i, picks)
            self.wp["start"] = P.copy()
        if e.state & ALT and i in g["wp"].get("corners", ()):  # Alt on a corner point: smooth again with its mirror
            # twins, like the Curve tool; kept even without a move.
            wp = self.warp_mirror_handles(wp_.smooth_point(g["wp"], i), i, None, *self.warp_mirror(g))
            g["wp"] = self.wp["jobs"][0]["warp"] = wp_.full(wp)
            self.wp["smooth"] = True
        self.drag = ("warp",)
        self.draw_warp_grid()
        return True

    def warp_group(self, g, i, picks):
        """Picked points a group drag moves, i first: one per mirror family, the locked middle left out."""
        c, r = wp_.size(g["wp"])
        mu, mv, half = self.warp_mirror(g)
        seen, out = set(), []
        for k in [i] + [k for k in picks if k != i]:
            j0, i0 = divmod(k, c + 1)
            fam = {k} | {jj * (c + 1) + ii for jj, ii in self.warp_twin_spots(c, r, j0, i0, mu, mv, half)}
            if fam & seen:
                continue
            seen |= fam
            if not self.warp_locked(c, r, j0, i0, mu, mv, half):
                out.append(k)
        return out

    def warp_moved(self, g, P0, group, delta):
        """P0 with each group point moved by delta (cut at MOST_MOVE), mirror twins set: a new array."""
        c, _ = wp_.size(g["wp"])
        mu, mv, half = self.warp_mirror(g)
        P2 = np.array(P0, np.float64)
        for k in group:
            j, i = divmod(k, c + 1)
            new = [min(max(float(P0[j, i, n] + delta[n]), -wp_.MOST_MOVE), wp_.MOST_MOVE) for n in (0, 1)]
            if mu or mv or half:
                self.warp_twins(P2, j, i, new, mu, mv, half)
            else:
                P2[j, i] = new
        return P2

    def warp_handle_press(self, e, g, k, s):
        """A press on a shown curve handle (point k, side s): dragged; Alt held while moving = a corner."""
        c, r = wp_.size(g["wp"])
        pt = self.warp_box_spot(g, k)
        V, _ = wp_.handle_vecs(self.warp_cur(g))
        u, v = self.warp_unit(g["made"], e.x, e.y)
        hv = V[k // (c + 1), k % (c + 1), s]
        grab = (pt[0] + hv[0] - u, pt[1] + hv[1] - v)  # keeps the handle under the mouse where it was grabbed.
        g = dict(g, P=np.array(g["P"], np.float64))
        self.wp = {"sh": g["sh"], "g": g, "i": None, "hs": (k, s), "grab": grab, "pt": pt,
                   "scale": self.warp_scale(g["made"]), "pushed": False,
                   "old": clean_recolour(g["sh"].get("recolour")), "job": None, "took": 0.0, "way": None,
                   "shown": 0.0, "jobs": [{"sh": g["sh"], "made": g["made"], "warp": g["wp"], "a": None}]}
        self.drag = ("warp",)
        self.draw_warp_grid()
        return True

    def warp_centre_back(self, g, i):
        """The locked middle point, moved before 4-way / Half turn was picked, back on its place: one undo step; a
        hidden Warp shown again."""
        self.app.push_undo(name=tr("warp.undo_drag"))
        P = np.array(g["P"], np.float64)
        P.reshape(-1, 2)[i] = 0.0
        wp = dict(g["wp"])
        if wp.get("on") is False:
            wp["on"] = True
        st = {"sh": g["sh"], "g": dict(g, P=P, wp=wp)}
        self.warp_apply(st, now="late")  # background on big projects.
        self.app.sync_recolour()
        self.app.schedule_autosave()
        self.redraw()

    def warp_drag(self, e):
        st = getattr(self, "wp", None)
        if not st:
            return
        if not self.warp_on():  # window closed mid-drag: release.
            return self.warp_release(e)
        g = st["g"]
        u, v = self.warp_unit(g["made"], e.x, e.y)
        mu, mv, half = self.warp_mirror(g)
        hw = None
        if st.get("hs") is not None:  # curve handle: from its point as shown, box units.
            k, s = st["hs"]
            vec = (u + st["grab"][0] - st["pt"][0], v + st["grab"][1] - st["pt"][1])
            hw = wp_.set_handle(self.warp_cur(g), k, s, vec, alt=bool(e.state & ALT), scale=st["scale"])
            hw = self.warp_mirror_handles(hw, k, s, mu, mv, half)
            if (hw.get("h"), hw.get("corners")) == (g["wp"].get("h"), g["wp"].get("corners")):
                return
        else:
            k = st["k"]
            new = ((u + st["grab"][0] - st["base"][0]) / k, (v + st["grab"][1] - st["base"][1]) / k)
            new = [min(max(float(c), -wp_.MOST_MOVE), wp_.MOST_MOVE) for c in new]
            j, i = divmod(st["i"], wp_.size(g["wp"])[0] + 1)
            if st.get("group"):  # several picked: each moves by the dragged one's amount; twins mirrored.
                P0 = st["start"]
                P2 = self.warp_moved(g, P0, st["group"], (new[0] - P0[j, i, 0], new[1] - P0[j, i, 1]))
            else:
                P2 = self.warp_twins(np.array(g["P"]), j, i, new, mu, mv, half) if mu or mv or half else None
            if (P2 is None and list(g["P"][j, i]) == new) or (P2 is not None and np.array_equal(P2, g["P"])):
                return
        if not st["pushed"]:
            self.warp_first(st)
        job = st["jobs"][0]
        if st["way"] is None:  # how it shows, worked out before this move: Live starts from the grid as it was before
        # it.
            # Colour steps after a Warp are skipped while it is dragged; shown first.
            if self.app.colour_edit_start(("warp", 0)):
                self.redraw()
            job["a"], job["exact"] = self.warp_map(g), self.warp_solver(g)
            st["way"] = self.warp_way(st)
        if hw is not None:
            hw["on"] = g["wp"].get("on", True)  # warp_first may have shown a hidden Warp.
            g["wp"] = job["warp"] = wp_.full(hw)
        elif P2 is None:
            g["P"][j, i] = new
        else:
            g["P"][...] = P2
            if g["wp"].get("h") and (mu or mv or half):  # twins' handles mirror too.
                for k in st.get("group") or [st["i"]]:
                    g["wp"] = job["warp"] = self.warp_mirror_handles(g["wp"], k, None, mu, mv, half)
        st["changed"] = True  # the map is turned round when shown: quicker moves cost nothing.
        if st["way"] == "later":  # first Recolour: notes made once, then shown live.
            self.warp_again(st)
            st["shown"] = time.perf_counter()
        self.draw_warp_grid()
        if st["way"] == "live":
            if time.perf_counter() - st["shown"] > LIVE_MS / 1000:  # moves never stop: shown now.
                if st["job"]:
                    self.after_cancel(st["job"])
                    st["job"] = None
                self.warp_live()
            elif not st["job"]:
                st["job"] = self.after_idle(self.warp_live)
        elif not st["job"]:
            st["job"] = self.after(max(LIVE_MS, int(st["took"] * 1000)), self.warp_live)

    def warp_first(self, st):
        """The drag's first real move: its undo step; shows a hidden Warp again (else the drag runs blind)."""
        self.app.push_undo(name=tr("warp.undo_handle" if st.get("hs") is not None else "warp.undo_drag"))
        st["pushed"] = True
        g = st["g"]
        if g["wp"].get("on") is False:
            g["wp"] = dict(g["wp"], on=True)
            st["jobs"][0]["warp"] = g["wp"]
            self.warp_apply(st, now=True)
            self.redraw()
            st["jobs"][0]["made"] = g["made"] = self.stir_made(st["sh"], "warp") or g["made"]

    def warp_way(self, st):
        """How a drag shows: Shape moves notes, so "full" (notes made every LIVE_MS), never colours-only Live."""
        if st["g"]["wp"].get("moves") == "shape":
            return "full"
        return self.liquify_way(st["jobs"])

    @staticmethod
    def warp_map(g):
        """The grid's turned-round map (zeros: no point moved), as warp.warped uses it."""
        wp = wp_.clean_warp(dict(g["wp"], pts=g["P"].reshape(-1, 2).tolist()))
        if wp and wp.get("on") is not False and wp.get("strength", 100.0):
            return wp_.inverse_map(wp, quick=True)  # released: the whole map, as warp.warped.
        gx, gy = wp_.map_size(g["wp"])
        return np.zeros((gy, gx, 2))

    @staticmethod
    def warp_solver(g):
        """warp.solver of the grid as it is now (exact per-note fetch while dragging)."""
        return wp_.solver(wp_.clean_warp(dict(g["wp"], pts=g["P"].reshape(-1, 2).tolist())))

    def warp_live(self):
        st = getattr(self, "wp", None)
        if not st:
            return
        st["job"] = None
        t0 = time.perf_counter()
        if st["way"] == "live" and any(job["live"]["img"] is not self._img for job in st["jobs"]):
            self.warp_again(st)  # new picture (zoomed or scrolled mid-drag): notes made again first.
        elif st["way"] == "live":
            for job in st["jobs"]:
                job["a"], job["exact"] = self.warp_map(st["g"]), self.warp_solver(st["g"])
            if all(self.liquify_show(job) for job in st["jobs"]):
                st["shown"] = time.perf_counter()
                st["took"] = st["shown"] - t0
                return
            st["way"] = "full"  # Live can't follow it: every note made from here on.
            self.warp_apply(st)
        else:
            self.warp_apply(st)
        st["took"] = time.perf_counter() - t0

    def warp_again(self, st):
        """The drag's colours so far made into notes, the piano roll painted from them, then shown live (a shape's first
        Recolour; a new picture mid-drag)."""
        self.warp_apply(st, now=True)
        self.redraw()
        for job in st["jobs"]:
            job["made"] = st["g"]["made"] = self.stir_made(job["sh"], "warp") or job["made"]
            # Live starts from the grid as it is now made.
            job["a"], job["exact"] = self.warp_map(st["g"]), self.warp_solver(st["g"])
        st["way"] = self.warp_way(st)
        if st["way"] == "later":
            st["way"] = "full"

    def warp_apply(self, st, now=False):
        """The dragged shape gets its grid as it is now; its notes made again (now: here, not in the background)."""
        sh, g = st["sh"], st["g"]
        old = clean_recolour(sh.get("recolour"))
        base = dict(old) if old else {"mode": KEEP, "seed": new_seed()}
        got = wp_.clean_warp(dict(g["wp"], pts=g["P"].reshape(-1, 2).tolist()))
        if got:
            base["warp"] = wp_.kind_kept(got, (old or {}).get("warp"))  # a split or removed line keeps Shape.
        else:
            base.pop("warp", None)
        new = ordered(old, clean_recolour(base))  # a first Warp goes last in the colour steps' order.
        if new:
            sh["recolour"] = new
        else:
            sh.pop("recolour", None)
        self.app.colour_edit_set(("warp", 0))  # steps after it are skipped while dragged.
        self.app.shapes_changed(now=now)

    def warp_release(self, e):
        st = getattr(self, "wp", None)
        self.drag = None
        if not st:
            return
        if st["job"]:
            self.after_cancel(st["job"])
            st["job"] = None
            if st["way"] == "live":  # last mouse moves shown first.
                self.warp_live()
        if st.get("smooth") and not st["pushed"]:  # Alt-click on a corner, no move: its own undo step.
            self.warp_first(st)
            st["changed"] = True
        if st.get("changed"):
            self.warp_apply(st, now=st["way"] == "live")  # shown live: picture stays until the notes are in.
            self.app.sync_recolour()
            self.app.schedule_autosave()
        elif st.get("after") is not None and e is not None:  # click without a move: Ctrl takes a point out; a picked
        # one of several is kept alone.
            self.warp_set_picks(st["g"], st["after"])
        self.wp = None
        self.draw_warp_grid()

    # ---- several points (PLAN.md "Warp several points + presets" A, user 2026-11-10: the piano roll's way)

    def warp_box_drag(self, e):
        """A box dragged from an empty spot inside a grid: drawn like the piano roll's Select box."""
        b = getattr(self, "wp_box", None)
        if b:
            b["x1"], b["y1"] = e.x, e.y
            self.draw_warp_grid()

    def warp_box_release(self, e):
        """Box let go: picks the grid points inside it (Ctrl adds to the picks)."""
        b = getattr(self, "wp_box", None)
        self.wp_box = None
        self.drag = None
        if not b:
            return
        g = next((g for g in self.warp_grids() if g["sh"] is b["sh"]), None) if self.warp_on() else None
        if g is not None:
            if max(abs(b["x1"] - b["x0"]), abs(b["y1"] - b["y0"])) < 3 * self.scale:
                # A click on another shape inside the grid picks that shape (Ctrl adds it).
                i = self.warp_shape_at(b["x0"], b["y0"])
                if i is not None and i not in self.app.sels:
                    self.app.select(i, toggle=b["ctrl"])
                    self.draw_warp_grid()
                    return
                if not b["ctrl"]:
                    self.warp_drop_pick()
            else:
                x0, x1 = sorted((b["x0"], b["x1"]))
                y0, y1 = sorted((b["y0"], b["y1"]))
                px, py = self.warp_points(g)
                inside = np.flatnonzero((px >= x0) & (px <= x1) & (py >= y0) & (py <= y1)).tolist()
                self.warp_set_picks(g, list(b["before"]) + inside)
        self.draw_warp_grid()

    def warp_unpick(self):
        """Esc: drops the grid picks. True when some were picked."""
        if not self.warp_on() or getattr(self, "wp", None):
            return False
        if any(self.warp_picks_of(g) for g in self.warp_grids()):
            self.warp_drop_pick()
            self.draw_warp_grid()
            return True
        return False

    def warp_nudge(self, key, state):
        """Arrow key moves the picked grid points (Shift: 10 px), their mirror twins too. True when it moved any."""
        if not self.warp_on() or getattr(self, "wp", None) or self.drag:
            return False
        for g in self.warp_grids():
            picks = self.warp_picks_of(g)
            if not picks:
                continue
            step = (10 if state & SHIFT else 1) * self.scale
            dx, dy = {"left": (-step, 0), "right": (step, 0), "up": (0, -step), "down": (0, step)}[key]
            px, py = self.warp_points(g)
            k0 = picks[0]
            x0, y0 = float(px[k0]), float(py[k0])
            u0, v0 = self.warp_unit(g["made"], x0, y0)
            u1, v1 = self.warp_unit(g["made"], x0 + dx, y0 + dy)
            f = self.warp_factor(g)
            delta = ((float(u1) - float(u0)) / f, (float(v1) - float(v0)) / f)
            # Queued presses add up here: the shape takes them once.
            pend = getattr(self, "wp_nudge_pend", None)
            if pend is not None and pend["sh"] is not g["sh"]:
                self.warp_nudge_flush()
                pend = None
            P0 = np.array(pend["P"] if pend else g["P"], np.float64)
            P2 = self.warp_moved(g, P0, self.warp_group(g, k0, picks), delta)
            if np.array_equal(P0, P2):
                return True
            last = getattr(self, "wp_nudged", None)
            stack = self.app.undo_stack
            if not (last and stack and stack[-1] is last[0] and time.perf_counter() - last[1] < NUDGE_S):
                self.app.push_undo(name=tr("warp.undo_nudge"))
            else:
                self.app.changed_in_step()  # Joined step: mark unsaved again (a Save may have marked it saved).
            wp = dict(pend["wp"] if pend else g["wp"])
            if wp.get("on") is False:
                wp["on"] = True
            mu, mv, half = self.warp_mirror(g)
            if wp.get("h") and (mu or mv or half):
                for k in self.warp_group(g, k0, picks):
                    wp = self.warp_mirror_handles(wp, k, None, mu, mv, half)
            self.wp_nudged = (stack[-1] if stack else None, time.perf_counter())
            self.wp_nudge_pend = {"sh": g["sh"], "g": g, "P": P2, "wp": wp, "step": self.wp_nudged[0]}
            if getattr(self, "wp_nudge_job", None):
                self.after_cancel(self.wp_nudge_job)
            self.wp_nudge_job = self.after_idle(self.warp_nudge_flush)
            return True
        return False

    def warp_nudge_flush(self):
        """Takes the queued nudges into their shape in one remake; a step pressed in between drops them."""
        if getattr(self, "wp_nudge_job", None):
            self.after_cancel(self.wp_nudge_job)
        self.wp_nudge_job = None
        pend, self.wp_nudge_pend = getattr(self, "wp_nudge_pend", None), None
        stack = self.app.undo_stack
        if (pend is None or not stack or stack[-1] is not pend["step"]
                or not any(s is pend["sh"] for s in self.app.shapes)):
            return
        if not self.app.scrubbing:
            self.app.scrubbing = "nudge"
        self.warp_apply({"sh": pend["sh"], "g": dict(pend["g"], P=pend["P"], wp=pend["wp"])})
        app = self.app
        if app._late_notes and app.notes_late:  # Cancel the drags' mouse-rest making: the presses have their own pause.
            app.after_cancel(app._late_notes)
            app._late_notes = None
        self.app.sync_recolour()
        self.app.schedule_autosave()
        self.draw_warp_grid()
        # After idle: the pause starts after the queued presses.
        self.wp_nudge_job = self.after_idle(self.warp_nudge_wait)

    def warp_nudge_wait(self):
        self.wp_nudge_job = self.after(NUDGE_REST_MS, self.warp_nudge_rest)

    def warp_nudge_rest(self):
        """After NUDGE_REST_MS with no arrow press: makes the notes left for later."""
        self.wp_nudge_job = None
        if self.app.scrubbing == "nudge":
            self.app.scrubbing = False
            self.app.catch_up_notes()

    def warp_cancel(self):
        """Ends a drag going on as if let go (Ctrl+Z mid-drag)."""
        if getattr(self, "wp", None):
            self.warp_release(None)
        elif (self.drag or ("",))[0] == "warp_box":
            self.warp_box_release(None)
        elif (self.drag or ("",))[0] == "warp_none":
            self.drag = None

    def warp_escape(self):
        """Esc mid-drag: points back where they were, no undo step. True if a drag was going on."""
        if getattr(self, "wp_box", None):
            self.wp_box = None
            self.drag = None
            self.draw_warp_grid()
            return True
        st = getattr(self, "wp", None)
        if not st:
            return False
        if st["job"]:
            self.after_cancel(st["job"])
        self.wp = None
        self.drag = None
        if st["pushed"]:
            sh = st["sh"]
            if st["old"]:
                sh["recolour"] = st["old"]
            else:
                sh.pop("recolour", None)
            from window.history import undo_state
            self.app.drop_empty_step(undo_state(self.app.shapes))
            self.app.shapes_changed(now="late")  # Big projects: notes made in the background.
            self.app.sync_recolour()
            self.redraw()
        self.draw_warp_grid()
        return True
