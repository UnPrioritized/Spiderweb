"""Rendered ahead's pieces (PLAN.md R2): the song's sound made into audio ahead of the play line, in the background.

The song (Song: your shapes' notes, their CC lines, the tempo as heard) is cut into BLOCK_S-second blocks on the
song's own clock (block i = frames i x BLOCK .. (i + 1) x BLOCK). A PIECE = a run of blocks made in one go: the first
one from where the making starts is FIRST_RUN blocks (a quick start), later ones up to RUN blocks (Merlin's cost is
mostly fixed per piece: 2 s 0.26 s, 10 s 0.35 s). Each block is kept by itself: the grey, edits (made again) and the
player all work per block, as in the Hz preview (window/hz_preview.py).

A piece starts PRE seconds early and that part is dropped (notes already ringing sound right, the voice limit is
already full). A note still held at that point moves the start back to its own start (at most HELD_PRE seconds:
a note held longer starts there, struck again out of hearing). Engines:
- Merlin / Kestrel (files/kestrel.py Piece): the piece written as a small MIDI file (format 1: tempo track + one
  track per port, FF 21), made on the graphics card with the soundfonts already there (kestrel.loaded_for).
  Channel 10 of each port is melodic (GS "use for rhythm part" off), as your shapes' are in live play.
- BASSMIDI (files/synth.py Synth.render): straight from the song's event list, started as early (pre_frames).
Each piece is made with the limiter OFF: Spiderweb's own runs over the joined pieces (R3).

Thread rules: Maker.step() runs on the window's thread (quick: it only looks at jobs and starts threads); the
making runs in threads of its own; Maker.take() is called from the sound's thread."""

import os
import tempfile
import threading
import time

import numpy as np

from files import errors
from files.midi_bytes import vlq as _vlq
from files.playback import TimeMap
from files.synth import RATE

class PieceMidi(bytearray):
    """A piece's MIDI file bytes. clock_seed: Kestrel's field, always 0 here (one tempo per piece)."""

    def __init__(self, data=b"", clock_seed=0.0):
        super().__init__(data)
        self.clock_seed = clock_seed
        self.lfo_phases = None  # a function (Kestrel's block, 0 = Merlin) -> swings at the piece's start.


# user 2026-11-22 picked A: pieces run on the real tempo, one tempo per file, one tick = one frame.
# Big tempo jumps make BASSMIDI, Kestrel and Merlin lose ~11 ms each; with no change in a piece, every event lands on
# its
# real frame.
FRAME_PPQ = 960
FRAME_US = FRAME_PPQ * 1_000_000 // RATE  # One frame in microseconds (20000 at 48 kHz).
assert FRAME_US * RATE == FRAME_PPQ * 1_000_000


def pedal_moves(tick, code):
    """Sustain / sostenuto changes as (ticks, slot x 2 (+1 for sostenuto), down?); CC 121 lifts both."""
    cc, d1 = (code & 0xF0) == 0xB0, (code >> 8) & 127
    pc = ((code >> 24) & 15) * 16 + (code & 15)
    at = [np.flatnonzero(cc & ((d1 == n) | (d1 == 121))) for n in (64, 66)]
    t = np.concatenate([tick[a] for a in at])
    o = np.argsort(t, kind="stable")
    return (t[o], np.concatenate([pc[a] * 2 + i for i, a in enumerate(at)])[o],
            np.concatenate([(d1[a] != 121) & ((code[a] >> 16) & 127 >= 64) for a in at])[o])


def porta_moves(tick, code):
    """Portamento switch (CC 65) per port x 16 + channel, only for slots that ever turn it on: {slot: (ticks, on?)}."""
    tick, code = np.asarray(tick, np.int64), np.asarray(code, np.int64)
    at = np.flatnonzero(((code & 0xF0) == 0xB0) & np.isin(code >> 8 & 127, (65, 121)))
    pc, on = (code[at] >> 24 & 15) * 16 + (code[at] & 15), ((code[at] >> 8 & 127) == 65) & (code[at] >> 16 & 127 >= 64)
    return {c: (tick[at[pc == c]], on[pc == c]) for c in np.unique(pc[on]).tolist()}


def vibrato_speeds(frames, code):
    """{port x 16 + channel: (frames, swings a second from there)} for each vibrato speed change (CC 76)."""
    at = np.flatnonzero(((code & 0xF0) == 0xB0) & (code >> 8 & 127 == 76))
    f = np.asarray(frames, np.int64)[at]
    pc, rate = (code[at] >> 24 & 15) * 16 + (code[at] & 15), 5.0 * 2.0 ** (((code[at] >> 16 & 127) - 64) / 32)
    return {c: (f[pc == c], rate[pc == c]) for c in np.unique(pc).tolist()}


def swings(speeds, frame, block=0):
    """Each slot's vibrato / tremolo swing (0..1) at a song frame; a piece picks up there. Merlin: next TILE; Kestrel:
    per block."""
    out = np.full(256, frame * 5.0 / RATE % 1.0)
    for c, (f, rate) in speeds.items():
        f = f // block * block if block else -(-f // Retime.TILE) * Retime.TILE
        k = int(np.searchsorted(f, frame, "left"))
        if k:  # several in one block: the last one counts.
            ends = np.append(f[1:k], frame)
            out[c] = (f[0] * 5.0 + float(((ends - f[:k]) * rate[:k]).sum())) / RATE % 1.0
    return out


def pedal_since(moves, tick, heard):
    """Earliest tick a still-down pedal went down, or None. heard(slot, tick): notes there may still ring under it."""
    t, slot, on = moves
    k = int(np.searchsorted(t, tick, "left"))
    slot, on = slot[:k], on[:k]
    best = None
    for s in np.unique(slot).tolist():
        idx = np.flatnonzero(slot == s)
        if not on[idx[-1]]:
            continue
        ups = idx[~on[idx]]
        d = int(t[idx[np.searchsorted(idx, ups[-1], "right")] if len(ups) else idx[0]])
        if (best is None or d < best) and heard(s // 2, d):
            best = d
    return best


class Retime:
    """A piece's tracks written again in frames from the song frame origin (zero), anchored on Song.frame: every tempo
    change and ANCHOR_GRID tick, so a tick lands on the same frame in every piece. Past t_end all stays on the last
    anchor's frame: a long file would be refused."""

    ANCHOR_GRID = 1 << 20  # ticks at most; 64 beats when less.
    STEP = 8192  # frames: the biggest render_ahead.BLOCKS; Merlin moves controllers per TILE, Kestrel per block.
    TILE = 32  # frames; same as Kestrel's gate_frames.
    FLAT = 1 << 50  # ticks the last anchor's frame is held: no event comes later.

    def __init__(self, song, origin, t_end):
        # on a whole STEP: Kestrel counts controller steps from the file's start; off-grid pieces bent and faded.
        self.zero = song.frame(origin) // self.STEP * self.STEP
        self.before = song.frame(origin) - self.zero
        ticks = np.asarray([t for t, _ in song.tempo], np.int64)
        t_end = max(t_end, origin)
        g = max(1, min(self.ANCHOR_GRID, 64 * int(song.ppq)))
        lo = max(0, int(np.searchsorted(ticks, origin, "right")) - 1)
        hi = int(np.searchsorted(ticks, t_end, "right"))
        first = max(int(ticks[lo]) if len(ticks) and ticks[lo] <= origin else 0, origin // g * g)
        # past t_end: stops at the next tempo change (a straight line over a change has the wrong slope) or grid point.
        far = (t_end // g + 1) * g
        if hi < len(ticks):
            far = min(far, int(ticks[hi]))
        changes = ticks[lo:hi]
        inside = np.union1d(changes[(changes > first) & (changes <= t_end)],
                            np.arange((first // g + 1) * g, t_end + 1, g, dtype=np.int64))
        self.bp_n = np.concatenate([[first], inside, [far, far + self.FLAT]]).astype(np.int64)
        f = song.frames(self.bp_n[:-1]) - self.zero
        self.bp_f = np.append(f, f[-1]).astype(np.int64)
        self.origin, self.end = origin, song.frame(t_end) - self.zero

    def frames_at(self, ticks):
        """The file frames of these song ticks (int64 array), as midi_scan.rewrite writes them."""
        n, f = self.bp_n, self.bp_f
        if len(ticks) > 1 and (ticks[1:] < ticks[:-1]).any():
            order = np.argsort(ticks, kind="stable")
            out = np.empty(len(ticks), np.int64)
            out[order] = self.frames_at(ticks[order])
            return out
        out = np.empty(len(ticks), np.int64)
        cuts = np.searchsorted(ticks, n[1:], "left").tolist()
        last = len(n) - 1
        for i, (a, b) in enumerate(zip([0] + cuts, cuts + [len(ticks)])):
            if a >= b:
                continue
            i = min(i, last)
            j = min(i + 1, last)
            ni, fi = int(n[i]), int(f[i])
            gd, fd = int(n[j]) - ni, int(f[j]) - fi
            d = ticks[a:b] - ni
            o = out[a:b]
            if j > i and gd > 0 and fd != gd:
                x = d.astype(np.float64)
                x *= np.float64(fd)
                x /= gd
                np.rint(x, out=x)
                o[:] = x
                del x
                o += fi
                o[(o == fi) & (d > 0)] = fi + min(fd, 1)
                low = d <= 0  # on the anchor, or before the first one: tick for tick
                if low.any():
                    o[low] = fi + d[low]
            else:
                np.add(d, fi, out=o)
        return out

    def lfo_phases(self, at, block):
        """Each vibrato's start phase in the file: at(frame, block) is the song's swing, minus the 5-a-second run before
        the first message."""
        n = self.before // block * block if block else -(-self.before // self.TILE) * self.TILE
        return (at(self.zero + n, block) - n * 5.0 / RATE) % 1.0

    def tempo_track(self):
        """The one tempo, running to the piece's end (t_end): notes held past the last event need it (user
        2026-11-18)."""
        body = b"\x00\xff\x51\x03" + FRAME_US.to_bytes(3, "big") + _vlq(max(0, self.end)) + b"\xff\x2f\x00"
        return b"MTrk" + len(body).to_bytes(4, "big") + body

    SLICE = 16 << 20

    def append(self, buf, *parts):
        """Track body parts (whole events, waits from origin) rewritten in frames as one MTrk chunk at buf's end, slice
        by slice (no joined copies)."""
        from files import midi_scan, speed
        fast = speed.loops()
        rw = fast.midi_rewrite if fast is not None else midi_scan.rewrite
        st = np.zeros(midi_scan.RW_SIZE, np.int64)
        st[midi_scan.RW_TICK], st[midi_scan.RW_DONE], st[midi_scan.RW_WRUN] = self.origin, 0, -1
        drop, none = np.zeros(128, np.uint8), np.zeros(0, np.int64)
        drop[0x51] = 1
        at = len(buf)
        buf += b"MTrk\x00\x00\x00\x00"
        most = max((len(p) for p in parts if p), default=0)
        room = 4 * min(most, self.SLICE) + 64  # a wait grows to 4 bytes at most (frames stay under 2^28).
        out = np.empty(room, np.uint8) if fast is not None else bytearray(room)
        for part in parts:
            if not part:
                continue
            src = np.frombuffer(part, np.uint8) if fast is not None else memoryview(bytes(part))
            p = 0
            while p < len(src):
                end = min(len(src), p + self.SLICE)
                used, o = rw(src[p:end], 0, end - p, True, self.bp_n, self.bp_f, True, drop, none,
                             np.zeros(1, np.int64), np.zeros(0, np.uint8), out, 0, st, 0, none)
                buf += memoryview(out)[:o]
                if used <= 0:  # a broken event: what's written stays.
                    break
                p += used
        buf[at + 4:at + 8] = (len(buf) - at - 8).to_bytes(4, "big")
        return buf

    def track(self, chunk):
        """A whole MTrk chunk rewritten in frames, as a new bytearray."""
        return self.append(bytearray(), memoryview(chunk)[8:])


BLOCK_S = 2.0  # seconds per block: the grey, remake and play unit.
BLOCK = int(BLOCK_S * RATE)
FIRST_RUN = 1  # blocks in a run's first piece (a quick start).
RUN = 5  # blocks in later pieces (10 s).
# Made far enough ahead: no new piece until a whole RUN is short (at most HOLD_SHARE of Render ahead; keep clear of
# render_ahead's LOW_SHARE / RISE_SHARE). user 2026-11-27: 1-block pieces made memory jump.
HOLD_SHARE = 0.25
# Long pieces only while keeping up (see HOLD_FULL, HOLD_SPEED); else small pieces. Never while stopped.
HOLD_FULL = 0.5
HOLD_SPEED = 2.0
REFILL_MOST = 256 << 20  # bytes a long refill piece copies from a loaded MIDI at most (dense 10 s pieces took ~5 GB).
PRE = 1.0  # seconds a piece starts early (that part is dropped).
POST_S = 0.3  # seconds its events run past its end: Merlin looks ahead; 0.1 s cut the last 10 ms (-43 dB), 0.3 s
# matches the whole file.
HELD_PRE = 30.0  # most seconds a still-held note's start moves back (8 s left an 18 s note -14 dB off).
PEDAL_MOST = 1 << 20  # notes under a still-down pedal a piece may start early for, at most (dense walls: none).
# seconds before the play point that a huge-tick song's frames count from; keep above HELD_PRE + hand-overs.
ORIGIN_BACK_S = 3600.0
TAIL = 30.0  # seconds of ring after the last note at most; a piece ends sooner once the sound has died away.
BEHIND = 10.0  # seconds of made blocks kept behind the play line; older ones go when over KEPT_MOST_S.
KEPT_MOST_S = 600.0  # seconds of made sound kept outside the wanted part; farthest from the play line goes first (user
# 2026-11-03: moving the play line back plays at once). 600 s = 230 MB.
PIECE_MOST = 512 << 20  # bytes a loaded MIDI's piece writes at most (a block over it is made in parts).
PIECE_LEAST = 32 << 20  # Or 1/16 of free memory, not below this (Merlin holds ~5x the piece).
COUNTED_MOST = 4 << 30  # bytes a counted Merlin piece (its notes walked) may take, up to
# this, or half of free memory. Cut small, each part walks every track again (32 parts ~290 s, one ~27 s).
BYTES_A_SECOND = RATE * 2 * 4  # made sound: stereo float32.
MEMORY_SHARE = 0.25  # share of free memory the made sound may take at most.
FREE_EVERY = 2.0  # seconds between free-memory checks.
GPU_WORKERS = 1  # Merlin / Kestrel pieces made at once (one graphics card).
OVERLAP_WORKERS = 2  # a loaded MIDI's counted Merlin pieces: the next one's MIDI is made while Merlin plays the one
# before.
# CARD_LOCK keeps the card to one.
CPU_WORKERS = max(1, min(6, (os.cpu_count() or 2) - 2))  # BASSMIDI pieces made at once (one core each).
BUSY_MOST = 2  # a loaded MIDI's BASSMIDI pieces being made at once copy at most this many piece caps together.
# BASSMIDI holds ~2x a piece's bytes (512 MB piece = +1 GB). Part 10 melodic (GS rhythm part off): Kestrel and Merlin
# read it.
_MELODIC_10 = bytes([0xF0, 0x0A, 0x41, 0x10, 0x42, 0x12, 0x40, 0x10, 0x15, 0x00, 0x1B, 0xF7])


def _track(events, tail=b""):
    """Events (tick, bytes) in order, plus tail bytes, as one MTrk chunk."""
    body, last = bytearray(), 0
    for t, data in events:
        body += _vlq(t - last) + data
        last = t
    body += tail + b"\x00\xff\x2f\x00"
    return b"MTrk" + len(body).to_bytes(4, "big") + bytes(body)


def _vlq_many(d):
    """Delta times at once: (byte counts, the bytes in a row)."""
    d = d.astype(np.int64)
    n = np.ones(len(d), np.int64)
    for k in range(7, 63, 7):  # song ticks past 2^28 at a very fast tempo need more than 4 bytes.
        n += d >= (1 << k)  # 9 bytes cover any tick.
    out = np.zeros(int(n.sum()), np.uint8)
    end = np.cumsum(n)
    for k in range(9):
        sel = n > k
        out[end[sel] - 1 - k] = ((d[sel] >> (7 * k)) & 127) | (0x80 if k else 0)
    return n, out


def _messages(ticks, st, d1, d2, last=0):
    """Short messages (ticks in order, from tick last) as one run of track bytes; program and channel pressure are 2
    bytes, the rest 3."""
    if not len(ticks):
        return b""
    nb, vb = _vlq_many(np.diff(np.concatenate([[last], ticks])))
    three = ~(((st & 0xF0) == 0xC0) | ((st & 0xF0) == 0xD0))
    size = nb + 2 + three
    start = np.cumsum(size) - size
    body = np.zeros(int(size.sum()), np.uint8)
    vstart = np.cumsum(nb) - nb
    body[np.repeat(start, nb) + (np.arange(int(nb.sum())) - np.repeat(vstart, nb))] = vb
    at = start + nb
    body[at], body[at + 1] = st, d1
    body[(at + 2)[three]] = d2[three]
    return body.tobytes()


def _rows(key, chan, port):
    """Each note's row on the synth (port, channel, key) as one number (< 2^19)."""
    return (port.astype(np.int64) << 11) | (chan.astype(np.int64) << 7) | key


def one_sound(start, end, key, chan, port):
    """Song._one_sound's sums on notes in start order: (kept notes' places, in order; every note's new end)."""
    n = len(start)
    if n < 2:
        return np.arange(n), np.asarray(end, np.int64).copy()
    row = _rows(key, chan, port)
    o = np.lexsort((start, row))
    end_o, keep = _one_sound_rows(row[o], start[o], end[o])
    idx = np.sort(o[keep])
    new_end = np.empty(n, np.int64)
    new_end[o] = end_o
    return idx, new_end


def _one_sound_rows(r, s, e):
    """one_sound on notes in row order (row, then start): (new ends, kept?)."""
    n = len(r)
    if n < 2:
        return np.asarray(e, np.int64).copy(), np.asarray(e) > np.asarray(s)
    same = np.zeros(n, bool)
    same[1:] = r[1:] == r[:-1]
    # furthest end so far in each row; rows are lifted one above another so they don't mix.
    grp = np.cumsum(~same) - 1
    t0 = int(min(s.min(), e.min()))
    span = int(max(s.max(), e.max())) - t0 + 2
    if (int(grp[-1]) + 1) * span < 1 << 62:
        reach = np.maximum.accumulate(e - t0 + grp * span) - grp * span + t0
    else:  # huge-tick songs: rows x span would pass 64 bits, so ends are ranked instead.
        u = np.unique(e)
        w = len(u) + 1
        reach = u[np.maximum.accumulate(np.searchsorted(u, e) + grp * w) - grp * w]
    nxt = np.zeros(n, bool)
    nxt[:-1] = same[1:] & (s[1:] < reach[:-1])  # the next note on the row starts before this one ends.
    end_o = reach.copy()
    end_o[:-1] = np.where(nxt[:-1], s[1:], reach[:-1])
    return end_o, end_o > s


_fanned = None  # cache: (ccs given, key, fanned ccs) of the last Song.
EDO_DRUMS = 9  # 31-EDO: channel 10 (index 9) for drum notes.


def edo_code_of(notes, edo_first, use10, drums):
    """playback.edo_code for note rows (start, end, key row, velocity, slot ...); channel 10 = drums when drums."""
    from files.playback import edo_code
    from notes.engine import channels_of
    return edo_code(notes[:, 2], edo_first, channels_of(notes[:, 4], use10), EDO_DRUMS if drums else None)


def edo_columns(notes, edo_first, use10=False, drums=False):
    """Rows as a 31-EDO Song's columns (start, end, key, velocity, channel, port), in start order."""
    notes = np.asarray(notes)
    if notes.ndim != 2 or not len(notes):
        notes = np.zeros((0, 6), np.int64)
    order = np.argsort(notes[:, 0], kind="stable")
    code = edo_code_of(notes[order], edo_first, use10, drums)
    return (notes[order, 0].astype(np.int64), notes[order, 1].astype(np.int64),
            ((code >> 8) & 0x7F).astype(np.uint8), np.clip(notes[order, 3], 1, 127).astype(np.uint8),
            (code & 15).astype(np.uint8), (code >> 24).astype(np.uint8))


class EdoPart:
    """A loaded MIDI's 31-EDO notes as Song columns, made once for Song.joined. one = also how one sound a row leaves
    them: (row order, kept?, new end)."""

    def __init__(self, rows, edo_first, one=False, drums=False):
        from files.playback import edo_keys_moved
        self.rows, self.edo_first, self.drums = rows, edo_first, drums
        self.moved = edo_keys_moved()  # keys moved by Hz's whole-key setting, as made here (edo_keys_moved; fits()
        # checks it).
        # rows' slots = OWN0 + file channel, so use10 doesn't matter.
        self.start, self.end, self.key, self.vel, self.chan, self.port = edo_columns(rows, edo_first, False, drums)
        self.one = None
        if one:
            n = len(self.start)
            row = _rows(self.key, self.chan, self.port)
            ro = np.lexsort((self.start, row))
            end_o, keep_o = _one_sound_rows(row[ro], self.start[ro], self.end[ro])
            keep, new_end = np.zeros(n, bool), np.empty(n, np.int64)
            keep[ro], new_end[ro] = keep_o, end_o
            self.row = row.astype(np.int32)  # rows < 2^19: int32 is enough.
            self.one = (ro.astype(np.int32) if n < 2 ** 31 else ro, keep, new_end)

    def fits(self, rows, edo_first, one, drums=False):
        from files.playback import edo_keys_moved
        return (rows is self.rows and edo_first == self.edo_first and drums == self.drums
                and self.moved == edo_keys_moved()
                and (self.one is not None or not one))


class Song:
    """What the pieces are made of. notes: rows (start, end, key, velocity, slot) in ticks; ccs: [(tick, message)];
    ports: synth ports (0 = one); tempo: [(tick, us)] from 0 (None = bpm). Keys over 127 are left out,
    except in 31-EDO (each row on its channel's group)."""

    late_s = 0.0  # seconds Realtime simulation can hold an event back (Maker): pieces start that much earlier.

    def __init__(self, notes, ccs, ports, use10, ppq, bpm, tempo=None, edo_first=None, one_sound=False,
                 drums=False, near=0):
        """one_sound: a row sounds one note at a time (31-EDO on BASSMIDI). drums: channel 10 = drum notes (31-EDO).
        near: the tick playing from; a huge-tick song counts frames from an earlier origin (0 = tick 0)."""
        from notes.engine import channels_of, ports_of
        notes = np.asarray(notes)
        self.edo_first = edo_first
        self.drums = bool(drums) and edo_first is not None
        if len(notes) and edo_first is None:
            notes = notes[notes[:, 2] <= 127]
        self.ppq = ppq
        self.tempo = list(tempo) if tempo else [(0, int(round(60e6 / bpm)))]
        self.map = TimeMap(ppq, self.tempo, near, ORIGIN_BACK_S)
        # MEMORY (user 2026-11-03: keep it in check): only what pieces need, small types (~20 bytes a note), in start
        # order; App's own note table isn't kept.
        n = len(notes)
        order = np.argsort(notes[:, 0], kind="stable") if n else np.zeros(0, np.int64)
        col = (lambda c, t: notes[order, c].astype(t)) if n else (lambda c, t: np.zeros(0, t))
        self.start, self.end = col(0, np.int64), col(1, np.int64)
        self.key = col(2, np.uint8)
        self.vel = np.clip(notes[order, 3], 1, 127).astype(np.uint8) if n else np.zeros(0, np.uint8)
        slot = col(4, np.int64)
        self.chan = channels_of(slot, use10).astype(np.uint8) if n else np.zeros(0, np.uint8)
        self.port = (ports_of(slot, use10, ports).astype(np.uint8) if n and ports else np.zeros(n, np.uint8))
        if edo_first is not None and n:  # 31-EDO: the row sets channel and key, not the note's colour.
            code = edo_code_of(notes[order], edo_first, use10, self.drums)
            self.chan, self.key = (code & 15).astype(np.uint8), ((code >> 8) & 0x7F).astype(np.uint8)
            self.port = (code >> 24).astype(np.uint8)
            del code
            if one_sound:
                self._one_sound()
        del slot, order
        self._edo_set(edo_first)
        self._finish(self._edo_ccs(ccs))

    def _edo_set(self, edo_first):
        """31-EDO: channels' tunings (playback.edo_tuning) for BASSMIDI's event list, and SysEx (edo_sysex) starting
        each piece's track; none otherwise."""
        self.tunes, self.sysex = [], {}
        if edo_first is not None:
            from files.playback import edo_keys_moved, edo_sysex, edo_tuning
            self.tunes, self.sysex = edo_tuning(edo_first), edo_sysex(edo_first)
            self.edo_keys = edo_keys_moved()

    def _edo_ccs(self, ccs):
        """ccs as played: 31-EDO = each on every channel of its colour's group (playback.edo_fan, like live)."""
        global _fanned
        if self.edo_first is None or not ccs:
            return ccs
        key = (self.edo_first, self.drums)
        got = _fanned  # same ccs list as last time: reuse its fanned list.
        if got is not None and got[0] is ccs and got[1] == key:  # a loaded MIDI's millions of controllers would be
        # fanned at every edit otherwise.
            return got[2]
        from files.playback import edo_fan
        out = sorted([(t, m2) for t, m in ccs for m2 in edo_fan(m, self.edo_first, self.drums)], key=lambda e: e[0])
        _fanned = (ccs, key, out)  # in order, as _finish expects.
        return out

    def _one_sound(self):
        """31-EDO rows as live play sounds them: an overlapping note ends where the next on its row starts; the run's
        last ends at its furthest end; zero-length notes go. Plain on / off pairs would cut long notes short."""
        if len(self.start) < 2:
            return
        idx, new_end = one_sound(self.start, self.end, self.key, self.chan, self.port)
        self.start, self.end = self.start[idx], new_end[idx]
        self.key, self.vel, self.chan, self.port = self.key[idx], self.vel[idx], self.chan[idx], self.port[idx]

    @classmethod
    def joined(cls, notes, part, ccs, ports, use10, ppq, bpm, tempo, edo_first, one=False, drums=False, near=0):
        """Song of your notes merged into part (an EdoPart) without re-sorting its notes. one = one sound a row, redone
        only on the rows your notes touch (a full build froze the window 0.65 s at 4 M notes)."""
        self = cls.__new__(cls)
        self.edo_first, self.ppq, self.drums = edo_first, ppq, bool(drums)
        self.tempo = list(tempo) if tempo else [(0, int(round(60e6 / bpm)))]
        self.map = TimeMap(ppq, self.tempo, near, ORIGIN_BACK_S)
        own = list(edo_columns(notes, edo_first, use10, drums))
        if one and part.one is None:  # made now if missing.
            part.__init__(part.rows, edo_first, True, part.drums)
        cols = (part.start, part.end, part.key, part.vel, part.chan, part.port)
        if not one:
            keep, ends = None, part.end
        elif not len(own[0]):
            _, keep, ends = part.one
        else:  # only your rows are redone, in row order (no re-sort of the loaded notes).
            ro, keep, ends = part.one
            touched = np.zeros(1 << 19, bool)
            o_row = _rows(own[2], own[4], own[5])
            touched[o_row] = True
            mine = ro[touched[part.row[ro]]].astype(np.int64)  # their notes on those rows, by row then start.
            row = part.row[mine].astype(np.int64)
            oo = np.lexsort((own[0], o_row))  # yours sorted the same way; before a loaded note at the same row + tick.
            lo = int(min(part.start[mine].min() if len(mine) else 0, own[0].min()))
            p_s, o_s = part.start[mine] - lo, own[0][oo] - lo
            if int(max(p_s.max() if len(p_s) else 0, o_s.max())) >= 1 << 44:  # huge-tick songs: ticks ranked, which
            # keeps order and ties within 44 bits.
                u = np.unique(np.concatenate([p_s, o_s]))
                p_s, o_s = np.searchsorted(u, p_s), np.searchsorted(u, o_s)
            comp = (row << 44) | p_s
            at = np.searchsorted(comp, (o_row[oo] << 44) | o_s, "left")
            src = np.insert(mine, at, -1 - oo)  # loaded notes: their index; yours: -1 - your number.
            r = np.insert(row, at, o_row[oo])
            s = np.insert(part.start[mine], at, own[0][oo])
            e = np.insert(part.end[mine], at, own[1][oo])
            del comp, row
            end_o, keep_o = _one_sound_rows(r, s, e)
            keep, ends = keep.copy(), ends.copy()
            theirs = src >= 0
            keep[src[theirs]], ends[src[theirs]] = keep_o[theirs], end_o[theirs]
            k = -1 - src[~theirs]
            o_keep, o_end = np.zeros(len(own[0]), bool), np.empty(len(own[0]), np.int64)
            o_keep[k], o_end[k] = keep_o[~theirs], end_o[~theirs]
            own = [a[o_keep] for a in own]
            own[1] = o_end[o_keep]
        pos = np.flatnonzero(keep) if keep is not None else None
        base = [a[pos] for a in cols] if pos is not None else list(cols)
        if pos is not None:
            base[1] = ends[pos]
        # yours go before loaded notes starting at or after them (stable sort, yours first).
        p0 = np.searchsorted(part.start, own[0], "left")
        at = np.searchsorted(pos, p0, "left") if pos is not None else p0
        self.start, self.end, self.key, self.vel, self.chan, self.port = (
            np.insert(b, at, x) if len(x) else b for b, x in zip(base, own))
        self._edo_set(edo_first)
        self._finish(self._edo_ccs(ccs))
        return self

    @classmethod
    def on_channels(cls, notes, chans, ccs, ppq, bpm, tempo=None):
        """Song from note rows (start, end, key, velocity), stream channels chans (port x 16 + channel) and CC lines
        [(tick, message)]. Keys over 127 left out."""
        self = cls.__new__(cls)
        notes = np.asarray(notes)
        chans = np.zeros(len(notes), np.int64) if chans is None else np.asarray(chans, np.int64)
        if len(notes):
            keep = notes[:, 2] <= 127
            notes, chans = notes[keep], chans[keep]
        else:
            notes = np.zeros((0, 4), np.int64)
        self.edo_first, self.tunes, self.sysex, self.ppq = None, [], {}, ppq
        self.tempo = list(tempo) if tempo else [(0, int(round(60e6 / bpm)))]
        self.map = TimeMap(ppq, self.tempo)
        order = np.argsort(notes[:, 0], kind="stable") if len(notes) else np.zeros(0, np.int64)
        self.start, self.end = notes[order, 0].astype(np.int64), notes[order, 1].astype(np.int64)
        self.key = notes[order, 2].astype(np.uint8)
        self.vel = np.clip(notes[order, 3], 1, 127).astype(np.uint8)
        self.chan, self.port = (chans[order] & 15).astype(np.uint8), (chans[order] >> 4).astype(np.uint8)
        self._finish(ccs)
        return self

    def _finish(self, ccs):
        global _fanned
        n = len(self.start)
        got = _fanned
        if got is not None and ccs is got[2]:  # 31-EDO's list again: already sorted, its ticks kept.
            if len(got) < 4:
                _fanned = got = got + (np.array([t for t, _ in ccs], np.int64),)
            self.ccs, self.cc_ticks = ccs, got[3]
        else:
            self.ccs = sorted(ccs, key=lambda e: e[0]) if ccs else []
            self.cc_ticks = np.array([t for t, _ in self.ccs], np.int64)
        # longest note: how far back a note can start and still be held at a tick.
        self.longest = int((self.end - self.start).max()) if n else 0
        self.first = self.frame(int(self.start[0])) if n else 0
        self.last = self.frame(int(self.end.max())) if n else 0
        self._bass = None  # BASSMIDI's event list, made once (under _bass_lock).
        self._bass_lock = threading.Lock()
        self._speeds = None  # vibrato speeds of the CC lines, made once.
        self._pedals = self._porta = None  # pedal and portamento moves of the CC lines, made once.

    def __len__(self):
        return len(self.start)

    def frame(self, tick):
        return int(round(self.map.sec(tick) * RATE))

    def frames(self, ticks):
        """frame() for many ticks at once, same answers."""
        m = self.map
        tk = np.asarray(m.ticks, np.int64)
        ticks = np.asarray(ticks, np.int64)
        i = np.maximum(np.searchsorted(tk, ticks, "right") - 1, 0)
        secs, spt = np.asarray(m.secs, np.float64), np.asarray(m.spt, np.float64)
        return np.rint((secs[i] + (ticks - tk[i]) * spt[i]) * RATE).astype(np.int64)

    def tick_at(self, frame):
        """First tick at or after the frame."""
        t = int(self.map.tick(frame / RATE))
        while self.frame(t) < frame:
            t += 1
        return t

    def piece_start(self, f0, last=None, pre=PRE, pedal=True):
        """(tick a piece from frame f0 starts at, tick notes count from: ones ending after it sound). last: song's last
        frame; f0 past it counts as last, so the ring after the last note is still made. pre: seconds early; pedal:
        False leaves out a pedal down there."""
        last = self.last if last is None else last
        pre += self.late_s
        t_pre = self.tick_at(max(0, min(f0, last) - int(pre * RATE)))
        floor = self.tick_at(max(0, min(f0, last) - int(HELD_PRE * RATE)))
        # a pedal down at the start: from where it went down, so notes let go under it still ring.
        if self._pedals is None:
            code = np.array([m for _, m in self.ccs], np.int64)
            self._pedals, self._porta = pedal_moves(np.asarray(self.cc_ticks), code), porta_moves(self.cc_ticks, code)
        if len(self._pedals[0]):
            def heard(pc, d):
                a, b = np.searchsorted(self.start, (d - self.longest, t_pre), "left").tolist()
                return bool(((self.port[a:b].astype(np.int64) % 16 * 16 + self.chan[a:b] == pc) & (self.end[a:b] > d)).any())
            down = pedal_since(self._pedals, t_pre, heard)
            if down is not None and pedal:
                d = max(down, floor)
                if d < t_pre and int(np.diff(np.searchsorted(self.start, (d, t_pre)))[0]) <= PEDAL_MOST:
                    t_pre = d
        t0 = t_pre
        lo = int(np.searchsorted(self.start, t0 - self.longest, "left"))
        held = lo + np.flatnonzero((self.start[lo:] < t0) & (self.end[lo:] > t0))
        if len(held):
            t0 = max(min(int(self.start[held].min()), t0), floor)
        return t0, t_pre

    def pre_frames(self, f0):
        """Frames a piece from f0 starts early (BASSMIDI's render pre)."""
        return f0 - self.frame(self.piece_start(f0)[0])

    def midi(self, f0, f1):
        """Piece f0..f1 (frames) as MIDI bytes + frames to drop at its start (None, 0 when no notes sound in it)."""
        t_end = self.tick_at(f1 + int(POST_S * RATE))  # a little past it (POST_S).
        t0, t_pre = self.piece_start(f0)
        tracks = self.tracks(t0, t_pre, t_end)
        if not tracks:
            return None, 0
        rt = Retime(self, t0, t_end)  # one tempo, a tick a frame: any PPQ fits.
        buf = PieceMidi(b"MThd" + (6).to_bytes(4, "big") + (1).to_bytes(2, "big") + (len(tracks) + 1).to_bytes(2, "big")
                        + FRAME_PPQ.to_bytes(2, "big") + rt.tempo_track())
        for c in tracks:
            rt.append(buf, memoryview(c)[8:])
        buf.lfo_phases = lambda block: rt.lfo_phases(self.swings_at, block)
        return buf, f0 - rt.zero

    def swings_at(self, frame, block):
        """Swings of this song's own controllers at a frame."""
        if self._speeds is None:
            at = [i for i, (_, m) in enumerate(self.ccs) if m & 0x7FF0 == 0xB0 | 76 << 8]
            self._speeds = vibrato_speeds(self.frames(np.asarray(self.cc_ticks)[at]) if at else [],
                                          np.array([self.ccs[i][1] for i in at], np.int64))
        return swings(self._speeds, frame, block)

    def tracks(self, t0, t_pre, t_end, file_ports=(), moved=None):
        """Notes + CC lines from tick t0 to t_end as MTrk chunks, one per port ([] = none). Notes ending after t_pre
        sound in it. file_ports: a loaded MIDI's ports; their channel 10 stays drums."""
        lo = int(np.searchsorted(self.start, t0 - self.longest, "left"))
        hi = int(np.searchsorted(self.start, t_end, "left"))
        idx = lo + np.flatnonzero(self.end[lo:hi] > t_pre)  # notes still sounding after t_pre.
        c0, c1 = int(np.searchsorted(self.cc_ticks, t0, "left")), int(np.searchsorted(self.cc_ticks, t_end, "left"))
        if not len(idx) and c0 == c1:
            return []
        # events as NumPy arrays, not Python objects (a dense piece holds millions). Order on a shared tick: ends 0, CC
        # 1, starts 2.
        n = len(idx)
        from files.playback import cc_before
        cc = [(0, m) for m in cc_before(self.ccs, t0)] + self._glides(idx, t0) + [(t - t0, m) for t, m in self.ccs[c0:c1]]
        cm = np.array([m for _, m in cc], np.int64)
        tick = np.concatenate([self.end[idx] - t0, np.maximum(self.start[idx], t0) - t0,
                               np.array([t for t, _ in cc], np.int64)])
        order = np.concatenate([np.zeros(n, np.int8), np.full(n, 2, np.int8), np.ones(len(cc), np.int8)])
        ch = self.chan[idx]
        st = np.concatenate([0x80 | ch, 0x90 | ch, ((cm & 0xF0) | (cm & 15)).astype(np.uint8)])
        d1 = np.concatenate([self.key[idx], self.key[idx], ((cm >> 8) & 0x7F).astype(np.uint8)])
        d2 = np.concatenate([np.zeros(n, np.uint8), self.vel[idx], ((cm >> 16) & 0x7F).astype(np.uint8)])
        port = np.concatenate([self.port[idx], self.port[idx], (cm >> 24).astype(np.uint8)])
        del cm, ch
        tracks = []
        used = np.unique(port).tolist()
        moved = {} if moved is None else moved  # the port each moved port plays on (handed back to the caller).
        if file_ports and self.edo_first is None:
            # Shapes move to ports the loaded MIDI leaves free: its instruments, volume and drums stay off them. All 16
            # used: shared.
            free = [q for q in range(16) if q not in file_ports and q not in used]
            for p in used:
                if p % 16 in file_ports and free:
                    moved[p] = free.pop(0)
        for p in used:
            sel = np.flatnonzero(port == p)
            sel = sel[np.lexsort((order[sel], tick[sel]))]
            q = moved.get(p, p)
            # 31-EDO's channel 10 is drums (EDO_DRUMS).
            drums = q % 16 in file_ports or (getattr(self, "drums", False) and q == EDO_DRUMS >> 4)
            head = [(0, b"\xff\x21\x01" + bytes([q & 127]))] + ([] if drums else [(0, _MELODIC_10)])
            head += [(0, s) for s in getattr(self, "sysex", {}).get(q, ())]  # 31-EDO channel tunings.
            tracks.append(_track(head, _messages(tick[sel], st[sel], d1[sel], d2[sel])))
        return tracks

    def _glides(self, idx, t0):
        """[(tick from t0, message)]: the key each portamento note glides from (CC 84), when its previous note on the
        channel is outside the piece."""
        if not self._porta or not len(idx):  # piece_start sets _porta first.
            return []
        pc = self.port.astype(np.int64) % 16 * 16 + self.chan
        out = []
        for c, (t, on) in self._porta.items():
            on_c = np.flatnonzero(pc == c)
            at = np.searchsorted(on_c, idx[pc[idx] == c])
            at = at[at > 0]
            was = on_c[at - 1]
            now = on_c[at]
            k = np.searchsorted(t, self.start[now], "right") - 1
            for i, w in zip(now[(k >= 0) & on[k] & ~np.isin(was, idx)].tolist(),
                            was[(k >= 0) & on[k] & ~np.isin(was, idx)].tolist()):
                out.append((max(int(self.start[i]), t0) - t0,
                            0xB0 | int(self.chan[i]) | 84 << 8 | int(self.key[w]) << 16 | int(self.port[i]) << 24))
        return out

    def bass_events(self):
        """The whole song as BASSMIDI's event list, in frames at one tempo (FRAME_PPQ). Tempo changes make its clock
        drift, as BASSMIDI's file player does."""
        with self._bass_lock:
            return self._bass_now()

    def _bass_now(self):
        if self._bass is None:
            from files import synth
            if len(self):
                s = self.frames(self.start)
                # a note's end may share its start's frame: the order keeps it after the start; a zero-length note gets
                # one frame, else it hangs.
                e = np.maximum(self.frames(self.end), s + (self.end <= self.start))
                rows = np.stack([s, e, self.key, self.vel], axis=1)
            else:
                rows = np.zeros((0, 4), np.int64)
            chans = self.port.astype(np.int64) * 16 + self.chan
            cf = self.frames(self.cc_ticks) if len(self.ccs) else ()
            msgs = [(m & 0xF0, (m >> 8) & 0x7F, (m >> 16) & 0x7F, (m >> 24) * 16 + (m & 15)) for _, m in self.ccs]
            cc = [(int(f), *x) for f, x in zip(cf, msgs)]
            extra = synth.cc_events(cc)
            extra_o = synth.cc_events([(int(t), *x) for t, x in zip(self.cc_ticks, msgs)])["tick"]  # same events in
            # song ticks.
            tunes = getattr(self, "tunes", ())
            if tunes:  # 31-EDO channels retuned at the start.
                tune = np.array([(synth._EV_SCALETUNING, max(0, min(16383, int(round(8192 + c * 8192 / 100)))) | n << 16,
                                  ch, 0, 0) for ch, cents in tunes for n, c in enumerate(cents)], synth.EVENT)
                extra = np.concatenate([tune, extra]) if len(extra) else tune
                extra_o = np.r_[np.zeros(len(tune), np.int64), extra_o]
            used = sorted({int(c) for c in np.unique(chans)} | {int(c[4]) for c in cc})
            kit = EDO_DRUMS if getattr(self, "drums", False) else -1  # 31-EDO's channel 10 is drums.
            drums = np.array([(synth._EV_DRUMS, 1 if c == kit else 0, c, 0, 0) for c in used if c % 16 == 9],
                             synth.EVENT)
            extra = np.concatenate([drums, extra]) if len(drums) else extra
            extra_o = np.r_[np.zeros(len(drums), np.int64), extra_o]
            self._bass = synth.events(rows, FRAME_PPQ, 60e6 / FRAME_US, chans, extra, True,
                                      orig=(self.start, self.end, extra_o))
        return self._bass


_FIELDS = ("start", "end", "key", "vel", "chan", "port")


def _ends_tick(song):
    return int(song.end.max()) if len(song) else 0


def same_tempo(a, b):
    """True when two Songs' tempos match up to the last note of either. Another origin = not the same: every frame
    moved."""
    if a.map.origin != b.map.origin:
        return False
    if a.tempo == b.tempo:
        return True
    far = max(_ends_tick(a), _ends_tick(b))
    return [p for p in a.tempo if p[0] <= far] == [p for p in b.tempo if p[0] <= far]


def changed_ticks(a, b):
    """(first tick, last tick) of what differs between two Songs with the same tempo; None = same sound. A changed CC
    line reaches the song's end."""
    lo = hi = None
    na, nb = len(a), len(b)
    n = min(na, nb)
    if na != nb or any(not np.array_equal(getattr(a, k), getattr(b, k)) for k in _FIELDS):
        diff = np.zeros(n, bool)
        for k in _FIELDS:
            diff |= getattr(a, k)[:n] != getattr(b, k)[:n]
        first = int(np.argmax(diff)) if diff.any() else n
        rdiff = np.zeros(n, bool)
        for k in _FIELDS:
            rdiff |= getattr(a, k)[na - n:][::-1] != getattr(b, k)[nb - n:][::-1]
        same_end = int(np.argmax(rdiff)) if rdiff.any() else n
        same_end = min(same_end, n - first)
        for s in (a, b):
            part = slice(first, len(s) - same_end)
            if part.stop > part.start:
                t0, t1 = int(s.start[part].min()), int(s.end[part].max())
                lo = t0 if lo is None else min(lo, t0)
                hi = t1 if hi is None else max(hi, t1)
    if a.ccs != b.ccs:
        k = 0
        while k < min(len(a.ccs), len(b.ccs)) and a.ccs[k] == b.ccs[k]:
            k += 1
        t0 = min(t for t in ([a.ccs[k][0]] if k < len(a.ccs) else []) + ([b.ccs[k][0]] if k < len(b.ccs) else []))
        t1 = max(_ends_tick(a), _ends_tick(b), t0)
        lo = t0 if lo is None else min(lo, t0)
        hi = t1 if hi is None else max(hi, t1)
    return None if lo is None else (lo, hi)


CARD_LOCK = threading.Lock()  # one piece on the graphics card at a time (Rendered ahead and the Hz preview).
PIECE_PREFIX = "spiderweb-piece-"  # piece MIDI files in the temp folder, deleted once made.
OLD_PIECE_S = 600  # older piece files are leftovers from a closed Spiderweb.
_cleaned = []


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _clean_old_pieces():
    """Deletes old piece files in the temp folder once per run; a new one may belong to another Spiderweb."""
    if _cleaned:
        return
    _cleaned.append(True)
    folder, now = tempfile.gettempdir(), time.time()
    try:
        names = [n for n in os.listdir(folder) if n.startswith(PIECE_PREFIX) and n.endswith(".mid")]
    except OSError:
        return
    for n in names:
        p = os.path.join(folder, n)
        try:
            if now - os.path.getmtime(p) > OLD_PIECE_S:
                os.remove(p)
        except OSError:
            pass


LOW_MEMORY = 512 << 20  # bytes left on the PC under which pieces stop (Kestrel out of memory ends the program)
RESUME_MEMORY = 3 << 29  # bytes left (1.5 GB) before making goes on after that ...
RESUME_MORE = 1 << 30  # ... and this much more than was left then, or LOW_WAIT_S later: a piece may never fit
LOW_WAIT_S = (10.0, 20.0, 40.0)  # seconds until the 1st, 2nd, later tries with 1.5 GB left but not more than then
LOW_LOOK_S = 2.0  # seconds between looks whether memory is back


class LowMemory(Exception):
    """A piece stopped because the PC was nearly out of memory. no_room: kestrel's SynthError when its soundfonts don't
    fit."""

    no_room = None


def _room_for(call, *args):
    """call(*args); kestrel's "soundfonts don't fit" comes out as LowMemory."""
    try:
        return call(*args)
    except Exception as e:
        if not getattr(e, "low_memory", False):
            raise
        low = LowMemory()
        low.no_room = e
        raise low from None


def _low_memory():
    from files.system import memory_left
    left = memory_left()
    return left is not None and left < LOW_MEMORY


def _need_memory():
    """Before anything goes to the card: low = Merlin's kept memory let go first; still low = LowMemory."""
    if _low_memory():
        from files import kestrel
        kestrel.merlin_let_go_now()
        if _low_memory():
            raise LowMemory


class _Watched:
    """A piece's cancel sign that also stops its MIDI being made when memory runs low (low: that was why)."""

    def __init__(self, cancel):
        self.cancel, self.low = cancel, False

    def is_set(self):
        if self.cancel.is_set():
            return True
        self.low = self.low or _low_memory()
        return self.low


def _card_one(song, engine, opts, fonts, card, f0, f1, cancel, progress, plain=False, built=None):
    """One piece on the card: float32 (frames, 2), maybe shorter (end silence left out), or None when cancelled. plain:
    never counted. built(): called once its MIDI is made."""
    from files import kestrel
    _room_for(kestrel.check_room_first, fonts, card)  # before its MIDI is made for nothing at every try
    watch = _Watched(cancel)
    # built() after the MIDI only: a counted try re-cut plain calls it from the last part; an error: _work sets it.
    if not plain and engine == "merlin" and getattr(song, "counts_notes", False) and kestrel.repeat_marks():
        kept = kestrel.kept_for(fonts, card)  # how far back ended notes still sound: the soundfonts' longest release.
        if kept is not None:
            song.release_s = kept.longest_release()
        data, skip = song.midi(f0, f1, counted=True, cancel=watch)  # stacks of identical notes sent once.
        if built is not None:
            built()
    else:
        data, skip = song.midi(f0, f1, cancel=watch) if hasattr(song, "lm") else song.midi(f0, f1)
        if built is not None:
            built()
    if cancel.is_set():
        return None
    if watch.low:
        raise LowMemory
    if data is None:  # no notes: silence, no piece.
        return np.zeros((f1 - f0, 2), np.float32)
    with CARD_LOCK:
        if cancel.is_set():
            return None
        _need_memory()
        loaded = _room_for(kestrel.loaded_for, fonts, card)
        _need_memory()
        _clean_old_pieces()  # pieces go to the connector as bytes, not files (user 2026-11-03).
        o = {"block": opts["block"], "clock_seed": getattr(data, "clock_seed", 0.0),
             "lfo_phases": data.lfo_phases(opts["block"] if engine == "kestrel" else 0)}
        if engine == "kestrel":
            o.update(voices=opts["voices"], interpolation=opts["interpolation"], min_velocity=opts["min_velocity"])
            if opts.get("rts"):
                o.update({k: opts[k] for k in ("rts", "rts_hz", "rts_tol", "rts_hitch", "rts_seed")}, rts_origin=f0 - skip)
        piece = kestrel.Piece(loaded, data, engine, skip, f1 - f0, **o)
        del data  # let go before the long wait: the connector has its own copy.
        try:
            while True:
                state = piece.wait(0.05)
                if cancel.is_set():
                    piece.cancel()
                    return None
                if state != kestrel.RUNNING:
                    break
                if _low_memory():
                    piece.cancel()
                    raise LowMemory
                if progress:
                    progress(piece.status()["progress"])
            if state == kestrel.FAILED:
                from files.synth import SynthError
                raise SynthError("playback.kestrel_failed", err=piece.error() or "?")
            if state != kestrel.DONE:
                return None
            return piece.audio()
        finally:
            piece.close()


def card_piece(song, engine, opts, fonts, card, f0, f1, cancel, progress=None, piece_most=None, one=None,
               built=None):
    """Song frames f0..f1 on the card. Returns (float32 (frames, 2) or None if cancelled, ring's end or None). opts:
    App.ahead_opts; piece_most: bytes per piece at most; one: makes one part; built: called once the last MIDI is
    made."""
    if one is None:
        def on_card(a, b, c, p, plain=False):
            return _card_one(song, engine, opts, fonts, card, a, b, c, p, plain, built if b == f1 else None)

        def one(a, b, c, p):
            from files.ahead_loaded import TooBigPlain
            try:
                return on_card(a, b, c, p)
            except TooBigPlain:  # a counted piece that has to go plain: re-cut into plain-size parts.
                parts = []  # each part plain: counted again it would raise again, uncaught, and playing would stop
                for a2, b2 in song.spans(a, b, PIECE_MOST):
                    got = on_card(a2, b2, c, None, True)
                    if got is None:
                        return None
                    if len(got) < b2 - a2:
                        got = np.concatenate([got, np.zeros((b2 - a2 - len(got), 2), np.float32)])
                    parts.append(got)
                return np.concatenate(parts)
    spans = song.spans(f0, f1, piece_most) if piece_most and hasattr(song, "spans") else [(f0, f1)]
    if len(spans) == 1:
        out = one(f0, f1, cancel, progress)
    else:  # a dense wall's block in parts, one after another, joined: one piece never takes GBs.
        parts = []
        for k, (a, b) in enumerate(spans):
            got = one(a, b, cancel, progress and (lambda p, k=k: progress((k + p) / len(spans))))
            if got is None:
                return None, None
            if len(got) < b - a:
                got = np.concatenate([got, np.zeros((b - a - len(got), 2), np.float32)])
            parts.append(got)
        out = np.concatenate(parts)
        del parts
    if out is None:
        return None, None
    end = None
    if out is not None and len(out) < f1 - f0 and f0 + len(out) >= song.last:
        end = f0 + len(out)
    elif out is not None and len(out) < f1 - f0:  # silence at the end was left out: put back.
        out = np.concatenate([out, np.zeros((f1 - f0 - len(out), 2), np.float32)])
    elif out is not None and f1 > song.last:  # Merlin returns the whole piece: find the ring's end here.
        end = _died_at(out, f0, song.last + int(getattr(song, "late_s", 0.0) * RATE))
    return out, end


SILENT = 1e-5  # -100 dB: below this the ring counts as died away.


def _died_at(out, f0, last):
    """Song frame the sound fell silent for good in this piece, or None."""
    start = max(0, last - f0)
    if start >= len(out):
        return None
    loud = np.flatnonzero(np.abs(out[start:]).max(axis=1) > SILENT)
    at = start + (int(loud[-1]) + 1 if len(loud) else 0)
    return f0 + at if at < len(out) else None


class _Job:
    """One piece being made: blocks first .. first + count - 1."""

    def __init__(self, first, count, vers):
        self.first, self.count, self.vers = first, count, vers  # each block's version at its start.
        self.cancel = threading.Event()
        self.progress = 0.0  # 0..1 (the grey clears along it).
        self.result = self.error = None  # float32 (frames, 2): count blocks, fewer at the song's end.
        self.end = None  # song frame the sound died away at, if it did in this piece.
        self.took = 0.0
        self.lowered = False
        self.low = False  # stopped: the PC was nearly out of memory ...
        self.no_room = None  # ... its soundfonts don't fit (kestrel's SynthError).
        self.refill = False  # whole-RUN refill made while far enough ahead.
        self.finished = False
        self.built = threading.Event()  # its MIDI is made: the next piece may start.
        self.prev = None  # job before it, still being made when it started.


class Maker:
    """Makes the song's blocks ahead of the play line. engine: "merlin" / "kestrel" / "bassmidi"; opts: App.ahead_opts;
    fonts: soundfont list; card: shared graphics card; synth: files.synth.Synth with soundfonts open (BASSMIDI only)."""

    def __init__(self, engine, opts, fonts, card="", synth=None):
        self.engine, self.opts, self.fonts, self.card, self.synth = engine, dict(opts), list(fonts), card, synth
        from files.kestrel import rts_late
        self.late_s = rts_late(self.opts) if engine == "kestrel" else 0.0
        self.song = None
        self.span = (0, 0)  # frames with sound: first note .. the ring's end.
        self.blocks = {}  # block -> audio (BLOCK frames each).
        self.ver = {}  # block -> version (a change drops a piece still making it).
        self.jobs = []
        self.threads = []
        self.ends = {}  # block -> frame the sound died away at.
        self.took = []  # seconds the last pieces took: [(seconds, blocks)].
        self.error = None  # first piece's error text (the caller shows it).
        self.short = None  # stopped for low memory: bytes that must be left before making goes on.
        self.no_room = None  # why, when it's the soundfonts that don't fit (kestrel's SynthError).
        self._looked = 0.0  # when that was last looked at.
        self._stops = (0, 0.0)  # (stops for low memory since a piece was last made, when the last was).
        self._last_try = False  # the try at the play line was used (try_once).
        self._lock = threading.Lock()
        self._free = (0.0, None)  # (time free memory was last asked, its answer).
        self.lowered = False  # lowered by itself: new pieces use a lower voice limit.
        self.low = set()  # blocks made lowered; made again at the full limit once calm.
        self._to_card = None  # soundfonts' trip to the card: a Thread; False = already there.
        self._spread = False  # refill made side by side: no whole RUNs until far enough ahead.

    def held_bytes(self):
        return sum(b.nbytes for b in list(self.blocks.values()))

    def room(self):
        """MEMORY (user 2026-11-03): seconds ahead the sound may take: held now + MEMORY_SHARE of free memory, less
        BEHIND. 1 s = BYTES_A_SECOND (0.38 MB)."""
        from files.system import free_memory
        now = time.monotonic()
        if now - self._free[0] > FREE_EVERY:
            self._free = (now, free_memory())
        free = self._free[1]
        if free is None:
            return float("inf")
        return max(BLOCK_S, (self.held_bytes() + free * MEMORY_SHARE) / BYTES_A_SECOND - BEHIND)

    def piece_most(self):
        """Bytes a loaded MIDI's piece may copy: PIECE_MOST, less when free memory is low (Merlin's working memory is
        ~5x the piece: measured, a 249 MB piece added 1.3 GB)."""
        self.room()  # asks free memory again when due.
        free = self._free[1]
        if self.engine == "merlin" and getattr(self.song, "counted_here", lambda: False)():
            return COUNTED_MOST if free is None else max(PIECE_LEAST, min(COUNTED_MOST, int(free / 2)))
        return PIECE_MOST if free is None else max(PIECE_LEAST, min(PIECE_MOST, int(free / 16)))

    # ------------------------------------------------------------ the song

    def set_song(self, song):
        """A new song: every block made again."""
        if song is not None:
            song.late_s = self.late_s
            song.dodge_dips = self.engine == "bassmidi"
        self.song = song
        self.clear()
        self.span = (song.first, song.last + int(TAIL * RATE)) if song is not None and len(song) else (0, 0)

    def update_song(self, song):
        """The song changed: only the changed stretch (+ its ring, TAIL) is made again; another PPQ / tempo =
        everything. True when anything was thrown away."""
        if song is not None:
            song.late_s = self.late_s
            song.dodge_dips = self.engine == "bassmidi"
        old = self.song
        if old is None or song is None or old.ppq != song.ppq or old.edo_first != song.edo_first or \
                getattr(old, "drums", False) != getattr(song, "drums", False) or not same_tempo(old, song):
            self.set_song(song)
            return True
        lo_old, lo_new = getattr(old, "lm", None), getattr(song, "lm", None)
        if lo_old is not None or lo_new is not None:  # loaded MIDI: its part the same, so your shapes are compared.
            if lo_old is None or lo_new is None or old.key != song.key:
                self.set_song(song)  # makes only from the play line.
                return True
            span = changed_ticks(old.own, song.own)
        else:
            span = changed_ticks(old, song)
        if span is None:
            self.song = song  # same sound: the newer copy kept.
            return False
        self.song = song
        self.span = (song.first, song.last + int(TAIL * RATE)) if len(song) else (0, 0)
        if not len(song):
            self.clear()
            return True
        self.clear(song.frame(span[0]), song.frame(span[1]) + int(TAIL * RATE))
        return True

    def clear(self, lo=None, hi=None):
        """Drops the blocks between frames lo and hi (all if no lo) and stops making them."""
        with self._lock:
            for i in list(self.ver.keys() | self.blocks.keys() | self.ends.keys()):
                if lo is None or (i + 1) * BLOCK > lo and i * BLOCK < hi:
                    self._drop(i)
            for job in self.jobs:
                if lo is None or (job.first + job.count) * BLOCK > lo and job.first * BLOCK < hi:
                    job.cancel.set()
                    for i in range(job.first, job.first + job.count):
                        self._drop(i)
            self.jobs = [j for j in self.jobs if not j.cancel.is_set()]
        if self.song is not None and len(self.song):
            self._set_end()

    def _drop(self, i):
        self.ver[i] = self.ver.get(i, 0) + 1
        self.blocks.pop(i, None)
        self.ends.pop(i, None)
        self.low.discard(i)

    def _set_end(self):
        """Sound ends where a piece found the ring died away, else TAIL after the last note. An end found before the
        last note is from an older song: ignored."""
        last = self.song.last
        self.span = (self.span[0], int(min([last + int(TAIL * RATE)] + [e for e in self.ends.values() if e >= last])))

    # ------------------------------------------------------------ what to make

    def wanted(self, anchor, ahead_s):
        """Blocks from the anchor to ahead_s seconds on, in the order needed."""
        lo, hi = self.span
        if hi <= lo:
            return []
        at = max(anchor, lo)
        if at >= hi:
            return []
        return list(range(at // BLOCK, (min(at + int(ahead_s * RATE), hi - 1)) // BLOCK + 1))

    def _line_made(self, want):
        """How many blocks of want are made in a row from its start."""
        n = 0
        while n < len(want) and want[n] in self.blocks:
            n += 1
        return n

    def _busy(self, i):
        return any(j.first <= i < j.first + j.count for j in self.jobs)

    def step(self, anchor, ahead_s, moving=True):
        """Collects, drops far blocks, starts missing ones near the anchor; True if anything changed."""
        changed = self._collect()
        room = self.room()
        limit = min(ahead_s, room)
        want = self.wanted(anchor, limit)
        line_made = self._line_made(want)
        most = GPU_WORKERS if self.engine in ("merlin", "kestrel") else CPU_WORKERS
        chained = self.engine == "merlin" and getattr(self.song, "counted_here", lambda: False)()
        if chained:
            most = OVERLAP_WORKERS  # Merlin: the next MIDI is made during this piece; the card still does one at a
            # time.
        # Slower of the last two pieces: the 8-piece average lags into slow stretches.
        speed = min((c * BLOCK_S / max(1e-6, s) for s, c in self.took[-2:]), default=None)
        low = line_made * BLOCK_S < HOLD_FULL * limit
        if not low:
            self._spread = False
        slow = self._spread or (speed is not None and speed < HOLD_SPEED)
        held = min(RUN, int(HOLD_SHARE * limit / BLOCK_S))  # blocks it may take short of Render ahead
        if not moving or low or speed is None or slow:
            held = 0  # stopped, low or slow: no waiting, small pieces side by side
        if held > 1:
            # waits for whole RUNs: made up to `held` past Render ahead, so the stretch never drops under it; a stretch
            # turning slow starts with all of it made (user 2026-11-28). The buffer text still says Render ahead at most
            wide = self.wanted(anchor, min(ahead_s + held * BLOCK_S, room))
            if wide and wide[-1] >= (self.span[1] - 1) // BLOCK:
                held = 0  # reaches the song's end: no waiting there
            else:
                want = wide
                line_made = self._line_made(want)
        keep = set(want)
        with self._lock:
            # Far blocks (behind the play line past BEHIND, or past the window) go farthest-first beyond KEPT_MOST_S and
            # free memory.
            far = [i for i in self.blocks
                   if i not in keep and not (anchor - BEHIND * RATE <= (i + 1) * BLOCK and i * BLOCK <= anchor)]
            budget = min(KEPT_MOST_S, max(0.0, self.room() - len(keep) * BLOCK_S))
            far.sort(key=lambda i: abs(i * BLOCK - anchor))
            for i in far[int(budget // BLOCK_S):]:
                del self.blocks[i]
                self.low.discard(i)
                changed = True
            for job in self.jobs:
                if not any(i in keep for i in range(job.first, job.first + job.count)):
                    job.cancel.set()
            self.jobs = [j for j in self.jobs if not j.cancel.is_set()]
        self.threads = [t for t in self.threads if t.is_alive()]
        if self.song is None or self.error or self.short and not self._memory_back():
            return changed
        if moving and low and most > 1:
            # BASSMIDI: a refill still running while the stretch runs low means a slow stretch began; remake it side by
            # side.
            with self._lock:
                for job in self.jobs:
                    if job.refill and not job.finished:
                        job.cancel.set()
                        self._spread = True
                        changed = True
                self.jobs = [j for j in self.jobs if not j.cancel.is_set()]
            slow = slow or self._spread
        if held > 1 and line_made and len(want) - line_made < held:
            return changed  # wait until `held` blocks are missing before the next piece
        if want and self.engine in ("merlin", "kestrel") and self._to_card is None:
            self._warm_card()
        k = 0
        while k < len(want) and len(self.threads) < most:
            i = want[k]
            if i in self.blocks or self._busy(i):
                k += 1
                continue
            # first piece short for a quick start, later ones RUN blocks
            n = FIRST_RUN if (k == 0 or want[k - 1] in self.blocks or self._busy(want[k - 1])) and \
                i == want[0] else RUN
            if moving and slow and most > 1:  # slow: one block per core, the next needed first
                n = 1
            run = [i]
            while len(run) < n and k + len(run) < len(want):
                j = want[k + len(run)]
                if j != run[-1] + 1 or j in self.blocks or self._busy(j):
                    break
                run.append(j)
            if held > 1 and line_made and run[-1] == want[-1] and len(run) < held:
                break  # a short end piece at Render ahead's edge waits for a whole RUN
            fit = getattr(self.song, "blocks_fit", None)  # loaded MIDI: dense parts get shorter pieces (memory)
            cap = self.piece_most() if fit is not None else None
            if fit is not None and len(run) > 1:  # refill far ahead: dense parts in short pieces; a block over
                # REFILL_MOST stays one piece, made in parts past cap
                run = run[:fit(i, len(run), min(cap, REFILL_MOST) if held > 1 and line_made else cap)]
            heavy = 0
            if fit is not None and most > 1:
                # BASSMIDI: heavy pieces wait while the running ones use BUSY_MOST; a smaller cap splits dense walls
                # into slow parts
                heavy = self.song.bytes_in(i * BLOCK, (i + len(run)) * BLOCK)
                with self._lock:
                    busy = sum(getattr(j, "heavy", 0) for j in self.jobs)
                if self.jobs and busy + heavy > BUSY_MOST * cap:
                    break
            job = _Job(i, len(run), [self.ver.get(j, 0) for j in run])
            job.heavy = heavy
            job.most = cap  # a block still over the cap is made in parts (card_piece)
            job.lowered = self.lowered
            job.refill = held > 1 and line_made > 0 and len(run) > 1
            with self._lock:
                # only counted Merlin pieces wait for the one before; BASSMIDI makes several side by side
                job.prev = next((j for j in self.jobs if j.first + j.count == i and not j.finished),
                                None) if chained else None
                self.jobs.append(job)
            t = threading.Thread(target=self._work, args=(job, self.song), daemon=True)
            t.start()
            self.threads.append(t)
            k += len(run)
            changed = True
        return changed

    def _warm_card(self):
        """Sends the soundfonts to the graphics card on their own thread; a failure is left to the piece."""
        from files import kestrel
        if kestrel.kept_for(self.fonts, self.card) is not None:
            self._to_card = False
            return

        def go():
            try:
                kestrel.loaded_for(self.fonts, self.card)
            except Exception:  # the piece that needs it reports the error
                pass
        self._to_card = threading.Thread(target=go, daemon=True, name="soundfonts to the card")
        self._to_card.start()

    def card_loading(self):
        """True while _warm_card is still sending the soundfonts."""
        return bool(self._to_card) and self._to_card.is_alive()

    def _memory_back(self):
        """After a stop for low memory: whether there is enough again (looked at every LOW_LOOK_S)."""
        from files.system import memory_left
        now = time.monotonic()
        if now - self._looked < LOW_LOOK_S:
            return False
        self._looked = now
        left = memory_left()
        n, at = self._stops
        waited = now - at >= LOW_WAIT_S[min(n, len(LOW_WAIT_S)) - 1]
        if left is not None and left < (RESUME_MEMORY if waited else self.short):
            return False
        self.short = None
        return True

    def try_once(self):
        """The play line is at a part not made for low memory: True = tried once more now (1.5 GB left)."""
        from files.system import memory_left
        left = memory_left()
        if self._last_try or left is not None and left < RESUME_MEMORY:
            return False
        self.try_now()
        return True

    def try_now(self, last=True):
        """Ends the wait for memory; last: no try_once after this one fails."""
        self.short, self._last_try = None, last
        if self.no_room:  # its soundfonts never got to the card: sent (and said) again
            self._to_card = None

    def _collect(self):
        changed = False
        with self._lock:
            done = [j for j in self.jobs if j.finished]
            self.jobs = [j for j in self.jobs if not j.finished]
            for job in done:
                changed = True
                if job.low:
                    from files.system import memory_left
                    self.no_room = job.no_room
                    self.short = max(RESUME_MEMORY, (memory_left() or 0) + RESUME_MORE)
                    self._looked = time.monotonic()
                    self._stops = (self._stops[0] + 1, self._looked)
                    continue
                if job.error:
                    self.error = self.error or job.error
                    continue
                if job.result is None:
                    continue
                self._stops, self._last_try = (0, 0.0), False
                for k in range(job.count):
                    i = job.first + k
                    if job.vers[k] != self.ver.get(i, 0):
                        continue  # changed while it was made: dropped
                    part = job.result[k * BLOCK:(k + 1) * BLOCK]
                    if len(part) < BLOCK:  # a short block is padded with silence: a short one read as the song's end
                        # cut off later notes; only the span's end ends the sound
                        part = np.concatenate([part, np.zeros((BLOCK - len(part), 2), np.float32)])
                    # own copy: a kept block must not hold the whole piece's buffer
                    self.blocks[i] = np.ascontiguousarray(part).copy() if job.count > 1 else part
                    (self.low.add if job.lowered else self.low.discard)(i)
                if job.end is not None:
                    self.ends[job.first] = job.end
                self.took = (self.took + [(job.took, job.count)])[-8:]
        if done and self.song is not None:
            self._set_end()
        return changed

    # ------------------------------------------------------------ making (a piece's own thread)

    def _work(self, job, song):
        started = time.perf_counter()
        f0 = job.first * BLOCK
        f1 = min((job.first + job.count) * BLOCK, max(self.span[1], f0 + 1))
        prev = job.prev
        job.prev = None  # frees the chain of finished jobs
        while prev is not None and not (prev.built.is_set() or prev.finished or prev.cancel.is_set() or
                                        job.cancel.is_set()):
            prev.built.wait(0.05)  # waits for the previous piece's MIDI: it hands over the notes still sounding
        try:
            if self.engine == "bassmidi":
                out = self._bass(job, song, f0, f1)
            else:
                out = self._card(job, song, f0, f1)
            if out is not None and not job.cancel.is_set():
                if not np.isfinite(out).all():  # no loud crack from a broken piece
                    out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
                job.result = out
        except (LowMemory, MemoryError) as e:  # (MemoryError: making its MIDI ran out)
            job.low, job.no_room = True, getattr(e, "no_room", None)
            if self.engine != "bassmidi":
                from files import kestrel
                kestrel.merlin_let_go_now()
        except Exception as e:  # the caller shows the message; the traceback goes to the log
            from files.synth import SynthError
            job.error = str(e) if isinstance(e, SynthError) else repr(e)
            if not isinstance(e, SynthError):
                errors.write_log(type(e), e, e.__traceback__, "Rendered ahead piece")
        job.took = time.perf_counter() - started
        job.built.set()
        job.finished = True

    def _bass(self, job, song, f0, f1):
        if getattr(song, "lm", None) is not None:  # loaded MIDI: card piece files read by BASSMIDI
            voices = self.opts["bass_voices"]

            def one(a, b, cancel, progress):
                data, skip = song.midi(a, b)
                if data is None:
                    return np.zeros((b - a, 2), np.float32)
                return self.synth.render_file(data, skip, b - a, voices, a, cancel,
                                              progress and (lambda n: progress(n / max(1, b - a))))
            out, end = card_piece(song, self.engine, self.opts, self.fonts, self.card, f0, f1, job.cancel,
                                  lambda p: setattr(job, "progress", p), getattr(job, "most", None), one)
            job.end = end
            return out
        stats = {}
        out = self.synth.render(song.bass_events(), FRAME_PPQ, f0, f1 - f0, self.opts["bass_voices"], False,
                                job.cancel, lambda n: setattr(job, "progress", n / max(1, f1 - f0)), stats,
                                pre=song.pre_frames(f0))  # held notes sound on from their start, as on the card
        if out is not None and stats.get("end") is not None:
            job.end = int(stats["end"])
            out = out[:max(0, job.end - f0)]
        return out

    def _card(self, job, song, f0, f1):
        out, end = card_piece(song, self.engine, self.opts, self.fonts, self.card, f0, f1, job.cancel,
                              lambda p: setattr(job, "progress", p), getattr(job, "most", None), built=job.built.set)
        job.end = end
        return out

    # ------------------------------------------------------------ playing / grey

    def take(self, at, n):
        """Up to n frames from frame at (sound thread); None = not made yet, empty = the end."""
        lo, hi = self.span
        if at >= hi:
            return np.zeros((0, 2), np.float32)
        if at < lo:  # before the first note: silence
            return np.zeros((min(n, lo - at), 2), np.float32)
        got = self.blocks.get(at // BLOCK)
        if got is None:
            return None
        start = at - (at // BLOCK) * BLOCK
        return got[start:start + min(n, hi - at)]

    def grey(self, lo, hi):
        """[(from, to)] song frames in lo..hi not made yet; a piece being made clears as it goes."""
        lo, hi = max(lo, self.span[0]), min(hi, self.span[1])
        spans = []
        if hi <= lo:
            return spans
        with self._lock:
            jobs = list(self.jobs)
        # walks made blocks and pieces, not every block: a zoomed-out long song has millions of them
        i0, i1 = lo // BLOCK, (hi - 1) // BLOCK
        made = sorted(i for i in list(self.blocks) if i0 <= i <= i1)
        holes, at = [], i0  # runs not made: [first, last]
        for i in made:
            if i > at:
                holes.append((at, i - 1))
            at = i + 1
        if at <= i1:
            holes.append((at, i1))
        # a piece being made fills in order, so only its part past progress is grey
        cuts = sorted((j.first * BLOCK, int(j.first * BLOCK + j.progress * j.count * BLOCK), j.first, j.count)
                      for j in jobs)
        for h0, h1 in holes:
            a, b = max(lo, h0 * BLOCK), min(hi, (h1 + 1) * BLOCK)
            pieces = [(a, b)]
            for c0, done, first, count in cuts:
                if first + count <= h0 or first > h1:
                    continue
                c1 = min(done, (first + count) * BLOCK)
                c0 = max(c0, h0 * BLOCK)
                left = []
                for p0, p1 in pieces:
                    if c1 <= p0 or c0 >= p1:
                        left.append((p0, p1))
                        continue
                    if p0 < c0:
                        left.append((p0, c0))
                    if c1 < p1:
                        left.append((c1, p1))
                pieces = left
            for p0, p1 in pieces:
                if p1 <= p0:
                    continue
                if spans and spans[-1][1] >= p0:
                    spans[-1][1] = max(spans[-1][1], p1)
                else:
                    spans.append([p0, p1])
        return [tuple(s) for s in spans]

    def made_ahead(self, at):
        """Seconds of sound made in a row from frame at (never before the first note)."""
        at = max(at, self.span[0])
        i, n = at // BLOCK, 0
        while i + n in self.blocks:
            n += 1
        return max(0.0, ((i + n) * BLOCK - at) / RATE) if n else 0.0

    @property
    def speed(self):
        """Times faster than real time pieces are made; None until one is made."""
        if not self.took:
            return None
        return sum(c for _, c in self.took) * BLOCK_S / max(1e-6, sum(s for s, _ in self.took))

    def close(self):
        """Stops every piece and drops the blocks."""
        with self._lock:
            for job in self.jobs:
                job.cancel.set()
            self.jobs = []
        self.blocks.clear()
        self.song = None
