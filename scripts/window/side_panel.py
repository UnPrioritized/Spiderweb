"""The side panel of the main window and the drawer (ScrollingSide): scrolls when its rows don't fit, and the line
between it and the piano roll (the drawer's board) drags it wider or narrower (user 2026-11-09; PLAN.md). PaneGrips:
the same line between the piano roll and the panes under it."""

import time
import tkinter as tk
from tkinter import font as tkfont, ttk

from files import settings
from files.lang import tr
from window.widgets import bind_double  # control scheme: double-clicks pair up
from window import look
from window.widgets import Tooltip

GRIP = 8  # px at 100 %: the grab strip around the line (user: all of it grabs)
LINE = 2  # px at 100 %
LEAST = 120  # px at 100 %: narrowest a drag goes (narrower snaps shut)
ROOM_LEFT = 240  # px at 100 %: room kept for the piano roll beside a wide panel
NEED_WAIT_MS = 60  # ms: needed width checked this long after rows show (a burst counts once)
NEED_SAMPLE = ("app.new_shape_defaults", "app.velocity", "app.last_note")
SNAP_SHARE = 1 / 3  # share of the no-cut width; dragged narrower, the panel snaps shut (user)
STRIP = 20  # px at 100 %: the shut panel's strip (user: a button all along)
STRIP_GAP = 3  # px at 100 %: room between the strip and the window's edge
DRAG_START = 4  # px: a press moving less than this is a click
HINT_PAD = 8  # px at 100 %: right padding of a hint line inside the panel
HINT_PAD_BOX = 10  # px at 100 %: extra padding when the hint sits in a titled box
HINT_LEAST = 60  # px at 100 %: a hint never wraps narrower than this
MOST_SAVED = 20000  # px at 100 %: a remembered width past this is ignored (hand-edited settings)
STRIP_GUARD_MS = 500  # ms: a press near the spot within this time after the strip opened is eaten
GUARD_TAG = "SideStripGuard"


def is_hint(w):
    """True for a panel label with a fixed wrap width (a hint line), not one that wraps to its room."""
    if not isinstance(w, tk.Misc) or w.winfo_class() != "TLabel" or getattr(w, "wrap_measure", None):
        return False
    try:
        return int(float(str(w.cget("wraplength")) or 0)) > 0
    except (tk.TclError, ValueError):
        return False


def paint_line(g, hot, scale, across=False):
    """Draws a divider's line in the middle of its grab strip g (a canvas); across = it lies flat."""
    g.delete("all")
    w, h = g.winfo_width(), g.winfo_height()
    line = max(1, round(LINE * scale))
    at = ((h if across else w) - line) // 2
    box = (0, at, w, at + line) if across else (at, 0, at + line, h)
    g.create_rectangle(*box, width=0, fill=look.SIDE_LINE_HOT if hot else look.SIDE_LINE)


class DragLine(tk.Toplevel):
    """The line that follows the mouse while a divider is held. Its own window: a widget moved over the controls left
    copies of itself behind until they were painted again (user 2026-12-30)."""

    def __init__(self, owner, cursor):
        super().__init__(owner, bg=look.SIDE_LINE_HOT, cursor=cursor)
        self.withdraw()
        self.overrideredirect(True)
        self.owner = owner

    def show(self, x, y, w, h):
        """Put it at x, y inside its owner (px)."""
        self.geometry(f"{w}x{h}+{self.owner.winfo_rootx() + x}+{self.owner.winfo_rooty() + y}")
        if self.state() == "withdrawn":
            self.deiconify()
            self.lift()
        self.update_idletasks()  # moves now, not once the mouse rests


class PaneGrips:
    """The side panel's line and drag, laid over each sash of an upright PanedWindow (user 2026-12-30)."""

    def __init__(self, panes, scale, parts):
        self.panes, self.scale = panes, scale
        self.line = self.start = None  # start = (mouse y on screen, sash y) while held
        self.grips = [self.make(i) for i in range(len(parts) - 1)]
        for p in parts:
            p.bind("<Configure>", self.follow, add="+")

    def make(self, i):
        g = tk.Canvas(self.panes, highlightthickness=0, bd=0, bg=self.panes.cget("bg"), cursor="sb_v_double_arrow")
        g.bind("<Configure>", lambda e: paint_line(g, False, self.scale, True))
        g.bind("<Enter>", lambda e: paint_line(g, True, self.scale, True))
        g.bind("<Leave>", lambda e: paint_line(g, self.start is not None, self.scale, True))
        g.bind("<ButtonPress-1>", lambda e: self.press(e, i))
        g.bind("<B1-Motion>", lambda e: self.drag(e, i))
        g.bind("<ButtonRelease-1>", lambda e: self.release(i))
        return g

    def follow(self, e=None):
        """Keep each strip on its sash."""
        shown = len(self.panes.panes()) - 1
        for i, g in enumerate(self.grips):
            if i < shown:
                g.place(x=0, y=self.panes.sash_coord(i)[1], relwidth=1, height=int(self.panes.cget("sashwidth")))
            else:
                g.place_forget()

    def limits(self, i):
        """Lowest and highest y sash i can take with every pane at least its minsize."""
        least = [int(str(self.panes.panecget(p, "minsize"))) for p in self.panes.panes()]
        sash = int(self.panes.cget("sashwidth"))
        return (sum(least[:i + 1]) + i * sash,
                self.panes.winfo_height() - sum(least[i + 1:]) - (len(least) - 1 - i) * sash)

    def press(self, e, i):
        self.drop_line()
        self.start = (e.y_root, self.panes.sash_coord(i)[1])
        self.to = self.start[1]
        self.line = DragLine(self.panes, "sb_v_double_arrow")
        self.show_line()

    def show_line(self):
        thick = max(1, round(LINE * self.scale))
        self.line.show(0, self.to + (int(self.panes.cget("sashwidth")) - thick) // 2, self.panes.winfo_width(), thick)

    def drag(self, e, i):
        if self.start is None:
            return
        low, high = self.limits(i)
        self.to = max(low, min(high, self.start[1] + e.y_root - self.start[0]))
        self.show_line()

    def release(self, i):
        if self.start is None:
            return
        moved = self.to != self.start[1]
        self.start = None
        self.drop_line()
        paint_line(self.grips[i], False, self.scale, True)
        if moved:
            self.panes.sash_place(i, 0, self.to)

    def drop_line(self):
        if self.line is not None:
            self.line.destroy()
            self.line = None


class ScrollingSide:
    """A side panel that scrolls when its rows don't fit; side_name keys its remembered width."""
    SIDE_SKIP = (tk.Listbox, tk.Text)  # widgets that scroll themselves: the wheel skips them

    def make_side(self, width, name=None, shuts=False):
        """Returns the panel's frame; make it before the piano roll is packed. shuts = may snap shut to a strip (user
        2026-11-09)."""
        s = self.side_scale = getattr(self, "scale", 1) or 1
        self.side_name = name
        self.side_usual = int(width * look.WIDE)
        self.side_fixed = self.saved_side_width()  # None = never dragged
        self.side_need = self.saved_side_need()  # widest the rows have needed (no text cut)
        self.side_width = width = self.side_fixed or max(self.side_usual, self.side_need)
        self._need_wait = None
        # (narrow, fit) pairs for rows that move parts to their own line when short of room; double-click measures them
        # narrow
        self.side_narrows = []
        box = self.side_box = ttk.Frame(self, width=width)
        box.pack(side="right", fill="y")
        box.pack_propagate(False)
        bg = ttk.Style().lookup("TFrame", "background") or "SystemButtonFace"
        g = self.side_grip = tk.Canvas(self, width=max(4, round(GRIP * s)), highlightthickness=0, bd=0, bg=bg,
                                       cursor="sb_h_double_arrow")
        g.pack(side="right", fill="y")
        self._grip_hot = False
        self._grip_from = None  # (mouse x on screen, width) while the line is held
        self._grip_ghost = None
        g.bind("<Configure>", lambda e: self.draw_grip())
        g.bind("<Enter>", lambda e: self.grip_hot(True))
        g.bind("<Leave>", lambda e: self.grip_hot(False))
        g.bind("<ButtonPress-1>", self.grip_press)
        g.bind("<B1-Motion>", self.grip_drag)
        g.bind("<ButtonRelease-1>", self.grip_release)
        bind_double(g, self.grip_double, self.grip_press)
        c = self.side_canvas = tk.Canvas(box, highlightthickness=0, bd=0, bg=bg)
        c.notes_pass = True  # clicks and keys here don't wait for background notes (notes_wait.pass_window)
        self.side_bar = ttk.Scrollbar(box, orient="vertical", command=c.yview)
        c.configure(yscrollcommand=self.side_bar.set)
        c.pack(side="left", fill="both", expand=True)
        side = self.side = ttk.Frame(c, padding=(6, 0, 6, 6))
        self._side_win = c.create_window(0, 0, window=side, anchor="nw")
        c.bind("<Configure>", lambda e: self.fit_side())
        side.bind("<Configure>", lambda e: self.after_idle(self.fit_side))
        self.bind("<MouseWheel>", self.side_wheel, add="+")
        self.bind("<Configure>", self.side_window_sized, add="+")
        self.bind("<Map>", self.side_row_shown, add="+")  # a shown row may need more width
        self.side_shuts = shuts
        self._strip_from = None
        if shuts:
            self.make_strip(bg)
            if not self.side_open_var().get():
                self.shut_side(save=False)
        return side

    # ------------------------------------------------------------ hint lines use the room (user 2026-11-10)

    def side_hints(self):
        """The panel's hint lines (labels with a fixed wrap width), as a list."""
        out = []
        todo = [self.side]
        while todo:
            w = todo.pop()
            todo.extend(w.winfo_children())
            if is_hint(w):
                out.append(w)
        return out

    def fit_hint(self, w):
        """Wrap a hint line at the panel's right edge, inside its box."""
        if not w.winfo_ismapped() or getattr(self, "_side_measuring", False):
            return  # not while measuring: a re-wrap then makes each double-click one line narrower
        box = w.master
        while box is not self.side and box.winfo_class() != "TLabelframe":
            box = box.master
        # from the panel's own width, known at once (its boxes update a moment later)
        pad = round((HINT_PAD + (HINT_PAD_BOX if box is not self.side else 0)) * self.side_scale)
        room = self.side.winfo_rootx() + self.side_canvas.winfo_width() - pad - w.winfo_rootx()
        wrap = max(round(HINT_LEAST * self.side_scale), room)
        if abs(int(float(str(w.cget("wraplength")))) - wrap) > 1:
            w.configure(wraplength=wrap)

    def fit_hints(self):
        for w in self.side_hints():
            self.fit_hint(w)

    # ------------------------------------------------------------ shut to a strip (main window only)

    def side_open_var(self):
        """The View menu's Side panel tick, made on first ask (the menu is built before the panel)."""
        var = getattr(self, "_side_open", None)
        if var is None:
            saved = settings.get("view", "side_panel_open", "yes") or "yes"
            var = self._side_open = tk.BooleanVar(self, value=saved.strip().casefold() not in ("no", "false", "0"))
        return var

    def make_strip(self, bg):
        s = self.side_scale
        st = self.side_strip = tk.Canvas(self, width=max(12, round(STRIP * s)), highlightthickness=0, bd=0,
                                         bg=look.SIDE_STRIP, cursor="hand2")
        self._strip_hot = False
        st.bind("<Configure>", lambda e: self.draw_strip())
        st.bind("<Enter>", lambda e: self.strip_hot(True))
        st.bind("<Leave>", lambda e: self.strip_hot(False))
        st.bind("<ButtonPress-1>", self.strip_press)
        st.bind("<B1-Motion>", self.strip_drag)
        st.bind("<ButtonRelease-1>", self.strip_release)
        Tooltip(st, tr("app.side_strip_tip"))

    def draw_strip(self):
        st = self.side_strip
        st.delete("all")
        st.configure(bg=look.SIDE_STRIP_HOT if self._strip_hot or self._strip_from else look.SIDE_STRIP)
        w, h = st.winfo_width(), st.winfo_height()
        st.create_text(w / 2, h / 2, text="◀", fill=look.SIDE_STRIP_ARROW, font=look.font(9))

    def strip_hot(self, on):
        self._strip_hot = on
        self.draw_strip()

    def side_is_open(self):
        return not self.side_shuts or self.side_box.winfo_manager() == "pack"

    def shut_side(self, save=True):
        if not self.side_shuts:
            return
        try:
            focus = self.focus_get()
        except (KeyError, tk.TclError):  # a dropdown's list may have the keyboard
            focus = None
        if focus is not None and str(focus).startswith(str(self.side_box)):
            # a hidden box must not keep the keyboard: keys would change numbers nobody saw
            commit = getattr(self, "commit_typing", None)
            if commit is not None:
                commit()  # typed without Enter goes in, as a piano roll click would take it
            (getattr(self, "roll", None) or self).focus_set()
        gap = round(STRIP_GAP * self.side_scale)
        if self.side_strip.winfo_manager() != "pack":
            self.side_strip.pack(side="right", fill="y", padx=(gap, gap), pady=(0, gap), before=self.side_box)
        self.side_box.pack_forget()
        self.side_grip.pack_forget()
        self.side_open_var().set(False)
        if save:
            self.save_side_open(False)
            tips = getattr(self, "tips", None)
            if tips is not None:  # first time: shows how to bring it back
                tips.show("side_panel")

    def open_side(self, width=None, save=True):
        if width is not None:
            self.side_width = max(self.side_least(), int(width))
        if self.side_shuts and self.side_box.winfo_manager() != "pack":
            self.side_box.pack(side="right", fill="y", before=self.side_strip)
            self.side_grip.pack(side="right", fill="y", after=self.side_box)
            self.side_strip.pack_forget()
            self._strip_hot = False  # hidden under the mouse, so no 'left' comes: reset the lit state
            self.draw_strip()
        self.show_side_width()
        if self.side_shuts:
            self.side_open_var().set(True)
            if save:
                self.save_side_open(True)

    def toggle_side(self):
        """The View menu's tick (already flipped): open or shut the panel."""
        if self.side_open_var().get():
            self.open_side()
        else:
            self.shut_side()

    def save_side_open(self, on):
        try:
            settings.put_many({("view", "side_panel_open"): "yes" if on else "no"})
        except OSError:
            pass

    def shut_at(self):
        """Width below which a drag snaps the panel shut (user: about a third of the no-cut width)."""
        return max(self.side_least(), round(max(self.side_need, self.side_usual) * SNAP_SHARE))

    def strip_x(self):
        """Left edge of the strip in the window (px)."""
        return self.winfo_width() - round((STRIP + 2 * STRIP_GAP) * self.side_scale)

    def guard_strip_spot(self, e):
        """Eats a double-click's 2nd press near the strip's spot: the panel now shows controls there. Opening stays at
        once (user 2026-11-10: option A)."""
        x0, y0 = e.x_root, e.y_root
        until = time.monotonic() + STRIP_GUARD_MS / 1000
        reach = round(STRIP * self.side_scale)

        def eat(ev):
            if time.monotonic() < until and abs(ev.x_root - x0) <= reach and abs(ev.y_root - y0) <= reach:
                return "break"
            return None
        for seq in ("<ButtonPress-1>", "<Double-Button-1>", "<ButtonRelease-1>"):
            self.bind_class(GUARD_TAG, seq, eat)
        guarded = []
        todo = [self.side_box, self.side_grip]
        while todo:
            w = todo.pop()
            todo.extend(w.winfo_children())
            tags = w.bindtags()
            if GUARD_TAG not in tags:
                w.bindtags((GUARD_TAG,) + tags)
                guarded.append(w)

        def unguard():
            for w in guarded:
                try:
                    w.bindtags(tuple(t for t in w.bindtags() if t != GUARD_TAG))
                except tk.TclError:  # widget may be gone already
                    pass
        self.after(STRIP_GUARD_MS, unguard)

    def strip_press(self, e):
        self._strip_from = (e.x_root, False)
        self.draw_strip()

    def strip_drag(self, e):
        if self._strip_from is None:
            return
        x0, moved = self._strip_from
        if not moved and abs(e.x_root - x0) < DRAG_START:
            return
        self._strip_from = (x0, True)
        if self._grip_ghost is None or not self._grip_ghost.winfo_exists():
            self._grip_ghost = DragLine(self, "sb_h_double_arrow")
        width = self.winfo_rootx() + self.winfo_width() - e.x_root - round(GRIP * self.side_scale) // 2
        most = self.side_most()
        if most is not None:
            width = min(width, most)
        self._grip_to = width if width >= self.shut_at() else None
        x = self.strip_x() if self._grip_to is None else self.winfo_width() - width - round(GRIP * self.side_scale) // 2
        self._ghost_show(x, self.side_strip)

    def strip_release(self, e):
        if self._strip_from is None:
            return
        _, moved = self._strip_from
        self._strip_from = None
        if self._grip_ghost is not None and self._grip_ghost.winfo_exists():
            self._grip_ghost.destroy()
        self.draw_strip()
        if not moved:
            self.open_side()  # a click: reopens at its old width
            self.guard_strip_spot(e)
        elif self._grip_to is not None:
            self.open_side(self._grip_to)
            self.save_side_width()

    def fit_side(self):
        self.side_row_shown()
        c, side = self.side_canvas, self.side
        if c.winfo_width() != getattr(self, "_hints_at", None):  # hint lines follow a width change
            self._hints_at = c.winfo_width()
            self.after_idle(self.fit_hints)
        need, have = side.winfo_reqheight(), c.winfo_height()
        # height 0 = own height; room to spare: stretched to the panel's height
        c.itemconfigure(self._side_win, width=c.winfo_width(), height=have if need < have else 0)
        c.configure(scrollregion=(0, 0, c.winfo_width(), max(need, have)))
        if need > have + 1:
            if not self.side_bar.winfo_ismapped():  # the scrollbar takes room outside the panel width
                self.side_bar.pack(side="right", fill="y", before=c)
                self.show_side_width()
        elif self.side_bar.winfo_ismapped():
            self.side_bar.pack_forget()
            self.show_side_width()
            c.yview_moveto(0)

    def scroll_side(self, e, anyway=False):
        """The wheel over the panel scrolls it (not SIDE_SKIP widgets unless anyway); True when it did."""
        if (str(e.widget).startswith(str(self.side_canvas)) and self.side_bar.winfo_ismapped()
                and (anyway or not isinstance(e.widget, self.SIDE_SKIP))):
            self.side_canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")
            return True
        return False

    def side_wheel(self, e):
        self.scroll_side(e)

    # ------------------------------------------------------------ the width

    def side_most(self):
        """Widest allowed width now, keeping ROOM_LEFT for the piano roll (None before the window shows)."""
        have = self.winfo_width()
        if have <= 1:
            return None
        return max(self.side_least(), have - round((ROOM_LEFT + GRIP) * self.side_scale))

    def side_least(self):
        return round(LEAST * self.side_scale)

    def show_side_width(self):
        """Set the panel box width: side_width plus the scrollbar, capped by side_most."""
        width = self.side_width
        most = self.side_most()
        if most is not None:
            width = min(width, most)
        if self.side_bar.winfo_manager():  # checks the manager, not is-mapped: off screen for a moment it reads
        # unmapped
            width += self.side_bar.winfo_reqwidth()  # else the width came back without the bar
        if int(self.side_box.cget("width")) != width:
            self.side_box.config(width=width)

    def side_window_sized(self, e):
        if e.widget is self:  # a smaller window: the panel gives way, so the piano roll keeps its room
            self.show_side_width()

    def set_side_width(self, width):
        self.side_width = max(self.side_least(), int(width))
        self.show_side_width()

    def saved_side_width(self):
        """Width dragged last time (px), or None."""
        if not self.side_name:
            return None
        try:  # not a number, or past MOST_SAVED (e.g. 'inf'): ignored, never stops the start
            px = float(settings.get("view", f"{self.side_name}_panel_width", "") or "")
        except ValueError:
            return None
        if not 0 < px <= MOST_SAVED:  # NaN fails this too
            return None
        return max(self.side_least(), round(px * self.side_scale))

    def save_side_width(self):
        self.side_fixed = self.side_width
        if not self.side_name:
            return
        try:
            settings.put_many({("view", f"{self.side_name}_panel_width"): round(self.side_width / self.side_scale)})
        except OSError:
            pass  # not saved: the next start uses the usual width

    # ------------------------------------------------------------ the width the rows need (no text cut)

    def need_mark(self):
        """Key of the screen scale, font and language a remembered need was made under."""
        sample = " ".join(tr(k) for k in NEED_SAMPLE)
        return f"{self.side_scale:.3f}/{look.WIDE:.3f}/{tkfont.Font(font='TkDefaultFont').measure(sample)}"

    def saved_side_need(self):
        if not self.side_name:
            return 0
        text = settings.get("view", f"{self.side_name}_panel_needs", "") or ""
        px, _, mark = text.partition(" @ ")
        try:
            return round(int(px) * self.side_scale) if mark == self.need_mark() and 0 < int(px) <= MOST_SAVED else 0
        except ValueError:
            return 0

    def side_row_shown(self, e=None):
        """A row came into view or the panel resized: check the needed width soon (once per burst)."""
        if e is not None and not str(e.widget).startswith(str(self.side)):
            return
        if e is not None and is_hint(e.widget):  # a shown hint line wraps to the room at once
            self.fit_hint(e.widget)
        if self._need_wait is None:
            self._need_wait = self.after(NEED_WAIT_MS, self.check_side_need)

    def loosen_wraps(self):
        """Stop wrap-to-room labels asking for their one-line width; True when one changed."""
        changed = False
        todo = [self.side]
        while todo:
            w = todo.pop()
            todo.extend(w.winfo_children())
            if getattr(w, "wrap_measure", None) and str(w.cget("width")) != "1":
                w.wrap_measure()  # measure its edges while it still asks for one line
                w.configure(width=1)
                changed = True
        return changed

    def side_rows_need(self):
        """Width the rows ask for now (px), wrapping lines not counted."""
        if self.loosen_wraps():
            self.update_idletasks()
        return self.side.winfo_reqwidth()

    def check_side_need(self):
        self._need_wait = None
        if not self.side.winfo_exists():
            return
        if self.side_fixed is not None:  # a width the user set: nothing grows
            return  # wide rows spread beside each other, which is no need
        need = self.side_rows_need()
        if need <= self.side_need:
            return
        self.side_need = need
        if self.side_name:
            try:
                settings.put_many({("view", f"{self.side_name}_panel_needs"):
                                   f"{round(need / self.side_scale)} @ {self.need_mark()}"})
            except OSError:
                pass
        if self.side_fixed is None and need > self.side_width:  # never dragged: it grows so nothing is cut
            self.set_side_width(need)

    # ------------------------------------------------------------ the line

    def draw_grip(self):
        paint_line(self.side_grip, self._grip_hot or self._grip_from is not None, self.side_scale)

    def grip_hot(self, on):
        self._grip_hot = on
        self.draw_grip()

    # while held, only a thin line follows the mouse: moving every control costs ~130 ms a step

    def side_shown_width(self):
        """Width shown now: side_width, squeezed by side_most."""
        most = self.side_most()
        return self.side_width if most is None else min(self.side_width, most)

    def grip_press(self, e):
        shown = self.side_shown_width()  # from what is shown, so a squeezed panel starts right
        self._grip_from = (e.x_root, shown)
        self._grip_to = shown
        self.draw_grip()
        self._grip_ghost = DragLine(self, "sb_h_double_arrow")
        self._ghost_at(shown)

    def _ghost_show(self, x, beside):
        """The held line at x, as tall as the widget beside."""
        self._grip_ghost.show(x, beside.winfo_y(), max(1, round(LINE * self.side_scale)), beside.winfo_height())

    def _ghost_at(self, width):
        g = self.side_grip
        shown = self._grip_from[1] if self._grip_from else self.side_shown_width()
        right = g.winfo_rootx() - self.winfo_rootx() + g.winfo_width() // 2 + (shown - width)
        self._ghost_show(right, g)

    def grip_drag(self, e):
        if self._grip_from is None:
            return
        x0, w0 = self._grip_from
        width = w0 - (e.x_root - x0)  # dragging left makes it wider (the panel is on the right)
        most = self.side_most()
        if most is not None:
            width = min(width, most)
        if self.side_shuts and width < self.shut_at():  # letting go here shuts it: the line shows where the strip goes
            self._grip_to = None
            self._ghost_show(self.strip_x(), self.side_grip)
            return
        self._grip_to = max(self.side_least(), width)
        self._ghost_at(self._grip_to)

    def grip_release(self, e):
        if self._grip_from is None:
            return
        shown = self._grip_from[1]
        self._grip_from = None
        self._grip_ghost.destroy()
        self.draw_grip()
        if self._grip_to is None:
            self.shut_side()  # width kept: a click on the strip reopens it there
            return
        if self._grip_to == shown:  # no real drag: the width stays unchosen
            return  # so a never-dragged panel keeps growing
        self.set_side_width(self._grip_to)
        self.save_side_width()

    def grip_double(self, e):
        """Double-click: the smallest width where nothing shown is cut (user 2026-11-10)."""
        self._grip_from = None
        if self._grip_ghost is not None and self._grip_ghost.winfo_exists():
            self._grip_ghost.destroy()
        for narrow, _ in self.side_narrows:
            narrow()
        hints = self.side_hints()
        self._side_measuring = True  # no re-wraps while measuring: they would restore the wider width first
        try:
            for w in hints:  # hint lines ask for no room, so they wrap to any width
                w.configure(wraplength=round(HINT_LEAST * self.side_scale))
            self.update_idletasks()
            need = self.side_rows_need()
        finally:
            self._side_measuring = False
        self.set_side_width(need)
        self.update_idletasks()
        for _, fit in self.side_narrows:  # back beside their dropdown where the new width has room
            fit()
        for w in hints:
            self.fit_hint(w)
        self.draw_grip()
        self.save_side_width()
