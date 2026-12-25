"""Mixed into App: notes kept past the keys / before the start (off-range), their wrapped view and masks."""

import numpy as np
from roll.roll_draw import GHOST_FADE
from notes.engine import NO_NOTES, past_edges, track_ids
from notes.merge import has_colours
from notes.mask import SKIP10, is_mask, mask_view
from notes.paths import rows_up_to
from notes.app_layout import all_notes, landing_clashes, wrap_landing


def alone_slots(sh, notes, alone, keys, ppq, use10, real):
    """Slots for sh's kept notes, worked out alone on a taller keyboard and matched to the real notes' slots. None = no
    lift; -1 = not found."""
    got = past_edges(sh, keys, ppq)
    if got is None:
        return None
    lifted, up, room, later = got
    with rows_up_to(room - 1):
        used10, rows = alone([lifted], room)
    rows = np.array(rows, np.int64, copy=True)
    if rows.ndim != 2 or not len(rows):
        return None
    rows[:, 2] -= up
    if later:
        rows[:, :2] -= round(later * ppq)
    return lined_up(rows, used10, notes, use10, real)


def project_slots(a, used10, use10):
    """Slots made without channel 10 (used10 False) moved to the project's numbering when it uses channel 10 (use10)."""
    if use10 and not used10:
        return a // 15 * 16 + np.asarray(SKIP10, np.int64)[a % 15]
    return a


def lined_up(rows, used10, notes, use10, real):
    """Slots for notes, looked up by start + key in rows (see alone_slots); each slot becomes the one most real notes
    sit on, else moves by the most common shift. -1 = not found."""
    if not len(rows):
        return np.full(len(notes), -1, np.int64)
    a = project_slots(rows[:, 4], used10, use10)

    def code(r):  # start + key as one number (keys -8192 .. 8191)
        return r[:, 0] * 16384 + (r[:, 2] + 8192)
    rc = code(rows)
    o = np.lexsort((rows[:, 3], rows[:, 1], rc))
    rc, a, fine_rows = rc[o], a[o], rows[o]
    stacked = np.zeros(len(rc), bool)  # told apart by end + velocity too
    same = rc[1:] == rc[:-1]  # 2026-11-14: a paste's stacked tracks all showed the first one's colour
    stacked[1:] |= same
    stacked[:-1] |= same

    def look(r):
        c = code(r)
        lo, hi = np.searchsorted(rc, c), np.searchsorted(rc, c, "right")
        out = np.where(hi > lo, a[np.minimum(lo, len(rc) - 1)], -1)
        many = hi - lo > 1
        if many.any():
            fr = np.column_stack([rc[stacked], fine_rows[stacked][:, 1], fine_rows[stacked][:, 3]])
            fq = np.column_stack([c[many], r[many, 1], r[many, 3]])
            inv = np.unique(np.concatenate([fr, fq]), axis=0, return_inverse=True)[1].ravel()
            table = np.full(int(inv.max()) + 1, -1, np.int64)
            table[inv[:len(fr)]] = a[stacked]
            got = table[inv[len(fr):]]
            out[many] = np.where(got >= 0, got, out[many])
        return out
    out = look(np.asarray(notes, np.int64))
    if real is None or not len(real):
        return out
    pair = np.column_stack([look(real), real[:, 4]])
    pair = pair[pair[:, 0] >= 0]
    if not len(pair):
        return out
    pairs, counts = np.unique(pair, axis=0, return_counts=True)
    best = {}
    for (k, v), c in zip(pairs.tolist(), counts.tolist()):
        if c > best.get(k, (None, 0))[1]:
            best[k] = (v, c)
    d = pairs[:, 1] - pairs[:, 0]
    ds, dc = np.unique(np.repeat(d, counts), return_counts=True)
    shift = int(ds[dc.argmax()])
    # below 0: moved up by whole channel sets (same colour); tester 2026-11-15: all of them fell on one slot at -1
    per = 16 if use10 or used10 else 15

    def moved(k):
        k += shift
        return k if k >= 0 else k + -(k // per) * per
    kinds, back = np.unique(out, return_inverse=True)  # one look-up per distinct slot, not per note
    return np.array([best[k][0] if k in best else moved(k) if k >= 0 else -1 for k in kinds.tolist()],
                    np.int64)[back.ravel()]


def colour_slots_of(sh, mine, make, rounds):
    """App.colour_slots without the App: make = notes_tracks, rounds = App.rounds_apart()'s value. Returns a slot per
    colour."""
    vals, counts = np.unique(mine[:, 4], return_counts=True)
    most = int(vals[counts.argmax()])
    n, t = make(dict(sh, _rounds=True) if rounds and has_colours(sh) else sh)
    n = np.asarray(n, np.int64).reshape(-1, 4)
    colour = (np.unique(np.asarray(t, np.int64), return_inverse=True)[1].ravel() if t is not None
              else np.zeros(len(n), np.int64))
    if not len(colour) or colour.max() == 0:
        return [most]
    have = mine[:, 0] * 1024 + mine[:, 2]
    o = np.argsort(have, kind="stable")
    have, slot = have[o], mine[o, 4]
    want = n[:, 0] * 1024 + n[:, 2]
    lo, hi = np.searchsorted(have, want), np.searchsorted(have, want, side="right")
    many = hi - lo
    each = np.repeat(lo, many) + np.arange(int(many.sum())) - np.repeat(np.cumsum(many) - many, many)
    colours = int(colour.max()) + 1
    pair = np.repeat(colour, many) * len(vals) + np.searchsorted(vals, slot[each])
    weight = np.bincount(pair, 1.0 / np.repeat(many, many), colours * len(vals)).reshape(colours, len(vals))
    best = weight.max(axis=1)
    out, taken = [most] * colours, set()
    for k in sorted(range(colours), key=lambda k: -best[k]):
        if best[k] <= 0:
            continue  # none of its notes found: keeps the most used slot
        order = np.argsort(-weight[k], kind="stable")
        pick = order[0]
        for j in order:
            if weight[k, j] < best[k] * 0.5:
                break
            if int(vals[j]) not in taken:
                pick = j
                break
        out[k] = int(vals[pick])
        taken.add(out[k])
    return out


class AppOffrange:
    def keeps_offrange(self):
        """Settings "Keep notes made there" on and some Space to keep them in (user 2026-11-08: without Space the tick
        is greyed, so it counts as off)."""
        return bool(self.keep_offrange.get() and (self.space_keys.get() > 0 or self.space_bars.get() > 0))

    def offrange_tracks(self, sh):
        """(notes, tracks) of sh's notes past the keys / before beat 0, from the remembered lifted notes; empty when
        Keep is off."""
        from notes.engine import off_part
        from notes.mask import silent
        empty = np.zeros((0, 4), np.int64), None
        if not self.keeps_offrange() or sh.get("hz") or silent(sh):
            return empty
        out = past_edges(sh, self.keys, self.ppq)
        if out is None:
            return empty
        lifted, up, room, later = out
        with rows_up_to(room - 1):
            notes, tracks = self.notes_tracks(lifted, room)
        if not len(notes):
            return empty
        return off_part(notes, tracks, up, self.keys, round(later * self.ppq))

    def kept_notes(self, sh):
        """sh's (start, end, key, velocity) notes for the tools: with Keep on, the kept notes past the keys / before
        beat 0 too (a note across beat 0 whole); else notes_of."""
        if not self.keeps_offrange() or sh.get("hz"):
            return self.notes_of(sh)
        out = past_edges(sh, self.keys, self.ppq)
        if out is None:
            return self.notes_of(sh)
        lifted, up, room, later = out
        with rows_up_to(room - 1):
            n = np.array(self.notes_tracks(lifted, room)[0][:, :4], np.int64, copy=True)
        n[:, 2] -= up
        n[:, :2] -= round(later * self.ppq)
        return n

    def offrange_changed(self, remake=True):
        """Settings "Keep notes made there" / Opacity / Space changed: redo the kept notes (no undo step). remake False
        (Opacity, Wrap): only repaint, since remaking drops Exact colours and takes ~1 s at 1 M kept notes."""
        from roll.roll_draw import OFF_FADE
        OFF_FADE[0] = min(100, max(1, int(self.offrange_opacity.get())))
        if remake or not self.keeps_offrange():
            # as after an edit: a big project does it in the background (App._start_coming), kept notes too
            self.shapes_changed()
            if self._bg_notes:  # background notes still coming: shapes_changed finishes the rest
                return
        self.made_version += 1
        self.off_masked = self.masked_offrange() if self.mask_preview.get() else None
        self._outgoing = None
        self.track_view()
        self.roll.request_redraw()
        self.update_status()  # updates the red "+n off-range" count
        self.play_changed()  # Wrap them around: playback changes from now on

    def wraps_offrange(self):
        """Settings "Wrap them around" on, and kept notes working."""
        return self.keeps_offrange() and bool(self.wrap_offrange.get())

    def outgoing(self):
        """Notes that leave Spiderweb (exports, Domino copies, playback): rendered rows, plus wrapped kept notes when
        Wrap is on. Made only when asked; never part of app.rendered."""
        return self.outgoing_layout()[0]

    def outgoing_layout(self):
        """(notes, voice_slots {shape: {track: slot}}) as written in the export: Hz bass and pasted CCs follow the
        written channels. Wrap off or nothing wrapped = (rendered, voice_slots). Colour step being edited (edit_shown):
        the whole result."""
        wrap = self.wraps_offrange() and bool(len(self.off_all))
        hidden = self.edit_shown
        if not wrap and not hidden:
            return self.rendered, self.voice_slots
        key = (self.made_version, id(self.rendered), id(self.off_all), self.ppq, self.keys, self.channel_mode.get(),
               wrap, hidden)
        if self._outgoing is not None and self._outgoing[0] == key:
            return self._outgoing[1]
        mode = self.channel_mode.get()
        got = all_notes(self.shapes, self.ppq, self.keys, mode, self.channel_split, self.all16(), self.notes_tracks,
                        rounds=self.rounds_apart(), order=self.in_order(), keep=self.keep_colours.get(),
                        busy=self.cc_busy(mode), own=self.own_channels(), overlaps=self.overlap_rule(), wrap=wrap,
                        kept=self.keeps_offrange())  # laid on the same tracks as shown
        self._outgoing = (key, (got[2], got[4]))
        return self._outgoing[1]

    def wrapped_rows(self):
        """(rows, boxes, clash) for the piano roll (user 2026-11-08): rows = kept notes where they land; boxes = (owner,
        t0, t1, k0, k1) landing areas, Selected shapes only; clash = (start, end, key) spots where a landing note sits
        on a real one (drawn red)."""
        none = (NO_NOTES, [], np.zeros((0, 3), np.int64))
        mode = self.show_wrapped.get()
        off = self.off_drawn
        if mode == "off" or not len(off) or not self.wraps_offrange():
            if self._wrapped is not None:
                self._wrapped = None
                self.wrap_version += 1
            return none
        sels = frozenset(self.sels) if mode == "selected" else None
        key = (self.made_version, self.off_version, id(off), id(self.rendered), sels, mode, self.keys)
        if self._wrapped is not None and self._wrapped[0] == key:
            return self._wrapped[1]
        if sels is not None:
            off = off[np.isin(off[:, 5], list(sels))] if sels else off[:0]
        rows, ok = wrap_landing(off, self.keys)
        boxes = []
        if mode == "selected" and len(rows):
            below = off[ok, 2] < 0  # from under key 0: lands at the top
            for owner in np.unique(rows[:, 5]).tolist():
                mine = rows[:, 5] == owner
                for side in (below, ~below):
                    r = rows[mine & side]
                    if len(r):
                        boxes.append((owner, int(r[:, 0].min()), int(r[:, 1].max()), int(r[:, 2].min()),
                                      int(r[:, 2].max())))
        got = rows, boxes, landing_clashes(rows, self.rendered)
        self._wrapped = (key, got)
        self.wrap_version += 1
        return got

    def export_view(self, on):
        """W held on the piano roll (user 2026-11-08): show what the export gets (App.outgoing), hiding kept notes,
        landing copies, red marks and boxes. Only with Keep and Wrap on."""
        on = bool(on) and self.wraps_offrange()
        if on == self.export_held:
            return
        self.export_held = on
        self.track_view()
        self.roll.request_redraw()

    def export_drawn(self):
        """track_view's last step while W is held: drawn from App.outgoing, not the piano roll's notes."""
        out = self.outgoing()
        self.drawn, self.behind_owner = self.track_list.filtered(out, track_ids(out[:, 4]), len(self.shapes))
        self.picture_owners = self.picture_owners_all if self.behind_owner is None else np.append(
            self.picture_owners_all, False)

    def scrub_wrapped(self):
        """Wrapped rows for right-drag listening, over the shown kept notes (user 2026-11-08: heard whenever Wrap is on,
        whatever Show wrapped notes says). Kept until off_drawn or keys change."""
        off = self.off_drawn
        if not len(off) or not self.wraps_offrange():
            return NO_NOTES
        key = (self.made_version, self.off_version, id(off), self.keys)
        got = getattr(self, "_scrub_wrap", None)
        if got is None or got[0] != key:
            got = self._scrub_wrap = (key, wrap_landing(off, self.keys)[0])
        return got[1]

    def offrange_rows(self, stash):
        """Kept notes as rendered rows (start, end, key, velocity, slot, owner), see-through. Laid with all notes (user
        2026-11-18: as if inside the valid key range), so each has its channel. Never in rendered. Editing a colour
        step: shapes as shown."""
        if not self.keeps_offrange() or self.companion is not None or not self.shapes:
            return NO_NOTES
        off = stash.get("off")
        return NO_NOTES if off is None else off

    def kept_mask_world(self, pattern=None):
        """Mask inputs over kept notes (user 2026-11-08: masks work on them like any note); None = no mask or kept note.
        pattern = rows the masks cover; with it, pattern_off's kept notes (Single + sounding masks: their own notes out,
        2026-11-18)."""
        po = getattr(self, "pattern_off", None)
        off = po if pattern is not None and po is not None else self.off_all
        if not len(off) or not any(map(is_mask, self.shapes)):
            return None
        from notes.engine import whole_notes_tracks
        up = self.keys * max(1, int(self.space_keys.get()))
        nkeys = self.keys + 2 * up
        shapes = [dict(sh, pts=[[b, p + up] for b, p in sh["pts"]], _up=up) if is_mask(sh) and "pts" in sh else sh
                  for sh in self.shapes]
        real = self.rendered if pattern is None else pattern
        real = real[np.isin(real[:, 5], np.unique(off[:, 5]))]
        notes = np.concatenate([np.column_stack([real, np.zeros(len(real), np.int64)]),
                                np.column_stack([off, np.ones(len(off), np.int64)])])
        notes[:, 2] += up
        ppq = self.ppq

        def notes_of(s):
            if "_up" in s:  # fills make rows that high too (paths.rows_up_to)
                with rows_up_to(nkeys - 1):
                    return whole_notes_tracks({k: v for k, v in s.items() if k != "_up"}, ppq, nkeys,
                                              over_top=True)[0]
            n = np.array(self.notes_of(s), np.int64, copy=True).reshape(-1, 4)
            n[:, 2] += up
            return n
        return shapes, notes, nkeys, up, notes_of

    def masked_offrange(self):
        """off_all as the mask preview shows it: covered kept rows as faint ghosts (velocity -1) plus the visible parts;
        None = no mask over kept notes."""
        world = self.kept_mask_world()
        if world is None:
            return None
        import notes.mask as mask_mod
        shapes, notes, nkeys, up, notes_of = world
        saved = dict(mask_mod._shown)  # mask_view's memory is the real notes' one (Apply mask reuses it): put it back
        # after
        try:
            rows, covered = mask_view(notes, shapes, self.ppq, nkeys, notes_of, None, GHOST_FADE[0] > 0)
        finally:
            mask_mod._shown.clear()
            mask_mod._shown.update(saved)
        if not covered:
            return None
        rows = rows[rows[:, 6] == 1][:, :6].copy()
        rows[:, 2] -= up
        return rows

    def masked_kept_shown(self):
        """For Apply mask: {unit: the kept rows (rendered's columns) it shows}, worked out like the preview
        (mask.worked_now)."""
        from notes.mask import unmasked, worked_now
        world = self.kept_mask_world(self.pattern)
        if world is None:
            return {}
        shapes, notes, nkeys, up, notes_of = world
        units, shown = worked_now(shapes, unmasked(notes, shapes), self.ppq, nkeys, notes_of)
        out = {}
        for unit in units:
            got = shown(unit)[1]
            got = got[got[:, 6] == 1][:, :6].copy() if len(got) else got[:, :6]
            if len(got):
                got[:, 2] -= up
                out[tuple(unit)] = got
        return out
