"""The Hz bass window's Bend tool (B; user, 2026-10-10): each note's own bend line (tone["bend"] = [[u, keys], ...],
u 0..1 along the note, so it stretches with it; heard on top of everything else, any distance (not the Range knob):
notes/hz_lines.note_bend), edited right on the note.

A click on a note (or on its bend line, wherever it has gone) adds a point there and holds it; a point dragged moves
(between its neighbours; the end points only up / down). Points snap to the grid and to whole keys (Shift = free:
any tick, any cent). Right-click a point (or Delete while holding it) = it goes; a line back at 0 everywhere = no
bend. Each change is one undo step. Empty space works exactly like the Select tool (user, 2026-10-10: box,
Ctrl+box adds, a click unselects, double-click pastes; hz_mouse checks the tool for "select" / "bend"). A
right-click on a note's bend line or curve square = that note's menu (on a point: the point goes). A note's menu
(any tool) has a Bend submenu: Copy bend, Paste bend onto it / the selected notes, Clear bend, and ready shapes
(Scoop up, Fall off, Wobble: shaped) that replace the bend.
A small square sits half way along each piece between two points that differ: dragged up / down it curves the
piece (like a slide's square: sticks to straight within BEND_STICK px, Shift = free; hollow = straight), stored
as the first point's third number (hz_lines.bent_part); double-click it = straight again."""

import copy
import math
import tkinter as tk

import numpy as np

from files.lang import tr, trn
from files.mathexpr import fmt
from notes.hzbass import (NOTE_BEND_MOST, ON_POINT, SLIDE_BEND, bend_of, bends, line_at, merge_wobbles, note_bend, pitch,
                          depth_most, handles, line_curved, piece_curved, side_handles, with_handles, wobble_edges,
                          wobble_points)
from notes.hz_settings import keep_forward
from roll.roll_shared import SHIFT
from window import look
from window.widgets import delete_menu

NEAR = 6  # px: how near a press grabs a point
WOBBLE_SPOTS = 4000
EDGE_GAP = 1e-9  # beats: offset to read a wobble jump's two sides
DOT_GAP = 4  # px: closer dots than this are skipped
LINE_NEAR = 4  # px: a press this close to a line adds a point
BEND_STICK = 5  # px: a square this close to straight sticks (Shift = free)
SQUARE_ROOM = 20  # px: narrower pieces get no square
BEND = look.HZ_BEND
BEND_TOOLS = ("bend", "sketch")
# drag kinds bend_drag / bend_release take (Sketch's included)
BEND_DRAGS = ("bendpt", "bendcurve", "sketchpiece", "sketchend", "wobbledepth", "wobblerate", "wobblespeed",
              "wobbleend", "bendhandle")
HANDLE_DOT = 3.5  # px: half a handle's diamond size
HANDLE_AUTO = 1 / 3  # share of the piece where Alt+click puts a handle
WOBBLE_DRAGS = ("wobbledepth", "wobblerate", "wobblespeed")  # wobble drags change every selected note alike


class HzBend:
    def bending(self):
        return self.tool.get() in BEND_TOOLS

    def bend_most(self):
        """Keys each way a note's bend may go (not the Pitch Range; user 2026-10-28)."""
        return NOTE_BEND_MOST

    def bent_pitch(self, n, beat, most=None):
        """Note n's pitch (keys) at beat, bend line included."""
        got = note_bend(n, np.array([beat], float), self.bend_most() if most is None else most)
        return pitch(n) + (0.0 if got is None else float(got[0]))

    def bend_line(self, n, most, whole=False):
        """(beats, keys) along note n's bend line for drawing; a wobble is drawn exactly (user 2026-10-28); whole = all
        of it."""
        pts = n.get("bend") or ()
        lo, hi, count = n["t"], n["t"] + n["len"], 49
        # curved pieces need the fine spots too (user 2026-11-13); straight ones only their points
        if whole and (n.get("wobble") or line_curved(pts)):
            count = int(min(WOBBLE_SPOTS, max(49, n["len"] * self.sx / 2)))
        elif n.get("wobble") or line_curved(pts):
            pad = 4 / max(self.sx, 1e-9)
            lo = max(lo, self.beat_at(self.kb_w) - pad)
            hi = min(hi, self.beat_at(self.canvas.winfo_width()) + pad)
            if hi <= lo:
                lo, hi = n["t"], n["t"] + n["len"]
            count = int(min(WOBBLE_SPOTS, max(49, (hi - lo) * self.sx / 2)))
        key = (n["t"], n["len"], n["key"], n.get("cents"), repr(pts), repr(n.get("wobble")), repr(n.get("bend_at")),
               most, lo, hi, count)
        cache = self.__dict__.setdefault("_bend_lines", {})
        if key in cache:
            return cache[key]
        at = np.array([n["t"] + p[0] * n["len"] for p in pts], float)
        edges = np.array(wobble_edges(n, WOBBLE_SPOTS, lo, hi) if n.get("wobble") else [], float)
        even = np.linspace(lo, hi, count)
        fixed = np.sort(np.concatenate([at, edges]))  # spots next to a point or edge are dropped (drawn exactly anyway)
        if len(fixed):
            k = np.clip(np.searchsorted(fixed, even), 1, len(fixed)) - 1
            near = np.minimum(np.abs(even - fixed[k]), np.abs(even - fixed[np.minimum(k + 1, len(fixed) - 1)]))
            even = even[near > 1e-7]
        # sort: beat, then arriving line / points / leaving line
        beats = np.concatenate([even, at, edges, edges])
        order = np.concatenate([np.ones(len(even)), np.ones(len(at)), np.zeros(len(edges)), np.full(len(edges), 2.0)])
        number = np.concatenate([np.full(len(even), -1.0), np.arange(len(at), dtype=float),
                                 np.full(2 * len(edges), -1.0)])
        keys = np.concatenate([note_bend(n, even, most) if len(even) else [],
                               np.clip([p[1] for p in pts], -most, most) if pts else [],
                               note_bend(n, edges - EDGE_GAP, most) if len(edges) else [],
                               note_bend(n, edges + EDGE_GAP, most) if len(edges) else []])
        sort = np.lexsort((number, order, beats))
        if len(cache) > 1000:
            cache.clear()
        got = cache[key] = (beats[sort], pitch(n) + keys[sort])
        return got

    def bend_points(self):
        """[(x, y, tone, point)] of the bend points in view (Bend tool only), thinned by DOT_GAP."""
        if not self.bending():
            return []
        most, w, out = self.bend_most(), self.canvas.winfo_width(), []
        gap = DOT_GAP * self.s
        held = self.drag and self.drag.get("kind") == "bendpt" and (self.drag["i"], self.drag["j"])
        for i, n in enumerate(self.tones):
            # Sketch: a plain note's ends count too
            pts = n.get("bend") or (self.sketching() and ([0.0, 0.0], [1.0, 0.0]))
            if not pts or self.x_of(n["t"] + n["len"]) < self.kb_w or self.x_of(n["t"]) > w:
                continue
            xs = self.x_of(n["t"] + np.array([p[0] for p in pts]) * n["len"])
            ys = self.pitch_y(pitch(n) + np.clip([p[1] for p in pts], -most, most))
            last = None  # point shown before: (its number, x)
            for j, (x, y) in enumerate(zip(xs.tolist(), ys.tolist())):
                end = j in (0, len(pts) - 1) or held == (i, j)
                jump = last is not None and last[0] == j - 1 and pts[j][0] == pts[j - 1][0]  # a jump's other half is
                # always shown
                if not end and not jump and (last is not None and abs(x - last[1]) < gap
                                             or not self.kb_w - gap <= x <= w + gap):
                    continue
                out.append((x, y, i, j))
                last = (j, x)
        return out

    def bend_squares(self):
        """[(x, y, tone, piece, keys at start, keys at end)] of the curve squares in view; Sketch: curved pieces only
        (user 2026-10-28)."""
        if not self.bending():
            return []
        out = []
        for i, j in {(i, j) for _, _, i, j in self.bend_points()}:
            pts = self.tones[i].get("bend") or ()
            # Bezier pieces count as curved; with Alt held, every piece
            if self.sketching() and not self.sketch_alt and not (j + 1 < len(pts) and bend_of(pts[j])):
                continue
            q = self.piece_square(i, j)
            if q:
                out.append(q)
        return out

    def piece_square(self, i, j, room=True):
        """(x, y, i, j, keys at start, keys at end) of piece j's square, None if none; room=False ignores width."""
        n = self.tones[i]
        pts = n.get("bend") or ()
        if j + 1 >= len(pts):
            return None
        (u0, k0), (u1, k1) = pts[j][:2], pts[j + 1][:2]
        x0, x1 = self.x_of(n["t"] + u0 * n["len"]), self.x_of(n["t"] + u1 * n["len"])
        most = self.bend_most()
        if (abs(k1 - k0) < 1e-9 or room and x1 - x0 < SQUARE_ROOM * self.s or u1 <= u0
                or max(abs(k0), abs(k1)) > most + 1e-9):
            return None
        at = 0.25 if len(pts[j]) > 3 and pts[j][3] == "s" else 0.5  # an S piece: square at a quarter, like a slide's
        k = float(line_at(pts, u0 + (u1 - u0) * at))
        return x0 + (x1 - x0) * at, self.pitch_y(pitch(n) + k), i, j, k0, k1

    def bend_hit(self, x, y):
        """What the Bend tool grabs at (x, y): ("point" / "curve" / "note" / "end" / "wobble" / "handle" / "slide",
        ...), or None."""
        which = self.depth_hit(x, y) if self.sketching() else None
        if which:
            return "wobble", self.picked_piece()[0], which
        r = NEAR * self.s
        grip = None  # Sketch: nearest handle in reach; a nearer point wins
        for hx, hy, _, _, i, j, side in reversed(self.handle_spots()):  # a handle on its own point (zoomed out) would
        # hide the point
            d = max(abs(x - hx), abs(y - hy))
            if d <= r and (grip is None or d < grip[0]):
                grip = (d, ("handle", i, j, side))
        xs = (x - r, x + r)  # slides within reach only
        slides = [max(abs(x - dx), abs(y - dy)) for dx, dy, *_ in self.dots(xs) + self.handles(xs)]
        for px, py, i, j in reversed(self.bend_points()):
            d = max(abs(x - px), abs(y - py))
            if d <= r and (grip is None or d < grip[0]):  # a slide's dot nearer still wins, e.g. one just after a
            # note's end
                if min(slides, default=r + 1) < d:
                    return ("slide",)
                return "point", i, j
        if grip:
            return grip[1]
        for sx, sy, i, j, *_ in self.bend_squares():
            if abs(x - sx) <= r and abs(y - sy) <= r:
                return "curve", i, j
        r = 6 * self.s  # same reach as hz_mouse.hit
        xs = (x - r, x + r)
        if any(abs(x - dx) <= r and abs(y - dy) <= r for dx, dy, *_ in self.dots(xs) + self.handles(xs)):
            return ("slide",)
        if x < self.kb_w or y < self.ruler_h:
            return None
        most, beat = self.bend_most(), self.beat_at(x)
        reach = self.sketch_reach()
        for i in range(len(self.tones) - 1, -1, -1):
            n = self.tones[i]
            x0, x1, y0 = self.x_of(n["t"]), self.x_of(n["t"] + n["len"]), self.y_of(n["key"])
            if self.sketching():  # Sketch: only the drawn line counts (jumps too), not the note's row
                if x0 - reach <= x <= max(x1, x0 + 2) + reach and self.sketch_near(n, x, y, reach, most):
                    return "note", i
                continue
            if not x0 - 1 <= x <= max(x1, x0 + 2) + 1:
                continue
            if y0 <= y < y0 + self.sy or bends(n) and abs(y - self.pitch_y(self.bent_pitch(n, beat, most))) <= \
                    LINE_NEAR * self.s:
                return "note", i
        i = self.sketch_end_hit(x, y) if self.sketching() else None
        return None if i is None else ("end", i)

    def bend_spot(self, n, e):
        """[u, keys] at the mouse for note n: nearest grid line and whole keys (Shift: any tick, keys to the cent),
        within bend_most."""
        u = (self.snap(self.beat_at(e.x), e) - n["t"]) / max(n["len"], 1e-12)
        k = self.top + 0.5 - (e.y - self.ruler_h) / self.sy - pitch(n)  # inverse of pitch_y
        k = round(k, 2) if e.state & SHIFT else float(round(k))
        most = self.bend_most()
        return [min(1.0, max(0.0, u)), max(-most, min(most, k))]

    def bend_press(self, e):
        """Press with the Bend tool: hold a point, or add one on a note; False on empty space or a slide."""
        if not self.bending():
            return False
        hit = self.bend_hit(e.x, e.y)
        if hit is None or hit[0] == "slide":
            return False
        kept = self.kept_box()
        self.press_was = (set(self.sel), kept)  # Esc / Ctrl+Z while held go back to this
        self.drop_drag()
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, (sorted(self.sel), kept and list(kept), len(before), self.sketch_pick))
        i, n = hit[1], self.tones[hit[1]]
        if hit[0] == "handle":  # Sketch: hold a point's handle; Alt moves that side alone
            self.drag = {"kind": "bendhandle", "i": i, "j": hit[2], "side": hit[3], "before": before, "x": e.x,
                         "y": e.y, "moved": False, "alone": self.curving(e.state), "name": tr("hz.step_handles")}
            self.redraw()
            return True
        if hit[0] == "point" and self.sketching() and self.curving(e.state):  # Alt+click a point toggles its handles
            return self.handles_toggle(e, i, hit[2], before)
        if not (self.sketching() and hit[0] in ("wobble", "note") and i in self.sel):  # Sketch: pressing one of several
        # selected notes keeps them selected; their wobbles change alike (2026-11-13)
            self.sel, self.box_kept = {i}, None
        if hit[0] == "wobble":  # Sketch: the picked piece's wobble depth
            return self.sketch_depth(e, i, hit[2], before)
        if hit[0] == "note" and self.sketching():  # Sketch: hold the piece (Alt: a curve); a double-click adds a point
            return self.sketch_piece(e, i, before)
        if hit[0] == "end":  # Sketch's ">": the note's length
            self.drag = {"kind": "sketchend", "i": i, "before": before, "orig": copy.deepcopy(self.tones), "x": e.x,
                         "y": e.y, "moved": False, "name": tr("hz.step_length")}
            self.redraw()
            return True
        if hit[0] == "point" and not n.get("bend"):  # Sketch: a plain note's end gets its line, at 0
            n["bend"] = [[0.0, 0.0], [1.0, 0.0]]
        if hit[0] == "curve":  # the square moves as far as the mouse goes from where it was grabbed
            square = next(q for q in self.bend_squares() if q[2:4] == (i, hit[2]))
            self.drag = {"kind": "bendcurve", "i": i, "j": hit[2], "before": before, "x": e.x, "y": e.y,
                         "moved": False, "square": square, "name": tr("hz.step_note_bend_curve")}
            self.redraw()
            return True
        if hit[0] == "point":
            j = hit[2]
        else:
            u, k = self.bend_spot(n, e)
            pts = [list(p) for p in n.get("bend") or ([0.0, 0.0], [1.0, 0.0])]
            j = next((j for j, p in enumerate(pts) if abs(p[0] - u) < 1e-9), None)
            if j is None:  # a new point goes after any at the same spot
                j = sum(p[0] <= u for p in pts)
                pts.insert(j, [u, k])  # a wobble across it rides it (one wobble, 2026-11-13)
            else:
                pts[j][1] = k
            n["bend"] = pts
        p = n["bend"][j]
        self.drag = {"kind": "bendpt", "i": i, "j": j, "before": before, "x": e.x, "y": e.y,
                     "moved": hit[0] == "note", "pinned": p[0] in (0.0, 1.0), "name": tr("hz.step_note_bend"),
                     "wob": copy.deepcopy(n.get("wobble") or []), "old": p[0]}
        self.redraw()
        self.show_status(e)
        return True

    def bend_drag(self, e):
        d = self.drag
        if not d or d["kind"] not in BEND_DRAGS:
            return False
        if not d["moved"] and abs(e.x - d["x"]) < 4 and abs(e.y - d["y"]) < 4:
            return True  # a click (no move) changes nothing, even on a wobble
        d["moved"] = True
        n = self.tones[d["i"]]
        if d["kind"] == "sketchpiece":
            return self.sketch_piece_to(d, n, e)
        if d["kind"] == "sketchend":
            return self.sketch_end_to(d, n, e)
        if d["kind"] == "wobbledepth":
            return self.sketch_depth_to(d, n, e)
        if d["kind"] == "wobblerate":
            return self.sketch_rate_to(d, n, e)
        if d["kind"] == "wobblespeed":
            return self.sketch_speed_to(d, n, e)
        if d["kind"] == "wobbleend":
            return self.sketch_post_to(d, n, e)
        if d["kind"] == "bendcurve":  # how far along the piece's two keys the square is dragged
            _, sy, _, j, k0, k1 = d["square"]
            y = sy + e.y - d["y"]
            part = (self.top + 0.5 - (y - self.ruler_h) / self.sy - pitch(n) - k0) / (k1 - k0)  # inverse of pitch_y
            p = n["bend"][j]
            s = d.setdefault("s", len(p) > 3 and p[3] == "s")  # an S stays an S: its square a quarter of the way
            at = 0.25 if s else 0.5  # the square sits at (1 + b) / 4 up (2 for a plain curve), so b comes from the
            # mouse
            straight = self.pitch_y(pitch(n) + k0 + (k1 - k0) * at)
            b = 0.0
            if abs(y - straight) > BEND_STICK * self.s or e.state & SHIFT:  # else the square sticks to straight
                b = min(SLIDE_BEND, max(-SLIDE_BEND, (4.0 if s else 2.0) * part - 1.0))
            set_curve(n["bend"], j, b, s)  # a Bezier piece's handles go: a plain curve instead
            self.redraw()
            return True
        if d["kind"] == "bendhandle":  # Sketch: a point's Bezier handle
            return self.handle_to(d, n, e)
        pts, j = n["bend"], d["j"]
        u, k = self.bend_spot(n, e)
        if not d["pinned"]:  # kept between its neighbours; two at one spot is a jump
            lo = pts[j - 1][0] if j > 0 else 0.0
            hi = pts[j + 1][0] if j + 1 < len(pts) else 1.0
            pts[j][0] = min(hi, max(lo, u))
            if "wob" in d:  # a wobble end on the point follows: only its two pieces
                follow_wobble(n, d["wob"], j, d["old"])
        pts[j][1] = k
        self.redraw()
        self.show_status(e)
        return True

    def bend_release(self, e):
        d = self.drag
        if not d or d["kind"] not in BEND_DRAGS:
            return False
        self.drop_drag()
        if d["kind"] == "sketchpiece" and not d["moved"]:  # Sketch: a click picks the piece and shows its depth line
            pts = d["orig"] or ([0.0, 0.0], [1.0, 0.0])  # the whole wobble over it when it has one
            j = d["j"] or 0  # Shift: the picked stretch grows to it
            if self.sketch_widen(d, pts[j][0], pts[j + 1][0], e.state & SHIFT):
                return True
        if d["kind"] == "wobblerate" and not d["moved"]:  # Sketch: a click on the speed post opens its speed strip
            self.speed_toggle()
        if d["kind"] == "bendhandle" and not d["moved"] and not d.get("made"):  # a tapped handle goes straight again
            self.handle_straight(d["i"], d["j"], d["side"])
        if d["kind"] in WOBBLE_DRAGS + ("wobbleend",):
            if self.tones[d["i"]] == d["before"][d["i"]]:  # back where it started: every note restored, so no undo step
                self.tones[:] = copy.deepcopy(d["before"])
            elif d["kind"] != "wobbleend":
                self.spread_pick(d["i"], d["at"])  # the other selected notes get the same
            else:  # an end post: the other selected notes' same point moves too
                for k in self.sel:
                    if k != d["i"] and k < len(self.tones) and self.tones[k] != d["before"][k]:
                        tidy_bend(self.tones[k], True)
        self.bend_done(d)
        return True

    def bend_done(self, d, name=None):
        """Finish drag d: tidy the bend, one undo step if anything changed."""
        tidy_bend(self.tones[d["i"]], self.sketching())
        if self.tones != d["before"]:
            self.commit(name or d["name"], d["before"])
        else:
            self.redraw()

    def bend_delete_dragged(self):
        """Delete during a held drag: the point goes, or a square's piece goes straight (one undo step)."""
        d = self.drag
        self.end_drag()
        if d["kind"] == "wobblespeed":  # Sketch's speed line: back to even speed
            run = self.wobble_run(self.tones[d["i"]], *d["at"])
            if run:
                run.pop("speed", None)
                self.spread_pick(d["i"], d["at"])  # the other selected notes too
            self.bend_done(d, tr("hz.step_wobble_speed_line"))
            return
        if d["kind"] == "wobbleend":  # an end post: its moved points go back on every selected note, then the wobble
        # goes
            self.tones[:] = copy.deepcopy(d["before"])
            d["at"] = list(d["at0"])
            self.sketch_pick, self.sketch_speed = d["pick"]
        if d["kind"] in ("wobbledepth", "wobblerate", "wobbleend"):  # Sketch's depth line, speed post or end post: the
        # wobble goes
            self.sketch_depth_gone(d)
            self.spread_pick(d["i"], d["at"], gone=True)
            self.bend_done(d, tr("hz.step_wobble_delete"))
            return
        pts = self.tones[d["i"]]["bend"]
        if d["kind"] == "bendcurve":
            set_curve(pts, d["j"], 0.0)
        elif d["kind"] == "bendhandle":  # that side goes straight again
            self.tones[:] = copy.deepcopy(d["before"])
            self.handle_straight(d["i"], d["j"], d["side"])
            self.bend_done(d, tr("hz.step_handles"))
            return
        else:
            drop_point(self.tones[d["i"]], d["j"])  # its wobbles are merged
        self.bend_done(d, tr("hz.step_note_bend_delete") if d["kind"] == "bendpt" else None)
        self.point_again()

    def bend_double(self, e):
        """Double-click with the Bend tool: a square goes straight; on a note or point, a second press. False
        otherwise."""
        if not self.bending():
            return False
        hit = self.bend_hit(e.x, e.y)
        if not hit or hit[0] == "slide":
            return False
        if hit[0] == "wobble" and hit[2][0] == "line":  # Sketch's depth line: a point is added and held; its points,
        # post and buttons take a press
            return self.sketch_depth_double(e, hit[1], hit[2])
        if hit[0] == "wobble" and hit[2][0] == "sline":  # Sketch's speed strip: a speed point is added and held
            return self.sketch_speed_double(e, hit[1], hit[2])
        if self.sketching() and hit[0] in ("point", "handle") and self.curving(e.state):  # a quick second Alt+click
        # turns handles off, never deletes the point
            self.on_press(e)
            return True
        if self.sketching() and hit[0] in ("note", "point", "curve"):  # Sketch: a double-click adds or takes away a
        # point, also on a square
            return self.sketch_double(e, hit[:2] if hit[0] == "curve" else hit)
            # Straight is in the right-click menu
        if hit[0] != "curve":
            self.on_press(e)
            return True
        self.drop_drag()
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        set_curve(self.tones[hit[1]]["bend"], hit[2], 0.0)
        self.bend_done({"i": hit[1], "before": before}, tr("hz.step_note_bend_curve"))
        return True

    def bend_menu(self, e):
        """Right-click with the Bend tool: a point's menu (Delete point). False elsewhere."""
        if not self.bending():
            return False
        hit = self.bend_hit(e.x, e.y)
        if hit and hit[0] == "handle":  # Sketch: a right-clicked handle goes straight, one step
            before = copy.deepcopy(self.tones)
            self.sel_before = (before, self.sel_state())
            self.handle_straight(hit[1], hit[2], hit[3])
            self.bend_done({"i": hit[1], "before": before}, tr("hz.step_handles"))
            return True
        if hit and hit[0] == "wobble":  # Sketch's depth / speed line: a middle point's Delete menu, else the wobble
        # menu
            if self.sketch_depth_can_drop(hit[1], hit[2]):
                return delete_menu(self.canvas, e, lambda i=hit[1], w=hit[2]: self.sketch_depth_drop(i, w))
            return self.sketch_wobble_menu(e, hit[1])
        if hit and hit[0] == "curve" and self.sketching():
            self.sketch_curve_menu(e, hit[1], hit[2])
            return True
        if not hit or hit[0] != "point":
            return False
        if hit[2] in (0, len(self.tones[hit[1]].get("bend") or "..") - 1):  # start and end: the note's menu instead
            return False
        # right-click opens a menu, never deletes at once (controls.md)
        return delete_menu(self.canvas, e, lambda i=hit[1], j=hit[2]: self.bend_drop(i, j))

    def bend_drop(self, i, j):
        """Take away middle point j of note i (one undo step); no-op if it's no longer a middle point."""
        if self.drag or not 0 <= i < len(self.tones) or not 0 < j < len(self.tones[i].get("bend") or "..") - 1:
            return
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        drop_point(self.tones[i], j)
        self.bend_done({"i": i, "before": before}, tr("hz.step_note_bend_delete"))
        self.point_again()

    def bend_motion(self, e):
        """Pointer with the Bend tool: hand on a point, arrows on a square, pencil on a note; False elsewhere."""
        if not self.bending():
            return False
        if not getattr(e, "recheck", False):  # a recheck after a redraw keeps Alt's squares as they are
            self.sketch_alt_to(self.curving(e.state))
        hit = self.bend_hit(e.x, e.y)
        if not hit or hit[0] == "slide":
            return False
        inner = hit[0] == "wobble" and (hit[2][0] == "pt" and 0 < hit[2][1] < len(self.depth_shape()[0]) - 1
                                        or hit[2][0] == "spt" and 0 < hit[2][1] < len(self.speed_shape()[0]) - 1)
        cursor = ("fleur" if hit[0] in ("point", "handle") or inner else
                  "hand2" if hit[0] == "wobble" and hit[2][0] in ("preset", "lock") else
                  "arrow" if hit[0] == "wobble" and hit[2][0] == "strip" else
                  "sb_h_double_arrow" if hit[0] == "end" or hit[0] == "wobble" and (hit[2] == "speed"
                                                                                      or hit[2][0] == "post") else
                  "sb_v_double_arrow" if hit[0] == "curve" or self.sketching() else
                  self.pencil)  # Sketch: a press on the line holds its piece
        self.canvas.config(cursor=cursor)
        self.show_status(e)
        return True

    def bend_status(self):
        """Status-line text for a held point: how far it bends."""
        d = self.drag
        if not d or d["kind"] != "bendpt":
            return ""
        k = self.tones[d["i"]]["bend"][d["j"]][1]
        return "     " + trn("hz.bend_keys", abs(float(fmt(k))), keys=("+" if k > 0 else "") + fmt(k))

    def bend_items(self, menu, i):
        """Right-click Bend submenu for note i and its selected notes: copy, paste, clear."""
        sub = tk.Menu(menu, tearoff=0)
        picked = sorted(self.sel) if i in self.sel else [i]
        own = next((j for j in [i] + picked if bends(self.tones[j])), None)
        sub.add_command(label=tr("hz.bend_copy"), command=lambda: self.copy_bend(own),
                        state="normal" if own is not None else "disabled")
        sub.add_command(label=tr("hz.bend_paste"), command=lambda: self.set_bends(picked, self.app.hz_bend_clip,
                                                                                   tr("hz.step_note_bend_paste")),
                        state="normal" if self.app.hz_bend_clip else "disabled")
        sub.add_command(label=tr("hz.bend_clear"), command=lambda: self.set_bends(picked, None,
                                                                                   tr("hz.step_note_bend_clear")),
                        state="normal" if any(bends(self.tones[j]) for j in picked) else "disabled")
        sub.add_command(label=tr("hz.simplify"), command=lambda: self.simplify_bends(i),  # in hz_simplify.py
                        state="normal" if any(self.simplifies(self.tones[j]) for j in picked) else "disabled")
        sub.add_separator()
        for kind in SHAPES:
            sub.add_command(label=tr(f"hz.bend_{kind}"),
                            command=lambda kind=kind: self.set_bends(picked, kind, tr("hz.step_note_bend_shape")))
        menu.add_cascade(label=tr("hz.bend_menu"), menu=sub)
        menu.bend_sub = sub  # keeps the submenu alive while the menu shows
        menu.add_command(label=tr("hz.lfo_menu"), accelerator=tr("hz.lfo_key"),  # in hz_lfo.py
                         command=lambda: self.after_idle(lambda: self.open_lfo(i)))

    def copy_bend(self, i):
        """Keep note i's bend and wobbles in app.hz_bend_clip; they stretch to the note pasted on (a wobble's speed
        stays per beat)."""
        self.app.hz_bend_clip = copy.deepcopy({f: self.tones[i][f] for f in ("bend", "wobble") if self.tones[i].get(f)})
        self.say(tr("hz.bend_copied"))

    def set_bends(self, picked, pts, name):
        """Give notes `picked` the bend pts (None clears; a SHAPES name or a copy clip), one undo step."""
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        if isinstance(pts, str) and pts in SHAPES:  # R puts it on again (quick_ramp)
            self.app.hz_ramp_last = pts
        for j in picked:
            n = self.tones[j]
            n.pop("wobble", None)
            if isinstance(pts, list):  # an old clip with only the line
                pts = {"bend": pts}
            if pts in SHAPES:
                n["bend"] = shaped(pts, n["len"])
            elif pts:
                n.pop("bend", None)
                n.update(copy.deepcopy(pts))
            else:
                n.pop("bend", None)
            tidy_bend(n, self.sketching())
        if self.tones != before:
            self.commit(name, before)

    def quick_ramp(self):
        """Quick Ramp (R): the last ready shape on the selected notes, one undo step."""
        if self.drag or self.target() is None:
            return
        if not self.sel:
            return self.say(tr("hz.ramp_none"))
        kind = self.app.hz_ramp_last if self.app.hz_ramp_last in SHAPES else "scoop"
        self.set_bends(sorted(self.sel), kind, tr("hz.step_note_bend_shape"))
        self.say(tr("hz.ramp_done", shape=tr(f"hz.bend_{kind}")))

    def handle_end(self, n, j, side, h=None):
        """(x, y) of the end of point j's handle; side 0 = back, 1 = forward; h overrides the handles."""
        pts = n["bend"]
        h = h or handles(pts[j])
        u, k = pts[j][:2]
        other = pts[j - 1][0] if side == 0 else pts[j + 1][0]
        uh = u + h[2 * side] * (other - u)
        return self.x_of(n["t"] + uh * n["len"]), self.pitch_y(pitch(n) + k + h[2 * side + 1])

    def handle_spots(self):
        """[(x, y, point x, point y, note i, point j, side)] for the handles to show."""
        if not self.sketching():
            return []
        out, w = [], self.canvas.winfo_width()
        for i in sorted(self.sel):
            if i >= len(self.tones):
                continue
            n = self.tones[i]
            pts = n.get("bend") or ()
            if self.x_of(n["t"] + n["len"]) < self.kb_w or self.x_of(n["t"]) > w:
                continue
            for j, p in enumerate(pts):
                h = handles(p)
                if not h:
                    continue
                px, py = self.x_of(n["t"] + p[0] * n["len"]), self.pitch_y(pitch(n) + p[1])
                for side in (0, 1):
                    if (j > 0 if side == 0 else j + 1 < len(pts)) and (h[2 * side] or h[2 * side + 1]):
                        out.append((*self.handle_end(n, j, side), px, py, i, j, side))
        return out

    def handles_toggle(self, e, i, j, before):
        """Alt+click on point j: remove its handles, or add mirrored ones and start a drag on them."""
        n = self.tones[i]
        self.sel, self.box_kept = {i}, None
        pts = n["bend"] = [list(p) for p in n.get("bend") or ([0.0, 0.0], [1.0, 0.0])]
        if handles(pts[j]):
            pts[j] = with_handles(pts[j], None)
            self.bend_done({"i": i, "before": before}, tr("hz.step_handles"))
            return True
        # a jump (zero-width piece) gets no handle into it
        back = j > 0 and pts[j][0] - pts[j - 1][0] > 1e-12
        on = j + 1 < len(pts) and pts[j + 1][0] - pts[j][0] > 1e-12
        lo, hi = (j - 1 if back else j), (j + 1 if on else j)
        du = pts[hi][0] - pts[lo][0]
        slope = (pts[hi][1] - pts[lo][1]) / du if du > 1e-12 else 0.0  # keys per part of the note
        h = [0.0, 0.0, 0.0, 0.0]
        if back:
            h[0], h[1] = HANDLE_AUTO, -slope * HANDLE_AUTO * (pts[j][0] - pts[j - 1][0])
        if on:
            h[2], h[3] = HANDLE_AUTO, slope * HANDLE_AUTO * (pts[j + 1][0] - pts[j][0])
        if not (back or on):  # no piece either side: nothing to shape
            self.bend_done({"i": i, "before": before}, None)
            return True
        # a neighbouring power curve becomes Bézier first
        pts[j] = with_handles([pts[j][0], pts[j][1]], h)
        if j > 0 and bend_of(pts[j - 1]):
            pts[j - 1] = with_handles(pts[j - 1][:2], handles(pts[j - 1]))
        side = 1 if on else 0
        self.drag = {"kind": "bendhandle", "i": i, "j": j, "side": side, "before": before, "x": e.x, "y": e.y,
                     "moved": False, "alone": False, "made": True, "name": tr("hz.step_handles")}
        self.redraw()
        return True

    def handle_to(self, d, n, e):
        """Drag handle d's side to the mouse; the other side mirrors it unless d["alone"]."""
        pts, j, side = n["bend"], d["j"], d["side"]
        h = list(handles(pts[j]) or (0.0, 0.0, 0.0, 0.0))
        u, k = pts[j][:2]
        um = (self.beat_at(e.x) - n["t"]) / max(n["len"], 1e-12)
        km = self.top + 0.5 - (e.y - self.ruler_h) / self.sy - pitch(n)  # inverse of pitch_y
        most = 2.0 * self.bend_most()
        other = pts[j - 1][0] if side == 0 else pts[j + 1][0]
        width = abs(other - u)
        f = min(1.0, max(0.0, (um - u) / (other - u))) if width > 1e-12 else 0.0
        h[2 * side], h[2 * side + 1] = f, max(-most, min(most, km - k))
        o = 1 - side
        far = None if (j == 0 if o == 0 else j + 1 >= len(pts)) else pts[j - 1][0] if o == 0 else pts[j + 1][0]
        if not d["alone"] and far is not None and abs(far - u) > 1e-12:  # never mirror into a jump
            wo = abs(far - u)
            fo, ko = f * width / wo, -h[2 * side + 1]
            if fo > 1.0:  # shorter when past its own piece
                fo, ko = 1.0, ko / fo
            h[2 * o], h[2 * o + 1] = fo, ko
        pts[j] = with_handles(pts[j], h)  # all zero = no handles
        keep_forward(pts)  # a split can leave the next point's back handle past 1
        self.redraw()
        return True

    def handle_straight(self, i, j, side):
        """Remove point j's handle on side 0 (back) or 1 (forward)."""
        pts = self.tones[i].get("bend")
        if pts and j < len(pts) and handles(pts[j]):
            pts[j] = side_handles(pts[j], side != 0, side != 1)

    def draw_bends(self):
        """Draw bend lines, points and handles (Bend tool)."""
        if not self.bending():
            return
        c, s, most, w = self.paint, self.s, self.bend_most(), self.canvas.winfo_width()
        r = HANDLE_DOT * s
        for hx, hy, px, py, *_ in self.handle_spots():  # Sketch handles: a line and a diamond each
            c.create_line(px, py, hx, hy, fill=BEND, width=max(1, round(s)))
            c.create_polygon(hx, hy - r, hx + r, hy, hx, hy + r, hx - r, hy, fill=look.HZ_DOT, outline=BEND,
                             width=max(1, round(1.5 * s)))
        for n in self.tones if not self.sketching() else ():  # not in Sketch: there the handles show the curve
            if not n.get("bend") or self.x_of(n["t"] + n["len"]) < self.kb_w or self.x_of(n["t"]) > w:
                continue
            beats, keys = self.bend_line(n, most)
            xy = np.column_stack([self.x_of(beats), self.pitch_y(keys)]).ravel().tolist()
            c.create_line(*xy, fill=BEND, width=max(1, round(1.5 * s)), dash=(4, 2))
        r = 3 * s
        for x, y, i, j, *_ in self.bend_squares():  # filled = curved piece
            curved = piece_curved(self.tones[i]["bend"], j)
            c.create_rectangle(x - r, y - r, x + r, y + r, fill=BEND if curved else "", outline=BEND,
                               width=max(1, round(1.5 * s)))
        r = 3.5 * s
        for x, y, i, j in self.bend_points():
            held = self.drag and self.drag["kind"] == "bendpt" and (self.drag["i"], self.drag["j"]) == (i, j)
            c.create_oval(x - r, y - r, x + r, y + r, fill=look.HZ_DOT if held else BEND, outline=BEND,
                          width=max(1, round(1.5 * s)))


def shaped(kind, length):
    """Ready bend line (one of SHAPES) for a note of `length` beats, times in beats (a scoop stays short on a long
    note); kept as note parts so they stretch with it."""
    if kind == "scoop":  # starts 2 keys low; fast first
        return [[0.0, -SCOOP[1], 0.6], [min(0.5, SCOOP[0] / length), 0.0]]
    if kind == "fall":  # drops at the end; slow first
        return [[max(0.5, 1.0 - FALL[0] / length), 0.0, -0.6], [1.0, -FALL[1]]]
    # Quick Ramp shapes: RAMP keys over a share of the note, not beats (user 2026-11-05).
    start = {"drop": RAMP[1], "up_both": -RAMP[1], "down_both": RAMP[1]}.get(kind)
    end = {"rise": RAMP[1], "up_both": RAMP[1], "down_both": -RAMP[1]}.get(kind)
    if start is not None or end is not None:
        pts = [[0.0, start, 0.6], [RAMP[0], 0.0]] if start is not None else [[0.0, 0.0]]
        pts += [[1.0 - RAMP[0], 0.0, -0.6], [1.0, end]] if end is not None else [[1.0, 0.0]]
        return pts
    rate, depth = WOBBLE  # wobble: quarter waves, curved like a sine (fast from 0, slow at the tops)
    # whole half waves, so it ends on its line (an odd count ended on a peak); a short note gets one half wave.
    count = min(WOBBLE_MOST, 2 * max(1, math.floor(2 * rate * length + 0.5)))
    return [[k / count, (0.0, depth, 0.0, -depth)[k % 4], 0.6 if k % 2 == 0 else -0.6] for k in range(count + 1)]


SHAPES = ("scoop", "fall", "rise", "drop", "up_both", "down_both", "wobble")
RAMP = (0.25, 2.0)  # (share of the note, keys) for the Quick Ramp shapes
SCOOP = (0.125, 2.0)  # (beats, keys) for Scoop up
FALL = (0.25, 5.0)  # (beats, keys) for Fall off
WOBBLE = (4.0, 0.5)  # (waves per beat, keys each way)
WOBBLE_MOST = 4096  # quarter waves on one note at most (256 beats at 4 a beat)


def follow_wobble(n, wob, j, old):
    """Move the wobble ends that sat on point j from `old` to its new x; wob = copy from the press; not across a
    jump."""
    pts, out = n["bend"], []
    first = not (j > 0 and abs(pts[j - 1][0] - old) < ON_POINT)
    last = not (j + 1 < len(pts) and abs(pts[j + 1][0] - old) < ON_POINT)
    for w in copy.deepcopy(wob):
        u0, u1 = w["at"]
        if first and abs(u1 - old) < ON_POINT:
            w["at"] = [u0, pts[j][0]]
        elif last and abs(u0 - old) < ON_POINT:
            w["at"] = [pts[j][0], u1]
        out.append(w)
    if out:
        n["wobble"] = out


def drop_point(n, j):
    """Remove point j; the pieces either side join, wobbles too. A point on a jump's spot is only removed."""
    pts = n["bend"]
    u = pts[j][0]
    lo = pts[j - 1][0] if j > 0 else None
    hi = pts[j + 1][0] if j + 1 < len(pts) else None
    del pts[j]
    if lo is not None and hi is not None and not any(abs(p[0] - u) < ON_POINT for p in pts):
        merge_wobbles(n, lo, u, hi)


def tidy_bend(n, pieces=False):
    """Round and tidy n's bend line; removed when flat unless pieces (Sketch) keeps its points."""
    if "wobble" in n:
        n["wobble"] = [w for w in n["wobble"] if w["at"][1] - w["at"][0] > 1e-9 and depth_most(w) > 0]
        if not n["wobble"]:
            del n["wobble"]
        else:
            wobble_points(n)  # wobble ends sit on points so they can be picked
    pts = n.get("bend")
    if pts is None:
        return
    pts[:] = [[round(p[0], 9), round(p[1], 4), *p[2:]] for p in pts]
    # two points on one spot and pitch: keep one (user 2026-10-28), the later, with the earlier's back handle; different
    # pitches = a jump, kept
    kept = []
    for p in pts:
        if kept and kept[-1][0] == p[0] and kept[-1][1] == p[1]:
            hp, hq = handles(kept.pop()), handles(p) or [0.0] * 4
            if hp and (hp[0] or hp[1]):
                p = with_handles(p, [hp[0], hp[1], hq[2], hq[3]])
        kept.append(p)
    pts[:] = kept
    # no back handle on the first point or forward on the last (no piece there); none into a zero-width piece
    for k, p in enumerate(pts):
        if handles(p):
            pts[k] = side_handles(p, k > 0 and pts[k - 1][0] < p[0],
                                  k < len(pts) - 1 and pts[k + 1][0] > p[0])
    keep_forward(pts)

    def flat():  # a handle reaching off 0 bends it
        return all(abs(p[1]) < 1e-9 and not ((h := handles(p)) and (abs(h[1]) > 1e-9 or abs(h[3]) > 1e-9))
                   for p in pts)
    if pts and flat() and not pieces and n.get("wobble"):
        # flat: keep the points wobbles start or end on
        ends = {u for w in n["wobble"] for u in w["at"]} | {0.0, 1.0}
        pts[:] = [p for p in pts if any(abs(p[0] - u) < ON_POINT for u in ends)]
        pieces = True
    if not pts or flat() and not (pieces and len(pts) > 2):
        n.pop("bend")


def set_curve(pts, j, curve, s=False):
    """Curve piece j (point j to j + 1) by `curve` (0 = straight; s = S-shape). Drops its handles; point j's back handle
    stays. Alt+drag still curves the old way (user 2026-11-13)."""
    a = side_handles(pts[j], True, False)
    base = [a[0], a[1]] + (([curve, "s"] if s else [curve]) if curve else [])
    pts[j] = with_handles(base, handles(a))
    if j + 1 < len(pts):
        pts[j + 1] = side_handles(pts[j + 1], False, True)
