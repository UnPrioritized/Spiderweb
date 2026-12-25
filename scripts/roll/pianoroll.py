"""The piano roll canvas: view (scroll/zoom), hit testing and mouse editing.
Its other parts: roll_draw.py (painting), roll_custom.py (custom shape box), roll_curve.py (curve editing),
roll_funnel.py (funnel editing), roll_live.py (live drawing, custom shape strokes), roll_menu.py (right-click menu), roll_text.py (the Text tool),
roll_hz.py (the Hz bass tool), zoombar.py (its scrollbars and zoom buttons),
roll_shared.py (colours, keys, caches)."""

import copy
import math
import threading
import time
import tkinter as tk
from types import SimpleNamespace

import numpy as np

from files.lang import tr
from files.system import double_click_ms
from notes.between import group_of, keep_pushes, push_sizes, whole_groups
from notes.custom import fill_plan, fill_test
from notes.engine import SPACE_KEYS as engine_space_keys, cached_reach, shape_key
from notes.meter import bar_beat_tick, sigs_of
from notes.joined import all_tumours
from notes.mask import OFF, ROW, is_mask, mask_area
from notes.paths import KEYS
from notes.funnel import funnel_contains, funnel_handles, funnel_origins
from notes.gliss import pen_shape
from notes.sliced import clip_strokes, on_side, piece_knives
from roll.roll_curve import CurveEditing
from roll.roll_custom import CustomBox
from roll.roll_draw import RollDrawing
from roll.roll_funnel import FunnelEditing
from roll.roll_gliss import GlissEditing
from roll.roll_hz import HzStart
from window.widgets import bind_double, menu_click
from window import look, sizing
from window.load_extract import can_extract, delete_loaded, stop_extract
from window.widgets import Tooltip
from roll.roll_live import BOX_TOOLS, LiveDrawing
from roll.roll_menu import ShapeMenu
from roll.roll_centre import CentreDots
from roll.roll_liquify import LiquifyBrush
from roll.roll_warp import NUDGE_REST_MS, NUDGE_S, WarpGrid, nudged_beat
from roll.roll_melody import MelodyMarks
from roll.roll_path import PathEditing
from roll.roll_shared import (ALT, BOX_CURSORS, BOX_SCROLL_MS, BOX_STILL, CTRL, MAX_SX, MIN_SX, PICK, SHIFT,
                              RULER_TOP, VEL_TOP, bind_double_right, black_bands, box_kind, boxes_side, boxes_upright,
                              cached_path, cached_strokes, grab_while_panning, grid_span, line_touches_box,
                              note_name, ruler_boxes, even_rows, whole_fit, whole_row, key_button_f, even_cols,
                              whole_ticks, col_shift)
from roll.roll_lasso import LassoDrawing
from roll.roll_drawtools import DrawTools
from roll.roll_slice import SliceTool
from roll.roll_select import SelectTool
from roll.roll_edits import ShapeEdits
from roll.roll_pen import PenCircle
from roll.roll_loaded import LoadedNotes
from roll.roll_sustain import SustainStops
from roll.roll_text import TextTyping

EDGE = 0.5  # how far a shape's lines may go past the top / bottom key's middle; its notes stay on that key
DOUBLE_MS = double_click_ms()  # double-click time in ms (the system's setting)
GRAB_NOT = ("select", "slice", "lasso", "text", "hz", "picture")  # tools whose press leaves the selection alone
# (draw_grab)
W_REPEAT_MS = 60  # ms: W let go counts as back to normal only if no press follows this soon (Linux repeats)


def grid_x(sh, make, x, sb, ppq, notes_of):
    """Beat x nudged so the dragged side's notes land on the nearest grid line; runs on a copy of sh, maybe in another
    thread (notes_of = that thread's). x if none is closer, None if sh makes no notes."""
    s, right = dict(sh), None

    def edge(at):
        nonlocal right
        s["pts"] = make(at)
        notes = notes_of({k: v for k, v in s.items() if k != "nested"} if s.get("nested") else dict(s))
        if not len(notes):
            return None
        first, last = float(notes[:, 0].min()) / ppq, float(notes[:, 1].max()) / ppq
        if right is None:
            right = at >= (first + last) / 2
        return last if right else first
    got = edge(x)
    if got is None:
        return None
    goal, near = round(got / sb) * sb, 0.5 / ppq
    best, tried = (abs(got - goal), x), (x, got)
    for _ in range(4):
        if best[0] < near:
            break
        px, pe = tried
        nx = x + goal - got if px == x or abs(got - pe) < 1e-12 else x - (got - goal) * (x - px) / (got - pe)
        tried, x = (x, got), nx
        got = edge(x)
        if got is None:
            break
        if abs(got - goal) < best[0] - 1e-12:
            best = (abs(got - goal), x)
    return best[1]

class PianoRoll(RollDrawing, LoadedNotes, CustomBox, CurveEditing, FunnelEditing, LiveDrawing, ShapeMenu, TextTyping, HzStart,
                PathEditing, SustainStops, LassoDrawing, CentreDots, LiquifyBrush, WarpGrid, MelodyMarks, GlissEditing,
                PenCircle, DrawTools, SliceTool, SelectTool, ShapeEdits, tk.Canvas):
    def __init__(self, parent, app, scale):
        super().__init__(parent, bg=look.ROLL_BG, highlightthickness=0, cursor="crosshair")
        self.app = app
        self.scale = scale
        # ruler, top down: tempo changes, CC events (user 2026-10-29), bar numbers
        self.kb_w, self.ruler_h = 56 * scale, 38 * scale
        # pixels per beat (sx) and per pitch row (sy)
        self.view_t, self.view_top, self.sx, self.sy = 0.0, 127.5, None, None
        self.draft = None
        self.drag = None  # left-button drag: a (kind, ...) tuple; the kinds are in DRAG_KINDS
        self.box_shift = False  # Select box last moved with Shift: its mouse corner isn't snapped
        self.box_shift0 = False  # box pressed with Shift: its first corner isn't snapped
        self.box_kept = None  # ([box_area, ...], selection) kept after letting go
        self.box_more = []  # boxes kept when a Ctrl+drag starts a new one; the new one is added to them
        self.box_mouse = None  # (x, y, state) of the mouse while a Select box is dragged
        self.box_timer = None
        self.box_moving = None  # kept boxes when a move starts: they move along
        self.box_in = False  # the move was pressed inside them
        self.box_ruler = False  # box dragged along the ruler: covers every key
        self.box_vel = False  # box dragged in the velocity pane: band top VEL_TOP
        self.time_only = False  # move started on the ruler's black band: time only
        self.box_drop = False  # Ctrl+drag box with the ruler's bands kept: they go once it's a box
        self.dup = None  # {"click": shape under the mouse}: Ctrl+press in the kept boxes; copies are made at the first
        # move
        # copies whose notes aren't made yet: {copy number: original number}; the originals' notes are carried along
        # (roll_draw.on_top)
        self.copy_src = None
        self.grabbed = None  # shape a move started on (None: all selected, kept boxes moved)
        self.cycle = None  # selected shape clicked again: a click without a drag picks the next shape under it
        self.cycled = None  # (shape it came from, x, y): a double-click goes back to it
        self.area_pick = None  # press on a mask's area only: picked if let go without a drag
        self.doubled = False  # double-click's own press; it never goes on to the next shape
        self.by_area = False
        self.room = None  # how far each moved shape can go: {shape number: move_room}
        self.onto_grid = None  # beats where moved shapes' notes start and end: (all, {shape number: own}), for
        # sticky_move
        self.press_beat = 0.0  # the press's beat, unsnapped (sticky_move measures from it)
        self.press_key = 0.0  # and key, unsnapped: a Shift move goes by the real mouse travel (user 2026-11-06)
        self.grid_later = None  # resize whose notes were too slow to snap during the drag: (make, beat), used at let go
        self.grid_slow = False  # stays on for the rest of the drag
        self.grid_job = None  # snap worked out in the background at let go (grid_soon)
        self.inside_fit = None  # frame inside a fitted box being dragged (custom.frame_in_box)
        self.limit = None
        self._pan = None
        self._panned = False  # middle button moved past a click's 3 px (pan_to)
        self._panning = False  # middle button held: notes drawn as one picture that moves along (redraw)
        self.play_follow = None  # while playing: page turns only when the user isn't moving the view
        self._saved_view = None
        self._tiles = None       # grid + notes as one picture when there are too many notes for canvas items
        self._note_pic = None
        self._last_pic = None  # what the last redraw showed, picture or not: lets redraw see whether only the view
        # moved
        self._note_index = None  # rendered notes sorted by start: finds the visible ones fast
        self._start_order = None  # their row numbers in that order
        self._paint_order = None  # compiled loops' notes in painting order (roll_draw.paint_order)
        self._cover = {}  # Sustain's held notes: their ends to paint (roll_draw.paint_ends)
        self._long = None  # the long notes among the ends painted last (roll_draw.long_of)
        self._img = None  # that picture's pixels (NumPy); moved along when the view moves
        self._exact = None  # timer: paints the picture whole again after it was moved along
        self._shown = None  # pixels on screen now; show_image sends only what differs
        self._ring = None  # outline of the selected notes (draw_ring)
        self._carry = None  # picture parts while shapes are dragged (paint_carried)
        self._carry_pic = None  # dragged notes' picture, kept for the whole drag (paint_carried)
        self._draft_base = None  # other notes' picture while a shape is drawn or placed (paint_drafted)
        self.paint_time = 0.0  # seconds the last full repaint of the notes took
        self._redraw_pending = False
        self._late_redraw = None  # timer of request_redraw(delay)
        self._size_hold = False
        self._grid_key = self._frame_key = self._kb_key = self._playhead_x = None  # what the kept canvas items show (redraw)
        self._tempo_key, self.tempo_tips = None, []  # tempo marks on the ruler: [(x0, x1, tip)] (draw_tempo_marks)
        self.cc_tips = []  # the same for the CC row (draw_cc_marks)
        self.mark_full = ""  # full track name for the corner's tip, when it was cut short (draw_ruler)
        self.tempo_tip = Tooltip(self, "")  # full BPMs shown while the mouse rests on a tempo mark
        self.scrub_t = None  # right-drag listening: the beat of its own line (draw_playhead)
        self._draft_made = None  # (notes_tracks key, notes and tracks or None past PREVIEW_LIMIT, note count or None)
        # of the shape being drawn / placed
        self._draft_time = 0.0  # seconds the last making took
        self.draft_moving = False  # slow shapes: only their lines follow the mouse (draft_moved)
        self._draft_rest = None  # timer: once the mouse rests, the notes show
        self._draft_text = ""  # status line text while placing (show_draft)
        # a shape started with a click: the drag it would have been, following the mouse until the next click
        self.follow = None
        self.arc_bend = False  # arc dragged start to end: its middle follows the mouse until a click
        self.curve_clip = None  # funnel curve's shape, copied with Ctrl+C
        self.typing = None  # the text being typed with the Text tool
        self._caret_job = None
        self.bars = ()  # scrollbars and zoom buttons (zoombar.py)
        self._end_of = self._end = None  # the last note's end, and the notes it was made for

        self.bind("<Configure>", self.on_configure)
        self.left_down = False  # left button held on the piano roll (Stir's Pick a shape)
        self.bind("<ButtonPress-1>", self.on_left_down)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", self.on_left_up)
        bind_double(self, self.on_double, self.on_left_down)
        self.bind("<Motion>", self.on_motion)
        self.bind("<Leave>", self.liquify_leave, add="+")  # hides Liquify's brush circle when the mouse leaves
        self.bind("<Leave>", self.warp_leave, add="+")  # Warp's lit twins go dark when the mouse leaves
        self.bind("<Leave>", self.pen_leave, add="+")  # hides the freehand pen's circle when the mouse leaves
        for key in ("Alt_L", "Alt_R"):  # Alt while brushing = the opposite tool, also while holding still
            self.bind(f"<KeyPress-{key}>", lambda e: self.liquify_alt(e, True), add="+")
            self.bind(f"<KeyRelease-{key}>", lambda e: self.liquify_alt(e, False), add="+")
        for key in ("Shift_L", "Shift_R", "Control_L", "Control_R"):  # shows and snaps a straight stroke's line
            self.bind(f"<KeyPress-{key}>", lambda e: self.liquify_keys(e, True), add="+")
            self.bind(f"<KeyRelease-{key}>", lambda e: self.liquify_keys(e, False), add="+")
        bind_double_right(self, self.on_right, self.on_double_right)
        self.bind("<B3-Motion>", self.on_right_drag)
        self.bind("<ButtonRelease-3>", self.on_right_release)
        self._scrub = None
        self.menu_wait = None  # right-click in the kept boxes: their menu, after the double-click time
        self.bind("<ButtonPress-2>", self.start_pan)
        self.bind("<B2-Motion>", self.pan_to)
        self.bind("<ButtonRelease-2>", self.on_middle_release)
        grab_while_panning(self)
        self.bind("<MouseWheel>", self.on_wheel)
        self.bind("<Key>", self.on_key)
        # W held (on_key: what the export gets): back to normal on let go, keyboard focus leaving the roll, or any mouse
        # press.
        # BEFORE the press is handled (tag in front, so the roll's own bindings stay whole)
        self._w_down = self._w_up = 0.0
        tag = f"wheld{id(self)}"
        self.bind_class(tag, "<KeyRelease>", self.w_released)
        self.bind_class(tag, "<FocusOut>", lambda e: self.w_off())
        self.bind_class(tag, "<ButtonPress>", lambda e: self.w_off())
        self.bindtags((tag,) + self.bindtags())

    # ------------------------------------------------------------ coordinates

    # shortcut: float beats lose pixel precision past ~2^40 ticks; count from the view if such files get edited zoomed
    # in
    def t2x(self, b):
        return self.kb_w + (b - self.view_t) * self.sx

    def x2t(self, x):
        return (x - self.kb_w) / self.sx + self.view_t

    def p2y(self, p):
        return self.ruler_h + (self.view_top - p) * self.sy

    def y2p(self, y):
        return self.view_top - (y - self.ruler_h) / self.sy

    def event_pt(self, e, snap=True, above=False):
        """Mouse event -> [beat, pitch], snapped and kept inside the roll and key range; above: moved shapes may go up
        to 256 keys (user). Space past the keys / start (Settings → General) widens the range: points go there too."""
        x = min(max(e.x, self.kb_w), self.winfo_width())
        y = min(max(e.y, self.ruler_h), self.winfo_height())
        room = self.room_keys()
        if above and e.y < self.ruler_h and self.view_top >= self.app.keys - 0.5 + room - 1e-9:
            y = e.y
        b, p = self.x2t(x), self.y2p(y)
        sb = self.app.snap_beats()
        if snap and sb and not e.state & SHIFT:
            b, p = round(b / sb) * sb, round(p)
        top = max(KEYS[1] - 1 if above else 0, self.app.keys - 1 + room)
        return [max(-self.room_beats(), b), min(max(p, -room), top)]

    def box_area(self):
        """Select box being dragged -> (beat, pitch, beat, pitch) corners, out to whole snap steps (Shift / snap off =
        whole ticks); keys stay whole (user)."""
        x, y = self.box_from()
        cx, cy = self.drag[3:5]
        if abs(cx - x) < BOX_STILL and (self.box_ruler or abs(cy - y) < BOX_STILL):
            return None
        tick, step = 1 / self.app.ppq, self.app.snap_beats()
        if self.box_ruler:  # ruler drag: every key, both ends on the nearest grid line (user); None if they round to
            # the same line
            s0, s1 = (tick if sh else step or tick for sh in (self.box_shift0, self.box_shift))
            b0, b1 = sorted((round(self.x2t(x) / s0) * s0, round(self.x2t(cx) / s1) * s1))
            return (b0, VEL_TOP if self.box_vel else RULER_TOP, b1, -0.5) if b1 - b0 > 1e-9 else None
        b0, b1 = grid_span(self.x2t(x), self.x2t(cx), tick if self.box_shift0 else step or tick,
                           tick if self.box_shift else step or tick)
        _, low, top = self.room_edges()  # keys, or the Space past them (Settings → General)
        p0, p1 = sorted(min(max(round(self.y2p(v)), low), top) for v in (y, cy))
        return b0, p1 + 0.5, b1, p0 - 0.5

    def box_from(self):
        """Screen (x, y) of the Select box's press, from its kept (beat, pitch); the view moving leaves it in the song
        (user)."""
        return self.t2x(self.drag[1]), self.p2y(self.drag[2])

    def box_rect(self, area):
        """box_area -> screen (x0, y0, x1, y1), with x0 < x1 and y0 < y1."""
        (x0, x1), (y0, y1) = sorted((self.t2x(area[0]), self.t2x(area[2]))), sorted((self.p2y(area[1]),
                                                                                      self.p2y(area[3])))
        return x0, y0, x1, y1

    def box_to(self):
        """Moves the box's corner to the mouse (box_mouse), kept inside the roll; nothing selected until let go
        (user)."""
        _, b, p, _, _, base, primary = self.drag
        mx, my, state = self.box_mouse
        self.drag = ("box", b, p, min(max(mx, self.kb_w), self.winfo_width()),
                     min(max(my, self.ruler_h), self.winfo_height()), base, primary)
        self.box_shift = bool(state & SHIFT)
        if self.box_drop and self.box_area():  # Ctrl+drag with the ruler's bands kept: they go once it's a box
            self.box_drop, self.box_more = False, []
            self.app.select(None)
            self.drag = self.drag[:5] + (set(), None)
        pane = getattr(self.app, "tempo_pane", None)
        if pane is not None and pane.bands and self.box_area():  # one place's boxes at a time (user 2026-10-22)
            pane.bands = []
            pane.request_redraw()
        self.draw_select_box()

    def box_pick(self):
        """Select box let go: selects the shapes it touches (Ctrl adds to the ones selected at the press)."""
        _, _, _, _, _, base, primary = self.drag
        box = self.box_area()
        found = self.shapes_in_box(*self.box_rect(box)) - base if box else set()
        if base | found != self.app.sels:
            self.app.select_many(base | found, max(found) if found else primary)

    def box_scroll(self):
        """Scrolls the view while a Select box, kept box or lasso is dragged past the edge (user 2026-10-22)."""
        self.box_timer = None
        kind = self.drag[0] if self.drag else None
        moving = (kind == "move" and self.box_moving or kind is not None and kind.startswith("lasso")
                  or self.follows(kind))
        if kind != "box" and not moving or self.sx is None:
            return
        mx, my, state = self.box_mouse
        at = int(kind.startswith("lasso"))  # lasso: also AT the edge
        dx = (mx > self.winfo_width() - 2 * at) - (mx < self.kb_w + at)
        flat = self.time_only if kind == "move" else kind == "box" and self.box_ruler
        dy = 0 if flat else (my > self.winfo_height() - 2 * at) - (my < self.ruler_h + at)
        if not dx and not dy:
            return
        t, top = self.view_t, self.view_top
        # whole pixels, so the notes' picture can move along (roll_draw)
        self.view_t += dx * max(1, round(self.sx)) / self.sx
        self.view_top -= dy * max(1, round(3 * self.sy)) / self.sy
        self.clamp_view()
        if moving:  # mouse stays put: the box goes on to where it now points in the song
            self.box_timer = self.after(BOX_SCROLL_MS, self.box_scroll)
            self.on_drag(SimpleNamespace(x=mx, y=my, state=state))
            if kind.startswith("lasso"):  # lasso drag redraws only the loop; this also redraws the notes / grid / ruler
                self.request_redraw()
            return
        mx, my = (self.view_t - t) * self.sx, (self.view_top - top) * self.sy
        _, b, p, cx, cy, *rest = self.drag
        self.drag = ("box", b, p, cx - mx, cy + my, *rest)
        self.request_redraw()
        self.box_timer = self.after(BOX_SCROLL_MS, self.box_scroll)

    # drag kinds the view scrolls with past the edge while the Space past the keys / start is on (Settings → General,
    # user 2026-11-06)
    FOLLOW_KINDS = frozenset(("move", "handle", "resize", "skew", "stretch", "create", "segment", "arcdrag", "wall",
                              "place", "free", "rccentre", "slice", "knife"))

    # Drag kind (self.drag[0]) -> its move and let-go handlers (DRAG_KINDS, RELEASE_KINDS, RELEASE_ALONE). Kinds in no
    # table: nothing on a move, only the shared let go.
    LASSO_KINDS = ("lasso_free", "lasso_poly", "lasso_magnet", "lasso_point")
    DRAG_KINDS = {"create": "drag_create", "wall": "drag_wall", "segment": "drag_segment", "arcdrag": "drag_segment",
                  "place": "drag_place", "free": "free_drag", "slice": "drag_slice", "hzkeys": "hz_drag",
                  "move": "drag_move", "box": "drag_box", "seek": "drag_seek", "handle": "drag_handle",
                  "resize": "drag_resize", "skew": "drag_skew", "turn": "drag_turn", "stretch": "stretch_to",
                  "pan": "pan_to", "sustop": "stop_drag", "path": "path_drag", "rccentre": "centre_drag",
                  "liquify": "liquify_drag", "warp": "warp_drag", "warp_box": "warp_box_drag", "textsel": "text_drag",
                  "gliss_copies": "gliss_drag", "gliss_len": "gliss_drag", "keyhold": "key_hold_drag",
                  **dict.fromkeys(LASSO_KINDS, "drag_lasso")}
    RELEASE_KINDS = {"create": "release_create", "wall": "release_wall", "segment": "release_segment",
                     "arcdrag": "release_arcdrag", "place": "release_place", "free": "release_free",
                     "hzkeys": "hz_release", "move": "release_move", "box": "release_box", "seek": "release_seek",
                     "handle": "release_handle", "resize": "release_box_edit", "turn": "release_box_edit",
                     "skew": "release_box_edit", "stretch": "release_stretch"}
    # runs first at let go, before the notes catch up
    RELEASE_FIRST = {"resize": "release_resize_first", "handle": "release_handle_first"}
    # let go is all its own; skips on_release's shared end
    RELEASE_ALONE = {"knife": "release_knife", "slice": "release_slice", "sustop": "release_sustop",
                     "path": "release_path", "rccentre": "release_drop", "liquify": "liquify_release",
                     "warp": "warp_release", "warp_none": "release_drop", "warp_box": "warp_box_release",
                     **dict.fromkeys(LASSO_KINDS, "release_lasso")}

    def follows(self, kind):
        """True if this drag kind scrolls the view past the edge (a Space setting is on)."""
        return kind in self.FOLLOW_KINDS and bool(self.room_keys() or self.room_beats())

    def drag_lasso(self, e):
        """Lasso loop or point dragged: moves it, and the view scrolls past the edge."""
        self.lasso_drag(e)
        self.box_mouse = (e.x, e.y, e.state)
        if self.box_timer is None:
            self.box_timer = self.after_idle(self.box_scroll)

    def release_lasso(self, e):
        if self.box_timer:
            self.after_cancel(self.box_timer)
            self.box_timer = None
        self.lasso_release(e)

    def release_sustop(self, e):
        """Sustained shape's stop line let go."""
        self.stop_release(e)
        self.drag = None

    def release_path(self, e):
        """Path's B / point let go: copies along the path."""
        self.path_release(e)
        self.drag = None

    def release_drop(self, e):
        """Let go of a drag with nothing left to do."""
        self.drag = None

    def ruler_box(self):
        """Ruler dragged sideways: a Select box over every key from the press (Ctrl adds to kept boxes; Shift = whole
        ticks)."""
        app = self.app
        _, _, x, state, kept = self.drag
        own = "vel" if self.box_vel else "ruler"  # boxes kept from elsewhere go too, with what they selected
        ctrl = state & CTRL and all(box_kind(a) == own for a in kept or ())  # Ctrl works here too (user, 2026-10-22)
        self.box_more = list(kept or []) if ctrl else []
        if not ctrl:
            app.select(None)
        self.box_ruler, self.box_shift0 = True, bool(state & SHIFT)
        self.drag = ("box", self.x2t(x), 0.0, x, self.ruler_h, set(app.sels), app.sel)

    ruler_boxes = staticmethod(ruler_boxes)  # also used by the Hz window
    note_x_shift = 0.0  # added to a note's x before rounding to a pixel (overlay_roll: Domino's rule)

    def ruler_band(self, e, kept, vel=False):
        """Mouse on the ruler's black band of the kept boxes (vel: the velocity pane's own bands): a drag there moves
        them in time (user 2026-10-22)."""
        if e.y >= self.ruler_h or e.x < self.kb_w or self.sx is None:
            return False
        own = [a for a in self.ruler_boxes(kept) if box_kind(a) == "vel"] if vel else black_bands(kept)
        return any(min(self.t2x(a[0]), self.t2x(a[2])) <= e.x <= max(self.t2x(a[0]), self.t2x(a[2])) for a in own)

    def on_kept_box(self, kept, e):
        """Which side or corner of the kept Select boxes the mouse is on (boxes_side), or None; with Ctrl only the
        inside counts."""
        boxes = [a for a in kept or () if a not in self.ruler_boxes(kept)]
        if not boxes:
            return None
        side = boxes_side([self.box_rect(a) for a in boxes], e.x, e.y, 5 * self.scale)
        return None if side and side != (0, 0) and e.state & CTRL else side

    def stretch_to(self, e):
        """Kept Select box's side / corner dragged to the mouse (Shift / snap off = nearest tick; keys stay whole:
        user); the shapes it selected stretch with it."""
        app = self.app
        _, (sx, sy), area, orig, boxes = self.drag
        b0, top, b1, bottom = area
        at_b, at_p = self.event_pt(e, snap=False)
        ab, kx, ap, ky, new = b0, 1.0, bottom, 1.0, list(area)
        if sx:
            ab, edge = (b0, b1) if sx > 0 else (b1, b0)
            step = (None if e.state & SHIFT else app.snap_beats()) or 1 / app.ppq
            at_b = round(at_b / step) * step
            at_b = max(at_b, ab + step) if sx > 0 else min(at_b, ab - step)
            kx = (at_b - ab) / (edge - ab)
            new[2 if sx > 0 else 0] = at_b
        if sy:
            ap, edge = (bottom, top) if sy < 0 else (top, bottom)
            at_p = round(at_p) + (0.5 if sy < 0 else -0.5)  # sides sit between key rows: the row under the mouse
            at_p = max(at_p, ap + 1.0) if sy < 0 else min(at_p, ap - 1.0)
            ky = (at_p - ap) / (edge - ap)
            new[1 if sy < 0 else 3] = at_p
        step = self.held_step(orig)
        olds = [orig.get(j, sh) for j, sh in enumerate(app.shapes)]
        sizes = push_sizes(olds, whole_groups(olds, orig))  # pushes between shapes stretch too
        for j, sh in orig.items():
            app.shapes[j].clear()
            app.shapes[j].update(app.stretched(sh, ab, kx, ap, ky))
        keep_pushes(app.shapes, sizes, lambda v: (v[0] * kx, v[1] * ky))
        if len(boxes) > 1:  # several boxes: each one stretched the same way
            new = [(ab + (a[0] - ab) * kx, ap + (a[1] - ap) * ky, ab + (a[2] - ab) * kx, ap + (a[3] - ap) * ky)
                   for a in boxes]
        else:
            new = [tuple(new)]
        self.box_kept = (new, set(app.sels))
        if self.unmoved(step):
            return
        if self.stayed_inside(step):
            app.shape_edited()

    def holding(self):
        """True while the left button holds a shape, point, handle, box side or kept box; shortcuts wait (user)."""
        return bool(self.drag) and self.drag[0] in ("move", "handle", "resize", "skew", "turn", "stretch", "path",
                                                     "rccentre", "liquify", "warp", "warp_none", "warp_box", "gliss_copies", "gliss_len", "keyhold",
                                                     "sustop", "lasso_free", "lasso_poly", "lasso_point",
                                                     "lasso_magnet")

    @staticmethod
    def reach(shapes):
        """Shapes -> (first beat, lowest key, highest key, last beat) their lines reach, or None if nothing is drawn."""
        got = [r for r in map(cached_reach, shapes) if r is not None]
        if not got:
            return None
        return (float(min(g[0] for g in got)), float(min(g[1] for g in got)), float(max(g[2] for g in got)),
                float(max(g[3] for g in got)))

    def limits(self, shapes, top=None):
        """Beat and key limits these shapes may move within, or None if nothing is drawn. A shape already past an edge
        isn't pushed back, it just can't go further (user). Lines may go half a key past the lowest / highest key's
        middle (user: every shape must reach the bottom key)."""
        r = self.reach(shapes)
        # Space past the keys / before the start (Settings → General) moves the limits out to the room's ends
        room = self.room_keys()
        top = max(self.app.keys - 1.0 if top is None else top, self.app.keys - 1.0 + room)
        # custom shapes may lie half a key over the top key; other kinds stop just under it (on the edge they'd play the
        # key above)
        if not all(sh.get("kind") == "custom" for sh in shapes):
            top -= 1e-6
        return r and (min(-self.room_beats(), r[0]), min(-room - EDGE, r[1]), max(top + EDGE, r[2]))

    def move_room(self, sh):
        """Shape -> (beats left, keys down, keys up) it can move. Up to the 256th key even at 128 keys (user: put away
        up there, not played or saved). Its notes count: every shape reaches the lowest key (user)."""
        r, lim = self.reach([sh]), self.limits([sh], KEYS[1] - 1)
        if not r:
            return r
        left, down, up = r[0] - lim[0], r[1] - lim[1], lim[2] - r[2]
        keys = self.notes_keys(sh, r)
        if keys:
            down = max(down, keys[0])
            if keys[1] is not None:
                up = max(up, KEYS[1] - 1 - keys[1])
        return left, down, up

    def shape_nudge(self, key):
        """Arrow key moves the selected shapes a tick or a key; no modifier changes the step (user 2026-11-23). Quick
        runs make one undo step. True if taken."""
        app = self.app
        if not app.sels or self.drag or self.draft is not None or self.follow or self.holding():
            return False
        ppq = app.ppq
        db, dp = {"left": (-1.0 / ppq, 0), "right": (1.0 / ppq, 0), "up": (0, 1), "down": (0, -1)}[key]
        go = {}
        # room worked out at a run's first press, then carried along (a held key would pile up notes otherwise)
        stack, now = app.undo_stack, time.perf_counter()
        last = getattr(self, "nudged", None)
        going = bool(last and stack and stack[-1] is last[0] and now - last[1] < NUDGE_S)
        key_now = tuple(id(app.shapes[j]) for j in sorted(app.sels))
        rooms = getattr(self, "nudge_rooms", None)
        if not (going and rooms and rooms[0] == key_now):
            rooms = self.nudge_rooms = (key_now, {})
        for j in sorted(app.sels):
            if j not in rooms[1]:
                rooms[1][j] = self.move_room(self.as_made(j))
            room = rooms[1][j]
            left, down, up = room if room else (math.inf, math.inf, math.inf)
            # whole keys only; a hair under a tick of room counts as the tick (float noise left it stuck)
            if left * ppq > 1 - 1e-6:
                left = max(left, 1.0 / ppq)
            down, up = math.floor(down + 1e-9), math.floor(up + 1e-9)
            go[j] = (max(db, -left), min(max(dp, -down), up))
        if self.box_kept and any(abs(g[0] - db) > 1e-12 or g[1] != dp for g in go.values()):  # the kept box goes along:
        # all stop
            return True
        go = {j: g for j, g in go.items() if abs(g[0]) > 1e-12 or g[1]}
        if not go:
            return True
        if not going:
            app.push_undo(name=tr("pianoroll.nudge"))
        else:
            app.changed_in_step()  # unsaved again if a Save had marked the file saved
        for j, (bj, pj) in go.items():
            app.shapes[j]["pts"] = [[nudged_beat(b, bj, ppq), p + pj] for b, p in app.shapes[j]["pts"]]
            r = rooms[1].get(j)
            if r:
                rooms[1][j] = (r[0] + bj, r[1] + pj, r[2] - pj)
        if self.box_kept:
            boxes, sels = self.box_kept
            self.box_kept = ([(b0 + db, top, b1 + db, bottom) if top >= RULER_TOP - 0.5 else
                              (b0 + db, top + dp, b1 + db, bottom + dp) for b0, top, b1, bottom in boxes], sels)
        self.nudged = (stack[-1] if stack else None, now)
        # slow notes wait until the presses pause; quick shapes are made at once
        if not app.scrubbing:
            app.scrubbing = "nudge"
        app.shape_edited(moving=True)  # big shapes' old notes slide along as a picture meanwhile
        if app.scrubbing == "nudge" and app._late_notes and app.notes_late:  # the pause is ours, not a mouse rest
            app.after_cancel(app._late_notes)
            app._late_notes = None
        if getattr(self, "nudge_job", None):
            self.after_cancel(self.nudge_job)
        self.nudge_job = self.after(NUDGE_REST_MS, self.nudge_rest)
        return True

    def nudge_rest(self):
        """Nudge timer ran out: make the notes the arrow presses left for later."""
        self.nudge_job = None
        if self.app.scrubbing == "nudge":
            self.app.scrubbing = False
            self.app.catch_up_notes()

    def as_made(self, j):
        """Shape j, or the original it copies when only its paste id differs (same notes, already made)."""
        sh = self.app.shapes[j]
        k = self.copy_src.get(j) if self.copy_src else None
        if k is not None and "paste" in sh:
            o = self.app.shapes[k]
            if "paste" in o and dict(sh, paste=o["paste"]) == o:
                return o
        return sh

    def note_edges(self, idx):
        """Shapes idx -> (first note start, last note end) in beats, or None when no notes."""
        app = self.app
        got = [(notes[:, 0].min(), notes[:, 1].max()) for notes in (app.notes_of(self.as_made(j)) for j in idx)
               if len(notes)]
        if not got:
            return None
        return float(min(a for a, _ in got)) / app.ppq, float(max(b for _, b in got)) / app.ppq

    def sticky_move(self, edges, raw):
        """Raw beats -> (steps, fix, side): the move snapped so a note edge lands on the grid (user: the notes snap, not
        the box); (0, 0, None) = no snap."""
        best, got, sb = abs(raw), (0.0, 0.0, None), self.app.snap_beats()
        if not sb or not edges:
            return got
        for side in (0, 1):  # start side wins a tie
            fix = self.edge_fix(edges, side)
            steps = round((raw - fix) / sb) * sb
            if abs(steps + fix - raw) < best - 1e-12:
                best, got = abs(steps + fix - raw), (steps, fix, side)
        return got

    def box_step(self, db, dp, e, idx):
        """Drag move (db, dp) -> the box's move: its left side snapped to the grid, kept inside beat 0 and the keys'
        ends (user: like Domino)."""
        left = min(min(b0, b1) for b0, _, b1, _ in self.box_moving)
        rooms = [self.room[j] for j in idx if self.room.get(j)]
        back = min([left + self.room_beats()] + [r[0] for r in rooms])  # how far left it can all go
        down, up = min([r[1] for r in rooms], default=math.inf), min([r[2] for r in rooms], default=math.inf)
        sb = self.app.snap_beats()
        if sb and not e.state & SHIFT:
            raw = self.event_pt(e, snap=False, above=True)[0] - self.press_beat
            db = round((left + raw) / sb) * sb - left
            if db < -back - 1e-9:  # no reachable grid line: stays put
                db = min(0.0, math.ceil((left - back) / sb - 1e-9) * sb - left)
            down, up = (math.floor(v + 1e-9) if v < math.inf else v for v in (down, up))
        else:
            db = max(db, -back)
        return db, min(max(dp, -down), up)

    def edge_fix(self, edges, side):
        """Beats from edges[side] to its nearest grid line; 0 when nothing to snap."""
        sb = self.app.snap_beats()
        return round(edges[side] / sb) * sb - edges[side] if sb and edges and side is not None else 0.0

    def grid_soon(self, sh, make, x):
        """Resize snap whose notes are slow: worked out in a background thread, put on sh when found if sh is still
        where it was let go; False = done the old way."""
        app, sb = self.app, self.app.snap_beats()
        if not sb or sh.get("hz") or make(x + sb) == make(x) or not app.count_later_ok():
            return False
        key = (None, app.ppq, app.keys)
        job = app.thread_job(key, x=None)
        notes_tracks = app.thread_maker(job, key)
        base, at_let_go = copy.deepcopy(sh), copy.deepcopy(sh["pts"])
        lim = self.limit or self.limits([sh])  # the snap never goes past an edge
        ppq = app.ppq

        def work():
            try:
                job["x"] = grid_x(base, make, x, sb, ppq, lambda s: notes_tracks(s)[0])
            except Exception:  # Stopped or out of memory: left where it was let go
                job["x"] = None
            job["done"] = True

        def settle(now):
            """Put the snap on sh if still right. now: a click waits, so its notes are made at once."""
            if self.grid_job is not job:
                return
            self.grid_job = app._grid_finish = None
            ok = (job["x"] is not None and not self.drag and any(s is sh for s in app.shapes)
                  and sh["pts"] == at_let_go)
            if ok:
                sh["pts"] = make(job["x"])
                r = self.reach([sh])
                if r and lim and not (r[0] >= lim[0] - 1e-9 and r[1] >= lim[1] - 1e-9 and r[2] <= lim[2] + 1e-9):
                    sh["pts"], ok = at_let_go, False  # would pass an edge: stays put
            if ok:
                keep = shape_key(sh)  # keep only the snapped place's notes: the tries would fill memory
                job["own"] = {k: v for k, v in job["own"].items() if k[0] == keep}
                app.keep_job_notes(job)
                app.sync_points()
            if not now:
                app.shapes_changed()  # otherwise the usual after-edit update

        def check():
            if not job["done"]:
                self.after(15, check)
                return
            settle(False)

        def finish():  # Called when a click or a notes read needs the result now: waits for the thread.
            job["thread"].join()
            settle(True)
        job["thread"] = threading.Thread(target=work, daemon=True, name="notes")
        self.grid_job, app._grid_finish = job, finish
        if not app._bg_notes:  # shows the "Making notes" box, as after an edit
            app._bg_since = time.perf_counter()
            self.after(160, self.request_redraw)
        app.notes_late = app._bg_notes = True  # clicks and reads wait for it (notes_wait)
        from window import notes_wait
        app._bg_serial = notes_wait.last_event  # other let-go bindings don't wait for it
        job["thread"].start()
        self.after(15, check)
        return True

    def notes_onto_grid(self, sh, make, x, late=True):
        """Resize: set sh's points at beat x so a note edge lands on the grid (user: the notes snap, not the box); slow
        ones wait for let go (grid_later) unless late is False."""
        app, sb = self.app, self.app.snap_beats()
        if not sb or sh.get("hz") or make(x + sb) == make(x):  # nothing to snap, or the move changes nothing
            return
        right = None

        def edge(at):
            nonlocal right
            sh["pts"] = make(at)
            # nested steps lie inside the fill: same first start and last end, far quicker
            notes = app.notes_of({k: v for k, v in sh.items() if k != "nested"} if sh.get("nested") else sh)
            if not len(notes):
                return None
            first, last = float(notes[:, 0].min()) / app.ppq, float(notes[:, 1].max()) / app.ppq
            if right is None:
                right = at >= (first + last) / 2
            return last if right else first
        # the notes wait for the mouse to rest, or were slow earlier in this drag
        if late and (app.notes_late or self.grid_slow):
            self.grid_later = (make, x)
            return
        started = time.perf_counter()
        got = edge(x)  # the notes shown next anyway; notes_of remembers them
        if got is None:
            return
        if late and time.perf_counter() - started > 0.03:  # slow: up to 5 more per move would crawl
            self.grid_slow = True  # every later step too: nested fills took 0.8 s each
            self.grid_later = (make, x)
            return
        self.grid_later = None
        goal, near = round(got / sb) * sb, 0.5 / app.ppq
        best, tried, spare = (abs(got - goal), x), (x, got), []
        for _ in range(4):  # secant steps: the edge follows the side about one to one, in whole ticks
            if best[0] < near:
                break
            px, pe = tried
            nx = x + goal - got if px == x or abs(got - pe) < 1e-12 else x - (got - goal) * (x - px) / (got - pe)
            tried, x = (x, got), nx
            got = edge(x)
            spare.append(shape_key(sh))
            if got is None:
                break
            if abs(got - goal) < best[0] - 1e-12:  # only a clearly closer spot counts
                best = (abs(got - goal), x)  # user: the box stays on the mouse's grid line
        sh["pts"] = make(best[1])
        keep = shape_key(sh)
        for key in spare:  # the tries' notes are dropped: they filled memory on a long drag
            if key != keep:
                app._notes_cache.pop((key, app.ppq, app.keys), None)

    def notes_keys(self, sh, r):
        """Shape sh with reach r -> (lowest key, highest key or None), as if nothing was cut at the bottom; None = no
        notes."""
        app = self.app
        lift = max(0, math.ceil(-EDGE - r[1]))
        notes = app.notes_of(dict(sh, pts=[[b, p + lift] for b, p in sh["pts"]]) if lift else sh)
        if not len(notes):
            return None
        keys = notes[:, 2]
        # highest key only when nothing can be cut at the top
        high = int(keys.max()) - lift if app.keys == KEYS[1] and r[2] + lift < KEYS[1] - 1 + EDGE else None
        return int(keys.min()) - lift, high

    def in_room(self, db, dp, e, room, fix=0.0):
        """Move (db, dp) cut to room (left, down, up), in grid steps / keys unless Shift; fix = the move's
        first_note_fix (user: a shape stopped at beat 0 keeps its earliest note on the grid)."""
        if not room:
            return db, dp
        left, down, up = room
        sb = self.app.snap_beats()
        if sb and not e.state & SHIFT:
            left = -(math.ceil((-left - fix) / sb - 1e-9) * sb + fix)
            down, up = math.floor(down + 1e-9), math.floor(up + 1e-9)
        return max(db, -left), min(max(dp, -down), up)

    def held_step(self, idx):
        """Before a drag step: the shapes' copies, drag state and kept box, to take the step back (stayed_inside). Sets
        the limits on the first step."""
        before = {j: copy.deepcopy(self.app.shapes[j]) for j in idx}
        if self.limit is None:
            self.limit = self.limits(before.values())
        return before, self.drag, self.box_kept

    def unmoved(self, step):
        """True if a drag step (held_step) changed no shape: nothing to make or repaint (user: dragging went choppy)."""
        before, drag, kept = step
        if self.drag != drag or self.box_kept != kept:
            return False
        try:
            return all(self.app.shapes[j] == sh for j, sh in before.items())
        except ValueError:  # a NumPy array inside makes == ambiguous
            return False

    def stayed_inside(self, step):
        """After a drag step (held_step): True if shapes stay inside the limits; else the step is undone (user: the
        shape stops at the piano roll's edge)."""
        before, drag, kept = step
        r, lim = self.reach([self.app.shapes[j] for j in before]), self.limit
        if not r or not lim or r[0] >= lim[0] - 1e-9 and r[1] >= lim[1] - 1e-9 and r[2] <= lim[2] + 1e-9:
            return True
        for j, sh in before.items():
            self.app.shapes[j].clear()
            self.app.shapes[j].update(sh)
        self.drag, self.box_kept = drag, kept
        return False

    @staticmethod
    def push_in(r, lim):
        """Reach r -> (beats, keys) that bring it back inside lim (user: rubberband back); too tall: the bottom goes
        inside."""
        if not r or not lim:
            return 0.0, 0.0
        db = max(0.0, lim[0] - r[0])
        dp = lim[1] - r[1] if r[1] < lim[1] else lim[2] - r[2] if r[2] > lim[2] else 0.0
        return db, dp

    def kept_box(self):
        """Kept Select boxes while the selection is still what they selected; else None (and they're dropped)."""
        if self.box_kept and self.box_kept[1] == self.app.sels:
            return self.box_kept[0]
        self.box_kept = None
        return None

    def move_kept_box(self, fn, turned=False):
        """Shapes in the kept boxes were turned / flipped: move the boxes by fn(beat, key); turned = a ruler band
        follows the shapes' time."""
        kept = self.kept_box()
        if not kept:
            return
        new = []
        for b0, top, b1, bottom in kept:
            band = top >= RULER_TOP - 0.5  # a ruler band: its time goes along, its rows stay
            reach = self.reach([self.app.shapes[j] for j in self.app.sels]) if band and turned else None
            if reach:
                step = self.app.snap_beats() or 1 / self.app.ppq
                new.append((max(0.0, math.floor(reach[0] / step + 1e-9) * step), top,
                            max(math.ceil(reach[3] / step - 1e-9) * step, step), -0.5))
                continue
            pts = [fn(b, p) for b in (b0, b1) for p in ((self.app.keys - 0.5, -0.5) if band else (top, bottom))]
            bs, ps = [b for b, _ in pts], [p for _, p in pts]
            new.append((min(bs), top, max(bs), -0.5) if band else
                       (min(bs), math.ceil(max(ps) - 0.5 - 1e-9) + 0.5, max(bs), math.floor(min(ps) + 0.5 + 1e-9) - 0.5))
        self.box_kept = (new, set(self.app.sels))

    def room_keys(self):
        """Keys the view may go past the top and bottom (Settings: space past the keys, in keyboard heights; 0 =
        off)."""
        return getattr(getattr(self.app, "space_keys", None), "get", lambda: 0)() * self.app.keys

    def room_beats(self):
        """Beats the view may go before beat 0 (Settings: space before the start, in bars of the first bar's beats)."""
        bars = getattr(getattr(self.app, "space_bars", None), "get", lambda: 0)()
        return bars * self.app.beats if bars else 0.0

    def room_edges(self):
        """-> (earliest beat, lowest key, highest key) a point may sit on, within the room."""
        room = self.room_keys()
        return -self.room_beats(), -room, self.app.keys - 1 + room

    def space_changed(self):
        """A Space setting changed: refresh the notes (SPACE_KEYS flag) and the view."""
        on = bool(self.room_keys())
        if engine_space_keys[0] != on:
            engine_space_keys[0] = on
            self.app._notes_cache.clear()
            self.app.shapes_changed()
        elif hasattr(self.app, "offrange_changed"):  # "Keep notes made there" needs the space, so it follows too
            self.app.offrange_changed()
        self.clamp_view()
        self.request_redraw()

    def clamp_view(self):
        """Keep the view on the keys and after beat 0, past them only as far as Space allows; zoomed out, pinned to the
        top with empty space below (on purpose, like Domino)."""
        if self.sy is None:
            return
        room = self.room_keys()
        rows, top = (self.winfo_height() - self.ruler_h) / self.sy, self.app.keys - 0.5 + room
        low = rows - 0.5 - room  # the lowest place the view's bottom may show
        self.view_top = top if low >= top else min(top, max(low, self.view_top))
        least = -self.room_beats()
        self.view_t = max(least, self.view_t)
        if self.sx and self.cols_on():  # Even tick columns: tick 0 sits on its place inside a pixel (col_phase)
            d = col_shift(self.sx, self.app.ppq, self.kb_w - self.view_t * self.sx)
            if abs(d) > 1e-7:  # a whole-pixel move is left alone: the picture slides
                self.view_t += d / self.sx
                if self.view_t < least - 1e-9:
                    self.view_t -= 1.0 / self.sx * math.floor((self.view_t - least) * self.sx)

    def fit_view(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 50:
            return
        bs = [b for sh in self.app.shapes for b, _ in cached_path(sh)]
        notes = self.app.rendered
        if len(notes):  # notes too: pages / gates can sit far past the drawings (user)
            bs += [notes[:, 0].min() / self.app.ppq, notes[:, 1].max() / self.app.ppq]
        lm = self.app.loaded
        if lm is not None and lm.notes:  # a loaded MIDI's first and last notes too
            from notes.loaded_shown import shown_end, shown_first  # as shown (Change visual time signature)
            bs += [shown_first(self.app) / lm.ppq, shown_end(self.app) / lm.ppq]
        lo, hi = (float(min(bs)), float(max(bs))) if bs else (0, 4 * self.app.beats)
        span = max(hi - lo, 1)
        self.sx = self.even_sx((w - self.kb_w) / (span * 1.06), fit=True)
        self.view_t = max(0.0, lo - span * 0.03)
        self.sy = (h - self.ruler_h) / self.app.keys
        if even_rows(self.app):  # biggest whole row height that fits every key; the rest is left at the bottom
            self.sy = whole_fit(h - self.ruler_h, self.app.keys, 60 * self.scale)
        self.view_top = self.app.keys - 0.5
        self.clamp_view()
        self.request_redraw()

    def cols_on(self) -> bool:
        """Even tick columns is on here (never on Draw on Domino's overlay)."""
        return even_cols(self.app) and not self.companion_overlay()

    def even_sx(self, sx, old=None, fit=False):
        """sx -> the zoom used: whole ticks per pixel (or pixels per tick) with Even tick columns on (old: zoom before a
        step; fit: biggest not over sx)."""
        sx = min(MAX_SX, max(MIN_SX, sx))
        if not self.cols_on():
            return sx
        return whole_ticks(sx, self.app.ppq, old, fit)

    def cols_changed(self):
        """Even tick columns toggled: snap the time zoom, keeping the middle beat."""
        if self.sx is None or not self.cols_on():
            return
        x = (self.kb_w + self.winfo_width()) / 2
        b = self.x2t(x)
        self.sx = self.even_sx(self.sx)
        self.view_t = b - (x - self.kb_w) / self.sx
        self.clamp_view()
        self.request_redraw()

    def even_sy(self, sy, old=None):
        """sy -> the row height used: whole pixels with Even key rows on (old: height before a step)."""
        if not even_rows(self.app) or self.companion_overlay():
            return sy
        return whole_row(sy, 60 * self.scale, old, self.winfo_height() - self.ruler_h, self.app.keys)

    def companion_overlay(self) -> bool:
        """True for Draw on Domino's overlay, whose rows are never snapped."""
        return False

    def rows_changed(self):
        """Even key rows toggled: snap the row height, keeping the middle key."""
        if self.sy is None or not even_rows(self.app) or self.companion_overlay():
            return
        y = (self.ruler_h + self.winfo_height()) / 2
        p = self.y2p(y)
        self.sy = self.even_sy(self.sy)
        self.view_top = p + (y - self.ruler_h) / self.sy
        self.clamp_view()
        self.request_redraw()

    def view_state(self):
        if self.sx is None:
            return self._saved_view
        return {"t": self.view_t, "top": self.view_top, "sx": self.sx / self.scale, "sy": self.sy / self.scale}

    def set_view(self, v):
        """Saved view {t, top, sx, sy} -> applied now or at the first size; bad values fit the view."""
        try:
            v = {k: float(v[k]) for k in ("t", "top", "sx", "sy")}
            if not all(map(math.isfinite, v.values())):
                v = None
        except (TypeError, KeyError, ValueError):
            v = None
        self._saved_view = v
        if self.sx is not None:
            self.apply_saved_view() if v else self.fit_view()

    def apply_saved_view(self):
        v, self._saved_view = self._saved_view, None
        self.sx = self.even_sx(v["sx"] * self.scale)
        self.sy = self.even_sy(min(60 * self.scale, max(self.least_sy(), v["sy"] * self.scale)))
        self.view_t, self.view_top = v["t"], v["top"]
        self.clamp_view()
        self.request_redraw()

    def on_configure(self, _):
        if self.sx is None and self.winfo_width() >= 50 and self._saved_view:
            self.apply_saved_view()
        elif self.sx is None:
            self.fit_view()
        elif not sizing.live(self.app, self.resized, self.resized_held):  # window edge dragged: see window/sizing.py
            self.clamp_view()
            self.request_redraw()

    def resized(self):
        self.clamp_view()
        self.redraw()

    def resized_held(self):
        """Window resize step: redraw without the notes, which are painted once the mouse rests."""
        self._size_hold = True
        try:
            self.resized()
        finally:
            self._size_hold = False

    # ------------------------------------------------------------ scrollbars and zoom buttons (zoombar.py)

    def end_beat(self):
        """Scrollbar end in beats: 8 bars after the last note (user's choice)."""
        notes = self.app.rendered
        if self._end_of is not notes:
            self._end_of, self._end = notes, (float(notes[:, 1].max()) if len(notes) else 0.0)
        lm = getattr(self.app, "loaded", None)  # a loaded MIDI's notes count too
        from notes.loaded_shown import shown_end
        end = max(self._end, float(shown_end(self.app)) if lm is not None and lm.notes else 0.0)
        return end / self.app.ppq + 8 * self.app.beats

    def bar_view(self, across):
        """(start, end, total, first) of the view across (beats) or down (keys); total grows past the end; first = how
        far before the start, else 0 (user 2026-11-06: a thumb dragged to the end fills the bar with every key row)."""
        if self.sx is None:
            return None
        if across:
            a, span = self.view_t, max(1, self.winfo_width() - self.kb_w) / self.sx
            return a, a + span, max(self.end_beat(), a + span), min(0.0, a)
        a, span = self.app.keys - 0.5 - self.view_top, max(1, self.winfo_height() - self.ruler_h) / self.sy
        return a, a + span, max(self.app.keys, a + span), min(0.0, a)

    def bar_stops(self, across):
        """Points where a dragged scrollbar end catches (beat 0 / the keys' ends); None = Space off."""
        if across:
            return [0.0] if self.room_beats() else None
        return [0.0, float(self.app.keys)] if self.room_keys() else None

    def bar_move(self, across, a):
        """Scrollbar dragged to a: move the view, in whole pixels."""
        if across:
            self.view_t = (self.view_t + round((a - self.view_t) * self.sx) / self.sx if a > 0 or self.room_beats()
                           else 0.0)
        elif a > 0 or self.room_keys():
            self.view_top += round((self.app.keys - 0.5 - a - self.view_top) * self.sy) / self.sy
        else:
            self.view_top = self.app.keys - 0.5
        self.clamp_view()
        self.request_redraw()

    def bar_limits(self, across):
        """(shortest, longest) span a dragged scrollbar end may ask for: the zoom's limits."""
        if across:
            px = max(1, self.winfo_width() - self.kb_w)
            return px / self.even_sx(MAX_SX), px / self.even_sx(MIN_SX)
        px = max(1, self.winfo_height() - self.ruler_h)
        return px / (60 * self.scale), px / self.least_sy()

    def bar_zoom(self, across, a, b, which):
        """A scrollbar end dragged (which = start / end) to show a..b, the other end stays; zoom snaps at once with the
        even options on (user 2026-11-28: the bar follows the mouse, catches up at the let go)."""
        if across:
            px = max(1, self.winfo_width() - self.kb_w)
            self.sx = self.even_sx(px / (b - a))
            self.view_t = a if which == "end" else b - px / self.sx
        else:
            px = max(1, self.winfo_height() - self.ruler_h)
            self.sy = self.even_sy(min(60 * self.scale, max(self.least_sy(), px / (b - a))))
            self.view_top = self.app.keys - 0.5 - (a if which == "end" else b - px / self.sy)
        self.clamp_view()
        self.request_redraw()

    def least_sy(self):
        """Smallest key row: 1 px, or less when that's what fits every key."""
        return min(1.0, (self.winfo_height() - self.ruler_h) / self.app.keys)

    def zoom_x(self, f, x):
        """Zoom time by f; the beat at canvas x stays where it is."""
        b = self.x2t(x)
        self.sx = self.even_sx(self.sx * f, self.sx)
        self.view_t = b - (x - self.kb_w) / self.sx

    def zoom_y(self, f, y):
        """Zoom the keys by f; the key at canvas y stays where it is."""
        p = self.y2p(y)
        self.sy = self.even_sy(min(60 * self.scale, max(self.least_sy(), self.sy * f)), self.sy)
        self.view_top = p + (y - self.ruler_h) / self.sy

    def zoom_step(self, across, f):
        """The + and - buttons: zoom around the middle of the view."""
        if self.sx is None:
            return
        if across:
            self.zoom_x(f, (self.kb_w + self.winfo_width()) / 2)
        else:
            f = key_button_f(self.sy, f, even_rows(self.app) and not self.companion_overlay())
            self.zoom_y(f, (self.ruler_h + self.winfo_height()) / 2)
        self.clamp_view()
        self.request_redraw()

    # ------------------------------------------------------------ hit testing

    def handles(self, sh):
        """Shape sh -> handles (beat, pitch, point index, draggable with any tool)."""
        pts = sh["pts"]
        if pen_shape(sh):  # curves and bent glissando runs
            return self.curve_handles(sh)
        if sh["kind"] == "custom":  # custom shapes: their box has its own corners (custom_hit); a picked curve stroke
        # uses its handles
            return self.stroke_handles(sh)
        if sh["kind"] == "free" or len(pts) > 300:
            return []
        out = [(b, p, i, sh["kind"] == "arc" and i == 1) for i, (b, p) in enumerate(pts)]  # an arc's middle point: any
        # tool may drag it
        if sh["kind"] == "funnel":  # funnel: curve starts, anchors and handles (funnel_handles)
            out += [(b, p, hid, True) for b, p, hid in funnel_handles(sh)]
            knives = piece_knives(sh)  # a piece: only the handles on its side
            if knives:
                out = [hd for hd in out if on_side(knives, hd[0], hd[1])]
        elif sh.get("cut"):  # a cut piece: same side rule (sliced.snap_piece)
            knives = piece_knives(sh)
            if knives:
                out = [hd for hd in out if on_side(knives, hd[0], hd[1])]
        return out

    def point_shape(self):
        """The one selected shape, whose points / box show and can be dragged; none with several selected (user
        2026-10-02: the last drawn one's points showed)."""
        return self.app.selected() if len(self.app.sels) == 1 else None

    def hit_handle(self, x, y, any_handle):
        sh = self.point_shape()
        if not sh:
            return None
        near = max(9, 10 * self.scale)
        for b, p, i, free in reversed(self.handles(sh)):
            if (free or any_handle) and abs(self.t2x(b) - x) <= near and abs(self.p2y(p) - y) <= near:
                return i
        return None

    def shape_at(self, x, y, prefer_selected=True):
        """The shape a click at x, y is for, or None: a selected one under the mouse first, then masks (user: they lie
        over the shapes they cover), then lines, then insides / notes; top first in each group."""
        self.by_area = False  # set when found by a mask's area only: a drag there draws a Select box
        sels = sorted(self.app.sels, reverse=True) if prefer_selected else []
        mark = self.above_mark_at(x, y)
        if mark is not None:
            return mark
        masks = self.masks_top_first()
        for among in ([sels] if sels else []) + ([masks] if masks else []) + [None]:
            # For shapes that are neither selected nor masks: only those whose reach (near_shapes) holds the mouse can
            # be hit.
            i = self.hit_shape(x, y, self.near_shapes(x, y) if among is None else among)
            if i is None:
                i = self.note_owner(x, y, among)
            if i is None and among is masks:  # anywhere the pattern shows through it (user)
                i = self.mask_area_at(x, y, masks)
                self.by_area = i is not None
            if i is not None:
                return i
        return None

    def menu_shape(self, x, y):
        """The shape a right-click at x, y opens the menu of: as a click, but a mask there beats the selected shape
        unless the click is on that one's line (user: the background selected blocked Apply mask)."""
        i = self.shape_at(x, y)
        if i is not None and i in self.app.sels and not self.hit_shape(x, y, [i], lines_only=True):
            m = self.mask_at(x, y)
            if m is not None:
                return m
        return i

    def masks_top_first(self):
        hidden = self.app.hidden_shapes - self.app.sels  # not on tracks the track list hides
        return [i for i in range(len(self.app.shapes) - 1, -1, -1) if is_mask(self.app.shapes[i]) and i not in hidden]

    def mask_at(self, x, y):
        """The mask on top whose line, own notes or area is at x, y, or None."""
        masks = self.masks_top_first()
        if not masks:
            return None
        i = self.hit_shape(x, y, masks)
        if i is None:
            i = self.note_owner(x, y, masks)
        return self.mask_area_at(x, y, masks) if i is None else i

    def shapes_at(self, x, y):
        """Every shape under x, y in click order (user: a click on the selected one without dragging picks the next):
        masks first, then lines, then insides / notes."""
        masks = self.masks_top_first()
        out = [i for i in masks if self.hit_shape(x, y, [i]) is not None or self.note_owner(x, y, [i]) is not None
               or self.mask_area_at(x, y, [i]) is not None]
        rest = [i for i in range(len(self.app.shapes) - 1, -1, -1) if i not in masks]
        near = set(self.near_shapes(x, y))  # only these can have the mouse on a line or inside
        lines = [i for i in rest if i in near and self.hit_shape(x, y, [i]) is not None]
        owners = self.note_owners(x, y)
        return out + lines + [i for i in rest if i not in lines and i in owners]

    def near_shapes(self, x, y):
        """Shape numbers, top first, whose line reach (PICK px wider) holds x, y. Reaches are rebuilt when
        app.shapes_gen changes."""
        app = self.app
        key = (app.shapes_gen, len(app.shapes))
        if getattr(self, "_reach_key", None) != key:
            boxes = np.full((len(app.shapes), 4), np.nan)
            for i, sh in enumerate(app.shapes):
                pts = [np.asarray(s, float).reshape(-1, 2) for s in self.pick_strokes(sh) if len(s)]
                if pts:
                    a = np.concatenate(pts)
                    boxes[i] = a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max()
            self._reach, self._reach_key = boxes, key
        r, b, p = self._reach, self.x2t(x), self.y2p(y)
        mb, mk = (PICK + 1) / self.sx, (PICK + 1) / self.sy
        ok = (r[:, 0] - mb <= b) & (b <= r[:, 2] + mb) & (r[:, 1] - mk <= p) & (p <= r[:, 3] + mk)
        return np.flatnonzero(ok)[::-1].tolist()

    def next_at(self, x, y, i):
        """The shape after i under x, y (shapes_at, round again to the first), or None when i is the only one."""
        got = self.shapes_at(x, y)
        if i not in got or len(got) < 2:
            return None
        return got[(got.index(i) + 1) % len(got)]

    def mask_area_at(self, x, y, masks):
        """The first of masks whose area (where the pattern shows, its own notes too; Invert: the hole) is at x, y."""
        app = self.app
        t, k = int(math.floor(self.x2t(x) * app.ppq)), math.floor(self.y2p(y) + 0.5)
        if not 0 <= k < app.keys:
            return None
        code = k * ROW + t + OFF
        for i in masks:
            a, b = mask_area(app.shapes[i], app.ppq, app.keys, app.notes_of)[2:]
            j = int(np.searchsorted(a, code, "right")) - 1
            if j >= 0 and code < b[j]:
                return i
        return None

    def above_marks(self):
        """[(shape number, x)] for shapes above the highest key (128 keys: up to 255, user)."""
        return [(i, x) for i, x, _, way in self.edge_marks() if way == "up"]

    def edge_marks(self):
        """[(shape number, x, y, way)] for shapes wholly past where the view can go (keys / beat 0 plus the Space
        settings' room); way is up, down or left; the arrow sits mid-shape (user 2026-11-06: the old up arrows' way)."""
        room, back = self.room_keys(), self.room_beats()
        top, bottom, w, h = self.app.keys - 0.5 + room, -0.5 - room, self.winfo_width(), self.winfo_height()
        s = self.scale
        out = []
        hidden = self.app.hidden_shapes
        for i, sh in enumerate(self.app.shapes):
            # most shapes are inside: told apart first from the cached reach
            r = cached_reach(sh)
            if r is None or (r[1] < top and r[2] > bottom and not r[3] <= -back) or i in hidden:
                continue
            r = tuple(map(float, r))
            if r[3] <= -back and r[3] < 0:
                y = min(max(self.p2y((r[1] + r[2]) / 2), self.ruler_h + 8 * s), h - 8 * s)
                out.append((i, self.kb_w + 3 * s, y, "left"))
                continue
            x = self.t2x((r[0] + r[3]) / 2)
            if not self.kb_w <= x <= w:
                continue
            if r[1] >= top:
                out.append((i, x, self.ruler_h + 3 * s, "up"))
            elif r[2] <= bottom:
                out.append((i, x, h - 3 * s, "down"))
        return out

    def above_mark_at(self, x, y):
        """The shape whose arrow (edge_marks) is at x, y, the one on top first; None."""
        s = self.scale
        for i, mx, my, way in reversed(self.edge_marks()):
            if way == "up":
                hit = y <= self.ruler_h + 16 * s and abs(mx - x) <= 8 * s
            elif way == "down":
                hit = y >= my - 13 * s and abs(mx - x) <= 8 * s
            else:
                hit = x <= mx + 13 * s and abs(my - y) <= 8 * s
            if hit:
                return i
        return None

    @staticmethod
    def pick_strokes(sh):
        """The lines a shape can be picked by: its own, the faint dashed line as drawn (under tumours / a formula)
        and a funnel's curves."""
        strokes = cached_strokes(sh)
        if sh.get("pattern") or sh.get("shape") or any(tm["on"] for tm in all_tumours(sh)):
            strokes = strokes + cached_strokes(dict(sh, tumour=None, tumours=None, pattern=None, shape=None))
        if sh["kind"] == "funnel":
            knives = piece_knives(sh)  # a piece: its side only
            strokes = strokes + (clip_strokes(funnel_origins(sh), knives) if knives else funnel_origins(sh))
        elif sh["kind"] == "custom":  # a custom shape's strokes, under a formula
            strokes = strokes + [p for _, p in PianoRoll.origin_strokes(sh)]
        return strokes

    def shapes_in_box(self, x0, y0, x1, y1, among=None, own=None):
        """Shape numbers a box (x0 < x1, y0 < y1) touches by a line or shown note; edge touches don't count (user: a
        shape ending on the grid line where the box starts isn't picked). among: only these. own = (shape, its notes),
        used instead (just-drawn: big songs show notes later)."""
        found = set()
        e = 1e-6  # shrinks the box by e: a line ending exactly on its edge stays out
        for i, sh in enumerate(self.app.shapes):
            if among is not None and i not in among or i in self.app.hidden_shapes:
                continue
            for stroke in self.pick_strokes(sh):
                pts = np.asarray(stroke, float).reshape(-1, 2)
                if line_touches_box(self.t2x(pts[:, 0]), self.p2y(pts[:, 1]), x0 + e, y0 + e, x1 - e, y1 - e):
                    found.add(i)
                    break
        if self.app.show_notes.get() and (len(self.app.rendered) or own or len(getattr(self.app, "off_drawn", ()))):
            ppq = self.app.ppq
            t0, t1 = self.x2t(x0) * ppq, self.x2t(x1) * ppq
            if own:
                mine = np.asarray(own[1], float).reshape(len(own[1]), -1)[:, :3]  # columns: start, end, key, then the
                # shape number
                ns = np.column_stack([mine, np.zeros((len(mine), 2)), np.full(len(mine), own[0])])
            else:
                ns = self.with_kept(self.visible_notes(t0, t1), t0, t1)
            # keys whose row's middle is in the box
            k0, k1 = math.ceil(self.y2p(y1) - e), math.floor(self.y2p(y0) + e)
            ns = ns[(ns[:, 2] >= k0) & (ns[:, 2] <= k1) & (ns[:, 0] < t1 - e) & (ns[:, 1] > t0 + e)]
            found.update(int(v) for v in np.unique(ns[:, 5]) if 0 <= v < len(self.app.shapes)
                         and (among is None or int(v) in among))
        return found

    def hit_shape(self, x, y, among=None, lines_only=False):
        """The top shape whose line is near x, y, else whose inside holds it. among: only these shape numbers.
        lines_only: no insides."""
        order = range(len(self.app.shapes) - 1, -1, -1) if among is None else among
        hidden = self.app.hidden_shapes - self.app.sels  # shapes on hidden tracks are never picked, unless selected
        if hidden:
            order = [i for i in order if i not in hidden]
        for i in order:
            for stroke in self.pick_strokes(self.app.shapes[i]):  # each stroke checked as one array (a formula line has
            # thousands of pieces)
                pts = np.asarray(stroke, float).reshape(-1, 2)
                px, py = self.t2x(pts[:, 0]), self.p2y(pts[:, 1])
                if len(pts) == 1 and math.hypot(px[0] - x, py[0] - y) < PICK:
                    return i
                ax, ay, dx, dy = px[:-1], py[:-1], np.diff(px), np.diff(py)
                ll = dx * dx + dy * dy
                u = np.clip(((x - ax) * dx + (y - ay) * dy) / np.where(ll == 0, 1, ll), 0, 1)
                if (np.hypot(x - ax - u * dx, y - ay - u * dy) < PICK).any():
                    return i
        for i in () if lines_only else order:
            sh = self.app.shapes[i]
            if "notes" in sh and self.inside_strokes(cached_strokes(sh), self.x2t(x), self.y2p(y)):
                if not self.big_on_screen(sh):
                    return i  # small pasted notes: anywhere in their box
                if self.note_owner(x, y, among=[i]) == i:
                    return i  # big shapes: only on / near its notes; gaps are empty (user 2026-10-22)
            if sh["kind"] == "custom" and sh["fill"] in ("fill", "spam"):
                b, p = self.x2t(x), self.y2p(y)
                test = fill_test(sh)
                if (test([b], [p])[0] if test else
                        self.inside_strokes(cached_strokes(sh) if sh.get("text") else fill_plan(sh)["polys"], b, p)):
                    return i
            if sh["kind"] == "funnel" and funnel_contains(sh, self.x2t(x), self.y2p(y)) and on_side(
                    piece_knives(sh) or [], self.x2t(x), self.y2p(y)):
                return i
        return None

    def big_on_screen(self, sh):
        """True if the shape's box is over half the view wide or tall (user 2026-10-22: a click in a big paste's gaps
        couldn't deselect or place the play line)."""
        pts = np.concatenate([np.asarray(s, float).reshape(-1, 2) for s in cached_strokes(sh)])
        w = abs(self.t2x(pts[:, 0].max()) - self.t2x(pts[:, 0].min()))
        h = abs(self.p2y(pts[:, 1].max()) - self.p2y(pts[:, 1].min()))
        return w > (self.winfo_width() - self.kb_w) / 2 or h > (self.winfo_height() - self.ruler_h) / 2

    def notes_near(self, x, y):
        """The notes under the mouse (a few px either side) and their tick; None while notes are hidden."""
        if not self.app.show_notes.get() or not len(self.app.rendered) and not len(getattr(self.app, "off_drawn", ())):
            return None
        ppq, near = self.app.ppq, 5 * self.scale
        t, t_lo, t_hi = (self.x2t(v) * ppq for v in (x, x - near, x + near))
        ns = self.with_kept(self.visible_notes(t_lo, t_hi), t_lo, t_hi)
        # faint tracks behind the highlighted one have no shape: never clicked
        return ns[(ns[:, 2] == math.floor(self.y2p(y) + 0.5)) & (ns[:, 0] <= t_hi) & (ns[:, 1] >= t_lo)
                  & (ns[:, 5] < len(self.app.shapes))], t

    def with_kept(self, ns, t_lo, t_hi):
        """ns plus the kept off-screen notes (App.off_drawn, 'Keep notes made there') overlapping ticks t_lo..t_hi."""
        off = getattr(self.app, "off_drawn", None)
        if off is None or not len(off):
            return ns
        off = off[(off[:, 0] <= t_hi) & (off[:, 1] >= t_lo)]
        return np.concatenate([ns, off.astype(ns.dtype)]) if len(off) else ns

    def note_owners(self, x, y):
        got = self.notes_near(x, y)
        return set() if got is None else set(got[0][:, 5].tolist())

    def note_owner(self, x, y, among=None):
        """The shape whose note is under the mouse (a few px either side), or None; among: only these shapes."""
        got = self.notes_near(x, y)
        if got is None:
            return None
        ns, t = got
        if among is not None:
            ns = ns[np.isin(ns[:, 5], list(among))]
        if not len(ns):
            return None
        on = ns[(ns[:, 0] <= t) & (ns[:, 1] > t)]
        if len(on):
            return int(on[:, 5].max())  # the one drawn last (on top)
        gap = np.maximum(ns[:, 0] - t, t - ns[:, 1])
        return int(ns[gap == gap.min(), 5].max())

    # ------------------------------------------------------------ mouse

    def press_reset(self):
        """Clears the last drag's state; returns the kept Select boxes."""
        kept, self.box_kept, self.box_moving, self.dup = self.kept_box(), None, None, None
        self.grabbed = self.cycle = self.cycled = self.area_pick = None
        self.box_in = self.box_ruler = self.time_only = self.box_drop = self.box_vel = False
        self.room = self.limit = self.grid_later = None
        self.grid_slow = False  # notes_onto_grid is too slow to snap during this drag
        return kept

    def band_press(self, e, kept):
        """The ruler's black band pressed: its selected boxes move in time (like many MIDI programs)."""
        app = self.app
        self.box_in, self.time_only = True, True
        self.box_moving = boxes_upright(kept)[0]
        self.box_kept = (self.box_moving, set(app.sels))
        if e.state & CTRL and app.sels:  # Ctrl: a copy moves, as Ctrl+drag in a Select box
            app.push_undo(name=tr("app.duplicate"))
            self.dup = {"click": None}
        else:
            app.push_undo(name=tr("pianoroll.move"))
        self.drag = ("move", self.event_pt(e), {j: copy.deepcopy(app.shapes[j]["pts"]) for j in app.sels}, None,
                     False, False)

    def pane_press(self, x, state):
        """A Select press in the velocity pane (user 2026-10-21), as on the ruler: its black band moves what it selected
        in time; a drag elsewhere is a band over every key; a click elsewhere drops the band and its selection; a click
        also moves the play line, on let-go (user 2026-10-22, like the Tempo pane's Select click). The pane passes its
        moves and let-go with y = 0."""
        if self.sx is None or self.draft:
            return
        self.app.commit_typing()
        self.drop_menu_wait()
        kept = self.press_reset()
        self.box_vel = True  # its band; the ruler stays plain (user 2026-10-22)
        e = SimpleNamespace(x=x, y=0, state=state)
        self.press_beat = self.event_pt(e, snap=False)[0]
        if self.ruler_band(e, kept, vel=True):
            self.band_press(e, kept)
        else:
            self.drag = ("seek", False, x, state, kept)

    def key_press(self, e):
        """A press on the piano keys: while picking Glissando keys, the key sounds and follows the mouse while held,
        then is picked / unpicked on let-go (Ctrl: that key only). Elsewhere nothing."""
        key = math.floor(self.y2p(e.y) + 0.5)
        if 0 <= key < self.app.keys and self.app.gliss_picks() is not None:
            self.key_hold(key, bool(e.state & CTRL))

    def on_left_down(self, e):
        self.left_down = True
        self._menu_closer = menu_click(e)  # the click that closed a Delete point menu (e.g. Copy along a path's):
        # nothing, and its let go too
        if self._menu_closer:
            return None
        return self.on_press(e)

    def on_left_up(self, e):
        self.left_down = False
        if getattr(self, "_menu_closer", False):
            self._menu_closer = False
            return None
        return self.on_release(e)

    def on_press(self, e):
        self.app.commit_typing()  # a number typed in a panel box goes to the shapes picked before this click
        self.focus_set()
        self.app.key_pane = None  # Delete goes back to the piano roll
        self.drop_menu_wait()
        kept = self.press_reset()
        self._press_step = self.app.undo_stack[-1] if self.app.undo_stack else None  # Esc while held: put_back_held
        if self.follow and self.sx is not None:  # a shape started with a click: this click finishes it
            if kept and self.follow[0] != "hzkeys":  # Select boxes stay, as when dragged (add_drawn)
                self.box_kept = (kept, set(self.app.sels))
            self.drag, self.follow = self.follow, None
            self.on_drag(e)
            self.on_release(e, second=True)
            return
        if e.x < self.kb_w or self.sx is None:
            if kept:  # also a dropped box / band off the screen
                self.request_redraw()
            if self.sx is not None and e.y >= self.ruler_h:
                self.key_press(e)
            return
        app = self.app
        self.press_beat, self.press_key = self.event_pt(e, snap=False, above=True)
        if app.tool.get() == "select":  # Select's tip shows on first use
            app.tips.show("select", wait=True)
        if e.y < self.ruler_h and not self.draft and self.ruler_band(e, kept):
            self.band_press(e, kept)
            return
        if e.y < self.ruler_h:
            return self.press_ruler(e, kept)
        if app.tool.get() == "lasso":
            self.lasso_press(e, kept)
            return
        if not self.draft and self.path_press(e):  # copy-along-path window open: B placed, or its point grabbed
            return
        if not self.draft and self.centre_press(e):  # Shares window: a Clumps Centre point grabbed
            return
        if not self.draft and self.warp_press(e):  # Warp window: a grid point dragged, or a shape picked (never moved)
            return
        if not self.draft and self.liquify_press(e):  # Liquify window: a brush stroke on a selected shape
            return
        # drawing on Domino: a press on the waiting shape works as Select's (user 2026-11-21)
        self.as_select = self.select_hit(e)
        if self.stop_press(e):  # a sustained shape's held stop line (Select tool)
            return
        tool = self.tool_now()
        pt = self.draw_pt(e)

        # checked first: a curve's handles can sit near its custom shape's box
        if not self.draft and self.press_point(e, kept, tool):
            return

        hit = self.custom_hit(e.x, e.y)
        if hit and hit[0] != "inside":  # the selected custom shape's corner / side: resize, just outside: turn / skew
            return self.press_box_edit(e, kept, hit)

        if not self.draft and self.ring_press(e):  # Stir window: an 'Only inside' circle line (Select only)
            return
        on_box = self.on_kept_box(kept, e) if tool == "select" and not self.draft else None
        if on_box and on_box != (0, 0):  # a kept Select box's side / corner: what's in it stretches
            return self.press_stretch(kept, on_box)

        if tool == "slice":
            return self.press_slice(e, kept)
        if tool == "text":
            self.text_click(e)
            return
        if tool == "hz":
            self.hz_click(e)
            return
        if tool == "picture":  # only the image window's handle places it (user: a click placed it by mistake)
            app.open_image()
            return
        if kept and tool != "select":  # a drawing tool keeps the Select boxes (add_drawn, user)
            self.box_kept = (kept, set(app.sels))
        if tool == "funnel" and self.draft and len(self.draft["pts"]) == 2:  # its line is drawn, so this click is its
        # wall
            return self.press_wall(e, pt)
        if tool == "select":
            return self.press_select(e, pt, kept, hit, on_box)
        if tool == "poly":
            return self.press_poly(e, pt)
        if tool in BOX_TOOLS:
            return self.press_box_tool(e, tool, pt)
        if tool == "arc":
            return self.press_arc(e, pt)
        if tool == "custom":
            return self.press_custom(e, pt)
        if tool == "free":
            return self.press_free(e)
        self.press_line(e, tool, pt)

    def on_drag(self, e):
        self.app.show_position(self.position_text(e))
        self.pen_motion(e)  # keeps the pen's circle round the mouse while drawing
        if not self.drag:
            return
        kind = self.drag[0]
        if self.follows(kind):  # past the edge the view scrolls (box_scroll)
            self.box_mouse = (e.x, e.y, e.state)
            if self.box_timer is None:
                self.box_timer = self.after_idle(self.box_scroll)
        if e.state & 0x200 and kind != "pan":  # middle button held too: Tk sends the moves to the left button's drag,
        # so the view pans here
            self.pan_view(e)  # what's held follows the mouse
        held = self.DRAG_KINDS.get(kind)
        if held:  # each tool's own drag (DRAG_KINDS)
            getattr(self, held)(e)

    def on_release(self, e, second=False):
        """second: this click finishes a shape started with a click."""
        if self.drag and self.drag[0] == "keyhold":  # a piano key held while picking Glissando keys: picked now
            self.key_hold_end()
            return
        self.app.tap_end()  # in case: nothing may keep sounding
        if not self.drag:
            self.after_idle(self.app.settle_history)  # a drag Esc called off: a step that changed nothing is dropped
            return
        self.after_idle(self.app.settle_history)  # a click that changed nothing isn't a step
        kind = self.drag[0]
        if kind in self.RELEASE_FIRST:  # before the notes catch up (a snap, a question)
            getattr(self, self.RELEASE_FIRST[kind])(e)
        if not getattr(self, "grid_job", None):  # a snap being worked out: its notes come with it
            self.app.catch_up_notes()
        if kind in self.RELEASE_ALONE:  # let go on its own: nothing below runs
            getattr(self, self.RELEASE_ALONE[kind])(e)
            return
        still = False  # let go where it was pressed
        if kind in ("create", "place", "wall", "segment", "arcdrag", "hzkeys"):
            x, y = self.drag[2:4] if kind == "place" else self.drag[-2:]
            still = abs(e.x - x) < 4 and abs(e.y - y) < 4
        if still and not second and kind in ("create", "place", "wall", "hzkeys"):
            # a click, not a drag: the shape follows the mouse until the next click
            self.follow, self.drag = self.drag, None
            if kind == "wall":
                self.app.sync_funnel()
            return
        if (kind in ("box", "move") or kind in self.FOLLOW_KINDS) and self.box_timer:
            self.after_cancel(self.box_timer)
            self.box_timer = None
        if kind in self.RELEASE_KINDS:  # each tool's own let go (DRAG_KINDS)
            getattr(self, self.RELEASE_KINDS[kind])(e, still)
        if kind in ("handle", "move", "stretch"):
            self.app.sync_funnel()  # the funnel's note count
        if kind in ("handle", "move", "stretch", "resize", "turn", "skew"):
            self.app.let_go()  # refreshes Hz bass warnings and the path window's boxes
        if not self.draft and kind in ("handle", "move", "stretch", "resize", "create", "free", "segment", "place"):
            self.app.even_settle()  # Even steps: corners snap where the notes show them
        self.drag = None
        self.draw_select_box()  # the box stays (kept_box)
        if self.box_kept and getattr(self.app, "loaded", None) is not None:  # the red outline round the loaded notes in
        # a kept box is read only once no drag is held
            self.request_redraw()  # nothing else redrew (user 2026-10-26)

    def on_double(self, e):
        # A quick second click is a double-click here; only polylines use it, others get a normal click.
        c, self.cycled = self.cycled, None
        if c and abs(e.x - c[1]) < 5 and abs(e.y - c[2]) < 5 and c[0] < len(self.app.shapes):
            self.app.select(c[0])  # its first click went to the shape under it: select the clicked one again, once
        if (not self.draft and self.warp_on() and e.x >= self.kb_w and e.y >= self.ruler_h
                and self.warp_target(e.x, e.y)):
            self.doubled = True  # Warp window: a quick 2nd click on a point / shape is a press too,
            try:  # never a text / picture / Add between double-click
                self.on_press(e)
            finally:
                self.doubled = False
            return
        if (not self.draft and self.liquify_on() and e.x >= self.kb_w and e.y >= self.ruler_h
                and self.liquify_target(e.x, e.y, e.state) is not None):
            self.doubled = True  # Liquify window: a quick 2nd click on a shape is a dab too,
            try:  # never a text / picture / Add between double-click
                self.on_press(e)
            finally:
                self.doubled = False
            return
        if self.draft and self.draft["kind"] == "poly":
            self.finish_poly()
        elif self.app.tool.get() == "lasso":
            self.lasso_double()
        elif self.stop_double(e):  # Sustain window: a stop added on its shape
            pass
        elif self.app.tool.get() == "select" and self.text_at(e.x, e.y) is not None:
            self.edit_text(e)
        elif self.app.tool.get() == "select" and self.picture_at(e) is not None:
            self.app.edit_picture(self.picture_at(e))
        elif self.app.tool.get() == "select" and self.group_at(e) is not None:
            self.app.edit_between(self.group_at(e))
        elif self.paste_spot(e):  # user, like many MIDI programs: a Select double-click on empty space pastes there
            self.app.paste(whole=True, at=self.event_pt(e)[0])
        elif self.app.tool.get() == "text":
            self.text_double(e)
        else:
            self.doubled = True  # its press never goes on to the next shape
            try:
                self.on_press(e)
            finally:
                self.doubled = False

    def picture_at(self, e):
        """The placed picture under the mouse (its number), or None."""
        i = self.shape_at(e.x, e.y, prefer_selected=True)
        return i if i is not None and "picture" in self.app.shapes[i] else None

    def group_at(self, e):
        """Index of the Add between group under the mouse, or None."""
        i = self.shape_at(e.x, e.y, prefer_selected=True)
        return i if i is not None and group_of(self.app.shapes[i]) else None

    def paste_spot(self, e):
        """True where a Select double-click pastes copied shapes or notes (empty space, nothing drawn)."""
        app = self.app
        return (app.tool.get() == "select" and not self.draft
                and e.x >= self.kb_w and e.y >= self.ruler_h and self.shape_at(e.x, e.y) is None
                and not self.custom_hit(e.x, e.y) and not self.on_kept_box(self.kept_box(), e)
                and (app.clipboard and app.clip_kind != "stroke" or app.shared_clip(shapes_only=True, quick=True) is not None
                     or app.domino_newer()))

    def tempo_hover(self, e):
        """The tempo mark's full BPMs in a tip box under the mouse (ruler only)."""
        tip = self.tempo_tip
        tips = self.cc_tips if abs(e.y - self.cc_y()) <= 5 * self.scale else self.tempo_tips  # CC row's tips
        text = next((t for x0, x1, t in tips if x0 <= e.x <= x1), "") if e.y < self.ruler_h else ""
        if e.y < self.ruler_h and e.x < self.kb_w and self.mark_full:  # full track name in the corner
            text = self.mark_full
        if text != tip.text:
            tip.hide()
            tip.text = text
            if text and not tip.used and not e.state & tip.BUTTONS:
                tip.schedule()

    def on_motion(self, e):
        self.app.show_position(self.position_text(e))
        self.live_hover(e.x, e.y)  # big live shapes show the points near the mouse
        self.tempo_hover(e)
        self.liquify_motion(e)
        self.pen_motion(e)
        if not self.drag and not self.draft and (self.warp_on() or getattr(self, "wp_hover", None)):
            self.warp_hover(e.x, e.y)  # Warp: the point under the mouse lights its mirror twins
        if not self.drag and self.lasso_motion(e):  # the loop's next line follows the mouse
            return
        if not self.drag and not self.draft and self.path_motion(e):
            self.set_cursor("fleur")  # path copy: B follows the mouse
            return
        if self.pick_pointer(e):
            return
        if self.follow:
            self.drag, self.follow = self.follow, None
            self.on_drag(e)
            self.follow, self.drag = self.drag, None
        elif self.draft and self.draft["kind"] in ("poly", "arc"):
            self.draft["pts"][1 if self.arc_bend else -1] = self.draw_pt(e)
            self.request_redraw()

    def recheck_pointer(self, e):
        """Set the pointer again after a redraw, when nothing else moved."""
        if self.drag or self.draft or self.follow or getattr(self, "_panning", None):
            return
        if self.warp_on() or getattr(self, "wp_hover", None):
            self.warp_hover(e.x, e.y)
        self.pick_pointer(e)

    def pick_pointer(self, e):
        """The mouse pointer for where e is; True = on_motion stops there."""
        if not self.drag:  # Domino drawing over the waiting shape: Select's pointers
            self.as_select = self.select_hit(e)
        if not self.drag and not self.draft and self.path_hit(e.x, e.y):
            self.set_cursor("fleur")  # a path point under the mouse
            return True
        if not self.drag and not self.draft and not self.follow and self.ruler_band(e, self.kept_box()):
            self.set_cursor("sb_h_double_arrow")  # the ruler's black band: drag sideways
            return True
        if not self.drag and self.stop_hit(e.x, e.y, e.state) is not None:
            self.set_cursor("sb_h_double_arrow")  # stop line: drag sideways
            return True
        if (not self.drag and not self.draft and e.x < self.kb_w and e.y >= self.ruler_h
                and self.app.gliss_picks() is not None):
            self.set_cursor("hand2")  # piano keys pick Glissando keys (user 2026-11-02)
            return True
        if not self.drag:
            select = self.tool_now() == "select"
            over = not self.draft and self.hit_handle(e.x, e.y, select) is not None
            # Stir / Clumps centre dot or area spot: any tool grabs it (user 2026-11-17)
            over = over or (not self.draft and self.centre_hit(e) is not None)
            # a shape put away above the top key: its arrow grabs, the move pointer shows it (user)
            over = over or (not self.draft and select and self.above_mark_at(e.x, e.y) is not None)
            hit = None if over else self.custom_hit(e.x, e.y)
            on_box = (self.on_kept_box(self.kept_box(), e) if not over and not (hit and hit[0] != "inside")
                      and select and not self.draft else None)
            if e.y < self.ruler_h and not over:  # bar numbers: plain pointer
                self.set_cursor("arrow")
            elif not over and not self.draft and self.gliss_cursor(e.x, e.y):  # Glissando handle or note end
                self.set_cursor(self.gliss_cursor(e.x, e.y))
            else:
                self.set_cursor("fleur" if over else BOX_CURSORS[on_box] if on_box else self.hover_cursor(e, hit))
        return False

    as_select = False  # select_hit's answer for the press / hover now
    select_boxes = True  # False on Draw on Domino's piano roll: no Select box on empty space there

    def tool_now(self):
        """The tool a press here works as (Select over the waiting Domino shape, else the tool picked). Ask this, not
        app.tool."""
        return "select" if self.as_select else self.app.tool.get()

    def select_hit(self, e):
        """True if a Select press here would grab the selected shape waiting for Domino; else the press draws. Always
        on, no Settings tick (user 2026-11-21: Draw on Domino only; Ctrl draws instead)."""
        app = self.app
        if (getattr(app, "companion", None) is None or app.roll is not self or self.draft or self.follow
                or self.drag or not app.sels or app.live.get()
                or app.tool.get() in GRAB_NOT or e.x < self.kb_w or e.state & CTRL):
            return False  # Ctrl: the drawing tool's, not Select's Ctrl+click
        way = {id(s) for s in app.companion.on_the_way() or ()}  # queued or pasting shapes: never grabbed
        free = {i for i in app.sels if id(app.shapes[i]) not in way}
        if not free:
            return False
        old, self.as_select = self.as_select, True  # custom_hit / stop_hit answer as for Select
        try:
            if free == app.sels and (self.hit_handle(e.x, e.y, True) is not None
                                     or self.custom_hit(e.x, e.y) is not None
                                     or self.stop_hit(e.x, e.y, e.state) is not None):
                return True
            near = [i for i in self.near_shapes(e.x, e.y) if i in free]  # only shapes near the mouse
            return bool(near) and (self.hit_shape(e.x, e.y, near) is not None
                                   or self.note_owner(e.x, e.y, near) is not None)
        finally:
            self.as_select = old

    def hover_cursor(self, e, hit):
        """Pointer away from handles and boxes: move over a grabbable shape, arrow or hand for Slice (user
        2026-10-30)."""
        name = self.custom_cursor(hit)
        app, tool = self.app, self.tool_now()
        if not self.draft and self.warp_split_mode():
            return "crosshair"  # Warp Split picked: a click adds the line
        if not self.draft and self.warp_on() and getattr(self, "wp_hover_h", None) is not None:
            return "fleur"  # Warp curve handle
        if not self.draft and self.warp_on() and getattr(self, "wp_hover", None) is not None:
            # Warp grid point; the locked middle is a plain arrow
            return "arrow" if getattr(self, "wp_hover_locked", False) else "fleur"
        if self.draft or hit and hit[0] != "inside":
            return name
        area = self.area_box_hit(e) if tool == "select" and getattr(app, "stir_window", None) else None
        if area:  # Stir area box handle
            return self.area_cursor(area)
        if tool == "select" and getattr(app, "stir_window", None) and (self.ring_hit(e) or self.area_under(e)):
            return "fleur"  # the area itself: a press moves it (user 2026-11-04)
        if tool == "select" and (self.hit_shape(e.x, e.y, self.near_shapes(e.x, e.y)) is not None
                                 or self.note_owner(e.x, e.y) is not None):
            return "fleur"  # as shape_at: no mask found only by its area
        if tool == "slice" and app.slice_mode.get() == "shape":
            i = self.knife_at(e.x, e.y, self.near_shapes(e.x, e.y))
            return "hand2" if i is not None and app.can_knife(app.shapes[i]) else "arrow"
        return name

    def poly_point(self, pt):
        """Add pt as the next point of the polyline; True if that closed it (back on the first point, live drawing)."""
        pts = self.draft["pts"]
        pts[-1] = pt
        pts.append(list(pt))
        if self.live_drawing() and len(pts) >= 4 and pt == pts[0]:
            self.finish_poly()
            return True
        self.request_redraw()
        return False

    def finish_arc(self):
        """Third arc click: commit, unless all three points are the same."""
        a, b, c = self.draft["pts"]
        if a == c == b:
            self.draft["pts"].pop()  # still waiting for the end
        else:
            self.commit_draft()

    def draft_back(self):
        """Backspace on a half-drawn Polyline / Arc: drop the last placed point, True if used (user 2026-11-23)."""
        d = self.draft
        if not d or d["kind"] not in ("poly", "arc") or self.drag:
            return False  # nothing while the button is held
        pts = d["pts"]
        if d["kind"] == "arc" and (self.arc_bend or len(pts) == 3):  # arc with its end or middle placed: back to two
        # points
            self.arc_bend = False
            d["pts"] = [pts[0], pts[-1]]
        elif d["kind"] == "poly" and len(pts) > 2:
            del pts[-2]
        else:
            self.drop_hz_keys()
            self.cancel_draft()
        self.drag = None
        self.request_redraw()
        return True

    def finish_poly(self):
        if not (self.draft and self.draft["kind"] == "poly"):
            return
        if self.drag and self.drag[0] == "segment":  # right-click / Enter ends a dragged point
            self.drag = None
        pts = []
        for p in self.draft["pts"][:-1]:  # the last point follows the mouse
            if not pts or p != pts[-1]:
                pts.append(p)
        if len(pts) >= 2:
            self.draft["pts"] = pts
            self.commit_draft()
        else:
            self.cancel_draft()

    def on_double_right(self, e):
        """Double right-click: switch Select and the last drawing tool; nothing while the left button is down."""
        if self.holding() or e.state & 0x100:
            return
        if self.lasso_right_used:  # the click before used a lasso loop point: this one is its own click
            self._right_paired = False  # two quick right-clicks keep a lasso loop
            return self.on_right(e)
        self.drop_menu_wait()
        self.app.toggle_select_tool()

    def drop_menu_wait(self):
        """Cancel the box menu that waits for a second right-click."""
        if self.menu_wait:
            self.after_cancel(self.menu_wait)
            self.menu_wait = None

    def on_right(self, e):
        """Right-click: finish a polyline, else deselect. Nothing while the left button holds something."""
        self.drop_menu_wait()
        if self.drag and self.drag[0] == "knife":  # a Slice knife held: called off, no menu
            self.drag = None
            return
        if self.drag and self.drag[0] in ("box", "slice"):  # a Select box or slice line being drawn: called off
            box = self.drag[0] == "box"  # wherever the mouse is: no menu (user's choice, like Domino)
            self.cancel_draft()
            if box and not self.kept_box():
                self.app.select(None)
            return
        self.lasso_right_used = False
        if self.holding() or self.drag and self.drag[0] in ("create", "free", "place"):  # shape drawn with the button
        # held: nothing; a Polyline's segment still finishes it
            return
        if self.lasso_right(e):  # lasso loop point: removed
            self.lasso_right_used = True
            return
        if not self.draft and self.path_right(e):  # path point removed, or added one dropped
            return
        if self.stop_right(e):  # stop line: removed
            return
        if not self.draft and self.centre_right(e):  # Recolour centre dot: back to the middle
            return
        if not self.draft and self.warp_right(e):  # Warp curve handle: back where it sits
            return
        finished = bool(self.draft and self.draft["kind"] in ("poly", "arc"))
        if self.follow:  # a click-started shape not finished: dropped
            self.drop_hz_keys()  # the new Hz bass's start mark goes too
            self.cancel_draft()
            finished = True
        elif finished:
            self.finish_poly()
            if self.draft and self.draft["kind"] == "arc":
                self.cancel_draft()  # an arc needs all three points
        # a click that finished a shape does nothing else
        hid = None if self.draft or finished or self.sx is None else self.hit_handle(e.x, e.y, True)
        if isinstance(hid, tuple) and hid[0] == "pt":
            hid = None  # stroke point: the stroke's menu
        if hid == ("centre",):  # Nested / Tiles centre point: back to the start
            self.reset_centre(self.app.selected())
            return
        if isinstance(hid, tuple) and hid[0] == "ripple":  # Ripples source centre point: its menu
            self.app.commit_typing()  # a typed number goes to the source first
            self.ripple_menu(self.app.selected(), hid[1], e)
            return
        if isinstance(hid, tuple) and self.app.selected()["kind"] == "custom":  # picked curve stroke point: removed
            self.delete_stroke_handle(self.app.selected(), hid)
            return
        if isinstance(hid, tuple):  # funnel curve start, anchor or handle: removed
            self.delete_funnel_handle(self.app.selected(), hid, e)
            return
        if hid is not None and pen_shape(self.app.selected()) and self.delete_curve_handle(
                self.app.selected(), hid):  # curve anchor removed; handle pulled back in
            return
        if self.sx is not None and e.x >= self.kb_w:
            # deselects on release unless dragged or a polyline just finished
            self._scrub = {"x": e.x, "y": e.y, "tick": None, "deselect": not finished}
        elif not finished:
            self.cancel_draft()
            if not self.kept_box():
                self.app.select(None)

    def scrub_tick(self, e):
        return max(0.0, self.x2t(max(e.x, self.kb_w))) * self.app.ppq

    def on_right_drag(self, e):
        self.app.show_position(self.position_text(e))
        sc = self._scrub
        if not sc:
            return
        if sc["tick"] is None:
            if abs(e.x - sc["x"]) < 4 and abs(e.y - sc["y"]) < 4:
                return
            sc["tick"] = self.scrub_tick(e)  # playing goes on while scrubbing (user 2026-10-23: both heard)
        tick = self.scrub_tick(e)
        if not self.app.scrub(sc["tick"], tick):
            self._scrub = None
            return
        sc["tick"] = tick

    def on_right_release(self, e):
        sc, self._scrub = self._scrub, None
        if not sc:
            return
        if sc["tick"] is None:
            if sc["deselect"] and not self.draft and self.warp_menu(e, sc["x"], sc["y"]):
                return  # shown Warp grid: its own menu
            i = None if self.draft else self.menu_shape(sc["x"], sc["y"])
            kept = None if self.draft or not self.app.sels else self.kept_box()
            rects = [self.box_rect(a) for a in kept or () if a not in self.ruler_boxes(kept)]
            if kept and sc["deselect"] and (self.ruler_band(SimpleNamespace(x=sc["x"], y=sc["y"]), kept)
                                            or rects and boxes_side(rects, sc["x"], sc["y"], 0) == (0, 0)):
                # inside the kept boxes or the ruler band: menu for the selection, or the one shape's menu, anywhere in
                # the boxes (user)
                if len(self.app.sels) > 1:
                    show = lambda: self.show_box_menu(e, i)  # noqa: E731
                else:
                    show = lambda: self.show_menu(e, next(iter(self.app.sels)))  # noqa: E731
                if i is not None:
                    show()
                else:  # empty space: menu waits, so a double right-click switches the tool; no menu if the selection
                    # changed
                    sels = set(self.app.sels)
                    self.menu_wait = self.after(DOUBLE_MS, lambda: (
                        setattr(self, "menu_wait", None),
                        self.app.sels == sels and self.kept_box() == kept and show()))
            elif i is not None and sc["deselect"]:  # near a shape or its notes: its menu
                self.show_menu(e, i)
            elif sc["deselect"] and not self.draft and not self.app.sels and self.in_kept(sc["x"], sc["y"]) and can_extract(self.app):
                # box over a loaded MIDI's notes: Extract menu, after a wait
                kept = self.kept_box()
                self.menu_wait = self.after(DOUBLE_MS, lambda: (
                    setattr(self, "menu_wait", None), self.kept_box() == kept and self.show_extract_menu(e)))
            elif sc["deselect"]:
                self.cancel_draft()
                if not self.kept_box():  # a Select box or ruler band keeps its selection (user, like many MIDI
                # programs)
                    self.app.select(None)  # a left click on empty space drops it
        else:
            self.app.scrub_end(ring=True)

    def in_kept(self, x, y):
        """True if (x, y) is in the kept boxes or on a ruler band's black part."""
        kept = self.kept_box()
        if not kept:
            return False
        rects = [self.box_rect(a) for a in kept if a not in self.ruler_boxes(kept)]
        return bool(self.ruler_band(SimpleNamespace(x=x, y=y), kept)
                    or rects and boxes_side(rects, x, y, 0) == (0, 0))

    def commit_draft(self):
        self.keep_draft()
        sh, self.draft = self.draft, None  # Glissando run's line stays as drawn (user 2026-11-02)
        if not self.live_commit(sh):  # live shape strokes, circles, polygons: done there
            self.add_drawn(sh)

    def add_drawn(self, sh):
        """Add a drawn shape; with a Select box shown, it joins the selection only if it lands in the box (user, like
        many MIDI programs)."""
        kept, sels, primary = self.kept_box(), set(self.app.sels), self.app.sel
        self.app.add_shape(sh)
        if not kept:
            return
        i = len(self.app.shapes) - 1
        own = (i, self.app.notes_of(self.app.shapes[i]))  # its own notes: the shown ones may load later
        inside = any(self.shapes_in_box(*self.box_rect(a), among={i}, own=own) for a in kept)  # no sort of all shapes
        self.app.select_many(sels | {i} if inside else sels, i if inside else primary)
        self.box_kept = (kept, set(self.app.sels))

    def cancel_draft(self):
        self.end_typing()
        funnel = bool(self.draft and self.draft["kind"] == "funnel")
        self.stop_tidy()  # a held sustain stop: its stops back in order
        self.drop_lasso(unfinished=True)  # a half-drawn loop goes with its drag
        self.liquify_cancel()  # ends a Liquify stroke and its timers
        self.warp_cancel()  # ends a dragged Warp point as if let go
        self.draft = None
        self.drag = None
        self.follow = None
        self.arc_bend = False
        if self.held_key is not None:  # a held piano key: let go, not picked
            self.held_key = None
            self.app.tap_end()
        self.request_redraw()
        if funnel:
            self.app.sync_funnel()  # no longer waiting for a wall

    # held things Esc puts back
    PUT_BACK = ("move", "handle", "resize", "skew", "turn", "stretch", "path", "rccentre", "gliss_copies", "gliss_len",
                "sustop")

    def put_back_held(self):
        """Esc during a drag: put everything back as at the press, undoing its first step; the let-go work (snap, Even
        settle) does not run. False if nothing is held."""
        if not self.holding() or self.drag[0] not in self.PUT_BACK:
            return False
        app = self.app
        pushed = bool(app.undo_stack) and app.undo_stack[-1] is not getattr(self, "_press_step", None)
        if self.box_timer:
            self.after_cancel(self.box_timer)
            self.box_timer = None
        self.cancel_draft()
        if pushed:
            app.forget_newest_step()
        return True

    def on_middle_release(self, e):
        """Middle click without a drag: add a point or anchor to the selected shape, or reset a Centre dot. Not while
        the button holds something (a held point's number would change)."""
        self._panning = False
        if (self._pan and not self._panned and abs(e.x - self._pan[0]) <= 3 and abs(e.y - self._pan[1]) <= 3
                and not self.drag and self.lasso_middle(e)):  # a waiting lasso loop: point added there
            return
        if (self._pan and not self._panned and abs(e.x - self._pan[0]) <= 3 and abs(e.y - self._pan[1]) <= 3
                and not self.drag and not self.draft and self.centre_reset(e)):  # middle click on a Centre dot: back to
                # the middle (control scheme)
            return
        sh = self.point_shape()
        if (not self._pan or self._panned or abs(e.x - self._pan[0]) > 3 or abs(e.y - self._pan[1]) > 3 or self.draft
                or self.drag or not sh or sh["kind"] not in ("poly", "funnel", "curve", "custom", "gliss")
                or e.x < self.kb_w or e.y < self.ruler_h):
            return
        if sh["kind"] == "custom":  # picked curve stroke: anchor there
            self.stroke_click(sh, e, near=12 * self.scale)
            return
        if sh["kind"] == "funnel":
            self.funnel_click(sh, e)
            return
        if sh["kind"] == "curve":
            self.curve_click(sh, e, near=12 * self.scale)
            return
        if sh["kind"] == "gliss":  # Glissando run: anchor there bends it
            self.gliss_bend(sh, e, near=12 * self.scale)
            return
        self.insert_poly_point(sh, e)

    def insert_poly_point(self, sh, e):
        """Insert a snapped point at the mouse where it adds the least length."""
        pt = self.event_pt(e)
        pts = sh["pts"]
        if pt in pts:
            return
        screen = [(self.t2x(b), self.p2y(p)) for b, p in pts]
        q = (self.t2x(pt[0]), self.p2y(pt[1]))

        def extra_length(i):
            """Extra length if the point goes in before pts[i]."""
            if i == 0:
                return math.dist(q, screen[0])
            if i == len(pts):
                return math.dist(screen[-1], q)
            a, b = screen[i - 1], screen[i]
            return math.dist(a, q) + math.dist(q, b) - math.dist(a, b)

        i = min(range(len(pts) + 1), key=extra_length)
        self.app.push_undo(name=tr("pianoroll.add_a_point"))
        pts.insert(i, pt)
        self.app.shape_edited()

    def start_pan(self, e):
        self._pan = (e.x, e.y, self.view_t, self.view_top)
        self._pan_last = None
        self._panned = False
        self._panning = True

    def pan_to(self, e):
        if self.pan_view(e):
            self.draft_to_mouse(e)

    def pan_view(self, e):
        """Move the view with a middle drag; False if not panning."""
        if not self._pan or self.sx is None:
            return False
        x, y = self._pan[:2]
        if abs(e.x - x) > 3 or abs(e.y - y) > 3:
            self._panned = True  # past 3 px it is a pan, not a click, even if it comes back
        # pan by the mouse move since the last event, so wheel zoom during a pan stays
        lx, ly = getattr(self, "_pan_last", None) or (x, y)
        self._pan_last = (e.x, e.y)
        self.view_t -= (e.x - lx) / self.sx
        self.view_top += (e.y - ly) / self.sy
        self.clamp_view()
        self.request_redraw()
        return True

    def draft_to_mouse(self, e):
        """Re-run the drawing or held shape at the mouse after the view moved."""
        if self.app.vel.edit:  # velocity line held: its end follows the mouse
            return self.app.vel.follow_mouse()
        if self.sx is not None and self.holding():
            return self.on_drag(e)
        if self.sx is not None and not self.drag and self.lasso and not self.lasso["closed"]:  # open loop's next line
        # follows the mouse
            return self.lasso_motion(SimpleNamespace(x=e.x, y=e.y, state=0))
        if self.sx is None or not (self.draft or self.follow):
            return
        if self.drag and self.drag[0] in ("create", "place", "segment", "arcdrag", "wall"):
            self.on_drag(e)
        elif not self.drag:
            self.on_motion(e)

    def on_wheel(self, e):
        if self.sx is None:
            return
        up = e.delta > 0
        f = 1.25 if up else 0.8
        if e.state & CTRL and not e.state & (SHIFT | ALT):  # Ctrl: next / previous track (Domino's, user 2026-10-24)
            return self.app.track_list.step_track(-1 if up else 1)
        # Ctrl+Shift: zoom time, Alt: zoom keys, Ctrl+Alt: both
        zoom_time = e.state & CTRL and bool(e.state & SHIFT) != bool(e.state & ALT)
        zoom_pitch = e.state & ALT
        if zoom_time:
            self.zoom_x(f, e.x)
        if zoom_pitch:
            self.zoom_y(f, e.y)
        if not (zoom_time or zoom_pitch):
            if e.state & SHIFT:
                self.view_t += (-1 if up else 1) * 120 / self.sx
            else:
                # 3 keys, in whole pixels so the note picture moves along
                self.view_top += (1 if up else -1) * max(1, round(3 * self.sy)) / self.sy
        self.clamp_view()
        self.request_redraw()
        self.draft_to_mouse(e)

    def on_key(self, e):
        if self.app.vel.edit:  # velocity line held: Esc drops it, other keys wait
            if e.keysym.lower() == "escape":
                self.app.vel.drop()
            return None if e.state & CTRL else "break"  # Ctrl keys: their own rules
        if self.typing:
            return self.type_key(e)
        if self.app.held_scrub:  # number box label held: Delete, Esc, tool keys wait
            return None if e.state & CTRL else "break"
        if self.app.box_drawn():  # keys wait until the Select box is let go (user)
            return "break"
        if self.lasso_key(e):  # Enter cuts, Esc drops, Backspace removes the last point
            return "break"
        lq = getattr(self.app, "liquify_window", None)  # [ / ]: Liquify brush size while it is open
        if lq is not None and lq.winfo_exists() and e.keysym in ("bracketleft", "bracketright") and not e.state & (CTRL | ALT):
            lq.size_step(e.keysym == "bracketright")
            return "break"
        if self.pen_key(e):  # [ / ]: pen thinner / thicker with the Freehand tool
            return "break"
        k = e.keysym.lower()
        if k == "w" and not e.state & (CTRL | ALT):  # W held: export the view
            self._w_down = time.perf_counter()  # Linux sends a release before each repeat
            if not self.holding() and self.drag is None and self.draft is None:
                self.app.export_view(True)
            return "break"
        if k == "escape":
            if stop_extract(self.app):  # stops an Extract still reading
                return "break"
            pane = getattr(self.app, "key_pane", None)
            if pane is not None and pane.placing:  # Tempo pane adding a catch-up: called off
                return pane.cancel_placing()
            if self.app.vel.confirm() | self.app.tempo_pane.confirm():  # done with a velocity / tempo line, as Enter
            # does
                return
            if self.warp_escape():  # Warp point dragged: back where it was, no step
                return "break"
            if self.warp_split_off():  # Warp Split button picked: let go
                return "break"
            if self.warp_unpick():  # Warp grid points picked: unpick them
                return "break"
            if self.liquify_forget():  # Liquify straight stroke start placed: removed first
                return "break"
            if self.put_back_held():  # shape, point or handle held: back where it was
                return "break"
            busy =(self.draft is not None or self.drag is not None or self.typing is not None or self.app.parts
                    or self.app.stroke is not None)
            busy = self.drop_hz_keys() or busy
            self.cancel_draft()
            self.app.set_parts(())
            self.app.set_stroke(None)
            if not busy:  # nothing to call off: Esc deselects (user 2026-10-22); Tempo pane picks cleared first
                if pane is self.app.tempo_pane:
                    pane.drop_picks()
                elif self.app.sels:
                    self.box_kept = None
                    self.app.select(None)
                elif self.box_kept:  # a box that selected no shape: forget the box
                    self.box_kept = None
                    self.request_redraw()
        elif k == "backspace" and self.draft is not None and not e.state & (CTRL | ALT):
            if self.draft_back():  # half-drawn Polyline / Arc: last point removed
                return "break"
        elif k in ("return", "kp_enter"):
            if not (self.app.vel.confirm() | self.app.tempo_pane.confirm()):  # Enter ends a velocity or tempo line
            # first
                self.finish_poly()
        elif k == "delete":
            sh = self.app.selected()
            pane = getattr(self.app, "key_pane", None)
            if pane is not None and not self.drag and pane.delete_picked():  # Tempo pane picks deleted first
                return
            if self.drag:
                self.delete_dragged()
            elif self.warp_delete():  # Warp grid point picked: its lines go, not the shape
                pass
            elif self.funnel_parts():
                self.delete_parts()
            elif self.picked_stroke(sh) is not None and len(self.app.sels) == 1:
                self.delete_stroke(sh, self.app.stroke)
            elif can_extract(self.app):  # kept box over a loaded MIDI: its notes go too
                delete_loaded(self.app, shapes_too=True)
            else:
                self.app.delete_selected()
        elif k in ("left", "right", "up", "down") and not e.state & (CTRL | ALT):
            if self.warp_nudge(k, e.state):  # Warp grid points picked: moved a pixel, Shift 10 px
                return "break"
            if self.shape_nudge(k):  # selected shapes: one tick per key press
                return "break"
        elif k in ("home", "end") and not e.state & (CTRL | ALT) and not self.holding():
            self.app.playhead_key(k == "end")  # play line to the start, or to the last note's end
            return "break"
        elif k == "g" and not e.state & CTRL:
            self.app.live.set(not self.app.live.get())
        elif k == "m" and not e.state & CTRL:
            self.app.mask.set(not self.app.mask.get())
            if self.app.mask.get():
                self.app.tips.show("masks")
        elif k == "d" and e.state & CTRL:
            if not self.holding():
                self.app.duplicate()
        elif not e.state & CTRL and not self.holding():  # tool keys wait while something is held
            self.app.tool_hotkey(k)

    def w_off(self):
        """Leave the W export view (W let go, focus elsewhere, mouse press)."""
        if getattr(self.app, "export_held", False):
            self.app.export_view(False)

    def w_released(self, e):
        """W let go: the view goes back after W_REPEAT_MS unless a press follows (Linux key repeat)."""
        if e.keysym.lower() != "w" or not getattr(self.app, "export_held", False):
            return
        self._w_up = time.perf_counter()
        self.after(W_REPEAT_MS, self._w_settle)

    def _w_settle(self):
        if self._w_down <= self._w_up:
            self.w_off()

    def delete_dragged(self):
        """Delete the dragged shapes and end the drag (user: only the one grabbed goes, even when others move along; all
        the kept Select boxes hold when grabbed on empty space / stretched). A drag with no shape is ignored."""
        app, kind = self.app, self.drag[0]
        if kind == "move":
            gone = list(self.drag[2]) if self.grabbed is None or self.dup else [self.grabbed]
        elif kind == "stretch":
            gone = list(self.drag[3])
        elif kind in ("handle", "resize", "turn", "skew"):
            gone = [app.sel]
        else:
            return
        self.drag = self.box_moving = self.dup = None
        app.delete_selected(only=gone)

    def time_text(self, x):
        """Canvas x -> bar:beat:tick text."""
        ppq = self.app.ppq
        ticks = int(max(0, self.x2t(x) * ppq))
        bar, beat, tick = bar_beat_tick(sigs_of(self.app.tempo), ticks, ppq)
        return tr("pianoroll.tick", bar=bar, rest=beat, rest2=tick, ticks=ticks)

    def position_text(self, e):
        if self.sx is None or e.x < self.kb_w or e.y < self.ruler_h:
            return None
        text = self.time_text(e.x)
        p = round(self.y2p(e.y))
        if 0 <= p < self.app.keys:
            text += f"     {note_name(p, self.app.edo())} ({p})"
        return text
