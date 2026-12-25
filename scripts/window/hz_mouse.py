"""The Hz bass window's mouse and keys on its notes: placing, moving, stretching, the Select box, copy / paste,
slides made by middle-clicks, right-click menus, Delete, and Esc / Ctrl+Z while the mouse is held."""

import copy
import math
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace

import numpy as np

from files import clipboard
from files.clipboard import copy_count
from files.domino_clip import get_from_clipboard, read_notes
from files.lang import tr, trnum
from files.snap import snap_beats
from files.system import double_click_ms
from notes.hzbass import LAYERS, TUNE, bend_for, can_slide, handle_u, left_edge, next_id
from roll.roll_shared import (BOX_CURSORS, BOX_SCROLL_MS, BOX_STILL, CTRL, RULER_TOP, SELECT_CURSOR, SHIFT,
                              boxes_side, boxes_upright, grid_span, ruler_boxes)
from window.hz_bend import BEND_TOOLS
from window.widgets import menu_click, popup_menu


TUNE_STICK = 3.0  # cents: a dragged tune this near the exact tone sticks to it (any zoom; user)
BEND_STICK = 5  # px: a bend handle this close to straight sticks to it (Shift = free)
DOTS = ("in", "out", "bend")  # the dot kinds hit() returns for a slide: its two ends, its bend handle
DOUBLE_MS = double_click_ms()  # ms: double-click time (system setting)


class HzMouse:
    def snap(self, beat, e):
        """Beat rounded to the snap grid (Shift = off)."""
        sb = self.snap_beats()
        if not sb or e.state & SHIFT:
            sb = 1 / self.app.ppq
        return max(0.0, round(beat / sb) * sb)

    def snap_beats(self):
        return snap_beats(self.app.hz_snap.get(), self.app.beats)

    def box_area(self, d=None):
        """Select box corners (beat, key, beat, key) for drag d, whole keys (user); None while a click."""
        d = d or self.drag
        (x, y), (cx, cy) = self.box_from(d), d["to"]
        if abs(cx - x) < BOX_STILL and (d.get("ruler") or abs(cy - y) < BOX_STILL):
            return None
        tick, step = 1 / self.app.ppq, self.snap_beats()
        if d.get("ruler"):
            s0, s1 = (tick if d.get(sh) else step or tick for sh in ("shift0", "shift"))
            b0, b1 = sorted((max(0.0, round(self.beat_at(x) / s0) * s0), max(0.0, round(self.beat_at(cx) / s1) * s1)))
            return (b0, RULER_TOP, b1, -1) if b1 - b0 > 1e-9 else None
        b0, b1 = grid_span(self.beat_at(x), self.beat_at(cx), tick if d.get("shift0") else step or tick,
                           tick if d.get("shift") else step or tick)
        k0, k1 = sorted((self.key_at(y), self.key_at(cy)))
        return b0, k1, b1, k0 - 1

    def box_from(self, d):
        """Screen (x, y) of the press point; d["from"] keeps it in song (beat, key) (user)."""
        b, k = d["from"]
        return self.x_of(b), self.ruler_h + (self.top - k) * self.sy

    def box_rect(self, area):
        """A box_area on screen as (x0, y0, x1, y1), sorted."""
        (x0, x1), (y0, y1) = (sorted((self.x_of(area[0]), self.x_of(area[2]))),
                              sorted((self.y_of(area[1]), self.y_of(area[3]))))
        return x0, y0, x1, y1

    def box_to(self, d):
        """Moves the Select box's corner to the mouse, kept inside the piano roll; selects nothing until let go
        (user)."""
        x, y, state = d["mouse"]
        d["to"] = (min(max(x, self.kb_w), self.canvas.winfo_width()),
                   min(max(y, self.ruler_h), self.canvas.winfo_height()))
        d["shift"] = bool(state & SHIFT)
        if d.get("drop") and self.box_area(d):  # Ctrl+drag over kept bar-number bands: the bands drop once it is a box
            d.update(drop=False, more=[], base=set())  # with what they selected (user); a Ctrl+click changes nothing)
            self.sel = set()
        self.redraw()

    def box_pick(self, d):
        """Selects the notes the Select box touches on let-go (Ctrl: adds to the press's selection)."""
        x0, y0, x1, y1 = self.box_rect(self.box_area(d))
        self.sel = d["base"] | {i for i, n in enumerate(self.tones)
                    if self.x_of(n["t"]) < x1 and self.x_of(n["t"] + n["len"]) > x0
                    and self.y_of(n["key"]) < y1 and self.y_of(n["key"]) + self.sy > y0}

    def box_scroll(self):
        """Scrolls the view while a dragged box is past the edge, every BOX_SCROLL_MS; the box stays put in the song,
        kept boxes go along (user)."""
        self.box_timer = None
        d = self.drag
        moving = bool(d) and (d["kind"] == "boxmove" or d["kind"] == "note" and bool(d.get("box")))
        if not d or d["kind"] != "box" and not moving:
            return
        x, y, state = d["mouse"]
        dx = (x > self.canvas.winfo_width()) - (x < self.kb_w)
        dy = 0 if d.get("ruler") or d.get("time_only") else (y > self.canvas.winfo_height()) - (y < self.ruler_h)
        if not dx and not dy:
            return
        t0, top = self.t0, self.top
        self.t0 += dx
        self.top -= dy * 3
        self.clamp_view()
        if moving:  # the mouse stays put: the box moves to where it now points in the song
            self.box_timer = self.after(BOX_SCROLL_MS, self.box_scroll)
            self.on_drag(SimpleNamespace(x=x, y=y, state=state))
            return
        ex, ey = d["to"]
        d["to"] = (ex - (self.t0 - t0) * self.sx, ey + (self.top - top) * self.sy)
        self.redraw()
        self.box_timer = self.after(BOX_SCROLL_MS, self.box_scroll)

    def stretch_to(self, d, e):
        """Stretches the selected notes by the kept box right side drag, snapped (Shift = off), all by the same amount;
        starts and keys stay (user)."""
        (b0, _, b1, _), orig = d["area"], d["orig"]
        at = max(self.snap(self.beat_at(e.x), e), b0 + self.shortest(e))
        for i in self.sel:
            self.tones[i]["len"] = max(1 / self.app.ppq, orig[i]["len"] + at - b1)
        for i in self.sel:  # slide dots stay put (user)
            self.keep_leads(i, orig)
        d["box"] = [(a, t, max(a + 1 / self.app.ppq, z + at - b1), u) for a, t, z, u in d["boxes"]]  # each kept box's
        # right side moves too
        self.box_kept = (d["box"], set(self.sel))
        self.redraw()
        self.show_status(e)

    def drawn_into(self, boxes, sel0, new):
        """Notes drawn while Select boxes are kept join the selection when they touch a box (user)."""
        self.sel = set(sel0) | {i for i in new if any(
            min(b0, b1) < self.tones[i]["t"] + self.tones[i]["len"] and self.tones[i]["t"] < max(b0, b1)
            and min(t, u) < self.tones[i]["key"] <= max(t, u) for b0, t, b1, u in boxes)}
        self.box_kept = (boxes, set(self.sel))

    def box_move_to(self, d, e):
        """A kept Select box that selected nothing, dragged from inside: moves with the mouse, on the grid and whole
        keys, kept at beat 0 and the keys' ends; notes it lands on are not picked up."""
        boxes = d["box"]
        dt = self.box_dt(boxes, self.beat_at(e.x) - d["beat"], e, math.inf)
        if d.get("time_only"):
            self.box_kept = ([(b0 + dt, top, b1 + dt, bottom) for b0, top, b1, bottom in boxes], set())
            return self.redraw()
        dk = self.key_at(e.y) - d["key"]
        dk = max(-1 - min(min(t, u) for _, t, _, u in boxes), min(127 - max(max(t, u) for _, t, _, u in boxes), dk))
        self.box_kept = ([(b0 + dt, top + dk, b1 + dt, bottom + dk) for b0, top, b1, bottom in boxes], set())
        self.redraw()
        self.show_status(e)

    def box_dt(self, boxes, dt, e, back):
        """Time move dt for kept boxes: left side on the grid, notes move the same amount and keep off-grid places;
        stops before beat 0 (back = how far left); Shift = ticks (user)."""
        left = min(min(b0, b1) for b0, _, b1, _ in boxes)
        back, sb = min(back, left), self.snap_beats()
        if not sb or e.state & SHIFT:
            tick = 1 / self.app.ppq
            return max(round(dt / tick) * tick, -back)
        dt = round((left + dt) / sb) * sb - left
        if dt < -back - 1e-9:  # no reachable grid line: stays put
            dt = min(0.0, math.ceil((left - back) / sb - 1e-9) * sb - left)
        return dt

    def sel_state(self):
        """Undo snapshot of the selection: (note numbers, kept boxes or None, note count, Sketch piece), or None without
        Hz bass."""
        if self.pushing:
            return self.pushing
        if self.target() is None:
            return None
        boxes = self.kept_box()
        return sorted(self.sel), boxes and list(boxes), len(self.tones), self.sketch_pick

    def restore_sel(self, state):
        """Undo / redo restore the selection, kept boxes and Sketch piece (its line stays)."""
        if state and self.target() is not None and len(self.tones) == state[2]:
            self.sel = set(state[0])
            self.box_kept = (state[1], set(self.sel)) if state[1] else None
            self.sketch_pick = state[3] if len(state) > 3 else None
            self.redraw()

    def kept_box(self):
        """The kept Select boxes (Ctrl+drag adds one) while the selection is still what they selected; None once it
        changes."""
        if self.box_kept and self.box_kept[1] == self.sel:
            return self.box_kept[0]
        self.box_kept = None
        return None

    def shortest(self, e):
        sb = self.snap_beats()
        return sb if sb and not e.state & SHIFT else 1 / self.app.ppq

    def hit(self, x, y):
        """What is under the mouse: ("in" / "out" / "bend", tone, slide) for dots and the bend handle, ("left" /
        "right", tone) note ends, ("tune", tone) the red line, ("note", tone), or None."""
        r = 6 * self.s
        xs = (x - r, x + r)  # only slides under the mouse are checked
        for dx, dy, i, which, s in self.dots(xs):
            if abs(x - dx) <= r and abs(y - dy) <= r:
                return which, i, s
        handle = next((("bend", i, s) for dx, dy, i, s, *_ in self.handles(xs)
                       if abs(x - dx) <= r and abs(y - dy) <= r), None)
        if x < self.kb_w or y < self.ruler_h or self.sketching():  # Sketch: a note counts as its line only
            return handle
        for i in range(len(self.tones) - 1, -1, -1):
            n = self.tones[i]
            x0, x1, y0 = self.x_of(n["t"]), self.x_of(n["t"] + n["len"]), self.y_of(n["key"])
            if x0 - 1 <= x <= max(x1, x0 + 2) + 1 and y0 <= y < y0 + self.sy:
                edge = min(5 * self.s, (x1 - x0) / 3)
                if x >= x1 - edge or x <= x0 + edge:  # a note's ends win over a slide's square
                    return ("right" if x >= x1 - edge else "left"), i
                if handle:
                    return handle
                on_line = (self.tune_rows() and self.app.hz_line.get()  # where the line is drawn (its own bend)
                           and abs(y - self.pitch_y(self.bent_pitch(n, self.beat_at(x)))) <= 4 * self.s)
                return ("tune" if on_line else "note"), i
        return handle

    def on_kept_box(self, kept, e, hit):
        """Where the mouse is on the kept boxes: (1, 0) right side, (0, 0) inside, else None; Ctrl = inside only; Select
        / Bend tools only (user)."""
        kept = [a for a in kept or () if a[1] < RULER_TOP - 0.5]
        if not kept or hit and hit[0] in DOTS or self.tool.get() not in ("select", *BEND_TOOLS):
            return None
        side = boxes_side([self.box_rect(a) for a in kept], e.x, e.y, 5 * self.s)
        if e.state & CTRL:
            return (0, 0) if side == (0, 0) else None
        if side and side[0] == 1:
            return 1, 0
        return (0, 0) if side == (0, 0) and not hit else None

    def on_motion(self, e):
        if (self.draw_motion(e) or self.rail_motion(e) or self.box8_motion(e)  # drawing tool: hz_draw.py
                or self.bend_motion(e)):  # 8-handle box: hz_box.py
            return  # Bend: hz_bend.py; Quick detune's rail: hz_note_tools.py
        hit = self.hit(e.x, e.y)
        # pencil cursor where a press places a note
        inside = e.x >= self.kb_w and e.y >= self.ruler_h
        empty = (SELECT_CURSOR if inside and self.tool.get() in ("select", "bend") else
                 self.pencil if inside and self.can_place() and not e.state & CTRL else "")
        on_box = self.on_kept_box(self.kept_box(), e, hit)
        if on_box and on_box != (0, 0) or self.ruler_band(e, self.kept_box()):  # bar-number band: moves in time
            self.canvas.config(cursor=BOX_CURSORS[on_box] if on_box else "sb_h_double_arrow")
            return self.show_status(e)
        if self.detune_edge(e.x, e.y):  # a selected note's top / bottom strip: Quick detune (hz_note_tools.py)
            self.canvas.config(cursor="sb_v_double_arrow")
            return self.show_status(e)
        if on_box:
            self.canvas.config(cursor=BOX_CURSORS[on_box])
            return self.show_status(e)
        self.canvas.config(cursor={"in": "sb_h_double_arrow", "out": "sb_h_double_arrow", "left": "sb_h_double_arrow",
                                   "right": "sb_h_double_arrow", "tune": "sb_v_double_arrow",
                                   "bend": "sb_v_double_arrow",
                                   "note": "fleur"}.get(hit and hit[0], empty))
        self.show_status(e)

    def select(self, indices):
        self.sel = set(indices)
        self.redraw()

    def on_press(self, e, place=False):
        """place: new note even over an existing one (see on_double)."""
        self.canvas.focus_set()
        self._menu_closer = menu_click(self.canvas)  # the click that closes a menu does nothing, nor does its let-go
        if self._menu_closer:  # (widgets.popup_menu)
            return
        if self.draw_press(e):  # drawing tool: hz_draw.py
            return
        self.placed = None
        self.fx.pressed = False  # Delete now acts on notes
        if self.fx.sel:  # effect points lose their selection
            self.fx.sel = set()
            self.fx.redraw()
        if not place and (self.rail_press(e) or self.box8_press(e) or self.bend_press(e)):  # Quick detune rail:
            # hz_note_tools.py; Sketch box: hz_box.py
            return  # Bend tool on a note: hz_bend.py
        # a selected note's top / bottom strip: a press is a note press; the first move makes a Quick detune
        # (hz_note_tools.detune_begin)
        edge = None if place else self.detune_edge(e.x, e.y)
        kept, self.box_kept, sel0 = self.kept_box(), None, set(self.sel)
        self.press_was = (sel0, kept)  # what Esc / Ctrl+Z restore while held (cancel_drag)
        self.drop_drag()
        hit = None if place else self.hit(e.x, e.y)
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, (sorted(sel0), kept and list(kept), len(before)))  # state before the press
        on_box = None if place else self.on_kept_box(kept, e, hit)
        if on_box and on_box != (0, 0):  # kept box side / corner: stretch its notes
            boxes, area = boxes_upright(kept)
            self.box_kept = (boxes, set(self.sel))
            self.drag = {"kind": "stretch", "side": on_box, "area": area, "boxes": boxes, "box": boxes,
                         "before": before, "orig": copy.deepcopy(self.tones), "name": tr("hz.step_stretch")}
            return self.redraw()
        if on_box and not self.sel:  # box over nothing: moves alone (Ctrl too: nothing to copy)
            boxes = boxes_upright(kept)[0]
            self.box_kept = (boxes, set())
            self.drag = {"kind": "boxmove", "box": boxes, "beat": self.beat_at(e.x), "key": self.key_at(e.y),
                         "before": before}
            return self.redraw()
        dup = None
        if on_box and e.state & CTRL:  # Ctrl inside: a drag copies all it selected (user)
            dup = {"click": hit[1] if hit and hit[0] in ("note", "tune", "left", "right") else None}  # a click with no
            # move: a Ctrl+click
        whole = bool(on_box) and hit is None  # grabbed on the box's empty space: Delete takes all it holds
        if on_box:  # all it selected moves, held by the first note
            hit = ("note", min(self.sel, key=lambda i: self.tones[i]["t"]))
        if hit is None:
            if e.x >= self.kb_w and e.y < self.ruler_h:
                return self.ruler_press(e, kept, before)
            if e.x < self.kb_w or e.y < self.ruler_h:
                return
            if e.state & CTRL or self.tool.get() in ("select", "bend"):
                add = e.state & CTRL and self.tool.get() in ("select", *BEND_TOOLS)  # Ctrl: adds to the selection and
                # kept boxes
                base = set(self.sel) if add else set()  # bar-number bands go once it is a box
                self.sel = set(base)
                self.drag = {"kind": "box", "from": (self.beat_at(e.x), self.top - (e.y - self.ruler_h) / self.sy),
                             "to": (e.x, e.y), "base": base, "before": before,
                             "more": list(kept or []) if add else [], "shift0": bool(e.state & SHIFT),
                             "drop": bool(add and ruler_boxes(kept))}
                return self.redraw()
            if not self.can_place():
                return
            # new note at once: follows the mouse until let go (Sketch: hz_sketch.py)
            tone = {"t": self.snap(self.beat_at(e.x), e), "len": self.last_len, "key": self.key_at(e.y),
                    "cents": 0.0, "id": next_id(self.tones), "to": []}
            self.tones.append(tone)
            self.sel = {len(self.tones) - 1}
            self.drag = {"kind": "new", "i": len(self.tones) - 1, "before": before, "name": tr("hz.step_place"),
                         "sketch": self.sketching(), "x": e.x}
            if kept:  # Select boxes stay while drawing (drawn_into)
                self.sel |= sel0
                self.box_kept = (kept, set(self.sel))
                self.drag.update(into=sel0, keep_box=kept)
            self.sound(tone["key"])
        else:
            kind, i = hit[:2]
            if kind == "note" and e.state & CTRL and not dup:
                return self.select(self.sel ^ {i})
            if i not in self.sel:
                self.sel = {i}
            if kind == "note":  # next new note gets this length
                self.last_len = self.tones[i]["len"]
                self.sound([(self.tones[j]["key"], self.tones[j]["t"], self.tones[j]["len"]) for j in self.sel])
            self.drag = {"kind": kind, "i": i, "before": before, "beat": self.beat_at(e.x), "key": self.key_at(e.y),
                         "orig": copy.deepcopy(self.tones), "x": e.x, "y": e.y, "moved": False,
                         "slide": hit[2] if len(hit) > 2 else None, "whole": whole,
                         "name": {"note": tr("hz.step_move"), "in": tr("hz.step_lead"), "out": tr("hz.step_lead"),
                                  "tune": tr("hz.step_tune"), "bend": tr("hz.step_bend")}.get(kind,
                                                                                              tr("hz.step_length"))}
            if kind == "bend":  # handle moves as far as the mouse from where it was grabbed
                self.drag.update(handle=next(h for h in self.handles((e.x - 7 * self.s, e.x + 7 * self.s))
                                             if h[3] is hit[2]),
                                 had_bend="bend" in hit[2])
            if kind == "note" and kept and i in sel0:  # a kept box's note: the box goes along
                boxes = boxes_upright(kept)[0]
                # inside the box, a click keeps selection and box (user)
                in_box = boxes_side([self.box_rect(a) for a in kept], e.x, e.y, 0) == (0, 0)
                self.drag.update(box=boxes, inside=bool(on_box) or in_box)
                self.box_kept = (boxes, set(self.sel))
            elif kept and i in sel0:  # an end or tune line of a selected note: box stays put
                self.drag["keep_box"] = kept
                self.box_kept = (kept, set(self.sel))
            if dup:
                self.drag.update(dup=dup, name=tr("hz.step_duplicate"))
            elif kind == "note" and edge and edge[0] == i:
                self.drag["edge"] = edge[1]
        self.redraw()

    def ruler_press(self, e, kept, before):
        """Press on the bar numbers: a band's notes move in time, a click sets the play line, a drag makes a band over
        every key; Ctrl adds to kept bands; kept boxes go, bands and boxes never kept together (user)."""
        if self.ruler_band(e, kept):
            boxes = boxes_upright(kept)[0]
            self.box_kept = (boxes, set(self.sel))
            if not self.sel:
                self.drag = {"kind": "boxmove", "box": boxes, "beat": self.beat_at(e.x), "key": 0, "before": before,
                             "time_only": True, "x": e.x}
                return self.redraw()
            i = min(self.sel, key=lambda j: self.tones[j]["t"])  # held by the earliest note
            self.drag = {"kind": "note", "i": i, "before": before, "beat": self.beat_at(e.x),
                         "key": self.tones[i]["key"], "orig": copy.deepcopy(self.tones), "x": e.x, "y": e.y, "moved": False, "slide": None,
                         "whole": True, "name": tr("hz.step_move"), "box": boxes, "inside": True, "time_only": True}
            if e.state & CTRL:
                self.drag.update(dup={"click": None}, name=tr("hz.step_duplicate"))
            return self.redraw()
        bands = ruler_boxes(kept)
        add = bool(e.state & CTRL and bands and len(bands) == len(kept))
        if kept and not add:
            self.sel = set()
        if self.preview_on.get():
            self.put_play_line(self.beat_at(e.x))
        self.drag = {"kind": "seek", "x": e.x, "state": e.state, "kept": kept if add else None, "before": before}
        self.redraw()

    def ruler_band(self, e, kept):
        """True when the mouse is on a band made along the bar numbers."""
        if e.y >= self.ruler_h or e.x < self.kb_w:
            return False
        return any(min(self.x_of(a[0]), self.x_of(a[2])) <= e.x <= max(self.x_of(a[0]), self.x_of(a[2]))
                   for a in ruler_boxes(kept))

    def on_placed(self, e, hit):
        """Pencil press on the note the last click placed: place one more (every click places one, user)."""
        return (hit and hit[0] in ("note", "tune", "left", "right") and self.placed is not None
                and self.tones[hit[1]]["id"] == self.placed and not e.state & CTRL and self.tool.get() == "pencil")

    def on_quick_click(self, e):
        """A 3rd, 5th... quick click: a press; with the Pencil on a just-placed note, one more note."""
        if self.on_placed(e, self.hit(e.x, e.y)):
            return self.on_press(e, place=True)
        return self.on_press(e)

    def on_double(self, e):
        """Double click: a note is deleted if let go unchanged; empty Select space pastes; the just-placed note gets one
        more; else a press (user)."""
        if self.draw_double(e):  # ends the polyline being drawn (hz_draw.py)
            return
        if self.rail_double(e) or self.box8_press(e) or self.bend_double(e):  # rail adds a point; 8-handle box: a
            # press; Bend: curve straightens
            return  # else a press; no note deleted
        hit = self.hit(e.x, e.y)
        if self.on_placed(e, hit):
            return self.on_press(e, place=True)
        if hit and hit[0] == "tune" and not e.state & CTRL:  # red tune line (tall rows): tune back to 0 (user)
            return self.reset_tune(hit[1])
        if hit and hit[0] == "bend":  # slide handle: its own bend goes; back on the Glide curve
            return self.slide_curve(hit[2], bend=None)
        if (self.tool.get() in ("select", "bend") and hit is None and (self.app.hz_clip or self.domino_newer())
                and not e.state & CTRL and e.x >= self.kb_w and e.y >= self.ruler_h
                and not self.on_kept_box(self.kept_box(), e, hit)):
            self.drop_drag()
            at = self.snap(self.beat_at(e.x), e)
            if self.paste_domino(at) or self.paste_notes(at):  # what was copied last
                return
        self.on_press(e)
        if self.drag and hit and hit[0] in ("note", "tune", "left", "right") and not e.state & CTRL:
            self.drag["double"] = True

    def on_drag(self, e):
        if (self.draw_drag(e) or self.bend_drag(e) or self.detune_drag(e) or self.detune_begin(e)
                or self.rail_drag(e) or self.box8_drag(e)):
            return
        d = self.drag
        if not d:
            return
        if d["kind"] == "box":
            d["mouse"] = (e.x, e.y, e.state)
            self.box_to(d)
            if self.box_timer is None:
                self.box_scroll()
            return
        if d["kind"] == "boxmove" or d["kind"] == "note" and d.get("box"):  # past the edge the view scrolls too
            d["mouse"] = (e.x, e.y, e.state)
            if self.box_timer is None:
                self.box_timer = self.after_idle(self.box_scroll)
        if d["kind"] == "stretch":
            return self.stretch_to(d, e)
        if d["kind"] == "boxmove":
            return self.box_move_to(d, e)
        if d["kind"] == "seek":  # bar numbers dragged sideways: band over every key (box_area)
            if abs(e.x - d["x"]) >= BOX_STILL:
                base = set(self.sel) if d["kept"] else set()
                self.drag = {"kind": "box", "ruler": True, "from": (self.beat_at(d["x"]), self.top),
                             "to": (d["x"], self.ruler_h), "base": base, "before": d["before"],
                             "more": list(d["kept"] or []), "shift0": bool(d["state"] & SHIFT)}
                self.sel = base
                self.on_drag(e)
            return
        n = self.tones[d["i"]]
        beat, short = self.beat_at(e.x), self.shortest(e)
        if d["kind"] == "new" and d["sketch"]:
            self.sketch_new_to(d, n, e)
        elif d["kind"] == "new":
            n["t"], n["key"] = self.snap(beat, e), self.key_at(e.y)
            self.sound(n["key"])
        elif d["kind"] in ("left", "right"):  # the other end stays; the grid lines short of it count
            was = d["orig"][d["i"]]  # where the end started, if off the grid or a note under a step (user)
            end = was["t"] + was["len"]
            if d["kind"] == "right":
                at = max(self.snap(beat, e), (math.floor(was["t"] / short + 1e-9) + 1) * short)
                n["len"] = (end if abs(beat - end) <= abs(beat - at) else at) - was["t"]
            else:
                at = min(self.snap(beat, e), (math.ceil(end / short - 1e-9) - 1) * short)
                n["t"] = was["t"] if at < 0 or abs(beat - was["t"]) <= abs(beat - at) else at
                n["len"] = end - n["t"]
            self.keep_leads(d["i"], d["orig"])
        elif d["kind"] == "out":
            d["slide"]["out"] = min(max(0.0, n["t"] + n["len"] - self.snap(beat, e)), n["len"])
        elif d["kind"] == "in":
            d["slide"]["in"] = min(max(0.0, self.snap(beat, e) - n["t"]), n["len"])
        elif d["kind"] == "bend":  # the handle's drag: its place between the two tones;
            hx, hy, _, s, k0, k1, knob = d["handle"]  # sticks to straight within BEND_STICK px (Shift = free, user)
            if not d["moved"] and abs(e.x - d["x"]) < 4 and abs(e.y - d["y"]) < 4:
                return  # a click with a wobble changes nothing
            d["moved"] = True
            y = hy + e.y - d["y"]
            key = self.top + 0.5 - (y - self.ruler_h) / self.sy  # inverse of pitch_y
            straight = self.pitch_y(k0 + (k1 - k0) * handle_u(s))
            if abs(y - straight) > BEND_STICK * self.s or e.state & SHIFT:
                s["bend"] = bend_for(s, (key - k0) / (k1 - k0))
            elif d["had_bend"] or knob is not None:
                s["bend"] = 0.0
            else:  # a slide on a straight Glide curve, let go straight, still follows it
                s.pop("bend", None)
        elif d["kind"] == "tune":  # own tune: whole cents, sticks to the exact tone within
            cents = d["orig"][d["i"]]["cents"] + (d["y"] - e.y) / self.sy * 100  # TUNE_STICK cents (Shift = free)
            if e.state & SHIFT:
                cents = round(cents, 1)
            else:
                cents = 0.0 if abs(cents) <= TUNE_STICK else float(round(cents))
            n["cents"] = max(-TUNE, min(TUNE, cents))
            # other selected notes move by the same amount (user); one past the limit stops there and comes back as the
            # drag does
            moved = n["cents"] - d["orig"][d["i"]]["cents"]
            for j in self.sel - {d["i"]}:
                self.tones[j]["cents"] = max(-TUNE, min(TUNE, round(d["orig"][j]["cents"] + moved, 6)))
        else:  # moves every selected note; the held one snaps to the nearest grid line
            far = abs(beat - d["beat"]) * self.sx  # in song beats: the wheel can move the view under a still mouse
            if not d["moved"] and far < 4 and (d.get("time_only") or abs(e.y - d["y"]) < 4
                                               and self.key_at(e.y) == d["key"]):
                return
            d["moved"] = True
            if d.get("dup") and not d.get("copied"):
                self.copy_moved(d)
                n = self.tones[d["i"]]
            orig = d["orig"]
            held = orig[d["i"]]
            first = min(orig[i]["t"] for i in self.sel)
            if far < 4:
                dt = 0.0
            elif d.get("box"):  # kept box goes along: snaps to the grid, not the held note
                dt = self.box_dt(d["box"], beat - d["beat"], e, first)
            else:
                dt = max(self.snap(held["t"] + beat - d["beat"], e) - held["t"], -first)
            dk = 0 if d.get("time_only") else self.key_at(e.y) - d["key"]  # bar-number band: time only
            dk = max(-min(orig[i]["key"] for i in self.sel), min(127 - max(orig[i]["key"] for i in self.sel), dk))
            for i in self.sel:
                self.tones[i]["t"], self.tones[i]["key"] = orig[i]["t"] + dt, orig[i]["key"] + dk
            if d.get("box"):
                self.box_kept = ([(b0 + dt, top + dk, b1 + dt, bottom + dk) for b0, top, b1, bottom in d["box"]],
                                 set(self.sel))
            self.sound([(self.tones[j]["key"], self.tones[j]["t"], self.tones[j]["len"]) for j in self.sel])
        self.redraw()
        self.show_status(e)

    def copy_moved(self, d):
        """Ctrl+drag in the kept Select box, first move: copies of the selected notes are made (new ids, slides too) and
        moved; the originals stay."""
        old = sorted(self.sel)
        ids, first = {}, len(self.tones)
        for k, i in enumerate(old):
            ids[self.tones[i]["id"]] = next_id(self.tones) + k
        for i in old:
            n = copy.deepcopy(self.tones[i])
            n["id"] = ids[n["id"]]
            n["to"] = [dict(s, id=ids[s["id"]]) for s in n["to"] if s["id"] in ids]
            self.tones.append(n)
        d["i"] = first + old.index(d["i"])
        d["orig"] = copy.deepcopy(self.tones)
        d["copied"] = True
        self.sel = set(range(first, len(self.tones)))

    def copy_notes(self):
        """Ctrl+C: copies the effect points selected, else the selected notes; the last copy is what Ctrl+V pastes."""
        if self.fx.copy_points():
            self.copied(None)
        elif self.sel:
            self.copied(copy.deepcopy([self.tones[i] for i in sorted(self.sel)]))
            self.fx.clip = None

    def select_all_notes(self):
        """Ctrl+A: selects every note and lets go of any effect points selected."""
        if self.fx.sel:
            self.fx.sel = set()
            self.fx.redraw()
        self.select(range(len(self.tones)))

    def cut_notes(self):
        """Ctrl+X: copy, then delete (one undo step); nothing while the mouse holds something."""
        if self.drag or self.fx.drag or self.loudness.held():
            return
        if self.fx.copy_points():
            self.copied(None)
            self.fx.delete_selected()
        elif self.sel:
            self.copy_notes()
            self.delete_selected(tr("hz.step_cut"))

    def copied(self, notes):
        """Stores the copy: notes, or None for effect points; a Domino copy made later wins Ctrl+V."""
        self.app.hz_clip = notes
        self.app.drop_own_copy()
        self.app.hz_copied = copy_count() if clipboard.RAW else None

    def domino_newer(self):
        """True when the Windows clipboard changed since the last copy here (then Domino's notes count as the last
        copy)."""
        return clipboard.RAW and copy_count() != self.app.hz_copied

    def paste_domino(self, at):
        """Pastes the notes copied in Domino, from beat `at`, one layer per track; False when there is nothing of
        Domino's to paste."""
        if not self.domino_newer() or not self.can_place():
            return False
        raw = get_from_clipboard()
        if not raw:
            if raw is None:
                self.bell()
                self.say(tr("project.couldn_t_use_the_clipboard_another"))
            return raw is None
        try:
            notes, their_ppq = read_notes(raw)
        except (ValueError, MemoryError) as e:
            self.bell()
            self.say(tr("hz.domino_bad", e=e if isinstance(e, ValueError) else tr("big_ask.out_of_memory")))
            return True
        if not len(notes):
            self.bell()
            self.say(tr("project.what_was_copied_in_domino_has"))
            return True
        if self.app.domino_start() == "note":
            notes[:, 0] -= notes[:, 0].min()
        ppq = self.app.ppq
        tracks = np.unique(notes[:, 4]).tolist()
        room = LAYERS - self.layers.picked()
        left = len(tracks) - room
        made = []
        for k in tracks[:room]:
            rows = notes[notes[:, 4] == k]
            made.append([{"t": at + int(t) / ppq, "len": int(g) / ppq, "key": int(key), "cents": 0.0, "to": [],
                          "vel": [[0.0, float(v)], [1.0, float(v)]]} for t, g, key, v, _ in rows.tolist()])
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        base, first = next_id(self.tones), len(self.tones)
        self.tones += [dict(n, id=base + j) for j, n in enumerate(made[0])]
        self.sel = set(range(first, len(self.tones)))
        self.more_layers = made[1:] or None
        stack = self.app.undo_stack
        last = stack[-1] if stack else None
        self.app.busy(tr("project.pasting_from_domino"))
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            self.commit(tr("hz.step_paste_domino"), before)
        finally:
            self.config(cursor="")
            self.app.busy(None)
        if stack and stack[-1] is not last:  # the paste went through (the list may be full)
            n = sum(map(len, made))
            text = tr("hz.domino_pasted_one") if n == 1 else tr("hz.domino_pasted", n=f"{n:,}")
            if len(made) > 1:
                text += tr("hz.domino_layers", n=len(made))
            if left > 0:
                text += (tr("hz.domino_left_out_one", most=LAYERS) if left == 1 else
                         tr("hz.domino_left_out", n=left, most=LAYERS))
            if their_ppq and their_ppq != ppq:
                text += tr("project.they_were_copied_at_ppq_ticks", their_ppq=their_ppq)
            self.say(text)
        return True

    def play_line_beat(self):
        """Beat where Ctrl+V pastes: the play line (the preview's when it is on), snapped to the nearest grid line."""
        p = self.preview
        if self.preview_on.get() and p.ev is not None:
            beat = p.play_beat()
        else:
            sh = self.target()
            beat = self.app.playhead - (left_edge(sh) if sh is not None else self.app.hz_start or 0.0)
        sb = self.snap_beats()
        return max(0.0, round(beat / sb) * sb if sb else beat)

    def paste_notes(self, at):
        """Adds the copied notes with the first starting at beat `at` and selects them (one undo step); False when
        nothing to paste."""
        clip = self.app.hz_clip
        if not clip or not self.can_place():
            return False
        before = copy.deepcopy(self.tones)
        self.sel_before = (before, self.sel_state())
        start, base, first = min(n["t"] for n in clip), next_id(self.tones), len(self.tones)
        ids = {n["id"]: base + k for k, n in enumerate(clip)}
        for n in copy.deepcopy(clip):
            n["id"], n["t"] = ids[n["id"]], n["t"] + at - start
            n["to"] = [dict(s, id=ids[s["id"]]) for s in n["to"] if s["id"] in ids]
            self.tones.append(n)
        self.sel = set(range(first, len(self.tones)))
        self.commit(tr("hz.step_paste"), before)
        return True

    def keep_leads(self, i, orig):
        """Note i's end dragged: its slide dots stay where they were, as far as the note reaches; orig = the notes
        before the drag."""
        n, was = self.tones[i], orig[i]
        for s, s0 in zip(n["to"], was["to"]):  # counted back from the note's end
            s["out"] = min(max(0.0, s0["out"] + (n["t"] + n["len"]) - (was["t"] + was["len"])), n["len"])
        for m, m0 in zip(self.tones, orig):  # counted from the note's start
            for s, s0 in zip(m["to"], m0["to"]):
                if s["id"] == n["id"]:
                    s["in"] = min(max(0.0, s0["in"] - (n["t"] - was["t"])), n["len"])

    def on_release(self, e):
        if getattr(self, "_menu_closer", False):
            self._menu_closer = False
            return
        if (self.draw_release(e) or self.bend_release(e) or self.detune_release(e) or self.rail_release(e)
                or self.box8_release(e)):
            return
        d = self.drag
        self.drop_drag()
        if self.box_timer:  # a box drawn or moved past the edge scrolls
            self.after_cancel(self.box_timer)
            self.box_timer = None
        if not d:
            return
        if d["kind"] == "box":
            if self.box_area(d):
                self.box_pick(d)
            if self.box_area(d) or d["more"] and e.state & CTRL:
                self.box_kept = (d["more"] + [self.box_area(d)] if self.box_area(d) else d["more"], set(self.sel))
            elif (not e.state & CTRL and self.tool.get() in ("select", *BEND_TOOLS) and not d.get("ruler")
                    and self.preview_on.get()):  # a click, not a drag: the play line goes there
                self.put_play_line(self.snap(d["from"][0], e))
            return self.redraw()
        if d["kind"] == "seek":
            if d["kept"]:
                self.box_kept = (d["kept"], set(self.sel))
            return self.redraw()
        clicked = d.get("time_only") and abs(e.x - d["x"]) < 4 and not d.get("moved")
        if clicked and self.preview_on.get():
            self.put_play_line(self.beat_at(e.x))
        if d["kind"] == "boxmove":  # the box stays where it was let go
            return self.redraw()
        if d.get("dup") and not d["moved"] and d["dup"]["click"] is not None:  # Ctrl+click: in / out of the selection
            self.sel = set(self.sel) ^ {d["dup"]["click"]}
            return self.redraw()
        if d.get("double") and self.tones == d["before"]:
            self.sel = {d["i"]}
            return self.delete_selected()
        if d["kind"] == "note" and not d["moved"] and len(self.sel) > 1 and not d.get("inside"):
            self.sel = {d["i"]}  # a click without a drag selects just that note
        if d["kind"] in ("left", "right") or d["kind"] == "new" and d["sketch"]:
            self.last_len = self.tones[d["i"]]["len"]
        placed = self.tones[d["i"]]["id"] if d["kind"] == "new" else None
        if d.get("into") is not None:
            self.drawn_into(d["keep_box"], d["into"], [d["i"]])
        if d["kind"] == "stretch":  # the box returns to its size; the notes keep the new length (user)
            box = d["boxes"]
        else:
            box = (self.box_kept or (None,))[0] if d.get("box") and (d.get("inside") or d["moved"]) else None
        if self.tones != d["before"]:
            self.commit(d["name"], d["before"])
        self.placed = placed
        if box:  # the notes were sorted: same ones, renumbered
            self.box_kept = (box, set(self.sel))
        elif d.get("keep_box"):
            self.box_kept = (d["keep_box"], set(self.sel))
        self.redraw()

    def on_middle(self, e):
        """Middle click on a note marks one end of a slide; a second note makes the slide; on a slide's dot that slide
        goes; elsewhere the mark goes."""
        x, y = self.pan[:2]
        if self.draft is not None and self.draft.get("held") is not None:  # the left button holds a path being drawn
            return
        if abs(e.x - x) < 4 and abs(e.y - y) < 4 and not self.drag and self.draft_middle(e):  # a click on the curve
        # being drawn adds an anchor
            return
        if abs(e.x - x) >= 4 or abs(e.y - y) >= 4 or not self.app.hz_line.get() or self.drag:
            return  # left button held: nothing, as for right clicks
        self.slide_mark(e, self.hit(e.x, e.y))

    def slide_mark(self, e, hit):
        """One slide end at e on note hit; from on_middle and the right-click menu."""
        before = copy.deepcopy(self.tones)
        first = next((n for n in self.tones if self.pending and n["id"] == self.pending[0]), None)
        if hit and hit[0] in DOTS:
            for n in self.tones:
                n["to"] = [s for s in n["to"] if s is not hit[2]]
            self.pending = None
        elif hit:
            n = self.tones[hit[1]]
            at = min(max(self.snap(self.beat_at(e.x), e), n["t"]), n["t"] + n["len"])
            (a, xa), (b, xb) = sorted([(first or n, self.mark_beat(first) if first else at), (n, at)],
                                      key=lambda v: v[0]["t"])
            if first is None or first is n or not can_slide(a, b):  # the first spot (or a new one)
                self.pending = (n["id"], at - n["t"])
                return self.redraw()
            s = self.link(a, b)
            if s is None:
                s = {"id": b["id"], "out": 0.0, "in": 0.0}
                a["to"].append(s)
            s["out"] = min(max(0.0, a["t"] + a["len"] - xa), a["len"])
            s["in"] = min(max(0.0, xb - b["t"]), b["len"])
            self.pending = None
        else:
            self.pending = None
        if self.tones != before:
            self.commit(tr("hz.step_lead"), before)
        else:
            self.redraw()

    def mark_beat(self, n):
        """Beat of the first mark on note n: where it was put, or the note's end when the note got shorter."""
        return n["t"] + min(self.pending[1], n["len"])

    def toggle_tool(self, e=None):
        """Double right click: toggles Select and the tool used last."""
        if e is not None and (self.drag or self.draft and self.draft.get("held") is not None):  # left button held:
        # nothing happens
            return
        if self.menu_wait:
            self.after_cancel(self.menu_wait)
            self.menu_wait = None
        self.tool.set(self.last_tool if self.tool.get() == "select" else "select")
        if e is not None:
            self.on_motion(e)

    def on_menu(self, e):
        """Right click: the menu for the note, the boxes or empty space; none while the left button is held (else the
        menu takes its let-go and window and roll disagree; user)."""
        if self.drag or self.loudness.held() or self.draft and self.draft.get("held") is not None:
            return
        if self.draft_menu(e) or self.make_draft():  # on a curve's point: removed; else a drawn path is made
            return
        if self.rail_menu(e) or self.bend_menu(e):  # a Quick detune rail or bend point: it goes
            return
        hit = self.hit(e.x, e.y)
        if self.bending() and not (hit and hit[0] in DOTS):  # with the Bend tool, a bend line or curve square belongs
        # to its note
            got = self.bend_hit(e.x, e.y)
            if got and got[0] != "slide":
                hit = ("note", got[1])
        kept = self.kept_box() if not (hit and hit[0] in DOTS) else None
        # inside kept boxes: the menu for all selected; one note: its own menu (user)
        if kept and (self.ruler_band(e, kept) or boxes_side(  # a band: only its black part on the bar numbers counts
                [self.box_rect(a) for a in kept if a[1] < RULER_TOP - 0.5], e.x, e.y, 0) == (0, 0)):
            one = ("note", next(iter(self.sel))) if len(self.sel) == 1 else None
            show = (lambda: self.show_menu(e, one)) if one else (lambda: self.show_box_menu(e))
            if hit:
                return show()
            if self.menu_wait:  # empty space: a double right click still switches the tool
                self.after_cancel(self.menu_wait)
            self.menu_wait = self.after(DOUBLE_MS, show)
            return
        # a right click outside the boxes keeps them (user)
        if not hit:
            if self.menu_wait:
                self.after_cancel(self.menu_wait)
            self.menu_wait = self.after(DOUBLE_MS, lambda: self.show_menu(e, None)) if self.pairs() else None
            return
        self.show_menu(e, hit)

    def show_box_menu(self, e):
        """Right-click menu for several selected notes in the boxes: only what works on all of them (user asked)."""
        self.menu_wait = None
        if len(self.sel) < 2:
            return
        first = min(self.sel)
        hz = (self.target() or {}).get("hz") or {}
        pairs = self.pairs()
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=tr("hz.box_selected", n=len(self.sel)), state="disabled")
        menu.add_separator()
        menu.add_command(label=tr("hz.box_tune"), command=lambda: self.type_tune(first))
        if hz.get("auto") is not None:
            menu.add_command(label=tr("hz.box_auto"), command=lambda: self.type_auto(first))
            if any("auto" in self.tones[j] for j in self.sel):
                menu.add_command(label=trnum("hz.auto_shared", "cents", f"{hz['auto']:g}"),
                                 command=lambda: self.set_auto(first, None))
        self.gate_items(menu, first)
        self.bend_items(menu, first)
        self.tool_items(menu, first)
        self.layers.move_menu(menu, set(self.sel))
        if pairs and all(self.link(a, b) for a, b in pairs):
            menu.add_command(label=tr("hz.slide_remove"), command=lambda: self.set_slide(False))
        else:
            menu.add_command(label=tr("hz.slide_add"), command=lambda: self.set_slide(True),
                             state="normal" if pairs else "disabled")
        menu.add_separator()
        menu.add_command(label=tr("hz.box_delete", n=len(self.sel)), accelerator=tr("roll_menu.del"), command=self.delete_selected)
        popup_menu(menu, self.canvas, e)  # closing click ignored (on_press)

    def show_menu(self, e, hit):
        self.menu_wait = None
        pairs = self.pairs()
        menu = tk.Menu(self, tearoff=0)
        if hit and hit[0] not in DOTS:
            menu.add_command(label=trnum("hz.tune_type", "cents", f"{self.tones[hit[1]]['cents']:+g}"),
                             command=lambda: self.type_tune(hit[1]))
            hz = (self.target() or {}).get("hz") or {}
            if hz.get("auto") is not None:
                n = self.tones[hit[1]]
                menu.add_command(label=trnum("hz.auto_own", "cents", f"{n.get('auto', hz['auto']):g}"),
                                 command=lambda: self.type_auto(hit[1]))
                picked = self.sel if hit[1] in self.sel else {hit[1]}
                if any("auto" in self.tones[j] for j in picked):
                    menu.add_command(label=trnum("hz.auto_shared", "cents", f"{hz['auto']:g}"),
                                     command=lambda: self.set_auto(hit[1], None))
            self.gate_items(menu, hit[1])
            self.bend_items(menu, hit[1])
            self.tool_items(menu, hit[1])
            self.layers.move_menu(menu, self.picked_or(hit[1]))
            if self.app.hz_line.get():  # a slide's dots, as two middle clicks would set
                n = self.tones[hit[1]]
                first = next((m for m in self.tones if self.pending and m["id"] == self.pending[0]), None)
                ends = first is not None and first is not n and (can_slide(first, n) or can_slide(n, first))
                menu.add_command(label=tr("hz.slide_end" if ends else "hz.slide_start"),
                                 command=lambda: self.slide_mark(e, hit))
        if hit and hit[0] in DOTS:  # a slide dot: its curve, or the slide goes
            s = hit[2]
            double = tk.StringVar(self, value=s.get("kind", "single"))
            menu.add_radiobutton(label=tr("hz.curve_single"), variable=double, value="single",
                                 command=lambda: self.slide_curve(s, kind=None))
            menu.add_radiobutton(label=tr("hz.curve_double"), variable=double, value="double",
                                 command=lambda: self.slide_curve(s, kind="double"))
            menu.add_command(label=tr("hz.curve_reset"), command=lambda: self.slide_curve(s, bend=None),
                             state="normal" if "bend" in s else "disabled")
            menu.add_separator()
            menu.add_command(label=tr("hz.slide_delete"), command=lambda: self.delete_slide(hit[2]))
            menu.double = double  # keeps the radio variable alive while the menu shows
        if len(self.sel) >= 2:  # two or more selected only (user)
            if menu.index("end") is not None and menu.type("end") != "separator":
                menu.add_separator()
            if pairs and all(self.link(a, b) for a, b in pairs):
                menu.add_command(label=tr("hz.slide_remove"), command=lambda: self.set_slide(False))
            else:
                menu.add_command(label=tr("hz.slide_add"), command=lambda: self.set_slide(True),
                                 state="normal" if pairs else "disabled")
        if menu.index("end") is not None and menu.type("end") == "separator":  # the gates group may end with a
        # separator: drop it
            menu.delete("end")
        if menu.index("end") is not None:
            popup_menu(menu, self.canvas, e)  # closing click ignored (on_press)

    def delete_slide(self, s):
        """Removes slide s (its dots on both notes)."""
        before = copy.deepcopy(self.tones)
        for n in self.tones:
            n["to"] = [t for t in n["to"] if t is not s]
        if self.tones != before:
            self.commit(tr("hz.step_lead"), before)

    def slide_curve(self, s, **change):
        """Slide s's curve: kind None or "double" (one curve or an S); bend None drops its own bend."""
        before = copy.deepcopy(self.tones)
        for key, value in change.items():
            if value is None:
                s.pop(key, None)
            else:
                s[key] = value
        if self.tones != before:
            self.commit(tr("hz.step_bend"), before)

    def set_slide(self, on):
        """Adds slides between the selected pairs, dots at a quarter of each note; existing ones stay. Off removes
        them."""
        before = copy.deepcopy(self.tones)
        for a, b in self.pairs():
            if not on:
                a["to"] = [s for s in a["to"] if s["id"] != b["id"]]
            elif not self.link(a, b):
                a["to"].append({"id": b["id"], "out": a["len"] / 4, "in": b["len"] / 4})
        if self.tones != before:
            self.commit(tr("hz.step_lead"), before)

    def on_delete(self):
        """Delete: the held item, else the selected effect points or highlighted effect, else the selected notes."""
        if self.drag:
            self.delete_dragged()
        elif self.loudness.held():  # a held loudness line: keys wait
            pass
        elif not self.fx.delete_key():
            self.delete_selected()
        return "break"

    def key_elsewhere(self, e, seq, fn):
        """Runs fn for a notes key pressed outside the piano roll; None when the widget keeps the key."""
        w = e.widget
        if (w is self.canvas or not isinstance(w, tk.Misc) or w.bind(seq)
                or isinstance(w, (tk.Entry, ttk.Entry, tk.Spinbox, tk.Text)) and str(w.cget("state")) != "readonly"):
            return None
        fn()
        return "break"

    def delete_dragged(self):
        """Delete while the mouse holds something: the grabbed note, all selected for a box or copies, or a slide dot's
        slide; one undo step (a note being placed just goes, no step). A box being drawn: nothing (user)."""
        d = self.drag
        if d["kind"] in ("box", "boxmove", "seek"):  # nothing selected by it yet, or in it (user)
            return
        if d["kind"] in ("new", "detune", "box8"):  # a Quick detune pull or the 8-handle box is cancelled
            return self.cancel_drag()
        if d["kind"] == "railpt":  # a held Quick detune rail point: a middle one goes
            return self.rail_delete_dragged()
        if d["kind"] in ("bendpt", "bendcurve", "bendhandle", "wobbledepth", "wobblerate", "wobblespeed",
                         "wobbleend"):  # bend points go; curve squares and handles go straight; wobble lines and posts
            # clear the wobble
            return self.bend_delete_dragged()
        self.end_drag()
        if d["kind"] in DOTS:
            for n in self.tones:
                n["to"] = [s for s in n["to"] if s is not d["slide"]]
            name = tr("hz.step_lead")
        else:
            whole = d["kind"] in ("box", "stretch") or d.get("dup") or d.get("whole")
            self.remove_notes(set(self.sel) if whole else {d["i"]})
            name = tr("hz.step_delete")
        if self.tones != d["before"]:
            self.commit(name, d["before"])
        else:
            self.redraw()
        self.point_again()

    def remove_notes(self, gone):
        """Removes notes `gone` and their slides; the other selected notes stay selected."""
        keep = [n for i, n in enumerate(self.tones) if i in self.sel and i not in gone]
        self.tones = [n for i, n in enumerate(self.tones) if i not in gone]
        left = {n["id"] for n in self.tones}
        for n in self.tones:
            n["to"] = [s for s in n["to"] if s["id"] in left]
        self.sel = {i for i, n in enumerate(self.tones) if any(n is k for k in keep)}

    def delete_selected(self, name=None):
        if self.sel:
            before = copy.deepcopy(self.tones)
            self.sel_before = (before, self.sel_state())
            self.remove_notes(set(self.sel))
            self.commit(name or tr("hz.step_delete"), before)

    def drop_drag(self):
        self.drag = None
        self.sound(None)

    def end_drag(self):
        """Ends the drag while the mouse is still held; its let-go does nothing."""
        if self.box_timer:
            self.after_cancel(self.box_timer)
            self.box_timer = None
        self.drop_drag()

    def held_fx(self):
        """(Ctrl+Z) the cancel for what the mouse holds in an effects pane or the synth window; None if nothing is
        held."""
        syn = self.synth_win
        held = self.trace_win.held() if self.trace_win and self.trace_win.winfo_exists() else None
        if held:  # a Wave shape window point goes back to the press
            return held
        if self.layers.held is not None:  # a held layers row is dropped; nothing moved
            return self.layers.drop_held
        if self.loudness.edit and self.loudness.edit["kind"] != "size":
            return self.loudness.drop
        for pane in (self.fx, syn.fx if syn else None):
            if pane is not None and pane.drag:
                return pane.cancel_drag
        if syn and syn.turning is not None:
            return syn.cancel_turn
        if syn and syn.macro_held:  # a dragged macro name: nothing gets linked
            return syn.macro_cancel
        if syn and syn.list_held:
            return syn.cancel_list
        return None

    def cancel_drag(self):
        """Esc / Ctrl+Z during a drag: notes, selection and boxes go back to the press (user); no undo step. False
        without a drag; a box being drawn is left alone (user)."""
        d = self.drag
        if not d:
            return False
        if d["kind"] == "box":
            return True
        self.end_drag()
        self.tones = copy.deepcopy(d["before"])
        sel, kept = self.press_was
        self.sel = set(sel)
        self.box_kept = (kept, set(sel)) if kept else None
        if "pick" in d:  # Sketch's wobble end post: the picked stretch goes back too
            self.sketch_pick, self.sketch_speed = d["pick"]
        self.sel_before = None
        self.redraw()
        self.point_again()
        return True

    def on_escape(self):
        """Esc: cancels a drag (also in the effects pane); else clears the selection."""
        held = None if self.drag else self.held_fx()
        if self.drop_draft():  # a drawn path is thrown away
            pass
        elif held:
            held()
        elif not self.cancel_drag() and not self.rail_escape() and not self.loudness.confirm():  # a Quick detune rail:
        # the note goes back before the pull; loudness handles go first
            self.select(())
        return "break"

    def point_again(self):
        """a key ended the drag, so no move event came"""
        c = self.canvas
        self.on_motion(SimpleNamespace(x=c.winfo_pointerx() - c.winfo_rootx(),
                                       y=c.winfo_pointery() - c.winfo_rooty(), state=0))

    def remember(self, e):
        if e.widget is self:
            self.app.hz_pos = self.geometry()
