"""The side panel's Mask rows (mask.py): a selected shape made a mask or a shape again, and a mask's settings."""

import tkinter as tk
from tkinter import ttk

import numpy as np

from files.lang import tr, trn
from files.mathexpr import fmt
from notes.custom import notes_shape
from notes.engine import OWN0, SHAPE_DEFAULTS, clean_shape, keeps_laps, own_id
from notes.sustain import sustain_on
from notes.passengers import carried, track_map
from notes.mask import (GROUP_KEYS, MASK_DEFAULTS, MODES, MOST_SIZE, SHOWS, THICKNESS, can_mask, free_colour, is_mask,
                        is_solid, loops_of, mask_units, new_group_id, slot_pal, slot_rule, tidy_groups, unit_of,
                        unmasked, worked_now)
from window import look
from window.widgets import (Scrub, Tooltip, bad, good, leave_box, pack_shown, read_number, same_or_blank, show_mixed,
                            unchanged, unit_word)

SHOW_CHOICES = [(v, tr("mask.show_" + v)) for v in SHOWS]
MODE_CHOICES = [(v, tr("mask.mode_" + v)) for v in MODES]


class MaskPanel:
    """Mixed into App."""

    def _build_mask(self):
        """Builds the Mask rows under the side panel's shapes."""
        box = self.mask_box = ttk.Frame(self.settings)
        self.mask_on = tk.BooleanVar(self, value=False)
        self.mask_mixed = {}  # keys with mixed values among the picks (half ticked)
        b = self.mask_tick = ttk.Checkbutton(box, text=tr("mask.panel_tick"), variable=self.mask_on,
                                             command=lambda: self.on_mask("on"))
        b.pack(anchor="w")
        Tooltip(b, tr("mask.panel_tip"))
        rows = self.mask_rows = ttk.Frame(box)
        self.mask_own = tk.BooleanVar(self, value=True)
        b = self.mask_own_tick = ttk.Checkbutton(rows, text=tr("mask.own"), variable=self.mask_own,
                                                 command=lambda: self.on_mask("own"))
        b.pack(anchor="w")
        Tooltip(b, tr("mask.own_tip"))
        c = self.mask_show_row = ttk.Frame(rows)
        c.pack(anchor="w", pady=(1, 0))
        ttk.Label(c, text=tr("mask.show")).pack(side="left")
        self.mask_show_box = ttk.Combobox(c, values=[t for _, t in SHOW_CHOICES], state="readonly",
                                          width=max(len(t) for _, t in SHOW_CHOICES))
        self.mask_show_box.pack(side="left", padx=4)
        self.mask_show_box.bind("<<ComboboxSelected>>", lambda ev: (self.on_mask("show"), self.roll.focus_set()))
        self.mask_show_tip = Tooltip(self.mask_show_box, tr("mask.show_tip"))
        c = ttk.Frame(rows)
        c.pack(anchor="w", pady=(1, 0))
        lb = ttk.Label(c, text=tr("mask.thickness"))
        lb.pack(side="left")
        self.mask_thick_tip = Tooltip(lb, tr("mask.thickness_tip"))
        self.mask_size_var = tk.StringVar()
        e = self.mask_size_entry = ttk.Entry(c, textvariable=self.mask_size_var, width=5)
        e.pack(side="left", padx=4)
        Scrub(self, [(e, self.mask_size_var, lambda: self.on_mask("size"))], (0.5, 4, 0.1), 0, MOST_SIZE, label=lb)
        unit_word(ttk.Label(c, foreground=look.HINT), self.mask_size_var, "unit.keys").pack(side="left")
        e.bind("<Return>", lambda ev: self.on_mask("size"))
        leave_box(self, e, self.mask_size_var, lambda left, e=e: self.on_mask("size", left and e))
        self.mask_invert = tk.BooleanVar(self, value=False)
        b = self.mask_invert_tick = ttk.Checkbutton(rows, text=tr("mask.invert"), variable=self.mask_invert,
                                                    command=lambda: self.on_mask("invert"))
        b.pack(anchor="w", pady=(1, 0))
        Tooltip(b, tr("mask.invert_tip"))
        c = self.mask_mode_row = ttk.Frame(rows)  # only for masks in a group; made by right-click Combine masks
        ttk.Label(c, text=tr("mask.mode")).pack(side="left")
        self.mask_mode_box = ttk.Combobox(c, values=[t for _, t in MODE_CHOICES], state="readonly",
                                          width=max(len(t) for _, t in MODE_CHOICES))
        self.mask_mode_box.pack(side="left", padx=4)
        self.mask_mode_box.bind("<<ComboboxSelected>>", lambda ev: (self.on_mask("mode"), self.roll.focus_set()))
        self.mask_mode_tip = Tooltip(self.mask_mode_box, tr("mask.mode_tip"))
        b = self.mask_apply_button = ttk.Button(rows, text=tr("mask.apply"), command=self.apply_masks)
        b.pack(anchor="w", pady=(4, 0))
        Tooltip(b, tr("mask.apply_tip"))

    def mask_targets(self):
        return [self.shapes[i] for i in sorted(self.sels) if i < len(self.shapes) and can_mask(self.shapes[i])]

    def screen_k(self):
        """Beats per key, as the piano roll shows them now."""
        roll = self.roll
        return roll.sy / roll.sx if roll.sx and roll.sy else MASK_DEFAULTS["k"]

    def new_mask(self):
        """Last thickness set; piano roll's proportions now."""
        return dict(self.mask_defaults, k=self.screen_k())

    def sync_mask(self):
        """Half ticked when the picks are mixed; the rows under it only while every pick is a mask (MY PICK, like
        Colours' rows)."""
        tgts = self.mask_targets()
        shown = bool(tgts)
        pack_shown(self.mask_box, shown, fill="x", pady=(4, 0), after=self.deform_box)
        if not shown:
            return
        masks = [t["mask"] for t in tgts if t.get("mask")]
        self._loading = True
        every = len(masks) == len(tgts)
        self.mask_on.set(every)
        self.mask_tick.state(["alternate"] if masks and not every else ["!alternate"])
        self.mask_mixed = {}
        for key, var, tick in (("own", self.mask_own, self.mask_own_tick),
                               ("invert", self.mask_invert, self.mask_invert_tick)):
            values = {bool(m[key]) for m in masks}
            self.mask_mixed[key] = len(values) > 1
            var.set(values == {True})
            tick.state(["alternate"] if len(values) > 1 else ["!alternate"])
        same_or_blank(self.mask_size_entry, self.mask_size_var, [fmt(m["size"]) for m in masks])
        # Shows only for closed shapes that are not Fill / Spam (open lines are always a band).
        closed = [t for t in tgts if t.get("mask") and not is_solid(t) and loops_of(t)]
        shows = {t["mask"].get("show", "inside") for t in closed}
        if len(shows) == 1:
            self.mask_show_box.current(SHOWS.index(next(iter(shows))))
        show_mixed(self.mask_show_box, len(shows) > 1, self.mask_show_tip, tr("mask.show_tip"))
        self._loading = False
        pack_shown(self.mask_show_row, closed, anchor="w", pady=(1, 0), after=self.mask_own_tick)
        # Fill / Spam masks show their whole inside: no thickness (user).
        band = [t for t in tgts if t.get("mask") and not is_solid(t)]
        self.mask_size_entry.config(state="normal" if band else "disabled")
        self.mask_thick_tip.text = tr("mask.thickness_tip") + ("" if band else "\n\n" + tr("mask.thickness_solid"))
        pack_shown(self.mask_rows, every, anchor="w", padx=(20, 0), pady=(1, 0))
        # Mode only while every pick is in a group; the first always adds (greyed when only firsts).
        units = mask_units(self.shapes)
        picked = [unit_of(units, i) for i in self.mask_indices()]
        grouped = every and all(u and len(u) > 1 for u in picked)
        if grouped:
            later = [self.shapes[i]["mask"].get("mode", "add") for i, u in zip(self.mask_indices(), picked) if i != u[0]]
            modes = set(later) or {"add"}
            self._loading = True
            if len(modes) == 1:
                self.mask_mode_box.current(MODES.index(next(iter(modes))))
            show_mixed(self.mask_mode_box, len(modes) > 1, self.mask_mode_tip,
                       tr("mask.mode_tip") + ("" if later else "\n\n" + tr("mask.mode_first")))
            self._loading = False
            self.mask_mode_box.config(state="readonly" if later else "disabled")
        pack_shown(self.mask_mode_row, grouped, anchor="w", pady=(1, 0), before=self.mask_apply_button)

    def build_mask_fade(self, bar):
        """Toolbar % box: how much of the hidden parts shows (0 none, 100 as solid as the notes). Autosaved, no undo
        step."""
        box = ttk.Frame(bar)
        e = self.mask_fade_entry = ttk.Entry(box, textvariable=self.mask_fade_var, width=4, justify="center")
        e.pack(side="left")
        lb = ttk.Label(box, text="%")
        lb.pack(side="left", padx=(2, 0))
        e.bind("<Return>", lambda ev: (self.on_mask_fade(), "break")[1])
        e.bind("<FocusOut>", lambda ev: self.on_mask_fade())
        Scrub(self, [(e, self.mask_fade_var, self.on_mask_fade)], (5, 20, 1), 0, 100, label=lb,
              no_undo=True)
        for w in (e, lb):
            Tooltip(w, tr("mask.fade_tip"))
        good(e)
        self.sync_mask_fade()
        return box

    def sync_mask_fade(self):
        e = getattr(self, "mask_fade_entry", None)
        if e is not None:
            e.state(["!disabled"] if self.mask_preview.get() else ["disabled"])

    def on_mask_fade(self):
        """Redraws the hidden parts at the typed fade; 0 = not drawn."""
        from roll import roll_draw
        e = self.mask_fade_entry
        v = read_number(self.mask_fade_var.get(), 0, 100, whole=True)
        if v is None:
            return bad(e)
        if str(v) != self.mask_fade_var.get():
            self.mask_fade_var.set(str(v))
        good(e)
        was = roll_draw.GHOST_FADE[0]
        if v == was:
            return
        roll_draw.GHOST_FADE[0] = v
        self.schedule_autosave()
        if (was == 0) != (v == 0) and any(map(is_mask, self.shapes)):
            return self.shapes_changed()  # fade 0 leaves the hidden parts out of what's drawn
        roll = self.roll
        roll._note_pic = roll._carry = roll._draft_base = None  # pictures painted with the old colours
        roll.request_redraw()

    def mask_indices(self):
        return [i for i in sorted(self.sels) if i < len(self.shapes) and is_mask(self.shapes[i])]

    def on_mask(self, what, left=None):
        """what = which control changed; only that value goes to each mask."""
        if self._loading or left is not None and unchanged(left):
            return
        tgts = self.mask_targets()
        if not tgts:
            return
        if what == "on":
            on = self.mask_on.get() or bool(self.mask_tick.instate(["alternate"]))  # half ticked: a click turns all on
            if all(bool(t.get("mask")) == on for t in tgts):
                return self.sync_mask()
            self.push_undo(name=tr("mask.undo_on" if on else "mask.undo_off"))
            for t in tgts:
                if on and not t.get("mask"):
                    t["mask"] = self.new_mask()
                elif not on:
                    t.pop("mask", None)
            return self.mask_done()
        masks = [t["mask"] for t in tgts if t.get("mask")]
        if not masks:
            return
        if what in ("own", "invert"):
            var = self.mask_own if what == "own" else self.mask_invert
            value = True if self.mask_mixed.get(what) else var.get()  # half ticked: a click turns all on
            new = [dict(m, **{what: value}) for m in masks]
        elif what == "show":
            if self.mask_show_box.current() < 0:  # nothing picked while Mixed
                return
            value = SHOWS[self.mask_show_box.current()]
            new = [dict(m, show=value) for m in masks]
        elif what == "mode":
            if self.mask_mode_box.current() < 0:
                return
            value = MODES[self.mask_mode_box.current()]
            units = mask_units(self.shapes)
            firsts = {id(self.shapes[u[0]]["mask"]) for u in units}  # firsts of a group always add: left alone
            new = [m if id(m) in firsts or "group" not in m else dict(m, mode=value) for m in masks]
        else:
            e, var = self.mask_size_entry, self.mask_size_var
            if not var.get().strip() and getattr(e, "blank_from", None):  # Mixed and still empty
                return
            v = read_number(var.get(), 0, MOST_SIZE)
            if v is None:
                return bad(e)
            good(e)
            new = [dict(m, size=v) for m in masks]
        if new == masks:
            return self.sync_mask()
        self.push_undo(name=tr("mask.undo_" + (what if what in ("own", "invert", "show", "mode") else "size")))
        for t, m in zip([t for t in tgts if t.get("mask")], new):
            t["mask"] = m
        # next new mask starts with this thickness; always sounding, not inverted (user)
        self.mask_defaults = dict(MASK_DEFAULTS, **{k: new[-1][k] for k in THICKNESS})
        self.mask_done()

    def apply_masks(self):
        """Each mask's shown notes -> new "Masked notes" shapes just under it, one undo step. A group applies once. The
        shapes under it stay unchanged and the mask stays to be applied again (user)."""
        self.commit_typing()
        self.colour_edit_leave()
        masks = self.mask_indices()
        if not masks:
            return
        if self.notes_late:  # notes still catching up with a drag: made now
            self.shapes_changed(now=True)
        notes = unmasked(self.pattern, self.shapes)  # as they sound without the masks' own notes
        units, shown = worked_now(self.shapes, notes, self.ppq, self.keys, self.notes_of)
        # kept notes past the shown keys are copied too (user, 2026-11-08)
        kept = self.masked_kept_shown() if self.keeps_offrange() else {}
        made, count = {}, 0
        for unit in [u for u in units if set(u) & set(masks)]:
            i = unit[0]
            got = shown(unit)[1]
            extra = kept.get(tuple(unit))
            if extra is not None and len(extra):
                got = np.concatenate([got, extra]) if len(got) else extra
            if not len(got):  # (nothing shows through: skip before the border is added, so no copy of the border alone)
                continue
            # its own sounding notes come along, so the copy sounds as shown
            # silent masks have none (user, 2026-10-12)
            got = np.concatenate([got, self.rendered[np.isin(self.rendered[:, 5], unit)]]
                                 + ([self.off_all[np.isin(self.off_all[:, 5], unit)]] if self.keeps_offrange()
                                    else []))
            count += len(got)
            pics = np.array(["picture" in self.shapes[o] for o in got[:, 5].tolist()], bool)
            hand = got[:, 4] >= OWN0  # notes on a hand-added track: one copy per track
            made[i] = [sh for sh in (self.copied(got[pics & ~hand], True), self.copied(got[~pics & ~hand], False))
                       if sh]
            for s in np.unique(got[hand, 4]).tolist():
                sh = self.copied(got[got[:, 4] == s], False, multi=False)
                for k in ("own_slots", "slots10"):
                    sh.pop(k, None)
                sh["into"] = [own_id(s)]
                made[i].append(sh)
            for sh in made[i]:  # Properties' "Made by" shows this mask
                sh["made_by"] = ["mask", self.shape_label(self.shapes[i])]
        if not made:
            self.status.config(text=tr("mask.apply_nothing"))
            return
        self.roll.cancel_draft()
        self.push_undo(name=tr("mask.apply_undo"))
        out, picked = [], []
        for i, sh in enumerate(self.shapes):
            if i in made:  # placed before the mask: its dashed line and border notes stay on top
                picked += range(len(out), len(out) + len(made[i]))
                out += made[i]
            out.append(sh)
        self.shapes[:] = out
        self.select_many(picked, picked[0])
        self.shapes_changed()
        self.status.config(text=tr("mask.apply_done", shapes=trn("n.shapes", len(picked), n=len(picked)),
                                   notes=trn("n.notes", count, n=count)))

    def track_slots_in(self, got):
        """Maps shape o -> {track: slot} in got, for passengers.carried."""
        def slots_of(o):
            mine = got[got[:, 5] == o]
            notes, tracks = self.notes_tracks(self.shapes[o])
            return track_map(notes, tracks if tracks is not None else np.zeros(len(notes), np.int64), mine)
        return slots_of

    def copied(self, got, picture, multi=None, slots_of=None):
        """Shown rows -> one "Masked notes" shape or None. Picture copies keep their slots for good; others in Multi
        channel only while unmoved (the shapes under them would push them onto other channels). multi=None = project
        mode. Sustained overlaps kept (user)."""
        if not len(got):
            return None
        if multi is None:
            multi = self.channel_mode.get() == "auto"
        owners = got[:, 5]
        track = got[:, 4] if picture or multi else np.unique(owners, return_inverse=True)[1].ravel()
        rows = np.column_stack([got[:, 0], got[:, 1] - got[:, 0], got[:, 2], got[:, 3], track])
        new = {**SHAPE_DEFAULTS, **self.defaults, **notes_shape(rows, self.ppq, tr("mask.applied")), "made": "mask"}
        new.pop("cycle", None)  # the notes keep their own colours
        new.pop("sustain", None)
        if picture or multi:  # slots keep their channels, whatever comes in later
            new["slots10"] = bool(self.picture_use10)
        if picture:
            new["own_slots"] = True
            first = self.shapes[int(owners[0])]
            new["picture_notes"] = {"pal": slot_pal(first["picture"]["set"].get("pal"), slot_rule(first),
                                                    self.picture_use10)}
        if any(sustain_on(self.shapes[o]) for o in np.unique(owners).tolist()):
            new["held"] = True
        if any(keeps_laps(self.shapes[o]) for o in np.unique(owners).tolist()):
            new["paste_laps"] = True  # Domino paste overlaps stay as in the preview, Multi too.
        sh = clean_shape(new)
        if multi and not picture:
            sh["own_slots"] = [float(v) for v in sh["pts"][0]]
            cc = carried(self.shapes, slots_of or self.track_slots_in(got), got, self.ppq)
            if cc:
                sh["cc"] = cc
        return sh

    def can_combine(self):
        """Right-click Combine masks: 2+ masks picked, not already one group."""
        masks = self.mask_indices()
        if len(masks) < 2:
            return False
        u = unit_of(mask_units(self.shapes), masks[0])
        return not set(masks) <= set(u)

    def can_separate(self):
        units = mask_units(self.shapes)
        return any(len(unit_of(units, i)) > 1 for i in self.mask_indices())

    def combine_masks(self):
        """Picked masks become one group, in list order, each by its Mode (user). Only one group among the picks: the
        rest join it (its colour kept); else a new group in the first colour no overlapping group uses (user)."""
        if not self.can_combine():
            return
        self.commit_typing()
        masks = self.mask_indices()
        units = mask_units(self.shapes)
        old = {tuple(u) for u in (unit_of(units, i) for i in masks) if len(u) > 1}
        if len(old) == 1:
            m = self.shapes[next(iter(old))[0]]["mask"]
            gid, colour = m["group"], m.get("colour", 0)
        else:
            gid = new_group_id(self.shapes)
            colour = free_colour(self.shapes, masks, self.ppq, self.keys, self.notes_of)
        self.push_undo(name=tr("mask.combine_undo"))
        for i in masks:
            m = self.shapes[i]["mask"]
            self.shapes[i]["mask"] = dict(m, group=gid, colour=colour, mode=m.get("mode", "add") if
                                          m.get("group") == gid else "add")
        tidy_groups(self.shapes)
        self.mask_done()
        self.status.config(text=tr("mask.combine_done", n=len(unit_of(mask_units(self.shapes), masks[0]))))

    def separate_masks(self):
        """Right-click: picked masks leave their groups."""
        if not self.can_separate():
            return
        self.commit_typing()
        self.push_undo(name=tr("mask.separate_undo"))
        for i in self.mask_indices():
            self.shapes[i]["mask"] = {k: v for k, v in self.shapes[i]["mask"].items() if k not in GROUP_KEYS}
        tidy_groups(self.shapes)
        self.mask_done()
        self.status.config(text=tr("mask.separate_done"))

    def mask_done(self):
        self.shapes_changed()
        self.sync_title()
        self.sync_mask()
        self.schedule_autosave()
