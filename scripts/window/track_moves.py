"""Moving notes in the track list (Draw into a track group E, like Domino's): the notes STARTING inside the list's
Select boxes (rows x time) dragged to other tracks and / or in time, or copied (Ctrl). A shape wholly inside moves
as it is (its colours laid on the tracks as far down as it moved); a shape only partly inside is cut there: both
parts become plain notes (like Lasso's cut drawn art), the part inside moves. Every moved shape is laid on the
tracks it lands on, whatever they are (yours = inside it, Spiderweb's = pinned there, a loaded MIDI's = drawn into
it), so it never bounces to other tracks afterwards."""

import copy
import threading
from tkinter import messagebox

import numpy as np

from files.lang import tr, trn
from files.midi_read import Cancelled, MidiError
from files.own_tracks import FILE0, HAND, key_track
from notes.basics import edge_tick
from notes.custom import notes_shape
from notes.engine import slot_track_channel, track_ids
from notes.loaded import (EXTRACT_MOST, box_groups, box_key, boxes_meet, drop_extract, extract_groups, gather_box,
                          held_extract)
from notes.loaded_shown import chain_of, map_key, shown
from window.load_extract import hidden_boxes, sync_extract


def row_entry(app, s):
    """Track list row's id as a placed_on entry: yours = id, Spiderweb's = -1 - slot, loaded track n = FILE0 + n (None
    if damaged)."""
    if s >= HAND:
        return s - HAND
    if s < 0:
        n, lm = key_track(-1 - s), app.loaded
        whole = lm is None or n >= len(lm.mf.tracks) or lm.mf.tracks[n].whole
        return FILE0 + n if whole else None
    return -1 - s


def boxed(app, boxes, notes=None):
    """Mask of the notes (default app.rendered) starting inside the boxes; a ruler band = every row."""
    r, ppq = (app.rendered, app.ppq) if notes is None else (notes, app.ppq)
    rows = app.track_list.note_rows() if notes is None else app.track_list.rows_of(notes[:, 4])
    out = np.zeros(len(r), bool)
    for b in boxes:
        a, z = edge_tick(b["t0"], ppq), edge_tick(b["t1"], ppq)
        m = (r[:, 0] >= a) & (r[:, 0] < z) & (rows >= 0)
        if b["rows"] is not None:
            m &= (rows >= b["rows"][0]) & (rows <= b["rows"][1])
        out |= m
    return out


def colour_rows(app, sh, mine):
    """Track list row per colour of a shape: laid ones by their list, others by where most of each colour's notes
    are."""
    from window.app import placed_on
    tl = app.track_list
    if placed_on(sh, app.own_channels()):
        slots = app.laid_slots(sh)
    else:
        slots = app.colour_slots(sh, mine)
    return [tl.row_of_id(v) for v in track_ids(np.array(slots, np.int64)).tolist()]


def lay_on(app, sh, rows):
    """Lays sh on the list rows, colour k on rows[k]."""
    from window.app import keep_home
    tl = app.track_list
    ids = tl.tracks()
    entries = [row_entry(app, int(ids[r])) for r in rows]
    keep_home(sh)  # Extract colours on other tracks keep those tracks' channels.
    for key in ("cols", "into_gap", "into_rest", "into_new", "slots10"):
        sh.pop(key, None)
    sh["into"] = entries
    use10 = app.picture_use10
    if any(v < 0 for v in entries):  # fit_into's channel rule: drum channel 9 on pinned tracks.
        sh["slots10"] = bool(use10) and any(slot_track_channel(-1 - v, use10)[1] == 9 for v in entries if v < 0)




def move_boxed(app, boxes, dt, drow, copying=False, tempo=None):
    """Moves (copies, if copying) the notes in the boxes by dt beats and drow rows; one undo step."""
    return box_job(app, boxes, "copy" if copying else "move", dt, drow, tempo=tempo)


def has_notes(app, boxes):
    """True if the boxes hold any notes, ours or a loaded MIDI's."""
    return bool(boxes) and (bool(boxed(app, boxes).any()) or bool(loaded_boxes(app, boxes)))


def tempo_only(app, kind, tempo, dt=0.0):
    """box_job for boxes holding only Conductor changes; tempo = {"spans", "clip"}."""
    from window import track_tempo
    spans, clip = tempo["spans"], tempo["clip"]
    if kind in ("clip", "cut"):
        if clip is None:
            app.status.config(text=tr("tracks.tempo_empty"))
            return False
        clip["n"] = app.copy_stamp()  # newer than the shapes copied
        app.tempo_clip = clip
        n = track_tempo.count(clip)
        app.status.config(text=trn("tracks.tempo_copied", n, n=n))
        app.drop_own_copy()  # drops Spiderweb's older clipboard copy
        if app.copy_domino.get():
            app.tempo_to_domino(clip, quiet=True)
        if kind == "clip":
            return True
    if clip is None or not track_tempo.changes(app, spans):  # no changes here: nothing to delete or move
        app.status.config(text=tr("tracks.tempo_empty"))
        return False
    names = {"cut": "app.cut", "delete": "tracks.tempo_delete_step", "move": "tracks.tempo_move_step",
             "copy": "tracks.tempo_copy_step"}
    name = tr(names[kind])
    app.push_undo(name=name)
    if kind in ("cut", "delete"):
        track_tempo.empty(app, spans, name)
    elif "why" in (track_tempo.move(app, spans, dt, kind == "copy", name) or {}):
        return False  # cancelled or refused: step taken back, boxes stay
    tl = app.track_list
    if kind in ("cut", "delete"):
        tl.boxes = []
    else:
        tl.boxes = [dict(b, t0=b["t0"] + dt, t1=b["t1"] + dt) for b in tl.boxes]
    tl.request_redraw()
    return True


def box_job(app, boxes, kind, dt=0.0, drow=0, extra=None, tempo=None):
    """Does kind on the list's boxes: move, copy, clip, cut, delete, remove (extra = {ids, own, files}); loaded notes
    moved = an Extract (user 2026-10-26); False if nothing was done."""
    from window.app import can_go_in
    app.colour_edit_leave()  # finish an open colour edit first (cut / copy take the whole result)
    r = app.rendered
    inside = boxed(app, boxes)
    owners = np.unique(r[inside, 5]).tolist()
    order = np.argsort(r[:, 5], kind="stable")
    whose = r[order, 5]
    for i in owners:  # not every shape kind can be laid on tracks or cut
        a, z = np.searchsorted(whose, [i, i + 1])
        if not can_go_in(app.shapes[i]) and (kind in ("move", "copy") or not inside[order[a:z]].all()):
            app.status.config(text=tr("tracks.box_cant"))
            return False
    # Remove Track: a loaded MIDI's tracks go whole, unread; app.file_gone hides them from drawing, playing and export.
    files = loaded_boxes(app, boxes) if kind != "remove" else []
    if not files:
        if not inside.any() and kind != "remove":
            if tempo is not None:  # only Conductor changes in the boxes
                return tempo_only(app, kind, tempo, dt)
            app.status.config(text=tr("tracks.box_empty"))
            return False
        return finish_job(app, boxes, kind, dt, drow, extra=extra, tempo=tempo)
    if getattr(app, "_extracting", None):
        app.status.config(text=tr("extract.busy"))
        return False
    lm = app.loaded
    job = app._extracting = {"done": 0, "total": 1, "got": None, "error": None, "finished": False, "cancel": False}
    chain, mkey = chain_of(app), map_key(app.loaded_map)  # boxes are in shown ticks (loaded_shown)

    def run():
        try:
            got = job["got"] = []
            for b in files:
                got.append(gather_box(lm, b, cancel=lambda: job["cancel"], chain=chain, most=EXTRACT_MOST - sum(
                    len(g["s"]) for g in got), progress=lambda d, n: job.update(done=d, total=max(n, 1))))
                if sum(len(g["s"]) for g in got) > EXTRACT_MOST:
                    break
        except BaseException as e:  # re-raised by poll()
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
        if mkey != map_key(app.loaded_map):  # time signature changed while reading: stale read
            return
        got = job["got"]
        n = sum(len(g["s"]) for g in got)
        if n > EXTRACT_MOST:
            messagebox.showerror(tr("app.spiderweb_2"), tr("extract.too_many", n=f"{n:,}",
                                                          most=f"{EXTRACT_MOST:,}"), parent=app)
            return
        if any(boxes_meet(a, b) for a in files for b in hidden_boxes(app)):  # an undo during the read brought these
        # notes back: stop
            return
        if not n and not boxed(app, boxes).any() and kind != "remove":
            if tempo is not None:
                tempo_only(app, kind, tempo, dt)
                return
            app.status.config(text=tr("tracks.box_empty"))
            return
        finish_job(app, boxes, kind, dt, drow, lm, files, got if n else [], extra, tempo)
    threading.Thread(target=run, daemon=True, name="loaded notes in the track list's box").start()
    poll()
    return True


def finish_job(app, boxes, kind, dt, drow, lm=None, files=(), got=(), extra=None, tempo=None):
    """Finishes box_job once loaded notes are read; got = per box of files; tempo = {"spans", "clip"}, same undo
    step."""
    if kind in ("clip", "cut"):
        clip_boxed(app, boxes, loaded_shape(app, lm, files, got, True) if got else None,
                   tempo["clip"] if tempo is not None else None)
        if kind == "clip":
            return True
    if kind == "remove":
        name = tr("tracks.remove_step" if len(extra["ids"]) == 1 else "tracks.remove_many_step")
        return delete_boxed(app, boxes, lm, files, got, name, extra)
    if kind in ("cut", "delete"):
        return delete_boxed(app, boxes, lm, files, got, tr("app.cut" if kind == "cut" else "tracks.box_delete_step"),
                            tempo=tempo)
    app.roll.end_typing()
    name = tr("tracks.box_copy_step" if kind == "copy" else "tracks.box_move_step")
    app.push_undo(name=name)
    fresh = []
    if got:
        app.shapes.append(loaded_shape(app, lm, files, got, kind == "copy"))
        fresh.append(len(app.shapes) - 1)
        if kind == "move":
            sync_extract(app, {box_key(b): g for b, g in zip(files, got)})
        app.shapes_changed()
    done = move_now(app, boxes, dt, drow, kind == "copy", fresh)
    if done and tempo is not None and tempo["clip"] is not None:
        from window import track_tempo
        if "why" in (track_tempo.move(app, tempo["spans"], dt, kind == "copy", name) or {}):
            app.track_list.request_redraw()  # cancelled or refused: the whole copy is taken back, notes too; undo puts
            # the boxes back
            return False
    return done


def loaded_boxes(app, boxes):
    """The loaded notes in the boxes as Extract boxes (shown ticks), less hidden ones."""
    lm = app.loaded
    if lm is None or getattr(lm, "changed", False):
        return []
    tl = app.track_list
    ids = tl.tracks()
    out = []
    for b in boxes:
        rows = range(len(ids)) if b["rows"] is None else range(b["rows"][0], b["rows"][1] + 1)
        # a part's row: only its channels; one box per channel set
        by = {}
        for n, chans in tl.rows_chans(rows).items():
            if n < len(lm.tracks) and lm.tracks[n].notes and n < len(lm.mf.tracks) and lm.mf.tracks[n].whole:
                by.setdefault(tuple(chans), []).append(n)
        t0, t1 = max(0, edge_tick(b["t0"], lm.ppq)), edge_tick(b["t1"], lm.ppq)
        for chans, tracks in by.items():
            if t1 > t0:
                out.append({"t0": t0, "t1": t1, "k0": 0, "k1": lm.keys - 1, "tracks": sorted(tracks),
                            **({"chans": list(chans)} if chans else {})})
    for h in hidden_boxes(app):
        out = [p for x in out for p in carve(x, h)]
    return out


def carve(box, hole):
    """Box minus hole (box fields: t0..t1 - 1 note-on ticks, k0..k1 keys, tracks): the boxes left, none overlapping
    hole."""
    if not boxes_meet(box, hole):
        return [box]
    out = []
    both = [t for t in box["tracks"] if t in hole["tracks"]]
    others = [t for t in box["tracks"] if t not in hole["tracks"]]
    if others:
        out.append(dict(box, tracks=others))
    # channels the hole doesn't touch stay whole; the carving is of the shared ones
    mine, its = set(box.get("chans") or range(16)), set(hole.get("chans") or range(16))
    if mine - its:
        out.append(dict(box, tracks=both, chans=sorted(mine - its)))
    if mine & its != set(range(16)):
        box = dict(box, chans=sorted(mine & its))
    if box["t0"] < hole["t0"]:
        out.append(dict(box, tracks=both, t1=hole["t0"]))
    if hole["t1"] < box["t1"]:
        out.append(dict(box, tracks=both, t0=hole["t1"]))
    mid = dict(box, tracks=both, t0=max(box["t0"], hole["t0"]), t1=min(box["t1"], hole["t1"]))
    if box["k0"] < hole["k0"]:
        out.append(dict(mid, k1=hole["k0"] - 1))
    if hole["k1"] < box["k1"]:
        out.append(dict(mid, k0=hole["k1"] + 1))
    return out


def loaded_shape(app, lm, files, got, copying):
    """Loaded notes read as one shape on their own tracks and channels; an Extract unless copying."""
    trk, s, e, lane, vel, on = (np.concatenate([g[k] for g in got]) for k in ("trk", "s", "e", "lane", "vel", "on"))
    if len(got) > 1:  # each note once
        _, first = np.unique(np.column_stack([trk, on]), axis=0, return_index=True)
        first.sort()
        trk, s, e, lane, vel = (a[first] for a in (trk, s, e, lane, vel))
    chain = chain_of(app)  # shape notes in shown ticks (visual time signature)
    s, e = shown(chain, s), shown(chain, e)
    pairs, colour = np.unique(trk * 16 + (lane >> 8), return_inverse=True)
    scale = app.ppq / lm.ppq
    rows = np.column_stack([np.rint(s * scale), np.maximum(1, np.rint((e - s) * scale)), lane & 255, vel,
                            colour.ravel()]).astype(np.int64)
    sh = notes_shape(rows, app.ppq, tr("extract.name"))
    sh.update(own_slots=True, held=True, into=[FILE0 + int(p) // 16 for p in pairs],
              into_ch=[int(p) % 16 for p in pairs], into_home=[FILE0 + int(p) // 16 for p in pairs])
    if not copying:
        sh["extract"] = box_groups(files)
    return sh


def plans_of(app, boxes, drow):
    """Per shape with notes in the boxes: (index, wholly inside, its notes in the box, rows + drow); None if a row is
    missing."""
    tl = app.track_list
    r = app.rendered
    rows = tl.note_rows()
    inside = boxed(app, boxes)
    order = np.argsort(r[:, 5], kind="stable")
    whose = r[order, 5]
    entries = [row_entry(app, int(s)) for s in tl.tracks()]
    plans = []
    for i in np.unique(r[inside, 5]).tolist():
        a, z = np.searchsorted(whose, [i, i + 1])
        at = order[a:z]
        m = inside[at]
        whole = bool(m.all())
        if whole:
            got = colour_rows(app, app.shapes[i], r[at])
        else:  # a part: one row per colour, in order
            key = r[at, 4][m]
            if app.in_own_track(app.shapes[i]):  # laid on our tracks: colour = the track's place in the list
                place = {s: k for k, s in reversed(list(enumerate(app.laid_slots(app.shapes[i]))))}
                key = np.array([place.get(int(s), 0) for s in key.tolist()], np.int64)
            _, first = np.unique(key, return_index=True)
            got = rows[at][m][first].tolist()
        if any(g is None or not 0 <= g + drow < len(entries) or entries[g + drow] is None for g in got):
            return None
        plans.append((i, whole, m, [g + drow for g in got]))
    return plans


def parts_of(app, i, m):
    """Shape i cut by mask m: (part inside, rest) as plain notes, None when empty; both keep a loaded Extract's
    notes."""
    ex = held_extract(app.shapes[i])
    # the rest keeps notes past the keys / before beat 0
    piece, rest = (app.plain_copies({i}, moved=lambda rr, keep=keep: rr[keep], kept_after=after).get(i)
                   for keep, after in ((m, False), (~m, True)))
    for p in (piece, rest):
        if ex and p is not None:
            p["extract"] = copy.deepcopy(ex)
    return piece, rest


def move_now(app, boxes, dt, drow, copying=False, fresh=()):
    """Moves / copies the notes once they are all ours (undo step already made); fresh = new shapes of loaded notes,
    moved, never copied."""
    tl = app.track_list
    plans = plans_of(app, boxes, drow)
    if plans is None:  # takes the step back; redo steps as before
        app.forget_newest_step()
        app.status.config(text=tr("tracks.box_cant"))
        return False
    cut, moved, extra = 0, [], []
    for i, whole, m, to in plans:
        sh = app.shapes[i]
        if whole:
            copied = copying and i not in fresh
            piece = copy.deepcopy(sh) if copied else sh
            if copied:
                drop_extract(piece)  # a copy hides no loaded notes
                extra.append(piece)
            else:
                moved.append(i)
        else:
            piece, rest = parts_of(app, i, m)
            if piece is None:
                continue
            if copying:
                drop_extract(piece)
            elif rest is not None:
                app.shapes[i] = rest
            extra.append(piece)
            cut += not copying
        piece["pts"] = [[b + dt, p] for b, p in piece["pts"]]
        lay_on(app, piece, to)
    first = len(app.shapes)
    app.shapes.extend(extra)
    picked = moved + list(range(first, len(app.shapes)))
    app.select_many(picked, picked[-1] if picked else None)
    # boxes follow the tracks they landed on
    ids = tl.tracks()

    def end_id(r):  # the Conductor row (-1) stays itself
        return r if r < 0 else int(ids[r + drow])
    ends = [None if b["rows"] is None else (end_id(b["rows"][0]), end_id(b["rows"][1])) for b in tl.boxes]
    app.shapes_changed()
    old_boxes = tl.boxes

    def boxes_on():  # runs once the notes exist (App.after_notes)
        boxes = []
        for b, e in zip(old_boxes, ends):
            rows = None
            if e is not None:
                got = [r if r < 0 else tl.row_of_id(s) for r, s in zip(b["rows"], e)]
                rows = tuple(sorted(got)) if None not in got else (b["rows"][0] + drow, b["rows"][1] + drow)
            boxes.append(dict(b, t0=b["t0"] + dt, t1=b["t1"] + dt, rows=rows))
        tl.boxes = boxes
        tl.tracks()  # keeps the boxes inside the rows there are
        tl.request_redraw()
    app.after_notes(boxes_on)
    if cut:
        app.status.config(text=trn("tracks.box_cut", cut, n=cut))
    return True


def clip_boxed(app, boxes, loaded=None, tempo=None):
    """Copies the notes in the boxes to the clipboard, colour rows relative to the first; tempo = Conductor changes
    copied along."""
    tl = app.track_list
    plans = plans_of(app, boxes, 0) or []
    pieces, rows = [], []
    for i, whole, m, to in plans:
        if whole:
            piece = copy.deepcopy(app.shapes[i])
        else:
            piece = parts_of(app, i, m)[0]
            if piece is None:
                continue
        drop_extract(piece)
        pieces.append(piece)
        rows.append(to)
    if loaded is not None:
        pieces.append(loaded)
        rows.append([tl.row_of_id(FILE0 - 1 - v) for v in loaded["into"]])
    if not pieces:
        if tempo is not None:
            return tempo_only(app, "clip", {"spans": [], "clip": tempo})
        app.status.config(text=tr("tracks.box_empty"))
        return False
    first = min(min(r) for r in rows)
    for piece, r in zip(pieces, rows):
        for key in ("into_gap", "into_rest", "into_new"):
            piece.pop(key, None)
        piece["cols"] = [v - first for v in r]
    app.put_clipboard(pieces, loaded=loaded is not None, tempo=tempo)
    return True


def delete_boxed(app, boxes, lm, files, got, name, extra=None, tempo=None):
    """Deletes the notes in the boxes as one undo step: whole shapes go, parts stay as plain notes."""
    tl = app.track_list
    plans = plans_of(app, boxes, 0) or []
    parts = {i: parts_of(app, i, m)[1] for i, whole, m, _ in plans if not whole}
    gone = {i for i, whole, _, _ in plans if whole} | {i for i, rest in parts.items() if rest is None}
    if not gone and not parts and not got and extra is None:
        if tempo is not None:
            return tempo_only(app, "delete", tempo)
        app.status.config(text=tr("tracks.box_empty"))
        return False
    app.roll.end_typing()
    app.push_undo(name=name)
    if tempo is not None and tempo["clip"] is not None:  # Conductor changes go in the same step
        from window import track_tempo
        track_tempo.empty(app, tempo["spans"], name)
    for i, rest in parts.items():
        if rest is not None:
            app.shapes[i] = rest
    # deleted Extract notes stay gone (user 2026-10-26); the piano roll's Delete still brings them back
    taken = [{"boxes": [list(b) for b in g["boxes"]], "tracks": list(g["tracks"]),
              **({"chans": list(g["chans"])} if g.get("chans") else {})}
             for i in gone for g in extract_groups(held_extract(app.shapes[i]))]
    for i in sorted(gone, reverse=True):
        del app.shapes[i]
    if taken:
        app.deleted = app.deleted + taken
    if got:
        app.deleted = app.deleted + box_groups(files)
        sync_extract(app, {box_key(b): g for b, g in zip(files, got)})
    if extra is not None:  # Remove Track: its tracks go too
        if extra["own"]:
            app.own_tracks = [t for t in app.own_tracks if t["id"] not in extra["own"]]
        if extra["files"]:
            app.file_gone = sorted(set(app.file_gone) | set(extra["files"]))
        if 0 in extra["ids"]:  # removing track 1: a new project's empty one doesn't come back (user 2026-10-26)
            app.start_track = False
        if tl.current is not None and tl.current in extra["ids"]:
            tl.current = None
        tl.selected -= set(extra["ids"])
    app.select_many([], None)
    tl.boxes = []
    app.shapes_changed()
    tl.request_redraw()
    return True
