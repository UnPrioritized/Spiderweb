"""The custom shape drawer (its own window) and the shape library: built-in shapes plus the user's own in spiderweb/shapes/*.json.
Its other parts: drawer_areas.py (colouring areas by hand), drawer_mouse.py (the mouse on the board, copy / paste /
flip / turn), layers.py (layers)."""

import json
import math
import re
import tkinter as tk
from tkinter import ttk, messagebox

from files.lang import tr, trn
from notes.bezier import handle_lines, pen_handles
import numpy as np

from notes.custom import colour_of, join_strokes, plain_stroke, role_of, settled_areas, stroke_points
from roll.roll_shared import SLOT_COLORS
from notes.pattern import has_formula
from notes.slice import slice_stroke
from files.clipboard import get_text, put_text
from files.share import LONG_LINE, ShareError, drawing_line, made_by, read_drawing, unpack
from files.system import double_click_ms
from roll.roll_shared import bind_double_right, grab_while_panning
from window.widgets import bind_double  # control scheme: double-clicks pair up
from window import look
from window.help import open_help
from window.canvas_keep import KeptItems
from window.drawer_areas import AREA_FRAME, BOARD, OFF_BOARD, DrawerAreas
from window.drawer_deform import DrawerDeform
from window.drawer_lasso import DrawerLasso
from window.drawer_trace import DrawerTrace
from window.drawer_mouse import CTRL, MOD_KEYS, SHIFT, STICK_RANK, DrawerMouse
from window.help_texts import BY_ID, DRAWER_TOOL_TOPICS
from window.layers import DrawerLayers
from window.sticky import BEND, REACH, Targets, key_points
from window.side_panel import ScrollingSide
from window.widgets import (REDO_KEYS, UNDO_KEYS, ListTip, Tooltip, long_line, menu_click, remember_place, traced,
                            wrap_to_room)
from window.widgets_tips import greyed_why
from window.shape_picture import peek_listbox
from tkinter import font as tkfont
from window.drawer_list import INDENT, OPEN, LibraryList, delete_error

GRIDS = ["4", "8", "12", "16", "24", "32", "48", "64"]
TOOLS = [("select", tr("drawer.select"), "v"), ("slice", tr("drawer.slice"), "k"), ("lasso", tr("drawer.lasso"), "j"),
         ("erase", tr("drawer.eraser"), "e"), ("line", tr("drawer.line"), "l"),
         ("poly", tr("drawer.polyline"), "p"), ("free", tr("drawer.freehand"), "f"), ("curve", tr("drawer.curve"), "c"),
         ("arc", tr("drawer.arc"), "a"), ("square", tr("drawer.square"), "s"), ("circle", tr("drawer.circle"), "o"),
         ("areas", tr("drawer.areas"), "b")]
STROKE_COLOR = look.STROKE  # outline colour's dark shade
STICK_COLOR = look.STICK
STICK_LINE = look.STICK_LINE
LIST_AWAY = look.LIST_AWAY  # list selection colour while the keyboard is elsewhere
DOUBLE_CLICK_MS = double_click_ms()
MIRRORS = ("off", "h", "v", "both")  # off, h = left-right, v = top-bottom, both


from window.drawer_mirror import (mirror_fns, link_fns, WAY_NAMES, way_fn, way_apart, point_role, spot, seg_dist,
                                  same_stroke)
from window.drawer_library import (LIBRARY, NAME_MAX, saved_names, shape_path, shape_stamp, built_in_name,
                                   library_names, placed_strokes, load_drawing, file_stem, shape_text, save_shape,
                                   rename_shape, free_name, offer_shape_file, clean_name)


# ---------------------------------------------------------------- window

class Drawer(DrawerTrace, DrawerAreas, DrawerMouse, DrawerLasso, DrawerLayers, DrawerDeform, LibraryList, ScrollingSide,
             tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        s = self.scale = app.scale
        self.title(tr("drawer.spiderweb_custom_shape_drawer"))
        self.geometry(f"{int(1000 * s)}x{int(720 * s)}")
        self.minsize(int(700 * s), int(500 * s))
        remember_place(self, "drawer")
        self.strokes = []  # poly / curve: pts; ellipse: box
        self.clipboard = None  # copied strokes; pastes = times pasted
        self.pastes = 0
        self.undo_stack = []
        self.redo_stack = []  # undone steps; a new drawing clears them
        self.redo_kept = []  # redo steps from before the last push_undo; a click that moves nothing restores them
        self.draft = None
        self.drag = None
        self.follow = None  # a click-started stroke, following the mouse until the next click
        self.arc_bend = False  # arc dragged start to end: its middle follows the mouse until a click
        self.dirty = False  # unsaved changes
        self.saved_name = None  # library shape it was opened from or saved as
        self.saved_stamp = None  # file stamp at open / save (shape_stamp); a different one = changed elsewhere
        self.sel = None  # selected stroke's index; a curve shows its handles
        self.picks = set()  # other selected strokes' indexes
        self.boxes = []  # kept select boxes [u0, v0, u1, v1]; a click outside clears them
        self.areas = []  # hand-coloured areas [u, v, colour]; colour 0 = empty
        self.area_pick = 1  # colour the Areas tool paints; 0 = empty
        self.hover = None
        self._area_cache = self._area_px = self._area_img = self._gap_cache = None
        self._settled = "[]"  # strokes as JSON when the areas last matched them
        self.stuck = None  # last stuck point: (kind, (u, v), pixels away); shown as a mark
        self.stuck_stroke = None  # moved stroke that stuck
        self.stuck2 = None  # second touch's mark, for a shape resting on two lines
        self.square_sides = [1, 2]  # side numbers lit; 1, 2 = at the mouse's corner
        self.guide = []  # where to point the mouse: ((u, v), [touched points moved through it])
        self._stick_cache = self._circle_cache = None
        self.knife = None  # Slice line being dragged: [start, end]
        self.drag_xy = None  # mouse at the last drag step; Shift / Ctrl act again there
        self.zoom = 1.0  # 1 = whole board fits the window
        self.center = [0.5, 0.5]  # board point at the window's middle; default = board middle
        self._pan = None
        self._panned = False  # middle button moved past a click's 3 px
        self.tool = tk.StringVar(value="poly")
        self.last_tool = "poly"  # tool a double right-click returns to (not Select)
        self.right_used = False  # last right-click acted on something; a quick next one isn't a double
        self.menu_wait = None  # pending right-click menu, until known not to be a double
        self.lasso_kind = tk.StringVar(value="free")  # Lasso's ▾ mode: free (drag) or poly (click points)
        traced(self, self.lasso_kind, lambda *_: self.drop_lasso(unfinished=True))
        self.grid_n = tk.StringVar(value="16")
        self.mirror = tk.StringVar(value=tr("drawer.mirror_off"))  # shown (translated) name; mirror_mode() maps it to a
        # key
        self.name = tk.StringVar()
        self._build()
        self.refresh_list()
        traced(self, self.tool, lambda *_: (self.drop_sel(), self.cancel_draft(), self.on_tool()))
        traced(self, self.grid_n, lambda *_: self.redraw())
        traced(self, self.mirror, lambda *_: self.redraw())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(500, lambda: app.tips.show("drawer", parent=self))

    def tool_topic(self):
        return DRAWER_TOOL_TOPICS.get(self.tool.get(), "drawer")

    def on_tool(self):
        self.hover = None
        self.set_board_cursor(self.board_cursor())  # a tool key pressed over the board: cursor updates at once
        if self.tool.get() != "select":
            self.last_tool = self.tool.get()
        if self.tool.get() != "lasso":
            self.drop_lasso()  # a lasso waiting for Enter is dropped with the tool
        if self.tool.get() == "areas":
            if not self.area_bar.winfo_manager():
                self.area_bar.pack(fill="x", pady=(8, 0), before=self.layers_box)
            self.draw_swatches()
            self.show_colours_count()
        elif self.area_bar.winfo_manager():
            self.area_bar.pack_forget()
        self.app.tips.show(self.tool_topic(), parent=self)

    def _build(self):
        bar = ttk.Frame(self, padding=(6, 4))
        bar.pack(fill="x")
        for key, label, hot in TOOLS:
            b = ttk.Radiobutton(bar, text=f"{label} ({hot.upper()})", value=key, variable=self.tool,
                                style="Toolbutton")
            b.pack(side="left", padx=1)
            tip = Tooltip(b, BY_ID[DRAWER_TOOL_TOPICS[key]]["tip"])
            if key == "lasso":  # button names the ▾ mode picked, like the main toolbar (user 2026-11-23)
                base = tip.text

                def named(*_, b=b, tip=tip, hot=hot, base=base):
                    name = tr("app.lasso_now_" + self.lasso_kind.get())
                    b.config(text=f"{name} ({hot.upper()})")
                    tip.set_text(tr("app.mode_now", name=name) + "\n" + base)
                self.lasso_kind.trace_add("write", named)
                named()
            if key == "lasso":  # ▾ modes; picking one selects the tool too
                from window.tool_picker import arrow_picture
                self._lasso_arrow = arrow_picture(self.scale)
                mb = ttk.Menubutton(bar, image=self._lasso_arrow, style="Toolbutton", takefocus=False)  # arrow image,
                # same as the drawing tools' arrows
                menu = tk.Menu(mb, tearoff=0)
                for mode in ("free", "poly"):
                    menu.add_radiobutton(label=tr("app.lasso_" + mode), value=mode, variable=self.lasso_kind,
                                         command=lambda: self.tool.set("lasso"))
                mb["menu"] = menu
                mb.pack(side="left", padx=(0, 1))
                Tooltip(mb, BY_ID[DRAWER_TOOL_TOPICS[key]]["tip"])
        bar = ttk.Frame(self, padding=(6, 0, 6, 4))
        bar.pack(fill="x")
        ttk.Label(bar, text=tr("drawer.grid")).pack(side="left", padx=(0, 4))
        grid = ttk.Combobox(bar, textvariable=self.grid_n, values=GRIDS, width=4, state="readonly")
        grid.pack(side="left")
        ttk.Label(bar, text=tr("drawer.mirror")).pack(side="left", padx=(12, 4))
        names = [tr("drawer.mirror_" + m) for m in MIRRORS]
        b = self.mirror_box = ttk.Combobox(bar, textvariable=self.mirror, values=names,
                                           width=max(map(len, names)) + 1, state="readonly")
        b.pack(side="left")
        Tooltip(b, tr("drawer.mirror_tip"))
        for box in (grid, b):  # after a pick, keys go back to the drawing
            box.bind("<<ComboboxSelected>>", lambda e: self.canvas.focus_set(), add="+")
        ttk.Button(bar, text=tr("drawer.clear"), command=self.clear).pack(side="left", padx=(12, 0))
        ttk.Button(bar, text=tr("drawer.reset_view"), command=self.reset_view).pack(side="left", padx=(12, 0))
        ttk.Button(bar, text=tr("drawer.help_f1"), command=self.open_help).pack(side="left", padx=(12, 0))

        side = self.build_side()
        box = ttk.LabelFrame(side, text=tr("drawer.shape_library"), padding=6)
        box.pack(fill="x")
        row = ttk.Frame(box)
        row.pack(fill="x")
        # several rows pick with Ctrl / Shift click, to delete together (user 2026-11-23)
        self.listbox = tk.Listbox(row, height=12, activestyle="none", exportselection=False, font=look.font(9),
                                  selectmode="extended")
        sb = ttk.Scrollbar(row, orient="vertical", command=self.listbox.yview)
        self.listbox.config(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="x", expand=True)
        sb.pack(side="left", fill="y")
        lb = self.listbox
        ListTip(lb, row_tip=self.row_tip, no_tip=lambda i: self.row_shape(i) is not None)  # no text tip on shape rows
        # (their picture shows instead)
        self.peek = peek_listbox(lb, self.scale, self.row_shape)  # picture of the shape under the mouse
        lb.bind("<ButtonPress-1>", self.list_press)
        lb.bind("<<ListboxSelect>>", lambda e: self.sync_library(), add="+")
        # a third quick click after the opening double-click does nothing (no slow-click rename)
        bind_double(lb, lambda e: (self.stop_slow_click(), self.open_selected()), lambda e: self.stop_slow_click())
        # list keys while the list has the keyboard; blue = list has it, grey = board has it (user, like Windows' file
        # lists)
        lb.bind("<Delete>", lambda e: (self.drag_cancel() or self.delete_selected(), "break")[1])  # Delete during a
        # drag only cancels the drag
        lb.bind("<Escape>", lambda e: "break" if self.drag_cancel() else None)
        lb.bind("<BackSpace>", lambda e: "break")
        lb.bind("<Return>", lambda e: (self.open_selected(), "break")[1])
        lb.bind("<F2>", lambda e: (self.start_rename(), "break")[1])
        lb.bind("<Right>", lambda e: (self.list_key_side(1), "break")[1])  # folders open / shut, like File Explorer
        lb.bind("<Left>", lambda e: (self.list_key_side(-1), "break")[1])
        lb.bind("<ButtonPress-3>", self.list_menu)  # control scheme: right-click = menu
        self.bind("<FocusIn>", self.catch_up, add="+")  # back from File Explorer: reload the list from disk
        lb.bind("<B1-Motion>", self.drag_motion, add="+")
        lb.bind("<ButtonRelease-1>", self.drag_release, add="+")  # runs after ListTip's own release handler
        lb.bind("<FocusIn>", lambda e: lb.config(selectbackground=look.LIST_HERE,
                                                 selectforeground=look.LIST_HERE_TEXT))
        lb.bind("<FocusOut>", lambda e: lb.config(selectbackground=LIST_AWAY, selectforeground=look.LIST_AWAY_TEXT))
        lb.config(selectbackground=LIST_AWAY, selectforeground=look.LIST_AWAY_TEXT)
        self.renaming = None  # the rename box while renaming
        self._slow_click = None
        btns = ttk.Frame(box)
        btns.pack(fill="x", pady=(4, 0))
        self.lib_buttons = {}
        for i, (key, cmd) in enumerate((("open", self.open_selected), ("delete", self.delete_selected),
                                        ("rename", self.start_rename), ("new", self.new))):
            b = self.lib_buttons[key] = ttk.Button(btns, text=tr("drawer." + key), command=cmd, width=1)
            b.grid(row=0, column=i, sticky="ew", padx=(4 if i else 0, 0))
            btns.columnconfigure(i, weight=1, uniform="lib")
            if key == "rename":
                Tooltip(b, tr("drawer.rename_tip"))
            if key in ("open", "rename"):
                greyed_why(b, tr("drawer.why_several_picked"))
        name = ttk.Frame(box)
        name.pack(fill="x", pady=(8, 0))
        ttk.Label(name, text=tr("drawer.name")).pack(side="left")
        ttk.Entry(name, textvariable=self.name).pack(side="left", fill="x", expand=True, padx=(5, 0))
        btns = ttk.Frame(box)
        btns.pack(fill="x", pady=(4, 0))
        ttk.Button(btns, text=tr("drawer.save"), command=self.save).pack(side="left")
        ttk.Button(btns, text=tr("drawer.use_on_the_piano_roll"), command=self.use).pack(side="right")
        btns = ttk.Frame(box)
        btns.pack(fill="x", pady=(4, 0))
        b = ttk.Button(btns, text=tr("drawer.export"), command=self.export)
        b.pack(side="left")
        Tooltip(b, tr("drawer.export_tip"))
        b = ttk.Button(btns, text=tr("drawer.import"), command=self.import_shared)
        b.pack(side="left", padx=4)
        Tooltip(b, tr("drawer.import_tip"))
        b = ttk.Button(btns, text=tr("drawer.new_folder"), command=self.new_folder)
        b.pack(side="right")
        Tooltip(b, tr("drawer.new_folder_tip"))
        row = ttk.Frame(side)
        row.pack(fill="x", pady=(8, 0))
        b = ttk.Button(row, text=tr("deform.button"), command=self.open_deform)
        b.pack(side="left")
        Tooltip(b, tr("deform.button_tip"))
        self.build_trace(side, row)  # tracing picture beside the Deform button
        self.pos_label = wrap_to_room(ttk.Label(side, text="", foreground=look.INFO, font=look.font(9),
                                                justify="left"))
        self.pos_label.pack(fill="x", pady=(8, 0))
        self.state_label = wrap_to_room(ttk.Label(side, text="", justify="left"))
        self.state_label.pack(fill="x", pady=(8, 0))
        # Areas tool colours: Empty, then 1 .. COLOURS
        self.area_bar = ttk.Frame(side)
        ttk.Label(self.area_bar, text=tr("drawer.area_colour")).pack(anchor="w")
        k = self.swatch = max(14, round(16 * self.scale))
        self.swatches = tk.Canvas(self.area_bar, width=1, height=k + 4,  # fills the panel width (draw_swatches fits
        # them in)
                                  highlightthickness=0, background=ttk.Style().lookup("TFrame", "background")
                                  or "SystemButtonFace", cursor="hand2")
        self.swatches.pack(fill="x", pady=(3, 0))
        self.swatches.bind("<Configure>", lambda e: self.draw_swatches())
        self.swatches.bind("<ButtonPress-1>", self.pick_swatch)
        self.swatches.bind("<Motion>", self.swatch_tip)
        self.swatches.bind("<Leave>", lambda e: self.pos_label.config(text=""))
        self.colours_used = wrap_to_room(ttk.Label(self.area_bar, text="", justify="left"))
        self.colours_used.pack(fill="x", pady=(3, 0))
        ttk.Button(self.area_bar, text=tr("drawer.areas_reset"), command=self.reset_areas).pack(anchor="w",
                                                                                              pady=(6, 0))
        self.build_layers(side)  # tool help is behind Help, not in this panel (user)

        self.canvas = tk.Canvas(self, bg=OFF_BOARD, highlightthickness=0, cursor="crosshair")
        self.canvas.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=(0, 6))
        self.board = KeptItems(self.canvas)  # items kept across redraws when unchanged
        c = self.canvas
        c.bind("<Configure>", lambda e: self.redraw())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        bind_double(c, self.on_double, self.on_press)
        c.bind("<Motion>", self.on_motion)
        c.bind("<Leave>", self.on_leave)
        bind_double_right(c, self.right_click, self.double_right)
        c.bind("<ButtonPress-2>", self.start_pan)
        c.bind("<B2-Motion>", self.pan_to)
        c.bind("<ButtonRelease-2>", self.on_middle_release)
        grab_while_panning(c)
        c.bind("<MouseWheel>", self.on_wheel)
        self.bind("<Key>", self.on_key)
        self.bind("<KeyRelease>", lambda e: e.keysym.lower() in MOD_KEYS and not self.deform_win
                  and self.mod_changed(e, False))
        self.bind("<F1>", lambda e: self.open_help())
        for keys, fn in ((UNDO_KEYS, self.undo), (REDO_KEYS, self.redo)):
            for k in keys:
                self.bind(k, self.hotkey(fn))
        for keys, fn in (("c C", self.copy), ("x X", self.cut), ("v V", self.paste), ("h H", lambda: self.flip(True)),
                         ("j J", lambda: self.flip(False)), ("Left", lambda: self.turn(False)),
                         ("Right", lambda: self.turn(True)), ("a A", self.pick_all)):  # Ctrl+A
            for k in keys.split():
                self.bind(f"<Control-{k}>", self.hotkey(fn))

    def build_side(self):
        """Side panel; scrolls when the layers list would get shorter than its least rows."""
        return self.make_side(int(300 * self.scale), "drawer")

    SIDE_SKIP = (tk.Listbox, ttk.Treeview)  # lists scroll themselves; the panel skips them

    def pick_all(self):
        """Ctrl+A: pick every pickable stroke (user 2026-11-23); a half-drawn line is dropped first."""
        if self.draft is not None:
            self.cancel_draft()
        self.tool.set("select")
        self.sel, self.picks, self.boxes = None, {i for i in range(len(self.strokes)) if self.pickable(i)}, []
        self.redraw()

    def hotkey(self, fn):
        """Shortcut wrapper: leaves text boxes alone."""
        def handler(e):
            if self.deform_win:  # Deform window open: copy, paste, flips wait
                return self.deform_key(e)  # Ctrl+Z / Ctrl+Y step the Deform window's own undo (user 2026-11-24)
            if isinstance(e.widget, (tk.Entry, ttk.Entry)):
                return None
            if e.widget is self.listbox and fn == self.pick_all:  # library list's own Ctrl+A: its rows only; the tool
            # and a half-drawn line stay
                self.sync_library()
                return "break"
            if (self.knife or self.erasing()) and fn not in (self.undo, self.redo):  # held Slice line or eraser box:
            # flip, turn, copy, paste wait; undo / redo drop it
                return "break"
            if (self.holding() or self.lasso_holding()) and fn not in (self.undo, self.redo, self.cut):  # held strokes:
            # flip, turn, copy, paste wait like the piano roll; cut is allowed (as Delete)
                return "break"
            fn()
            return "break"
        return handler

    # ------------------------------------------------------------ coordinates

    # Board u, v = 0..1, v up; the middle (0.5, 0.5) shows as 0, 0. Points outside are fine.

    def px(self):
        """Pixels per board width."""
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        return max(10, min(w, h) - 48 * self.scale) * self.zoom

    def to_screen(self, u, v):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()  # canvas size asked once; px() asks again
        k = max(10, min(w, h) - 48 * self.scale) * self.zoom
        return w / 2 + (u - self.center[0]) * k, h / 2 - (v - self.center[1]) * k

    def screen_points(self, pts):
        """Many (u, v) points to screen as [x0, y0, x1, y1, ...]; faster than to_screen for big drawings."""
        k, w, h = self.px(), self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
        cu, cv = self.center
        return [c for u, v in pts for c in (w + (u - cu) * k, h - (v - cv) * k)]

    def from_screen(self, x, y):
        k = self.px()
        return (self.center[0] + (x - self.canvas.winfo_width() / 2) / k,
                self.center[1] - (y - self.canvas.winfo_height() / 2) / k)

    def to_xy(self, p):
        return self.to_screen(*p)

    def from_xy(self, x, y):
        return list(self.from_screen(x, y))

    def event_pt(self, e, snap=True, stick=True):
        """Board point at the mouse: stuck to a near stroke (not rounded, so it stays on that line), else on the grid;
        Shift = free."""
        u, v = self.from_screen(e.x, e.y)
        self.stuck = None
        if snap and not e.state & SHIFT:
            self.stuck = self.stick_at(e.x, e.y) if stick else None
            n = int(self.grid_n.get())
            if self.stuck and self.stuck[0] == "line":  # mirror line: also snapped to the grid (user)
                kind, (su, sv), far = self.stuck
                if self.mirror_mode() in ("h", "both") and abs(su - 0.5) < 1e-9:
                    self.stuck = kind, (0.5, round(sv * n) / n), far
                elif self.mirror_mode() in ("v", "both") and abs(sv - 0.5) < 1e-9:
                    self.stuck = kind, (round(su * n) / n, 0.5), far
            if self.stuck:
                return list(self.stuck[1])
            u, v = round(u * n) / n, round(v * n) / n
        return [round(u, 5), round(v, 5)]

    def stick_view(self):
        """(k, ox, oy): screen x = ox + u * k, y = oy - v * k."""
        k = self.px()
        return (k, self.canvas.winfo_width() / 2 - self.center[0] * k,
                self.canvas.winfo_height() / 2 + self.center[1] * k)

    def stick_targets(self, skip=frozenset(), skip_pts=frozenset()):
        """sticky.Targets for the strokes, minus skipped and hidden ones; cached until they change."""
        skip = skip | frozenset(i for i in range(len(self.strokes)) if self.is_hidden(i))
        # skipped strokes are left out of the key: moved strokes change every step
        key = (json.dumps([st if i not in skip else None for i, st in enumerate(self.strokes)]), skip, skip_pts)
        if self._stick_cache is None or self._stick_cache[0] != key:
            boxes = [np.r_[p.min(0), p.max(0)] for p in (np.asarray(stroke_points(self.strokes[i]), float).reshape(-1, 2)
                     for i in range(len(self.strokes)) if i not in skip) if len(p)]
            self._stick_cache = (key, Targets(self.strokes, skip, skip_pts), np.array(boxes).reshape(-1, 4))
        return self._stick_cache[1]

    def near_others(self, line, reach):
        """Could the line ((N, 2) board points) reach another stroke's box? Call stick_targets first."""
        boxes = self._stick_cache[2]
        if not len(boxes):
            return False
        lo, hi = line.min(0) - reach, line.max(0) + reach
        return bool(((boxes[:, 0] <= hi[0]) & (boxes[:, 2] >= lo[0]) & (boxes[:, 1] <= hi[1])
                     & (boxes[:, 3] >= lo[1])).any())

    def stick_at(self, x, y):
        """Where screen spot (x, y) sticks, or None; skips the strokes and points being changed."""
        skip, skip_pts, extra_pts, extra_lines = set(), set(), [], []
        drag = self.drag
        if drag and drag[0] == "points":
            for a, b in drag[1]:
                st = self.strokes[a]
                if st["kind"] == "poly" and not has_formula(st) and not st.get("smooth"):
                    skip_pts.add((a, b))
                else:
                    skip.add(a)
        elif drag and drag[0] in ("pen", "corner"):
            skip.add(drag[1])
        for a, b in self.mirror_moving():  # mirrored partners move too
            st = self.strokes[a]
            if b is not None and st["kind"] == "poly" and not has_formula(st) and not st.get("smooth"):
                skip_pts.add((a, b))
            else:
                skip.add(a)
        draft = self.draft
        if draft and draft["kind"] == "poly" and self.tool.get() == "poly":
            extra_pts = draft["pts"][:-2]
            extra_lines = [extra_pts] if len(extra_pts) > 1 else []
        elif draft and draft["kind"] == "arc" and len(draft["pts"]) == 3 and not self.arc_bend:
            extra_pts = draft["pts"][:1]
        extra_lines = extra_lines + self.mirror_lines()
        return self.stick_targets(frozenset(skip), frozenset(skip_pts)).find(
            x, y, self.stick_view(), REACH * self.scale, extra_pts, extra_lines, grid=int(self.grid_n.get()))

    def circle_targets(self):
        """stick_targets for the Circle tool, mirror lines included."""
        base, lines = self.stick_targets(), self.mirror_lines()
        if self._circle_cache is None or self._circle_cache[:2] != (base, lines):
            self._circle_cache = (base, lines, base.with_lines(lines))
        return self._circle_cache[2]

    def guide_at(self, corner, touches, lines=()):
        """Circle guide: (corner, [touched shapes moved through it]); polyline = its straight stretch (corners over 20
        degrees end it); index -1, -2... = mirror lines."""
        out = []
        for (tu, tv), i in touches:
            pts = lines[-1 - i] if i < 0 else stroke_points(self.strokes[i])
            if i >= 0 and self.strokes[i]["kind"] == "poly" and len(pts) > 2:
                P = np.asarray(pts, float)
                j0 = j1 = min(range(len(P) - 1), key=lambda j: seg_dist((tu, tv), pts[j], pts[j + 1]))
                r = np.diff(P, axis=0)
                ln = np.hypot(r[:, 0], r[:, 1])
                straight = (r[:-1] * r[1:]).sum(1) >= BEND * ln[:-1] * ln[1:]  # pieces j and j + 1 in one stretch
                while j0 > 0 and straight[j0 - 1]:
                    j0 -= 1
                while j1 < len(straight) and straight[j1]:
                    j1 += 1
                pts = pts[j0:j1 + 2]
            out.append([(u + corner[0] - tu, v + corner[1] - tv) for u, v in pts])
        return corner, out

    def stuck_pieces(self):
        """Pieces ending at the stuck point, as (u, v) lists; shown purple (user). With Ctrl a square's corner may land
        off the mark; the mark stays at the mouse (user)."""
        st, drag = self.draft, self.drag
        if st:
            if st["kind"] == "poly" and self.tool.get() == "poly":
                return [st["pts"][-2:]]
            if st["kind"] == "poly" and self.tool.get() == "square":  # square resting: sides touching or by a corner
                runs = []  # side i = pts[i:i + 2]; touching sides form one run
                for i in self.square_sides:
                    if runs and runs[-1][-1] == i - 1:
                        runs[-1].append(i)
                    else:
                        runs.append([i])
                if len(runs) > 1 and runs[0][0] == 0 and runs[-1][-1] == 3:  # last side joins the first run
                # (wrap-around)
                    runs[0] = runs.pop() + runs[0]
                return [[st["pts"][i] for i in run] + [st["pts"][run[-1] + 1]] for run in runs]
            return [stroke_points(st)]
        if not drag:
            return []
        if drag[0] == "points":
            out = []
            for a, b in drag[1]:
                s = self.strokes[a]
                plain = s["kind"] == "poly" and not has_formula(s) and not s.get("smooth")
                out.append(s["pts"][max(b - 1, 0):b + 2] if plain else stroke_points(s))
            return out
        if drag[0] in ("pen", "corner"):
            return [stroke_points(self.strokes[drag[1]])]
        if drag[0] == "stroke" and self.stuck_stroke in drag[2]:  # the moved stroke that touches
            return [stroke_points(self.strokes[self.stuck_stroke])]
        return []

    def draw_pieces(self, pieces, width):
        for pts in pieces:
            coords = self.screen_points(pts)
            if len(coords) >= 4:
                long_line(self.board, coords, fill=STICK_LINE, width=width, capstyle="round", joinstyle="round")

    def stick_move(self, moving, du, dv):
        """Moved strokes {index: stroke when grabbed} by du, dv: returns the corrected (du, dv), or None. Points and
        lines stick to others (user); nearest touch wins."""
        partners = {k for k, _ in self.mirror_moving()}  # mirror partners move the other way too
        targets, view, best = self.stick_targets(frozenset(moving) | frozenset(partners)), self.stick_view(), None
        k, ox, oy = view
        two_best = None
        reach = REACH * self.scale / k
        for i, st in moving.items():
            line = stroke_points(st)
            if len(moving) > 1 and not self.near_others(np.asarray(line, float).reshape(-1, 2) + (du, dv), reach):
                continue
            keys = [p for _, p in key_points(st, line)]
            for u, v in keys:
                only = targets.near((u + du, v + dv), reach) if len(keys) > 8 else None  # with many points, check only
                # what's near (speed)
                if only is not None and not (only[0] or only[1]):
                    continue
                got = targets.find(ox + (u + du) * k, oy - (v + dv) * k, view, REACH * self.scale, only=only,
                                   grid=int(self.grid_n.get()))
                if got and got[0] == "line" and st["kind"] == "ellipse":
                    continue  # an ellipse's edge on a slanted line is a crossing, not a rest
                rank = got and (STICK_RANK[got[0]], -got[2])  # rank: point, then crossing, then line; nearest wins
                if got and (best is None or rank > best[2]):
                    best = got, (got[1][0] - u, got[1][1] - v), rank, i
            moved = [(u + du, v + dv) for u, v in line]
            for kind, at, far, (su, sv) in targets.touch_line(moved, view, REACH * self.scale):
                rank = STICK_RANK[kind], -far
                if best is None or rank > best[2]:
                    best = ("point" if kind == "on" else "line", at, far), (du + su, dv + sv), rank, i
            two = targets.rest_two(moved, view, REACH * self.scale / 2)  # resting on two lines uses half the reach
            # (user)
            if two and (two_best is None or two[1] < two_best[0][1]):
                two_best = two, i
        if two_best and (best is None or (STICK_RANK["two"], -two_best[0][1]) > best[2]):
            ((su, sv), far, (t1, t2)), i = two_best
            self.stuck2 = "line", t2, far
            best = ("line", t1, far), (du + su, dv + sv), None, i
        if best is None:
            return None
        self.stuck, self.stuck_stroke = best[0], best[3]
        return best[1]

    def perfect(self, start, pt):
        """pt moved so the box from start is square."""
        du, dv = pt[0] - start[0], pt[1] - start[1]
        m = max(abs(du), abs(dv))
        return [start[0] + (m if du >= 0 else -m), start[1] + (m if dv >= 0 else -m)]

    def open_help(self):
        open_help(self.app, self.tool_topic())

    def reset_view(self):
        self.zoom, self.center = 1.0, [0.5, 0.5]
        self.redraw()

    def on_wheel(self, e):
        """Zoom in / out around the mouse."""
        before = self.from_screen(e.x, e.y)
        self.zoom = min(64.0, max(0.05, self.zoom * (1.25 if e.delta > 0 else 0.8)))
        after = self.from_screen(e.x, e.y)
        self.center = [self.center[0] + before[0] - after[0], self.center[1] + before[1] - after[1]]
        self.redraw()

    def start_pan(self, e):
        self._pan = (e.x, e.y, list(self.center))
        self._panned = False

    def pan_to(self, e):
        if not self._pan:
            return
        x, y, (cu, cv) = self._pan
        if abs(e.x - x) > 3 or abs(e.y - y) > 3:
            self._panned = True  # past 3 px it's a pan, even if it comes back
        k = self.px()
        self.center = [cu - (e.x - x) / k, cv + (e.y - y) / k]
        self.redraw()

    def on_middle_release(self, e):
        """middle click near the selected curve: new anchor there (any tool)"""
        if (self._pan and not self._panned and abs(e.x - self._pan[0]) <= 3 and abs(e.y - self._pan[1]) <= 3
                and not self.draft):
            if self.lasso_middle(e):  # a waiting lasso loop gets the point instead
                return
            self.add_curve_anchor(e, near=12 * self.scale)

    def show_position(self, e):
        n = int(self.grid_n.get())
        u, v = self.from_screen(e.x, e.y)
        self.pos_label.config(text=tr("drawer.mouse_x_y_grid_squares_from", u=(u - 0.5) * n, v=(v - 0.5) * n))

    def on_key(self, e):
        k = e.keysym.lower()
        if k == "escape" and self.trace_escape():  # a tracing picture drag called off (drawer_trace)
            return "break"
        if self.deform_win:  # Deform window open: its keys go to it, Esc cancels it
            return self.deform_key(e)
        if isinstance(e.widget, (tk.Entry, ttk.Entry)):
            return
        if k in MOD_KEYS:
            return self.mod_changed(e, True)
        if self.lasso_key(e):  # Enter cuts / closes, Esc drops the loop, Backspace = last point
            return "break"
        if self.lasso_holding() and k in ("delete", "backspace"):  # a held loop keeps the strokes
            return "break"
        if k == "escape":
            self.cancel_draft()
        elif k == "return":
            self.finish_poly()
        elif k == "backspace" and self.draft_back():  # half-drawn Polyline / Arc: drop its last point
            pass
        elif k in ("delete", "backspace"):
            self.delete_selected_stroke()
        elif not e.state & CTRL:
            for tool, _, hot in TOOLS:
                if k == hot:
                    self.tool.set(tool)

    # ------------------------------------------------------------ editing

    def commit(self, pts=None):
        st, self.draft = self.draft, None
        if pts is not None:
            st = {"kind": "poly", "pts": pts}
        self.push_undo()
        new = self.with_copies(st)  # linked copies get the same edit, mirrored (user)
        self.strokes += new
        if st["kind"] == "curve":
            self.deselect()
            self.sel = len(self.strokes) - len(new) + next(k for k, s in enumerate(new) if s is st)  # the new curve is
            # selected
            # so its handles can be bent at once
        self.changed()

    def drop_sel(self):
        """Another tool picked: deselects it (Slice keeps it picked)."""
        if self.sel is not None and self.tool.get() == "slice":
            self.picks.add(self.sel)
        self.sel = None

    def slice_along(self, a, b):
        """Cuts the strokes crossed by line a-b and its mirror copies: picked ones, else all that can change."""
        picked = self.movable()
        idx = set(picked or [i for i in range(len(self.strokes)) if self.pickable(i)])
        self.cut_strokes([(ka, kb, idx) for ka, kb in self.knife_copies(a, b)], picked, "drawer.slice_nothing")

    def knife_copies(self, a, b):
        """Cut line a-b plus its mirror copies, without duplicates: [(a, b)]."""
        knives = [(list(a), list(b))]
        for fn in mirror_fns(self.mirror_mode()):
            k = (list(fn(*a)), list(fn(*b)))
            if not any(same_stroke({"kind": "poly", "pts": list(k)}, {"kind": "poly", "pts": list(q)}) for q in knives):
                knives.append(k)
        return knives

    def split_here(self, i, e):
        """Right-click Split here: cut open stroke i at its nearest spot (sticky point / crossing if in reach); Mirror
        cuts the copies too."""
        x, y = e.x, e.y
        self.event_pt(e)
        if self.stuck and self.stuck[0] in ("point", "cross"):  # grid snap would miss a slanted line (user)
            x, y = self.to_screen(*self.stuck[1])
        self.stuck = None
        pts = self.screen_points(stroke_points(self.strokes[i]))
        pts = list(zip(pts[::2], pts[1::2]))
        k = min(range(len(pts) - 1), key=lambda j: seg_dist((x, y), pts[j], pts[j + 1]))
        (ax, ay), (bx, by) = pts[k], pts[k + 1]
        dx, dy = bx - ax, by - ay
        ll = dx * dx + dy * dy or 1
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / ll))
        p = np.array(self.from_screen(ax + t * dx, ay + t * dy))
        n = np.array([-dy, -dx]) / math.sqrt(ll) * 1e-4  # across the piece; screen y goes down, board v up
        a, b = list(p - n), list(p + n)
        knives = [(a, b, {i})]
        for fn in mirror_fns(self.mirror_mode()):  # only the clicked stroke's own mirror copies get cut (user)
            m = self.map_stroke(self.strokes[i], fn, exact=True)
            copies = {j for j in range(len(self.strokes)) if self.pickable(j) and same_stroke(m, self.strokes[j])}
            if copies:
                knives.append((list(fn(*a)), list(fn(*b)), copies))
        self.cut_strokes(knives, [], "drawer.split_nothing")

    def cut_strokes(self, knives, picked, nothing, cutter=None, whole=None):
        """Cuts strokes by knives [(a, b, its strokes)]: uncut picked strokes stay picked, pieces don't (user). Lasso
        cutter: the pieces inside and whole strokes inside end up picked."""
        before = self.snap()
        self.keep_names()  # pieces shift the numbers: names stay as they are
        taken = set(self.layer_names())
        slack = 1.5 * self.scale / self.px()  # board units: a knife end on a curve lies a hair off it
        out, cut = [], set()
        for i, st in enumerate(self.strokes):
            pieces = (cutter(i, st) or [st]) if cutter else [st]
            # each knife judged on the stroke as it was; a closed one only by a full cut-through
            for ka, kb, idx in [k for k in knives or () if i in k[2] and slice_stroke(st, k[0], k[1], slack)]:
                pieces = [q for p in pieces for q in (slice_stroke(p, ka, kb, slack) or [p])]
            if len(pieces) > 1:
                lay = self.layer(i)
                base, num = lay["name"], 1
                m = re.fullmatch(r"(.*) \((\d+)\)", base)
                if m:
                    base, num = m.group(1), int(m.group(2))
                for n, p in enumerate(pieces):
                    name = lay["name"]
                    if n:
                        while f"{base} ({num})" in taken or num < 2:
                            num += 1
                        name = f"{base} ({num})"
                        taken.add(name)
                    p["layer"] = dict(lay, name=name)
                cut.add(i)
            out.append(pieces)
        if not cut:
            self.load_snap(before)
            if whole:  # Lasso: whole strokes inside are picked, not cut
                self.sel, self.picks, self.boxes = None, set(whole), []
                self.redraw()
                return self.pos_label.config(text=tr("drawer.lasso_whole"))
            self.pos_label.config(text=tr(nothing))
            return self.redraw()
        self.push_undo(before)
        links = {self.link_of(i)["id"]: self.link_of(i) for i in cut if self.link_of(i)}
        self.strokes, new_idx, k = [], set(), 0
        for i, pieces in enumerate(out):
            for p in pieces:
                inside = p.pop("_inside", False)
                if (inside or i in (whole or ()) and i not in cut) if cutter else (i in picked and i not in cut):
                    new_idx.add(k)
                self.strokes.append(p)
                k += 1
        ids = [self.next_link_id()]  # each piece gets only its own mirror piece's link
        for gid, link in links.items():
            self.link_up([s for s in self.strokes if ((s.get("layer") or {}).get("mirror") or {}).get("id") == gid],
                         link["ways"], link["at"], ids)
        self.sel, self.picks, self.boxes = None, new_idx, []
        self.changed()
        if cutter:
            self.pos_label.config(text=tr("drawer.lasso_cut"))

    # ------------------------------------------------------------ mirror

    def mirror_mode(self):
        """Mirror choice: "off", "h", "v" or "both" (left/right, top/bottom)."""
        names = [tr("drawer.mirror_" + m) for m in MIRRORS]
        box = getattr(self, "mirror_box", None)
        picked = box.current() if box is not None else -1  # index, since two choices can translate alike
        if not 0 <= picked < len(names) or names[picked] != self.mirror.get():  # the redraw watcher may not have run
        # yet
            picked = names.index(self.mirror.get()) if self.mirror.get() in names else 0  # fall back to the box's text
        return MIRRORS[picked]

    def mirrored(self, st):
        """A new stroke's mirror copies, skipping duplicates. Not rounded: a point stuck on a line stays on that line's
        mirrored copy."""
        out = []
        for fn in mirror_fns(self.mirror_mode()):
            m = self.map_stroke(st, fn, exact=True)
            if not any(same_stroke(m, s) for s in [st] + out):
                out.append(m)
        return out

    def mirror_lines(self):
        """Mirror lines as board point lists."""
        mode, far = self.mirror_mode(), 100
        return ([[[0.5, -far], [0.5, far]]] if mode in ("h", "both") else []) + \
               ([[[-far, 0.5], [far, 0.5]]] if mode in ("v", "both") else [])

    def mirror_end(self, pt, state):
        """Freehand end point near a mirror line snaps onto it so halves join (Shift = free)."""
        if state & SHIFT:
            return pt
        mode, k = self.mirror_mode(), self.px()
        u, v = pt
        if mode in ("h", "both") and abs(u - 0.5) * k < REACH:
            u = 0.5
        if mode in ("v", "both") and abs(v - 0.5) * k < REACH:
            v = 0.5
        return [u, v]

    def next_link_id(self, *more):
        """A Mirror link number no stroke (or extra stroke list) uses."""
        sts = list(self.strokes) + [s for ss in more for s in ss]
        return max([((s.get("layer") or {}).get("mirror") or {}).get("id", 0) for s in sts], default=0) + 1

    def link_up(self, sts, mode, at, ids):
        """Sets sts' mirror links in place: images share an id; mirror = {id, ways, at, way}; ids = [next free id]."""
        fns = list(zip(WAY_NAMES.get(mode, []), link_fns({"ways": mode, "at": at})))
        left = list(range(len(sts)))
        while left:
            a = left.pop(0)
            group, own = [(a, "")], False
            for name, fn in fns:
                m = self.map_stroke(sts[a], fn, exact=True)
                if same_stroke(m, sts[a]):
                    own = True
                    continue
                b = next((b for b in left if same_stroke(m, sts[b])), None)
                if b is not None:
                    group.append((b, name))
                    left.remove(b)
            for k, way in group:
                lay = {key: v for key, v in (sts[k].get("layer") or {}).items() if key != "mirror"}
                if len(group) > 1 or own:
                    lay["mirror"] = dict({"id": ids[0], "ways": mode, "at": list(at)},
                                         **({"way": way} if len(group) > 1 else {}))
                sts[k].pop("layer", None)
                if lay:
                    sts[k]["layer"] = lay
            ids[0] += 1

    def mirror_table(self):
        """{link number: strokes}; build once per action (costly on many strokes)."""
        table = {}
        for k in range(len(self.strokes)):
            link = self.link_of(k)
            if link:
                table.setdefault(link["id"], []).append(k)
        return table

    def mirror_mates(self, i, table=None):
        """Strokes linked to i by Mirror, i included ([i] if unlinked)."""
        link = self.link_of(i)
        if not link:
            return [i]
        return (table if table is not None else self.mirror_table()).get(link["id"], [i])

    def partners(self, i, table=None):
        """Linked strokes an edit on i reaches (not locked ones; hidden ones follow, user)."""
        if self.mirror_mode() == "off":
            return []
        return [k for k in self.mirror_mates(i, table) if k != i and not self.is_locked(k)]

    def with_partners(self, idx):
        """idx plus their linked strokes (not locked ones); used for delete / hide."""
        table = self.mirror_table()
        return sorted(set(idx) | {k for i in idx for k in self.partners(i, table)})

    def partner_fn(self, i, k):
        """Mirror taking stroke i onto k; None if either has no way (joined lines)."""
        a, b = self.link_of(i), self.link_of(k)
        if not (a and b and "way" in a and "way" in b):
            return None
        return way_fn(way_apart(a["way"], b["way"]), a["at"])

    def mirror_point(self, i, j):
        """Point j added to line i: a line that is its own mirror image gets the mirrored point too."""
        link = self.link_of(i)
        if self.mirror_mode() == "off" or not link:
            return
        pts = self.strokes[i]["pts"]
        before = dict(self.strokes[i], pts=pts[:j] + pts[j + 1:])
        for fn in link_fns(link):
            if not same_stroke(self.map_stroke(before, fn, exact=True), before) or not 0 < j < len(pts) - 1:
                continue
            q = list(fn(*pts[j]))
            if spot(q) == spot(pts[j]):  # on the mirror line already, so no extra point
                continue
            ends = {spot(fn(*pts[j - 1])), spot(fn(*pts[j + 1]))}
            for s in range(len(pts) - 1):
                if s not in (j - 1, j) and {spot(pts[s]), spot(pts[s + 1])} == ends:
                    pts.insert(s + 1, q)
                    j += s + 1 <= j
                    break

    def own_turn(self, i):
        """Mirror that lays curve i onto itself reversed (point j matches point len - 1 - j), or None. None for
        symmetric curves: they mirror themselves."""
        st, link = self.strokes[i], self.link_of(i)
        if self.mirror_mode() == "off" or not link or st["kind"] != "curve" or st.get("sym"):
            return None
        p = st["pts"]
        return next((fn for fn in link_fns(link) if all(spot(fn(*a)) == spot(b) for a, b in zip(p, p[::-1]))), None)

    def one_per_link(self, idx):
        """idx with one stroke per link (the selected one first); the rest are made from it."""
        seen, out = set(), []
        for i in sorted(idx, key=lambda i: i != self.sel):
            link = self.link_of(i)
            if link and link["id"] in seen:
                continue
            if link:
                seen.add(link["id"])
            out.append(i)
        return out

    def mirror_from(self, leads):
        """After a one-go edit on leads: linked strokes are re-mirrored (joined lines keep only role and colour)."""
        if self.mirror_mode() == "off":
            return
        done, table = set(leads), self.mirror_table()
        for i in leads:
            link = self.link_of(i)
            if not link:
                continue
            for k in self.partners(i, table):
                if k in done:
                    continue
                done.add(k)
                own, src = self.link_of(k), self.strokes[i]
                if "way" in link and "way" in own:
                    new = self.map_stroke(src, way_fn(way_apart(link["way"], own["way"]), link["at"]), exact=True)
                else:
                    new = {key: v for key, v in self.strokes[k].items() if key not in ("role", "colour")}
                    new.update({key: src[key] for key in ("role", "colour") if key in src})
                new.pop("layer", None)
                self.strokes[k] = dict(new, layer=self.strokes[k]["layer"])

    def unlink_mirror(self, i):
        """Unlink mirror: i and its linked strokes become unlinked."""
        self.push_undo()
        for k in self.mirror_mates(i):
            lay = {key: v for key, v in self.layer(k).items() if key != "mirror"}
            st = {key: v for key, v in self.strokes[k].items() if key != "layer"}
            self.strokes[k] = dict(st, layer=lay) if lay else st
        self.changed(settle=False)

    def mirror_again(self, i):
        """Replaces i's linked copies with new ones, as if just drawn (also for old or unlinked strokes)."""
        self.push_undo()
        self.keep_names()
        st = {key: v for key, v in self.strokes[i].items() if key != "layer"}
        lay = {key: v for key, v in self.layer(i).items() if key not in ("mirror", "name")}
        others = self.partners(i)  # locked copies stay
        new = self.with_copies(st)
        for s in new:  # hidden / locked like i; the first keeps its name
            s["layer"] = dict(lay, **s.get("layer", {}))
        if self.layer(i).get("name"):
            new[0]["layer"]["name"] = self.layer(i)["name"]
        self.strokes[i] = new[0]  # i stays in place in the list; copies go on top
        self.strokes += new[1:]
        self.deselect()
        self.remove_strokes(others, partners=False)
        self.changed()

    def with_copies(self, st):
        """A new stroke plus its mirror copies; halves on the mirror line are joined; all get one link (user)."""
        new = [st] + self.mirrored(st)
        if len(new) > 1:
            new = join_strokes(new)
        if self.mirror_mode() != "off":  # joined lines too: Both's halves copy each other
            self.link_up(new, self.mirror_mode(), [0.5, 0.5], [self.next_link_id()])
        return new

    def link_of(self, i):
        return self.layer(i).get("mirror")

    def plan_mirror(self):
        """Mirror plan for a drag, made first: returns (entries, whole, pinned). entries: stroke, point (None = box),
        link, [(fn, stroke, point)], axes kept, box before. whole: links moving together; pinned: per axis, a stroke is
        its own mirror."""
        if self.mirror_mode() == "off":
            return [], set(), (False, False)
        d = self.drag
        if d[0] == "points":
            direct = [a for a, _ in d[1]]
            lead = self.sel
        elif d[0] == "stroke":
            direct, lead = list(d[2]), d[4]
        else:
            direct, lead = [d[1]], d[1]
        direct = sorted(set(direct), key=lambda i: (i != lead, i))
        groups = {}
        for i, st in enumerate(self.strokes):
            link = self.link_of(i)
            if link:
                groups.setdefault(link["id"], []).append(i)
        whole = {g for g, ks in groups.items() if d[0] == "stroke" and set(ks) <= set(direct)}
        entries, pinned = [], [False, False]
        for i in direct:
            link = self.link_of(i)
            if not link or link["id"] in whole:
                continue
            members = [k for k in groups[link["id"]] if k == i or not self.is_locked(k)]
            fns = link_fns(link)
            st = self.strokes[i]
            if d[0] == "stroke":
                for name, fn in zip(WAY_NAMES[link["ways"]], fns):
                    if same_stroke(self.map_stroke(st, fn, exact=True), st):
                        pinned = [pinned[0] or "h" in name, pinned[1] or "v" in name]
            if st["kind"] == "ellipse":
                box = list(st["box"])
                targets, own, (cu, cv) = [], [False, False], link["at"]
                for fn in fns:
                    m, test = self.map_stroke(st, fn, exact=True)["box"], fn(cu + 1, cv + 1)
                    for k in members:
                        o = self.strokes[k]
                        if o["kind"] == "ellipse" and all(abs(a - b) < 1e-6 for a, b in zip(m, o["box"])):
                            if k != i:
                                targets.append((fn, k, None))
                            else:  # across the line: it stays on both sides
                                own = [own[0] or test[0] != cu + 1, own[1] or test[1] != cv + 1]
                entries.append((i, None, link, targets, own, box))
                continue
            turn = self.own_turn(i)  # a curve across the line: handles pair out with in, by number
            index = {}
            for k in members:
                o = self.strokes[k]
                for m, p in enumerate(o.get("pts", []) if k != i or not turn else []):
                    index.setdefault((spot(p), point_role(o, m)), []).append((k, m))
            cu, cv = link["at"]
            last = len(st.get("pts", [])) - 1
            for j, q in enumerate(st["pts"]):
                role = point_role(st, j)
                found = [(fn, k, m) for fn in fns for k, m in index.get((spot(fn(*q)), role), [])]
                found += [(turn, i, last - j)] if turn else []
                targets = [t for t in found if t[1:] != (i, j)]
                # a joint on the line stays on it so halves stay joined; a handle may leave it
                joint = role == 0 or len(targets) < len(found)
                keep = (joint and link["ways"] != "v" and abs(q[0] - cu) < 1e-6,
                        joint and link["ways"] != "h" and abs(q[1] - cv) < 1e-6)
                entries.append((i, j, link, targets, keep, None))
        if d[0] in ("points", "pen"):  # held points first; on a self-mirrored stroke the dragged side leads
            held = {}
            for a, b in (d[1] if d[0] == "points" else [d[1:3]]):
                held.setdefault(a, []).append(b)
            order = {i: n for n, i in enumerate(direct)}
            entries.sort(key=lambda e: (order[e[0]], min((abs(e[1] - b) for b in held.get(e[0], [])), default=0)
                                        if e[1] is not None else 0))
        return entries, whole, tuple(pinned)

    def mirror_moving(self):
        """(stroke, point) pairs the drag moved on the mirrored side so far; empty before it moves."""
        plan = getattr(self, "mplan", None)
        if not self.drag or not plan or plan[0] is not self.drag:
            return set()
        return {(k, m) for *_, targets, _, _ in plan[1] for _, k, m in targets}

    def mirror_drag(self, entries):
        """Applies a drag's changes mirrored onto linked strokes (entries from plan_mirror)."""
        done = set()
        for i, j, link, targets, keep, box in entries:
            if (i, j) in done:
                continue
            done.add((i, j))
            st, (cu, cv) = self.strokes[i], link["at"]
            if j is None:
                b = st["box"]
                for axis, c in ((0, cu), (1, cv)):
                    if keep[axis]:
                        lo, hi = axis, axis + 2  # the side the mouse moved sets the width
                        r = abs((b[lo] if abs(b[lo] - box[lo]) > abs(b[hi] - box[hi]) else b[hi]) - c)
                        b[lo], b[hi] = c - r, c + r
                for fn, k, _ in targets:
                    if (k, None) not in done:
                        done.add((k, None))
                        self.strokes[k] = dict(self.strokes[k], box=self.map_stroke(st, fn, exact=True)["box"])
                continue
            p = st["pts"][j]
            if keep[0]:
                p[0] = cu
            if keep[1]:
                p[1] = cv
            for fn, k, m in targets:
                if (k, m) not in done:
                    done.add((k, m))
                    self.strokes[k]["pts"][m] = list(fn(*p))

    def mirror_side(self, u, v):
        """Where the mirrored side is (faint grey): [u, v] -> bool; numpy arrays work."""
        mode = self.mirror_mode()
        return (mode in ("h", "both")) & (u > 0.5) | (mode in ("v", "both")) & (v < 0.5)

    def cancel_draft(self):
        self.drop_lasso(unfinished=True)  # a half-drawn loop goes; a waiting one stays
        self.let_go()  # a held stroke keeps its move, as on letting go
        if self.knife:  # a dropped Slice line cuts nothing
            self.knife = self.drag = None
        self.draft = None
        self.guide = []
        self.follow = None
        self.arc_bend = False
        self.redraw()

    def snap(self):
        """Strokes and areas as JSON, for undo."""
        return json.dumps([self.strokes, self.areas])

    def load_snap(self, text):
        self.strokes, self.areas = json.loads(text)

    def push_undo(self, before=None):
        """Adds an undo step (before = snap() taken earlier) and clears redo; the selection rides along."""
        self.undo_stack.append((before or self.snap(), self.sel_state()))
        del self.undo_stack[:-200]
        self.redo_kept, self.redo_stack = self.redo_stack, []

    def sel_state(self):
        """Selection for undo: the selected stroke, the picked ones, the select boxes."""
        return self.sel, sorted(self.picks), json.loads(json.dumps(self.boxes))

    def erasing(self):
        return bool(self.drag) and self.drag[0] == "erasebox"

    def drop_drag(self):
        """Ends a held drag first; a press that moved nothing leaves no undo step."""
        drag, self.drag = self.drag, None
        if (drag and drag[0] in ("pen", "corner", "points", "stroke") and self.undo_stack
                and self.undo_stack[-1][0] == self.snap()):
            self.undo_stack.pop()
            self.redo_stack = self.redo_kept

    def undo(self):
        if self.trace_holds_keys():  # Move / size picture ticked: the drawing stays, so undo does nothing.
            return
        if self.erasing():
            return
        if self.lasso_undo():  # Lasso loop: undo its own last edit; with none, the loop goes.
            return
        if self.draft or self.knife:
            return self.cancel_draft()
        self.drop_drag()
        self.restore(self.undo_stack, self.redo_stack)

    def redo(self):
        if self.trace_holds_keys():
            return
        if self.erasing() or self.lasso_holding():
            return
        if self.lasso:
            return self.lasso_redo()
        if self.draft or self.knife:
            return self.cancel_draft()
        self.drop_drag()
        self.restore(self.redo_stack, self.undo_stack)

    def restore(self, src, dst):
        """Swaps the drawing and selection with the top entry of src; the old state goes to dst."""
        if not src:
            return self.redraw()  # Nothing to undo: redraw, which drops a select box.
        dst.append((self.snap(), self.sel_state()))
        snap, (self.sel, picks, self.boxes) = src.pop()
        self.load_snap(snap)
        self.picks = set(picks)
        self.changed(settle=False)

    def clear(self):
        if self.strokes or self.areas:
            self.push_undo()
            self.strokes, self.areas = [], []
            self.changed()

    def changed(self, settle=True):
        """After any change. settle: coloured areas follow the lines (custom.settled_areas); off after drags, undo /
        redo, and moves that carry the colours along."""
        bare = self.bare()  # hidden strokes count too: hiding one doesn't merge the areas it splits
        now = json.dumps(bare)
        if settle and self.areas and self._settled is not None and self._settled != now:
            frame = AREA_FRAME
            self.areas = settled_areas({"strokes": json.loads(self._settled), "pts": frame, "areas": self.areas},
                                       {"strokes": bare, "pts": frame, "areas": self.areas})
        self._settled = now
        self.dirty = True
        if self.sel is not None and self.sel >= len(self.strokes):
            self.sel = None
        self.picks = {i for i in self.picks if i < len(self.strokes)}
        if not self.chosen():
            self.boxes = []
        self.redraw()

    # ------------------------------------------------------------ library

    def list_press(self, e):
        """Folder arrow opens / shuts it; a click on an already picked name starts a rename after the double-click
        time."""
        self.stop_slow_click()
        if menu_click(e):  # a click that only closed the right-click menu
            return "break"
        lb = self.listbox
        i = lb.nearest(e.y)
        box = lb.bbox(i)
        if box and box[1] <= e.y < box[1] + box[3] and not e.state & 0x5 and self.on_arrow(i, e.x):
            self.toggle_folder(self.rows[i])
            return "break"
        slow = box and box[1] <= e.y < box[1] + box[3] and lb.curselection() == (i,) and self.focus_get() is lb
        if slow:
            self._slow_click = self.after(DOUBLE_CLICK_MS, self.start_rename)
        if box and box[1] <= e.y < box[1] + box[3]:
            return self.drag_press(e, i)  # dragging picked rows onto a folder moves them there

    def stop_slow_click(self):
        if self._slow_click:
            self.after_cancel(self._slow_click)
            self._slow_click = None

    def start_rename(self, text=None):
        """Opens a box over the picked name; text: start value instead of the name."""
        self._slow_click = None
        row = self.picked_row()
        if not row or self.renaming:
            return
        name = text if text is not None else row["name"]
        if row["kind"] == "built":
            messagebox.showinfo(tr("drawer.spiderweb"), tr("drawer.is_built_in_rename", name=name), parent=self)
            return
        lb = self.listbox
        i = lb.curselection()[0]
        lb.see(i)
        lb.update_idletasks()
        x, y, w, h = lb.bbox(i)
        box = self.renaming = ttk.Entry(lb)
        box.old, box.row = row["name"], row
        font = tkfont.Font(font=lb.cget("font"))  # measure the indent and the folder arrow
        x += font.measure(INDENT * row["depth"] + (OPEN if row["kind"] == "folder" else ""))
        box.insert(0, name)
        box.select_range(0, "end")
        box.icursor("end")
        box.place(x=x, y=y - 3, relwidth=1, width=-x, height=h + 6)  # x: past the indent
        box.focus_set()
        box.bind("<Return>", lambda e: (self.end_rename(True), lb.focus_set(), "break")[2])
        box.bind("<Escape>", lambda e: (self.end_rename(False), lb.focus_set(), "break")[2])
        box.bind("<FocusOut>", lambda e: self.end_rename(True))

    def end_rename(self, keep):
        """Removes the rename box; keep=False drops the typed name."""
        box, self.renaming = self.renaming, None
        if not box:
            return
        old, new, row = box.old, clean_name(box.get()), box.row
        typed = box.get()
        box.destroy()
        if row["kind"] == "folder":
            return self.finish_folder_rename(row, typed, keep)
        if not keep or not new or new == old:
            return
        marked = row["same"] is not None  # a second file with this name: only that file changes
        if (new.lower() != old.lower() or marked) and new.lower() in (n.lower() for n in library_names()):
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.rename_taken", name=new), parent=self)
            return
        here = not marked and (self.saved_name or "").lower() == old.lower()  # the drawing open here is the one renamed
        fresh = here and not self.changed_elsewhere()
        try:
            rename_shape(old, new, row["path"])
        except ValueError:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.couldn_t_read_the_shape", name=old), parent=self)
            return
        except OSError as e:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.couldn_t_rename", e=e), parent=self)
            return
        if here:
            self.saved_name = new
            self.saved_stamp = shape_stamp(new) if fresh else None
            if clean_name(self.name.get()).lower() == old.lower():
                self.name.set(new)
        app = self.app
        if not marked and app.custom_shape.lower() == old.lower():  # Custom shape tool uses it: follow the rename
            app.custom_shape = new
            app.schedule_autosave()
        app.sync_custom()  # refresh the "not in the library" marks on placed shapes
        self.refresh_list(select=new)

    def keep_changes(self):
        """True if the drawing may be thrown away (saved, or the user says so)."""
        return not (self.dirty and self.strokes) or messagebox.askyesno(
            tr("drawer.spiderweb"), tr("drawer.the_current_drawing_isn_t_saved"), parent=self)

    def may_quit(self):
        """Closing: True if saved or the user says close anyway; shows the drawer first."""
        if not (self.dirty and self.strokes):
            return True
        self.deiconify()
        self.lift()
        return messagebox.askyesno(tr("drawer.spiderweb"), tr("drawer.unsaved_quit"), icon="warning", default="no",
                                   parent=self)

    def open_selected(self):
        """Enter / double-click: a shape opens here; a folder opens or shuts."""
        row = self.picked_row()
        if row and row["kind"] == "folder":
            return self.toggle_folder(row)
        if row and row["same"] is not None:  # the name is held by another file: saving would overwrite it
            messagebox.showinfo(tr("drawer.spiderweb"), tr("drawer.same_name_open", name=row["name"],
                                folder=row["same"] or tr("drawer.top_folder")), parent=self)
            return
        name = self.picked()
        if not name or not self.keep_changes():
            return
        strokes, areas = load_drawing(name, layers=True)  # keeps hidden strokes, names, locks and groups
        if strokes is None:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.couldn_t_read_the_shape", name=name), parent=self)
            return
        self.open_shape(name, strokes, areas)

    def open_shape(self, name, strokes, areas=()):
        self.follow, self.arc_bend, self.knife, self.drag = None, False, None, None  # a half-drawn stroke is dropped
        self.strokes, self.undo_stack, self.draft = strokes, [], None
        self.deselect()
        self.areas = [list(a) for a in areas]
        self._settled = json.dumps(self.bare())
        self.redo_stack, self.redo_kept = [], []
        self.name.set(name)
        self.saved_name = name or None
        self.saved_stamp = shape_stamp(name) if name else None
        self.dirty = False
        self.redraw()

    def new(self):
        if self.keep_changes():
            self.open_shape("", [], [])

    def delete_selected(self):
        """Deletes the picked shapes, one question for all; built-in ones stay. Folders go to delete_with_folders."""
        if any(r["kind"] == "folder" for r in self.picked_rows()):
            return self.delete_with_folders()
        rows = [r for r in self.picked_rows() if r["kind"] != "folder"]
        names = [r["name"] for r in rows]
        if not names:
            return
        files = [r for r in rows if r["path"]]  # each file goes: two files may share a name
        gone = [r["name"] for r in files]
        if not gone:
            text = (tr("drawer.is_built_in_and_can_t", name=names[0]) if len(names) == 1
                    else tr("drawer.all_built_in"))
            messagebox.showinfo(tr("drawer.spiderweb"), text, parent=self)
            return
        if len(names) == 1:
            name = names[0]
            back = (tr("drawer.the_built_in_comes_back_in", built_in_name=built_in_name(name))
                    if built_in_name(name) else "")
            ask = tr("drawer.delete_from_the_library_shapes_already", name=name) + back
        else:
            ask = trn("drawer.delete_several", len(gone), n=len(gone))
            if len(gone) < len(names):
                ask += trn("drawer.delete_several_built_in", len(names) - len(gone), n=len(names) - len(gone))
            if any(built_in_name(n) for n in gone):
                ask += tr("drawer.delete_several_back")
        if not messagebox.askyesno(tr("drawer.spiderweb"), ask, icon="warning", parent=self):
            return
        app, failed, deleted = self.app, None, []
        for row in files:
            name = row["name"]
            try:  # to the Recycle Bin (user 2026-11-24); with no bin, asked, then for good
                if not self.bin_shape(row):
                    continue
            except OSError as e:
                failed = failed or e
                continue
            deleted.append(name)
            self.shape_gone(name)
        if failed:
            messagebox.showerror(tr("drawer.spiderweb"), delete_error(failed), parent=self)
        if deleted:
            app.sync_custom()  # refresh the "not in the library" marks
        self.refresh_list()

    def shape_gone(self, name):
        """Shape file deleted: if no other file has the name, the open drawing is unsaved and Custom shape goes back to
        Circle (user)."""
        app = self.app
        if shape_path(name):  # another file still has the name: nothing else to do
            return
        if name.lower() == (self.saved_name or "").lower():  # the drawing open here is no longer saved
            self.saved_name = self.saved_stamp = None
            self.dirty = True
            self.redraw()
        if app.custom_shape.lower() == name.lower() and not app.custom_template(app.custom_shape):
            app.custom_shape = "Circle"  # Custom shape tool used it: back to Circle (user)
            app.schedule_autosave()
            app.status.config(text=tr("drawer.deleted_in_use", name=name))

    def save(self):
        """Saves under the name box's name; returns it, or None if not saved."""
        name = clean_name(self.name.get())
        if not self.strokes:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.draw_something_first"), parent=self)
            return None
        if not name:  # no name: asks, "Shape n" filled in (user 2026-11-23)
            from tkinter import simpledialog
            have = {n.lower() for n in library_names()}
            n = 1
            while tr("drawer.shape_n", n=n).lower() in have:
                n += 1
            name = clean_name(simpledialog.askstring(tr("drawer.spiderweb"), tr("drawer.name_ask"), parent=self,
                                                     initialvalue=tr("drawer.shape_n", n=n)) or "")
            if not name:
                return None
        taken = name.lower() in (n.lower() for n in library_names())
        if taken and name.lower() != (self.saved_name or "").lower():
            if not messagebox.askyesno(tr("drawer.spiderweb"),
                                       tr("drawer.is_already_in_the_library_replace", name=name), parent=self):
                return None
        elif taken and self.changed_elsewhere():  # also a change from the piano roll's save
            if not messagebox.askyesno(tr("drawer.spiderweb"), tr("drawer.changed_elsewhere", name=name),
                                       icon="warning", parent=self):
                return None
        try:  # as drawn, layers and all; joining happens when placed
            save_shape(name, self.strokes, self.areas, folder=self.save_folder())
        except OSError as e:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.couldn_t_save", e=e), parent=self)
            return None
        self.name.set(name)
        self.saved_name = name
        self.saved_stamp = shape_stamp(name)
        self.dirty = False
        self.refresh_list(select=name)
        self.redraw()
        self.app.sync_custom()  # refresh the "not in the library" marks
        return name

    def export(self):
        """Copies the drawing as one shared text line (share.py)."""
        name = clean_name(self.name.get())
        if not self.strokes:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.draw_something_first"), parent=self)
            return
        if not name:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.give_the_shape_a_name_first"), parent=self)
            return
        line = drawing_line(name, self.strokes, self.areas)
        if not put_text(line):
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.clipboard_busy"), parent=self)
            return
        self.app.remember_clip()  # so Ctrl+V on the piano roll ignores it
        messagebox.showinfo(tr("drawer.spiderweb"), tr("drawer.exported", name=name) +
                            (tr("drawer.exported_long", chars=len(line)) if len(line) > LONG_LINE else ""),
                            parent=self)

    def import_shared(self):
        """Shared text becomes a new library shape; a taken name gets " (2)", " (3)". The open drawing stays."""
        text = get_text()
        if text is None:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.clipboard_busy"), parent=self)
            return
        try:
            got = unpack(text)
            if got["kind"] != "drawing":
                messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.import_shapes"), parent=self)
                return
            old, strokes, areas = read_drawing(got)
        except ShareError as e:
            messagebox.showerror(tr("drawer.spiderweb"), tr(f"drawer.import_{e.why}"), parent=self)
            return
        old = clean_name(old) or tr("drawer.imported_shape")
        name = free_name(old)
        try:
            save_shape(name, strokes, areas, folder=self.save_folder())
        except OSError as e:
            messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.couldn_t_save", e=e), parent=self)
            return
        self.refresh_list(select=name)
        made = made_by(got)  # a heads-up if another Spiderweb version made it
        messagebox.showinfo(tr("drawer.spiderweb"), (tr("drawer.imported", name=name) if name == old else
                            tr("drawer.imported_as", name=name, old=old)) +
                            ("\n\n" + tr(f"share.made_{made[0]}", version=made[1]) if made else ""), parent=self)

    def changed_elsewhere(self):
        """True if the shape open here was changed or deleted since it was opened or saved here."""
        return bool(self.saved_name) and shape_stamp(self.saved_name) != self.saved_stamp

    def use(self):
        if self.strokes and not self.shown_idx():
            messagebox.showerror(tr("drawer.spiderweb"), tr("layers.all_hidden"), parent=self)
            return
        same =(self.saved_name and clean_name(self.name.get()) == self.saved_name and not self.dirty
                and not self.changed_elsewhere())
        name = self.saved_name if same else self.save()
        if name:
            self.app.use_custom(name)

    def close(self):
        if self.deform_win is not None:  # put a Deform being tried back first
            self.deform_win.cancel()
        if self.keep_changes():
            self.app.drawer = None
            self.destroy()

    # ------------------------------------------------------------ drawing

    def redraw(self):
        self.show_colours_count()
        c = self.board  # items unchanged since last time stay (canvas_keep)
        c.begin()
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        (x0, y0), (x1, y1) = self.to_screen(0, 1), self.to_screen(1, 0)
        img = self.area_image(cw, ch) if cw > 1 and ch > 1 else None
        if img is None and cw > 1 and ch > 1:  # no area colours: the board with the tracing picture
            img = self.trace_image(cw, ch)
        if img is not None:  # the board picture: area colours and / or the tracing picture
            c.create_image(0, 0, image=img, anchor="nw")
        else:
            c.create_rectangle(x0, y0, x1, y1, fill=BOARD, outline="")
            mode = self.mirror_mode()  # Mirror: the copy side, faint grey
            for on, (u0, v0, u1, v1) in ((mode in ("h", "both"), (0.5, 0, 1, 1)),
                                         (mode in ("v", "both"), (0, 0, 1, 0.5))):
                if on:
                    c.create_rectangle(*self.to_screen(u0, v1), *self.to_screen(u1, v0), fill=look.MIRROR_SIDE,
                                       outline="")
        # Grid lines; only the quarters when lines are too close.
        n = int(self.grid_n.get())
        k = self.px() / n  # pixels per grid square
        major = n // 4 if n % 4 == 0 else n
        step = 1 if k >= 5 else major if k * major >= 5 else None
        (u_lo, v_hi), (u_hi, v_lo) = self.from_screen(0, 0), self.from_screen(cw, ch)
        if step:
            for lo, hi, vertical in ((u_lo, u_hi, True), (v_lo, v_hi, False)):
                i = math.ceil(lo * n / step) * step
                while i <= hi * n:
                    if i * 2 == n:
                        color = look.BOARD_MIDDLE  # the middle line, its own colour
                    else:
                        color = look.BOARD_GRID_MAJOR if i % major == 0 else look.BOARD_GRID
                    if vertical:
                        x = self.to_screen(i / n, 0)[0]
                        c.create_line(x, 0, x, ch, fill=color)
                    else:
                        y = self.to_screen(0, i / n)[1]
                        c.create_line(0, y, cw, y, fill=color)
                    i += step
        c.create_rectangle(x0, y0, x1, y1, outline=look.BOARD_EDGE)
        self.trace_outline(c)  # Move / size picture: its edge and corners
        mode, mx, my = self.mirror_mode(), *self.to_screen(0.5, 0.5)  # Mirror: thin centre lines
        for on, coords in ((mode in ("h", "both"), (mx, 0, mx, ch)), (mode in ("v", "both"), (0, my, cw, my))):
            if on:
                c.create_line(*coords, fill=look.MIRROR_LINE, width=max(2, round(2 * self.scale)))
        w = max(2, round(2 * self.scale))
        gaps = self.gaps()
        shown_idx = self.shown_idx()
        closed = any(not role_of(self.strokes[i]) for i in shown_idx) and not gaps
        chosen = set(self.chosen())
        for i in shown_idx:  # formula strokes: the plain original path, dashed
            st = self.strokes[i]
            if st["kind"] != "ellipse" and has_formula(st):
                self.draw_stroke(plain_stroke(st), look.ORIGIN_PICKED if i in chosen else look.ORIGIN, 1, dash=(6, 4))
        for i in shown_idx:  # roles get dashes; cut lines are thin
            st = self.strokes[i]
            role = role_of(st)
            color = (look.STROKE_PICKED if i in chosen else
                     look.readable(SLOT_COLORS[(colour_of(st) - 1) % len(SLOT_COLORS)][1])
                     if colour_of(st) else STROKE_COLOR)
            if role == "cut":
                self.draw_stroke(st, color, max(1, round(self.scale)), dash=(6, 4))  # thin, since Windows draws thick
                # dotted lines solid
            else:
                self.draw_stroke(st, color, w + (1 if i in chosen else 0), dash=(12, 4) if role else None)
        pieces = self.stuck_pieces() if self.stuck else []
        if not self.draft:
            self.draw_pieces(pieces, w + 1)
        s = self.scale
        r, h = 4 * s, 3.5 * s
        sel = self.strokes[self.sel] if self.sel is not None and self.pickable(self.sel) else None
        curve = sel if sel and sel["kind"] == "curve" and not self.deform_win else None
        points = self.tool.get() == "select" and not self.deform_win  # no points while Deform is open
        if curve:  # curve handle lines: blue on white
            for width, color in ((max(3, round(3.5 * s)), look.HANDLE_FILL), (max(1, round(1.5 * s)), look.HANDLE)):
                for a, b in handle_lines(curve["pts"]):
                    c.create_line(*self.to_screen(*a), *self.to_screen(*b), fill=color, width=width)
        if points:  # stroke ends and ellipse corners as squares
            for i, j, u, v in self.handles():
                if not self.is_pen_point(i, j):
                    x, y = self.to_screen(u, v)
                    c.create_rectangle(x - h, y - h, x + h, y + h, fill=look.HANDLE_FILL,
                                       outline=look.POINT_PICKED if i in chosen else look.HANDLE)
        if curve:  # curve handle dots and anchors, any tool
            for j, kind in pen_handles(curve["pts"]):
                x, y = self.to_screen(*curve["pts"][j])
                if kind == "ctrl":
                    q = r + 0.5 * s
                    c.create_oval(x - q, y - q, x + q, y + q, fill=look.HANDLE, outline=look.HANDLE_FILL,
                                  width=max(1, round(s)))
                elif kind == "anchor":
                    q = r + 1.5 * s
                    c.create_oval(x - q, y - q, x + q, y + q, fill=look.HANDLE_FILL, outline=look.HANDLE,
                                  width=max(2, round(2 * s)))
        for u, v in (end for path in gaps for end in (path[0], path[-1])):
            x, y = self.to_screen(u, v)
            c.create_oval(x - r, y - r, x + r, y + r, fill=look.OPEN_END, outline=look.OPEN_END_EDGE)
        if self.draft:
            for st in [self.draft] + self.mirrored(self.draft):  # mirror copies follow the draft live
                self.draw_stroke(st, look.DRAFT_LINE, w)
            self.draw_pieces(pieces, w + 1)
            self.draw_draft_points(r, h)
        if self.knife:  # Slice line, red dashed, with its mirror copies
            a, b = self.knife
            for p, q in [(a, b)] + [(fn(*a), fn(*b)) for fn in mirror_fns(self.mirror_mode())]:
                c.create_line(*self.to_screen(*p), *self.to_screen(*q), fill=look.CUT, width=max(1, round(s)),
                              dash=(6, 4))
        for spot, lines in self.guide if self.draft else []:  # the stick point: dotted ring with a dot inside
            # faint dotted copies of the touched strokes (thin: Windows draws thick dotted lines solid)
            x, y = self.to_screen(*spot)
            q, p = 7 * s, 2 * s
            for line in lines:
                coords = self.screen_points(line)
                if len(coords) >= 4:
                    c.create_line(*coords, fill=look.STICK_GUIDE, width=max(1, round(s)), dash=(2, 4))
            c.create_oval(x - q, y - q, x + q, y + q, outline=STICK_COLOR, width=max(1, round(s)), dash=(2, 3))
            c.create_oval(x - p, y - p, x + p, y + p, fill=STICK_COLOR, outline="")
        if self.chosen() and points:
            for box in self.screen_boxes():
                c.create_rectangle(*box, outline=look.HANDLE, width=max(1, round(s)), dash=(4, 2))
        if self.drag and self.drag[0] in ("boxsel", "erasebox"):
            c.create_rectangle(*self.drag[1:5], outline=look.HANDLE if self.drag[0] == "boxsel" else look.ERASE_BOX,
                               width=max(1, round(s)), dash=(4, 2))
        for kind, (u, v), _ in [m for m in (self.stuck, self.stuck and self.stuck2) if m]:  # where a point sticks: two
        # marks if on two lines
            # square: point; X: crossing; diamond: line
            x, y = self.to_screen(u, v)
            q, lw = 6 * s, max(2, round(2 * s))
            if kind == "point":
                c.create_rectangle(x - q, y - q, x + q, y + q, outline=STICK_COLOR, width=lw)
            elif kind == "cross":
                c.create_line(x - q, y - q, x + q, y + q, fill=STICK_COLOR, width=lw)
                c.create_line(x - q, y + q, x + q, y - q, fill=STICK_COLOR, width=lw)
            else:
                c.create_polygon(x, y - q, x + q, y, x, y + q, x - q, y, fill="", outline=STICK_COLOR, width=lw)
        if self.deform_win:  # Deform's marks on top
            self.deform_win.draw_marks(c)
        c.finish()
        self.draw_lasso()  # lasso loop, drawn on top
        hidden = len(self.strokes) - len(shown_idx)
        if not self.strokes:
            text = tr("drawer.nothing_drawn_yet")
        elif not shown_idx:
            text = tr("layers.all_hidden_state")
        elif all(role_of(self.strokes[i]) for i in shown_idx):
            amap = self.area_info()[0] if self.areas else None  # a hand-coloured area counts as filled
            closed = amap is not None and bool((self.area_paint(amap) > 0).any())
            text = tr("drawer.only_coloured_filled" if closed else "drawer.nothing_to_fill")
        elif closed:
            text = tr("drawer.closed_shape_empty_fill_and_spam")
        elif len(gaps) == 1:
            text = tr("drawer.one_gap_red_dots_fill_and")
        else:
            text = tr("drawer.open_ends_red_dots_fill_and")
        if hidden and shown_idx:  # warn that hidden strokes are left out (user)
            text += "\n" + tr("layers.hidden_warn", n=hidden)
            closed = False
        if self.dirty and self.strokes:
            text += tr("drawer.not_saved_yet")
        self.state_label.config(text=text, foreground=look.GOOD if closed else look.WARN_DARK)
        self.sync_layers()

    def draw_draft_points(self, r, h):
        """Corner dots on the stroke being drawn; the arc's middle one is round. Not for freehand."""
        st, c, s = self.draft, self.board, self.scale
        if self.drag and self.drag[0] == "free":
            return
        if st["kind"] == "ellipse":
            u0, v0, u1, v1 = st["box"]
            pts = [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]
        else:
            pts = [st["pts"][0], st["pts"][-1]] if st["kind"] == "curve" else st["pts"]
        for j, (u, v) in enumerate(pts):
            x, y = self.to_screen(u, v)
            if st["kind"] == "arc" and j == 1 and len(pts) == 3:
                q = r + 1.5 * s
                c.create_oval(x - q, y - q, x + q, y + q, fill=look.HANDLE_FILL, outline=look.HANDLE, width=max(2, round(2 * s)))
            else:
                c.create_rectangle(x - h, y - h, x + h, y + h, fill=look.HANDLE_FILL, outline=look.DRAFT_LINE,
                                   width=max(1, round(s)))

    def draw_stroke(self, st, color, width, dash=None):
        coords = self.screen_points(stroke_points(st))
        if len(coords) >= 4:
            long_line(self.board, coords, fill=color, width=width, capstyle="round", joinstyle="round", dash=dash)
        elif coords:
            x, y = coords
            self.board.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline=color)
