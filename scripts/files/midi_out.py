"""Writes a standard MIDI file (format 1) by hand."""

import os
import struct
import threading

import numpy as np

from files.midi_bytes import vlq
from files.safefile import write_bytes
from files.own_tracks import among_file, plan
from files.speed import loops
from notes.engine import OWN0, auto_count, own_slot, slot_port, slot_ports, slot_track_channel

PPQ_WARN = 32767  # many MIDI programs can't open it; written anyway
MAX_DELTA = (1 << 28) - 1  # longest wait one event can hold (4-byte number)
MAX_TRACKS = 65535 - 1  # note tracks a file can hold (16-bit count; the tempo track takes one)
PIECE = 1 << 20  # events made per piece without the speed-ups
END = b"\x00\xFF\x2F\x00"
TRACK_WORKERS = 8  # tracks made side by side with the speed-ups
AHEAD_NOTES = 16_000_000  # most notes held in tracks made ahead (~64 bytes each while made, ~8 once made)
JOB_NOTES = 200_000
SORT_OWN_FROM = 1_000_000  # from this many notes the own loops sort the tracks (below: NumPy)


def track_events(notes, ch):
    """One track's note events as uint8 pieces, no end-of-track; ch: a channel or each note's; offs first on a shared
    tick."""
    n = len(notes)
    tick = np.empty(2 * n, np.int64)  # tick * 2, +1 on note-ons so offs sort first
    tick[0::2] = notes[:, 0] * 2 + 1
    tick[1::2] = notes[:, 1] * 2
    order = np.argsort(tick, kind="stable")  # one key (tick and on/off) sorts faster than three
    fast = loops()
    if fast is not None and np.ndim(ch) == 0:  # own loop writes all the bytes in one pass (~3x quicker)
        del tick
        return [fast.midi_events(np.ascontiguousarray(notes), np.arange(n), order, ch, MAX_DELTA)]
    # NumPy path in pieces: it makes many arrays per event
    return [_events(notes, order[at:at + PIECE], tick, int(tick[order[at - 1]] >> 1) if at else 0, ch)
            for at in range(0, 2 * n, PIECE)]


def own_events(cc, track_id):
    """A track's MIDI messages from cc (slot: [(tick, status, data...)], pasted notes' CC events, user 2026-10-29), all
    channels: (events in time order, their channels), or ([], [])."""
    got = [(e, c) for c in range(16) for e in cc.get(own_slot(track_id, c)) or () if e[1] is not None]
    got.sort(key=lambda g: g[0][0])  # stable: same-tick events keep their order
    return [e for e, _ in got], [c for _, c in got]


def note_inserts(notes, events=(), chans=()):
    """Notes (and own CC events) for a loaded MIDI's track, as midi_copy.Retime inserts: (ticks, event starts, bytes);
    offs first on a tick, CCs between offs and ons."""
    if len(events):
        items = [(int(s) * 3 + 2, bytes([0x90 | int(k) & 15, int(p), int(v)])) for s, _, p, v, k in notes[:, :5]]
        items += [(int(e) * 3, bytes([0x80 | int(k) & 15, int(p), 0])) for _, e, p, _, k in notes[:, :5]]
        for e, c in zip(events, chans):
            short = (e[1] & 0xE0) == 0xC0  # program change / channel pressure: one data byte
            items.append((e[0] * 3 + 1, bytes([e[1] | c, e[2]] if short else [e[1] | c, e[2], e[3]])))
        items.sort(key=lambda it: it[0])
        sizes = np.array([len(b) for _, b in items], np.int64)
        return (np.array([k // 3 for k, _ in items], np.int64), np.concatenate([[0], np.cumsum(sizes)]),
                np.frombuffer(b"".join(b for _, b in items), np.uint8))
    n = len(notes)
    tick = np.empty(2 * n, np.int64)
    tick[0::2] = notes[:, 0] * 2 + 1
    tick[1::2] = notes[:, 1] * 2
    order = np.argsort(tick, kind="stable")
    note, on = order >> 1, (order & 1) ^ 1
    data = np.empty((2 * n, 3), np.uint8)
    data[:, 0] = np.where(on == 1, 0x90, 0x80) | (notes[note, 4] & 15)
    data[:, 1] = notes[note, 2]
    data[:, 2] = notes[note, 3] * on
    return tick[order] >> 1, np.arange(2 * n + 1, dtype=np.int64) * 3, data.ravel()


def _events(notes, order, tick, last, ch):
    """Bytes for some of track_events' events; last: the tick before the first."""
    tick, on, note = tick[order] >> 1, (order & 1) ^ 1, order >> 1
    if np.ndim(ch):
        ch = ch[note]
    key = notes[note, 2]
    vel = notes[note, 3] * on
    return _encode(tick, np.where(on == 1, 0x90 | ch, 0x80 | ch), key, vel, last)


def cc_track(notes, ch, events, ev_ch=None):
    """track_events with other messages too (events: [(tick, status, d1, d2)], status without channel); on a tick: offs,
    messages, then ons (a note starts with the values set on its tick). ev_ch: each message's channel, else ch."""
    n = len(notes)
    # events with status None (Domino's own) are left out
    keep = [e[1] is not None for e in events]
    ev = np.asarray([e[:4] for e, k in zip(events, keep) if k], np.int64).reshape(-1, 4)
    ech = ch if ev_ch is None else np.asarray(ev_ch, np.int64)[np.array(keep, bool)] if len(keep) else 0
    tick = np.concatenate([notes[:, 1], ev[:, 0], notes[:, 0]])
    kind = np.repeat(np.arange(3), [n, len(ev), n])
    order = np.lexsort((kind, tick))
    status = np.concatenate([np.full(n, 0x80) | ch, ev[:, 1] | ech, np.full(n, 0x90) | ch])
    one = np.concatenate([notes[:, 2], ev[:, 2], notes[:, 2]])
    two = np.concatenate([np.zeros(n, np.int64), ev[:, 3], notes[:, 3]])
    status = status[order]
    short = (status & 0xE0) == 0xC0  # program change / channel pressure: one data byte
    return [_encode(tick[order], status, one[order], two[order], 0, short if short.any() else None)]


def _encode(tick, status, key, vel, last, short=None):
    """Events in time order as bytes with delta times from last; short: True for one-data-byte events (vel left out)."""
    delta = np.diff(tick, prepend=last)
    if len(delta) and delta.max() > MAX_DELTA:
        # waits past MAX_DELTA: empty text events (FF 01 00) every MAX_DELTA
        fill = np.maximum(delta - 1, 0) // MAX_DELTA
        last = np.cumsum(fill + 1) - 1  # where each real event lands
        delta, status, key, vel = (np.repeat(a, fill + 1) for a in (delta, status, key, vel))
        filler = np.ones(len(delta), bool)
        filler[last] = False
        delta[filler] = MAX_DELTA
        delta[last] -= fill * MAX_DELTA
        status[filler], key[filler], vel[filler] = 0xFF, 0x01, 0x00
        if short is not None:
            short = np.repeat(short, fill + 1) & ~filler
    if short is not None:
        return _encode_short(delta, status, key, vel, short)
    # variable-length delta: 7 bits a byte, top bit set on all but the last
    size = np.ones(len(delta), np.int64)
    for bits in (7, 14, 21):
        size += delta >= 1 << bits
    at = np.cumsum(size + 3) - (size + 3)
    out = np.zeros(int((size + 3).sum()), np.uint8)
    for k in range(int(size.max())):
        has = size > k
        left = size[has] - 1 - k
        out[at[has] + k] = (delta[has] >> (7 * left)) & 0x7F | np.where(left > 0, 0x80, 0)
    out[at + size] = status
    out[at + size + 1] = key
    out[at + size + 2] = vel
    return out


def _encode_short(delta, status, key, vel, short):
    """_encode's bytes when some events have one data byte; delta: the waits, fillers in."""
    width = np.where(short, 2, 3)
    size = np.ones(len(delta), np.int64)
    for bits in (7, 14, 21):
        size += delta >= 1 << bits
    at = np.cumsum(size + width) - (size + width)
    out = np.zeros(int((size + width).sum()), np.uint8)
    for k in range(int(size.max())):
        has = size > k
        left = size[has] - 1 - k
        out[at[has] + k] = (delta[has] >> (7 * left)) & 0x7F | np.where(left > 0, 0x80, 0)
    out[at + size] = status
    out[at + size + 1] = key
    full = ~short
    out[at[full] + size[full] + 2] = vel[full]
    return out


def empty_track(ch):
    """An empty track's events so editors show its channel (user 2026-10-17): channel prefix FF 20 + a note-off for key
    0 (sounds nothing; Domino reads only this)."""
    return bytes([0, 0xFF, 0x20, 1, ch, 0, 0x80 | ch, 0, 0])


def long_silences(notes, tick_map=None):
    """True if some track has a wait past MAX_DELTA. tick_map: the notes' ticks -> the file's (Keep timing)."""
    notes = np.asarray(notes, np.int64).reshape(-1, 6)
    if not len(notes):
        return False
    s, e = notes[:, 0], notes[:, 1]
    top = int(e.max()) if tick_map is None else int(tick_map(np.array([e.max()], np.int64))[0])
    if top <= MAX_DELTA:
        return False
    if tick_map is not None:
        s, e = tick_map(s), tick_map(e)
    # one sort, then a slice per track: a pass per track was slow with thousands of tracks
    order = np.argsort(notes[:, 4], kind="stable")
    slots = notes[order, 4]
    cuts = np.concatenate([[0], np.flatnonzero(slots[1:] != slots[:-1]) + 1, [len(slots)]])
    for a, b in zip(cuts[:-1].tolist(), cuts[1:].tolist()):
        rows = order[a:b]
        tick = np.sort(np.concatenate([s[rows], e[rows]]))
        if tick[0] > MAX_DELTA or np.diff(tick).max(initial=0) > MAX_DELTA:
            return True
    return False



def track_slots(notes, pad=True, least=0):
    """Slots written as tracks, in order: up to the last used (pad: empty ones too), or only the ones with notes; least:
    at least this many slots. Own tracks (OWN0) are not in here."""
    if not len(notes):
        return np.arange(least, dtype=np.int64)
    if pad:
        return np.arange(max(auto_count(notes[:, 4]), least), dtype=np.int64)
    slots = np.unique(np.asarray(notes[:, 4], np.int64))
    slots = slots[:np.searchsorted(slots, OWN0)]
    return slots if len(slots) >= least else np.arange(least, dtype=np.int64)


def own_compact(notes, own=(), floor=0, chans=False):
    """Own tracks' notes numbered past the automatic slots: (notes, auto slots, slots in all, {track id: slot}[, note
    channels]). floor: min auto slots; chans: one slot per own track (its channels as the 5th answer)."""
    autos = max(auto_count(notes[:, 4]), floor)
    if not len(notes) or notes[:, 4].max() < OWN0:
        return (notes, autos, autos, {}) + ((np.full(len(notes), -1, np.int64),) if chans else ())
    s = notes[:, 4]
    mine = s >= OWN0
    key = (s[mine] - OWN0) >> 4 << 4 if chans else s[mine] - OWN0  # channels of one track share a slot
    ids = np.unique(key)
    place = {t["id"]: k for k, t in enumerate(own)}
    ranked = sorted(range(len(ids)), key=lambda k: (place.get(int(ids[k]) >> 4, len(place)), k))
    new = np.empty(len(ids), np.int64)
    new[ranked] = autos + np.arange(len(ids))
    every = np.full(len(notes), -1, np.int64) if chans else None
    if chans:
        every[mine] = s[mine] & 15
    notes = notes.copy()
    notes[mine, 4] = new[np.searchsorted(ids, key)]
    at = {}
    for k, v in enumerate(ids.tolist()):  # several channels without chans: first slot only; own_parts holds the rest
        at.setdefault(int(v) >> 4, int(new[k]))
    return (notes, autos, autos + len(ids), at) + ((every,) if chans else ())


def own_parts(at, count):
    """{track id: its slots, one per channel} from at (own_compact's): each track's slots run from its first to the next
    track's first (Domino needs one channel per track: a folder goes out as one track per channel)."""
    firsts = sorted(at.values())
    after = dict(zip(firsts, firsts[1:] + [count]))
    return {i: list(range(s, after[s])) for i, s in at.items()}


def tempo_track(bpm, beats, tempo=None, sigs=None, keys=None):
    """The first track: tempo (us per beat, [(tick, us)] from the Tempo pane, tick 0 first), time signatures (sigs:
    [(tick, top, bottom power)], tick 0 first), keys (keys: [(tick, sharps -7..7, minor)])."""
    head = bytearray()
    tempo = tempo or [(0, round(60_000_000 / bpm))]
    sigs = sigs or [(0, beats, 2)]
    if len(tempo) + len(sigs) >= TRACK_ARRAYS_FROM:
        return _tempo_track_arrays(tempo, sigs, keys or ())
    events = sorted([(t, 1, bytes([0xFF, 0x58, 4, n, d, 24, 8])) for t, n, d in sigs]
                    + [(t, 0, b"\xFF\x51\x03" + int(us).to_bytes(3, "big")) for t, us in tempo]
                    + [(t, 2, bytes([0xFF, 0x59, 2, sf & 0xFF, int(mi)])) for t, sf, mi in keys or ()])
    last = 0
    for tick, _, data in events:
        delta = tick - last
        while delta > MAX_DELTA:
            head += vlq(MAX_DELTA) + b"\xFF\x01\x00"
            delta -= MAX_DELTA
        head += vlq(delta) + data
        last = tick
    head += vlq(0) + b"\xFF\x2F\x00"
    return head


TRACK_ARRAYS_FROM = 4096  # first tracks this many events or more are made with arrays (same bytes)
FILLER = bytes([0xFF, 0xFF, 0xFF, 0x7F, 0xFF, 0x01, 0x00])  # one wait of MAX_DELTA + an empty text event


def _table(rows, w):
    """Events as an (n, w) int64 table (tempo_file.Rows' own array when it has one)."""
    a = getattr(rows, "arr", None)
    return np.asarray(a if a is not None else list(rows), np.int64).reshape(-1, w)


TRACK_PIECE = 1 << 20  # events per piece of the first track: 17 M tempo changes at once took 2.9 GB


def _tempo_track_arrays(tempo, sigs, keys):
    """tempo_track's bytes made with arrays, for millions of events: a stretch of ticks at a time, all of a tick's
    events in one piece (their order needs it; TRACK_PIECE events per table)."""
    t, s, k = _table(tempo, 2), _table(sigs, 3), _table(keys, 3)
    tables = (t, s, k)
    if not all(len(x) < 2 or bool((x[1:, 0] >= x[:-1, 0]).all()) for x in tables):
        return bytearray(_track_bytes(t, s, k, 0)[0].tobytes()) + b"\x00\xFF\x2F\x00"  # unsorted input: made in one go
    ticks = [np.ascontiguousarray(x[:, 0]) for x in tables]
    pos, last, parts = [0, 0, 0], 0, []
    while any(p < len(x) for p, x in zip(pos, tables)):
        ahead = [int(tk[p + TRACK_PIECE]) for p, tk in zip(pos, ticks) if p + TRACK_PIECE < len(tk)]
        lo = min(int(tk[p]) for p, tk in zip(pos, ticks) if p < len(tk))
        upto = max(min(ahead), lo + 1) if ahead else None  # at least one tick a piece
        ends = [len(tk) if upto is None else int(np.searchsorted(tk, upto, "left")) for tk in ticks]
        got, last = _track_bytes(*(x[p:e] for x, p, e in zip(tables, pos, ends)), last)
        parts.append(got)
        pos = ends
    parts.append(np.array([0x00, 0xFF, 0x2F, 0x00], np.uint8))
    return bytearray().join(parts)


def _track_bytes(t, s, k, last):
    """_tempo_track_arrays' bytes for these events, no end-of-track; first wait from tick last. Returns (uint8 array,
    last tick)."""
    tick = np.concatenate([t[:, 0], s[:, 0], k[:, 0]])
    kind = np.repeat(np.array([0, 1, 2], np.int64), [len(t), len(s), len(k)])
    # sort keys: the bytes after each kind's fixed start (tempo's 3 bytes = the number)
    k1 = np.concatenate([t[:, 1], s[:, 1], k[:, 1] & 0xFF])
    k2 = np.concatenate([np.zeros(len(t), np.int64), s[:, 2], k[:, 2]])  # minor flag as 0 / 1
    order = np.lexsort((k2, k1, kind, tick))
    tick, kind, k1, k2 = tick[order], kind[order], k1[order], k2[order]
    if not len(tick):
        return np.zeros(0, np.uint8), last
    delta = np.diff(tick, prepend=last)
    fill = np.maximum(0, (delta - 1) // MAX_DELTA)  # empty text events before it, each a MAX_DELTA wait
    rest = delta - fill * MAX_DELTA
    vl = 1 + (rest >= 1 << 7) + (rest >= 1 << 14) + (rest >= 1 << 21)
    dl = np.array([6, 7, 5], np.int64)[kind]
    size = fill * len(FILLER) + vl + dl
    at = np.concatenate([[0], np.cumsum(size)])
    out = np.empty(int(at[-1]), np.uint8)
    if fill.any():  # one index list for all fillers, written a byte at a time (huge songs: ~7 fillers a bar)
        nf = int(fill.sum())
        place = np.repeat(at[:-1] - (np.cumsum(fill) - fill) * len(FILLER), fill)
        place += np.arange(0, nf * len(FILLER), len(FILLER), dtype=np.int64)
        for v in FILLER:
            out[place] = v
            place += 1
    p = at[:-1] + fill * len(FILLER)
    for n in (1, 2, 3, 4):
        on = vl == n
        if not on.any():
            continue
        q, r = p[on], rest[on]
        for i in range(n):  # highest 7 bits first
            out[q + i] = ((r >> (7 * (n - 1 - i))) & 0x7F) | (0x80 if i < n - 1 else 0)
    d = p + vl
    for kd, head in ((0, (0xFF, 0x51, 0x03)), (1, (0xFF, 0x58, 0x04)), (2, (0xFF, 0x59, 0x02))):
        on = kind == kd
        if not on.any():
            continue
        q = d[on]
        for i, v in enumerate(head):
            out[q + i] = v
        a, b = k1[on], k2[on]
        if kd == 0:
            for i in range(3):
                out[q + 3 + i] = (a >> (8 * (2 - i))) & 0xFF
        elif kd == 1:
            out[q + 3], out[q + 4], out[q + 5], out[q + 6] = a, b, 24, 8
        else:
            out[q + 3], out[q + 4] = a, b
    return out, int(tick[-1])


def write_midi(path, ppq, bpm, beats, notes, use10=False, pad=True, cc=None, tempo=None, sigs=None, keys=None,
               own=(), least=0, filled=None, tick_map=None):
    """Writes notes [start, end, pitch, velocity, slot, ...] as a MIDI file, one track per slot (use10: channel 10 too).
    Nothing marks channel 10 as not drums (user 2026-10-12). cc: {slot: messages}, with a port per track past one round
    of channels; tick_map: the notes' ticks -> the file's, applied per track; own: the tracks added by hand."""
    head = tempo_track(bpm, beats, tempo, sigs, keys)

    notes = np.asarray(notes, np.int64).reshape(-1, 6)
    tracks = plan(track_slots(notes, pad, least), own, np.unique(notes[:, 4]) if filled is None else filled)
    start = (b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks) + 1, ppq) + b"MTrk" + struct.pack(">I", len(head)),
             head)  # first track's bytes used as they are (no copy)
    write_bytes(path, _pieces(notes, tracks, use10, start, cc or {}, tick_map=tick_map))


def note_tracks(notes, use10=False, pad=True, cc=None, ports=None, own=(), files=0, filled=None, least=0):
    """write_midi's note tracks alone: (pieces, track count, {k: MTrk chunks to put before the file's k-th track}).
    ports: slots whose tracks start with their port."""
    notes = np.asarray(notes, np.int64).reshape(-1, 6)
    head, rest = among_file(list(own), files)
    tracks = plan(track_slots(notes, pad, least), rest, np.unique(notes[:, 4]) if filled is None else filled)
    before = {}
    if head:
        for t, data in zip(head, track_chunks(notes, head, use10, cc, ports)):
            before.setdefault(t["file"], []).append(data)
    return _pieces(notes, tracks, use10, b"", cc or {}, ports), len(tracks) + len(head), before


def track_chunks(notes, tracks, use10, cc, ports):
    """Each track's whole MTrk chunk as bytes, in order."""
    out, part = [], []
    for piece in _pieces(notes, tracks, use10, b"", cc or {}, ports, ends=True):
        if piece is None:
            out.append(b"".join(part))
            part = []
        else:
            part.append(piece)
    return out


def name_event(name):
    """Track name event (FF 03) at tick 0, in CP932 like Domino (unknown letters become "?")."""
    data = name.encode("cp932", "replace")
    return b"\x00\xFF\x03" + vlq(len(data)) + data


def _pieces(notes, tracks, use10, start, cc, ports=None, ends=False, tick_map=None):
    """The file as pieces, one track at a time (made side by side with the speed-ups, written in order). tracks: slots
    or own-track dicts; ends: None after each track; start: header bytes; tick_map: as write_midi's."""
    yield from start if isinstance(start, tuple) else (start,)
    # an empty Track 1 counts: own notes numbered past it
    notes, autos, count, at, chans = own_compact(notes, floor=max((t + 1 for t in tracks if type(t) is not dict),
                                                                  default=0), chans=True)
    fast = loops()
    if count > 1:  # one sort finds each track's notes
        # own loop's counting sort: 1.3-1.8x faster; Numba's copy needs ~0.7 GB more at 32 M notes
        if fast is not None and getattr(fast, "x", False) is not False and len(notes) >= SORT_OWN_FROM:
            slots = np.ascontiguousarray(notes[:, 4])
            order = fast.key_order_cores(slots, slots, slots, slots)
        else:
            slots = notes[:, 4].astype(np.int16 if count < 2 ** 15 else np.int64)
            order = np.argsort(slots, kind="stable")
        cuts = np.zeros(count + 1, np.int64)
        np.cumsum(np.bincount(slots, minlength=count), out=cuts[1:])
        del slots
    every, ports = slot_ports(autos, cc, use10), ports or ()
    # once a track of yours has a port (Track Properties), every track writes its port (A too) so none carries over;
    # else unchanged
    ported = any(type(t) is dict and t.get("port") for t in tracks)
    def lowest():
        low = notes[:, 0].min()
        return low if tick_map is None else int(tick_map(np.array([low], np.int64))[0])

    if fast is not None and (not len(notes) or lowest() < 0):  # radix sort needs ticks from 0
        fast = None
    if fast is not None:
        notes = np.ascontiguousarray(notes)
        bits = int(notes[:, 1].max() * 2 + 2).bit_length()

    def take(rows):
        """These notes (a copy) moved to the file's ticks, or as they are."""
        got = notes[rows]
        if tick_map is not None and len(got):
            got[:, 0], got[:, 1] = tick_map(got[:, 0]), tick_map(got[:, 1])
        return got

    def rows_of(track):
        """Rows of notes on this track (None: own track with none drawn in)."""
        if type(track) is dict:
            track = at.get(track["id"])
            if track is None:
                return None
        return np.arange(len(notes)) if count == 1 else order[cuts[track]:cuts[track + 1]]

    def group_made(g):
        """make() for a job's tracks, notes moved to the file's ticks once per job (per track was 3x slower with 20,000
        small tracks)."""
        rs = [rows_of(t) for t in g]
        have = [r for r in rs if r is not None and len(r)]
        moved = take(np.concatenate(have)) if have else notes[:0]
        # one row list and radix width per job (per track: tiny tracks ~25 % slower)
        idx = np.arange(len(moved))
        wide = int(moved[:, 1].max() * 2 + 2).bit_length() if len(moved) else 1
        out, at_ = [], 0
        for t, r in zip(g, rs):
            n = 0 if r is None else len(r)
            out.append(make(t, (moved, idx[at_:at_ + n], at_, wide)))
            at_ += n
        return out

    def make(track, pre=None):
        """The track's event pieces. pre: group_made's (job notes, this track's rows, first place, radix width)."""
        if pre is not None:
            take_ = lambda rows: pre[0][pre[2]:pre[2] + len(pre[1])]  # noqa: E731 (this track's own, moved)
        else:
            take_ = take
        head, mine_cc = [], cc.get(track) if type(track) is not dict else None
        if type(track) is dict:  # own track: its port, name, then its notes if any
            head = ([bytes([0, 0xFF, 0x21, 1, track.get("port", 0)])] if every or ported else []) + (
                [name_event(track["name"])] if track["name"] else [])
            evs, ev_ch = own_events(cc, track["id"])
            channel, track = track["ch"], at.get(track["id"])
            if track is None:
                return head + [empty_track(channel)]
            rows = np.arange(len(notes)) if count == 1 else order[cuts[track]:cuts[track + 1]]
            mine = chans[rows]
            if evs:
                return head + cc_track(take_(rows), mine if mine.min() != mine.max() else int(mine[0]), evs, ev_ch)
            if mine.min() != mine.max():  # several channels (a folder): each note on its own channel
                return head + track_events(take_(rows), mine)
            channel = int(mine[0])  # its colours' channel (notes moved in from another track)
        else:
            channel = slot_track_channel(track, use10)[1]
            if every or track in ports:
                head = [bytes([0, 0xFF, 0x21, 1, slot_port(track, use10)])]
            elif ported:
                head = [bytes([0, 0xFF, 0x21, 1, 0])]
        if fast is not None and not mine_cc:
            rows = np.arange(len(notes)) if count == 1 else order[cuts[track]:cuts[track + 1]]
            if not len(rows):
                events = [empty_track(channel)]
            elif tick_map is None:
                events = [fast.midi_track(notes, rows, channel, MAX_DELTA, bits)]
            elif pre is not None:  # moved with its job: rows in the job's notes
                events = [fast.midi_track(pre[0], pre[1], channel, MAX_DELTA, pre[3])]
            else:  # this track's notes moved to the file's ticks (own copy); width from them
                mine = take_(rows)
                events = [fast.midi_track(mine, np.arange(len(mine)), channel, MAX_DELTA,
                                          int(mine[:, 1].max() * 2 + 2).bit_length())]
        elif tick_map is not None:
            mine = take_(np.arange(len(notes)) if count == 1 else order[cuts[track]:cuts[track + 1]])
            events = (cc_track(mine, channel, mine_cc) if mine_cc else track_events(mine, channel)
                      if len(mine) else [empty_track(channel)])
        else:
            mine = notes if count == 1 else notes[order[cuts[track]:cuts[track + 1]]]
            events = (cc_track(mine, channel, mine_cc) if mine_cc else track_events(mine, channel)
                      if len(mine) else [empty_track(channel)])
        return head + events

    def size(t):
        if type(t) is dict:
            t = at.get(t["id"])
            if t is None:
                return 0
        return int(cuts[t + 1] - cuts[t]) if count > 1 else len(notes)

    # tracks in jobs up to JOB_NOTES notes: a hand-over per tiny track cost more than making it
    sizes = [size(t) for t in tracks]
    jobs, weights, group, held = [], [], [], 0
    for t, size in zip(tracks, sizes):
        group.append(t)
        held += size
        if held >= JOB_NOTES:
            jobs.append(group)
            weights.append(held)
            group, held = [], 0
    if group:
        jobs.append(group)
        weights.append(held)
    jobs = [(lambda g=g: [make(t) for t in g]) if tick_map is None else (lambda g=g: group_made(g)) for g in jobs]
    for made in (_in_order(jobs, min(TRACK_WORKERS, os.cpu_count() or 1), weights)
                 if fast is not None and len(jobs) > 1 else (job() for job in jobs)):
        for events in made:
            yield b"MTrk" + struct.pack(">I", sum(len(e) for e in events) + len(END))
            yield from events
            yield END
            if ends:
                yield None
        made = events = None


def _in_order(jobs, n, weights):
    """Yield each job()'s result in job order, run on n daemon threads (at most AHEAD_NOTES weight ahead); a job's error
    is raised in its place."""
    cv, results, stop = threading.Condition(), {}, [False]
    nxt = [0]
    want = [0]
    held = [0]  # weight of jobs started and not yet handed out

    def work():
        while True:
            with cv:
                while (not stop[0] and nxt[0] < len(jobs) and nxt[0] > want[0]
                       and held[0] + weights[nxt[0]] > AHEAD_NOTES):
                    cv.wait()
                if stop[0] or nxt[0] >= len(jobs):
                    return
                i = nxt[0]
                nxt[0] += 1
                held[0] += weights[i]
            try:
                got = (True, jobs[i]())
            except BaseException as e:
                got = (False, e)
            with cv:
                results[i] = got
                cv.notify_all()

    threads = [threading.Thread(target=work, daemon=True, name="midi tracks") for _ in range(n)]
    for th in threads:
        th.start()
    try:
        for i in range(len(jobs)):
            with cv:
                while i not in results:
                    cv.wait()
                ok, got = results.pop(i)
                want[0] = i + 1
                held[0] -= weights[i]
                cv.notify_all()
            if not ok:
                raise got
            yield got
            got = None
    finally:
        with cv:
            stop[0] = True
            cv.notify_all()
