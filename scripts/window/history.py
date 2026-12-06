"""Undo / redo (Ctrl+Z / Ctrl+Y, push_undo, _restore) and the History panel: every undo step by name, oldest at the top; click one to go back (or forward) to it. The
toolbar's History box shows / hides it (off on a fresh start). It sits in the side panel between Project and Shapes;
Undock puts it in a window of its own (Dock, or closing that window, puts it back). The steps themselves are
App.undo_stack / redo_stack: (shapes as undo_state, name, sel_state(), hz) steps."""

import json
import tkinter as tk
from tkinter import ttk

from files.lang import tr
from files.own_tracks import clean_file_gone, clean_file_order, clean_file_props, clean_own_tracks
from notes import loaded_map
from window import rebar_edit
from notes.loaded import extract_groups
from notes.engine import BIG_MARK, BIG_TEXT, with_big
from notes.merge import merge_parts
from notes.text import Strokes, strokes_token
from notes.tempo import TempoSnap, changed as tempo_edited, snap_line, tempo_snap
from window import look
from window.widgets import ListTip, Tooltip, fit_screen, placed

CH10_OFF = "ch10_off"  # (an undo step's mark: made by unticking "Use channel 10", App.on_use_ch10)
GONE = object()  # (a save mark's step cut by the 300 limit: never the newest step again = unsaved)


def _big_texts(sh):
    """The places a big text (pasted / image notes, many MB) sits in a shape: (dict, key) pairs. In the shape
    itself or in a merge's parts (its recipe, or the shape its notes Split back into), merges of merges too."""
    got = [(sh, k) for k, v in sh.items() if isinstance(v, str) and len(v) > BIG_TEXT]
    for p in merge_parts(sh):
        got += _big_texts(p)
    return got


class State(tuple):
    """undo_state's shapes: one part per shape, its JSON or (JSON, its big texts). A shape unchanged since the last
    state shares that state's very string, so a step costs only what changed (audit 2026-12-06: 120 drawings were
    9.5 MB a step, 2.8 GB for 300 steps)."""
    __slots__ = ()


_POOL = {}  # (the last state's JSON strings, each kept as itself: an equal one made again is swapped for it)


KEEP_STROKES = 16  # (a text with this many letter outlines or more: its strokes kept as they are, not written out)


class KeptStrokes:
    """A text's strokes kept by an undo step as they are (text.Strokes, never changed in place): writing out ~38,000
    points took ~30 ms a change on an 800-letter text. Its own list (the shape's list may get new items later),
    the same stroke dicts. Equal = the same fingerprint (a hash of the very numbers)."""
    __slots__ = ("items", "fp")

    def __init__(self, strokes):
        self.items, self.fp = list(strokes), strokes.fp

    def __eq__(self, other):
        return isinstance(other, KeptStrokes) and other.fp == self.fp

    def __hash__(self):
        return hash(self.fp)

    def strokes(self):
        return Strokes(self.items, self.fp)


def _kept_strokes(sh):
    """(sh, "strokes") when sh is a text whose strokes can be kept as they are (KeptStrokes), else nothing."""
    st = sh.get("strokes")
    if (isinstance(sh.get("text"), dict) and type(st) is Strokes and len(st) >= KEEP_STROKES
            and strokes_token(st)):
        return [(sh, "strokes")]
    return []


def undo_state(shapes):
    """The shapes as an undo step keeps them (State): per shape its JSON, or with big texts (JSON, the texts) where
    the JSON has a mark in each one's place. The texts are the shapes' own strings, shared, never copied (a 4 M-note
    paste is 60 MB: every step copying it ran out of memory); long texts' letter strokes the same way (KeptStrokes);
    a sliced piece's whole too (shared by its pieces; never changed in place). Equal states = equal shapes."""
    global _POOL
    pool, new = _POOL, {}
    parts = []
    for sh in shapes:
        part = _part(sh)
        js = part if isinstance(part, str) else part[0]
        js = new.setdefault(js, pool.get(js, js))  # (the string kept already, if equal)
        parts.append(js if isinstance(part, str) else (js, part[1]))
    _POOL = new
    return State(parts)


def _part(sh):
    """One shape as undo_state keeps it."""
    places = _big_texts(sh) + _kept_strokes(sh)
    c = sh.get("cut")
    whole = c["whole"] if isinstance(c, dict) and isinstance(c.get("whole"), dict) else None
    if not places and whole is None:
        return json.dumps(sh)
    was = [d[k] for d, k in places]
    texts = [KeptStrokes(v) if k == "strokes" else v for (_, k), v in zip(places, was)]
    try:
        for i, (d, k) in enumerate(places):
            d[k] = BIG_MARK + str(i)
        if whole is not None:
            c["whole"] = BIG_MARK + str(len(texts))
            texts.append(whole)
        return json.dumps(sh), tuple(texts)
    finally:
        for (d, k), text in zip(places, was):
            d[k] = text
        if whole is not None:
            c["whole"] = whole


def as_state(state, shapes):
    """A state given as plain JSON (json.dumps of the shapes, made by a tool window) -> undo_state's, its big
    texts swapped for the same ones in shapes (shared, not kept twice)."""
    if not isinstance(state, str):
        return state
    got = undo_state(json.loads(state))
    same = {d[k]: d[k] for sh in shapes for d, k in _big_texts(sh)}
    if not same:
        return got
    return State(p if isinstance(p, str) else (p[0], tuple(same.get(t, t) if isinstance(t, str) else t for t in p[1]))
                 for p in got)  # (wholes: dicts)


def load_state(state):
    """An undo state -> the shapes (big texts put back as the very strings kept). Plain JSON (a tool window's) too."""
    if isinstance(state, str):
        return json.loads(state)
    if not isinstance(state, State) and len(state) == 2 and isinstance(state[0], str) and state[0][:1] == "[":
        state = [(json.dumps(sh), tuple(state[1])) for sh in json.loads(state[0])]  # (old (JSON, texts): saved cases)
    shapes = [json.loads(p) if isinstance(p, str) else with_big(json.loads(p[0]), p[1]) for p in state]
    for sh in shapes:  # (kept strokes: a Strokes of its own each time, the same stroke dicts)
        if isinstance(sh.get("strokes"), KeptStrokes):
            sh["strokes"] = sh["strokes"].strokes()
    return shapes

START = tr("history.start")  # the first row: the oldest state still kept
FUTURE = look.FUTURE  # steps undone (Ctrl+Y / clicking them brings them back; a new change drops them)
EDIT_NAMES = {"vel0": tr("history.velocity"), "vel1": tr("history.velocity"), "point": tr("history.move_a_point"),
              "smooth": tr("history.straighten"), "pattern": tr("history.pattern"),
              "shape": tr("history.shape"), "polygon": tr("history.polygon"), "by_snap": tr("app.by_snap"),
              "gliss": tr("history.gliss_grids"), "gliss_keys": tr("history.gliss_keys"),
              "gliss_step": tr("history.gliss_step"), "gliss_copies": tr("history.gliss_copies"),
              "gliss_len": tr("history.gliss_len"), "gliss_timing": tr("history.gliss_timing"),
              "gliss_smooth": tr("history.gliss_smooth")}


def edit_name(key):
    """The History name of a typing / number box edit (App.begin_edit's key)."""
    kind = key[0] if isinstance(key, tuple) else key
    if kind == "field":
        return EDIT_NAMES.get(key[2], key[2])
    if kind == "tumour":
        return tr("history.tumour", key=key[2]) if len(key) > 2 else tr("history.tumours")
    return EDIT_NAMES.get(kind, tr("app.change"))


class HistoryPanel:
    """Mixed into App."""

    def _build_history(self, side):
        self.history_undocked = False
        self.history_pos = ""  # the undocked window's size and place ("WxH+x+y", remembered in the autosave)
        self.history_window = None
        self._history_sig = None
        self._history_jumping = False  # (history_jump)
        box = self.history_box = ttk.LabelFrame(side, text=tr("history.history"), padding=6)  # (packed when shown)
        self.history_frame = self._history_list(box, 6)
        self.history_frame.pack(fill="x")

    def _history_list(self, parent, height):
        """The list and its Undock / Dock button, in parent."""
        frame = ttk.Frame(parent)
        row = ttk.Frame(frame)
        row.pack(side="bottom", fill="x", pady=(4, 0))
        ttk.Label(row, text=tr("history.click_a_step_to_go_back"), foreground=look.HINT).pack(side="left")
        b = ttk.Button(row, text=tr("history.dock") if parent is not self.history_box else tr("history.undock"),
                       command=self.toggle_history_dock)
        b.pack(side="right")
        Tooltip(b, tr("history.dock_tip"))
        lst = tk.Listbox(frame, height=height, activestyle="none", exportselection=False, font=look.font(9))
        sb = ttk.Scrollbar(frame, orient="vertical", command=lst.yview)
        lst.config(yscrollcommand=sb.set)
        lst.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        lst.bind("<<ListboxSelect>>", lambda e: self.history_clicked(lst))
        ListTip(lst)
        lst.bind("<ButtonRelease-1>", lambda e: self.roll.focus_set(), add="+")  # (keys back to the piano roll)
        self.history_list = lst
        return frame

    def history_rows(self):
        """(names, current row): Start, the steps done, then the ones undone (still there for redo)."""
        done = [step[1] for step in self.undo_stack]
        undone = [step[1] for step in reversed(self.redo_stack)]
        return [START] + done + undone, len(done)

    def sync_history(self, force=False):
        """Refresh the list if the steps changed (cheap to call often)."""
        self.sync_window_title()  # (the * for unsaved changes follows the steps)
        if not hasattr(self, "history_list") or not self.show_history.get() or self._history_jumping:
            return
        names, now = self.history_rows()
        sig = (names, now)  # (the names themselves: a step replaced by another can sit at the same spot in memory)
        if sig == self._history_sig and not force:
            return
        self._history_sig = sig
        lst = self.history_list
        top = lst.yview()[0]  # (refilling it scrolls to the top: put the scroll back, see() below only moves it if needed)
        lst.delete(0, "end")
        for i, name in enumerate(names):
            lst.insert("end", f"{name}")
            if i > now:
                lst.itemconfig(i, foreground=FUTURE, selectforeground=look.FUTURE_PICKED)
        lst.selection_clear(0, "end")
        lst.selection_set(now)
        lst.yview_moveto(top)
        lst.see(now)

    def history_clicked(self, lst):
        cur = lst.curselection()
        if cur:
            self.history_jump(cur[0])

    def history_jump(self, row):
        """Undo / redo until row is the current step. A lasso loop there: it goes instead, like Ctrl+Z."""
        if self.roll.lasso_undo(whole=True):
            self.sync_history(force=True)
            return
        self.roll.cancel_draft()
        self.settle_windows()  # (a window's try kept as its own step FIRST, then counted: hunt, it landed short)
        self._history_jumping = True  # (no list refresh on the way)
        try:
            n = len(self.undo_stack) - row
            if n > 0:
                self._restore(self.undo_stack, self.redo_stack, n)
            elif n < 0 and self.redo_stack:  # (a step kept just now drops the redo steps: nothing to go forward to)
                self._restore(self.redo_stack, self.undo_stack, min(-n, len(self.redo_stack)))
        finally:
            self._history_jumping = False
        self.sync_history(force=True)

    def drop_empty_step(self, before):
        """The last step changed nothing (e.g. a click on a shape without dragging it): it's taken out, so it
        doesn't show in the History (before: the shapes as JSON / undo_state now, before the next change)."""
        before = as_state(before, self.shapes)
        tempo_edited()
        if (self.undo_stack and self.undo_stack[-1][0] == before and not self.redo_stack
                and self.step_tempo(self.undo_stack[-1]) == tempo_snap(self.tempo)
                and self.step_tracks(self.undo_stack[-1]) == json.dumps(self.own_tracks)
                and self.step_deleted(self.undo_stack[-1]) == json.dumps(self.deleted)
                and self.step_file_order(self.undo_stack[-1]) == json.dumps(self.file_order)
                and self.step_file_gone(self.undo_stack[-1]) == json.dumps(self.file_gone)
                and self.step_file_props(self.undo_stack[-1]) == json.dumps(self.file_props)
                and self.step_loaded_map(self.undo_stack[-1]) == json.dumps(self.loaded_map)
                and self.step_rebar(self.undo_stack[-1]) is rebar_edit.of(self)
                and (len(self.undo_stack[-1][2]) <= 16 or self.undo_stack[-1][2][16] == self.start_track)):
            aside = self.kept_aside()
            self.undo_stack.pop()
            self.put_back_kept(aside)

    def forget_pool(self):
        """Open / New: the old project's shape strings undo_state kept to share are let go."""
        _POOL.clear()

    def kept_aside(self):
        """What the newest step put aside (the steps undone before it, the oldest ones the 300 limit cut, the save
        marks that cut moved), for put_back_kept."""
        return (getattr(self, "_redo_kept", None), getattr(self, "_trimmed", None),
                getattr(self, "_trim_marks", None), len(self.undo_stack))

    def put_back_kept(self, aside):
        """The newest step taken out for good (kept_aside before it went): the steps undone before it and the
        oldest ones the 300 limit cut for it come back, the save marks as they were."""
        kept, trimmed, marks, at = aside
        if kept and kept[1] == at:
            self.redo_stack[:] = kept[0]
        if trimmed:
            self.undo_stack[:0] = trimmed
            if marks:
                old, new, old_rec, new_rec = marks
                if getattr(self, "_saved_mark", None) is new:
                    self._saved_mark = old
                rec = self.__dict__.get("_saving")
                if rec is not None and rec["mark"] is new_rec:
                    rec["mark"] = old_rec
        self._redo_kept = self._trimmed = self._trim_marks = None

    def forget_newest_step(self):
        """The newest step taken back and forgotten, not kept for Ctrl+Y (a failed paste, a refused move, Cancel):
        the History as it was before it."""
        if not self.undo_stack:
            return
        aside = self.kept_aside()
        self._restore(self.undo_stack, self.redo_stack)
        self.redo_stack.pop()
        self.put_back_kept(aside)
        self.sync_history()

    def _cut_oldest(self):
        """Past 300 steps the oldest go. A save mark on the last one cut = Start now (Start is its state); on Start
        or an earlier one = out of reach: unsaved (audit 2026-12-06: Start said "saved" on another state)."""
        cut = self._trimmed = self.undo_stack[:-300]
        del self.undo_stack[:-300]
        self._trim_marks = None
        if not cut:
            return

        def moved(m):
            if m is None:
                return None
            if m[0] is cut[-1]:
                return (None,) + tuple(m[1:])
            if m[0] is None or any(m[0] is s for s in cut):
                return (GONE,) + tuple(m[1:])
            return m
        old = getattr(self, "_saved_mark", None)
        rec = self.__dict__.get("_saving")
        old_rec = rec["mark"] if rec is not None else None
        new, new_rec = moved(old), moved(old_rec)
        if new is old and new_rec is old_rec:
            return
        self._saved_mark = new
        if rec is not None:
            rec["mark"] = new_rec
        self._trim_marks = (old, new, old_rec, new_rec)

    def settle_history(self):
        """After a mouse drag: a step that changed nothing goes."""
        if self.undo_stack and not self.redo_stack and not self.roll.drag:
            self.drop_empty_step(undo_state(self.shapes))
            self.sync_history()

    # ------------------------------------------------------------ docked / undocked

    def toggle_history(self, tip=True):
        """The toolbar's History box: show the list (docked or in its window, whichever it was) or hide it."""
        if self.show_history.get():
            if self.history_undocked:
                self._history_window()
            else:
                self.history_box.pack(fill="x", pady=(8, 0), before=self.shapes_box)
                if tip:  # (asked for now; a start putting the saved look back keeps a shut panel shut)
                    self.open_shut_side()
            self.sync_history(force=True)
            if tip:
                self.tips.show("history")
        else:
            if self.history_window:
                self.remember_history()
                self.history_window.destroy()
                self.history_window = None
            self.history_box.pack_forget()
        self.schedule_autosave()

    def toggle_history_dock(self):
        if self.history_undocked:
            self.dock_history()
        else:
            self.undock_history()
        self.schedule_autosave()

    def undock_history(self):
        self.history_undocked = True
        self.history_box.pack_forget()
        self._history_window()

    def _history_window(self):
        self.history_frame.destroy()
        win = self.history_window = tk.Toplevel(self)
        win.title(tr("history.history"))
        win.transient(self)
        win.minsize(int(200 * self.scale), int(160 * self.scale))
        win.geometry(placed(win, self.history_pos) or f"{int(260 * self.scale)}x{int(360 * self.scale)}")
        fit_screen(win)
        self.history_frame = self._history_list(win, 16)
        self.history_frame.pack(fill="both", expand=True, padx=6, pady=6)
        win.protocol("WM_DELETE_WINDOW", self.toggle_history_dock)
        win.bind("<Configure>", lambda e: e.widget is win and self.remember_history(), add="+")
        win.bind("<Escape>", lambda e: self.roll.focus_set())
        self.sync_history(force=True)

    def remember_history(self):
        win = self.history_window
        if win and win.winfo_exists():
            self.history_pos = win.wm_geometry()

    def dock_history(self):
        self.history_undocked = False
        if self.history_window:
            self.remember_history()
            self.history_window.destroy()
            self.history_window = None
        self.history_frame.destroy()
        self.history_frame = self._history_list(self.history_box, 6)
        self.history_frame.pack(fill="x")
        self.history_box.pack(fill="x", pady=(8, 0), before=self.shapes_box)
        self.open_shut_side()
        self.sync_history(force=True)
        self.roll.focus_set()

    def open_shut_side(self):
        """History docked into a shut side panel would be out of sight: the panel opens (hunt 2026-11-10, user
        took A: History asked for = History shown)."""
        if not self.side_is_open():
            self.open_side()


    # ------------------------------------------------------------ undo / redo

    def settle_windows(self):
        """The windows trying changes out (note tools, tumours, sustain) keep them as their own steps. Several at
        once: the first step takes back what ALL of them tried, the next all but the first's... (each step was
        made from the shapes as they are, which hold every window's tries: undoing them all came back to one)."""
        ws = [w for w in (self.claw_window, self.strum_window, self.chop_window, self.trim_window, self.path_window,
                          self.tumour_window, self.sustain_window, self.subtract_window, self.extend_window, self.strips_window) if w]
        waiting = [w for w in ws if w.pending()]
        for w in ws:
            w.settle(also=waiting[waiting.index(w) + 1:] if w in waiting else ())

    def push_undo(self, state=None, name=None):
        """Remember the shapes (or `state`, shapes saved earlier as JSON) for Ctrl+Z; name = what the step does
        (the History panel)."""
        self.settle_windows()  # (the claw / strum / tumours / sustain being tried out are kept first, as own steps)
        sc = self._scrub
        if sc and sc["active"]:  # stepping a number box: only its first step takes an undo step
            if sc["pushed"]:
                return
            sc["pushed"] = True
        else:
            self._scrub = None
        own = bool(self.hz_window and self.hz_window.own_step)  # (made there, whatever has the keyboard now)
        self.add_undo_step(state or undo_state(self.shapes), name, hz=own or self.in_hz())
        if sc and sc["active"]:
            sc["at"] = len(self.undo_stack)  # (take_back_scrub: still the last step?)

    def take_back_scrub(self, gesture):
        """Ctrl+Z while a number box's label is held (Scrub.cancel): its step goes, not even kept for redo; the
        steps undone before it and the oldest ones the 300 limit dropped come back."""
        sc = self._scrub
        if sc and sc["gesture"] is gesture and sc["pushed"] and sc.get("at") == len(self.undo_stack):
            self.forget_newest_step()
        self._scrub = None

    def add_undo_step(self, before, name=None, sel=None, hz=False):
        """push_undo without its checks (before: the shapes as JSON or history.undo_state). The selection is kept with
        it (sel: the one from when `before` was saved, sel_state(); default: now): undo puts it back with the shapes
        (shapes are picked by number, which can point at another shape after undo). hz: made in the Hz bass window
        (key_undo)."""
        before = as_state(before, self.shapes)
        now = self.sel_state()
        if sel and len(sel) > 8:  # (a step saved late, e.g. a tool window's try: the tempo line as it is now, its
            # own edits meanwhile were steps of their own; undoing this one must not take them back)
            sel = tuple(sel[:8]) + tuple(now[8:])
        self.drop_empty_step(before)
        self.undo_stack.append((before, name or tr("app.change"), sel or now, hz))
        self._cut_oldest()  # (put back by drop_empty_step if this step changes nothing)
        # the undone steps are kept aside until this step turns out to change something (a click on a shape that
        # doesn't drag it mustn't throw them away: drop_empty_step brings them back)
        self._redo_kept = (self.redo_stack[:], len(self.undo_stack)) if self.redo_stack else None
        self.redo_stack.clear()
        self._edit_key = None
        self.sync_history()

    def last_step(self):
        """The newest undo step (None: none), for LocalUndo(main=...)."""
        return self.undo_stack[-1] if self.undo_stack else None

    def sel_state(self):
        """The selection as an undo step keeps it: (selected shape numbers, the main one, the kept Select boxes or
        None, the Hz bass window's HzWindow.sel_state() or None, the picked stroke, the funnel's highlighted parts,
        the one of them clicked, the picked Ripples source, the Tempo pane's line as JSON, what the Tempo pane picked
        as JSON, the own tracks as JSON, Delete loaded notes' boxes as JSON, the loaded MIDI's track order as JSON, its tracks removed as JSON, their
        new names / channels as JSON).
        The tempo line, the own tracks, the deleted boxes and the order ride here so every step carries them (they
        aren't shapes): undo / redo put them back with the shapes."""
        boxes = self.roll.kept_box()
        pane = getattr(self, "tempo_pane", None)
        tempo_edited()  # (a step is saved as the line may change, before tempo_changed says so: read it again)
        return (sorted(self.sels), self.sel, boxes and list(boxes), self.hz_window and self.hz_window.sel_state(),
                self.stroke, list(self.parts), self.part_main, self.ripple_pick, tempo_snap(self.tempo),
                pane.pick_state() if pane else "{}", json.dumps(self.own_tracks), json.dumps(self.deleted),
                json.dumps(self.file_order), json.dumps(self.file_gone), json.dumps(self.file_props),
                # (the track list's Select boxes: back with the notes they held, hunt 2026-10-26)
                json.dumps(getattr(getattr(self, "track_list", None), "boxes", [])),
                self.start_track,  # (a new project's empty Track 1: back after an undone Remove Track)
                json.dumps(self.loaded_map),  # (the loaded MIDI's ticks as shown: Change visual time signature)
                rebar_edit.of(self))  # (its editable changes: never changed in place, kept by reference)

    def step_rebar(self, step):
        """The editable time signature changes an undo step kept; the ones now for a step made without them."""
        sel = step[2]
        return sel[18] if len(sel) > 18 and isinstance(sel[18], rebar_edit.Rebar) else rebar_edit.of(self)

    def step_loaded_map(self, step):
        """The loaded MIDI's tick links (JSON) an undo step kept; the ones now for a step made without them."""
        sel = step[2]
        return sel[17] if len(sel) > 17 and isinstance(sel[17], str) and sel[17][:1] == "[" else json.dumps(
            self.loaded_map)

    def step_tempo(self, step):
        """The tempo line (JSON, or a big line's TempoSnap) an undo step kept; the one now for a step made without it."""
        sel = step[2]
        return sel[8] if len(sel) > 8 and isinstance(sel[8], (str, TempoSnap)) else tempo_snap(self.tempo)

    def step_tracks(self, step):
        """The own tracks (JSON) an undo step kept; the ones now for a step made without them."""
        sel = step[2]
        return sel[10] if len(sel) > 10 and isinstance(sel[10], str) and sel[10][:1] == "[" else json.dumps(
            self.own_tracks)

    def step_deleted(self, step):
        """Delete loaded notes' boxes (JSON) an undo step kept; the ones now for a step made without them."""
        sel = step[2]
        return sel[11] if len(sel) > 11 and isinstance(sel[11], str) and sel[11][:1] == "[" else json.dumps(
            self.deleted)

    def step_file_order(self, step):
        """The loaded MIDI's track order (JSON) an undo step kept; the one now for a step made without it."""
        sel = step[2]
        return sel[12] if len(sel) > 12 and isinstance(sel[12], str) and sel[12][:1] in "[n" else json.dumps(
            self.file_order)

    def step_file_gone(self, step):
        """The loaded MIDI's tracks removed in the track list (JSON) an undo step kept; the ones now for a step made
        without them."""
        sel = step[2]
        return sel[13] if len(sel) > 13 and isinstance(sel[13], str) and sel[13][:1] == "[" else json.dumps(
            self.file_gone)

    def step_file_props(self, step):
        """The loaded MIDI's tracks' new names / channels (JSON) an undo step kept; the ones now for a step made
        without them."""
        sel = step[2]
        return sel[14] if len(sel) > 14 and isinstance(sel[14], str) and sel[14][:1] == "{" else json.dumps(
            self.file_props)

    def scrub_step(self, gesture, run):
        """run() steps a number box (widgets.Scrub). The steps of one gesture (a label drag, or arrows / wheel on the
        same box with nothing else in between) share one undo step."""
        if not self._scrub or self._scrub["gesture"] is not gesture:
            self._scrub = {"gesture": gesture, "pushed": False, "active": False}
        sc = self._scrub
        sc["active"] = True
        try:
            run()
        finally:
            sc["active"] = False

    def begin_edit(self, key):
        """Typing in one box counts as a single undo step until you move to another box."""
        if key != self._edit_key:
            self.push_undo(name=edit_name(key))
            self._edit_key = key

    def end_joining(self):
        """A save: typing on in the same box / text, or stepping the same number box, starts a step of its own (it
        joined the saved step: no *, the file without it; audit 2026-12-06)."""
        self._edit_key = None
        if self._scrub and not self._scrub["active"]:
            self._scrub = None
        ty = getattr(self.roll, "typing", None)
        if ty and ty.get("undo") and ty["i"] is not None:
            ty["undo"] = False

    def undo(self):
        if self.roll.drop_hz_keys():  # (a new Hz bass's keys being dragged: just called off)
            return
        if self.roll.lasso_undo():  # (a lasso loop: its last edit back, else it goes; nothing else undone)
            return
        if self.roll.draft or self.roll.typing_empty():  # something half drawn (a funnel waiting for its wall, a
            return self.roll.cancel_draft()                # polyline, a text caret with nothing typed): just drop it
        if self.hz_window and self.hz_window.pending:  # a slide started in the Hz bass window: just drop its mark
            self.hz_window.pending = None
            return self.hz_window.redraw()
        self.roll.liquify_cancel()  # (a Liquify stroke: ended (its colours in the shapes) BEFORE the empty-step check)
        self.roll.warp_cancel()  # (a Warp point dragged: the same)
        self.drop_empty_step(undo_state(self.shapes))  # (a click that changed nothing isn't a step)
        self._restore(self.undo_stack, self.redo_stack)

    def redo(self):
        if self.roll.hz_keys_held() or self.roll.lasso_holding():  # (a new Hz bass's keys / the lasso held: nothing)
            return
        if self.roll.lasso:  # (a lasso loop: only its own edits come back)
            return self.roll.lasso_redo()
        self._restore(self.redo_stack, self.undo_stack)

    def undo_roll(self, redo=False):
        """Ctrl+Z / Ctrl+Y on the piano roll and the toolbar's Undo / Redo: the Path / Sustain window's own steps
        first (their points / stops are dragged on the piano roll); a Jump areas chain's edges too."""
        if getattr(self, "_grid_finish", None):  # (a snap / typed size being worked out: put on first, so this
            self._grid_finish()                   # undoes it, from any window, and it never lands after it)
        melody = getattr(self, "melody_window", None)
        if melody and melody.chain_step(redo):
            return "break"
        if self.path_window and self.path_window.local_step(redo):
            return "break"
        if self.sustain_window and self.sustain_window.local_step(redo):
            return "break"
        comp = getattr(self, "companion", None)  # (drawing on Domino: a step that went into Domino, undone there too)
        if comp is not None and comp.undo_step(redo):
            return "break"
        return self.redo() if redo else self.undo()

    def key_undo(self, e, redo=False):
        """Ctrl+Z / Ctrl+Y. In the Hz bass window only its own changes (user: the piano roll behind stays as it
        is): a step made elsewhere is next = a ding and a word in its status line."""
        hz = self.hz_window
        if self.grabbed_elsewhere():
            return None  # (a pop-up without its own undo: the shapes it works on stay as they are)
        if self.vel.edit:  # a velocity line held: Ctrl+Z throws it away (no step), Ctrl+Y does nothing
            return "break" if redo else (self.vel.drop(), "break")[1]
        if self.tempo_pane.end_drag():  # (a tempo point held: let go, the step made at its first move takes it
            return "break"  # back; only a catch-up being added / a press that made no step called off: that's all)
        if self.held_scrub:  # a number box's label held: Ctrl+Z = back to the press (no step), Ctrl+Y nothing
            return "break" if redo else (self.held_scrub.cancel(), "break")[1]
        if self.app_only(e.widget):
            return "break"  # (Settings / Help / the update popup have no undo; the shapes behind stay as they are)
        if self.image_window and str(e.widget).startswith(str(self.image_window)):
            return "break"  # (the image window and its pop-ups: their text boxes only, the piano roll stays, hunt)
        if not self.in_hz(e.widget):
            tl = getattr(self, "track_list", None)  # (a drag held in the track list: waits, like the piano roll's)
            if self.box_drawn() or tl is not None and self.tracks_shown() and tl.busy():
                return "break"
            return self.undo_roll(redo)
        if hz.drag:  # the mouse held there: Ctrl+Z only puts back what's being dragged (no step), Ctrl+Y nothing
            return None if redo else hz.cancel_drag()
        held = hz.held_fx()  # (the same for an effect's points and the synth window's knobs)
        if held:
            return None if redo else held()
        if hz.draft is not None and (hz.draft.get("held") is not None or not redo):  # a path being drawn: it
            return None if redo else (hz.drop_draft(), "break")[1]  # goes, nothing made (Ctrl+Y: nothing)
        tw = hz.trace_win  # (the Wave shape window's changes no Hz bass held yet: its own steps)
        if tw and tw.winfo_exists() and str(e.widget).startswith(str(tw)) and tw.local_step(redo):
            return "break"
        if not redo and hz.pending:  # a slide started: just drop its mark
            hz.pending = None
            return hz.redraw()
        if not redo:
            self.drop_empty_step(undo_state(self.shapes))
        src = self.redo_stack if redo else self.undo_stack
        if src and not src[-1][3]:
            hz.bell()
            return hz.status.config(text=tr("hz.redo_elsewhere" if redo else "hz.undo_elsewhere"))
        self._restore(src, self.undo_stack if redo else self.redo_stack)

    def _follow_saved(self, step, moved):
        """The saved mark (project.is_dirty: the newest undo step when last saved) follows its step across undo /
        redo (each move makes a new step), so undo then redo back to the saved state counts as saved again."""
        mark = getattr(self, "_saved_mark", None)
        if mark is not None and mark[0] is step:
            self._saved_mark = (moved, mark[1])
        rec = self.__dict__.get("_saving")  # (a save still writing: its mark follows too, no false *)
        if rec is not None and rec["mark"][0] is step:
            rec["mark"] = (moved, rec["mark"][1])

    def _restore(self, src, dst, count=1):
        """count steps from src to dst (a History jump: the steps on the way only move, the shapes are made once)."""
        self.settle_windows()  # (so Ctrl+Z here takes back the claw / strum / tumours / sustain being tried out)
        if not src:
            if self.roll.holding():  # (nothing to take back: still lets go, or the rest of the drag had no step)
                self.roll.cancel_draft()
            return
        hz_was = self.hz_window and self.hz_window.before_restore()
        self.roll.cancel_draft()
        tl = getattr(self, "track_list", None)
        mutes = tl.mute_marks() if tl is not None else []  # (mutes follow their music, never undone: hunt E3)
        now, sel_now = undo_state(self.shapes), self.sel_state()
        ch10 = None
        for _ in range(min(count, len(src))):
            step = src.pop()
            state, name, picked, hz = step
            # (CH10_OFF last: unticking "Use channel 10" made it: undo ticks it; on the redo side (CH10_OFF, the tick
            # when it was undone): redo puts that back (ticked again by hand after the step = stays ticked))
            last = picked[-1]
            mark = ()
            if last == CH10_OFF or type(last) is tuple and last[:1] == (CH10_OFF,):
                if src is self.undo_stack:
                    ch10, mark = True, ((CH10_OFF, bool(self.use_ch10.get()) if ch10 is None else ch10),)
                else:
                    ch10, mark = (last[1] if type(last) is tuple else False), (CH10_OFF,)
                picked = tuple(picked[:-1])
            dst.append((now, name, tuple(sel_now) + mark, hz))
            self._follow_saved(step, dst[-1])
            now, sel_now = state, picked
        if ch10 is not None:
            self.use_ch10.set(ch10)
        state, picked = now, sel_now
        self._redo_kept = self._trimmed = self._trim_marks = None
        self.shapes = load_state(state)
        was = set(self.sels)
        self.sels, self.sel = set(picked[0]), picked[1]
        self.sels = {i for i in self.sels if i < len(self.shapes)}
        self.parts = set()
        self.stroke = None
        if self.sels != was:  # (the picked Ripples source stays while the same shape is selected)
            self.ripple_pick = None
        if self.sel not in self.sels:
            self.sel = max(self.sels, default=None)
        # the Select boxes, the picked stroke and the funnel's highlighted parts come back as they were (only while
        # they still go with the same selection)
        same = self.sels == set(picked[0])
        self.roll.box_kept = (picked[2], set(self.sels)) if picked[2] and same else None
        if same:
            self.stroke, self.parts, self.part_main = picked[4], set(picked[5]), picked[6]
            if len(picked) > 7:  # (the Ripples source the undone change was made on, hunt)
                self.ripple_pick = picked[7]
        if len(picked) > 8 and isinstance(picked[8], (str, TempoSnap)):
            self.tempo = snap_line(picked[8])
            if len(picked) > 9 and isinstance(picked[9], str) and picked[9].startswith("{"):
                self.tempo_pane.restore_pick(picked[9])  # (its Select box and what was picked, user)
            self.tempo_box.forget_typing()
            self.tempo_changed(restoring=True)  # (Hz bass warnings: sync_panel / the Hz window's after_restore below)
        if len(picked) > 10 and isinstance(picked[10], str) and picked[10][:1] == "[":
            own = clean_own_tracks(json.loads(picked[10]))
            if own != self.own_tracks:
                self.own_tracks = own
        if len(picked) > 11 and isinstance(picked[11], str) and picked[11][:1] == "[":
            deleted = extract_groups(json.loads(picked[11]))
            if deleted != self.deleted:
                self.deleted = deleted  # (shapes_changed below hides / brings back their loaded notes)
        if len(picked) > 12 and isinstance(picked[12], str) and picked[12][:1] in "[n":
            self.file_order = clean_file_order(json.loads(picked[12]))
        if len(picked) > 13 and isinstance(picked[13], str) and picked[13][:1] == "[":
            self.file_gone = clean_file_gone(json.loads(picked[13]))
        if len(picked) > 14 and isinstance(picked[14], str) and picked[14][:1] == "{":
            self.file_props = clean_file_props(json.loads(picked[14]))
        tl = getattr(self, "track_list", None)
        if tl is not None and len(picked) > 15 and isinstance(picked[15], str) and picked[15][:1] == "[":
            tl.boxes = [dict(b, rows=None if b["rows"] is None else tuple(b["rows"])) for b in json.loads(picked[15])]
            tl._box = None
        if len(picked) > 16 and type(picked[16]) is bool:
            self.start_track = picked[16]
        if len(picked) > 17 and isinstance(picked[17], str) and picked[17][:1] == "[":
            self.loaded_map = loaded_map.clean(json.loads(picked[17]))
        if len(picked) > 18 and isinstance(picked[18], rebar_edit.Rebar):
            self.rebar = picked[18]
            pane = getattr(self, "tempo_pane", None)
            if pane is not None and hasattr(pane, "rebar_recheck"):
                pane.rebar_recheck()  # (the pointed-at change's tint follows it / goes with it, hunt 2026-11-15)
        self._edit_key = self._scrub = None
        self._rebar_seen = self.last_step()  # (undo / redo isn't an edit: its time signature changes as they were)
        self.sync_panel()
        self.shapes_changed()
        if mutes:
            tl.remute(mutes)
        if ch10 is not None:
            self.sync_colours()
            self.show_colour_limit()
        if self.hz_window:
            self.hz_window.after_restore(hz_was)
            if self.sels == set(picked[0]):
                self.hz_window.restore_sel(picked[3])
