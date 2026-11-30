"""Built-in BASSMIDI's settings (Settings → Sound; the "Settings…" button under MIDI out opens it): soundfont, voice
limit, and lowering the voice limit by itself while the synth is overloaded (off to start). Overload watches the
synth while it plays: when it can't make the sound as fast as it plays (busy spam), part of the sound goes missing
(stops, crackles); the red text next to the Settings button says so. Program settings, not the project's: no undo,
saved in user/settings.ini [sound]."""

import collections
import threading
import time
from tkinter import ttk

from files import speed
from files.lang import tr
from files.synth import RATE
from window import look
from window.font_list import FontList
from window.hz_preview import VOICES
from window.widgets import Scrub, Tooltip, keep_width, traced

STOP_WAIT_S = 0.1 # (Overload.stop waits this long for its thread at most)

# fn called when var changes, for as long as widget lives (Settings opened again = a new row: the old one's watch goes
# with it, hunt 2026-10-29: they piled up)
follow = traced


def open_builtin_settings(app):
    """The "Settings…" button under MIDI out: the Settings window on its Sound tab (user, 2026-10-11)."""
    from window.settings_window import open_settings
    open_settings(app, "sound")


class BuiltinPanel(ttk.Frame):
    """Built-in BASSMIDI's settings in Settings → Sound, shown only while it's the MIDI out (app.builtin_window
    while the Settings window is open)."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        box = self
        box.columnconfigure(1, weight=1)
        r = 0

        ttk.Label(box, text=tr("ps.fonts")).grid(row=r, column=0, sticky="nw", padx=(0, 8), pady=3)
        self.fonts = FontList(box, app)  # (shared with the Hz bass preview)
        self.fonts.grid(row=r, column=1, columnspan=2, sticky="ew", pady=3)
        r += 1
        # (31-EDO's channel 10, every MIDI out that plays 31-EDO: user 2026-11-10)
        c = ttk.Checkbutton(box, text=tr("bs.edo10_piano"), variable=app.edo10_piano, command=app.on_edo10_piano,
                            takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("bs.edo10_piano_tip"))
        r += 1
        r = self.edo_tuning_row(r)
        first = set(box.grid_slaves())  # (rows from here on: Built-in BASSMIDI's own)

        lb = ttk.Label(box, text=tr("ps.voices"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        e = app.voices_entry = ttk.Entry(box, textvariable=app.voices_var, width=8)
        e.grid(row=r, column=1, sticky="w", pady=3)
        e.bind("<Return>", lambda ev: (app.on_play_voices(), "break")[1])
        e.bind("<FocusOut>", lambda ev: app.on_play_voices())
        Scrub(app, [(e, app.voices_var, app.on_play_voices)], (50, 500, 1), *VOICES, label=lb, no_undo=True)
        Tooltip(e, tr("app.voices_tip"))
        Tooltip(lb, tr("app.voices_tip"))
        r += 1

        from window.app_playback import GROUP_MOST
        lb = ttk.Label(box, text=tr("bs.synths"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        e = app.synths_entry = ttk.Entry(box, textvariable=app.synths_var, width=8)
        e.grid(row=r, column=1, sticky="w", pady=3)
        e.bind("<Return>", lambda ev: (app.on_loaded_synths(), "break")[1])
        e.bind("<FocusOut>", lambda ev: app.on_loaded_synths())
        Scrub(app, [(e, app.synths_var, app.on_loaded_synths)], (1, 4, 1), 1, GROUP_MOST, label=lb, no_undo=True)
        Tooltip(e, tr("bs.synths_tip"))
        Tooltip(lb, tr("bs.synths_tip"))
        r += 1

        c = ttk.Checkbutton(box, text=tr("bs.guard"), variable=app.play_guard, command=app.on_play_guard,
                            takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("bs.guard_tip"))
        r += 1

        c = ttk.Checkbutton(box, text=tr("bs.slow_down"), variable=app.slow_builtin, command=app.on_slow_down,
                            takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("bs.slow_down_tip"))
        r += 1

        r = self.builtin_limiter_rows(r)
        self.bass_rows = [w for w in box.grid_slaves() if w not in first]
        r = self.kestrel_rows(r)
        r = self.ahead_rows(r)

        self.state = ttk.Label(box, text="", foreground=look.ERROR)
        self.state.grid(row=r, column=1, columnspan=2, sticky="w", pady=(3, 0))

        self.refresh()

    def grey_ceiling(self, var, entry):
        """Kestrel's / Rendered ahead's Ceiling box greyed while its Limiter is Off (user 2026-11-30; their OmniMIDI =
        Kestrel's Omni, its brickwall at the ceiling: used)."""
        from files.synth import LIMIT_OFF

        def show(*_):
            if entry.winfo_exists():
                entry.state(["!disabled"] if var.get() != LIMIT_OFF else ["disabled"])
        follow(entry, var, show)
        show()

    def builtin_limiter_rows(self, r):
        """Built-in BASSMIDI's Limiter list + Ceiling (user 2026-11-30: Kestrel's list, + OmniMIDI; heard at once).
        All three on = Kestrel's stage (OmniMIDI = its Omni, with the ceiling); the Ceiling box greyed for Off, and
        wherever our own OmniMIDI plays instead (no stage / older connector: full volume)."""
        from files.kestrel import DECIMALS
        from files.synth import LIMIT_BALANCED, LIMIT_BRICKWALL, LIMITER_ORDER, stage_ready
        app, box = self.app, self
        tip = tr("bs.limiter_tip")
        from files.kestrel import linked_here, omni_here
        from files.synth import LIMIT_OMNI
        ready = stage_ready()
        omni_ok = ready and omni_here()  # (an older connector: OmniMIDI = our own, no ceiling)
        if not ready:
            tip += tr("bs.limiter_fallback")
        if speed.without_loops():
            tip += tr("bs.limiter_slow")
        lb = ttk.Label(box, text=tr("ks.limiter"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        order = list(LIMITER_ORDER)
        cb = ttk.Combobox(box, values=[tr(f"ks.limiter_{i}") for i in order], state="readonly", width=18)
        cb.grid(row=r, column=1, sticky="w", pady=3)
        Tooltip(cb, tip)
        Tooltip(lb, tip)
        r += 1

        lb2 = ttk.Label(box, text=tr("ks.ceiling"))
        lb2.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        row = ttk.Frame(box)
        row.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        e = app.play_ceiling_entry = ttk.Entry(row, textvariable=app.play_ceiling, width=8)
        e.pack(side="left")
        e.bind("<Return>", lambda ev: (app.on_play_ceiling(), "break")[1])
        e.bind("<FocusOut>", lambda ev: app.on_play_ceiling())
        Scrub(app, [(e, app.play_ceiling, app.on_play_ceiling)], (0.5, 3, 0.1), *DECIMALS["ceiling_db"], label=lb2,
              no_undo=True)
        ttk.Label(row, text=tr("ks.ceiling_unit")).pack(side="left", padx=(4, 0))
        # (Balanced / Brickwall can't run here = OmniMIDI plays: the box greyed with the reason, hunt 2026-11-30)
        ctip = tr("bs.ceiling_tip") + ("" if ready else tr("bs.limiter_fallback"))
        Tooltip(e, ctip)
        Tooltip(lb2, ctip)
        r += 1
        # (our own OmniMIDI, without Kestrel's: both sides together always, no tick)
        r = self.linked_tick(r, "builtin", app.play_omni_linked, app.on_play_limiter, app.play_limiter,
                             lambda: omni_ok and linked_here(), "bs.omni_linked_tip")

        def show(*_):
            if not cb.winfo_exists():
                return
            cb.current(order.index(app.play_limiter.get()))
            mode = app.play_limiter.get()
            on = ready and (mode in (LIMIT_BALANCED, LIMIT_BRICKWALL) or (mode == LIMIT_OMNI and omni_ok))
            e.state(["!disabled"] if on else ["disabled"])

        def picked(ev=None):
            app.play_limiter.set(order[cb.current()])  # (by place: translated names)
            app.on_play_limiter()
        cb.bind("<<ComboboxSelected>>", picked)
        follow(cb, app.play_limiter, show)
        show()
        return r

    def edo_tuning_row(self, r):
        """31-EDO tuning (user 2026-11-12; every MIDI out that plays 31-EDO): "C pinned" (default, today's sound) or
        "A =" [Hz] with a line saying 440 Hz is the usual one; the box shows only with "A =" picked."""
        from files.playback import EDO_A_RANGE
        app, box = self.app, self
        lb = ttk.Label(box, text=tr("bs.edo_tuning"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        row = ttk.Frame(box)
        row.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        cb = self.edo_tuning_box = ttk.Combobox(row, values=[tr("bs.edo_tuning_c"), tr("bs.edo_tuning_a")],
                                                state="readonly", width=24)
        cb.pack(side="left")
        part = ttk.Frame(row)  # (the Hz box + its unit: shown with "A =")
        e = self.edo_a_entry = ttk.Entry(part, textvariable=app.edo_a_var, width=7)
        e.pack(side="left")
        ttk.Label(part, text=tr("bs.edo_tuning_hz")).pack(side="left", padx=(4, 0))
        e.bind("<Return>", lambda ev: (app.on_edo_tuning(), "break")[1])
        e.bind("<FocusOut>", lambda ev: app.on_edo_tuning())
        Scrub(app, [(e, app.edo_a_var, app.on_edo_tuning)], (1, 10, 0.1), *EDO_A_RANGE, label=lb, no_undo=True)
        hint = ttk.Label(box, text=tr("bs.edo_tuning_hint"), foreground=look.HINT, font=look.font(8),
                         wraplength=round(320 * app.scale), justify="left")

        def show(*_):
            if not cb.winfo_exists():
                return
            on = app.edo_pin_a.get()
            cb.current(1 if on else 0)
            if on:
                part.pack(side="left", padx=(6, 0))
                hint.grid(row=r + 1, column=1, columnspan=2, sticky="w", pady=(0, 3))
            else:
                part.pack_forget()
                hint.grid_remove()

        def picked(ev=None):
            app.edo_pin_a.set(cb.current() == 1)  # (by place: translated names)
            app.on_edo_tuning()
        cb.bind("<<ComboboxSelected>>", picked)
        follow(cb, app.edo_pin_a, show)
        show()
        for w in (cb, lb, e):
            Tooltip(w, tr("bs.edo_tuning_tip"))
        return r + 2

    def kestrel_rows(self, r):
        """Kestrel (GPU)'s own rows (shown instead of Built-in BASSMIDI's while it's the MIDI out; the soundfont
        list is shared): Max voices, Lower it by itself, Block size, Limiter, DC blocker, its version."""
        from files import kestrel
        app, box = self.app, self
        vars_ = app.kestrel_vars
        before = set(box.grid_slaves())
        lb = ttk.Label(box, text=tr("ks.voices"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        row = ttk.Frame(box)  # (the box + its Default button side by side)
        row.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        e = app.kestrel_voices_entry = ttk.Entry(row, textvariable=vars_["voices"], width=10)
        e.pack(side="left")
        e.bind("<Return>", lambda ev: (app.on_kestrel_opt("voices"), "break")[1])
        e.bind("<FocusOut>", lambda ev: app.on_kestrel_opt("voices"))
        Scrub(app, [(e, vars_["voices"], lambda: app.on_kestrel_opt("voices"))], (65536, 1048576, 1024),
              *kestrel.VOICES_RANGE, label=lb, no_undo=True)
        Tooltip(e, tr("ks.voices_tip"))
        Tooltip(lb, tr("ks.voices_tip"))

        def default():  # (this box only: user 2026-10-28, never mistaken for resetting every setting)
            vars_["voices"].set(str(kestrel.LIVE_VOICES))
            app.on_kestrel_opt("voices")
        b = ttk.Button(row, text=tr("ks.voices_default"), command=default, takefocus=False)
        b.pack(side="left", padx=(6, 0))
        Tooltip(b, tr("ks.voices_default_tip", n=f"{kestrel.LIVE_VOICES:,}"))
        r += 1

        c = ttk.Checkbutton(box, text=tr("ks.lower"), variable=vars_["lower"],
                            command=lambda: app.on_kestrel_opt("lower"), takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("ks.lower_tip"))
        r += 1

        c = ttk.Checkbutton(box, text=tr("ks.slow_down"), variable=app.slow_kestrel, command=app.on_slow_down,
                            takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("ks.slow_down_tip"))
        r += 1

        lb = ttk.Label(box, text=tr("ks.block"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        names = [tr("ks.block_n", n=b, ms=f"{b / kestrel.RATE * 1000:.0f}") for b in kestrel.BLOCKS]
        cb = ttk.Combobox(box, values=names, state="readonly", width=14)
        cb.current(vars_["block"].get())
        cb.grid(row=r, column=1, sticky="w", pady=3)

        def picked(ev=None):
            vars_["block"].set(cb.current())  # (by place: translated names)
            app.on_kestrel_opt("block")
        cb.bind("<<ComboboxSelected>>", picked)
        follow(cb, vars_["block"], lambda *a: cb.winfo_exists() and cb.current(vars_["block"].get()))
        Tooltip(cb, tr("ks.block_tip"))
        Tooltip(lb, tr("ks.block_tip"))
        r += 1

        # (user 2026-11-02, Kestrel 1.4.0: Limiter a list, Balanced first; its ceiling in dB, "-1" typed as is)
        r = self.choice_row(r, "limiter", "ks.limiter", order=kestrel.LIMITER_ORDER)
        r = self.number_row(r, "ceiling_db", "ks.ceiling", kestrel.DECIMALS["ceiling_db"], unit=tr("ks.ceiling_unit"),
                            steps=(0.5, 3, 0.1))
        self.grey_ceiling(vars_["limiter"], app.kestrel_entries["ceiling_db"])
        r = self.linked_tick(r, "kestrel", vars_["omni_linked"], lambda: app.on_kestrel_opt("omni_linked"),
                             vars_["limiter"], kestrel.linked_here, "ks.omni_linked_tip")
        c = ttk.Checkbutton(box, text=tr("ks.dc"), variable=vars_["dc_blocker"],
                            command=lambda: app.on_kestrel_opt("dc_blocker"), takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("ks.dc_tip"))
        r += 1

        # (13g, user 2026-10-29; When voices run out, Release floor + an Advanced fold were here too: removed as
        # player settings, files/kestrel.py KESTREL_DEFAULTS says how to bring one back)
        r = self.card_row(r)
        r = self.choice_row(r, "interpolation", "ks.interp")
        r = self.number_row(r, "min_velocity", "ks.min_vel", (0, 127))

        v = kestrel.version()
        hint = ttk.Label(box, text=tr("ks.next_play") + ("\n" + tr("ks.version", v=v) if v else ""),
                         foreground=look.HINT, font=look.font(8), wraplength=round(320 * app.scale), justify="left")
        hint.grid(row=r, column=1, columnspan=2, sticky="w", pady=(2, 0))
        r += 1
        self.k_rows = [w for w in box.grid_slaves() if w not in before]
        return r

    def ahead_rows(self, r):
        """Rendered ahead's own rows (files/render_ahead.py; the soundfont list shared): Engine, Render ahead
        (seconds), Slow down to keep up."""
        from files import render_ahead
        app, box = self.app, self
        before = set(box.grid_slaves())
        lb = ttk.Label(box, text=tr("ra.engine"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        here = render_ahead.engines()
        cb = ttk.Combobox(box, values=[tr("ra.engine_" + k) for k in here], state="readonly", width=26)
        cb.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        keep_width(cb)

        def show(*_):
            if cb.winfo_exists():
                cb.current(here.index(render_ahead.engine_used(app.ahead_engine.get())))

        def picked(ev=None):
            app.ahead_engine.set(here[cb.current()])  # (by place: translated names)
            app.on_ahead_opt()
            self.show_for("ahead")  # (the engine's own rows)
        cb.bind("<<ComboboxSelected>>", picked)
        follow(cb, app.ahead_engine, show)
        show()
        Tooltip(cb, tr("ra.engine_tip"))
        Tooltip(lb, tr("ra.engine_tip"))
        self.ahead_engine_box = cb
        r += 1

        self.a_keyed = {}

        def keyed(key, make):
            nonlocal r
            had = set(box.grid_slaves())
            r = make(r)
            self.a_keyed[key] = [w for w in box.grid_slaves() if w not in had]

        def exact_row(r):
            """(Merlin only, user 2026-11-03) Kestrel where Merlin isn't exact (off = speed first) + a warning line
            while several soundfonts are stacked (those go to Kestrel either way)."""
            c = ttk.Checkbutton(box, text=tr("ra.exact"), variable=app.ahead_vars["exact"],
                                command=lambda: app.on_ahead_opt("exact"), takefocus=False)
            c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
            Tooltip(c, tr("ra.exact_tip"))
            note = self.ahead_fonts_note = ttk.Label(box, text=tr("ra.fonts_note"), foreground=look.WARN,
                                                     wraplength=round(320 * app.scale), justify="left")
            note.grid(row=r + 1, column=1, columnspan=2, sticky="w", pady=(0, 3))
            return r + 2
        keyed("exact", exact_row)
        self.fonts.on_put = self.sync_fonts_note

        lb = ttk.Label(box, text=tr("ra.seconds"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        row = ttk.Frame(box)
        row.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        e = app.ahead_entry = ttk.Entry(row, textvariable=app.ahead_var, width=8)
        e.pack(side="left")
        e.bind("<Return>", lambda ev: (app.on_ahead_seconds(), "break")[1])
        e.bind("<FocusOut>", lambda ev: app.on_ahead_seconds())
        Scrub(app, [(e, app.ahead_var, app.on_ahead_seconds)], (5, 30, 1), *render_ahead.SECONDS, label=lb,
              no_undo=True)
        ttk.Label(row, text=tr("unit.seconds")).pack(side="left", padx=(4, 0))
        Tooltip(e, tr("ra.seconds_tip"))
        Tooltip(lb, tr("ra.seconds_tip"))
        r += 1

        c = ttk.Checkbutton(box, text=tr("ra.slow_down"), variable=app.slow_ahead, command=app.on_ahead_opt,
                            takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("ra.slow_down_tip"))
        r += 1
        c = ttk.Checkbutton(box, text=tr("ra.while_stopped"), variable=app.ahead_vars["while_stopped"],
                            command=lambda: app.on_ahead_opt("while_stopped"), takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr("ra.while_stopped_tip"))
        r += 1

        # R1b: the engine's own rows (render_ahead.ROWS: only the picked engine's show)
        from files.kestrel import LIMITER_ORDER, VOICES_RANGE, linked_here
        from window.hz_preview import VOICES as BASS_RANGE
        keyed("card", lambda r: self.card_row(r, tip="ra.card_tip"))
        keyed("voices", lambda r: self.number_row(r, "voices", "ks.voices", VOICES_RANGE, steps=(65536, 1048576, 1024),
                                                  ahead=True, tip="ra.voices_tip"))
        keyed("bass_voices", lambda r: self.number_row(r, "bass_voices", "ps.voices", BASS_RANGE, steps=(50, 500, 1),
                                                       ahead=True, tip="ra.bass_voices_tip"))
        def lower_row(r):
            c = ttk.Checkbutton(box, text=tr("ra.lower"), variable=app.ahead_vars["lower"],
                                command=lambda: app.on_ahead_opt("lower"), takefocus=False)
            c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
            Tooltip(c, tr("ra.lower_tip"))
            return r + 1
        keyed("lower", lower_row)
        keyed("block", self.ahead_block_row)
        keyed("interpolation", lambda r: self.choice_row(r, "interpolation", "ks.interp", ahead=True,
                                                         tip="ra.interp_tip"))
        keyed("min_velocity", lambda r: self.number_row(r, "min_velocity", "ks.min_vel", (0, 127), ahead=True,
                                                        tip="ra.min_vel_tip"))
        keyed("limiter", lambda r: self.choice_row(r, "limiter", "ks.limiter", order=LIMITER_ORDER, ahead=True,
                                                   tip="ra.limiter_tip"))
        keyed("ceiling_db", lambda r: self.number_row(r, "ceiling_db", "ks.ceiling", (-24.0, 0.0),
                                                      unit=tr("ks.ceiling_unit"), steps=(0.5, 3, 0.1), ahead=True,
                                                      tip="ks.ceiling_tip"))
        self.grey_ceiling(app.ahead_vars["limiter"], app.ahead_entries["ceiling_db"])
        keyed("omni_linked", lambda r: self.linked_tick(r, "ahead", app.ahead_vars["omni_linked"],
                                                        lambda: app.on_ahead_opt("omni_linked"),
                                                        app.ahead_vars["limiter"], linked_here,
                                                        "ra.omni_linked_tip"))

        def dc_row(r):  # (user 2026-11-04: beside its limiter, as Kestrel's own)
            c = ttk.Checkbutton(box, text=tr("ks.dc"), variable=app.ahead_vars["dc_blocker"],
                                command=lambda: app.on_ahead_opt("dc_blocker"), takefocus=False)
            c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
            Tooltip(c, tr("ks.dc_tip"))
            return r + 1
        keyed("dc_blocker", dc_row)
        self.a_rows = [w for w in box.grid_slaves() if w not in before]
        return r

    def ahead_block_row(self, r):
        """Rendered ahead's Block size (render_ahead.BLOCKS, bigger than live play's: nothing has to sound at once)."""
        from files import kestrel, render_ahead
        app, box = self.app, self
        var = app.ahead_vars["block"]
        lb = ttk.Label(box, text=tr("ks.block"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        cb = ttk.Combobox(box, values=[tr("ks.block_n", n=b, ms=f"{b / kestrel.RATE * 1000:.0f}")
                                       for b in render_ahead.BLOCKS], state="readonly", width=14)
        cb.current(var.get())
        cb.grid(row=r, column=1, sticky="w", pady=3)

        def picked(ev=None):
            var.set(cb.current())  # (by place)
            app.on_ahead_opt("block")
        cb.bind("<<ComboboxSelected>>", picked)
        follow(cb, var, lambda *a: cb.winfo_exists() and cb.current(var.get()))
        Tooltip(cb, tr("ra.block_tip"))
        Tooltip(lb, tr("ra.block_tip"))
        return r + 1

    def card_row(self, r, tip="ks.card_tip"):
        """Graphics card: Automatic + the cards Kestrel can play on (asked on a thread the first time: up to a
        second); a saved card not found now still shows (Play goes back to Automatic and says so). Rendered ahead
        has a row of its own on the same setting (shared, user 2026-11-02)."""
        from files import kestrel
        app, box = self.app, self
        var = app.kestrel_vars["card"]
        lb = ttk.Label(box, text=tr("ks.card"))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        cb = keep_width(ttk.Combobox(box, state="readonly", width=34))
        cb.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(cb, tr(tip))
        Tooltip(lb, tr(tip))
        ids = []

        def fill(found):
            if not cb.winfo_exists():
                return
            ids[:] = [""] + [kestrel.card_id(n, b) for n, b, _ in (found or [])]
            if var.get() not in ids:
                ids.append(var.get())
            names = [kestrel.card_name(c) or tr("ks.card_auto") for c in ids]
            # (a long laptop card's name whole: hunt 2026-10-29; letters + room for the arrow, at most 70)
            cb.config(values=names, width=min(70, max(34, max(len(n) for n in names) + 4)))
            cb.current(ids.index(var.get()))

        def picked(ev=None):
            if ids:
                var.set(ids[cb.current()])
                app.on_kestrel_opt("card")
        cb.bind("<<ComboboxSelected>>", picked)
        follow(cb, var, lambda *a: ids and cb.winfo_exists() and fill(kestrel.seen_cards()))
        if kestrel.seen_cards() is not None:
            fill(kestrel.seen_cards())
        else:
            cb.set(tr("ks.card_looking"))
            got = []
            threading.Thread(target=lambda: got.append(kestrel.cards()), daemon=True).start()

            def wait():
                if got:
                    fill(got[0])
                elif kestrel.cards_given_up():  # (stuck in the drivers: Automatic only, never "Looking…" forever)
                    fill(None)
                elif cb.winfo_exists():
                    cb.after(50, wait)
            cb.after(50, wait)
        return r + 1

    def choice_row(self, r, key, text, order=None, ahead=False, tip=None):
        """A dropdown row of Kestrel's choices (kestrel.CHOICES; texts text_0, text_1...; order = the places shown,
        Kestrel's usual first). ahead = Rendered ahead's own setting of that name (app.ahead_vars)."""
        from files.kestrel import CHOICES
        app, box = self.app, self
        var = (app.ahead_vars if ahead else app.kestrel_vars)[key]
        changed = (lambda: app.on_ahead_opt(key)) if ahead else (lambda: app.on_kestrel_opt(key))
        order = list(order or range(CHOICES[key]))
        lb = ttk.Label(box, text=tr(text))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        cb = ttk.Combobox(box, values=[tr(f"{text}_{i}") for i in order], state="readonly", width=18)
        cb.current(order.index(var.get()))
        cb.grid(row=r, column=1, sticky="w", pady=3)

        def picked(ev=None):
            var.set(order[cb.current()])  # (by place: translated names)
            changed()
        cb.bind("<<ComboboxSelected>>", picked)
        follow(cb, var, lambda *a: cb.winfo_exists() and cb.current(order.index(var.get())))
        Tooltip(cb, tr(tip or text + "_tip"))
        Tooltip(lb, tr(tip or text + "_tip"))
        return r + 1

    def number_row(self, r, key, text, span, unit=None, steps=(1, 10, 1), ahead=False, tip=None):
        """A number box row (whole numbers in span, kestrel.RANGES; decimals in kestrel.DECIMALS) with its unit after
        it. ahead = Rendered ahead's own setting of that name (app.ahead_vars)."""
        app, box = self.app, self
        var = (app.ahead_vars if ahead else app.kestrel_vars)[key]
        changed = (lambda: app.on_ahead_opt(key)) if ahead else (lambda: app.on_kestrel_opt(key))
        lb = ttk.Label(box, text=tr(text))
        lb.grid(row=r, column=0, sticky="w", padx=(0, 8), pady=3)
        row = ttk.Frame(box)
        row.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        e = ttk.Entry(row, textvariable=var, width=8)
        e.pack(side="left")
        if ahead:
            app.ahead_entries[key] = e
        else:
            if not hasattr(app, "kestrel_entries"):
                app.kestrel_entries = {}
            app.kestrel_entries[key] = e
        e.bind("<Return>", lambda ev: (changed(), "break")[1])
        e.bind("<FocusOut>", lambda ev: changed())
        Scrub(app, [(e, var, changed)], steps, *span, label=lb, no_undo=True)
        if unit:
            ttk.Label(row, text=unit).pack(side="left", padx=(4, 0))
        Tooltip(e, tr(tip or text + "_tip"))
        Tooltip(lb, tr(tip or text + "_tip"))
        return r + 1

    def show_for(self, which):
        """The rows of "builtin", "kestrel" or "ahead" (Rendered ahead); True / False = Kestrel's / Built-in's. The
        soundfont list stays."""
        which = {True: "kestrel", False: "builtin"}.get(which, which)
        self.which = which
        for rows, mine in ((self.bass_rows, "builtin"), (self.k_rows, "kestrel"), (self.a_rows, "ahead")):
            for w in rows:
                w.grid() if which == mine else w.grid_remove()
        if which == "ahead":  # (only the picked engine's own rows)
            from files.render_ahead import ROWS, engine_used
            shown = ROWS[engine_used(self.app.ahead_engine.get())]
            for key, rows in self.a_keyed.items():
                for w in rows:
                    w.grid() if key in shown else w.grid_remove()
            self.sync_fonts_note()
        self.sync_linked()

    def linked_tick(self, r, group, var, command, limiter_var, ok, tip):
        """"Link left and right" (user 2026-11-30): OmniMIDI's two sides turned down together, off by
        default (the original turns each down on its own: a busy mix drifts left and right). Shown only while
        OmniMIDI is picked in its group's Limiter list and ok(): Kestrel's OmniMIDI is the one playing (our own
        keeps both sides together always). tip = that place's text, saying when a change is heard (hunt 11-30)."""
        c = ttk.Checkbutton(self, text=tr("ks.omni_linked"), variable=var, command=command, takefocus=False)
        c.grid(row=r, column=1, columnspan=2, sticky="w", pady=3)
        Tooltip(c, tr(tip))
        if not hasattr(self, "linked"):
            self.linked = []
        self.linked.append((c, group, limiter_var, ok))
        follow(c, limiter_var, lambda *a: self.sync_linked())
        return r + 1

    def sync_linked(self):
        from files.synth import LIMIT_OMNI
        for c, group, var, ok in getattr(self, "linked", ()):
            if c.winfo_exists():
                c.grid() if getattr(self, "which", None) == group and var.get() == LIMIT_OMNI and ok() \
                    else c.grid_remove()

    def sync_fonts_note(self):
        """The "several soundfonts: Kestrel makes it" line under Merlin's tick: shown only while it's true."""
        note = getattr(self, "ahead_fonts_note", None)
        if note is None or not note.winfo_exists():
            return
        from files.playback import AHEAD
        from files.render_ahead import ROWS, engine_used
        from window.hz_preview import font_list
        app = self.app
        on = app.midi_device.get() == AHEAD and "exact" in ROWS[engine_used(app.ahead_engine.get())] and \
            len(font_list(app.hz_preview)) > 1
        note.grid() if on else note.grid_remove()

    def take_voices(self):
        """Settings closed (Esc, X) or another MIDI out picked: a voice limit typed without Enter is taken, a wrong
        one goes back to the limit in use."""
        app = self.app
        app.on_play_voices()
        if app.voices_var.get() != str(app.play_voices):
            app.voices_var.set(str(app.play_voices))
        app.on_loaded_synths()
        if app.synths_var.get() != str(app.loaded_synths):
            app.synths_var.set(str(app.loaded_synths))
        app.on_edo_tuning()  # (31-EDO's A typed without Enter)
        app.on_play_ceiling()  # (Built-in's Ceiling the same way)
        app.on_ahead_seconds()
        if app.ahead_var.get() != str(app.ahead_seconds):
            app.ahead_var.set(str(app.ahead_seconds))
        for key in ("voices", "bass_voices", "min_velocity", "ceiling_db"):  # (Rendered ahead's number boxes)
            app.on_ahead_opt(key)
            app.show_ahead_opts(key)
        from files.kestrel import DECIMALS, RANGES
        for key in ("voices", *RANGES, *DECIMALS):  # (Kestrel's number boxes the same way: hunt 2026-10-29, Esc lost them)
            app.on_kestrel_opt(key)
            v = app.kestrel_vars[key]
            shown = f"{app.kestrel_opts[key]:g}" if key in DECIMALS else str(app.kestrel_opts[key])  # ("-1", not "-1.0")
            if v.get() != shown:
                v.set(shown)

    def refresh(self):
        if not self.winfo_exists():
            return
        self.fonts.refresh()
        text = self.app.overload_text
        if self.state.cget("text") != text:
            self.state.config(text=text)


class Overload:
    """Watches Built-in BASSMIDI while it plays, on its own thread (asking BASS can wait while it's busy making
    sound, and the window mustn't). Missing sound = the time passed minus the sound made (BASS plays the stream
    itself: what it couldn't make in time isn't heard). With guard, the voice limit is lowered while sound goes
    missing and raised slowly back to the user's limit once it's quiet again."""
    EVERY = 0.1  # seconds between looks
    WARM = 0.5  # sound missing this soon after playing starts doesn't count (hunt 2026-10-25: a synth just opened
    # loses its first moments; at the first play the limit was lowered and notes cut for 5 s)
    TOO_MUCH = 0.02  # seconds missing within the last second = overloaded (BASS makes sound in pieces: some wobble)
    DROP = 0.85  # the limit is multiplied by this while overloaded and still losing sound...
    DROP_WAIT = 0.3  # ...at most this often (a lower limit takes a moment to show)
    LOWEST = 50  # never lowered below this (a stall more voices can't fix: device unplugged, PC hiccup)
    # Climbing back (user: slowly while still in the spam, else it breaks up every few moments; quickly once free)
    FREE = 0.7  # free = the voices sounding stayed under this share of the limit for the last second...
    QUIET = 0.5  # ...and not overloaded for this long: half the way to the user's limit...
    CLIMB_WAIT = 0.2  # ...this often
    SLOW_QUIET = 5.0  # still busy: seconds not overloaded before the limit goes up...
    RISE = 1.05  # ...by this much a second

    def __init__(self):
        self.thread = None
        self._stop = threading.Event()
        self.text_args = None  # None, ("overloaded",) or ("lowered", the limit in use)
        self.kept = None  # (live, user's limit, limit in use) at the last stop, for a restart that keeps it
        self.load = None  # (13f, Slow down: the synth's last CPU reading / 100, None = none yet)
        self.over = False  # (... and sound missing within the last second, as "Overloaded" judges it)

    @property
    def running(self):
        return self.thread is not None

    def start(self, live, limit, guard, keep=False):
        """keep = playback started again at once (play line moved, new PPQ): goes on from the limit in use."""
        self.stop()
        kept, self.kept = self.kept, None
        self.live, self.limit, self.guard = live, limit, guard
        self.now_limit = limit
        if keep and guard and kept is not None and kept[:2] == (live, limit):
            self.now_limit = kept[2]
        self._sent = limit  # (a stopped synth is always at the user's limit)
        self._new_limit = False
        self.load, self.over = None, False
        self._stop = threading.Event()  # (its own: a thread Stop didn't wait for can't wake up again)
        self.thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self.thread.start()

    def set_limit(self, limit):
        """The user typed another voice limit while playing: it starts again from there. Only the watcher's thread
        sends the limit to the synth while it plays (two senders could leave the wrong one)."""
        self.limit = limit
        self._new_limit = True

    def set_guard(self, on):
        self.guard = on  # (off: the thread puts the user's limit back)

    def stop(self):
        if self.thread is not None:
            self._stop.set()
            self.thread.join(STOP_WAIT_S)  # (asking BASS can wait: the window never waits long for it)
            self.thread = None
            lowered = self.guard and self.now_limit < self.limit
            self.kept = (self.live, self.limit, self.now_limit) if lowered else None
            # (always: the watcher may be inside a slow set_voices that Stop didn't wait for, "_sent" can't be
            # trusted; and that call putting the lowered limit in after this one is answered in _run)
            self.live.set_voices(self.limit)
            self._sent = self.limit
        self.text_args = None

    def _run(self, stop):
        live, clock = self.live, time.perf_counter
        t0, p0 = clock(), live.position()
        began = t0
        lost = collections.deque()  # (time, seconds missing since the look before; negative = sound ran ahead)
        busy = collections.deque()  # (time, voices sounding)
        last_drop = last_climb = last_over = t0
        since_drop = 0.0  # seconds missing since the last drop
        while not stop.wait(self.EVERY):
            t, p = clock(), live.position()
            gone = (t - t0) - (p - p0) / 8 / RATE
            if t - began < self.WARM:
                gone = 0.0
            t0, p0 = t, p
            self.load = live.cpu() / 100  # (Slow down's reading: read here, never on the window's thread)
            lost.append((t, gone))  # (with its sign: a device giving its position in steps evens out)
            while lost[0][0] < t - 1:
                lost.popleft()
            missing = max(0.0, sum(g for _, g in lost))
            busy.append((t, live.voices_playing()))
            while busy[0][0] < t - 1:
                busy.popleft()
            free = max(v for _, v in busy) < self.now_limit * self.FREE
            since_drop += gone
            over = self.over = missing > self.TOO_MUCH  # (Slow down's "broke up" too: a device giving its
            if over:  # position in steps swings both ways, only the sum counts, hunt 2026-10-29)
                last_over = t
            limit = self.limit
            if self._new_limit:
                self._new_limit = False
                self.now_limit = limit
            lowest = min(limit, self.LOWEST)
            if not self.guard:
                self.now_limit = limit
            elif over and since_drop > 0.003 and t - last_drop >= self.DROP_WAIT and self.now_limit > lowest:
                self.now_limit = max(lowest, int(self.now_limit * self.DROP))
                last_drop, since_drop = t, 0.0
            elif self.now_limit >= limit:
                pass
            elif free and t - last_over >= self.QUIET and t - last_climb >= self.CLIMB_WAIT:
                self.now_limit = min(limit, self.now_limit + max(1, (limit - self.now_limit + 1) // 2))
                last_climb = t
            elif t - last_over >= self.SLOW_QUIET and t - max(last_climb, last_drop) >= 1:
                self.now_limit = min(limit, int(self.now_limit * self.RISE) + 1)
                last_climb = t
            if self.now_limit != self._sent and not stop.is_set():
                live.set_voices(self.now_limit)
                if stop.is_set():  # (a Stop that didn't wait for this call: the user's limit goes back after it)
                    if self._stop is stop:
                        live.set_voices(self.limit)
                    return
                self._sent = self.now_limit
            if not self.guard:
                self.text_args = ("overloaded",) if over else None
            elif self.now_limit < limit or over:
                self.text_args = ("lowered", self.now_limit)  # (user: the limit, climbing back once calm)
            else:
                self.text_args = None

    def text(self):
        a = self.text_args
        if a is None:
            return ""
        if a[0] == "overloaded":
            return tr("app.overloaded")
        m = f"{self.limit:,}"  # (of the limit you set, user 2026-10-29)
        return tr("app.overloaded_1", m=m) if a[1] == 1 else tr("app.overloaded_n", n=f"{a[1]:,}", m=m)
