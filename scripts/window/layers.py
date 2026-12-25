"""The drawer's layers list (bottom right, Drawer mixin): one row per stroke, the last drawn on top. The eye column
shows / hides a stroke (hidden ones are left out of the placed shape), the lock column locks it (can't be picked,
moved or erased on the board; still drawn and still stuck to). Rows and board share the picks. Drag rows to change
the order (into / out of a group too), double-click / F2 renames, Del deletes, Alt+click an eye = only that stroke
shown (again = all back). Groups (right-click > Group / Ungroup): a folder row; a click on the board picks the whole
group, Ctrl+click one stroke. A stroke's layer data: st["layer"] = {"name", "hidden", "lock", "group"}
(custom.clean_layer); a group's strokes always sit together in the list (tidy_groups)."""

import tkinter as tk
from tkinter import ttk

from files.lang import tr
from files.system import ALT
from window.widgets import bind_double  # double-clicks pair with the press (controls.md)
from window import look

SHIFT, CTRL = 0x1, 0x4
EYE, LOCK = "👁", "🔒"
DRAG_PX = 4
GROUP = "g:"  # row id: GROUP + the group's name; a stroke row is "s" + its number


def kind_key(st):
    """Text key of a stroke's kind (its default name)."""
    if st["kind"] == "poly":
        return "drawer.line" if len(st["pts"]) == 2 else "drawer.polyline"
    return {"ellipse": "drawer.circle", "curve": "drawer.curve", "arc": "drawer.arc"}.get(st["kind"], "drawer.line")


def row_lines(w):
    """Faint line under each row (user), picked rows stay blue. Keep the image wider than any list: a 1 x 1 one was
    repeated per pixel, 300 ms a repaint."""
    st, img = ttk.Style(w), "layers_row_line"
    if img not in w.tk.call("image", "names"):
        w.tk.call("image", "create", "photo", img, "-width", 4000, "-height", 1)
        w.tk.call(img, "put", look.LIST_LINE, "-to", 0, 0, 4000, 1)
    if "Layers.line" not in st.element_names():
        st.element_create("Layers.line", "image", img)
    st.layout("Layers.Treeview.Row", [("Treeitem.row", {"sticky": "nswe", "children": [
        ("Layers.line", {"side": "bottom", "sticky": "we"})]})])


def without_group(st):
    """Copy of a stroke without its group and Mirror link (for pastes)."""
    lay = {k: v for k, v in (st.get("layer") or {}).items() if k not in ("group", "mirror")}
    st = {k: v for k, v in st.items() if k != "layer"}
    return dict(st, layer=lay) if lay else st


def pasted(st):
    """Copy for pasting: no group, and a generic "Line 2"-style name dropped so it counts on ("Line 4")."""
    st = without_group(st)
    lay = st.get("layer") or {}
    word, _, num = (lay.get("name") or "").rpartition(" ")
    if word == tr(kind_key(st)) and num.isdigit():
        lay = {k: v for k, v in lay.items() if k != "name"}
        st = {k: v for k, v in st.items() if k != "layer"}
        return dict(st, layer=lay) if lay else st
    return st


class DrawerLayers:
    # ------------------------------------------------------------ what's shown / pickable

    def layer(self, i):
        return self.strokes[i].get("layer") or {}

    def is_hidden(self, i):
        return bool(self.layer(i).get("hidden"))

    def is_locked(self, i):
        return bool(self.layer(i).get("lock"))

    def group_of(self, i):
        return self.layer(i).get("group")

    def members(self, group):
        return [i for i in range(len(self.strokes)) if self.group_of(i) == group]

    def pickable(self, i):
        """Whether stroke i can be picked on the board (not hidden, not locked)."""
        return not (self.is_hidden(i) or self.is_locked(i))

    def shown_idx(self):
        return [i for i in range(len(self.strokes)) if not self.is_hidden(i)]

    def shown(self):
        """Shown strokes without layer data (so renaming or locking doesn't redo the areas)."""
        return [{k: v for k, v in self.strokes[i].items() if k != "layer"} for i in self.shown_idx()]

    def bare(self):
        """Every stroke, hidden too, without layer data."""
        return [{k: v for k, v in st.items() if k != "layer"} for st in self.strokes]

    def movable(self):
        """Picked strokes the board may change (not hidden or locked)."""
        return [i for i in self.chosen() if self.pickable(i)]

    def mates(self, i):
        """What a click on stroke i picks: its group's pickable strokes, else just i."""
        g = self.group_of(i)
        return [k for k in self.members(g) if self.pickable(k)] if g else [i]

    def layer_names(self):
        """Each stroke's list name: its own, else its kind and the next number ("Curve 2"; taken numbers count)."""
        last, out = {}, []
        for st in self.strokes:
            key = kind_key(st)
            name = (st.get("layer") or {}).get("name")
            word, _, num = (name or "").rpartition(" ")
            if name and word == tr(key) and num.isdigit():
                last[key] = max(last.get(key, 0), int(num))
            elif not name:
                last[key] = last.get(key, 0) + 1
                name = f"{tr(key)} {last[key]}"
            out.append(name)
        return out

    def edit_layers(self, changes, order=None):
        """changes: {stroke: {key: value}}, a false value takes the key off; order: new stroke order, first drawn first.
        One undo step."""
        new = {}
        table = self.mirror_table() if self.mirror_mode() != "off" else {}
        for i, ch in list(changes.items()):  # Mirror: linked strokes follow a hide or lock.
            for k in self.mirror_mates(i, table) if table else []:
                if k not in changes and {"hidden", "lock"} >= set(ch):
                    changes[k] = ch
        for i, ch in changes.items():
            lay = dict(self.layer(i))
            for k, v in ch.items():
                if v:
                    lay[k] = v
                else:
                    lay.pop(k, None)
            if lay != self.layer(i):
                new[i] = lay
        if not new and (order is None or order == list(range(len(self.strokes)))):
            return
        self.push_undo()
        for i, lay in new.items():
            st = dict(self.strokes[i])
            st.pop("layer", None)
            if lay:
                st["layer"] = lay
            self.strokes[i] = st
        gone = {i for i in new if self.is_hidden(i)}
        if self.sel in gone:
            self.sel = None
        self.picks -= gone
        if order is not None:
            self.reorder(order)
        self.tidy_groups()
        self.changed(settle=False)  # hiding isn't erasing: coloured areas keep their spots

    def keep_names(self):
        """Gives every unnamed stroke its current name before strokes move."""
        for i, name in enumerate(self.layer_names()):
            if not self.layer(i).get("name"):
                self.strokes[i] = dict(self.strokes[i], layer=dict(self.layer(i), name=name))

    def reorder(self, order):
        """Reorder strokes to order (old indices, first drawn first); picks follow their strokes."""
        if order != list(range(len(self.strokes))):
            self.keep_names()
        new = {old: k for k, old in enumerate(order)}
        self.strokes = [self.strokes[i] for i in order]
        self.sel = new.get(self.sel)
        self.picks = {new[i] for i in self.picks}

    def tidy_groups(self):
        """Groups' strokes together, at the place of their top stroke."""
        top_down, done, out = list(range(len(self.strokes) - 1, -1, -1)), set(), []
        for i in top_down:
            if i not in done:
                g = self.group_of(i)
                run = [k for k in top_down if self.group_of(k) == g] if g else [i]
                out += run
                done.update(run)
        if out[::-1] != list(range(len(self.strokes))):
            self.reorder(out[::-1])

    def group_strokes(self, idx):
        """Make idx a new group ("Group 3"), placed at its top stroke."""
        if not idx:
            return
        taken, n = {self.group_of(i) for i in range(len(self.strokes))}, 1
        while tr("layers.group_name", n=n) in taken:
            n += 1
        self.edit_layers({i: {"group": tr("layers.group_name", n=n)} for i in idx})

    def ungroup(self, idx):
        """Take apart the groups of strokes idx; the strokes stay in place."""
        groups = {self.group_of(i) for i in idx} - {None}
        self.edit_layers({i: {"group": None} for g in groups for i in self.members(g)})

    def layer_menu_items(self, m, idx):
        """Add group, ungroup, invert, hide and lock items to a stroke menu."""
        m.add_command(label=tr("layers.group"), command=lambda: self.group_strokes(idx),
                      state="normal" if idx else "disabled")
        m.add_command(label=tr("layers.ungroup"), command=lambda: self.ungroup(idx),
                      state="normal" if any(self.group_of(i) for i in idx) else "disabled")
        m.add_separator()
        m.add_command(label=tr("layers.invert"), command=self.invert_picks)
        hidden = bool(idx) and all(self.is_hidden(i) for i in idx)
        m.add_command(label=tr("layers.show_picked" if hidden else "layers.hide_picked"),
                      command=lambda: self.edit_layers({i: {"hidden": not hidden} for i in idx}))
        locked = bool(idx) and all(self.is_locked(i) for i in idx)
        m.add_command(label=tr("layers.unlock_picked" if locked else "layers.lock_picked"),
                      command=lambda: self.edit_layers({i: {"lock": not locked} for i in idx}))

    def invert_picks(self):
        """Pick every shown stroke not picked now (locked ones too)."""
        now = set(self.chosen())
        idx = [i for i in self.shown_idx() if i not in now]
        self.sel, self.picks, self.boxes = (idx[-1] if idx else None), set(idx[:-1]), []
        self.redraw()

    # ------------------------------------------------------------ the list

    def build_layers(self, side):
        s = self.scale
        box = self.layers_box = ttk.LabelFrame(side, text=tr("layers.title"), padding=4)
        box.pack(fill="both", expand=True, pady=(8, 0))
        row_lines(self)
        t = self.layers = ttk.Treeview(box, style="Layers.Treeview", columns=("eye", "lock"), show="tree headings",
                                       selectmode="extended", height=8)  # rows shown before it scrolls
        t.heading("#0", text=tr("layers.strokes"), anchor="w")
        t.heading("eye", text=EYE)
        t.heading("lock", text=LOCK)
        t.column("#0", width=int(150 * s), stretch=True)
        for col in ("eye", "lock"):
            t.column(col, width=int(30 * s), minwidth=int(30 * s), stretch=False, anchor="center")
        t.tag_configure("hidden", foreground=look.SOFT_TEXT)
        t.tag_configure("group", font=look.font(9, "bold"))
        sb = ttk.Scrollbar(box, orient="vertical", command=t.yview)
        t.config(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        t.bind("<ButtonPress-1>", self.layer_press)
        t.bind("<B1-Motion>", self.layer_drag)
        t.bind("<ButtonRelease-1>", self.layer_release)
        bind_double(t, self.layer_double, self.layer_press)
        t.bind("<ButtonPress-3>", self.layer_right_click)
        t.bind("<<TreeviewSelect>>", lambda e: self.layer_picked())
        t.bind("<F2>", lambda e: (self.rename_layer(), "break")[1])
        t.bind("<Delete>", lambda e: (self.delete_layers(), "break")[1])
        t.bind("<BackSpace>", lambda e: "break")
        self._layer_rows = None  # rows the list shows; sync_layers rebuilds it when they change
        self._layer_echo = None  # rows sync_layers set (their picked events aren't the user's)
        self._layer_press = None  # [row, press y, dragged yet, keep picks]
        self._closed = set()  # names of folded groups
        self._drop_line = tk.Frame(t, height=max(2, round(2 * s)), background=look.HANDLE)
        self.layer_entry = None

    def sync_layers(self):
        """Rebuild the list from the strokes and the board's picks."""
        t = self.layers
        names = self.layer_names()
        rows = tuple((n, self.is_hidden(i), self.is_locked(i), self.group_of(i)) for i, n in enumerate(names))
        for g in t.get_children():  # keep folded groups folded
            if g.startswith(GROUP):
                (self._closed.discard if t.item(g, "open") else self._closed.add)(g[len(GROUP):])
        if rows != self._layer_rows:
            self._layer_rows = rows
            t.delete(*t.get_children())
            for i in range(len(rows) - 1, -1, -1):  # last drawn on top
                name, hidden, locked, g = rows[i]
                parent = ""
                if g:
                    parent = GROUP + g
                    if not t.exists(parent):
                        mem = self.members(g)
                        off = all(self.is_hidden(k) for k in mem)
                        t.insert("", "end", iid=parent, text=g, open=g not in self._closed,
                                 values=("" if off else EYE, LOCK if all(self.is_locked(k) for k in mem) else ""),
                                 tags=("group", "hidden") if off else ("group",))
                t.insert(parent, "end", iid=f"s{i}", text=name,
                         values=("" if hidden else EYE, LOCK if locked else ""), tags=("hidden",) if hidden else ())
        chosen = set(self.chosen())
        want = [f"s{i}" for i in chosen] + [GROUP + g for g in {self.group_of(i) for i in chosen} - {None}
                                            if set(self.members(g)) <= chosen]
        if set(t.selection()) != set(want):
            t.selection_set(want)
            if self.sel is not None:
                t.see(f"s{self.sel}")
        self._layer_echo = set(want)  # picked events from this selection arrive later: layer_picked skips them

    def row_stroke(self, row):
        return int(row[1:]) if row and row.startswith("s") else None

    def row_members(self, row):
        """The strokes a row stands for: its stroke, or its group's."""
        if row and row.startswith(GROUP):
            return self.members(row[len(GROUP):])
        i = self.row_stroke(row)
        return [] if i is None else [i]

    def layer_picked(self):
        """Make the list's picked rows the board's picks; the last row clicked is the main one."""
        t = self.layers
        if set(t.selection()) == self._layer_echo:  # list set from the board: not a click
            return
        idx = sorted({i for row in t.selection() for i in self.row_members(row)})
        if set(idx) == set(self.chosen()):
            return
        focus = self.row_members(t.focus())
        main = focus[-1] if focus and focus[-1] in idx else (idx[-1] if idx else None)
        self.sel, self.picks, self.boxes = main, set(idx) - {main}, []
        self.redraw()

    def layer_press(self, e):
        t = self.layers
        self.end_layer_rename(True)
        if t.identify_region(e.x, e.y) == "heading":
            return "break"
        row = t.identify_row(e.y)
        idx = self.row_members(row)
        if not idx:
            if self.chosen():
                self.deselect()
                self.redraw()
            return "break"
        col = t.identify_column(e.x)
        if col == "#1":  # eye; a group's eye covers all its strokes
            if e.state & ALT:
                self.solo_layer(idx)
            else:
                off = not all(self.is_hidden(i) for i in idx)
                self.edit_layers({i: {"hidden": off} for i in idx})
            return "break"
        if col == "#2":
            on = not all(self.is_locked(i) for i in idx)
            self.edit_layers({i: {"lock": on} for i in idx})
            return "break"
        if "indicator" in t.identify_element(e.x, e.y):  # fold arrow: the tree handles it
            return None
        keep = row in t.selection() and not e.state & (CTRL | SHIFT)
        self._layer_press = [row, e.y, False, keep]
        if keep:  # keep picks so a group can be dragged together
            t.focus(row)
            return "break"
        return None

    def layer_drag(self, e):
        p = self._layer_press
        if not p:
            return "break"
        if not p[2] and abs(e.y - p[1]) > DRAG_PX:
            p[2] = True
        if p[2]:
            _, y = self.drop_spot(e.y)
            self._drop_line.place(x=0, y=y - 1, relwidth=1)
        return "break"

    def layer_release(self, e):
        p, self._layer_press = self._layer_press, None
        self._drop_line.place_forget()
        if not p:
            return
        if p[2]:
            self.move_layers(self.drop_spot(e.y)[0], whole=p[0].startswith(GROUP))
        elif p[3]:  # a click (no drag) on a picked row picks only that row
            self.layers.selection_set([p[0]])

    def visible_rows(self):
        """Rows top to bottom as shown; folded groups' strokes left out."""
        t, out = self.layers, []
        for r in t.get_children():
            out.append(r)
            if r.startswith(GROUP) and t.item(r, "open"):
                out += t.get_children(r)
        return out

    def drop_spot(self, y):
        """Drop at height y: (shown rows above it, the line's y)."""
        t = self.layers
        seen = [(k, t.bbox(r)) for k, r in enumerate(self.visible_rows())]
        seen = [(k, bx) for k, bx in seen if bx]  # rows in view only
        if not seen:
            return 0, 0
        for k, (_, y0, _, h) in seen:
            if y < y0 + h / 2:
                return k, y0
        k, (_, y0, _, h) = seen[-1]
        return k + 1, y0 + h

    def move_layers(self, place, whole=False):
        """Move the picks below `place` shown rows: joining the group they land in, or leaving theirs; whole groups stay
        groups."""
        moving = set(self.chosen())
        if not moving:
            return
        rows = self.visible_rows()
        top_down = list(range(len(self.strokes) - 1, -1, -1))
        place_of = {i: k for k, i in enumerate(top_down)}  # a dict: list.index took 0.2 s a drop at 8,000 strokes
        groups = {self.group_of(i) for i in moving}
        whole = whole or (None not in groups and moving == {i for g in groups for i in self.members(g)})

        def group_at(row):
            if row is None:
                return None
            if row.startswith(GROUP):
                return row[len(GROUP):] if self.layers.item(row, "open") else None
            return self.group_of(self.row_stroke(row))

        def through(row):  # how many strokes (top down) are at or above this row
            mem = self.row_members(row)
            if row.startswith(GROUP) and self.layers.item(row, "open"):
                return min(place_of[i] for i in mem)  # a group's row sits above its strokes
            return max(place_of[i] for i in mem) + 1

        above_row = rows[place - 1] if place else None
        below_row = rows[place] if place < len(rows) else None
        target = group_at(above_row)
        if above_row and not above_row.startswith(GROUP) and group_at(below_row) != target:
            target = None  # below a group's last stroke: out of it
        cut = through(above_row) if above_row else 0
        if whole and target:  # no groups in groups: go above the target
            cut, target = min(place_of[i] for i in self.members(target)), None
        above = [i for i in top_down[:cut] if i not in moving]
        rest = [i for i in top_down if i not in moving]
        order = above + [i for i in top_down if i in moving] + rest[len(above):]
        changes = {} if whole else {i: {"group": target} for i in moving}
        self.edit_layers(changes, order=order[::-1])

    def solo_layer(self, idx):
        """Alt+click an eye: show only these strokes; again = all shown."""
        others = [k for k in range(len(self.strokes)) if k not in idx]
        if not any(self.is_hidden(i) for i in idx) and others and all(self.is_hidden(k) for k in others):
            self.edit_layers({k: {"hidden": False} for k in others})
        else:
            self.edit_layers({k: {"hidden": k not in idx} for k in range(len(self.strokes))})

    def delete_layers(self):
        """Del in the list: delete the picked strokes, locked or hidden too."""
        idx = self.chosen()
        if idx:
            self.push_undo()
            self.remove_strokes(idx)
            self.changed()

    def layer_right_click(self, e):
        """Row menu; picks the row first if it isn't picked."""
        t = self.layers
        self.end_layer_rename(True)
        row = t.identify_row(e.y)
        if not row:
            return "break"
        if row not in t.selection():
            t.selection_set([row])
            t.focus(row)
            self.layer_picked()
        idx = self.chosen()
        m = tk.Menu(self, tearoff=0)
        self.layer_menu_items(m, idx)
        m.add_separator()
        m.add_command(label=tr("layers.rename"), accelerator=tr("menu.key_f2"), command=lambda: self.rename_layer(row))
        m.add_command(label=tr("layers.delete"), accelerator=tr("drawer.del"), command=self.delete_layers)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()
        return "break"

    def layer_double(self, e):
        t = self.layers
        row = t.identify_row(e.y)
        if row and t.identify_column(e.x) == "#0":
            if "indicator" in t.identify_element(e.x, e.y):
                return None
            self.rename_layer(row)
        elif row:  # quick double clicks on eye / lock toggle each time
            return self.layer_press(e)
        return "break"

    def rename_layer(self, row=None):
        """Edit box on a row name: Enter or click away saves, Esc cancels. An empty stroke name gives its default back;
        an empty group name changes nothing."""
        t = self.layers
        row = row or t.focus() or next(iter(t.selection()), None)
        if not self.row_members(row) or self.layer_entry:
            return
        t.see(row)
        t.update_idletasks()
        bx = t.bbox(row, "#0")
        if not bx:
            return
        x, y, w, h = bx
        box = self.layer_entry = ttk.Entry(t)
        box.row = row
        box.insert(0, t.item(row, "text"))
        box.select_range(0, "end")
        box.icursor("end")
        box.place(x=x, y=y - 2, width=w, height=h + 4)
        box.focus_set()
        box.bind("<Return>", lambda e: (self.end_layer_rename(True), t.focus_set(), "break")[2])
        box.bind("<Escape>", lambda e: (self.end_layer_rename(False), t.focus_set(), "break")[2])
        box.bind("<FocusOut>", lambda e: self.end_layer_rename(True))

    def end_layer_rename(self, keep):
        box, self.layer_entry = self.layer_entry, None
        if not box:
            return
        row, text = box.row, "".join(c for c in box.get() if c >= " ").strip()[:100].strip()
        box.destroy()
        if not keep:
            return
        if row.startswith(GROUP):  # a group: name clashes get a number
            old = row[len(GROUP):]
            if not text or text == old or not self.members(old):
                return
            taken, name, k = {self.group_of(i) for i in range(len(self.strokes))} - {old}, text, 2
            while name in taken:
                name, k = f"{text} ({k})", k + 1
            self.edit_layers({i: {"group": name} for i in self.members(old)})
            return
        i = self.row_stroke(row)
        if i >= len(self.strokes) or text == self.layer_names()[i]:  # a name equal to the default isn't stored: the
        # kind's count keeps going
            return
        self.edit_layers({i: {"name": text}})
