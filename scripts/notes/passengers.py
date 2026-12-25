"""CC passengers (user 2026-10-22): the other events on the tracks pasted from Domino (control changes, pitch bend,
program changes, anything else Domino keeps on a track) ride along with the pasted notes, so a round trip Domino ->
Spiderweb -> Domino loses nothing. Each is kept as Domino stored it (its item after the position), all packed into
one text on the shape (sh["cc"]), ticks counted from the shape's first note like its notes (custom.notes_shape), so
moving / stretching / flipping the box carries them (placed). Copy / Export to Domino write them back as they were;
Export MIDI and playback send the ones a MIDI file has (midi_messages: CCs, pitch bend, channel pressure, program
changes), the rest is Domino's own (left out, counted).
Worked out on whole arrays (hunt 2026-10-22: a million events took seconds on every export); unpacked texts are
remembered up to MOST_KEPT events in all."""

import base64
import binascii
import functools
import struct
import zlib
from collections import OrderedDict

import numpy as np

from files.speed import loops
from files.unzip import unzip

HEAD = struct.Struct("<qIHI")  # tick, track, tag, body length
CONTROL, PROGRAM = 2003, 2002  # Domino's event tags
PITCH_BEND, PRESSURE = 130, 132  # CCM numbers; 0-127 are plain CCs
MOST_KEPT = 4_000_000  # events kept across all unpacked texts (~1 GB at most)
EVENTS_AT_ONCE = 1 << 16  # events made per piece in rides_of
_unpacked = OrderedDict()


class Rides:
    """One shape's unpacked passengers: events, plus ticks / tracks / tags / ccm arrays."""

    def __init__(self, events, arrays=None):
        self.events = events
        if arrays is not None:  # arrays already made by _walked_arrays
            self.ticks, self.tracks, self.tags, self.ccm = arrays
            return
        self.ticks = np.fromiter((e[0] for e in events), np.int64, len(events))
        self.tracks = np.fromiter((e[1] for e in events), np.int64, len(events))
        self.tags = np.fromiter((e[2] for e in events), np.int64, len(events))
        self.ccm = np.fromiter((_ccm(e[2], e[3]) for e in events), np.int64, len(events))


def _walked_arrays(rows, raw):
    """rides_walk's rows -> ticks, tracks, tags, ccm arrays; built before the events so the rows can go (less
    memory)."""
    ticks, tracks, tags = rows[:, 0].copy(), rows[:, 1].copy(), rows[:, 2].copy()
    ccm = np.full(len(rows), -1, np.int64)
    b = np.frombuffer(raw, np.uint8)
    ctl = np.flatnonzero(tags == CONTROL)
    s = rows[ctl, 3]
    quick = rows[ctl, 4] >= 8
    for j in range(6):  # byte by byte (a 6-wide look-up cost more per event)
        quick &= b[np.minimum(s + j, len(b) - 1)] == _CCM_HEAD[j]
    q = s[quick]
    ccm[ctl[quick]] = b[q + 6].astype(np.int64) | b[q + 7].astype(np.int64) << 8
    for j in ctl[~quick].tolist():
        a = int(rows[j, 3])
        ccm[j] = _ccm(CONTROL, raw[a:a + int(rows[j, 4])])
    return ticks, tracks, tags, ccm


def pack_cc(events):
    """[(tick, track, tag, body)] -> packed text for the shape (zlib, base64)"""
    raw = b"".join(HEAD.pack(int(t), int(k), int(tag), len(b)) + bytes(b) for t, k, tag, b in events)
    return base64.b64encode(zlib.compress(raw, 1)).decode("ascii")


def rides_of(text):
    """pack_cc's text -> its Rides (cached); ValueError / zlib.error if damaged"""
    got = _unpacked.get(text)
    if got is not None:
        _unpacked.move_to_end(text)
        return got
    raw = unzip(base64.b64decode(text, validate=True), key=text)
    walk = getattr(loops(), "rides_walk", None)
    rows = walk(raw) if walk is not None else None
    if rows is not None:  # compiled walk: None when cut off; the Python walk below reports it
        arrays = _walked_arrays(rows, raw)
        starts, sizes = rows[:, 3].copy(), rows[:, 4].copy()
        del rows
        ticks, tracks, tags = arrays[:3]
        events = []  # in pieces: whole lists at once held four more copies
        for a in range(0, len(starts), EVENTS_AT_ONCE):
            b = slice(a, a + EVENTS_AT_ONCE)
            events.extend(zip(ticks[b].tolist(), tracks[b].tolist(), tags[b].tolist(),
                              [raw[s:s + n] for s, n in zip(starts[b].tolist(), sizes[b].tolist())]))
        return _kept(text, Rides(tuple(events), arrays))
    events, i = [], 0
    while i < len(raw):
        if i + HEAD.size > len(raw):
            raise ValueError("cut off")
        t, k, tag, n = HEAD.unpack_from(raw, i)
        i += HEAD.size
        if i + n > len(raw):
            raise ValueError("cut off")
        events.append((t, k, tag, raw[i:i + n]))
        i += n
    return _kept(text, Rides(tuple(events)))


def _kept(text, got):
    """Remember got as text's Rides (least used go first past MOST_KEPT); returns got."""
    _unpacked[text] = got
    while len(_unpacked) > 1 and sum(len(r.events) for r in _unpacked.values()) > MOST_KEPT:
        _unpacked.popitem(last=False)
    return got


_CCM_HEAD = np.frombuffer(struct.pack("<HI", 2001, 2), np.uint8)  # first item of a control: CCM number, u16


def unpack_cc(text):
    """pack_cc's text -> its events as (tick, track, tag, body) tuples"""
    return rides_of(text).events


def check_cc(text):
    """True if text unpacks to usable passengers"""
    try:
        return len(unpack_cc(text)) > 0
    except (TypeError, ValueError, binascii.Error, zlib.error):
        return False


def has_cc(sh):
    return isinstance(sh.get("cc"), str)


def _fields(body):
    """an event's items as {tag: bytes}"""
    out, i = {}, 0
    while i + 6 <= len(body):
        tag, n = struct.unpack_from("<HI", body, i)
        out.setdefault(tag, body[i + 6:i + 6 + n])
        i += 6 + n
    return out


def _value(raw):
    """a value list's first f32, or None"""
    f = _fields(raw).get(0, b"")
    return struct.unpack("<f", f)[0] if len(f) == 4 else None


@functools.lru_cache(maxsize=1 << 16)  # the same CC and value repeat a lot
def midi_messages(tag, body):
    """A passenger as MIDI messages ((status without channel, data 1, data 2), ...); () for Domino-only events. Pitch
    bend counts from the middle; a bank goes out first as CC 0 / 32."""
    f = _fields(body)
    if tag == CONTROL and len(f.get(2001, b"")) == 2:
        ccm, v = struct.unpack("<H", f[2001])[0], _value(f.get(2003, b""))
        if v is None or v != v:
            return ()
        v = int(round(v))
        if ccm < 128:
            return ((0xB0, ccm, max(0, min(127, v))),)
        if ccm == PITCH_BEND:
            v = max(0, min(16383, v + 8192))
            return ((0xE0, v & 127, v >> 7),)
        if ccm == PRESSURE:
            return ((0xD0, max(0, min(127, v)), 0),)
        return ()
    if tag == PROGRAM and len(f.get(2003, b"")) == 1:
        out = []
        for k, cc in ((2001, 0), (2002, 32)):  # bank MSB / LSB; -1 = none
            b = f.get(k, b"")
            if len(b) == 1 and struct.unpack("<b", b)[0] >= 0:
                out.append((0xB0, cc, b[0]))
        return tuple(out) + ((0xC0, max(0, min(127, f[2003][0] - 1)), 0),)
    return ()


def event_kind(tag, body):
    """What a passenger sets: ("cc", number), "program", "bend", "pressure", or None"""
    msgs = midi_messages(tag, body)
    if not msgs:
        return None
    s, a, _ = msgs[-1]
    return ("cc", a) if s == 0xB0 else {0xC0: "program", 0xE0: "bend", 0xD0: "pressure"}.get(s)


def strip_parts(mine, strips):
    """Per strip (s, s0, s1): the last event of each kind before s0, and the events from s0 to s1. One sweep + binary
    searches (a pass per strip took seconds at 1 M events); unsorted input: plain way."""
    import bisect
    times = [e[0] for e in mine]
    if any(b < a for a, b in zip(times, times[1:])):
        for s, s0, s1 in strips:
            before = {}
            for e in mine:
                if e[0] >= s0:
                    break
                k = event_kind(e[2], e[3])
                if k is not None:
                    before.pop(k, None)
                    before[k] = e
            yield s, s0, s1, list(before.values()), [e for e in mine if s0 <= e[0] <= s1]
        return
    strips = list(strips)
    snaps, before, at = {}, {}, 0
    for j in sorted(range(len(strips)), key=lambda j: strips[j][1]):
        stop = bisect.bisect_left(times, strips[j][1])
        while at < stop:  # events before each strip's start, each seen once
            e = mine[at]
            k = event_kind(e[2], e[3])
            if k is not None:
                before.pop(k, None)
                before[k] = e
            at += 1
        snaps[j] = list(before.values())
    for j, (s, s0, s1) in enumerate(strips):
        yield s, s0, s1, snaps[j], mine[bisect.bisect_left(times, s0):bisect.bisect_right(times, s1)]


def with_value(body, v):
    """A control event's body with its first f32 value set to v."""
    out, i = bytearray(body), 0
    while i + 6 <= len(out):
        tag, n = struct.unpack_from("<HI", out, i)
        if tag == 2003 and n >= 10:
            struct.pack_into("<f", out, i + 12, float(v))
            break
        i += 6 + n
    return bytes(out)


def _ccm(tag, body):
    """CCM number of a control (0-127 = that CC), else -1"""
    f = _fields(body).get(2001, b"") if tag == CONTROL else b""
    return struct.unpack("<H", f)[0] if len(f) == 2 else -1


# start values a MIDI player uses (GM); pitch bend starts at its middle
# only these get a start value; a 0 for brightness muffled the sound
USUAL = {**dict.fromkeys((1, 2, 4, 5, 64, 65, 66, 67, 68, 69, 84, 92, 93, 94, 95), 0),
         **dict.fromkeys((8, 10, 71, 72, 73, 74, 75, 76, 77, 78, 79), 64), 7: 100, 11: 127, 91: 40, PITCH_BEND: 0,
         PRESSURE: 0}
STAY = (0, 32)  # bank select stays at the start on a flip


def _frame(sh, rows):
    """(rides, u per event 0-1, b0 = beat at u 0, ub = beats per u, < 0 when flipped) or None"""
    r = rides_of(sh["cc"])
    if not r.events or not len(rows):
        return None
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    u = r.ticks / float(rows[:, 1].max())
    ub = b1 - b0
    if abs(b2 - b0) > 1e-9 or abs(p1 - p0) > 1e-9:  # turned / slanted: spread over the box's whole time
        corners = [b0, b1, b2, b1 + b2 - b0]
        lo, hi = min(corners), max(corners)
        b0, ub = (lo, hi - lo) if ub >= 0 else (hi, lo - hi)
    return r, u, b0, ub


def _ticks(u, b0, ub, ppq):
    return np.maximum(np.rint((b0 + u * ub) * ppq), 0).astype(np.int64)


def placed(sh, rows, ppq):
    """Passengers where the box is now, [(tick, track, tag, body)] in time order; flipped = mirrored (user's rule);
    turned or slanted = spread over its time (user: turns leave them)."""
    got = _frame(sh, rows)
    if got is None:
        return []
    r, u, b0, ub = got
    if ub < 0:
        return mirrored(r, u, b0, ub, ppq)
    ticks = _ticks(u, b0, ub, ppq)
    order = np.argsort(ticks, kind="stable")  # same-tick events keep their order
    ev = r.events
    return [(t, ev[i][1], ev[i][2], ev[i][3]) for t, i in zip(ticks[order].tolist(), order.tolist())]


def spans(sh, ppq, rows=None):
    """{track: (first tick, last tick)} of the passengers where the box is now, for the busy check"""
    from notes.custom import unpack_notes
    got = _frame(sh, unpack_notes(sh["notes"]) if rows is None else rows)
    if got is None:
        return {}
    r, u, b0, ub = got
    ticks = _ticks(u, b0, ub, ppq)
    if ub < 0:  # mirrored: program changes and last values go to the start too
        ticks = np.append(ticks, _ticks(np.array([max(1.0, float(u.max()))]), b0, ub, ppq))
        tracks = np.append(r.tracks, -1)
    else:
        tracks = r.tracks
    out = {}
    for k in np.unique(r.tracks).tolist():
        mine = ticks[(tracks == k) | (tracks == -1)]
        out[k] = (int(mine.min()), int(mine.max()))
    return out


def shared_out(sh, parts, ppq):
    """Each part's packed passengers (or None), by time per track (user 2026-10-22): an event goes to the part playing
    its track then, else where its track starts first; no part has it: the first part."""
    from notes.custom import unpack_notes
    events = placed(sh, unpack_notes(sh["notes"]), ppq)
    if not events:
        return [None] * len(parts)
    ticks = np.fromiter((e[0] for e in events), np.int64, len(events))
    tracks = np.fromiter((e[1] for e in events), np.int64, len(events))
    to = np.zeros(len(events), np.int64)
    for k in np.unique(tracks).tolist():
        at = np.flatnonzero(tracks == k)
        best = np.full(len(at), -2 ** 62)  # playing there: latest start; else minus the first start
        for p, n in enumerate(parts):
            s = np.sort(n[n[:, 4] == k, 0])
            if not len(s):
                continue
            i = np.searchsorted(s, ticks[at], "right")
            key = np.where(i > 0, 2 ** 40 + s[np.maximum(i - 1, 0)], -s[0])
            win = key > best
            best[win], to[at[win]] = key[win], p
    mine = [[] for _ in parts]
    for e, p in zip(events, to.tolist()):
        mine[p].append(e)
    return [pack_cc([(t - int(n[:, 0].min()), k, tag, b) for t, k, tag, b in got]) if got else None
            for got, n in zip(mine, parts)]


def track_map(notes, tracks, rows):
    """{track: slot} by matching start + pitch in rows, not position (a copy's rows can be laid out in another order);
    the slot most of them have."""
    notes, rows = np.asarray(notes, np.int64), np.asarray(rows, np.int64)
    tracks = np.asarray(tracks, np.int64)
    if not len(notes) or not len(rows):
        return {}
    have = notes[:, 0] * 1024 + notes[:, 2]
    o = np.argsort(have, kind="stable")
    have, tr = have[o], tracks[o]
    want = rows[:, 0] * 1024 + rows[:, 2]
    at = np.searchsorted(have, want, "right") - 1
    found = (at >= 0) & (have[np.maximum(at, 0)] == want)
    pairs = np.column_stack([tr[np.maximum(at, 0)][found], rows[found, 4]])
    out = {}
    if len(pairs):
        u, n = np.unique(pairs, axis=0, return_counts=True)
        for (k, s), c in sorted(zip(map(tuple, u.tolist()), n.tolist()), key=lambda e: e[1]):
            out[k] = s  # the most often wins
    return out


def carried(shapes, slots_of, got, ppq):
    """Passengers of the pasted shapes rendered rows came from, moved to their slots in the copy (user: kept with their
    notes); packed, or None."""
    from notes.custom import unpack_notes
    got = np.asarray(got, np.int64)
    if not len(got):
        return None
    out, t0 = [], int(got[:, 0].min())
    for o in np.unique(got[:, 5]).tolist():
        sh = shapes[o]
        slots = slots_of(o) if "cc" in sh else None
        if not slots:
            continue
        mine = got[got[:, 5] == o]
        span = {s: (int(mine[mine[:, 4] == s, 0].min()), int(mine[mine[:, 4] == s, 1].max()))
                for s in np.unique(mine[:, 4]).tolist()}
        for t, k, tag, body in placed(sh, unpack_notes(sh["notes"]), ppq):
            s = slots.get(k)
            if s in span and span[s][0] <= t <= span[s][1]:
                out.append((t - t0, s, tag, body))
    out.sort(key=lambda e: e[0])
    return pack_cc(out) if out else None


def split_cc(sh, slots, rows, line, ppq):
    """Passengers onto split pieces (user 2026-10-30): an event goes to the piece of its track's colour playing there
    (latest first start at or before it), else that colour's first piece. rows = notes (slot in column 4), line = each
    note's piece; packed, or None."""
    from notes.custom import unpack_notes
    rows, line = np.asarray(rows, np.int64), np.asarray(line, np.int64)
    if not len(rows) or "cc" not in sh:
        return None
    t0 = int(rows[:, 0].min())
    firsts = {}  # colour -> [(first start, piece)] in time order
    for p in np.unique(line).tolist():
        mine = rows[line == p]
        firsts.setdefault(int(mine[0, 4]), []).append((int(mine[:, 0].min()), p))
    for v in firsts.values():
        v.sort()
    out, n = [], 0
    by_track = {}
    for t, k, tag, body in placed(sh, unpack_notes(sh["notes"]), ppq):
        s = slots.get(k)
        if s not in firsts:
            continue
        starts = firsts[s]
        i = max(0, int(np.searchsorted([a for a, _ in starts], t, "right")) - 1)
        by_track.setdefault(k, []).append((t, n, tag, body))
        out.append((max(t, t0) - t0, n, starts[i][1], tag, body))
        n += 1
    for k, events in by_track.items():  # later pieces start with the values in effect there
        for a, p in firsts[slots[k]][1:]:
            last = {}
            for t, _, tag, body in events:
                if t >= a:
                    break
                kind = event_kind(tag, body)
                if kind is not None:
                    last[kind] = (tag, body)
            out += [(a - t0, -1, p, tag, body) for tag, body in last.values()]
    out.sort(key=lambda e: (e[0], e[1]))
    return pack_cc([(t, p, tag, body) for t, _, p, tag, body in out]) if out else None


def mirrored(r, u, b0, ub, ppq):
    """Placed for a flipped box (user 2026-10-22): control values move with their stretches; program changes and bank
    stay at the start."""
    ev = r.events
    ticks = _ticks(u, b0, ub, ppq)
    start = int(_ticks(np.array([max(1.0, float(u.max()))]), b0, ub, ppq)[0])  # the far end, before the flip
    stay = (r.tags == PROGRAM) | np.isin(r.ccm, STAY)
    ctrl = (r.ccm >= 0) & ~stay
    first = [(start, ev[i][1], ev[i][2], ev[i][3]) for i in np.flatnonzero(stay).tolist()]
    new = ticks.copy()
    k = np.flatnonzero(ctrl)
    if len(k):
        group = r.tracks[k] * 1024 + r.ccm[k]
        o = k[np.lexsort((u[k], group))]
        g = r.tracks[o] * 1024 + r.ccm[o]
        last = np.append(g[1:] != g[:-1], True)
        new[o] = np.where(last, start, np.append(ticks[o][1:], 0))  # a value starts where its stretch ends
        heads = o[np.append(True, g[1:] != g[:-1])]
    else:
        heads = []
    rest = np.flatnonzero(~stay)
    out = [(t, ev[i][1], ev[i][2], ev[i][3]) for t, i in zip(new[rest].tolist(), rest.tolist())]
    for i in list(heads):
        c = int(r.ccm[i])
        if c in USUAL:  # the usual value goes before the first event, where it was
            out.append((int(ticks[i]), ev[i][1], ev[i][2], with_value(ev[i][3], USUAL[c])))
    out.sort(key=lambda e: e[0])
    return first + out
