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
    """A piece's MIDI file bytes (clock_seed: the connector's field, always 0 since pieces have one tempo, Retime)."""

    def __init__(self, data=b"", clock_seed=0.0):
        super().__init__(data)
        self.clock_seed = clock_seed
        self.lfo_phases = None  # (a function: Kestrel's block, 0 = Merlin -> swings at the piece's start)


# PIECES RUN ON THE REAL TEMPO (user 2026-11-22, picked A): a piece's file has ONE tempo and one tick = one frame.
# BASSMIDI's file player and Kestrel / Merlin (its "bassmidi" clock) snap to a whole frame at every tempo change and
# carry the part left over in TICKS into the next tempo: fast <-> very slow jumps (15 us <-> 10884 us a beat,
# polyriddim vip.mid) lose ~11 ms each, 10.8 s over that song, so pieces placed by the real tempo lost their last
# notes (silent stretches). With no tempo change in a piece nothing is carried: every event on its real frame.
FRAME_PPQ = 960
FRAME_US = FRAME_PPQ * 1_000_000 // RATE  # (20000 at 48 kHz: 960 ticks a beat of 1/50 s = 48000 ticks a second)
assert FRAME_US * RATE == FRAME_PPQ * 1_000_000


def pedal_moves(tick, code):
    """The sustain / sostenuto changes among controller messages (ticks, codes = status | data 1 << 8 | data 2 << 16 |
    port << 24, in time) for pedal_since: (ticks, (port x 16 + channel) x 2 + 1 for sostenuto, down?). A reset all
    controllers (CC 121) lets both go."""
    cc, d1 = (code & 0xF0) == 0xB0, (code >> 8) & 127
    pc = ((code >> 24) & 15) * 16 + (code & 15)
    at = [np.flatnonzero(cc & ((d1 == n) | (d1 == 121))) for n in (64, 66)]
    t = np.concatenate([tick[a] for a in at])
    o = np.argsort(t, kind="stable")
    return (t[o], np.concatenate([pc[a] * 2 + i for i, a in enumerate(at)])[o],
            np.concatenate([(d1[a] != 121) & ((code[a] >> 16) & 127 >= 64) for a in at])[o])


def porta_moves(tick, code):
    """The portamento switch (CC 65) of the port x 16 + channels that ever turn it on, among controller messages in
    time: {port x 16 + channel: (ticks, on?)}."""
    tick, code = np.asarray(tick, np.int64), np.asarray(code, np.int64)
    at = np.flatnonzero(((code & 0xF0) == 0xB0) & np.isin(code >> 8 & 127, (65, 121)))
    pc, on = (code[at] >> 24 & 15) * 16 + (code[at] & 15), ((code[at] >> 8 & 127) == 65) & (code[at] >> 16 & 127 >= 64)
    return {c: (tick[at[pc == c]], on[pc == c]) for c in np.unique(pc[on]).tolist()}


def vibrato_speeds(frames, code):
    """{port x 16 + channel: (frames, swings a second from there)} of the vibrato speed changes (CC 76) among
    controller messages in time."""
    at = np.flatnonzero(((code & 0xF0) == 0xB0) & (code >> 8 & 127 == 76))
    f = np.asarray(frames, np.int64)[at]
    pc, rate = (code[at] >> 24 & 15) * 16 + (code[at] & 15), 5.0 * 2.0 ** (((code[at] >> 16 & 127) - 64) / 32)
    return {c: (f[pc == c], rate[pc == c]) for c in np.unique(pc).tolist()}


def swings(speeds, frame, block=0):
    """Where in its swing (0..1) each port x 16 + channel's vibrato / tremolo is at a song frame (vibrato_speeds; 5 a
    second until set): a piece's goes on from there. As the synth takes a change: Merlin (block 0) from its next TILE,
    Kestrel for the whole block it's in (pieces start on whole ones: Retime.STEP). Started over, or worked out at the speed
    set last, a held vibrato note clicked at a join (hunt 2026-12-24)."""
    out = np.full(256, frame * 5.0 / RATE % 1.0)
    for c, (f, rate) in speeds.items():
        f = f // block * block if block else -(-f // Retime.TILE) * Retime.TILE
        k = int(np.searchsorted(f, frame, "left"))
        if k:  # (several in a block: the last one counts, the others last 0 frames)
            ends = np.append(f[1:k], frame)
            out[c] = (f[0] * 5.0 + float(((ends - f[:k]) * rate[:k]).sum())) / RATE % 1.0
    return out


def pedal_since(moves, tick, heard):
    """The earliest tick a pedal still down at tick went down (pedal_moves; Merlin's down: >= 64), None = none.
    heard(port x 16 + channel, tick it went down) = whether notes there may ring under it."""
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
    """A piece's tracks (waits in the song's ticks from tick origin) written again in FRAMES from the song frame
    origin is on (zero): anchors on their real frames (Song.frame), straight between them (midi_scan.rewrite, the
    rule Keep timing uses); the file's own tempo events left out (tempo_track writes the one tempo). Anchors = every
    tempo change + every ANCHOR_GRID ticks, the same ones whatever the piece: a tick lands on the same frame in
    every piece and in one piece of the whole song (joins exact; the grid keeps the in-between sums small).
    PAST THE PIECE (hunt 2026-11-22): after the anchor following t_end everything stays on that anchor's frame (an
    own note's off far later at a very fast tempo made a file hours long: Merlin refused it); it's past the end +
    POST_S, never heard. The grid is at most 64 beats, so even that last stretch stays well under 4-byte waits."""

    ANCHOR_GRID = 1 << 20  # (ticks at most; 64 beats when that's less)
    STEP = 8192  # (frames: the biggest render_ahead.BLOCKS; Merlin moves controllers every TILE, Kestrel some every block)
    TILE = 32  # (Kestrel's Config::gate_frames)
    FLAT = 1 << 50  # (the last anchor's frame held this many ticks on: no event comes later)

    def __init__(self, song, origin, t_end):
        # (on a whole STEP: Kestrel moves controllers in steps of that many frames counted from the file's start, so a
        # piece off that grid bent and faded up to a step off the pieces beside it)
        self.zero = song.frame(origin) // self.STEP * self.STEP
        self.before = song.frame(origin) - self.zero  # (frames before its first message)
        ticks = np.asarray([t for t, _ in song.tempo], np.int64)
        t_end = max(t_end, origin)
        g = max(1, min(self.ANCHOR_GRID, 64 * int(song.ppq)))
        lo = max(0, int(np.searchsorted(ticks, origin, "right")) - 1)
        hi = int(np.searchsorted(ticks, t_end, "right"))
        first = max(int(ticks[lo]) if len(ticks) and ticks[lo] <= origin else 0, origin // g * g)
        # (the last one past t_end: the next tempo change or grid point, never beyond a change: a straight line
        # over a change is the wrong slope)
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
        """The file frames midi_scan.rewrite puts events of these song ticks (an int64 array) on: the same sums,
        many at once (a counted track is written in frames straight away, ahead_loaded._Runs.write)."""
        n, f = self.bp_n, self.bp_f
        if len(ticks) > 1 and (ticks[1:] < ticks[:-1]).any():  # (not in order: put in order first)
            order = np.argsort(ticks, kind="stable")
            out = np.empty(len(ticks), np.int64)
            out[order] = self.frames_at(ticks[order])
            return out
        out = np.empty(len(ticks), np.int64)
        cuts = np.searchsorted(ticks, n[1:], "left").tolist()  # (each stretch between two anchors at once)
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
                low = d <= 0  # (on the anchor, or before the first one: tick for tick)
                if low.any():
                    o[low] = fi + d[low]
            else:
                np.add(d, fi, out=o)
        return out

    def lfo_phases(self, at, block):
        """Where the vibratos start in the piece's file: at(frame, block) = the song's swings. Before the first message
        (its vibrato speeds) they run at 5 a second: taken off again."""
        n = self.before // block * block if block else -(-self.before // self.TILE) * self.TILE
        return (at(self.zero + n, block) - n * 5.0 / RATE) % 1.0

    def tempo_track(self):
        """The one tempo, running to the piece's end (t_end): a file ends at its last event, and notes held there
        with their offs later were never played by BASSMIDI, let go at once by Merlin (user 2026-11-18; test
        ahead_last_chord)."""
        body = b"\x00\xff\x51\x03" + FRAME_US.to_bytes(3, "big") + _vlq(max(0, self.end)) + b"\xff\x2f\x00"
        return b"MTrk" + len(body).to_bytes(4, "big") + body

    SLICE = 16 << 20  # (bytes rewritten at a time)

    def append(self, buf, *parts):
        """Track body parts (each whole events, in order; waits from origin) written again in frames as ONE MTrk
        chunk onto the end of buf (a bytearray). Each slice goes straight into buf: no joined copies (hunt
        2026-11-22: they took ~3x a dense track's size at once)."""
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
        room = 4 * min(most, self.SLICE) + 64  # (a wait grows to 4 bytes at most: frames stay under 2^28)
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
                if used <= 0:  # (a broken event: what is written stays)
                    break
                p += used
        buf[at + 4:at + 8] = (len(buf) - at - 8).to_bytes(4, "big")
        return buf

    def track(self, chunk):
        """A whole MTrk chunk written again in frames (a new bytearray)."""
        return self.append(bytearray(), memoryview(chunk)[8:])


BLOCK_S = 2.0  # seconds a block (the grey / remake / play unit)
BLOCK = int(BLOCK_S * RATE)
FIRST_RUN = 1  # blocks in the first piece of a run of missing blocks next to the play line (a quick start)
RUN = 5  # blocks in a later piece (10 s)
# made far enough ahead = no new piece until it's this much short of Render ahead (RUN blocks, at most HOLD_SHARE of
# it: never near Lower it by itself's marks, render_ahead LOW_SHARE / RISE_SHARE), then a whole RUN at once (user
# 2026-11-27: a 1-block piece every 2 s made the memory jump, and each Merlin piece leaves a few MB in the graphics
# driver; 5x fewer pieces, Merlin's cost is mostly per piece)
HOLD_SHARE = 0.25
# ... only while clearly keeping up (hunt 2026-11-28: one 10 s piece on one core ran BASSMIDI dry on slow stretches,
# Merlin lost its margin): made in a row at least HOLD_FULL of Render ahead and the last pieces made at HOLD_SPEED x
# real time or quicker; else small pieces side by side as before. Never while stopped (the window fills to its edge).
HOLD_FULL = 0.5
HOLD_SPEED = 2.0
REFILL_MOST = 256 << 20  # ... such a piece copies about this much of a loaded MIDI at most (no hurry then: a dense
# part's 10 s took ~5 GB to make, its 2 s pieces ~3 GB; light parts ~15 MB a block stay whole RUNs)
PRE = 1.0  # seconds a piece starts early (dropped)
POST_S = 0.3  # ... and its events go this far past its end: Merlin looks ahead (vs its render of the whole file,
# Cats Dance 2026-11-03: 0.1 s = -43 dB in the last 10 ms, 0.3 s = -126 dB, 1 s = the same to the bit)
HELD_PRE = 30.0  # ... at most, for a note still held there (8 s: an 18 s held note was -14 dB off at 12 s)
PEDAL_MOST = 1 << 20  # ... notes under a pedal still down a piece starts early for at most (a dense wall: not)
# (far into a huge-tick song a Song's frames count from an origin this many seconds before where it plays:
# playback.TimeMap near / back; pieces reach back HELD_PRE + hand-overs, far less)
ORIGIN_BACK_S = 3600.0
TAIL = 30.0  # seconds of ring after the last note at most (a piece finding the sound died away ends it sooner)
BEHIND = 10.0  # seconds of made blocks kept behind the play line (further back = thrown away when over KEPT_MOST_S)
KEPT_MOST_S = 600.0  # made sound kept outside what's wanted (M2, user 2026-11-03: the play line moved back plays at
# once), farthest from the play line thrown away first; 600 s = 230 MB
PIECE_MOST = 512 << 20  # a loaded MIDI's piece WRITES about this many bytes at most (more blocks = shorter piece; a
# block over it = made in parts) ...
PIECE_LEAST = 32 << 20  # ... or 1/16 of the free memory, not below this (Merlin holds ~5x the piece)
COUNTED_MOST = 4 << 30  # ... a piece for our Merlin with its notes counted (PLAN D2): the same bytes estimate, up to
# this or 1/2 of the free memory (Shinki's 457 s, 1 s in one piece: ~3.5 GB of notes walked, +1.4 GB at most; cut
# small, each part walked every track again: 32 parts = ~290 s, one = 27 s)
BYTES_A_SECOND = RATE * 2 * 4  # (made sound: stereo float32)
MEMORY_SHARE = 0.25  # the made sound never takes more than this share of the free memory (less is made ahead)
FREE_EVERY = 2.0  # seconds between asking the system for free memory
GPU_WORKERS = 1  # Merlin / Kestrel pieces made at once (one graphics card)
OVERLAP_WORKERS = 2  # ... a loaded MIDI's counted Merlin pieces: the next one's MIDI made while Merlin plays the one
# before (CARD_LOCK keeps the card to one; PLAN E3: Shinki's 432 s, 10 s pieces = MIDI 10 s + Merlin 9 s in a row)
CPU_WORKERS = max(1, min(6, (os.cpu_count() or 2) - 2))  # BASSMIDI pieces made at once (one core each)
BUSY_MOST = 2  # a loaded MIDI's BASSMIDI pieces being made at once copy at most this many piece caps together
# (BASSMIDI holds ~2x a piece's bytes, measured on a dense wall: a full 512 MB cap piece = +1 GB)
# GS "use for rhythm part" off for part 10 (Kestrel + Merlin read it: midi.rs DrumPart)
_MELODIC_10 = bytes([0xF0, 0x0A, 0x41, 0x10, 0x42, 0x12, 0x40, 0x10, 0x15, 0x00, 0x1B, 0xF7])


def _track(events, tail=b""):
    """[(tick, bytes)] (in order) + tail (already encoded, after them) as an MTrk chunk."""
    body, last = bytearray(), 0
    for t, data in events:
        body += _vlq(t - last) + data
        last = t
    body += tail + b"\x00\xff\x2f\x00"
    return b"MTrk" + len(body).to_bytes(4, "big") + bytes(body)


def _vlq_many(d):
    """Many delta times at once: (bytes each, the bytes in a row)."""
    d = d.astype(np.int64)
    n = np.ones(len(d), np.int64)
    for k in range(7, 63, 7):  # (past 4 bytes: a wait in song ticks over 2^28 at a very fast tempo; Retime reads
        n += d >= (1 << k)     # it, the piece's file has frames; 9 bytes = any tick, hunt 2026-11-22)
    out = np.zeros(int(n.sum()), np.uint8)
    end = np.cumsum(n)
    for k in range(9):
        sel = n > k
        out[end[sel] - 1 - k] = ((d[sel] >> (7 * k)) & 127) | (0x80 if k else 0)
    return n, out


def _messages(ticks, st, d1, d2, last=0):
    """Short messages (ticks in order, from tick `last`; program / channel pressure = 2 bytes, the rest 3) as one
    encoded run of track bytes."""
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
    """Each note's row on the synth (port, channel, key) as one number (< 2 ** 19)."""
    return (port.astype(np.int64) << 11) | (chan.astype(np.int64) << 7) | key


def one_sound(start, end, key, chan, port):
    """Song._one_sound's sums on notes in start order: (the kept notes' places, in order; every note's new end)."""
    n = len(start)
    if n < 2:
        return np.arange(n), np.asarray(end, np.int64).copy()
    row = _rows(key, chan, port)
    o = np.lexsort((start, row))
    end_o, keep = _one_sound_rows(row[o], start[o], end[o])
    idx = np.sort(o[keep])  # (start order kept)
    new_end = np.empty(n, np.int64)
    new_end[o] = end_o
    return idx, new_end


def _one_sound_rows(r, s, e):
    """one_sound on notes in row order (row, then start): (their new ends, which are kept)."""
    n = len(r)
    if n < 2:
        return np.asarray(e, np.int64).copy(), np.asarray(e) > np.asarray(s)
    same = np.zeros(n, bool)
    same[1:] = r[1:] == r[:-1]
    # the furthest end so far within each row (rows one after another, each lifted above the ones before)
    grp = np.cumsum(~same) - 1
    t0 = int(min(s.min(), e.min()))
    span = int(max(s.max(), e.max())) - t0 + 2
    if (int(grp[-1]) + 1) * span < 1 << 62:
        reach = np.maximum.accumulate(e - t0 + grp * span) - grp * span + t0
    else:  # (huge-tick songs: rows x span past 64 bits; each end by its rank among the ends, same order)
        u = np.unique(e)
        w = len(u) + 1
        reach = u[np.maximum.accumulate(np.searchsorted(u, e) + grp * w) - grp * w]
    nxt = np.zeros(n, bool)
    nxt[:-1] = same[1:] & (s[1:] < reach[:-1])  # (the next note on the row starts while this run sounds)
    end_o = reach.copy()
    end_o[:-1] = np.where(nxt[:-1], s[1:], reach[:-1])
    return end_o, end_o > s


_fanned = None  # (31-EDO: (the ccs a Song was given, its channels, them fanned to the groups), Song._edo_ccs)
EDO_DRUMS = 9  # (31-EDO: channel 10's drum notes on port 1 channel 10, made drums in the pieces: Song.drums)


def edo_code_of(notes, edo_first, use10, drums):
    """playback.edo_code of rows (start, end, key row, velocity, slot, ...): each on the channel its slot is played
    on (a loaded MIDI's rows: its file channel), channel 10 = drums when drums."""
    from files.playback import edo_code
    from notes.engine import channels_of
    return edo_code(notes[:, 2], edo_first, channels_of(notes[:, 4], use10), EDO_DRUMS if drums else None)


def edo_columns(notes, edo_first, use10=False, drums=False):
    """Rows (start, end, key row, velocity, slot, ...) as a 31-EDO Song's columns (start, end, key, velocity,
    channel, port) in start order (a stable sort, as Song does)."""
    notes = np.asarray(notes)
    if notes.ndim != 2 or not len(notes):
        notes = np.zeros((0, 6), np.int64)
    order = np.argsort(notes[:, 0], kind="stable")
    code = edo_code_of(notes[order], edo_first, use10, drums)
    return (notes[order, 0].astype(np.int64), notes[order, 1].astype(np.int64),
            ((code >> 8) & 0x7F).astype(np.uint8), np.clip(notes[order, 3], 1, 127).astype(np.uint8),
            (code & 15).astype(np.uint8), (code >> 24).astype(np.uint8))


class EdoPart:
    """A loaded MIDI's notes in 31-EDO (App.edo_loaded_rows) as a Song's columns, made ONCE for Song.joined; one =
    also how one sound a row leaves them: one = (row order, each note kept or not, each note's new end)."""

    def __init__(self, rows, edo_first, one=False, drums=False):
        from files.playback import edo_keys_moved
        self.rows, self.edo_first, self.drums = rows, edo_first, drums
        self.moved = edo_keys_moved()  # (A = Hz's whole keys, in the keys made here)
        # (its rows' slots = OWN0 + file channel: use10 doesn't matter for them)
        self.start, self.end, self.key, self.vel, self.chan, self.port = edo_columns(rows, edo_first, False, drums)
        self.one = None
        if one:
            n = len(self.start)
            row = _rows(self.key, self.chan, self.port)
            ro = np.lexsort((self.start, row))
            end_o, keep_o = _one_sound_rows(row[ro], self.start[ro], self.end[ro])
            keep, new_end = np.zeros(n, bool), np.empty(n, np.int64)
            keep[ro], new_end[ro] = keep_o, end_o
            self.row = row.astype(np.int32)  # (< 2 ** 19)
            self.one = (ro.astype(np.int32) if n < 2 ** 31 else ro, keep, new_end)

    def fits(self, rows, edo_first, one, drums=False):
        from files.playback import edo_keys_moved
        return (rows is self.rows and edo_first == self.edo_first and drums == self.drums
                and self.moved == edo_keys_moved()
                and (self.one is not None or not one))


class Song:
    """What the pieces are made of. notes = App.play_parts' rows (start, end, key, velocity, slot ... in ticks),
    ccs = its [(tick, message)] (playback.cc_list: channel | port << 24), ports = its synth ports (0 = one port),
    tempo = heard [(tick, us)] from tick 0 (None = one tempo: bpm). Keys over 127 are left out, unless edo_first:
    31-EDO's sound (R6, like live play: playback.edo_code), each row on its channel's group from that channel (port x
    16 + channel), the groups' tunings at every piece's start (SysEx / BASSMIDI events) and the CC lines on every
    channel of their group."""

    def __init__(self, notes, ccs, ports, use10, ppq, bpm, tempo=None, edo_first=None, one_sound=False,
                 drums=False, near=0):
        """one_sound (31-EDO on BASSMIDI): a row sounds ONE note at a time, like live play (_one_sound). drums
        (31-EDO): channel 10's notes are drums (EDO_DRUMS), else rows too. near = the tick it plays from: far into a
        huge-tick song its frames count from an origin before it (self.map.origin; 0 = from tick 0, every normal
        song)."""
        from notes.engine import channels_of, ports_of
        notes = np.asarray(notes)
        self.edo_first = edo_first
        self.drums = bool(drums) and edo_first is not None
        if len(notes) and edo_first is None:
            notes = notes[notes[:, 2] <= 127]
        self.ppq = ppq
        self.tempo = list(tempo) if tempo else [(0, int(round(60e6 / bpm)))]
        self.map = TimeMap(ppq, self.tempo, near, ORIGIN_BACK_S)
        # MEMORY (user 2026-11-03: keep it in check): only what pieces need, small types (~20 bytes a note;
        # 1 M notes = 20 MB), in start order; App's own note table is not kept
        n = len(notes)
        order = np.argsort(notes[:, 0], kind="stable") if n else np.zeros(0, np.int64)
        col = (lambda c, t: notes[order, c].astype(t)) if n else (lambda c, t: np.zeros(0, t))
        self.start, self.end = col(0, np.int64), col(1, np.int64)
        self.key = col(2, np.uint8)
        self.vel = np.clip(notes[order, 3], 1, 127).astype(np.uint8) if n else np.zeros(0, np.uint8)
        slot = col(4, np.int64)
        self.chan = channels_of(slot, use10).astype(np.uint8) if n else np.zeros(0, np.uint8)
        self.port = (ports_of(slot, use10, ports).astype(np.uint8) if n and ports else np.zeros(n, np.uint8))
        if edo_first is not None and n:  # (31-EDO: the row decides channel + key, the note's colour doesn't)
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
        """31-EDO: its channels' tunings (playback.edo_tuning) for BASSMIDI's event list and as SysEx starting each
        piece's track on their ports (edo_sysex); none otherwise."""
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
        got = _fanned  # (the same list as the last song's = its fanned list again: a loaded MIDI's millions of
        if got is not None and got[0] is ccs and got[1] == key:  # controllers were fanned at every edit, hunt 11-13)
            return got[2]
        from files.playback import edo_fan
        out = sorted([(t, m2) for t, m in ccs for m2 in edo_fan(m, self.edo_first, self.drums)], key=lambda e: e[0])
        _fanned = (ccs, key, out)  # (in order as _finish would put it: it takes it as it is)
        return out

    def _one_sound(self):
        """31-EDO rows as live Built-in play sounds them (playback.Player: a new note on a sounding row lets the old
        one go first, the row's note-off waits for its last end): on each row (port, channel, key) a note overlapping
        the next ends where that one starts, the last of such a run at the run's furthest end; notes left with no
        length go (their sound was let go at once). Plain on / off pairs let BASSMIDI's off end every voice of the
        key at the first end: a short note on a long one cut the long one (hunt 2026-11-07, heard: 1.2 s shorter)."""
        if len(self.start) < 2:
            return
        idx, new_end = one_sound(self.start, self.end, self.key, self.chan, self.port)
        self.start, self.end = self.start[idx], new_end[idx]
        self.key, self.vel, self.chan, self.port = self.key[idx], self.vel[idx], self.chan[idx], self.port[idx]

    @classmethod
    def joined(cls, notes, part, ccs, ports, use10, ppq, bpm, tempo, edo_first, one=False, drums=False, near=0):
        """The same Song as Song(own notes + part's rows after them, ...) in 31-EDO, without sorting the loaded
        MIDI's millions of notes again (part = an EdoPart made once): your own notes merged into its start order
        (before a loaded note starting at the same tick, as a stable sort puts them), one = one sound a row, worked
        out again only on the rows your notes touch (the others keep part's). Rendered ahead with the Loaded MIDI
        tick: built at every edit, the whole build froze the window ~0.65 s at 4 M notes."""
        self = cls.__new__(cls)
        self.edo_first, self.ppq, self.drums = edo_first, ppq, bool(drums)
        self.tempo = list(tempo) if tempo else [(0, int(round(60e6 / bpm)))]
        self.map = TimeMap(ppq, self.tempo, near, ORIGIN_BACK_S)
        own = list(edo_columns(notes, edo_first, use10, drums))
        if one and part.one is None:  # (made without: made now, kept)
            part.__init__(part.rows, edo_first, True, part.drums)
        cols = (part.start, part.end, part.key, part.vel, part.chan, part.port)
        if not one:
            keep, ends = None, part.end
        elif not len(own[0]):
            _, keep, ends = part.one
        else:  # (the rows your notes are on worked out again, in row order: no sorting of the loaded notes)
            ro, keep, ends = part.one
            touched = np.zeros(1 << 19, bool)
            o_row = _rows(own[2], own[4], own[5])
            touched[o_row] = True
            mine = ro[touched[part.row[ro]]].astype(np.int64)  # (theirs on those rows: row, start, then as they came)
            row = part.row[mine].astype(np.int64)
            oo = np.lexsort((own[0], o_row))  # (yours the same way: before a loaded note at the same row + tick)
            lo = int(min(part.start[mine].min() if len(mine) else 0, own[0].min()))
            p_s, o_s = part.start[mine] - lo, own[0][oo] - lo
            if int(max(p_s.max() if len(p_s) else 0, o_s.max())) >= 1 << 44:  # (huge-tick songs: ticks by rank,
                u = np.unique(np.concatenate([p_s, o_s]))  # same order and ties, inside the 44 bits)
                p_s, o_s = np.searchsorted(u, p_s), np.searchsorted(u, o_s)
            comp = (row << 44) | p_s
            at = np.searchsorted(comp, (o_row[oo] << 44) | o_s, "left")
            src = np.insert(mine, at, -1 - oo)  # (a loaded note's place; yours = -1 - its number)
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
        # yours go before the first loaded note starting at / after them (a stable sort, yours first)
        p0 = np.searchsorted(part.start, own[0], "left")
        at = np.searchsorted(pos, p0, "left") if pos is not None else p0
        self.start, self.end, self.key, self.vel, self.chan, self.port = (
            np.insert(b, at, x) if len(x) else b for b, x in zip(base, own))
        self._edo_set(edo_first)
        self._finish(self._edo_ccs(ccs))
        return self

    @classmethod
    def on_channels(cls, notes, chans, ccs, ppq, bpm, tempo=None):
        """A Song from rows (start, end, key, velocity) on stream channels chans (port x 16 + channel each; None =
        channel 1) and CC lines [(tick, message)] (channel | port << 24): the Hz preview's notes as it plays them
        (R7). Keys over 127 left out."""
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
        if got is not None and ccs is got[2]:  # (31-EDO's fanned list again: in order already, its ticks kept)
            if len(got) < 4:
                _fanned = got = got + (np.array([t for t, _ in ccs], np.int64),)
            self.ccs, self.cc_ticks = ccs, got[3]
        else:
            self.ccs = sorted(ccs, key=lambda e: e[0]) if ccs else []
            self.cc_ticks = np.array([t for t, _ in self.ccs], np.int64)
        # the longest note (held notes before a tick are among the ones starting up to that much earlier)
        self.longest = int((self.end - self.start).max()) if n else 0
        self.first = self.frame(int(self.start[0])) if n else 0
        self.last = self.frame(int(self.end.max())) if n else 0  # the frame the last note ends at
        self._bass = None  # (BASSMIDI's event list, made once: pieces made at once wait for the first to make it)
        self._bass_lock = threading.Lock()
        self._speeds = None  # (vibrato_speeds of the ccs, made once: swings_at)
        self._pedals = self._porta = None  # (pedal_moves / porta_moves of the ccs, made once: piece_start)

    def __len__(self):
        return len(self.start)

    def frame(self, tick):
        return int(round(self.map.sec(tick) * RATE))

    def frames(self, ticks):
        """frame() of many ticks at once (the same sums: equal answers)."""
        m = self.map
        tk = np.asarray(m.ticks, np.int64)
        ticks = np.asarray(ticks, np.int64)
        i = np.maximum(np.searchsorted(tk, ticks, "right") - 1, 0)
        secs, spt = np.asarray(m.secs, np.float64), np.asarray(m.spt, np.float64)
        return np.rint((secs[i] + (ticks - tk[i]) * spt[i]) * RATE).astype(np.int64)

    def tick_at(self, frame):
        """The first tick at / after frame."""
        t = int(self.map.tick(frame / RATE))
        while self.frame(t) < frame:
            t += 1
        return t

    def piece_start(self, f0, last=None, pre=PRE, pedal=True):
        """(the tick a piece from frame f0 starts at, the tick notes count from: ones ending after it sound in it).
        PRE early; a note still held there = from its own start (at most HELD_PRE early: only the held notes come
        from that far back, so it costs little). Past the last note: held notes looked for PRE before the last end,
        so the song's ring after it is made too (a piece starting there would be silence otherwise). last = the
        whole song's last frame when this Song is only a part of it (a loaded MIDI's LoadedSong); pre = seconds
        early (a LoadedSong's dense walls: less); pedal = False: a pedal down there left out."""
        last = self.last if last is None else last
        t_pre = self.tick_at(max(0, min(f0, last) - int(pre * RATE)))
        floor = self.tick_at(max(0, min(f0, last) - int(HELD_PRE * RATE)))
        # (a pedal down there: from where it went down, the notes let go under it still ring; as LoadedSong's: they
        # stopped dead at the next piece, hunt 2026-12-24)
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
        """Frames a piece from f0 starts early (BASSMIDI's render: synth.render pre)."""
        return f0 - self.frame(self.piece_start(f0)[0])

    def midi(self, f0, f1):
        """The piece f0 .. f1 (frames) as MIDI file bytes, + the frames to drop at its start (None: no notes sound
        in it)."""
        t_end = self.tick_at(f1 + int(POST_S * RATE))  # (a little past it: see POST_S)
        t0, t_pre = self.piece_start(f0)
        tracks = self.tracks(t0, t_pre, t_end)
        if not tracks:
            return None, 0
        rt = Retime(self, t0, t_end)  # (one tempo, a tick a frame: any PPQ fits, no half-PPQ trick needed)
        buf = PieceMidi(b"MThd" + (6).to_bytes(4, "big") + (1).to_bytes(2, "big") + (len(tracks) + 1).to_bytes(2, "big")
                        + FRAME_PPQ.to_bytes(2, "big") + rt.tempo_track())
        for c in tracks:
            rt.append(buf, memoryview(c)[8:])
        buf.lfo_phases = lambda block: rt.lfo_phases(self.swings_at, block)
        return buf, f0 - rt.zero

    def swings_at(self, frame, block):
        """swings of this song's own controllers at a frame."""
        if self._speeds is None:
            at = [i for i, (_, m) in enumerate(self.ccs) if m & 0x7FF0 == 0xB0 | 76 << 8]
            self._speeds = vibrato_speeds(self.frames(np.asarray(self.cc_ticks)[at]) if at else [],
                                          np.array([self.ccs[i][1] for i in at], np.int64))
        return swings(self._speeds, frame, block)

    def tracks(self, t0, t_pre, t_end, file_ports=(), moved=None):
        """The notes + CC lines of a piece from tick t0 (its tick 0; notes ending after t_pre sound in it) to t_end
        as MTrk chunks, one per port ([] = nothing there). file_ports = ports a loaded MIDI uses: their channel 10
        stays drums (its own, as live play has it)."""
        lo = int(np.searchsorted(self.start, t0 - self.longest, "left"))
        hi = int(np.searchsorted(self.start, t_end, "left"))
        idx = lo + np.flatnonzero(self.end[lo:hi] > t_pre)  # (the notes sounding from PRE early on)
        c0, c1 = int(np.searchsorted(self.cc_ticks, t0, "left")), int(np.searchsorted(self.cc_ticks, t_end, "left"))
        if not len(idx) and c0 == c1:
            return []
        # every event as arrays (NumPy, never a Python object a note: a dense piece holds millions):
        # tick, order on a shared tick (ends 0, CC lines 1, starts 2), status, data 1, data 2, port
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
        moved = {} if moved is None else moved  # (handed back: the port each of these plays on)
        if file_ports and self.edo_first is None:
            # (a loaded MIDI's ports: your shapes moved to ports it leaves free, so they never take its instruments /
            # volume / drums and sound as in Built-in BASSMIDI: piano, channel 10 melodic; hunt 2026-11-03. All 16
            # used: shared, as before)
            free = [q for q in range(16) if q not in file_ports and q not in used]
            for p in used:
                if p % 16 in file_ports and free:
                    moved[p] = free.pop(0)
        for p in used:
            sel = np.flatnonzero(port == p)
            sel = sel[np.lexsort((order[sel], tick[sel]))]
            q = moved.get(p, p)
            # (31-EDO's channel 10 as drums: port 1's left drums, EDO_DRUMS)
            drums = q % 16 in file_ports or (getattr(self, "drums", False) and q == EDO_DRUMS >> 4)
            head = [(0, b"\xff\x21\x01" + bytes([q & 127]))] + ([] if drums else [(0, _MELODIC_10)])
            head += [(0, s) for s in getattr(self, "sysex", {}).get(q, ())]  # (31-EDO's channel tunings)
            tracks.append(_track(head, _messages(tick[sel], st[sel], d1[sel], d2[sel])))
        return tracks

    def _glides(self, idx, t0):
        """[(tick from t0, message)]: for each of the piece's notes (idx) struck with portamento on whose note before
        it on the channel isn't in the piece, the key it glides from (CC 84), else a held gliding note jumped to its
        end pitch at the next piece (hunt 2026-12-24)."""
        if not self._porta or not len(idx):  # (piece_start made it)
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
        """The whole song as BASSMIDI's event list (synth.events' order; each port's channels as the stream's
        channels port x 16 + channel; channel 10s melodic), IN FRAMES at one tempo (FRAME_PPQ: render it with that
        PPQ): BASSMIDI's clock drifts over tempo changes as its file player does (Retime)."""
        with self._bass_lock:
            return self._bass_now()

    def _bass_now(self):
        if self._bass is None:
            from files import synth
            if len(self):
                s = self.frames(self.start)
                # (a note's end may share its start's frame: the song's order keeps it after its start (orig); only a
                # note with no length at all gets a frame, else its end would come first and it would hang)
                e = np.maximum(self.frames(self.end), s + (self.end <= self.start))
                rows = np.stack([s, e, self.key, self.vel], axis=1)
            else:
                rows = np.zeros((0, 4), np.int64)
            chans = self.port.astype(np.int64) * 16 + self.chan
            cf = self.frames(self.cc_ticks) if len(self.ccs) else ()
            msgs = [(m & 0xF0, (m >> 8) & 0x7F, (m >> 16) & 0x7F, (m >> 24) * 16 + (m & 15)) for _, m in self.ccs]
            cc = [(int(f), *x) for f, x in zip(cf, msgs)]
            extra = synth.cc_events(cc)
            extra_o = synth.cc_events([(int(t), *x) for t, x in zip(self.cc_ticks, msgs)])["tick"]  # (same events,
            tunes = getattr(self, "tunes", ())                                                      # song ticks)
            if tunes:  # (31-EDO's channels retuned at the start: Live.tune's events)
                tune = np.array([(synth._EV_SCALETUNING, max(0, min(16383, int(round(8192 + c * 8192 / 100)))) | n << 16,
                                  ch, 0, 0) for ch, cents in tunes for n, c in enumerate(cents)], synth.EVENT)
                extra = np.concatenate([tune, extra]) if len(extra) else tune
                extra_o = np.r_[np.zeros(len(tune), np.int64), extra_o]
            used = sorted({int(c) for c in np.unique(chans)} | {int(c[4]) for c in cc})
            kit = EDO_DRUMS if getattr(self, "drums", False) else -1  # (31-EDO's channel 10 as drums)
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
    """True when two Songs' tempo is the same up to where either one's notes end (the heard tempo list is cut at the
    song's end, which moves with edits: points past both songs' notes don't count). Frames counted from another
    origin (a far jump in a huge-tick song) = not the same: every frame moved."""
    if a.map.origin != b.map.origin:
        return False
    if a.tempo == b.tempo:
        return True
    far = max(_ends_tick(a), _ends_tick(b))
    return [p for p in a.tempo if p[0] <= far] == [p for p in b.tempo if p[0] <= far]


def changed_ticks(a, b):
    """(first tick, last tick) of what differs between two Songs with the same tempo (notes in start order: from
    the first note that differs to the last, both songs' notes there, their ends included; a changed CC line
    reaches to the song's end). None = the same sound."""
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


CARD_LOCK = threading.Lock()  # (one piece on the graphics card at a time: Rendered ahead's + the Hz preview's)
PIECE_PREFIX = "spiderweb-piece-"  # (pieces' MIDI files in the temp folder, deleted once made)
OLD_PIECE_S = 600  # a piece file older than this is a leftover (Spiderweb closed mid-piece): deleted
_cleaned = []


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _clean_old_pieces():
    """Once a run: piece files left in the temp folder by a Spiderweb closed mid-piece (hunt 2026-11-03). Only old
    ones: another Spiderweb (another folder) may be making one right now."""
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


def _card_one(song, engine, opts, fonts, card, f0, f1, cancel, progress, plain=False, built=None):
    """One piece on the card (card_piece's part): float32 (frames, 2), maybe shorter (silence at its end left out),
    or None when cancelled. plain = never counted (a re-cut part, see card_piece). built() = called once its MIDI is
    made (the next piece may start making its own: Maker, PLAN E3)."""
    from files import kestrel
    # (built() after the MIDI only: a counted try that has to be re-cut plain (TooBigPlain) leaves it to the re-cut's
    # last part, else the next piece was made beside the plain parts, hunt 11-04; an error = _work sets it at its end)
    if not plain and engine == "merlin" and getattr(song, "counts_notes", False) and kestrel.repeat_marks():
        kept = kestrel.kept_for(fonts, card)  # (the soundfonts' longest release: how far back ended notes still
        if kept is not None:                  # sound into the next piece, LoadedSong.release_s)
            song.release_s = kept.longest_release()
        data, skip = song.midi(f0, f1, counted=True, cancel=cancel)  # (stacks of identical notes sent once, PLAN D2)
        if built is not None:
            built()
        if cancel.is_set():  # (stopped while it was made, PLAN E)
            return None
    else:
        data, skip = song.midi(f0, f1)
        if built is not None:
            built()
    if data is None:  # (nothing sounds here: silence, no piece)
        return np.zeros((f1 - f0, 2), np.float32)
    with CARD_LOCK:
        if cancel.is_set():
            return None
        loaded = kestrel.loaded_for(fonts, card)
        _clean_old_pieces()  # (files older Spiderwebs left: pieces go to the connector as bytes now, user 11-03)
        o = {"block": opts["block"], "clock_seed": getattr(data, "clock_seed", 0.0),
             "lfo_phases": data.lfo_phases(opts["block"] if engine == "kestrel" else 0)}
        if engine == "kestrel":
            o.update(voices=opts["voices"], interpolation=opts["interpolation"], min_velocity=opts["min_velocity"])
        piece = kestrel.Piece(loaded, data, engine, skip, f1 - f0, **o)
        del data  # (the connector has its own copy: ours let go before the long wait)
        try:
            while True:
                state = piece.wait(0.05)
                if cancel.is_set():
                    piece.cancel()
                    return None
                if state != kestrel.RUNNING:
                    break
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
    """(a piece's thread) Song frames f0 .. f1 made on the graphics card by "merlin" / "kestrel" with the soundfonts
    already there (kestrel.loaded_for: read once, kept); opts = App.ahead_opts. Returns (float32 (frames, 2) or None
    when cancelled, the frame the ring died away at when it did in this piece, else None). progress(0..1).
    piece_most = bytes a loaded MIDI's piece copies at most (Maker.piece_most): more = made in parts.
    one(a, b, cancel, progress) = what makes one part instead of the card (BASSMIDI with a loaded MIDI, L4).
    built() = called once the last part's MIDI is made (_card_one)."""
    if one is None:
        def on_card(a, b, c, p, plain=False):
            return _card_one(song, engine, opts, fonts, card, a, b, c, p, plain, built if b == f1 else None)

        def one(a, b, c, p):
            from files.ahead_loaded import TooBigPlain
            try:
                return on_card(a, b, c, p)
            except TooBigPlain:  # (a counted piece that has to go plain, PLAN D2: re-cut to plain sizes, each
                parts = []      # part plain: counted again it raised again, uncaught = playing stopped)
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
    else:  # (M1: a dense wall's block in parts, one after another, joined: one piece never takes GBs)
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
    if out is not None and len(out) < f1 - f0 and f0 + len(out) >= song.last:  # (the ring died away)
        end = f0 + len(out)
    elif out is not None and len(out) < f1 - f0:  # (silence at the piece's end left out: put back)
        out = np.concatenate([out, np.zeros((f1 - f0 - len(out), 2), np.float32)])
    elif out is not None and f1 > song.last:  # (Merlin hands back the whole piece: the ring's end found here)
        end = _died_at(out, f0, song.last)
    return out, end


SILENT = 1e-5  # (-100 dB: the ring counts as died away below it to the piece's end)


def _died_at(out, f0, last):
    """The song frame the sound fell silent at for good in this piece (after the last note ends), or None."""
    start = max(0, last - f0)
    if start >= len(out):
        return None
    loud = np.flatnonzero(np.abs(out[start:]).max(axis=1) > SILENT)
    at = start + (int(loud[-1]) + 1 if len(loud) else 0)
    return f0 + at if at < len(out) else None


class _Job:
    """One piece being made: blocks first .. first + count - 1."""

    def __init__(self, first, count, vers):
        self.first, self.count, self.vers = first, count, vers  # (each block's version when it started)
        self.cancel = threading.Event()
        self.progress = 0.0  # 0..1 (the grey clears along it)
        self.result = self.error = None  # (audio float32 (frames, 2): count blocks or fewer at the song's end)
        self.end = None  # the song frame the sound died away at, when it did in this piece
        self.took = 0.0
        self.lowered = False  # (made with a lowered voice limit)
        self.refill = False  # (a whole-RUN refill made while far enough ahead, Maker.step)
        self.finished = False
        self.built = threading.Event()  # (its MIDI made: the piece right after it may make its own, PLAN E3)
        self.prev = None  # (the job right before it, still being made when it started)


class Maker:
    """Makes the song's blocks ahead of an anchor frame (the play line). engine = "merlin" / "kestrel" /
    "bassmidi"; opts = App.ahead_opts; fonts = the soundfont list; card = the shared graphics card; synth = a
    files.synth.Synth with the soundfonts open (BASSMIDI only)."""

    def __init__(self, engine, opts, fonts, card="", synth=None):
        self.engine, self.opts, self.fonts, self.card, self.synth = engine, dict(opts), list(fonts), card, synth
        self.song = None
        self.span = (0, 0)  # frames with sound in them: first note .. the ring's end
        self.blocks = {}  # block -> audio (BLOCK frames each; the span's end ends the sound)
        self.ver = {}  # block -> version (a change throws away a piece still making it)
        self.jobs = []
        self.threads = []
        self.ends = {}  # block -> the frame the sound died away at in it
        self.took = []  # seconds the last pieces took, with their blocks: [(seconds, blocks)]
        self.error = None  # the first piece's error text (the caller says it)
        self._lock = threading.Lock()
        self._free = (0.0, None)  # (when free memory was last asked, the answer)
        self.lowered = False  # (Lower it by itself: new pieces made with a lowered voice limit, ahead_play)
        self.low = set()  # blocks made lowered (R5: made again at the full limit once calm)
        self._to_card = None  # (the soundfonts' trip to the graphics card: a Thread, False = already there)
        self._spread = False  # (a refill was made again side by side: no whole RUNs until made far enough again)

    def held_bytes(self):
        return sum(b.nbytes for b in list(self.blocks.values()))

    def room(self):
        """MEMORY (user 2026-11-03): seconds ahead the made sound may take: what's held now + MEMORY_SHARE of the
        free memory (asked every FREE_EVERY s), less BEHIND. 1 s = BYTES_A_SECOND (0.38 MB): 300 s = 115 MB."""
        from files.system import free_memory
        now = time.monotonic()
        if now - self._free[0] > FREE_EVERY:
            self._free = (now, free_memory())
        free = self._free[1]
        if free is None:
            return float("inf")
        return max(BLOCK_S, (self.held_bytes() + free * MEMORY_SHARE) / BYTES_A_SECOND - BEHIND)

    def piece_most(self):
        """Bytes a loaded MIDI's piece may copy: PIECE_MOST, less with little free memory (Merlin's own working
        memory is ~5x the piece, measured: a 249 MB piece added 1.3 GB; the copy + its read ~3x more)."""
        self.room()  # (free memory asked again when due)
        free = self._free[1]
        if self.engine == "merlin" and getattr(self.song, "counted_here", lambda: False)():
            return COUNTED_MOST if free is None else max(PIECE_LEAST, min(COUNTED_MOST, int(free / 2)))
        return PIECE_MOST if free is None else max(PIECE_LEAST, min(PIECE_MOST, int(free / 16)))

    # ------------------------------------------------------------ the song

    def set_song(self, song):
        """A new song: every block made again (R5 makes only the changed stretch)."""
        self.song = song
        self.clear()
        self.span = (song.first, song.last + int(TAIL * RATE)) if song is not None and len(song) else (0, 0)

    def update_song(self, song):
        """(R5) The song changed: only the stretch that changed (+ its ring, TAIL) is thrown away and made again;
        another PPQ / tempo = everything. Returns True when anything was thrown away."""
        old = self.song
        if old is None or song is None or old.ppq != song.ppq or old.edo_first != song.edo_first or \
                getattr(old, "drums", False) != getattr(song, "drums", False) or not same_tempo(old, song):
            self.set_song(song)
            return True
        lo_old, lo_new = getattr(old, "lm", None), getattr(song, "lm", None)
        if lo_old is not None or lo_new is not None:  # (a loaded MIDI: its part the same = your shapes compared)
            if lo_old is None or lo_new is None or old.key != song.key:
                self.set_song(song)  # (L3 makes only from the play line)
                return True
            span = changed_ticks(old.own, song.own)
        else:
            span = changed_ticks(old, song)
        if span is None:
            self.song = song  # (the same sound: the newer copy kept)
            return False
        self.song = song
        self.span = (song.first, song.last + int(TAIL * RATE)) if len(song) else (0, 0)
        if not len(song):
            self.clear()
            return True
        self.clear(song.frame(span[0]), song.frame(span[1]) + int(TAIL * RATE))
        return True

    def clear(self, lo=None, hi=None):
        """Throws away the blocks between frames lo and hi (all without them) and stops making them."""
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
        """The sound ends where a piece found the ring died away, else TAIL after the last note. (An end found
        before the last note = an older song's, from before notes were added later: not used.)"""
        last = self.song.last
        self.span = (self.span[0], int(min([last + int(TAIL * RATE)] + [e for e in self.ends.values() if e >= last])))

    # ------------------------------------------------------------ what to make

    def wanted(self, anchor, ahead_s):
        """Blocks from the anchor's block to ahead_s seconds past it (within the span), in the order needed."""
        lo, hi = self.span
        if hi <= lo:
            return []
        at = max(anchor, lo)
        if at >= hi:
            return []
        return list(range(at // BLOCK, (min(at + int(ahead_s * RATE), hi - 1)) // BLOCK + 1))

    def _line_made(self, want):
        """Blocks of want made in a row from its first (the play line's)."""
        n = 0
        while n < len(want) and want[n] in self.blocks:
            n += 1
        return n

    def _busy(self, i):
        return any(j.first <= i < j.first + j.count for j in self.jobs)

    def step(self, anchor, ahead_s, moving=True):
        """(window's thread, every tick) Takes in finished pieces, throws away far blocks / pieces, starts new
        pieces for the missing blocks nearest the anchor. Returns True when something changed (the grey).
        moving = False: made while stopped (never waits for a whole RUN)."""
        changed = self._collect()
        room = self.room()
        limit = min(ahead_s, room)
        want = self.wanted(anchor, limit)
        line_made = self._line_made(want)
        most = GPU_WORKERS if self.engine in ("merlin", "kestrel") else CPU_WORKERS
        chained = self.engine == "merlin" and getattr(self.song, "counted_here", lambda: False)()
        if chained:
            most = OVERLAP_WORKERS  # (the next piece's MIDI made while Merlin plays this one: the card still one at a time)
        # (the slower of the last two pieces: the last 8's average stayed "quick" for a while into a slow stretch)
        speed = min((c * BLOCK_S / max(1e-6, s) for s, c in self.took[-2:]), default=None)
        low = line_made * BLOCK_S < HOLD_FULL * limit
        if not low:
            self._spread = False
        slow = self._spread or (speed is not None and speed < HOLD_SPEED)
        held = min(RUN, int(HOLD_SHARE * limit / BLOCK_S))  # (blocks short of Render ahead it may get)
        if not moving or low or speed is None or slow:
            held = 0  # (stopped, running low or made slowly: small pieces side by side, as before)
        if held > 1:
            # (waiting for whole RUNs: made up to `held` blocks PAST Render ahead, so the made stretch never drops
            # under Render ahead while it waits; a stretch turning slow starts with all of it made, user 2026-11-28.
            # The buffer text still says Render ahead at most)
            wide = self.wanted(anchor, min(ahead_s + held * BLOCK_S, room))
            if wide and wide[-1] >= (self.span[1] - 1) // BLOCK:
                held = 0  # (it reaches the song's end: the rest made as before, never waiting there)
            else:
                want = wide
                line_made = self._line_made(want)
        keep = set(want)
        with self._lock:
            # (behind the play line past BEHIND, or past the window: kept up to KEPT_MOST_S (and what free memory
            # allows), the farthest from the play line thrown away first)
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
        if self.song is None or self.error:
            return changed
        if moving and low and most > 1:
            # (BASSMIDI: a whole-RUN refill still being made while the made stretch ran low = a slow stretch began
            # inside it: made again side by side, one core each, hunt 2026-11-28)
            with self._lock:
                for job in self.jobs:
                    if job.refill and not job.finished:
                        job.cancel.set()
                        self._spread = True
                        changed = True
                self.jobs = [j for j in self.jobs if not j.cancel.is_set()]
            slow = slow or self._spread
        if held > 1 and line_made and len(want) - line_made < held:
            return changed  # (made from the line up to a few blocks short: the next piece once `held` are missing)
        if want and self.engine in ("merlin", "kestrel") and self._to_card is None:
            self._warm_card()
        k = 0
        while k < len(want) and len(self.threads) < most:
            i = want[k]
            if i in self.blocks or self._busy(i):
                k += 1
                continue
            # a run of missing blocks: the first piece of it short (a quick start), later ones RUN blocks
            n = FIRST_RUN if (k == 0 or want[k - 1] in self.blocks or self._busy(want[k - 1])) and \
                i == want[0] else RUN
            if moving and slow and most > 1:  # (made slowly: one block a core, the next needed first, as before)
                n = 1
            run = [i]
            while len(run) < n and k + len(run) < len(want):
                j = want[k + len(run)]
                if j != run[-1] + 1 or j in self.blocks or self._busy(j):
                    break
                run.append(j)
            if held > 1 and line_made and run[-1] == want[-1] and len(run) < held:
                break  # (a short end piece at Render ahead's edge: it waits for the next whole RUN)
            fit = getattr(self.song, "blocks_fit", None)  # (a loaded MIDI: dense parts in shorter pieces, memory)
            cap = self.piece_most() if fit is not None else None
            if fit is not None and len(run) > 1:  # (a refill, far enough ahead: dense parts in short pieces; a block
                # over REFILL_MOST is still one piece, made in parts only past cap as always)
                run = run[:fit(i, len(run), min(cap, REFILL_MOST) if held > 1 and line_made else cap)]
            heavy = 0
            if fit is not None and most > 1:
                # (BASSMIDI makes several at once: heavy pieces wait while the ones being made already copy BUSY_MOST
                # caps; a smaller cap each split dense walls into dozens of parts, each reading it all again: 2 s
                # took 394 s instead of 43, L5)
                heavy = self.song.bytes_in(i * BLOCK, (i + len(run)) * BLOCK)
                with self._lock:
                    busy = sum(getattr(j, "heavy", 0) for j in self.jobs)
                if self.jobs and busy + heavy > BUSY_MOST * cap:
                    break
            job = _Job(i, len(run), [self.ver.get(j, 0) for j in run])
            job.heavy = heavy
            job.most = cap  # (a block still over it: made in parts, card_piece)
            job.lowered = self.lowered
            job.refill = held > 1 and line_made > 0 and len(run) > 1
            with self._lock:
                # (only counted Merlin pieces wait for the one before: BASSMIDI makes several side by side, hunt 11-04)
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
        """The soundfonts sent to the graphics card on a thread of their own, beside the first piece's MIDI (hunt
        11-04: they went only once that MIDI was made, a dense wall's lead-up = a minute later; the status line
        said "putting the soundfont on the graphics card" all along). A failure is left to the piece (it says it)."""
        from files import kestrel
        if kestrel.kept_for(self.fonts, self.card) is not None:
            self._to_card = False
            return

        def go():
            try:
                kestrel.loaded_for(self.fonts, self.card)
            except Exception:  # (said by the piece that needs it)
                pass
        self._to_card = threading.Thread(target=go, daemon=True, name="soundfonts to the card")
        self._to_card.start()

    def card_loading(self):
        """True while the soundfonts are being sent to the graphics card (_warm_card)."""
        return bool(self._to_card) and self._to_card.is_alive()

    def _collect(self):
        changed = False
        with self._lock:
            done = [j for j in self.jobs if j.finished]
            self.jobs = [j for j in self.jobs if not j.finished]
            for job in done:
                changed = True
                if job.error:
                    self.error = self.error or job.error
                    continue
                if job.result is None:
                    continue
                for k in range(job.count):
                    i = job.first + k
                    if job.vers[k] != self.ver.get(i, 0):
                        continue  # (changed while it was made)
                    part = job.result[k * BLOCK:(k + 1) * BLOCK]
                    if len(part) < BLOCK:  # (the sound died away in it: silence to the block's end. ALWAYS: a short
                        # block read as the song's end stopped playing before notes added past it, hunt 2026-11-03;
                        # only the span's end ends the sound)
                        part = np.concatenate([part, np.zeros((BLOCK - len(part), 2), np.float32)])
                    # (its own copy: a block kept must not hold the whole piece's buffer)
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
        job.prev = None  # (no chain of finished jobs kept)
        while prev is not None and not (prev.built.is_set() or prev.finished or prev.cancel.is_set() or
                                        job.cancel.is_set()):
            prev.built.wait(0.05)  # (its MIDI first: it hands this piece the notes still sounding, PLAN E3)
        try:
            if self.engine == "bassmidi":
                out = self._bass(job, song, f0, f1)
            else:
                out = self._card(job, song, f0, f1)
            if out is not None and not job.cancel.is_set():
                if not np.isfinite(out).all():  # (never a loud crack from a broken piece)
                    out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
                job.result = out
        except Exception as e:  # (said by the caller; the traceback goes to the log)
            from files.synth import SynthError
            job.error = str(e) if isinstance(e, SynthError) else repr(e)
            if not isinstance(e, SynthError):
                errors.write_log(type(e), e, e.__traceback__, "Rendered ahead piece")
        job.took = time.perf_counter() - started
        job.built.set()
        job.finished = True

    def _bass(self, job, song, f0, f1):
        if getattr(song, "lm", None) is not None:  # (a loaded MIDI: the card's piece files, read by BASSMIDI, L4)
            voices = self.opts["bass_voices"]

            def one(a, b, cancel, progress):
                data, skip = song.midi(a, b)
                if data is None:  # (nothing sounds here: silence)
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
                                pre=song.pre_frames(f0))  # (held notes sound on: from their start, as on the card)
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
        """(sound's thread) Up to n frames of sound from song frame at: None = not made yet, empty = the end."""
        lo, hi = self.span
        if at >= hi:
            return np.zeros((0, 2), np.float32)
        if at < lo:  # (before the first note: silence)
            return np.zeros((min(n, lo - at), 2), np.float32)
        got = self.blocks.get(at // BLOCK)
        if got is None:
            return None
        start = at - (at // BLOCK) * BLOCK
        return got[start:start + min(n, hi - at)]

    def grey(self, lo, hi):
        """[(from, to)] song frames between lo and hi not made yet (a piece being made clears along its progress)."""
        lo, hi = max(lo, self.span[0]), min(hi, self.span[1])
        spans = []
        if hi <= lo:
            return spans
        with self._lock:
            jobs = list(self.jobs)
        # (by the made blocks and the pieces being made, never block by block over the view: a zoomed-out view of a
        # days-long song was millions of blocks every play tick, the window froze; hunt 2026-11-26. Same spans as
        # the block-by-block walk: dev/scratch/grey_same.py)
        i0, i1 = lo // BLOCK, (hi - 1) // BLOCK
        made = sorted(i for i in list(self.blocks) if i0 <= i <= i1)
        holes, at = [], i0  # (runs of blocks not made: [first, last])
        for i in made:
            if i > at:
                holes.append((at, i - 1))
            at = i + 1
        if at <= i1:
            holes.append((at, i1))
        # (inside a piece being made, its blocks are made in order: from its start to its progress isn't grey)
        cuts = sorted((j.first * BLOCK, int(j.first * BLOCK + j.progress * j.count * BLOCK), j.first, j.count)
                      for j in jobs)
        for h0, h1 in holes:
            a, b = max(lo, h0 * BLOCK), min(hi, (h1 + 1) * BLOCK)
            pieces = [(a, b)]
            for c0, done, first, count in cuts:
                if first + count <= h0 or first > h1:
                    continue
                c1 = min(done, (first + count) * BLOCK)  # (the part already made)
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
        """Seconds of sound made in a row from frame at (the R1c lowering + the first batch look at it; before the
        first note: from it, nothing is made there)."""
        at = max(at, self.span[0])
        i, n = at // BLOCK, 0
        while i + n in self.blocks:
            n += 1
        return max(0.0, ((i + n) * BLOCK - at) / RATE) if n else 0.0

    @property
    def speed(self):
        """How many times faster than real time pieces are made (None = not known yet)."""
        if not self.took:
            return None
        return sum(c for _, c in self.took) * BLOCK_S / max(1e-6, sum(s for s, _ in self.took))

    def close(self):
        """Stops every piece (their threads end by themselves) and lets the blocks go."""
        with self._lock:
            for job in self.jobs:
                job.cancel.set()
            self.jobs = []
        self.blocks.clear()
        self.song = None
