"""Draw on Domino (Domino companion mode, Windows only): Spiderweb's drawing tools right on Domino's piano roll.

Spiderweb's main window hides; a see-through piano roll of ours (roll/overlay_roll.py) lies exactly over Domino's
note grid (window/domino_overlay.py follows Domino's window, scroll and zoom) and is app.roll while this is on, so
every tool, undo step and shape works as in the main window. A small floating bar over Domino holds the tools:
"Domino" = Domino's own mouse (clicks go through to Domino; Domino's select box is the only selection, user
2026-11-05), a drawing tool = drawing on the overlay, "Spiderweb" = back to the main window.
The wheel always goes to Domino (its scroll and zoom are the view). Reading Domino: files/domino_view.py.
NOTES INTO DOMINO (files/domino_link.py): a shape drawn here stays on the overlay to be changed (curve handles...)
until you're done with it (user 2026-11-06): the next shape drawn, Domino's mouse picked (bar, Esc, double
right-click), Send / Enter, or a key that's Domino's; then it goes into Domino's current track (Domino's own paste
at the shape's start; the shape leaves the overlay), with the project's PPQ set to Domino's song PPQ while this is
on. Ctrl+Z right after takes it out of Domino again (Domino's own undo) and gives the shape back, until Domino is
used (then Domino's own Ctrl+Z). "Take" lifts Domino's selection out (copied, then deleted in Domino) as a shape on
the overlay, for Spiderweb's tools; "Send" puts the shapes on the overlay back in; the flips on a Domino selection
do Take + flip + Send in one click. Shapes of the project made before this started are hidden while it's on.
KEYS: the bar never takes the keyboard; on the overlay only Spiderweb's keys for what's drawn here stay (Esc, Enter,
Ctrl+Z / Y for its own steps, Delete for picked shapes, tool letters, typing), every other key goes on to Domino.
"""

import copy
import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np

from files import domino_boxes as dbx
from files import domino_link as dl
from files import domino_shapes as dsh
from files import domino_view as dv
from files import settings, system
from files.domino_clip import LONGEST, MOST_NOTES, clip_data, cut_gates, events_clip
from files.lang import tr, trn
from notes.custom import notes_shape, unpack_notes
from notes.engine import SHAPE_DEFAULTS, clean_shape
from notes.passengers import pack_cc, placed as cc_placed
from roll.overlay_roll import OverlayRoll
from window import domino_overlay as dov
from window.domino_box_watch import BoxWatch
from window import look
from window.big_ask import ask as ask_big
from window.domino_bar import DominoBar, bar_tools  # (moved)
from window.domino_settings import DominoSettings

NOT_DRAWING = ("select", "slice", "lasso")  # (tools that pick Spiderweb's shapes: Domino's own mouse instead)
LEFT_OUT = ("hz", "picture")  # (they open windows of their own: from the main window)
DOMINO_KEYS = 128
# shortcut: "Remember shapes inside Domino" switched off whatever its tick says (user 2026-12-07: outlines show only
#   sometimes, unreliable); its tick (Settings) and Bake (domino_bar) hidden too, tests turn it on: back once reliable
REMEMBER_ON = False
MARK = "domino_send"  # (a shape key: drawn / taken here, goes into Domino with Send; dropped when this ends)
WAIT = "domino_wait"  # (a shape key: the waiting shape's own number, found again after undo made a new copy)
# (a shape key: a Take's [Domino's pid, [[copied track, Domino track, its track object (0 = the current track at
# Send)], ...]]: Send puts each colour back into its own track, send_back; user 2026-11-12)
BACK = "domino_back"
REST_S = 0.25  # Domino's song PPQ checked once nothing changed for this long (no drag / typing going on)
SAID_MS = 4000
SELECTED_S = 0.25  # Domino's selection read this often for the outlines of remembered shapes picked there
ASLEEP_MOST = 300  # asleep records kept a song (taken out / deleted / edited in Domino), the oldest dropped
LOOK_AGAIN_S = 1.5  # the remembered shapes looked at again this often even when Domino's undo count stays (a full list)
FULL_LOOK_S = 15.0  # the remembered shapes' tracks read whole at least this often while their marks stay the same
QUANT_KEEP_S = 0.2  # Domino's quantize box read at most this often while drawing (Companion.quantize)
QUANT_BUSY_S = 1.0  # ... and kept this long after a read that had to wait for a busy Domino
LEAVE_WAIT_S = 180.0  # the bar's Spiderweb waits this long at most for sends going on (domino_link.Paste: 120 s)
KEY_TAG = "DominoCompanionKeys"
ALONE_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Num_Lock",
              "Win_L", "Win_R", "App", "Super_L", "Super_R"}  # (pressed on their own: nothing to pass on)
CTRL, ALT = 0x4, 0x20000  # (Tk's modifier bits on Windows)


def start(app):
    """The "Draw on Domino" button: follow the front-most Domino (started first when none runs)."""
    if app.companion is not None:
        return app.companion.show_bar()
    if not dov.available():
        return messagebox.showinfo(tr("companion.title"), tr("companion.not_windows"), parent=app)
    if getattr(app, "loaded", None) is not None:
        return messagebox.showinfo(tr("companion.title"), tr("companion.no_loaded"), parent=app)
    d, why = dov.front_domino()
    if d is not None and d.build is not None and not d.build.p_slot:  # (found by name, spots not found yet: looked
        dv.settle(d)  # at again now, so a version that doesn't add up is told at the button)
        d, why = dov.front_domino()
    if d is None and why == "unknown build":
        if not unknown_build(app):
            return None
        d, why = dov.front_domino()
    if not warned(app):
        return None
    if d is None:
        path = domino_exe(app)
        if not path:
            return None
        if dov.start_domino(path) is None:
            return messagebox.showerror(tr("companion.title"), tr("companion.not_started", path=path), parent=app)
    app.companion = Companion(app)
    return app.companion


def warned(app):
    """EXPERIMENTAL (user 2026-11-06): every start says things could break and that drawing in Spiderweb + Copy
    to Domino is the safe way, until "Don't show this again" is ticked ([domino] experimental_ok). True = go on."""
    if settings.get("domino", "experimental_ok") == "yes":
        return True
    from window.big_ask import dialog
    go, skip = dialog(app, tr("companion.experimental_title"), tr("companion.experimental"), False,
                      tick=tr("companion.experimental_tick"))
    if go and skip:
        settings.put("domino", "experimental_ok", "yes")
    return go


def unknown_build(app, parent=None, skip=()):
    """A Domino version Spiderweb can't read: said so. When its reading spots were found and only the checks
    failed, "Try anyway" is offered (user 2026-11-06: their choice, with a clear red warning; No is the default):
    True = the user took it (that Domino is read without the checks, until Spiderweb closes). skip: Domino keys
    already asked about (nothing asked again for them)."""
    parent = parent or app
    known = dv.KNOWN_VERSIONS
    odd = [d for d in dv.find_all() if dv.can_force(d)]
    if odd and all(d.key in skip for d in odd):
        return False
    if not odd:
        if not skip:
            bits = any(getattr(d, "why_unread", None) == "bits" for d in dv.find_all())  # (32-bit Python, 64-bit Domino)
            messagebox.showinfo(tr("companion.title"), tr("companion.unknown_bits") if bits
                                else tr("companion.unknown_build", known=known), parent=parent)
        return False
    from window.big_ask import dialog
    go, _ = dialog(parent, tr("companion.title"), tr("companion.unknown_build", known=known), True, tick=False,
                   danger=tr("companion.try_anyway_warning"), yes=tr("companion.try_anyway"),
                   no=tr("companion.dont_try"))
    if go:
        dv.force(odd[0])
    return go


def domino_exe(app):
    """Domino.exe to start: the one used last, else asked (and remembered in settings.ini)."""
    path = settings.get("domino", "exe") or ""
    if os.path.isfile(path) and dv.build_of(path) is not None:
        return path
    path = filedialog.askopenfilename(parent=app, title=tr("companion.pick_exe"),
                                      filetypes=[("Domino.exe", "Domino*.exe"), ("*.exe", "*.exe")])
    if not path:
        return None
    path = os.path.normpath(path)
    if dv.build_of(path) is None:
        unknown_build(app)
        return None
    settings.put("domino", "exe", path)
    return path


def any_in(codes, x):
    """Is any of x in codes (sorted)?"""
    if not len(codes) or not len(x):
        return False
    at = np.minimum(np.searchsorted(codes, x), len(codes) - 1)
    return bool((codes[at] == x).any())


class Companion(DominoBar, DominoSettings):
    def __init__(self, app, pid=None):  # (pid: follow only that Domino; tests give one that doesn't run)
        self.app = app
        self.main_roll = app.roll
        self.main_roll.cancel_draft()
        self.main_roll.end_typing()
        self.bar_at = self.saved_bar_at()
        self._grip = None
        self._placed = None
        self.pending = []      # the shape drawn last here: changed still, goes into Domino when you're done with it
        self.ready = []        # shapes done with: into Domino as soon as nothing else is going to Domino
        self.landed = []       # (shapes, n, Domino steps) in Domino now: off the overlay once nothing is held there
        self.after_send = []   # (key code, state) of Domino's pressed while sending: pressed there after, in order
        self.job = None        # the Domino a send / Take going on talks to (from start to end, hunt 2026-11-06)
        self.leaving = False   # (Spiderweb pressed: what waits goes in first, then back to the main window)
        self.adopted = []      # (windows of the main window's shown over Domino: given back when this ends)
        self.old_tops = {str(w) for w in app.winfo_children() if isinstance(w, tk.Toplevel)}  # (made before: left be)
        self._ticks = 0
        self.quick = None      # a flip on Domino's selection (Take + flip + Send): its steps leave the history
        self._then = None      # (what a Take does next with the shape it made)
        self._rides = []       # (a Take's copied other events: CC... of the copied tracks)
        held = self._before_held = app.undo_stack + app.redo_stack  # (kept: their ids stay theirs)
        self.before = {id(s) for s in held}  # (steps from before this started: never undone from here)
        self.linked = []       # undo / redo steps that changed Domino too (sent, taken): Ctrl+Z there = Domino's
        self.domino_steps = {}  # id(linked step) -> how many Domino undo steps it is (tracks added + the paste)
        self.busy = False      # (a paste / copy going on with Domino)
        self.was_front = None  # (the window with the keyboard before it: given back after, domino_link.give_back)
        self._own = 0.0        # (when Spiderweb last sent something to Domino: Domino in front just then = ours)
        self._song_seen = None  # (Domino's song as last seen while nothing was the user's: changed since = unlink)
        self._gen = (app.shapes_gen, time.monotonic())
        self._said = None
        self.old_ppq = None    # the project's PPQ before Domino's was put in (back when this ends)
        self.old_keys = None   # the same for its keys (128 / 256: the 256 keys mod)
        # shapes remembered inside Domino (PLAN K, files/domino_shapes.py): kept on the app, so they outlive this
        self.records = app.__dict__.setdefault("domino_records", [])
        self.sending = None    # (shapes, rows, first track[, each row's track]) of the send going on: remembered once
        # it lands (each row's track: a send back into the tracks a Take came from, send_back)
        self._pid = None       # (the Domino the records were last looked at with)
        self._codes = {}       # (each watched track's notes at the last look: what's new since = pasted / moved)
        self._seen = None      # (what the last look saw: the same again = no search)
        self._marked = (None, 0.0)  # (the tracks' cheap marks at the last full read, and when)
        self._sel_every = 0.25  # (how often Domino's selection is read for the outlines: longer on dense songs)
        self.looked = (None, 0.0)  # (Domino's undo depth, when) at the last look at the records
        self.last_events = []  # (what the last look found: tests)
        self.song = None       # the file Domino has open ("" = never saved; None = not read yet): its records
        self._song_at = 0.0
        self._saved = ()       # (the records as last written beside the song)
        self._pending = None   # (records changed: (how, since when); written once they rest)
        self._save_failed = None
        self._sel_at = 0.0     # (when Domino's selection was last read for the outlines)
        self._shown_sel = ()   # (the remembered shapes shown outlined)
        self.bar = self.make_bar()  # (first: the overlay's first look at Domino places it)
        self.overlay = dov.DominoOverlay(app, pid=pid, on_view=self.on_view, on_state=self.on_state,
                                         on_tick=self.on_tick,
                                         make_canvas=lambda p: OverlayRoll(p, app, app.scale, dov.SEE_THROUGH,
                                                                           wheel=self.wheel))
        self.roll = self.overlay.canvas
        self.roll.shade_out = self.overlay.shade_row
        self.roll.fit_view()
        self.overlay.forward_to(self.roll, wheel=self.wheel, pressed=self.pressed)
        self.overlay.may_switch = self.may_switch
        self.overlay.after_middle = self.after_pan
        self.box_watch = BoxWatch(self)  # (the boxes dragged in Domino's piano roll: PLAN.md stage B)
        self._switch_wait = None  # (since when another Domino in front waits for what goes into this one)
        self._offered = set()     # (Domino versions not known that "Try anyway" was offered for)
        self._left_out = 0        # (notes of the send going on above the Domino's keys: said with its result)
        self.overlay.above = [self.bar]
        app.companion_tops = (self.overlay.win, self.overlay.catch, self.bar)
        app.roll = self.roll
        app.companion = self
        dov.no_keyboard(self.bar)
        self.roll.bindtags((KEY_TAG,) + self.roll.bindtags())
        app.bind_class(KEY_TAG, "<KeyPress>", self.key)
        # the tool used last here (user 2026-11-06: remembered), else the main window's drawing tool (MY PICK: it
        # starts drawing)
        keys = [t[0] for t in bar_tools()]
        saved = settings.get("domino", "tool")
        tool = saved if saved in keys else app.draw_tool if app.draw_tool in keys else "line"
        if app.tool.get() != tool:
            app.tool.set(tool)
        self._trace = app.tool.trace_add("write", lambda *_: self.sync_mode())
        self.sync_mode()
        app.select(None)  # (the project's shapes are hidden while this is on: user 2026-11-06)
        app.track_view()
        self.roll.request_redraw()
        app.withdraw()
        self.match_ppq()
        if settings.get("domino", "settings_open") == "yes":  # (open last time: open again, once the bar shows)
            self.bar.after(300, self.reopen_settings)

    def reopen_settings(self, tries=20):
        if self.app.companion is not self or self.leaving or self.settings_on.get():
            return
        if not self.bar.winfo_viewable():  # (no Domino in sight yet)
            if tries:
                self.bar.after(250, lambda: self.reopen_settings(tries - 1))
            return
        self.show_settings(True, save=False)

    # --- Domino's song PPQ ---
    def domino_ppq(self):
        d = self.overlay.domino
        got = dv.song_place(d) if d is not None else None
        return got[1] if got else None

    def quantize(self):
        """Domino's quantize unit (snap while drawing), read at most every QUANT_KEEP_S: each read waits for Domino
        to answer (up to 0.1 s while it's busy pasting), and the pointer snaps on every move. A read that waited =
        the last answer kept a while longer (Domino busy)."""
        d, now = self.overlay.domino, time.monotonic()
        got = getattr(self, "_quant", None)
        if got is not None and got[2] is d and now < got[1]:
            return got[0]
        unit = dv.quantize_unit(d)
        slow = time.monotonic() - now > 0.05
        if unit is None and slow and got is not None and got[2] is d:
            unit = got[0]
        self._quant = (unit, time.monotonic() + (QUANT_BUSY_S if slow else QUANT_KEEP_S), d)
        return unit

    def match_ppq(self):
        """The project's PPQ = Domino's song PPQ (notes are made in its ticks; MY PICK: the old one back when this
        ends). True when they match now."""
        ppq = self.domino_ppq()
        if ppq is None:
            return False
        app = self.app
        if ppq != app.ppq:
            if self.old_ppq is None:
                self.old_ppq = app.pvar["ppq"].get()
            app.pvar["ppq"].set(str(ppq))
            app.on_project_change(True, ppq_done=True)
            self.say(tr("companion.ppq_set", ppq=ppq))
        return app.ppq == ppq

    # --- the mode: drawing on the overlay, or Domino's own mouse ---
    def drawing(self):
        return self.app.tool.get() not in NOT_DRAWING

    def sync_mode(self):
        tool = self.app.tool.get()
        if tool in LEFT_OUT:  # (a key pressed for one: the main window's tool, not here)
            return self.app.tool.set("line")
        self.picker.tool_changed()  # (the bar's tool button shows the tool picked any way: list, key)
        if self.drawing():
            if settings.get("domino", "tool") != tool:
                settings.put("domino", "tool", tool)
        else:  # Domino's own mouse: what's drawn here is done (it goes in), and Domino gets the keyboard back
            self.done_drawing()
            d = self.overlay.domino
            if d is not None and not self.busy:
                dl.to_domino(d)
        self.overlay.set_drawing(self.drawing())
        self.sync_box_watch()
        self.sync_keys()

    def sync_box_watch(self):
        """Domino's drags watched only while its mouse is picked AND Take reaches onion-skinned tracks (the boxes
        are only used there; Settings → Copying and Domino, user 2026-11-20). Each tick too: the tick may change meanwhile."""
        self.box_watch.sync(not self.drawing() and self.app.domino_onion.get())

    def sync_keys(self):
        """Domino's piano keys pick Glissando keys while the tool is in use or a run is selected (user 2026-11-06:
        like Spiderweb's own keys); otherwise they're Domino's again (a click there highlights its key row). Never
        switched mid-action (the canvas moves sideways with it)."""
        r = self.roll
        if r.drag or r.draft or r.follow:
            return
        want = self.drawing() and self.app.gliss_picks() is not None
        kb = self.overlay.set_keys(want)
        if kb != r.kb_w:
            r.kb_w = kb
            r.request_redraw()

    # --- keys: Spiderweb's for what's drawn here, the rest Domino's ---
    def own_key(self, e):
        """True when the key pressed on the overlay is Spiderweb's (user 2026-11-06: Space, Ctrl+Z ... must work in
        Domino): typing, Esc / Enter, Ctrl+Z / Y while a step made here is next, Delete with shapes picked, a
        drawing tool's letter. Domino's mouse picked: every key is Domino's."""
        ks, r, app = e.keysym, self.roll, self.app
        if ks in ALONE_KEYS or r.typing:
            return True
        ctrl, alt = e.state & CTRL, e.state & ALT
        if not self.drawing():
            # (Domino's mouse picked: Domino's keys, except Ctrl+Z / Y while the next step is one that changed
            # Domino from here, e.g. right after a Take: one press gives it all back, user 2026-11-12)
            if ctrl and ks.lower() in ("z", "y"):
                stack = app.redo_stack if ks.lower() == "y" or e.state & 0x1 else app.undo_stack
                return bool(stack) and any(stack[-1] is s for s in self.linked)
            return False
        if ks in ("Escape", "Return", "KP_Enter"):
            return True
        if ks in ("Delete", "BackSpace") and not ctrl:
            return bool(app.sels) or not r.idle()
        if ctrl and ks.lower() in ("z", "y"):
            redo = ks.lower() == "y" or bool(e.state & 0x1)
            stack = app.redo_stack if redo else app.undo_stack
            return not r.idle() or bool(stack) and id(stack[-1]) not in self.before or redo and self.nothing_to_redo()
        return not ctrl and not alt and ks.lower() in {t[2] for t in bar_tools()}

    def key(self, e):
        """A key on the overlay (its own bind tag, first): Spiderweb's goes on as usual; Domino's goes to Domino,
        pressed again there, after what's drawn here went in (pressing a key of Domino's = done drawing)."""
        if self.own_key(e):
            return None
        return self.key_to_domino(e)

    def key_to_domino(self, e):
        """A key of Domino's, pressed here (the overlay, the Settings window): pressed again in Domino, after what's
        drawn here went in."""
        d = self.overlay.domino
        if d is None:
            return "break"
        k = (e.keycode, e.state)
        if self.pending or self.ready or self.busy:
            self.after_send.append(k)
            self.done_drawing()
        else:
            dl.pass_key(d, *k)
        return "break"

    def pass_waiting_key(self):
        keys, self.after_send = self.after_send, []
        d = self.overlay.domino
        for k in keys if d is not None else ():
            dl.pass_key(d, *k)

    def keys_here(self, d):
        """The keyboard to Spiderweb's layer over Domino (after a Take, user 2026-11-12: one Ctrl+Z gives it all
        back): from Domino only, never from another program; Domino's own keys still go on to it (own_key)."""
        try:
            top = self.roll.winfo_toplevel()
            dl.take_keyboard(d, int(top.wm_frame(), 16))
            self.roll.focus_force()
        except (tk.TclError, ValueError):
            pass

    def after_pan(self):
        """A middle-drag pan handed to Domino is over (still drawing): the keyboard back to Spiderweb's layer, so
        the next Ctrl+Z is ours again (user 2026-11-22: it went to Domino's own Undo, the waiting line stayed)."""
        d = self.overlay.domino
        if d is not None and self.drawing():
            self.keys_here(d)

    def pressed(self):
        """A press on the overlay: Spiderweb takes the keyboard (Esc, Ctrl+Z, Delete... for what's drawn)."""
        try:
            self.roll.focus_force()
        except tk.TclError:
            pass

    def wheel(self, e):
        """The wheel over the overlay: Domino scrolls / zooms as if it were turned over its own piano roll."""
        d = self.overlay.domino
        g = d.grid if d is not None else None
        if g:
            send_wheel(g[0], e.delta, e.state, e.x_root, e.y_root)
        return "break"

    # --- following Domino ---
    def on_view(self, v):
        self.roll.set_domino_view(v, v.keys)
        self.match_keys()
        self.place_bar()

    def domino_keys(self):
        """Domino's key rows: 128, or 256 in the 256 keys mod (it says so itself, files/domino_builds.py)."""
        v = self.overlay.view
        return v.keys if v is not None else DOMINO_KEYS

    def match_keys(self):
        """The project's keys = Domino's rows while drawing on it (256 for the 256 keys mod: shapes up there make
        notes; the old setting back when this ends, like the PPQ)."""
        keys, app = self.domino_keys(), self.app
        if keys != app.keys:
            if self.old_keys is None:
                self.old_keys = app.keys_var.get()
            app.keys_var.set(str(keys))
            app.on_project_change()

    def on_tick(self):
        v = self.overlay.view
        if v is not None:
            self.roll.set_domino_view(v, v.keys)  # (only redraws when something moved our view)
            self.sync_keys()  # (a run picked / let go, Domino's scale changed)
            if self.bar.winfo_viewable():  # (hidden: placed when shown again, show_bar)
                self.place_bar()
                self.settings_tick()  # (the Settings window goes along with the bar)
        d = self.overlay.domino
        if d is None:
            return
        self.check_unlink(d)
        self.close_list_elsewhere()
        try:
            self.sync_box_watch()
            self.box_watch.tick()
        except Exception:  # (a failed look never stops following Domino; logged once a minute at most)
            self.log_once("_box_err", "(Draw on Domino: watching the boxes dragged)")
        try:
            self.watch()
        except Exception:  # (a failed look never stops following Domino; logged once a minute at most)
            self.log_once("_watch_err", "(Draw on Domino: looking at the remembered shapes)")
        self._ticks += 1
        if self._ticks % 10 == 0:
            self.adopt_windows()
        if self.landed:
            self.take_off()
        self.flush()
        if self.busy or not self.resting():
            return
        if self.app.ppq != (self.domino_ppq() or self.app.ppq):  # (another song opened in Domino)
            self.match_ppq()

    def log_once(self, name, what):
        """The error being handled written to the log, once a minute at most per name."""
        if time.monotonic() - getattr(self, name, -99) > 60:
            setattr(self, name, time.monotonic())
            import sys
            from files.errors import write_log
            write_log(*sys.exc_info(), what)

    def take_boxes(self, d):
        """(boxes, how) a Take reaches on other tracks (stage D): the boxes dragged in Domino's piano roll while
        they're still its selection ("drawn"), else groups of the current track's selected notes ("groups"):
        [(start tick, end tick (not in it), lowest key, highest key)]."""
        return self.box_watch.for_take(d)

    def adopt_windows(self):
        """Windows opened from the overlay (its right-click menu: Claw machine, Tumours, Copy along a path...) belong
        to the main window, hidden while this is on, so they never showed (hunt 2026-11-06): shown over Domino,
        belonging to the bar until back."""
        app = self.app
        mine = {str(w) for w in app.companion_tops} | self.old_tops
        for w in app.winfo_children():
            if not isinstance(w, tk.Toplevel) or str(w) in mine or any(w is a for a in self.adopted):
                continue
            try:  # (a transient of the withdrawn main window is withdrawn with it: only windows made since this
                # started, so ones kept hidden on purpose never pop up)
                if not w.winfo_viewable() and str(w.wm_transient()) == str(app):
                    w.transient(self.bar)
                    w.deiconify()
                    w.lift()
                    self.adopted.append(w)
            except tk.TclError:
                pass

    def close_list_elsewhere(self):
        """The bar's tool list closes when clicked outside it (it never has the keyboard, so it can't tell)."""
        p = self.picker.popup
        if p is None or not dl.mouse_down():
            return
        try:
            x, y = p.winfo_pointerxy()
            for w in (p, self.bar):
                if w.winfo_rootx() <= x < w.winfo_rootx() + w.winfo_width() and \
                        w.winfo_rooty() <= y < w.winfo_rooty() + w.winfo_height():
                    return
        except tk.TclError:
            return
        self.picker.close()

    def resting(self):
        """Nothing being drawn / dragged / typed, and no shape changed for REST_S."""
        app, r = self.app, self.roll
        if r.drag or r.draft or r.typing or getattr(app, "scrubbing", None):
            self._gen = (app.shapes_gen, time.monotonic())
            return False
        if self._gen[0] != app.shapes_gen:
            self._gen = (app.shapes_gen, time.monotonic())
            return False
        return time.monotonic() - self._gen[1] >= REST_S

    # --- notes into Domino ---
    @property
    def pending(self):
        """The shape drawn last, still waiting (a list). Undo / redo / History put back NEW copies of the shapes:
        a waiting shape no longer in the list is found again by its WAIT number (hunt 2026-11-21: after Ctrl+Z
        of a move it never went into Domino); one gone for good (its drawing undone) is left out."""
        shapes = self.app.shapes
        here = {id(s) for s in shapes}
        found = []
        for i, sh in enumerate(self._waiting):
            if id(sh) not in here:
                w = sh.get(WAIT)
                again = [s for s in shapes if w is not None and s.get(WAIT) == w]
                if not again:
                    continue
                sh = self._waiting[i] = again[-1]
            found.append(sh)
        return found

    @pending.setter
    def pending(self, shapes):
        self._waiting = list(shapes)

    _wait_n = 0

    def drawn(self, sh):
        """App.add_shape: a shape drawn here waits, to be changed still; the one drawn before it is done now (user
        2026-11-06: it goes into Domino when you start the next one)."""
        sh[MARK] = 1
        Companion._wait_n += 1
        sh[WAIT] = Companion._wait_n
        done = [s for s in self.pending if s is not sh]
        self.pending = [sh]
        self.queue(done)

    def done_drawing(self):
        """Done with the shape drawn last (Domino's mouse picked, a key of Domino's): it goes into Domino."""
        done, self.pending = self.pending, []
        self.queue(done)

    def alive(self, shapes):
        """Those still on the overlay (not undone / deleted, not in Domino already)."""
        gone = [s for shs, *_ in self.landed for s in shs]
        return [sh for sh in shapes if any(sh is s for s in self.app.shapes) and not any(sh is s for s in gone)]

    going = ()

    def on_the_way(self):
        """Shapes queued for Domino, being pasted, or in it already but still shown: drawing tools never grab them
        (hunt 2026-11-21: a move made while it pasted was lost; pianoroll.select_hit)."""
        out = list(self.ready) + [s for shs, *_ in self.landed for s in shs]
        return out + list(self.going) if self.busy else out

    def queue(self, shapes):
        shapes = [sh for sh in self.alive(shapes) if not any(sh is s for s in self.ready)]
        if shapes:
            self.ready += shapes
            self.app.after_idle(self.flush)
            app = self.app  # (done with: deselected at once, it reads as sent; user 2026-11-21. Never mid-drag)
            if not (self.roll.drag or self.roll.draft):
                ids = {id(s) for s in shapes}
                keep = {i for i in app.sels if id(app.shapes[i]) not in ids}
                if keep != app.sels:
                    app.select_many(keep, app.sel if app.sel in keep else max(keep, default=None))
        elif self.after_send and not self.busy and not self.ready:
            self.pass_waiting_key()

    def flush(self):
        """The shapes done with go into Domino (one paste at a time; never while Domino is mid-action: the mouse
        held, a menu / window of Domino's open: tried again on the next tick, hunt 2026-11-06)."""
        if self.busy:
            return
        if self.ready:
            self.take_typed()  # (a number typed in the Settings window counts: domino_settings.py)
        self.ready = self.alive(self.ready)
        d = self.overlay.domino
        if self.ready and d is not None and dl.alive(d) and (dl.busy(d) or not dl.roll_shown(d)):
            return  # (also while Domino shows its track list: they go in once the piano roll is back)
        shapes, self.ready = self.ready, []
        if shapes:
            self.going = shapes  # (on_the_way while the paste goes on)
            self.send(shapes)
        if not self.busy and self.after_send:  # (nothing went: the key of Domino's goes on anyway)
            self.pass_waiting_key()

    SWITCH_WAIT_S = 3.0

    def may_switch(self, old, new):
        """Another Domino came in front (hunt 2026-11-06): what was drawn on this one goes into THIS one first
        (switching counts as done drawing); the overlay follows the new one once nothing waits. This one busy (a
        dialog open) for SWITCH_WAIT_S = switched anyway, the shapes stay on the overlay for Send (never sent into
        the other Domino by themselves)."""
        if not dl.alive(old) or self.leaving:
            return True
        if self.pending:
            self.done_drawing()
        if not (self.ready or self.busy):
            self._switch_wait = None
            return True
        now = time.monotonic()
        if self._switch_wait is None:
            self._switch_wait = now
        if now - self._switch_wait < self.SWITCH_WAIT_S:
            return False
        self._switch_wait = None
        if self.busy:  # (a paste going on: it ends with its own Domino, Companion.job)
            return True
        self.ready = []
        self.say(tr("companion.left_waiting"), warn=True)
        return True

    def marked(self):
        return [sh for sh in self.app.shapes if sh.get(MARK)]

    def send_all(self):
        """The bar's Send / Enter: every shape drawn / taken here that's still on the overlay goes into Domino."""
        shapes = self.marked()
        self.pending = []
        if shapes:
            self.queue(shapes)
        elif not self.busy:
            self.say(tr("companion.nothing_to_send"))

    def send(self, shapes):
        """shapes (on the overlay) -> pasted into Domino at their place, then off the overlay. Single channel: into
        the current track, overlaps removed with the notes already there too; Multi channel / As drawn: a track per
        channel from the current one down, new tracks added at the bottom when the list runs out (user 2026-11-06)."""
        app, d = self.app, self.overlay.domino
        if d is None or not self.match_ppq():
            return self.say(tr("companion.send_failed_domino"), warn=True)
        back = [sh for sh in shapes if self.goes_back(sh, d)]
        if back:  # (taken from several tracks: back into those tracks; the rest goes in after, the usual way)
            rest = [sh for sh in shapes if not any(sh is b for b in back)]
            self.ready = rest + [s for s in self.ready if not any(s is x for x in rest)]
            return self.send_back(back)
        rows = self.notes_for(shapes)
        fit = (rows[:, 2] >= 0) & (rows[:, 2] < self.domino_keys())  # (the 256 keys mod: up to 255)
        self._left_out = int((~fit).sum())  # (said with the result: never dropped without a word, hunt 2026-11-06)
        rows = rows[fit]
        self.pending = [s for s in self.pending if not any(s is x for x in shapes)]
        if not len(rows):
            return self.say(tr("companion.no_notes"), warn=True)
        # Copy to Domino's own limits (hunt 2026-11-06): too long / too many refused, a big one asked first
        if int(rows[:, 1].max()) - int(rows[:, 0].min()) > LONGEST:
            return self.say(tr("project.too_long_to_copy_for_domino", longest=LONGEST), warn=True)
        if len(rows) > MOST_NOTES:
            return self.say(tr("project.too_many_to_copy_for_domino", notes=len(rows), most=MOST_NOTES), warn=True)
        got = dv.song_tracks(d)
        if got is not None and got[0] == 0:  # (the Conductor track: tempos there, never notes, hunt 2026-11-06)
            return self.say(tr("companion.conductor_current"), warn=True)
        if not ask_big(app, "domino", len(rows), parent=self.bar):
            return None
        self.was_front = dl.front_window()  # (before the ruler click: Domino may take the keyboard)
        self.busy, self.job = True, d
        self.sending = (shapes, rows.copy(), got[0] if got is not None else None)
        try:
            if app.channel_mode.get() == "single":
                quick = self.from_memory(d, got[0] if got is not None else None, rows)
                if quick is not None:  # (no Select All + Copy: only the touched stretch goes back, user 2026-11-06)
                    self.safely(self.send_single, shapes, rows, quick[0], app.ppq, 0, [], quick[1])
                    return None
                there = []
                dl.Copy(self.bar, d, lambda got, ppq, start: self.safely(
                    self.send_single, shapes, rows, got, ppq, start, there), whole=True, passengers=there)
                return None
            steps = 0
            need = len(np.unique(rows[:, 4]))
            if need > 1 and got is not None and need > len(got[1]) - got[0]:
                steps = dl.add_tracks(d, need - (len(got[1]) - got[0]), app.all16())
                if steps is None:
                    return self.not_sent(tr("companion.send_failed_tracks"))
            if (app.overlap_rule() or {}).get("across"):
                if got is not None:
                    return self.send_across(shapes, rows, got[0], steps)
                # (Domino's track list unreadable: the new notes' overlaps still removed, said; hunt 2026-11-06)
                self.say(tr("companion.tracks_unread"), warn=True)
                slots = np.unique(rows[:, 4])
                _, alone = dl.merge_across({k: np.zeros((0, 4), np.int64) for k in range(len(slots))},
                                           np.column_stack([rows[:, :4], np.searchsorted(slots, rows[:, 4])]),
                                           app.overlap_rule())
                rows = np.zeros((len(alone), 6), np.int64)
                rows[:, :4], rows[:, 4] = alone[:, :4], slots[alone[:, 4]]
                self.sending = (shapes, rows.copy(), None)
                if not len(rows):
                    return self.not_sent(tr("companion.no_notes"))
            self.paste_rows(shapes, rows, int(rows[:, 0].min()), None, steps)
        except Exception:
            self.failed()
        return None

    @staticmethod
    def goes_back(sh, d):
        """sh was taken from several of THIS Domino's tracks (or with their CCs): Send puts it back there."""
        got = sh.get(BACK)
        return (isinstance(got, list) and len(got) == 2 and d is not None and got[0] == d.pid
                and isinstance(got[1], list) and bool(got[1]))

    def send_back(self, shapes):
        """Shapes taken from several of Domino's tracks (user 2026-11-12, PLAN.md A): each colour back into the
        track it came from (followed by Domino's track object when tracks were moved; a track deleted meanwhile and
        colours that weren't in the take = new tracks at the bottom, Domino's own Add Track), the copied CCs back
        with them. Every channels mode: Single = each track's overlaps removed with the notes already in it (as
        send_single), Multi + Remove overlaps = across those tracks (as send_across), else plain pastes. One paste
        per track (Substitute Paste where Domino's notes change), one Domino step each, then the current track back
        (paste_jobs)."""
        from window.app import wrapped_in
        app, d = self.app, self.overlay.domino
        got, ids = dv.song_tracks(d), dv.track_ids(d)
        if got is None or ids is None:  # (Domino's tracks unreadable: the usual way, said)
            for sh in shapes:
                sh.pop(BACK, None)
            self.say(tr("companion.tracks_unread"), warn=True)
            return self.send(shapes)
        cur, count, ppq = got[0], len(got[1]), app.ppq
        where = {p: k for k, p in enumerate(ids)}
        parts, cc, new = [], [], {}  # (notes, each note's home), (tick, home, tag, body), (shape, colour) -> code
        # (a home = a Domino track, or a new one at the bottom: -1 - its place among the new ones)
        for i, sh in enumerate(shapes):
            homes = {}
            for c, _track, ptr in sh[BACK][1]:
                h = where.get(ptr) if ptr else cur  # (0 = the current track at Send)
                homes[int(c)] = h if h is not None and 0 < h < count else new.setdefault((i, int(c)), -1 - len(new))
            n, t = app.notes_tracks(sh)
            n = np.asarray(n, np.int64).reshape(-1, 4)
            t = np.zeros(len(n), np.int64) if t is None else np.asarray(t, np.int64).ravel()
            if app.wraps_offrange():  # (kept notes past the keys wrapped in, like every other way out)
                n, t = wrapped_in(sh, n, t, ppq, app.keys, app.notes_tracks)
                n = np.asarray(n, np.int64).reshape(-1, 4)[:, :4]
                t = np.zeros(len(n), np.int64) if t is None else np.asarray(t, np.int64).ravel()
            cols, inv = np.unique(t, return_inverse=True)
            for c in cols.tolist():  # (a colour that wasn't in the take: a new track too)
                if c not in homes:
                    homes[c] = new.setdefault((i, c), -1 - len(new))
            parts.append((n, np.array([homes[c] for c in cols.tolist()], np.int64)[inv.ravel()]))
            if isinstance(sh.get("cc"), str):
                for tick, c, tag, body in cc_placed(sh, unpack_notes(sh["notes"]), ppq):
                    h = homes.get(int(c))
                    cc.append((int(tick), new.setdefault((i, int(c)), -1 - len(new)) if h is None else h, tag, body))
        notes = np.concatenate([n for n, _ in parts]) if parts else np.zeros((0, 4), np.int64)
        home = np.concatenate([h for _, h in parts]) if parts else np.zeros(0, np.int64)
        fit = (notes[:, 2] >= 0) & (notes[:, 2] < self.domino_keys())
        self._left_out = int((~fit).sum())
        notes, home = notes[fit], home[fit]
        self.pending = [s for s in self.pending if not any(s is x for x in shapes)]
        if not len(notes) and not cc:
            return self.say(tr("companion.no_notes"), warn=True)
        if len(notes) and int(notes[:, 1].max()) - int(notes[:, 0].min()) > LONGEST:
            return self.say(tr("project.too_long_to_copy_for_domino", longest=LONGEST), warn=True)
        if len(notes) > MOST_NOTES:
            return self.say(tr("project.too_many_to_copy_for_domino", notes=len(notes), most=MOST_NOTES), warn=True)
        if not ask_big(app, "domino", len(notes), parent=self.bar):
            return None
        self.was_front = dl.front_window()
        self.busy, self.job = True, d
        try:
            used = sorted({int(h) for h in np.unique(home) if h < 0} | {h for _, h, _, _ in cc if h < 0}, reverse=True)
            steps = 0
            if used:  # (Domino's own Add Track at the bottom, one per track gone / colour not in the take)
                steps = dl.add_tracks(d, len(used), app.all16())
                now = dv.song_tracks(d)
                if steps is None or now is None or len(now[1]) < count + len(used):
                    return self.not_sent(tr("companion.send_failed_tracks"))
                made = {h: len(now[1]) - len(used) + k for k, h in enumerate(used)}  # (-1 first: in take order)
                look = np.array([made.get(-1 - k, 0) for k in range(-min(used))], np.int64)
                home = np.where(home < 0, look[np.maximum(-1 - home, 0)], home)
                cc = [(t, made[h] if h < 0 else h, tag, body) for t, h, tag, body in cc]
            jobs, out = self.back_jobs(d, notes, home, cc)
            self.sending = (shapes, out[:, :6], None, out[:, 6])
            if not jobs:
                self.busy = False
                self.landed.append((shapes, 0, (steps, d)))
                self.take_off()
                return self.app.after_idle(self.flush)
            self.paste_jobs(shapes, jobs, 0, steps, len(notes), cur)
        except Exception:
            self.failed()
        return None

    def back_jobs(self, d, notes, home, cc):
        """send_back's pastes: notes (start, end, key, velocity) each going into Domino track home[i], cc = [(tick,
        track, tag, body)] -> (paste_jobs' jobs with each track's CCs, the notes as sent (start, end, key, velocity,
        0, 0, track)). The channels mode's overlap rule against each track's notes already there; a track unreadable
        or holding other events in its changed stretch = only its new notes, cut among themselves (said)."""
        app = self.app
        mode, rule = app.channel_mode.get(), app.overlap_rule() or {}
        tracks = sorted(set(home.tolist()) | {h for _, h, _, _ in cc})
        k_of = {t: k for k, t in enumerate(tracks)}
        ks = np.array([k_of[t] for t in home.tolist()], np.int64)
        new = np.column_stack([notes[:, :4], ks]) if len(notes) else np.zeros((0, 5), np.int64)
        there = {k: dv.track_notes(d, t) for t, k in k_of.items()}
        others = {k: dv.track_others(d, t) for t, k in k_of.items()}
        empty = np.zeros((0, 4), np.int64)
        across = mode == "auto" and rule.get("across")
        if across:
            alone = dl.merge_across({k: empty for k in k_of.values()}, new, rule)[1]
            alone = {k: alone[alone[:, 4] == k, :4] for k in k_of.values()}
        else:
            alone = {k: new[new[:, 4] == k, :4] for k in k_of.values()}
            if mode == "single":
                alone = {k: dl.merge_single(empty, a, self.single_way())[0] for k, a in alone.items()}
        unread = [k for k in k_of.values() if there[k] is None or others[k] is None]
        per = {}
        if across and not unread:
            per = dl.merge_across({k: a[:, :4] for k, a in there.items()}, new, rule)[0]
        elif mode == "single":
            per = {k: dl.merge_single(there[k][:, :4], new[new[:, 4] == k, :4], self.single_way())
                   for k in k_of.values() if k not in unread}
        jobs, warn = [], bool(unread)
        by_track = {}
        for e in cc:  # (each track's CCs, grouped once)
            by_track.setdefault(e[1], []).append(e)
        for t, k in k_of.items():
            mine = sorted(by_track.get(t, ()), key=lambda e: e[0])
            rides = [(tick, 0, 0, 0, (tag, body)) for tick, _, tag, body in mine]
            lo = min([e[0] for e in mine], default=None)
            hi = max([e[0] for e in mine], default=None)
            whole, changed, added = per.get(k, (None, empty, alone[k]))
            if len(changed):
                moved = np.concatenate([changed[:, 0], added[:, 0]])
                a, b = int(moved.min()), int(moved.max()) + 1
                if lo is not None:
                    a, b = min(a, lo), max(b, hi + 1)
                if ((others[k] >= a) & (others[k] < b)).any():
                    warn = True
                    whole, a, b, added = None, None, None, alone[k]
                else:
                    jobs.append((t, whole, a, b, alone[k], rides))
                    continue
            if len(added) or rides:  # (a track getting only CCs (its colour emptied by Stir / Recolour): a copy of
                # one track holding just them, like Take's put-back; hunt 2026-11-12)
                first = min(([int(added[:, 0].min())] if len(added) else []) + ([lo] if lo is not None else []))
                jobs.append((t, added, first, None, None, rides))
        if warn:
            self.say(tr("companion.tracks_unread"), warn=True)
        out = np.zeros((len(notes), 7), np.int64)
        out[:, :4], out[:, 6] = notes[:, :4], home
        return jobs, out

    def safely(self, run, *args):
        """run(*args) for a step of a send / Take coming back later: a failure never leaves it busy for good (no
        send would go any more, hunt 2026-11-06)."""
        try:
            run(*args)
        except Exception:
            self.failed()

    def failed(self):
        import sys
        from files.errors import write_log
        write_log(*sys.exc_info(), "(Draw on Domino)")
        self.busy, self.quick = False, None
        self.say(tr("companion.send_failed_error"), warn=True)
        self.app.after_idle(self.flush)

    def not_sent(self, text):
        """A send stopped before anything was pasted: the shapes stay on the overlay (Send tries again)."""
        self.busy = False
        d = self.job
        if d is not None and self.drawing() and dl.alive(d):
            dl.give_back(d, self.was_front)
        self.say(text, warn=True)
        self.app.after_idle(self.flush)

    def paste_rows(self, shapes, rows, first, end, steps, swap=False, cc=None, since=None, guard=None):
        """rows (start, end, key, velocity, slot...) pasted at Domino's cursor put on first (or the grid place
        before it); swap: Domino's Substitute Paste over [cursor, end) (the stretch's notes and other events
        replaced). steps = Domino steps made before this send's paste (tracks added). Domino mid-action (the
        mouse held, a menu / window open): tried again a little later (since = when the first try was). guard: the
        track a swap without its events (Single's quick way) checks from where the cursor landed: anything there =
        only the new notes go in, Domino's left alone (hunt 2026-11-06)."""
        app, d = self.app, self.job
        if not dl.alive(d):
            return self.not_sent(tr("companion.send_failed_domino"))
        since = since or time.monotonic()
        at = dl.put_cursor(d, first)
        if at is None and (dl.busy(d) or dl.mouse_down()) and time.monotonic() - since < 20:
            self.bar.after(60, lambda: self.safely(self.paste_rows, shapes, rows, first, end, steps, swap, cc, since,
                                                   guard))
            return None
        if at is None:
            return self.not_sent(tr("companion.send_failed_cursor"))
        if swap and guard is not None and self.stretch_unsafe(d, guard, at, end):
            self.say(tr("companion.track_events"), warn=True)
            alone = dl.merge_single(np.zeros((0, 4), np.int64), self.sending[1][:, :4], self.single_way())[2]
            rows = np.zeros((len(alone), 6), np.int64)
            rows[:, :4] = alone
            first = int(alone[:, 0].min())
            return self.paste_rows(shapes, rows, first, None, steps, since=since)
        if swap:  # (the notes from the cursor on: the grid may have put it before first)
            rows = rows[(rows[:, 0] >= at) & (rows[:, 0] < end)]
            cc = {0: [e for e in cc if at <= e[0] < end]} if cc else None
        notes, _ = cut_gates(rows)
        ppq = app.ppq
        length = end - at if swap else max(int(notes[:, 1].max()) - at, 1)
        raw = clip_data(notes, ppq, int(app.beats * ppq), "note", span=(at, length), cc=cc,
                        own=())  # (notes_for: no tracks of yours, Domino's)
        n = len(notes)
        dl.Paste(self.bar, d, raw, lambda ok, why: self.sent(shapes, ok, why, n, steps + 1),
                 cmd=dl.SWAP_PASTE if swap else dl.PASTE, where=self.place(d, at))

    @staticmethod
    def place(d, at):
        """(current track, at): where a paste set up now must land (domino_link.Paste's where), or None."""
        got = dv.song_tracks(d)
        return (got[0], at) if got is not None else None

    def from_memory(self, d, track, rows):
        """Single channel, the quick way (user 2026-11-06: "only the part where notes touch"): Domino's current
        track read straight from its memory instead of Select All + Copy of the whole track; the stretch from the
        first note that changes to the last goes back (Substitute Paste, one Domino step). (notes, merged) or None
        = copy as before: unreadable, or anything that isn't a note (control change, ...) inside that stretch: it
        must ride along, and only Domino's copy carries it."""
        if track is None:
            return None
        notes, others = dv.track_notes(d, track), dv.track_others(d, track)
        if notes is None or others is None:
            return None
        done = dl.merge_single(notes[:, :4].astype(np.int64), rows[:, :4], self.single_way())
        _, changed, new = done
        if len(changed):
            moved = np.concatenate([changed[:, 0], new[:, 0]])
            a, b = int(moved.min()), int(moved.max()) + 1
            if ((others >= a) & (others < b)).any():
                return None
        return notes, done

    def send_single(self, shapes, rows, there, ppq, start, rides, done=None):
        """Single channel (user 2026-11-06): the current track's notes read (Select All + Copy), overlaps removed
        over both like Spiderweb's Single channel; Domino's notes that change = the stretch from the first changed
        note on replaced (Substitute Paste, with that stretch's other events as they were): one Domino step."""
        app, d = self.app, self.job
        if not dl.alive(d) or there is None and ppq == "domino":
            return self.not_sent(tr("companion.send_failed_domino"))
        if there is None and ppq == "busy":
            return self.not_sent(tr("companion.send_failed_busy"))
        if there is None and ppq != "nothing":  # (Domino couldn't copy: only the new notes' own overlaps go)
            self.say(tr("companion.track_unread"), warn=True)
        if there is not None and ppq != app.ppq:
            return self.not_sent(tr("companion.send_failed_domino"))
        old = np.zeros((0, 4), np.int64)
        if there is not None:
            old = np.asarray(there, np.int64)[:, :4].copy()
            old[:, 0] += start
        merged, changed, new = done if done is not None else dl.merge_single(old, rows[:, :4], self.single_way())
        out = np.zeros((len(merged), 6), np.int64)
        out[:, :4] = merged
        if not len(changed):  # (Domino's notes stay as they are: a plain paste of the new ones)
            if not len(new):
                self.busy = False
                self.remember_safely(shapes, d)
                self.landed.append((shapes, 0, (0, d)))  # (all already there: nothing pasted, nothing to undo there)
                self.take_off()
                return self.app.after_idle(self.flush)
            add = np.zeros((len(new), 6), np.int64)
            add[:, :4] = new
            return self.paste_rows(shapes, add, int(new[:, 0].min()), None, 0)
        moved = np.concatenate([changed[:, 0], new[:, 0]])
        a, b = int(moved.min()), int(moved.max()) + 1
        cc = sorted(((int(t) + start, 0, 0, 0, (tag, body)) for t, _tr, tag, body in rides), key=lambda e: e[0])
        # (the quick way read no events: checked again from where the cursor lands)
        self.paste_rows(shapes, out, a, b, 0, swap=True, cc=cc,
                        guard=self.sending[2] if done is not None and self.sending else None)

    def send_across(self, shapes, rows, first, steps):
        """Multi channel + Remove overlaps (user 2026-11-06, "for consistency" with Single channel): each target
        track (one per channel used, from the current one down) read from Domino's memory, overlaps removed over
        them and the new notes together (domino_link.merge_across). Nothing of Domino's changes and every track still
        gets notes = one plain paste as without the tick; else a paste per track that gets something, a track whose
        own notes change = its touched stretch replaced (Substitute Paste): one Domino step each. A track unreadable,
        or holding other events (control change...) in its stretch = Domino's notes left as they are (said), only
        the new notes' overlaps removed."""
        d, app = self.job, self.app
        slots = np.unique(rows[:, 4])
        new = np.column_stack([rows[:, :4], np.searchsorted(slots, rows[:, 4])])
        rule = app.overlap_rule()
        there = {k: dv.track_notes(d, first + k) for k in range(len(slots))}
        others = {k: dv.track_others(d, first + k) for k in range(len(slots))}
        jobs, unread = None, any(v is None for v in list(there.values()) + list(others.values()))
        # (the new notes cut only among themselves: what a track gets when Domino's must be left alone)
        _, alone = dl.merge_across({k: np.zeros((0, 4), np.int64) for k in range(len(slots))}, new, rule)
        went = alone
        if not unread:
            per, went = dl.merge_across({k: a[:, :4] for k, a in there.items()}, new, rule)
            jobs = []
            for k, (whole, changed, added) in per.items():
                if len(changed):
                    moved = np.concatenate([changed[:, 0], added[:, 0]])
                    a, b = int(moved.min()), int(moved.max()) + 1
                    if ((others[k] >= a) & (others[k] < b)).any():  # (it must ride along: not this way)
                        jobs, unread = None, True
                        break
                    jobs.append((first + k, whole, a, b, alone[alone[:, 4] == k, :4]))
                elif len(added):
                    jobs.append((first + k, added, int(added[:, 0].min()), None, None))
        if jobs is None:  # (Domino's notes left alone: only the new ones' overlaps removed)
            self.say(tr("companion.tracks_unread"), warn=True)
            went = alone
            jobs = [(first + k, went[went[:, 4] == k, :4], int(went[went[:, 4] == k, 0].min()), None, None)
                    for k in np.unique(went[:, 4]).tolist()]
        out = np.zeros((len(went), 6), np.int64)
        out[:, :4], out[:, 4] = went[:, :4], slots[went[:, 4]]
        self.sending = (shapes, out, first)
        if not len(out):  # (every new note lost to Domino's: nothing goes in)
            self.busy = False
            self.landed.append((shapes, 0, (steps, d)))
            self.take_off()
            return self.app.after_idle(self.flush)
        if all(j[3] is None for j in jobs) and len(jobs) == len(np.unique(went[:, 4])) == len(slots):
            # (one paste, the tracks as without the tick: no track left without notes, so none moves up)
            return self.paste_rows(shapes, out, int(out[:, 0].min()), None, steps)
        self.paste_jobs(shapes, jobs, 0, steps, len(out), first)

    def paste_jobs(self, shapes, jobs, i, steps, n, back, base=None):
        """send_across's pastes one after another, each on its track: jobs = [(track, notes (tick, end, key,
        velocity), first tick, end of the stretch replaced or None = a plain paste, the new notes alone (cut only
        among themselves) for a replaced stretch)]; then the current track back. A stretch holding Domino's other
        events from where the cursor landed (it can land before the first changed note: hunt 2026-11-06) = that
        track gets only its new notes alone, Domino's left as they are (said). One failing after others went in:
        those taken back with Domino's Undo (base = the steps before the first paste; hunt 2026-11-06: half a send
        stayed in Domino, out of undo). A job's 6th item (send_back): that track's CCs going back with its notes,
        [(tick, 0, 0, 0, (tag, body))] in time order (clip_data's cc)."""
        d = self.job
        base = steps if base is None else base

        def failed(why):
            if dl.alive(d):
                for _ in range(steps - base):  # (this send's pastes; tracks added for it stay, empty)
                    dl.command(d, dl.UNDO)
                dl.switch_track(d, back)
            return self.sent(shapes, False, why, n, base)
        if not dl.alive(d):
            return self.sent(shapes, False, "domino", n, steps)
        if i == len(jobs):
            dl.switch_track(d, back)
            return self.sent(shapes, True, "", n, steps)
        if i == 0 and self.one_paste(shapes, jobs, steps, n, back):
            return None
        track, notes, first, end, alone = jobs[i][:5]
        rides = jobs[i][5] if len(jobs[i]) > 5 else []
        at = dl.put_cursor(d, first) if dl.switch_track(d, track) else None
        if at is not None and end is not None and self.stretch_unsafe(d, track, at, end):
            self.say(tr("companion.track_events"), warn=True)
            if not len(alone):  # (none of its new notes left: nothing goes on this track)
                return self.paste_jobs(shapes, jobs, i + 1, steps, n, back, base)
            notes, end = alone, None
            first = min(([int(alone[:, 0].min())] if len(alone) else []) + ([rides[0][0]] if rides else []))
            at = dl.put_cursor(d, first)
        if at is None:
            return failed("cursor")
        rows = np.zeros((len(notes), 6), np.int64)
        rows[:, :4] = notes
        if end is not None:  # (the notes from the cursor on: the grid may have put it before first)
            rows = rows[(rows[:, 0] >= at) & (rows[:, 0] < end)]
        rows, _ = cut_gates(rows)
        ppq = self.app.ppq
        if end is not None:
            length = end - at
        else:
            last = ([int(rows[:, 1].max())] if len(rows) else []) + ([rides[-1][0] + 1] if rides else [])
            length = max(max(last) - at, 1)
        if len(rows):
            raw = clip_data(rows, ppq, int(self.app.beats * ppq), "note", span=(at, length), own=(),
                            cc={0: list(rides)} if rides else None)
        else:  # (only CCs for this track: a copy of one track holding just them)
            raw = events_clip(ppq, [(t, e[0], e[1]) for t, _a, _b, _c, e in rides], at, length)

        def done(ok, why):
            if not ok:
                return failed(why)
            self.paste_jobs(shapes, jobs, i + 1, steps + 1, n, back, base)
        dl.Paste(self.bar, d, raw, done, cmd=dl.SWAP_PASTE if end is not None else dl.PASTE, where=(track, at))

    def one_paste(self, shapes, jobs, steps, n, back):
        """paste_jobs' jobs going into tracks right after one another, every one a plain paste (nothing of Domino's
        replaced) with notes: ONE multi-track paste from the first (one Domino step, hunt 2026-11-12: 40 tracks took
        ~20 s and 40 undo steps one by one). False = not that kind (the pastes one by one)."""
        tracks = [j[0] for j in jobs]
        if len(jobs) < 2 or any(j[3] is not None or not len(j[1]) for j in jobs) \
                or tracks != list(range(tracks[0], tracks[0] + len(jobs))):
            return False
        d = self.job
        parts, cc = [], {}
        for k, j in enumerate(jobs):
            rows = np.zeros((len(j[1]), 6), np.int64)
            rows[:, :4], rows[:, 4] = j[1][:, :4], k
            parts.append(rows)
            if len(j) > 5 and j[5]:
                cc[k] = list(j[5])
        rows, _ = cut_gates(np.concatenate(parts))
        first = min([int(rows[:, 0].min())] + [e[0][0] for e in cc.values()])
        at = dl.put_cursor(d, first) if dl.switch_track(d, tracks[0]) else None
        if at is None or (rows[:, 0] < at).any() or any(e[0][0] < at for e in cc.values()):
            return False  # (the grid put the cursor after a note: the pastes one by one, each from its own first)
        ppq = self.app.ppq
        last = [int(rows[:, 1].max())] + [e[-1][0] + 1 for e in cc.values()]
        raw = clip_data(rows, ppq, int(self.app.beats * ppq), "note", span=(at, max(max(last) - at, 1)), own=(),
                        cc=cc or None)

        def done(ok, why):
            if not ok:
                if dl.alive(d):
                    dl.switch_track(d, back)
                return self.sent(shapes, False, why, n, steps)
            dl.switch_track(d, back)
            self.sent(shapes, True, "", n, steps + 1)
        dl.Paste(self.bar, d, raw, done, where=(tracks[0], at))
        return True

    def notes_for(self, shapes):
        """The notes shapes put into Domino: made for them ALONE (other shapes shown on the overlay never cut them),
        overlaps kept here (Single channel = one track: send_single removes them together with the notes already in
        Domino's track; Multi channel = a track per channel, from Domino's current one down)."""
        from window.app import all_notes  # (app.py imports this file's caller)
        app = self.app
        mode = app.channel_mode.get()
        rule = app.overlap_rule() or {}
        # (Multi + Remove overlaps: each track's own overlaps fixed the way picked; between tracks and with Domino's
        # notes: merge_across. Hunt 2026-11-06: always cut + stretched here, not what Spiderweb showed)
        way = {"way": rule["way"]} if mode == "auto" and rule.get("across") else None
        # (kept notes past the keys / before beat 0 wrapped in like every other way out, "Wrap them around" on:
        # app.wrap_landing's rule through all_notes wrap=, user 2026-11-08)
        rows = all_notes(shapes, app.ppq, app.keys, "raw" if mode == "single" else mode, app.channel_split,
                         app.all16(), app.notes_tracks, rounds=app.rounds_apart(), order=app.in_order(),
                         keep=app.keep_colours.get(), busy=app.cc_busy(mode, shapes), overlaps=way,
                         kept=app.keeps_offrange(),
                         wrap=app.wraps_offrange())[2]
        rows = np.array(rows, np.int64)
        if mode == "single" and len(rows):
            rows[:, 4] = 0
        return rows

    def single_way(self):
        """Single channel's way against Domino's track: "split" with "Split around instead of stretching" (hunt
        2026-11-06: Domino always got cut + stretch, unlike what Spiderweb showed)."""
        return "split" if self.app.single_split.get() else "stretch"

    def stretch_unsafe(self, d, track, at, end):
        """True when Domino's track holds events other than notes (controller, bend, program...) in [at, end) or
        can't be read: a Substitute Paste there would delete them (hunt 2026-11-06: the cursor can land before the
        first changed note, the check looked from that note on)."""
        if track is None:
            return True
        others = dv.track_others(d, track)
        return others is None or bool(((others >= at) & (others < end)).any())

    def sent(self, shapes, ok, why, n, steps=1):
        self.busy, self._own = False, time.monotonic()
        d = self.job
        if dl.alive(d):
            if self.after_send:  # (a key of Domino's pressed meanwhile: Domino gets the keyboard and the key)
                self.pass_waiting_key()
            elif self.drawing():  # (Domino's mouse: Domino keeps the keyboard the paste gave it)
                dl.give_back(d, self.was_front)
        if not ok:  # (they stay on the overlay: Send tries again; tracks added for them stay, empty)
            self.quick = None
            self.say(tr("companion.send_failed_" + why), warn=True)
        else:
            self.remember_safely(shapes, d)
            self.landed.append((shapes, n, (steps, d)))
            self.take_off()
        self.app.after_idle(self.flush)

    # --- shapes remembered inside Domino (PLAN K) ---
    def remember_safely(self, shapes, d):
        """remember(): a failure there never stops the send (the shape just isn't remembered; logged)."""
        try:
            self.remember(shapes, d)
        except Exception:
            import sys
            from files.errors import write_log
            self.sending = None
            write_log(*sys.exc_info(), "(Draw on Domino: remembering a shape)")

    def remember(self, shapes, d):
        """A send landed: a record of the shapes + their notes as Domino holds them now (gates its overlaps cut,
        notes Domino kept only one of left out); other records on those tracks take Spiderweb's own trims."""
        got, self.sending = self.sending, None
        if got is None or not any(s is x for s, x in zip(got[0], shapes)) or got[2] is None and len(got) < 4:
            return
        if not self.remembering():
            return
        rows, first = got[1], got[2]
        if len(got) > 3:  # (send_back: each note's own track)
            track = np.asarray(got[3], np.int64)
        else:
            slots = np.unique(rows[:, 4])
            track = first + np.searchsorted(slots, rows[:, 4])  # (a track per channel used, from the current one down)
        tracks = {int(t): dv.track_notes(d, int(t)) for t in np.unique(track)}
        if any(v is None for v in tracks.values()):
            return
        sent = np.column_stack([track, rows[:, 0], rows[:, 1] - rows[:, 0], rows[:, 2], rows[:, 3]])
        rec = dsh.new_record([copy.deepcopy(s) for s in shapes], dsh.landed(sent, tracks))
        rec["pid"], rec["ppq"], rec["song"] = d.pid, self.app.ppq, self.song
        ids = dv.track_ids(d)
        if ids is not None:
            rec["tptr"] = (d.pid, {t: ids[t] for t in tracks if t < len(ids)})
        for r in self.mine(d):
            on = {int(t) for t in np.unique(r["notes"][:, 0])}
            if on & set(tracks):
                need = {t: tracks[t] if t in tracks else dv.track_notes(d, t) for t in on}
                if all(a is not None for a in need.values()):
                    dsh.trimmed(r, need)
        if len(rec["notes"]):
            self.records.append(rec)
            self.trim_asleep()
        for t, a in tracks.items():  # (its own paste never counts as new notes: a copy)
            self._codes[t] = dsh.fresh_since(None, a)[1]
        self.looked = (dv.undo_depth(d), time.monotonic())

    def mine(self, d):
        """The records of the song Domino d has open (a saved song: whichever Domino has it; an unsaved one: that
        Domino's own; hunt 2026-11-06: tied to the Domino, a restart of it deleted the file beside the song)."""
        if not self.remembering():
            return []
        song = self.song
        return [r for r in self.records if r.get("song") == song and (song or r.get("pid") == d.pid)]

    def remembering(self):
        """Settings → Copying and Domino "Remember shapes inside Domino" (user 2026-11-20, off by default). Off = no records
        made, shown, lifted by Take, read or written (.spiderweb files left as they are); records made while it
        was on stay in memory, unused, until it's on again."""
        return REMEMBER_ON and self.app.domino_remember.get()

    def song_records(self):
        return [r for r in self.records if self.song and r.get("song") == self.song]

    def trim_asleep(self):
        """At most ASLEEP_MOST asleep records a song (taken out, deleted, edited in Domino): the oldest go."""
        for song in {r.get("song") for r in self.records}:
            asleep = [r for r in self.records if r.get("song") == song and not r["alive"]]
            if len(asleep) > ASLEEP_MOST:
                drop = {id(r) for r in asleep[:len(asleep) - ASLEEP_MOST]}
                self.records[:] = [r for r in self.records if id(r) not in drop]

    def watch(self):
        """Each tick: Domino changed (its undo count moved, or a while passed) = the records looked at again; the
        song's file checked now and then (another one opened / saved under a name: its records), saved after
        changes."""
        d = self.overlay.domino
        if d is None or self.busy or self.leaving:
            return
        now = time.monotonic()
        if d.pid != self._pid:  # (another Domino in front, or Domino started again: its song read anew)
            if self._pid is not None:
                self.save_now()
            self._pid, self.song, self._song_at, self._codes, self._seen = d.pid, None, 0.0, {}, None
            self.looked = (None, 0.0)
        if now - self._song_at > LOOK_AGAIN_S:
            self._song_at = now
            path = dv.song_path(d)
            if path is not None and path != self.song:
                self.song_changed(d, path)
        self.keep_saved(now)
        mine = self.mine(d)
        if not mine or dl.mouse_down():
            return self.show_selected(d, [], now)
        depth = dv.undo_depth(d)
        if depth == self.looked[0] and now - self.looked[1] < LOOK_AGAIN_S:
            return self.show_selected(d, mine, now)
        self.looked = (depth, now)
        self.follow_tracks(d, mine)
        ppq = (dv.song_place(d) or (None, None))[1]
        for r in mine:
            dsh.rescale(r, ppq)  # (the song's PPQ changed, or a file made at another one)
        want = sorted({int(t) for r in mine for t in np.unique(r["notes"][:, 0])})
        # (a cheap mark first, like the box watcher: a dense track read whole every look froze Spiderweb half the
        # time; a full read at least every FULL_LOOK_S, for an undo list too full to count)
        mark = (depth, tuple(dv.track_mark(d, t) for t in want))
        if self._seen is not None and None not in mark[1] and mark == self._marked[0] \
                and now - self._marked[1] < FULL_LOOK_S:  # (_seen None: a song / Domino changed: read it all)
            return self.show_selected(d, mine, now)
        self._marked = (mark, now)
        tracks = {t: dv.track_notes(d, t) for t in want}
        tracks = {t: a for t, a in tracks.items() if a is not None}  # (a track gone: its records' notes not found)
        seen = (depth, tuple((t, len(a), int(a[:, 4].sum()), int(a[:, 0].sum()), int(a[:, 2].sum()))
                             for t, a in sorted(tracks.items())))
        if seen == self._seen:  # (nothing changed in those tracks: no search)
            return self.show_selected(d, mine, now, tracks)
        self._seen = seen
        fresh = {}  # (notes new since the last look: pasted / duplicated / dragged; Select All makes none)
        for t, a in tracks.items():
            fresh[t], self._codes[t] = dsh.fresh_since(self._codes.get(t), a)
        events, made = dsh.look(mine, tracks, fresh)
        for r in made:
            r["pid"], r["song"] = d.pid, self.song
        self.records.extend(made)
        self.trim_asleep()
        self.last_events = events
        self._shown_sel = None  # (shown again at once)
        self.show_selected(d, mine + made, now, tracks)

    def follow_tracks(self, d, mine):
        """Tracks added / removed / moved above in Domino: each record's tracks found again by Domino's own track
        objects (same Domino only)."""
        ids = dv.track_ids(d)
        if ids is None:
            return
        where = {p: i for i, p in enumerate(ids)}
        for r in mine:
            got = r.get("tptr")
            if not got or got[0] != d.pid:  # (made in another Domino / read from a file: this one's tracks once
                if r["alive"]:             # it's found here)
                    on = {int(t) for t in np.unique(r["notes"][:, 0])}
                    r["tptr"] = (d.pid, {t: ids[t] for t in on if t < len(ids)})
                continue
            moved = {t: where[p] for t, p in got[1].items() if p in where and where[p] != t}
            if moved and dsh.retrack(r, moved):
                r["tptr"] = (d.pid, {moved.get(t, t): p for t, p in got[1].items()})

    def show_selected(self, d, mine, now, tracks=None):
        """Remembered shapes with a note selected in Domino show their outline on the overlay (user 2026-11-06), where
        Domino has them now. Domino's selection changes nothing else: read every SELECTED_S, or less often when
        reading the tracks takes long (a dense song)."""
        t0 = time.perf_counter()
        own = bool(mine) and tracks is None  # (only its own reads set its pace: handed tracks cost it nothing)
        if own:
            if now - self._sel_at < self._sel_every:
                return
            want = sorted({int(t) for r in mine if r["alive"] for t in np.unique(r["notes"][:, 0])})
            tracks = {t: dv.track_notes(d, t) for t in want}
        self._sel_at = now
        sel = {}
        for t, a in (tracks or {}).items():
            if a is not None and len(a) and a[:, 4].any():
                on = a[a[:, 4] != 0]
                sel[t] = np.sort((on[:, 0] << 8) | (on[:, 2] & 0xFF))
        picked = []
        for r in mine:
            if not r["alive"]:
                continue
            n = r["notes"]
            for t, codes in sel.items():
                part = n[n[:, 0] == t]
                if len(part) and any_in(codes, ((part[:, 1] + r["dt"]) << 8) | ((part[:, 3] + r["dk"]) & 0xFF)):
                    picked.append(r)
                    break
        if own:
            self._sel_every = max(SELECTED_S, 8 * (time.perf_counter() - t0))
        key = tuple((r["id"], r["dt"], r["dk"]) for r in picked)
        if key == self._shown_sel:
            return
        self._shown_sel = key
        ppq = self.app.ppq
        ghosts = []
        for r in picked:
            for one in r["shape"]:
                g = dict(one)
                g["pts"] = [[b + r["dt"] / ppq, p + r["dk"]] for b, p in one["pts"]]
                ghosts.append(g)
        self.roll.ghosts = ghosts
        self.roll.request_redraw()

    def song_changed(self, d, path):
        """Domino's song file is now path ("" = never saved). Its own records (read from beside it when none are
        here); the previous song's go with it only when they're still in Domino's notes (Save As / an unsaved song
        saved under a name), never into another opened file (hunt 2026-11-06)."""
        self.save_now()
        old, self.song = self.song, path
        carried = False
        for r in self.records:  # (sent before the song's name was read: they belong to the song open now)
            if r.get("song") is None and r.get("pid") == d.pid:
                r["song"], carried = path, True
        here = self.mine(d)
        if old is not None and old != path and not here:
            before = [r for r in self.records if r.get("song") == old and (old or r.get("pid") == d.pid)]
            if before and self.still_fit(d, before):
                for r in before:
                    r["song"], r["pid"] = path, d.pid
                carried = True
        if path and not carried and not here and self.remembering():
            for r in dsh.load(path):
                r["pid"], r["song"] = d.pid, path
                self.records.append(r)
        self._saved = () if carried else self.saved_sig()  # (as the file has them; carried ones: not written yet)
        self._pending, self._seen, self._codes = None, None, {}  # (another song: none of its notes counts as new)
        self.looked = (None, 0.0)  # (looked at again at once: found in Domino = alive)

    def still_fit(self, d, records):
        """Some of these records' notes are in Domino's song now (where they were, or moved and selected)."""
        want = sorted({int(t) for r in records for t in np.unique(r["notes"][:, 0])})
        tracks = {t: dv.track_notes(d, t) for t in want}
        tracks = {t: a for t, a in tracks.items() if a is not None}
        test = [dict(r) for r in records]
        dsh.look(test, tracks)
        return any(r["alive"] for r in test)

    def saved_sig(self):
        return tuple((r["id"], r["dt"], r["dk"], len(r["notes"]), int(r["notes"][:, 2].sum()))
                     for r in self.song_records())

    def keep_saved(self, now):
        """The song's records written beside it once they stop changing for a second."""
        if not self.song or not self.remembering():
            return
        sig = self.saved_sig()
        if sig == self._saved:
            self._pending = None
            return
        if self._pending is None or self._pending[0] != sig:
            self._pending = (sig, now)
        elif now - self._pending[1] > 1.0:
            self.save_now()

    def save_now(self, d=None):
        if not self.song or not self.remembering():  # (off: never written, never removed)
            return
        sig = self.saved_sig()
        if sig == self._saved or not sig and not self._saved:  # (never removes a file it didn't fill itself)
            return
        try:
            dsh.save(self.song, self.song_records(), self.app.ppq)
            self._saved, self._pending = sig, None
        except OSError:
            if self._save_failed != self.song:  # (said once a song)
                self._save_failed = self.song
                self.say(tr("companion.shapes_not_saved", name=os.path.basename(self.song)), warn=True)
            self._saved = sig

    def take_off(self, now=False):
        """Shapes now in Domino leave the overlay (one undo step each send) once nothing is held there: a shape
        being changed keeps its place in the list meanwhile."""
        app, r = self.app, self.roll
        if not now and (r.drag or r.draft or r.typing):
            return
        landed, self.landed = self.landed, []
        for shapes, n, steps in landed:
            gone = {i for i, s in enumerate(app.shapes) if any(s is x for x in shapes)}
            if gone:
                keep = [app.shapes[i] for i in sorted(app.sels) if i not in gone]
                main = app.shapes[app.sel] if app.sel is not None and app.sel not in gone else None
                app.push_undo(name=tr("companion.sent_step"))
                for i in sorted(gone, reverse=True):
                    del app.shapes[i]
                at = {id(s): i for i, s in enumerate(app.shapes)}
                if keep:  # (the shape being drawn / changed now stays picked)
                    app.select_many({at[id(s)] for s in keep}, at[id(main)] if main is not None else None)
                else:
                    app.select(None)
                app.shapes_changed()
                self.link(app.undo_stack[-1], steps)
                if self.quick and any(s is x for s in shapes for x in self.quick.get("shapes", ())):
                    self.quick_done()
            self._gen = (app.shapes_gen, time.monotonic())
            out, self._left_out = self._left_out, 0
            if out:
                self.say(trn("companion.sent_n", n, n=n) + "\n" + trn("companion.left_out_n", out, n=out,
                                                                      keys=self.domino_keys()), warn=True)
            else:
                self.say(trn("companion.sent_n", n, n=n))

    def quick_done(self):
        """A flip on Domino's selection is in Domino: its steps (Take, flip, sent) leave Spiderweb's history, it's
        Domino's own (2 Domino steps: its Delete + its Paste) like any change made there."""
        app = self.app
        steps = self.quick["steps"] + app.undo_stack[-1:]  # (+ the step that took it off the overlay)
        self.quick = None
        app.undo_stack[:] = [s for s in app.undo_stack if not any(s is x for x in steps)]
        self.linked = [s for s in self.linked if not any(s is x for x in steps)]
        app.sync_history(force=True)

    # --- Domino's selection out ---
    def take(self, then=None):
        """The bar's Take: Domino's selection copied, deleted there, and on the overlay as a shape at its place.
        then(shape): what's done with that shape next (a flip on Domino's selection)."""
        d = self.overlay.domino
        if d is None or self.busy or not self.match_ppq():
            self.quick = None
            return
        if dl.alive(d) and not dl.roll_shown(d):  # (the track list shown: its selection is another kind of thing)
            self.quick = None
            return self.say(tr("companion.take_no_roll"), warn=True)
        if dl.alive(d) and (dv.track_selected(d, 0) or (0, 0))[1]:
            # (the track list's Select All selects the Conductor's tempos too: Domino's Delete would take them out,
            # and Send never puts tempos back; measured 2026-11-12)
            self.quick = None
            return self.say(tr("companion.take_conductor"), warn=True)
        self.done_drawing()  # (what was drawn here first goes in first)
        # (onion skin on: the tracks it shows + the boxes, read BEFORE Domino's Copy / Delete change the selection;
        # PLAN.md stage D). The flips on Domino's selection never reach onion tracks (user 2026-11-12: like
        # Domino's own flip, only what's selected)
        self._onion_hint = False
        # (Settings → Copying and Domino "Take also takes onion-skinned notes", user 2026-11-20, off by default: off = the
        # current track only, as when Domino's onion skin is off)
        self._onion = self.onion_plan(d) if dl.alive(d) and then is None and self.app.domino_onion.get() else None
        self.busy, self.was_front, self._then, self.job = True, dl.front_window(), then, d
        self._rides = []  # (the copied tracks' other events (CC...): Domino's Delete takes the selected ones out too)
        dl.Copy(self.bar, d, lambda rows, ppq, start: self.safely(self.took, rows, ppq, start),
                passengers=self._rides)

    def took(self, rows, ppq, start, tries=0):
        d = self.job
        if rows is not None and dl.alive(d) and dl.busy(d) and tries < 5:
            # (the user acts in Domino right now: the selection may change before the Delete: copied again once
            # Domino is free, so the Delete takes exactly what was copied, hunt 2026-11-06)
            self._rides = []
            dl.Copy(self.bar, d, lambda r, p, s: self.safely(self.took, r, p, s, tries + 1), passengers=self._rides)
            return
        self.busy, self._own = False, time.monotonic()
        then, self._then = self._then, None
        app, d = self.app, self.job  # (the Domino it was taken from, even if another one is in front now)
        if not dl.alive(d):
            d = None
        if d is not None:
            dl.give_back(d, self.was_front)
        only = rows is None and ppq == "nothing" and d is not None and bool(getattr(self, "_onion", None))
        if only:  # (a box dragged over onion notes only: Domino copied nothing, the onion tracks' notes are still
            # taken; hunt 2026-11-12)
            rows, ppq, start = np.zeros((0, 5), np.int64), app.ppq, 0
        if rows is None or d is None or ppq != app.ppq:
            self.quick = None
            self.app.after_idle(self.flush)
        if rows is None:
            return self.say(tr("companion.take_" + ppq), warn=True)
        if d is None or ppq != app.ppq:
            return self.say(tr("companion.send_failed_domino"), warn=True)
        rides, self._rides = list(self._rides), []
        # (each copied track's own track in Domino: read before the Delete)
        src = {} if only else self.sources(d, rows, rides)
        start = self.copy_start(d, rows, start, src)
        lifted, rows = self.lifted(d, rows, start, src)  # (shapes sent from here, all their notes taken: the shapes)
        # CCs ride along only with the plain notes of their own track; the rest STAY IN DOMINO (user 2026-11-12: a
        # CC-only track, or a track whose notes all came back as remembered shapes): put straight back after the
        # Delete (Domino deletes every selected event; Spiderweb only reads its selection)
        noted = {int(c) for c in np.unique(rows[:, 4])} if len(rows) and src is not None else set()
        keep = [e for e in rides if int(e[1]) in noted]
        left = [e for e in rides if int(e[1]) not in noted]
        if left and (src is None or any(int(e[1]) not in src for e in left)):
            self.quick = None  # (which track they're on isn't known: nothing taken, so nothing is lost)
            self.app.after_idle(self.flush)
            return self.say(tr("companion.take_cc_unread"), warn=True)
        rides = keep
        plan, self._onion = getattr(self, "_onion", None), None
        jobs, unread = self.onion_jobs(d, plan, src) if plan else ([], [])
        if plan and src is None:
            unread = list(plan[0])  # (which track the copy came from isn't known: the onion tracks are left alone)
        if only and not jobs:  # (nothing in the box on any track)
            self.quick = None
            self.app.after_idle(self.flush)
            if unread:
                return self.say(trn("companion.onion_skipped", len(unread),
                                    tracks=", ".join(str(t) for t in unread)), warn=True)
            return self.say(tr("companion.take_nothing"), warn=True)
        cur = (dv.song_tracks(d) or (None,))[0]

        def finish(extra, steps, skipped):
            """The taken shape (+ the onion tracks' notes taken out: extra [(Domino track, rows tick (song), gate,
            key, velocity)]) on the overlay; steps = Domino steps beyond the Delete (onion pastes)."""
            self.busy, self._own = False, time.monotonic()  # (ours just now: Domino in front isn't the user yet)
            taken, srcs = rows, dict(src or {})
            if extra:  # (each onion track = one more colour, remembering its own track: Send puts it back there)
                c = max([int(rows[:, 4].max())] if len(rows) else [-1])
                c = max(c, max(srcs, default=-1)) + 1
                parts = [taken]
                for k, (t, got) in enumerate(extra):
                    one = np.zeros((len(got), taken.shape[1] if len(taken) else 5), np.int64)
                    one[:, :4] = got[:, :4]
                    one[:, 0] -= start
                    one[:, 4] = c + k
                    srcs[c + k] = t
                    parts.append(one)
                taken = np.concatenate([p for p in parts if len(p)]) if any(len(p) for p in parts) else taken
            new = []
            for r in lifted:
                for one in r["shape"]:
                    one = copy.deepcopy(one)
                    one["pts"] = [[b + r["dt"] / ppq, p + r["dk"]] for b, p in one["pts"]]
                    one[MARK] = 1
                    one.pop("cc", None)  # (its CCs stay in Domino: never taken, or put straight back; user 2026-11-12)
                    new.append(one)
            if len(taken):
                first = int(taken[:, 0].min())
                taken = taken.copy()
                taken[:, 0] -= first
                made = notes_shape(taken, ppq, tr("companion.taken_name"))
                tracks = np.unique(taken[:, 4])
                made["cols"] = (tracks - tracks.min()).tolist()
                several = bool(srcs) and len(srcs) > 1
                follow = several or bool(extra)  # (an onion track is never the current one: back to its own)
                back = follow or bool(srcs) and bool(rides)
                if back and rides:  # (the copied tracks' CCs ride along, back into their tracks with Send)
                    made["cc"] = pack_cc([(t - first, k, tag, body) for t, k, tag, body in rides])
                sh = clean_shape({**SHAPE_DEFAULTS, **app.defaults, **made})
                sh[MARK] = 1
                if back:
                    # (Send puts each colour back into the track it came from, followed by Domino's track object if
                    # it moves; one track: the current one at Send, as before, user 2026-11-12)
                    ids = dv.track_ids(d) or []
                    sh[BACK] = [d.pid, [[int(c), int(t), int(ids[t]) if follow and 0 < t < len(ids) else 0]
                                        for c, t in sorted(srcs.items())]]
                sh["pts"] = [[b + (start + first) / ppq, p] for b, p in sh["pts"]]
                new.append(sh)
            if not new:  # (a box over onion notes only, every onion track left as it was: nothing taken)
                if dl.alive(d):
                    dl.give_back(d, self.was_front)
                self.quick = None
                self.say(trn("companion.onion_skipped", len(skipped), tracks=", ".join(str(t) for t in skipped))
                         if skipped else tr("companion.take_nothing"), warn=True)
                return self.app.after_idle(self.flush)
            app.roll.cancel_draft()
            app.add_copies(new, 0, tr("companion.take_step"))
            self.link(app.undo_stack[-1], ((0 if only else 1) + steps, d))
            if dl.alive(d):
                # (a Take: the keyboard to Spiderweb's layer, so one Ctrl+Z gives the whole Take back, every track,
                # until the user clicks into Domino; user 2026-11-12. A flip on Domino's selection: back as it was)
                if then is None and not left:
                    self.keys_here(d)
                else:
                    dl.give_back(d, self.was_front)
            for r in lifted:  # (out of Domino: asleep; any undo putting the notes back wakes them, hunt 2026-11-06)
                r["alive"] = False
            self._gen = (app.shapes_gen, time.monotonic())
            n = len(taken)
            if lifted:
                shapes = trn("companion.n_shapes", len(lifted), n=len(lifted))
                self.say(tr("companion.took_shapes", shapes=shapes, notes=trn("n.notes", n, n=n)) if n
                         else tr("companion.took_shapes_only", shapes=shapes))
            elif extra:
                many = len(extra) + (0 if only else 1)
                self.say(tr("companion.took_onion", notes=trn("n.notes", n, n=n),
                            tracks=trn("n.tracks", many, n=many)))
            else:
                self.say(trn("companion.took_n", n, n=n))
            if skipped:  # (an onion track left as it was: said, its notes stay in Domino)
                self.say(trn("companion.onion_skipped", len(skipped), tracks=", ".join(str(t) for t in skipped)),
                         warn=True)
            if getattr(self, "_onion_cc", False):
                self._onion_cc = False
                self.say(tr("companion.cc_not_back"), warn=True)
            if getattr(self, "_onion_hint", False):  # (onion skin on, no box dragged: its tracks left alone)
                self._onion_hint = False
                self.say(tr("companion.onion_drag_box"))
            if left:  # (CCs staying in Domino: back in their own tracks, at their own ticks; part of the Take's undo)
                by = {}
                for t, c, tag, body in sorted(left, key=lambda e: e[0]):
                    by.setdefault(src[int(c)], []).append((start + int(t), tag, body))
                now = dv.song_tracks(d)
                self.busy, self._keys_after = True, then is None
                self.put_back(d, sorted(by.items()), app.undo_stack[-1], now[0] if now is not None else None)
            if then:
                then(app.shapes[len(app.shapes) - len(new):])
            self.app.after_idle(self.flush)
        if not only:  # (nothing selected on the current track: nothing for Domino's Delete)
            dl.command(d, dl.DELETE)
        if jobs:  # (the onion tracks' notes in the boxes taken out one track at a time, then the shape: stage D)
            self.busy = True
            return self.onion_step(d, jobs, 0, cur, [], 0, list(unread), finish)
        return finish([], 0, unread)

    # --- onion skin: the tracks Domino shows behind, their notes in the boxes taken too (PLAN.md stage D) ---
    def onion_plan(self, d):
        """(tracks onion skin shows behind the current one, the dragged boxes) for a Take, or None (off / nothing).
        Only boxes DRAGGED in Domino reach onion tracks (user 2026-11-12): notes picked by clicks / Select All =
        the current track's alone, said (_onion_hint)."""
        try:
            tracks = dv.onion_tracks(d) or []
            if not tracks:
                return None
            boxes, how = self.take_boxes(d)
        except Exception:  # (an unreadable Domino: the Take as before)
            self.log_once("_onion_log", "(Draw on Domino: onion skin)")
            return None
        if boxes and how != "drawn":
            self._onion_hint = True
            return None
        return (tracks, boxes) if boxes else None

    @staticmethod
    def onion_jobs(d, plan, src):
        """[(Domino track, its notes in the boxes: rows tick (song), gate, key, velocity)] for the onion tracks the
        copy didn't already take (a selected track's notes came with Domino's Copy), + the tracks unreadable."""
        tracks, boxes = plan
        done = set((src or {}).values())
        jobs, unread = [], []
        if src is None:
            return jobs, unread
        for t in tracks:
            if t in done:
                continue
            notes = dv.track_notes(d, t)
            if notes is None:
                unread.append(t)
                continue
            hit = dbx.inside(notes, boxes, ordered=True)
            if hit.any():
                jobs.append((t, notes[hit][:, :4].astype(np.int64)))
        return jobs, unread

    def onion_step(self, d, jobs, i, back, took, steps, skipped, finish):
        """One onion track: its box notes out of Domino (onion_out), then the next; at the end the current track
        back and finish(took, steps, skipped). A track that can't be done = left as it was (skipped, said)."""
        if i == len(jobs) or not dl.alive(d):
            skipped += [t for t, _ in jobs[i:]]
            if dl.alive(d) and back is not None:
                dl.switch_track(d, back)
            return finish(took, steps, skipped)
        track, rows = jobs[i]

        def next_one(ok, n=None, cc_lost=False):
            """ok = the notes are out of Domino; n = Domino steps made (counted for the Take's undo even when the
            track failed half way); cc_lost = its CC couldn't be put back (said)."""
            n = (1 if ok else 0) if n is None else n
            if ok:
                took.append((track, rows))
            else:
                skipped.append(track)
            if cc_lost:
                self._onion_cc = True
            self.safely(self.onion_step, d, jobs, i + 1, back, took, steps + n, skipped, finish)
        try:
            self.onion_out(d, track, rows, next_one)
        except Exception:
            self.log_once("_onion_log", "(Draw on Domino: onion skin)")
            next_one(False)

    def onion_out(self, d, track, taken, done):
        """Track's notes taken (rows tick, gate, key, velocity) out of Domino: on that track, the stretch from them
        on replaced by what's left in it (Substitute Paste, one Domino step), its CC put back as they were (read with
        a Domino copy of the track); nothing left in the stretch = it reaches on to the next event (Domino refuses an
        empty paste), back to the one before, or Select All + Delete when the track holds nothing else.
        done(ok, Domino steps)."""
        if not dl.switch_track(d, track):
            return done(False)
        notes, others = dv.track_notes(d, track), dv.track_others(d, track)
        if notes is None or others is None:
            return done(False)
        code = lambda a: a[:, 0].astype(np.int64) * 256 + a[:, 2]  # noqa: E731  (tick + key: keys 0..255)
        gone = np.isin(code(notes), code(taken))
        if int(gone.sum()) < len(taken):  # (changed meanwhile: left alone)
            return done(False)
        kept, a = notes[~gone], int(taken[:, 0].min())
        b = int(taken[:, 0].max()) + 1
        # (reached to NOTES only: a track's last event is Domino's own end of the track (at its last note's end), never
        # in a Domino copy; a stretch ending on a note's start + 1 never holds it; live 2026-11-12)
        ticks = kept[:, 0]
        nxt, prv = ticks[ticks >= b], ticks[ticks < a]
        later = [int(nxt.min())] if len(nxt) else []  # (only the nearest ones are used)
        before = [int(prv.max())] if len(prv) else []
        if not len(kept):  # (no note stays on the track: Select All + Delete, its CC put back as they were)
            return self.onion_empty(d, track, done)
        at = dl.put_cursor(d, a)
        if at is None:
            return done(False)

        def stuff(lo, hi):
            k = kept[(kept[:, 0] >= lo) & (kept[:, 0] < hi)]
            return k, int(((others >= lo) & (others < hi)).sum())
        k, cc = stuff(at, b)
        if not len(k) and not cc:
            if later:  # (reaches on to the next note, pasted back as it was)
                b = later[0] + 1
            else:  # (back to the note before)
                at = dl.put_cursor(d, before[-1])
                if at is None:
                    return done(False)
            k, cc = stuff(at, b)
        if not cc:
            return self.onion_paste(d, k, at, b, [], done, track)
        there = []  # (the stretch's CC: only a Domino copy carries them, byte for byte)

        def copied(got, ppq, _start):
            if got is None or ppq != self.app.ppq or not dl.alive(d):
                return done(False)
            rides = sorted(((int(t), 0, 0, 0, (tag, body)) for t, _c, tag, body in there if at <= t < b),
                           key=lambda e: e[0])
            if len(rides) != cc:  # (not every event in the stretch came with the copy: left alone)
                return done(False)
            now = dl.put_cursor(d, at)
            if now != at:
                return done(False)
            self.onion_paste(d, k, at, b, rides, done, track)

        def guarded(got, ppq, start):  # (a failure here leaves the track alone; the Take still ends with its shape)
            try:
                copied(got, ppq, start)
            except Exception:
                self.log_once("_onion_log", "(Draw on Domino: onion skin)")
                done(False)
        dl.Copy(self.bar, d, guarded, whole=True, passengers=there)

    def onion_empty(self, d, track, done):
        """Every note of the track was taken: Select All + Delete (one Domino step), then its CC (a whole-track
        Domino copy read them first, byte for byte) pasted back at their own ticks (one more). done(ok, steps)."""
        there = []

        def copied(got, ppq, _start):
            if got is None or ppq != self.app.ppq or not dl.alive(d):
                return done(False)
            dl.command(d, dl.SELECT_ALL)
            dl.command(d, dl.DELETE)
            left = dv.track_notes(d, track)
            if left is None or len(left):
                return done(False, 1)  # (one step made: counted for the Take's undo)
            if not there:
                return done(True, 1)
            events = sorted(((int(t), tag, body) for t, _c, tag, body in there), key=lambda e: e[0])
            at = dl.put_cursor(d, events[0][0])
            if at is None:
                return done(True, 1, True)  # (the notes are out; the CC not back: said, Ctrl+Z gives it back)
            raw = events_clip(self.app.ppq, events, at, events[-1][0] - at + 1)
            dl.Paste(self.bar, d, raw, lambda ok, why: done(True, 2 if ok else 1, not ok), where=(track, at))

        def guarded(got, ppq, start):
            try:
                copied(got, ppq, start)
            except Exception:
                self.log_once("_onion_log", "(Draw on Domino: onion skin)")
                done(False)
        dl.Copy(self.bar, d, guarded, whole=True, passengers=there)

    def onion_paste(self, d, kept, at, end, rides, done, track=None):
        """Substitute Paste of kept (rows tick, gate, key, velocity) + rides over [at, end) on the current track
        (track: checked right before it goes; Domino moved meanwhile = that track left as it was)."""
        rows = np.zeros((len(kept), 6), np.int64)
        if len(kept):
            rows[:, 0] = kept[:, 0]
            rows[:, 1] = kept[:, 0] + kept[:, 1]
            rows[:, 2], rows[:, 3] = kept[:, 2], kept[:, 3]
        rows, _ = cut_gates(rows)
        ppq = self.app.ppq
        if len(rows):
            raw = clip_data(rows, ppq, int(self.app.beats * ppq), "note", span=(at, end - at), own=(),
                            cc={0: list(rides)} if rides else None)
        else:  # (only CC left in the stretch: a copy of one track holding just them)
            raw = events_clip(ppq, [(t, e[0], e[1]) for t, _a, _b, _c, e in rides], at, end - at)
        dl.Paste(self.bar, d, raw, lambda ok, why: done(ok), cmd=dl.SWAP_PASTE,
                 where=(track, at) if track is not None else None)

    def put_back(self, d, jobs, step, back, i=0):
        """Take's CCs that stay in Domino (took): jobs = [(track, [(tick, tag, body)])] pasted back one track at a
        time (a Domino copy of one track holding only those events), each paste one more Domino step of the Take's
        linked step; then the current track back. One failing = said (they're in Spiderweb's Take undo: Ctrl+Z)."""
        if i == len(jobs) or not dl.alive(d):
            if dl.alive(d):
                if back is not None:
                    dl.switch_track(d, back)
                if getattr(self, "_keys_after", False):  # (a Take: the keyboard to Spiderweb's layer, see took)
                    self._keys_after = False
                    self.keys_here(d)
                else:
                    dl.give_back(d, self.was_front)
            self.busy = False
            self.app.after_idle(self.flush)
            return None
        track, events = jobs[i]
        at = dl.put_cursor(d, events[0][0]) if dl.switch_track(d, track) else None
        if at is None:
            self.say(tr("companion.cc_not_back"), warn=True)
            return self.put_back(d, jobs, step, back, len(jobs))
        raw = events_clip(self.app.ppq, events, at, events[-1][0] - at + 1)

        def done(ok, why):
            if ok:
                n, dd = self.domino_steps.get(id(step), (1, d))
                self.domino_steps[id(step)] = (n + 1, dd)
                return self.safely(self.put_back, d, jobs, step, back, i + 1)
            self.say(tr("companion.cc_not_back"), warn=True)
            self.safely(self.put_back, d, jobs, step, back, len(jobs))
        dl.Paste(self.bar, d, raw, done, where=(track, at))
        return None

    @staticmethod
    def sources(d, rows, rides):
        """Each copied track's own track in Domino ({copied track: Domino track}), read before Take's Delete: the
        tracks holding selected notes, in order, paired with the copied tracks holding notes, each pair's note
        count the same (Domino copies every selected note, from whichever tracks: its piano roll keeps a selection
        made on another track, the track list selects many). A copied track with only other events (CC...): at the
        same distance as the others when they all agree. None = unreadable / not adding up (Send as before)."""
        got = dv.song_tracks(d)
        if got is None or not len(rows):
            return None
        copied, counts = np.unique(rows[:, 4], return_counts=True)
        # (Domino copies every track holding selected notes: once that many are found, the rest hold none. One
        # track copied = the current one first; hunt 2026-11-12: every Take read the whole song)
        order = list(range(1, len(got[1])))
        if len(copied) == 1 and 0 < got[0] < len(got[1]):
            order.remove(got[0])
            order.insert(0, got[0])
        picked = []
        for t in order:
            s = dv.track_selected(d, t)
            if s is None:
                return None
            if s[0]:
                picked.append((t, s[0]))
                if len(picked) == len(copied):
                    break
        picked.sort()
        if len(copied) != len(picked) or any(int(n) != m for n, (_, m) in zip(counts, picked)):
            return None
        out = {int(c): t for c, (t, _) in zip(copied, picked)}
        shift = {t - c for c, t in out.items()}
        for c in {int(k) for _, k, _, _ in rides} - set(out):
            if len(shift) == 1 and 0 < c + next(iter(shift)) < len(got[1]):
                out[c] = c + next(iter(shift))
        return out

    @staticmethod
    def copy_start(d, rows, start, src=None):
        """Where Domino's copy of its selection really starts: read from its memory (the first selected note of the
        copied track), since its cursor is that place only after a box selection (Select All / clicked notes copy
        from elsewhere: Take put them in the wrong place). Unreadable = the cursor, as before. src: sources()."""
        first = int(rows[:, 4].min()) if len(rows) else 0
        mine = rows[rows[:, 4] == first] if len(rows) else rows
        now = dv.song_tracks(d)
        track = src.get(first) if src else now[0] if now is not None and first == 0 else None
        got = dv.track_notes(d, track) if track is not None and len(mine) else None
        if got is None:
            return start
        sel = got[got[:, 4] != 0]
        return int(sel[:, 0].min()) - int(mine[:, 0].min()) if len(sel) else start

    def lifted(self, d, rows, start, src=None):
        """Remembered shapes alive in Domino whose notes were ALL taken (rows = Domino's copied selection: tick from
        start, gate, key, velocity, copied track: its Domino track from src (sources()), else from the current one
        down) -> (those records, the rows left)."""
        now = dv.song_tracks(d)
        mine = [r for r in self.mine(d) if r["alive"]]
        if not mine or now is None or not len(rows):
            return [], rows
        cur = now[0]
        taken = {}
        for i, (t, g, k, v, c) in enumerate(rows[:, :5].tolist()):
            taken.setdefault((src[c] if src and c in src else cur + c, start + t, g, k, v), []).append(i)
        out, used = [], set()
        for r in mine:
            picks, picked = [], set()  # (a set to look in: a list grew the lift with the square of its notes)
            for a, b, c, e, f in r["notes"].tolist():
                free = next((i for i in taken.get((a, b + r["dt"], c, e + r["dk"], f), ())
                             if i not in used and i not in picked), None)
                if free is None:
                    break
                picks.append(free)
                picked.add(free)
            else:
                out.append(r)
                used.update(picks)
        return out, rows[[i for i in range(len(rows)) if i not in used]]

    def bake(self):
        """The bar's Bake: remembered shapes with a note selected in Domino (where it is now, or where an asleep
        one last was) become plain notes for good."""
        d = self.overlay.domino
        if d is None or self.busy:
            return
        mine = self.mine(d)
        tracks = {t: dv.track_notes(d, t) for t in sorted({int(t) for r in mine for t in np.unique(r["notes"][:, 0])})}
        sel = {}
        for t, a in tracks.items():
            if a is not None and len(a) and a[:, 4].any():
                on = a[a[:, 4] != 0]
                sel[t] = np.sort((on[:, 0] << 8) | (on[:, 2] & 0xFF))
        gone = []
        for r in mine:
            n = r["notes"]
            for t, codes in sel.items():
                part = n[n[:, 0] == t]
                if len(part) and any_in(codes, ((part[:, 1] + r["dt"]) << 8) | ((part[:, 3] + r["dk"]) & 0xFF)):
                    gone.append(r)
                    break
        if not gone:
            return self.say(tr("companion.bake_nothing"), warn=True)
        self.records[:] = [r for r in self.records if not any(r is x for x in gone)]
        self._seen = None
        self.say(trn("companion.baked_n", len(gone), n=len(gone)))

    # --- the flips: on shapes picked here, else on Domino's selection ---
    def flip(self, sideways):
        """↔ / ↕: shapes picked on the overlay = flipped there; none = Domino's selection flipped in one click
        (user 2026-11-06): Take + flip + Send, Domino's own undo for it (2 steps: its Delete + its Paste)."""
        app = self.app
        if app.sels:
            return app.flip(sideways)
        if self.busy or self.overlay.domino is None:
            return
        self.quick = {"steps": [], "shapes": []}

        def flipped(made):  # (the shapes Take made: shapes sent from here come back as themselves, plain notes as one)
            if self.quick is None:
                return
            self.quick["shapes"] = made
            self.quick["steps"].append(app.undo_stack[-1])  # (the Take)
            n = len(app.shapes)
            app.select_many(range(n - len(made), n), n - 1)
            app.flip(sideways)  # (flipped together, like Domino's own flip of a selection)
            self.quick["steps"].append(app.undo_stack[-1])  # (the flip)
            self.queue(list(made))
        self.take(then=flipped)

    # --- undo: steps that changed Domino too ---
    def link(self, step, steps=1):
        """step changed Domino too: steps = (how many of Domino's own undo steps it made there (tracks added + the
        paste; 0 = nothing pasted), which Domino: undone there even when another one is in front, hunt 11-06)."""
        if not isinstance(steps, tuple):
            steps = (steps, self.job or self.overlay.domino)
        self.linked.append(step)
        self.domino_steps[id(step)] = steps

    def nothing_to_redo(self):
        """Redo with every step made here redone already: nothing to redo ANYWHERE (Domino's redo list = ours while
        linked; Domino changed by the user = unlinked, our steps gone): Ctrl+Y / Redo does nothing (user's log
        2026-11-22: a held Ctrl+Y went past the end into Domino, which kept the keyboard; the next Ctrl+Z were
        Domino's own, the waiting line stayed)."""
        app = self.app
        return not app.redo_stack and any(id(s) not in self.before for s in app.undo_stack)

    def undo_step(self, redo):
        """history.undo_roll: the next step changed Domino too (sent / taken) = undone / redone in Domino as well.
        True when done here."""
        app, d = self.app, self.overlay.domino
        stack = app.redo_stack if redo else app.undo_stack
        if redo and self.nothing_to_redo():
            return True
        if not stack or id(stack[-1]) in self.before:  # (nothing of ours: the project's hidden shapes never change
            # out of sight, user 2026-11-06; Domino's own Undo / Redo instead, the bar's buttons work like its keys)
            if d is not None and not self.busy and dl.alive(d) and not dl.busy(d):
                dl.command(d, dl.REDO if redo else dl.UNDO)
                self._own = time.monotonic()
            return True
        if not any(stack[-1] is s for s in self.linked):
            return False
        if self.busy:
            return True  # (a send / Take going on: nothing undone on one side only)
        old = stack[-1]
        steps, d = self.domino_steps.get(id(old), (1, d))  # (the Domino that step changed, hunt 2026-11-06)
        gone = not dl.alive(d)
        if not gone and steps and dl.busy(d):  # (a window / menu of Domino's open: never sent into it mid-action)
            self.say(tr("companion.undo_busy"), warn=True)
            return True
        app.redo() if redo else app.undo()
        new = (app.undo_stack if redo else app.redo_stack)[-1:]
        if not new or old is new[0]:
            return True
        self.domino_steps.pop(id(old), None)
        if gone:  # (Domino closed / crashed: the shape comes back here, Domino untouched; no longer linked)
            self.linked = [s for s in self.linked if s is not old]
            self.say(tr("companion.undo_gone"), warn=True)
            self._gen = (app.shapes_gen, time.monotonic())
            return True
        was = dl.front_window()
        now = dv.song_tracks(d) if steps > 1 else None
        for _ in range(steps):
            dl.command(d, dl.REDO if redo else dl.UNDO)
        if now is not None:  # (undoing added tracks moves Domino's current track: back to the one it was)
            dl.switch_track(d, now[0])
        dl.give_back(d, was)
        self._own = time.monotonic()
        self.linked = [s for s in self.linked if s is not old] + new
        self.domino_steps[id(new[0])] = (steps, d)
        self.pending = []  # (a shape given back stays on the overlay until Send)
        self._gen = (app.shapes_gen, time.monotonic())
        return True

    def check_unlink(self, d):
        """Each tick: the user CHANGED Domino's song (an edit, its own Undo) = unlink. Domino merely in front is not
        enough (user 2026-11-22: a middle-drag pan, our own paste's ruler click and a Ctrl+Z passed on to Domino all
        unlinked, leaving a line on the overlay Ctrl+Z couldn't take off). The song is read while it's ours (Spiderweb
        in front, a send / Take going on, just after our own Undo / Redo there) and compared once Domino is in front;
        unreadable song = the old rule (in front = unlinked). Read ONCE after each action of ours, then every
        LOOK_SONG_S while Domino is in front (a few ms at a million notes; ticks are 16 ms)."""
        if not self.linked:
            self._song_seen = None
            return
        now = time.monotonic()
        if self.busy:  # (our ruler click gave Domino the keyboard: not the user)
            self._own = now
        if self.busy or now - self._own <= 0.6:
            self._song_seen = "stale"  # (read again once our action is over)
            return
        if self._song_seen in (None, "stale"):
            self._song_seen, self._song_look = dv.song_mark(d) or "unreadable", now
        if not dl.in_front(d):
            return
        if self._song_seen == "unreadable":
            return self.unlink()
        if now - self._song_look < self._song_every:
            return
        self._song_look = now
        mark = dv.song_mark(d)
        # (paced by what a read costs, like the outline check: ~40 ms at 10 M notes was 40 % of the time at 0.1 s)
        self._song_every = max(self.LOOK_SONG_S, 8 * (time.monotonic() - now))
        if mark is None or mark != self._song_seen:
            self.unlink()

    LOOK_SONG_S = 0.1
    _song_look = 0.0
    _song_every = LOOK_SONG_S

    def unlink(self):
        """Domino was used: its own Ctrl+Z takes over. The steps that changed Domino leave Spiderweb's history (undoing
        them here would change the shapes without Domino)."""
        app = self.app
        # the steps made here up to the last one that changed Domino go too (hunt 2026-11-06): their shapes are in
        # Domino now, so undoing them changed nothing (a Ctrl+Z eaten) or brought a sent shape back to be sent twice
        last = max((i for i, s in enumerate(app.undo_stack) if any(s is x for x in self.linked)), default=-1)
        app.undo_stack[:] = [s for i, s in enumerate(app.undo_stack)
                             if id(s) in self.before or i > last and not any(s is x for x in self.linked)]
        if self.linked:  # (redoing past a step Domino now owns: nothing to redo here)
            app.redo_stack[:] = [s for s in app.redo_stack if id(s) in self.before]
        self.linked = []
        app.sync_history(force=True)

    def drop_own_steps(self):
        """Back to the main window: every step made here leaves the history (their shapes are in Domino, its own
        undo has them; one undone in the main window brought a sent shape back to be sent twice, hunt 2026-11-06)."""
        app = self.app
        for stack in (app.undo_stack, app.redo_stack):
            stack[:] = [s for s in stack if id(s) in self.before]
        self.linked = []
        app.sync_history(force=True)

    def say(self, text, warn=False):
        """A short line on the bar (the main window's status line is hidden)."""
        try:
            self.said.configure(text=text, foreground=look.WARN if warn else look.HINT, wraplength=self.note_room())
            if not self.said.winfo_manager():
                self.said.pack(anchor="w")
            self.sync_notes()
            if self._said:
                self.bar.after_cancel(self._said)
            self._said = self.bar.after(SAID_MS, self.unsay)
        except tk.TclError:
            pass

    def note_room(self):
        """How wide a message may be: no wider than the buttons (a long one wraps, the bar keeps its width)."""
        return max(120, self.row.winfo_reqwidth() - 12)

    def unsay(self):
        self._said = None
        try:
            self.said.pack_forget()
            self.sync_notes()
        except tk.TclError:
            pass

    def on_state(self, reason):
        d = self.overlay.domino if hasattr(self, "overlay") else None
        if reason is None and d is not None and d.forced:  # ("Try anyway": said in red as long as it's followed)
            self.status.configure(text=tr("companion.state_forced"), foreground=look.ERROR,
                                  wraplength=self.note_room())
            if not self.status.winfo_manager():
                self.status.pack(anchor="w", before=self.said if self.said.winfo_manager() else None)
            self.sync_notes()
            self.show_bar()
        elif reason is None:
            self.status.configure(text="")
            self.status.pack_forget()
            self.sync_notes()
            self.show_bar()
        elif reason == "hidden" and self.overlay.domino is not None:
            self.bar.withdraw()  # (Domino minimised: the bar goes with it)
        else:
            self.status.configure(text=tr("companion.state_" + reason.replace(" ", "_")), wraplength=self.note_room(),
                                  foreground=look.WARN)
            if not self.status.winfo_manager():
                self.status.pack(anchor="w", before=self.said if self.said.winfo_manager() else None)
            self.sync_notes()
            self.show_bar()
            if reason == "unknown build":  # (a Domino in front that turned out not to add up: "Try anyway" offered
                self.app.after_idle(self.offer_force)  # once for it, hunt 2026-11-06)

    def offer_force(self):
        if self.app.companion is not self:
            return
        odd = [d.key for d in dv.find_all() if dv.can_force(d)]
        skip = set(self._offered)
        self._offered.update(odd)
        if unknown_build(self.app, parent=self.bar, skip=skip | {None}):
            self.overlay._found_at = -dov.FIND_MS  # (looked at again at once)

    # --- back to the main window ---
    def stop(self, now=False):
        """The bar's Spiderweb: going back = done with what's drawn here (hunt 2026-11-06, A): every shape waiting
        goes into Domino first and a paste going on finishes, then the main window comes back. now: at once (a
        send that can't go: the shapes become shapes of the project)."""
        if self.leaving and not now:
            return
        self.roll.cancel_draft()
        self.roll.end_typing()
        d = self.overlay.domino
        waiting = self.alive(self.marked()) if d is not None and dl.alive(d) else []
        if now or not (waiting or self.busy or self.ready):
            return self.finish_stop()
        self.leaving = True
        self.pending = []
        self.queue(waiting)
        self.say(tr("companion.leaving"))
        self.bar.after(30, self.leave_when_done)
        return None

    def leave_when_done(self, since=None):
        """Back once nothing goes into Domino any more (a failed send leaves its shapes as the project's)."""
        since = since or time.monotonic()
        # (past a paste's own 120 s give-up: leaving earlier lost its answer, so a paste Domino finished later left
        # the shape in Domino AND the project; audit 2026-12-07)
        if (self.busy or self.ready) and time.monotonic() - since < LEAVE_WAIT_S:
            self.bar.after(40, lambda: self.leave_when_done(since))
            return
        self.finish_stop()

    def finish_stop(self):
        app = self.app
        try:  # (the song's remembered shapes written beside it before leaving)
            self.save_now()
        except Exception:  # (disk errors are said inside save_now; anything else = a bug: logged, leaving goes on)
            import sys
            from files import errors
            errors.report(*sys.exc_info(), "(saving remembered shapes on leaving Draw on Domino)")
        try:
            app.tool.trace_remove("write", self._trace)
        except tk.TclError:
            pass
        self.roll.cancel_draft()
        self.roll.end_typing()
        if self._said:
            self.bar.after_cancel(self._said)
        self.take_off(now=True)  # (in Domino already: never left behind as shapes of the project)
        # (the project's own shapes made no notes while this was on: App.notes_shapes; made again below)
        hidden = any(not sh.get(MARK) for sh in app.shapes)
        for sh in app.shapes:  # (not sent: normal shapes of the project now)
            sh.pop(MARK, None)
            sh.pop(WAIT, None)
        self.drop_own_steps()  # (Domino's own Ctrl+Z for what went into it)
        for w in self.adopted:  # (back to the main window they belong to)
            try:
                w.transient(app)
            except tk.TclError:
                pass
        for name in ("stir_window", "sustain_window"):  # (theirs belonged to the bar: closed, hunt 2026-11-06)
            w = getattr(app, name, None)
            if w:
                try:
                    w.close()
                except tk.TclError:
                    setattr(app, name, None)
        app.unbind_class(KEY_TAG, "<KeyPress>")
        self.box_watch.stop()
        app.roll = self.main_roll
        app.companion = None
        app.companion_tops = ()
        app.track_view()  # (the project's shapes shown again)
        remade = False
        if self.old_ppq is not None and app.pvar["ppq"].get() != self.old_ppq:  # (the project's own PPQ back)
            app.pvar["ppq"].set(self.old_ppq)
            app.on_project_change(True, ppq_done=True)
            remade = True
        if self.old_keys is not None and app.keys_var.get() != self.old_keys:  # (and its keys)
            app.keys_var.set(self.old_keys)
            app.on_project_change()
            remade = True
        if hidden and not remade:
            app.shapes_changed(now=True)
        self.picker.close()
        self.overlay.stop()
        self.put_settings_back()  # (the shape settings box back in the side panel, before the main window shows)
        try:
            self.bar.destroy()
        except tk.TclError:
            pass
        app.deiconify()
        self.main_roll.request_redraw()
        self.main_roll.focus_set()
        app.schedule_autosave()  # (none while this was on: it would have kept Domino's PPQ as the project's)


def send_wheel(hwnd, delta, state, x, y):
    """The wheel turned over Domino's piano roll at screen x, y (Shift / Ctrl as held)."""
    if not system.WINDOWS:
        return
    import ctypes
    keys = (0x4 if state & 0x1 else 0) | (0x8 if state & 0x4 else 0)  # MK_SHIFT, MK_CONTROL
    w = ((delta & 0xFFFF) << 16) | keys
    lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), 0x020A, ctypes.c_size_t(w), ctypes.c_ssize_t(lp))
