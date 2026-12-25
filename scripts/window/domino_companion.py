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
from window.domino_bar import DominoBar, bar_tools
from window.domino_settings import DominoSettings

NOT_DRAWING = ("select", "slice", "lasso")
LEFT_OUT = ("hz", "picture")  # tools that open their own windows: from the main window only
DOMINO_KEYS = 128
# shortcut: off whatever its tick says; its tick (Settings) and Bake hidden too (user 2026-12-07: outlines unreliable);
# tests turn it on; back on once reliable
REMEMBER_ON = False
MARK = "domino_send"  # shape key: drawn or taken here, goes into Domino on Send; dropped when this ends
WAIT = "domino_wait"  # shape key: the waiting shape's number, found again after undo made a copy
# shape key: [Domino pid, [[copied track, Domino track, its track object (0 = the current one at Send)], ...]]; Send
# puts each back in its track (user 2026-11-12)
BACK = "domino_back"
REST_S = 0.25  # seconds without a change (no drag or typing) before Domino's song PPQ is checked
SAID_MS = 4000
SELECTED_S = 0.25  # seconds between reads of Domino's selection, for the outlines of remembered shapes
ASLEEP_MOST = 300  # records kept per song (taken out, deleted or edited in Domino); the oldest go first
LOOK_AGAIN_S = 1.5  # seconds between looks at the remembered shapes, even when Domino's undo count stays
FULL_LOOK_S = 15.0  # seconds: the remembered shapes' tracks are read whole at least this often while their marks stay
# the same
QUANT_KEEP_S = 0.2  # seconds between reads of Domino's quantize box while drawing
QUANT_BUSY_S = 1.0  # the same, kept this long after a read had to wait for a busy Domino
LEAVE_WAIT_S = 180.0  # seconds to wait for sends going on when leaving (longer than Paste's 120 s)
KEY_TAG = "DominoCompanionKeys"
ALONE_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Num_Lock",
              "Win_L", "Win_R", "App", "Super_L", "Super_R"}  # modifier keys: pressed on their own, nothing to pass on
CTRL, ALT = 0x4, 0x20000  # Tk's modifier bits (Windows)


def start(app):
    """"Draw on Domino" button: follow the front-most Domino, starting one if none runs"""
    if app.companion is not None:
        return app.companion.show_bar()
    if not dov.available():
        return messagebox.showinfo(tr("companion.title"), tr("companion.not_windows"), parent=app)
    if getattr(app, "loaded", None) is not None:
        return messagebox.showinfo(tr("companion.title"), tr("companion.no_loaded"), parent=app)
    d, why = dov.front_domino()
    if d is not None and d.build is not None and not d.build.p_slot:  # spots not found yet: look again now
        dv.settle(d)  # so a version that doesn't add up is reported at the button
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
    """Experimental warning (user 2026-11-06): shown at every start until "Don't show this again" is ticked; True = go
    on."""
    if settings.get("domino", "experimental_ok") == "yes":
        return True
    from window.big_ask import dialog
    go, skip = dialog(app, tr("companion.experimental_title"), tr("companion.experimental"), False,
                      tick=tr("companion.experimental_tick"))
    if go and skip:
        settings.put("domino", "experimental_ok", "yes")
    return go


def unknown_build(app, parent=None, skip=()):
    """Say a Domino version can't be read, offering "Try anyway" when only the checks failed (user 2026-11-06: red
    warning, No is the default; lasts until Spiderweb closes). skip: keys already asked about. Returns True if taken."""
    parent = parent or app
    known = dv.KNOWN_VERSIONS
    odd = [d for d in dv.find_all() if dv.can_force(d)]
    if odd and all(d.key in skip for d in odd):
        return False
    if not odd:
        if not skip:
            bits = any(getattr(d, "why_unread", None) == "bits" for d in dv.find_all())  # 32-bit Python, 64-bit Domino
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
    """Domino.exe to start: the last one used, else asked for and remembered in settings.ini. Returns the path or
    None."""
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
    """True when any value of x is in the sorted array codes."""
    if not len(codes) or not len(x):
        return False
    at = np.minimum(np.searchsorted(codes, x), len(codes) - 1)
    return bool((codes[at] == x).any())


class Companion(DominoBar, DominoSettings):
    def __init__(self, app, pid=None):  # pid: follow only that Domino; tests pass one that isn't running
        self.app = app
        self.main_roll = app.roll
        self.main_roll.cancel_draft()
        self.main_roll.end_typing()
        self.bar_at = self.saved_bar_at()
        self._grip = None
        self._placed = None
        self.pending = []  # the shape drawn last, goes into Domino once you're done with it
        self.ready = []  # shapes done with; into Domino once no other send is going
        self.landed = []  # (shapes, n, Domino steps) in Domino; off the overlay when nothing is held there
        self.after_send = []  # (key code, state) of Domino keys pressed during a send; passed on there, in order
        self.job = None  # the Domino a send or Take in progress talks to, from start to end
        self.leaving = False  # set when Spiderweb is pressed: waiting shapes go in first, then back to the main window
        self.adopted = []  # windows of the main window shown over Domino; given back when this ends
        self.old_tops = {str(w) for w in app.winfo_children() if isinstance(w, tk.Toplevel)}  # windows made before
        # this; left alone
        self._ticks = 0
        self.quick = None  # a flip on Domino's selection (Take, flip, Send): its steps leave the history
        self._then = None  # what a Take does next with the shape it made
        self._rides = []  # a Take's copied other events (CC...) of the copied tracks
        held = self._before_held = app.undo_stack + app.redo_stack  # kept so their ids stay theirs
        self.before = {id(s) for s in held}  # steps from before this started; never undone from here
        self.linked = []  # undo / redo steps that changed Domino too; Ctrl+Z on them = Domino's undo
        self.domino_steps = {}  # id(linked step) -> its Domino undo steps (tracks added + the paste)
        self.busy = False  # a paste or copy going on with Domino
        self.was_front = None  # the window that had the keyboard before; given back after (domino_link.give_back)
        self._own = 0.0  # when Spiderweb last sent to Domino; Domino in front then counts as ours
        self._song_seen = None  # Domino's song as last seen while nothing was the user's; changed since = unlink
        self._gen = (app.shapes_gen, time.monotonic())
        self._said = None
        self.old_ppq = None  # the project's PPQ before Domino's was set; back when this ends
        self.old_keys = None  # the project's keys before Domino's rows were set (128 / 256 for the 256 keys mod); back
        # when this ends
        # shapes remembered inside Domino (files/domino_shapes.py); kept on the app so they outlive this
        self.records = app.__dict__.setdefault("domino_records", [])
        self.sending = None  # (shapes, rows, first track[, a row's track]) of the send in progress; remembered once it
        # lands
        # a row's track: a send back into the tracks a Take came from
        self._pid = None  # the Domino the records were last looked at with
        self._codes = {}  # each watched track's notes at the last look; what's new since = pasted or moved
        self._seen = None  # what the last look saw; the same again = no search
        self._marked = (None, 0.0)  # the tracks' cheap marks at the last full read, and when
        self._sel_every = 0.25  # how often Domino's selection is read for the outlines; longer on dense songs
        self.looked = (None, 0.0)  # Domino's undo depth and time at the last look at the records
        self.last_events = []  # what the last look found; for tests
        self.song = None  # file Domino has open ("" = never saved, None = not read yet); its records
        self._song_at = 0.0
        self._saved = ()  # the records as last written beside the song
        self._pending = None  # records changed: (how, since when); written once they rest
        self._save_failed = None
        self._sel_at = 0.0
        self._shown_sel = ()
        self.bar = self.make_bar()  # made first: the overlay's first look at Domino places it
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
        self.box_watch = BoxWatch(self)  # watches boxes dragged in Domino's piano roll
        self._switch_wait = None  # since when another Domino in front waits for what goes into this one
        self._offered = set()  # Domino versions not known that "Try anyway" was offered for
        self._left_out = 0  # notes of the send above Domino's keys; said with its result
        self.overlay.above = [self.bar]
        app.companion_tops = (self.overlay.win, self.overlay.catch, self.bar)
        app.roll = self.roll
        app.companion = self
        dov.no_keyboard(self.bar)
        self.roll.bindtags((KEY_TAG,) + self.roll.bindtags())
        app.bind_class(KEY_TAG, "<KeyPress>", self.key)
        # the tool used last here (user 2026-11-06), else the main window's drawing tool (MY PICK: it starts drawing)
        keys = [t[0] for t in bar_tools()]
        saved = settings.get("domino", "tool")
        tool = saved if saved in keys else app.draw_tool if app.draw_tool in keys else "line"
        if app.tool.get() != tool:
            app.tool.set(tool)
        self._trace = app.tool.trace_add("write", lambda *_: self.sync_mode())
        self.sync_mode()
        app.select(None)  # the project's shapes are hidden while this is on (user 2026-11-06)
        app.track_view()
        self.roll.request_redraw()
        app.withdraw()
        self.match_ppq()
        if settings.get("domino", "settings_open") == "yes":  # reopened once the bar shows, if open last time
            self.bar.after(300, self.reopen_settings)

    def reopen_settings(self, tries=20):
        if self.app.companion is not self or self.leaving or self.settings_on.get():
            return
        if not self.bar.winfo_viewable():  # no Domino in sight yet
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
        """Domino's quantize unit (None when unknown), read at most every QUANT_KEEP_S; a slow read keeps the last
        answer longer"""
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
        """Set the project's PPQ to Domino's song PPQ (MY PICK: the old one comes back when this ends). True when they
        match now."""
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
        if tool in LEFT_OUT:  # a key pressed for one of these: back to the line tool here
            return self.app.tool.set("line")
        self.picker.tool_changed()  # the bar's tool button shows the tool however it was picked (list or key)
        if self.drawing():
            if settings.get("domino", "tool") != tool:
                settings.put("domino", "tool", tool)
        else:  # Domino's mouse picked: what's drawn here goes in, and Domino gets the keyboard back
            self.done_drawing()
            d = self.overlay.domino
            if d is not None and not self.busy:
                dl.to_domino(d)
        self.overlay.set_drawing(self.drawing())
        self.sync_box_watch()
        self.sync_keys()

    def sync_box_watch(self):
        """Watch Domino's drags only while its mouse is picked and Take reaches onion-skinned tracks (Settings: Copying
        and Domino; user 2026-11-20)."""
        self.box_watch.sync(not self.drawing() and self.app.domino_onion.get())

    def sync_keys(self):
        """Domino's piano keys pick Glissando keys while the tool is in use or a run is selected (user 2026-11-06); else
        they're Domino's. Never switched mid-action."""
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
        """True when a key on the overlay is Spiderweb's: typing, Esc / Enter, Ctrl+Z / Y for steps made here, Delete
        with shapes picked, tool letters (user 2026-11-06). Domino's mouse picked: all keys are Domino's."""
        ks, r, app = e.keysym, self.roll, self.app
        if ks in ALONE_KEYS or r.typing:
            return True
        ctrl, alt = e.state & CTRL, e.state & ALT
        if not self.drawing():
            # Domino's mouse: Domino's keys, except Ctrl+Z / Y while the next step changed Domino from here (e.g. after
            # a Take: one press gives it all back, user 2026-11-12)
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
        """A key on the overlay: Spiderweb's stays here, Domino's is passed on to Domino after what's drawn here goes
        in."""
        if self.own_key(e):
            return None
        return self.key_to_domino(e)

    def key_to_domino(self, e):
        """Pass a Domino key pressed here on to Domino, after what's drawn here goes in."""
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
        """Give the keyboard to the overlay, only when Domino has it (user 2026-11-12: one Ctrl+Z gives it all back)."""
        try:
            top = self.roll.winfo_toplevel()
            dl.take_keyboard(d, int(top.wm_frame(), 16))
            self.roll.focus_force()
        except (tk.TclError, ValueError):
            pass

    def after_pan(self):
        """After a middle-drag pan handed to Domino, while drawing: the keyboard goes back to the overlay (user
        2026-11-22: Ctrl+Z went to Domino's Undo)."""
        d = self.overlay.domino
        if d is not None and self.drawing():
            self.keys_here(d)

    def pressed(self):
        """A press on the overlay: Spiderweb takes the keyboard."""
        try:
            self.roll.focus_force()
        except tk.TclError:
            pass

    def wheel(self, e):
        """Wheel over the overlay: Domino scrolls or zooms as if turned over its own piano roll."""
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
        """Domino's key rows: 128, or 256 with the 256 keys mod (files/domino_builds.py)."""
        v = self.overlay.view
        return v.keys if v is not None else DOMINO_KEYS

    def match_keys(self):
        """Set the project's keys to Domino's rows while drawing (the old setting comes back when this ends)."""
        keys, app = self.domino_keys(), self.app
        if keys != app.keys:
            if self.old_keys is None:
                self.old_keys = app.keys_var.get()
            app.keys_var.set(str(keys))
            app.on_project_change()

    def on_tick(self):
        v = self.overlay.view
        if v is not None:
            self.roll.set_domino_view(v, v.keys)  # redraws only when something moved the view
            self.sync_keys()  # a run picked or let go, Domino's scale changed
            if self.bar.winfo_viewable():  # hidden: placed again when shown (show_bar)
                self.place_bar()
                self.settings_tick()  # the Settings window follows the bar
        d = self.overlay.domino
        if d is None:
            return
        self.check_unlink(d)
        self.close_list_elsewhere()
        try:
            self.sync_box_watch()
            self.box_watch.tick()
        except Exception:  # a failed look never stops following Domino; logged at most once a minute
            self.log_once("_box_err", "(Draw on Domino: watching the boxes dragged)")
        try:
            self.watch()
        except Exception:
            self.log_once("_watch_err", "(Draw on Domino: looking at the remembered shapes)")
        self._ticks += 1
        if self._ticks % 10 == 0:
            self.adopt_windows()
        if self.landed:
            self.take_off()
        self.flush()
        if self.busy or not self.resting():
            return
        if self.app.ppq != (self.domino_ppq() or self.app.ppq):  # another song opened in Domino
            self.match_ppq()

    def log_once(self, name, what):
        """Write the error being handled to the log, at most once a minute per name."""
        if time.monotonic() - getattr(self, name, -99) > 60:
            setattr(self, name, time.monotonic())
            import sys
            from files.errors import write_log
            write_log(*sys.exc_info(), what)

    def take_boxes(self, d):
        """Boxes a Take reaches on other tracks as (start, end, low key, high key); end is not in the box. how: "drawn"
        (dragged in Domino's piano roll) or "groups" (selected notes of the current track)."""
        return self.box_watch.for_take(d)

    def adopt_windows(self):
        """Show windows opened from the overlay over Domino, owned by the bar until this ends (they belong to the hidden
        main window)."""
        app = self.app
        mine = {str(w) for w in app.companion_tops} | self.old_tops
        for w in app.winfo_children():
            if not isinstance(w, tk.Toplevel) or str(w) in mine or any(w is a for a in self.adopted):
                continue
            try:  # only windows made since this started: ones kept hidden on purpose never pop up
                if not w.winfo_viewable() and str(w.wm_transient()) == str(app):
                    w.transient(self.bar)
                    w.deiconify()
                    w.lift()
                    self.adopted.append(w)
            except tk.TclError:
                pass

    def close_list_elsewhere(self):
        """Close the bar's tool list on a click outside it."""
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
        """True when nothing is drawn, dragged or typed and no shape changed for REST_S seconds."""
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
        """The shapes still waiting to go into Domino; a waiting shape replaced by an undo copy is found again by its
        WAIT number."""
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
        """A shape drawn here waits to be changed; the one drawn before it goes into Domino now (user 2026-11-06)."""
        sh[MARK] = 1
        Companion._wait_n += 1
        sh[WAIT] = Companion._wait_n
        done = [s for s in self.pending if s is not sh]
        self.pending = [sh]
        self.queue(done)

    def done_drawing(self):
        """Sends the shape drawn last to Domino."""
        done, self.pending = self.pending, []
        self.queue(done)

    def alive(self, shapes):
        """The given shapes that are still on the overlay and not yet in Domino."""
        gone = [s for shs, *_ in self.landed for s in shs]
        return [sh for sh in shapes if any(sh is s for s in self.app.shapes) and not any(sh is s for s in gone)]

    going = ()

    def on_the_way(self):
        """Shapes queued, being pasted, or in Domino but still shown: drawing tools never grab them."""
        out = list(self.ready) + [s for shs, *_ in self.landed for s in shs]
        return out + list(self.going) if self.busy else out

    def queue(self, shapes):
        shapes = [sh for sh in self.alive(shapes) if not any(sh is s for s in self.ready)]
        if shapes:
            self.ready += shapes
            self.app.after_idle(self.flush)
            app = self.app  # Deselected at once: it reads as sent (user 2026-11-21). Never mid-drag.
            if not (self.roll.drag or self.roll.draft):
                ids = {id(s) for s in shapes}
                keep = {i for i in app.sels if id(app.shapes[i]) not in ids}
                if keep != app.sels:
                    app.select_many(keep, app.sel if app.sel in keep else max(keep, default=None))
        elif self.after_send and not self.busy and not self.ready:
            self.pass_waiting_key()

    def flush(self):
        """Sends the shapes that are done with into Domino, one paste at a time. Waits while Domino is mid-action (mouse
        held, a menu or window open) and tries again on the next tick."""
        if self.busy:
            return
        if self.ready:
            self.take_typed()  # Also takes a number typed in the Settings window.
        self.ready = self.alive(self.ready)
        d = self.overlay.domino
        if self.ready and d is not None and dl.alive(d) and (dl.busy(d) or not dl.roll_shown(d)):
            return  # Also while Domino shows its track list (the piano roll is not up).
        shapes, self.ready = self.ready, []
        if shapes:
            self.going = shapes
            self.send(shapes)
        if not self.busy and self.after_send:  # Nothing went: the waiting key still goes on.
            self.pass_waiting_key()

    SWITCH_WAIT_S = 3.0

    def may_switch(self, old, new):
        """Another Domino came in front. True = switch now, False = wait. Drawn shapes go into this Domino first; if it
        stays busy for SWITCH_WAIT_S, switch anyway and keep them on the overlay for Send."""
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
        if self.busy:  # A paste going on ends in its own Domino.
            return True
        self.ready = []
        self.say(tr("companion.left_waiting"), warn=True)
        return True

    def marked(self):
        return [sh for sh in self.app.shapes if sh.get(MARK)]

    def send_all(self):
        """The bar's Send / Enter: sends every marked shape on the overlay into Domino."""
        shapes = self.marked()
        self.pending = []
        if shapes:
            self.queue(shapes)
        elif not self.busy:
            self.say(tr("companion.nothing_to_send"))

    def send(self, shapes):
        """Pastes shapes into Domino at their place, then takes them off the overlay. Single = the current track with
        overlaps removed; Multi / As drawn = a track per channel from the current one down, new tracks at the bottom
        when the list runs out (user 2026-11-06)."""
        app, d = self.app, self.overlay.domino
        if d is None or not self.match_ppq():
            return self.say(tr("companion.send_failed_domino"), warn=True)
        back = [sh for sh in shapes if self.goes_back(sh, d)]
        if back:  # Taken from several tracks: back into those tracks; the rest goes in after, the usual way.
            rest = [sh for sh in shapes if not any(sh is b for b in back)]
            self.ready = rest + [s for s in self.ready if not any(s is x for x in rest)]
            return self.send_back(back)
        rows = self.notes_for(shapes)
        fit = (rows[:, 2] >= 0) & (rows[:, 2] < self.domino_keys())  # Keys Domino has (up to 255).
        self._left_out = int((~fit).sum())  # Reported with the result.
        rows = rows[fit]
        self.pending = [s for s in self.pending if not any(s is x for x in shapes)]
        if not len(rows):
            return self.say(tr("companion.no_notes"), warn=True)
        # Domino's own limits: too long / too many are refused, a big one is asked first.
        if int(rows[:, 1].max()) - int(rows[:, 0].min()) > LONGEST:
            return self.say(tr("project.too_long_to_copy_for_domino", longest=LONGEST), warn=True)
        if len(rows) > MOST_NOTES:
            return self.say(tr("project.too_many_to_copy_for_domino", notes=len(rows), most=MOST_NOTES), warn=True)
        got = dv.song_tracks(d)
        if got is not None and got[0] == 0:  # Conductor track: tempos only, no notes.
            return self.say(tr("companion.conductor_current"), warn=True)
        if not ask_big(app, "domino", len(rows), parent=self.bar):
            return None
        self.was_front = dl.front_window()  # Before the ruler click: Domino may take the keyboard.
        self.busy, self.job = True, d
        self.sending = (shapes, rows.copy(), got[0] if got is not None else None)
        try:
            if app.channel_mode.get() == "single":
                quick = self.from_memory(d, got[0] if got is not None else None, rows)
                if quick is not None:  # No Select All + Copy: only the touched stretch goes back (user 2026-11-06).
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
                # Track list unreadable: only the new notes' overlaps are removed (said).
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
        """True if sh was taken from several of this Domino's tracks (or with CCs): Send puts it back there."""
        got = sh.get(BACK)
        return (isinstance(got, list) and len(got) == 2 and d is not None and got[0] == d.pid
                and isinstance(got[1], list) and bool(got[1]))

    def send_back(self, shapes):
        """Shapes taken from several of Domino's tracks: each colour goes back into its own track, found by Domino's
        track id so moved tracks are followed (user 2026-11-12). A gone track, or a colour not in the take, becomes a
        new one at the bottom. CCs go back with them."""
        from window.app import wrapped_in
        app, d = self.app, self.overlay.domino
        got, ids = dv.song_tracks(d), dv.track_ids(d)
        if got is None or ids is None:  # Tracks unreadable: the usual way, said.
            for sh in shapes:
                sh.pop(BACK, None)
            self.say(tr("companion.tracks_unread"), warn=True)
            return self.send(shapes)
        cur, count, ppq = got[0], len(got[1]), app.ppq
        where = {p: k for k, p in enumerate(ids)}
        parts, cc, new = [], [], {}  # parts: (notes, home per note); cc: (tick, home, tag, body); new: (shape, colour)
        # -> code.
        # home: a Domino track index, or -1 minus its place among the new tracks at the bottom.
        for i, sh in enumerate(shapes):
            homes = {}
            for c, _track, ptr in sh[BACK][1]:
                h = where.get(ptr) if ptr else cur  # 0 = the current track at Send.
                homes[int(c)] = h if h is not None and 0 < h < count else new.setdefault((i, int(c)), -1 - len(new))
            n, t = app.notes_tracks(sh)
            n = np.asarray(n, np.int64).reshape(-1, 4)
            t = np.zeros(len(n), np.int64) if t is None else np.asarray(t, np.int64).ravel()
            if app.wraps_offrange():  # Notes kept past the keys wrap in, as on every other way out.
                n, t = wrapped_in(sh, n, t, ppq, app.keys, app.notes_tracks)
                n = np.asarray(n, np.int64).reshape(-1, 4)[:, :4]
                t = np.zeros(len(n), np.int64) if t is None else np.asarray(t, np.int64).ravel()
            cols, inv = np.unique(t, return_inverse=True)
            for c in cols.tolist():  # A colour not in the take: a new track too.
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
            if used:  # Domino's Add Track at the bottom, one per missing track or colour.
                steps = dl.add_tracks(d, len(used), app.all16())
                now = dv.song_tracks(d)
                if steps is None or now is None or len(now[1]) < count + len(used):
                    return self.not_sent(tr("companion.send_failed_tracks"))
                made = {h: len(now[1]) - len(used) + k for k, h in enumerate(used)}  # New tracks in take order (-1
                # first).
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
        """Pastes for send_back. Returns (jobs with each track's CCs, the notes as sent). The channels mode's overlap
        rule against each track's notes already there; a track unreadable or with other events in its stretch gets only
        its new notes (said)."""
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
        for e in cc:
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
            if len(added) or rides:  # A track with only CCs (its colour emptied by Stir / Recolour): a copy holding
                # just them, like Take's put-back.
                first = min(([int(added[:, 0].min())] if len(added) else []) + ([lo] if lo is not None else []))
                jobs.append((t, added, first, None, None, rides))
        if warn:
            self.say(tr("companion.tracks_unread"), warn=True)
        out = np.zeros((len(notes), 7), np.int64)
        out[:, :4], out[:, 6] = notes[:, :4], home
        return jobs, out

    def safely(self, run, *args):
        """Runs one step of a send later on; a failure never leaves it busy."""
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
        """Stops a send before anything is pasted: the shapes stay on the overlay for Send to try again."""
        self.busy = False
        d = self.job
        if d is not None and self.drawing() and dl.alive(d):
            dl.give_back(d, self.was_front)
        self.say(text, warn=True)
        self.app.after_idle(self.flush)

    def paste_rows(self, shapes, rows, first, end, steps, swap=False, cc=None, since=None, guard=None):
        """Pastes rows at Domino's cursor. swap: Substitute Paste over [cursor, end). steps: Domino steps before this.
        since: first try's time. guard: track checked for other events from where the cursor landed; any = only new
        notes go in."""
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
        if swap:  # Only the notes from the cursor on: the grid may put the cursor before first.
            rows = rows[(rows[:, 0] >= at) & (rows[:, 0] < end)]
            cc = {0: [e for e in cc if at <= e[0] < end]} if cc else None
        notes, _ = cut_gates(rows)
        ppq = app.ppq
        length = end - at if swap else max(int(notes[:, 1].max()) - at, 1)
        raw = clip_data(notes, ppq, int(app.beats * ppq), "note", span=(at, length), cc=cc,
                        own=())  # No tracks of yours, only Domino's.
        n = len(notes)
        dl.Paste(self.bar, d, raw, lambda ok, why: self.sent(shapes, ok, why, n, steps + 1),
                 cmd=dl.SWAP_PASTE if swap else dl.PASTE, where=self.place(d, at))

    @staticmethod
    def place(d, at):
        """(current track, at) for domino_link.Paste's where; None if Domino's track list is unreadable."""
        got = dv.song_tracks(d)
        return (got[0], at) if got is not None else None

    def from_memory(self, d, track, rows):
        """Single channel quick way (user 2026-11-06: only the part where notes touch). Returns (notes, merged) read
        from Domino's memory, or None = copy the whole track as before (unreadable, or a non-note event in the changed
        stretch)."""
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
        """Single channel (user 2026-11-06): overlaps removed over the track's notes and the new ones; the stretch from
        the first changed note on is replaced (Substitute Paste, its other events kept): one Domino step."""
        app, d = self.app, self.job
        if not dl.alive(d) or there is None and ppq == "domino":
            return self.not_sent(tr("companion.send_failed_domino"))
        if there is None and ppq == "busy":
            return self.not_sent(tr("companion.send_failed_busy"))
        if there is None and ppq != "nothing":  # Domino couldn't copy: only the new notes' own overlaps go.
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
        if not len(changed):  # Domino's notes stay: a plain paste of the new ones.
            if not len(new):
                self.busy = False
                self.remember_safely(shapes, d)
                self.landed.append((shapes, 0, (0, d)))  # All already there: nothing pasted, nothing to undo.
                self.take_off()
                return self.app.after_idle(self.flush)
            add = np.zeros((len(new), 6), np.int64)
            add[:, :4] = new
            return self.paste_rows(shapes, add, int(new[:, 0].min()), None, 0)
        moved = np.concatenate([changed[:, 0], new[:, 0]])
        a, b = int(moved.min()), int(moved.max()) + 1
        cc = sorted(((int(t) + start, 0, 0, 0, (tag, body)) for t, _tr, tag, body in rides), key=lambda e: e[0])
        # The quick way read no events: checked again where the cursor lands.
        self.paste_rows(shapes, out, a, b, 0, swap=True, cc=cc,
                        guard=self.sending[2] if done is not None and self.sending else None)

    def send_across(self, shapes, rows, first, steps):
        """Multi channel + Remove overlaps (user 2026-11-06): overlaps removed per target track against its notes in
        Domino. A changed track gets its stretch replaced, an untouched one a plain paste. If a track is unreadable or
        has other events in a changed stretch, only the new notes' overlaps are removed (said)."""
        d, app = self.job, self.app
        slots = np.unique(rows[:, 4])
        new = np.column_stack([rows[:, :4], np.searchsorted(slots, rows[:, 4])])
        rule = app.overlap_rule()
        there = {k: dv.track_notes(d, first + k) for k in range(len(slots))}
        others = {k: dv.track_others(d, first + k) for k in range(len(slots))}
        jobs, unread = None, any(v is None for v in list(there.values()) + list(others.values()))
        # The new notes cut only among themselves: what a track gets when Domino's notes must be left alone.
        _, alone = dl.merge_across({k: np.zeros((0, 4), np.int64) for k in range(len(slots))}, new, rule)
        went = alone
        if not unread:
            per, went = dl.merge_across({k: a[:, :4] for k, a in there.items()}, new, rule)
            jobs = []
            for k, (whole, changed, added) in per.items():
                if len(changed):
                    moved = np.concatenate([changed[:, 0], added[:, 0]])
                    a, b = int(moved.min()), int(moved.max()) + 1
                    if ((others[k] >= a) & (others[k] < b)).any():  # Other events in the stretch must ride along: not
                    # this way.
                        jobs, unread = None, True
                        break
                    jobs.append((first + k, whole, a, b, alone[alone[:, 4] == k, :4]))
                elif len(added):
                    jobs.append((first + k, added, int(added[:, 0].min()), None, None))
        if jobs is None:  # Domino's notes left alone: only the new ones' overlaps removed.
            self.say(tr("companion.tracks_unread"), warn=True)
            went = alone
            jobs = [(first + k, went[went[:, 4] == k, :4], int(went[went[:, 4] == k, 0].min()), None, None)
                    for k in np.unique(went[:, 4]).tolist()]
        out = np.zeros((len(went), 6), np.int64)
        out[:, :4], out[:, 4] = went[:, :4], slots[went[:, 4]]
        self.sending = (shapes, out, first)
        if not len(out):  # Every new note lost to Domino's notes: nothing goes in.
            self.busy = False
            self.landed.append((shapes, 0, (steps, d)))
            self.take_off()
            return self.app.after_idle(self.flush)
        if all(j[3] is None for j in jobs) and len(jobs) == len(np.unique(went[:, 4])) == len(slots):
            # One paste: no track left empty, so none moves up.
            return self.paste_rows(shapes, out, int(out[:, 0].min()), None, steps)
        self.paste_jobs(shapes, jobs, 0, steps, len(out), first)

    def paste_jobs(self, shapes, jobs, i, steps, n, back, base=None):
        """Runs the jobs, each on its track, then the current track back. Job: (track, notes, first tick, end or None =
        plain paste, new notes alone, CCs). Other events in a replaced stretch, checked from where the cursor landed:
        only its new notes go in. A failed paste takes the earlier ones back (Domino's Undo)."""
        d = self.job
        base = steps if base is None else base

        def failed(why):
            if dl.alive(d):
                for _ in range(steps - base):  # This send's pastes; tracks added for it stay, empty.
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
            if not len(alone):  # No new notes left: nothing goes on this track.
                return self.paste_jobs(shapes, jobs, i + 1, steps, n, back, base)
            notes, end = alone, None
            first = min(([int(alone[:, 0].min())] if len(alone) else []) + ([rides[0][0]] if rides else []))
            at = dl.put_cursor(d, first)
        if at is None:
            return failed("cursor")
        rows = np.zeros((len(notes), 6), np.int64)
        rows[:, :4] = notes
        if end is not None:  # Only the notes from the cursor on: the grid may put the cursor before first.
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
        else:  # Only CCs for this track: a copy holding just them.
            raw = events_clip(ppq, [(t, e[0], e[1]) for t, _a, _b, _c, e in rides], at, length)

        def done(ok, why):
            if not ok:
                return failed(why)
            self.paste_jobs(shapes, jobs, i + 1, steps + 1, n, back, base)
        dl.Paste(self.bar, d, raw, done, cmd=dl.SWAP_PASTE if end is not None else dl.PASTE, where=(track, at))

    def one_paste(self, shapes, jobs, steps, n, back):
        """Plain pastes into neighbouring tracks as one multi-track paste (one Domino step). Returns False when the jobs
        are not that kind, so they go one by one."""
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
            return False  # The grid put the cursor after a note: pastes one by one.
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
        """Shapes' notes as rows for Domino: their own notes only, overlaps kept."""
        from window.app import all_notes  # circular: window.app imports this module
        app = self.app
        mode = app.channel_mode.get()
        rule = app.overlap_rule() or {}
        # Multi + Remove overlaps: each track's overlaps fixed the way picked (stretch / split); between tracks and with
        # Domino's notes: merge_across.
        way = {"way": rule["way"]} if mode == "auto" and rule.get("across") else None
        # kept notes past the keys wrap when "Wrap them around" is on (user 2026-11-08)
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
        """Single channel's way against Domino's track: "split" or "stretch"."""
        return "split" if self.app.single_split.get() else "stretch"

    def stretch_unsafe(self, d, track, at, end):
        """True when Domino's track holds non-note events in [at, end) or can't be read: a Substitute Paste would delete
        them."""
        if track is None:
            return True
        others = dv.track_others(d, track)
        return others is None or bool(((others >= at) & (others < end)).any())

    def sent(self, shapes, ok, why, n, steps=1):
        self.busy, self._own = False, time.monotonic()
        d = self.job
        if dl.alive(d):
            if self.after_send:  # a Domino key pressed meanwhile is passed on
                self.pass_waiting_key()
            elif self.drawing():  # drawing: keyboard goes back (Domino's mouse: Domino keeps it)
                dl.give_back(d, self.was_front)
        if not ok:  # failed: shapes stay on the overlay for another Send
            self.quick = None
            self.say(tr("companion.send_failed_" + why), warn=True)
        else:
            self.remember_safely(shapes, d)
            self.landed.append((shapes, n, (steps, d)))
            self.take_off()
        self.app.after_idle(self.flush)

    # --- shapes remembered inside Domino (PLAN K) ---
    def remember_safely(self, shapes, d):
        """Calls remember; an error there is logged and never stops the send."""
        try:
            self.remember(shapes, d)
        except Exception:
            import sys
            from files.errors import write_log
            self.sending = None
            write_log(*sys.exc_info(), "(Draw on Domino: remembering a shape)")

    def remember(self, shapes, d):
        """Record a landed send: the shapes + their notes as Domino holds them now."""
        got, self.sending = self.sending, None
        if got is None or not any(s is x for s, x in zip(got[0], shapes)) or got[2] is None and len(got) < 4:
            return
        if not self.remembering():
            return
        rows, first = got[1], got[2]
        if len(got) > 3:  # tracks given per note
            track = np.asarray(got[3], np.int64)
        else:
            slots = np.unique(rows[:, 4])
            track = first + np.searchsorted(slots, rows[:, 4])  # one track per channel, from the current one down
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
        for t, a in tracks.items():  # our own paste is not new notes
            self._codes[t] = dsh.fresh_since(None, a)[1]
        self.looked = (dv.undo_depth(d), time.monotonic())

    def mine(self, d):
        """The records of the song Domino d has open. A saved song's go with the file, whichever Domino has it (tied to
        the Domino, its restart deleted them); an unsaved one's with that Domino."""
        if not self.remembering():
            return []
        song = self.song
        return [r for r in self.records if r.get("song") == song and (song or r.get("pid") == d.pid)]

    def remembering(self):
        """Setting "Remember shapes inside Domino" (user 2026-11-20, off by default); off: no records made, shown, read
        or written; records made while on wait in memory, unused, until on again."""
        return REMEMBER_ON and self.app.domino_remember.get()

    def song_records(self):
        return [r for r in self.records if self.song and r.get("song") == self.song]

    def trim_asleep(self):
        """Keeps at most ASLEEP_MOST asleep records per song; the oldest are dropped."""
        for song in {r.get("song") for r in self.records}:
            asleep = [r for r in self.records if r.get("song") == song and not r["alive"]]
            if len(asleep) > ASLEEP_MOST:
                drop = {id(r) for r in asleep[:len(asleep) - ASLEEP_MOST]}
                self.records[:] = [r for r in self.records if id(r) not in drop]

    def watch(self):
        """Each tick: refresh records when Domino changed (undo count, or a while passed); check the song file now and
        then."""
        d = self.overlay.domino
        if d is None or self.busy or self.leaving:
            return
        now = time.monotonic()
        if d.pid != self._pid:  # another Domino in front, or restarted: song read again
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
            dsh.rescale(r, ppq)  # PPQ changed, or file made at another PPQ
        want = sorted({int(t) for r in mine for t in np.unique(r["notes"][:, 0])})
        # cheap mark first: dense tracks read whole every look froze Spiderweb; full read every FULL_LOOK_S (undo list
        # too full to count)
        mark = (depth, tuple(dv.track_mark(d, t) for t in want))
        if self._seen is not None and None not in mark[1] and mark == self._marked[0] \
                and now - self._marked[1] < FULL_LOOK_S:  # _seen None: read everything
            return self.show_selected(d, mine, now)
        self._marked = (mark, now)
        tracks = {t: dv.track_notes(d, t) for t in want}
        tracks = {t: a for t, a in tracks.items() if a is not None}  # None = track gone
        seen = (depth, tuple((t, len(a), int(a[:, 4].sum()), int(a[:, 0].sum()), int(a[:, 2].sum()))
                             for t, a in sorted(tracks.items())))
        if seen == self._seen:  # nothing changed: skip the search
            return self.show_selected(d, mine, now, tracks)
        self._seen = seen
        fresh = {}  # notes new since the last look (pasted, duplicated, dragged; Select All makes none)
        for t, a in tracks.items():
            fresh[t], self._codes[t] = dsh.fresh_since(self._codes.get(t), a)
        events, made = dsh.look(mine, tracks, fresh)
        for r in made:
            r["pid"], r["song"] = d.pid, self.song
        self.records.extend(made)
        self.trim_asleep()
        self.last_events = events
        self._shown_sel = None  # redraw the selection outline now
        self.show_selected(d, mine + made, now, tracks)

    def follow_tracks(self, d, mine):
        """Follow records' tracks through Domino's track objects after tracks move."""
        ids = dv.track_ids(d)
        if ids is None:
            return
        where = {p: i for i, p in enumerate(ids)}
        for r in mine:
            got = r.get("tptr")
            if not got or got[0] != d.pid:  # from another Domino or a file: this Domino's tracks taken once
                if r["alive"]:
                    on = {int(t) for t in np.unique(r["notes"][:, 0])}
                    r["tptr"] = (d.pid, {t: ids[t] for t in on if t < len(ids)})
                continue
            moved = {t: where[p] for t, p in got[1].items() if p in where and where[p] != t}
            if moved and dsh.retrack(r, moved):
                r["tptr"] = (d.pid, {moved.get(t, t): p for t, p in got[1].items()})

    def show_selected(self, d, mine, now, tracks=None):
        """Outline of remembered shapes with a selected note, on the overlay (user 2026-11-06); read every SELECTED_S,
        or less often on dense songs."""
        t0 = time.perf_counter()
        own = bool(mine) and tracks is None  # own reads only set the pace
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
        """Song file now path ("" = unsaved). Old records follow only while still in Domino's notes (Save As), never
        into another opened file; none here: read beside the file."""
        self.save_now()
        old, self.song = self.song, path
        carried = False
        for r in self.records:  # sent before the name was known: belong to the open song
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
        self._saved = () if carried else self.saved_sig()  # carried records not written yet
        self._pending, self._seen, self._codes = None, None, {}  # other song: its notes are not new
        self.looked = (None, 0.0)  # force a look at once

    def still_fit(self, d, records):
        """Is any of these records still found in Domino's song?"""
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
        """Writes the song's records beside it once unchanged for a second."""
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
        if not self.song or not self.remembering():  # off: never written or removed
            return
        sig = self.saved_sig()
        if sig == self._saved or not sig and not self._saved:  # never removes a file it didn't write
            return
        try:
            dsh.save(self.song, self.song_records(), self.app.ppq)
            self._saved, self._pending = sig, None
        except OSError:
            if self._save_failed != self.song:  # warn once per song
                self._save_failed = self.song
                self.say(tr("companion.shapes_not_saved", name=os.path.basename(self.song)), warn=True)
            self._saved = sig

    def take_off(self, now=False):
        """Sent shapes leave the overlay, one undo step per send, once nothing is held."""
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
                if keep:  # a shape being drawn stays selected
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
        """A flip done in Domino: its steps leave Spiderweb's undo history; Domino keeps them."""
        app = self.app
        steps = self.quick["steps"] + app.undo_stack[-1:]  # plus the step that took it off the overlay
        self.quick = None
        app.undo_stack[:] = [s for s in app.undo_stack if not any(s is x for x in steps)]
        self.linked = [s for s in self.linked if not any(s is x for x in steps)]
        app.sync_history(force=True)

    # --- Domino's selection out ---
    def take(self, then=None):
        """Take: Domino's selection copied, deleted there, placed on the overlay. then(shape): callback for the new
        shape."""
        d = self.overlay.domino
        if d is None or self.busy or not self.match_ppq():
            self.quick = None
            return
        if dl.alive(d) and not dl.roll_shown(d):  # track list shown: its selection is not notes
            self.quick = None
            return self.say(tr("companion.take_no_roll"), warn=True)
        if dl.alive(d) and (dv.track_selected(d, 0) or (0, 0))[1]:
            # Select All in the track list also picks the Conductor's tempos: Send can't put them back.
            self.quick = None
            return self.say(tr("companion.take_conductor"), warn=True)
        self.done_drawing()  # drawn shapes go in first
        # onion skin tracks and boxes read before Domino's Copy / Delete change the selection; flips never reach onion
        # tracks (user 2026-11-12)
        self._onion_hint = False
        # setting "Take also takes onion-skinned notes" (user 2026-11-20, off by default); off: current track only
        self._onion = self.onion_plan(d) if dl.alive(d) and then is None and self.app.domino_onion.get() else None
        self.busy, self.was_front, self._then, self.job = True, dl.front_window(), then, d
        self._rides = []  # other events of copied tracks; Domino's Delete takes them too
        dl.Copy(self.bar, d, lambda rows, ppq, start: self.safely(self.took, rows, ppq, start),
                passengers=self._rides)

    def took(self, rows, ppq, start, tries=0):
        d = self.job
        if rows is not None and dl.alive(d) and dl.busy(d) and tries < 5:
            # the user acts in Domino right now, so the selection may change: copied again once Domino is free, so
            # Delete takes what was copied
            self._rides = []
            dl.Copy(self.bar, d, lambda r, p, s: self.safely(self.took, r, p, s, tries + 1), passengers=self._rides)
            return
        self.busy, self._own = False, time.monotonic()
        then, self._then = self._then, None
        app, d = self.app, self.job  # the Domino taken from, even if another is in front
        if not dl.alive(d):
            d = None
        if d is not None:
            dl.give_back(d, self.was_front)
        only = rows is None and ppq == "nothing" and d is not None and bool(getattr(self, "_onion", None))
        if only:  # box over onion notes only: Domino copied nothing; onion notes still taken
            rows, ppq, start = np.zeros((0, 5), np.int64), app.ppq, 0
        if rows is None or d is None or ppq != app.ppq:
            self.quick = None
            self.app.after_idle(self.flush)
        if rows is None:
            return self.say(tr("companion.take_" + ppq), warn=True)
        if d is None or ppq != app.ppq:
            return self.say(tr("companion.send_failed_domino"), warn=True)
        rides, self._rides = list(self._rides), []
        # each copied track's track in Domino, read before Delete
        src = {} if only else self.sources(d, rows, rides)
        start = self.copy_start(d, rows, start, src)
        lifted, rows = self.lifted(d, rows, start, src)  # shapes taken from here; all their notes are taken
        # CCs ride along only with notes of their own track; the rest stay in Domino and go back after Delete (user
        # 2026-11-12; Delete takes every selected event).
        noted = {int(c) for c in np.unique(rows[:, 4])} if len(rows) and src is not None else set()
        keep = [e for e in rides if int(e[1]) in noted]
        left = [e for e in rides if int(e[1]) not in noted]
        if left and (src is None or any(int(e[1]) not in src for e in left)):
            self.quick = None  # track unknown: nothing taken, nothing lost
            self.app.after_idle(self.flush)
            return self.say(tr("companion.take_cc_unread"), warn=True)
        rides = keep
        plan, self._onion = getattr(self, "_onion", None), None
        jobs, unread = self.onion_jobs(d, plan, src) if plan else ([], [])
        if plan and src is None:
            unread = list(plan[0])  # copy's track unknown: onion tracks left alone
        if only and not jobs:  # nothing in the box on any track
            self.quick = None
            self.app.after_idle(self.flush)
            if unread:
                return self.say(trn("companion.onion_skipped", len(unread),
                                    tracks=", ".join(str(t) for t in unread)), warn=True)
            return self.say(tr("companion.take_nothing"), warn=True)
        cur = (dv.song_tracks(d) or (None,))[0]

        def finish(extra, steps, skipped):
            """Puts the taken shape (+ onion notes in extra: [(Domino track, rows with song ticks, gate, key,
            velocity)]) on the overlay; steps: Domino steps beyond Delete."""
            self.busy, self._own = False, time.monotonic()  # our own action: Domino in front is not the user yet
            taken, srcs = rows, dict(src or {})
            if extra:  # each onion track gets its own colour and track; Send puts it back there.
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
                    one.pop("cc", None)  # its CCs stay in Domino (user 2026-11-12)
                    new.append(one)
            if len(taken):
                first = int(taken[:, 0].min())
                taken = taken.copy()
                taken[:, 0] -= first
                made = notes_shape(taken, ppq, tr("companion.taken_name"))
                tracks = np.unique(taken[:, 4])
                made["cols"] = (tracks - tracks.min()).tolist()
                several = bool(srcs) and len(srcs) > 1
                follow = several or bool(extra)  # onion tracks always go back to their own track
                back = follow or bool(srcs) and bool(rides)
                if back and rides:  # copied CCs go back into their tracks with Send
                    made["cc"] = pack_cc([(t - first, k, tag, body) for t, k, tag, body in rides])
                sh = clean_shape({**SHAPE_DEFAULTS, **app.defaults, **made})
                sh[MARK] = 1
                if back:
                    # Send puts each colour back in its track, following Domino's track object if it moves; one track:
                    # the current track at Send (user 2026-11-12).
                    ids = dv.track_ids(d) or []
                    sh[BACK] = [d.pid, [[int(c), int(t), int(ids[t]) if follow and 0 < t < len(ids) else 0]
                                        for c, t in sorted(srcs.items())]]
                sh["pts"] = [[b + (start + first) / ppq, p] for b, p in sh["pts"]]
                new.append(sh)
            if not new:  # box over onion notes only: nothing taken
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
                # Take: keyboard to Spiderweb so one Ctrl+Z undoes the whole Take; a flip: back as it was (user
                # 2026-11-12).
                if then is None and not left:
                    self.keys_here(d)
                else:
                    dl.give_back(d, self.was_front)
            for r in lifted:  # taken out of Domino: asleep; an undo that puts the notes back wakes them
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
            if skipped:  # onion track left alone: its notes stay in Domino
                self.say(trn("companion.onion_skipped", len(skipped), tracks=", ".join(str(t) for t in skipped)),
                         warn=True)
            if getattr(self, "_onion_cc", False):
                self._onion_cc = False
                self.say(tr("companion.cc_not_back"), warn=True)
            if getattr(self, "_onion_hint", False):  # onion skin on, no box dragged: its tracks left alone
                self._onion_hint = False
                self.say(tr("companion.onion_drag_box"))
            if left:  # CCs staying in Domino go back to their tracks, part of the Take's undo.
                by = {}
                for t, c, tag, body in sorted(left, key=lambda e: e[0]):
                    by.setdefault(src[int(c)], []).append((start + int(t), tag, body))
                now = dv.song_tracks(d)
                self.busy, self._keys_after = True, then is None
                self.put_back(d, sorted(by.items()), app.undo_stack[-1], now[0] if now is not None else None)
            if then:
                then(app.shapes[len(app.shapes) - len(new):])
            self.app.after_idle(self.flush)
        if not only:  # nothing selected: no Delete in Domino
            dl.command(d, dl.DELETE)
        if jobs:  # onion boxes' notes taken out one track at a time, then the shape
            self.busy = True
            return self.onion_step(d, jobs, 0, cur, [], 0, list(unread), finish)
        return finish([], 0, unread)

    # --- onion skin: the tracks Domino shows behind, their notes in the boxes taken too (PLAN.md stage D) ---
    def onion_plan(self, d):
        """Onion tracks and dragged boxes for a Take, or None; only dragged boxes reach onion tracks (user
        2026-11-12)."""
        try:
            tracks = dv.onion_tracks(d) or []
            if not tracks:
                return None
            boxes, how = self.take_boxes(d)
        except Exception:  # unreadable Domino: Take as before
            self.log_once("_onion_log", "(Draw on Domino: onion skin)")
            return None
        if boxes and how != "drawn":
            self._onion_hint = True
            return None
        return (tracks, boxes) if boxes else None

    @staticmethod
    def onion_jobs(d, plan, src):
        """Onion tracks' box notes as (track, rows) plus the unreadable tracks; skips tracks a Copy already took."""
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
        """One onion track out of Domino, then the next; finish(took, steps, skipped) at the end."""
        if i == len(jobs) or not dl.alive(d):
            skipped += [t for t, _ in jobs[i:]]
            if dl.alive(d) and back is not None:
                dl.switch_track(d, back)
            return finish(took, steps, skipped)
        track, rows = jobs[i]

        def next_one(ok, n=None, cc_lost=False):
            """ok: notes came out of Domino; n: Domino steps made (counted even when the track failed half way);
            cc_lost: its CC couldn't go back."""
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
        """Takes a track's notes (rows tick, gate, key, velocity) out of Domino, keeping its other notes and CC;
        done(ok, Domino steps). Domino refuses an empty paste: an emptied stretch reaches on to the next event, or back
        to the one before."""
        if not dl.switch_track(d, track):
            return done(False)
        notes, others = dv.track_notes(d, track), dv.track_others(d, track)
        if notes is None or others is None:
            return done(False)
        code = lambda a: a[:, 0].astype(np.int64) * 256 + a[:, 2]  # noqa: E731  (tick + key: keys 0..255)
        gone = np.isin(code(notes), code(taken))
        if int(gone.sum()) < len(taken):
            return done(False)
        kept, a = notes[~gone], int(taken[:, 0].min())
        b = int(taken[:, 0].max()) + 1
        # reach to notes only: a copy never holds Domino's end-of-track event
        ticks = kept[:, 0]
        nxt, prv = ticks[ticks >= b], ticks[ticks < a]
        later = [int(nxt.min())] if len(nxt) else []  # nearest note after and before only
        before = [int(prv.max())] if len(prv) else []
        if not len(kept):  # no note left: whole track cleared, CC put back
            return self.onion_empty(d, track, done)
        at = dl.put_cursor(d, a)
        if at is None:
            return done(False)

        def stuff(lo, hi):
            k = kept[(kept[:, 0] >= lo) & (kept[:, 0] < hi)]
            return k, int(((others >= lo) & (others < hi)).sum())
        k, cc = stuff(at, b)
        if not len(k) and not cc:
            if later:  # nothing in the stretch: reach on to the next note
                b = later[0] + 1
            else:
                at = dl.put_cursor(d, before[-1])
                if at is None:
                    return done(False)
            k, cc = stuff(at, b)
        if not cc:
            return self.onion_paste(d, k, at, b, [], done, track)
        there = []  # CC: only a Domino copy carries them exactly

        def copied(got, ppq, _start):
            if got is None or ppq != self.app.ppq or not dl.alive(d):
                return done(False)
            rides = sorted(((int(t), 0, 0, 0, (tag, body)) for t, _c, tag, body in there if at <= t < b),
                           key=lambda e: e[0])
            if len(rides) != cc:  # CC count differs from the copy: left alone
                return done(False)
            now = dl.put_cursor(d, at)
            if now != at:
                return done(False)
            self.onion_paste(d, k, at, b, rides, done, track)

        def guarded(got, ppq, start):  # a failure leaves the track alone
            try:
                copied(got, ppq, start)
            except Exception:
                self.log_once("_onion_log", "(Draw on Domino: onion skin)")
                done(False)
        dl.Copy(self.bar, d, guarded, whole=True, passengers=there)

    def onion_empty(self, d, track, done):
        """Clears a track whose notes were all taken, then pastes its CC back; done(ok, steps)."""
        there = []

        def copied(got, ppq, _start):
            if got is None or ppq != self.app.ppq or not dl.alive(d):
                return done(False)
            dl.command(d, dl.SELECT_ALL)
            dl.command(d, dl.DELETE)
            left = dv.track_notes(d, track)
            if left is None or len(left):
                return done(False, 1)  # one Domino step made: counted for undo
            if not there:
                return done(True, 1)
            events = sorted(((int(t), tag, body) for t, _c, tag, body in there), key=lambda e: e[0])
            at = dl.put_cursor(d, events[0][0])
            if at is None:
                return done(True, 1, True)  # notes out, CC not back: said; Ctrl+Z restores them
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
        """Substitute Paste of kept notes and rides over [at, end) on the current track; track is checked first."""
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
        else:  # only CC left: paste them alone
            raw = events_clip(ppq, [(t, e[0], e[1]) for t, _a, _b, _c, e in rides], at, end - at)
        dl.Paste(self.bar, d, raw, lambda ok, why: done(ok), cmd=dl.SWAP_PASTE,
                 where=(track, at) if track is not None else None)

    def put_back(self, d, jobs, step, back, i=0):
        """Pastes the Take's CC back into Domino track by track, then the current track back; jobs = [(track, [(tick,
        tag, body)])]."""
        if i == len(jobs) or not dl.alive(d):
            if dl.alive(d):
                if back is not None:
                    dl.switch_track(d, back)
                if getattr(self, "_keys_after", False):  # a Take hands the keyboard back to Spiderweb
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
        """{copied track: Domino track} from the tracks holding selected notes, read before Take's Delete; None =
        unreadable or counts differ."""
        got = dv.song_tracks(d)
        if got is None or not len(rows):
            return None
        copied, counts = np.unique(rows[:, 4], return_counts=True)
        # stop at as many tracks as were copied; with one copied track, try the current track first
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
        """Where Domino's copy really starts (its first selected note's place, not its cursor: Select All copies from
        elsewhere), else start."""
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
        """Shapes alive in Domino whose notes were all taken -> (their records, rows left); src: sources()."""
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
            picks, picked = [], set()  # a set: a list made the lookup quadratic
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
        """Bake: remembered shapes with a selected note in Domino (asleep ones: where they last were) become plain
        notes."""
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
        """Flip picked shapes here, else Domino's selection via Take + flip + Send (user 2026-11-06; two Domino undo
        steps)."""
        app = self.app
        if app.sels:
            return app.flip(sideways)
        if self.busy or self.overlay.domino is None:
            return
        self.quick = {"steps": [], "shapes": []}

        def flipped(made):
            if self.quick is None:
                return
            self.quick["shapes"] = made
            self.quick["steps"].append(app.undo_stack[-1])
            n = len(app.shapes)
            app.select_many(range(n - len(made), n), n - 1)
            app.flip(sideways)  # flipped together, as Domino flips a selection
            self.quick["steps"].append(app.undo_stack[-1])
            self.queue(list(made))
        self.take(then=flipped)

    # --- undo: steps that changed Domino too ---
    def link(self, step, steps=1):
        """Marks a step as having changed Domino; steps = Domino undo steps it made (0 = none), or (steps, Domino)."""
        if not isinstance(steps, tuple):
            steps = (steps, self.job or self.overlay.domino)
        self.linked.append(step)
        self.domino_steps[id(step)] = steps

    def nothing_to_redo(self):
        """True when every step made here is redone already: nothing to redo anywhere (user 2026-11-22: Ctrl+Y must not
        pass into Domino)."""
        app = self.app
        return not app.redo_stack and any(id(s) not in self.before for s in app.undo_stack)

    def undo_step(self, redo):
        """Undo / redo of the next step; a step that changed Domino too is undone there as well. True = handled here."""
        app, d = self.app, self.overlay.domino
        stack = app.redo_stack if redo else app.undo_stack
        if redo and self.nothing_to_redo():
            return True
        if not stack or id(stack[-1]) in self.before:  # nothing of ours next: Domino's own Undo / Redo instead (user
            # 2026-11-06: hidden project shapes never change)
            if d is not None and not self.busy and dl.alive(d) and not dl.busy(d):
                dl.command(d, dl.REDO if redo else dl.UNDO)
                self._own = time.monotonic()
            return True
        if not any(stack[-1] is s for s in self.linked):
            return False
        if self.busy:
            return True  # a send or Take is going on: undo waits
        old = stack[-1]
        steps, d = self.domino_steps.get(id(old), (1, d))  # the Domino that step changed
        gone = not dl.alive(d)
        if not gone and steps and dl.busy(d):  # Domino has a window or menu open: undo waits
            self.say(tr("companion.undo_busy"), warn=True)
            return True
        app.redo() if redo else app.undo()
        new = (app.undo_stack if redo else app.redo_stack)[-1:]
        if not new or old is new[0]:
            return True
        self.domino_steps.pop(id(old), None)
        if gone:  # Domino gone: the shape comes back here, Domino untouched
            self.linked = [s for s in self.linked if s is not old]
            self.say(tr("companion.undo_gone"), warn=True)
            self._gen = (app.shapes_gen, time.monotonic())
            return True
        was = dl.front_window()
        now = dv.song_tracks(d) if steps > 1 else None
        for _ in range(steps):
            dl.command(d, dl.REDO if redo else dl.UNDO)
        if now is not None:  # undo can move Domino's track: put it back
            dl.switch_track(d, now[0])
        dl.give_back(d, was)
        self._own = time.monotonic()
        self.linked = [s for s in self.linked if s is not old] + new
        self.domino_steps[id(new[0])] = (steps, d)
        self.pending = []  # a given-back shape stays on the overlay until Send
        self._gen = (app.shapes_gen, time.monotonic())
        return True

    def check_unlink(self, d):
        """Each tick: unlinks when the user changed Domino's song (an edit or its own Undo), not when Domino is only in
        front (user 2026-11-22); unreadable song: in front = unlinked."""
        if not self.linked:
            self._song_seen = None
            return
        now = time.monotonic()
        if self.busy:  # our own click gives Domino the keyboard: not the user
            self._own = now
        if self.busy or now - self._own <= 0.6:
            self._song_seen = "stale"  # read again after our action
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
        # song reads paced by their own cost (10 M notes: ~40 ms each)
        self._song_every = max(self.LOOK_SONG_S, 8 * (time.monotonic() - now))
        if mark is None or mark != self._song_seen:
            self.unlink()

    LOOK_SONG_S = 0.1
    _song_look = 0.0
    _song_every = LOOK_SONG_S

    def unlink(self):
        """Domino was used: its own Ctrl+Z takes over; our steps that changed Domino leave the history."""
        app = self.app
        # steps up to the last Domino-changing one go too (their shapes are in Domino now)
        last = max((i for i, s in enumerate(app.undo_stack) if any(s is x for x in self.linked)), default=-1)
        app.undo_stack[:] = [s for i, s in enumerate(app.undo_stack)
                             if id(s) in self.before or i > last and not any(s is x for x in self.linked)]
        if self.linked:  # redo steps made here go too
            app.redo_stack[:] = [s for s in app.redo_stack if id(s) in self.before]
        self.linked = []
        app.sync_history(force=True)

    def drop_own_steps(self):
        """Back to the main window: our steps leave the history (their shapes are in Domino, its own undo has them)."""
        app = self.app
        for stack in (app.undo_stack, app.redo_stack):
            stack[:] = [s for s in stack if id(s) in self.before]
        self.linked = []
        app.sync_history(force=True)

    def say(self, text, warn=False):
        """Shows text on the bar for a moment (warn = warning colour)."""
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
        """Max width of a message: the buttons' width, so a long one wraps."""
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
        if reason is None and d is not None and d.forced:  # Try anyway: shown in red while it's on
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
            self.bar.withdraw()  # Domino minimised: the bar hides too
        else:
            self.status.configure(text=tr("companion.state_" + reason.replace(" ", "_")), wraplength=self.note_room(),
                                  foreground=look.WARN)
            if not self.status.winfo_manager():
                self.status.pack(anchor="w", before=self.said if self.said.winfo_manager() else None)
            self.sync_notes()
            self.show_bar()
            if reason == "unknown build":  # offer Try anyway for an unknown build
                self.app.after_idle(self.offer_force)  # once per build

    def offer_force(self):
        if self.app.companion is not self:
            return
        odd = [d.key for d in dv.find_all() if dv.can_force(d)]
        skip = set(self._offered)
        self._offered.update(odd)
        if unknown_build(self.app, parent=self.bar, skip=skip | {None}):
            self.overlay._found_at = -dov.FIND_MS  # look again at once

    # --- back to the main window ---
    def stop(self, now=False):
        """Bar's Spiderweb: finishes what's drawn here, sending waiting shapes first; now = at once."""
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
        """Back to the main window once nothing goes into Domino any more."""
        since = since or time.monotonic()
        # wait past a paste's 120 s give-up, or a late paste leaves the shape in Domino and the project
        if (self.busy or self.ready) and time.monotonic() - since < LEAVE_WAIT_S:
            self.bar.after(40, lambda: self.leave_when_done(since))
            return
        self.finish_stop()

    def finish_stop(self):
        app = self.app
        try:  # save remembered shapes before leaving
            self.save_now()
        except Exception:  # anything else is logged; leaving goes on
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
        self.take_off(now=True)  # shapes in Domino already: none left as project shapes
        # project shapes made no notes meanwhile; remade below
        hidden = any(not sh.get(MARK) for sh in app.shapes)
        for sh in app.shapes:  # unsent shapes become normal project shapes
            sh.pop(MARK, None)
            sh.pop(WAIT, None)
        self.drop_own_steps()  # Domino's own undo keeps what went into it
        for w in self.adopted:  # back to their main window
            try:
                w.transient(app)
            except tk.TclError:
                pass
        for name in ("stir_window", "sustain_window"):  # the bar's windows: closed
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
        app.track_view()  # project shapes shown again
        remade = False
        if self.old_ppq is not None and app.pvar["ppq"].get() != self.old_ppq:  # project PPQ back
            app.pvar["ppq"].set(self.old_ppq)
            app.on_project_change(True, ppq_done=True)
            remade = True
        if self.old_keys is not None and app.keys_var.get() != self.old_keys:  # project keys back
            app.keys_var.set(self.old_keys)
            app.on_project_change()
            remade = True
        if hidden and not remade:
            app.shapes_changed(now=True)
        self.picker.close()
        self.overlay.stop()
        self.put_settings_back()  # shape settings box back in the side panel before it shows
        try:
            self.bar.destroy()
        except tk.TclError:
            pass
        app.deiconify()
        self.main_roll.request_redraw()
        self.main_roll.focus_set()
        app.schedule_autosave()  # no autosave meanwhile: it would keep Domino's PPQ


def send_wheel(hwnd, delta, state, x, y):
    """Post a wheel turn (delta) at screen x, y to Domino; Shift / Ctrl as held."""
    if not system.WINDOWS:
        return
    import ctypes
    keys = (0x4 if state & 0x1 else 0) | (0x8 if state & 0x4 else 0)  # Tk state bits -> Windows MK flags.
    w = ((delta & 0xFFFF) << 16) | keys
    lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), 0x020A, ctypes.c_size_t(w), ctypes.c_ssize_t(lp))
