"""Small Tk helpers shared by the windows."""

import time
import tkinter as tk
from tkinter import font as tkfont, ttk

from files.lang import tr
from files.mathexpr import calc, fmt
from window import look
from window.widgets_place import placed, fit_screen, set_least, PLACE, remember_place, centre_over
from window.widgets_wheel import (set_glide, took, can_change, wheel_ready, wheel_turns, click_first,
                                  mac_buttons, wheel_unit)
from window.widgets_tips import Tooltip, ListTip, greyed_why

SHIFT, CTRL = 0x1, 0x4
DRAG_PX = 4


SMALLEST_FIT = 7  # points: a squeezed dropdown's text never shrinks below this


def no_focus(root):
    """Makes ticks, buttons and radio buttons under root skip the keyboard (user 2026-10-22: Space ticked a clicked tick
    instead of playing)"""
    for w in root.winfo_children():
        if w.winfo_class() in ("TCheckbutton", "TButton", "TRadiobutton", "Checkbutton", "Button", "Radiobutton",
                               "TMenubutton", "Menubutton"):
            w.configure(takefocus=False)
        no_focus(w)


def fit_dropdowns(root):
    """Dropdowns grow to fit their longest choice when first shown and when choices change (never shrink; names opt out
    with keep_width; synth window: smaller text instead, its knob grid stays put)"""
    root.bind_class("TCombobox", "<Map>", lambda e: fit_dropdown(e.widget), add="+")
    # a pick leaves the text highlighted; Tk then draws it in the wrong colour on coloured boxes
    root.bind_class("TCombobox", "<<ComboboxSelected>>", lambda e: unhighlight(e.widget), add="+")


LIST_WATCH_MS = 150  # ms: how often an open dropdown list checks that Spiderweb is still in front


def lists_close_away(root):
    """Closes an open dropdown list once another program comes to the front (user 2026-11-23: it stayed on top after
    Alt+Tab); Windows only. Polls because Windows sends no focus-out while a list holds the mouse; only after Spiderweb
    was in front while open (test windows' lists stay)"""
    from files import system
    if not system.WINDOWS:
        return

    opened = {}  # list path -> number of openings (an older watcher stops when this differs)

    def watch(pop, seen, sunk=False, n=None):
        n = opened.get(pop) if n is None else n
        try:
            if n != opened.get(pop) or not int(root.tk.call("winfo", "ismapped", pop)):
                return
            front = system.program_in_front()
            if front is False and seen and not sunk:
                # sink, don't hide: hiding let Windows bring Spiderweb back on top (user 2026-11-23)
                root.tk.call("wm", "attributes", pop, "-topmost", 0)
                root.tk.call("lower", pop)
                sunk = True
            elif front is True and sunk:  # closes without a pick
                root.tk.call("ttk::combobox::Unpost", root.tk.call("winfo", "parent", pop))
                return
            root.after(LIST_WATCH_MS, watch, pop, seen or front is True, sunk, n)
        except tk.TclError:  # the dropdown's window closed meanwhile
            pass
    try:
        cb = ttk.Combobox(root)  # loads Tk's list code first, or the binding below fails
        root.tk.call("ttk::combobox::PopdownWindow", cb)
        cb.destroy()
        def mapped(pop):
            opened[pop] = opened.get(pop, 0) + 1
            root.tk.call("wm", "attributes", pop, "-topmost", 1)
            watch(pop, False)
        cmd = root.register(mapped)
        root.tk.call("bind", "ComboboxPopdown", "<Map>", "+" + cmd + " %W")
    except tk.TclError:
        pass


TEXT_DRAG_PX = 4  # pixels past a text box's edge per extra letter scrolled per step


def faster_text_drag(root):
    """Dragging a selection past a text box's edge scrolls faster the further out (user 2026-11-16: Tk's own speed
    crawled through long paths); all text boxes"""
    try:
        root.tk.eval("""
            namespace eval ::ttk::entry {
                proc AutoScroll {w} {
                    variable State
                    if {![winfo exists $w]} return
                    set x $State(x)
                    set past [expr {$x > [winfo width $w] ? $x - [winfo width $w] : -$x}]
                    set n [expr {2 + int($past / %(px)d)}]
                    if {$x > [winfo width $w]} {
                        $w xview scroll $n units
                        DragTo $w $x
                    } elseif {$x < 0} {
                        $w xview scroll [expr {-$n}] units
                        DragTo $w $x
                    }
                }
            }
            namespace eval ::tk {
                proc EntryAutoScan {w} {
                    variable ::tk::Priv
                    set x $Priv(x)
                    if {![winfo exists $w]} return
                    set past [expr {$x >= [winfo width $w] ? $x - [winfo width $w] : -$x}]
                    set n [expr {2 + int($past / %(px)d)}]
                    if {$x >= [winfo width $w]} {
                        $w xview scroll $n units
                        EntryMouseSelect $w $x
                    } elseif {$x < 0} {
                        $w xview scroll [expr {-$n}] units
                        EntryMouseSelect $w $x
                    }
                    set Priv(afterId) [after 50 [list tk::EntryAutoScan $w]]
                }
            }""" % {"px": TEXT_DRAG_PX})
    except tk.TclError:  # other Tk builds may lack these names: they keep the slow scroll
        pass


def unhighlight(cb):
    if isinstance(cb, ttk.Combobox) and cb.winfo_exists() and "readonly" in str(cb.cget("state")):
        cb.selection_clear()  # after the box's own handler, which may close its window


def line_up(rows, labels=()):
    """Makes grid rows line up like one table: each column as wide as its widest cell (spanning cells don't count);
    labels: rows lined up by column 0 only"""
    widest = {}
    for row in list(rows) + list(labels):
        for w in row.grid_slaves(column=None if row in rows else 0):
            info = w.grid_info()
            if int(info["columnspan"]) > 1:
                continue
            pad = info["padx"]
            pad = sum(int(p) for p in (pad if isinstance(pad, tuple) else str(pad).split()))
            c = int(info["column"])
            widest[c] = max(widest.get(c, 0), w.winfo_reqwidth() + pad)
    for row in rows:
        for c, px in widest.items():
            row.columnconfigure(c, minsize=px)
    for row in labels:
        row.columnconfigure(0, minsize=widest.get(0, 0))


def label_column(labels):
    """Pads labels packed left to the widest one's width; returns that width in pixels"""
    widest = max(lb.winfo_reqwidth() for lb in labels)
    for lb in labels:
        lb.pack_configure(padx=(0, widest - lb.winfo_reqwidth()))
    return widest


def keep_width(cb):
    """Keeps the dropdown's width; a name cut off in its open list shows whole in a tip"""
    if not getattr(cb, "keep_width", False):
        ListTip.dropdown(cb)
    cb.keep_width = True
    return cb


def fit_dropdown(cb):
    import math
    from tkinter import font as tkfont
    if not isinstance(cb, ttk.Combobox) or getattr(cb, "keep_width", False):
        return
    try:
        values = (tuple(str(v) for v in cb.cget("values") if str(v) != DIVIDER)  # the divider row is no choice, so it's
        # left out
                  + tuple(getattr(cb, "fit_also", ())))
        if not values or getattr(cb, "fitted_for", None) == values:
            return
        cb.fitted_for = values
        f = tkfont.Font(cb, font=cb.cget("font") or "TkTextFont")
        width = int(cb.cget("width"))
        zero = max(1, f.measure("0"))  # a dropdown's width is counted in "0" characters
        need = math.ceil(max(f.measure(v) for v in values) / zero)
        if need <= width:
            return
        if not str(cb.cget("style")).startswith("Synth."):
            cb.config(width=need)
            return
        room = width * zero  # room in pixels: the box keeps this width, counted in the smaller font's "0"s
        size = f.actual("size") or 9
        sign, size = (-1 if size < 0 else 1), abs(size)  # a negative size is in pixels: keep the sign
        while size > SMALLEST_FIT and max(f.measure(v) for v in values) > room:
            size -= 1
            f = tkfont.Font(cb, family=f.actual("family"), size=sign * size, weight=f.actual("weight"))
        cb.fit_font = f  # keep a reference: Tk forgets a font once Python drops it
        cb.config(font=f, width=max(1, room // max(1, f.measure("0"))))
    except (tk.TclError, ValueError):
        pass


JUMP_MS = 1000  # ms: letters typed closer than this make one word (letter_jump)
DIVIDER = "─" * 12  # divider row between ready-made and saved names (set_names)
WHEEL_PICK_S = 0.5  # s: a pick this soon after a wheel step counts as that step


def open_list(cb):
    """Tk path of a dropdown's open list (searched for: Tk's place differs on macOS), or None when Tk made no list"""
    todo = [cb.tk.call("ttk::combobox::PopdownWindow", cb)]
    while todo:
        w = todo.pop(0)
        if cb.tk.call("winfo", "class", w) == "Listbox":
            return w
        todo += cb.tk.splitlist(cb.tk.call("winfo", "children", w))
    return None


def letter_jump(cb):
    """Typed letters jump the open list to the first name starting with them; returns the handler (tests use it)"""
    lb = open_list(cb)
    jump = {"text": "", "at": 0}
    if lb is None:
        return lambda char, when: None

    def jump_to(char, when):
        if len(char) != 1 or not char.isprintable():
            return
        when = int(when)
        jump["text"] = (jump["text"] if when - jump["at"] < JUMP_MS else "") + char.casefold()
        jump["at"] = when
        skip = skipped(cb)  # folder names are indented: compare without the indent; headings are never picked
        values = ["\0" if i in skip else str(v).lstrip(" ")
                  for i, v in enumerate(cb.tk.splitlist(cb.tk.call(lb, "get", 0, "end")))]
        k = next((i for i, f in enumerate(values) if f.casefold().startswith(jump["text"])), None)
        if k is None and len(jump["text"]) > 1:  # the same letter again moves to the next match
            jump["text"] = char.casefold()
            now = int(cb.tk.call(lb, "index", "active"))
            k = next((i for i, f in list(enumerate(values))[now + 1:] + list(enumerate(values))[:now + 1]
                      if f.casefold().startswith(jump["text"])), None)
        if k is not None:
            cb.tk.call(lb, "selection", "clear", 0, "end")
            cb.tk.call(lb, "selection", "set", k)
            cb.tk.call(lb, "activate", k)
            cb.tk.call(lb, "see", k)
    cb.tk.call("bind", lb, "<KeyPress>", "+" + cb.register(jump_to) + " %A %t")
    return jump_to


def name_list(cb):
    """Name dropdown (user 2026-10-14): ready-made names, a divider, saved names; letters jump, the divider can't be
    picked"""
    keep_width(cb)
    cb.jump = letter_jump(cb)
    cb.divider_at = None
    cb.headings = set()  # folder heading rows: grey, never picked
    cb.row_colours = {}  # row in the open list -> its text colour
    cb.name_before = cb.get()
    pop = cb.tk.call("ttk::combobox::PopdownWindow", cb)
    lb = open_list(cb)

    def shown():  # on open: grey the divider and keep the name picked before
        cb.name_before, cb.list_open, cb.wheel_from = cb.get(), True, None
        if lb is None:
            return
        for k, colour in cb.row_colours.items():  # rows with their own colour, e.g. orange for a warning
            if k < int(cb.tk.call(lb, "size")):
                cb.tk.call(lb, "itemconfigure", k, "-foreground", colour)
        size = int(cb.tk.call(lb, "size"))
        for k in skipped(cb):
            if k < size:
                cb.tk.call(lb, "itemconfigure", k, "-foreground", look.HINT, "-selectforeground", look.HINT,
                           "-selectbackground", cb.tk.call(lb, "cget", "-background"))
        k = name_place(cb)
        if 0 <= k < size and k != cb.current():  # a name shown without its folder indent, or with the same text as a
            # row above
            cb.tk.call(lb, "selection", "clear", 0, "end")
            cb.tk.call(lb, "selection", "set", k)
            cb.tk.call(lb, "activate", k)
            cb.tk.call(lb, "see", k)

    def hidden():
        cb.list_open = False
    cb.list_open = False
    cb.tk.call("bind", pop, "<Map>", "+" + cb.register(shown))
    cb.tk.call("bind", pop, "<Unmap>", "+" + cb.register(hidden))

    def picked(e):
        # The row itself, not its text: a heading or another row with the same text would take the pick
        skip, values = skipped(cb), list(cb.cget("values"))
        k, w = None, getattr(cb, "wheel_from", None)
        cb.wheel_from = None
        if w is not None and time.perf_counter() - w[2] < WHEEL_PICK_S:
            start, step = w[0], w[1]
            j = start + step
            while 0 <= j < len(values) and j in skip:  # skip the divider and headings, in the direction stepped
                j += step
            k = j if 0 <= j < len(values) else start
        elif lb is not None:
            sel = cb.tk.splitlist(cb.tk.call(lb, "curselection"))
            if sel and int(sel[0]) < len(values) and str(values[int(sel[0])]) == cb.get():
                k = int(sel[0])
        if k is None:
            k = cb.current()
        if k in skip:
            if cb.list_open or not values:  # a click on the divider or a heading picks nothing
                cb.set(cb.name_before)
                return "break"
            before = (values.index(cb.name_before) if cb.name_before in values else
                      cb.shown_at if 0 <= getattr(cb, "shown_at", -1) < len(values) else k - 1)
            step = 1 if before < k else -1  # a step that landed here passes over it
            j = k
            while 0 <= j < len(values) and j in skip:
                j += step
            k = j if 0 <= j < len(values) else before
        if 0 <= k < len(values) and cb.current() != k:
            cb.current(k)
        cb.shown_at = k
        text = cb.get()
        if text != text.lstrip(" "):  # the box shows a shape's name without its folder indent
            cb.set(text.lstrip(" "))
        cb.name_before = cb.get()
        return None
    tag = f"NameList{cb}"
    bind_class_owned(cb, tag, "<<ComboboxSelected>>", picked)

    def wheel(e):  # the wheel starts from what is shown now (the program may have changed it, e.g. undo)
        if not cb.list_open:
            cb.name_before = cb.get()
            k = name_place(cb)
            if k >= 0:  # the wheel steps from the row shown, not the first row with its text
                if cb.current() != k:  # so the dropdown's own step starts from this row
                    cb.current(k)  # a step not taken after a click would leave the folder indent showing
                    cb.after_idle(lambda: cb.get() != cb.get().lstrip(" ") and cb.set(cb.get().lstrip(" ")))
                down =getattr(e, "num", 0) == 5 or (getattr(e, "delta", 0) or 0) < 0
                cb.wheel_from = (k, 1 if down else -1, time.perf_counter())
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):  # bound before the dropdown's own wheel step
        bind_class_owned(cb, tag, seq, wheel)
    cb.bindtags((tag,) + cb.bindtags())
    return cb


_CLASS_CMDS = {}  # (tag, event) -> the Python command bound there


def bind_class_owned(owner, tag, seq, fn):
    """bind_class that frees its Python command when the owner is destroyed or rebound (a plain bind_class keeps the
    closed window alive; audit 2026-12-07)"""
    old = _CLASS_CMDS.pop((tag, seq), None)
    fid = _CLASS_CMDS[(tag, seq)] = owner.bind_class(tag, seq, fn)
    if old:
        _drop_command(owner, old)
    if not hasattr(owner, "_class_binds"):
        owner._class_binds = []
        owner.bind("<Destroy>", lambda e: _forget_class(owner) if e.widget is owner else None, add="+")
    owner._class_binds.append((tag, seq, fid))


def _drop_command(w, name):
    root = w._root()  # bind_class registers on the main window, so the command is deleted there
    try:
        root.tk.deletecommand(name)
    except tk.TclError:
        pass
    kept = getattr(root, "_tclCommands", None)
    if kept and name in kept:
        kept.remove(name)


def _forget_class(owner):
    for tag, seq, fid in owner._class_binds:
        if _CLASS_CMDS.get((tag, seq)) == fid:
            del _CLASS_CMDS[(tag, seq)]
            try:
                owner.tk.call("bind", tag, seq, "")
            except tk.TclError:
                pass
        _drop_command(owner, fid)
    owner._class_binds = []


FOLDER_INDENT = "    "  # folder names: one level in from their heading


def set_names(cb, top, saved, folders=()):
    """Fills a name_list: ready-made names, divider, saved names, then folders = [(heading, depth, names)]; returns the
    values"""
    rest = list(saved)
    heads = []
    for head, depth, names in folders:
        heads.append(len(rest))
        rest.append(FOLDER_INDENT * depth + head)
        rest += [FOLDER_INDENT * (depth + 1) + n for n in names]
    values = list(top) + ([DIVIDER] if top and rest else []) + rest
    cb.divider_at = len(top) if top and rest else None
    start = len(top) + (1 if cb.divider_at is not None else 0)
    cb.headings = {start + h for h in heads}
    cb.config(values=values)
    return values


def skipped(cb):
    """Rows that can't be picked: the divider and folder headings."""
    d = getattr(cb, "divider_at", None)
    return set(getattr(cb, "headings", ())) | ({d} if d is not None else set())


def name_place(cb):
    """The row the shown name comes from (-1 if none): the picked row while it still shows that name, else the current
    row, else the first match"""
    values, text, skip = cb.cget("values"), cb.get(), skipped(cb)
    k = getattr(cb, "shown_at", -1)
    if 0 <= k < len(values) and k not in skip and str(values[k]).lstrip(" ") == text:
        return k
    k = cb.current()
    if k >= 0 and k not in skip:
        return k
    for i, v in enumerate(values):
        if i not in skip and str(v).lstrip(" ") == text:
            return i
    return -1


def name_index(cb):
    """The picked name's place among the names given to set_names (dividers and headings not counted), -1 if none"""
    k, skip = name_place(cb), skipped(cb)
    return -1 if k < 0 or k in skip else k - sum(1 for s in skip if s < k)


def grid_shown(w, on):
    """Show or hide a gridded widget, only when that changes (re-gridding flashes while a number steps)"""
    if on and not w.winfo_manager():
        w.grid()
    elif not on and w.winfo_manager():
        w.grid_remove()


LINE_PIECE = 200  # points per piece of a long wide line (long_line)


def long_line(canvas, coords, **opts):
    """create_line for any length (coords x, y, ...): a wide line over LINE_PIECE points goes in pieces (Windows freezes
    on one long wide line, measured 2026-11-19). Returns nothing: the pieces have many ids, delete them by their tag"""
    coords = list(coords)
    n = len(coords) // 2
    try:
        wide = float(opts.get("width", 1)) > 1
    except (TypeError, ValueError):
        wide = True
    if n <= LINE_PIECE + 1 or not wide:
        if n >= 2:
            canvas.create_line(*coords, **opts)
        return
    for i in range(0, n - 1, LINE_PIECE):
        canvas.create_line(*coords[2 * i:2 * (i + LINE_PIECE + 1)], **opts)


def pack_shown(w, on, **opts):
    """re-packing every sync flashed the panel, so only on change"""
    if on and not w.winfo_manager():
        w.pack(**opts)
    elif not on and w.winfo_manager():
        w.pack_forget()


def open_or_lift(app, attr, make):
    """Lifts the tool window kept in app.<attr> (synced first; False), else make()s it (True)"""
    w = getattr(app, attr, None)
    if w:
        w.sync()
        w.lift()
        w.focus_set()
        return False
    make()
    return True


def wrap_to_room(label):
    """Label packed fill=x (with expand=True, packed after its neighbours): wraps onto more lines when given too little
    room, never cut (user 2026-10-19). Never in a frame that sizes itself from its contents (it wraps forever)"""
    edge = []  # the label's side edges, measured once before it wraps

    def measure():
        if not edge:
            text = str(label.cget("text"))
            font = tkfont.Font(font=label.cget("font") or "TkDefaultFont")
            edge.append(max(4, label.winfo_reqwidth() - max(font.measure(t) for t in text.split("\n"))))

    def fit(e):
        if e.width <= 1:
            return
        measure()
        room = max(1, e.width - edge[0])
        if str(label.cget("wraplength")) != str(room):
            label.configure(wraplength=room)
    label.bind("<Configure>", fit, add="+")
    label.wrap_measure = measure  # side_panel.loosen_wraps measures it first, then uses the one-line width
    return label


def chart_edges(s, left_texts, left, bottom):
    """Left and bottom margins in pixels: at least left and bottom (scaled), wider when the axis labels need more"""
    f = tkfont.Font(font=look.font(7))
    return (max(int(left * s), max(f.measure(t) for t in left_texts) + int(6 * s)),
            max(int(bottom * s), f.metrics("linespace") + int(6 * s)))


class WrapRow:
    """Packed widgets that wrap onto more lines when short of room; fit(room) on width changes; changed() on size
    change. together: kept on one line; items: fn giving (widgets, extra px) groups; late-packed widgets need
    widget.wrap_opts; drop: separators left out at a line start"""

    def __init__(self, frame, together=(), changed=None, items=None, drop=()):
        self.frame, self.items, self.drop, self.changed = frame, items, set(drop), changed
        slaves = frame.pack_slaves()
        self.opts = {w: {k: v for k, v in w.pack_info().items() if k != "in"} for w in slaves}
        self.groups, seen = [], set()
        for w in slaves:
            if w not in seen:
                group = next((t for t in together if w in t), (w,))
                group = [x for x in slaves if x in group]
                seen.update(group)
                self.groups.append(group)
        self.lines, self.laid, self.packed, self.sizes, self.watched = [], None, [], {}, set()
        self.watch(slaves)

    def watch(self, widgets):
        if not self.changed:
            return
        for w in widgets:
            if str(w) not in self.watched:
                self.watched.add(str(w))
                w.bind("<Configure>", self.resized, add="+")

    def resized(self, e):
        if self.sizes.get(str(e.widget)) != (e.width, e.height):
            self.sizes[str(e.widget)] = (e.width, e.height)
            self.frame.after_idle(self.changed)

    def now(self):
        """The groups to lay out: [(widgets, extra px)]."""
        if self.items:
            return [(list(g), extra) for g, extra in self.items() if g]
        return [(g, 0) for g in self.groups]

    def opts_of(self, w):
        return self.opts.get(w) or getattr(w, "wrap_opts", {"side": "left"})

    def width(self, group, extra=0):
        def pad(p):
            return sum(int(v) for v in (p if isinstance(p, tuple) else str(p).split()))
        return extra + sum(w.winfo_reqwidth() + pad(self.opts_of(w).get("padx", 0)) for w in group)

    def natural(self):
        """The width all of it takes on one line."""
        return sum(self.width(g, x) for g, x in self.now())

    def widest(self):
        """The width of its widest group (a line can't be narrower than that)."""
        return max((self.width(g, x) for g, x in self.now()), default=0)

    def fit(self, room):
        """Fills lines from the first, each as full as room allows (a group wider than room gets its own line). Returns
        the line count."""
        groups = self.now()
        laid, line, used = [], 0, 0
        for g, extra in groups:
            w = self.width(g, extra)
            if used and used + w > room:
                line, used = line + 1, 0
            laid.append((line, used == 0))
            used += w
        key = tuple((tuple(str(w) for w in g), at) for (g, _), at in zip(groups, laid))
        if key != self.laid:
            self.laid = key
            while len(self.lines) <= line:
                f = ttk.Frame(self.frame)
                f.lower()  # lowered under the widgets, or it would hide them
                self.lines.append(f)
            for w in self.packed:
                if w.winfo_exists():
                    w.pack_forget()
            for i, f in enumerate(self.lines):
                if i <= line:
                    f.pack(side="top", fill="x", pady=(2 if i else 0, 0))  # full width, so side="right" widgets stay at
                    # the end
                else:
                    f.pack_forget()
            self.packed = []
            for (g, _), (i, first) in zip(groups, laid):
                for w in g:
                    if w in self.drop and first and i > 0 and w is g[0]:
                        continue
                    w.pack(in_=self.lines[i], **self.opts_of(w))
                    self.packed.append(w)
            self.watch(w for g, _ in groups for w in g)
        return line + 1


def box_text(e):
    """What a box holds, from its variable (the box lags while typing). globalgetvar: getvar fails inside Tk's key
    code."""
    name = str(e.cget("textvariable"))
    return str(e.tk.globalgetvar(name)) if name else e.get()


def read_number(text, lo=None, hi=None, whole=False):
    """Typed text as a float (simple math ok), or None if it isn't a number or is outside lo..hi. whole: rounded to an
    int first. calc never gives inf / nan (int() would crash)."""
    try:
        v = float(calc(text))
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    if whole:
        v = int(round(v))
    if lo is not None and not lo <= v or hi is not None and not v <= hi:
        return None
    return v


def no_spaces(var):
    """Takes the spaces out of a box's text when it's left (Space types one there, user; numbers have none)."""
    if " " in var.get():
        var.set(var.get().replace(" ", ""))


def good(e):
    """Keeps the box's text as its last good value; shows it as normal."""
    e.good_text = box_text(e)
    e.config(style=e.winfo_class())  # TEntry, or TCombobox (as TEntry a dropdown loses its arrow)


def bad(e, typing=False):
    """A wrong value: back to the last good one, not left red (user 2026-10-05). typing: stays red while typing, back on
    Enter / leaving."""
    text = getattr(e, "good_text", None)
    if typing or text is None:  # none known: stays red, nothing to go back to
        return e.config(style="Bad." + e.winfo_class())
    e.config(style=e.winfo_class())
    if e.get() != text:
        e.delete(0, "end")
        e.insert(0, text)


def watch_bad(e):
    """Checks a typing box on Enter / when it's left: still red = back to its good value."""
    def check(ev):
        if str(e.cget("style")).startswith("Bad."):
            bad(e)
    e.bind("<Return>", check, add="+")
    e.bind("<FocusOut>", check, add="+")


def traced(widget, var, fn, mode="write"):
    """var.trace_add(mode, fn), removed when widget closes (else Tk keeps it and what it uses alive). Every trace in a
    closing window must use this."""
    tid = var.trace_add(mode, fn)

    def gone(ev):
        if str(ev.widget) == str(widget):  # its children's <Destroy> events reach it too
            try:
                var.trace_remove(mode, tid)
            except (tk.TclError, ValueError):  # already removed
                pass
    widget.bind("<Destroy>", gone, add="+")
    return tid


def leave_box(app, e, var, fn):
    """Side panel number box: fn(left=True) runs when it's left or before the selection changes (App.commit_typing).
    fn must do nothing then while unchanged(e), else every shape gets the first one's number (user)."""
    traced(e, var, lambda *_: setattr(e, "shown_text", var.get()) if app._loading else None)
    e.bind("<FocusOut>", lambda ev: fn(left=True))
    app.leave_boxes[e] = lambda: fn(left=True)
    e.bind("<Destroy>", lambda ev: app.leave_boxes.pop(e, None), add="+")


def unchanged(e):
    """True while the box still shows what the panel put in it."""
    return box_text(e) == getattr(e, "shown_text", None)


def mixed_tip(w):
    """The widget's tooltip for the "different settings" sentence, made on first use."""
    if not hasattr(w, "mixed_tip"):
        w.mixed_tip = Tooltip(w, "")
    return w.mixed_tip


def same_or_blank(e, var, values):
    """Number box for several shapes: their shared number, else empty with the mixed tip (True then). Call while
    app._loading. user: the first one's number had been shown."""
    values = [str(v) for v in values]
    mixed = len(set(values)) > 1
    var.set("" if mixed else values[0] if values else "")
    e.blank_from = values[0] if mixed else None
    mixed_tip(e).text = tr("widgets.mixed_tip") if mixed else ""
    return mixed


def show_mixed(box, mixed, tip=None, text=""):
    """Dropdown for several shapes: shows the shared word when mixed. tip: its tooltip, with the shared sentence first
    when mixed."""
    if mixed:
        box.set(tr("widgets.mixed"))
        if not getattr(box, "fit_also", ()):  # fit the shared word too (a long translation isn't cut)
            box.fit_also = (tr("widgets.mixed"),)
            box.fitted_for = None
            fit_dropdown(box)
    if tip is not None:
        tip.text = (tr("widgets.mixed_tip") + "\n\n" + text if text else tr("widgets.mixed_tip")) if mixed else text


def remember_good(root):
    """Sets a number box's good value when it gets the keyboard."""
    def got(ev):
        w = ev.widget
        if isinstance(w, ttk.Entry) and not str(w.cget("style")).startswith("Bad."):
            w.good_text = w.get()
    for kind in ("TEntry", "TCombobox"):  # (a dropdown you can type in too)
        root.bind_class(kind, "<FocusIn>", got, add="+")


class PointGraph:
    """Graph of points [u, y], both 0..1, on a self.w x self.h canvas (margins ml / mr / mt / mb)."""
    U_SNAP, Y_SNAP = 1 / 40, 1 / 20  # dragging steps (Shift = free)

    def u2x(self, u):
        return self.ml + u * (self.w - self.ml - self.mr)

    def y2c(self, y):
        return self.mt + (1 - y) * (self.h - self.mt - self.mb)

    def x2u(self, x):
        return min(1.0, max(0.0, (x - self.ml) / (self.w - self.ml - self.mr)))

    def c2y(self, c):
        return min(1.0, max(0.0, 1 - (c - self.mt) / (self.h - self.mt - self.mb)))

    def point_at(self, x, y):
        """The point under canvas spot x, y (nearest within 8 px), or None."""
        r = 8 * self.s
        best = None
        for i, (u, v) in enumerate(self.pts):
            d = max(abs(self.u2x(u) - x), abs(self.y2c(v) - y))
            if d <= r and (best is None or d < best[0]):
                best = (d, i)
        return None if best is None else best[1]

    def snapped(self, e):
        u, y = self.x2u(e.x), self.c2y(e.y)
        if not e.state & SHIFT:
            u, y = round(u / self.U_SNAP) * self.U_SNAP, round(y / self.Y_SNAP) * self.Y_SNAP
        return u, y

    def points_editable(self):
        """Whether points can be changed now (Range: tick on; Gate subtract: graph in use)."""
        return True

    def point_menu(self, e):
        """Right-click menu: Delete point (first and last greyed; never deletes at once)."""
        i = self.point_at(e.x, e.y)
        if i is None or self.drag is not None or not self.points_editable():
            return
        m = tk.Menu(e.widget, tearoff=0)
        m.add_command(label=tr("graph_window.delete_point"), command=lambda: self.delete_point(i),
                      state="disabled" if i in (0, len(self.pts) - 1) else "normal")
        popup_menu(m, e.widget, e)


def one_line(text):
    """Tip lines joined into one status line with " · "; the "•" signs dropped."""
    if not text or "\n" not in text:
        return text
    parts = [p.strip() for p in text.split("\n")]
    parts = [p[1:].strip() if p.startswith("•") else p for p in parts]
    return " · ".join(p for p in parts if p)


def shortened(label, text, reserve=0):
    """Text as a one-line label shows it: whole if it fits (less padding and reserve px), else cut with "…"."""
    text = one_line(text)
    if not text or label.winfo_width() <= 1:
        return text
    pad = [str(p) for p in label.tk.splitlist(label.cget("padding"))]  # Tk padding order: left [top right bottom].
    pad = label.winfo_fpixels(pad[0]) + label.winfo_fpixels(pad[2 if len(pad) > 2 else 0]) if pad else 0
    room = label.winfo_width() - reserve - pad
    font = tkfont.Font(font=label.cget("font") or "TkDefaultFont")
    if font.measure(text) <= room:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid] + "…") <= room:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


class ShortLabel(ttk.Label):
    """One-line label that asks only for `least` letters of room, so long text never widens its window; cut with "…",
    full text in a tip. config / cget give the whole text."""

    def __init__(self, master, least=12, **kw):
        text = kw.pop("text", "")
        super().__init__(master, width=least, **kw)
        self._full = ""
        self.tip = Tooltip(self, "")
        self.tip.readable = True  # shows even with Hover tips off
        self.bind("<Configure>", lambda e: self._put(self._full), add="+")
        self._put(text)

    def configure(self, cnf=None, **kw):
        if isinstance(cnf, dict) and "text" in cnf:
            kw, cnf = dict(cnf, **kw), None
        if "text" in kw:
            self._put(kw.pop("text"))
            if not kw:
                return None
        return super().configure(cnf, **kw)

    config = configure

    def cget(self, key):
        return self._full if key == "text" else super().cget(key)

    def _put(self, text):
        self._full = str(text)
        shown = shortened(self, self._full)
        self.tip.set_text(self._full if shown != self._full else "")
        super().configure(text=shown)


class StatusLine(ttk.Label):
    """The main window's status line. config(text=) is a message: it stays HOLD_MS (user: mouse position wrote over it
    at once), then back to what show() gave last."""
    HOLD_MS = 3000

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self._normal = ""
        self._job = None
        self._full = kw.get("text", "")  # text before cutting it short to fit
        self.reserve = 0  # px kept free at the right end (the red "Overloaded")
        # the red piece: a label laid over it (set_red); the text stays in the line
        self.red, self.red_piece = None, ""
        # cut texts end in "…", the whole in a tip (user 2026-10-19: no texts cut off)
        self.tip = Tooltip(self, "")
        self.tip.readable = True  # shows even with Hover tips off
        self.bind("<Configure>", lambda e: self._put(self._full), add="+")

    def set_red(self, label, piece):
        """Draws piece of the text in red: a label (red text, same font) laid over it; "" = none."""
        self.red, self.red_piece = label, piece
        self._place_red()

    def _place_red(self):
        lab, piece = self.red, self.red_piece
        if lab is None or not lab.winfo_exists():
            return
        full, shown = self._full, str(super().cget("text"))
        at = full.find(piece) if piece else -1
        if at < 0 or not shown.startswith(full[:at + len(piece)]):  # not shown, or cut by "…"
            lab.place_forget()
            return
        try:
            p = self.cget("padding")
            pad = int(str(p[0] if isinstance(p, (tuple, list)) else p).split()[0])
        except (ValueError, IndexError, TypeError, tk.TclError):
            pad = 0
        f = tkfont.Font(font=self.cget("font") or "TkDefaultFont")
        if str(lab.cget("text")) != piece:
            lab.configure(text=piece)
        lab.place(x=pad + f.measure(full[:at]), rely=0.5, anchor="w")

    def configure(self, cnf=None, **kw):
        if isinstance(cnf, dict) and "text" in cnf:
            kw, cnf = dict(cnf, **kw), None
        if "text" in kw:
            if self._job:
                self.after_cancel(self._job)
            self._job = self.after(self.HOLD_MS, self.release)
            self._put(kw.pop("text"))
            if not kw:
                return None
        return super().configure(cnf, **kw)

    config = configure

    def keep_free(self, px):
        """Keeps px free at the right end (0 = none); the text is cut to fit beside them."""
        self.reserve = px
        self._put(self._full)

    def _put(self, text):
        self._full = str(text)
        shown = shortened(self, self._full, self.reserve)
        self.tip.set_text(self._full if shown != self._full else "")
        super().configure(text=shown)
        self._place_red()

    def show(self, text):
        """The usual text: shown now, or when the current message ends."""
        self._normal = text
        if not self._job:
            self._put(text)

    def release(self):
        """Ends the message (time up, or e.g. a "Copying…" ended): the usual text is back."""
        if self._job:
            self.after_cancel(self._job)
            self._job = None
        if self.winfo_exists():
            self._put(self._normal)

    def destroy(self):
        if self._job:
            self.after_cancel(self._job)
            self._job = None
        super().destroy()


class Scrub:
    """Entry boxes: drag the box or its label sideways, Up / Down, or the wheel. Shift = big steps, Ctrl = fine. boxes:
    [(entry, variable, apply)]; apply() runs on Enter (None: the variable applies itself). steps: (step, Shift, Ctrl),
    or a function. Every box drags itself, every label drags what it names (user 2026-11-23). One scrub = one undo
    step."""

    def __init__(self, app, boxes, steps, lo=None, hi=None, label=None, no_undo=False, text=None, own_boxes=True,
                 label_on=None):
        """label: widget(s) that drag the boxes. no_undo: no undo step (Ctrl+Z restores numbers itself). text: number ->
        shown text. own_boxes: False = only labels drag. label_on: () -> whether labels drag now (None = always)."""
        self.app, self.boxes, self.steps, self.lo, self.hi = app, boxes, steps, lo, hi
        self.text = text or fmt
        self.no_undo = no_undo
        self.drag = None  # label drag state: {x: last step, n: steps waiting, job, gesture, boxes}
        self.held = None  # box pressed, until the mouse moves far enough to drag
        for entry, var, apply in boxes if own_boxes else ():
            entry._scrub = True  # side panel's wheel scroll skips it
            for key in ("<Up>", "<Down>"):
                entry.bind(key, lambda e, box=(entry, var, apply): self.key(e, box))
            entry.bind("<MouseWheel>", lambda e, box=(entry, var, apply): self.wheel(e, box))
            entry.bind("<ButtonPress-1>", lambda e, box=(entry, var, apply): self.box_press(e, box))
            entry.bind("<B1-Motion>", self.box_motion)
            entry.bind("<ButtonRelease-1>", self.box_release)
            # the first click shows how else it can change
            entry.bind("<FocusIn>", lambda e: app.tips.show("numbers", wait=True), add="+")
        labels = [w for w in (label if isinstance(label, (list, tuple)) else [label]) if w is not None]
        for lb in labels:
            lb.config(cursor="sb_h_double_arrow")
            lb.bind("<ButtonPress-1>", self.press if label_on is None else
                    lambda e: self.press(e) if label_on() else None)
            lb.bind("<B1-Motion>", self.motion)
            lb.bind("<ButtonRelease-1>", self.release if label_on is None else
                    lambda e: self.release(e) if self.drag else None)
        for w in labels + ([entry for entry, _, _ in boxes] if own_boxes else []):
            # window closed mid-drag: no let-go event comes
            w.bind("<Destroy>", lambda e: self.gone(), add="+")

    def gone(self):
        """A dragged box or label went away: the drag ends."""
        if self.drag:
            if self.drag["job"]:
                self.app.after_cancel(self.drag["job"])
            self.drag = self.held = None
            self.app.scrubbing = False
            self.app.held_scrub = None
            self.app.after_idle(self.app.catch_up_notes)

    def step_size(self, state):
        step, big, fine = self.steps() if callable(self.steps) else self.steps
        return big if state & SHIFT else fine if state & CTRL else step

    def change(self, boxes, n, state, gesture):
        """Moves every box n steps (minus: down). self.read: text -> number (default calc); self.step_for: (number, n,
        state) -> step size."""
        d = n * self.step_size(state)
        read = getattr(self, "read", None) or calc
        step_for = getattr(self, "step_for", None)
        step_text = getattr(self, "step_text", None)  # (text, change) -> new text or None, for boxes with more than a
        # number (Gate extend "50% + 10": last number steps)

        live = [b for b in boxes if can_change(b[0])]  # skips greyed boxes (state or ttk's own)
        if len(live) > 1:  # off-window boxes are skipped (Melody's second BPM of a one-BPM shape)
            live = [b for b in live if b[0].winfo_manager()] or live
        if len(live) > 1 and not (step_text or step_for):
            return self.change_pair(live, d, read, gesture)

        def run():
            for entry, var, apply in live:
                if step_text:
                    new = step_text(var.get() or getattr(entry, "blank_from", None) or "", d)
                    if new is not None:
                        var.set(new)
                        if apply:
                            apply()
                    continue
                try:  # empty mixed box: starts from the first shape's number
                    value = float(read(var.get() or getattr(entry, "blank_from", None) or ""))
                except (ValueError, ZeroDivisionError):
                    continue
                value = round(value + (n * step_for(value, n, state) if step_for else d), 6)
                lo, hi = (v() if callable(v) else v for v in (self.lo, self.hi))  # a limit may be a function, asked now
                if lo is not None:
                    value = max(lo, value)
                if hi is not None:
                    value = min(hi, value)
                var.set(self.text(value))
                if apply:
                    apply()
        self.app.scrub_step(gesture, run)

    def change_pair(self, boxes, d, read, gesture):
        """Boxes move together by the same amount (gap kept, stop together at a limit); the leading box is set first."""
        values = []
        for entry, var, apply in boxes:
            try:  # empty mixed box: starts from the first shape's number
                values.append(float(read(var.get() or getattr(entry, "blank_from", None) or "")))
            except (ValueError, ZeroDivisionError):
                values.append(None)
        nums = [v for v in values if v is not None]
        if not nums:
            return
        lo, hi = (v() if callable(v) else v for v in (self.lo, self.hi))
        if hi is not None and d > 0:
            d = max(0, min(d, hi - max(nums)))
        if lo is not None and d < 0:
            d = min(0, max(d, lo - min(nums)))
        if not d:
            return
        order = sorted((i for i, v in enumerate(values) if v is not None), key=lambda i: values[i], reverse=d > 0)

        def run():
            for i in order:
                entry, var, apply = boxes[i]
                var.set(self.text(round(values[i] + d, 6)))
                if apply:
                    apply()
        self.app.scrub_step(gesture, run)

    def key(self, e, box):
        self.change([box], 1 if e.keysym == "Up" else -1, e.state, box[0])
        return "break"

    def wheel(self, e, box):
        if not wheel_ready(box[0]) or not can_change(box[0]):
            return None  # not clicked into or greyed: the panel scrolls
        if wheel_turns(box[0], e):  # else a scroll already going takes it
            self.change([box], 1 if e.delta > 0 else -1, e.state, box[0])
        return "break"

    def box_press(self, e, box):
        # the click still places the text cursor; greyed boxes never drag
        self.held = {"x": e.x_root, "box": box, "cursor": box[0].cget("cursor")} if can_change(box[0]) else None

    def box_motion(self, e):
        """Past DRAG_PX sideways it's a scrub of the box, not a text selection."""
        h = self.held
        if not h:
            return None
        if h.get("dead"):  # after Ctrl+Z the mouse does nothing until let go
            return "break"
        if not self.drag:
            if abs(e.x_root - h["x"]) < DRAG_PX * self.app.scale:
                return None
            entry = h["box"][0]
            entry.selection_clear()
            entry.config(cursor="sb_h_double_arrow")
            self.press(e, [h["box"]])
            self.drag["x"] = h["x"]  # steps count from where it was pressed
        self.motion(e)
        return "break"

    def box_release(self, e):
        """The let-go still runs the program's own handling after a box drag."""
        h, self.held = self.held, None
        if h and (self.drag or h.get("dead")):
            h["box"][0].config(cursor=h["cursor"])
            self.release(e)
        return None

    def press(self, e, boxes=None):
        self.drag = {"x": e.x_root, "n": 0, "job": None, "gesture": object(), "state": e.state,
                     "boxes": boxes or self.boxes, "start": [var.get() for _, var, _ in boxes or self.boxes]}
        self.app._edit_key = None  # A new drag is a new undo step.
        self.app.scrubbing = True  # Slow notes wait for a rest or the let-go.
        self.app.held_scrub = self  # Shortcuts wait while held; Ctrl+Z cancels.

    def cancel(self):
        """Ctrl+Z while held: end the drag and put the numbers back, with no undo step."""
        d = self.drag
        if not d:
            return
        if d["job"]:
            self.app.after_cancel(d["job"])
        if self.held:  # Dead until let-go: further moves do nothing.
            self.held["box"][0].config(cursor=self.held["cursor"])
            self.held["dead"] = True
        self.drag = None
        self.app.held_scrub = None
        self.app.take_back_scrub(d["gesture"])
        if self.no_undo:
            for (entry, var, apply), was in zip(d["boxes"], d["start"]):
                if var.get() != was:
                    var.set(was)
                    if apply:
                        apply()

    def motion(self, e):
        d = self.drag
        if not d:
            return
        px = DRAG_PX * self.app.scale
        n = int((e.x_root - d["x"]) / px)
        if not n:
            return
        d["x"] += n * px
        d["n"] += n
        d["state"] = e.state
        if not d["job"]:  # One change covers all mouse moves that came in meanwhile.
            d["job"] = self.app.after_idle(self.flush)

    def flush(self):
        d = self.drag
        if not d:
            return
        d["job"] = None
        n, d["n"] = d["n"], 0
        if n:
            self.change(d["boxes"], n, d["state"], d["gesture"])

    def release(self, e):
        if self.drag and self.drag["job"]:
            self.app.after_cancel(self.drag["job"])
            self.flush()
        gesture = self.drag["gesture"] if self.drag else None
        self.drag = None
        self.app.scrubbing = False
        self.app.held_scrub = None
        self.app.catch_up_notes()
        if gesture is not None and hasattr(self.app, "scrub_let_go"):  # Questions put off during the hold run now.
            self.app.scrub_let_go(gesture)


def bind_double(widget, double, single=None):
    """Left double-click calls double(e); clicks pair up, the rest go to single(e) (user 2026-11-23). Call after the
    widget's own <ButtonPress-1> bind."""
    widget._left_paired = False

    def reset(e):
        widget._left_paired = False

    def twice(e):
        widget._left_paired = not widget._left_paired
        if widget._left_paired:
            return double(e)
        return single(e) if single else None
    widget.left_twice = twice
    widget.bind("<Double-Button-1>", twice)
    widget.bind("<ButtonPress-1>", reset, add="+")


MENU_CLICK_S = 0.25  # Windows passes the click that closed a menu on.


def popup_menu(menu, owner, e):
    """Right-click menu at the mouse. owner's press handler must start with `if menu_click(e): return` (the click that
    closed it)."""
    picked = [False]

    def wrapped(cmd):
        def run():
            picked[0] = True
            owner._menu_shut = 0.0
            return menu.tk.eval(cmd)
        return run
    def wrap_all(m, depth=0):
        end = m.index("end")
        for i in range(0 if end is None else end + 1):
            kind = m.type(i)
            if kind in ("command", "checkbutton", "radiobutton"):
                cmd = str(m.entrycget(i, "command"))
                if cmd:
                    m.entryconfigure(i, command=wrapped(cmd))
            elif kind == "cascade" and depth < 4:  # Submenu picks count too.
                sub = str(m.entrycget(i, "menu"))
                if sub:
                    wrap_all(m.nametowidget(sub), depth + 1)
    wrap_all(menu)
    try:
        menu.tk_popup(getattr(e, "x_root", 0), getattr(e, "y_root", 0))
    finally:
        menu.grab_release()
        if not picked[0]:
            owner._menu_shut = time.perf_counter()


TYPING = {"Entry", "TEntry", "Text", "Spinbox", "TSpinbox", "TCombobox"}  # Enter there is the box's own.


def help_page(win, app, page):
    """F1 in win opens its own Help page."""
    app = getattr(app, "_app", app)
    win.bind("<F1>", lambda e: (app.open_help(page), "break")[1])


def enter_presses(win, button):
    """Enter in win presses button (a function gives the one shown now); a typing box keeps its own Enter."""
    def go(e):
        w = win.focus_get()
        if w is not None and w.winfo_class() in TYPING:
            return None
        b = button() if callable(button) and not isinstance(button, tk.Widget) else button
        if b is not None and b.winfo_exists():
            b.invoke()
        return "break"
    win.bind("<Return>", go)


def delete_menu(owner, e, do, can=True):
    """Right-click a point: a menu with Delete point (greyed when it can't go), never deleting at once (THE CONTROL
    SCHEME). Returns True."""
    m = tk.Menu(owner, tearoff=0)
    m.add_command(label=tr("graph_window.delete_point"), command=do, state="normal" if can else "disabled")
    popup_menu(m, owner, e)
    return True


def menu_click(e):
    """True if this press is the click that closed owner's right-click menu."""
    owner = getattr(e, "widget", e)
    return time.perf_counter() - getattr(owner, "_menu_shut", 0.0) < MENU_CLICK_S


def pair_grip(app, parent, boxes, steps, lo=None, hi=None, no_undo=False):
    """Small grip that moves a start / end pair together; returns the label to place."""
    grip = ttk.Label(parent, text="↔", foreground=look.HINT)
    Scrub(app, boxes, steps, lo, hi, label=grip, no_undo=no_undo, own_boxes=False)
    Tooltip(grip, tr("pair.grip_tip"))
    return grip


# Upper case = Caps Lock on. Ctrl+Shift+Z is redo too.
UNDO_KEYS = ("<Control-z>", "<Control-Z>")
REDO_KEYS = ("<Control-y>", "<Control-Y>", "<Control-Shift-z>", "<Control-Shift-Z>")


class LocalUndo:
    """Own undo / redo steps for a pop-up window, apart from the main window's."""

    def __init__(self, win, get, put, limit=300, main=None):
        self.get, self.put, self.limit, self.main = get, put, limit, main
        self.root = win._root()
        self.hold = None  # Gesture and steps before a held number box's first change.
        self.reset()
        for k in UNDO_KEYS:
            win.bind(k, lambda e: (self.press_key(-1), "break")[1])
        for k in REDO_KEYS:
            win.bind(k, lambda e: (self.press_key(1), "break")[1])

    def reset(self):
        """Forget the steps; the current state is the only one."""
        self.states, self.at, self.key = [self.get()], 0, None
        self.seen()

    def press_key(self, d):
        """Undo (d -1) or redo (d 1); a held number box: Ctrl+Z puts it back to the press."""
        held = getattr(self.root, "held_scrub", None)
        if not held:
            return self.step(d)
        if d > 0:
            return
        h, self.hold = self.hold, None
        if h and held.drag and h[0] is held.drag["gesture"]:
            self.states, self.at, self.key = h[1], h[2], None
        held.cancel()
        if self.get() != self.states[self.at]:
            self.put(self.states[self.at])

    def seen(self):
        """Record the main window's last step."""
        self.main_was = self.main() if self.main else None

    def main_newer(self):
        """Has the main window made a step since seen()?"""
        return self.main is not None and self.main() is not self.main_was

    def mark(self, key=None, end=False):
        """end: the last change of a drag let go joins the drag's step, then the gesture is over (else Ctrl+Z seems to
        do nothing)."""
        state = self.get()
        if state == self.states[self.at]:
            if key is None or end:  # A gesture ended: its next change is a step of its own.
                self.key = None
            return
        held = getattr(self.root, "held_scrub", None)
        if held and held.drag and not (self.hold and self.hold[0] is held.drag["gesture"]):
            self.hold = (held.drag["gesture"], list(self.states), self.at)  # For press_key: the state before the drag.
        del self.states[self.at + 1:]
        if key is not None and key == self.key and self.at > 0:
            self.states[self.at] = state
        else:
            self.states.append(state)
            self.at += 1
            if len(self.states) > self.limit:
                del self.states[0]
                self.at -= 1
        self.key = None if end else key
        self.seen()

    def undo(self):
        self.step(-1)

    def redo(self):
        self.step(1)

    def step(self, d):
        if self.get() != self.states[self.at]:  # An unmarked change is saved first.
            self.mark()
        if 0 <= self.at + d < len(self.states):
            self.at += d
            self.key = None
            self.put(self.states[self.at])


ONE = {"unit.keys": "unit.key", "unit.ticks": "unit.tick", "unit.degrees": "unit.degree", "unit.beats": "unit.beat",
       "unit.steps": "unit.step", "unit.cents": "unit.cent",
       "unit.seconds": "unit.second"}


def unit_text(text, many, one=None):
    """Unit word for a number box's text: the singular at exactly 1 or -1."""
    try:
        n = abs(float(calc(text)))
    except Exception:
        n = None
    if n != 1:
        return tr(many)
    one = one or ONE.get(many) or many + "_one"
    got = tr(one)
    return tr(many) if got == one else got


def unit_word(label, var, many, one=None):
    """Unit word beside a number box; keeps its longest word's room so what follows never moves (user 2026-10-23)."""
    f = tkfont.Font(root=label, font=str(label.cget("font")) or ttk.Style(label).lookup(
        label.cget("style") or label.winfo_class(), "font") or "TkDefaultFont")
    widths = {t: f.measure(t) for t in (unit_text("2", many, one), unit_text("1", many, one))}
    shown = [None]

    def put(*_):
        text = unit_text(var.get(), many, one)
        if label.winfo_exists() and shown[0] != text:
            shown[0] = text
            label.config(text=text, padding=(0, 0, max(widths.values()) - widths.get(text, 0), 0))
    trace = var.trace_add("write", put)
    label.bind("<Destroy>", lambda e: var.trace_remove("write", trace) if e.widget is label else None, add="+")
    put()
    return label


def symmetry_menu(m, current, choose):
    """Symmetric halves submenu for a curve; current = its mode or None; choose gets the mode."""
    sub = tk.Menu(m, tearoff=0)
    now = tk.StringVar(m, value=current or "off")
    m.symmetry_var = now  # Keeps the variable alive while the menu is open.
    for value, label in (("off", tr("widgets.off")), ("mirror", tr("widgets.mirrored_like_an_arch")),
                         ("turn", tr("widgets.turned_half_way_round_like_an"))):
        sub.add_radiobutton(label=label, value=value, variable=now,
                            command=lambda v=value: choose(None if v == "off" else v))
    m.add_cascade(label=tr("widgets.symmetric_halves"), menu=sub)
