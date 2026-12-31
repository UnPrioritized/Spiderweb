"""Extract (Load MIDI group E step 11; plan dev/data/load-midi-plan.md, user's choices in planned-features.md "Load
MIDI"): right-click inside a kept Select box -> the loaded notes whose NOTE-ON is in the box (keys + time), from the
highlighted + shown tracks (all tracks when none is highlighted), taken whole, become one plain notes shape, and
those notes are hidden in the file (drawn, heard and exported without them). The box belongs to the shape
(sh["extract"]): delete it or undo and the notes come back; a copy of it hides nothing (sliced.fresh_marks).

The shape's notes are "as loaded": in the file's track they came from on their own channel (group D: laid there,
"into" + "into_ch"), overlaps kept (held), velocities their own; boxes of two Extracts never overlap (a note can
only be in one). One left as it was = the export keeps the file's own bytes (untouched)."""

import hashlib
import threading
from tkinter import messagebox

import numpy as np

from files.lang import tr, trn
from files.midi_read import Cancelled, MidiError
from files.own_tracks import FILE0
from notes.custom import notes_shape
from notes.engine import own_slot
from notes.loaded import (EXTRACT_ASK, EXTRACT_MOST, box_groups, box_key, boxes_meet, gather_box, group_boxes, set_boxes,
                          shape_boxes)
from notes.loaded_shown import bind, chain_of, map_key, shown
from roll.roll_draw import TRACK_FADE
from roll.roll_loaded import shown_tracks
from roll.roll_shared import RULER_TOP
from window import big_ask


def notes_sig(rows):
    """A fingerprint (hex) of note rows (start, end, key, velocity, slot), order-free."""
    rows = np.ascontiguousarray(np.asarray(rows, np.int64).reshape(-1, 5))
    rows = rows[np.lexsort(rows.T[::-1])] if len(rows) else rows
    return hashlib.blake2b(rows.tobytes(), digest_size=16).hexdigest()


def own_slots_of(pairs):
    """Slot numbers (engine.own_slot) of (track * 16 + channel) pairs in the loaded tracks."""
    return np.array([own_slot(FILE0 + int(p) // 16, int(p) % 16) for p in pairs], np.int64)


def untouched(shapes, rendered):
    """Extracts still as made: (their boxes' keys, their shape numbers); the export keeps their notes byte for byte
    (user 2026-10-26: extracting alone changes nothing)."""
    keys, owners = [], []
    for i, sh in enumerate(shapes):
        ex = sh.get("extract")
        if not isinstance(ex, dict) or not ex.get("sig"):
            continue
        mine = rendered[rendered[:, 5] == i, :5]
        if len(mine) and notes_sig(mine) == ex["sig"]:
            keys += [box_key({"t0": b[0], "t1": b[1], "k0": b[2], "k1": b[3], "tracks": ex["tracks"],
                              "chans": ex.get("chans")})
                     for b in ex["boxes"]]
            owners.append(i)
    return keys, owners


def hidden_boxes(app):
    """All boxes whose loaded notes are hidden: shapes' Extract boxes, then Delete loaded notes'."""
    return shape_boxes(app.shapes) + group_boxes(app.deleted)


def can_extract(app):
    """App -> True when a loaded, unchanged MIDI has a kept box."""
    return app.loaded is not None and not getattr(app.loaded, "changed", False) and bool(app.roll.kept_box())


def boxes_now(app):
    """Kept boxes -> Extract boxes [t0, t1, k0, k1] in SHOWN ticks (as drawn; a ruler band = every key); gather_box
    (chain=) finds the file's notes for them."""
    lm = app.loaded
    ppq = lm.ppq / app.ppq
    out = []
    for b0, p0, b1, p1 in app.roll.kept_box():
        lo, hi = sorted((p0, p1))
        k0, k1 = (0, lm.keys - 1) if hi >= RULER_TOP - 0.5 else (max(0, int(np.ceil(lo))), min(lm.keys - 1,
                                                                                               int(np.floor(hi))))
        a, b = sorted((b0, b1))
        t0, t1 = max(0, round(a * app.ppq * ppq)), round(b * app.ppq * ppq)
        if t1 > t0 and k1 >= k0:
            out.append([t0, t1, k0, k1])
    return out


def sync_extract(app, found=None):
    """Hides the loaded notes the boxes took, redraws and replays. Boxes not read yet are read on a thread first (a big
    box froze the window)."""
    lm = app.loaded
    if lm is None:
        return
    boxes = hidden_boxes(app)
    found = dict(found or {})
    # Another map: the boxes read under it are let go and read again.
    if bind(lm, app.loaded_map):  # A time signature change (or its undo) moves the notes: drawn, heard and read again.
        lm._map_dirty = True
    lm._taken.update(found)  # An Extract's own read is kept even while other boxes still read.
    need = {box_key(b): b for b in boxes if box_key(b) not in lm._taken}
    if need:
        read_boxes(app, lm, list(need.values()))
        return
    try:
        changed = set_boxes(lm, boxes, found, chain_of(app))
    except (OSError, MidiError):  # File changed or gone: reported when drawing or exporting; nothing more hidden.
        return
    if getattr(lm, "_map_dirty", False):
        lm._map_dirty, changed = False, True
        from roll.roll_loaded import shown_overview
        shown_overview(app, lm)  # Far-zoom overview made again at the new places, in the background.
    if not changed:
        return
    app.roll.request_redraw()
    if hasattr(app, "track_list"):
        app.track_list.request_redraw()
    if app.player.running:  # The playback reader holds the old notes: restart from here.
        app.stop_play()
        app.start_play(keep=True)
    else:  # Rendered ahead made while stopped; also redone once background reads finish.
        app.ahead_play.mark_dirty()
        app.kick_ahead()
        app.read_ahead_soon()


def same_array(a, b):
    return (a is None) == (b is None) and (a is None or np.array_equal(a, b))


def sync_channels(app):
    """Track Properties' channels and removed tracks -> lm.rechannel (-1 = the events' own channel) and lm.gone; redrawn
    and replayed (user 2026-10-26: before, only the export had them)."""
    lm = app.loaded
    if lm is None:
        return
    new = np.full(len(lm.tracks), -1, np.int64)
    ports = new.copy()  # Ports too: lm.port_moved, heard on them.
    for n, p in app.file_props.items():
        if p.get("ch") is not None and 0 <= n < len(new):
            new[n] = p["ch"]
        if p.get("port") is not None and 0 <= n < len(new):
            ports[n] = p["port"]
    new = new if (new >= 0).any() else None
    ports = ports if (ports >= 0).any() else None
    old, old_ports = lm.rechannel, lm.port_moved
    gone = frozenset(n for n in app.file_gone if 0 <= n < len(lm.tracks))
    if same_array(old, new) and same_array(old_ports, ports) and gone == lm.gone:
        return
    if not same_array(old, new) or gone != lm.gone:  # A port change alone draws nothing new.
        lm.hide_ver += 1
    lm.rechannel, lm.gone, lm.port_moved = new, gone, ports
    app.roll.request_redraw()
    if hasattr(app, "track_list"):
        app.track_list.request_redraw()
    if app.player.running:
        app.stop_play()
        app.start_play(keep=True)
    else:
        app.ahead_play.mark_dirty()
        app.kick_ahead()
        app.read_ahead_soon()


def read_boxes(app, lm, boxes):
    """Reads the boxes on a thread (status line), then sync_extract again."""
    job = getattr(app, "_box_reading", None)
    if job is not None and job["lm"] is lm and not job["finished"]:
        job["again"] = True  # Shapes changed meanwhile: looked at again when this read ends.
        return
    chain, mkey = chain_of(app), map_key(app.loaded_map)
    job = app._box_reading = {"lm": lm, "done": 0, "total": 1, "got": {}, "error": None, "finished": False,
                              "cancel": False, "again": False}

    def run():
        try:
            for b in boxes:
                job["got"][box_key(b)] = gather_box(lm, b, cancel=lambda: job["cancel"], chain=chain,
                                                    progress=lambda d, n: job.update(done=d, total=max(n, 1)))
        except BaseException as e:
            job["error"] = e
        job["finished"] = True

    def poll():
        if not job["finished"]:
            app.busy(tr("extract.reading", pct=int(100 * job["done"] / job["total"])))
            app.after(100, poll)
            return
        if getattr(app, "_box_reading", None) is job:  # A newer read's record is left alone.
            app._box_reading = None
        app.busy(None)
        if app.loaded is lm and job["error"] is None and mkey != map_key(app.loaded_map):
            sync_extract(app)  # Map changed while it read: read again.
            return
        if job["again"] and app.loaded is lm and job["error"] is None:  # Shapes changed while it read: sync again with
        # what it got.
            lm._taken.update(job["got"])
            sync_extract(app)
            return
        if app.loaded is not lm or job["error"] is not None:
            if isinstance(job["error"], MemoryError):
                messagebox.showerror(tr("app.spiderweb_2"), tr("big_ask.out_of_memory"), parent=app)
            return
        lm._taken.update(job["got"])
        sync_extract(app, job["got"])
    threading.Thread(target=run, daemon=True, name="read extracted boxes").start()
    poll()


def stop_extract(app):
    """Stops an Extract still reading (Esc / another project); True if one was."""
    job = getattr(app, "_extracting", None)
    if job:
        job["cancel"] = True
    return bool(job)


def extract_loaded(app):
    """Right-click Extract loaded notes: reads on a thread, then asks."""
    if not can_extract(app):
        return
    if getattr(app, "_extracting", None):
        app.status.config(text=tr("extract.busy"))
        return
    lm = app.loaded
    order, faint = shown_tracks(app, lm)
    if order is not None and TRACK_FADE[0] == 0:  # Tracks picked behind drawn at 0 % are not seen, so not taken.
        order = [n for n in order if n not in faint]
    tracks = sorted(n for n in order if lm.tracks[n].notes) if order is not None else [
        n for n, t in enumerate(lm.tracks) if t.notes]  # order = every track when dragged; empty tracks left out.
    boxes = boxes_now(app)
    if not boxes:
        return
    if not tracks:
        app.status.config(text=tr("extract.no_tracks"))
        return
    # Parts / Ch rows shown: only their shown channels; tracks picked behind go whole.
    new = box_list(boxes, shown_groups(app, tracks))
    if any(boxes_meet(a, b) for a in new for b in hidden_boxes(app)):
        messagebox.showerror(tr("app.spiderweb_2"), tr("extract.overlap"), parent=app)
        return
    job = app._extracting = {"done": 0, "total": 1, "got": None, "error": None, "finished": False, "cancel": False}
    chain, mkey = chain_of(app), map_key(app.loaded_map)

    def run():
        try:
            got = job["got"] = []
            for b in new:  # All boxes together stop soon after EXTRACT_MOST; finish refuses it.
                got.append(gather_box(lm, b, cancel=lambda: job["cancel"], chain=chain, most=EXTRACT_MOST - sum(
                    len(g["s"]) for g in got), progress=lambda d, n: job.update(done=d, total=max(n, 1))))
                if sum(len(g["s"]) for g in got) > EXTRACT_MOST:
                    break
        except BaseException as e:
            job["got"] = None
            job["error"] = e
        job["finished"] = True

    def poll():
        if not job["finished"]:
            app.busy(tr("extract.reading", pct=int(100 * job["done"] / job["total"])))
            app.after(100, poll)
            return
        app._extracting = None
        app.busy(None)
        e = job["error"]
        if isinstance(e, Cancelled) or app.loaded is not lm:
            return
        if isinstance(e, (OSError, MidiError)):
            messagebox.showerror(tr("app.spiderweb_2"), tr("load.export_gone", path=lm.path), parent=app)
            return
        if isinstance(e, MemoryError):
            messagebox.showerror(tr("app.spiderweb_2"), tr("big_ask.out_of_memory"), parent=app)
            return
        if e is not None:
            raise e
        if mkey != map_key(app.loaded_map):  # Time signature changed while it read: the notes are for the old one, so
        # dropped.
            return
        finish(app, lm, new, job["got"])
    threading.Thread(target=run, daemon=True, name="extract loaded notes").start()
    poll()


def finish(app, lm, new, got):
    """Asks, then makes the Extract shape (one undo step)."""
    n = sum(len(g["s"]) for g in got)
    if n > EXTRACT_MOST:
        messagebox.showerror(tr("app.spiderweb_2"), tr("extract.too_many", n=f"{n:,}", most=f"{EXTRACT_MOST:,}"),
                             parent=app)
        return
    trk, s, e, lane, vel, on = (np.concatenate([g[k] for g in got]) for k in ("trk", "s", "e", "lane", "vel", "on"))
    if len(got) > 1:  # Overlapping Ctrl+drag boxes: each note once.
        _, first = np.unique(np.column_stack([trk, on]), axis=0, return_index=True)
        first.sort()
        trk, s, e, lane, vel = (a[first] for a in (trk, s, e, lane, vel))
    n = len(s)
    if not n:
        app.status.config(text=tr("extract.none"))
        return
    # The shape's notes are the shown ones (time signature changes applied); hidden keeps the file's own places.
    chain = chain_of(app)
    s, e = shown(chain, s), shown(chain, e)
    action = "extract_big" if n > EXTRACT_ASK else "extract"  # Ticked apart: the slow warning still comes once.
    if action not in app.big_skip:
        text = trn("extract.ask", n, n=f"{n:,}") + (tr("extract.ask_many") if n > EXTRACT_ASK else "")
        go, skip = big_ask.dialog(app, tr("app.spiderweb_2"), text, False, yes=tr("extract.yes"),
                                  no=tr("tracks.clash_cancel"))
        if not go:
            return
        if skip:
            app.big_skip.add(action)
    if app.loaded is not lm or any(boxes_meet(a, b) for a in new for b in hidden_boxes(app)):
        # An undo while it read may have brought back an Extract of the same notes.
        if app.loaded is lm:
            messagebox.showerror(tr("app.spiderweb_2"), tr("extract.overlap"), parent=app)
        return
    ch = lane >> 8
    # Notes stay in the file's track they came from, each on its own channel (user 2026-10-26: they came out sorted by
    # channel and the file's order and names were lost); one colour per (track, channel).
    pairs, colour = np.unique(trk * 16 + ch, return_inverse=True)
    scale = app.ppq / lm.ppq  # Scale is 1 unless the project's PPQ differs from the file's.
    rows = np.column_stack([np.rint(s * scale), np.maximum(1, np.rint((e - s) * scale)), lane & 255, vel,
                            colour.ravel()]).astype(np.int64)
    sh = notes_shape(rows, app.ppq, tr("extract.name"))
    sh.update(own_slots=True, held=True, into=[FILE0 + int(p) // 16 for p in pairs],
              into_ch=[int(p) % 16 for p in pairs], into_home=[FILE0 + int(p) // 16 for p in pairs])
    groups = box_groups(new)  # Groups: each part / Ch row's channels, the tracks behind them whole.
    # Fingerprint of the notes as made: the export keeps the file's bytes while they match (user 2026-10-26).
    sig = notes_sig(np.column_stack([rows[:, 0], rows[:, 0] + rows[:, 1], rows[:, 2], rows[:, 3],
                                     own_slots_of(pairs)[colour.ravel()]]))
    sh["extract"] = dict(groups[0], sig=sig) if len(groups) == 1 else groups
    found = {box_key(b): g for b, g in zip(new, got)}
    app.push_undo(name=tr("extract.step"))
    app.shapes.append(sh)
    sync_extract(app, found)  # Already read: hidden at once.
    app.select(len(app.shapes) - 1)
    app.shapes_changed()
    app.status.config(text=trn("extract.done", n, n=f"{n:,}"))


BOX_RING_MOST = 200_000  # Most loaded notes outlined in a kept box (measured: 0.15 s a zoom step at 200k); past it the
# status line counts them instead.


def box_notes(app):
    """Notes Delete loaded notes would take -> (starts, ends, keys) in project ticks for the red outline (user
    2026-10-26: like shapes); None while reading, if none, or past BOX_RING_MOST."""
    lm = app.loaded
    if not can_extract(app) or getattr(app.roll, "drag", None):
        return None
    tracks = delete_tracks(app, lm)
    boxes = boxes_now(app) if tracks else []
    if not boxes:
        return None
    groups = shown_groups(app, tracks)
    key = (id(lm), lm.hide_ver, tuple(map(tuple, boxes)), repr(groups), app.ppq, map_key(app.loaded_map))
    chain = chain_of(app)
    job = getattr(app, "_box_notes", None)
    if job is not None and job["key"] == key:
        return job["cols"]
    if job is not None:
        job["cancel"] = True
    job = app._box_notes = {"key": key, "cols": None, "cancel": False, "finished": False, "many": 0}
    new = box_list(boxes, groups)
    scale = app.ppq / lm.ppq

    def run():
        try:
            got, n = [], 0
            for b in new:
                got.append(gather_box(lm, b, cancel=lambda: job["cancel"], most=BOX_RING_MOST - n, chain=chain))
                n += len(got[-1]["s"])
                if n > BOX_RING_MOST:
                    break
            if n > BOX_RING_MOST:
                job["many"] = n
            elif n:
                s, e, lane = (np.concatenate([g[k] for g in got]) for k in ("s", "e", "lane"))
                s, e = shown(chain, s), shown(chain, e)  # Outline drawn where the notes are shown.
                job["cols"] =(np.rint(s * scale).astype(np.int64), np.rint(e * scale).astype(np.int64),
                               (lane & 255).astype(np.int64))
        except BaseException:  # Stopped or file changed: no outline.
            job["cols"] = None
        job["finished"] = True

    def poll():
        if not job["finished"]:
            app.after(50, poll)
            return
        if getattr(app, "_box_notes", None) is job and not job["cancel"]:
            if job["many"]:
                app.status.config(text=tr("delete_loaded.many", n=f"{BOX_RING_MOST:,}"))
            app.roll.request_redraw()
    threading.Thread(target=run, daemon=True, name="loaded notes in the box").start()
    app.after(50, poll)
    return None


def delete_tracks(app, lm):
    """Tracks Delete loaded notes takes (user 2026-10-26: the highlighted track only; none highlighted = every track).
    Damaged tracks never."""
    cur = app.track_list.current
    whole = [n for n, t in enumerate(lm.tracks) if t.notes and n < len(lm.mf.tracks) and lm.mf.tracks[n].whole]
    if cur is None:
        return whole
    # Parts / Ch rows shown: their tracks (shown_groups picks the channels).
    return sorted(n for n in app.track_list.shown_files() if n in whole)


def shown_groups(app, tracks):
    """Tracks -> [(track numbers, channels; [] = all)]: tracks with parts / Ch rows shown get only those channels, the
    rest whole."""
    tl = getattr(app, "track_list", None)
    files = tl.shown_files() if tl is not None else {}
    by = {}
    for n in tracks:
        by.setdefault(tuple(files.get(n, ())), []).append(n)
    return [(ts, list(cs)) for cs, ts in by.items()]


def box_list(boxes, groups):
    """Kept boxes x shown_groups -> Extract box dicts."""
    return [{"t0": a, "t1": b, "k0": c, "k1": d, "tracks": ts, **({"chans": cs} if cs else {})}
            for ts, cs in groups for a, b, c, d in boxes]


def shown_chans(app):
    """Channels the highlighted loaded row takes: only what the piano roll shows; [] = every channel."""
    tl = getattr(app, "track_list", None)
    got = tl.shown_file() if tl is not None else None
    return got[1] if got is not None else []


def delete_loaded(app, shapes_too=False):
    """Delete loaded notes (right-click in a kept box; the Delete key also takes the selected shapes, one undo step).
    Notes in the boxes are hidden with no shape (app.deleted). No question asked (user). A box over a kept Extract is
    refused."""
    lm = app.loaded
    gone = set(app.sels) if shapes_too else set()
    tracks = delete_tracks(app, lm) if can_extract(app) else []
    boxes = boxes_now(app) if tracks else []
    if not boxes:
        if gone:
            app.delete_selected()
        elif can_extract(app):
            app.status.config(text=tr("delete_loaded.none"))
        return
    if getattr(app, "_extracting", None):
        app.status.config(text=tr("extract.busy"))
        return
    new = box_list(boxes, shown_groups(app, tracks))
    staying = shape_boxes([sh for i, sh in enumerate(app.shapes) if i not in gone])
    if any(boxes_meet(a, b) for a in new for b in staying):
        messagebox.showerror(tr("app.spiderweb_2"), tr("delete_loaded.overlap"), parent=app)
        return
    step = None
    if gone:  # Delete key: shapes go at once; a selected Extract's notes return to the file first. Ctrl+Z mid-read
        # undoes it.
        app.roll.end_typing()  # First: refreshes the panel, which must still see the old shapes.
        app.push_undo(name=tr("app.delete"))
        for i in sorted(gone, reverse=True):
            del app.shapes[i]
        app.select_many([], None)
        app.shapes_changed()
        step = app.undo_stack[-1]
    job = app._extracting = {"done": 0, "total": 1, "got": None, "error": None, "finished": False, "cancel": False}
    chain, mkey = chain_of(app), map_key(app.loaded_map)

    def run():
        try:
            job["got"] = [gather_box(lm, b, cancel=lambda: job["cancel"], chain=chain,
                                     progress=lambda d, n: job.update(done=d, total=max(n, 1))) for b in new]
        except BaseException as e:
            job["error"] = e
        job["finished"] = True

    def poll():
        if not job["finished"]:
            app.busy(tr("extract.reading", pct=int(100 * job["done"] / job["total"])))
            app.after(100, poll)
            return
        app._extracting = None
        app.busy(None)
        e = job["error"]
        if isinstance(e, Cancelled) or app.loaded is not lm:
            return
        if isinstance(e, (OSError, MidiError)):
            messagebox.showerror(tr("app.spiderweb_2"), tr("load.export_gone", path=lm.path), parent=app)
            return
        if isinstance(e, MemoryError):
            messagebox.showerror(tr("app.spiderweb_2"), tr("big_ask.out_of_memory"), parent=app)
            return
        if e is not None:
            raise e
        if mkey != map_key(app.loaded_map):  # Time signature changed while it read: dropped.
            return
        finish_delete(app, lm, new, job["got"], step)
    threading.Thread(target=run, daemon=True, name="delete loaded notes").start()
    poll()


def finish_delete(app, lm, new, got, step=None):
    """Boxes read -> notes hidden in one undo step: step (the Delete key's, if it is still the newest) or a new one."""
    if step is not None and (not app.undo_stack or app.undo_stack[-1][0] is not step[0]):  # A step renamed in place
        # still counts as the same one.
        return
    old = {int(t) * (1 << 40) + int(o) for t, o in zip(lm.h_trk.tolist(), lm.h_on.tolist())}
    taken = {int(t) * (1 << 40) + int(o) for g in got for t, o in zip(g["trk"].tolist(), g["on"].tolist())}
    n = len(taken - old)  # Notes already hidden (e.g. a box over an earlier delete) are not counted.
    if not n:
        if step is None:
            app.status.config(text=tr("delete_loaded.none"))
        return
    if step is None:
        app.roll.end_typing()  # First: refreshes the panel, which must still see the old shapes.
        app.push_undo(name=tr("delete_loaded.step"))
    if n:
        app.deleted = app.deleted + box_groups(new)
    sync_extract(app, {box_key(b): g for b, g in zip(new, got)})
    app.roll.box_kept = None  # The box goes with its notes, like shapes in it deleted (undo brings it back; user).
    app.shapes_changed()
    app.roll.request_redraw()
    if n:
        app.status.config(text=trn("delete_loaded.done", n, n=f"{n:,}"))
