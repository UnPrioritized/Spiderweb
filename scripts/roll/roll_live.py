"""Piano roll: live drawing. With "Live shape" on, lines, polylines, freehand strokes, curves, arcs, circles and
polygons drawn on the roll become strokes of one custom shape (the selected one, or a new one), so outlines that
meet can be filled like a drawer shape. Also: picking one stroke of a custom shape, deleting it, and bending a
curve stroke with its anchors / handles (bezier.py, like the Curve shape). The strokes live in the shape's own box
(custom.py: add_stroke, refit)."""

import copy
import json
import math
import tkinter as tk

import numpy as np

from files.lang import tr
from notes.bezier import (add_anchor, can_delete, delete_point, drag_point, half_at, handle_lines, nearest, pen_handles,
                          set_symmetry)
from notes.custom import (add_stroke, box_frame, carried_spots, carry_areas, custom_settings, frame_to_bp, frame_to_uv,
                          has_ripples, map_stroke, new_live_shape, plain_stroke, refit, settled_areas, stroke_bp,
                          stroke_ends, stroke_points, uv_k)
from notes.nested import centre_key, handle_bp, reset_centre, set_centre, uses_centre
from notes.ripples import OTHER, handle_spots, own_list, set_source, source_turn
from notes.pattern import has_formula
from notes.polygon import polygon_aspect, polygon_strokes
from roll.roll_funnel import seg_dist
from roll.roll_shared import ALT, PICK, cached_strokes, shown_points
from window import look

STROKE_TOOLS = ("line", "poly", "free", "curve", "arc", "circle", "polygon")
BOX_TOOLS = ("circle", "polygon")  # always make custom shapes (their own, or strokes of the live one)
LIVE_POINTS_FROM = 150  # strokes: a live shape with more shows only the picked stroke's points + those near the mouse
NEAR_PX = 60  # ... that near (audit 2026-12-07: 24,000 squares were redrawn / checked at every move)


class LiveDrawing:
    """Mixed into PianoRoll."""

    def live_drawing(self):
        return self.app.live.get() and self.app.tool.get() in STROKE_TOOLS

    def live_target(self):
        """The custom shape new strokes go into (Live shape on and one custom shape selected), or None."""
        app, sh = self.app, self.app.selected()
        if (app.live.get() and sh and sh["kind"] == "custom" and not sh.get("text") and "notes" not in sh
                and len(app.sels) == 1 and bool(sh.get("mask")) == app.mask.get()):  # (Mask tick: into a mask)
            return sh
        return None

    def draw_pt(self, e, snap=True):
        """event_pt, and while drawing live: close (on screen) to a point of the shape drawn into, or to the start
        of the polyline being drawn, it lands exactly on it (so the outline closes)."""
        pt = self.event_pt(e, snap)
        if not self.live_drawing():
            return pt
        near = []
        sh = self.live_target()
        if sh:
            near = self.live_ends(sh)
        d = self.draft
        if d and d["kind"] == "poly" and len(d["pts"]) >= 3:
            near = near + [tuple(d["pts"][0])]
        if not near:
            return pt
        # (on screen, at once: the nearest within 8 px, the first of equals; a shape of thousands of points)
        q = np.asarray(near, float)
        dist = np.hypot(self.t2x(q[:, 0]) - e.x, self.p2y(q[:, 1]) - e.y)
        i = int(np.argmin(dist))
        return [near[i][0], near[i][1]] if dist[i] < 8 * self.scale else pt

    def live_ends(self, sh):
        """stroke_ends of the live shape in beats / pitch, kept while the shapes are unchanged (every mouse move
        while drawing into it looks at them)."""
        key = (self.app.shapes_gen, id(sh), id(sh["strokes"]), len(sh["strokes"]), json.dumps(sh["pts"]))
        got = getattr(self, "_live_ends", None)
        if got is None or got[0] != key:
            to_bp = frame_to_bp(sh["pts"])
            got = self._live_ends = (key, [tuple(to_bp(*q)) for q in stroke_ends(sh["strokes"])])
        return got[1]

    def box_aspect(self, tool):
        """Width / height with Ctrl (round as it looks: a circle, an equal-sided polygon / star)."""
        return polygon_aspect(self.app.polygon_defaults) if tool == "polygon" else 1.0

    def box_draft(self, tool, a, b):
        """A circle / polygon being dragged: a custom shape of just that, filling the box from a to b. A polygon
        keeps its settings (polygon.py: the panel's, for new ones)."""
        app = self.app
        extra = {}
        if tool == "polygon":
            extra["polygon"] = dict(app.polygon_defaults)
            strokes = polygon_strokes(extra["polygon"])
        else:
            strokes = [{"kind": "ellipse", "box": [0, 0, 1, 1]}]
        pts = box_frame(a[0], a[1], b[0], b[1])
        return dict(app.defaults, kind="custom", name=tool.title(), strokes=strokes, **extra,
                    **custom_settings(app.custom_defaults), pts=pts, draw=tool,
                    round=uv_k(pts, self.sy / self.sx))  # (drawn as it looks now: custom.drawn_view)

    @staticmethod
    def draft_strokes(sh):
        """A finished draft as strokes in beats / pitch (a crossing star can be several loops)."""
        kind = sh.get("draw") or sh["kind"]
        if kind == "circle":
            (b0, p0), (b1, _), (_, p1) = sh["pts"]
            return [{"kind": "ellipse", "box": [b0, p0, b1, p1]}]
        if kind == "polygon":
            return [stroke_bp(sh, k) for k in range(len(sh["strokes"]))]
        return [LiveDrawing.draft_stroke(sh)]

    @staticmethod
    def draft_stroke(sh):
        """A finished (not box) draft as a stroke in beats / pitch, with the pen it was drawn with (every line
        tool: its band's notes in the live shape too, pen.py; pk: beats per key, add_stroke converts it)."""
        kind = sh.get("draw") or sh["kind"]
        if kind == "curve":
            st = {"kind": "curve", "pts": [list(p) for p in sh["pts"]]}
        elif kind == "arc":  # (stays an arc, so its notes are exactly the Arc tool's)
            st = {"kind": "arc", "pts": [list(p) for p in sh["pts"]], "k": sh.get("k", 1.0)}
        elif kind == "free":  # stays freehand, so it can be made perfect (k: beats per key, add_stroke converts it)
            st = {"kind": "poly", "pts": [list(p) for p in sh["pts"]], "free": True, "smooth": sh.get("smooth", 0),
                  "k": sh.get("k", 1.0)}
            if sh.get("ink"):  # (the width its drawing speed gave each point)
                st["ink"] = sh["ink"]
        else:
            st = {"kind": "poly", "pts": [list(p) for p in sh["pts"]]}
        if (sh.get("thick") or 0) > 1:
            st["thick"] = sh["thick"]
        for key in ("pk", "pen"):  # (its own zoom + shape)
            if sh.get(key):
                st[key] = sh[key]
        return st

    def live_commit(self, sh):
        """A finished draft goes into the live shape (or a new one) as a stroke; a circle / polygon drawn without Live
        shape becomes a custom shape of its own. False if it's a normal shape (the caller adds it)."""
        app = self.app
        kind = sh.get("draw") or sh["kind"]
        box = kind in BOX_TOOLS
        if not box and not (app.live.get() and kind in STROKE_TOOLS):
            return False
        sts = self.draft_strokes(sh)
        st = sts[0]
        (b0, p0), (b1, _), (_, p1) = sh["pts"][:3] if box else ((0, 0), (1, 0), (0, 1))
        if b0 == b1 or p0 == p1 or st["kind"] != "ellipse" and all(p == st["pts"][0] for p in st["pts"]):
            self.request_redraw()  # nothing to see: dropped
            return True
        target = self.live_target()
        if target is None and not app.live.get():
            new = dict(sh)
            del new["draw"]
            if app.confirm_big([new]):  # (lots of notes: asked, like the Custom shape tool)
                self.add_drawn(new)
            else:
                self.request_redraw()
            return True
        if target is None:
            target = new_live_shape(app.defaults, app.custom_defaults, self.sy / self.sx)  # (drawn as it looks now)
            for st in sts:
                k = add_stroke(target, st)
            if not app.confirm_big([target]):
                self.request_redraw()
                return True
            app.add_shape(target)  # (selected, box or not: the next strokes go into it)
        else:
            app.push_undo(name=tr("roll_live.draw_into_the_live_shape"))
            old = self.before_edit(target)
            for st in sts:
                k = add_stroke(target, st)
            self.settle(target, old)
            if not app.confirm_big([target], back=app.forget_newest_step):  # (lots of notes: asked; No = no stroke)
                app.forget_newest_step()
                return True
            app.shapes_changed()
        # a new curve is picked, so its anchors and handles can be bent right away
        app.set_stroke(k if target["strokes"][k]["kind"] == "curve" else None)
        return True

    @staticmethod
    def before_edit(sh):
        """The custom shape's strokes, box and coloured areas as they are (for settle / carry_areas), or None when it
        has no coloured areas."""
        return copy.deepcopy({k: sh[k] for k in ("strokes", "pts", "areas")}) if sh.get("areas") else None

    @staticmethod
    def settle(sh, old):
        """After lines drawn, erased or changed in one go (not drags: carry_areas), like the drawer: each colour goes
        to the area most of its old one became (custom.settled_areas; a new line splitting a coloured area leaves
        the colour on the bigger part, an area gone forgets its colour). old: before_edit."""
        if old:
            sh["areas"] = settled_areas(old, sh)

    # ------------------------------------------------------------ one stroke of a custom shape

    @staticmethod
    def origin_strokes(sh):
        """[(stroke number, path in beats / pitch)] of the custom shape's strokes with a formula, as drawn (the faint
        dashed line under them). Not a polygon's sides (its formula is the polygon's)."""
        if sh["kind"] != "custom" or sh.get("text") or "notes" in sh:
            return []
        to_bp = frame_to_bp(sh["pts"])
        return [(k, [to_bp(*q) for q in stroke_points(plain_stroke(st))]) for k, st in enumerate(sh["strokes"])
                if st["kind"] != "ellipse" and not st.get("sides") and has_formula(st)]

    def stroke_at(self, sh, x, y, near=PICK):
        """The number of the custom shape's stroke under (x, y) on screen (its line, or the dashed line as drawn
        under a formula), or None."""
        best = None
        for k, path in list(enumerate(cached_strokes(sh))) + self.origin_strokes(sh):
            pts = [(self.t2x(b), self.p2y(p)) for b, p in path]
            d = min((seg_dist(x, y, a, b) for a, b in zip(pts, pts[1:])), default=math.inf)
            if d <= near and (best is None or d < best[0]):
                best = (d, k)
        return best and best[1]

    def picked_stroke(self, sh):
        """The picked stroke's number if sh is a custom shape and it has one, else None."""
        k = self.app.stroke
        return k if sh and sh["kind"] == "custom" and k is not None and k < len(sh["strokes"]) else None

    def stroke_curve(self, sh):
        """The picked stroke of the custom shape if it's a curve (its anchors and handles show), else None."""
        k = self.picked_stroke(sh)
        return sh["strokes"][k] if k is not None and sh["strokes"][k]["kind"] == "curve" else None

    def stroke_maps(self, sh):
        """(u, v) -> screen and screen -> (u, v) for the custom shape's box."""
        to_bp, to_uv = frame_to_bp(sh["pts"]), frame_to_uv(sh["pts"])
        return (lambda p: self.to_xy(to_bp(*p))), (lambda x, y: list(to_uv(*self.from_xy(x, y))))

    def point_strokes(self, sh):
        """The strokes of the selected custom shape whose points show (and drag with the Select tool): all of them
        with Live shape on (long freehand strokes show some of theirs until picked, see stroke_handles), else just
        the picked one. Not for text or pasted notes."""
        if sh.get("text") or "notes" in sh:
            return []
        k = self.picked_stroke(sh)
        if self.app.live.get() and len(self.app.sels) == 1:
            n = len(sh["strokes"])
            if n <= LIVE_POINTS_FROM:
                return list(range(n))
            return sorted(set(self.strokes_near(sh)) | ({k} if k is not None else set()))
        return [] if k is None else [k]

    def strokes_near(self, sh):
        """A big live shape's strokes with a point near the mouse (point_strokes: only theirs show)."""
        mouse = getattr(self, "_live_mouse", None)
        if mouse is None:
            return []
        key = (self.app.shapes_gen, id(sh), id(sh["strokes"]), len(sh["strokes"]), json.dumps(sh["pts"]))
        got = getattr(self, "_live_spots", None)
        if got is None or got[0] != key:
            to_bp = frame_to_bp(sh["pts"])
            bp, owner = [], []
            for k, st in enumerate(sh["strokes"]):
                for _, q in self.stroke_spots(st):
                    bp.append(to_bp(*q))
                    owner.append(k)
            got = self._live_spots = (key, np.asarray(bp, float).reshape(-1, 2), np.asarray(owner, np.int64))
        _, bp, owner = got
        reach = NEAR_PX * self.scale
        hit = (np.abs(self.t2x(bp[:, 0]) - mouse[0]) <= reach) & (np.abs(self.p2y(bp[:, 1]) - mouse[1]) <= reach)
        return np.unique(owner[hit]).tolist()

    def live_hover(self, x, y):
        """The mouse moved: a big live shape's points near it show (redrawn when that set changes)."""
        self._live_mouse = (x, y)
        sh = self.point_shape()
        if not (sh and sh["kind"] == "custom" and self.app.live.get() and len(sh["strokes"]) > LIVE_POINTS_FROM):
            return
        now = self.point_strokes(sh)
        if now != getattr(self, "_live_shown", None):
            self._live_shown = now
            self.request_redraw()

    @staticmethod
    def stroke_spots(st):
        """[(point number, (u, v))] a stroke can be dragged by: a polyline's points, a curve's two ends (the
        anchors between come with its pen handles), an arc's three points, an ellipse's left / right / bottom /
        top (point numbers 0-3)."""
        if st["kind"] == "ellipse":
            u0, v0, u1, v1 = st["box"]
            cu, cv = (u0 + u1) / 2, (v0 + v1) / 2
            return list(enumerate(((u0, cv), (u1, cv), (cu, v0), (cu, v1))))
        pts = st["pts"]
        if st["kind"] == "curve":
            return [(0, pts[0]), (len(pts) - 1, pts[-1])]
        return list(enumerate(pts))

    def stroke_handles(self, sh):
        """(beat, pitch, hid, any tool) of the selected custom shape: ("pt", stroke, point number) = a stroke's
        points (Select tool, see point_strokes); ("ctrl" / "anchor", point number) = the picked curve stroke's
        anchors and handles (any tool, on top)."""
        to_bp = frame_to_bp(sh["pts"])
        picked = self.picked_stroke(sh)
        out = []
        for k in self.point_strokes(sh):
            spots = self.stroke_spots(sh["strokes"][k])
            out += [(*to_bp(*spots[j][1]), ("pt", k, spots[j][0]), False)
                    for j in shown_points(len(spots), k == picked)]
        st = self.stroke_curve(sh)
        if st:
            out += [(*to_bp(*st["pts"][j]), (kind, j), True) for j, kind in pen_handles(st["pts"]) if kind != "end"]
        if uses_centre(sh):  # Nested / Tiles: the centre point ("centre",), any tool (nested.py)
            out.append((*handle_bp(sh, self.app.ppq), ("centre",), True))
        if has_ripples(sh):  # Ripples: each source's centre point ("ripple", n), any tool (ripples.py)
            out += [(b, p, ("ripple", n), True) for n, (b, p) in enumerate(handle_spots(sh))]
        return out

    def drag_stroke_point(self, sh, hid, e):
        """Dragging a stroke's point ("pt", stroke, point): snapped to the grid unless Shift, and onto another
        stroke's point within a few pixels (so outlines can be joined). Every stroke point in the same spot moves
        along (joined outlines stay joined); a curve's end brings its handle, an ellipse's side point moves that
        side. Returns the hid to go on with (an ellipse side dragged past the other side becomes that side)."""
        _, k, j = hid
        to_uv = frame_to_uv(sh["pts"])
        if to_uv is None:
            return hid
        st = sh["strokes"][k]
        if st["kind"] == "ellipse":
            u, v = to_uv(*self.event_pt(e))
            box = st["box"]  # [u0, v0, u1, v1]: left, right, bottom, top = box[0], box[2], box[1], box[3]
            box[(0, 2, 1, 3)[j]] = u if j < 2 else v
            flipped = box[0] > box[2] if j < 2 else box[1] > box[3]
            refit(sh)
            return ("pt", k, j ^ 1) if flipped else hid
        old = dict(self.stroke_spots(st))[j]
        joined = [(i, n) for i, other in enumerate(sh["strokes"]) if other["kind"] != "ellipse"
                  for n, p in self.stroke_spots(other) if math.dist(p, old) < 1e-7] or [(k, j)]
        to_bp = frame_to_bp(sh["pts"])
        pt = self.event_pt(e)
        best, reach = None, 8 * self.scale  # onto another stroke's point (not one moving along)
        for i, other in enumerate(sh["strokes"]):
            if other["kind"] == "ellipse":
                continue
            if has_formula(other) and not other.get("sides"):  # one with a formula: its ends as seen
                spots = [] if i == k else [(None, q) for q in stroke_ends([other])]
            else:
                spots = self.stroke_spots(other)
            for n, p in spots:
                if (i, n) in joined:
                    continue
                b, q = to_bp(*p)
                d = math.hypot(self.t2x(b) - e.x, self.p2y(q) - e.y)
                if d < reach:
                    best, reach = [b, q], d
        new = list(to_uv(*(best or pt)))
        for i, n in joined:
            pts = sh["strokes"][i]["pts"]
            du, dv = new[0] - pts[n][0], new[1] - pts[n][1]
            pts[n] = list(new)
            if sh["strokes"][i]["kind"] == "curve":  # its end's handle comes along
                h = 1 if n == 0 else n - 1
                pts[h] = [pts[h][0] + du, pts[h][1] + dv]
        refit(sh)
        return hid

    def stroke_handle_lines(self, sh):
        st = self.stroke_curve(sh)
        if not st:
            return []
        to_bp = frame_to_bp(sh["pts"])
        return [(to_bp(*a), to_bp(*h)) for a, h in handle_lines(st["pts"])]

    def drag_stroke(self, sh, hid, e):
        """Dragging a stroke's point (drag_stroke_point), or the picked curve stroke's anchor / handle (snapped
        unless Shift; Alt like bezier.drag_point). Returns the hid to go on with. Coloured areas keep their colours
        (custom.carry_areas)."""
        if hid[0] == "centre":  # Nested's / Tiles' centre point: kept in the shape's box, so it moves along with it
            to_uv = frame_to_uv(sh["pts"])
            if to_uv:
                set_centre(sh, *to_uv(*self.event_pt(e)))
            return hid
        if hid[0] == "ripple":  # a Ripples source's centre point: the same, one per source
            to_uv = frame_to_uv(sh["pts"])
            if to_uv:
                set_source(sh, "at", hid[1], [round(x, 6) for x in to_uv(*self.event_pt(e))])
            return hid
        old = self.before_edit(sh)
        if hid[0] == "pt":
            hid = self.drag_stroke_point(sh, hid, e)
        else:
            st, to_uv = self.stroke_curve(sh), frame_to_uv(sh["pts"])
            if st is None or to_uv is None:
                return hid
            to_xy, from_xy = self.stroke_maps(sh)
            drag_point(st, hid[1], list(to_uv(*self.event_pt(e))), e.state & ALT, to_xy, from_xy)
            refit(sh)
        if old:
            sh["areas"] = carry_areas(old, sh)
        return hid

    def reset_centre(self, sh):
        """Right-click on Nested's / Tiles' centre point: back to the middle of the filled part (one undo step)."""
        key = centre_key(sh)
        if key and "at" in sh[key]:  # (not moved yet: nothing to do, no undo step)
            self.app.push_undo(name=tr("roll_live.reset_the_centre_point"))
            reset_centre(sh)
            self.app.shape_edited()

    def ripple_menu(self, sh, n, e):
        """Right-click on a Ripples source's centre point: it's picked, and a menu for it (each item one undo step,
        greyed when it would change nothing)."""
        app = self.app
        app.pick_source(n)
        cfg = sh["ripples"]
        at, turns = cfg.get("at") or [], cfg.get("turns") or []
        own_at = n < len(at) and at[n] is not None
        own = turns[n] if n < len(turns) else None
        # Turn the other way: Turn's way flipped; an own turn of x: -x
        other = OTHER if own is None else None if own == OTHER else -own
        turned = source_turn(own_list(cfg, "turns", n, other), n) != source_turn(cfg, n)  # (Turn 0: nothing, hunt)
        m = tk.Menu(self, tearoff=0)
        for text, key, value, on in (("ripples_back", "at", None, own_at),
                                     ("ripples_other_way", "turns", other, own != OTHER and turned),
                                     ("ripples_like_others", "turns", None, own is not None)):
            m.add_command(label=tr("panel_custom." + text), state="normal" if on else "disabled",
                          command=lambda text=text, key=key, value=value: app.set_source(n, key, value,
                                                                                         tr("panel_custom." + text)))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def delete_stroke_handle(self, sh, hid):
        """Right-click on the picked curve stroke's anchor (removed) or handle (pulled back in)."""
        st = self.stroke_curve(sh)
        what = st and can_delete(st, hid[1])
        if what == "middle":
            self.app.status.config(text=tr("roll_live.the_middle_anchor_of_a_symmetric"))
        elif what:
            self.app.push_undo(name=tr("roll_live.remove_a_point"))
            old = self.before_edit(sh)
            delete_point(st, hid[1], self.stroke_maps(sh)[0])
            refit(sh)
            self.settle(sh, old)
            self.app.shape_edited()

    def stroke_click(self, sh, e, near=None):
        """A new anchor on the picked curve stroke where it's nearest to the mouse, moved to the mouse.
        near: only if it's that close (pixels). True if one was added."""
        st, to_uv = self.stroke_curve(sh), frame_to_uv(sh["pts"])
        if st is None or to_uv is None:
            return False
        to_xy = self.stroke_maps(sh)[0]
        seg, t, d = nearest(st["pts"], to_xy, e.x, e.y)
        if near is not None and d > near:
            return False
        before, old = json.dumps(self.app.shapes), self.before_edit(sh)
        if not add_anchor(st, seg, t, list(to_uv(*self.event_pt(e))), to_xy):
            return False
        refit(sh)
        self.settle(sh, old)
        self.app.push_undo(before, tr("roll_live.add_an_anchor"))
        self.app.shape_edited()
        return True

    def stroke_symmetry(self, sh, mode, at):
        """Symmetric halves for the picked curve stroke (see CurveEditing.set_symmetry)."""
        st = self.stroke_curve(sh)
        if st is None or (st.get("sym") or None) == mode:
            return
        to_xy = self.stroke_maps(sh)[0]
        self.app.push_undo(name=tr("roll_live.symmetric_halves"))
        old = self.before_edit(sh)
        set_symmetry(st, mode, half_at(st["pts"], to_xy, at.x, at.y), to_xy)
        refit(sh)
        self.settle(sh, old)
        self.app.shape_edited()

    def set_stroke_role(self, sh, k, role):
        """Outline and fill ("both") / outline only ("edge") / fill line ("cut"), custom.ROLES."""
        st = sh["strokes"][k]
        if (st.get("role") or "both") == role:
            return
        self.app.push_undo(name=tr("roll_live.stroke_role"))
        old = self.before_edit(sh)
        st.pop("role", None)
        if role != "both":
            st["role"] = role
        self.settle(sh, old)
        self.app.shape_edited()

    def set_stroke_colour(self, sh, k, colour):
        """The stroke's outline notes in colour (1 .. 15, like the drawer's areas) or the shape's own (0)."""
        st = sh["strokes"][k]
        if st.get("colour", 0) == colour:
            return
        self.app.push_undo(name=tr("roll_live.stroke_colour"))
        st.pop("colour", None)
        if colour:
            st["colour"] = colour
        self.app.shape_edited()

    def delete_stroke(self, sh, k):
        """Stroke k out of the custom shape (the last one: the whole shape goes)."""
        app = self.app
        if len(sh["strokes"]) <= 1:
            return app.delete_selected()
        app.push_undo(name=tr("roll_live.delete_a_stroke"))
        old = self.before_edit(sh)
        del sh["strokes"][k]
        refit(sh)
        self.settle(sh, old)
        app.set_stroke(None)
        app.shape_edited()
        app.sync_custom()

    # ------------------------------------------------------------ copy / paste / flip / turn one stroke

    def stroke_host(self):
        """The selected custom shape a pasted stroke goes into (one selected, not text or pasted notes), or None."""
        app, sh = self.app, self.app.selected()
        ok = sh and sh["kind"] == "custom" and not sh.get("text") and "notes" not in sh and len(app.sels) == 1
        return sh if ok else None

    def copy_stroke(self, sh, k):
        app = self.app
        app.stroke_clip, app.clip_kind, app.stroke_pastes = stroke_bp(sh, k), "stroke", 0
        app.remember_own_copy()
        app.status.config(text=tr("roll_live.copied_the_stroke_ctrl_v_pastes"))

    def paste_stroke(self):
        """The copied stroke into the selected custom shape (none selected: a new one), a grid step later and a key
        lower each time, so it doesn't sit exactly on the copy. The pasted stroke gets picked."""
        app = self.app
        app.stroke_pastes += 1
        n = app.stroke_pastes
        db, dp = n * (app.snap_beats() or 0.25), -n
        st = map_stroke(copy.deepcopy(app.stroke_clip), lambda b, p: (b + db, p + dp))
        host = self.stroke_host()
        if host is None:
            host = new_live_shape(app.defaults, app.custom_defaults, self.sy / self.sx)
            k = add_stroke(host, st)
            app.add_shape(host, tr("roll_live.paste_a_stroke"))
        else:
            app.push_undo(name=tr("roll_live.paste_a_stroke"))
            old = self.before_edit(host)
            k = add_stroke(host, st)
            self.settle(host, old)
            app.shapes_changed()
        app.set_stroke(k)
        app.sync_custom()

    def change_stroke(self, sh, k, fn, turn=None, name=tr("roll_live.change_a_stroke")):
        """Stroke k moved point by point by fn(beat, pitch) (turn: beats per key on screen, when it's turned 90°).
        A coloured area's colour goes along when the stroke closes it in more tightly than the rest do, like the
        drawer's (custom.carried_spots)."""
        st = stroke_bp(sh, k)
        new = map_stroke(st, fn)
        if turn and "k" in st:  # still round (arcs, straightened freehand), like turning a shape
            new["k"] = turn * turn / st["k"]
        if turn and "pk" in st:  # (a wide freehand pen's own: pen.pen_k)
            new["pk"] = turn * turn / st["pk"]
        app = self.app
        app.push_undo(name=name)
        areas = sh.get("areas") or []
        going = carried_spots(sh["strokes"], [k], areas, sh["pts"])
        to_bp = frame_to_bp(sh["pts"])
        moved = [fn(*to_bp(u, v)) for u, v, _ in areas]  # (in beats / pitch: the box is fitted again)
        del sh["strokes"][k]
        add_stroke(sh, new, at=k)
        to_uv = frame_to_uv(sh["pts"])
        if any(going) and to_uv:
            sh["areas"] = [[*(round(x, 6) for x in to_uv(*m)), a[2]] if go else a
                           for a, m, go in zip(sh["areas"], moved, going)]
        app.shape_edited()
        app.set_stroke(k)

    def stroke_middle(self, sh, k):
        path = cached_strokes(sh)[k]
        bs, ps = [b for b, _ in path], [p for _, p in path]
        return (min(bs) + max(bs)) / 2, (min(ps) + max(ps)) / 2

    def flip_stroke(self, sh, k, sideways):
        cb, cp = self.stroke_middle(sh, k)
        self.change_stroke(sh, k, (lambda b, p: (2 * cb - b, p)) if sideways else (lambda b, p: (b, 2 * cp - p)),
                           name=tr("roll_live.flip_a_stroke"))

    def turn_stroke(self, sh, k, clockwise):
        """Turned 90° around its middle as it looks on screen (like turning a shape)."""
        if self.sx is None:
            return
        cb, cp = self.stroke_middle(sh, k)
        r, sign = self.sy / self.sx, 1 if clockwise else -1
        turned = [(cb + sign * (p - cp) * r, cp - sign * (b - cb) / r) for b, p in cached_strokes(sh)[k]]
        bs, ps = [b for b, _ in turned], [p for _, p in turned]
        # (turned past an edge: pushed back inside, like turning a shape)
        db, dp = self.push_in((min(bs), min(ps), max(ps), max(bs)) if turned else None, self.limits([sh]))
        self.change_stroke(sh, k, lambda b, p: (cb + sign * (p - cp) * r + db, cp - sign * (b - cb) / r + dp), turn=r,
                           name=tr("roll_live.turn_a_stroke"))

    def draw_picked_stroke(self, sh):
        """The picked stroke of the selected custom shape: thick, under the handles."""
        k = self.picked_stroke(sh)
        if k is None:
            return
        path = cached_strokes(sh)[k]
        if len(path) >= 2:
            self.create_line(*[v for b, p in path for v in (self.t2x(b), self.p2y(p))], fill=look.LIVE_LINE,
                             width=max(3, round(3 * self.scale)), capstyle="round", joinstyle="round")
