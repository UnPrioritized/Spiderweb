"""The track list (user 2026-10-23, like Domino's): Tab swaps the piano roll <-> this view in the same place of the
main window. One row per track the MIDI export / Export to Domino would write (midi_out.track_slots: the same
tracks in the same order, both exports alike), each with a tiny picture of its notes in its channel's colour, a
Conductor row on top. View only: Spiderweb picks the tracks. Zoomed out, the ruler and its lines count several
bars per column (meter.bar_lines), like Domino's.

Picture: the rows' stripes, bar lines and notes painted into one NumPy picture (speed.Photo) per redraw; names,
ruler and play line are canvas items. Each track's notes fill its row from its own lowest to highest key."""

import contextlib
import json
import math
import threading
from collections import OrderedDict
import time
import tkinter as tk
import tkinter.font as tkfont

import numpy as np

from files.colours import rgb_loose as hex_rgb
from files.lang import tr, trn
from files.midi_out import track_slots
from files.own_tracks import (HAND, ID_MOST, PART, add_tracks, key_part, key_track, part_key, part_keys, among_file,
                              clean_file_order, clean_name, from_rows, full_plan, into_ids, move_rows,
                              ordered, new_id, plan, port_letter, with_port)
from files.snap import clean_snap, snap_beats
from files.speed import Photo
from files.midi_scan import MOST_TICK
from notes.engine import OWN0, channels_of, pasted_notes, slot_track_channel, track_ids
from notes.loaded import KEY_SIG, TEMPO, TIME_SIG, tempo_tracks, track_port as file_port
from notes.mask import pinned_slots
from notes.meter import bar_line, bar_lines, key_name, sig_text, sigs_of, where
from notes.tempo import bpm_text, tempo_key
from notes.tempo_file import heard_tempo, kept_drawn
from notes import loaded_shown as LS, loaded_view as LV
from roll import roll_loaded as RL
from roll.roll_draw import TRACK_FADE
from roll.roll_shared import (BOX_STILL, COLOURS_16, MAX_SX, MIN_SX, SELECT_CURSOR, SLOT_COLORS, PlayFollow,
                              draw_boxes as outline_boxes, grab_while_panning, recheck_pointer, slot_colours)
from roll.tiles import see_through
from window.widgets import bind_double
from window import look, sizing
from window.notes_wait import stale_ok
from window.track_windows import AddTracksBox, PropertiesBox
from window.track_pictures import (MUTED_CODE, READERS, SQUARE, TILE, AllJob, BehindWindow, RowJob, all_codes, cut_text,
                                   moved_on, moved_to, notes_on, old_owners, row_mask, shape_ids, small_mask, squares,
                                   strip_rows, sync_onion)
from window.widgets import Tooltip, bad, good, read_number

VIEW_FAR = float(MOST_TICK)  # view's far end, in beats (a loaded MIDI's last tick at PPQ 1)
NAME_W = 150  # names column width, before scaling
RULER_H = 28  # ruler height, before scaling
ROW_H = 26  # row height at first; zoom changes it between ROW_LEAST and ROW_MOST
ROW_LEAST, ROW_MOST = 8, 160
ALL_H = 40  # All tracks row's minimum height: taller than a track, so it doesn't read as one more (user 2026-10-26)
ALL_ROW, CONDUCTOR_ROW = -2, -1  # row_at's answers for the two top rows
PAD = 3  # free pixels above and below a row's notes
WHEEL_ROWS = 4  # tracks one wheel notch scrolls
COLUMN = 28  # bar numbers closer than this many pixels share a column: 2, 4, 8... bars
TIP_SHAPES = 8  # shapes named in a row's tip, at most
FAINT = 25  # % the tracks behind the current one are drawn at first (0 = hidden)
ROWS_INLINE_S = 0.03  # seconds a loaded MIDI's rows may take inside a redraw; slower reads go to the background so rows
# keep their look
ROUGH_MOST = 2000  # unread blocks noted before those no kept square shows are forgotten
REPAINT_PART = 4  # a square with some rows still rough is painted again after this many times what painting takes here
TILES_BYTES = 128 << 20  # bytes of blocks kept at most; the oldest used go first
AHEAD_MS = 50  # ms of scroll rest before the squares around the view are painted
ALL_BLOCKS = 96  # blocks kept for the All tracks row of a loaded MIDI (oldest used go first)
INDENT = 12  # px, before scaling: indent of a folder's sub-rows in the names
FOLD_W = 14  # px, before scaling: a press this near a folder's left edge opens / shuts it
OPEN_MOST = 65534  # most open folders read back from a saved view (a MIDI's track count)
# redraw parts, bottom to top (each name row is its own part in "names")
# never "all" / "current": Tk's own tags
# boxes sit on the Conductor row, never above it (user 2026-11-05)
LAYER_ORDER = ("pic", "ruler", "allrow", "cond", "boxes", "names_bg", "names", "names_top", "move", "playhead")
SQUARES_KEPT = 96  # squares kept per picture: at least this many, or twice those in use
MENU_CLICK_S = 0.25  # seconds: a press this soon after the right-click menu closed is the click that closed it
# (Windows)
MOVE_PX = 5  # px, before scaling: how far a name press must move to drag tracks
EDGE_MS = 40  # ms between scroll steps while dragged tracks are past the top or bottom
HOVER_MS = 500  # ms a dragged channel / track rests on a row's middle to drop INTO it; passing over never mixes a track
# by accident (user 2026-10-28)
INTO_UP = 3  # px, before scaling: the line INTO an open folder sits this much higher, so a folder's end looks apart
FILL_TILE = 256  # px: size of the squares a Select box's see-through fill is painted in


MARK_NOTES = 32  # notes a mute remembers its music by, across undo / redo


def note_keys(notes):
    """Notes -> one number per note from its shape, start and key."""
    return notes[:, 5] * (1 << 44) + (notes[:, 2] & 0xFFF) * (1 << 32) + (notes[:, 0] & 0xFFFFFFFF)


def lone_keys(notes, keys, at):
    """Which of the notes at (indexes) have a note_keys number no other note of their shapes has. Without this, a mute
    following a note laid on two tracks moved onto the other track too."""
    if not len(at):
        return np.zeros(0, bool)
    mine = keys[np.isin(notes[:, 5], np.unique(notes[at, 5]))]
    srt = np.sort(mine)
    want = keys[at]
    return np.searchsorted(srt, want, "right") - np.searchsorted(srt, want, "left") == 1


def lone_among(keys, at):
    """notes, keys, at (indexes) -> lone_keys for many notes at once, one pass; same answer: note_keys holds the shape,
    so only same-shape notes can share a key"""
    if not len(at):
        return np.zeros(0, bool)
    want = np.unique(keys[at])
    i = np.minimum(np.searchsorted(want, keys), len(want) - 1)
    hit = want[i] == keys
    count = np.bincount(i[hit], minlength=len(want))
    return count[np.searchsorted(want, keys[at])] == 1


class TrackList(tk.Canvas):
    def __init__(self, parent, app, scale):
        super().__init__(parent, bg=look.TRACK_ROW, highlightthickness=0, takefocus=True)
        self.app, self.scale = app, scale
        self.name_w, self.ruler_h = round(NAME_W * scale), round(RULER_H * scale)
        self.row_h = round(ROW_H * scale)
        self.view_t, self.sx = 0.0, None  # beat at the left edge; pixels per beat (None = fitted when shown)
        self.top = 0  # pixels scrolled up
        self.current = None  # highlighted track's slot (None = Conductor row or nothing)
        self.current_ch = None  # only this channel of it (a folder's sub-row), None = the whole track
        # Conductor row highlighted: the piano roll keeps showing current's notes and Tab goes to the Conductor pane;
        # any other highlight turns it off (user 2026-11-05)
        self.conductor_on = False
        # folders: tracks with notes on 2+ channels whose sub-rows show (track ids); their channels and lines are kept
        # while their source stays (user 2026-10-28)
        self.open = set()
        self._chans = self._lines = None
        self.owners = set()  # id() of the shapes with notes on it; kept when channels change
        # slots shown faintly behind each track on the piano roll, per track: {track: its set} (user 2026-10-26)
        self._behind = {}
        self.onion = app.onion  # the main toolbar's toggle; off = one track
        self.onion.trace_add("write", lambda *_: self.shown_changed())
        self.selected = set()  # tracks Ctrl+clicked with the highlighted one (never the highlighted one itself)
        # where a Shift+click's range starts: (last plain / Ctrl+clicked track, the highlighted one then)
        self.anchor = None
        # sub-rows picked with the highlighted one: {(track, channel)}, dragged together; a new highlight drops them
        self.sel_ch = set()
        self._sub_anchor = None  # (track, channel) where a Shift+click's sub-row range starts
        self._sweep = None  # a drag from a speaker over the rows: (muted or not, last row reached)
        # dragging state: {y, on (dragging), gap (row above the line), keep (one of several selected), s, job
        # (scrolling)}
        self._move = None
        # [{t0, t1 (beats), rows (None: all)}]; drag: {x, y, t, row, band (ruler: all rows), ctrl, shift, pick (picks if
        # no drag), on, box}
        self.boxes, self._box = [], None
        self._fills = OrderedDict()  # (w, h) -> that size's see-through fill picture
        self.muted = set()  # slots not played (playback only, never the files)
        self.faint = FAINT
        self.faint_var = tk.StringVar(value=str(FAINT))
        # the list's own snap, starting at Bar
        self.snap = tk.StringVar(value="bar")
        self.snap.trace_add("write", lambda *_: app.schedule_autosave())
        self.picker = None
        self.bars = ()  # scrollbars (from zoombar.add_zoom_bars)
        self._made = None  # the inputs tracks() was last worked out for
        self._slots = np.zeros(0, np.int64)  # the tracks' slots, in order
        self._filled = self._slots  # slots with notes (own_tracks.counted)
        self._all = self._slots  # every row's track: a loaded MIDI's (-1 - number), yours (HAND + id), or a slot
        self.lead = 0  # rows before Spiderweb's own part
        self._file_row = np.zeros(0, np.int64)  # a loaded MIDI's track number -> its row
        self._part_row = {}  # a loaded track's part (its file_order entry) -> its row
        self._hand = {}  # id -> the hand-added track of each such row
        self.menu_shut = 0.0  # perf_counter time the right-click menu last closed
        self._row_of = np.zeros(0, np.int64)  # slot -> row (-1: none)
        self._ids = []  # id() of the shapes when tracks() last ran
        self._sheet = None  # {"key", "tiles": {(column, row): Photo}}; None = paint again
        self._tempo_sheet = None  # same, for the Conductor row
        self._all_sheet = None  # same, for the All tracks row
        self._all_place, self._all_blocks = None, OrderedDict()  # loaded_tops' blocks, with what they were made for
        self._all_ex, self._all_job = None, None  # all_exact's blocks, with what for, and its background read
        self._pics = None  # (LoadedMidi, small_pics' arrays)
        # a loaded MIDI's exact rows: the zoom they're for, {(row, block): keys x TILE mask; False = unreadable}
        # the blocks' bytes; oldest used first; the background read
        self._row_place, self._tiles, self._tile_bytes, self._row_job = None, OrderedDict(), 0, None
        self._paint_took = 0.0  # seconds the rows' last painting took
        self._strips, self._strip_look = {}, None  # the blocks squeezed to a line's pixel rows, for (keys, pixel rows)
        self._row_view, self._row_asked = (0, 0, 0, 0), None  # read_rows' last place + move; what it asked for
        self._heard = None  # (key, heard()'s answer) for the tempo line
        self._tip_memo = (None, "")  # (row, notes, shape count) -> row_tip's text
        self._fonts = {}  # font -> (tk font, its measurer)
        self._pan = None
        self.play_follow = PlayFollow(app)
        self._job = None
        # redraw parts: name -> what was drawn last; items go to _rec while a part is drawn; _drawn = names drawn this
        # redraw
        self._layers, self._rec, self._drawn, self._moved = {}, None, set(), False
        self._grey_key = self._line_key = None  # grey + play line as drawn last (draw_playhead)
        self._names_off = 0  # how far up the name rows are moved now (draw_names)
        self._ahead = None  # paint_ahead waiting
        self.tip = Tooltip(self, "")
        # window edge dragged (window/sizing.py)
        self.bind("<Configure>", lambda e: sizing.live(self.app, self.redraw) or self.request_redraw())
        # Map: shown again at the same size (no Configure); a redraw asked before mapping did nothing, so the old
        # picture stayed (user 2026-10-23)
        self.bind("<Map>", lambda e: self.request_redraw())
        self.bind("<ButtonPress-1>", self.on_press)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", self.on_release)
        self.bind("<ButtonPress-3>", self.on_right)
        bind_double(self, self.on_double, self.on_press)
        self.bind("<Escape>", self.on_escape)
        self.bind("<Motion>", self.on_motion)
        self.bind("<MouseWheel>", self.on_wheel)
        self.bind("<ButtonPress-2>", self.start_pan)
        self.bind("<B2-Motion>", self.pan_to)
        self.bind("<ButtonRelease-2>", lambda e: setattr(self, "_pan", None))
        grab_while_panning(self)

    @property
    def current(self):
        return self._current

    @current.setter
    def current(self, s):  # a new highlight: the whole track (a sub-row click sets current_ch after)
        self._current, self.current_ch, self.sel_ch = s, None, set()

    def picked_chans(self):
        """-> {(track, channel)} of the picked folder sub-rows, the highlighted one included"""
        out = set(self.sel_ch)
        if self.current is not None and self.current_ch is not None:
            out.add((self.current, self.current_ch))
        return out

    def shown_pairs(self):
        """-> {(track id, channel)} of the picked Ch rows the piano roll shows (user 2026-10-28), or None when none is
        highlighted"""
        if self.shown_ch() is None:
            return None
        return {p for p in self.picked_chans() if self.line_of(*p) is not None}

    def sub_click(self, row, c, ctrl, shift):
        """row, channel, ctrl, shift -> picks a folder's sub-row: Ctrl toggles it, Shift takes the range from the last
        one clicked"""
        pair = (int(self.tracks()[row]), c)
        if self.current_ch is None:  # tracks or Ch rows are picked, never both
            self.current, self.selected, self.anchor = pair[0], set(), None
            self.current_ch, self._sub_anchor = c, pair
            return self.shown_changed()
        group = self.picked_chans()
        anchor = self._sub_anchor
        if anchor is None or self.line_of(*anchor) is None:  # none yet: start from the highlighted sub-row
            anchor = (self.current, self.current_ch) if self.current_ch is not None else None
        if shift and anchor is not None and self.line_of(*anchor) is not None:
            a, b = sorted((self.line_of(*anchor), self.line_of(*pair)))
            rows, chs = self.lines()[:2]
            span = {(int(self._all[rows[k]]), int(chs[k])) for k in range(a, b + 1) if chs[k] >= 0}
            group = group | span if ctrl else span
        else:
            if pair in group and len(group) == 1:
                return
            group ^= {pair}
        if not group:
            return
        now = (self.current, self.current_ch)
        keep = now if now in group else min(group, key=lambda p: self.line_of(*p))
        self.current = keep[0]
        self.current_ch = keep[1]
        self.sel_ch = group - {keep}
        self.selected = set()
        if not shift:
            self._sub_anchor = pair
        self.shown_changed()

    def shown_ch(self):
        """-> the highlighted track's channel the piano roll shows, or None for the whole track"""
        if self.current is None or self.current_ch is None or self.line_of(self.current, self.current_ch) is None:
            return None
        return self.current_ch

    # ------------------------------------------------------------ the tracks

    def tracks(self):
        """-> the slots written as tracks, in order; recomputed only when the notes change"""
        app = self.app
        n, pad, use10, lm, own = app.rendered, app.pad_tracks(), app.picture_use10, app.loaded, app.own_written()
        waiting, order = app.waiting_rows(), (app.file_order, tuple(app.file_gone), app.least_tracks(), app.file_props)
        made = self._made
        if made is None or made[0] is not n or made[1:] != (pad, use10, id(lm), own, waiting, order):
            slots = track_slots(n, pad, order[2]).astype(np.int64)  # (a new project's empty Track 1 too)
            size = int(slots.max()) + 1 if len(slots) else 0
            # a loaded MIDI's tracks first (numbers -1, -2, ...), hand-added tracks among them and among Spiderweb's
            # (own_tracks.full_plan)
            self._filled = app.filled_slots(n)  # tracks with notes (own_tracks.counted; Remove overlaps' emptied too)
            files = app.file_rows()
            rows = [-1 - k for k in waiting] + full_plan(files, slots, own, self._filled)
            self._hand = {HAND + t["id"]: t for t in own}
            every = np.array([r if type(r) is int else HAND + r["id"] for r in rows], np.int64)
            row_of = np.full(size, -1, np.int64)
            row_of[slots] = np.flatnonzero((every >= 0) & (every < HAND))
            file_row = np.full(len(lm.tracks) if lm is not None else max(waiting, default=-1) + 1, -1, np.int64)
            plain = (every < 0) & (every > -1 - PART)  # a part's row (_part_row)
            file_row[-1 - every[plain]] = np.flatnonzero(plain)
            self._part_row = {int(-1 - every[r]): int(r) for r in np.flatnonzero(every <= -1 - PART).tolist()}
            # muted / picked tracks keep their music when handed out again (user picked A, 2026-10-23), else let go,
            # never moved
            # onto other music
            shapes = self.app.shapes
            if made is not None and (self.muted or self._behind):
                old, ids = made[0], self._ids
                owners = old_owners(old, self.muted, self._behind)
                new_tracks, went = None, {}

                def keep(s):
                    nonlocal new_tracks
                    if s < 0 or s >= HAND:  # a loaded MIDI's or own track: never handed out again
                        return s
                    had = {ids[i] for i in owners.get(s, ()) if i < len(ids)}
                    if not any(id(sh) in had for sh in shapes):  # empty track, or shapes made anew by undo: kept on its
                    # number, like the highlight
                        return s
                    if new_tracks is None:  # once for all mutes, not per track: a solo over 256 tracks took 0.4-6 s per
                    # edit (user 2026-11-18)
                        new_tracks = track_ids(n[:, 4])
                    key = frozenset(had)
                    if key not in went:  # shapes with the same ids: where their notes are now, once
                        went[key] = notes_on(shapes, n[:, 5], new_tracks, had)
                    return moved_on(went[key], s)
                self.map_muted(keep)
                self.map_behind(keep)
            self._ids = [id(sh) for sh in shapes]
            self._slots, self._row_of, self._file_row, self._rows_of_notes = slots, row_of, file_row, None
            # rows before Spiderweb's own part
            self.lead = len(rows) - len(plan(slots, among_file(own, len(files))[1] if files else own, self._filled))
            self._all = every
            self._made = (n, pad, use10, id(lm), own, waiting, order)

            def there(s):
                if s >= HAND:
                    return s in self._hand
                if s <= -1 - PART:
                    return -1 - s in self._part_row
                return -s - 1 < len(file_row) and file_row[-s - 1] >= 0 if s < 0 else s < size and row_of[s] >= 0
            if self.current is not None and not there(self.current):
                self.current = None
            self.map_behind(lambda s: s if there(s) else None)
            self.map_muted(lambda s: s if there(s) else None)
            self.selected = {s for s in self.selected if there(s)}
            last = len(every) - 1  # rows gone: boxes stay on the rows left
            self.boxes = [b if b["rows"] is None else dict(b, rows=(b["rows"][0], min(b["rows"][1], last)))
                          for b in self.boxes if b["rows"] is None or b["rows"][0] <= last]
        return self._all

    def row_of_id(self, s):
        """s (a slot, or -1 - the MIDI track number) -> its row, or None if not listed"""
        self.tracks()
        if s is None:
            return None
        if s <= -1 - PART:  # a loaded track's part
            return self._part_row.get(-1 - s)
        if s < 0:  # not listed (e.g. removed)
            return int(self._file_row[-s - 1]) if -s - 1 < len(self._file_row) and self._file_row[-s - 1] >= 0 \
                else None
        if s >= HAND:
            at = np.flatnonzero(self._all == s)
            return int(at[0]) if len(at) else None
        return int(self._row_of[s]) if s < len(self._row_of) and self._row_of[s] >= 0 else None

    def row_chans(self):
        """-> each row's channels with notes, as tuples (sorted, except a track's own order); 2 or more = a mixed
        track"""
        self.tracks()
        lm, use10 = self.app.loaded, self.app.picture_use10
        key = (id(self._made[0]), id(self._all), id(lm), lm.hide_ver if lm is not None else None, use10)
        got = self._chans
        if got is not None and got[0] == key:
            return got[1]
        sets = [set() for _ in range(len(self._all))]
        n = self._made[0]
        if len(n):  # a note's row and channel go by its slot: once per slot, not per note
            slots = np.unique(self.app.slot_pairs(n)[1])  # App.slot_pairs, once per notes
            rows = self.rows_of(slots)
            ok = rows >= 0
            for p in np.unique(rows[ok] * 16 + channels_of(slots[ok], use10)).tolist():
                sets[p >> 4].add(p & 15)
        if lm is not None:
            moved = lm.rechannel
            for row in np.flatnonzero(self._all < 0).tolist():
                k, only = self.file_part(int(self._all[row]))  # a part, or a track with parts: their channels
                if k >= len(lm.tracks) or not lm.tracks[k].notes:
                    continue
                if moved is not None and k < len(moved) and moved[k] >= 0:
                    got = {int(moved[k])}
                else:
                    got = set(np.flatnonzero(lm.tracks[k].chn).tolist())
                sets[row] |= got if only is None else got & only
        # a track of yours lists its order's channels even without notes (empty "Ch n" rows)
        orders = [self._hand.get(int(s), {}).get("order") or () if s >= 0 else self.loaded_order(int(s))
                  for s in self._all.tolist()]
        # a loaded row's order: only the channels it holds
        out = [tuple(ordered(o, x | set(o) if s >= 0 else x)) for o, x, s in zip(orders, sets, self._all.tolist())]
        self._chans = (key, out)
        return out

    def mixed(self, row):
        """row -> whether that track holds notes on 2+ channels"""
        chans = self.row_chans()
        return 0 <= row < len(chans) and len(chans[row]) > 1

    def lines(self):
        """-> (rows, channels (-1 = track line), each row's first line, sorted sub-row keys row * 16 + channel, their
        lines), top down"""
        chans = self.row_chans()
        key = (chans, frozenset(self.open))
        got = self._lines
        if got is None or got[0][0] is not chans or got[0][1] != key[1]:
            rows, chs, first = [], [], []
            for row, s in enumerate(self._all.tolist()):
                first.append(len(rows))
                rows.append(row)
                chs.append(-1)
                if s in self.open and len(chans[row]) > 1:
                    rows += [row] * len(chans[row])
                    chs += list(chans[row])
            rows, chs = np.array(rows, np.int64), np.array(chs, np.int64)
            sub = np.flatnonzero(chs >= 0)
            keys = rows[sub] * 16 + chs[sub]
            by = np.argsort(keys, kind="stable")  # sorted for searchsorted (a folder's own order isn't)
            got = self._lines = (key, (rows, chs, np.array(first + [len(rows)], np.int64), keys[by], sub[by]))
        return got[1]

    def line_of(self, s, ch=None):
        """s, ch -> its line (ch: that sub-row; None if the folder is shut or not listed)"""
        row = self.row_of_id(s)
        if row is None:
            return None
        rows, chs, first, keys, sub = self.lines()
        if ch is None:
            return int(first[row])
        at = int(np.searchsorted(keys, row * 16 + ch))
        return int(sub[at]) if at < len(keys) and keys[at] == row * 16 + ch else None

    def toggle_open(self, s):
        """s -> opens or shuts a folder; the state is saved with the view"""
        self.open ^= {s}
        if s not in self.open:  # a shut folder's Ch rows can't show, so they're unpicked
            if self.current == s and self.current_ch is not None:
                self.current = s  # the track alone: other picked Ch rows go too
                self.shown_changed()
            elif any(p[0] == s for p in self.sel_ch):
                self.sel_ch = {p for p in self.sel_ch if p[0] != s}
                self.shown_changed()
        self.request_redraw()
        self.app.schedule_autosave()

    def file_at(self, row):
        """row -> the loaded MIDI's track number in it, or None"""
        s = int(self._all[row]) if 0 <= row < len(self._all) else 0
        return key_track(-1 - s) if s < 0 else None  # a part's: its track's number

    def note_rows(self):
        """-> each note's row (-1 = none), worked out on first use"""
        self.tracks()
        if self._rows_of_notes is None:
            self._rows_of_notes = self.rows_of(self._made[0][:, 4])
        return self._rows_of_notes

    def rows_of(self, slots):
        """slots -> each one's row (-1 = none)"""
        self.tracks()
        mine = self._all
        slots = np.asarray(slots, np.int64)
        tid = track_ids(slots)
        out = np.full(len(slots), -1, np.int64)
        auto = tid < HAND
        ok = auto & (tid >= 0) & (tid < len(self._row_of))
        out[ok] = self._row_of[tid[ok]]
        inside = (tid < 0) & (-1 - tid < len(self._file_row))  # drawn into a loaded MIDI's track: that track's row
        out[inside] = self._file_row[-1 - tid[inside]]
        if self._part_row and inside.any():  # on a part's channel: the part's row
            ch = channels_of(slots, self.app.picture_use10)
            for k, row in self._part_row.items():
                _, chs = self.file_part(-1 - k)
                out[inside & (tid == -1 - key_track(k)) & np.isin(ch, list(chs))] = row
        hand_rows = np.flatnonzero(mine >= HAND)
        if not auto.all() and len(hand_rows):  # a hand-added track: its row
            o = np.argsort(mine[hand_rows])
            ids = mine[hand_rows][o]
            at = np.searchsorted(ids, tid[~auto])
            found = (at < len(ids)) & (ids[np.minimum(at, len(ids) - 1)] == tid[~auto])
            out[~auto] = np.where(found, hand_rows[o][np.minimum(at, len(ids) - 1)], -1)
        return out

    def forget(self):
        """-> clears mutes, highlights and picks for a new project; the zoom stays (user 2026-10-23)"""
        self.current, self._behind, self.muted, self.owners, self.selected = None, {}, set(), set(), set()
        self.boxes, self._box, self.open = [], None, set()
        self.view_t, self.top, self._sheet = 0.0, 0, None
        sync_onion(self.app)
        self.request_redraw()

    def unmuted(self, notes):
        """notes -> the notes without muted tracks and channels (playback only)"""
        if self.muted:
            self.tracks()  # notes made again: mutes follow their music
        if not self.muted or not len(notes):
            return notes
        tid = track_ids(notes[:, 4])
        whole, pairs = self.mutes_by_track()
        out = np.isin(tid, list(whole))
        if pairs:  # a muted sub-row: that channel of the track
            ch = channels_of(notes[:, 4], self.app.picture_use10)
            out |= np.isin(tid * 16 + ch, [s * 16 + c for s, c in pairs])
        return notes[~out]

    def mute_marks(self):
        """-> (mute, its music) for each mute before undo / redo, so a mute follows its music (user 2026-10-28); None =
        nothing to follow"""
        if not self.muted:
            return []
        self.tracks()
        r, rows, chans = self.app.rendered, self.note_rows(), self.row_chans()
        ch = channels_of(r[:, 4], self.app.picture_use10) if len(r) else r[:0, 0]
        keys = note_keys(r) if len(r) else np.zeros(0, np.int64)
        out, want = [], []
        for m in self.muted:
            s, c = m if isinstance(m, tuple) else (m, None)
            row = self.row_of_id(s)
            if row is None:
                out.append((m, None))
            elif s < 0 and self.app.loaded is not None:
                out.append((m, ("file", self.file_part(s)[0], chans[row] if c is None else (c,))))
            else:
                want.append((m, row, c))
        if want:
            # all muted rows' notes in one pass, not one pass per mute
            on = np.flatnonzero(np.isin(rows, [row for _, row, _ in want])) if len(r) else np.zeros(0, np.int64)
            on = on[np.argsort(rows[on], kind="stable")]
            ends = rows[on]
            heads = []
            for m, row, c in want:
                at = on[np.searchsorted(ends, row, "left"):np.searchsorted(ends, row, "right")]
                if c is not None:
                    at = at[ch[at] == c]
                heads.append(at)
            first = [at[:MARK_NOTES * 4] for at in heads]  # only notes on this row alone (lone_among)
            lone = lone_among(keys, np.concatenate(first)) if first else np.zeros(0, bool)
            k = 0
            for (m, row, c), at, got in zip(want, heads, first):
                got, k = got[lone[k:k + len(got)]][:MARK_NOTES], k + len(got)
                if not len(got) and len(at) > MARK_NOTES * 4:
                    got = at[lone_keys(r, keys, at)][:MARK_NOTES]
                out.append((m, ("notes", keys[got]) if len(got) else None))
        return out

    def remute(self, marks):
        """marks -> puts the mutes from mute_marks on where their music is now; a track with every channel muted = the
        whole track; no music to follow = stays on its track"""
        self.tracks()
        r, rows, chans = self.app.rendered, self.note_rows(), self.row_chans()
        keys = note_keys(r) if len(r) else np.zeros(0, np.int64)
        ch = channels_of(r[:, 4], self.app.picture_use10) if len(r) else r[:0, 0]
        whole, pairs, files, notes = set(), set(), None, []
        for m, key in marks:
            if key is None:
                (pairs.add(m) if isinstance(m, tuple) else whole.add(m))
            elif key[0] == "file":
                if files is None:  # loaded rows by file track, once for all mutes
                    files = {}
                    for row, s in enumerate(self._all.tolist()):
                        if s < 0:
                            files.setdefault(self.file_part(s)[0], []).append((row, s))
                pairs |= {(int(s), c) for row, s in files.get(key[1], ()) for c in key[2] if c in chans[row]}
            else:
                notes.append(key[1])
        if notes:  # all mutes' notes in one pass
            at = np.flatnonzero(np.isin(keys, np.concatenate(notes)) & (rows >= 0))
            at = at[lone_among(keys, at)]  # a note now on two tracks counts for neither
            pairs |= set(zip(self._all[rows[at]].tolist(), ch[at].tolist()))
        got = {}
        for s, c in pairs:
            got.setdefault(s, set()).add(c)
        for s, cs in got.items():  # every channel of a track muted = the track's own mute
            row = self.row_of_id(s)
            if row is not None and chans[row] and cs >= set(chans[row]):
                whole.add(s)
        self.muted = whole | {p for p in pairs if p[0] not in whole}
        self.request_redraw()

    def mutes_by_track(self):
        """(whole tracks, {(track id, channel)} pairs) muted; a loaded track's parts count as its channels."""
        whole, pairs = set(), set()
        for m in self.muted:
            s, c = m if isinstance(m, tuple) else (m, None)
            n, chs = self.file_part(s) if s < 0 else (None, None)
            if chs is None:
                (whole.add(s) if c is None else pairs.add((s, c))) if n is None else \
                    (whole.add(-1 - n) if c is None else pairs.add((-1 - n, c)))
            else:
                pairs |= {(-1 - n, x) for x in (chs if c is None else {c} & chs)}
        return whole, pairs

    def loaded_mutes(self):
        """Loaded track numbers muted, plus (number, channel) pairs for single channels."""
        whole, pairs = self.mutes_by_track()
        return [-1 - s for s in whole if s < 0] + [(-1 - s, c) for s, c in pairs if s < 0]

    def loaded_order(self, s):
        """A loaded row's channel order as dragged: a part's channel list, else the track's order."""
        n, j = self.file_part(s)[0], key_part(-1 - s)
        p = self.app.file_props.get(n) or {}
        if j >= 0:
            return next((q["chs"] for q in p.get("parts", ()) if q["id"] == j), ())
        return p.get("order") or ()

    def shown_file(self):
        """(track number, channels shown: sorted, [] = all) of the highlighted loaded row; None = none. Extract / Delete
        (load_extract) take only what shows."""
        if self.current is None or self.current >= 0:
            return None
        n, chs = self.file_part(self.current)
        ch = self.shown_ch()
        if ch is not None:
            chs = frozenset({ch})
        return n, sorted(chs) if chs is not None and len(chs) < 16 else []

    def shown_files(self):
        """{track number: channels shown (sorted, [] = all)} for the loaded tracks the piano roll shows."""
        pairs = self.shown_pairs()
        if pairs:
            out = {}
            for s, c in pairs:
                if s < 0:
                    out.setdefault(self.file_part(s)[0], set()).add(c)
            return {n: sorted(cs) for n, cs in out.items()}
        got = self.shown_file()
        return {got[0]: got[1]} if got is not None else {}

    def rows_chans(self, rows):
        """{track number: its channels in these rows, sorted; [] = all}."""
        out = {}
        for k in rows:
            s = int(self._all[k])
            if s >= 0:
                continue
            n, chs = self.file_part(s)
            had = out.get(n, set())
            out[n] = None if had is None or chs is None else had | chs
        return {n: sorted(c) if c is not None and len(c) < 16 else [] for n, c in out.items()}

    def row_only(self, row):
        """None = whole track; one channel = that channel; a part or track with parts = its channel set."""
        _, chs = self.file_part(int(self._all[row]))
        if chs is None:
            return None
        return next(iter(chs)) if len(chs) == 1 else chs

    def file_part(self, s):
        """Track id s (loaded): (track number, its channels or None = all)."""
        k = -1 - s
        n, j = key_track(k), key_part(k)
        parts = (self.app.file_props.get(n) or {}).get("parts") or ()
        if j >= 0:
            return n, frozenset(next((p["chs"] for p in parts if p["id"] == j), ()))
        if parts:
            return n, frozenset(range(16)) - {c for p in parts for c in p["chs"]}
        return n, None

    def muted_tracks(self):
        return {m for m in self.muted if not isinstance(m, tuple)}

    def muted_chans(self):
        """{(track id, channel)} single-channel mutes."""
        return {m for m in self.muted if isinstance(m, tuple)}

    def map_muted(self, fn):
        """Each muted track through fn (None drops it); a channel's mute keeps its channel."""
        out = set()
        for m in self.muted:
            s = fn(m[0] if isinstance(m, tuple) else m)
            if s is not None:
                out.add((s, m[1]) if isinstance(m, tuple) else s)
        self.muted = out

    def toggle_mute(self, slot):
        """Speaker clicked: slot is a track id or (track id, channel). A folder's speaker is its channels' master (user
        decided on 2026-10-28): anything heard = all muted; all muted = all heard; a channel heard again leaves the
        others muted."""
        if isinstance(slot, tuple):
            s, c = slot
            chans = self.chans_of(s)
            if s in self.muted:  # whole track muted: its other channels stay muted.
                self.muted = (self.muted - {s}) | {(s, x) for x in chans if x != c}
            else:
                self.muted ^= {slot}
                if chans and all((s, x) in self.muted for x in chans):
                    self.muted = {m for m in self.muted if not (isinstance(m, tuple) and m[0] == s)} | {s}
        else:
            was = self.mute_state(slot)
            self.muted = {m for m in self.muted if not (isinstance(m, tuple) and m[0] == slot)} - {slot}
            if was != 2:
                self.muted.add(slot)
        self.request_redraw()
        self.app.play_changed()

    def chans_of(self, s):
        """Track s's channels that have notes."""
        row = self.row_of_id(s)
        return () if row is None else self.row_chans()[row]

    def mute_state(self, s):
        """0 = heard, 1 = some channels muted, 2 = muted."""
        if s in self.muted:
            return 2
        chans = self.chans_of(s)
        n = sum((s, x) in self.muted for x in chans)
        return 0 if n == 0 else 2 if n == len(chans) else 1

    # ------------------------------------------------------------ settings (autosaved, no undo step)

    def state(self):
        """Saved in the autosave: faint, snap, row height and view. Zoom is remembered like Domino's, never fitted again
        once there is one (user decided on 2026-10-23)."""
        out = {"faint": self.faint, "snap": self.snap.get(), "row_h": round(self.row_h / self.scale, 3)}
        if self.sx is not None:
            out.update(sx=self.sx, t=self.view_t, top=round(self.top / self.scale))
        if self.open:  # open folders: track ids; loaded tracks -1 - n; own tracks HAND + id.
            out["open"] = sorted(self.open)
        return out

    def set_state(self, data):
        if not isinstance(data, dict):
            return
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)  # noqa: E731
        if type(data.get("faint")) is int and 0 <= data["faint"] <= 100:
            self.faint = TRACK_FADE[0] = data["faint"]
            self.faint_var.set(str(self.faint))
        if isinstance(data.get("snap"), str):
            self.snap.set(clean_snap(data["snap"]))
        if num(data.get("row_h")):
            self.row_h = round(min(ROW_MOST, max(ROW_LEAST, data["row_h"])) * self.scale)
        if num(data.get("sx")) and MIN_SX <= data["sx"] <= MAX_SX:
            self.sx = float(data["sx"])
            # past VIEW_FAR a damaged file would make the bar-line loop never end.
            self.view_t = min(VIEW_FAR, max(0.0, float(data["t"]))) if num(data.get("t")) else 0.0
            self.top = min(10 ** 9, max(0, round(data["top"] * self.scale))) if num(data.get("top")) else 0
        if isinstance(data.get("open"), list):
            self.open = {v for v in data["open"][:OPEN_MOST]  # parts' ids too.
                         if type(v) is int and -HAND < v < HAND + ID_MOST}

    def on_faint(self, e):
        """Faint % box typed or stepped: redraw the faint tracks behind (0 = none drawn)."""
        v = read_number(self.faint_var.get(), 0, 100, whole=True)
        if v is None:
            return bad(e)
        if str(v) != self.faint_var.get():
            self.faint_var.set(str(v))
        good(e)
        if v != self.faint:
            was, self.faint = self.faint, v
            TRACK_FADE[0] = v
            self.app.schedule_autosave()
            if (was == 0) != (v == 0):  # Going to or from 0 changes which tracks show: redraw the list.
                self.app.track_view()
            roll = self.app.roll
            roll._note_pic = roll._carry = roll._draft_base = None  # the painted pictures use the old colours.
            roll.request_redraw()

    def snapped(self, beat):
        """Beat on the track list's snap: Bar = nearest bar line, a note length = its steps from the bar start, Off =
        unchanged."""
        snap, sigs = self.snap.get(), sigs_of(self.app.tempo)
        if snap == "off":
            return beat
        if snap == "bar":
            return min(bar_line(sigs, beat), bar_line(sigs, beat, after=True), key=lambda b: abs(b - beat))
        step = snap_beats(snap, self.app.beats)
        if not step:
            return beat
        at = where(sigs, beat)[2]
        return max(0.0, at + round((beat - at) / step) * step)

    @property
    def behind(self):
        """Tracks shown behind the highlighted one, kept per track."""
        return self._behind.get(self.current, set())

    @behind.setter
    def behind(self, slots):
        slots = set(slots)
        if slots:
            self._behind[self.current] = slots
        else:
            self._behind.pop(self.current, None)

    def map_behind(self, fn):
        """Every track's picks (and the track itself) through fn: new id, or None = gone."""
        out = {}
        for k, v in self._behind.items():
            gone = k is not None and fn(k) is None
            k = None if k is None else fn(k)  # None key: picked with no track highlighted.
            got = {s for s in map(fn, v) if s is not None}
            if not gone and got:
                out.setdefault(k, set()).update(got)
        self._behind = out

    def set_behind(self, slots):
        """Sets the tracks shown behind the highlighted one; picking some turns Multiple tracks on. No track
        highlighted: nothing."""
        if self.current is None:
            return
        grew = bool(set(slots) - self.behind)
        self.behind = set(slots)
        if grew and not self.onion.get():
            self.onion.set(True)  # the toggle's trace redraws the view.
        else:
            self.shown_changed()

    def behind_near(self, step):
        """Previous / Next: the track before or after the highlighted one, shown behind it."""
        slots = [int(s) for s in self.tracks()]
        if self.current not in slots:
            return
        at = slots.index(self.current) + step
        if 0 <= at < len(slots):
            self.set_behind({slots[at]})

    def behind_alike(self):
        """Picks every track whose notes have the highlighted one's colour."""
        if self.current is None:
            return
        colour = self.colour_of(self.current)
        self.set_behind({int(s) for s in self.tracks() if int(s) != self.current and self.colour_of(int(s)) == colour})

    def shown_changed(self):
        """Redraws everything that shows tracks: the list, the picker, the piano roll."""
        self.request_redraw()
        if self.picker:
            self.picker.fill()
        sync_onion(self.app)
        self.app.track_view()
        self.app.roll.request_redraw()

    def follow(self, drawn, slots, sels):
        """After the notes were made again, the highlight goes to the track holding most of its shapes, or to the
        selected shapes' track if they're all on hidden ones; spread over several = none (user picked 2026-10-23).
        slots: each note's real track."""
        if self.current is None or not len(drawn):
            return
        was = self.current
        got = (moved_to(self.app.shapes, drawn[:, 5], slots, self.owners, self.current) if 0 <= self.current < HAND
               else None)  # only ordinary tracks move; loaded and own tracks keep their place.
        if got is not None:
            self.current = got
        if sels:
            at = np.isin(drawn[:, 5], list(sels))
            owner, slot = drawn[at, 5], slots[at]
            seen = np.isin(slot, list(self.shown_slots()))
            lost = np.setdiff1d(np.unique(owner), np.unique(owner[seen]))  # no note of theirs is shown.
            if len(lost):
                where = np.unique(slot[np.isin(owner, lost)])
                self.current = int(where[0]) if len(where) == 1 else None
        if self.current != was:
            self.request_redraw()
            sync_onion(self.app)

    def shown_slots(self):
        """Tracks the piano roll shows: the highlighted one, plus those behind if Multiple tracks is on."""
        if self.current is None:
            return set()
        return {self.current} | (self.behind if self.onion.get() and self.faint > 0 else set())

    def filtered(self, drawn, slot, back):
        """(notes to paint, owner of the faint copies or None): with a track highlighted, its notes plus faint copies of
        those behind; else all."""
        if self.current is None or not len(drawn):  # nothing to work out: skip the cost on big songs.
            self.owners = set()
            return drawn, None
        self.tracks()
        if self.current is None:  # the highlighted track is gone.
            self.owners = set()
            return drawn, None
        # the shapes shown now; follow() keeps them when channels are handed out again.
        mine = self.shown_mask(drawn, slot)
        self.owners = shape_ids(self.app.shapes, drawn[mine, 5])
        out = [drawn[mine]]
        behind = sorted(self.behind - {self.current}) if self.faint > 0 and self.onion.get() else []
        if behind:
            faint = drawn[np.isin(slot, behind)].copy()
            if len(faint):
                # faint copies: velocity -2 - v (its shade); a mask's ghost (-1) stays.
                faint[:, 3] = np.where(faint[:, 3] > 0, -2 - faint[:, 3], faint[:, 3])
                faint[:, 5] = back
                out.insert(0, faint)
                return np.concatenate(out), back
        return out[0], None

    def shown_mask(self, drawn, slot):
        """Which of drawn's notes the highlighted track shows in full: its own, or only the picked channel (user decided
        on 2026-10-28)."""
        pairs = self.shown_pairs()
        if pairs:  # picked Ch rows: each one, also other tracks'.
            ch = channels_of(drawn[:, 4], self.app.picture_use10)
            mine = np.zeros(len(drawn), bool)
            for s, c in pairs:
                mine |= (slot == (-1 - self.file_part(s)[0] if s < 0 else s)) & (ch == c)
            return mine
        n, chs = self.file_part(self.current) if self.current < 0 else (None, None)
        if chs is not None:  # a loaded part or track with parts: its channels only.
            return (slot == -1 - n) & np.isin(channels_of(drawn[:, 4], self.app.picture_use10), list(chs))
        return slot == self.current

    def open_picker(self):
        if self.picker:
            self.picker.lift()
            return
        self.picker = BehindWindow(self)

    def name_of(self, row):
        """A loaded track's name in the file, else "Track n" (as Spiderweb's own)."""
        self.tracks()
        if self.file_at(row) is not None:
            name = self.app.file_tracks().get(self.file_at(row), {}).get("name")
            if name:
                return name
            # unnamed: its number in the file, wherever it's dragged (user decided on 2026-10-28).
            return tr("tracks.name", n=self.file_at(row) + 1)
        else:
            own = self.own_track(int(self._all[row]))
            if own is not None and own["name"]:
                return own["name"]
        return tr("tracks.name", n=row + 1)

    def mixed_written(self, own_only=False):
        """(names, moved): the tracks the export writes on 2+ channels by your doing (yours, or a loaded track's parts /
        channels you added); moved = Ch rows out of channel order. own_only: yours alone."""
        lm, names, moved = self.app.loaded, [], False
        for row, (s, chs) in enumerate(zip(self.tracks().tolist(), self.row_chans())):
            if len(chs) < 2 or (own_only and s < HAND):
                continue
            if s < 0 and lm is not None:
                n, only = self.file_part(s)
                t = lm.tracks[n] if n < len(lm.tracks) else None
                re = lm.rechannel
                had = set() if t is None else {int(re[n])} if re is not None and n < len(re) and re[n] >= 0 \
                    else set(np.flatnonzero(t.chn).tolist())
                if only is None and set(chs) <= had:  # as the file had it: only its order may be yours.
                    moved |= list(chs) != sorted(chs)
                    continue
            names.append(self.name_of(row))
            moved |= list(chs) != sorted(chs)
        return names, moved

    def mixed_note(self, domino=False):
        """Export message lines for mixed_written's tracks; "" if none."""
        names, moved = self.mixed_written(own_only=domino)
        shown = ", ".join(names[:10]) + (", …" if len(names) > 10 else "")
        return ((tr("tracks.mixed_dms" if domino else "tracks.mixed_export", names=shown) if names else "")
                + (tr("tracks.mixed_order") if moved and not domino else ""))

    def own_track(self, s):
        """Own track (added by hand) for id s, or None."""
        if s is None or s < HAND:
            return None
        self.tracks()  # refresh first: undo / redo change the tracks while the list isn't drawn.
        return self._hand.get(s)

    def file_channel(self, n):
        """A loaded track's main channel (None: no notes); MIDI not loaded: as saved."""
        lm = self.app.loaded
        if lm is not None:
            new = (self.app.file_props.get(n) or {}).get("ch")  # Track Properties' channel wins.
            return new if new is not None else lm.tracks[n].channel if n < len(lm.tracks) else None
        return self.app.file_tracks().get(n, {}).get("ch")

    def part_channel(self, s):
        """A loaded row's channel: file_channel; a part or track with parts: its first channel with notes."""
        n, chs = self.file_part(s)
        if chs is None:
            return self.file_channel(n)
        row = self.row_of_id(s)
        got = self.row_chans()[row] if row is not None else ()
        return got[0] if got else min(chs, default=None)

    def port_of(self, slot):
        """A track's port (0 = A): from Track Properties or the file; parts use their track's; default A."""
        if slot < 0:
            return self.app.file_tracks().get(self.file_part(slot)[0], {}).get("port", 0)
        return self._hand[slot].get("port", 0) if slot >= HAND else 0

    def channel_of(self, slot, long=False):
        """"Ch 3" or "B 3" off port A (user decided on 2026-10-30); long: "Port B, channel 3" for tips."""
        if slot < 0:  # loaded track: its main channel, none without notes; a part: its first.
            ch = self.part_channel(slot)
            if ch is None:
                return ""
        elif slot >= HAND:
            ch = self._hand[slot]["ch"]
        else:
            ch = slot_track_channel(slot, self.app.picture_use10)[1]
        port = self.port_of(slot)
        if port:
            return tr("tracks.port_channel_long" if long else "tracks.port_channel", port=port_letter(port), ch=ch + 1)
        return tr("tracks.channel", ch=ch + 1)

    def colour_of(self, slot):
        """The track's colour: its channel's. The light look uses the darker edge (thin lines); the dark look the
        fill."""
        if slot < 0 or slot >= HAND:
            ch = self.file_channel(-1 - slot) if slot < 0 else self._hand[slot]["ch"]
            fill, edge = SLOT_COLORS[COLOURS_16[ch or 0]]
        else:
            table = slot_colours(self.app.picture_use10)
            fill, edge = SLOT_COLORS[table[slot % len(table)]]
        return fill if look.DARK else edge

    # ------------------------------------------------------------ view

    def area(self):
        """(left, top) of the notes area: right of the names, under the Conductor row."""
        return self.name_w, self.conductor_y() + self.row_h

    def all_h(self):
        """All tracks row height: a bit taller than a track row, between ALL_H and twice ALL_H."""
        s = self.scale
        return max(round(ALL_H * s), min(self.row_h + round(12 * s), round(2 * ALL_H * s)))

    def conductor_y(self):
        """Top of the Conductor row, under All tracks."""
        return self.ruler_h + self.all_h()

    def t2x(self, beat):
        return self.name_w + (beat - self.view_t) * self.sx

    def x2t(self, x):
        return self.view_t + (x - self.name_w) / self.sx

    def song_end(self):
        """Last note's end in beats, at least 16."""
        n = self.app.rendered
        end = int(n[:, 1].max()) / self.app.ppq if len(n) else 0.0
        lm = self.app.loaded
        if lm is not None:
            from notes.loaded_shown import shown_end  # as shown: includes Change visual time signature.
            end = max(end, shown_end(self.app) / lm.ppq)
        return max(end, 16.0)

    def fit(self):
        """Zoom so the whole song fits across."""
        w = max(1, self.winfo_width() - self.name_w)
        self.view_t = 0.0
        self.sx = min(MAX_SX, max(MIN_SX, w / (self.song_end() * 1.02)))

    def rows_height(self):
        return int(self.lines()[2][-1]) * self.row_h

    def row_y(self, row):
        """Pixel from the rows' top to row's first line; row count = below the last."""
        return int(self.lines()[2][row]) * self.row_h

    def gap_at(self, y):
        """Track row above the line nearest y (sub-rows stay with the row above)."""
        first = self.lines()[2]
        return int(np.searchsorted(first[:-1], round(y / self.row_h)))

    def clamp(self):
        h = self.winfo_height() - self.area()[1]
        self.top = max(0, min(self.top, self.rows_height() - max(h, self.row_h)))
        if self.sx:  # whole pixels, so the kept picture moves cleanly.
            self.view_t = max(0, round(min(self.view_t, VIEW_FAR) * self.sx)) / self.sx

    def bar_view(self, across):
        """For the zoom bar: (start, end, total) of what's seen."""
        if across:
            if self.sx is None:
                return None
            w = self.winfo_width() - self.name_w
            a, b = self.view_t, self.view_t + w / self.sx
            return a, b, max(b, self.song_end() + 32)
        h = self.winfo_height() - self.area()[1]
        total = max(self.rows_height(), h)
        return self.top, self.top + h, total

    def bar_move(self, across, a):
        if across:
            self.view_t = max(0.0, round(a * self.sx) / self.sx)  # whole pixels.
        else:
            self.top = round(a)
        self.clamp()
        self.request_redraw()

    def bar_zoom(self, across, a, b, which):
        if across:
            w = self.winfo_width() - self.name_w
            self.sx = min(MAX_SX, max(MIN_SX, w / max(b - a, 1e-9)))
            self.view_t = a if which == "end" else b - w / self.sx
        else:  # the visible height now shows b - a of the old rows.
            h = self.winfo_height() - self.area()[1]
            f = h / max(b - a, 1)
            self.row_h = round(min(ROW_MOST * self.scale, max(ROW_LEAST * self.scale, self.row_h * f)))
            self.top = round(a * f)
        self.clamp()
        self.request_redraw()
        self.app.schedule_autosave()

    def zoom_step(self, across, f, x=None):
        """Zoom by f (above 1 = in) around x, or the middle; across = time, else track rows."""
        if across:
            if self.sx is None:
                return
            x = (self.name_w + self.winfo_width()) / 2 if x is None else x
            t = self.x2t(x)
            self.sx = min(MAX_SX, max(MIN_SX, self.sx * f))
            self.view_t = t - (x - self.name_w) / self.sx
        else:
            mid = self.top + (self.winfo_height() - self.area()[1]) / 2
            row = mid / self.row_h
            self.row_h = round(min(ROW_MOST * self.scale, max(ROW_LEAST * self.scale, self.row_h * f)))
            self.top = round(row * self.row_h - (self.winfo_height() - self.area()[1]) / 2)
        self.clamp()
        self.request_redraw()
        self.app.schedule_autosave()

    def on_wheel(self, e):
        notch = 1 if e.delta > 0 else -1
        if e.state & 0x4:  # Ctrl: zoom time; Ctrl+Shift: row height.
            self.zoom_step(not e.state & 0x1, 1.25 if notch > 0 else 0.8, e.x)
        elif e.state & 0x1:
            self.bar_move(True, self.view_t - notch * 60 * self.scale / self.sx)
        else:  # WHEEL_ROWS rows a notch, arrow keys move one (user decided on 2026-11-07).
            self.bar_move(False, self.top - notch * WHEEL_ROWS * self.row_h)

    def start_pan(self, e):
        self._pan = (e.x, e.y, self.view_t, self.top)

    def pan_to(self, e):
        if self._pan is None or self.sx is None:
            return
        x, y, t, top = self._pan
        self.view_t = max(0.0, t - round(e.x - x) / self.sx)
        self.top = top - (e.y - y)
        self.clamp()
        self.request_redraw()

    # ------------------------------------------------------------ mouse

    def row_at(self, y):
        """y -> ALL_ROW / CONDUCTOR_ROW / a track's row; None for the ruler or below the last track."""
        if y < self.ruler_h:
            return None
        if y < self.conductor_y():
            return ALL_ROW
        if y < self.area()[1]:
            return CONDUCTOR_ROW
        line = self.line_at(y)
        return None if line is None else int(self.lines()[0][line])

    def line_at(self, y):
        """y -> the line (track or folder sub-row) under y; None above or below the rows."""
        if y < self.area()[1]:
            return None
        line = int((y - self.area()[1] + self.top) // self.row_h)
        return line if line < len(self.lines()[0]) else None

    def on_press(self, e):
        self.focus_set()
        self.tip.use()
        if time.perf_counter() - self.menu_shut < MENU_CLICK_S:
            return  # Windows sends this click here too: ignore it.
        playing = self.app.player.running  # while playing, the play line stays put (user 2026-10-23)
        self._box = None
        if e.y < self.ruler_h:  # press on the ruler: set the play line (snapped, Shift: free); a drag makes a ruler
        # band
            if e.x >= self.name_w and self.sx:
                beat = max(0.0, self.x2t(e.x))
                if not playing:  # the play line moves on press, even when it turns into a band
                    self.app.set_playhead(beat if e.state & 0x1 else self.snapped(beat))
                self.box_press(e, beat, None, band=True)
            return
        row = self.row_at(e.y)
        self._sweep = None
        self.end_move()
        if row is None:
            return
        c = -1  # channel of a folder's sub-row; -1 when none
        if row >= 0:
            line = self.line_at(e.y)
            c = int(self.lines()[1][line]) if line is not None else -1
            if c < 0 and e.x < self.name_w and self.on_fold(e.x) and self.mixed(row):  # a folder's open / shut arrow
                return self.toggle_open(int(self.tracks()[row]))
            if c >= 0 and self.on_speaker(e.x):  # sub-row speaker: mute / unmute that channel
                return self.toggle_mute((int(self.tracks()[row]), c))
        if row >= 0 and self.on_speaker(e.x):  # speaker: mute / unmute; a drag sets every speaker it crosses the same
        # way
            slot = int(self.tracks()[row])  # every speaker crossed gets the same (user 2026-10-26)
            self.toggle_mute(slot)
            self._sweep = (slot in self.muted, row)
            return
        picture = row >= 0 and e.x >= self.name_w and self.sx
        if c >= 0 and e.state & 0x5 and not picture:
            return self.sub_click(row, c, e.state & 0x4, e.state & 0x1)
        if row >= 0 and e.state & 0x5 and self.current is not None:
            if picture:  # in the picture: a drag makes a Select box (Ctrl adds it); no drag = a click
                return self.box_press(e, max(0.0, self.x2t(e.x)), row, pick=True)
            return self.select_click(row, e.state & 0x4, e.state & 0x1)
        if picture and self.box_press(e, max(0.0, self.x2t(e.x)), row):  # drag: Select box; click: play line and track
        # (inside the boxes: box_release)
            return
        if row == CONDUCTOR_ROW and e.x >= self.name_w and self.sx and \
                self.box_press(e, max(0.0, self.x2t(e.x)), row):  # the Conductor row's picture also starts a Select box
                # (user 2026-11-05)
            return
        if row >= 0 and e.x < self.name_w and c < 0:  # dragging a track name moves the tracks
            s, group = int(self.tracks()[row]), self.picked_tracks()
            # pressed on one of several selected: they stay picked; a click without a drag picks that one alone
            self._move = {"y": e.y, "on": False, "gap": None, "keep": s in group and len(group) > 1, "s": s,
                          "job": None, "ch": None, "into": None, "mid": None}
            if self._move["keep"]:
                return
        if row >= 0 and e.x < self.name_w and c >= 0 and (int(self.tracks()[row]) >= HAND or (
                int(self.tracks()[row]) < 0 and self.app.loaded is not None)):
            # dragging a channel row: into another track or out alone; a loaded track's channel: its own rows or out as
            # a part
            s, group = int(self.tracks()[row]), self.picked_chans()
            self._move = {"y": e.y, "on": False, "gap": None, "keep": (s, c) in group and len(group) > 1, "s": s,
                          "job": None, "ch": c, "into": None, "mid": None}
            if self._move["keep"]:
                return
        if e.x >= self.name_w and self.sx and not playing:  # a press on the picture sets the play line, snapped
            beat = max(0.0, self.x2t(e.x))  # Shift: unsnapped
            self.app.set_playhead(self.ticked(beat) if e.state & 0x1 else self.snapped(beat))
        if row == CONDUCTOR_ROW:  # Conductor row: highlight it; the piano roll keeps its view
            return self.set_conductor(True)
        self.set_conductor(False)
        self.current = None if row < 0 else int(self.tracks()[row])
        if c >= 0:  # sub-row: show only that channel (user 2026-10-28); a Shift range starts here
            self.current_ch = c
            self._sub_anchor = (self.current, c)
        else:  # track: a Shift range over Ch rows starts again from the next Ch row clicked
            self._sub_anchor = None
        self.selected, self.anchor = set(), (self.current, self.current)
        self.shown_changed()

    def select_click(self, row, ctrl, shift):
        """row, ctrl, shift -> updates the selection and highlight (Ctrl toggles, Shift selects from the anchor) (user
        2026-10-26)."""
        rows = [int(s) for s in self.tracks()]
        slot = rows[row]
        self.set_conductor(False)
        if self.current_ch is not None:  # picks are tracks or Ch rows, never both
            self.current, self.selected, self.anchor, self._sub_anchor = slot, set(), (slot, slot), None
            return self.shown_changed()
        group = set(self.picked_tracks())
        if shift:
            # the anchor counts only while the highlight is unchanged (else from the highlighted track)
            anchor, was = self.anchor if self.anchor is not None else (None, None)
            at = rows.index(anchor if was == self.current and anchor in rows else self.current)
            a, b = sorted((at, row))
            span = set(rows[a:b + 1])
            group = group | span if ctrl else span
        else:
            if slot in group and len(group) == 1:
                return
            group ^= {slot}
        current = self.current if self.current in group else next(s for s in rows if s in group)
        self.selected = group - {current}
        if not shift:
            self.anchor = (slot, current)
        if current != self.current:
            self.current = current
            self.shown_changed()
        else:
            self.request_redraw()

    # ------------------------------------------------------------ Select boxes (group E)

    def box_press(self, e, beat, row, band=False, pick=False):
        """press on a row or the ruler -> a pending box; outside the kept boxes it drops them (Ctrl keeps them)."""
        ctrl = bool(e.state & 0x4)
        inside = self.box_at(e.x, e.y)
        if not ctrl and not inside:
            self.drop_boxes()
        # inside a kept box: drag moves its contents, Ctrl copies; a plain click does nothing
        self._box = {"x": e.x, "y": e.y, "t": beat, "row": row, "band": band, "ctrl": ctrl,
                     "shift": bool(e.state & 0x1), "pick": pick, "on": False, "box": None, "move": inside,
                     "dt": 0.0, "drow": 0}
        return inside

    def box_at(self, x, y):
        """x, y -> True if inside a kept box (ruler: a ruler band)."""
        if not self.boxes or self.sx is None or x < self.name_w:
            return False
        t = self.x2t(x)
        row = self.row_at(y)
        if y < self.ruler_h:
            return any(b["rows"] is None and b["t0"] <= t <= b["t1"] for b in self.boxes)
        if row is None or row < CONDUCTOR_ROW:
            return False
        # a ruler band counts only on the ruler (user 2026-10-26)
        return any(b["rows"] is not None and b["t0"] <= t <= b["t1"] and b["rows"][0] <= row <= b["rows"][1]
                   for b in self.boxes)

    def box_drag(self, e):
        """event -> updates the box being dragged, corners snapped to the grid (Shift: ticks)."""
        b = self._box
        if not b["on"]:
            still = BOX_STILL * self.scale
            if abs(e.x - b["x"]) < still and (b["band"] or abs(e.y - b["y"]) < still):
                return
            b["on"] = True
            self.tip.hide()
        t, shift = max(0.0, self.x2t(e.x)), bool(e.state & 0x1)
        if b["move"]:
            return self.move_box_drag(b, e, t, shift)
        if b["band"]:
            lo, hi = sorted(self.ticked(x) if s else self.snapped(x) for x, s in ((b["t"], b["shift"]), (t, shift)))
            b["box"] = {"t0": lo, "t1": hi, "rows": None} if hi > lo else None
        else:
            top = self.area()[1]
            y = min(max(e.y, top), self.winfo_height() - 1)
            lines = self.lines()[0]
            if e.y < top or not len(lines):  # above the tracks means the Conductor row (user 2026-11-05)
                row = CONDUCTOR_ROW
            else:
                row = int(lines[min(max(int((y - top + self.top) // self.row_h), 0), len(lines) - 1)])
            lo, hi = self.box_span(b["t"], t, b["shift"], shift)
            b["box"] = {"t0": lo, "t1": hi, "rows": tuple(sorted((b["row"], row)))}
        self.request_redraw()

    def move_box_drag(self, b, e, t, shift):
        """event, beat, shift -> sets the move offset (dt in beats, drow in rows), never before beat 0."""
        left = min(x["t0"] for x in self.boxes)
        want = left + t - b["t"]
        b["dt"] = max(0.0, self.ticked(want) if shift else self.snapped(want)) - left
        if any(x["rows"] is None or x["rows"][0] < 0 for x in self.boxes):  # Conductor boxes move in time only
            b["drow"] = 0
        else:
            top = self.area()[1]
            lines = self.lines()[0]
            line = int((e.y - top + self.top) // self.row_h)
            row = int(lines[min(max(line, 0), len(lines) - 1)]) + (line - len(lines) + 1 if line >= len(lines) else
                                                                   line if line < 0 else 0)
            lo = min(x["rows"][0] for x in self.boxes)
            hi = max(x["rows"][1] for x in self.boxes)
            b["drow"] = min(max(row - b["row"], -lo), len(self.tracks()) - 1 - hi)
        self.request_redraw()

    def box_release(self):
        """release -> keeps the new box (Ctrl adds it); a click without a drag picks tracks."""
        b, self._box = self._box, None
        if b["move"]:
            if b["on"] and (b["dt"] or b["drow"] or b["ctrl"]):
                self.box_work("copy" if b["ctrl"] else "move", b["dt"], b["drow"])
            elif not b["on"] and b["pick"]:
                self.select_click(b["row"], b["ctrl"], b["shift"])
            # a plain click inside does nothing (user 2026-10-26)
            self.request_redraw()
            return
        if b["on"]:
            new = b["box"]
            if new is not None:
                band = new["rows"] is None
                self.boxes = [x for x in (self.boxes if b["ctrl"] else []) if (x["rows"] is None) == band] + [new]
            self.request_redraw()
        elif b["pick"]:
            self.select_click(b["row"], b["ctrl"], b["shift"])

    def box_tempo(self, kind):
        """-> {spans, clip} for the Conductor's changes in the boxes, or None when no box holds the Conductor row (user
        2026-11-05)."""
        from window import track_tempo
        spans = track_tempo.tempo_spans(self.boxes)
        if not spans:
            return None
        # no tempo change inside: nothing (a held stretch would change the tempo when pasted)
        # keep the tempo copy only if the copy worked
        clip = track_tempo.clip_of(self.app, spans) if track_tempo.changes(self.app, spans) else None
        return {"spans": spans, "clip": clip}

    def box_work(self, kind, dt=0.0, drow=0):
        """kind, dt, drow -> clip / cut / delete / move / copy of the boxes' notes and tempo, one undo step."""
        from window.track_moves import box_job, has_notes, tempo_only
        from window.track_tempo import note_boxes
        if not self.boxes:
            return
        tempo = self.box_tempo(kind)
        if tempo is not None and tempo["clip"] is not None and kind in ("move", "copy"):
            from window.track_tempo import sig_dt  # time signature moves land on a bar line too
            dt = sig_dt(self.app, tempo["spans"], dt, kind == "copy")
        notes = note_boxes(self.boxes)
        if tempo is not None and not has_notes(self.app, notes):
            return tempo_only(self.app, kind, tempo, dt)
        return box_job(self.app, notes, kind, dt, drow, tempo=tempo)

    def key_copy(self):
        """Ctrl+C: copies the boxes (notes and tempo)."""
        self.box_work("clip")

    def key_cut(self):
        self.box_work("cut")

    def key_delete(self):
        self.box_work("delete")

    def key_paste(self, conductor=False):
        """Ctrl+V: pastes the copy at the play line from the highlighted track down, a Select box round it. On the
        Conductor row: the tempo there; a copy with both keeps their distance (user 2026-11-05)."""
        app = self.app
        app.finish_copy()  # wait until a copy in progress is ready
        clip = getattr(app, "tempo_clip", None)
        # a copy from Domino or the shared clipboard comes first
        own = app.shared_clip(quick=True) is None and not app.domino_newer()
        if own and (self.conductor_on or conductor or clip is not None and
                    clip.get("n", 0) > getattr(app, "shapes_stamp", 0)):
            return self.paste_tempo(clip)  # tempo paste if the Conductor row is lit or the tempo was copied last
        both = (own and clip is not None and clip.get("with") is not None and clip["with"] is app.clipboard
                and app.clip_kind == "shapes")
        before = len(app.shapes)
        top = app.last_step()
        app.paste()
        new = list(range(before, len(app.shapes)))
        tempo_at = None
        if both and new and app.last_step() is not top:  # the tempo goes into the same undo step
            from notes.engine import cached_path
            start = min(b for sh in app.clipboard for b, _ in cached_path(sh))
            moved = min(b for i in new for b, _ in cached_path(app.shapes[i])) - start
            tempo_at = self.put_tempo(clip, clip["from"] + moved, tr("tempo.step_paste"))
            if tempo_at is None:  # tempo cancelled: undo the whole paste
                self.request_redraw()
                return
        shapes = [app.shapes[i] for i in new]

        def boxed():  # box the pasted notes once they are made (may be later)
            now = [i for i, sh in enumerate(app.shapes) if any(sh is s for s in shapes)]
            r = app.rendered
            mine = np.isin(r[:, 5], now) if now and len(r) else np.zeros(len(r), bool)
            rows = self.note_rows()[mine]
            rows = rows[rows >= 0]
            if not len(rows):
                return
            t0, t1 = int(r[mine, 0].min()) / app.ppq, int(r[mine, 1].max()) / app.ppq
            lo = int(rows.min())
            if tempo_at is not None:  # the box covers the tempo too
                t0, t1, lo = min(t0, tempo_at), max(t1, tempo_at + clip["length"]), CONDUCTOR_ROW
            self.boxes = [{"t0": t0, "t1": t1, "rows": (lo, int(rows.max()))}]
            self.request_redraw()
        app.after_notes(boxed)

    def paste_tempo(self, clip):
        """clip -> pastes the tempo at the play line, one undo step, boxed."""
        app = self.app
        if not clip:
            app.status.config(text=tr("tempo.paste_nothing"))
            return
        name = tr("tempo.step_paste")
        app.push_undo(name=name)
        at = self.put_tempo(clip, app.playhead, name)
        if at is None:  # cancelled: nothing pasted; boxes stay
            self.request_redraw()
            return
        self.boxes = [{"t0": at, "t1": at + clip["length"], "rows": (CONDUCTOR_ROW, CONDUCTOR_ROW)}] \
            if clip["length"] > 0 else []
        self.request_redraw()

    def put_tempo(self, clip, at, name):
        """clip, beat, name -> the beat it landed on (snapped to a tick); None if cancelled or refused (the caller's
        undo step is taken back then)."""
        from window import track_tempo
        pane = track_tempo.visual(self.app)  # never lands inside a Keep-timing part
        at = pane.tick_beat(max(0.0, at), skip=pane.ed()["points"])
        got = track_tempo.put(self.app, clip, at, name) or {}
        return None if "why" in got else at

    def busy(self):
        """True while a drag in the list is going on (its keys wait)."""
        return self._move is not None or self._box is not None or self._sweep is not None

    def drop_boxes(self):
        if self.boxes:
            self.boxes = []
            self.request_redraw()

    def ticked(self, beat):
        """beat -> nearest tick, never below 0."""
        ppq = self.app.ppq
        return max(0.0, round(beat * ppq) / ppq)

    def grid_edge(self, beat, after):
        """beat, after -> the snap grid line before it (after: at or after it)."""
        snap, sigs = self.snap.get(), sigs_of(self.app.tempo)
        if snap == "off":
            return self.ticked(beat)
        if snap == "bar":
            return bar_line(sigs, beat, after=after)
        step = snap_beats(snap, self.app.beats)
        if not step:
            return self.ticked(beat)
        at = where(sigs, beat)[2]
        k = (beat - at) / step
        if after:  # a bar's last step ends at the next bar line
            return min(at + math.ceil(k - 1e-9) * step, bar_line(sigs, beat, after=True))
        return at + math.floor(k + 1e-9) * step

    def box_span(self, a, b, shift_a, shift_b):
        """a, b, shifts -> (lo, hi) beats, snapped to the grid, a grid step wide at least (Shift: a tick) (user
        2026-10-26)."""
        tick = 1 / self.app.ppq
        a = self.ticked(a if shift_a else self.snapped(a))
        if b >= a:
            hi = self.ticked(b if shift_b else self.snapped(b))
            if hi <= a + 1e-9:
                hi = a + tick if shift_b else self.grid_edge(a + tick, True)
            return a, hi
        lo = self.ticked(b if shift_b else self.snapped(b))
        if lo >= a - 1e-9:
            lo = a - tick if shift_b else self.grid_edge(a - tick, False)
        return max(0.0, lo), a

    def select_all(self):
        """Ctrl+A: a ruler band from 0 to the last note's end, over every track; track names stay as they are (user
        2026-10-26)."""
        end = self.last_end()
        self._box = None
        self.boxes = [{"t0": 0.0, "t1": end, "rows": None}] if end > 0 else []
        self.all_band = self.boxes[0] if self.boxes else None  # marks the whole band so a Domino copy takes the tempo
        self.request_redraw()

    def last_end(self):
        """-> the last note's end in beats (loaded MIDI included); 0 if no notes."""
        n, ppq = self.app.rendered, self.app.ppq
        end = int(n[:, 1].max()) / ppq if len(n) else 0.0
        lm = self.app.loaded
        if lm is not None:
            from notes.loaded_shown import shown_end  # as shown on screen (after Change visual time signature)
            end = max(end, shown_end(self.app) / lm.ppq)
        return end

    def box_rects(self):
        """-> [(x0, y0, x1, y1)] screen rects of the kept boxes and the one being dragged; ruler bands excluded (user
        2026-10-26)."""
        top, rh = self.area()[1], self.row_h
        shown = self.boxes + ([self._box["box"]] if self._box is not None and self._box["box"] is not None else [])
        m = self._box if self._box is not None and self._box["move"] and self._box["on"] else None
        if m is not None:  # while moving: show where they would land
            shown = [dict(b, t0=b["t0"] + m["dt"], t1=b["t1"] + m["dt"], rows=None if b["rows"] is None else
                          (b["rows"][0] + m["drow"], b["rows"][1] + m["drow"])) for b in self.boxes]
        out = []
        first = self.lines()[2]
        for b in shown:
            if b["rows"] is None:
                continue
            r0, r1 = b["rows"]  # open sub-rows count inside the box
            # Conductor row (-1) stays above the scrolled tracks
            y0 = self.conductor_y() if r0 < 0 else max(top, top + first[r0] * rh - self.top)
            y1 = top if r1 < 0 else max(top, top + first[r1 + 1] * rh - self.top)
            if y1 > y0:  # scrolled out of view: skip
                out.append((self.t2x(b["t0"]), y0, self.t2x(b["t1"]), y1))
        return out

    def draw_boxes(self, w, h):
        """draws the boxes: tiled see-through fill and outline (user 2026-10-26)."""
        rects = self.box_rects()
        if not rects:
            return
        left, top = self.area()
        top = self.conductor_y()  # fill starts at the Conductor row's top, so a Conductor box is filled too
        # (box_rects).
        tile = FILL_TILE
        for x0, y0, x1, y1 in rects:
            a, b = max(round(x0), left), min(round(x1), w)
            c, d = max(round(y0), top), min(round(y1), h)
            for y in range(c, d, tile):
                for x in range(a, b, tile):
                    self.create_image(x, y, image=self.fill_picture(min(tile, b - x), min(tile, d - y)), anchor="nw")
        outline_boxes(self, rects, left, top, self.scale)

    def fill_picture(self, w, h):
        got = self._fills.get((w, h))
        if got is None:
            rgba = np.empty((h, w, 4), np.uint8)
            rgba[..., :3] = hex_rgb(look.TRACK_BOX_FILL)
            rgba[..., 3] = look.TRACK_BOX_ALPHA
            got = self._fills[(w, h)] = see_through(self, rgba)
            while len(self._fills) > 16:
                self._fills.popitem(last=False)
        else:
            self._fills.move_to_end((w, h))
        return got

    def bands_x(self):
        """-> [(x0, x1)] of the ruler bands on screen."""
        shown = self.boxes + ([self._box["box"]] if self._box is not None and self._box["box"] is not None else [])
        m = self._box if self._box is not None and self._box["move"] and self._box["on"] else None
        dt = m["dt"] if m is not None else 0.0
        return [(self.t2x(b["t0"] + dt), self.t2x(b["t1"] + dt)) for b in shown if b["rows"] is None]

    def step_track(self, way):
        """way (1 down, -1 up) -> moves the highlight to the next or previous track or sub-row; the status line names it
        (user 2026-10-24)."""
        rows = self.tracks()
        if not len(rows):
            return
        # open folder's Ch rows count as steps; a shut folder counts as one (user 2026-10-28).
        line_row, line_ch = self.lines()[:2]
        steps = [(None, None)] + [(int(rows[r]), None if c < 0 else int(c)) for r, c in zip(line_row.tolist(),
                                                                                           line_ch.tolist())]
        now = (self.current, self.current_ch)
        at = steps.index(now) if now in steps else (steps.index((self.current, None))
                                                    if (self.current, None) in steps else 0)
        k = min(max(at + way, 0), len(steps) - 1)
        self.set_conductor(False)
        if steps[k] != now:
            self.current, self.selected = steps[k][0], set()
            self.current_ch = steps[k][1]
            self.shown_changed()
        if k == 0:
            return self.app.status.config(text=tr("tracks.all"))
        s, c = steps[k]
        name = self.name_of(self.row_of_id(s))
        if c is not None:
            return self.app.status.config(text=tr("tracks.mark_ch", name=name, ch=c + 1))
        ch = self.channel_of(s)
        self.app.status.config(text=tr("tracks.stepped", name=name, ch=ch) if ch else name)

    def show_all(self):
        """Highlights the All tracks row (current = None)."""
        self.selected = set()
        self.set_conductor(False)
        if self.current is not None:
            self.current = None
            self.shown_changed()
        else:
            self.request_redraw()

    def set_conductor(self, on):
        """Highlights the Conductor row (on) or not; off gives the tracks their highlight and the keys back, or a
        track's Ctrl+V pastes tempo."""
        app = self.app
        if not on and getattr(app, "key_pane", None) is getattr(app, "tempo_pane", None) is not None:
            app.key_pane = None
        if not on and getattr(app, "tempo_by_row", False) and app.show_tempo.get():  # the tempo pane opened from the
        # Conductor row's Tab
            app.show_tempo.set(False)  # closes it again when leaving the row (user 2026-12-05)
            app.toggle_tempo()
        if self.conductor_on != on:
            self.conductor_on = on
            self.request_redraw()

    def picked_tracks(self):
        """-> the selected tracks in list order (user 2026-10-28). Ch rows picked: the highlighted track is left out, so
        a lit Ch never takes its whole folder along."""
        if self.current_ch is not None:
            return [int(s) for s in self.tracks() if int(s) in self.selected]
        group = self.selected | ({self.current} if self.current is not None else set())
        return [int(s) for s in self.tracks() if int(s) in group]

    def on_drag(self, e):
        """event -> a speaker drag mutes / unmutes each track crossed; a name drag moves tracks, a box drag moves the
        box."""
        if self._move is not None:
            return self.move_drag(e.y)
        if self._box is not None:
            return self.box_drag(e)
        if self._sweep is None:
            return
        on, last = self._sweep
        row = self.row_at(min(max(e.y, self.area()[1]), self.winfo_height() - 1))
        if row is None or row < 0:
            row = len(self.tracks()) - 1 if e.y >= self.area()[1] else 0
        a, b = sorted((last, row))
        slots = {int(s) for s in self.tracks()[a:b + 1]}
        # a folder's speaker also mutes its channels
        new = {m for m in self.muted if not (isinstance(m, tuple) and m[0] in slots)}
        new = new | slots if on else new - slots
        self._sweep = (on, row)
        if new != self.muted:
            self.muted = new
            self.request_redraw()
            self.app.play_changed()

    def on_release(self, e):
        self._sweep = None
        if self._box is not None:
            return self.box_release()
        m = self._move
        if m is None:
            return
        self.end_move()
        if m["on"]:
            if m["into"] is not None:
                self.drop_into(m)
            elif m["gap"] is not None:
                if m["ch"] is not None and self.loaded_drag(m):  # a part row dragged whole moves like a track
                    self.parts_out(self.loaded_drag(m), m["gap"])
                elif m["ch"] is not None:
                    self.channels_out(self.drag_parts(m), m["gap"])
                else:
                    self.move_tracks(m["gap"])
        elif m["keep"]:  # a click on a selected track (no drag) keeps only that one
            self.current, self.selected, self.anchor = m["s"], set(), (m["s"], m["s"])
            self.current_ch = m["ch"]  # same for a sub-row: only that channel
            self.shown_changed()

    def on_escape(self, e):
        """Esc: end a drag or box drag; else drop kept Select boxes; else show the All tracks row (user 2026-10-23: the
        Conductor click alone was hidden)."""
        if self._move is not None and self._move["on"] and e.state & 0x100:  # a missed release: end the drag
            return self.end_move()
        self.end_move()
        if self._box is not None and e.state & 0x100:
            self._box = None
            return self.request_redraw()
        self._box = None
        if self.boxes:  # kept Select boxes go first
            return self.drop_boxes()
        self.show_all()

    def moving(self):
        """Tracks a name drag moves: the picked ones; a loaded MIDI's only when one is loaded."""
        loaded = self.app.loaded is not None
        return [s for s in self.picked_tracks() if s >= 0 or loaded]

    def move_drag(self, y):
        """Tracks dragged by a name: a line shows the drop place; past the list's edge it scrolls."""
        m = self._move
        if not m["on"]:
            if abs(y - m["y"]) < MOVE_PX * self.scale:
                return
            if m["ch"] is None and not self.moving():
                self._move = None
                return
            m["on"] = True
            self.tip.hide()
        m["last"] = y
        top, h = self.area()[1], self.winfo_height()
        self.drop_spot(m, y - top + self.top)
        if (y < top or y > h) and m["job"] is None:
            m["job"] = self.after(EDGE_MS, self.move_edge)
        self.request_redraw()

    def drag_parts(self, m):
        """[(track id, [channels])] top down that m drags: picked sub-rows, else each track's own channels; an empty
        track comes in as an empty "Ch n" row (user 2026-10-28)."""
        chans = self.row_chans()
        if m["ch"] is not None:
            group = self.picked_chans()
            pairs = group if (m["s"], m["ch"]) in group and len(group) > 1 else {(m["s"], m["ch"])}
            out = {}
            for s, c in sorted((p for p in pairs if p[0] >= HAND and self.line_of(*p) is not None),
                               key=lambda p: self.line_of(*p)):
                out.setdefault(s, []).append(c)
            return list(out.items())
        group = self.moving()
        group = group if m["s"] in group else [m["s"]]
        out = []
        for s in sorted(group, key=lambda s: self.row_of_id(s) if self.row_of_id(s) is not None else 0):
            row = self.row_of_id(s)
            if row is None or s < 0:
                return []  # a loaded MIDI's track in the group: nothing moves
            own = self.own_track(s)
            got = list(chans[row]) or ([own["ch"]] if own is not None else
                                       [slot_track_channel(s, self.app.picture_use10)[1]] if s < HAND else [])
            out.append((s, got))
        return out

    def can_take(self, m, row):
        """Can m's drag go INTO the track in row? Own channels go into any other track; an empty one only into a track
        of yours or Spiderweb's (not a loaded one)."""
        if not 0 <= row < len(self._all):
            return False
        dst = int(self._all[row])
        got = self.loaded_drag(m)
        if got:  # a loaded track's channels: only among its own rows
            n = got[0][1]
            return dst < 0 and self.file_part(dst)[0] == n and not (m["ch"] is None and dst == m["s"])                 and (any(s != dst for s, _, _ in got) or self.mixed(row))  # within
            # its own folder: a new order
        parts = self.drag_parts(m)
        if not parts:
            return False
        if m["ch"] is None and dst in [s for s, _ in parts]:
            return False
        chans = self.row_chans()
        return dst >= 0 or all(chans[self.row_of_id(s)] for s, _ in parts)

    def drop_spot(self, m, ly):
        """Where a drag at pixel ly lands: m['gap'] = line above a row, or m['into'] = (row, place) to drop inside it.
        Open folder: between its sub-rows or the lower half of its track line = into (decision 7). Other rows: the
        middle, rested on, = into, so passing over never mixes tracks by accident (user 2026-10-28)."""
        rows, chs, first = self.lines()[:3]
        li = int(ly // self.row_h)
        f = ly / self.row_h - li
        m["into"], mid = None, None
        m["gap"] = min(max(self.gap_at(ly), 0), len(self.tracks()))
        if 0 <= li < len(rows) and self.can_take(m, int(rows[li])):
            row, c = int(rows[li]), int(chs[li])
            folder = first[row + 1] - first[row] > 1  # open folder: its sub-rows are listed
            if c >= 0:  # between sub-rows: a line there, not under the folder
                m["into"], m["gap"] = (row, li - int(first[row]) - 1 + (f >= 0.5)), None
            elif folder and f >= 0.5:
                m["into"], m["gap"] = (row, 0), None
            elif not folder and 0.25 <= f <= 0.75:
                mid = row
                m["gap"] = row + (f >= 0.5)
        if mid is None or m["mid"] is None or m["mid"][0] != mid:
            if m["mid"] is not None:
                self.after_cancel(m["mid"][1])
            m["mid"] = None if mid is None else [mid, self.after(HOVER_MS, self.light_row), False]
        elif m["mid"][2]:
            m["into"], m["gap"] = (mid, None), None

    def light_row(self):
        """Row rested on while dragging long enough: it lights up and the drop goes into it."""
        m = self._move
        if m is None or m["mid"] is None:
            return
        m["mid"][2] = True
        m["into"], m["gap"] = (m["mid"][0], None), None
        self.request_redraw()

    def drop_into(self, m, parts=None, step=None):
        """Put m's (or given) channels into the track at m['into']: one undo step, one same-channel question."""
        from window.track_channels import (ask_clash, entry_of, forget_channels, free_channels, move_channels,
                                           set_order, tidy_tracks)
        app = self.app
        row, pos = m["into"]
        dst = int(self._all[row])
        if parts is None and self.loaded_drag(m):
            got = self.loaded_drag(m)
            if all(s == dst for s, _, _ in got):  # same folder: only the order changes
                return self.reorder_loaded(dst, [c for _, _, cs in got for c in cs], pos)
            return self.parts_into(got, dst)
        parts = self.drag_parts(m) if parts is None else parts  # parts given by Join
        now = list(self.row_chans()[row])
        whole = m["ch"] is None
        if not parts:
            return
        if all(s == dst for s, _ in parts):  # same folder: only reorder
            return self.reorder(dst, [c for _, cs in parts for c in cs], pos, now)
        # a loaded track's part, or a track with parts: the file's track takes them; the clash check counts the whole
        # track's channels
        target, every = dst, set(now)
        if dst < 0 and self.file_part(dst)[1] is not None:
            n = self.file_part(dst)[0]
            dst = -1 - n
            every = {c for r, x in enumerate(self.row_chans()) if int(self._all[r]) < 0
                     and self.file_part(int(self._all[r]))[0] == n for c in x}
        seq = [(s, c) for s, cs in parts for c in cs]
        held, clash = set(every), []
        for s, c in seq:  # channels from other tracks that are already here clash
            if s != dst:
                if c in held:
                    clash.append((s, c))
                held.add(c)
        was = {s: self.mute_state(s) == 2 for s, _ in parts}
        autos, owners = [], []
        if any(0 <= s < HAND for s, _ in parts) or 0 <= dst < HAND:
            got = self.snapshot()
            if got is None:
                return
            autos, owners = got
        to = {}
        if clash:  # clashing channels: ask Merge, Move or Cancel
            mine = {entry_of(s) for s, _ in parts if s >= HAND}
            # Enter picks Merge only when calm: into your or Spiderweb's track, no CC or Hz shapes moving
            calm = dst >= 0 and not any("cc" in sh or "hz" in sh for sh in app.shapes if mine & set(into_ids(sh)))
            free = free_channels(app, held, len(clash))
            got = ask_clash(app, self.name_of(row), sorted({c for _, c in clash}), free, calm, need=len(clash))
            if got == "cancel":
                return
            if got == "move":
                to = dict(zip(clash, free))
        app.roll.end_typing()
        app.push_undo(name=step or tr("tracks.into_step"))
        app.own_tracks = self.named()  # auto tracks keep the names shown
        if not autos and whole:  # whole tracks leaving: keep the places of the rows after them
            self.keep_places(min(self.row_of_id(s) for s, _ in parts))
        if autos:
            rows = full_plan(app.file_rows(), self._slots, app.own_tracks, self._filled)
            taken = self.take_named(autos, owners, rows)[0]
            mine_now = lambda s: HAND + taken[s] if s in taken else s  # noqa: E731
            parts = [(mine_now(s), cs) for s, cs in parts]
            to = {(mine_now(s), c): n for (s, c), n in to.items()}
            was = {mine_now(s): w for s, w in was.items()}
            seq = [(mine_now(s), c) for s, c in seq]
            dst, target = mine_now(dst), mine_now(target)  # the auto track's new id once made yours
        if target in self.muted:  # a muted track keeps its mute; incoming channels keep theirs
            self.muted = (self.muted - {target}) | {(target, c) for c in now}
        srcs = [s for s, _ in parts]
        # a touched tinted track becomes yours
        app.own_tracks = [{k: v for k, v in t.items() if k != "auto"} if HAND + t["id"] in srcs + [dst] else t
                          for t in app.own_tracks]
        for s, cs in parts:
            if s != dst:
                move_channels(app, s, set(cs), dst, {c: n for (x, c), n in to.items() if x == s})
                forget_channels(app, s, cs)
        # in drop order; a Moved clash takes a new number, a Merged one stays its sub-row
        arrived = []
        for s, c in seq:
            n = to.get((s, c), c)
            if (s == dst or (s, c) in to or c not in every) and n not in arrived:
                arrived.append(n)
        set_order(app, dst, arrived, pos, now)
        if target != dst and key_part(-1 - target) >= 0 and arrived:  # a part shows the new channels
            k, j = self.file_part(target)[0], key_part(-1 - target)
            p, props = app.file_props[k], dict(app.file_props)
            props[k] = dict(p, parts=[dict(q, chs=q["chs"] + [c for c in arrived if c not in q["chs"]])
                                      if q["id"] == j else q for q in p["parts"]])
            app.file_props = props
        if whole:  # moved whole tracks are removed
            app.own_tracks = [t for t in app.own_tracks if HAND + t["id"] not in srcs or HAND + t["id"] == dst]
        tidy_tracks(app)
        # mutes move with their channels
        moved = {(target, to.get((s, c), c)) for s, c in seq if s != dst and (was.get(s) or (s, c) in self.muted)}
        self.muted = {x for x in self.muted if not (whole and x in srcs)
                      and not (isinstance(x, tuple) and (x[0], x[1]) in set(seq) and x[0] != dst)} | moved
        if whole and self.current in srcs:
            self.current = target
        if target in self.open or len(set(now) | set(arrived)) > 1:
            self.open.add(target)  # opens the target so the channels show
        self.own_changed()

    def channel_out(self, src, ch, gap):
        """Channel ch of your track src dragged out above row gap."""
        self.channels_out([(src, [ch])], gap)

    def channels_out(self, parts, gap, step=None):
        """Sub-rows of your tracks ([(track, [channels])] top down) dragged out above row gap: one new track each, side
        by side in that order (user picked); one undo step."""
        from window.track_channels import forget_channels, move_channels, tidy_tracks
        app = self.app
        seq = [(s, c) for s, cs in parts for c in cs
               if self.row_of_id(s) is not None and c in self.row_chans()[self.row_of_id(s)]]
        if not seq:
            return
        app.roll.end_typing()
        app.push_undo(name=step or tr("tracks.out_step"))
        self.keep_places(gap)  # later auto tracks would shift: make them yours first
        new, ids = add_tracks(self.named(), self._slots, self.own_row(gap - 1) if gap > 0 else -1,
                              [c for _, c in seq], app.own_next, self._filled, app.file_rows())
        app.own_next = max(ids) + 1
        app.own_tracks = new
        for (s, c), v in zip(seq, ids):
            move_channels(app, s, {c}, HAND + v)
            forget_channels(app, s, [c])
            if (s, c) in self.muted or s in self.muted:  # mute goes along
                self.muted = (self.muted - {(s, c)}) | {HAND + v}
        tidy_tracks(app)
        self.current = HAND + ids[0]
        self.own_changed(then=lambda: self.name_new(ids))  # named by place once their notes arrive

    # ------------------------------------------------------------ Split / Join (PLAN #11 D)

    def split_track(self, s):
        """Split a mixed track into one track per channel, in sub-row order; a loaded one's split keeps the file's notes
        as parts."""
        row = self.row_of_id(s)
        if row is None or not self.mixed(row):
            return
        rest = list(self.row_chans()[row][1:])
        if s < 0:
            return self.parts_out([(s, self.file_part(s)[0], rest)], row + 1, tr("tracks.split_step"))
        self.channels_out([(s, rest)], row + 1, tr("tracks.split_step"))
        self.current = s

    def join_why(self, group):
        """Why a Join into group is not possible: None when it is, else the menu label."""
        if len(group) < 2 or any(self.row_of_id(s) is None for s in group):
            return tr("tracks.join")
        top, *rest = sorted(group, key=self.row_of_id)
        loaded = [s for s in group if s < 0]
        if loaded and self.app.loaded is None:
            return tr("tracks.join")
        if top >= 0 and loaded:
            return tr("tracks.join_into_yours")
        if top < 0 and len({self.file_part(s)[0] for s in loaded}) > 1:
            return tr("tracks.join_loaded")
        return None

    def join_tracks(self, group):
        """Join the picked tracks' channels into the topmost one: one undo step, one clash question; a loaded track's
        parts join as parts."""
        if self.join_why(group) is not None:
            return
        top, *rest = sorted(group, key=self.row_of_id)
        row = self.row_of_id(top)
        if all(s < 0 for s in group):
            n = self.file_part(top)[0]
            return self.parts_into([(s, n, list(self.row_chans()[self.row_of_id(s)])) for s in rest], top,
                                   tr("tracks.join_step"))
        chans = self.row_chans()
        parts = []
        for s in rest:
            own = self.own_track(s)
            got = list(chans[self.row_of_id(s)]) or ([own["ch"]] if own is not None else
                                                     [slot_track_channel(s, self.app.picture_use10)[1]])
            parts.append((s, got))
        m = {"into": (row, None), "ch": None, "s": rest[0]}
        self.drop_into(m, parts, tr("tracks.join_step"))
        self.selected = set()

    # ------------------------------------------------------------ a loaded track's parts (PLAN #11 D)

    def loaded_drag(self, m):
        """What m drags when it is a loaded MIDI's channels: [(track list id, track number, [channels])] top down; []
        for anything else (user 2026-10-28: they keep the file's notes)."""
        if self.app.loaded is None:
            return []
        chans = self.row_chans()
        if m["ch"] is not None:
            group = self.picked_chans()
            pairs = group if (m["s"], m["ch"]) in group and len(group) > 1 else {(m["s"], m["ch"])}
            if any(s >= 0 or self.line_of(s, c) is None for s, c in pairs):
                return []
            out = {}
            for s, c in sorted(pairs, key=lambda p: self.line_of(*p)):
                out.setdefault(s, []).append(c)
            return [(s, self.file_part(s)[0], cs) for s, cs in out.items()]
        group = self.moving()
        group = group if m["s"] in group else [m["s"]]
        if not group or any(s > -1 - PART or self.row_of_id(s) is None for s in group):
            return []
        group = sorted(group, key=self.row_of_id)
        return [(s, self.file_part(s)[0], list(chans[self.row_of_id(s)])) for s in group]

    def parts_out(self, got, gap, step=None):
        """A loaded track's channels dragged out above row gap: one part row each, in that order; the file's notes stay;
        one undo step."""
        app = self.app
        props = {n: dict(p, parts=[dict(q, chs=list(q["chs"])) for q in p.get("parts", ())])
                 for n, p in app.file_props.items()}
        new, mutes = [], set()
        for s, n, cs in got:
            p = props.setdefault(n, {"name": None, "ch": None})
            parts = p.setdefault("parts", [])
            for q in parts:  # taken out of the part they were in
                q["chs"] = [c for c in q["chs"] if c not in cs]
            parts[:] = [q for q in parts if q["chs"]]
            for c in cs:
                j = max((q["id"] for q in parts), default=-1) + 1
                parts.append({"id": j, "chs": [c]})
                new.append(part_key(n, j))
                if s in self.muted or (s, c) in self.muted:  # mute goes along
                    mutes.add(-1 - part_key(n, j))
        if self.set_parts(props, new, gap, step or tr("tracks.out_step")):
            self.muted = {x for x in self.muted if not (isinstance(x, tuple) and any(
                x[0] == s and x[1] in cs for s, _, cs in got))} | mutes
            self.current = -1 - new[0]

    def parts_into(self, got, dst, step=None):
        """A loaded track's channels dropped into another row of the same track: into that part or the track's own row;
        one undo step."""
        app = self.app
        n, j = self.file_part(dst)[0], key_part(-1 - dst)
        p = app.file_props.get(n) or {}
        parts = [dict(q, chs=list(q["chs"])) for q in p.get("parts", ())]
        moving = [c for s, _, cs in got if s != dst for c in cs]
        for q in parts:
            q["chs"] = [c for c in q["chs"] if c not in moving] + (moving if q["id"] == j else [])
        props = dict(app.file_props)
        props[n] = dict(p, parts=[q for q in parts if q["chs"]])
        if not props[n]["parts"]:
            props[n].pop("parts")
            if props[n].get("name") is None and props[n].get("ch") is None and not props[n].get("order"):
                props.pop(n)  # the Ch rows' order is kept
        muted = {(s, c) for s, _, cs in got for c in cs if s in self.muted or (s, c) in self.muted}
        if dst in self.muted:  # a muted row keeps its mute; incoming channels keep theirs
            self.muted = (self.muted - {dst}) | {(dst, c) for c in self.row_chans()[self.row_of_id(dst)]}
        if self.set_parts(props, [], None, step or tr("tracks.into_step")):
            self.muted = {x for x in self.muted if not (isinstance(x, tuple) and (x[0], x[1]) in muted)} | {
                (dst, c) for _, c in muted}
            if self.current in [s for s, _, _ in got] and self.row_of_id(self.current) is None:
                self.current = dst
            if len(self.row_chans()[self.row_of_id(dst)]) > 1:
                self.open.add(dst)  # opens the row so the parts show
            self.request_redraw()

    def reorder_loaded(self, s, chans, pos):
        """A loaded folder's Ch rows reordered among themselves: order kept in the project only; one undo step; no
        change = nothing."""
        app = self.app
        now = list(self.row_chans()[self.row_of_id(s)])
        rest = [c for c in now if c not in chans]
        at = len(rest) if pos is None else sum(1 for c in now[:pos] if c not in chans)
        order = rest[:at] + list(chans) + rest[at:]
        if order == now:
            return
        n, j = self.file_part(s)[0], key_part(-1 - s)
        props = dict(app.file_props)
        p = dict(props.get(n) or {"name": None, "ch": None})
        if j >= 0:
            p["parts"] = [dict(q, chs=order + [c for c in q["chs"] if c not in order]) if q["id"] == j else q
                          for q in p.get("parts", ())]
        else:
            p["order"] = order
        props[n] = p
        self.set_parts(props, [], None, tr("tracks.order_step"))

    def set_parts(self, props, new, gap, step):
        """Set app.file_props = props as one undo step: new part rows go above row gap (None: after their track); False
        if nothing changed."""
        app = self.app
        if props == app.file_props:
            return False
        full = full_plan(app.file_rows(), self._slots, app.own_tracks, self._filled)
        ids = [r if type(r) is int else HAND + r["id"] for r in full]
        at = None if gap is None else (ids.index(int(self._all[gap])) if gap < len(self._all)
                                       and int(self._all[gap]) in ids else len(full))
        live = set(part_keys(props, len(app.loaded.tracks)))
        gone = [r for r in (self.row_of_id(-1 - k) for k in self._part_row if k not in live) if r is not None]
        first = gap if new else min(gone) if gone else None  # first row whose place changes
        app.roll.end_typing()
        app.push_undo(name=step)
        self.keep_places(first)  # rows after it shift: auto tracks there become yours when they can
        rows = full_plan(app.file_rows(), self._slots, app.own_tracks, self._filled)
        if at is not None:
            rows = rows[:at] + [-1 - k for k in new] + rows[at:]
        rows = [r for r in rows if not (type(r) is int and r <= -1 - PART and -1 - r not in live)]
        app.file_props = props
        app.file_order = clean_file_order([-1 - r for r in rows if type(r) is int and r < 0] + app.file_gone)
        app.own_tracks = from_rows(rows, self._slots, app.own_tracks, self._filled)
        self.own_changed()
        return True

    def reorder(self, s, chans, pos, now):
        """Sub-rows of your track s reordered among its own: order kept in the save only; one undo step; unchanged =
        nothing."""
        from window.track_channels import set_order
        app = self.app
        if s < HAND:
            return
        old = list(app.own_tracks)
        set_order(app, s, chans, pos, now)
        new, app.own_tracks = app.own_tracks, old
        if next((t.get("order") for t in new if HAND + t["id"] == s), None) == now:
            return
        app.roll.end_typing()
        self.set_own(new, tr("tracks.order_step"))

    def move_edge(self):
        m = self._move
        if m is None:
            return
        m["job"] = None
        y, top, h = m["last"], self.area()[1], self.winfo_height()
        way = -1 if y < top else 1 if y > h else 0
        old = self.top
        self.top += way * max(1, self.row_h // 2)
        self.clamp()
        if self.top != old:
            self.move_drag(y)

    def end_move(self):
        """End the drag of tracks (or cancel it): its line goes."""
        m, self._move = self._move, None
        if m is not None:
            if m["job"] is not None:
                self.after_cancel(m["job"])
            if m.get("mid") is not None:
                self.after_cancel(m["mid"][1])
            if m["on"]:
                self.request_redraw()

    def move_tracks(self, gap):
        """Put the dragged tracks together above row gap, in their order: one undo step; auto tracks become yours first;
        a loaded MIDI's order goes to file_order, the piano roll keeps the file's order (user 2026-10-26 B)."""
        app = self.app
        group = self.moving()
        # every track, also the tinted ones hidden from the list
        full = full_plan(app.file_rows(), self._slots, app.own_tracks, self._filled)
        ids = [r if type(r) is int else HAND + r["id"] for r in full]
        # a row waiting for its MIDI sorts first; a gap row not listed means the top
        at = (ids.index(int(self._all[gap])) if int(self._all[gap]) in ids else 0) if gap < len(self._all) \
            else len(full)
        rows = move_rows(full, {ids.index(s) for s in group if s in ids}, at)
        if [r if type(r) is int else HAND + r["id"] for r in rows] == ids:
            return
        autos, owners = [], []
        if any(0 <= s < HAND for s in group):
            got = self.snapshot()
            if got is None:
                return
            autos, owners = got
        app.roll.end_typing()
        app.push_undo(name=tr("tracks.move_step"))
        # names stick as shown before the move
        if autos:
            taken, rows = self.take_named(autos, owners, rows)
        else:  # from the first row whose place changes
            taken = self.keep_places(min([gap] + [self.row_of_id(s) for s in group if self.row_of_id(s) is not None]))
            rows = [{"id": taken[x]} if type(x) is int and x in taken else x for x in rows]
        moved = {s - HAND for s in group if s >= HAND} | set(taken.values())
        # a dragged tinted track becomes yours
        app.own_tracks = [{k: v for k, v in t.items() if k != "auto"} if t["id"] in moved else t
                          for t in from_rows(rows, self._slots, app.own_tracks, self._filled)]
        if app.loaded is not None:
            # removed tracks follow, so file_order holds every track
            app.file_order = clean_file_order([-1 - r for r in rows if type(r) is int and r < 0] + app.file_gone)
        self.own_changed()
        if taken:
            app.status.config(text=trn("tracks.made_yours", len(taken), n=len(taken)))

    def snapshot(self, quiet=False):
        """Touching an automatic track makes all of them yours: returns ([auto slots], [owner ids]), or None when one
        can't go in."""
        from window.app import can_go_in, placed_on
        app = self.app
        r = app.rendered
        # every automatic track is taken, empty ones too, with every shape on them: nothing pinned or split, only the
        # order changes (user 2026-10-26: pinned colours kept empty tracks between them)
        autos = [int(s) for s in self._slots]
        owners = set(np.unique(r[r[:, 4] < OWN0, 5]).tolist()) if len(r) else set()
        # a shape with no notes left still gets its track taken, or it would come back on one of Spiderweb's
        noted = set(np.unique(r[:, 5]).tolist()) if len(r) else set()
        chans = app.own_channels()
        owners |= {i for i, sh in enumerate(app.shapes)
                   if i not in noted and can_go_in(sh) and not placed_on(sh, chans)}
        owners |= {i for i, sh in enumerate(app.shapes) if any(v < 0 for v in placed_on(sh, chans))}  # pinned shapes
        # count too
        owners = sorted(owners)
        if any(not can_go_in(app.shapes[i]) for i in owners if i < len(app.shapes)):
            if not quiet:
                app.status.config(text=tr("tracks.cant_move"))
            return None
        return autos, owners

    def keep_places(self, first=0):
        """Before the order changes from row first on, Spiderweb's tracks there become yours if every shape on them can
        go in (an image / mask / Hz bass can't; user 2026-10-28: names stick). Else they stay Spiderweb's and nothing is
        refused. Returns {slot: new id}."""
        app = self.app
        if first is None or not any(0 <= int(s) < HAND for s in self.tracks()[max(first, 0):]):
            app.own_tracks = self.named()
            return {}
        got = self.snapshot(quiet=True)
        if got is None:
            app.own_tracks = self.named()
            return {}
        rows = full_plan(app.file_rows(), self._slots, app.own_tracks, self._filled)
        taken, rows = self.take_named(*got, rows)
        app.own_tracks = from_rows(rows, self._slots, app.own_tracks, self._filled)
        self.tracks()
        if taken:
            app.status.config(text=trn("tracks.made_yours", len(taken), n=len(taken)))
        return taken

    def take_all(self, autos, owners, rows):
        """Makes the automatic tracks yours (in the undo step already made) and moves the highlight, picks and mutes
        along. Returns ({slot: new id}, rows)."""
        app = self.app
        taken = self.take_tracks(autos, owners)
        if taken:
            app.start_track = False  # empty Track 1 is yours now: not listed twice
            rows = [{"id": taken[x]} if type(x) is int and x in taken else x for x in rows]

            def mine_now(s):
                return HAND + taken[s] if s in taken else s
            self.current = None if self.current is None else mine_now(self.current)
            self.selected = set(map(mine_now, self.selected))
            self.map_muted(mine_now)
            self.map_behind(mine_now)
            app.shapes_changed()
            app.after_notes(self.tracks)
        return taken, rows

    def take_tracks(self, autos, owners):
        """Makes the automatic tracks yours, each on its channel, and lays their shapes on them (user 2026-10-26:
        touching a track makes it yours). Returns {slot: new id}."""
        from window.app import entry_slot, placed_on
        app = self.app
        use10, r, chans = app.picture_use10, app.rendered, app.own_channels()
        own, taken = list(app.own_tracks), {}
        for s in autos:
            v = new_id(own, app.own_next)
            app.own_next = v + 1
            own.append({"id": v, "name": "", "ch": slot_track_channel(s, use10)[1], "after": -1})
            taken[s] = v
        multi = app.channel_mode.get() == "auto"
        # Sorted once: a search per shape was slow.
        by = np.argsort(r[:, 5], kind="stable")
        whose = r[by, 5]
        for i in owners:
            sh = app.shapes[i]
            if placed_on(sh, chans):  # Already laid: only its entries move to the new tracks.
                rule = sh.get("slots10") if isinstance(sh.get("slots10"), bool) else None
                for key in ("into", "into_rest"):
                    if sh.get(key) is not None:
                        sh[key] = [taken.get(entry_slot(v, chans, rule, use10), v) if v < 0 else v
                                   for v in into_ids({"into": sh[key]})]
                continue
            a, b = np.searchsorted(whose, [i, i + 1])
            mine = r[by[a:b]]
            slots = app.colour_slots(sh, mine) if len(mine) else [autos[0]]  # no notes: the first track
            # Single channel / As drawn: one track. A shape keeping its own channels, or a Domino paste (user
            # 2026-11-01), keeps every track.
            entries = [taken.get(s, -1 - s) for s in (slots if multi or pinned_slots(sh, "single") or pasted_notes(sh)
                                                      else slots[:1])]
            for key in ("cols", "into_gap", "into_rest", "slots10"):
                sh.pop(key, None)
            sh["into"] = entries
            if any(v < 0 for v in entries):  # channel rule as in fit_into
                sh["slots10"] = bool(use10) and any(slot_track_channel(-1 - v, use10)[1] == 9
                                                     for v in entries if v < 0)
        app.own_tracks = own
        return taken

    def on_right(self, e):
        """Right-click a speaker: solo that track, again: all tracks. Names: track_menu; notes: edit_menu (user
        2026-10-26: like Domino's). Nothing while a drag is held."""
        if self.busy() or getattr(e, "state", 0) & 0x100:
            return
        row = self.row_at(e.y)
        if e.x >= self.name_w and self.sx and (e.y >= self.ruler_h or self.box_at(e.x, e.y)):
            return self.edit_menu(e)
        if e.y >= self.ruler_h and (row is None or row < 0 or not self.on_speaker(e.x)):
            return self.track_menu(e, row)
        if row is None or row < 0:
            return
        slot, every = int(self.tracks()[row]), {int(s) for s in self.tracks()}
        line = self.line_at(e.y)
        c = int(self.lines()[1][line]) if line is not None else -1
        alone = every - {slot}
        if c >= 0:  # a folder's Ch row: its other channels muted too
            alone |= {(slot, x) for x in self.row_chans()[row] if x != c}
        self.muted = set() if self.muted == alone else alone
        self.tip.hide()
        self.request_redraw()
        self.app.play_changed()

    def edit_menu(self, e):
        """Right-click on the notes: edit items. Outside the boxes they're dropped first; box items grey out when none
        are left."""
        self.tip.hide()
        if self.busy():
            return
        if not self.box_at(e.x, e.y):
            self.drop_boxes()
        has = "normal" if self.boxes else "disabled"
        on_cond = self.row_at(e.y) == CONDUCTOR_ROW  # Paste on the Conductor row = the tempo
        menu = tk.Menu(self, tearoff=0)
        for item in ((tr("menu.cut"), tr("roll_menu.ctrl_x"), self.key_cut, has),
                     (tr("menu.copy"), tr("roll_menu.ctrl_c"), self.key_copy, has),
                     (tr("menu.paste"), tr("roll_menu.ctrl_v"), lambda: self.key_paste(on_cond), "normal"),
                     (tr("app.delete"), tr("roll_menu.del"), self.key_delete, has), None,
                     (tr("menu.domino_copy"), tr("menu.ctrl_shift_c"), self.app.copy_to_domino, has), None,
                     (tr("menu.select_all"), tr("menu.ctrl_a"), self.select_all, "normal")):
            if item is None:
                menu.add_separator()
            else:
                label, key, fn, state = item
                menu.add_command(label=label, accelerator=key, command=fn, state=state)
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()
            self.menu_shut = time.perf_counter()  # the click that closes a menu is ignored (on_press)

    # ------------------------------------------------------------ own tracks (added by hand: files/own_tracks.py)

    def track_menu(self, e, row):
        """Track list's right-click menu. row: the row clicked (All / Conductor row: new tracks go first; the Conductor
        row and None keep the highlight)."""
        self.tip.hide()
        s = int(self.tracks()[row]) if row is not None and row >= 0 else None
        line = self.line_at(e.y) if getattr(e, "y", None) is not None and s is not None else None
        if line is not None and int(self.lines()[1][line]) >= 0:
            return self.ch_menu(e, row, int(self.lines()[1][line]))
        # On one of several picked tracks the menu works on them all; else the row is highlighted first (user
        # 2026-10-26).
        if row not in (None, CONDUCTOR_ROW) and s not in self.picked_tracks():
            self.current, self.selected = s, set()
            self.shown_changed()
            self.update_idletasks()
        group = self.picked_tracks() if s in self.picked_tracks() else [s]
        gone = [t for t in group if t is not None and self.removable(t)]
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=tr("tracks.add_track"), command=lambda: self.add_own(row, [self.next_channel(row)]))
        menu.add_command(label=tr("tracks.add_tracks"), command=lambda: self.ask_add(row))
        menu.add_separator()
        # Split: a folder alone. Join: 2+ picked.
        menu.add_command(label=tr("tracks.split"), command=lambda: self.split_track(s),
                         state="normal" if len(group) == 1 and row is not None and row >= 0 and self.mixed(row)
                         else "disabled")
        why = self.join_why([t for t in group if t is not None])
        menu.add_command(label=why or tr("tracks.join"), command=lambda: self.join_tracks(group),
                         state="disabled" if why else "normal")
        menu.add_separator()
        menu.add_command(label=tr("tracks.remove_track"), command=lambda: self.remove_tracks(gone),
                         state="normal" if gone else "disabled")
        # A folder: one channel would put all its channels' notes on the track (user 2026-10-28).
        mixed = row is not None and row >= 0 and self.mixed(row)
        menu.add_command(label=tr("tracks.properties_mixed" if mixed else "tracks.properties"),
                         command=lambda: self.ask_properties(s),
                         state="normal" if self.has_properties(s) and len(group) == 1 and not mixed else "disabled")
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()
            self.menu_shut = time.perf_counter()

    def ch_menu(self, e, row, c):
        """Right-click on a folder's Ch row (user 2026-10-28): its channel menu; Properties greyed, a channel isn't a
        track."""
        pair = (int(self.tracks()[row]), c)
        if pair not in self.picked_chans():
            self.current, self.selected = pair[0], set()
            self.current_ch, self._sub_anchor = c, pair
            self.shown_changed()
            self.update_idletasks()
        pairs = [p for p in self.picked_chans() if p[0] >= HAND]
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=tr("tracks.add_track"), command=lambda: self.add_own(row, [self.next_channel(row)]))
        menu.add_command(label=tr("tracks.add_tracks"), command=lambda: self.ask_add(row))
        menu.add_separator()
        menu.add_command(label=trn("tracks.remove_chans", max(len(pairs), 1), n=len(pairs)),  # yours only
                         command=lambda: self.remove_chans(pairs), state="normal" if pairs else "disabled")
        menu.add_command(label=tr("tracks.properties"), state="disabled")
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()
            self.menu_shut = time.perf_counter()

    def remove_chans(self, pairs):
        """Remove channel(s): picked Ch rows of your tracks, with their notes (partly used shapes keep the rest as plain
        notes). The tracks stay. One undo step."""
        from window.app import colours_apart, placed_on
        from window.track_channels import forget_channels, laid_channels, tidy_tracks
        app = self.app
        want = {(s - HAND, c) for s, c in pairs if s >= HAND}
        if not want:
            return
        own, multi = app.own_channels(), app.channel_mode.get() == "auto"
        hit = {}
        for i, sh in enumerate(app.shapes):
            ids = placed_on(sh, own)
            if not ids:
                continue
            drop = [k for k, vc in enumerate(zip(ids, laid_channels(app, sh, ids, own))) if vc in want]
            if not multi and not colours_apart(sh, "single"):  # Single channel / As drawn: one track for all colours.
                drop = list(range(len(ids))) if 0 in drop else []  # a Domino paste keeps its tracks
            if drop:
                hit[i] = (ids, drop)
        gone = {i for i, (ids, drop) in hit.items() if len(drop) == len(ids)}
        part = sorted(set(hit) - gone)

        def keep_rows(rows_of):  # 5th column: each note's colour place in its list.
            return {i: rows[~np.isin(np.minimum(rows[:, 4], len(hit[i][0]) - 1), hit[i][1])]
                    for i, rows in rows_of.items()}
        app.roll.end_typing()
        plain = app.plain_copies(part, together=keep_rows) if part else {}
        for i, sh in plain.items():  # Its other colours stay, each on its track and channel.
            ids, drop = hit[i]
            old = app.shapes[i]
            laid = laid_channels(app, old, ids, own)
            kept = [k for k in range(len(ids)) if k not in drop]
            sh["into"] = [ids[k] for k in kept]
            sh["into_ch"], sh["into_home"] = [laid[k] for k in kept], [ids[k] for k in kept]
        gone |= set(part) - set(plain)
        app.push_undo(name=trn("tracks.remove_chans_step", len(want), n=len(want)))
        app.put_plain(plain)
        for i in sorted(gone, reverse=True):
            del app.shapes[i]
        rest = [i - sum(j < i for j in gone) for i in sorted(app.sels - gone)]
        app.select_many(rest, max(rest, default=None))
        for s, c in pairs:
            forget_channels(app, s, [c])
        tidy_tracks(app)
        self.current_ch, self.sel_ch = None, set()
        self.own_changed()
        if gone or plain:
            said = ([trn("tracks.removed_ch_shapes", len(gone), n=len(gone))] if gone else []) + (
                [trn("tracks.removed_ch_plain", len(plain), n=len(plain))] if plain else [])
            app.status.config(text=" ".join(said))

    def own_row(self, row):
        """Track list row as add_tracks' row: -1 = before them all, None = after them all."""
        if row is None:
            return None
        if row < 0:
            return -1
        own = self.app.own_tracks
        if len(self._hand) == len(own) and not self.app.waiting_rows():
            return row
        # The list leaves out tinted tracks: count the row among all of them.
        s = int(self._all[row])
        full = [r if type(r) is int else HAND + r["id"]
                for r in full_plan(self.app.file_rows(), self._slots, own, self._filled)]
        return full.index(s) if s in full else -1

    def row_channel(self, row):
        """Channel (0-15) of the track in row; None if it has none."""
        if row is None or row < 0 or row >= len(self.tracks()):
            return None
        s = int(self.tracks()[row])
        if s < 0:
            return self.part_channel(s)
        if s >= HAND:
            return self._hand[s]["ch"]
        return slot_track_channel(s, self.app.picture_use10)[1]

    def next_channel(self, row=None):
        """Add Track's channel: the least used, lowest first (user 2026-10-26: port A first, not B). Channel 10 only if
        "Use channel 10" is on."""
        counts = [0] * 16
        for r in range(len(self.tracks())):
            ch = self.row_channel(r)
            if ch is not None:
                counts[ch] += 1
        chs = [c for c in range(16) if c != 9 or self.app.picture_use10]
        return min(chs, key=lambda c: (counts[c], c))

    def set_own(self, new, name):
        """Replaces the own tracks with new, in one undo step named name."""
        app = self.app
        app.push_undo(name=name)
        app.own_tracks = new
        self.own_changed()

    def own_changed(self, then=None):
        """Refreshes after the own tracks changed: notes first (old ones may belong to deleted shapes), then the list,
        then() last."""
        self.app.shapes_changed()

        def listed():
            self.tracks()
            self.shown_changed()
            if then is not None:
                then()
        self.app.after_notes(listed)

    def named(self, own=None, ids=None):
        """Own tracks, unnamed ones named "Track n" by place (ids limits it). Call before anything moves tracks: names
        stick (user 2026-10-28)."""
        own = self.app.own_tracks if own is None else own
        rows = {int(s): k for k, s in enumerate(self.tracks())}
        return [dict(t, name=clean_name(tr("tracks.name", n=rows[HAND + t["id"]] + 1)))
                if not t["name"] and HAND + t["id"] in rows and (ids is None or t["id"] in ids) else t for t in own]

    def take_named(self, autos, owners, rows):
        """take_all, with unnamed tracks named by place first; taken automatic tracks keep the place they had, read
        before taking (user 2026-10-28)."""
        app = self.app
        app.own_tracks = self.named()
        was = {int(s): k for k, s in enumerate(self.tracks())}
        taken, rows = self.take_all(autos, owners, rows)
        names = {v: clean_name(tr("tracks.name", n=was[s] + 1)) for s, v in taken.items() if s in was}
        app.own_tracks = [dict(t, name=names[t["id"]]) if t["id"] in names and not t["name"] else t
                          for t in app.own_tracks]
        return taken, rows

    def name_new(self, ids):
        """Names the new tracks ids by place, in the undo step that made them."""
        got = self.named(ids=set(ids))
        if got != self.app.own_tracks:
            self.app.own_tracks = got
            self.tracks()
            self.request_redraw()

    def add_own(self, row, chs, port=0):
        """One track per channel in chs, after row (own_row); the first one is highlighted."""
        app = self.app
        app.push_undo(name=tr("tracks.add_step" if len(chs) == 1 else "tracks.add_many_step"))
        # Spiderweb's tracks after it are made yours first, when they can be.
        self.keep_places(None if row is None else max(row, -1) + 1)
        new, ids = add_tracks(self.named(), self._slots, self.own_row(row), chs, app.own_next, self._filled,
                              app.file_rows(), port)
        app.own_next = max(ids) + 1
        app.own_tracks = new
        def shown():
            self.name_new(ids)
            self.current = HAND + ids[0]
            self.shown_changed()
            at = self.row_of_id(self.current)
            if at is not None:
                y = self.row_y(at)
                h = self.winfo_height() - self.area()[1]
                if y < self.top or y + self.row_h > self.top + h:
                    self.top = y - h // 2
                    self.clamp()
                    self.request_redraw()
        self.own_changed(then=shown)

    def ask_add(self, row):
        """row: the track it goes after; the channels come from its window."""
        got = AddTracksBox(self, self.app.picture_use10).run()
        if got:
            self.add_own(row, *got)

    def has_properties(self, s):
        """True if Properties works on track s: yours, Spiderweb's, or a whole loaded MIDI track (not a part)."""
        if s is None:
            return False
        if s >= 0:
            return True
        lm, n = self.app.loaded, -1 - s
        if self.file_part(s)[1] is not None:  # Parts keep their channels: no Properties.
            return False
        return lm is not None and n < len(lm.mf.tracks) and lm.mf.tracks[n].whole

    def ask_properties(self, s):
        """Properties window for track s. A loaded MIDI's values go to app.file_props; Spiderweb's track is made yours
        first."""
        if not self.has_properties(s):
            return
        own = self.own_track(s)
        if own is not None:
            got = PropertiesBox(self, own["name"], own["ch"], own.get("port", 0)).run()
            if got is not None:
                self.set_properties(s, *got)
            return
        if s < 0:
            now = self.app.file_tracks().get(-1 - s, {"name": "", "ch": 0})
            got = PropertiesBox(self, now["name"], now["ch"], now.get("port", 0)).run()
            if got is not None:
                self.set_file_props(-1 - s, *got)
            return
        ch = slot_track_channel(s, self.app.picture_use10)[1]
        got = PropertiesBox(self, "", ch).run()
        if got is not None and got != ("", ch, 0):
            self.set_auto_properties(s, *got)

    def set_file_props(self, n, name, ch, port=None):
        """Track n of the loaded MIDI: name / channel / port kept only where they differ from the file's. One undo
        step."""
        t = self.app.loaded.tracks[n]
        # Several channels in its notes: OK puts them all on the chosen one.
        alone = np.count_nonzero(t.chn) <= 1
        had = self.app.file_props.get(n) or {}
        mine = {"name": None if name == (t.name or "") else name,
                "ch": None if alone and ch == (t.channel if t.channel is not None else 0) else ch}
        if port is not None and port != file_port(t):
            mine["port"] = port
        new = dict(self.app.file_props)
        extra = {k: v for k, v in had.items() if k in ("parts", "order")}  # Parts and order are kept.
        if mine["name"] is None and mine["ch"] is None and "port" not in mine and not extra:
            new.pop(n, None)
        else:
            new[n] = {**mine, **extra}
        if new == self.app.file_props:
            return
        self.app.roll.end_typing()
        self.app.push_undo(name=tr("tracks.properties_step"))
        self.app.file_props = new
        self.own_changed()

    def set_auto_properties(self, s, name, ch, port=0):
        """Spiderweb's track s gets name, channel, port. All automatic tracks are made yours first. One undo step."""
        app = self.app
        got = self.snapshot()
        if got is None:
            return
        full = full_plan(app.file_rows(), self._slots, app.own_tracks, self._filled)
        app.roll.end_typing()
        app.push_undo(name=tr("tracks.properties_step"))
        taken, rows = self.take_all(*got, full)
        app.own_tracks = [with_port(dict(t, name=name, ch=ch), port) if t["id"] == taken.get(s) else t
                          for t in from_rows(rows, self._slots, app.own_tracks, self._filled)]
        self.own_changed()
        if taken:
            app.status.config(text=trn("tracks.made_yours", len(taken), n=len(taken)))

    def set_properties(self, s, name, ch, port=0):
        own = self.own_track(s)
        if own is None or (own["name"], own["ch"], own.get("port", 0)) == (name, ch, port):
            return
        # Changed by hand, it becomes yours (its auto flag goes) and stays even when unused.
        mine = {k: v for k, v in own.items() if k != "auto"}
        self.set_own([with_port(dict(mine, name=name, ch=ch), port) if t is own else t for t in self.app.own_tracks],
                     tr("tracks.properties_step"))

    def on_double(self, e):
        """Double-click on a name: Properties. Also runs on_press (Tk sends no single press for it)."""
        self.on_press(e)
        row = self.row_at(e.y)
        if row is not None and row >= 0 and e.x < self.name_w and not self.on_speaker(e.x) and e.x > FOLD_W * self.scale:
            if self.mixed(row):  # A folder has no Properties.
                return self.app.status.config(text=tr("tracks.properties_mixed_why"))
            self.ask_properties(int(self.tracks()[row]))

    def removable(self, s):
        """True if Remove Track works on s: not a loaded MIDI's conductor (tempo, time, key) or a damaged track."""
        if s >= 0:
            return True
        lm, n = self.app.loaded, -1 - s
        if lm is None:  # No MIDI loaded yet (shapes drawn into it): removable.
            return True
        if self.file_part(s)[1] is not None:  # Parts: dragged back first.
            return False
        return (n < len(lm.mf.tracks) and lm.mf.tracks[n].whole
                and n not in tempo_tracks(lm, (TEMPO, TIME_SIG, KEY_SIG)))

    def remove_tracks(self, ss):
        """Remove Track: yours via remove_own; else their notes are deleted (shapes wholly on them go). A loaded MIDI's
        track is left out of the list and export (app.file_gone). One undo step."""
        if all(self.own_track(s) is not None for s in ss):
            return self.remove_own(ss)
        from window.track_moves import box_job
        rows = sorted(r for r in map(self.row_of_id, ss) if r is not None)
        if not rows:
            return
        boxes = [{"t0": 0.0, "t1": VIEW_FAR, "rows": (r, r)} for r in rows]
        own = {self.own_track(s)["id"] for s in ss if self.own_track(s) is not None}
        files = [-1 - s for s in ss if s < 0]
        box_job(self.app, boxes, "remove", extra={"ids": list(ss), "own": own, "files": files})

    def remove_own(self, ss):
        """Removes own tracks ss with the shapes drawn into them, in one undo step. A shape with only some colours on
        them keeps the rest as plain notes (user's pick: only those notes go)."""
        from window.app import placed_on
        owns = [t for t in map(self.own_track, ss) if t is not None]
        if not owns:
            return
        app = self.app
        ids = {t["id"] for t in owns}
        if self.current in ss:
            self.current = None
        self.selected -= set(ss)
        app.roll.end_typing()  # First: the panel still needs the old shapes.
        own = app.own_channels()
        laids = [placed_on(sh, own) for sh in app.shapes]
        hit = {i: laid for i, laid in enumerate(laids) if any(v in ids for v in laid)}
        gone = {i for i, laid in hit.items() if all(v in ids for v in laid)}
        part = sorted(set(hit) - gone)

        def drop(rows_of):  # 5th column: each note's colour place.
            return {i: rows[~np.isin(np.minimum(rows[:, 4], len(hit[i]) - 1),
                                     [k for k, v in enumerate(hit[i]) if v in ids])] for i, rows in rows_of.items()}
        plain = app.plain_copies(part, together=drop) if part else {}
        for i, sh in plain.items():  # Its other colours stay on their tracks.
            sh["into"] = [v for v in hit[i] if v not in ids]
        gone |= set(part) - set(plain)
        app.push_undo(name=tr("tracks.remove_step" if len(owns) == 1 else "tracks.remove_many_step"))
        # Spiderweb's tracks after them are made yours first, when they can be.
        self.keep_places(min((r for r in map(self.row_of_id, ss) if r is not None), default=None))
        app.put_plain(plain)
        for i in sorted(gone, reverse=True):
            del app.shapes[i]
        rest = [i - sum(j < i for j in gone) for i in sorted(app.sels - gone)]
        app.select_many(rest, max(rest, default=None))
        # Names stick: later tracks keep their "Track n".
        app.own_tracks = [t for t in self.named() if t["id"] not in ids]
        self.own_changed()
        said = []
        if gone:
            said.append(trn("tracks.removed_shapes", len(gone), n=len(gone)))
        if plain:
            said.append(trn("tracks.removed_plain", len(plain), n=len(plain)))
        if said:
            app.status.config(text=" ".join(said))

    def speaker_x(self):
        return self.name_w - 13 * self.scale

    def on_speaker(self, x):
        return abs(x - self.speaker_x()) <= 9 * self.scale

    def pick_pointer(self, e):
        """Mouse pointer for event e over the track list; returns its row."""
        row = self.row_at(e.y)
        cursor = SELECT_CURSOR if row is not None and e.x >= self.name_w else "arrow"  # Select tool's pointer, as in
        # many MIDI programs.
        if self.box_at(e.x, e.y):
            # Ruler band: drag sideways; a box: moved, as in the piano roll.
            cursor = "sb_h_double_arrow" if e.y < self.ruler_h else "fleur"
        if getattr(self, "_cursor", None) != cursor:
            self._cursor = cursor
            self.config(cursor=cursor)
        return row

    def on_motion(self, e):
        row = self.pick_pointer(e)
        line = self.line_at(e.y) if row is not None and row >= 0 else None
        c = int(self.lines()[1][line]) if line is not None else -1
        if c >= 0 and e.x < self.name_w:
            slot = int(self.tracks()[row])
            if self.on_speaker(e.x):
                off = slot in self.muted or (slot, c) in self.muted
                text = tr("tracks.unmute_ch_tip" if off else "tracks.mute_ch_tip")
            else:
                text = self.sub_tip(row, c)
        elif row is not None and row >= 0 and self.on_speaker(e.x):
            slot = int(self.tracks()[row])
            state = self.mute_state(slot)
            text = tr("tracks.unmute_tip" if state == 2 else "tracks.mute_all_tip" if state == 1 else "tracks.mute_tip")
        elif row is not None and row >= 0 and self.on_fold(e.x) and self.mixed(row):
            slot = int(self.tracks()[row])
            text = (tr("tracks.unfold_tip") if slot in self.open else
                    tr("tracks.fold_tip", n=len(self.row_chans()[row])))
        elif row == CONDUCTOR_ROW and e.x >= self.name_w and self.sx:
            text = self.bpm_tip(e.x)
        else:
            text = self.row_tip(row) if row is not None and e.x < self.name_w else ""
        if text != self.tip.text:
            self.tip.hide()
            self.tip.text = text
            if not e.state & self.tip.BUTTONS:  # moving with no button down: the tip may show again here
                self.tip.used = False
            if text and not self.tip.used and not e.state & self.tip.BUTTONS:
                self.tip.schedule()

    def sub_tip(self, row, ch):
        """Tip text of a folder's sub-row (row, channel)."""
        slot, n = int(self.tracks()[row]), self.app.rendered
        count = 0
        if len(n):
            mine = self.note_rows() == row
            count += int((channels_of(n[mine, 4], self.app.picture_use10) == ch).sum())
        lm = self.app.loaded
        if slot < 0 and lm is not None and self.file_part(slot)[0] < len(lm.tracks):
            moved = lm.rechannel
            k = self.file_part(slot)[0]
            if moved is not None and k < len(moved) and moved[k] >= 0:
                count += lm.tracks[k].notes if moved[k] == ch else 0
            else:
                count += int(lm.tracks[k].chn[ch])
        text = tr("tracks.sub_tip", ch=ch + 1, name=self.name_of(row), notes=trn("n.notes", count, n=count))
        cc = self.cc_of(row, ch)
        if cc:  # CC events named by kind (user 2026-10-29)
            from notes.cc_names import kinds_text
            text += "\n" + tr("tracks.cc_line", kinds=kinds_text(cc))
        return text + "\n" + tr("tracks.new_notes_here", ch=ch + 1) if self.aimed_ch(row) == ch else text

    def cc_rows(self):
        """Returns {(row, channel): {kind: count}} of the CC events shown (Spiderweb's and the loaded MIDI's), for the
        CC marks and tips (user 2026-10-29: never silent)."""
        got, lm = self.app.shown_cc(), self.app.loaded
        self.tracks()
        key = (got, self._all, lm)
        ver = (lm.hide_ver, id(lm.rechannel)) if lm is not None else None  # a Track Properties change bumps hide_ver
        memo = getattr(self, "_cc_rows", None)
        if memo is not None and all(a is b for a, b in zip(memo[0], key)) and memo[1] == ver:
            return memo[2]
        from notes.cc_names import file_kind, kind_of
        out = {}
        if lm is not None:
            from files.midi_index import CC_KINDS
            moved = lm.rechannel
            for row in np.flatnonzero(self._all < 0).tolist():
                k, only = self.file_part(int(self._all[row]))
                if k >= len(lm.tracks):
                    continue
                to = int(moved[k]) if moved is not None and k < len(moved) and moved[k] >= 0 else None
                for i, n in lm.tracks[k].c_kinds.tolist():
                    ch = i // CC_KINDS
                    if only is not None and ch not in only:
                        continue
                    counts = out.setdefault((row, ch if to is None else to), {})
                    kind = file_kind(i % CC_KINDS)
                    counts[kind] = counts.get(kind, 0) + n
        slots = [s for s, ms in got.items() if ms]
        if slots:
            ids = track_ids(slots).tolist()
            chs = channels_of(slots, self.app.picture_use10).tolist()
            for s, lid, c in zip(slots, ids, chs):
                row = self.row_of_id(int(lid))
                if row is None:
                    continue
                counts = out.setdefault((row, int(c)), {})
                for m in got[s]:
                    k = kind_of(m[1], m[2]) if m[1] is not None else None
                    if k is not None:
                        counts[k] = counts.get(k, 0) + 1
        out = {k: v for k, v in out.items() if v}
        self._cc_rows = (key, ver, out)
        return out

    def cc_of(self, row, ch=None):
        """Returns {kind: count} of row's CC events (only channel ch if given)."""
        got = {}
        for (r, c), counts in self.cc_rows().items():
            if r == row and (ch is None or c == ch):
                for k, n in counts.items():
                    got[k] = got.get(k, 0) + n
        return got

    def cc_tip_line(self, row):
        """Tip line naming row's CC events, or [] if none."""
        cc = self.cc_of(row)
        if not cc:
            return []
        from notes.cc_names import kinds_text
        return [tr("tracks.cc_line", kinds=kinds_text(cc))]

    def draw_cc_mark(self, x, mid, font, picked):
        """Draws the "CC" mark ending at x; returns its width."""
        text = tr("cc.mark")
        self.create_text(x, mid, text=text, anchor="e", font=font,
                         fill=look.TRACK_PICK_TEXT if picked else look.CC_MARK)
        return self.measurer(font)(text)

    def aimed_ch(self, row):
        """Channel new shapes go to when row's track row is highlighted, else None (user 2026-10-29: its first
        channel)."""
        if self.current is None or self.current_ch is not None or row >= len(self._all):
            return None
        chans = self.row_chans()
        return chans[row][0] if int(self._all[row]) == self.current and len(chans[row]) > 1 else None

    def row_tip(self, row):
        """Tip text of a row: name, channel, notes, shapes."""
        if row < 0:
            return tr("tracks.all_tip" if row == ALL_ROW else "tracks.conductor_tip")
        key = (row, self._made and id(self._made[0]), len(self.app.shapes), id(self.app.own_tracks), id(self._all))
        if self._tip_memo[0] == key:  # cached per row: 60 ms a mouse move on huge tracks
            return self._tip_memo[1]
        text = self.row_tip_text(row)
        self._tip_memo = (key, text)
        return text

    def row_tip_text(self, row):
        slot = int(self.tracks()[row])
        n = self.app.rendered
        mine = n[self.note_rows() == row] if len(n) else n
        if slot < 0:  # slot < 0: a loaded MIDI's track
            lines = ["  ·  ".join(x for x in (self.name_of(row), self.channel_of(slot, long=True)) if x)]
            lm = self.app.loaded
            if lm is not None:
                k, chs = self.file_part(slot)  # a part: only its channels' notes
                t = lm.tracks[k]
                count = t.notes if chs is None else int(sum(int(t.chn[c]) for c in chs))
                lines.append(trn("tracks.notes", count, n=f"{count:,}"))
                used = int((t.chn > 0).sum()) if chs is None else len(self.row_chans()[row])
                if used > 1:
                    lines.append(trn("tracks.channels", used, n=used))
                lines.append(tr("tracks.from_file"))
                chans = self.row_chans()[row]
                if len(chans) > 1:  # a folder: where drawing / pasting goes (user 2026-10-29)
                    lines.append(tr("tracks.row_goes_to", ch=chans[0] + 1))
                lines += self.cc_tip_line(row)
            else:
                lines.append(tr("tracks.waiting_midi"))
            if len(mine):
                lines.append(trn("tracks.yours_inside", len(mine), n=f"{len(mine):,}"))
                owners = np.unique(mine[:, 5]).tolist()
                names = [self.app.shape_label(self.app.shapes[i]) for i in owners[:TIP_SHAPES]
                         if i < len(self.app.shapes)]
                lines.append(tr("tracks.shapes", names=", ".join(names)))
                if len(owners) > TIP_SHAPES:
                    lines.append(trn("tracks.more_shapes", len(owners) - TIP_SHAPES, n=len(owners) - TIP_SHAPES))
            return "\n".join(lines)
        lines = [f"{self.name_of(row)}  ·  {self.channel_of(slot, long=True)}",
                 trn("tracks.notes", len(mine), n=f"{len(mine):,}")]
        chans = self.row_chans()[row]
        if len(chans) > 1:  # a folder: where drawing / pasting goes (user 2026-10-29)
            lines.append(tr("tracks.row_goes_to", ch=chans[0] + 1))
        lines += self.cc_tip_line(row)
        if slot >= HAND:
            lines.insert(1, tr("tracks.added_tip" if self.own_track(slot).get("auto") else "tracks.own_tip"))
        if self.app.channel_mode.get() != "auto":  # other colours of laid shapes: waiting here until Multi channel
            from window.app import placed_on
            entry, chans, more = slot - HAND if slot >= HAND else -1 - slot, self.app.own_channels(), set()
            for sh in self.app.shapes:
                laid = placed_on(sh, chans)
                if laid and laid[0] == entry and not pasted_notes(sh):  # pasted Domino notes stay on their own tracks
                    more |= set(laid[1:]) - {entry}
            if more:
                lines.append(trn("tracks.waiting", len(more), n=len(more)))
        owners = np.unique(mine[:, 5]).tolist() if len(mine) else []
        names = [self.app.shape_label(self.app.shapes[i]) for i in owners[:TIP_SHAPES] if i < len(self.app.shapes)]
        if names:
            lines.append(tr("tracks.shapes", names=", ".join(names)))
        if len(owners) > TIP_SHAPES:
            lines.append(trn("tracks.more_shapes", len(owners) - TIP_SHAPES, n=len(owners) - TIP_SHAPES))
        return "\n".join(lines)

    # ------------------------------------------------------------ drawing

    def changed(self):
        """Called when notes change: redraws while shown."""
        if self.winfo_ismapped():
            self.request_redraw()
        if self.picker:
            self.picker.fill()

    def request_redraw(self):
        if self._job is None:
            self._job = self.after_idle(self.redraw)

    @stale_ok  # may run while notes are still made in the background
    def redraw(self):
        self._job = None
        w, h = self.winfo_width(), self.winfo_height()
        if w < 2 or h < 2 or not self.winfo_ismapped():
            return
        recheck_pointer(self, self.pick_pointer)  # the mouse may rest over something new
        if self.sx is None:
            self.fit()
        self.tracks()
        self.clamp()
        # layer() keeps items that come out the same (else every click remade ~300)
        self._drawn, self._moved = set(), False
        lines = self.shown_bars(w)
        with self.layer("pic"):
            self.paint(w, h)
        with self.layer("ruler"):
            self.draw_ruler(w, lines)
        with self.layer("allrow"):
            self.draw_all(w)
        with self.layer("cond"):
            self.draw_conductor(w)
        with self.layer("boxes"):  # boxes also over the Conductor row (user 2026-11-05: never above it)
            self.draw_boxes(w, h)
        self.draw_names(h)
        m = self._move
        thick = max(2, round(2 * self.scale))
        with self.layer("move"):
            if m is not None and m["on"] and m["gap"] is not None:  # drop line: where dragged tracks land
                y = self.area()[1] + self.row_y(m["gap"]) - self.top
                self.create_line(0, y, w, y, fill=look.TRACK_TEXT, width=thick)
            elif m is not None and m["on"] and m["into"] is not None:  # dragging INTO a track
                row, pos = m["into"]
                y = self.area()[1] + self.row_y(row) - self.top
                if pos is None:  # pos None: the whole row is outlined
                    self.create_rectangle(thick // 2, y + thick // 2, w - thick // 2, y + self.row_h - thick // 2,
                                          outline=look.TRACK_TEXT, width=thick)
                else:  # between a folder's channel rows: short and indented
                    y += (pos + 1) * self.row_h - round(INTO_UP * self.scale)
                    self.create_line(round(INDENT * 2 * self.scale), y, w, y, fill=look.TRACK_TEXT, width=thick)
        for name in [n for n in self._layers if n not in self._drawn]:  # rows scrolled out of view: their layers go
            self.delete(name)
            del self._layers[name]
        if self._moved:  # redrawn parts go back in drawing order
            for tag in LAYER_ORDER:
                self.tag_raise(tag)
            self._grey_key = self._line_key = None  # grey and play line back on top
        self.draw_playhead()
        for bar in self.bars:
            bar.refresh()

    def _create(self, kind, args, kw):
        if self._rec is None:
            return super()._create(kind, args, kw)
        self._rec.append((kind, args, kw))
        return 0

    @contextlib.contextmanager
    def layer(self, name, group=None, dy=0):
        """One redraw part: items are recorded; unchanged ones stay, others are replaced."""
        self._rec = rec = []
        try:
            yield
        finally:
            self._rec = None
        self._drawn.add(name)
        if self._layers.get(name) == rec:
            return
        self.delete(name)
        tags = (name, group or name)
        for kind, args, kw in rec:
            super()._create(kind, args, dict(kw, tags=tags))
        if dy:
            self.move(name, 0, dy)
        self._layers[name] = rec
        self._moved = True

    def measurer(self, font):
        """Returns measure(text) for font; each text measured once."""
        got = self._fonts.get(font)
        if got is None:
            f, widths = tkfont.Font(font=font), {}

            def measure(text):
                w = widths.get(text)
                if w is None:
                    w = widths[text] = f.measure(text)
                return w
            got = self._fonts[font] = (f, measure)
        return got[1]

    def shown_bars(self, w):
        """Returns [(x, bar number from 0)] of the shown bar lines (zoomed out: every 2nd, 4th... bar)."""
        sigs = sigs_of(self.app.tempo)
        lo, hi = max(0.0, self.x2t(self.name_w)), self.x2t(w)
        return [(self.t2x(b), n) for b, n in bar_lines(sigs, lo, hi, COLUMN * self.scale / self.sx)]

    def bar_pixels(self, sigs, cx, cw):
        """Bar lines' pixel columns in cw pixels from cx; a line just outside may round onto the first or last one."""
        got = bar_lines(sigs, (cx - 1) / self.sx, (cx + cw + 1) / self.sx, COLUMN * self.scale / self.sx)
        xs = np.array([round(b * self.sx) - cx for b, _ in got], np.int64)
        return xs[(xs >= 0) & (xs < cw)]

    def left_px(self):
        """View's left edge in whole pixels from the song's start."""
        return int(round(self.view_t * self.sx))

    def paint(self, w, h):
        """Paints rows and notes in SQUARE-sized squares, kept while unchanged (user 2026-10-28: only the squares coming
        into view are painted)."""
        x0, y0 = self.area()
        aw, ah = w - x0, h - y0
        if aw < 1 or ah < 1:
            return
        ox, top = self.left_px(), max(0, self.top)
        # highlight / picks not in key: remark() recolours them (user 2026-10-31: clicks no longer repaint every note)
        # mutes not in key either: mute_squares() handles them
        key = (self.sx, self.row_h, id(self._made[0]) if self._made else None, id(self._all),
               frozenset(self.open), json.dumps(sigs_of(self.app.tempo)),
               self.app.ppq, self.app.keys,
               # hide_ver: hidden / shown loaded notes repaint at once
               self.app.loaded.hide_ver if self.app.loaded is not None else None)
        (xs, xw), (ys, yw) = squares(ox, aw), squares(top, ah)
        marks = self.marked_lines()
        st = self._sheet
        if st is not None and st["key"] == key:
            if st.get("muted") != self.muted:
                self.mute_squares(st, st.get("muted") or set())
            if st["marks"] != marks:
                self.remark(st, marks)
        fresh = st is None or st["key"] != key
        self.read_rows(ox, top, aw, ah, fresh or st.get("rough")
                       or any((i, j) not in st["tiles"] for j in ys for i in xs))
        # only the shown squares now; the ring around them after scrolling rests
        got = self.tiled("_sheet", key, xs, ys, SQUARE, self.sheet_with_bg)
        self._sheet["marks"] = marks
        self._sheet["muted"] = set(self.muted)
        for j in ys:
            for i in xs:
                self.create_image(x0 + i * SQUARE - ox, y0 + j * SQUARE - self.top, image=got[(i, j)].photo,
                                  anchor="nw")
        if self._ahead is not None:
            self.after_cancel(self._ahead)
            self._ahead = None
        ring = [(xw, (j,)) for j in yw if j not in ys] + [((i,), ys) for i in xw if i not in xs]
        if any(p not in got for cols, rows in ring for p in ((i, j) for j in rows for i in cols)):
            shown = [(i, j) for j in ys for i in xs]
            self._ahead = self.after(AHEAD_MS, lambda: self.paint_ahead(key, ring, shown))

    @stale_ok
    def paint_ahead(self, key, ring, shown):
        """Paints the ring of squares around the view, if nothing changed since."""
        self._ahead = None
        if self._sheet is None or self._sheet["key"] != key or not ring:
            return
        if self._row_job is None:  # else its rows are still being read: painted once, exactly
            (cols, rows), ring = ring[0], ring[1:]
            self.tiled("_sheet", key, cols, rows, SQUARE, self.sheet_with_bg, held=shown)
        if ring:  # a side at a time, so a scroll starting now isn't held up
            self._ahead = self.after(1 if self._row_job is None else AHEAD_MS,
                                     lambda: self.paint_ahead(key, ring, shown))

    def tiled(self, name, key, xs, ys, th, paint, held=()):
        """Returns {(column, row): Photo} of all kept squares; xs x ys painted if missing; held ones are never
        dropped."""
        st = getattr(self, name)
        if st is None or st["key"] != key:
            st = {"key": key, "tiles": OrderedDict(), "pix": {}, "marks": None}
            setattr(self, name, st)
        kept, pix = st["tiles"], st["pix"]
        want = [(i, j) for j in ys for i in xs]
        miss = [p for p in want if p not in kept]
        if miss:
            i0, i1 = min(p[0] for p in miss), max(p[0] for p in miss)
            j0, j1 = min(p[1] for p in miss), max(p[1] for p in miss)
            began = time.perf_counter()
            img = paint(i0 * SQUARE, j0 * th, (i1 - i0 + 1) * SQUARE, (j1 - j0 + 1) * th)
            img, bg = img if isinstance(img, tuple) else (img, None)
            for i, j in miss:
                cut = (slice((j - j0) * th, (j - j0 + 1) * th), slice((i - i0) * SQUARE, (i - i0 + 1) * SQUARE))
                part = np.ascontiguousarray(img[cut])
                photo = Photo(self, SQUARE, th)
                photo.put(part)
                kept[(i, j)] = photo
                if bg is not None:
                    pix[(i, j)] = (part, bg[cut].copy())
            if name == "_sheet":
                self._paint_took = time.perf_counter() - began
        held = [p for p in held if p in kept]
        for p in held + want:
            kept.move_to_end(p)
        while len(kept) > max(SQUARES_KEPT, 2 * (len(want) + len(held))):
            pix.pop(kept.popitem(last=False)[0], None)
        return kept

    def marked_lines(self):
        """Returns {line: kind} of rows painted apart: picked 4, highlighted 2."""
        out = {}
        for s in self.selected:
            got = self.line_of(s)
            if got is not None:
                out[got] = 4
        for s, c in self.sel_ch:  # folder sub-rows picked too
            got = self.line_of(s, c)
            if got is not None:
                out[got] = 4
        at = (self.line_of(self.current, self.current_ch) if self.current is not None and not self.conductor_on
              else None)  # no track row highlighted while Conductor is
        if at is not None:
            out[at] = 2
        return out

    @staticmethod
    def row_colours():
        """Colours by row kind: plain, alternate, highlighted, past the rows, picked."""
        return np.array([hex_rgb(look.TRACK_ROW), hex_rgb(look.TRACK_ROW_ALT), hex_rgb(look.TRACK_PICKED),
                         hex_rgb(look.TRACK_EMPTY), hex_rgb(look.TRACK_SELECTED)], np.uint8)

    def mute_squares(self, st, old):
        """Forgets the kept squares of lines whose mutes changed."""
        def of(m, s):
            return {x for x in m if x == s or (isinstance(x, tuple) and x[0] == s)}
        changed = {x if not isinstance(x, tuple) else x[0] for x in old ^ self.muted}
        changed = {s for s in changed if of(old, s) != of(self.muted, s)}
        rows = self.lines()[0]
        slots = self._all
        lines = [line for line in range(len(rows)) if int(slots[int(rows[line])]) in changed]
        self.forget_squares(st, lines)

    def forget_squares(self, st, lines):
        """Drops the kept squares holding any of lines."""
        rh, js = self.row_h, set()
        for line in lines:
            js |= set(range(line * rh // SQUARE, ((line + 1) * rh - 1) // SQUARE + 1))
        for p in [p for p in st["tiles"] if p[1] in js]:
            del st["tiles"][p]
            st.get("pix", {}).pop(p, None)

    def remark(self, st, marks):
        """Recolours only the backgrounds of squares on rows whose highlight / pick changed."""
        old = st["marks"] or {}
        changed = {line for line in set(old) | set(marks) if old.get(line) != marks.get(line)}
        rh, base, count = self.row_h, self.row_colours(), len(self.lines()[0])
        for (i, j), photo in st["tiles"].items():
            got = st["pix"].get((i, j))
            if got is None:
                continue
            img, bg = got
            y0 = j * SQUARE
            hit = [line for line in range(y0 // rh, (y0 + SQUARE - 1) // rh + 1) if line in changed]
            for line in hit:
                a, b = max(line * rh - y0, 0), min((line + 1) * rh - y0, SQUARE)
                kind = marks.get(line, line % 2 if line < count else 3)
                img[a:b][bg[a:b]] = base[kind]
            if hit:
                photo.put(img)
        st["marks"] = marks

    def paint_sheet(self, cx, cy, cw, ch):
        """Picture of cw x ch pixels from song pixel cx, row pixel cy."""
        rh = self.row_h
        count = len(self.lines()[0])
        rows = (np.arange(ch) + cy) // rh  # line of each pixel row (track or folder sub-row)
        base = self.row_colours()
        kind = np.where(rows >= count, 3, rows % 2)
        for line, k in self.marked_lines().items():
            kind[rows == line] = k
        img = np.repeat(base[kind][:, None, :], cw, axis=1)
        edge = ((np.arange(ch) + cy) % rh == rh - 1) & (rows < count)  # faint line under each row
        img[edge] = hex_rgb(look.TRACK_LINE)
        sigs = sigs_of(self.app.tempo)
        xs = self.bar_pixels(sigs, cx, cw)
        img[:, xs] = hex_rgb(look.TRACK_BAR)
        img[rows >= count] = base[3]
        self.paint_loaded_rows(img, rows, cx, cy)
        self.paint_notes(img, rows, cx, cy)
        self._kind = (base, kind, rows < count)
        return img

    def sheet_with_bg(self, cx, cy, cw, ch):
        """Returns paint_sheet's picture and the mask of pixels showing the row background."""
        img = self.paint_sheet(cx, cy, cw, ch)
        base, kind, listed = self._kind
        b = base[kind]  # background mask: channels compared apart (faster than .all)
        bg = img[:, :, 0] == b[:, 0, None]
        bg &= img[:, :, 1] == b[:, 1, None]
        bg &= img[:, :, 2] == b[:, 2, None]
        bg &= listed[:, None]
        return img, bg

    def paint_notes(self, img, rows, cx, cy):
        """Draws notes as lines in their row, keys at the same height in every row (user 2026-10-26), each in its
        channel colour."""
        n, ppq = self.app.rendered, self.app.ppq
        ah, aw = img.shape[:2]
        if not len(n):
            return
        first_line, last_line = cy // self.row_h, (cy + ah) // self.row_h
        lo_t, hi_t = cx / self.sx * ppq, (cx + aw) / self.sx * ppq
        row = self.note_rows()
        _, _, first, keys, sub = self.lines()
        # only the notes of the shown rows (user 2026-11-07: long lists must scroll fast)
        order, by_row = self.notes_by_row(row)
        r_lo = max(0, int(np.searchsorted(first, first_line, "right")) - 1)
        r_hi = int(np.searchsorted(first, last_line, "right")) - 1
        part = order[np.searchsorted(by_row, r_lo, "left"):np.searchsorted(by_row, r_hi, "right")]
        n, row = n[part], row[part]
        keep = (row >= 0) & (n[:, 1] > lo_t) & (n[:, 0] < hi_t)
        if not keep.any():
            return
        n, row = n[keep], row[keep]
        ch = channels_of(n[:, 4], self.app.picture_use10)
        line = first[row]
        if len(keys):  # open folder: notes also on their channel's sub-row
            k = row * 16 + ch
            at = np.minimum(np.searchsorted(keys, k), len(keys) - 1)
            there = keys[at] == k
            n, row, ch = np.concatenate([n, n[there]]), np.concatenate([row, row[there]]), np.concatenate([ch,
                                                                                                         ch[there]])
            line = np.concatenate([line, sub[at[there]]])
        keep = (line >= first_line) & (line <= last_line)
        if not keep.any():
            return
        n, row, ch, line = n[keep], row[keep], ch[keep], line[keep]
        key = np.clip(n[:, 2], 0, self.app.keys - 1)
        hi = self.app.keys - 1
        inner = max(1, self.row_h - 2 * round(PAD * self.scale) - 1)
        span = self.app.keys
        thick = max(1, inner // span)
        used = min(inner, span * thick)
        y = line * self.row_h - cy + round(PAD * self.scale) + (inner - used) // 2 + (hi - key) * used // span
        xa = np.floor(n[:, 0] / ppq * self.sx).astype(np.int64) - cx
        xb = np.ceil(n[:, 1] / ppq * self.sx).astype(np.int64) - 1 - cx
        xa, xb = np.clip(xa, 0, aw - 1), np.clip(np.maximum(xa, xb), 0, aw - 1)
        # colour by channel, as on the piano roll (user 2026-10-28); muted track or channel: grey
        pairs, back = np.unique(row * 16 + ch, return_inverse=True)
        colours, ids = [], {}
        cid = np.empty(len(pairs), np.int64)
        for i, p in enumerate(pairs.tolist()):
            c = self.note_colour(int(self._all[p >> 4]), p & 15)
            cid[i] = ids.setdefault(c, len(ids))
            if cid[i] == len(colours):
                colours.append(c)
        cid = cid[back.ravel()]
        # top row of each note painted once; thick lines grown down row by row (a copy per pixel of thickness was too
        # slow)
        pad = thick - 1
        hh = ah + pad
        y = y + pad
        on = (y >= 0) & (y < hh)
        y, xa, xb, cid = y[on], xa[on], xb[on], cid[on]
        if pad:  # a line may start up to thickness-1 rows above the picture
            at = np.arange(hh) - pad + cy
            track_row = at // self.row_h
            tk = np.ones(hh, np.int64)
            inside = (track_row >= 0) & (track_row < len(self.lines()[0]))
            tk[inside] = thick
            start = np.maximum(np.arange(hh) - tk + 1, track_row * self.row_h - cy + pad)  # first row each line counts
            # from
        for c in range(len(colours)):  # one colour at a time; later colours on top
            mine = cid == c
            ym = y[mine]
            if not len(ym):
                continue
            # only the rows this colour's lines reach (user 2026-10-31: whole-picture passes made repaints slow)
            if not pad:  # thin lines: only the rows they use (user 2026-11-07: a 4,000-track list must stay fast)
                uy, yi = np.unique(ym, return_inverse=True)
                size = len(uy) * (aw + 1)
                cover = np.bincount(yi * (aw + 1) + xa[mine], minlength=size).astype(np.int32)
                cover -= np.bincount(yi * (aw + 1) + xb[mine] + 1, minlength=size).astype(np.int32)
                hit = np.cumsum(cover.reshape(len(uy), aw + 1), axis=1, dtype=np.int32)[:, :aw] > 0
                part = img[uy]
                part[hit] = hex_rgb(colours[c])
                img[uy] = part
                continue
            ya, yb = int(ym.min()), min(hh, int(ym.max()) + 1 + pad)
            size = (yb - ya) * (aw + 1)
            # +1 at each line start, -1 after its end; covered where sum > 0
            cover = np.bincount((ym - ya) * (aw + 1) + xa[mine], minlength=size).astype(np.int32)
            cover -= np.bincount((ym - ya) * (aw + 1) + xb[mine] + 1, minlength=size).astype(np.int32)
            hit = np.cumsum(cover.reshape(yb - ya, aw + 1), axis=1, dtype=np.int32)[:, :aw] > 0
            if pad:
                ups = np.cumsum(hit, axis=0, dtype=np.int32)
                back = start[ya:yb] - 1 - ya  # rows above ya hold none: counted as 0
                below = np.where(back[:, None] >= 0, ups[np.maximum(back, 0)], 0)
                hit = (ups - below) > 0
            lo = max(ya, pad)
            img[lo - pad:yb - pad][hit[lo - ya:]] = hex_rgb(colours[c])

    def notes_by_row(self, row):
        """note rows -> (order, rows in that order); cached per array"""
        got = getattr(self, "_by_row", None)
        if got is None or got[0] is not row:
            small = row.astype(np.int16) if len(row) and int(row.max()) < 32767 else row  # 16-bit: faster sort
            order = np.argsort(small, kind="stable")
            got = self._by_row = (row, order, row[order])
        return got[1], got[2]

    def chan_colour(self, ch):
        """Channel ch's note colour"""
        fill, edge = SLOT_COLORS[COLOURS_16[ch]]
        return fill if look.DARK else edge

    def note_colour(self, s, ch):
        """Colour of track s's notes on channel ch; muted = grey"""
        if s in self.muted or (s, ch) in self.muted:
            return look.TRACK_MUTED
        return self.colour_of(s) if 0 <= s < HAND else self.chan_colour(ch)

    def paint_loaded_rows(self, img, rows, cx, cy):
        """Paints a loaded MIDI's track lines in img, read exactly in blocks (user 2026-10-24: not blocky): a whole
        track shows its small picture until read; a sub-row (one channel, user 2026-10-28) shows nothing until read"""
        lm = self.app.loaded
        if lm is None or not len(self._file_row):
            return
        ah, aw = img.shape[:2]
        line_row, line_ch, _, _, _ = self.lines()
        first = max(0, cy // self.row_h)
        last = min(len(line_row) - 1, (cy + ah) // self.row_h)
        # (line, track, channel or None = whole track)
        shown = []
        for line in range(first, last + 1):
            r = self.file_at(int(line_row[line]))
            if r is not None and lm.tracks[r].notes:
                shown.append((line, r, int(line_ch[line]) if line_ch[line] >= 0 else self.row_only(int(line_row[line]))))
        pad = round(PAD * self.scale)
        span, inner = self.strip_look()  # whole key range: every row keeps its key height
        thick = max(1, inner // span)
        used = min(inner, span * thick)
        chain = LS.chain_of(self.app)  # file ticks moved by Change visual time signature
        j0, j1 = cx // TILE, (cx + aw - 1) // TILE
        end_j = self.end_block(lm, chain)
        rough = self._sheet.setdefault("rough", {}) if self._sheet is not None else {}  # unread: their lines
        channel_of = np.argsort(COLOURS_16)
        fast = RL.speed.compiled("loaded_pixels")
        for line, r, c in shown:  # r: track number in the file; blocks keyed by track + channel
            t = lm.tracks[r]
            parts = []
            for j in range(j0, j1 + 1):
                if j >= end_j:
                    parts.append(np.full((min(span, inner), TILE), -1, np.int8))
                    continue
                got = self._tiles.get((r, j, c))
                if got is None:
                    rough[(r, j, c)] = line
                parts.append(self.strip_of((r, j, c)) if isinstance(got, np.ndarray) else got)
            if all(isinstance(p, np.ndarray) for p in parts):
                got = np.concatenate(parts, axis=1)[:, cx - j0 * TILE:cx - j0 * TILE + aw]
            else:  # unread blocks: small picture there; a sub-row: nothing
                small = small_mask(lm, t, cx, aw, self.sx, chain) if c is None else None
                if c is not None:  # still being read: grey meanwhile (user 2026-10-28)
                    band = img[max(0, line * self.row_h - cy + pad):max(0, line * self.row_h - cy + pad + inner)]
                    for j, p in enumerate(parts, j0):
                        if p is None:
                            a, b = max(cx, j * TILE), min(cx + aw, (j + 1) * TILE)
                            band[:, a - cx:b - cx] = hex_rgb(look.TRACK_LOADING)
                if small is None:
                    if not any(isinstance(p, np.ndarray) for p in parts):
                        continue
                    got = np.full((t.khi - t.klo + 1, aw), -1, np.int8)
                else:
                    got = np.where(small, COLOURS_16[RL.track_channel(lm, r)], -1).astype(np.int8)
                got = strip_rows(got, t.klo, span, inner)
                for j, p in enumerate(parts, j0):
                    if isinstance(p, np.ndarray):
                        a, b = max(cx, j * TILE), min(cx + aw, (j + 1) * TILE)
                        got[:, a - cx:b - cx] = p[:, a - j * TILE:b - j * TILE]
            y0 = line * self.row_h - cy + pad + (inner - used) // 2  # top key's first pixel row
            if y0 >= ah or y0 + used <= 0:
                continue
            # each pixel row: the keys it covers; a sounding one shows its channel colour
            lut = np.array([hex_rgb(self.note_colour(-1 - r, int(channel_of[g]))) for g in range(16)], np.uint8)
            if fast is not None:
                at = y0 + np.arange(len(got), dtype=np.int64) * thick
                fast.loaded_pixels(img, 0, 0, got.astype(np.int64), np.zeros(got.shape, np.uint8), 0, aw, 0, at,
                                   at + thick, np.repeat(lut[:, None], 2, axis=1))
                continue
            ys = np.arange(max(0, y0), min(ah, y0 + used))
            group = got[(ys - y0) // thick]
            on = group >= 0
            img[ys[0]:ys[-1] + 1][on] = lut[group[on]]

    def end_block(self, lm, chain):
        """First block past the song's end: empty, never read or kept."""
        return int(LS.shown_span(chain, lm)[1] * self.sx / lm.ppq) // TILE + 1

    def read_rows(self, cx, cy, aw, ah, wait):
        """Asks for the blocks of the view (cx, cy, aw x ah px) and those around it, first where the view is moving to;
        waits a moment for the quick ones in view (wait: something there is to be painted)."""
        lm = self.app.loaded
        if lm is None or not len(self._file_row):
            return
        ax = self.sx / lm.ppq  # pixel = tick * ax
        chain = LS.chain_of(self.app)
        # notes taken out or put back: read again
        place = (id(lm), lm.hide_ver, self.sx, LS.map_key(self.app.loaded_map))
        if self._row_place != place:
            self._row_place = place
            self._tiles.clear()
            self._strips.clear()
            self._tile_bytes = 0
            self.stop_rows()
        line_row, line_ch = self.lines()[:2]
        j0, j1 = cx // TILE, min((cx + aw - 1) // TILE, self.end_block(lm, chain) - 1)
        l0, l1 = max(0, cy // self.row_h), min(len(line_row) - 1, (cy + ah - 1) // self.row_h)
        x, y, dx, dy = self._row_view
        if (cx, cy) != (x, y):  # which way it moves; kept while it stands still
            dx, dy = cx - x, cy - y
            self._row_view = cx, cy, dx, dy
        nj, nl = max(1, j1 - j0 + 1), max(1, l1 - l0 + 1)
        cut = self.cut_tracks(lm)

        def block(line):  # (track, channel or None = whole track), None = no notes
            r = self.file_at(int(line_row[line]))
            if r is None or not lm.tracks[r].notes:
                return None
            return r, int(line_ch[line]) if line_ch[line] >= 0 else self.row_only(int(line_row[line]))
        view = [(b[0], j, b[1]) for b in map(block, range(l0, l1 + 1)) if b for j in range(j0, j1 + 1)]
        # All tracks row: tracks with notes taken out are read exactly too, off-screen rows included
        view += [(r, j, None) for r in cut for j in range(j0, j1 + 1)]
        self._shown_tiles = set(view)  # kept over reading ahead
        for k in view:
            if k in self._tiles:
                self._tiles.move_to_end(k)
        miss = [k for k in dict.fromkeys(view) if k not in self._tiles]
        if RL.changed(self, lm):  # file changed or closed: stop; small pictures stay
            return
        asked = (place, j0, j1, l0, l1, dx > 0, dx < 0, dy > 0, dy < 0, id(self._lines))
        if miss or asked != self._row_asked:
            self._row_asked = asked
            # a view further where it moves, half a view elsewhere; nearest first
            far = lambda a, n, d: a / n * (1 if (a > 0) == (d > 0) and d else 2)  # noqa: E731
            cols = [(max(far(j - j1, nj, dx) if j > j1 else 0, -far(j - j0, nj, dx) if j < j0 else 0), j)
                    for j in range(max(0, j0 - nj), min(j1 + nj, self.end_block(lm, chain) - 1) + 1)]
            rows = [(max(far(i - l1, nl, dy) if i > l1 else 0, -far(i - l0, nl, dy) if i < l0 else 0), i)
                    for i in range(max(0, l0 - nl), min(l1 + nl, len(line_row) - 1) + 1)]
            near = sorted((max(a, b), i, j) for a, j in cols if a <= 1 for b, i in rows if b <= 1 and (a or b))
            room = max(0, TILES_BYTES * 3 // 4 // (TILE * max(1, self.app.keys)) - len(self._shown_tiles))
            blocks = {i: block(i) for _, i in rows}
            ahead = [(blocks[i][0], j, blocks[i][1]) for _, i, j in near if blocks[i]][:room]
            ahead = [k for k in ahead if k not in self._tiles]
            if miss or ahead:
                job = self._row_job
                if job is None:
                    job = self._row_job = RowJob(lm, place, ax, self.strip_look(), chain)
                    self.after(RL.POLL_MS, lambda: self._poll_rows(job))
                job.look = self.strip_look()
                job.want(miss, ahead)
        if miss and wait and ROWS_INLINE_S > 0 and RL.speed.loops():
            rate, readers = getattr(lm, "row_rate", None), READERS  # as timed on this PC, else guessed for one reader
            if rate is None:
                rate, readers = RL.rate_of(lm), 1
            took = [RL.view_bytes(lm, (r,), ax, -float(j * TILE), TILE, chain) / rate for r, j, _ in miss]
            if max(took) <= ROWS_INLINE_S and sum(took) <= ROWS_INLINE_S * readers:  # hopeless: no wait at all
                self._row_job.hold(False)
                self._row_job.wait_for(miss, ROWS_INLINE_S)
        job = self._row_job
        if job is not None:  # until this redraw is done
            job.hold(True)
            self.after_idle(job.hold, False)
        self.repaint_read(self.take_rows())

    def cut_tracks(self, lm):
        """Listed tracks with notes hidden: extracted or deleted"""
        fr = self._file_row
        return [r for r in np.unique(lm.h_trk).tolist() if r < len(fr) and fr[r] >= 0 and lm.tracks[r].notes]

    def tile_mask(self, r, cx, cw):
        """Track r's exact mask for cw pixels from cx; None until its blocks are read"""
        lm, parts = self.app.loaded, []
        end_j = int(LS.shown_span(LS.chain_of(self.app), lm)[1] * self.sx / lm.ppq) // TILE + 1  # past the song: empty
        for j in range(cx // TILE, (cx + cw - 1) // TILE + 1):
            got = self._tiles.get((r, j, None))
            if j >= end_j:
                got = np.full((lm.tracks[r].khi - lm.tracks[r].klo + 1, TILE), -1, np.int8)
            if not isinstance(got, np.ndarray):
                return None
            parts.append(got)
        return np.concatenate(parts, axis=1)[:, cx - cx // TILE * TILE:][:, :cw] >= 0

    def keep_tile(self, key, mask):
        """Keeps mask as block key, dropping the oldest unshown blocks past TILES_BYTES; False if no room"""
        def size(m):
            return m.nbytes if isinstance(m, np.ndarray) else 0
        old = self._tiles.pop(key, None)
        self._tile_bytes -= size(old) + size(self._strips.pop(key, None))
        self._tiles[key] = mask
        self._tile_bytes += size(mask)
        if self._tile_bytes > TILES_BYTES:
            shown = getattr(self, "_shown_tiles", set())
            for k in list(self._tiles):
                if self._tile_bytes <= TILES_BYTES:
                    break
                if k != key and k not in shown:
                    self._tile_bytes -= size(self._tiles.pop(k)) + size(self._strips.pop(k, None))
            if self._tile_bytes > TILES_BYTES and key not in shown:
                self._tile_bytes -= size(self._tiles.pop(key))
                return False
        return True

    def strip_look(self):
        """(keys, pixel rows) of a line's notes; the strips made for others are dropped."""
        look = self.app.keys, max(1, self.row_h - 2 * round(PAD * self.scale) - 1)
        if look != self._strip_look:
            self._strip_look = look
            self._tile_bytes -= sum(s.nbytes for s in self._strips.values())
            self._strips.clear()
        return look

    def keep_strip(self, key, strip):
        self._tile_bytes += strip.nbytes - (self._strips[key].nbytes if key in self._strips else 0)
        self._strips[key] = strip

    def strip_of(self, key):
        """Kept block key squeezed to a line's pixel rows."""
        got = self._strips.get(key)
        if got is None:
            got = strip_rows(self._tiles[key], self.app.loaded.tracks[key[0]].klo, *self._strip_look)
            self.keep_strip(key, got)
        return got

    def take_rows(self):
        """Keeps the background reading's blocks; returns the ones that came."""
        job, came = self._row_job, []
        if job is None or job.place != self._row_place:
            return came
        while job.out:
            key, mask, look, strip = job.out.popleft()
            if self.keep_tile(key, mask):
                if strip is not None and look == self.strip_look():
                    self.keep_strip(key, strip)
            else:
                job.want([k for k in job.shown if k not in self._tiles])  # no room: nothing more read ahead
            came.append(key)
        return came

    def forget_rows(self):
        """Lets go of the old MIDI's rows (New or another MIDI): its readers stopped, blocks and pictures dropped."""
        self.stop_rows()
        self.stop_all_job()
        self._tiles.clear()
        self._strips.clear()
        self._tile_bytes, self._row_place, self._row_asked = 0, None, None
        self._pics = self._all_ex = self._all_place = self._sheet = self._all_sheet = None
        self._all_blocks = OrderedDict()

    def stop_rows(self):
        if self._row_job is not None:
            self._row_job.stop = True
            self._row_job = None

    def repaint_read(self, came, all_in=False):
        """Forgets only the squares painted without the blocks that came (user 2026-10-28: the whole list flashed), each
        once all its rows are in, or a while later (all_in: now); the All tracks row for a track with notes taken out.
        True = something to paint."""
        lm, st = self.app.loaded, self._sheet
        if lm is None:
            return False
        cut = set(self.cut_tracks(lm)) if came else ()
        again = any(c is None and r in cut for r, _, c in came)
        if again:
            self._all_sheet = None
        rough = (st or {}).get("rough")
        if rough is None:
            return again

        def on(k, line):  # the squares showing block k
            cols = range(k[1] * TILE // SQUARE, ((k[1] + 1) * TILE - 1) // SQUARE + 1)
            rows = range(line * self.row_h // SQUARE, ((line + 1) * self.row_h - 1) // SQUARE + 1)
            return [(i, j) for i in cols for j in rows]
        if len(rough) > ROUGH_MOST:  # scrolled far: only what the kept squares show
            rough = st["rough"] = {k: line for k, line in rough.items() if any(p in st["tiles"] for p in on(k, line))}
        due, now = st.setdefault("due", {}), time.perf_counter()  # square -> when its first late block came
        for k in came:
            line = rough.pop(k, None)
            for p in on(k, line) if line is not None else ():
                due.setdefault(p, now)
        if not due:
            return again
        short = set() if all_in else {p for k, line in rough.items() for p in on(k, line)}
        for p in [p for p, t in due.items() if p not in short or now - t > REPAINT_PART * self._paint_took]:
            del due[p]
            if st["tiles"].pop(p, None) is not None:
                st.get("pix", {}).pop(p, None)
                again = True
        return again

    def _poll_rows(self, job):
        if job is not self._row_job:
            return
        done = job.done  # asked first: a block may come right after
        if self.repaint_read(self.take_rows(), done):
            self.request_redraw()
        if not done:
            self.after(RL.POLL_MS, lambda: self._poll_rows(job))
            return
        self._row_job = None
        RL.changed(self, job.lm)

    def draw_ruler(self, w, lines):
        s, top = self.scale, self.ruler_h
        self.create_rectangle(0, 0, w, top, fill=look.RULER_BG, outline="")
        bands = self.bands_x()
        for x0, x1 in bands:  # black over a ruler band, like the piano roll
            self.create_rectangle(max(x0, self.name_w), 0, x1, top, fill=look.RULER_PICK, outline="")

        def ink(x, plain):
            return look.RULER_PICK_TEXT if any(x0 <= x < x1 for x0, x1 in bands) else plain
        font = look.font(8, fit=True)
        measure = self.measurer(font)
        end = -math.inf
        for x, n in lines:  # bar numbers in the lower half
            if x < self.name_w or x < end:
                continue
            self.create_line(x, top - 6 * s, x, top, fill=ink(x, look.RULER_TICK))
            self.create_text(x + 3, top - 9 * s, text=str(n + 1), anchor="w", fill=ink(x + 3, look.RULER_TEXT),
                             font=font)
            end = x + 3 + measure(str(n + 1)) + 4
        tempo = self.app.tempo
        marks = {}  # beat -> texts: time and key signatures, top half
        for sg in sigs_of(tempo):
            marks.setdefault(round(sg[0], 6), []).append(sig_text(sg))
        for k in tempo.get("keysigs") or []:
            marks.setdefault(round(k[0], 6), []).append(key_name(k[1], k[2]))
        end = -math.inf
        small = look.font(7, fit=True)
        for beat in sorted(marks):
            x = self.t2x(beat)
            text = f"({', '.join(marks[beat])})"
            if x < self.name_w - 1 or x < end or x > w:
                continue
            self.create_text(x + 1, 7 * s, text=text, anchor="w", fill=ink(x + 1, look.RULER_TEXT), font=small)
            end = x + measure(text)
        self.create_line(0, top, w, top, fill=look.ROLL_EDGE)
        self.create_rectangle(0, 0, self.name_w, top, fill=look.RULER_BG, outline="")

    def heard(self):
        """The tempo as it plays: (ticks, BPMs, slowest, fastest), from heard_tempo"""
        app = self.app
        pane = getattr(app, "tempo_pane", None)
        base = pane.base() if pane is not None else 120.0
        n = app.rendered
        end = int(n[:, 1].max()) + 1 if len(n) else 0
        key = (tempo_key(app.tempo), base, app.ppq, end)
        if self._heard is not None and self._heard[0] == key:
            return self._heard[1]
        got = heard_tempo(app.tempo, base, app.ppq, end)
        kept = kept_drawn(app.tempo, base, app.ppq, end)  # Keep timing parts' drawn tempo: purple (user 2026-11-05)
        k_ticks = np.array([t for t, _ in kept], np.int64)
        k_bpm = 60_000_000 / np.array([u for _, u in kept] or [1], float)[:len(kept)]
        if got:
            ticks = np.array([t for t, _ in got], np.int64)
            bpm = 60_000_000 / np.array([u for _, u in got], float)
        else:
            ticks, bpm = np.zeros(1, np.int64), np.array([float(base)])
        both = np.concatenate([bpm, k_bpm])
        got = (ticks, bpm, float(both.min()), float(both.max()))
        self._heard = (key, got)
        self._kept_line = (k_ticks, k_bpm)
        return got

    def kept_line(self):
        """Keep timing parts' drawn tempo: (ticks, BPMs)"""
        self.heard()
        return self._kept_line

    def bpm_heights(self, xs, inner, cx=None, line=None):
        """Pixel heights per column xs: 0 = no tempo change, else 1 (slowest) to inner (fastest); log scale past 4x
        (user 2026-10-23: a line only where the tempo changes). cx: song pixel of xs[0]; line: other (ticks, BPMs)"""
        ticks, bpm, lo, hi = self.heard()
        if line is not None:
            ticks, bpm = line
        cx = self.left_px() if cx is None else cx
        col = np.floor(ticks / self.app.ppq * self.sx).astype(np.int64) - cx
        on = (col >= 0) & (col < len(xs))
        val = np.full(len(xs), -np.inf)
        np.maximum.at(val, col[on], bpm[on])
        has = np.isfinite(val)
        if hi <= lo:
            share = np.full(len(xs), 0.5)
        elif hi > 4 * lo:
            share = np.log2(np.where(has, val, lo) / lo) / np.log2(hi / lo)
        else:
            share = (np.where(has, val, lo) - lo) / (hi - lo)
        return np.where(has, np.maximum(1, np.round(1 + share * (inner - 1))), 0).astype(np.int64)

    def draw_all(self, w):
        """All tracks row: every track's notes, each in its colour; highlighted when no track is selected (user
        2026-10-26)"""
        y0, rh = self.ruler_h, self.all_h()
        if self.sx and rh > 4 and w > self.name_w:
            lm = self.app.loaded
            # repaint only when what it shows changes (a click alone took 0.6 s with 2788 tracks)
            key = (id(self._made[0]) if self._made else None, id(self._all), self.current is None and not self.conductor_on,
                   frozenset(self.muted), json.dumps(sigs_of(self.app.tempo)), self.sx, self.app.ppq, self.app.keys,
                   rh, lm.hide_ver if lm is not None else None)
            ox = self.left_px()
            xs, xw = squares(ox, w - self.name_w)
            got = self.tiled("_all_sheet", key, xw, (0,), rh - 1, lambda cx, cy, cw, ch: self.paint_all(cx, cw, ch))
            for i in xs:
                self.create_image(self.name_w + i * SQUARE - ox, y0, image=got[(i, 0)].photo, anchor="nw")
        self.create_line(0, y0 + rh - 1, w, y0 + rh - 1, fill=look.ROLL_EDGE)

    def paint_all(self, cx, cw, h):
        """Paints cw x h pixels of the All tracks row from pixel cx: tracks in order, a later one over an earlier one,
        Spiderweb's over a loaded MIDI's"""
        img = np.empty((h, cw, 3), np.uint8)
        img[:] = hex_rgb(look.TRACK_PICKED if self.current is None and not self.conductor_on else look.TRACK_ROW)
        sigs = sigs_of(self.app.tempo)
        xs = self.bar_pixels(sigs, cx, cw)
        img[:, xs] = hex_rgb(look.TRACK_BAR)
        n, ppq, lm = self.app.rendered, self.app.ppq, self.app.loaded
        lo_t, hi_t = cx / self.sx * ppq, (cx + cw) / self.sx * ppq
        if len(n):
            row = self.note_rows()
            keep = (row >= 0) & (n[:, 1] > lo_t) & (n[:, 0] < hi_t)
            n, row = n[keep], row[keep]
        # listed tracks only; a removed track's notes go with its row
        loaded = [r for r in range(len(self._file_row)) if self._file_row[r] >= 0 and lm.tracks[r].notes] \
            if lm is not None else []
        if not len(n) and not loaded:
            return img
        k_lo, span = 0, self.app.keys  # the whole key range
        if len(n):
            keep = (n[:, 2] >= 0) & (n[:, 2] < span)
            n, row = n[keep], row[keep]
        colours, ids = [], {}  # colours in painting order; colour -> its index

        def number(c):
            if c not in ids:
                ids[c] = len(colours)
                colours.append(c)
            return ids[c]

        def colour_id(slot):
            return number(look.TRACK_MUTED if slot in self.muted else self.colour_of(slot))
        if loaded:  # colour painted last at each key x pixel; -1 = none
            exact = self.all_exact(lm, loaded, cx, cw, span)  # full resolution (user 2026-12-15)
            if any(codes is None for _, codes in exact):  # unread blocks: small pictures there
                lut = np.full(len(lm.tracks) + 1, -1, np.int64)  # track -> colour; last = none
                for r in loaded:
                    lut[r] = colour_id(-1 - r)
                top = lut[self.loaded_tops(lm, loaded, cx, cw, span)]
            else:
                top = np.full((span, cw), -1, np.int64)
            for j, codes in exact:
                if codes is None:
                    continue
                a, b = max(cx, j * SQUARE), min(cx + cw, (j + 1) * SQUARE)
                part = codes[:, a - j * SQUARE:b - j * SQUARE]
                found = np.unique(part[part >= 0])
                lut = np.full(MUTED_CODE + 2, -1, np.int64)  # code + 1 -> colour number
                for g in found.tolist():
                    lut[g + 1] = number(look.TRACK_MUTED if g == MUTED_CODE else self.group_colour(g))
                top[:, a - cx:b - cx] = lut[part + 1]
        else:
            top = np.full((span, cw), -1, np.int64)
        if len(n):
            xa = np.clip(np.floor(n[:, 0] / ppq * self.sx).astype(np.int64) - cx, 0, cw - 1)
            xb = np.clip(np.maximum(xa, np.ceil(n[:, 1] / ppq * self.sx).astype(np.int64) - 1 - cx), 0, cw - 1)
            k = n[:, 2] - k_lo
            slots = self._all[row]
            order = []  # each colour once, in first-use order; later tracks on top
            for s in self._all[np.unique(row)].tolist():
                c = colour_id(int(s))
                if c not in order:
                    order.append(c)
            # colour per track once, then looked up for all notes at once (a per-note lookup was most of a redraw)
            uniq, back = np.unique(slots, return_inverse=True)
            cid = np.array([colour_id(int(s)) for s in uniq.tolist()], np.int64)[back.ravel()]
            for c in order:  # +1 at a line's start, -1 past its end; covered where the sum > 0
                on = cid == c
                cover = np.bincount(k[on] * (cw + 1) + xa[on], minlength=span * (cw + 1)).astype(np.int32)
                cover -= np.bincount(k[on] * (cw + 1) + xb[on] + 1, minlength=span * (cw + 1)).astype(np.int32)
                top[np.cumsum(cover.reshape(span, cw + 1), axis=1)[:, :cw] > 0] = c
        if not colours:
            return img
        # keys -> pixel rows, top key first; several keys in a pixel: the last painted wins
        pad = round(PAD * self.scale)
        inner = max(1, h - 2 * pad)
        top = top[::-1]
        if span > inner:
            used = inner
            pix = np.maximum.reduceat(top, np.arange(used) * span // used, axis=0)
        else:
            thick = inner // span
            used = span * thick
            pix = np.repeat(top, thick, axis=0)
        y0 = pad + (inner - used) // 2
        hit = pix >= 0
        img[y0:y0 + used][hit] = np.array([hex_rgb(c) for c in colours], np.uint8)[pix[hit]]
        return img

    def loaded_tops(self, lm, loaded, cx, cw, span):
        """Loaded tracks' top track per key x pixel from cx (-1 none); cached in SQUARE-wide blocks while the view's
        settings stay"""
        cut = set(self.cut_tracks(lm))  # notes taken out: read exactly from the rows' blocks
        chain = LS.chain_of(self.app)  # file ticks moved by Change visual time signature
        place = (id(lm), lm.hide_ver, self.sx, span, tuple(loaded), frozenset(cut), LS.map_key(self.app.loaded_map))
        if self._all_place != place:
            self._all_place, self._all_blocks = place, OrderedDict()
        blocks, parts = self._all_blocks, []
        tpp = lm.ppq / self.sx  # ticks per pixel
        for j in range(cx // SQUARE, (cx + cw - 1) // SQUARE + 1):
            got = blocks.get(j)
            if got is None:
                got, whole = np.full((span, SQUARE), -1, np.int32), True
                t0, t1 = j * SQUARE * tpp, (j * SQUARE + SQUARE + 2) * tpp  # one pixel more, for rounding
                # moved ticks: edges in file ticks, as small_mask does
                edges = (LV.file_edges(chain, (np.arange(SQUARE + 2) + j * SQUARE) * tpp) if chain else
                         np.zeros(0))
                if chain:
                    t0, t1 = edges[0], edges[-1] + tpp
                fast, run = RL.speed.loops(), []
                if fast is not None:  # compiled loop: about 0.2 ms per track and block (user 2026-10-28: fast scrolls)
                    pics = self.small_pics(lm)
                for r in loaded + [None]:
                    if fast is not None:  # tracks not cut: one compiled call, in order
                        if r is not None and r not in cut:
                            run.append(r)
                            continue
                        if run:
                            fast.all_tops(got, *pics, np.array(run, np.int64), j * SQUARE, tpp, lm.G, edges)
                            run = []
                    if r is None:
                        break
                    t = lm.tracks[r]
                    if t.klo >= span:
                        continue
                    m = self.tile_mask(r, j * SQUARE, SQUARE) if r in cut else None
                    if m is None:
                        if r in cut:
                            whole = False  # blocks not read yet: blocky for now, not kept
                        elif t.pic_cols and not (
                                t.pic_glo * lm.G < t1 and t0 < (t.pic_glo + t.pic_cols * t.pic_pf) * lm.G + tpp):
                            continue  # nothing of it here
                        # one pixel more, as in the wide picture
                        m = small_mask(lm, t, j * SQUARE, SQUARE + 1, self.sx, chain)
                    if m is not None:
                        got[t.klo:t.khi + 1][m[:span - t.klo, :SQUARE]] = r
                if whole:
                    blocks[j] = got
                    while len(blocks) > ALL_BLOCKS:
                        blocks.popitem(last=False)
            else:
                blocks.move_to_end(j)
            parts.append(got)
        return np.concatenate(parts, axis=1)[:, cx % SQUARE:cx % SQUARE + cw]

    def group_colour(self, g):
        """Colour of group g"""
        fill, edge = SLOT_COLORS[g]
        return fill if look.DARK else edge

    def all_exact(self, lm, loaded, cx, cw, span):
        """Exact blocks for paint_all's loaded tracks over cx..cx+cw-1: [(block, codes or None if not read yet)];
        stand-ins meanwhile"""
        order = RL.paint_order(self.app, lm)
        listed = set(loaded)
        order = tuple(r for r in (order or reversed(loaded)) if r in listed)
        faint = frozenset(r for r in loaded if -1 - r in self.muted)
        chain = LS.chain_of(self.app)
        place = (id(lm), lm.hide_ver, self.sx, span, order, faint, LS.map_key(self.app.loaded_map))
        js = range(cx // SQUARE, (cx + cw - 1) // SQUARE + 1)
        ex = self._all_ex
        if ex is None or ex["place"] != place:
            # same file and zoom: last exact blocks stand in until new ones are read
            old = (ex["blocks"] or ex["old"]) if ex is not None and ex["place"][:4] == place[:4] else {}
            ex = self._all_ex = {"place": place, "blocks": OrderedDict(), "old": old, "slow": False}
            self.stop_all_job()
        ex["args"], ex["view"] = (lm, order, faint, chain, span), js
        blocks = ex["blocks"]
        for j in js:
            if j in blocks:
                blocks.move_to_end(j)
        miss = [j for j in js if j not in blocks]
        job = self._all_job
        # a running read covering the view is kept (dropping it left the rest blurry for good); a read only ahead is let
        # go
        if job is not None and (job.place != place or not any(job.j0 <= j <= job.j1 for j in miss)):
            job = None
        need = [j for j in miss if job is None or not job.j0 <= j <= job.j1]
        if need and not ex["slow"] and not RL.changed(self, lm) and RL.speed.loops():
            j0, j1 = need[0], need[-1]
            took = self.all_took(ex, j0, j1)
            if took > RL.EXACT_MOST_S:
                ex["slow"] = True
            elif took <= RL.INLINE_S and not any(j in ex["old"] for j in need):  # no wait when stand-ins are shown
                self.keep_all(ex, j0, all_codes(lm, self.sx / lm.ppq, -float(j0 * SQUARE), (j1 - j0 + 1) * SQUARE,
                                                span, order, faint, chain))
            elif job is None:
                self.start_all(ex, j0, j1)
            # else read when the running one lands
        if not miss:
            self.all_ahead(ex)
        old = ex["old"]
        return [(j, blocks[j] if j in blocks else old.get(j)) for j in js]

    def all_took(self, ex, j0, j1):
        """Seconds reading blocks j0..j1 exactly takes."""
        lm, order, _, chain, _ = ex["args"]
        return RL.guess_bytes(lm, order, self.sx / lm.ppq, -float(j0 * SQUARE), (j1 - j0 + 1) * SQUARE,
                              chain) / RL.rate_of(lm)

    def start_all(self, ex, j0, j1):
        lm, order, faint, chain, span = ex["args"]
        self.stop_all_job()
        job = self._all_job = AllJob(lm, ex["place"], self.sx / lm.ppq, j0, j1, span, order, faint, chain)
        threading.Thread(target=job.run, daemon=True, name="all tracks row").start()
        self.after(RL.POLL_MS, self._poll_all)

    def all_ahead(self, ex):
        """Reads the blocks half a view past each side in the background, up to the song's end."""
        if self._all_job is not None or ex["slow"]:
            return
        lm, _, _, chain, _ = ex["args"]
        js, blocks = ex["view"], ex["blocks"]
        n = len(js) // 2 + 1
        last = int(LS.shown_span(chain, lm)[1] * self.sx / lm.ppq) // SQUARE
        for side in (range(js[-1] + 1, min(js[-1] + 1 + n, last + 1)), range(max(0, js[0] - n), js[0])):
            need = [j for j in side if j not in blocks]
            if need:
                j0, j1 = need[0], need[-1]
                if self.all_took(ex, j0, j1) <= RL.EXACT_MOST_S:
                    self.start_all(ex, j0, j1)
                return

    def keep_all(self, ex, j0, codes):
        """Keeps codes read from block j0, block by block; the least recently used go past ALL_BLOCKS."""
        if codes is None:
            return
        blocks = ex["blocks"]
        for k in range(codes.shape[1] // SQUARE):
            blocks[j0 + k] = codes[:, k * SQUARE:(k + 1) * SQUARE]
            blocks.move_to_end(j0 + k)
        while len(blocks) > ALL_BLOCKS:
            blocks.popitem(last=False)

    def stop_all_job(self):
        if self._all_job is not None:
            self._all_job.stop = True
        self._all_job = None

    def _poll_all(self):
        job = self._all_job
        if job is None:
            return
        if not job.done:
            self.after(RL.POLL_MS, self._poll_all)
            return
        self._all_job = None
        ex = self._all_ex
        if ex is not None and ex["place"] == job.place and job.out is not None:
            self.keep_all(ex, job.j0, job.out)
            # view = where it is now, not the last squares painted; a block still missing = repaint
            ox = self.left_px()
            now = range(ox // SQUARE, (ox + max(1, self.winfo_width() - self.name_w) - 1) // SQUARE + 1)
            ex["view"] = now
            if any(job.j0 <= j <= job.j1 or j not in ex["blocks"] for j in now):
                self._all_sheet = None
                self.request_redraw()
            else:  # read-ahead blocks drop the small-picture squares there
                st = self._all_sheet
                if st is not None:
                    for p in [p for p in st["tiles"] if job.j0 <= p[0] <= job.j1]:
                        del st["tiles"][p]
                self.all_ahead(ex)

    def small_pics(self, lm):
        """Tracks' small pictures packed end to end for fastloops.all_tops, cached per MIDI."""
        got = self._pics
        if got is None or got[0] is not lm:
            ts = lm.tracks
            sizes = [t.pic.size if t.pic_cols else 0 for t in ts]
            data = np.concatenate([t.pic.ravel() for t, n in zip(ts, sizes) if n] or [np.zeros(1, np.uint8)])
            used = [np.unpackbits(np.bitwise_or.reduce(t.pic, axis=0), count=t.pic_cols).astype(bool)
                    for t in ts if t.pic_cols and t.pic.shape[0]]
            ncols = [t.pic_cols if t.pic_cols and t.pic.shape[0] else 0 for t in ts]
            arr = lambda f: np.array([f(t) for t in ts] or [0], np.int64)  # noqa: E731
            starts = lambda n: np.concatenate([[0], np.cumsum(n)[:-1]]).astype(np.int64) if ts \
                else np.zeros(1, np.int64)  # noqa: E731
            got = self._pics = (lm, (data, starts(sizes), arr(lambda t: t.pic.shape[0] if t.pic_cols else 0),
                                     arr(lambda t: t.pic.shape[1] if t.pic_cols else 0), arr(lambda t: t.pic_klo),
                                     arr(lambda t: t.pic_glo), arr(lambda t: t.pic_pf), arr(lambda t: t.pic_cols),
                                     np.concatenate(used or [np.zeros(1, bool)]), starts(ncols)))
        return got[1]

    def draw_conductor(self, w):
        """Conductor row: a line per tempo change, as tall as its BPM (song's slowest..fastest, user 2026-10-23); a
        short tick per time / key signature."""
        s, y0 = self.scale, self.conductor_y()
        y1 = y0 + self.row_h
        x0 = self.name_w
        if self.sx and self.row_h > 4 and w > x0:
            h = self.row_h - 1
            lo_hi = self.heard()[2:]
            picked = self.conductor_on
            key = (self._heard[0], lo_hi, self.sx, h, picked)

            def paint(cx, cy, cw, ch):
                inner = self.row_h - 2 * round(PAD * s) - 1
                ys = np.arange(ch)[:, None]
                bottom = ch - round(PAD * s)
                img = np.empty((ch, cw, 3), np.uint8)
                # highlighted like a track; else the alternate row colour (user 2026-11-05)
                img[:] = hex_rgb(look.TRACK_PICKED if picked else look.TRACK_ROW_ALT)
                for line, colour in ((None, look.TRACK_TEMPO), (self.kept_line(), look.TEMPO_KEEP)):
                    if line is not None and not len(line[0]):
                        continue
                    tall = self.bpm_heights(np.arange(cw), inner, cx, line)
                    img[(ys >= bottom - tall[None, :]) & (ys < bottom)] = hex_rgb(colour)
                return img
            ox = self.left_px()
            xs, xw = squares(ox, w - x0)
            got = self.tiled("_tempo_sheet", key, xw, (0,), h, paint)
            for i in xs:
                self.create_image(x0 + i * SQUARE - ox, y0, image=got[(i, 0)].photo, anchor="nw")
        tempo = self.app.tempo
        beats = {sg[0] for sg in sigs_of(tempo)[1:]} | {k[0] for k in tempo.get("keysigs") or []}
        for b in beats:
            x = round(self.t2x(b))
            if self.name_w <= x <= w:
                self.create_line(x, y0 + 2 * s, x, y0 + 7 * s, fill=look.TRACK_CONDUCTOR, width=max(1, round(s)))
        self.create_line(0, y1, w, y1, fill=look.ROLL_EDGE)

    def bpm_tip(self, x):
        """Conductor-row tip at x: the BPM there, plus the song's slowest and fastest."""
        ticks, bpm, lo, hi = self.heard()
        tick = max(0.0, self.x2t(x)) * self.app.ppq
        now = bpm[max(0, int(np.searchsorted(ticks, tick, "right")) - 1)]
        return tr("tracks.bpm_tip", bpm=bpm_text(now), lo=bpm_text(lo), hi=bpm_text(hi))

    def draw_names(self, h):
        """Names column: Conductor, then each track's name (cut when long) and channel."""
        s, x1 = self.scale, self.name_w
        y0 = self.ruler_h
        font = look.font(9)
        measure = self.measurer(font)
        with self.layer("names_bg"):
            self.create_rectangle(0, y0, x1, h, fill=look.TRACK_NAME_BG, outline="")
        top = self.area()[1]
        slots = self._all
        line_row, line_ch = self.lines()[:2]
        chans = self.row_chans()
        ind = round(INDENT * s)
        # rows drawn at their list place, then moved by the scroll (one move, not every row redrawn)
        off = self.top
        if self._names_off != off:
            self.move("names", 0, self._names_off - off)
            self._names_off = off
        ctop = top + off
        for line in range(max(0, self.top // self.row_h), len(line_row)):
            ya = top + line * self.row_h
            if ya - off > h:
                break
            yb = ya + self.row_h
            with self.layer(f"n{line}", "names", -off):  # keeps each row's items while it looks the same
                row, c = int(line_row[line]), int(line_ch[line])
                slot = int(slots[row])
                if c >= 0:  # an open folder's channel sub-row: indented, own speaker
                    picked = slot == self.current and self.current_ch == c and not self.conductor_on
                    chosen = (slot, c) in self.sel_ch  # selected along with its track: fainter
                    if picked or chosen:
                        self.create_rectangle(0, max(ya, ctop), x1, yb, fill=look.TRACK_PICK if picked else look.TRACK_SELECT,
                                              outline="")
                    elif self.aimed_ch(row) == c:  # the channel new shapes go to: outlined (user 2026-10-29)
                        w = max(1, round(2 * s))
                        self.create_rectangle(w / 2, max(ya, ctop) + w / 2, x1 - w / 2, yb - w / 2, outline=look.TRACK_PICK,
                                              width=w)
                    mid = (ya + yb) / 2
                    if self.row_h >= 12 * s and mid > ctop:
                        self.create_text(18 * s + ind, mid, text=tr("tracks.channel", ch=c + 1), anchor="w", font=font,
                                         fill=look.TRACK_PICK_TEXT if picked else look.TRACK_SELECT_TEXT if chosen
                                         else self.chan_colour(c))
                        if (row, c) in self.cc_rows():  # CC mark: never silent (user 2026-10-29)
                            self.draw_cc_mark(x1 - 26 * s, mid, font, picked)
                        self.draw_speaker(self.speaker_x(), mid, slot in self.muted or (slot, c) in self.muted, picked)
                    self.create_line(ind, yb - 1, x1, yb - 1, fill=look.TRACK_LINE)
                    continue
                folder = len(chans[row]) > 1
                picked = slot == self.current and self.current_ch is None and not self.conductor_on
                chosen = not picked and slot in self.selected  # selected, not picked: a fainter blue
                if picked or chosen:
                    self.create_rectangle(0, max(ya, ctop), x1, yb, fill=look.TRACK_PICK if picked else look.TRACK_SELECT,
                                          outline="")
                elif (self.own_track(slot) or {}).get("auto"):  # track made by the program for a shape's colours
                # (user's choice)
                    self.create_rectangle(0, max(ya, ctop), x1, yb, fill=look.TRACK_ADDED, outline="")
                if self.row_h >= 12 * s:
                    colour = (look.TRACK_PICK_TEXT if picked else look.TRACK_SELECT_TEXT if chosen else look.TRACK_TEXT)
                    ch = tr("tracks.folder_ch", n=len(chans[row])) if folder else self.channel_of(slot)
                    left = 18 * s + (ind if folder else 0)  # a folder's fold mark comes first
                    cc = any(r == row for r, _ in self.cc_rows())
                    mark = measure(tr("cc.mark")) + 6 * s if cc else 0
                    room = x1 - 26 * s - left - measure(ch) - 8 * s - mark
                    name = cut_text(self.name_of(row), room, measure)
                    mid = (ya + yb) / 2
                    if mid > ctop:
                        dot = 10 * s + (ind if folder else 0)
                        if slot in self.behind:  # behind the current track: a dot in its colour
                            r = 3.5 * s
                            self.create_oval(dot - r, mid - r, dot + r, mid + r, fill=self.colour_of(slot),
                                             outline=colour)
                        if folder:
                            self.draw_fold(6 * s, mid, slot in self.open, colour)
                        self.create_text(left, mid, text=name, anchor="w", fill=colour, font=font)
                        self.create_text(x1 - 26 * s, mid, text=ch, anchor="e",
                                         fill=look.TRACK_PICK_TEXT if picked else look.HINT, font=font)
                        if cc:
                            self.draw_cc_mark(x1 - 26 * s - measure(ch) - 6 * s, mid, font, picked)
                        state = self.mute_state(slot) if folder else 2 if slot in self.muted else 0
                        self.draw_speaker(self.speaker_x(), mid, state == 2, picked, part=state == 1)
                self.create_line(0, yb - 1, x1, yb - 1, fill=look.TRACK_LINE)
        with self.layer("names_top"):
            self.create_rectangle(0, y0, x1, top, fill=look.TRACK_NAME_BG, outline="")  # covers rows scrolled under it
            ya = self.conductor_y()
            picked = self.current is None and not self.conductor_on  # All tracks row: highlighted like a track
            if picked:
                self.create_rectangle(0, y0, x1, ya - 1, fill=look.TRACK_PICK, outline="")
            self.create_text(18 * s, (y0 + ya) / 2, text=tr("tracks.all"), anchor="w",
                             fill=look.TRACK_PICK_TEXT if picked else look.TRACK_TEXT, font=look.font(9, "bold"))
            if self.cc_rows():  # any track has CC events (user 2026-10-29)
                self.draw_cc_mark(x1 - 26 * s, (y0 + ya) / 2, font, picked)
            self.create_line(0, ya - 1, x1, ya - 1, fill=look.ROLL_EDGE)
            if self.conductor_on:  # Conductor row: highlighted like a track (user 2026-11-05)
                self.create_rectangle(0, ya, x1, top, fill=look.TRACK_PICK, outline="")
            self.create_text(18 * s, ya + self.row_h / 2, text=tr("tracks.conductor"), anchor="w",
                             fill=look.TRACK_PICK_TEXT if self.conductor_on else look.TRACK_TEXT, font=font)
            self.create_line(0, top, x1, top, fill=look.ROLL_EDGE)
            self.create_line(x1, 0, x1, h, fill=look.ROLL_EDGE)

    def draw_fold(self, cx, cy, opened, colour):
        """Draws a folder's open (▾) or shut (▸) mark in colour."""
        s = self.scale
        if opened:
            pts = (cx - 4 * s, cy - 2 * s, cx + 4 * s, cy - 2 * s, cx, cy + 3 * s)
        else:
            pts = (cx - 2 * s, cy - 4 * s, cx + 3 * s, cy, cx - 2 * s, cy + 4 * s)
        self.create_polygon(*pts, fill=colour, outline="")

    def on_fold(self, x):
        """True when x is on a folder's fold mark."""
        return x < FOLD_W * self.scale

    def draw_speaker(self, cx, cy, muted, picked, part=False):
        """Draws a speaker: waves when heard, a red cross when muted; part muted = one wave and a cross."""
        s = self.scale
        colour = look.TRACK_PICK_TEXT if picked else look.TRACK_TEXT
        if muted:
            colour = look.HINT
        x = cx - 4 * s
        self.create_polygon(x - 3 * s, cy - 2 * s, x, cy - 2 * s, x + 3 * s, cy - 5 * s, x + 3 * s, cy + 5 * s,
                            x, cy + 2 * s, x - 3 * s, cy + 2 * s, fill=colour, outline="")
        if part:
            r = 4 * s
            self.create_arc(x + 3 * s - r, cy - r, x + 3 * s + r, cy + r, start=-40, extent=80, style="arc",
                            outline=colour, width=max(1, round(s)))
            a, b = x + 8 * s, x + 11.5 * s
            for y0, y1 in ((cy - 1.75 * s, cy + 1.75 * s), (cy + 1.75 * s, cy - 1.75 * s)):
                self.create_line(a, y0, b, y1, fill=look.ERROR, width=max(1, round(1.2 * s)))
        elif muted:
            a, b = x + 5 * s, x + 10 * s
            for y0, y1 in ((cy - 2.5 * s, cy + 2.5 * s), (cy + 2.5 * s, cy - 2.5 * s)):
                self.create_line(a, y0, b, y1, fill=look.ERROR, width=max(1, round(1.4 * s)))
        else:
            for r in (4 * s, 7 * s):
                self.create_arc(x + 3 * s - r, cy - r, x + 3 * s + r, cy + r, start=-40, extent=80, style="arc",
                                outline=colour, width=max(1, round(s)))

    def see_now(self):
        """Tab into the list: shows the play line's page, and scrolls the highlighted row to the middle if out of view
        (user 2026-10-26)."""
        if self.sx is None:
            return
        self.update_idletasks()  # the list's real width is only known once packed (user 2026-10-26)
        x = self.t2x(self.app.playhead)
        if x < self.name_w or x > self.winfo_width() - 6 * self.scale:
            page = max(1, self.winfo_width() - self.name_w) / self.sx
            self.view_t = page * int(self.app.playhead // page)
        line = self.line_of(self.current, self.current_ch) if self.current is not None else None
        if line is not None:
            h = self.winfo_height() - self.area()[1]
            y = line * self.row_h - self.top
            if y < 0 or y + self.row_h > h:
                self.top = round(line * self.row_h - (h - self.row_h) / 2)
        self.clamp()

    def show_playhead(self, start=False):
        """Play line moved: while playing, turns the page unless the user is scrolling / zooming; once they stop, it
        snaps back (user 2026-10-23)."""
        if self.sx is None or not self.winfo_ismapped():
            return
        x = self.t2x(self.app.playhead)
        free = self.play_follow.free((self.view_t, self.sx), start)
        if self.app.player.running and free and (x > self.winfo_width() - 6 * self.scale or x < self.name_w):
            self.view_t = self.app.playhead
            self.clamp()
            self.play_follow.turned((self.view_t, self.sx))
            self.request_redraw()
            return
        self.draw_playhead()

    def draw_playhead(self):
        """Draws the play line and Rendered ahead's grey; each only redrawn when its pixels change."""
        if self.sx is None or not self.winfo_ismapped():
            self.delete("playhead")
            self._grey_key = self._line_key = None
            return
        w, h = self.winfo_width(), self.winfo_height()
        ahead = getattr(self.app, "ahead_play", None)
        spans = []
        if ahead is not None and w > self.name_w:  # Rendered ahead's grey, as on the piano roll.
            for a, b in ahead.grey_beats(self.x2t(self.name_w), self.x2t(w)):
                a, b = max(self.name_w, round(self.t2x(a))), min(w, round(self.t2x(b)))
                if b > a:
                    spans.append((a, b))
        key = (spans, self.ruler_h, h)
        if key != self._grey_key:
            self._grey_key = key
            self.delete("ahead")
            for a, b in spans:
                self.create_rectangle(a, self.ruler_h, b, h, fill=look.AHEAD_UNMADE, outline="",
                                      stipple="gray12", tags=("playhead", "ahead"))
            self._line_key = None  # the play line goes back over the grey
        x = self.t2x(self.app.playhead)  # beat 0 can sit mid-pixel: never round the line under the names
        x = max(round(x), math.ceil(self.name_w)) if x >= self.name_w - 1 else round(x)
        key = (x, w, h, self.name_w)
        if key == self._line_key:
            return
        self._line_key = key
        self.delete("playhead&&!ahead")
        if self.name_w <= x <= w:
            self.create_line(x, 0, x, h, fill=look.PLAY_LINE, width=max(1, round(self.scale)), tags="playhead")
