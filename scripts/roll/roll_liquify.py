"""The piano roll's part of Recolour's Liquify (notes/liquify.py, window/liquify_window.py; user 2026-11-07, PLAN.md):
while the Liquify window is open, a left drag over a selected shape (any tool) brushes its colours; elsewhere the
piano roll works as usual. The brush is a circle on screen (its size in pixels, zoom never changes it), drawn at the
mouse; with Smoothing it trails behind on a string (a "lazy mouse": it moves only when the string is pulled tight).
Two Shift+clicks = a straight stroke between them (held 2nd click = it again and again). One undo step a stroke. Each shape's map is changed
dab by dab along the brush's path. While dragging, the REAL new colours show (B check-in 2026-11-07: a bent picture
of the piano roll looked nothing like the result, and making every note again was slow): only the notes whose
colour changed are worked out (notes/liquify.Live) and painted again on the piano roll's picture, pixel for pixel
what letting go gives (test liquify_live); the notes are made on let go. Where that can't follow (few notes = no
picture, Single channel, masks, sliced pieces...), every note is made again at most every LIVE_MS instead."""

import math
import time

import numpy as np

from files.lang import tr
from files.system import ALT
from notes import liquify as lq
from files.speed import key_sort
from notes.recolour import (KEEP, before_liquify, box_of, can_recolour, centre_at, centre_spot, clean_recolour,
                            new_seed, rule_of, liquify_last, order_of, ordered, page_split, step_place, turned_map,
                            with_most,
                            with_order, without_recolour)
from roll.roll_gliss import clip_segment
from roll.roll_shared import CTRL, SHIFT
from window import look
from window.widgets import long_line

LIVE_MS = 30  # notes made again at most this often while brushing (longer when a pass takes longer)
SPACING = 0.2  # dab spacing, as a share of the brush radius along the path
HOLD_MS = 40  # dab interval while the mouse is still, at Rate % of the pressure
LINE_MS = 200  # a held 2nd click repeats the straight stroke this often, at Rate % of the pressure
CATCH_REST = 0.08  # seconds the mouse rests before a smoothing brush catches up
CATCH_SHARE = 0.3  # share of the remaining gap closed every HOLD_MS (eases in)
SNAP_ANGLE = math.radians(15)  # Ctrl snaps a straight stroke to every 15 degrees (user 2026-11-07)
ARROW_EVERY = 70  # pixels between direction arrows on a straight stroke
MASK_STEP = 3  # screen px between the mask tint's computed points; the rest is stretched (soft look)
MASK_ALPHA = 0.45  # opacity (0..1) of the red tint on a fully frozen spot
PAINT_MARGIN = 8  # extra notes searched round a repainted region: 1 / this of its size


class LiquifyBrush:
    def liquify_on(self):
        return getattr(self.app, "liquify_window", None) is not None

    def liquify_radius(self):
        return self.app.liquify_window.size_px() / 2

    # ---- where things are

    def liquify_box(self, made, tb=None):
        """A shape's notes box on screen (x0, y0, x1, y1); tb = its box in ticks / keys, if already known."""
        t0, t1, k0, k1 = tb or box_of(made[1])
        ppq = self.app.ppq
        x0, x1 = self.t2x(t0 / ppq), self.t2x(t1 / ppq)
        y0, y1 = self.p2y(k1 + 0.5), self.p2y(k0 - 0.5)
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def liquify_unit(self, made, x, y):
        """Screen spot -> (x, y) in the shape's colour box, 0..1."""
        rc, notes, own, _ = made
        b, p = self.from_xy(x, y)
        c = centre_at(rc, notes, own, b * self.app.ppq, p, one_key=True)
        return c[0] / 100.0, c[1] / 100.0

    def liquify_jac(self, made, x, y, at=None):
        """Colour-box units per screen pixel at (x, y), as a 2x2 matrix."""
        u0 = at or self.liquify_unit(made, x, y)
        ux, uy = self.liquify_unit(made, x + 1, y), self.liquify_unit(made, x, y + 1)
        return [[ux[0] - u0[0], uy[0] - u0[0]], [ux[1] - u0[1], uy[1] - u0[1]]]

    def liquify_at(self, made, span, x, y):
        """(spot, units per px) of screen (x, y) in the map's 0..1 span (span: the colour box, or grown past it)."""
        c = self.liquify_unit(made, x, y)
        J = self.liquify_jac(made, x, y, at=c)
        if span == lq.SPAN:
            return c, J
        w, h = span[2] - span[0], span[3] - span[1]
        return ((c[0] - span[0]) / w, (c[1] - span[1]) / h), [[J[0][0] / w, J[0][1] / w], [J[1][0] / h, J[1][1] / h]]

    def liquify_reach(self, sh, made, span):
        """Area a Shape-mode Liquify can be brushed, in ticks / keys: notes box, bent notes, map span. Bent notes count
        so a pushed part can be pushed again (user 2026-11-17)."""
        t0, t1, k0, k1 = box_of(made[1])
        notes = self.app.notes_of(sh)
        if len(notes):
            b = box_of(notes)
            t0, t1, k0, k1 = min(t0, b[0]), max(t1, b[1]), min(k0, b[2]), max(k1, b[3])
        if span != lq.SPAN:
            rc, n, own, _ = made
            for u, v in ((span[0], span[1]), (span[2], span[3]), (span[0], span[3]), (span[2], span[1])):
                t, k = centre_spot(rc, n, own, [100 * u, 100 * v])
                t0, t1, k0, k1 = min(t0, t), max(t1, t), min(k0, k), max(k1, k)
        return t0, t1, k0, k1

    def liquify_grow(self, job, c, rj, J):
        """A dab past the map's span grows the span and re-lays the map and mask (liquify.regrid). Returns (c, J) in the
        new span's units."""
        ex = rj * math.hypot(J[0][0], J[0][1]) * 1.25
        ey = rj * math.hypot(J[1][0], J[1][1]) * 1.25
        if c[0] - ex >= 0 and c[0] + ex <= 1 and c[1] - ey >= 0 and c[1] + ey <= 1:
            return c, J
        sp = job["span"]
        w, h = sp[2] - sp[0], sp[3] - sp[1]
        ux, uy = sp[0] + c[0] * w, sp[1] + c[1] * h
        want = (ux - ex * w, uy - ey * h, ux + ex * w, uy + ey * h)
        new, added = lq.grown_span(sp, want, job["a"].shape)  # whole map steps keep existing bends exact
        if not any(added):
            return c, J
        job["a"], job["m"] = lq.regrid(job["a"], job["m"], sp, new)
        job["span"] = new
        nw, nh = new[2] - new[0], new[3] - new[1]
        c = ((ux - new[0]) / nw, (uy - new[1]) / nh)
        J = [[J[0][0] * w / nw, J[0][1] * w / nw], [J[1][0] * h / nh, J[1][1] * h / nh]]
        return c, J

    def liquify_shapes_at(self, x, y, r):
        """[(shape, made)] of selected shapes whose box, grown by the brush, holds (x, y); Shape mode also counts the
        bent notes (liquify_reach)."""
        out = []
        w = self.app.liquify_window
        for sh in self.app.recolour_targets():
            made = self.stir_made(sh, "liquify")
            if made is None:
                continue
            if w is not None and w.kind_of(sh) == "shape":
                got = (clean_recolour(sh.get("recolour")) or {}).get("liquify")
                x0, y0, x1, y1 = self.liquify_box(made, self.liquify_reach(sh, made, lq.span_of(got)))
            else:
                x0, y0, x1, y1 = self.liquify_box(made)
            if x0 - r <= x <= x1 + r and y0 - r <= y <= y1 + r:
                out.append((sh, made))
        return out

    # ---- the mouse

    def liquify_target(self, x, y, state):
        """(hit, None) = selected shapes to brush; (None, n) = shape n to select first; None = not a brush press."""
        app = self.app
        if state & SHIFT and self.liquify_start() is not None:  # 2nd Shift+click: anywhere, off the shape too; its
        # stroke goes to the shapes the start is for (no hit test).
            hit = [(sh, m) for sh in app.recolour_targets()
                   for m in (self.stir_made(sh, "liquify"),) if m is not None]
            return (hit, None) if hit else None
        hit = self.liquify_shapes_at(x, y, self.liquify_radius())
        if hit:
            return hit, None
        # A press on any part of a shape (notes, lines, the selected shape's points / handles / box sides) brushes it,
        # never moves it (user 2026-11-07).
        i = self.shape_at(x, y, prefer_selected=False)
        if i is None and app.sel is not None and (self.hit_handle(x, y, True) is not None or self.custom_hit(x, y)):
            i = app.sel
        if i is None or not can_recolour(app.shapes[i]):
            return None
        return None, i

    def liquify_press(self, e):
        """Left press with the Liquify window open: True = a stroke started on a shape; False = the piano roll handles
        it."""
        if not self.liquify_on():
            return False
        app = self.app
        self.lq_mouse = (e.x, e.y)
        app.liquify_window.take_typed()  # a size typed without Enter counts from this first dab
        got = self.liquify_target(e.x, e.y, e.state)
        if got is None:
            return False
        hit, i = got
        if hit is None:
            if i not in app.sels:
                app.select(i)
            made = self.stir_made(app.shapes[i], "liquify")
            if made is None:
                return False
            hit = [(app.shapes[i], made)]
        if e.state & SHIFT and self.liquify_start() is None:  # Shift+click with no start yet: places a start, no
        # stroke.
            self.liquify_set_start(e.x, e.y)  # it only places the start (user 2026-11-07)
            self.draw_liquify_brush()
            return True
        tool = app.liquify_window.tool.get()
        app.push_undo(name=tr("liquify.undo_mask" if tool in lq.MASK_TOOLS else "liquify.undo"))
        if tool not in lq.MASK_TOOLS:
            hit = self.liquify_shown_again(hit)
            # colour steps after the Liquify are skipped while brushing; the notes show without them first
            if app.colour_edit_start(("liquify", 0)):
                self.redraw()
        jobs = []
        finer = False
        w = app.liquify_window
        for sh, made in hit:
            got = (clean_recolour(sh.get("recolour")) or {}).get("liquify")
            tb = box_of(made[1])
            if got:
                a, m = np.array(lq.map_of(got)), lq.mask_of(got)
                m = None if m is None else np.array(m)
            else:
                x0, y0, x1, y1 = self.liquify_box(made, tb)
                a, m = lq.empty(lq.new_grid(x1 - x0, y1 - y0)), None
            span = lq.span_of(got)
            # a brush smaller than the map's steps: the map is made finer first, bends kept exact
            c, J = self.liquify_at(made, span, e.x, e.y)
            ka, km = lq.finer(a, m, self.liquify_radius(), J)
            if ka is not a:
                finer = finer or bool(got)
                a, m = ka, km
            # Shape mode: the stroke may reach past the box and grow the map (user 2026-11-17).
            shape = w is not None and w.kind_of(sh) == "shape"
            # Shape mode: the map says where each point goes (liquify.dab_fwd, at the shown points); Strength is taken
            # in.
            jobs.append({"sh": sh, "made": made, "a": a, "m": m, "tb": tb, "span": span, "shape": shape,
                         "reach": self.liquify_reach(sh, made, span) if shape else None,
                         "strength": float(lq.full(got)["strength"]) if got else 100.0})
        if finer:  # so the live colours start from what's shown
            self.liquify_apply(now=True, jobs=jobs)
            self.redraw()
            for job in jobs:
                job["made"] = self.stir_made(job["sh"], "liquify") or job["made"]
                job["tb"] = box_of(job["made"][1])
        self.lq = {"jobs": jobs, "p": (e.x, e.y), "mouse": (e.x, e.y), "job": None, "changed": False, "took": 0.0,
                   "masked": False, "mask_job": None, "alt": bool(e.state & ALT), "dabbed": time.perf_counter(),
                   "way": self.liquify_way(jobs) if tool not in lq.MASK_TOOLS else "mask"}
        self.drag = ("liquify",)
        end = self.liquify_start()
        if e.state & SHIFT and end:  # 2nd Shift+click: straight stroke from the start (Ctrl snaps it to 15 degrees)
            q = self.liquify_aim(end, (e.x, e.y), e.state)
            self.lq_end = None  # next one = a new pair of clicks (user 2026-11-07)
            self.liquify_stroke(end, q)
            self.lq["p"] = self.lq["mouse"] = q
            self.lq["line"] = (end, q)
            self.lq["passed"] = time.perf_counter()
        else:  # a plain click dabs once at the spot, as the editors do
            self.liquify_dabs([(e.x, e.y)], (e.x, e.y))
        self.lq["hold"] = self.after(HOLD_MS, self.liquify_hold)
        self.draw_liquify_brush()
        return True

    def liquify_shown_again(self, hit):
        """Shows a hidden Liquify again first, in the stroke's undo step (MY PICK: else the brush works blind). Returns
        hit with notes made anew."""
        hidden = []
        for sh, _ in hit:
            rc = clean_recolour(sh.get("recolour"))
            got = (rc or {}).get("liquify")
            if got and got.get("on") is False:
                sh["recolour"] = clean_recolour(dict(rc, liquify={k: v for k, v in got.items() if k != "on"}))
                hidden.append(sh)
        if not hidden:
            return hit
        self.app.shapes_changed(now=True)
        self.app.sync_recolour()
        self.redraw()
        return [(sh, self.stir_made(sh, "liquify") or made) for sh, made in hit]

    def liquify_tool(self):
        """(tool, turn): the tool and Twirl's way (+1 / -1); Alt held = the opposite tool / way."""
        w = self.app.liquify_window
        tool = w.tool.get()
        turn = w.turn()
        if (self.lq or {}).get("alt"):
            tool = lq.OPPOSITE.get(tool, tool)
            turn = -turn
        return tool, turn

    def liquify_alt(self, e, down):
        """Alt pressed or let go while brushing; holding-still dabs follow at once."""
        st = getattr(self, "lq", None)
        if st:
            st["alt"] = down
            return "break"  # Alt belongs to the brush, not the menu bar.
        return None

    def liquify_hold(self):
        """Button held: dabs at the spot every HOLD_MS, at Rate %; Push needs movement."""
        st = getattr(self, "lq", None)
        w = self.app.liquify_window
        if not st or not w:
            return
        st["hold"] = self.after(HOLD_MS, self.liquify_hold)
        rate = w.brush["rate"]
        if st.get("line"):  # a held 2nd click repeats the whole straight stroke every LINE_MS at Rate %, Push too;
            # mouse moves change nothing (user 2026-11-07: a held 2nd click applies the effect more).
            if rate > 0 and time.perf_counter() - st["passed"] >= LINE_MS / 1000:
                a, b = st["line"]
                self.liquify_dabs(lq.straight(a, b, max(1.0, w.size_px() / 2 * SPACING)), a, rate / 100.0)
                st["passed"] = time.perf_counter()
            return
        p, m = st["p"], st["mouse"]
        if time.perf_counter() - st.get("moved", 0.0) > CATCH_REST and math.hypot(m[0] - p[0], m[1] - p[1]) > 0.5:
            # rest: a smoothing brush catches up (user 2026-11-07: the circle stayed behind)
            k = 1.0 if math.hypot(m[0] - p[0], m[1] - p[1]) < 2 else CATCH_SHARE
            q = (p[0] + (m[0] - p[0]) * k, p[1] + (m[1] - p[1]) * k)
            self.liquify_stroke(p, q)
            st["p"] = q
            self.draw_liquify_brush()
            return
        tool = self.liquify_tool()[0]
        if rate <= 0 or tool == "push" or time.perf_counter() - st["dabbed"] < HOLD_MS / 1000 * 0.9:
            return
        self.liquify_dabs([st["p"]], st["p"], rate / 100.0)

    def liquify_drag(self, e):
        st = getattr(self, "lq", None)
        if not st:
            return
        st["mouse"] = self.lq_mouse = (e.x, e.y)  # the circle is drawn here after let go too (user 2026-11-17: it
        # jumped back to the press spot)
        st["moved"] = time.perf_counter()
        st["alt"] = bool(e.state & ALT)
        if st.get("line"):
            return
        p = st["p"]
        w = self.app.liquify_window
        string = w.brush["smoothing"] / 100.0 * w.size_px() if w else 0.0
        dx, dy = e.x - p[0], e.y - p[1]
        d = math.hypot(dx, dy)
        if d > string:  # smoothing string: the brush moves only once it's pulled tight
            k = (d - string) / d
            q = (p[0] + dx * k, p[1] + dy * k)
            self.liquify_stroke(p, q)
            st["p"] = q
        self.draw_liquify_brush()

    def liquify_release(self, e):
        st = getattr(self, "lq", None)
        self.drag = None
        if e is not None:
            self.lq_mouse = (e.x, e.y)
        if not st:
            return
        for k in ("hold", "mask_job"):
            if st.get(k):
                self.after_cancel(st[k])
                st[k] = None
        if st["job"]:
            self.after_cancel(st["job"])
            st["job"] = None
            if st["way"] == "live":  # shows the last mouse moves first (user 2026-11-07: pixels shifted on let go)
                self.liquify_live()
        if st["changed"] or st["masked"]:
            # the live picture stays until the real notes are made; a mask-only stroke makes no notes (engine.made_from
            # leaves the mask out)
            self.liquify_apply(now=st["way"] == "live", notes=st["changed"])
            self.app.sync_recolour()
            self.app.schedule_autosave()
        self.lq = None  # no straight-stroke start kept: each stroke takes its own pair of Shift+clicks (user
        # 2026-11-07)
        self.draw_liquify_brush()

    def liquify_cancel(self):
        """A stroke in progress ends as if let go (Ctrl+Z mid-stroke ends it first, then undoes it)."""
        if getattr(self, "lq", None):
            self.liquify_release(None)

    # ---- straight strokes (Shift+click): their start, shown while Shift is held

    def liquify_set_start(self, x, y):
        """Start of the next straight stroke, kept in beats / keys (it stays on the notes when the view moves), for the
        selected shapes."""
        b, p = self.from_xy(x, y)
        self.lq_end = (b, p, self.liquify_picked())

    def liquify_picked(self):
        """The selected shape objects, not their numbers (a deleted shape's number can be reused)."""
        return tuple(self.app.shapes[i] for i in sorted(self.app.sels) if i < len(self.app.shapes))

    def liquify_start(self):
        """Straight-stroke start on screen, or None (none placed, or the selection changed)."""
        end = getattr(self, "lq_end", None)
        if not end:
            return None
        now = self.liquify_picked()
        if len(now) != len(end[2]) or any(a is not b for a, b in zip(now, end[2])):
            return None
        return self.to_xy((end[0], end[1]))

    def liquify_forget(self, e=None):
        """Clears the straight-stroke start (Esc, window open / close). True if one was shown."""
        if self.liquify_start() is not None and not getattr(self, "lq", None):
            self.lq_end = None
            self.draw_liquify_brush()
            return True
        self.lq_end = None
        return False

    @staticmethod
    def liquify_aim(a, m, state):
        """End of a straight stroke from a to m; Ctrl snaps the angle to 15 degrees (user 2026-11-07)."""
        if not state & CTRL:
            return m
        dx, dy = m[0] - a[0], m[1] - a[1]
        if not (dx or dy):
            return m
        ang = round(math.atan2(dy, dx) / SNAP_ANGLE) * SNAP_ANGLE
        ux, uy = math.cos(ang), math.sin(ang)
        d = dx * ux + dy * uy
        return a[0] + ux * d, a[1] + uy * d

    def liquify_keys(self, e, down):
        """Shift / Ctrl pressed or released: redraws the straight-stroke line."""
        if self.liquify_on() and getattr(self, "lq_mouse", None):
            bit = SHIFT if e.keysym.startswith("Shift") else CTRL
            self.lq_state = (getattr(self, "lq_state", 0) | bit) if down else (getattr(self, "lq_state", 0) & ~bit)
            self.draw_liquify_brush()

    def liquify_stroke(self, a, b):
        """Dabs along the line a to b (screen px) on the stroke's shapes."""
        w = self.app.liquify_window
        if not w:
            return
        self.liquify_dabs(lq.straight(a, b, max(1.0, w.size_px() / 2 * SPACING)), a)

    def liquify_dabs(self, spots, prev, scale=1.0):
        """A dab at each spot (screen px) on each shape under it, pressure x scale; Push moves from prev. Then colours
        or mask are shown again."""
        st = self.lq
        w = self.app.liquify_window
        if not w or not spots:
            return
        r = w.size_px() / 2
        tool, turn = self.liquify_tool()
        pressure, density = w.brush["pressure"] * scale, w.brush["density"]
        mask = tool in lq.MASK_TOOLS
        st["dabbed"] = time.perf_counter()
        for q in spots:
            vec = (q[0] - prev[0], q[1] - prev[1])
            prev = q
            for job in st["jobs"]:
                # box as on screen now; Shape mode also counts the bent notes.
                x0, y0, x1, y1 = self.liquify_box(job["made"], job.get("reach") or job["tb"])
                if not (x0 - r <= q[0] <= x1 + r and y0 - r <= q[1] <= y1 + r):
                    continue
                span = job.get("span", lq.SPAN)
                c, J = self.liquify_at(job["made"], span, *q)
                rj = lq.least_radius(job["a"].shape, J, r)  # never below the map's step
                if job.get("shape"):  # a dab past the map grows it (user 2026-11-17)
                    c, J = self.liquify_grow(job, c, rj, J)
                    rj = lq.least_radius(job["a"].shape, J, r)
                    if job["span"] != span:  # the stroke can go on out there: reach updated
                        job["reach"] = self.liquify_reach(job["sh"], job["made"], job["span"])
                if mask:  # the mask grid can't grow past its cap
                    m = job["m"] if job["m"] is not None else np.zeros(job["a"].shape[:2])
                    if job.get("shape"):  # Shape mode: frozen where the outline shows, so a pushed part stays frozen.
                        job["m"] = lq.mask_dab_fwd(m, job["a"], c, rj, J, pressure, density, freeze=tool == "freeze",
                                                   strength=job.get("strength", 100.0),
                                                   scale=lq.map_scale(job["span"]))
                    else:
                        job["m"] = lq.mask_dab(m, c, rj, J, pressure, density, freeze=tool == "freeze")
                    st["masked"] = True
                elif job.get("shape"):  # Shape mode: written in place, only the points under the brush; a grown map's
                    # other points keep their numbers.
                    S = lq.map_scale(job["span"])
                    lines = None
                    if tool in ("restore", "smooth"):  # stretched grid lines: found once per stroke, again when the map
                        # grows or the brush changes
                        key = (rj, job["span"], job["a"].shape, tool)
                        if job.get("lines_key") != key:
                            job["lines"] = lq.long_lines(job["a"], J, rj, job.get("strength", 100.0), S)
                            job["lines_key"] = key
                        lines = job["lines"]
                    info = {}
                    job["a"] = lq.dab_fwd(job["a"], tool, c, rj, J, pressure, density, vec=vec, turn=turn,
                                          frozen=job["m"], strength=job.get("strength", 100.0), scale=S,
                                          copy=False, lines=lines, info=info)
                    if info["changed"]:  # no change: no notes made again
                        st["changed"] = st["dirty"] = True
                elif span == lq.SPAN and job.get("span", lq.SPAN) == lq.SPAN:
                    job["a"] = lq.dab(job["a"], tool, c, rj, J, pressure, density, vec=vec, turn=turn,
                                      frozen=job["m"])
                    st["changed"] = st["dirty"] = True
                else:  # grown map: dab in its own units, pushes kept in the box's units
                    S = lq.map_scale(job["span"])
                    job["a"] = lq.dab(job["a"] / S, tool, c, rj, J, pressure, density, vec=vec, turn=turn,
                                      frozen=job["m"]) * S
                    st["changed"] = st["dirty"] = True
        if mask:
            if st["masked"] and not st["mask_job"]:
                st["mask_job"] = self.after_idle(self.liquify_mask_shown)
            return
        if not st.get("dirty"):  # nothing changed since the last notes: none made again
            return
        if st["way"] == "mask":  # a mask stroke carried on with another tool: notes made again from here on
            st["way"] = "full"
        if st["way"] == "live":
            if time.perf_counter() - st.get("shown", 0.0) > LIVE_MS / 1000:  # even while the mouse keeps moving, show
            # every LIVE_MS
                if st["job"]:  # no idle wait: shown now
                    self.after_cancel(st["job"])
                self.liquify_live()
            elif not st["job"]:  # shows once the mouse goes idle
                st["job"] = self.after_idle(self.liquify_live)
        elif st["way"] == "later":  # notes made once at the first real push, then live: a timer would show nothing
        # until let go
            if st["job"]:
                self.after_cancel(st["job"])
                st["job"] = None
            self.liquify_live()
        elif not st["job"]:
            st["job"] = self.after(max(LIVE_MS, int(st["took"] * 1000)), self.liquify_live)

    def liquify_way(self, jobs):
        """How a stroke shows colours: 'live' (changed notes only), 'later' (notes made once first, a shape without
        Recolour yet), or 'full' (every note)."""
        for job in jobs:
            job["live"] = self.liquify_live_start(job)
        if any(job["live"] is None for job in jobs):
            return "full"
        if any(job["live"] == "later" for job in jobs):
            return "later"
        self._img = self._img.copy()  # painted in place while brushing, so no other picture may share it
        self._shown = self._img
        for job in jobs:
            job["live"]["img"] = self._img
        return "live"

    def liquify_live(self):
        st = getattr(self, "lq", None)
        if not st:
            return
        st["job"] = None
        st["dirty"] = False  # brushed so far goes into the notes now
        t0 = time.perf_counter()
        if st["way"] == "later":  # first Recolour: notes made once, then live
            if not any(job["a"].any() for job in st["jobs"]):  # nothing pushed yet (a Push's press): no Recolour yet
                return  # else every note would be made from then on
            self.liquify_again(st)
        elif st["way"] == "live" and any(job["live"]["img"] is not self._img for job in st["jobs"]):
            self.liquify_again(st)  # a new picture (zoom / scroll mid-stroke): notes made so far, then live on the new
            # one
        elif st["way"] == "live":
            if all(self.liquify_show(job) for job in st["jobs"]):
                st["shown"] = time.perf_counter()
                st["took"] = st["shown"] - t0
                return
            st["way"] = "full"  # can't follow: every note made from here on
            self.liquify_apply()
        else:
            self.liquify_apply()
        st["took"] = time.perf_counter() - t0

    def liquify_again(self, st):
        """Makes the stroke's colours so far into notes, repaints, then continues live."""
        self.liquify_apply(now=True)
        self.redraw()
        for job in st["jobs"]:
            job["made"] = self.stir_made(job["sh"], "liquify") or job["made"]
            job["tb"] = box_of(job["made"][1])
        st["way"] = self.liquify_way(st["jobs"])
        if st["way"] == "later":
            st["way"] = "full"

    def liquify_apply(self, now=False, notes=True, jobs=None):
        """Write each stroke shape's map and freeze mask; remake its notes (now: at once; notes False: mask only)."""
        for job in jobs if jobs is not None else self.lq["jobs"]:
            sh = job["sh"]
            old = clean_recolour(sh.get("recolour"))
            base = dict(old) if old else {"mode": KEEP, "seed": new_seed()}
            w = self.app.liquify_window
            # first Liquify: edges as the window shows them
            settings = base.get("liquify") or ({"edge": w.edge, **w.kind_picks(sh)} if w else {})
            settings = {k: v for k, v in settings.items() if k != "span"}
            if job.get("span", lq.SPAN) != lq.SPAN:  # map grown past the box by this stroke
                settings["span"] = list(job["span"])
            if settings.get("moves") == "shape":  # Shape map: where each point goes
                settings["forward"] = True
            # fast packing mid-stroke (level 1); small on let go (level 6)
            got = lq.with_arrays(settings, job["a"], job["m"], level=1 if self.drag == ("liquify",) else 6)
            if got:
                base["liquify"] = got
            else:
                base.pop("liquify", None)
            new = ordered(old, clean_recolour(base))  # first Liquify goes last in the step order
            if new:
                sh["recolour"] = new
            else:
                sh.pop("recolour", None)
        if notes:
            st = getattr(self, "lq", None)
            if st is not None:  # Shape map moved: redraw the freeze tint
                st["map_n"] = st.get("map_n", 0) + 1
            self.app.colour_edit_set(("liquify", 0))  # steps after it skipped while brushing
            self.app.shapes_changed(now=now)
        else:
            self.draw_liquify_mask()

    # ---- the real colours while brushing, painted only where they changed

    def liquify_live_start(self, job):
        """Setup for live colours while brushing; None = remake the notes whole; "later" = make the notes once first."""
        app = self.app
        sh = job["sh"]
        # Shape Liquify moves notes: never colours-only Live. No Liquify yet: the window's pick.
        got = (sh.get("recolour") or {}).get("liquify") if isinstance(sh.get("recolour"), dict) else None
        w = app.liquify_window
        if (got.get("moves") if isinstance(got, dict) else (w.kind_of(sh) if w else None)) == "shape":
            return None
        if job.get("span", lq.SPAN) != lq.SPAN or (isinstance(got, dict) and got.get("span")):
            return None  # Live only works on the box's own cells: no grown map.
        from notes.engine import is_gate_flipped, is_pasted_flipped, keeps_laps, made_from, past_edges
        from notes.mask import is_mask
        from notes.sustain import sustain_on
        if (self._img is None or self._tiles is None or app.channel_mode.get() != "auto" or len(app.sels) != 1
                or getattr(app, "loaded", None) is not None or self.hidden_shade()
                or app.mask_preview.get() and any(is_mask(s) for s in app.shapes)
                or app.notes_late or getattr(app, "_bg_notes", False) or sh.get("cut") or sh.get("colour_cut")
                or "picture" in sh or past_edges(sh, app.keys, app.ppq) is not None
                or getattr(self, "copy_src", None)):
            return None
        kb, top = int(self.kb_w), int(self.ruler_h)
        ih, iw = self._img.shape[:2]
        if (self.winfo_width() - kb, self.winfo_height() - top) != (iw, ih):
            return None
        idx = next((i for i, s in enumerate(app.shapes) if s is sh), None)
        if idx is None or idx not in app.sels:
            return None
        # notes made without the freeze mask; mask only = no Recolour yet
        old = clean_recolour(made_from(sh).get("recolour"))
        if old is None:
            return "later"
        src = None  # brushed step is an earlier one: Live follows it as the last Liquify, on its notes
        view = app.edit_view(sh, idx)
        if view.get("_upto") is not None:
            from notes.steps import expanded
            src = expanded(view)
            if src is None or "recolour" not in src or src.get("_sus"):  # held under a Sustain before it: made whole
                return None
            old = clean_recolour(made_from(src).get("recolour"))
            if old is None:
                return None
            notes, tracks = app.notes_tracks(without_recolour(src))
            from notes.engine import free_box
            own = free_box(without_recolour(src), notes, app.notes_tracks, app.keys)
        else:
            if sustain_on(sh):  # held notes: made whole
                return None
            from notes.fx import pages
            n_pages = len(pages(sh.get("fx")))
            u = app.edit_place(sh, idx)
            if n_pages and page_split(dict(old, **({"_upto": u} if u is not None else {})), n_pages) is not None:
                return None  # colour steps before a note tool page skipped: made whole
            _, notes, own, _ = job["made"]
            _, tracks = app.notes_tracks(without_recolour(sh))
        base = dict(old)
        # brushed step must be the last colour step (a Reverse may follow); a later step: made whole
        stand_in = None
        if job.get("warp") is not None:  # Warp drag: its turned-round map stands in for a Liquify map, at the Warp's
            # place
            o = order_of(old) if old.get("warp") else order_of(old) + ["warp"]  # first drag: at the end
            lp, u = step_place(old, "liquify"), app.edit_place(sh, idx) if src is None else None
            if old.get("liquify") and (u is None or lp is None or lp <= u):  # (a Liquify after it skipped: no matter)
                return None
            base.pop("warp", None)
            base["liquify"] = {"edge": job["warp"]["edge"]}
            # Warp's place goes to the Liquify stand-in; set it after the stand-in has its map (no map = no place: never
            # Live).
            stand_in = [k for k in o if k != "liquify"]
            stand_in = ["liquify" if k == "warp" else k for k in stand_in]
        settings = {k: v for k, v in (base.get("liquify") or {}).items() if k not in ("grid", "map", "frozen")}
        # any map stands in here; Live gets the real one
        base["liquify"] = dict(settings, grid=[2, 2], map=lq.encode(np.full((2, 2, 2), 1.0 / lq.SCALE)))
        if stand_in is not None:
            base = with_order(base, stand_in)
        upto = app.edit_place(sh, idx) if src is None else None  # earlier step brushed: later steps skipped
        if upto is not None:
            base["_upto"] = upto
        if not liquify_last(base):
            return None
        s = sh if src is None else src
        rule = rule_of(with_most(dict(s, recolour=base), app.all16())["recolour"])
        if rule.get("stir"):
            rule["ppq"] = app.ppq
        # same as engine.fx_notes
        held_ = sustain_on(s) or s.get("held") is True or keeps_laps(s) or s.get("_sus") is True
        gate = is_pasted_flipped(s) or is_gate_flipped(s) or s.get("_gate") is True
        got = before_liquify(notes, tracks, rule, held_, gate, own)
        if got is None:
            return None
        rule, n, lap, tw, args = got
        from notes.warp import DEFAULTS as WARP_DEFAULTS
        if job.get("warp") is not None and job["warp"].get("edges", WARP_DEFAULTS["edges"]) == "smooth":
            rule = dict(rule, _soft=True)  # Warp edges Smooth: as warp.warped picks
        # this shape's piano roll rows in start order; its notes' colours -> channel table
        drawn = app.drawn
        so = self.start_order()
        own_rows = drawn[:, 5] == idx
        if own_rows.all():  # only shape: take every row, no gathering
            mine = so
        else:
            mine = so[own_rows[so]]
        faint = drawn[mine, 3] < -1  # faint copies of other tracks: left alone
        if faint.any():
            mine = mine[~faint]
        mn, mt = app.notes_tracks(app.edit_view(sh, idx))  # as shown now: later colour steps skipped
        if not len(mine) or mt is None or not len(mn):
            return None
        # rows: indices into drawn (never changed); S: channel slots (changed as colours change). A copy of the rows is
        # too slow.
        S = np.ascontiguousarray(drawn[mine, 4], np.int64)
        R0 = np.ascontiguousarray(drawn[mine, 0], np.int64)
        R2 = np.ascontiguousarray(drawn[mine, 2], np.int64)
        code = R0 * 512 + R2
        order = None if (np.diff(code) >= 0).all() else key_sort(R0, R2)
        # rows by key, then start: painting reads only the key rows it repaints
        by_key = key_sort(R2, R0)
        key_at = np.searchsorted(R2[by_key], np.arange(app.keys + 1))
        return {"drawn": drawn, "rows": mine, "S": S, "by_key": by_key, "key_at": key_at,
                "key_starts": np.ascontiguousarray(R0[by_key]),
                "code": code if order is None else code[order], "order": order, "n": n, "lap": lap,
                "turn": turned_map(tw) if tw else None, "img": self._img, "made": (mn, np.asarray(mt, np.int64)),
                "slots": {}, "longest": int((drawn[mine, 1] - R0).max()),
                "every": self.every_slot(), "calc": lq.Live(*args[:4], rule, *args[4:], self.liquify_map(job),
                                                            exact=job.get("exact"))}

    @staticmethod
    def liquify_map(job):
        """Live's map: a Liquify's rounded, a Warp's unrounded (warp.warped)."""
        return job["a"] if job.get("warp") is not None else lq.rounded(job["a"])

    def liquify_slot(self, live, track):
        """Channel slot of a colour (track) of the shape now, or None if none of its notes has it."""
        got = live["slots"].get(track, False)
        if got is not False:
            return got
        mn, mt = live["made"]
        at = np.flatnonzero(mt == track)[:1]
        p = self.liquify_rows(live, mn[at]) if len(at) else at
        got = live["slots"][track] = int(live["S"][p[0]]) if len(p) and p[0] >= 0 else None
        return got

    @staticmethod
    def liquify_rows(live, notes):
        """Each note's row in live["rows"] (same start and key), -1 if not on the roll."""
        code = live["code"]
        want = np.asarray(notes[:, 0], np.int64) * 512 + np.asarray(notes[:, 2], np.int64)
        p = np.minimum(np.searchsorted(code, want), len(code) - 1)
        p = np.where(code[p] == want, p, -1)
        if live["order"] is not None:
            p = np.where(p >= 0, live["order"][np.maximum(p, 0)], -1)
        return p

    def liquify_show(self, job):
        """Update the channels of the shape's notes after a map change and repaint them. False: can't (unknown channel,
        or picture changed)."""
        live = job["live"]
        if live["img"] is not self._img:
            return False
        got = live["calc"].update(self.liquify_map(job), job.get("exact"))
        if got is None:
            return True
        B, L = got
        n = live["n"]
        t = np.asarray(live["lap"][B] + (live["turn"](L) if live["turn"] else L), np.int64)
        lo = int(t.min()) if len(t) else 0
        span = int(t.max()) - lo + 1 if len(t) else 0
        if span <= max(4 * len(t), 1 << 16):  # colours are small numbers: a table, not a sort
            kinds = np.flatnonzero(np.bincount(t - lo, minlength=span)) + lo
            table = np.zeros(span, np.int64)
            table[kinds - lo] = np.arange(len(kinds))
            which = table[t - lo]
        else:
            kinds, which = np.unique(t, return_inverse=True)
        slots = [self.liquify_slot(live, v) for v in kinds.tolist()]
        if None in slots:
            return False
        slot = np.asarray(slots, np.int64)[which.reshape(-1)]
        if live.get("rows_of") is None:  # each note's row: looked up once per stroke
            live["rows_of"] = self.liquify_rows(live, n)
        p = live["rows_of"][B]
        ok = p >= 0
        p, slot = p[ok], slot[ok]
        S = live["S"]
        ch = S[p] != slot
        if not ch.any():
            return True
        p = p[ch]
        S[p] = slot[ch]
        self.liquify_paint(live, p)
        return True

    def liquify_paint(self, live, p):
        """Repaint the picture where rows p of R are, with their new channels: notes in the roll's order, the brushed
        shape on top, then the red line; same pixels as note_rects + paint_rects."""
        from roll.roll_draw import stack_rule
        from roll.roll_shared import note_colours, slot_colours
        from files.speed import compiled, loops
        app, ppq = self.app, self.app.ppq
        drawn, rows = live["drawn"], live["rows"]
        kb, top = int(self.kb_w), int(self.ruler_h)
        w, h = self.winfo_width(), self.winfo_height()
        ax, bx = self.sx / ppq, self.kb_w - self.view_t * self.sx + self.note_x_shift
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy
        # each row's screen places: worked out once per view
        view = (ax, bx, ay, by, kb, top, w, h, app.keys)
        if live.get("paint_view") is None or live["paint_view"][0] != view:
            R = drawn[rows]
            live["paint_view"] = (view, np.round(R[:, 0] * ax + bx).astype(np.int64),
                                  np.round(R[:, 1] * ax + bx).astype(np.int64),
                                  np.ascontiguousarray(R[:, 2], np.int64), np.ascontiguousarray(R[:, 3]))
        _, ALL0, ALL1, KEY, VEL = live["paint_view"]
        kp = KEY[p]
        X0, X1 = max(kb, int(ALL0[p].min()) - 1), min(w, int(ALL1[p].max()) + 2)
        Y0 = max(top, int(np.round((kp.max() + 0.5) * ay + by)) - 1)
        Y1 = min(h, int(np.round((kp.min() - 0.5) * ay + by)) + 2)
        if X1 <= X0 or Y1 <= Y0:
            return
        keys = np.arange(app.keys)
        row0 = np.round((keys + 0.5) * ay + by).astype(np.int64)
        row1 = np.round((keys - 0.5) * ay + by).astype(np.int64)
        shown = ~((row1 < top) | (row0 > h))
        row1 = np.maximum(row1, row0 + 1)
        # a region's notes kept between moves and reused while the asked region fits inside it (PAINT_MARGIN px bigger);
        # notes outside it change no pixel there
        got = live.get("paint_at")
        if got is not None:
            E0, F0, E1, F1 = got[1]
            if got[0] != view or not (E0 <= X0 and F0 <= Y0 and X1 <= E1 and Y1 <= F1) or \
                    (X1 - X0) * (Y1 - Y0) * 2 < (E1 - E0) * (F1 - F0):
                got = None
        if got is None:
            mx, my = max(4, (X1 - X0) // PAINT_MARGIN), max(4, (Y1 - Y0) // PAINT_MARGIN)
            E0, F0 = max(kb, X0 - mx), max(top, Y0 - my)
            E1, F1 = min(w, X1 + mx), min(h, Y1 + my)
            shown &= ~((row1 < F0) | (row0 >= F1))
            region = (E0, F0, E1, F1)
            t_lo, t_hi = self.x2t(E0 - 2) * ppq, self.x2t(E1 + 2) * ppq
            longest = live["longest"]
            # each shown key row's notes in that time; marked, then read in index order = painting order (no sort)
            ks = np.flatnonzero(shown)
            key_at, key_starts = live["key_at"], live["key_starts"]
            a0, a1 = key_at[ks], key_at[ks + 1]
            lo_t, hi_t = math.ceil(t_lo - longest), math.floor(t_hi)
            mark = np.zeros(len(rows), bool)
            by_key = live["by_key"]
            for a, b in zip(a0.tolist(), a1.tolist()):
                if b > a:
                    mark[by_key[int(a + np.searchsorted(key_starts[a:b], lo_t, "left")):
                                int(a + np.searchsorted(key_starts[a:b], hi_t, "right"))]] = True
            idx = np.flatnonzero(mark)
            # same sums, order and colour numbers as note_rects
            nx0, nx1 = ALL0[idx], ALL1[idx]
            on = ~((nx1 < kb) | (nx0 > w)) & shown[KEY[idx]]
            on &= ~((nx1 < E0) | (nx0 >= E1))
            on = idx[on]
            vel = VEL[on]
            nkey = KEY[on]
            got = live["paint_at"] = (view, region, on, ALL0[on], ALL1[on], nkey, vel,
                                      np.asarray(np.clip(vel, 0, 127) // 4, np.int64),
                                      bool(len(vel) and vel.min() < 0),
                                      not len(nkey) or (nkey.min() >= 0 and nkey.max() < app.keys))
        _, _, on, nx0, nx1, nkey, vel, vq, ghost, keys_ok = got
        use10 = bool(getattr(app, "picture_use10", False))
        ctab = live.get("colour_tab")
        if ctab is None or ctab[0] != use10:  # slot colours from a table: one look-up per note
            every = live["every"]
            ok = len(every) and 0 <= int(every.min()) and int(every.max()) < (1 << 22)
            ctab = live["colour_tab"] = (use10, note_colours(np.arange(int(every.max()) + 1), slot_colours(use10))
                                         if ok else None)
        ctab = ctab[1]
        rule = stack_rule(app)
        if rule[0] == "track" and live.get("place") is None:  # slot places as stack_keys gives, counting every slot
            from roll.roll_draw import track_ranks
            live["place"] = track_ranks(live["every"], *rule[1:])[0]
            # places as small ranks in a table: same order, counting sort
            every, place = live["every"], live["place"]
            rank = np.unique(place, return_inverse=True)[1].reshape(-1)
            if len(every) and 0 <= int(every.min()) and int(every.max()) < (1 << 22) and rank.max() < 65535:
                live["place_tab"] = rank[np.searchsorted(every, np.arange(int(every.max()) + 1))].astype(np.uint16)
            else:
                live["place_tab"] = None
        quick = compiled("liquify_rects") if not ghost and ctab is not None else None
        if quick and (rule[0] == "shape" or (rule[0] == "track" and live["place_tab"] is not None)):
            # compiled path: order and colours; room kept for the stroke
            if rule[0] == "shape":
                rank = np.zeros(0, np.int64)
            else:
                if live.get("rank64") is None:
                    live["rank64"] = live["place_tab"].astype(np.int64)
                rank = live["rank64"]
            room = live.get("rects_room")
            if room is None or room.shape[1] < len(on):
                room = live["rects_room"] = np.empty((4, len(on)), np.int64)
            cols = list(quick.liquify_rects(on, live["S"], rank, ctab, nx0, nx1, nkey, vq, room))
        else:
            cols = self.liquify_cols(live, rule, on, nx0, nx1, nkey, vel, vq, ghost, ctab, use10)
        left, right = kb - 2, int(w) + 2
        fast = loops()
        if fast and keys_ok:
            room = live.get("pixels_room")  # room kept for the stroke: fresh memory is slow to fault in
            if room is None or room.shape[1] < len(cols[0]):
                room = live["pixels_room"] = np.empty((5, len(cols[0])), np.int64)
            rects = fast.last_on_pixels(*(np.ascontiguousarray(v, np.int64) for v in cols), left, right, app.keys,
                                        row0, row1, room)
        else:
            a, b, key, c = cols
            a, b = np.maximum(a, left), np.minimum(b, right)
            m = len(a)
            if m > 1:
                size = b - a
                small = np.flatnonzero((size < 4) & (size >= 0))
                spot = ((a[small] - left) * app.keys + key[small]) * 4 + size[small]
                last = np.empty((right - left + 1) * app.keys * 4, np.int64)
                last[spot] = small
                keep = np.ones(m, bool)
                keep[small] = last[spot] == small
                a, b, key, c = a[keep], b[keep], key[keep], c[keep]
            rects = (a, row0[key], np.maximum(b - 1, a), row1[key] - 1, c)
        region = (X0, Y0, X1, Y1)
        sub = np.ascontiguousarray(self._img[Y0 - top:Y1 - top, X0 - kb:X1 - kb])
        self.paint_rects(sub, rects, region, True)
        self._img[Y0 - top:Y1 - top, X0 - kb:X1 - kb] = sub
        self._tiles.put(self._img, X0 - kb, Y0 - top, X1 - kb, Y1 - top)

    def liquify_cols(self, live, rule, on, nx0, nx1, nkey, vel, vq, ghost, ctab, use10):
        """Notes on screen in painting order with colour numbers [x0, x1, key, code] (NumPy way; liquify_rects is the
        compiled twin)."""
        from roll.roll_draw import ghost_code, stack_keys
        from roll.roll_shared import note_colours, slot_colours
        slot = live["S"][on]  # (their channels as brushed so far)
        if len(on) and rule[0] == "track":  # one shape's notes: only track places order them
            tab = live["place_tab"]
            if tab is not None:
                key_of = tab[slot]
            else:
                key_of = live["place"][np.searchsorted(live["every"], slot)]
            if (key_of[1:] >= key_of[:-1]).all():  # one place for all: order kept
                o = None
            else:
                o = np.argsort(key_of, kind="stable")
        elif len(on) and rule[0] != "shape":  # shape order: notes all alike, kept
            notes = live["drawn"][live["rows"][on]]
            notes[:, 4] = slot
            o = np.argsort(stack_keys(notes, list(self.on_top()), getattr(self.app, "behind_owner", None), rule,
                                      live["every"])[0], kind="stable")
        else:
            o = None
        if ghost:  # faint notes use ghost_code
            if o is not None:
                slot, nx0, nx1, nkey, vel = slot[o], nx0[o], nx1[o], nkey[o], vel[o]
            color = note_colours(slot, slot_colours(use10))
            code = np.where(vel < 0, ghost_code(color, vel), color * 32 + np.clip(vel, 0, 127) // 4)
        else:  # colour numbers first, then reorder once
            color = ctab[slot] if ctab is not None else note_colours(slot, slot_colours(use10))
            code = color * 32 + vq
            if o is not None:
                code, nx0, nx1, nkey = code[o], nx0[o], nx1[o], nkey[o]
        return [nx0, nx1, nkey, code]

    # ---- the freeze mask

    def liquify_mask_shown(self):
        st = getattr(self, "lq", None)
        if st:
            st["mask_job"] = None
            st["mask_n"] = st.get("mask_n", 0) + 1  # new look: mask picture made again
        self.draw_liquify_mask()

    def draw_liquify_mask(self):
        """Red see-through freeze tint over each selected shape's box, when the window's Show mask is ticked."""
        self.delete("lqmask")
        w = getattr(self.app, "liquify_window", None)
        if not w or not w.show_mask.get() or self.sx is None:
            self._lq_masks = {}
            return
        st = getattr(self, "lq", None)
        stroke = {id(j["sh"]): j for j in (st or {}).get("jobs", ())}
        kept, self._lq_masks = getattr(self, "_lq_masks", {}), {}
        W, H = self.winfo_width(), self.winfo_height()
        view = (self.sx, self.sy, self.view_t, self.view_top, self.kb_w, self.ruler_h, W, H)
        for sh in self.app.recolour_targets():
            job = stroke.get(id(sh))
            fwd = None  # Shape: tint where the frozen points show: (map, Strength)
            if job is not None:
                m, made, span = job["m"], job["made"], job.get("span", lq.SPAN)
                if job.get("shape") and job["a"].any():
                    fwd = (job["a"], job.get("strength", 100.0))
                mark = ("stroke", st.get("mask_n", 0), span, st.get("map_n", 0) if fwd else 0)
            else:
                g = (clean_recolour(sh.get("recolour")) or {}).get("liquify")
                m = lq.mask_of(g)
                if m is None:
                    continue
                span = lq.span_of(g)
                old = kept.get(id(sh))
                # notes' box: looked up again only after a shape change
                made = old[2] if old and old[3] == self.app.shapes_gen else self.stir_made(sh, "liquify")
                shows = g.get("moves") == "shape" and g.get("map") and g.get("on") is not False
                if shows:
                    fwd = (lq.map_of(g), lq.full(g)["strength"])
                mark = (sh["recolour"]["liquify"]["frozen"], span, g.get("map") if shows else None,
                        g.get("strength") if shows else None)
            if m is None or made is None:
                continue
            key = (id(made[1]), mark, view)
            got = kept.get(id(sh))
            if got is None or got[0] != key:
                got = (key, self.liquify_mask_pic(made, m, W, H, span, fwd))
            got = got[:2] + (made, self.app.shapes_gen)
            self._lq_masks[id(sh)] = got
            if got[1]:
                pic, x, y = got[1]
                self.create_image(x, y, image=pic, anchor="nw", tags="lqmask")
        self.tag_raise("lqmask")
        self.tag_raise("lqbrush")
        self.liquify_under_frame()

    def liquify_mask_pic(self, made, m, W, H, span=lq.SPAN, fwd=None):
        """(picture, x, y) of mask m's tint over a shape, or None. span: the map's reach; fwd: (Shape map, Strength) for
        where points show."""
        from roll.tiles import see_through
        if span == lq.SPAN:
            x0, y0, x1, y1 = self.liquify_box(made)
        else:
            t0, t1, k0, k1 = box_of(made[1])
            rc, n, own, _ = made
            for a, b in ((span[0], span[1]), (span[2], span[3]), (span[0], span[3]), (span[2], span[1])):
                t, k = centre_spot(rc, n, own, [100 * a, 100 * b])
                t0, t1, k0, k1 = min(t0, t), max(t1, t), min(k0, k), max(k1, k)
            x0, y0, x1, y1 = self.liquify_box(made, (t0, t1, k0, k1))
        # tint never over the keyboard or ruler edges
        X0 = max(int(math.floor(x0)), int(math.floor(self.kb_w)) + 1)
        Y0 = max(int(math.floor(y0)), int(math.floor(self.ruler_h)) + 1)
        X1, Y1 = min(int(math.ceil(x1)), W), min(int(math.ceil(y1)), H)
        if X1 <= X0 or Y1 <= Y0:
            return None
        s = MASK_STEP
        nx, ny = -(-(X1 - X0) // s), -(-(Y1 - Y0) // s)
        # box may be turned, flipped or stretched; straight lines stay straight, so 3 spots give every pixel's place
        u0, J = self.liquify_at(made, span, X0 + s / 2, Y0 + s / 2)  # in the map's units
        i, j = np.meshgrid(np.arange(nx) * s, np.arange(ny) * s)
        u = u0[0] + J[0][0] * i + J[0][1] * j
        v = u0[1] + J[1][0] * i + J[1][1] * j
        inside = (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1)
        if fwd is not None:
            val = lq.shown_mask(m, fwd[0], u, v, fwd[1], lq.map_scale(span)) * inside
        else:
            val = lq.sample(m[..., None], u, v)[..., 0] * inside
        if not (val > 1 / 255).any():
            return None
        rgba = np.empty((ny, nx, 4), np.uint8)
        rgba[..., :3] = look.rgb(look.LIQUIFY_FREEZE)
        rgba[..., 3] = np.clip(val * MASK_ALPHA * 255, 0, 255).astype(np.uint8)
        small = see_through(self, rgba)
        import tkinter as tk
        pic = tk.PhotoImage(master=self, width=X1 - X0, height=Y1 - Y0)
        pic.tk.call(pic, "copy", small, "-zoom", s, s)
        return pic, X0, Y0

    def liquify_all(self, kind):
        """The window's buttons on every selected shape (one undo step): restore (bends gone, mask kept), freeze, thaw,
        invert (mask turned inside out)."""
        app = self.app
        names = {"restore": "liquify.undo_restore_all", "freeze": "liquify.undo_mask", "thaw": "liquify.undo_mask",
                 "invert": "liquify.undo_mask"}

        def change(old, sh):
            got = (old or {}).get("liquify")
            if got:
                a, m = lq.map_of(got), lq.mask_of(got)
            else:
                if kind in ("restore", "thaw"):
                    return old
                made = self.stir_made(sh, "liquify")
                if made is None:
                    return old
                x0, y0, x1, y1 = self.liquify_box(made)
                a, m = lq.empty(lq.new_grid(x1 - x0, y1 - y0)), None
            zeros = np.zeros(a.shape[:2])
            if kind == "restore":
                a = zeros[..., None].repeat(2, 2)
            elif kind == "freeze":
                m = zeros + 1.0
            elif kind == "thaw":
                m = None
            else:
                m = 1.0 - (zeros if m is None else m)
            w = app.liquify_window
            new = lq.with_arrays(got or ({"edge": w.edge, **w.kind_picks(sh)} if w else {}), a, m)
            base = dict(old) if old else {"mode": KEEP, "seed": new_seed()}
            if new:
                base["liquify"] = new
            else:
                base.pop("liquify", None)
            return base
        if kind == "restore":
            app.change_recolour(change, tr(names[kind]))
        else:  # mask only: no notes made again, no repaint
            tgts = app.recolour_targets()
            olds = [clean_recolour(t.get("recolour")) for t in tgts]
            news = [ordered(o, clean_recolour(change(o, t))) for o, t in zip(olds, tgts)]
            if any(o != n for o, n in zip(olds, news)):
                app.push_undo(name=tr(names[kind]))
                for t, r in zip(tgts, news):
                    if r:
                        t["recolour"] = r
                    else:
                        t.pop("recolour", None)
                app.sync_recolour()
                app.schedule_autosave()
        self.draw_liquify_mask()

    # ---- the brush on screen

    def liquify_motion(self, e):
        if self.liquify_on() or getattr(self, "lq_mouse", None):
            self.lq_mouse = (e.x, e.y)
            self.lq_state = e.state & (SHIFT | CTRL)
            self.draw_liquify_brush()

    def liquify_leave(self, e=None):
        if getattr(self, "lq_mouse", None):
            self.lq_mouse = None
            self.draw_liquify_brush()

    def draw_liquify_brush(self):
        """Draws the brush circles (inner = Density) and, while smoothing trails it, the string to the mouse."""
        self.delete("lqbrush")
        w = getattr(self.app, "liquify_window", None)
        st = getattr(self, "lq", None)
        m = (st or {}).get("mouse") or getattr(self, "lq_mouse", None)
        if not w or not m or self.sx is None or m[0] < self.kb_w or m[1] < self.ruler_h:
            return
        x, y = st["p"] if st else m
        r = w.size_px() / 2
        line = max(1, round(self.scale))
        band = line + 2 * max(1, round(self.scale))
        a = self.liquify_start() if not st else None
        if st and st.get("line"):  # a held straight stroke keeps its line shown
            self.draw_liquify_way(st["line"][0], st["line"][1], r, line, band)
        elif a and getattr(self, "lq_state", 0) & SHIFT:  # Shift held: preview the next Shift+click stroke from the
        # start
            x, y = self.liquify_aim(a, m, self.lq_state)  # the stroke's end (from the aim)
            self.draw_liquify_way(a, (x, y), r, line, band)
        elif a:  # start placed: its circle stays (user 2026-11-07)
            self.draw_liquify_way(a, a, r, line, band)
        for width, col in ((band, look.ROLL_BG), (line, look.LIQUIFY_BRUSH)):
            self.create_oval(x - r, y - r, x + r, y + r, outline=col, width=width, tags="lqbrush")
        h = r * w.brush["density"] / 100.0
        if 2 < h < r - 2:
            self.create_oval(x - h, y - h, x + h, y + h, outline=look.LIQUIFY_BRUSH, width=line, dash=(2, 3),
                             tags="lqbrush")
        if st and math.hypot(m[0] - x, m[1] - y) > 1:
            for width, col in ((band, look.ROLL_BG), (line, look.LIQUIFY_BRUSH)):
                self.create_line(x, y, m[0], m[1], fill=col, width=width, tags="lqbrush")
        self.tag_raise("lqbrush")
        self.liquify_under_frame()

    def liquify_under_frame(self):
        """Puts the brush and its freeze tint under the keys and ruler (user 2026-11-18). Skipped during a redraw: the
        kept keyboard sits low then, and the redraw puts them in place."""
        if not self.__dict__.get("_redrawing") and self.find_withtag("frame"):
            self.tag_lower("lqmask", "frame")
            self.tag_lower("lqbrush", "frame")

    def draw_liquify_way(self, a, b, r, line, band):
        """Preview of a straight stroke: dashed start circle, then a line to b with push arrows (user 2026-11-07)."""
        ax, ay = a
        self.create_oval(ax - r, ay - r, ax + r, ay + r, outline=look.ROLL_BG, width=band, tags="lqbrush")
        self.create_oval(ax - r, ay - r, ax + r, ay + r, outline=look.LIQUIFY_BRUSH, width=line, dash=(4, 3),
                         tags="lqbrush")
        d = math.hypot(b[0] - ax, b[1] - ay)
        if d < 2:
            return
        ux, uy = (b[0] - ax) / d, (b[1] - ay) / d
        size = 7 * max(1, round(self.scale))
        # Only the on-screen part: a start far off would draw thousands of arrows (audit 2026-12-07).
        m = size + band + 2
        seen = clip_segment(ax, ay, b[0], b[1], (-m, -m, self.winfo_width() + m, self.winfo_height() + m))
        if seen is None:
            return
        for width, col in ((band, look.ROLL_BG), (line, look.LIQUIFY_BRUSH)):
            self.create_line(*seen, fill=col, width=width, tags="lqbrush")
        n = max(1, int(d // ARROW_EVERY))
        t0, t1 = math.hypot(seen[0] - ax, seen[1] - ay), math.hypot(seen[2] - ax, seen[3] - ay)
        first, last = max(0, math.ceil(t0 * (n + 1) / d) - 2), min(n, math.floor(t1 * (n + 1) / d) + 1)
        for i in range(first, last):
            t = d * (i + 1) / (n + 1)
            cx, cy = ax + ux * t, ay + uy * t
            pts = (cx - ux * size - uy * size, cy - uy * size + ux * size, cx, cy,
                   cx - ux * size + uy * size, cy - uy * size - ux * size)
            for width, col in ((band, look.ROLL_BG), (line, look.LIQUIFY_BRUSH)):
                long_line(self, pts, fill=col, width=width, capstyle="round", joinstyle="round", tags="lqbrush")
