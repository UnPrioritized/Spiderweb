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
from notes.engine import BIG_MARK, BIG_TEXT, forget_shapes, with_big
from notes.merge import merge_parts
from notes.text import Strokes, strokes_token
from notes.tempo import TempoSnap, changed as tempo_edited, snap_line, tempo_snap
from window import look
from window.widgets import ListTip, Tooltip, fit_screen, placed

CH10_OFF = "ch10_off"  # an undo step's mark: made by unticking "Use channel 10"
GONE = object()  # a save mark whose step the 300 limit cut: never the newest step again, so unsaved


def _big_texts(sh):
    """(dict, key) pairs for a shape's big texts, merge parts included."""
    got = [(sh, k) for k, v in sh.items() if isinstance(v, str) and len(v) > BIG_TEXT]
    for p in merge_parts(sh):
        got += _big_texts(p)
    return got


class State(tuple):
    """undo_state's shapes: one part per shape, its JSON or (JSON, big texts); an unchanged shape shares the last
    state's string."""
    __slots__ = ()


_POOL = {}  # the last state's JSON strings: an equal new one is swapped for these


KEEP_STROKES = 16  # texts with this many letter outlines or more: strokes kept, not written out


class KeptStrokes:
    """A text's strokes kept by an undo step: own list, same stroke dicts; equal = same fingerprint."""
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
    """The (sh, "strokes") place if sh is a text whose strokes can be kept; else an empty list."""
    st = sh.get("strokes")
    if (isinstance(sh.get("text"), dict) and type(st) is Strokes and len(st) >= KEEP_STROKES
            and strokes_token(st)):
        return [(sh, "strokes")]
    return []


def undo_state(shapes):
    """The shapes as an undo step keeps them (a State): big texts and kept strokes shared, never copied."""
    global _POOL
    pool, new = _POOL, {}
    parts = []
    for sh in shapes:
        part = _part(sh)
        js = part if isinstance(part, str) else part[0]
        js = new.setdefault(js, pool.get(js, js))  # reuse the last state's string when equal
        parts.append(js if isinstance(part, str) else (js, part[1]))
    _POOL = new
    return State(parts)


def _part(sh):
    """One shape as undo_state keeps it: its JSON, or (JSON, big texts)."""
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
    """Plain JSON state (from a tool window) -> State, its big texts shared with the shapes."""
    if not isinstance(state, str):
        return state
    got = undo_state(json.loads(state))
    same = {d[k]: d[k] for sh in shapes for d, k in _big_texts(sh)}
    if not same:
        return got
    return State(p if isinstance(p, str) else (p[0], tuple(same.get(t, t) if isinstance(t, str) else t for t in p[1]))
                 for p in got)  # cut wholes are dicts, not strings: not swapped


def load_state(state):
    """An undo state -> the shapes (big texts put back). Plain JSON too."""
    if isinstance(state, str):
        return json.loads(state)
    if not isinstance(state, State) and len(state) == 2 and isinstance(state[0], str) and state[0][:1] == "[":
        state = [(json.dumps(sh), tuple(state[1])) for sh in json.loads(state[0])]  # old saved (JSON, texts) format
    shapes = [json.loads(p) if isinstance(p, str) else with_big(json.loads(p[0]), p[1]) for p in state]
    for sh in shapes:  # a new Strokes each time, same stroke dicts
        if isinstance(sh.get("strokes"), KeptStrokes):
            sh["strokes"] = sh["strokes"].strokes()
    return shapes

START = tr("history.start")  # the oldest state still kept
FUTURE = look.FUTURE  # undone steps: a new change drops them
EDIT_NAMES = {"vel0": tr("history.velocity"), "vel1": tr("history.velocity"), "point": tr("history.move_a_point"),
              "smooth": tr("history.straighten"), "pattern": tr("history.pattern"),
              "shape": tr("history.shape"), "polygon": tr("history.polygon"), "by_snap": tr("app.by_snap"),
              "gliss": tr("history.gliss_grids"), "gliss_keys": tr("history.gliss_keys"),
              "gliss_step": tr("history.gliss_step"), "gliss_copies": tr("history.gliss_copies"),
              "gliss_len": tr("history.gliss_len"), "gliss_timing": tr("history.gliss_timing"),
              "gliss_smooth": tr("history.gliss_smooth")}


def edit_name(key):
    """History name for a typing / number box edit's key."""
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
        self.history_pos = ""  # undocked window's size and place (WxH+x+y), kept in the autosave
        self.history_window = None
        self._history_sig = None
        self._history_jumping = False  # set while history_jump runs
        box = self.history_box = ttk.LabelFrame(side, text=tr("history.history"), padding=6)  # packed only while shown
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
        lst.bind("<ButtonRelease-1>", lambda e: self.roll.focus_set(), add="+")  # keys go back to the piano roll
        self.history_list = lst
        return frame

    def history_rows(self):
        """(names, current row): Start, done steps, then undone steps (for redo)."""
        done = [step[1] for step in self.undo_stack]
        undone = [step[1] for step in reversed(self.redo_stack)]
        return [START] + done + undone, len(done)

    def sync_history(self, force=False):
        """Refresh the list if the steps changed."""
        self.sync_window_title()  # the title's * for unsaved changes follows the steps
        if not hasattr(self, "history_list") or not self.show_history.get() or self._history_jumping:
            return
        names, now = self.history_rows()
        sig = (names, now)  # compare names too: a replaced step can sit at the same spot in memory
        if sig == self._history_sig and not force:
            return
        self._history_sig = sig
        lst = self.history_list
        top = lst.yview()[0]  # refilling scrolls to the top: put the scroll back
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
        """Undo / redo to row; a lasso loop there is undone instead, like Ctrl+Z."""
        if self.roll.lasso_undo(whole=True):
            self.sync_history(force=True)
            return
        self.roll.cancel_draft()
        self.settle_windows()  # window tries become steps first, or the count falls short
        self._history_jumping = True  # no list refresh on the way
        try:
            n = len(self.undo_stack) - row
            if n > 0:
                self._restore(self.undo_stack, self.redo_stack, n)
            elif n < 0 and self.redo_stack:  # redo steps may be gone (a new step drops them): nothing to go forward to
                self._restore(self.redo_stack, self.undo_stack, min(-n, len(self.redo_stack)))
        finally:
            self._history_jumping = False
        self.sync_history(force=True)

    def drop_empty_step(self, before):
        """Take out the last step if it changed nothing (a click without a drag); before: the shapes as they were."""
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
        """Open / New, once the new shapes are in: drop the closed project's shape strings and remembered notes."""
        _POOL.clear()
        for kept in (self._notes_cache, self._notes_used, self._notes_deps, self._notes_top, self._key_took,
                     self._shape_took, self._bent_timed):
            kept.clear()
        self._rebar_seen = None
        if hasattr(self, "roll"):
            self.roll._making = self.roll._long = None
        forget_shapes({sh.get("notes") for sh in self.shapes})

    def kept_aside(self):
        """What the newest step set aside, for put_back_kept: redo steps, cut oldest steps, moved save marks."""
        return (getattr(self, "_redo_kept", None), getattr(self, "_trimmed", None),
                getattr(self, "_trim_marks", None), len(self.undo_stack))

    def put_back_kept(self, aside):
        """Put back what kept_aside set aside: redo steps, cut oldest steps, save marks."""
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
        """Undo the newest step and forget it (not kept for Ctrl+Y); History as before it."""
        if not self.undo_stack:
            return
        aside = self.kept_aside()
        self._restore(self.undo_stack, self.redo_stack)
        self.redo_stack.pop()
        self.put_back_kept(aside)
        self.sync_history()

    def _cut_oldest(self):
        """Keep 300 steps: a save mark on the last cut step moves to Start; one on an earlier cut step is lost
        (unsaved)."""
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
        """The toolbar's History box: show the list (docked or in its window) or hide it."""
        if self.show_history.get():
            if self.history_undocked:
                self._history_window()
            else:
                self.history_box.pack(fill="x", pady=(8, 0), before=self.shapes_box)
                if tip:  # only when asked now: a start with the saved look keeps a shut panel shut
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
        """A docked History in a shut side panel opens the panel (user 2026-11-10: History asked for = History
        shown)."""
        if not self.side_is_open():
            self.open_side()


    # ------------------------------------------------------------ undo / redo

    def settle_windows(self):
        """The windows trying changes out (note tools, tumours, sustain) keep them as their own steps. Several at once:
        the first step takes back what ALL of them tried, the next all but the first's, and so on (the shapes as they
        are hold every window's tries)."""
        ws = [w for w in (self.claw_window, self.strum_window, self.chop_window, self.trim_window, self.path_window,
                          self.tumour_window, self.sustain_window, self.subtract_window, self.extend_window, self.strips_window) if w]
        waiting = [w for w in ws if w.pending()]
        for w in ws:
            w.settle(also=waiting[waiting.index(w) + 1:] if w in waiting else ())

    def push_undo(self, state=None, name=None):
        """Remember the shapes (or the saved state) for Ctrl+Z; name = the History label."""
        self.settle_windows()  # tries in open windows become steps first
        sc = self._scrub
        if sc and sc["active"]:  # a number box's steps: only the first makes an undo step
            if sc["pushed"]:
                return
            sc["pushed"] = True
        else:
            self._scrub = None
        own = bool(self.hz_window and self.hz_window.own_step)  # made there, whatever has the keyboard now
        self.add_undo_step(state or undo_state(self.shapes), name, hz=own or self.in_hz())
        if sc and sc["active"]:
            sc["at"] = len(self.undo_stack)  # take_back_scrub checks this is still the last step

    def take_back_scrub(self, gesture):
        """Ctrl+Z while a number box's label is held: its step goes (not kept for redo); undone and cut steps come
        back."""
        sc = self._scrub
        if sc and sc["gesture"] is gesture and sc["pushed"] and sc.get("at") == len(self.undo_stack):
            self.forget_newest_step()
        self._scrub = None

    def add_undo_step(self, before, name=None, sel=None, hz=False):
        """push_undo without its checks; sel = the selection when before was saved (default: now); hz = made in the Hz
        bass window."""
        before = as_state(before, self.shapes)
        now = self.sel_state()
        if sel and len(sel) > 8:  # a late save (a tool window's try) takes the tempo line and later items from now:
            # undo keeps edits made meanwhile
            sel = tuple(sel[:8]) + tuple(now[8:])
        self.drop_empty_step(before)
        self.undo_stack.append((before, name or tr("app.change"), sel or now, hz))
        self._cut_oldest()  # drop_empty_step puts this back if nothing changed
        # redo steps are kept aside until this step changes something; drop_empty_step brings them back
        self._redo_kept = (self.redo_stack[:], len(self.undo_stack)) if self.redo_stack else None
        self.redo_stack.clear()
        self._edit_key = None
        self.sync_history()

    def last_step(self):
        """The newest undo step, or None; for LocalUndo(main=...)."""
        return self.undo_stack[-1] if self.undo_stack else None

    def sel_state(self):
        """The selection as an undo step keeps it: shapes, main, boxes, Hz window, stroke, parts, Ripples, tempo, pane
        pick, own tracks, deleted, track order, removed, names, track boxes, start track, ticks, rebar edits."""
        boxes = self.roll.kept_box()
        pane = getattr(self, "tempo_pane", None)
        tempo_edited()  # the tempo line may change before tempo_changed says so: read it again
        return (sorted(self.sels), self.sel, boxes and list(boxes), self.hz_window and self.hz_window.sel_state(),
                self.stroke, list(self.parts), self.part_main, self.ripple_pick, tempo_snap(self.tempo),
                pane.pick_state() if pane else "{}", json.dumps(self.own_tracks), json.dumps(self.deleted),
                json.dumps(self.file_order), json.dumps(self.file_gone), json.dumps(self.file_props),
                # the track list's Select boxes, back with their notes
                json.dumps(getattr(getattr(self, "track_list", None), "boxes", [])),
                self.start_track,  # a new project's empty Track 1 comes back after an undone Remove Track
                json.dumps(self.loaded_map),  # the loaded MIDI's ticks as shown (Change visual time signature)
                rebar_edit.of(self))  # its edits: never changed in place, kept by reference

    def step_rebar(self, step):
        """The time signature changes a step kept, else the current ones."""
        sel = step[2]
        return sel[18] if len(sel) > 18 and isinstance(sel[18], rebar_edit.Rebar) else rebar_edit.of(self)

    def step_loaded_map(self, step):
        """The loaded MIDI's tick links (JSON) a step kept, else the current ones."""
        sel = step[2]
        return sel[17] if len(sel) > 17 and isinstance(sel[17], str) and sel[17][:1] == "[" else json.dumps(
            self.loaded_map)

    def step_tempo(self, step):
        """The tempo line (JSON or TempoSnap) a step kept, else the current one."""
        sel = step[2]
        return sel[8] if len(sel) > 8 and isinstance(sel[8], (str, TempoSnap)) else tempo_snap(self.tempo)

    def step_tracks(self, step):
        """The own tracks (JSON) a step kept, else the current ones."""
        sel = step[2]
        return sel[10] if len(sel) > 10 and isinstance(sel[10], str) and sel[10][:1] == "[" else json.dumps(
            self.own_tracks)

    def step_deleted(self, step):
        """Deleted loaded-note boxes (JSON) a step kept, else the current ones."""
        sel = step[2]
        return sel[11] if len(sel) > 11 and isinstance(sel[11], str) and sel[11][:1] == "[" else json.dumps(
            self.deleted)

    def step_file_order(self, step):
        """The loaded MIDI's track order (JSON) a step kept, else the current one."""
        sel = step[2]
        return sel[12] if len(sel) > 12 and isinstance(sel[12], str) and sel[12][:1] in "[n" else json.dumps(
            self.file_order)

    def step_file_gone(self, step):
        """The loaded MIDI's removed tracks (JSON) a step kept, else the current ones."""
        sel = step[2]
        return sel[13] if len(sel) > 13 and isinstance(sel[13], str) and sel[13][:1] == "[" else json.dumps(
            self.file_gone)

    def step_file_props(self, step):
        """The loaded MIDI's new track names / channels (JSON) a step kept, else the current ones."""
        sel = step[2]
        return sel[14] if len(sel) > 14 and isinstance(sel[14], str) and sel[14][:1] == "{" else json.dumps(
            self.file_props)

    def scrub_step(self, gesture, run):
        """run() steps a number box; steps of one gesture (label drag, arrows or wheel on the same box) share one undo
        step."""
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
        """After a save, typing on in the same box or stepping the same number box starts a new step."""
        self._edit_key = None
        if self._scrub and not self._scrub["active"]:
            self._scrub = None
        ty = getattr(self.roll, "typing", None)
        if ty and ty.get("undo") and ty["i"] is not None:
            ty["undo"] = False

    def undo(self):
        if self.roll.drop_hz_keys():
            return
        if self.roll.lasso_undo():  # lasso loop: its last edit undone first, else the loop goes
            return
        if self.roll.draft or self.roll.typing_empty():  # half-drawn shape (funnel waiting for its wall, polyline,
        # empty text caret): dropped
            return self.roll.cancel_draft()
        if self.hz_window and self.hz_window.pending:  # a started Hz slide is dropped, not undone
            self.hz_window.pending = None
            return self.hz_window.redraw()
        self.roll.liquify_cancel()  # Liquify / Warp end before the empty-step check (their colours land in the shapes)
        self.roll.warp_cancel()
        self.drop_empty_step(undo_state(self.shapes))
        self._restore(self.undo_stack, self.redo_stack)

    def redo(self):
        if self.roll.hz_keys_held() or self.roll.lasso_holding():
            return
        if self.roll.lasso:  # lasso loop: redo only its own edits
            return self.roll.lasso_redo()
        self._restore(self.redo_stack, self.undo_stack)

    def undo_roll(self, redo=False):
        """Undo / redo from the piano roll or toolbar; Path, Sustain and Jump chains get their own steps first."""
        if getattr(self, "_grid_finish", None):  # a pending snap / typed size is finished first, so undo takes it back
            self._grid_finish()
        melody = getattr(self, "melody_window", None)
        if melody and melody.chain_step(redo):
            return "break"
        if self.path_window and self.path_window.local_step(redo):
            return "break"
        if self.sustain_window and self.sustain_window.local_step(redo):
            return "break"
        comp = getattr(self, "companion", None)  # Domino steps are undone there too
        if comp is not None and comp.undo_step(redo):
            return "break"
        return self.redo() if redo else self.undo()

    def key_undo(self, e, redo=False):
        """Ctrl+Z / Ctrl+Y in the Hz bass window: only its own changes; a step made elsewhere gives a ding and a status
        word (user: the piano roll behind stays as it is)"""
        hz = self.hz_window
        if self.grabbed_elsewhere():
            return None  # pop-up without its own undo: the shapes behind stay as they are
        if self.vel.edit:  # held velocity line: Ctrl+Z drops it, no step; Ctrl+Y does nothing
            return "break" if redo else (self.vel.drop(), "break")[1]
        if self.tempo_pane.end_drag():  # held tempo point: let go; its first-move step takes it back
            return "break"  # a catch-up being added, or a press with no step: called off here
        if self.held_scrub:  # held number label: Ctrl+Z goes back to the press, no step
            return "break" if redo else (self.held_scrub.cancel(), "break")[1]
        if self.app_only(e.widget):
            return "break"  # Settings / Help / update popup: no undo; the shapes behind stay
        if self.image_window and str(e.widget).startswith(str(self.image_window)):
            return "break"  # image window: only its own text boxes undo
        if not self.in_hz(e.widget):
            tl = getattr(self, "track_list", None)  # a track-list drag held: waits, as the piano roll's does
            if self.box_drawn() or tl is not None and self.tracks_shown() and tl.busy():
                return "break"
            return self.undo_roll(redo)
        if hz.drag:  # mouse held in the Hz window: Ctrl+Z puts back the drag, no step
            return None if redo else hz.cancel_drag()
        held = hz.held_fx()  # same for effect points and synth knobs
        if held:
            return None if redo else held()
        if hz.draft is not None and (hz.draft.get("held") is not None or not redo):  # a Hz path being drawn: Ctrl+Z
        # drops it, nothing made
            return None if redo else (hz.drop_draft(), "break")[1]
        tw = hz.trace_win  # Wave shape window's changes not yet held by a Hz bass: its own steps
        if tw and tw.winfo_exists() and str(e.widget).startswith(str(tw)) and tw.local_step(redo):
            return "break"
        if not redo and hz.pending:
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
        """The saved mark follows its undo step across undo / redo, so returning to the saved state counts as saved."""
        mark = getattr(self, "_saved_mark", None)
        if mark is not None and mark[0] is step:
            self._saved_mark = (moved, mark[1])
        rec = self.__dict__.get("_saving")  # a save still writing: its mark follows too
        if rec is not None and rec["mark"][0] is step:
            rec["mark"] = (moved, rec["mark"][1])

    def _restore(self, src, dst, count=1):
        """Move count steps from src to dst; shapes are rebuilt once."""
        self.settle_windows()  # settle the tools being tried out first, so undo takes them back
        if not src:
            if self.roll.holding():  # nothing to take back: still lets the drag go
                self.roll.cancel_draft()
            return
        hz_was = self.hz_window and self.hz_window.before_restore()
        self.roll.cancel_draft()
        tl = getattr(self, "track_list", None)
        mutes = tl.mute_marks() if tl is not None else []  # mutes follow their music; never undone
        now, sel_now = undo_state(self.shapes), self.sel_state()
        ch10 = None
        for _ in range(min(count, len(src))):
            step = src.pop()
            state, name, picked, hz = step
            # CH10_OFF last = a "Use channel 10" untick: undo ticks it back, redo unticks it; a later hand tick stays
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
        if self.sels != was:  # the Ripples source stays while the same shape is selected
            self.ripple_pick = None
        if self.sel not in self.sels:
            self.sel = max(self.sels, default=None)
        # Select boxes, picked stroke and funnel parts come back only if the selection is the same
        same = self.sels == set(picked[0])
        self.roll.box_kept = (picked[2], set(self.sels)) if picked[2] and same else None
        if same:
            self.stroke, self.parts, self.part_main = picked[4], set(picked[5]), picked[6]
            if len(picked) > 7:  # the Ripples source of the undone change
                self.ripple_pick = picked[7]
        if len(picked) > 8 and isinstance(picked[8], (str, TempoSnap)):
            self.tempo = snap_line(picked[8])
            if len(picked) > 9 and isinstance(picked[9], str) and picked[9].startswith("{"):
                self.tempo_pane.restore_pick(picked[9])  # user decided: its Select box and picked items come back
            self.tempo_box.forget_typing()
            self.tempo_changed(restoring=True)
        if len(picked) > 10 and isinstance(picked[10], str) and picked[10][:1] == "[":
            own = clean_own_tracks(json.loads(picked[10]))
            if own != self.own_tracks:
                self.own_tracks = own
        if len(picked) > 11 and isinstance(picked[11], str) and picked[11][:1] == "[":
            deleted = extract_groups(json.loads(picked[11]))
            if deleted != self.deleted:
                self.deleted = deleted  # shapes_changed brings their loaded notes back or hides them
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
                pane.rebar_recheck()  # the pointed-at change's tint follows it or goes with it
        self._edit_key = self._scrub = None
        self._rebar_seen = self.last_step()  # undo / redo is no edit: time signature changes stay as they were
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
