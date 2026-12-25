"""The side panel's Recolour row, under Colours (notes/recolour.py): which colour each note of a shape has, its notes
kept where they are. Shares… opens window/shares_window.py."""

import tkinter as tk
import weakref
from tkinter import ttk

import numpy as np

from files.lang import tr
from files.mathexpr import calc, fmt
from notes.custom import ROUND
from notes.engine import pasted_notes
from notes.steps import COLOURS, FX, cut_needed, hidden_after, upto_view
from notes.recolour import (BY, KEEP, MODES, SET, can_recolour, clean_recolour, colour_sets, edited_step, enough,
                            is_recoloured, new_seed, ordered, palettes, step_place, turns_of, wanted, without_recolour)
from window.widgets import Scrub, Tooltip, bad, good, leave_box, pack_shown, same_or_blank, show_mixed, unchanged
from window.widgets_tips import greyed_why

RECOLOUR_CHOICES = [(None, tr("recolour.off"))] + [(m, tr("recolour." + m)) for m in MODES]
BY_CHOICES = [(b, tr("recolour.by_" + b)) for b in BY]
AMOUNT_WORDS = {"shuffle": ("recolour.amount", "recolour.amount_tip"),
                "scatter": ("recolour.amount", "recolour.amount_tip_scatter"),
                "clumps": ("recolour.rough", "recolour.amount_tip_clumps")}
START_AMOUNT = {"shuffle": 100.0, "scatter": 50.0, "clumps": 20.0}
EDIT_WINDOWS = {"stir": "stir_window", "warp": "warp_window", "liquify": "liquify_window", "mode": "shares_window",
                "sustain": "sustain_window", "extend": "extend_window", "subtract": "subtract_window"}


def edit_windows(kind):
    """App attribute names of the windows that edit steps of kind ("fx": any note tool window)."""
    if kind == FX:
        from window.tool_window import TOOL_WINDOWS
        return TOOL_WINDOWS
    return (EDIT_WINDOWS[kind],) if kind in EDIT_WINDOWS else ()


def all_edit_windows():
    from window.tool_window import TOOL_WINDOWS
    return tuple(EDIT_WINDOWS.values()) + TOOL_WINDOWS + ("properties_window",)


class RecolourPanel:
    """Mixed into App."""

    # ---- one colour step edited: the steps after it skipped (Order of colour settings, PLAN.md stage C)
    # user 2026-11-10: while an earlier step is edited, later steps are fully off. They return once the edit is left
    # (another shape or tab, window closed, Play, save, Preview all). Anything leaving Spiderweb (App.outgoing) is
    # whole.
    colour_edit = None  # (kind, n) of the step being edited, and the selection it began with; None = no edit.
    edit_shown = False  # Whether the notes last made (app.rendered) skip steps.

    def colour_edit_set(self, step):
        """step = (kind, n) just changed (None ends the edit), for every kind of step (user 2026-11-11); only while its
        window is open. Call before shapes_changed; never while playing."""
        if step is not None and (self.player.running or not self.sels or not self.edit_window_open(step[0])):
            step = None
        new = None if step is None else (tuple(step), frozenset(self.sels))
        if new != self.colour_edit:
            self.colour_edit = new
            self.props_edit_ended()
            self.forget_edit_views()
            self.after_idle(self.sync_edit_lines)

    def forget_edit_views(self):
        """Drop the cut-down notes (the "_upto" keys) of an ended edit, to free memory."""
        cache = getattr(self, "_notes_cache", None)
        if not cache:
            return
        gone = [k for k in cache if '"_upto"' in (k[0] if isinstance(k[0], str) else k[0][0])]
        for k in gone:
            del cache[k]
            self._notes_used.pop(k, None)
            self._notes_deps.pop(k, None)
            self._notes_top.discard(k)

    def props_edit_ended(self):
        """Clear the Properties window's editing mark once its edit ends."""
        pw = getattr(self, "properties_window", None)
        e = self.colour_edit
        if pw is not None and pw.editing is not None and (e is None or e[0][0] != pw.editing):
            pw.editing = None

    def edit_window_open(self, kind):
        """Is a window editing steps of kind open (Properties too, if its box for that kind was changed last)?"""
        pw = getattr(self, "properties_window", None)
        return any(getattr(self, name, None) for name in edit_windows(kind)) or bool(pw and pw.editing == kind)

    def colour_edit_drop(self, kind):
        """End the edit of a step of kind without making notes (the caller makes them next, e.g. Cancel)."""
        e = self.colour_edit
        if e is not None and e[0][0] == kind:
            self.colour_edit = None
            self.props_edit_ended()
            self.forget_edit_views()
            self.sync_edit_lines()

    def colour_edit_start(self, step):
        """A stroke or drag starts on step: later steps skip from now on. True if that newly hid steps (notes made again
        here)."""
        self.colour_edit_set(step)
        if self.colour_hidden() and not self.edit_shown:
            self.shapes_changed(now=True)
            return True
        return False

    def colour_edit_leave(self, kind=None, keep=None):
        """The user left the edited step: later steps are worked out again. kind: only for that kind; keep: not for that
        step (e.g. its Stir tab still shown)."""
        e = self.colour_edit
        if e is None or kind is not None and e[0][0] != kind or keep is not None and e[0] == tuple(keep):
            return
        self.colour_edit = None
        self.props_edit_ended()
        self.forget_edit_views()
        self.sync_edit_lines()
        if self.edit_shown:
            self.shapes_changed(now=True)

    def edit_tag(self, sh, i=None):
        """The (kind, n) tag of sh's step being edited, when steps after it are skipped; else None."""
        e = self.colour_edit
        if e is None or self.player.running or frozenset(self.sels) != e[1]:
            return None
        if i is None:
            i = next((j for j, s in enumerate(self.shapes) if s is sh), None)
        if i not in e[1]:
            return None
        if e[0][0] in COLOURS and not is_recoloured(sh):
            return None
        return e[0] if hidden_after(sh, e[0]) else None

    def edit_place(self, sh, i=None):
        """Index of the edited colour step in sh's Recolour order, when the Recolour's own cut (rc "_upto") hides later
        colour steps; else None."""
        t = self.edit_tag(sh, i)
        if t is None or t[0] not in COLOURS or cut_needed(sh, t):
            return None
        rc = clean_recolour(sh["recolour"])
        j = step_place(rc, *t)
        # Shape steps count first: a Shape Warp added last still hides the colour steps.
        return j

    def edit_view(self, sh, i=None):
        """sh as its notes are shown, later steps cut: colour steps via rc "_upto", others via sh["_upto"]."""
        t = self.edit_tag(sh, i)
        if t is None:
            return sh
        if t[0] in COLOURS and not cut_needed(sh, t):
            j = self.edit_place(sh, i)
            return sh if j is None else dict(sh, recolour=dict(sh["recolour"], _upto=j))
        return upto_view(sh, t)

    def edit_shapes(self):
        """self.shapes with edit_view applied; self.shapes itself when nothing is skipped."""
        e = self.colour_edit
        if e is None or self.player.running or frozenset(self.sels) != e[1]:
            return self.shapes
        out = [self.edit_view(sh, i) if i in e[1] else sh for i, sh in enumerate(self.shapes)]
        return out if any(a is not b for a, b in zip(out, self.shapes)) else self.shapes

    def colour_hidden(self):
        """True when the step being edited skips later colour steps of some shape."""
        return self.edit_shapes() is not self.shapes

    def edit_hidden_steps(self, kind):
        """Later steps skipped while a step of kind is edited, as (tag, shape) pairs for the shape skipping most; [] =
        none. Tag = (kind, n), n counted from 0."""
        e = self.colour_edit
        if e is None or e[0][0] != kind:
            return []
        most = []
        for i in sorted(e[1]):
            if i < len(self.shapes) and self.edit_tag(self.shapes[i], i) is not None:
                got = [(t, self.shapes[i]) for t in hidden_after(self.shapes[i], e[0])]
                if len(got) > len(most):
                    most = got
        return most

    def sync_edit_lines(self):
        """Refresh the open windows' "later steps hidden" lines (window/edit_line.py)."""
        for name in all_edit_windows():
            w = getattr(self, name, None)
            line = getattr(w, "edit_line", None) if w else None
            if line is not None and w.winfo_exists():
                line.sync()

    def _build_recolour(self):
        """Build the side panel's Recolour, Deform and Amount rows."""
        box = self.recolour_box = ttk.Frame(self.settings)
        box.pack(fill="x", pady=(4, 0), after=self.colours_box)
        c = ttk.Frame(box)
        c.pack(anchor="w")
        self.recolour_word = ttk.Label(c, text=tr("recolour.recolour"))  # Aligned by app._build_shape_settings.
        self.recolour_word.pack(side="left")
        self.recolour_mode = ttk.Combobox(c, values=[t for _, t in RECOLOUR_CHOICES], state="readonly",
                                          width=max(len(t) for _, t in RECOLOUR_CHOICES))
        self.recolour_mode.pack(side="left", padx=(5, 4))
        self.recolour_mode.bind("<<ComboboxSelected>>", lambda ev: (self.on_recolour("mode"), self.roll.focus_set()))
        self.recolour_tip = Tooltip(self.recolour_mode, tr("recolour.tip"))
        self.recolour_again = ttk.Button(c, text=tr("recolour.again"), command=lambda: self.on_recolour("seed"))
        Tooltip(self.recolour_again, tr("recolour.again_tip"))
        self.recolour_line = c
        # Own row under Recolour: Stir, Warp, Liquify in the order they run (user 2026-11-09 for Warp's place; user
        # 2026-11-16: they bend the shape too, not only colours).
        d = self.deform_box = ttk.Frame(self.settings)
        d.pack(fill="x", pady=(4, 0), after=box)
        self.deform_word = ttk.Label(d, text=tr("recolour.deform_row"))  # Aligned by app._build_shape_settings.
        self.deform_word.pack(side="left")
        Tooltip(self.deform_word, tr("recolour.deform_row_tip"))
        self.recolour_tools = ttk.Frame(d)
        self.recolour_tools.pack(side="left", padx=(5, 0))
        self.recolour_stir = ttk.Button(self.recolour_tools, text=tr("stir.button"), command=self.open_stir)
        self.recolour_stir.pack(side="left")
        Tooltip(self.recolour_stir, tr("stir.button_tip"))
        self.recolour_warp = ttk.Button(self.recolour_tools, text=tr("warp.button"), command=self.open_warp)
        self.recolour_warp.pack(side="left", padx=(4, 0))
        Tooltip(self.recolour_warp, tr("warp.button_tip"))
        self.recolour_liquify = ttk.Button(self.recolour_tools, text=tr("liquify.button"), command=self.open_liquify)
        self.recolour_liquify.pack(side="left", padx=(4, 0))
        Tooltip(self.recolour_liquify, tr("liquify.button_tip"))
        # Properties... is not here: it read like one more effect (user 2026-11-11). It sits beside Preview all in the
        # Stir, Warp, Liquify and Shares windows (edit_line.EditLine) and the shape's right-click menu.
        rows = self.recolour_row = ttk.Frame(box)  # Shown only while Recolour is on.
        row = ttk.Frame(rows)
        row.pack(anchor="w")
        lb = ttk.Label(row, text=tr("recolour.amount"))
        lb.pack(side="left")
        self.recolour_var = tk.StringVar()
        e = self.recolour_entry = ttk.Entry(row, textvariable=self.recolour_var, width=7)
        e.pack(side="left", padx=4)
        Scrub(self, [(e, self.recolour_var, lambda: self.on_recolour("amount"))], (1, 10, 0.1), 0, 100, label=lb)
        ttk.Label(row, text="%").pack(side="left")
        self.recolour_amount_word = lb
        self.recolour_amount_tip = Tooltip(lb, tr("recolour.amount_tip"))
        e.bind("<Return>", lambda ev: self.on_recolour("amount"))
        leave_box(self, e, self.recolour_var, lambda left: self.on_recolour("amount", left and e))
        row = ttk.Frame(rows)
        row.pack(anchor="w", pady=(2, 0))
        self.recolour_by = ttk.Combobox(row, values=[t for _, t in BY_CHOICES], state="readonly",
                                        width=max(len(t) for _, t in BY_CHOICES))
        self.recolour_by.pack(side="left")
        self.recolour_by.bind("<<ComboboxSelected>>", lambda ev: (self.on_recolour("by"), self.roll.focus_set()))
        self.recolour_by_tip = Tooltip(self.recolour_by, tr("recolour.by_tip"))
        b = self.recolour_shares = ttk.Button(row, text=tr("recolour.shares"), command=self.open_shares)
        b.pack(side="left", padx=(6, 0))
        Tooltip(b, tr("recolour.shares_tip"))
        self.recolour_mix = tk.BooleanVar()
        self.recolour_mix_tick = ttk.Checkbutton(rows, text=tr("recolour.mix"), variable=self.recolour_mix,
                                                 command=lambda: self.on_recolour("mix"))
        self.recolour_mix_tip = Tooltip(self.recolour_mix_tick, tr("recolour.mix_tip", most=SET))
        # Liquify's show tick and Strength live in its window, like Warp's (user 2026-11-09).

    def open_shares(self):
        from window.shares_window import open_shares
        open_shares(self)

    def open_stir(self):
        from window.stir_window import open_stir
        open_stir(self)

    def open_liquify(self):
        from window.liquify_window import open_liquify
        open_liquify(self)

    def open_warp(self):
        from window.warp_window import open_warp
        open_warp(self)

    def open_properties(self):
        from window.properties_window import open_properties
        open_properties(self)

    def recolour_targets(self):
        """Selected shapes Recolour works on, not Hz bass (no setting for new shapes)."""
        return [self.shapes[i] for i in sorted(self.sels) if can_recolour(self.shapes[i])]

    def set_most(self):
        """Colours per set: 15, or 16 while Multi channel uses channel 10."""
        return 16 if self.all16() else 15

    def colour_owns(self, sh, then=None):
        """Each colour set's own colours of sh's notes before Recolour, from the remembered notes. then: a hint only:
        notes not remembered = None now, then() once they are made."""
        bare = without_recolour(sh)
        if then is not None and self.notes_known(bare) is None:
            self.notes_soon([bare], then, "owns")
            return None
        notes, tracks = self.notes_tracks(bare)
        if tracks is None:  # all notes on one colour
            return [np.zeros(1, np.int64)] if len(notes) else []
        if not len(tracks):
            return []
        # Cached per notes. Tracks held weakly (they go with the notes); check the tracks are the same object, a freed
        # id can return.
        cache = self.__dict__.setdefault("_owns_cache", {})
        got = cache.get(id(tracks))
        if got is not None and got[0]() is tracks:
            return got[1]
        owns = colour_sets(np.asarray(tracks, np.int64) % ROUND)[1]
        for k in [k for k, v in cache.items() if v[0]() is None]:
            del cache[k]
        if len(cache) >= 64:
            del cache[next(iter(cache))]
        cache[id(tracks)] = (weakref.ref(tracks), owns)
        return owns

    def colour_count(self, sh):
        """Most colours in one set of sh's notes, before Recolour."""
        return max((len(o) for o in self.colour_owns(sh)), default=1)

    def sync_recolour(self):
        tgts = self.recolour_targets()
        act = [clean_recolour(t.get("recolour")) for t in tgts]
        stir_on = any(r and r.get("stir") for r in act)
        on = [r if r and r["mode"] != KEEP else None for r in act]  # Off with only a Stir shows as Off.
        modes = {r["mode"] if r else None for r in on}
        live = [r for r in on if r]
        self._loading = True
        mode = next(iter(modes)) if len(modes) == 1 else None
        self.recolour_mode.current([v for v, _ in RECOLOUR_CHOICES].index(mode))
        same_or_blank(self.recolour_entry, self.recolour_var, [fmt(r["amount"]) for r in live] or ["100"])
        bys = {r.get("by", "note") for r in live} or {"note"}
        if len(bys) == 1:
            self.recolour_by.current(BY.index(next(iter(bys))))
        show_mixed(self.recolour_by, len(bys) > 1, self.recolour_by_tip, tr("recolour.by_tip"))
        mixes = {bool(r.get("mix")) for r in live}
        self.recolour_mix.set(mixes == {True})
        self.recolour_mix_tick.state(["alternate" if len(mixes) > 1 else "!alternate"])
        self._loading = False
        # Notes still being made in the background (a big paste): wait for them so the window does not freeze.
        late = self._bg_notes and any(r and self.notes_known(without_recolour(t)) is None for t, r in zip(tgts, act))
        self._recolour_owed = late
        if late:
            self.recolour_mode.config(state="readonly" if tgts else "disabled")
        else:
            # Off with a Stir counts too: it says why the Stir shows nothing.
            from notes.shape_bend import colour_part  # Shape steps bend in every Channels mode, so never orange.
            lonely, single = self.recolour_trouble(tgts, [colour_part(r) if r else r for r in act])
            owns = [(self.colour_owns(t, then=self.sync_recolour) or []) if r else [] for t, r in zip(tgts, on)]
            self.recolour_mode.config(state="readonly" if tgts else "disabled",
                                      style="Gap.TCombobox" if lonely or single else "TCombobox")
            show_mixed(self.recolour_mode, len(modes) > 1, self.recolour_tip,
                       tr("recolour.tip") + (tr("recolour.needs") if lonely else tr("recolour.one") if single else ""))
        self.recolour_entry.config(state="normal" if live else "disabled", style="TEntry")
        kind = mode if mode in AMOUNT_WORDS else "shuffle"  # Mixed shows the plain Amount.
        self.recolour_amount_word.config(text=tr(AMOUNT_WORDS[kind][0]))
        self.recolour_amount_tip.text = tr(AMOUNT_WORDS[kind][1])
        self.recolour_stir.config(text=tr("stir.button_on" if stir_on else "stir.button"))
        self.recolour_stir.state(["!disabled" if tgts else "disabled"])
        self.recolour_warp.state(["!disabled" if tgts else "disabled"])
        self.recolour_liquify.state(["!disabled" if tgts else "disabled"])
        for w in (self.recolour_mode, self.recolour_stir, self.recolour_warp, self.recolour_liquify):
            greyed_why(w, tr("recolour.why_none"))
        greyed_why(self.recolour_entry, tr("recolour.why_none") if not tgts else tr("recolour.why_amount"))
        shown = bool(live)
        pack_shown(self.recolour_row, shown, anchor="w", padx=(self.cycle_rows_pad, 0), pady=(1, 0))
        pack_shown(self.recolour_again, shown, side="left", after=self.recolour_mode)
        if late:
            return
        sets = shown and any(len(o) > 1 for o in owns)  # Mix across sets only with more than one colour set.
        pack_shown(self.recolour_mix_tick, sets, anchor="w", pady=(2, 0))
        self.recolour_mix_tip.text = tr("recolour.mix_tip", most=SET)
        for w in (getattr(self, "shares_window", None), getattr(self, "stir_window", None),
                  getattr(self, "warp_window", None), getattr(self, "liquify_window", None),
                  getattr(self, "properties_window", None)):
            if w:
                w.sync()

    def recolour_trouble(self, tgts, rcs):
        """(lonely, single) for shapes tgts with Recolours rcs (None = Off). lonely: Channels isn't Multi channel, so
        Recolour changes nothing (a Domino paste works in every mode); single: nothing to swap. Stir window: rcs = what
        a stir would make."""
        lonely = any(rcs) and self.channel_mode.get() != "auto" and not all(
            pasted_notes(t) for t, r in zip(tgts, rcs) if r)
        def few(t, r):  # Notes not made yet: no warning until they are.
            owns = self.colour_owns(t, then=self.sync_recolour)
            return owns is not None and not enough(palettes(owns, None if r["mode"] == KEEP else wanted(r),
                                                            self.set_most()), r.get("mix") and r["mode"] != KEEP)
        single = not lonely and any(r and few(t, r) for t, r in zip(tgts, rcs))
        return lonely, single

    def on_recolour(self, what, left=None):
        """what = "mode", "amount", "seed", "by" or "mix": only that changes, on each shape. left: the box left
        (leave_box), if its number changed."""
        if self._loading or str(self.recolour_mode.cget("state")) == "disabled" or (
                left is not None and unchanged(left)):
            return
        if what == "mode":
            i = self.recolour_mode.current()
            if i < 0:  # Mixed: nothing picked.
                return
            mode = RECOLOUR_CHOICES[i][0]
        elif what == "amount":
            e, var = self.recolour_entry, self.recolour_var
            if not var.get().strip() and getattr(e, "blank_from", None):
                return
            try:
                amount = calc(var.get().strip().rstrip("%"))
                ok = 0 <= amount <= 100
            except ValueError:
                ok = False
            if not ok:
                return bad(e)
            good(e)
            amount = round(amount, 3)
        elif what == "by":
            i = self.recolour_by.current()
            if i < 0:
                return
            by = BY[i]
        elif what == "mix":
            self.recolour_mix_tick.state(["!alternate"])
            mix = self.recolour_mix.get()

        def changed(old, _sh=None):
            if what == "mode":
                if mode is None:  # Off keeps a Stir / Warp / Liquify / Reverse step, on the colours as they are.
                    return dict(old, mode=KEEP) if old and (old.get("stir") or old.get("liquify")
                                                            or old.get("warp") or old.get("stir_held")
                                                            or turns_of(old)) else None
                if old and old["mode"] == mode:
                    return old
                # Another mode starts from its own Amount: the word means another thing there.
                return dict(old or {"seed": new_seed()}, mode=mode, amount=START_AMOUNT[mode])
            if not old or old["mode"] == KEEP:
                return old
            if what == "amount":
                return dict(old, amount=amount)
            if what == "by":
                return dict({k: v for k, v in old.items() if k != "by"}, **({"by": by} if by != "note" else {}))
            if what == "mix":
                return dict({k: v for k, v in old.items() if k != "mix"}, **({"mix": True} if mix else {}))
            return dict(old, seed=new_seed())

        if self.change_recolour(changed, tr("recolour.undo_again" if what == "seed" else "recolour.undo")) and \
                what == "mode" and mode is not None:
            self.tips.show("recolour", wait=True)  # First time: show what it does.

    def change_recolour(self, changed, name, push=True, own_order=False):
        """Each shape's Recolour = changed(old, shape), one undo step named name (push False: already in a step;
        own_order: changed sets the order itself). False if nothing changed."""
        tgts = self.recolour_targets()
        olds = [clean_recolour(t.get("recolour")) for t in tgts]
        new = []
        for o, t in zip(olds, tgts):
            c = changed(o, t)
            c = clean_recolour(c) if c else None
            new.append(c if own_order or not c else ordered(o, c))  # New colour steps go at the end of the order.
        if all(o == n for o, n in zip(olds, new)):
            self.sync_recolour()
            return False
        if push:
            self.push_undo(name=name)
        for t, r in zip(tgts, new):
            if r:
                t["recolour"] = r
            else:
                t.pop("recolour", None)
        # One colour step changed: the later ones skip while it is edited.
        self.colour_edit_set(next((s for s in map(edited_step, olds, new) if s), None))
        self.shapes_changed()
        self.sync_recolour()
        self.schedule_autosave()
        return True
