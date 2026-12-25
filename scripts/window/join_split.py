"""Join (selected lines / polylines / freehand strokes / curves / arcs -> one curve) and Split (a joined curve back
into pieces, any of those cut in two where it was right-clicked, a custom shape into its separate drawings). The
maths is in notes/joined.py."""

import copy
import math
import uuid
from tkinter import messagebox, ttk
from types import SimpleNamespace

import numpy as np

from files.lang import tr, trn
from notes.arc import arc_circle, arc_points
from notes.between import group_of, turns as between_turns
from notes.convert import (CAN_TURN, has_edge_strum, losses, originals, shared_settings, to_live, velocity_changed,
                           without_edge_strums)
from notes.bezier import nearest, nearest_exact, split
from notes.custom import pack_notes, unpack_notes
from notes.even_steps import even_joined
from notes.fillgaps import fill_gaps as filled, needs_fill
from notes.passengers import pack_cc, unpack_cc
from files.own_tracks import COUNT_MOST
from notes.engine import as_made, cached_arrays, shape_notes_tracks, whole_notes_tracks, shape_path
from notes.gateflip import put_back, turn_velocities
from notes.loaded import clean_extract, extract_groups, held_extract
from notes.mask import SKIP10, is_mask
from notes.engine import free_box, past_edges
from notes.paths import rows_up_to
from notes.custom import ROUND
from notes.recolour import box_of, can_recolour, carried, is_recoloured, reverse_list, reversed_rc, without_recolour
from notes.merge import edge_moves, low_corner, merge_parts, reshaped_parts, unmerged
from notes.glue import for_part as glue_for_part, glue_box
from notes.pattern import bake_shape, has_formula
from notes.lasso import inside_point, knife_spans, lasso_notes, loop_crossings, path_middle, rows_taken, takes, touches
from notes.slice import EPS, clip_segment, crossings, slice_custom, slice_notes
from notes.pen import band_reach, thick_of
from notes.sliced import (BIG, CANT, carry_drawn, completed, cut_group, cut_in_two, keep_velocity, keep_was, keyed_pieces,
                          line_crossings, paths_of, source, spot_inside,
                          knife_hits, knife_in_two, moved_by, notes_across, rejoined, slice_in_two, split_here_ok, tooled)
from notes.smooth import smooth_path
from notes.joined import (custom_groups, join_shapes, join_velocity, joined_end_dot, piece_velocity, sections,
                          split_at, split_custom, split_pieces)
from notes.tumour import LINE_KINDS, split_tumour
from roll.roll_shared import cached_path, cached_strokes
from window import look
from window.subtract_window import carry_subtract
from window.extend_window import carry_extend
from window.sustain_window import carry_stops
from window.widgets import Tooltip

TOUCH_PX = 8  # ends this close on screen (scaled) count as touching
ON_PX = 1e-6  # cuts at a line crossing; a corner counts only when this close


def shown_code(a):
    """Note rows -> start and key as one number (keys < 1024)."""
    return a[:, 0] * 1024 + (a[:, 2] & 1023)


def shown_slots(rows, notes, colour):
    """Rendered rows + notes + colour per note -> each note's shown slot, or None if a colour has no note shown at its
    start."""
    if not len(rows):
        return None
    # match by start, key and velocity first, then start and key
    found = np.zeros(len(notes), bool)
    row_slot = np.zeros(len(notes), np.int64)
    # length first, capped at 2^16 to fit int64 on long songs
    def code(a, level):
        c = shown_code(a)
        if level:
            c = c * 128 + np.clip(a[:, 3], 0, 127)
        if level == 2:
            c = c * (1 << 16) + np.clip(a[:, 1] - a[:, 0], 0, (1 << 16) - 1)
        return c.astype(np.int64)
    for level in (2, 1, 0):
        have = code(rows, level)
        o = np.argsort(have, kind="stable")
        have, slots = have[o], rows[o, 4]
        want = code(notes, level)
        got = np.minimum(np.searchsorted(have, want), max(len(have) - 1, 0))
        hit = (have[got] == want) & ~found
        row_slot[hit] = slots[got[hit]]
        found |= hit
    at = np.arange(len(notes))
    names, inv = np.unique(colour, return_inverse=True)
    inv = inv.ravel()
    first = np.full(len(names), -1, np.int64)
    hit = np.flatnonzero(found)
    first[inv[hit[::-1]]] = row_slot[at[hit[::-1]]]
    if (first < 0).any():
        return None
    return first[inv]


def per_note_slots(rows, notes, slots):
    """Slot per note: the rows' slot where start, key, velocity and length match (same counts), else the colour's
    slot."""
    def code(a):
        c = (shown_code(a) * 128 + np.clip(a[:, 3], 0, 127)) * (1 << 16)
        return (c + np.clip(a[:, 1] - a[:, 0], 0, (1 << 16) - 1)).astype(np.int64)
    cr, cn = code(rows), code(notes)
    ur, nr = np.unique(cr, return_counts=True)
    un, nn = np.unique(cn, return_counts=True)
    both, ir, i_n = np.intersect1d(ur, un, return_indices=True)
    good = both[nr[ir] == nn[i_n]]
    if not len(good):
        return slots
    on_n, on_r = np.isin(cn, good), np.isin(cr, good)
    ni, ri = np.flatnonzero(on_n), np.flatnonzero(on_r)
    ni = ni[np.lexsort((slots[ni], cn[ni]))]
    ri = ri[np.lexsort((rows[ri, 4], cr[ri]))]
    out = np.array(slots, np.int64, copy=True)
    out[ni] = rows[ri, 4]
    return out


def multi_slots(rows, multi):
    """Rendered rows + Multi channel rows -> copy with each note's slot (the note on its start and key, else the most
    common slot)."""
    rows = rows.copy()
    if not len(multi):
        return rows
    vals, counts = np.unique(multi[:, 4], return_counts=True)  # slot numbers can be huge: count only the ones present
    most = int(vals[counts.argmax()])
    # start and key as one number; keys -4096..4095: notes past a keyboard's reach
    have = multi[:, 0].astype(np.int64) * 8192 + (multi[:, 2] + 4096)
    o = np.argsort(have, kind="stable")
    have, slot = have[o], multi[o, 4]
    want = rows[:, 0].astype(np.int64) * 8192 + (rows[:, 2] + 4096)
    at = np.searchsorted(have, want, side="right") - 1  # two notes on one spot: the later one wins
    found = (at >= 0) & (have[np.maximum(at, 0)] == want)
    rows[:, 4] = np.where(found, slot[np.maximum(at, 0)], most)
    return rows


def by_owner(rows):
    """Rendered rows -> function giving a shape number's rows, in order (sorted once)."""
    o = np.argsort(rows[:, 5], kind="stable")
    rows = rows[o]
    owners = rows[:, 5]
    return lambda i: rows[np.searchsorted(owners, i):np.searchsorted(owners, i, side="right")]


def line_tracks(owner, slot):
    """Owner shape and slot -> one track number (owner << 40 | slot; slots stay under 2 ** 40)."""
    return np.asarray(owner, np.int64) << 40 | np.asarray(slot, np.int64)


def without10(sh, use10):
    """Turn into plain notes: channel 10 stays in use only if a note is on it; else tracks are remade with it
    skipped."""
    rows = unpack_notes(sh["notes"])
    on10 = bool(use10 and len(rows) and (rows[:, 4] % 16 == 9).any())
    if use10 and len(rows) and not on10:
        rows = rows.copy()
        t = rows[:, 4]
        back = lambda t: t // 16 * 15 + np.array([SKIP10.index(c) if c != 9 else 0 for c in range(16)])[t % 16]
        rows[:, 4] = back(t)
        sh["notes"] = pack_notes(rows)
        if "cc" in sh:  # its CCs' tracks too
            ev = unpack_cc(sh["cc"])
            ks = back(np.array([e[1] for e in ev], np.int64)).tolist()
            sh["cc"] = pack_cc([(e[0], k, e[2], e[3]) for e, k in zip(ev, ks)])
    sh["slots10"] = on10  # asked before renumbering: channel 11 becomes slot 9 there (user 2026-10-20)
    return sh


def span(sh):
    # wide pen's velocity line spans the whole band; cut pieces over the same times; band_reach's 1 = ticks per beat
    got = band_reach(sh, 1)
    if got:
        return got
    bs = [b for b, _ in cached_path(sh)]
    return min(bs), max(bs)


def last_note(olds, new):
    """Last-note dot for new from olds, and whether each old last note stays."""
    return joined_end_dot([(sh.get("end_dot"), cached_arrays(sh)) for sh in olds], cached_arrays(new),
                          olds[0].get("end_dot"))


def carry_recolour(app, whole, parts):
    """Gives each piece of a recoloured whole the whole's colour box, so its colours hold when moved. Changes parts."""
    if not is_recoloured(whole):
        return

    def box(s):
        s = without_recolour(s)
        notes, _ = app.notes_tracks(s)
        return (free_box(s, notes, app.notes_tracks, app.keys) or box_of(notes)) if len(notes) else None
    w = box(whole)
    for p in parts if w else ():
        b = box(p) if isinstance(p.get("recolour"), dict) else None
        if b:
            p["recolour"] = carried(whole["recolour"], w, b)


def part_glue(part, whole):
    """Keeps the glue boxes inside a piece cut from whole, at their song places. A sliced piece gets none: the whole's
    glue is already done before the cut (sliced.py)"""
    if part.get("cut") and not whole.get("cut"):
        return
    if isinstance(whole.get("glue"), list):
        from notes.fx import glue_groups, regrouped, tidy_glue
        a, b = glue_box(np.concatenate(cached_arrays(whole))), glue_box(np.concatenate(cached_arrays(part)))
        # each glue place keeps its own boxes; numbers shift when some are not in this part
        got, fx = regrouped([glue_for_part(g, a, b) or [] for g in glue_groups(whole["glue"], part.get("fx"))],
                            part.get("fx"))
        if fx:
            part["fx"] = fx
        else:
            part.pop("fx", None)
        if got:
            part["glue"] = got
        else:
            part.pop("glue", None)
            tidy_glue(part)


JOIN_KINDS = tr("join_split.lines_polylines_freehand_strokes_curves")
LINE_FILL_TIP = tr("join_split.lines_can_t_be_filled_turn")


class JoinSplit:
    """Mixed into App."""

    def _build_line_fill(self):
        """Greyed Inside row for lines, with the tip on why they can't be filled."""
        row = self.line_fill_row = ttk.Frame(self.settings)
        lb = ttk.Label(row, text=tr("join_split.inside"), foreground=look.FAINT_TEXT)
        lb.pack(side="left")
        Tooltip(lb, LINE_FILL_TIP)  # one tip per part: a tip on the row too showed twice
        # one greyed dropdown showing Empty, like a custom shape's Inside (user 2026-10-28)
        box = ttk.Combobox(row, state="disabled", width=12,
                           values=(tr("join_split.empty"), tr("join_split.fill"), tr("join_split.spam"),
                                   tr("join_split.outline_spam")))
        box.current(0)
        box.pack(side="left", padx=(5, 0))
        Tooltip(box, LINE_FILL_TIP).why = LINE_FILL_TIP  # always greyed: the tip gives the reason

    def sync_line_fill(self):
        self._rows["line_fill"] = bool(self.sels) and all(
            i < len(self.shapes) and self.shapes[i]["kind"] in LINE_KINDS for i in self.sels)
        self.layout_rows()

    def kind_word(self, sh):
        """Kind word for messages; plain notes made from a shape read as pasted notes."""
        if sh.get("made") == "plain" and not sh.get("merge") and not sh.get("unmerge"):
            return tr("app.pasted_notes")
        return self.plain_label(sh).split(":")[0]

    def live_problem(self):
        """Reason the selection can't become a live shape, or None."""
        sels = [i for i in self.sels if i < len(self.shapes)]
        if not sels:
            return tr("join_split.select_the_shapes_to_turn_into", JOIN_KINDS=JOIN_KINDS)
        shapes = [self.shapes[i] for i in sels]
        if any(sh["kind"] not in CAN_TURN or sh.get("text") or "notes" in sh for sh in shapes):
            other = sorted({self.kind_word(sh) for sh in shapes
                            if sh["kind"] not in CAN_TURN or sh.get("text") or "notes" in sh})
            return tr("join_split.only_and_custom_shapes_can_be", JOIN_KINDS=JOIN_KINDS,
                      join=tr("roll_funnel.and").join(other).lower())
        if all(sh["kind"] == "custom" for sh in shapes) and len(shapes) == 1:
            return tr("join_split.it_s_a_custom_shape_already")
        return None

    def shared_into(self, olds):
        """Tracks all of olds were laid on (or []), and True when some were on tracks but not the same ones."""
        from window.app import placed_on
        own = self.own_channels()
        laid = [placed_on(sh, own) for sh in olds]
        if laid[0] and all(p == laid[0] for p in laid):
            return laid[0], False
        return [], any(laid)

    def keep_into(self, news, laid, first):
        """Gives the new shapes the tracks olds shared ([] = automatic) and first's channel-10 setting."""
        from window.app import can_go_in
        for sh in news:
            for key in ("into", "cols", "into_gap", "into_rest", "slots10", "into_new"):
                sh.pop(key, None)
            if laid and can_go_in(sh):
                sh["into"] = list(laid)
                if isinstance(first.get("slots10"), bool):
                    sh["slots10"] = first["slots10"]

    def turn_into_live(self):
        """Selected shapes -> one live shape, at the first one's place."""
        self.commit_typing()  # a typed number goes into the shapes first
        self.colour_edit_leave()  # finish a colour step being edited first
        problem = self.live_problem()
        if problem:
            self.status.config(text=problem)
            return
        order = sorted(self.sels)
        olds = [self.shapes[i] for i in order]
        lost = losses(olds)
        laid, mixed = self.shared_into(olds)
        if mixed:
            lost.append(tr("join_split.leaves_tracks"))
        if lost and not messagebox.askokcancel(
                tr("join_split.spiderweb"), tr("join_split.turning_these_into_a_live_shape") + "\n• ".join(lost) +
                tr("join_split.split_into_separate_shapes_or_ctrl"), icon="warning", parent=self):
            return
        new = to_live(olds, [cached_strokes(sh) for sh in olds], self.defaults, self.custom_defaults,
                      self.roll.sy / self.roll.sx if self.roll.sx else None)
        regridded = even_joined(new, olds, self.ppq)
        self.keep_into([new], laid, olds[0])
        carry_stops(self, olds, [new])  # Sustain stops keep their ticks
        self.roll.cancel_draft()
        self.push_undo(name=tr("join_split.turn_into_live_shape"))
        self.unlink_groups(order)  # unlink groups before the shapes move (an Add between group: plain shapes first;
        # user)
        at = order[0]
        for i in reversed(order):
            del self.shapes[i]
        self.shapes.insert(at, new)
        self.select(at)
        self.shapes_changed()
        n = len(olds)
        self.status.config(text=(tr("join_split.turned_the_shape_into_a_live")
                                 if n == 1 else
                                 tr("join_split.turned_shapes_into_a_live_shape", n=n))
                           + (tr("join_split.even_regridded") if regridded else ""))
        self.tips.show("turn_live", wait=True)

    def join_problem(self):
        """Reason the selection can't be joined, or None."""
        sels = [i for i in self.sels if i < len(self.shapes)]
        if len(sels) < 2:
            return tr("join_split.select_two_or_more_to_join", JOIN_KINDS=JOIN_KINDS.replace(' and ', ' or '))
        other = sorted({self.kind_word(self.shapes[i]) for i in sels
                        if self.shapes[i]["kind"] not in LINE_KINDS})
        if other:
            return tr("join_split.only_can_be_joined_selected", JOIN_KINDS=JOIN_KINDS,
                      join=tr("roll_funnel.and").join(other).lower())
        return None

    def split_problem(self):
        """Reason the selection can't be split into separate shapes, or None."""
        if len(self.sels) != 1 or self.sel is None or self.sel >= len(self.shapes):
            return tr("join_split.select_one_shape_to_split_it")
        sh = self.selected()
        if sh["kind"] == "custom" and (sh.get("text") or "notes" in sh) and not merge_parts(sh):
            return tr("join_split.text_and_pasted_notes_can_t")
        if not self.can_split_pieces(sh):
            return (tr("join_split.it_s_all_one_piece_nothing") if sh["kind"] in ("curve", "custom")
                    else tr("join_split.only_joined_curves_and_custom_shapes"))
        return None

    def split_selected(self):
        self.commit_typing()  # a typed number goes into the shape first
        self.colour_edit_leave()  # finish a colour step being edited first
        problem = self.split_problem()
        if problem:
            self.status.config(text=problem)
        else:
            self.split_pieces(self.sel)

    def can_join(self):
        return self.join_problem() is None

    def join_fn(self):
        """joined(shapes) -> the joined shape, or None."""
        roll = self.roll

        def touch(p, q):
            return math.hypot(roll.t2x(p[0]) - roll.t2x(q[0]), roll.p2y(p[1]) - roll.p2y(q[1])) <= TOUCH_PX * self.scale

        def joined(shapes):
            new = join_shapes(shapes, roll.sy / roll.sx, touch)
            if new is not None:
                new.update(shared_settings(shapes)[0])  # glue, chop, claw, strum, Colours: kept when all alike
                join_velocity(new, shapes, [span(sh) for sh in shapes], span(new))
                new["end_dot"] = last_note(shapes, new)[0]
            return new
        return joined

    def joined_shape(self, olds):
        """Joins pieces of one shape back into one piece, or None."""
        joined = self.join_fn()
        new = joined(olds)
        if new is None:
            return None
        again = rejoined(olds, new, joined)
        return None if again == CANT or not again else again

    def join_selected(self):
        self.commit_typing()  # a typed number goes into the shapes first
        self.colour_edit_leave()  # finish a colour step being edited first
        problem = self.join_problem()
        if problem:
            self.status.config(text=problem)
            return
        if self.roll.sx is None:
            return
        joined = self.join_fn()
        order = sorted(self.sels)
        olds = [self.shapes[i] for i in order]
        new = joined(olds)
        if new is None:
            return
        again = rejoined(olds, new, joined)  # rejoin pieces of one shape again, or a bigger piece of them
        if again == CANT:
            self.status.config(text=tr("join_split.cant_rejoin"))
            return
        lost = shared_settings(olds)[1]
        if not again and not last_note(olds, new)[1]:
            lost.append(tr("join_split.last_note_moves"))
        if not again and any(thick_of(sh) for sh in olds):  # a joined curve is a plain line: thick pen lines lose it
            lost.append(tr("join_split.thick_dropped"))
        laid, mixed = self.shared_into(olds)
        if mixed:
            lost.append(tr("join_split.leaves_tracks"))
        if lost and not messagebox.askokcancel(
                tr("join_split.spiderweb"), tr("join_split.joining_these_changes") + "\n• ".join(lost) +
                tr("join_split.ctrl_z_gives_them_back"), icon="warning", parent=self):
            return
        if not again:
            carry_stops(self, olds, [new])
        new = again or new
        self.keep_into([new], laid, olds[0])
        self.roll.cancel_draft()
        self.push_undo(name=tr("join_split.join"))
        self.unlink_groups(order)
        at = order[0]
        for i in reversed(order):
            del self.shapes[i]
        self.shapes.insert(at, new)
        self.select(at)
        self.shapes_changed()
        pieces = len(new.get("gaps", [])) + 1
        self.status.config(text=tr("join_split.joined_shapes_into_one_curve", n=len(order)) +
                           (tr("join_split.pieces_some_ends_didn_t_touch", pieces=pieces) if pieces > 1 else ""))
        self.tips.show("join", wait=True)

    def pieces(self):
        """Indexes of the selected pieces cut from another shape that still have a cut line."""
        return [i for i in sorted(self.sels) if i < len(self.shapes) and self.shapes[i].get("cut")
                and not self.shapes[i]["cut"].get("mould")  # a cut with a shape: its line would be the whole's
                and moved_by(as_made(self.shapes[i])) is not None]

    def make_complete(self):
        """Turn into a complete shape (user): selected pieces forget their cut shape; their notes follow their own
        lines."""
        got = self.pieces()
        if not got:
            return
        self.push_undo(name=tr("join_split.make_complete"))
        for i in got:
            completed(self.shapes[i])
        self.shapes_changed()
        self.status.config(text=tr("join_split.made_complete") if len(got) == 1 else
                           tr("join_split.made_complete_n", n=len(got)))

    def plain_targets(self):
        """Selected shapes that can become plain notes: not pasted notes, pictures or masks; merged shapes yes
        (user)."""
        return [i for i in sorted(self.sels) if i < len(self.shapes) and (sh := self.shapes[i])
                and ("notes" not in sh or sh.get("merge")) and "picture" not in sh and not is_mask(sh)]

    def turn_into_plain_notes(self):
        """Replaces each selected shape by a shape of its notes as they sound now, each on its current channel; one undo
        step (user 2026-10-17)."""
        self.commit_typing()
        self.colour_edit_leave()  # finish a colour step being edited first
        got = self.plain_targets()
        if not got:
            return
        new = self.plain_copies(got)
        if not new:
            self.status.config(text=tr("join_split.plain_nothing"))
            return
        self.made_by(new, "plain")
        self.roll.cancel_draft()
        self.push_undo(name=tr("roll_menu.turn_into_plain_notes"))
        self.put_plain(new)
        self.select_many(got, self.sel if self.sel in got else got[0])
        self.shapes_changed()
        self.status.config(text=trn("join_split.plain_done", len(new), n=len(new)))

    def fill_targets(self):
        """Selected shapes Fill gaps works on: not Hz bass, pictures or masks."""
        return [i for i in sorted(self.sels) if i < len(self.shapes) and (sh := self.shapes[i])
                and not sh.get("hz") and "picture" not in sh and not is_mask(sh)]

    def fill_problem(self, way, same):
        """Reason Fill gaps would do nothing for the selection, or None (notes laid as in Multi channel)."""
        got = self.fill_targets()
        multi = self.multi_kept()[1]
        rows = multi[np.isin(multi[:, 5], got)] if got else multi[:0]
        if not len(rows):
            return tr("fill_gaps.nothing")
        return None if needs_fill(rows, way, same) else tr("fill_gaps.no_gaps")

    def fill_gaps(self, way, same):
        """Closes gaps across the selected shapes' notes (way: right / left / middle; same: which same-start note
        stays), each shape's notes as laid in Multi channel (Single merges same-start notes before the choice counts);
        one undo step"""
        self.commit_typing()
        self.colour_edit_leave()  # finish a colour step being edited first
        got = self.fill_targets()
        if not got:
            self.status.config(text=tr("fill_gaps.nothing"))
            return
        changed, had = [], set()

        def together(rows):
            order = sorted(rows)
            had.update(order)
            both = np.concatenate([rows[i] for i in order])
            owner = np.concatenate([np.full(len(rows[i]), i, np.int64) for i in order])
            out, at = filled(both, way, same)
            changed.append(len(at) != len(both) or not np.array_equal(out, both[at]))
            owner = owner[at]
            o = np.argsort(owner, kind="stable")  # one pass for all shapes: a loop per shape was slow with thousands
            out, owner = out[o], owner[o]
            ends = np.searchsorted(owner, order + [order[-1] + 1])
            return {i: out[ends[j]:ends[j + 1]] for j, i in enumerate(order)}
        self.busy(tr("fill_gaps.busy"))
        try:
            new = self.plain_copies(got, together=together, whole=True)
        finally:
            self.busy(None)
        if not changed:  # no shape had notes
            self.status.config(text=tr("fill_gaps.nothing"))
            return
        if not changed[0]:
            self.status.config(text=tr("fill_gaps.no_gaps"))
            return
        self.plain_kept(new, same == "both")
        self.made_by(new, "fill_gaps")
        gone = [i for i in sorted(had) if i not in new]  # shapes that never had notes stay as they are
        lost = clean_extract([g for i in gone for g in extract_groups(held_extract(self.shapes[i]))])
        if lost and new:  # taken over by the first new shape: loaded notes stay out of the file
            heir = new[min(new)]
            heir["extract"] = clean_extract(extract_groups(heir.get("extract")) + extract_groups(lost))
        self.roll.cancel_draft()
        self.push_undo(name=tr("fill_gaps.undo"))
        self.put_plain(new, in_place=True)
        if gone:
            self.unlink_groups(gone)
            for i in reversed(gone):
                del self.shapes[i]
        kept = [i - sum(j < i for j in gone) for i in got if i not in gone]
        if kept:
            self.select_many(kept, kept[0])
        else:
            self.select_many([], None)
        self.shapes_changed()
        self.status.config(text=trn("fill_gaps.done", len(kept), n=len(kept)))

    def made_by(self, new, command):
        """Stamp each new shape with its command and the old shape's label (call before self.shapes changes)."""
        for i, sh in new.items():
            if i < len(self.shapes):
                sh["made_by"] = [command, self.shape_label(self.shapes[i])]

    def plain_kept(self, new, held=False):
        """Copy what each new shape keeps from the shape it replaces (name, channels, colours, overlaps); held: keep
        overlaps for all."""
        for i, sh in new.items():
            old = self.shapes[i]
            if "notes" in old and not old.get("merge"):  # Plain notes keep their name and made flag.
                sh["name"] = old.get("name", sh["name"])
                if old.get("made"):
                    sh["made"] = old["made"]
            if old.get("own_slots") is True:  # Extract / masked image notes keep fixed channels in every mode.
                sh["own_slots"] = True
            if "picture_notes" in old:
                sh["picture_notes"] = copy.deepcopy(old["picture_notes"])
            if held or old.get("held"):  # Overlaps kept: not cut again by the overlap rule.
                sh["held"] = True

    def own_heard(self, i, rows):
        """Shape i's shown rows -> its own notes as they sound, cut only by its own overlaps, never by other shapes on
        its channel (user took A 2026-11-08: nothing outside the cut changes). Rows as shown if its notes can't all be
        placed."""
        if self.channel_mode.get() == "raw" or not len(rows):
            return rows
        sh = self.shapes[i]
        notes, tracks = self.notes_tracks(sh)
        if not len(notes):
            return rows
        notes = np.asarray(notes, np.int64)[:, :4]
        colour = np.zeros(len(notes), np.int64) if tracks is None else np.asarray(tracks, np.int64)
        code = shown_code
        slots = shown_slots(rows, notes, colour)
        if slots is None and self.channel_mode.get() == "single" and len(np.unique(rows[:, 4])) == 1:
            # Single channel: a hidden colour (no shown start) gets the one channel too.
            slots = np.full(len(notes), int(rows[0, 4]), np.int64)
        if slots is None:
            return rows  # No shown note where the colour starts: its slot is unknown.
        slots = per_note_slots(rows, notes, slots)  # Colours taking turns on several channels get a slot per note.
        got, got_slots = self.heard_overlaps(sh, notes, slots)
        got = np.asarray(got, np.int64)
        got_slots = np.asarray(got_slots, np.int64)
        heard = (got[:, 2] >= 0) & (got[:, 2] < self.keys) & (got[:, 1] > got[:, 0])
        got, got_slots = got[heard], got_slots[heard]
        out = np.zeros((len(got), rows.shape[1]), np.int64)
        out[:, :4], out[:, 4], out[:, 5:] = got, got_slots, rows[0, 5:]
        if not np.isin(code(rows), code(out)).all():
            return rows  # Something else shapes what's shown (a mask, a Hz bass): keep rows as shown.
        out = self.held_cut(i, rows, out, code)
        o = np.lexsort((out[:, 2], out[:, 0]))
        return out[o]

    def held_cut(self, i, rows, out, code):
        """Cut own_heard's notes where another shape's held note (Sustain / Keep both) cuts them as shown; a held note
        is never stretched over them."""
        from notes.sustain import sustain_on
        held = [j for j, s in enumerate(self.shapes)
                if j != i and (s.get("held") is True or "sustain" in s and sustain_on(s))]
        if not held or not len(out):
            return out
        r = np.asarray(self.rendered[:, :6], np.int64)
        walls = r[np.isin(r[:, 5], held)]
        if not len(walls):
            return out
        # Match by start, key, velocity first (stacked held notes: one match cut all tails at the shortest), then start
        # and key.
        shown = rows[np.zeros(len(out), np.int64)]
        found = np.zeros(len(out), bool)
        for level in (1, 0):
            def code_of(a):
                return code(a) * 128 + np.clip(a[:, 3], 0, 127) if level else code(a)
            have = code_of(rows)
            o = np.argsort(have, kind="stable")
            want = code_of(out)
            at = np.minimum(np.searchsorted(have[o], want), len(rows) - 1)
            hit = (have[o[at]] == want) & ~found
            shown[hit] = rows[o[at]][hit]
            found |= hit
        short = found & (shown[:, 1] < out[:, 1]) & (shown[:, 4] == out[:, 4])
        if not short.any():
            return out
        # Held notes of other shapes starting where the shown note ends.
        wall = {(int(s), int(k), int(sl)) for s, k, sl in walls[:, [0, 2, 4]].tolist()}
        # Non-held notes of other shapes stretched over the hidden tail stand on it: no cut there.
        over = r[~np.isin(r[:, 5], held + [i])]
        reach = {}
        for s, e, key, sl in over[:, [0, 1, 2, 4]].tolist():
            reach[(s, key, sl)] = max(e, reach.get((s, key, sl), 0))
        k = np.flatnonzero(short)
        cut = [j for j in k.tolist() if (int(shown[j, 1]), int(out[j, 2]), int(out[j, 4])) in wall
               and reach.get((int(shown[j, 1]), int(out[j, 2]), int(out[j, 4])), 0) < int(out[j, 1])]
        if cut:
            out = out.copy()
            out[cut, 1] = shown[cut, 1]
        return out

    def hidden_slots(self, sh, notes, rows, use10, painted=True):
        """Channels for sh's notes past the edges, lined up with rows: -1 = not found, None = can't work it out.
        painted: colours shown past the edges win."""
        from window.app import all_notes  # app.py imports this file, so import here.
        from window.app_offrange import alone_slots, lined_up
        all16 = self.use_ch10.get()
        off = getattr(self, "off_all", None)
        i = next((k for k, s in enumerate(self.shapes) if s is sh), None)
        if painted and off is not None and len(off) and i is not None and use10 == self.picture_use10:
            shown = off[off[:, 5] == i]
            if len(shown):
                got = lined_up(shown, use10, notes, use10, None)
                if (got >= 0).all():
                    return got

        def alone(shapes, keys):
            got = all_notes(shapes, self.ppq, keys, "auto", self.channel_split, all16, self.notes_tracks,
                            rounds=self.new_rounds.get(), order=all16 and self.ch10_order.get(),
                            own=self.own_channels())
            return got[1], got[2]
        return alone_slots(sh, notes, alone, self.keys, self.ppq, use10, rows)

    def with_hidden(self, sh, rows, use10=None, alone=False, off=None):
        """rows + sh's hidden notes past the edges, each on its colour's slot in rows; inside the edges rows stay. A
        note across beat 0 gets its real start back. use10: rows' slot numbering (None: shown notes'). alone: own
        channels worked out alone; off: kept channels first."""
        use10 = self.picture_use10 if use10 is None else use10
        if alone:
            got = getattr(self, "_own_off", None)
            i = next((k for k, s in enumerate(self.shapes) if s is sh), None)
            off = got[1] if got is not None and got[0] == i else None
        out = past_edges(sh, self.keys, self.ppq)
        if out is None or not len(rows):
            return rows
        lifted, up, room, later = out
        with rows_up_to(room - 1):
            notes, tracks = self.notes_tracks(lifted, room)
        if not len(notes) or tracks is None and not self.keeps_offrange():
            return rows
        notes = np.array(notes[:, :4], np.int64, copy=True)
        notes[:, 2] -= up
        notes[:, :2] -= round(later * self.ppq)
        # No tracks: one colour, all on track 0.
        tracks = np.zeros(len(notes), np.int64) if tracks is None else np.asarray(tracks, np.int64)
        heard = (notes[:, 2] >= 0) & (notes[:, 2] < self.keys) & (notes[:, 1] > 0)
        # Colour slots come from the heard notes found in rows.
        spot = {(max(int(s), 0), int(k)): int(sl) for s, k, sl in zip(rows[:, 0], rows[:, 2], rows[:, 4])}
        slot_of = {}
        for (s, k), t in zip(notes[heard][:, [0, 2]].tolist(), tracks[heard].tolist()):
            if t not in slot_of and (max(s, 0), k) in spot:
                slot_of[t] = spot[(max(s, 0), k)]
        first = int(rows[0, 4])
        rows = np.array(rows, np.int64, copy=True)
        across = heard & (notes[:, 0] < 0)  # Heard notes across beat 0 get their real start back.
        if across.any():
            # Stacked notes across beat 0 are matched one by one, each by its colour's slot.
            # Each note's own slot and velocity tell stacked notes apart (colours taking turns on channels).
            mine = np.flatnonzero(heard)
            clipped = notes[mine].copy()
            clipped[:, 0] = np.maximum(clipped[:, 0], 0)
            colour_slot = np.array([slot_of.get(t, -1) for t in tracks[mine].tolist()], np.int64)
            note_slot = np.full(len(notes), -1, np.int64)
            note_slot[mine] = per_note_slots(rows, clipped, colour_slot)
            at, by_slot, by_vel, spot_of = {}, {}, {}, {}  # Lists of note numbers: taking one removes it from all
            # three.
            for n, (s, e, k, v), t, sl in zip(np.flatnonzero(across).tolist(), notes[across][:, :4].tolist(),
                                              tracks[across].tolist(), note_slot[across].tolist()):
                sl = sl if sl >= 0 else slot_of.get(t)
                at.setdefault((k, e), []).append(n)
                by_slot.setdefault((k, e, sl), []).append(n)
                by_vel.setdefault((k, e, sl, v), []).append(n)
                spot_of[n] = (k, e, sl, v)
            unmatched = []
            for j in np.flatnonzero(rows[:, 0] == 0):
                k, e, sl, v = int(rows[j, 2]), int(rows[j, 1]), int(rows[j, 4]), int(rows[j, 3])
                lists = (by_vel.get((k, e, sl, v)), by_slot.get((k, e, sl)), at.get((k, e)))
                got = next((x for x in lists if x), None)
                if got:
                    n = got.pop(0)
                    rows[j, 0] = notes[n, 0]
                    for other in (at.get(spot_of[n][:2]), by_slot.get(spot_of[n][:3]), by_vel.get(spot_of[n])):
                        if other is not None and other is not got and n in other:
                            other.remove(n)
                else:
                    unmatched.append(j)
            on_key = {}  # Key -> notes across beat 0 on it, built once.
            for n, (k, *_r) in spot_of.items():
                on_key.setdefault(k, []).append(n)
            left = {n for ns in at.values() for n in ns}
            for j in unmatched:
                # Heard row shortened by the overlap fix: its match is the note across beat 0 on its key and slot that
                # runs at least as far.
                k, e, sl = int(rows[j, 2]), int(rows[j, 1]), int(rows[j, 4])
                cand = [n for n in on_key.get(k, ()) if n in left and spot_of[n][1] > e and spot_of[n][2] in (sl, -1)]
                if cand:
                    n = min(cand, key=lambda x: notes[x, 1])
                    rows[j, 0] = notes[n, 0]
                    left.discard(n)
                    for other in (at.get(spot_of[n][:2]), by_slot.get(spot_of[n][:3]), by_vel.get(spot_of[n])):
                        if other is not None and n in other:
                            other.remove(n)
            # Notes across beat 0 with no heard row left keep only the part before the next such note on their key (or
            # beat 0).
            for n in {x for ns in at.values() for x in ns}:
                later = [notes[x, 0] for x in on_key[spot_of[n][0]] if notes[x, 0] > notes[n, 0]]
                notes[n, 1] = min([0] + later)
                heard[n] = False
        hid = ~heard
        if not hid.any():
            return rows
        extra = np.zeros((int(hid.sum()), rows.shape[1]), np.int64)
        extra[:, :4] = notes[hid]
        extra[:, 4] = [slot_of.get(t, -1) for t in tracks[hid].tolist()]
        real = False
        if off is not None and len(off):  # Channels from where they were laid out: exact.
            from window.app_offrange import lined_up
            got = lined_up(off, use10, extra, use10, None)
            real = bool((got >= 0).all())
            extra[:, 4] = np.where(got >= 0, got, extra[:, 4])
        lost = extra[:, 4] < 0  # Colours with no heard note to copy from: the shape's channels worked out alone,
        if lost.any():  # lined up with the heard ones (user 2026-11-18: a paste mostly before beat 0 merged into one
        # channel).
            got = self.hidden_slots(sh, extra[lost], rows, use10)  # None: the first channel.
            extra[lost, 4] = got if got is not None else first
            extra[lost & (extra[:, 4] < 0), 4] = first
        extra[:, 5:] = rows[0, 5:]
        both = np.concatenate([rows, extra])
        if alone and not real:  # Its own colours, heard and kept from one pass.
            got = self.hidden_slots(sh, both, None, use10, painted=False)
            if got is not None and (got >= 0).all():
                both[:, 4] = got
        return both[np.lexsort((both[:, 2], both[:, 0]))]

    def multi_kept(self):
        """multi_rendered, cached until the notes, shapes or channel mode change; the Fill gaps hint and Fill share
        it."""
        key = (id(self.rendered), self.shapes_gen, self.channel_mode.get())
        kept = getattr(self, "_fill_multi", None)
        if not (kept and kept[0] == key):
            kept = self._fill_multi = (key, self.multi_rendered())
        return kept[1]

    def multi_rendered(self):
        """Returns (use10, notes) numbered as in Multi channel: the shown notes, else worked out as if in Multi
        channel."""
        if self.channel_mode.get() == "auto":
            return self.picture_use10, self.rendered
        from window.app import all_notes  # app.py imports this file, so import here.
        # Raw project ticks: all16() / in_order() / rounds_apart() are off outside Multi channel.
        all16 = self.use_ch10.get()
        stash = {}
        _, use10, multi, _, _, _, _ = all_notes(self.shapes, self.ppq, self.keys, "auto", self.channel_split, all16,
                                       self.notes_tracks, rounds=self.new_rounds.get(),
                                       order=all16 and self.ch10_order.get(), keep=self.keep_colours.get(),
                                       busy=self.cc_busy("auto"), own=self.own_channels(), stash=stash,
                                       kept=self.keeps_offrange())
        # Its kept notes, laid with it; the last two stay, as multi_kept may hand out an older one.
        # Only with kept notes; cleared by shapes_changed.
        if stash.get("off") is not None:
            self._multi_off = [(multi, stash["off"])] + list(getattr(self, "_multi_off", ()))[:1]
        return use10, multi

    def layout_off(self, layout, i):
        """Shape i's kept notes laid out with layout, so they keep their channels; None if that layout is unknown."""
        if layout is self.rendered:
            off = self.off_all
        else:
            off = next((o for m, o in getattr(self, "_multi_off", ()) if m is layout), None)
        if off is None:
            return None
        # Sorted by shape once per array, then sliced.
        got = getattr(self, "_off_by_owner", None)
        if got is None or got[0] is not off:
            o = np.argsort(off[:, 5], kind="stable")
            got = self._off_by_owner = (off, off[o], off[o, 5])
        s, owners = got[1], got[2]
        return s[np.searchsorted(owners, i):np.searchsorted(owners, i, "right")]

    def own_slots(self, i, use10):
        """Shape i's rows in Multi channel as if alone (its group's colour turn), not moved off their colours by
        overlapping shapes (user 2026-10-19: a clash pinned it on the next round of channels). use10: the project's slot
        numbering."""
        from window.app import all_notes  # app.py imports this file, so import here.
        sh = self.shapes[i]
        gid = group_of(sh)
        alone = [s for s in self.shapes if s is sh or gid is not None and group_of(s) == gid]
        all16 = self.use_ch10.get()
        stash = {}
        _, used10, rows, _, _, _, _ = all_notes(alone, self.ppq, self.keys, "auto", self.channel_split, all16, self.notes_tracks,
                                       rounds=self.new_rounds.get(), order=all16 and self.ch10_order.get(),
                                       busy=self.cc_busy("auto", alone), own=self.own_channels(), stash=stash,
                                       kept=self.keeps_offrange())
        me = next(k for k, s in enumerate(alone) if s is sh)
        off = stash.get("off")
        parts = [rows[rows[:, 5] == me].copy(), None if off is None else off[off[:, 5] == me].copy()]
        for r in parts:
            if r is None:
                continue
            r[:, 5] = i
            if use10 and not used10 and not self.in_own_track(sh):  # Channel 10 skipped here: same channels in the
            # project's numbering.
                t = r[:, 4]
                r[:, 4] = t // 15 * 16 + np.asarray(SKIP10)[t % 15]
        # Its kept notes from the same alone pass.
        self._own_off = (i, parts[1])
        return parts[0]

    def mark_cut_of(self, new):
        """Mark new pieces of a sliced shape with cut_of, so the piece left keeps its channels."""
        kept = {cut_group(sh) for k, sh in enumerate(self.shapes) if k not in new} - {None}
        for i in new:
            key = cut_group(self.shapes[i])
            if key in kept:
                new[i]["cut_of"] = key

    def keep_turns(self, made, lap=True):
        """Shapes unlinked from their group keep its colour turn (and repeat unless lap=False) in sh's team; made: shape
        number -> its new shapes. user 2026-11-12: unlinked in-between shapes keep their group's channels."""
        laps = []  # Laps: each unlinked shape keeps its colour turn and repeat (user).
        turns = between_turns(self.shapes, laps)  # Between shapes keep their channels, even with "Repeated colours get
        # new channels" on.
        gids = {group_of(self.shapes[i]) for i in made} - {None}
        # No group left, but the shapes hold their turn from an earlier step of this cut: their pieces still take it.
        for i, sh in enumerate(self.shapes):
            if group_of(sh) in gids and turns[i] is not None:
                sh["team"] = list(turns[i]) + ([laps[i]] if laps[i] is not None else [])
        for i, parts in made.items():
            if turns[i] is not None:
                for p in parts:
                    if not p.get("cycle"):
                        p["team"] = list(turns[i]) + ([laps[i]] if lap and laps[i] is not None else [])

    def put_plain(self, new, in_place=False):
        """Put plain copies in place of their shapes (no undo step); in_place: fill the old dicts, so background work
        can keep them."""
        self.keep_turns({i: [sh] for i, sh in new.items()}, lap=False)
        self.mark_cut_of(new)
        self.unlink_groups(sorted(new))
        for i, sh in new.items():
            if in_place:
                old = self.shapes[i]
                old.clear()
                old.update(sh)
            else:
                self.shapes[i] = sh

    def can_split_pieces(self, sh):
        """True if sh can be split: a curve with several pieces, a live shape made of shapes, a Gate sensitive merge, or
        a drawing with separate parts."""
        if sh["kind"] == "custom" and (originals(sh) or merge_parts(sh)):
            return True
        if sh["kind"] == "curve":
            return len(sections(sh)) > 1
        return (sh["kind"] == "custom" and "notes" not in sh and not sh.get("text") and
                len(custom_groups(sh)) > 1)

    def replace_shape(self, i, parts, velocity=True, name=tr("join_split.split")):
        """Replace shape i with parts (selected); velocity=False: the parts keep their own velocities."""
        old = self.shapes[i]
        self.roll.cancel_draft()
        self.push_undo(name=name)
        if velocity:  # Pieces share one key of their own (keyed_pieces).
            self.keep_turns({i: parts})
            keyed_pieces(old, parts)
        self.unlink_groups([i])
        for p in parts:
            p.pop("between", None)
        whole = span(old)
        for p in parts if velocity else ():  # Pieces of it, not the shapes it was made of.
            piece_velocity(p, old, span(p), whole, lead="cut" in p)
            part_glue(p, old)
            keep_velocity(p)
            keep_was(p, old, span(p), whole)
            carry_drawn([old], p)  # A drawn velocity line stays where it was drawn.
        if velocity:  # Like Slice: hand-set Sustain stops and Gate subtract's graph go to each piece.
            carry_stops(self, [old], parts)
            carry_subtract(self, old, parts)
            carry_extend(self, old, parts)
            carry_recolour(self, old, parts)
        self.shapes[i:i + 1] = parts
        self.select_many(range(i, i + len(parts)), i)
        self.shapes_changed()

    def split_pieces(self, i):
        sh = self.shapes[i]
        if not self.can_split_pieces(sh):
            return
        if sh.get("merge"):  # Gate sensitive merge: its two shapes as they were before it.
            m = sh["merge"]
            got = reshaped_parts(sh, split=True)
            if got:  # Turned / slanted / stretched: the parts that way; the sliding one where it slid.
                back = got[0]
            else:  # Moved, or a part can't follow a flip / turn: from the box's lowest, earliest corner.
                db, dp = ((low_corner(sh["pts"]) - low_corner(m["box"])).tolist() if m.get("box") else
                          (sh["pts"][0][0] - m["at"][0], sh["pts"][0][1] - m["at"][1]) if m.get("at") else (0, 0))
                back = copy.deepcopy(m["parts"])
                for p in back:
                    p["pts"] = [[b + db, q + dp] for b, q in p["pts"]]
            if not sh.get("own_vel"):  # Velocity changed: each shape takes the line where its notes sat.
                moves = [(0.0, 0.0)] * 2 if got else edge_moves(m)
                line = sh
                if sh.get("gate_flip"):  # Line as before the gate aware flip.
                    line = copy.deepcopy(sh)
                    turn_velocities(line)
                for p, (d0, d1) in zip(back, moves):
                    lo, hi = span(p)
                    piece_velocity(p, line, (lo + d0, hi + d1), span(sh))
                    p.pop("own_vel", None)
            put_back(back, m.get("flips"))  # Gate flips restored (user: as before merging).
            self.replace_shape(i, back, velocity=False, name=tr("join_split.split_back_into_the_old_shapes"))
            self.status.config(text=tr("join_split.back_to_the_shapes_it_was", n=2))
            return
        if sh.get("unmerge"):  # Merged keeping shapes separate: the shape its notes were.
            self.replace_shape(i, unmerged(sh), velocity=False, name=tr("join_split.split_back_into_the_old_shapes"))
            mid = sh["unmerge"].get("id")
            # Merge leftovers still there go back in too (user 2026-10-19).
            lone = [j for j, s in enumerate(self.shapes) if mid and s.get("leftover_of") == mid]
            if lone:
                self.unlink_groups(lone)
                for j in reversed(lone):
                    del self.shapes[j]
                self.select(i - sum(j < i for j in lone))
                self.shapes_changed()
            self.status.config(text=tr("join_split.back_to_the_shape_it_was"))
            return
        back = originals(sh) if sh["kind"] == "custom" else None
        if back:  # Shapes it was made of (Turn into live shape), as they were.
            if velocity_changed(sh):  # Velocities given since, each over its own time.
                whole = span(sh)
                for p in back:
                    piece_velocity(p, sh, span(p), whole)
            self.replace_shape(i, back, velocity=False, name=tr("join_split.split_back_into_the_old_shapes"))
            n = len(back)
            self.status.config(text=tr("join_split.back_to_the_shape_it_was") if n == 1 else
                               tr("join_split.back_to_the_shapes_it_was", n=n))
            self.tips.show("turn_live", wait=True)
            return
        parts = split_pieces(sh) if sh["kind"] == "curve" else split_custom(sh)
        if len(parts) > 1 and has_edge_strum(sh):  # Pieces would each cut / wrap at their own edges: dropped (user).
            if not messagebox.askokcancel(
                    tr("join_split.spiderweb"), tr("join_split.splitting_changes") + tr("convert.strum_edges_dropped") +
                    tr("join_split.ctrl_z_gives_it_back"), icon="warning", parent=self):
                return
            parts = [without_edge_strums(p) for p in parts]
        self.replace_shape(i, parts)
        self.status.config(text=tr("join_split.split_into_shapes", n=len(parts)))
        self.tips.show("join", wait=True)

    def split_here(self, i, at):
        """Cut a line shape in two where right-clicked (at: screen x, y)."""
        if not split_here_ok(self.shapes[i]):
            self.status.config(text=tr("join_split.split_here_use_slice"))
            return
        got = self.cut_at(self.shapes[i], at)
        if not got:
            self.status.config(text=tr("join_split.can_t_split_there_that_s"))
            return
        baked = has_formula(self.shapes[i])
        self.replace_shape(i, list(got), name=tr("join_split.split_here"))
        self.status.config(text=tr("join_split.split_in_two_baked" if baked else "join_split.split_in_two"))
        self.tips.show("join", wait=True)

    def cut_at(self, sh, at, mark=None, exact=False, spot=None, u=None):
        """Cut a line shape at screen (x, y) into two halves, or None if too near an end. mark: the cut's kind (default
        Split here); exact: no snapping to a near corner; spot: (beat, key) where the notes are cut; u: that spot on the
        path."""
        got = self._cut_at(sh, at, exact)
        if got:
            roll = self.roll
            scale = (abs(roll.t2x(1) - roll.t2x(0)), abs(roll.p2y(0) - roll.p2y(1)))
            cut_in_two(sh, got, got[0]["pts"][-1] if spot is None else spot, scale, mark or {"kind": "split"}, u)
        return got

    def _cut_at(self, sh, at, exact=False):
        roll = self.roll
        if has_formula(sh):  # Each half would lay the whole formula again: bake a plain copy first, as Split does.
            sh = copy.deepcopy(sh)  # The halves still make the whole's notes.
            bake_shape(sh)
        if sh["kind"] == "curve":
            c = copy.deepcopy(sh)
            seg, t, _ = (nearest_exact if exact else nearest)(sh["pts"], roll.to_xy, at.x, at.y, gaps=sh.get("gaps", ()))
            a = self.anchor_near(sh["pts"], seg, at, exact)
            if a is None:  # No anchor there: add one first.
                c["pts"] = split(sh["pts"], seg, t)
                for key in ("sharp", "gaps", "splits"):
                    if c.get(key):
                        c[key] = [x + 1 if x > seg else x for x in c[key]]
                c["sharp"] = sorted(set(c.get("sharp",
                                              [])) | {seg + 1})  # A corner there, so each half keeps its shape.
                a = seg + 1
            got = split_at(c, a)
        elif sh["kind"] == "arc":
            got = self.split_arc(sh, at)
        else:
            got = self.split_line(sh, at, exact)
        return list(got) if got else None

    def slice_along(self, a, b):
        """Cut every shape the Slice line a -> b crosses (beat, key); with Select boxes kept, only the selected shapes,
        inside the boxes. One undo step."""
        roll = self.roll
        boxes = roll.kept_box()
        cuts = [(a, b, None)] if not boxes else [(*s, box) for s, box in ((clip_segment(a, b, box), box)
                                                                           for box in boxes) if s]
        segs = [(sa, sb) for sa, sb, _ in cuts]
        targets = sorted(self.sels) if boxes else self.shown_shapes()
        done, skipped, plain, missed, merges, flat = {}, 0, set(), 0, 0, False
        for i in targets:
            sh = self.shapes[i]
            if self.lasso_pasted(sh):
                # Pasted notes (masks are never cut): cut by time, per row the line crosses.
                pieces, crossed = [sh], False
                for sa, sb, box in cuts:
                    nxt = []
                    for p in pieces:
                        got, hit = slice_notes(p, *self.all_rows(p), sa, sb, self.ppq, box,
                                               None if self.keeps_offrange() else self.keys)  # Kept notes: all rows
                                               # count.
                        crossed |= hit
                        nxt += got or [p]
                    pieces = nxt
                plain.add(i)
                if len(pieces) == 1 and crossed:
                    missed += 1
                    flat |= any(abs(sb[1] - sa[1]) < EPS for sa, sb in segs)
            elif sh["kind"] in ("custom", "funnel") and ("notes" in sh or sh.get("text") or sh.get("hz")):
                if sh.get("merge") and any(any(notes_across(self.notes_of(sh), sa, sb, self.ppq)) for sa, sb in segs):
                    merges += 1  # Touched: say how to cut it (user 2026-10-17).
                continue
            elif (sh["kind"] == "custom" or sh["kind"] in LINE_KINDS) and tooled(sh) or sh["kind"] == "funnel":
                # Pages / glue: notes cut wherever, both pieces keep the drawing (user). Funnel: notes always, each
                # piece drawn on its side.
                pieces, crossed = [sh], False
                for sa, sb in segs:
                    nxt = []
                    for p in pieces:
                        stretch, hit = notes_across(self.notes_of(p), sa, sb, self.ppq)
                        crossed |= hit
                        if stretch:
                            got = [copy.deepcopy(p), copy.deepcopy(p)]
                            hits = (knife_hits(self.notes_of(p), sa, sb, self.ppq) if sh["kind"] in LINE_KINDS
                                    else ())
                            knife_in_two(p, got, sa, sb, stretch, hits)
                        nxt += got if stretch else [p]
                    pieces = nxt
                if len(pieces) == 1 and crossed:
                    skipped += 1
            elif sh["kind"] == "custom":
                pieces = [sh]
                for sa, sb in segs:
                    nxt = []
                    for p in pieces:
                        got = slice_custom(p, sa, sb, self.ppq)
                        if got:  # Pieces keep the notes on their side.
                            slice_in_two(p, got, sa, sb)
                        nxt += got if got else [p]
                    pieces = nxt
                if len(pieces) == 1 and any(crossings(np.concatenate(cached_arrays(sh)), sa, sb) for sa, sb in segs):
                    skipped += 1  # Crossed, but not all the way across.
            elif sh["kind"] in LINE_KINDS:
                pieces = [sh]
                for sa, sb in segs:
                    for u, pt in line_crossings(sh, sa, sb):
                        at = SimpleNamespace(x=roll.t2x(pt[0]), y=roll.p2y(pt[1]), state=0)
                        # (the piece holding that spot of the line; none = on a cut already)
                        k = next((j for j, p in enumerate(pieces) if spot_inside(p, u)), None)
                        if k is None:
                            continue
                        got = self.cut_at(pieces[k], at, {"kind": "slice", "dir": [sb[0] - sa[0], sb[1] - sa[1]]},
                                          exact=True, spot=pt, u=u)
                        if got:
                            pieces[k:k + 1] = got
            else:
                continue
            if len(pieces) > 1:
                done[i] = pieces
        if not done:
            self.status.config(text=tr("join_split.slice_merged") if merges else
                               tr("join_split.slice_partly") if skipped else
                               tr("join_split.slice_flat_missed") if flat else
                               tr("join_split.slice_missed_notes") if missed else tr("join_split.slice_nothing"))
            return
        picked = self.put_pieces(done, plain, tr("join_split.slice"))
        self.select_many(picked, picked[0])
        self.shapes_changed()
        n = sum(len(p) for p in done.values())
        self.status.config(text=tr("join_split.sliced", shapes=trn("n.shapes", len(done), n=len(done)),
                                   pieces=trn("n.pieces", n, n=n)) +
                           (trn("join_split.slice_partly_too", skipped, n=skipped) if skipped else "") +
                           (trn("join_split.slice_merged_too", merges, n=merges) if merges else ""))

    def lasso_cut(self, loop):
        """The Lasso's loop (beat, key points) cuts the notes it takes in; drawn shapes are asked once, then made plain
        (user 2026-10-23). -> True when cut, False when nothing to cut, None when asked and answered No."""
        self.commit_typing()
        self.colour_edit_leave()
        if self.notes_late:  # notes still catching up with a drag: made now
            self.shapes_changed(now=True)
        boxes = self.roll.kept_box() or None
        targets = sorted(self.sels) if boxes else self.shown_shapes()
        drawn, whole = [], []  # drawn shape wholly inside: selected, not asked about
        for i in targets:
            if self.lasso_drawn(self.shapes[i]):
                got = takes(self.notes_of(self.shapes[i]), loop, self.ppq, boxes)
                if got:
                    (drawn if got == "cut" else whole).append(i)
        if drawn:
            if not messagebox.askokcancel(tr("join_split.lasso"), trn("join_split.lasso_ask_plain", len(drawn),
                                                                     n=len(drawn)), icon="question", parent=self):
                return None
            new = self.plain_copies(drawn)
            self.mark_cut_of(new)  # before the cut, so the pieces keep it
        done = {}
        for i in targets:
            sh = new[i] if drawn and i in new else self.shapes[i]
            if self.lasso_line(sh):  # lines: cut where the loop crosses them, staying lines
                got = self.lasso_line_pieces(sh, loop, boxes)
                if got is True:
                    whole.append(i)
                elif got:
                    done[i] = got
                continue
            if not self.lasso_pasted(sh):
                continue
            notes, tracks = self.all_rows(sh)
            got, _ = lasso_notes(sh, notes, tracks, loop, self.ppq, boxes)
            if got:
                got[1]["_inside"] = True
                done[i] = got
            elif len(notes) and touches(notes, loop, self.ppq, boxes):
                whole.append(i)  # all of it inside: selected, not cut
        if not done and not drawn:
            if whole:
                self.select_many(whole, whole[0])
                self.status.config(text=trn("join_split.lasso_whole", len(whole), n=len(whole)))
            else:
                self.status.config(text=tr("join_split.lasso_nothing"))
            return False
        self.roll.cancel_draft()
        self.push_undo(name=tr("join_split.lasso"))
        if drawn:
            self.put_plain(new)
        inside = [self.shapes[i] for i in whole]
        pasted = {i for i in done if not self.lasso_line(self.shapes[i])}  # line pieces get their velocities; pasted
        # notes keep theirs
        picked = self.put_pieces(done, pasted, None, pick=lambda p: p.pop("_inside", False)) if done else []
        for p in (p for parts in done.values() for p in parts):
            p.pop("_inside", None)
        picked += [k for k, s in enumerate(self.shapes) if any(s is w for w in inside)]  # wholly-inside shapes are
        # selected too
        self.select_many(picked, picked[0] if picked else None)
        self.shapes_changed()
        n = len(done)
        self.status.config(text=trn("join_split.lasso_cut", n, n=n) if done else
                           trn("join_split.lasso_whole", len(whole), n=len(whole)))
        return True

    def can_knife(self, sh):
        """sh -> True when Slice with shape can cut it: custom shapes, pasted notes, text (user 2026-10-24); not lines,
        pictures, masks, merged shapes or Hz bass."""
        return sh["kind"] == "custom" and "picture" not in sh and "merge" not in sh and not sh.get("hz") \
            and not is_mask(sh)

    def knife_menu(self):
        """Right-click Slice with shape (user 2026-10-26): the front-most selected shape cuts the shapes behind it (one
        selected) or the other selected ones (several). -> (knife, targets), None when its notes reach none of them."""
        sels = sorted(self.sels)
        if not sels or sels[-1] in self.hidden_shapes or not self.can_knife(self.shapes[sels[-1]]):
            return None
        k = sels[-1]
        among = sels[:-1] if len(sels) > 1 else range(k)
        among = [i for i in among if i not in self.hidden_shapes and not is_mask(self.shapes[i])
                 and "picture" not in self.shapes[i]]
        knife = np.asarray(self.knife_notes(k)) if among else ()
        if not len(knife):
            return None
        t0, t1, k0, k1 = knife[:, 0].min(), knife[:, 1].max(), knife[:, 2].min(), knife[:, 2].max()
        spans = None
        for i in among:
            sh = self.shapes[i]
            if "merge" in sh or sh.get("hz"):  # merged and Hz bass shapes can't be cut
                continue
            ns = np.asarray(self.notes_of(sh))
            if not len(ns) or ns[:, 0].min() >= t1 or ns[:, 1].max() <= t0 or ns[:, 2].min() > k1 \
                    or ns[:, 2].max() < k0:  # quick check: nowhere near the knife
                continue
            spans = knife_spans(knife) if spans is None else spans
            if takes(ns, spans, self.ppq):
                return k, among
        return None

    def knife_notes(self, k):
        """Shape k's notes that cut: only the shown tracks' ones when a track is highlighted in the track list."""
        notes = self.notes_of(self.shapes[k])
        if self.track_list.current is None or getattr(self, "drawn_all", None) is None:
            return notes
        d = self.drawn_all
        return d[(d[:, 5] == k) & np.isin(self.drawn_slots, list(self.track_list.shown_slots()))][:, :4]

    def knife_cut(self, k, only=None):
        """Slice with shape (user 2026-10-26): knife k's notes cut the shown shapes under them; no notes, no cut. Drawn
        shapes, lines and text under it: asked once, then made plain and cut (user 2026-10-26); merged and Hz bass stay
        whole. Inside pieces and wholly-inside shapes end up selected. only: cut just these. -> True when cut."""
        self.commit_typing()
        self.colour_edit_leave()
        if self.notes_late:  # notes still catching up with a drag: made now
            self.shapes_changed(now=True)
        knife = self.shapes[k]
        name = self.shape_label(knife)
        spans = knife_spans(self.knife_notes(k))
        if not spans:
            self.status.config(text=tr("join_split.knife_no_notes", name=name))
            return False
        drawn, whole, skipped = [], [], 0
        targets = [i for i in self.shown_shapes() if i != k and not is_mask(self.shapes[i])
                   and "picture" not in self.shapes[i] and (only is None or i in only)]
        for i in targets:
            sh = self.shapes[i]
            if self.lasso_pasted(sh):
                continue
            got = takes(self.notes_of(sh), spans, self.ppq)
            if not got:
                continue
            if "merge" in sh or sh.get("hz"):
                skipped += 1
            elif got == "whole":
                whole.append(i)
            else:
                drawn.append(i)
        if drawn:
            if not messagebox.askokcancel(tr("join_split.knife"), trn("join_split.knife_ask_plain", len(drawn),
                                                                     n=len(drawn), name=name),
                                          icon="question", parent=self):
                return False
            new = self.plain_copies(drawn)
            self.mark_cut_of(new)  # before the cut, so the pieces keep it
        done = {}
        for i in targets:
            sh = new[i] if drawn and i in new else self.shapes[i]
            if not self.lasso_pasted(sh):
                continue
            notes, tracks = self.all_rows(sh)
            got, _ = lasso_notes(sh, notes, tracks, spans, self.ppq)
            if got:
                got[1]["_inside"] = True
                done[i] = got
            elif len(notes) and touches(notes, spans, self.ppq):
                whole.append(i)
        more = trn("join_split.knife_skipped", skipped, n=skipped) if skipped else ""
        if not done and not drawn:
            if whole:
                self.select_many(whole, whole[0])
                self.status.config(text=trn("join_split.knife_whole", len(whole), n=len(whole), name=name) + more)
            else:
                self.status.config(text=tr("join_split.knife_only_skipped") if skipped else
                                   tr("join_split.knife_nothing", name=name))
            return False
        self.roll.cancel_draft()
        self.push_undo(name=tr("join_split.knife"))
        if drawn:
            self.put_plain(new)
        inside = [self.shapes[i] for i in whole]
        picked = self.put_pieces(done, set(done), None, pick=lambda p: p.pop("_inside", False)) if done else []
        for p in (p for parts in done.values() for p in parts):
            p.pop("_inside", None)
        picked += [j for j, s in enumerate(self.shapes) if any(s is w for w in inside)]
        self.select_many(picked, picked[0] if picked else None)
        self.shapes_changed()
        n = len(done)
        self.status.config(text=(trn("join_split.knife_cut", n, n=n, name=name) if done else
                                 trn("join_split.knife_whole", len(whole), n=len(whole), name=name)) + more)
        return True

    def new_colour_targets(self):
        """Selected shapes New colours works on: pasted notes not laid in a track (the track's channel wins). -> shape
        numbers."""
        return [i for i in sorted(self.sels) if self.lasso_pasted(self.shapes[i]) and not self.shapes[i].get("into")]

    def free_slots(self, i, n, given=(), apart=()):
        """n free slots (render's) that no other shape's note uses while shape i sounds; lowest first, channel 10 last.
        given: (t0, t1, slots) already handed out; apart: shapes also getting colours. -> the slots, or None when too
        few."""
        r = self.rendered
        mine = r[r[:, 5] == i]
        if not len(mine):
            return list(range(n))
        t0, t1 = int(mine[:, 0].min()), int(mine[:, 1].max())
        near = r[~np.isin(r[:, 5], [i, *apart]) & (r[:, 0] < t1) & (r[:, 1] > t0)]
        block = 16 if self.picture_use10 else 15
        used = set((near[:, 4] % block).tolist())  # by channel: a slot in a later block sounds on the same channel
        for a, b, slots in given:
            if a < t1 and b > t0:
                used.update(slots)
        order = [s for s in range(block) if not (self.picture_use10 and s == 9)]
        if self.all16():
            order.append(9)
        out = [s for s in order if s not in used][:n]
        return out if len(out) == n else None

    def new_colours(self, ch):
        """New colours (user 2026-10-24): ch None = each shape's colours get the next free channels; ch 1-16 = all their
        notes on that channel. Pinned (own_slots). One undo step."""
        got = self.new_colour_targets()
        if not got:
            return
        self.commit_typing()
        self.colour_edit_leave()
        if self.notes_late:
            self.shapes_changed(now=True)
        use10 = bool(self.picture_use10)
        plans, given = {}, []
        for i in got:
            rows = unpack_notes(self.shapes[i]["notes"])
            olds = np.unique(rows[:, 4])
            if ch is None:  # one shape after another, so shapes picked together get colours apart too
                free = self.free_slots(i, len(olds), given, got)
                if free is None:
                    self.status.config(text=tr("join_split.new_none"))
                    return
                mine = self.rendered[self.rendered[:, 5] == i]
                if len(mine):
                    given.append((int(mine[:, 0].min()), int(mine[:, 1].max()), free))
                plans[i] = (dict(zip(olds.tolist(), free)), use10)
            else:  # slots10 True: slot k = channel k; else channel 10 is skipped
                plans[i] = ({t: 9 if ch == 10 else SKIP10.index(ch - 1) for t in olds.tolist()}, ch == 10)
        self.push_undo(name=tr("join_split.new_colours"))
        for i, (to, rule) in plans.items():
            sh = self.shapes[i]
            sh["paste"] = uuid.uuid4().hex[:12]  # new paste id: no longer shares channels with the other pieces
            rows = unpack_notes(sh["notes"]).copy()
            rows[:, 4] = [to[t] for t in rows[:, 4].tolist()]
            sh["notes"] = pack_notes(rows)
            if "cc" in sh:
                sh["cc"] = pack_cc([(e[0], to.get(e[1], e[1]), e[2], e[3]) for e in unpack_cc(sh["cc"])])
            sh["own_slots"], sh["slots10"] = True, rule
            if ch is not None:
                sh.pop("strips", None)  # one channel: Channel per strip has nothing to do
        self.shapes_changed()
        self.status.config(text=trn("join_split.new_free_done", len(got), n=len(got)) if ch is None else
                           trn("join_split.new_channel_done", len(got), n=len(got), ch=ch))

    def reverse_targets(self):
        """Selected shapes Reverse track order can turn round: 2+ colours playing apart in this Channels mode, no
        Channel per strip. With Colours Shuffle / Scattered / Clumps on, it turns the colours shown round. -> shape
        numbers."""
        plain = set(self.new_colour_targets())
        return [i for i in sorted(self.sels) if (i in plain or self.reverse_drawn(i)) and self.reverse_why(i) is None]

    def reverse_drawn(self, i):
        """Shape i is a drawn shape Reverse keeps as its own colour step (user 2026-11-10: no Turn into plain notes
        needed): not plain notes, Hz bass, mask or picture."""
        sh = self.shapes[i]
        return "notes" not in sh and can_recolour(sh) and not is_mask(sh) and "picture" not in sh \
            and not sh.get("into")

    def reverse_colours(self, i):
        """Shape i's colours before Recolour, all rounds: stored ones, or a drawn shape's as it makes them."""
        sh = self.shapes[i]
        if "notes" in sh:
            return unpack_notes(sh["notes"])[:, 4]
        tracks = self.notes_tracks(without_recolour(sh))[1]
        return np.zeros(0, np.int64) if tracks is None else np.asarray(tracks, np.int64)

    def reverse_why(self, i):
        """Why shape i can't be reversed: None when it can, else "no" (one colour, Channel per strip, or colours playing
        together in this mode)."""
        from window.app import colours_apart
        sh = self.shapes[i]
        t = self.reverse_colours(i)
        shown = reverse_list(sh["recolour"], t, self.all16()) if is_recoloured(sh) else np.unique(t % ROUND)
        if "strips" in sh or len(shown) < 2 or not colours_apart(sh, self.channel_mode.get()):
            return "no"
        return None

    def reverse_tracks(self):
        """Reverse track order (tester 11-04, user 2026-11-05): each selected shape's colours turned round, first and
        last swapped. Same paste, CC stays with its tracks. One undo step."""
        got = self.reverse_targets()
        if not got:
            return
        self.commit_typing()
        if self.notes_late:
            self.shapes_changed(now=True)
        self.push_undo(name=tr("join_split.reverse_tracks"))
        for i in got:
            sh = self.shapes[i]
            if "notes" not in sh:  # drawn shape: only a Reverse step in its Recolour; nothing stored swaps
                t = self.reverse_colours(i)
                rc = reversed_rc(sh.get("recolour"), t, {}, self.all16())
                if rc:
                    sh["recolour"] = rc
                else:
                    sh.pop("recolour", None)
                continue
            rows = unpack_notes(sh["notes"]).copy()
            low = rows[:, 4] % ROUND
            lap = rows[:, 4] - low  # each note keeps its round
            olds = np.unique(low)
            new = olds[::-1][np.searchsorted(olds, low)]  # the whole colour list turned round, colour sets too (user
            # 2026-11-09: the track list flips top to bottom)
            if is_recoloured(sh):  # Stir works from the colours before and swaps its result the same way: pattern stays
                # (recolour.reversed_rc).
                swap = {int(a): int(b) for a, b in zip(olds.tolist(), olds[::-1].tolist())}
                rc = reversed_rc(sh["recolour"], rows[:, 4], swap, self.all16())
                if rc:
                    sh["recolour"] = rc
                else:
                    sh.pop("recolour", None)
            rows[:, 4] = lap + new
            sh["notes"] = pack_notes(rows)
        self.shapes_changed()
        self.sync_recolour()  # so the Colour effects window lists the new Reverse step
        self.status.config(text=trn("join_split.reverse_done", len(got), n=len(got)))

    def lasso_magnet_notes(self):
        """The notes a Magnetic lasso clings to, as (start, end, key) rows; with Select boxes kept, only what they
        selected."""
        targets = sorted(self.sels) if self.roll.kept_box() else self.shown_shapes()
        got = [np.asarray(self.notes_of(self.shapes[i]))[:, :3] for i in targets
               if self.lasso_pasted(self.shapes[i]) or self.lasso_line(self.shapes[i])]
        got = [n for n in got if len(n)]
        return np.concatenate(got).astype(np.int64) if got else np.zeros((0, 3), np.int64)

    def lasso_pasted(self, sh):
        """Pasted notes the lasso and Slice cut as they are; not masks."""
        return (sh["kind"] == "custom" and "notes" in sh and "picture" not in sh and "merge" not in sh
                and not sh.get("text") and not sh.get("hz") and not is_mask(sh))

    def lasso_line(self, sh):
        """A line the lasso cuts as a line: line kinds without note tool pages or glue; not masks."""
        return sh["kind"] in LINE_KINDS and not tooled(sh) and not is_mask(sh)

    def lasso_drawn(self, sh):
        """A shape the lasso turns into plain notes before cutting it."""
        return not self.lasso_pasted(sh) and not self.lasso_line(sh) and ("notes" not in sh or sh.get("merge")) \
            and "picture" not in sh and not is_mask(sh)

    def lasso_line_pieces(self, sh, loop, boxes):
        """A line cut where the loop crosses it: its pieces, inside ones marked "_inside". True = wholly inside, not
        cut; None = the loop doesn't take it."""
        roll = self.roll
        path = np.asarray(cached_path(sh), float).reshape(-1, 2)

        def boxed(pt):
            return boxes is None or any(min(b[0], b[2]) <= pt[0] <= max(b[0], b[2])
                                        and min(b[1], b[3]) <= pt[1] <= max(b[1], b[3]) for b in boxes)
        knife = isinstance(loop, dict)  # a knife's spans: lines were made plain notes first
        if knife:
            hits = [(None, pt, way) for pt, way in loop_crossings(path, loop) if boxed(pt)]
        else:  # each crossing's spot on the whole's own path, so a spiral passing close to itself isn't cut at another
            # loop's crossing
            got = source(sh)
            src = got[0] if got else sh
            hits = [(k * BIG + u, pt, way) for k, p in enumerate(paths_of(src))
                    for u, pt, way in loop_crossings(p, loop, spots=True) if boxed(pt)]
        for b in boxes or ():  # the kept boxes' edges inside the loop cut it too
            b0, b1, p0, p1 = min(b[0], b[2]), max(b[0], b[2]), min(b[1], b[3]), max(b[1], b[3])
            for a, c in (([b0, p0], [b1, p0]), ([b1, p0], [b1, p1]), ([b1, p1], [b0, p1]), ([b0, p1], [b0, p0])):
                way = [c[0] - a[0], c[1] - a[1]]
                if knife:
                    hits += [(None, pt, way) for pt, _ in crossings(path, a, c) if inside_point(loop, pt)]
                else:
                    hits += [(u, pt, way) for u, pt in line_crossings(sh, a, c) if inside_point(loop, pt)]
        if not hits:
            mid = path_middle(path)
            return True if inside_point(loop, mid) and boxed(mid) else None
        pieces = [sh]
        for u, pt, way in hits:
            at = SimpleNamespace(x=roll.t2x(pt[0]), y=roll.p2y(pt[1]), state=0)
            if u is None:
                k = min(range(len(pieces)), key=lambda j: self.path_dist(pieces[j], at))  # the piece it's on
            else:  # the piece holding that spot; none = already on a cut
                k = next((j for j, p in enumerate(pieces) if spot_inside(p, u)), None)
                if k is None:
                    continue
            mark = {"kind": "slice", "dir": way}  # the cut's mark along the loop
            if not knife:  # rows the loop and kept boxes take here: held notes are cut only on those (user 2026-11-19,
                # engine.held_cuts)
                mark["rows"] = rows_taken(loop, boxes, float(pt[0]), self.ppq)
            got = self.cut_at(pieces[k], at, mark, exact=True, spot=(float(pt[0]), float(pt[1])), u=u)
            if got:
                pieces[k:k + 1] = got
        if len(pieces) == 1:  # nothing cut: too near an end
            mid = path_middle(path)
            return True if inside_point(loop, mid) and boxed(mid) else None
        for p in pieces:
            mid = path_middle(np.asarray(cached_path(p), float).reshape(-1, 2))
            if inside_point(loop, mid) and boxed(mid):
                p["_inside"] = True
        closed = len(path) > 2 and np.hypot(*(path[0] - path[-1])) < 1e-9
        if closed and len(pieces) >= 3 and bool(pieces[0].get("_inside")) == bool(pieces[-1].get("_inside")):
            # a closed line's last and first pieces are one piece
            side = bool(pieces[0].get("_inside"))
            got = self.joined_shape([{k: v for k, v in q.items() if k != "_inside"} for q in (pieces[-1], pieces[0])])
            if got is not None and isinstance(got.get("cut"), dict) and not any(
                    q["cut"].get("own_vel") for q in (pieces[-1], pieces[0])):
                # fresh pieces with no velocities yet: the joined one stays fresh, else it would read its own line and
                # change notes' velocities
                got["cut"].pop("own_vel", None)
            if got is not None:
                if side:
                    got["_inside"] = True
                pieces = [got] + pieces[1:-1]
        return pieces if any(p.get("_inside") for p in pieces) else None

    def put_pieces(self, done, plain, name, pick=None):
        """Replace cut shapes with their pieces, one undo step (name None: the caller's). done: shape number -> pieces;
        plain: pasted notes kept as they are; pick: keep only pieces it says yes to. -> their new numbers."""
        self.roll.cancel_draft()
        if name is not None:
            self.push_undo(name=name)
        self.keep_turns(done)  # cut in-between shapes keep their group's channels (user 2026-11-12)
        for i, parts in done.items():
            if i not in plain:
                keyed_pieces(self.shapes[i], parts)
        self.unlink_groups(done)
        for parts in done.values():
            for p in parts:
                p.pop("between", None)
        new, picked = [], []
        for i, sh in enumerate(self.shapes):
            parts = done.get(i, [sh])
            whole = span(sh)
            for p in parts if i in done and i not in plain else ():  # plain pasted notes skip this: their notes stay as
            # they were
                piece_velocity(p, sh, span(p), whole, lead="cut" in p)
                part_glue(p, sh)
                keep_velocity(p)
                keep_was(p, sh, span(p), whole)
            if i in done:
                carry_stops(self, [sh], parts)  # hand-put Sustain stops: each piece keeps those inside it
                carry_subtract(self, sh, parts)  # Gate subtract's graph: cut per piece
                carry_extend(self, sh, parts)  # Gate extend's graph: cut per piece too
                if i not in plain:
                    carry_recolour(self, sh, parts)  # each piece keeps the colours it had in the whole
                picked += [len(new) + k for k, p in enumerate(parts) if pick is None or pick(p)]
            new += parts
        self.shapes[:] = new
        return picked

    def all_rows(self, sh):
        """A pasted-notes shape's notes and tracks for Slice / Lasso, as they sound: rows past the top key too (hidden
        but kept: a slice mustn't lose them), Sustain and Gate subtract done (pieces don't keep those settings, user
        2026-10-23). Its own overlaps are fixed first when the Channels mode does (user 2026-11-08), or a piece goes
        quiet."""
        # rows under key 0 or before beat 0 are cut like the rest
        # made as shown: overlaps fixed before the Gate-aware flip and pages, else a flipped paste's runs came out
        # mirrored.
        # as App.notes_tracks makes them: no Recolour outside Multi channel, else a cut gave the pieces the
        # Recolour's notes
        made = self.notes_cache_key(sh)[0]
        if self.keeps_offrange() and past_edges(sh, self.keys, self.ppq) is not None:
            got = whole_notes_tracks(made, self.ppq, self.keys)
        else:
            (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
            if max(p0, p1, p2, p1 + p2 - p0) <= self.keys - 0.5:
                got = self.notes_tracks(sh)
            else:
                got = shape_notes_tracks(made, self.ppq, 256)
        return self.heard_overlaps(sh, *got, groups=self.single_groups(sh, *got))

    def single_groups(self, sh, notes, tracks):
        """Single channel: each note's slot as shown, so overlaps are fixed across tracks sharing a channel. None: other
        modes, one track, a shape not shown, or a colour not found as shown."""
        if self.channel_mode.get() != "single" or tracks is None or not len(notes):
            return None
        i = next((j for j, s in enumerate(self.shapes) if s is sh), None)
        ren = getattr(self, "rendered", None)
        if i is None or ren is None or not len(ren):
            return None
        ren = np.asarray(ren)
        rows = ren[ren[:, 5] == i]
        return shown_slots(rows, np.asarray(notes, np.int64), np.asarray(tracks, np.int64))

    def heard_overlaps(self, sh, notes, tracks, groups=None):
        """A pasted-notes shape's notes and tracks with its own overlaps fixed as the Channels mode fixes them (not As
        drawn, Sustain or held notes), so cut pieces sound as before. groups: fix per slot instead, tracks kept."""
        from notes.engine import keeps_laps
        from notes.sustain import sustain_on
        from window.app import fix_rows
        mode = self.channel_mode.get()
        rule = self.overlap_rule() or {}
        if (mode == "raw" or not len(notes) or sustain_on(sh) or sh.get("held") is True
                or mode == "auto" and keeps_laps(sh) and not rule.get("across")):
            return notes, tracks
        notes = np.asarray(notes, np.int64)
        who = np.zeros(len(notes), np.int64) if tracks is None else np.asarray(tracks, np.int64)
        grp = who if groups is None else np.asarray(groups, np.int64)
        across = rule.get("across") and groups is None and tracks is not None and len(np.unique(who)) > 1
        o = np.lexsort((notes[:, 0], notes[:, 2], grp))
        same = (notes[o[1:], 2] == notes[o[:-1], 2]) & (grp[o[1:]] == grp[o[:-1]])
        if not across and not (same & (notes[o[1:], 0] < notes[o[:-1], 1])).any():
            return notes, tracks  # no overlaps: as they are
        # rows past the keys are left as they are
        inside = (notes[:, 2] >= 0) & (notes[:, 2] < self.keys)
        rows = np.column_stack([notes[inside, :4], grp[inside],
                                who[inside] if groups is not None else np.zeros(int(inside.sum()), np.int64)])
        fixed = fix_rows(rows, rule.get("way", "stretch"))
        if groups is not None:  # fixed per slot; each note keeps its own track
            fixed = fixed.copy()
            fixed[:, 4] = fixed[:, 5]
        if across and len(fixed):
            # Multi's Remove overlaps also between tracks, in track-list order (later tracks win when the rule says so)
            from notes.engine import across_tracks
            rank = -fixed[:, 4] if rule.get("later") else fixed[:, 4]
            fixed = across_tracks(fixed, rank, rule.get("way", "stretch") == "stretch")
        out = np.concatenate([fixed[:, :4], notes[~inside, :4]])
        return out, None if tracks is None else np.concatenate([fixed[:, 4], who[~inside]])

    def path_dist(self, sh, at):
        """Screen distance from at to the shape's line."""
        p = np.asarray(cached_path(sh), float).reshape(-1, 2)
        x, y = self.roll.t2x(p[:, 0]), self.roll.p2y(p[:, 1])
        if len(p) < 2:
            return float(np.hypot(x - at.x, y - at.y).min())
        ax, ay, bx, by = x[:-1], y[:-1], x[1:] - x[:-1], y[1:] - y[:-1]
        L = bx * bx + by * by
        u = np.clip(((at.x - ax) * bx + (at.y - ay) * by) / np.where(L > 0, L, 1), 0, 1)
        return float(np.hypot(ax + bx * u - at.x, ay + by * u - at.y).min())

    def anchor_near(self, pts, seg, at, exact=False):
        """The segment's anchor near at (exact: right on it), else None."""
        d, a = min((math.hypot(self.roll.to_xy(pts[3 * a])[0] - at.x, self.roll.to_xy(pts[3 * a])[1] - at.y), a)
                   for a in (seg, seg + 1))
        return a if d <= (ON_PX if exact else TOUCH_PX * self.scale) else None

    def nearest_on(self, pts, at):
        """Polyline (beat, pitch) points and a click: returns (segment, 0..1 along it, segment length on screen)."""
        roll = self.roll
        p = np.array([[roll.t2x(b), roll.p2y(q)] for b, q in pts], float)
        a, ab = p[:-1], p[1:] - p[:-1]
        L = (ab ** 2).sum(1)
        u = np.clip(((at.x - a[:, 0]) * ab[:, 0] + (at.y - a[:, 1]) * ab[:, 1]) / np.where(L > 0, L, 1), 0, 1)
        d = np.hypot(a[:, 0] + ab[:, 0] * u - at.x, a[:, 1] + ab[:, 1] * u - at.y)
        j = int(np.argmin(d))
        return j, float(u[j]), float(np.sqrt(L[j]))

    def split_line(self, sh, at, exact=False):
        """Two halves of a line / polyline / freehand stroke cut at the click (None at an end); a smoothed stroke loses
        its smoothing."""
        pts = sh["pts"]
        if sh["kind"] == "free" and sh.get("smooth"):
            pts = [list(p) for p in smooth_path([tuple(p) for p in pts], sh["smooth"], sh.get("k", 1.0))]
            sh = {key: v for key, v in sh.items() if key != "smooth"}
        j, u, seg_px = self.nearest_on(pts, at)
        a, b = pts[j], pts[j + 1]
        near = ON_PX if exact else TOUCH_PX * self.scale
        if sh["kind"] == "free":
            cut, k = (list(a), j) if u < 0.5 else (list(b), j + 1)
        elif u * seg_px <= near:
            cut, k = list(a), j
        elif (1 - u) * seg_px <= near:
            cut, k = list(b), j + 1
        else:
            cut, k = [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u], None
        if k is not None and (k in (0, len(pts) - 1) or sh["kind"] == "free" and
                              min(self.screen_dist(cut, pts[0]), self.screen_dist(cut, pts[-1])) <= near):
            return None
        left = pts[:j + 1] + [cut] if k is None else pts[:k + 1]
        right = [cut] + pts[j + 1:] if k is None else pts[k:]
        kinds = [sh["kind"]] * 2 if sh["kind"] == "free" else ["line" if len(h) == 2 else "poly" for h in (left, right)]
        return self.halves(sh, (left, right), kinds)

    def split_arc(self, sh, at):
        """Two arcs on the same circle, cut at the click; None at an end."""
        k = sh.get("k", 1.0)
        path = arc_points(sh["pts"], k)
        j, u, _ = self.nearest_on(path, at)
        f = (j + u) / (len(path) - 1)  # share of the way round the arc (arc_points steps evenly, so index share = angle
        # share)
        got = arc_circle(sh["pts"], k)

        def point(f):
            if got is None:  # points in a straight line: no circle
                (a, _, c) = sh["pts"]
                return [a[0] + (c[0] - a[0]) * f, a[1] + (c[1] - a[1]) * f]
            centre, r, t0, turn = got
            t = t0 + turn * f
            return [(centre[0] + r * math.cos(t)) * k, centre[1] + r * math.sin(t)]
        cut = point(f)
        a, c = sh["pts"][0], sh["pts"][2]
        if min(self.screen_dist(cut, a), self.screen_dist(cut, c)) <= TOUCH_PX * self.scale:
            return None
        left, right = [list(a), point(f / 2), cut], [cut, point((1 + f) / 2), list(c)]
        return self.halves(sh, (left, right), ["arc", "arc"])

    def screen_dist(self, p, q):
        roll = self.roll
        return math.hypot(roll.t2x(p[0]) - roll.t2x(q[0]), roll.p2y(p[1]) - roll.p2y(q[1]))

    def halves(self, sh, parts, kinds):
        """Cut shape sh into the given point lists and kinds; other settings copied, tumours split."""
        out = []
        for half, kind in zip(parts, kinds):
            new = copy.deepcopy({key: v for key, v in sh.items() if key not in ("pts", "tumour")})
            new["pts"] = [list(p) for p in half]
            new["kind"] = kind
            out.append(new)
        tms = split_tumour(sh.get("tumour"), *(shape_path(h) for h in out))
        for new, tm in zip(out, tms):
            if tm:
                new["tumour"] = tm
        return out
