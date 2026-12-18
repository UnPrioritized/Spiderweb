"""Copy to Domino: notes on the clipboard in the format Domino's own Ctrl+C uses, so Ctrl+V in Domino pastes them.

The clipboard format is "MidiPortalSequence": b"PortalSequenceData", the unpacked size (u32), then zlib data.
Unpacked it's items of [tag u16][length u32][data], some holding more items: song settings, one track per
copied track (settings, the notes, the copied stretch's length, more settings), more song settings.
A note = item 2001 holding 1001 (start tick, u32), 2001 (key, u8), 2002 (velocity, u8), 2003 (gate, u32).
Ticks count from the start of the copied stretch; Domino pastes that start at its play cursor and doesn't
convert ticks to its own PPQ (the user matches the PPQ). The track's channel isn't in the data: the tracks
go into the highlighted track and the ones below it (tracks past the last one are dropped). Everything but the notes, the PPQ and the length is copied from a real
Domino copy (the copyright text left empty).

Paste from Domino reads the same format back: only the notes (controller and other events are skipped), all
tracks together. The start dropdown (DOMINO_STARTS) picks whether the empty lead before the first note (from
the bar line) comes along, both ways.
"""

import math
import os
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from files import clipboard
from files.lang import tr
from files.midi_out import own_compact, own_parts, track_slots
from files.own_tracks import plan
from files.speed import loops
from notes.engine import slot_port, slot_ports, slot_track_channel

FORMAT = "MidiPortalSequence"
MAGIC = b"PortalSequenceData"
LONGEST = 2 ** 31 - 1  # pasted notes are saved as 32-bit ticks (custom.pack_notes): a note ending later = damaged data
# (Export to Domino stops there too: likely what Domino itself counts to)
PIECE = 1 << 20  # Export to Domino: notes made into note items and packed at a time
DMS_LEVEL = 3  # zlib level for .dms files: the same size as the default 6, ~40 % quicker (measured at 10 M notes)
BLOCK = 4 << 20  # Packer: bytes each core packs at a time
BIG_TRACK = 1 << 16  # track_orders: a track with this many notes is sorted on its own (on one of the cores)

SONG_START = bytes.fromhex("e80300000000e90300000000")  # 1000 (empty), 1001 = copyright text (empty)
SONG_REST = bytes.fromhex(  # after 1002 = PPQ
    "ef030400000030000000f1030400000000000000f403080000000000000000000000f5030400000000000000f6030400000000"
    "000000fb0300000000fc030400000010000000fd030100000001fe030100000001ff03040000001100000000040100000001")
TRACK_HEAD = bytes.fromhex(
    "e803020000000000e9030100000000ea0300000000eb030100000000ec030100000000f003010000003cf103110000004765"
    "6e6572616c204d494449204472756df303020000000000f4030400000000000000f8030400000064000000f9030400000000"
    "000000f5030100000001f603020000000100f7030100000001fa0301000000fffb030400000001000000fc03100000000000"
    "0000000000000000000000000000fd030100000000fe03010000007f")
TRACK_TAIL = bytes.fromhex(
    "ed030400000032000000ee030100000064ef0304000000e0010000f2030e000000e8030100000000e9030100000000")
DMS_SONG_REST = bytes.fromhex(  # SONG_REST as a .dms that Domino saved has it
    "ef030400000001000000f1030400000000000000f403080000000000000000000000f5030400000001000000f6030400000000"
    "000000fb0300000000fc03040000000b000000fd030100000001fe030100000001ff03040000001100000000040100000001")
CONDUCTOR_HEAD = TRACK_HEAD[:27] + b"\x01" + TRACK_HEAD[28:]  # (item 1003 = 01: Domino's Conductor track)
TRACK_SETTINGS = TRACK_HEAD[35:]  # TRACK_HEAD after 1000, 1001 (channel), 1002 (name), 1003, 1004 (drum track)
SONG_TAIL = bytes.fromhex(
    "ee0300000000f0031a000000e80300000000e9030400000001000000ea030400000001000000f90342000000640001000000"
    "0065000100000000660001000000006700040000006400000068000100000000690004000000640000006a000c0000000505"
    "05050505050505050505")

# one note = 40 bytes: the note item's tag and length, then its four items (tag, length, value)
NOTE = np.dtype([("tag", "<u2"), ("len", "<u4"),
                 ("t1", "<u2"), ("l1", "<u4"), ("tick", "<u4"),
                 ("t2", "<u2"), ("l2", "<u4"), ("key", "u1"),
                 ("t3", "<u2"), ("l3", "<u4"), ("vel", "u1"),
                 ("t4", "<u2"), ("l4", "<u4"), ("gate", "<u4")])
# the most notes a copy / .dms holds: its unpacked size is a u32 (32 MB kept for the rest: 65,534 tracks ~13 MB)
MOST_NOTES = (2 ** 32 - 2 ** 25) // NOTE.itemsize


DOMINO_STARTS = [  # (saved value, dropdown text): where copied / pasted notes start (app.domino_start)
    ("box", tr("domino_clip.from_the_select_box")),  # (first = the default, user 2026-11-20)
    ("note", tr("domino_clip.first_note_at_tick_0")),
    ("bar", tr("domino_clip.from_the_bar_line")),
]


POSITION = struct.pack("<HI", 1001, 4)  # (an event's first item: its tick, u32)
GATE_MAX = 65535  # Domino's longest gate: anything done to a longer note snaps it back to this
WALK_FROM = 2048  # (read_notes: a track's items from this many bytes walked compiled; fewer: the Python walk,
# quicker for a few notes (hunt 2026-12-18: 60,000 tracks of 3 notes 10 % slower; even at ~30 notes))


def cut_gates(notes):
    """notes: (start, end, ...) rows -> (notes with every gate cut to GATE_MAX, how many were cut). Copied only when
    a note is cut."""
    long = notes[:, 1] - notes[:, 0] > GATE_MAX
    count = int(long.sum())
    if count:
        notes = notes.copy()
        notes[long, 1] = notes[long, 0] + GATE_MAX
    return notes, count


def item(tag, body):
    return struct.pack("<HI", tag, len(body)) + body


def pack_block(block, level, last):
    """One BLOCK as raw zlib data (no head, no check number). Not the last: ends on a byte boundary (sync flush),
    so the next block's data can follow it straight away."""
    z = zlib.compressobj(level, zlib.DEFLATED, -15)
    return z.compress(block) + z.flush(zlib.Z_FINISH if last else zlib.Z_SYNC_FLUSH)


class Packer:
    """zlib packing on several cores: the data is cut into BLOCKs, each packed by a thread (zlib lets the other
    threads run while it packs), joined into ONE ordinary zlib stream that Domino reads as before. A block can't
    look back into the one before it: measured the same size at 10 M notes. Data under one BLOCK = the same bytes
    as zlib.compress. Only a few blocks wait at once, so the unpacked data never sits in memory whole.
    10 M notes on 16 cores: packing 2.1 s -> 0.3 s. Use as `with Packer(level) as z:`, z.add(part)..., z.finish()."""

    def __init__(self, level):
        self.level, self.size, self.check = level, 0, 1  # size = unpacked bytes so far
        self.held, self.held_size, self.packed, self.waiting = [], 0, [], []
        self.workers = min(os.cpu_count() or 1, 16)
        self.pool = ThreadPoolExecutor(self.workers) if self.workers > 1 else None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.pool:
            self.pool.shutdown(cancel_futures=True)

    def add(self, part):
        self.size += len(part)
        self.check = zlib.adler32(part, self.check)
        self.held.append(part)
        self.held_size += len(part)
        if self.held_size >= BLOCK:
            data = memoryview(b"".join(self.held))
            cut = len(data) // BLOCK * BLOCK
            for at in range(0, cut, BLOCK):
                self.send(data[at:at + BLOCK], False)
            self.held, self.held_size = [data[cut:]], len(data) - cut

    def send(self, block, last):
        if not self.pool:
            self.packed.append(pack_block(block, self.level, last))
            return
        self.waiting.append(self.pool.submit(pack_block, block, self.level, last))
        while len(self.waiting) > self.workers + 4:  # (oldest first, so the blocks stay in order)
            self.packed.append(self.waiting.pop(0).result())

    def finish(self):
        """The whole zlib stream: head, every block in order, check number."""
        self.send(b"".join(self.held), True)
        self.packed += [w.result() for w in self.waiting]
        return zlib.compress(b"", self.level)[:2] + b"".join(self.packed) + struct.pack(">I", self.check)


def clip_span(notes, bar, start="bar"):
    """(first, length): the tick the copy starts on and how long it runs (clip_data's start)."""
    if start == "note":
        first = int(notes[:, 0].min())
        return first, max(int(notes[:, 1].max()) - first, 1)
    first = int(notes[:, 0].min()) // bar * bar
    return first, max(-(-(int(notes[:, 1].max()) - first) // bar) * bar, bar)


def clip_data(notes, ppq, bar, start="bar", pad_from=None, cc=None, span=None, conductor=None, own=(), filled=None):
    """notes: (start, end, pitch, velocity, slot, ...) rows -> the clipboard bytes. One track per slot (channel)
    that has notes, in slot order, packed together (no empty tracks; pad_from: every slot from that one on gets a
    track, empty ones too: Overlapping shapes keep their colours, rows of channels); Domino fills tracks downwards
    from the highlighted one. start "bar": the copy starts at the bar line at or before the first note (so the notes keep
    their place in the bar) and runs to the bar line after the last; "note": it starts on the first note and ends
    with the last, so the first note pastes right at Domino's cursor. Every track shares that stretch (made longer
    for CC messages past the last note). cc = {slot: messages} (hz_cc.slot_events): control items on its track.
    span = (first, length) instead of clip_span's; conductor = tempo_items bytes: a Conductor track first (Domino
    keeps it only when pasted on its Conductor track; tested by the user 2026-10-21). own: the tracks added by hand
    (files/own_tracks.py): the ones with notes put among the slots' as in the MIDI export (own_tracks.plan; filled:
    its slots counted as having notes, App.filled_slots, None = the notes')."""
    cc = cc or {}
    first, length = span or clip_span(notes, bar, start)
    length = max([length] + [ev[-1][0] - first + 1 for ev in cc.values() if ev])
    end = item(2009, item(1001, struct.pack("<I", length)))
    with Packer(zlib.Z_DEFAULT_COMPRESSION) as z:
        was = notes[:, 4]  # (a track of yours: each part's slot, its CC events', user 2026-10-29)
        notes, autos, count, at = own_compact(notes, own)
        parts = own_parts(at, count)  # (a folder of yours: one Domino track per channel)
        order, cuts = track_orders(notes, count, z.pool)
        slots = [s for t in plan(range(autos), [t for t in own if t["id"] in at],
                                 np.unique(notes[:, 4]) if filled is None else filled)
                 for s in (parts[t["id"]] if type(t) is dict else [t])] + sorted(
                     set(range(autos, count)) - {s for t in own if t["id"] in at for s in parts[t["id"]]})

        def events(s, a, b):
            rows = note_rows(notes[order[a:b]], first)
            mine = cc.get(s) if s < autos else cc.get(int(was[order[a]])) if a < b else None
            return b"".join(bytes(p) for p in with_cc(rows, mine, first)) if mine else rows.tobytes()
        tracks = b"".join(item(1003, TRACK_HEAD + events(s, a, b) + end + TRACK_TAIL)
                          for s, a, b in ((s, int(cuts[s]), int(cuts[s + 1])) for s in slots)
                          if a < b or pad_from is not None and pad_from <= s < autos)
        if conductor is not None:
            tracks = item(1003, CONDUCTOR_HEAD + conductor + end + TRACK_TAIL) + tracks
        data = SONG_START + item(1002, struct.pack("<H", ppq)) + SONG_REST + tracks + SONG_TAIL
        z.add(data)
        return MAGIC + struct.pack("<I", len(data)) + z.finish()


def events_clip(ppq, events, first, length):
    """The clipboard bytes of ONE track holding only other events (no notes): events = [(tick, tag, body)] in time
    order, Domino's own events as copied (passengers: body = the event's bytes after its position), ticks from
    first, the stretch length ticks long. Draw on Domino's Take puts CCs it doesn't carry straight back with it
    (user 2026-11-12: a CC-only track / CCs of remembered shapes stay in Domino)."""
    end = item(2009, item(1001, struct.pack("<I", max(int(length), 1))))
    body = b"".join(item(tag, POSITION + struct.pack("<I", max(0, int(t) - first)) + bytes(raw))
                    for t, tag, raw in events)
    data = (SONG_START + item(1002, struct.pack("<H", ppq)) + SONG_REST
            + item(1003, TRACK_HEAD + body + end + TRACK_TAIL) + SONG_TAIL)
    return MAGIC + struct.pack("<I", len(data)) + zlib.compress(data)


def conductor_clip(ppq, conductor, length):
    """The clipboard bytes of a Conductor track alone (tempo_items bytes, length ticks long): the Conductor pane's
    copy for Domino (user 2026-11-01), pasted on Domino's Conductor track."""
    end = item(2009, item(1001, struct.pack("<I", max(int(length), 1))))
    data = (SONG_START + item(1002, struct.pack("<H", ppq)) + SONG_REST
            + item(1003, CONDUCTOR_HEAD + conductor + end + TRACK_TAIL) + SONG_TAIL)
    return MAGIC + struct.pack("<I", len(data)) + zlib.compress(data)


def dms_path(mid_path):
    """The .dms file next to the MIDI file (output_path) with the same name. A name typed with .dms (made
    "song.dms.mid" by output_path) is used as it is."""
    stem = os.path.splitext(mid_path)[0]
    return stem if stem.lower().endswith(".dms") else stem + ".dms"


def track_orders(notes, count, pool=None):
    """notes: (start, end, key, velocity, slot, ...) rows, keys 0..255, slots 0..count - 1 -> (order, cuts): the
    rows of slot s are order[cuts[s]:cuts[s + 1]], in time order, then by key, rows alike in their order (= a
    np.lexsort per slot). Slots with BIG_TRACK notes or more: one sort each, on several cores when pool is given;
    the smaller ones all in one sort (handed to the cores one by one, 65,534 small tracks took 4 x longer).
    10 M random notes, 1 track: 1.9 -> 0.4 s."""
    slots = notes[:, 4].astype(np.int16 if count < 2 ** 15 else np.int64)  # (16-bit: NumPy's quick stable sort)
    order = np.argsort(slots, kind="stable")
    del slots
    cuts = np.searchsorted(notes[order, 4], np.arange(count + 1))
    sizes = np.diff(cuts)
    small = np.repeat(sizes < BIG_TRACK, sizes)  # (each place in order: its slot is a small one)
    if small.any():
        rows = order[small]
        order[small] = rows[start_key_order(notes, rows, True)]
        del rows
    del small

    def sort(slot):
        mine = order[cuts[slot]:cuts[slot + 1]]
        mine[:] = mine[start_key_order(notes, mine)]
    big = np.flatnonzero(sizes >= BIG_TRACK).tolist()
    for _ in (pool.map(sort, big) if pool and len(big) > 1 else map(sort, big)):
        pass
    return order, cuts


def start_key_order(notes, rows, by_slot=False):
    """The order of rows by start, then key, rows alike in their order; by_slot: rows of several slots (in slot
    order), each slot kept together. One sort of whole numbers ((slot,) start, key packed into one): the compiled
    radix sort once it's ready, else NumPy's."""
    k = notes[rows, 0].astype(np.int64)
    k -= k.min()
    bits = int(k.max()).bit_length() + 8
    k <<= 8  # (keys up to 255: the Domino 256 keys setting)
    k |= notes[rows, 2]
    if by_slot:
        slot = notes[rows, 4].astype(np.int64)
        if bits + int(slot.max()).bit_length() > 62:  # (doesn't fit in one number: never with Domino's ticks)
            return np.lexsort((notes[rows, 2], notes[rows, 0], slot))
        slot <<= bits
        k |= slot
        del slot
    fast = loops()
    return fast.radix_order(k, int(k.max()).bit_length()) if fast else np.argsort(k, kind="stable")


def note_items(notes, first=0):
    """notes: (start, end, pitch, velocity, ...) rows -> their note items in time order, ticks from first."""
    return note_rows(notes[np.lexsort((notes[:, 2], notes[:, 0]))], first).tobytes()


def note_rows(notes, first=0):
    """notes: (start, end, pitch, velocity, ...) rows, in order -> a NOTE array of their note items."""
    rows = np.zeros(len(notes), NOTE)
    rows["tag"], rows["len"] = 2001, NOTE.itemsize - 6
    rows["t1"], rows["l1"], rows["tick"] = 1001, 4, notes[:, 0] - first
    rows["t2"], rows["l2"], rows["key"] = 2001, 1, notes[:, 2]
    rows["t3"], rows["l3"], rows["vel"] = 2002, 1, notes[:, 3]
    rows["t4"], rows["l4"], rows["gate"] = 2003, 4, notes[:, 1] - notes[:, 0]
    return rows


def cc_item(tick, status, one, two):
    """A MIDI message of a Hz bass's CC lines (hz_cc.py: control change or pitch bend, status without the channel) as
    Domino's control item: CCM = the CC number, value as is (Pan too); pitch bend = CCM 130, stored from its middle
    (-8192..8191). Measured in the user's Domino 2026-10-21 with the GS sound source; a port with no sound source
    picked drops pitch bends (Domino's MIDI-OUT preferences)."""
    if status == 0xE0:
        ccm, value = 130, (one | two << 7) - 8192
    else:
        ccm, value = one, two
    return item(2003, item(1001, struct.pack("<I", tick)) + item(2001, struct.pack("<H", ccm))
                + item(2002, item(0, struct.pack("<f", 0.0))) + item(2003, item(0, struct.pack("<f", float(value)))))


def with_cc(rows, events, first=0, whole=True):
    """A track's note items (NOTE rows in time order) with its control items (cc_item) put in among them by tick,
    before the notes on their tick: byte pieces. Ticks from first (a message before it: on it). An event with a
    5th part (tag, body) = a pasted passenger written back exactly as Domino had it; False = a MIDI-only message
    (passengers.midi_messages' bank select before a program change), not written. whole=False (Export to Domino's
    writer, fed piece by piece): views of the rows between the events, never the whole track made at once (hunt
    2026-12-18: two extra copies of a big track's notes)."""
    starts = rows["tick"].astype(np.int64)
    runs = getattr(loops(), "byte_runs", None) if whole else None
    if runs is not None:
        got = _with_cc_runs(rows, starts, events, first, runs)
        if got is not None:
            return got
    out, at = [], 0
    for e in events:
        raw = e[4] if len(e) > 4 else None  # (a pasted passenger: Domino's own event as it was; False: MIDI only)
        if raw is False:
            continue
        tick = max(0, e[0] - first)
        i = int(np.searchsorted(starts, tick, "left"))
        if i > at:
            out.append(rows[at:i].view(np.uint8))
            at = i
        out.append(item(raw[0], POSITION + struct.pack("<I", tick) + raw[1]) if raw else cc_item(tick, *e[1:4]))
    out.append(rows[at:].view(np.uint8))
    return out


CC_ITEM = np.dtype([("tag", "<u2"), ("len", "<u4"), ("t1", "<u2"), ("l1", "<u4"), ("tick", "<u4"),
                    ("t2", "<u2"), ("l2", "<u4"), ("ccm", "<u2"),
                    ("t3", "<u2"), ("l3", "<u4"), ("t3a", "<u2"), ("l3a", "<u4"), ("zero", "<f4"),
                    ("t4", "<u2"), ("l4", "<u4"), ("t4a", "<u2"), ("l4a", "<u4"), ("value", "<f4")])  # (cc_item's)
RIDE_HEAD = np.dtype([("tag", "<u2"), ("len", "<u4"), ("t1", "<u2"), ("l1", "<u4"), ("tick", "<u4")])


def _with_cc_runs(rows, starts, events, first, runs):
    """with_cc made whole at once: every cc_item / passenger head built as arrays, then the notes' and events' bytes
    copied in their order by the compiled byte_runs -> [the track's bytes], or None (with_cc's own way: a tick
    past 32 bits, which it refuses)."""
    kept = [e for e in events if not (len(e) > 4 and e[4] is False)]
    ride = np.fromiter((len(e) > 4 and bool(e[4]) for e in kept), bool, len(kept))
    ticks = np.maximum(0, np.fromiter((e[0] for e in kept), np.int64, len(kept)) - first)
    if len(ticks) and int(ticks.max()) > 0xFFFFFFFF:
        return None
    at = np.maximum.accumulate(np.searchsorted(starts, ticks, "left")) if len(kept) else np.zeros(0, np.int64)
    cc = [e for e, r in zip(kept, ride.tolist()) if not r]
    items = np.zeros(len(cc), CC_ITEM)
    if cc:
        status, one, two = (np.fromiter((e[k] for e in cc), np.int64, len(cc)) for k in (1, 2, 3))
        bend = status == 0xE0
        items["tag"], items["len"], items["t1"], items["l1"], items["tick"] = 2003, CC_ITEM.itemsize - 6, 1001, 4, \
            ticks[~ride]
        items["t2"], items["l2"], items["ccm"] = 2001, 2, np.where(bend, 130, one)
        items["t3"], items["l3"], items["t3a"], items["l3a"] = 2002, 10, 0, 4
        items["t4"], items["l4"], items["t4a"], items["l4a"] = 2003, 10, 0, 4
        items["value"] = np.where(bend, (one | two << 7) - 8192, two).astype(np.float64)
    rides = [e[4] for e, r in zip(kept, ride.tolist()) if r]
    bodies = b"".join(r[1] for r in rides)
    blen = np.fromiter((len(r[1]) for r in rides), np.int64, len(rides))
    heads = np.zeros(len(rides), RIDE_HEAD)
    if rides:
        heads["tag"] = np.fromiter((r[0] for r in rides), np.int64, len(rides))
        heads["len"], heads["t1"], heads["l1"], heads["tick"] = 10 + blen, 1001, 4, ticks[ride]
    # (one source: notes, cc items, passenger heads, their bodies; three runs an event: the notes before it, its
    # item or head, its body)
    parts = [rows.view(np.uint8).ravel(), items.view(np.uint8).ravel(), heads.view(np.uint8).ravel(),
             np.frombuffer(bodies, np.uint8)]
    base = np.cumsum([0] + [len(p) for p in parts])
    src = np.concatenate(parts)
    k = len(kept)
    before = np.concatenate([[0], at[:-1]]) if k else at
    j_cc = np.cumsum(~ride) - 1
    j_ride = np.cumsum(ride) - 1
    boff = np.concatenate([[0], np.cumsum(blen)[:-1]]) if len(blen) else blen
    start = np.zeros((k, 3), np.int64)
    length = np.zeros((k, 3), np.int64)
    start[:, 0], length[:, 0] = before * NOTE.itemsize, (at - before) * NOTE.itemsize
    start[:, 1] = np.where(ride, base[2] + j_ride * RIDE_HEAD.itemsize, base[1] + j_cc * CC_ITEM.itemsize)
    length[:, 1] = np.where(ride, RIDE_HEAD.itemsize, CC_ITEM.itemsize)
    if len(rides):
        start[ride, 2], length[ride, 2] = base[3] + boff, blen
    last = int(at[-1]) if k else 0
    start = np.append(start.ravel(), last * NOTE.itemsize)
    length = np.append(length.ravel(), (len(rows) - last) * NOTE.itemsize)
    out = np.empty(int(length.sum()), np.uint8)
    return [out] if runs(src, start, length, out) else None


def key_code(sharps, minor):
    """A key signature as Domino's key code (DMS_SPEC 6.7): sharps n = n, flats n = 8 + n, + 16 when minor."""
    return (sharps if sharps >= 0 else 8 - sharps) + (16 if minor else 0)


def key_of_code(code):
    """Domino's key code -> (sharps -7..7, minor), or None when it's none of them."""
    n, minor = code & 15, bool(code & 16)
    if code > 31 or n == 8:
        return None
    return (n if n < 8 else -(n - 8)), minor


def key_signature(sharps, minor, tick=0):
    return item(2016, item(1001, struct.pack("<I", tick)) + item(2001, bytes([key_code(sharps, minor)])))


def time_signature(beats, tick=0, bottom=4):
    """A Conductor track's time signature: beats / 4 at tick 0 as the MIDI export writes it (bottom = the real
    note value, not its power of two)."""
    return item(2015, item(1001, struct.pack("<I", tick)) + item(2001, bytes([beats])) + item(2002, bytes([bottom])))


def dms_bpm(us, typed=None):
    """(f32 BPM, exact) for a tempo of us microseconds a beat: the f32 Domino turns back into exactly us when it saves
    a MIDI (its maths, measured 2026-10-21: trunc(60e6 / bpm) in doubles). Plain f32(60e6 / us) misses for ~9 % of
    values; a neighbouring f32 fixes them all from ~5.35 BPM up (slower: the f32 steps are too coarse, the closest
    is taken). typed = the BPM typed for it (tempo.typed_bpms): written as it is when it gives us (user 2026-11-01:
    a typed 252 showed 251.99 in Domino)."""
    if typed is not None:
        g = np.float32(typed)
        if g > 0 and int(60_000_000 / float(g)) == us:
            return float(g), True
    f = np.float32(60_000_000 / us)
    best = None
    for step in range(9):
        for g in (f,) if step == 0 else (_f32_step(f, step), _f32_step(f, -step)):
            back = int(60_000_000 / float(g))
            if back == us:
                return float(g), True
            if best is None or abs(back - us) < abs(int(60_000_000 / float(best)) - us):
                best = g
    return float(best), False


def _f32_step(f, n):
    """The f32 n steps above (n < 0: below) f."""
    bits = np.array([f], np.float32).view(np.int32)[0] + n
    return np.array([bits], np.int32).view(np.float32)[0]


DOMINO_TEMPO_MOST = 1_000_000  # tempo changes a Domino copy / .dms holds at most (user 2026-11-26): past it thinned


def domino_thin(tempo, most=DOMINO_TEMPO_MOST):
    """tempo [(tick, us)] with at most `most` changes for Domino (user 2026-11-26: exact like the export, longer
    steps only past 1 M): neighbouring changes inside one stretch of S ticks joined into ONE at their average
    microseconds (ticks x us summed: the stretch takes the same time, to a microsecond a beat), S the smallest
    that's enough. A change lasting longer than S (a held tempo) is never joined: only dense ramps thin out."""
    if isinstance(tempo, np.ndarray):  # ((n, 2) ticks, us in tick order: tempo_items' table way, fit bar lines E)
        t, u = tempo[:, 0].astype(np.int64), tempo[:, 1].astype(np.int64)
        if len(t) <= most:
            return list(zip(t.tolist(), u.tolist()))
    else:
        if len(tempo) <= most:
            return list(tempo)
        tempo = sorted(tempo)
        t = np.array([e[0] for e in tempo], np.int64)
        u = np.array([e[1] for e in tempo], np.int64)
    from notes.tempo_safe import nearest_safe
    span = np.append(np.diff(t), np.iinfo(np.int64).max)  # (the last change: held to the end)

    def starts(s):
        new = np.ones(len(t), bool)
        w = t // s
        new[1:] = w[1:] != w[:-1]
        long = span > s
        new |= long
        new[1:] |= long[:-1]
        return new
    lo, hi = 1, max(2, int(t[-1]) + 1)
    while lo < hi:  # (the smallest stretch giving few enough; counts fall as it grows, near enough)
        mid = (lo + hi) // 2
        if int(starts(mid).sum()) <= most:
            hi = mid
        else:
            lo = mid + 1
    new = starts(lo)
    while int(new.sum()) > most:  # (window edges can wobble the count: grow until it fits)
        lo *= 2
        new = starts(lo)
    block = np.cumsum(new) - 1
    first = np.flatnonzero(new)
    size = np.diff(np.append(first, len(t)))
    w = np.where(size[block] > 1, span, 0).astype(np.float64)  # (the last change is always alone: no inf weight)
    num = np.bincount(block, w * u)
    den = np.bincount(block, w)
    joined = nearest_safe(np.where(den > 0, num / np.maximum(den, 1), 1))
    out_u = np.where(size > 1, joined, u[first])  # (a change left alone keeps its exact value: typed BPMs too)
    return list(zip(t[first].tolist(), out_u.tolist()))


def _take_table(a, first, end):
    """tempo_items' take() on an (n, 2) table of (tick, us) in tick order, each tick once: the same rows."""
    t = a[:, 0]
    i = int(np.searchsorted(t, first, "right"))
    hi = len(t) if end is None else int(np.searchsorted(t, end, "left"))
    parts = ([np.array([[first, a[i - 1, 1]]], np.int64)] if i else []) + [a[i:max(i, hi)]]
    got = np.concatenate(parts)
    if end is not None and end > first:
        j = int(np.searchsorted(t, end, "right")) - 1
        if j >= 0 and len(got) and a[j, 1] != got[-1, 1]:
            got = np.concatenate([got, [[end, a[j, 1]]]])
    return got[got[:, 0] - first <= LONGEST]


def tempo_items(tempo, sigs=(), first=0, end=None, keys=(), typed=None):
    """(Conductor item bytes, slow, thinned): tempo [(tick, us)], time signatures [(tick, top, bottom power)] and key
    signatures [(tick, sharps, minor)] as Domino's items, by tick (tempo, then time, then key signature on a tick). first..end: only that stretch, ticks counted
    from first, with what is in effect at first put on tick 0, and what is in effect at end put on end when it
    changed (user 2026-10-22: Domino ADDS a pasted Conductor's items, so without it the song after the paste
    would stay at the copy's last tempo). slow = how many tempos can't come back exact. typed = {us: typed BPM}
    (file_plan's "typed"): those BPMs written as typed (dms_bpm). The stretch's tempo past DOMINO_TEMPO_MOST
    changes: domino_thin (the third answer: True)."""
    typed = typed or {}
    table = getattr(tempo, "arr", None)  # (tempo_file.Rows of millions of fitted bars: taken + thinned as arrays,
    if table is not None and not (len(table) > DOMINO_TEMPO_MOST and (np.diff(table[:, 0]) > 0).all()):  # E)
        table = None
    tempo = sorted(tempo) if table is None else ()
    sigs = sorted(sigs)
    out, slow = [], 0

    def take(rows):
        now = [(first,) + tuple(r[1:]) for r in rows if r[0] <= first][-1:]
        got = now + [r for r in rows if r[0] > first and (end is None or r[0] < end)]
        back = [(end,) + tuple(r[1:]) for r in rows if r[0] <= end][-1:] if end is not None and end > first else []
        if back and got and tuple(back[0][1:]) != tuple(got[-1][1:]):
            got += back
        return [r for r in got if r[0] - first <= LONGEST]  # (past what Domino's ticks hold: left out)
    if table is None:
        rows = take(tempo)
        thin = len(rows) > DOMINO_TEMPO_MOST
        rows = domino_thin(rows) if thin else rows
    else:
        got = _take_table(table, first, end)
        thin = len(got) > DOMINO_TEMPO_MOST
        rows = domino_thin(got) if thin else list(zip(got[:, 0].tolist(), got[:, 1].tolist()))
    for tick, us in rows:
        bpm, exact = dms_bpm(us, typed.get(us))
        slow += not exact
        out.append((tick - first, 0, item(2008, item(1001, struct.pack("<I", tick - first))
                                          + item(2001, item(0, struct.pack("<f", bpm))))))
    for tick, top, power in take(sigs):
        out.append((tick - first, 1, time_signature(top, tick - first, 2 ** power)))
    for tick, sharps, minor in take(keys):
        out.append((tick - first, 2, key_signature(sharps, minor, tick - first)))
    out.sort(key=lambda r: r[:2])
    return b"".join(r[2] for r in out), slow, thin


def dms_data(notes, ppq, bpm, beats, use10=False, drums=True, pad=True, cc=None, tempo=None, sigs=None, keys=None,
             own=(), least=0, typed=None, filled=None):
    """notes: [start, end, pitch, velocity, slot, ...] -> a .dms file (Domino's own song file, which can hold a
    PPQ up to 65535 where a MIDI file stops at 32767). It's the clipboard's format with a Conductor track first
    (tempo + time signature), then one track per slot like the MIDI export (empty ones too unless not pad; least:
    midi_out.track_slots), each with its own
    channel (Domino refuses a track mixing channels); a track on channel 10 is marked as a drum track like Domino
    does, unless drums is False (the project's "Use channel 10": wanted for its colour). Keys above 127 must be
    left out first, unless the Domino 256 keys setting is on (the mod reads the key byte up to 255).
    Packed as it's made, PIECE notes at a time: the whole unpacked file (40 bytes a note) never sits in memory, and
    the notes are cut into tracks by one sort instead of a search through all of them for each track. cc = {slot:
    messages} (hz_cc.slot_events): control items on its track. tempo = [(tick, us)] + sigs = [(tick, top, bottom
    power)] (the Tempo pane's, tempo_file.file_plan): the Conductor track's instead of one BPM. own: the tracks
    added by hand (files/own_tracks.py), among the slots' like the MIDI export's."""
    with Packer(DMS_LEVEL) as z:
        return dms_pack(z, notes, ppq, bpm, beats, use10, drums, pad, cc or {}, tempo, sigs, keys, own, least, typed,
                        filled)


def dms_pack(z, notes, ppq, bpm, beats, use10, drums, pad=True, cc=None, tempo=None, sigs=None, keys=None, own=(),
             least=0, typed=None, filled=None):
    """dms_data's work: the file's data fed to the Packer z as it's made."""
    feed = z.add

    def track_head(channel, name, events, conductor=False, port=0):  # events = how many bytes of events follow
        head = (item(1000, struct.pack("<H", port)) + item(1001, bytes([channel])) + item(1002, name)
                + item(1003, bytes([conductor]))
                + item(1004, bytes([channel == 9 and drums and not conductor])) + TRACK_SETTINGS)
        feed(struct.pack("<HI", 1003, len(head) + events + len(track_tail(0))) + head)

    def track_tail(end):
        return (item(2009, item(1001, struct.pack("<I", end))) + TRACK_TAIL[:17] + item(1007, struct.pack("<I", ppq))
                + TRACK_TAIL[27:])

    feed(SONG_START + item(1002, struct.pack("<H", ppq)) + DMS_SONG_REST)
    if tempo:
        events = tempo_items(tempo, sigs or [(0, beats, 2)], keys=keys or (), typed=typed)[0]
    else:
        events = (item(2008, item(1001, struct.pack("<I", 0)) + item(2001, item(0, struct.pack("<f", bpm))))
                  + b"".join(time_signature(top, t, 2 ** p) for t, top, p in sorted(sigs or [(0, beats, 2)]))
                  + b"".join(key_signature(sf, mi, t) for t, sf, mi in sorted(keys or ())))
    track_head(0, b"Conductor", len(events), True)
    feed(events + track_tail(min(LONGEST, max([0] + [r[0] for r in (tempo or [])] + [r[0] for r in (sigs or [])]
                                              + [r[0] for r in (keys or [])]))))
    tracks = plan(track_slots(notes, pad, least), own, np.unique(notes[:, 4]) if filled is None else filled)
    was = notes[:, 4]  # (a track of yours: each part's channel)
    notes, autos, count, hand = own_compact(notes, own, max((t + 1 for t in tracks if type(t) is not dict), default=0))
    order, cuts = track_orders(notes, count, z.pool)
    parts = own_parts(hand, count)
    # (a folder of yours = one Domino track per channel, under its name: a Domino track holds one channel)
    tracks = [(t, s) for t in tracks for s in (parts.get(t["id"], [None]) if type(t) is dict else [t])]
    ports = slot_ports(autos, cc, use10)  # (Output port A, B, ... as the MIDI export's)
    for own_t, slot in tracks:
        name, port = b"", 0
        if type(own_t) is dict:  # (a track added by hand: its name in Domino's own text bytes, its port)
            name, channel, port = own_t["name"].encode("cp932", "replace"), own_t["ch"], own_t.get("port", 0)
            if slot is None:
                track_head(channel, name, 0, port=port)
                feed(track_tail(0))
                continue
            channel = int(was[order[cuts[slot]]]) & 15  # (its notes' own: moved in from another track)
            mine_cc = (cc or {}).get(int(was[order[cuts[slot]]]))  # (pasted notes' CC events laid there)
            if mine_cc:
                part = notes[order[cuts[slot]:cuts[slot + 1]]]
                pieces = with_cc(note_rows(part), mine_cc, whole=False)
                track_head(channel, name, sum(len(p) for p in pieces), port=port)
                for p in pieces:
                    feed(bytes(p))
                feed(track_tail(max(int(part[:, 1].max()), mine_cc[-1][0])))
                continue
        else:
            channel = slot_track_channel(slot, use10)[1]
            port = slot_port(slot, use10) if ports else 0
            if (cc or {}).get(slot):  # (a Hz bass's CC messages among its notes: made whole, they're few tracks)
                part = notes[order[cuts[slot]:cuts[slot + 1]]]
                pieces = with_cc(note_rows(part), cc[slot], whole=False)
                track_head(channel, b"", sum(len(p) for p in pieces), port=port)
                for p in pieces:
                    feed(bytes(p))
                feed(track_tail(max(int(part[:, 1].max()) if len(part) else 0, cc[slot][-1][0])))
                continue
        mine = order[cuts[slot]:cuts[slot + 1]]
        track_head(channel, name, len(mine) * NOTE.itemsize, port=port)
        end = 0
        for at in range(0, len(mine), PIECE):
            part = notes[mine[at:at + PIECE]]
            feed(note_rows(part).view(np.uint8))
            end = max(end, int(part[:, 1].max()))
        feed(track_tail(end))
    feed(SONG_TAIL)
    packed = z.finish()
    return MAGIC + struct.pack("<I", z.size) + packed


def put_on_clipboard(raw):
    """raw bytes -> the clipboard as FORMAT (replaces what's there). Returns False if the clipboard was busy."""
    return clipboard.put(clipboard.registered(FORMAT), raw)


def get_from_clipboard():
    """The clipboard's FORMAT bytes, b"" if it has none, or None if the clipboard was busy."""
    return clipboard.get(clipboard.registered(FORMAT))


def on_clipboard():
    """True if the clipboard holds notes copied in Domino (not read: millions of notes take a while)."""
    return clipboard.has(clipboard.registered(FORMAT))


def items(data, i=0):
    """(tag, body) of each item in data from byte i; stops at anything that doesn't fit."""
    while i + 6 <= len(data):
        tag, n = struct.unpack_from("<HI", data, i)
        if i + 6 + n > len(data):
            return
        yield tag, data[i + 6:i + 6 + n]
        i += 6 + n


def note_run(body, i):
    """The notes written one after another in NOTE's layout from byte i of body (at least the first one is)."""
    got, n = [], 64
    while i + NOTE.itemsize <= len(body):
        recs = np.frombuffer(body, NOTE, count=min(n, (len(body) - i) // NOTE.itemsize), offset=i)
        ok = ((recs["tag"] == 2001) & (recs["len"] == NOTE.itemsize - 6) & (recs["t1"] == 1001) & (recs["l1"] == 4)
              & (recs["t2"] == 2001) & (recs["l2"] == 1) & (recs["t3"] == 2002) & (recs["l3"] == 1)
              & (recs["t4"] == 2003) & (recs["l4"] == 4))
        run = len(recs) if ok.all() else int(ok.argmin())
        got.append(recs[:run])
        i += run * NOTE.itemsize
        if run < len(recs):
            break
        n *= 2  # (checked in growing pieces: something else between the notes stops a run early)
    return got, i


def _conductor_item(t, body, cond, mark):
    """A tempo (2008) / end (2009) / time (2015) / key signature (2016) item's body into mark (read_notes)."""
    f = dict(items(body))
    at = int.from_bytes(f[1001], "little") if len(f.get(1001, b"")) == 4 else None
    if at is None:
        return
    if t == 2009:
        mark["length"] = max(mark["length"], at)
    elif t == 2008:
        bpm = dict(items(f.get(2001, b""))).get(0, b"")
        if cond and len(bpm) == 4:
            v = struct.unpack("<f", bpm)[0]
            if math.isfinite(v) and v > 0:
                mark["tempo"][at] = v
    elif cond:
        a, b = f.get(2001, b"")[:1], f.get(2002, b"")[:1]
        if t == 2015 and a and b:
            mark["sigs"][at] = (a[0], b[0])
        elif t == 2016 and a:
            mark["keys"][at] = key_of_code(a[0])


def _odd_note(body, track, odd):
    """A note item in some other layout than NOTE (its body) added to odd if it has a tick, key and gate."""
    f = dict(items(body))
    if len(f.get(1001, b"")) == 4 and len(f.get(2001, b"")) == 1 and len(f.get(2003, b"")) == 4:
        vel = f.get(2002, b"")[:1] or bytes([100])
        odd.append((int.from_bytes(f[1001], "little"), int.from_bytes(f[2003], "little"), f[2001][0], vel[0], track))


_POS = np.frombuffer(POSITION, np.uint8)


def _walked(body, got, track, runs, odd, passengers, mark):
    """read_notes' walk of one track's items from clip_walk's lists (notes, other items), the same answers as the
    item by item walk -> the track count after this track. A Conductor mark: from it on tempos / signatures count,
    no passengers, and the track count goes one back (items before it keep the old count)."""
    notes, other = got
    t, at, n = other[:, 0], other[:, 1], other[:, 2]
    b = np.frombuffer(body, np.uint8)
    maybe = np.flatnonzero((t == 1003) & (n == 1))
    found = maybe[b[at[maybe] + 6] == 1]
    cut = int(at[found[0]]) if len(found) else len(b) + 1  # (the mark's place)
    after = track - 1 if len(found) else track
    if len(notes):  # (the place column becomes the track: the loop's own fresh array)
        notes[:, 4] = np.where(notes[:, 4] < cut, track, after) if after != track else track
        runs.append(notes)
    if passengers is not None:
        p = np.flatnonzero((t > 2001) & (t != 2008) & (t != 2009) & (at < cut) & (n >= 10))
        head = b[at[p, None] + np.arange(6, 16)]  # (the position item + its tick)
        ok = (head[:, :6] == _POS).all(1)
        p, head = p[ok], head[ok]
        ticks = np.ascontiguousarray(head[:, 6:]).view("<u4").ravel().tolist()
        passengers.extend(zip(ticks, [track] * len(p), t[p].tolist(),
                              [body[s + 16:s + 6 + m] for s, m in zip(at[p].tolist(), n[p].tolist())]))
    rare = np.flatnonzero((t == 2001) | (t == 2008) | (t == 2009) | (((t == 2015) | (t == 2016)) & (at > cut)))
    for tt, i, m in other[rare].tolist():
        if tt == 2001:
            _odd_note(body[i + 6:i + 6 + m], track if i < cut else after, odd)
        else:
            _conductor_item(tt, body[i + 6:i + 6 + m], i > cut, mark)
    return after


def read_notes(raw, top=127, conductor=None, passengers=None):
    """Clipboard bytes -> (notes, ppq): (tick, gate, key, velocity, track) rows of every track's notes, ticks
    counted from the start of the copied stretch, track = which copied track (0 = the first; a Conductor track
    isn't counted); ppq = the PPQ it was copied at (None if missing). Keys above top left out (255: Domino's 256
    keys mod). conductor = a dict: filled with "tempo" [(tick, BPM)] (a Conductor track's tempos, in tick order,
    one per tick: the last) and "length" (the copied stretch's ticks, 0 if missing). passengers = a list: every
    other event of the note tracks added as (tick, track, tag, the event's bytes after its position), in their
    order (notes/passengers.py). ValueError if raw isn't Domino's data."""
    if not raw.startswith(MAGIC) or len(raw) < len(MAGIC) + 4:
        raise ValueError(tr("domino_clip.not_domino_s_data"))
    try:
        data = zlib.decompress(raw[len(MAGIC) + 4:])
    except zlib.error:
        raise ValueError(tr("domino_clip.domino_s_data_is_damaged")) from None
    runs, odd, ppq, track = [], [], None, -1
    mark = {"tempo": {}, "length": 0, "sigs": {}, "keys": {}}
    walk = getattr(loops(), "clip_walk", None)
    for tag, body in items(data):
        if tag == 1002 and len(body) == 2:
            ppq = struct.unpack("<H", body)[0]
        if tag != 1003:
            continue
        track += 1
        got = walk(body) if walk is not None and len(body) >= WALK_FROM else None
        if got is not None:  # (the items walked compiled: notes read straight off, CCs all at once)
            track = _walked(body, got, track, runs, odd, passengers, mark)
            continue
        i, cond = 0, False
        while i + 6 <= len(body):
            t, n = struct.unpack_from("<HI", body, i)
            if t == 1003 and n == 1 and i + 7 <= len(body) and body[i + 6] == 1 and not cond:
                cond = True  # (Domino's Conductor track: tempos, no notes; the next track is the first)
                track -= 1
            elif t in (2008, 2009) and i + 6 + n <= len(body):
                _conductor_item(t, body[i + 6:i + 6 + n], cond, mark)
                i += 6 + n
                continue
            if t in (2015, 2016) and cond and i + 6 + n <= len(body):  # (time / key signatures)
                _conductor_item(t, body[i + 6:i + 6 + n], cond, mark)
                i += 6 + n
                continue
            if t == 2001 and n == NOTE.itemsize - 6:  # notes in the usual layout: all of them at once
                got, i = note_run(body, i)
                runs += [np.column_stack([r["tick"], r["gate"], r["key"], r["vel"], np.full(len(r), track)])
                         .astype(np.int64) for r in got]
                if got and sum(map(len, got)):
                    continue
            if i + 6 + n > len(body):
                break
            if t == 2001:  # a note in some other layout
                _odd_note(body[i + 6:i + 6 + n], track, odd)
            elif t > 2001 and passengers is not None and not cond and n >= 10 and \
                    body[i + 6:i + 12] == POSITION:  # any other event of a note track (CC...): kept as it is
                passengers.append((int.from_bytes(body[i + 12:i + 16], "little"), track, t, body[i + 16:i + 6 + n]))
            i += 6 + n  # (a track's settings are skipped)
    tempo, length, sigs, keys = mark["tempo"], mark["length"], mark["sigs"], mark["keys"]
    if conductor is not None:
        conductor.update(tempo=sorted(tempo.items()), length=length,
                         sigs=[(t, *s) for t, s in sorted(sigs.items()) if s[1] in (1, 2, 4, 8, 16, 32, 64, 128)
                               and s[0] >= 1],
                         keys=[(t, *k) for t, k in sorted(keys.items()) if k is not None])
    rows = np.concatenate(runs + [np.array(odd, np.int64).reshape(-1, 5)])
    rows = rows[rows[:, 2] <= top]
    if len(rows) and int((rows[:, 0] + rows[:, 1]).max()) > LONGEST:
        raise ValueError(tr("domino_clip.domino_s_data_is_damaged"))
    rows[:, 1] = np.maximum(rows[:, 1], 1)
    rows[:, 3] = np.clip(rows[:, 3], 1, 127)
    return rows, ppq
