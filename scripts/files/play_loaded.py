"""Playing a loaded MIDI (Load MIDI group D, user 2026-10-24): its events are read from the file (or the bytes kept
in memory) a little ahead of the play line and sent as the file has them, every note-on and note-off (user picked:
"play the file exactly as written", like black MIDI players). The Player (files/playback.py) playing Spiderweb's
own shapes is the clock: the same play line, the same tempo map (tempo_file.heard_tempo with the file's tempo).

Too many notes for the synth: a note budget per step keeps the loudest (the quietest left out first, each with
its note-off); notes too late (the reading or the synth behind) are left out too, so the line never lags and no
key sticks (user picked: keep real time). Measured 2026-10-24 (dev/scratch/play_measure*.py): one BASSMIDI synth
keeps up with ~1 M notes a second at 1,000 voices, so Built-in BASSMIDI plays a loaded MIDI on a LiveGroup (16
synths side by side, each on its own core: 10 M notes a second at ~10 % each); other MIDI outs (one device, 16
channels) get a small budget (Python hands them one message at a time).

Reader thread: per track a place in its bytes, started from the checkpoint before the start (midi_index: the notes
sounding there are counted, so their note-offs are left out; the controllers since that checkpoint are sent
first), events of all tracks put in tick order a window of ticks at a time. Feeder thread: every few ms, the
events up to the play line's tick, through the budget, as raw bytes to each synth (midi_play.emit). Falling far
behind (a dense wall: hundreds of millions of notes in a beat) = a jump: every sound stopped, reading starts
again just ahead of the line."""

import contextlib
import ctypes
import os
import threading
import time
from collections import deque

import numpy as np

from files import midi_play, play_map, speed
from files.synth import GROUP_BUFFER, RATE
from files.midi_scan import (C_BANK, C_BEND, C_BTICK, C_CC, C_CHANNELS, C_OFF, C_ON, C_ON0, C_POLY, C_PRESS,
                             C_PROG, C_PTICK, C_PVAL)
from files.midi_index import CC_KINDS, K_BEND, K_POLY, K_PRESSURE, K_PROGRAM, SlotTicks

STOP_WAIT_S = 0.25
STEP_S = 0.003  # feeder's wake-up interval (s)
AHEAD_S = 1.0  # how far ahead of the play line reading goes (s)
LATE_S = 0.12  # notes later than this past the line are left out (s)
BEHIND_S = 1.5  # reading this far behind the line = a jump ahead (s)
JUMP_S = 0.3  # where a jump lands, this far ahead of the line (s)
CHUNK = 4 << 20  # bytes read from one track per read, at most
BATCH = 64 << 20  # bytes read per call of the compiled loop, all tracks
OUT = 1 << 20  # message buffer per synth (bytes)
BACKLOG = 1 << 20  # backlog past which a synth gets no new notes (bytes; 256 KB was hit in normal play, BASS takes
# notes in bursts)
WANT = 4_000_000  # events a reading window aims for (its tick length follows)
WINDOW_S = 0.25  # longest reading window (s of song)
SPAN_MOST = 1 << 22  # widest tick span for the counting sort; wider windows use a stable sort (_sorted)
BUDGET_SYNTH = 200_000  # starting note-ons a second on each Built-in BASSMIDI synth, then set by its load
BUDGET_KDMAPI = 200_000  # starting note-ons a second for OmniMIDI (KDMAPI): one message per call from Python
BUDGET_DEVICE = 30_000  # starting note-ons a second for a Windows MIDI device
BUDGET_MAESTRO = 400_000  # starting bytes per call on each Maestro port; its own limiter does the rest
MAESTRO_ROOM = 1.1  # a bit above Maestro's limit (its lowered limit could climb back, 0.2.3)
SLICE_S = 0.001  # Maestro: messages closer than this in the song are stamped together (s)
BUDGET_LEAST, BUDGET_MOST = 20_000, 1_500_000  # budget range, note-ons a second (one synth makes ~1 M a second at 1,000
# voices)
# Load reading lags: a synth's ceiling is learned from the sound it really loses (any PC: user asked). Lost = budget
# halved, ceiling = LOST_CAP of what it was, only while full of notes (else a hiccup thins light MIDIs); no loss for a
# while = it climbs back (CAP_RISE). Kept per synth count, voices, soundfont (_caps).
LOST_S = 0.005  # sound missing this long in one check counts as lost (s)
LOST_CAP = 0.7
CAP_RISE = 1.05  # ceiling growth per check once calm (~60 % a second)
GROW = 1.08  # budget growth per check
WARM_S = 2.0  # sound lost within this many seconds of the start never lowers a ceiling (start-up loses some)
_caps = {}  # (synths, voices, soundfont) -> learned ceiling, kept for the next play
SKIP = 64 * 16 * 128  # note-offs to skip, per port x channel x key
RPN = (6, 38, 96, 97, 98, 99, 100, 101)  # controllers that are steps of a setting: never sent alone
RESET = (1, 11, 64, 65, 66, 67, K_BEND, K_PRESSURE)  # controllers a reset-all (CC 121) puts back
# a controller's start value per channel; a muted track's is put back where no track still sets it
START = {1: 0, 2: 0, 4: 0, 5: 0, 7: 100, 8: 64, 10: 64, 11: 127, 64: 0, 65: 0, 66: 0, 67: 0, 68: 0, 69: 0,
         **{c: 64 for c in range(71, 80)}, 84: 0, 91: 40, 93: 0, 94: 0, 95: 0}
# HUSH: pedals up (sostenuto too: Kestrel 1.5.0 needs it), all notes off. ALL_BACK: a channel as players start it.
HUSH = ((0xB0, 64, 0), (0xB0, 66, 0), (0xB0, 123, 0))
ALL_BACK = HUSH + ((0xB0, 121, 0),) + tuple((0xB0, n, v) for n, v in START.items() if n not in RESET) + \
    tuple((0xB0, n, 0) for n in (33, 37, 39, 42, 43, 92)) + ((0xE0, 0, 64),) + \
    tuple((0xB0, n, v) for n, v in ((101, 0), (100, 0), (6, 2), (38, 0), (101, 0), (100, 1), (6, 64), (38, 0),
                                    (101, 0), (100, 2), (6, 64), (38, 0), (101, 127), (100, 127), (0, 0), (32, 0))) + \
    ((0xC0, 0),)
POOL = 12  # reading arrays kept for reuse (count)
POOL_LONGEST = 1 << 23  # longest kept array (elements); a wall's big ones are dropped
POOL_FIT = 4  # a kept array at most this many times its last window's length
WINDOW_MOST = 4 * WANT  # events a window may hold; more = read again shorter (a single tick over it is stepped over,
# counted only)
QUEUE_MOST = 8 * WANT  # events read ahead at most (a wall's note-offs read ahead once took 16-30 GB)
# reading memory given back once no window held more than WANT events for SHRINK_S
# user 2026-11-27: a wall left ~5 GB held until Stop. Sooner = fresh memory each window, which costs more than the
# reading.
SHRINK_S = 3.0
SHRINK_MB = 256  # only once this many bytes are held
POOL_LIGHT = 1 << 22  # kept arrays' length after a pooled window: up to this (what a light window needs)
NO_COUNT = np.zeros(1, np.int64)
READY_S = 0.5  # song read ahead before the play line starts (s)
SIDE_SPAN = 1 << 18  # wider windows are put in order on one thread (side-by-side tables are ticks x threads)


def helper_count():
    """Returns the helper reader threads: 0-3, a quarter of the cores."""
    return max(0, min(3, (os.cpu_count() or 4) // 4 - 1))


class _Scratch:
    """One reader thread's buffers and its own file handle."""

    def __init__(self, path=None):
        self.buf = None
        self.file = open(path, "rb") if path else None
        self.t, self.m, self.k = np.empty(0, np.int64), np.empty(0, np.int32), np.empty(0, np.int32)

    def held(self):
        """Bytes held by its arrays."""
        return self.t.nbytes + self.m.nbytes + self.k.nbytes + (self.buf.nbytes if self.buf is not None else 0)

    def let_go(self):
        """Drops its arrays; the next read grows them again."""
        self.buf = None
        self.t, self.m, self.k = np.empty(0, np.int64), np.empty(0, np.int32), np.empty(0, np.int32)

    def room(self, n, more, top=None):
        """Makes room for n + more events (top caps the doubling); returns n."""
        if n + more > len(self.t):
            twice = 2 * len(self.t) if top is None else min(2 * len(self.t), top)
            size = max(n + more, twice, 1 << 20)

            def grow(a, kind):
                return np.concatenate([a[:n], np.empty(size - n, kind)])
            self.t, self.m, self.k = grow(self.t, np.int64), grow(self.m, np.int32), grow(self.k, np.int32)
        return n

    def close(self):
        if self.file is not None:
            self.file.close()


def _loops():
    fast = speed.loops()
    if fast is not None:
        return (fast.play_read, fast.play_order, fast.play_hist, fast.play_emit, fast.play_programs, fast.play_stamp,
                fast.play_order_count, fast.play_order_place, fast.play_condense, fast.play_stamp_pre)
    return (midi_play.read, midi_play.order, midi_play.hist, midi_play.emit, midi_play.programs, midi_play.stamp,
            midi_play.order_count, midi_play.order_place, midi_play.condense, midi_play.stamp_pre)


_SONGS = 0  # loaded MIDIs' numbers as Kestrel first plays them (LoadedPlayer._song)


def _merge(a, b):
    """Merges two (frames, messages, tracks, copies) tuples by frame; b's go after a's on a shared frame."""
    at = np.searchsorted(a[0], b[0], "right")
    return tuple(np.insert(x, at, y) for x, y in zip(a, b))


def _tm_arrays(tmap):
    """A TimeMap as (ticks, seconds, seconds per tick) arrays."""
    return (np.asarray(tmap.ticks, np.int64), np.asarray(tmap.secs, np.float64), np.asarray(tmap.spt, np.float64))


PUSH_S = 1.0  # Kestrel: events pushed this far ahead of the line (s)
CATCH_S = 0.05  # a track unmuted while playing joins this far past the sound made (s); at the line instead its first
# notes were lost
# bytes a catch-up may read; past it the track joins where the reading is (2,786 tracks took 1.2 s and went near silent)
CATCH_BYTES = 2 << 20
REWIND_MOST = 1_000_000  # events read ahead that are read again when a mute changes, at most (~0.1 s)
PIECE_BLOCKS = 8  # blocks of one part pushed at a time, at most
HOLD_BLOCKS = 4  # a block not yet whole waits until it is this many blocks from being made


def instruments(lm):
    """(programs, drum kits) lm plays: its program changes plus piano / kit 0"""
    progs, kits = lm.mf.programs()
    return progs | {0}, kits | {0}


def preload(synth, lm):
    """Loads every instrument lm plays before playing, so playback follows the file's instruments (user 2026-10-25;
    loading mid-play crashed with an SFZ). Each comes from the soundfont it's heard from; a missing one stays silent.
    Slow the first time: App.start_loaded runs it in the background."""
    synth.load_presets(*instruments(lm))


def track_ports(lm):
    """(port index per track: the file's FF 21 port numbers, 0 .. ports - 1, or Track Properties' port; ports used)"""
    from notes.loaded import port_numbers
    raw = port_numbers(lm)
    if lm.port_moved is not None:
        raw = np.where(lm.port_moved >= 0, lm.port_moved, raw)
    raw = raw.tolist()
    used = sorted(set(raw)) or [0]
    return np.array([used.index(p) for p in raw], np.int64), len(used)


def playable(mt):
    """True if a track has channel events to play."""
    c = mt.counts
    return c is not None and int(c[C_ON] + c[C_OFF] + c[C_ON0] + c[C_POLY] + c[C_CC] + c[C_PROG] + c[C_PRESS]
                                 + c[C_BEND]) > 0


def mute_masks(muted, n):
    """Muted channel bits per track from muted() (a whole track = all 16)."""
    m = np.zeros(n, np.uint16)
    for x in muted:
        t, bit = (x[0], 1 << x[1]) if isinstance(x, tuple) else (x, 0xFFFF)
        if 0 <= t < n:
            m[t] |= bit
    return m


def on_ports(msgs, ports):
    """HUSH / ALL_BACK messages on every channel of the ports, as Kestrel's messages (port in the top byte)."""
    return [m[0] | ch | m[1] << 8 | (m[2] if len(m) > 2 else 0) << 16 | port << 24
            for port in ports for ch in range(16) for m in msgs]


class LoadedPlayer:
    """Plays lm along the player's clock. sinks: a LiveGroup's Lives, or None = out (one message at a time) muted():
    track numbers, or (track, channel), not to play now (asked every 100 ms)"""

    copies = None  # play_dense.Copies: exact track copies read once

    def __init__(self, lm, player, out, sinks=None, kind="device", muted=lambda: (), chain=()):
        self.lm, self.player, self.out, self.sinks = lm, player, out, sinks
        # shown ticks = moved time signature; file ticks are converted at the edges of _read, _last_ctl, _instruments.
        self.shown = play_map.Shown(chain)
        self.synths = len(sinks) if sinks else 1
        # note-ons a second each synth may take (Built-in BASSMIDI: set by its load)
        self.budgets = np.full(self.synths, {"group": BUDGET_SYNTH, "kdmapi": BUDGET_KDMAPI}.get(kind, BUDGET_DEVICE),
                               np.int64)
        self.muted_of = muted
        self.kind = kind
        if sinks or kind in ("kestrel", "maestro"):  # Kestrel and Maestro: the file's own ports (16)
            self.tport, self.ports = track_ports(lm)
        else:  # one device: 16 channels, every port onto them
            self.tport, self.ports = np.zeros(len(lm.tracks), np.int64), 1
        if kind == "maestro":  # each port is its own synth for budget and bytes; past 16 ports it rounds again, as
            # Kestrel's
            self.tport %= 16
            self.ports = min(self.ports, 16)
            self.synths = int(self.tport.max()) + 1 if len(self.tport) else 1
            self.budgets = np.full(self.synths, BUDGET_MAESTRO, np.int64)
        self.muted = np.zeros(len(lm.tracks), np.uint16)  # channels muted per track, a bit each (mute_masks)
        moved = lm.rechannel  # Track Properties' channel per track; -1 = as written
        self.chans = None if moved is None else np.asarray(moved, np.int64).copy()
        self._stop = threading.Event()
        self.sending = False  # a thread is inside a send to the device (Stop checks this; device kinds)
        self.stuck = False  # Stop found the device not answering
        self.abandoned = False  # Stop didn't wait for a thread; Stop and the next play cleaned up instead
        self._lock = threading.Lock()
        self._queue = deque()  # read windows, in order: [ticks, messages, tracks, place reached, skips to add, arrays]
        self._pool = []  # arrays of played windows, reused
        self._gen = 0  # a jump: windows read before it are dropped
        self._jump = None  # tick the reader restarts from (set by the feeder)
        self._unpart = None  # Kestrel: (generation, part, tick) where a read-ahead part stopped (_leave_part)
        self._catches = []  # Kestrel: tracks unmuted while playing, read near the line (_catch_up)
        self.thinned = 0  # note-ons left out (budget or late), so far
        self.sent = 0  # note-ons sent so far
        self.load = None  # busiest Built-in BASSMIDI synth's CPU / 100, read by the feeder
        self.asked = None  # note-ons asked for, and the busiest synth's budget
        self.jumps = 0
        self.walls = 0  # ticks stepped over: more events than a window may hold
        self.dense_parts = 0  # Kestrel: parts played from their read-ahead
        self.dropped = 0  # times a jammed synth's waiting messages were dropped
        self.windows, self.read_s = 0, 0.0  # windows read; seconds spent reading them
        self.error = None
        self.threads = []
        self.ready = threading.Event()  # set once the first notes are read; the line waits for it (Player.ready)
        self.prof = [0.0, 0.0, 0, 0, 0.0]  # Kestrel feeder timings: seconds stamping, seconds pushing, pushes, steps
        # with nothing read, how far the reading fell short
        self._place_s = 0.0  # seconds the last place-finding took; a jump goes that much further
        # the reader's memory, file and helper threads (made at start)
        self._sc, self._helpers, self._pool_x, self._file = _Scratch(), [], None, None

    # --- the reader ---------------------------------------------------------------------------------------------

    def _table(self, leave=()):
        """Sets each playable track's arrays, one place per track (a slot); checkpoints joined into one searchable
        table."""
        lm = self.lm
        # tracks removed in the track list are skipped, as in export
        num = [n for n, (t, mt) in enumerate(zip(lm.tracks, lm.mf.tracks)) if playable(mt) and t.limit > 0
               and n not in lm.gone and n not in leave]
        self.num = np.array(num, np.int64)
        self.start_of = np.array([lm.mf.tracks[n].start for n in num], np.int64)
        self.limit = np.array([lm.tracks[n].limit for n in num], np.int64)
        self.num32 = self.num.astype(np.int32)
        cps = [lm.tracks[n].cp_tick for n in num]
        counts = np.array([len(c) for c in cps], np.int64)
        self.seg0 = np.concatenate([[0], np.cumsum(counts)[:-1]]).astype(np.int64) if len(num) else counts
        self.seg1 = self.seg0 + counts
        slot = np.repeat(np.arange(len(num), dtype=np.int64), counts)
        cat = (lambda a: np.concatenate(a).astype(np.int64)) if len(num) else (lambda a: np.zeros(0, np.int64))
        self.cp_tick = cat(cps)
        self.cp_key = SlotTicks(slot, self.cp_tick)  # plain slot x M + tick would overflow 64 bits at 2^48 ticks x 32 k
        # tracks
        self.cp_off = cat([lm.tracks[n].cp_off for n in num])
        self.cp_run = cat([lm.tracks[n].cp_run for n in num])
        self.mode_file = lm.mode != "memory"
        # channels a slot plays notes on, a bit each (none = all it uses); all muted = not read at all
        every = np.array([int(lm.mf.tracks[n].counts[C_CHANNELS]) for n in num], np.int64)
        notes = np.array([int((np.int64(1) << np.flatnonzero(lm.tracks[n].chn)).sum()) for n in num], np.int64)
        used = np.where(notes != 0, notes, every)
        if self.chans is not None and len(num):
            ch = self.chans[self.num]
            used = np.where(ch >= 0, np.int64(1) << np.maximum(ch, 0), used)
            every = np.where(ch >= 0, np.int64(1) << np.maximum(ch, 0), every)
        self.used, self.every = used, every
        self.ctl = np.array([len(lm.tracks[n].c_tick) > 0 or lm.tracks[n].cc_over for n in num], bool)  # tracks with
        # controller events (for _last_ctl)
        self.off = np.zeros(len(num), bool)
        # Extract: hidden events, read as they were when playing started
        self.sk = lm.skip_all
        self.sk_end = lm.skip_at[self.num + 1] if len(num) else np.zeros(0, np.int64)

    def _fill(self, buf, slots, at, size, f=None):
        """Copies each slot's bytes from its place into buf (a file: one read each; kept bytes: a copy)."""
        if self.mode_file:
            f = f or self._file
            view = memoryview(buf)
            for s, a, z in zip(slots.tolist(), at.tolist(), size.tolist()):
                f.seek(int(self.start_of[s] + self.pos[s]))
                got = f.readinto(view[a:a + z])
                if got < z:  # file shorter now: changed under it (still_same tells)
                    buf[a + got:a + z] = 0
            return
        for s, a, z in zip(slots.tolist(), at.tolist(), size.tolist()):
            p = int(self.pos[s])
            buf[a:a + z] = self.lm.tracks[int(self.num[s])].data[p:p + z]

    def _read(self, slots, t1, most=None, count=None, sc=None):
        """Reads slots' events up to tick t1 into (ticks, messages, tracks), or None if more than most. count: notes
        sounding per slot x channel x key, counted not kept sc: the _Scratch to read into (a helper's; default the
        reader's)"""
        read = _loops()[0]
        sc = sc or self._sc
        n = 0
        counting = count is not None
        if count is None:
            count = NO_COUNT
        t1 = self.shown.file_start(t1)  # moved time signature: file ticks shown before t1 are the ones before it
        while len(slots):
            # up to the first checkpoint at or past t1
            j2 = self.cp_key.find(slots, t1, "left")
            end = np.where(j2 < self.seg1[slots], self.cp_off[np.minimum(j2, len(self.cp_off) - 1)]
                           if len(self.cp_off) else 0, self.limit[slots])
            size = np.minimum(np.maximum(np.maximum(end - self.pos[slots], 256), self.want[slots]),
                              np.maximum(CHUNK, self.want[slots]))
            size = np.minimum(size, self.limit[slots] - self.pos[slots])
            gone = size <= 0
            self.done[slots[gone]] = True
            slots, size, end = slots[~gone], size[~gone], end[~gone]
            if not len(slots):
                break
            more = []
            # batches keep the buffer small; a cut-short batch reads its rest next, so tracks stay in order
            pend = [(slots[lo:lo + 4096], size[lo:lo + 4096], end[lo:lo + 4096])
                    for lo in range(0, len(slots), 4096)][::-1]  # popped from the end: first batch goes last
            while pend:
                if self._stop.is_set():  # Stop: whatever was read is thrown away
                    return sc.t[:0], sc.m[:0], sc.k[:0]
                ss, zz, ends = pend.pop()
                cap = BATCH // 8 if counting else BATCH  # about BATCH bytes a call; smaller when counting
                if most is not None:  # near a window's most: smaller calls, so a full window is found early (a wall's
                    # offs once grew to ~5 GB)
                    cap = min(cap, max(1 << 20, 2 * (most - n)))
                cut = np.searchsorted(np.cumsum(zz), cap, "right") + 1
                if cut < len(ss):
                    pend.append((ss[cut:], zz[cut:], ends[cut:]))
                ss, zz, ends = ss[:cut], zz[:cut], ends[:cut]
                at = np.concatenate([[0], np.cumsum(zz)[:-1]]).astype(np.int64)
                total = int(zz.sum())
                if sc.buf is None or len(sc.buf) < total:
                    sc.buf = np.empty(max(total, 1 << 22), np.uint8)
                self._fill(sc.buf, ss, at, zz, sc.file)
                tick, run = self.tick[ss].copy(), self.run[ss].copy()
                nxt, used = np.empty(len(ss), np.int64), np.empty(len(ss), np.int64)
                sk_i = self.sk_i[ss].copy()
                n = sc.room(n, total // 2 + 2 * len(ss), None if most is None else most + (1 << 20))
                n = read(sc.buf, at, zz, t1, tick, run, nxt, used, self.num32[ss], sc.t, sc.m, sc.k, n,
                         self.pos[ss], self.sk, sk_i, self.sk_end[ss], counting, count, ss)
                self.tick[ss], self.run[ss], self.nxt[ss], self.sk_i[ss] = tick, run, nxt, sk_i
                self.pos[ss] += used
                # what this window still needs of each slot: cut short by the chunk size or by an event longer than the
                # read
                done = self.pos[ss] >= self.limit[ss]
                stuck = (used == 0) & (nxt < 0) & ~done
                ends_here = stuck & (self.pos[ss] + zz >= self.limit[ss])  # cut short at the track's end
                done |= ends_here
                self.done[ss[done]] = True
                self.want[ss] = np.where(stuck & ~ends_here, 2 * zz, 0)
                again = (nxt < 0) & ~done & ((self.pos[ss] < ends) | (stuck & ~ends_here))
                if again.any():
                    more.append(ss[again])
                if most is not None and n > most:  # too many for one window: read less
                    return None
            slots = np.concatenate(more) if more else np.zeros(0, np.int64)
        self._rechannel(sc.m[:n], sc.k[:n])
        if self.shown.on and n:  # ticks converted to shown time, in place; order stays
            sc.t[:n] = self.shown.shown(sc.t[:n])
        return sc.t[:n], sc.m[:n], sc.k[:n]

    def _read_side(self, slots, t1, most):
        """Like _read, split over helper threads by the bytes left before t1; returns the parts in slot order, or None
        if more than most."""
        helpers = self._helpers
        if len(slots) < 64 or not helpers:
            got = self._read(slots, t1, most)
            return None if got is None else [got]
        j2 = self.cp_key.find(slots, self.shown.file_start(t1), "left") if len(self.cp_key) else None
        end = (np.where(j2 < self.seg1[slots], self.cp_off[np.minimum(j2, len(self.cp_off) - 1)], self.limit[slots])
               if j2 is not None else self.limit[slots])
        left = np.cumsum(np.maximum(end - self.pos[slots], 256))
        parts = len(helpers) + 1
        cuts = np.searchsorted(left, left[-1] * np.arange(1, parts) / parts)
        groups = [g for g in np.split(slots, cuts) if len(g)]
        jobs = [self._pool_x.submit(self._read, g, t1, most, None, sc) for g, sc in zip(groups[1:], helpers)]
        out = [self._read(groups[0], t1, most)] + [j.result() for j in jobs]
        if any(o is None for o in out) or sum(len(o[0]) for o in out) > most:
            return None
        return out

    def _rechannel(self, ms, ks):
        """Moves messages onto their track's new channel (Track Properties), in place; ks = each message's track."""
        new = self.chans
        if new is None or not len(ms):
            return
        ch = new[ks]
        hi = ms & 0xF0
        on = (ch >= 0) & (hi >= 0x80) & (hi < 0xF0)
        if on.any():
            ms[on] = (ms[on] & ~0xF) | ch[on].astype(ms.dtype)

    def _sorted(self, parts, w0, w1):
        """Sorts a window's parts (_read_side's list) by tick into pooled arrays; several parts are placed side by side
        on the helper threads."""
        n = sum(len(p[0]) for p in parts)
        with self._lock:
            fit = [(len(b[0]), i) for i, b in enumerate(self._pool) if len(b[0]) >= n]  # smallest that fits
            i = min(fit)[1] if fit else None
            got = None if i is None else self._pool.pop(i)  # removed by index (remove() would compare arrays)
        if got is None:
            size = 1 << max(16, (n - 1).bit_length())
            got = (np.empty(size, np.int64), np.empty(size, np.int32), np.empty(size, np.int32))
        span = max(1, w1 - w0)
        if len(parts) == 1 or span > SIDE_SPAN:
            ts, ms, ks = parts[0] if len(parts) == 1 else (np.concatenate(a) for a in zip(*parts))
            if span > SPAN_MOST:  # a window wider than the counting sort's table (huge-tick MIDIs): stable sort
                o = np.argsort(ts, kind="stable")  # same order: by tick, then as read
                got[0][:n], got[1][:n], got[2][:n] = ts[o], ms[o], ks[o]
            else:
                _loops()[1](ts, ms, ks, w0, span, got[0], got[1], got[2])
            return got[0][:n], got[1][:n], got[2][:n], got
        count, place = _loops()[6], _loops()[7]
        h = np.zeros((len(parts), span), np.int64)
        list(self._pool_x.map(lambda j: count(parts[j][0], w0, h[j]), range(len(parts))))
        # each part's place on each tick: earlier ticks first, then earlier parts on the same tick
        tot = h.sum(0)
        start = np.cumsum(tot) - tot
        at = np.cumsum(h, 0) - h + start
        list(self._pool_x.map(lambda j: place(parts[j][0], parts[j][1], parts[j][2], w0, at[j], got[0], got[1],
                                              got[2]), range(len(parts))))
        return got[0][:n], got[1][:n], got[2][:n], got

    def _place(self, t0):
        """Places every playable track at tick t0; returns (skip counters: notes sounding at t0 and their offs to leave
        out; controllers before t0 to send first)."""
        opened, chase = self._placed(t0)
        skip = np.zeros(SKIP, np.int64)
        live = np.flatnonzero(opened)
        if len(live):
            port = self.tport[self.num[live // 2048]] % (16 if self.kind == "kestrel" else 64)  # Kestrel: 16 ports;
            # others 64
            many = 1 if self.copies is None else self.copies.times[self.num[live // 2048]]
            np.add.at(skip, port * 2048 + live % 2048, opened[live] * many)
        return skip, chase

    def _off_now(self):
        """Slots whose every channel is muted now; never read."""
        m = self.muted[self.num].astype(np.int64)
        return (self.used != 0) & (m & self.used == self.used)

    # shortcut: one table per track, not per port (~16 KB a track per Play / jump); per port would change which offs the
    # Rust side counts
    def _placed(self, t0, slots=None):
        """_place's work for slots (None = every one not off, the others reset too); with slots given, the rest keep
        their places. Returns (notes sounding at t0 per slot x channel x key, controllers before t0 in tick order)."""
        S = len(self.num)
        if slots is None:
            self.pos, self.tick, self.run = (np.zeros(S, np.int64) for _ in range(3))
            self.nxt, self.want = np.full(S, -1, np.int64), np.zeros(S, np.int64)
            self.done = np.zeros(S, bool)
            self.sk_i = np.zeros(S, np.int64)
            slots = np.flatnonzero(~self.off).astype(np.int64)
        else:
            slots = np.asarray(slots, np.int64)
            for a, v in ((self.pos, 0), (self.tick, 0), (self.run, 0), (self.nxt, -1), (self.want, 0)):
                a[slots] = v
            self.done[slots] = False
        opened = np.zeros(S * 2048, np.int64)  # slot x channel x key: notes sounding
        if len(self.cp_key):
            # last checkpoint BEFORE t0: one on t0 can lose that tick's earlier events (one song lost ~500
            # note-offs a key)
            j = self.cp_key.find(slots, self.shown.file_start(t0), "left") - 1
            has = (j >= self.seg0[slots]) & (j < self.seg1[slots])
            jj, sh = j[has], slots[has]
            self.pos[sh], self.tick[sh], self.run[sh] = self.cp_off[jj], self.cp_tick[jj], self.cp_run[jj]
            for s, local in zip(sh.tolist(), (jj - self.seg0[sh]).tolist()):
                t = self.lm.tracks[int(self.num[s])]
                a, b = int(t.cp_ent[local]), int(t.cp_ent[local + 1])
                q = t.e_q[a:b].astype(np.int64)
                ok = q % 256 < 128
                np.add.at(opened, s * 2048 + (q[ok] // 256) * 128 + q[ok] % 256, t.e_cnt[a:b][ok])
                q, c = self.lm.hidden_open(int(self.num[s]), int(self.pos[s]))  # extracted events aren't sounding
                ok = q % 256 < 128
                np.add.at(opened, s * 2048 + (q[ok] // 256) * 128 + q[ok] % 256, -c[ok])
        lm = self.lm
        self.sk_i[slots] = np.array([lm.skip_at[n] + np.searchsorted(lm.skip_of(n), p) for n, p in
                                     zip(self.num[slots].tolist(), self.pos[slots].tolist())], np.int64).reshape(-1)
        pos = np.zeros(S, np.int64)  # instruments of these slots only
        pos[slots] = self.pos[slots]
        cp = self.tick.copy()
        before = self._instruments(pos, cp)
        # notes only counted, not kept: those still open at t0 sound on (keeping them took 1.9 GB in a dense wall)
        ts, ms, ks = self._read(slots, t0, count=opened)
        self._rechannel(before[1], before[2])
        # other controllers set before the checkpoint too (volume, pan, pedal, bend), or a track's volume was lost
        # mid-song
        sh = slots[pos[slots] > 0]
        got = self._last_ctl(sh, cp[sh] + 1, file=True)
        if got is not None:
            k = got[3] % CC_KINDS
            own = ~np.isin(k, (0, 32, K_PROGRAM) + RPN)  # instruments are above; RPN steps are sent as whole settings
            rpn = self._rpn_before(sh, cp[sh] + 1)
            before = tuple(np.concatenate([a, b[own], r]) for a, b, r in zip(before, got[:3], rpn))
        if self.chans is not None:  # sounding notes counted on the tracks' new channels
            live = np.flatnonzero(opened)
            ch = self.chans[self.num[live // 2048]]
            moved = live[ch >= 0]
            if len(moved):
                to = moved // 2048 * 2048 + ch[ch >= 0] * 128 + moved % 128
                got = opened[moved]
                opened[moved] = 0
                np.add.at(opened, to, got)
        if len(before[0]):
            ts, ms, ks = (np.concatenate([a, b]) for a, b in zip(before, (ts, ms, ks)))
        np.maximum(opened, 0, out=opened)
        o = np.argsort(ts, kind="stable")
        return opened, (ts[o].copy(), ms[o].copy(), ks[o].copy())

    def _reoff(self, t0, gen, back_at=None):
        """The mutes changed: muted slots stop at t0, unmuted ones start there (Kestrel: at back_at, see _catch_up)."""
        new = self._off_now()
        gone, back = np.flatnonzero(new & ~self.off), np.flatnonzero(~new & self.off)
        self.off = new
        if back_at is not None and len(back):
            self._catch_up(back_at, t0, back, new, gen)
            back = back[:0]
            if not len(gone):
                return
        opened, chase = self._placed(t0, np.concatenate([gone, back]))
        live = np.flatnonzero(opened)
        live = live[~new[live // 2048]]
        skip = np.zeros(SKIP, np.int64)
        if len(live):
            port = self.tport[self.num[live // 2048]] % (16 if self.kind == "kestrel" else 64)
            np.add.at(skip, port * 2048 + live % 2048, opened[live])
        ms, ks, now = self._comeback(t0, chase, back, new, np.concatenate([gone, back]))
        om, ok = self._stops(t0, opened, gone, now)
        # in order, so the comeback's controllers come after what was already sent
        ms, ks = np.concatenate([ms, om]), np.concatenate([ks, ok])
        with self._lock:
            if self._gen == gen and self._jump is None:
                self._queue.append([np.full(len(ms), t0, np.int64), ms, ks, 0, skip if len(live) else None, None])

    def _comeback(self, t0, chase, back, new, changed):
        """Controllers to send at t0 for the unmuted slots, only those newer than the tracks left on their channels.
        Returns (messages, track numbers, last controllers of the tracks left on)."""
        on = np.flatnonzero(~new)
        now = self._last_ctl(self._sharing(changed, on[~np.isin(on, back)]), t0)
        keep = np.isin(chase[2], self.num[back])
        ms, ks = chase[1][keep], chase[2][keep]
        uk, ut = self._newest(now)[:2] if now is not None else ((),) * 2
        if len(uk) and len(ms):
            key = self._keys(ms, ks)
            # bend range / tuning stays or goes whole, judged by its channel's newest CC 6
            key = np.where(np.isin(key % CC_KINDS, RPN) & (key >= 0), key // CC_KINDS * CC_KINDS + 6, key)
            j = np.minimum(np.searchsorted(uk, key), len(uk) - 1)
            older = (key >= 0) & (uk[j] == key) & (chase[0][keep] <= ut[j])
            ms, ks = ms[~older], ks[~older]
        return ms, ks, now

    def _catch_up(self, t_c, t0, back, new, gen):
        """Kestrel: unmuted slots start at t_c (near the line) and are read up to t0; the feeder (_catches) takes back
        what it pushed from t_c on and resends it (user 2026-12-11: an unmuted track came in ~1 s late)."""
        opened, chase = self._placed(t_c, back)
        live = np.flatnonzero(opened)
        skip = np.zeros(SKIP, np.int64)
        if len(live):
            np.add.at(skip, (self.tport[self.num[live // 2048]] % 16) * 2048 + live % 2048, opened[live])
        ms, ks, _ = self._comeback(t_c, chase, back, new, back)
        ts2, ms2, ks2 = self._read(back, t0)
        ts = np.concatenate([np.full(len(ms), t_c, np.int64), ts2]).astype(np.int64)
        o = np.argsort(ts, kind="stable")
        ms = np.concatenate([ms, ms2]).astype(np.int32)[o]
        ks = np.concatenate([ks, ks2]).astype(np.int32)[o]
        with self._lock:
            if self._gen == gen and self._jump is None:
                self._catches.append((gen, ts[o], ms, ks, skip))

    def _catch_tick(self, w0):
        """Where unmuted tracks come in: Kestrel's sound made + 2 blocks + CATCH_S, if their bytes up to w0 are within
        CATCH_BYTES (by their checkpoints); else None = w0 (the reading)."""
        from files.kestrel import RATE as K_RATE
        clock = self.player._clock
        kout = getattr(self.out, "handle", None)
        if self.kind != "kestrel" or clock is None or kout is None:
            return None
        t, sec, tmap = clock
        made = kout.k.stats()["rendered"] + 2 * kout.k.block + CATCH_S * K_RATE
        base = kout._f0 + (t - sec - kout._t0) * K_RATE + getattr(self, "k_align", 0.0)  # feeder's song start
        t_c = int(tmap.tick((made - base) / K_RATE)) + 1
        if t_c >= w0:
            return None
        back = np.flatnonzero(~self._off_now() & self.off)
        if not len(back):
            return None
        lo, hi = np.zeros(len(back), np.int64), self.limit[back]
        if len(self.cp_key):
            j0 = self.cp_key.find(back, self.shown.file_start(t_c), "left") - 1
            j1 = self.cp_key.find(back, self.shown.file_start(w0), "left")
            top = len(self.cp_off) - 1
            lo = np.where(j0 >= self.seg0[back], self.cp_off[np.clip(j0, 0, top)], 0)
            hi = np.where(j1 < self.seg1[back], self.cp_off[np.clip(j1, 0, top)], hi)
        return t_c if int((hi - lo).sum()) <= CATCH_BYTES else None

    def _rewind(self, gen):
        """A mute changed: drop the read-ahead windows the feeder hasn't taken (plain ones, not dense parts; the latest
        REWIND_MOST events at most, since reading a dense part again made the reading fall behind) and put the reading
        back where the first one started. Returns (start, span) or None. (user 2026-12-11: an unmuted track came back ~1
        s late.)"""
        with self._lock:
            q = self._queue
            if self._gen != gen or self._jump is not None:
                return None
            k, n = len(q), 0
            while k and len(q[k - 1]) > 6 and n + len(q[k - 1][0]) <= REWIND_MOST:
                k -= 1
                n += len(q[k][0])
            if k == len(q):
                return None
            gone = [q.pop() for _ in range(len(q) - k)]
            for e in gone:
                self._give_back(e)
            w0, span, kept = gone[-1][6]
            self._horizon = w0
        self.pos, self.tick, self.run, self.nxt, self.want, self.done, self.sk_i = kept
        return w0, span

    def _sharing(self, slots, among):
        """Slots from among that share a port + channel with any of slots."""
        P = 16 if self.kind == "kestrel" else 64
        bits = np.zeros(P, np.int64)
        np.bitwise_or.at(bits, self.tport[self.num[slots]] % P, self.every[slots])
        return among[(bits[self.tport[self.num[among]] % P] & self.every[among]) != 0]

    def _keys(self, ms, ks):
        """Each message's key: place x CC_KINDS + kind (banks + instrument share K_PROGRAM); -1 = not a controller."""
        m = ms.astype(np.int64)
        hi = m >> 4 & 15
        kind = np.select([hi == 0xB, hi == 0xC, hi == 0xE, hi == 0xD], [m >> 8 & 127, K_PROGRAM, K_BEND, K_PRESSURE],
                         -1)
        kind = np.where((kind == 0) | (kind == 32), K_PROGRAM, kind)
        place = (self.tport[ks] % (16 if self.kind == "kestrel" else 64)) * 16 + (m & 15)
        return np.where(kind >= 0, place * CC_KINDS + kind, -1)

    def _last_ctl(self, slots, upto, file=False):
        """Each slot's last controllers before tick upto, in tick order: (ticks, messages, track numbers, keys). CC 121
        drops the earlier ones; sounds-off, modes, pressure and CC 84 are left out. None = not kept. upto is a shown
        tick (file = True: the file's own); ticks come back shown."""
        lm, P = self.lm, 16 if self.kind == "kestrel" else 64
        slots = np.asarray(slots, np.int64)
        upto = np.broadcast_to(np.asarray(upto, np.int64), slots.shape)
        if self.shown.on and not file:
            upto = self.shown.file_start(upto)
        has = self.ctl[slots]
        slots, upto = slots[has], upto[has]
        out = []
        for s, u in zip(slots.tolist(), upto.tolist()):
            n = int(self.num[s])
            t = lm.tracks[n]
            if t.cc_over:
                return None
            i = int(np.searchsorted(t.c_tick, u, "left"))
            if not i:
                continue
            code = t.c_code[:i].astype(np.int64)
            hi = code >> 4 & 15
            kind = np.select([hi == 0xB, hi == 0xC, hi == 0xE, hi == 0xD],
                             [code >> 8 & 127, K_PROGRAM, K_BEND, K_PRESSURE], K_POLY)
            u_, first = np.unique(((code & 15) * CC_KINDS + kind)[::-1], return_index=True)
            at = i - 1 - first
            k, c = u_ % CC_KINDS, u_ // CC_KINDS
            reset = np.full(16, -1, np.int64)
            reset[c[k == 121]] = at[k == 121]
            ok = ((k < 120) & (k != 84) | (k == K_PROGRAM) | (k == K_BEND) | (k == K_PRESSURE)) & \
                ~(np.isin(k, RESET) & (at < reset[c]))
            at, c, k = at[ok], c[ok], k[ok]
            msg = code[at]
            if self.chans is not None and self.chans[n] >= 0:
                c = np.full(len(c), int(self.chans[n]), np.int64)
                msg = msg & ~0xF | c
            place = int(self.tport[n] % P) * 16 + c
            out.append((t.c_tick[at].astype(np.int64), msg.astype(np.int32), np.full(len(at), n, np.int32),
                        place * CC_KINDS + k))
        if not out:
            return np.zeros(0, np.int64), np.zeros(0, np.int32), np.zeros(0, np.int32), np.zeros(0, np.int64)
        got = [np.concatenate(a) for a in zip(*out)]
        if self.shown.on:
            got[0] = self.shown.shown(got[0])
        o = np.argsort(got[0], kind="stable")
        return tuple(a[o] for a in got)

    def _rpn_before(self, slots, upto):
        """RPN / NRPN settings (bend range, tunings) of each slot before file tick upto: (shown ticks, messages, track
        numbers), in tick order. Without them, playing from mid-song loses a bend range set at a track's start."""
        from files.ahead_loaded import rpn_settings
        out = [], [], []
        for s, u in zip(slots.tolist(), upto.tolist()):
            n = int(self.num[s])
            t = self.lm.tracks[n]
            i = int(np.searchsorted(t.c_tick, u, "left"))
            code = t.c_code[:i].astype(np.int64)
            at = np.flatnonzero(((code & 0xF0) == 0xB0) & np.isin(code >> 8 & 127, (6, 38, 98, 99, 100, 101)))
            ch = code[at] & 15
            for c in np.unique(ch).tolist():
                k = at[ch == c]
                to = int(self.chans[n]) if self.chans is not None and self.chans[n] >= 0 else c
                for j, rows in rpn_settings(to, code[k] >> 8 & 127, code[k] >> 16 & 127):
                    out[0].extend([int(t.c_tick[k[j]])] * len(rows))
                    out[1].extend(a | b << 8 | v << 16 for a, b, v in rows)
                    out[2].extend([n] * len(rows))
        ts = np.array(out[0], np.int64)
        if self.shown.on and len(ts):
            ts = self.shown.shown(ts)
        o = np.argsort(ts, kind="stable")
        return ts[o], np.array(out[1], np.int32)[o], np.array(out[2], np.int32)[o]

    def _newest(self, now):
        """The newest event of each key over every track (_last_ctl's events): (sorted keys, ticks, messages, track
        numbers)."""
        ts, ms, ks = now[:3]
        key = self._keys(ms, ks)
        o = np.lexsort((ts, key))
        key, ts, ms, ks = key[o], ts[o], ms[o], ks[o]
        last = np.r_[key[1:] != key[:-1], True] if len(key) else np.zeros(0, bool)
        return key[last], ts[last], ms[last], ks[last]

    def _stops(self, t0, opened, gone, now):
        """Slots muted while playing stop at t0: returns (messages, track numbers) that end their notes and restore
        their controllers as the tracks still on have them (now = their _last_ctl), else to start values. now None: only
        pedal up + bend centred, where no track left on plays."""
        live = np.flatnonzero(opened)
        ends = live[np.isin(live // 2048, gone)]
        ends = np.repeat(ends, opened[ends])
        ms = [(0x80 | (ends // 128 % 16) | (ends % 128) << 8).astype(np.int32)]
        ks = [self.num[ends // 2048].astype(np.int32)]
        mine = None if now is None else self._last_ctl(gone, t0)
        out = []  # (message, track number) pairs
        if mine is None:
            on = np.flatnonzero(~self.off)
            P = 16 if self.kind == "kestrel" else 64
            taken = np.zeros(P, np.int64)
            np.bitwise_or.at(taken, self.tport[self.num[on]] % P, self.every[on])
            for s in gone.tolist():
                n = int(self.num[s])
                free = int(self.every[s]) & ~int(taken[self.tport[n] % P])
                for ch in range(16):
                    if free >> ch & 1:
                        out += [(0xB0 | ch | 64 << 8, n), (0xB0 | ch | 66 << 8, n), (0xE0 | ch | 64 << 16, n)]
        else:
            uk, ut, um, un = self._newest(now)
            kinds = self._keys(mine[1], mine[2])
            done = set()
            for m, n, key in zip(mine[1].tolist(), mine[2].tolist(), kinds.tolist()):
                if key < 0 or key in done:
                    continue
                done.add(key)
                k, ch = key % CC_KINDS, key // CC_KINDS % 16
                if k == K_PROGRAM:  # newest of the tracks left on; else bank 0, piano
                    base = key - K_PROGRAM
                    for cc in (0, 32):
                        v = self._value(now, base + cc, 2)
                        out.append((0xB0 | ch | cc << 8 | (0 if v is None else v) << 16, n))
                    v = self._value(now, base + K_PROGRAM, 1)
                    out.append((0xC0 | ch | (0 if v is None else v) << 8, n))
                    continue
                j = int(np.searchsorted(uk, key))
                if j < len(uk) and uk[j] == key:
                    out.append((int(um[j]), n))
                elif k == K_BEND:
                    out.append((0xE0 | ch | 64 << 16, n))
                elif k == K_PRESSURE:
                    out.append((0xD0 | ch, n))
                elif k in START:
                    out.append((0xB0 | ch | k << 8 | START[k] << 16, n))
        if out:
            ms.append(np.array([m for m, _ in out], np.int32))
            ks.append(np.array([n for _, n in out], np.int32))
        return np.concatenate(ms), np.concatenate(ks)

    def _value(self, now, key, byte):
        """The newest data byte (1 or 2) of now's events with exactly this key (bank selects 0 / 32 keep their own CC
        keys here, not K_PROGRAM); None = none."""
        ts, ms, ks = now[:3]
        m = ms.astype(np.int64)
        hi = m >> 4 & 15
        kind = np.select([hi == 0xB, hi == 0xC], [m >> 8 & 127, K_PROGRAM], -1)
        place = (self.tport[ks] % (16 if self.kind == "kestrel" else 64)) * 16 + (m & 15)
        hit = np.flatnonzero(place * CC_KINDS + kind == key)
        if not len(hit):
            return None
        return int(m[hit[np.argmax(ts[hit])]] >> (8 * byte) & 127)

    def _instruments(self, pos, tick):
        """Program changes and bank selects in effect at each slot's checkpoint: (ticks, messages, track numbers), sent
        first. From the load pass if it came before the checkpoint, else walked. A bank select goes after its
        program."""
        PS = midi_play
        out = []
        for s in np.flatnonzero(pos > 0).tolist():
            n = int(self.num[s])
            c = self.lm.mf.tracks[n].counts
            plast, blast = c[C_PTICK:C_PTICK + 16] - 1, c[C_BTICK:C_BTICK + 16] - 1
            if not int(c[C_PROG]) and not (blast >= 0).any():
                continue
            if (plast >= tick[s]).any() or (blast >= tick[s]).any():  # a change at or after the checkpoint: walk it
                st = self._walk_programs(s, int(pos[s]))
                plast, blast = st[PS.PS_PTICK:PS.PS_PTICK + 16] - 1, st[PS.PS_BTICK:PS.PS_BTICK + 16] - 1
                vals, banks = st[PS.PS_PVAL:PS.PS_PVAL + 16], st[PS.PS_BANK:PS.PS_BANK + 16]
            else:
                vals, banks = c[C_PVAL:C_PVAL + 16], c[C_BANK:C_BANK + 16]

            def bank_select(t, ch, bank):
                out.append((t, 0xB0 | ch | (bank & 127) << 16, n))
                out.append((t, 0xB0 | ch | 32 << 8 | (bank >> 7 & 127) << 16, n))
            for ch in range(16):
                if plast[ch] >= 0:
                    v, t = int(vals[ch]), int(plast[ch])
                    bank_select(t, ch, v >> 7)
                    out.append((t, 0xC0 | ch | (v & 127) << 8, n))
                if blast[ch] >= 0:
                    bank_select(int(blast[ch]), ch, int(banks[ch]))
        if not out:
            return np.zeros(0, np.int64), np.zeros(0, np.int32), np.zeros(0, np.int32)
        a = np.array(out, np.int64)
        return self.shown.shown(a[:, 0].copy()), a[:, 1].astype(np.int32), a[:, 2].astype(np.int32)

    def _walk_programs(self, s, upto):
        """midi_play.programs over slot s's bytes before byte upto, a piece at a time. Walks resume from the nearest
        remembered place (a giant track read from its start on every jump took seconds)."""
        walk = _loops()[4]
        n = int(self.num[s])
        walks = self.lm.__dict__.setdefault("prog_walks", {}).setdefault(n, {})
        # copy: another reader may add a place meanwhile ("dictionary changed size")
        p = max((q for q in list(walks) if q <= upto), default=0)
        st = walks[p].copy() if p else np.zeros(midi_play.PS_SIZE, np.int64)
        if p == upto:
            return st
        buf = np.empty(min(CHUNK, max(upto - p, 1)), np.uint8)
        while p < upto:
            z = min(len(buf), upto - p)
            if self.mode_file:
                self._file.seek(int(self.start_of[s]) + p)
                got = self._file.readinto(memoryview(buf)[:z])
                if got < z:
                    break
            else:
                buf[:z] = np.frombuffer(self.lm.tracks[n].data[p:p + z], np.uint8)
            used = walk(buf, 0, z, st)
            if used == 0:
                if len(buf) >= upto - p or len(buf) >= 1 << 28:  # an event past the place, or too big: done
                    break
                buf = np.empty(2 * len(buf), np.uint8)
                continue
            p += used
        if p == upto:
            walks[p] = st.copy()
        return st

    def _reader(self, t0):
        from concurrent.futures import ThreadPoolExecutor
        path = self.lm.path if self.lm.mode != "memory" else None
        self._sc, self._helpers, self._pool_x = _Scratch(), [], None
        try:
            self._sc = _Scratch(path)
            self._file = self._sc.file
            self._helpers = [_Scratch(path) for _ in range(helper_count())]
            self._pool_x = ThreadPoolExecutor(max(1, len(self._helpers)), thread_name_prefix="loaded-read")
            self._table()
            start = t0
            self._big_at = time.perf_counter()  # last time a window held more than WANT events (for _shrink)
            while not self._stop.is_set():
                began = time.perf_counter()
                self.off = self._off_now()  # muted tracks are never read: as if the file lacked them
                skip, chase = self._place(start)
                self._place_s = time.perf_counter() - began
                p = self._dense_part(start)
                if p is not None and p.t0 < start:  # inside a read-ahead part: its sounding notes are left out
                    skip = p.unheard(start)  # counted as it goes: the file's count would eat its own offs
                with self._lock:
                    self._gen += 1
                    gen = self._gen
                    self._queue.clear()
                    self._queue.append([chase[0], chase[1], chase[2], 0, skip, None])  # controllers before the start
                    self._jump = None
                    self._unpart = None
                    # the feeder measures from here; a slow placing made jumps repeat, and playing went silent
                    self._horizon = start
                span = max(1, self.lm.ppq // 8)
                w0 = start
                fresh = True  # a part read ahead is taken only from where playing starts; joined later (a track unmuted
                # meanwhile): read live to its end
                last = int(self.shown.shown(int(max((self.lm.tracks[int(n)].last_tick for n in self.num),
                                                    default=0))))  # last file tick, as shown
                unplaced = None  # a read-ahead part ended here: placed when the reading goes live again
                while not self._stop.is_set() and self._jump is None:
                    if self._unpart is not None:  # a mute changed during a part: live from there
                        w0, span, fresh = self._leave_part(), max(1, self.lm.ppq // 8), False
                        unplaced = None
                        continue
                    if unplaced is None and not np.array_equal(self._off_now(), self.off):
                        # a mute changed: read-ahead not yet taken is read again; Kestrel's unmuted tracks come in near
                        # the line
                        back = self._rewind(gen)
                        if back is not None:
                            w0, span = back
                        self._reoff(w0, gen, self._catch_tick(w0))
                        continue
                    if w0 > last:
                        if self._horizon is not None:  # read to the end: never "fell behind" past it
                            with self._lock:  # else a jump + silence every ~1.8 s cut its own notes
                                if self._gen == gen and self._jump is None:
                                    self._horizon = None
                        self.ready.set()
                        self._shrink()
                        time.sleep(0.02)
                        continue
                    if self._ahead(w0) > AHEAD_S or (self.player._clock is None and len(self._queue) > 8):
                        self.ready.set()  # read far enough: the line may start
                        self._shrink()
                        time.sleep(0.005)
                        continue
                    w1 = w0 + span
                    tmap = self.player._clock[2] if self.player._clock is not None else self.player.map
                    if tmap is None:  # started before the Player: its tempo comes a moment later
                        time.sleep(0.005)
                        continue
                    if tmap.sec(w1) - tmap.sec(w0) > WINDOW_S:  # never a long stretch at once: doubled windows in a
                        # quiet part read for seconds
                        w1 = max(w0 + 1, int(tmap.tick(tmap.sec(w0) + WINDOW_S)))
                    if self._queued() > QUEUE_MOST:  # memory cap on what's read ahead
                        self.ready.set()
                        time.sleep(0.005)
                        continue
                    p = self._dense_part(w0)
                    if p is not None and (p.t0 == w0 or fresh):  # Kestrel: a read-ahead part plays from there; the
                        # reading goes on past it
                        fresh = False
                        with self._lock:
                            if self._gen != gen or self._jump is not None:
                                break
                            if self._unpart is not None:
                                continue
                            self._queue.append([p.ts, p.ms, p.tr, int(np.searchsorted(p.ts, w0 - p.t0, "left")),
                                                ("dense", p), None])
                            self._horizon = p.t1
                        # Its places only: the part's own offs and skips carry on. Not between parts in a row (each
                        # placing read the wall up to it, too slow); the last of a run at once, else the notes after it
                        # came late.
                        if self._dense_part(p.t1) is None:
                            self._place(p.t1)
                            unplaced = None
                        else:
                            unplaced = p.t1
                        self.dense_parts += 1
                        w0, span = p.t1, max(1, self.lm.ppq // 8)
                        continue
                    if unplaced is not None:
                        self._place(unplaced)
                        unplaced = None
                    cut = self._dense_start(w0, w1)
                    if cut is not None:
                        w1 = cut
                    began = time.perf_counter()
                    todo = np.flatnonzero(~self.done & ~self.off & (self.nxt < self.shown.file_start(w1)))
                    kept = [a.copy() for a in (self.pos, self.tick, self.run, self.nxt, self.want, self.done,
                                               self.sk_i)]
                    got = self._read_side(todo, w1, WINDOW_MOST)
                    if got is None or sum(len(g[0]) for g in got) > WANT:
                        self._big_at = time.perf_counter()
                    if got is None:  # too many events in it: a shorter window from the same place
                        self.pos, self.tick, self.run, self.nxt, self.want, self.done, self.sk_i = kept
                        if w1 - w0 > 1:
                            span = max(1, (w1 - w0) // 4)
                            continue
                        # one tick holding more than a window may: stepped over, its notes only counted, sounds stopped
                        # there
                        skip, chase = self._place(w1)
                        with self._lock:
                            if self._gen != gen or self._jump is not None:
                                break
                            self._queue.append([chase[0], chase[1], chase[2], 0, ("wall", skip, w1), None])
                            self._horizon = w1
                        self.walls += 1
                        w0 = w1
                        continue
                    ts, ms, ks, base = self._sorted(got, w0, w1)
                    with self._lock:
                        if self._gen != gen or self._jump is not None:
                            break
                        # plus the reading's places before it (for _rewind)
                        self._queue.append([ts, ms, ks, 0, None, base, (w0, w1 - w0, kept)])
                        self._horizon = w1
                    fresh = False
                    if tmap.sec(w1) - tmap.sec(start) >= READY_S:  # the play line may start (the Player waits for it)
                        self.ready.set()  # a head start; else a dense part runs dry at once
                    self.windows += 1
                    self.read_s += time.perf_counter() - began
                    self._shrink()
                    # the next window: about WANT events
                    span = w1 - w0
                    if len(ts) > 2 * WANT:
                        span = max(1, span // 2)
                    elif len(ts) < WANT // 4:  # no tick limit here: WINDOW_S bounds the time; at 60M BPM, 2^22 ticks
                    # are 0.13 ms of song
                        span *= 2  # else the reading fell 50x behind
                    w0 = w1
                if self._jump is not None:
                    start = self._jump
                    self.jumps += 1
        except Exception as e:  # a file gone or changed: Spiderweb's own shapes still play
            self.error = e
            from files.errors import write_log
            import sys
            write_log(*sys.exc_info(), "(playing a loaded MIDI)")
        finally:
            self.ready.set()
            if self._pool_x is not None:
                self._pool_x.shutdown(wait=True)
            for sc in [self._sc] + self._helpers:
                sc.close()

    def _give_back(self, cur):
        """Under _lock: a played window's arrays go to the pool for later windows, unless it is a wall or far bigger
        than the window (a dense part's: ~0.5 GB held until Stop)."""
        got = cur[5]
        if got is not None and len(self._pool) < POOL and len(got[0]) <= POOL_LONGEST and \
                len(got[0]) <= max(POOL_FIT * len(cur[0]), 1 << 16):
            self._pool.append(got)

    def _shrink(self):
        """Between windows: give back the memory a dense part grew once no window was big for SHRINK_S (scratch arrays,
        pooled windows past POOL_LIGHT)."""
        if time.perf_counter() - self._big_at < SHRINK_S:
            return
        scratch = [self._sc] + self._helpers
        with self._lock:  # only what it would let go counts: light pooled windows stay (else the scratch was let go and
            # grown again every SHRINK_S)
            pooled = sum(a.nbytes for b in self._pool if len(b[0]) > POOL_LIGHT for a in b)
        if sum(sc.held() for sc in scratch) + pooled <= SHRINK_MB << 20:
            return
        for sc in scratch:
            sc.let_go()
        with self._lock:
            self._pool = [b for b in self._pool if len(b[0]) <= POOL_LIGHT]
        self._big_at = time.perf_counter()  # a light song stays under SHRINK_MB: no check for a while

    def _leave_part(self):
        """The feeder stopped a read-ahead part at tick tm: drop what was read past it, place the reading at tm and go
        live from there. Nothing to leave out: the feeder's line holds every note before tm. Returns tm."""
        with self._lock:
            gen, p, tm = self._unpart
            self._queue.clear()
        self.off[:] = False  # a part holds every track: all placed, then the muted ones stopped there
        opened = self._placed(tm)[0]
        self.off = self._off_now()
        gone = np.flatnonzero(self.off)
        on = np.flatnonzero(~self.off)
        ms, ks = self._stops(tm, opened, gone, self._last_ctl(self._sharing(gone, on), tm))
        with self._lock:
            self._unpart = None
            if self._gen == gen:
                self._queue.append([np.full(len(ms), tm, np.int64), ms, ks, 0, None, None])
                self._horizon = tm
        return tm

    def _dense_now(self):
        """The loaded MIDI's read-ahead if usable now (made for it as it is, no mutes, no moved time signature), else
        None."""
        d = self.lm.dense if self.kind == "kestrel" else None
        if d is None or self.muted.any() or self.shown.on:  # parts sit in the file's ticks: read live when moved
            return None
        from files.play_dense import key_of
        return d if d.key == key_of(self.lm) else None

    def _dense_part(self, tick):
        d = self._dense_now()
        return None if d is None else d.part_at(tick)

    def _dense_start(self, t0, t1):
        d = self._dense_now()
        return None if d is None else d.start_in(t0, t1)

    def _next(self, T):
        """Next queued window once tick T reaches its start, else None: taken early, it can't be re-read with new
        mutes."""
        q = self._queue
        return q.popleft() if q and (len(q[0]) <= 6 or q[0][6][0] <= T) else None

    def _queued(self):
        """Events read but not played yet."""
        with self._lock:
            return sum(len(e[0]) - e[3] for e in self._queue)

    def _ahead(self, tick):
        """Seconds tick is ahead of the play line now (0 with no clock)."""
        clock = self.player._clock
        if clock is None:
            return 0.0
        t, sec, tmap = clock
        return tmap.sec(tick) - (sec + time.perf_counter() - t)

    # --- the feeder ---------------------------------------------------------------------------------------------

    def _send(self, out, lens, when=None):
        """when: Maestro only, perf_counter time they sound at (None = now)."""
        if self.kind == "maestro":
            h = self.out.handle
            if h is not None:
                for r in range(len(lens)):
                    if lens[r]:
                        h.send_raw(r, out[r].ctypes.data, int(lens[r]), when)
        elif self.sinks:
            for r, live in enumerate(self.sinks):
                if lens[r]:
                    live.send_raw(out[r].ctypes.data, int(lens[r]))
        else:
            b = out[0, :lens[0]].astype(np.int64).reshape(-1, 3)
            send = self.out.send
            for m in (b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16).tolist():
                if self._stop.is_set():
                    break
                self.sending = True
                send(m)
                self.sending = False
        lens[:] = 0

    def silence(self, reset=False):
        """Stop all sound; reset: controllers back to the start, piano on every channel."""
        msgs = ALL_BACK if reset else HUSH
        if self.sinks:
            raw = bytes(b for ch in range(16) for m in msgs for b in (m[0] | ch,) + m[1:])
            buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
            for live in self.sinks:
                live.send_raw(ctypes.addressof(buf), len(raw))
        elif self.kind == "maestro":
            h = self.out.handle
            if h is None:
                return
            h.drain()  # after what was sent ahead, never before it
            raw = bytes(b for ch in range(16) for m in msgs for b in (m[0] | ch,) + m[1:])
            buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
            for port in range(self.synths):
                h.send_raw(port, ctypes.addressof(buf), len(raw))
        elif self.kind == "kestrel":
            kout = self.out.handle
            if kout is None:
                return
            from files.kestrel import NOW
            ms = self._kestrel_silence(msgs)
            kout.k.push([NOW] * len(ms), ms, [0] * len(ms))
        else:
            self.sending = True
            for ch in range(16):
                for m in msgs:
                    self.out.send(m[0] | ch | m[1] << 8 | (m[2] if len(m) > 2 else 0) << 16)
            self.sending = False

    def _jumped(self):
        """Reading jumps to a new place: reset every channel, then resend the shapes' CC lines."""
        self.silence(reset=True)
        if not self.sinks:  # Built-in BASSMIDI: shapes have their own synth, so no resend.
            self.player.cc_again = True

    def _kestrel_silence(self, msgs=HUSH):
        """silence's messages for Kestrel, on every port the file uses."""
        return on_ports(msgs, range(min(self.ports, 16)))

    def _feeder(self):
        hist, emit = _loops()[2], _loops()[3]
        K = self.synths
        out = np.zeros((K, OUT), np.uint8)
        lens = np.zeros(K, np.int64)
        h = np.zeros((K, 128), np.int64)
        line = midi_play.Line(places=SKIP)  # each key's notes in file order: offs of left-out notes go too
        thr, room = np.zeros(K, np.int64), np.zeros(K, np.int64)
        maestro = self.kind == "maestro"
        three = not self.sinks and not maestro  # Maestro's stream: program changes are 2 bytes, not 3.
        P = -self.ports if maestro else self.ports  # Maestro: negative = each port its own (see midi_play.emit).
        lead = self.out.lead if maestro else 0.0  # Maestro: sent this early, each slice stamped with when it sounds.
        gen, cur = -1, None
        last = time.perf_counter()
        checked = 0.0  # time of the last mute / budget check
        hit = np.zeros(K, bool)  # budget hit lately: may grow
        behind = np.zeros(K, bool)  # backed up lately: no growth then
        if self.sinks:  # per-synth budget ceiling, kept from earlier plays
            first = self.sinks[0]
            caps_key = (K, getattr(first, "voices", None), getattr(first, "font_paths", None))
            got = _caps.get(caps_key)
            cap = np.array(got if got is not None else [BUDGET_MOST] * K, np.float64)
            pos = [(time.perf_counter(), live.position()) for live in self.sinks]
            calm = np.zeros(K, np.int64)
        warm = None  # start of the line: synths' first moments lose sound, not counted
        asked = np.zeros(K, np.float64)  # note-ons asked per synth since the last check (for Slow down)
        while not self._stop.is_set():
            time.sleep(STEP_S)
            clock = self.player._clock
            if clock is None:
                continue
            now = time.perf_counter()
            if warm is None:
                warm = now
            dt, last = min(now - last, 0.05), now
            if now - checked > 0.1:  # mutes; synth load sets the budget
                if self.sinks and checked:  # note-ons asked per second over budget, busiest synth: how fast the song
                    # fits (Slow down)
                    self.asked = float(np.max(asked / (now - checked) / np.maximum(self.budgets, 1)))
                if maestro and checked:  # Maestro's note limit, shared by ports by what each asked for (older Maestro:
                    # lowered limit only).
                    st = self.out.handle.stats() if self.out.handle else None
                    lim = st["nps_limit"] if st else 0
                    if lim:
                        tot = float(asked.sum())
                        share = asked / tot if tot else np.full(K, 1.0 / K)
                        self.budgets = np.clip((lim * MAESTRO_ROOM * share).astype(np.int64), BUDGET_LEAST,
                                               BUDGET_MAESTRO)
                    else:
                        self.budgets[:] = BUDGET_MAESTRO
                asked[:] = 0
                checked = now
                try:
                    self.muted = mute_masks(self.muted_of(), len(self.muted))
                except Exception:  # the list may change meanwhile: retry next check
                    pass
                if self.sinks:  # budget per synth: sound lost and load
                    self.load = max(live.cpu() for live in self.sinks) / 100
                    for r, live in enumerate(self.sinks):
                        t_at, p = time.perf_counter(), live.position()
                        lost = (t_at - pos[r][0]) - (p - pos[r][1]) / 8 / RATE  # seconds of sound it couldn't make
                        pos[r] = (t_at, p)
                        if lost > LOST_S and now - warm > WARM_S and (hit[r] or behind[r]):  # full of notes = the
                            # budget's doing; a device or PC hiccup teaches nothing
                            cap[r] = max(BUDGET_LEAST, min(cap[r], self.budgets[r]) * LOST_CAP)
                            self.budgets[r] = max(BUDGET_LEAST, int(self.budgets[r] * 0.5))
                            calm[r] = 0
                        else:
                            calm[r] += 1
                            if calm[r] > 10:
                                cap[r] = min(BUDGET_MOST, cap[r] * CAP_RISE)
                        cpu = live.cpu()
                        if cpu > 150 or live.queued() > 2 * BACKLOG:  # jammed: waiting notes are too late anyway
                            live.drop_waiting()
                            self.budgets[r] = max(BUDGET_LEAST, int(self.budgets[r] * 0.25))
                            self.dropped += 1
                        elif cpu > 90:
                            self.budgets[r] = max(BUDGET_LEAST, int(self.budgets[r] * 0.5))
                        elif cpu > 75:
                            self.budgets[r] = max(BUDGET_LEAST, int(self.budgets[r] * 0.75))
                        elif cpu < 40 and hit[r] and not behind[r] and calm[r] > 3:
                            self.budgets[r] = int(self.budgets[r] * GROW)
                        self.budgets[r] = max(BUDGET_LEAST, min(self.budgets[r], int(cap[r])))
                    _caps[caps_key] = cap.tolist()
                    hit[:] = False
                    behind[:] = False
            t_c, sec, tmap = clock
            s_now = sec + now - t_c + (GROUP_BUFFER if self.sinks else lead)  # the group's sound comes out later (its
            # buffer)
            T = tmap.tick(s_now)
            t_late = int(tmap.tick(s_now - LATE_S))
            hush = wall_hush = False
            with self._lock:
                if self._gen != gen:  # new place: what was sounding stops
                    hush = gen >= 0
                    gen, cur = self._gen, None
                    line.reset()
                if cur is None:
                    cur = self._next(T)
                    wall_hush = cur is not None and self._took(cur, line)
                horizon = getattr(self, "_horizon", None)
            # send outside the lock: a hung device must not block Stop
            if hush and not self._stop.is_set():
                self._jumped()
            elif wall_hush and not self._stop.is_set():
                self.silence()
            if cur is None:
                if horizon is not None and tmap.sec(horizon) < s_now - BEHIND_S and self._jump is None:
                    self._jump = int(tmap.tick(s_now + JUMP_S + self._place_s)) + 1
                continue
            step = np.maximum(1, (self.budgets * dt).astype(np.int64))  # note-ons each synth may take now
            if self.sinks:  # synth still busy: no new notes, never a wait
                for r, live in enumerate(self.sinks):
                    if live.queued() > BACKLOG:
                        step[r] = 0
                        behind[r] = True
            while cur is not None:
                ts, ms, ks, i = cur[0], cur[1], cur[2], cur[3]
                i1 = int(np.searchsorted(ts, T, "right"))
                if i1 > i:
                    h[:] = 0
                    hist(ms, ks, i, i1, ts, t_late, self.muted, self.tport, P, K, h)
                    asked += h.sum(axis=1)
                    above = np.cumsum(h[:, ::-1], axis=1)[:, ::-1]  # note-ons at or above each velocity
                    for r in range(K):
                        budget = int(step[r])
                        fits = above[r] <= budget
                        if fits[1]:
                            thr[r], room[r] = 0, 0
                        elif not fits.any():  # loudest ones don't all fit: as many as fit
                            hit[r] = True
                            thr[r], room[r] = 128, budget
                        else:
                            hit[r] = True
                            v = int(np.argmax(fits))  # lowest velocity whose note-ons all fit; the next one down takes
                            # the rest
                            thr[r], room[r] = v, budget - int(above[r, v])
                    ons = int(h.sum())
                    line.room(midi_play.ons_in(ms, i, i1))
                    while i < i1 and not self._stop.is_set():
                        stop_at, when = i1, None
                        if maestro:  # Maestro: a slice of SLICE_S at a time, stamped with its first note's time.
                            s_i = tmap.sec(int(ts[i]))
                            when = t_c + s_i - sec
                            if when > now - LATE_S:  # far behind: the rest goes at once
                                edge = tmap.tick(s_i + SLICE_S)
                                stop_at = max(i + 1, min(i1, int(np.searchsorted(ts, edge, "left"))))
                        j = emit(ms, ks, i, stop_at, ts, t_late, self.muted, self.tport, P, K, thr, room,
                                 out, lens, three, *line.arrays())
                        self._send(out, lens, when)
                        i = j
                    cur[3] = i
                    kept = np.minimum(above[:, 1], step)
                    step -= kept  # later windows share what's left of this step
                    self.sent += int(kept.sum())
                    if maestro and self.out.handle is not None:  # counted for Maestro's Overloaded check
                        self.out.handle.ons += int(kept.sum())
                    self.thinned += max(0, ons - int(kept.sum()))
                if i >= len(ts):
                    wall_hush = False
                    with self._lock:
                        self._give_back(cur)
                        cur = self._next(T) if self._gen == gen else None
                        if cur is not None:
                            wall_hush = self._took(cur, line)
                    if wall_hush and not self._stop.is_set():
                        self.silence()
                    continue
                break
        if not self.abandoned:  # not after Stop or a new play: never over its notes
            self.silence()

    def _feeder_kestrel(self):
        """Kestrel (GPU) feeder: no budget (Kestrel chooses). Stamps notes with their frame, pushes PUSH_S ahead in
        whole blocks; note lengths pair within a push."""
        from files.kestrel import RATE as K_RATE
        stamp = _loops()[5]
        kout = self.out.handle
        BLOCK = kout.k.block
        self.player.taker = self  # tempo changes come here from now on (_new_tempo) till _feeding ends
        line = midi_play.Line()  # each key's notes in Kestrel's order: offs of left-out notes go too
        counts = np.zeros(3, np.int64)
        table = (np.zeros(midi_play.COPY_TABLE, np.uint32), np.zeros(midi_play.COPY_TABLE, np.int64),
                 np.zeros(midi_play.COPY_TABLE, np.int64))  # stamp's table: exact copies on one tick, sent once
        tm_of = tm = None
        song, told = 0, None
        base = align = 0.0
        ahead = []  # pushed, maybe not played: a tempo change pushes them again (frames, msgs, tracks, copies)
        gen, cur = -1, None
        checked = 0.0
        held = None  # frames, msgs, tracks of a block not yet whole
        # a wall stepped over: its silence goes in order at its own frame, controllers after it (floor)
        wall = {"t": None, "floor": 0.0}
        silent = np.array(self._kestrel_silence(), np.uint32)

        def took(cur):
            """Take a window: a wall resets the line, else the reader's sounding notes are left out."""
            if isinstance(cur[4], tuple) and cur[4][0] == "wall":
                line.reset(cur[4][1])
                wall["t"] = cur[4][2]
            elif cur[4] is not None and not isinstance(cur[4], tuple):
                line.add(cur[4])

        def unmuted(cur):
            """Lock held. With a mute, a read-ahead part is set aside (returns None); else returns cur."""
            if cur is None or not isinstance(cur[4], tuple) or cur[4][0] != "dense" or not self.muted.any():
                return cur
            if self._gen == gen and self._unpart is None:
                p = cur[4][1]
                self._unpart = (gen, p, p.t0 + int(cur[0][cur[3]]) if cur[3] < len(cur[0]) else p.t1)
            return None
        while not self._stop.is_set():
            time.sleep(STEP_S)
            if self.player._clock is not None:  # Kestrel behind: the line waits too.
                self.player.kestrel_wait(kout)
            if getattr(self.player, "_map_wanted", None) is not None:
                held = self._new_tempo(kout, ahead, held)
            clock = self.player._clock
            if clock is None:
                continue
            now = time.perf_counter()
            if now - checked > 0.1:
                checked = now
                self._read_mutes()
                # a mute changing mid-part stops it where it is
                with self._lock:
                    cur = unmuted(cur)
            t_c, sec, tmap = clock
            s_now = sec + now - t_c
            T = tmap.tick(s_now + PUSH_S)
            edge = kout.frame_at(now + PUSH_S) // BLOCK * BLOCK
            # note-ons for sound already made would pile into one block: left out
            least = float(kout.k.stats()["rendered"] + BLOCK)
            hush = False
            with self._lock:
                if self._gen != gen:  # new place: what was sent ahead goes
                    hush = gen >= 0
                    gen, cur, held = self._gen, None, None
                    line.reset()
                    wall["t"], wall["floor"] = None, 0.0
                    ahead.clear()
                    tm_of = None
                    # song start on a block edge: same blocks each play, so Kestrel's remembered limits hold
                    raw = kout._f0 + (t_c - sec - kout._t0) * K_RATE
                    align = self.k_align = kout.align = round(raw / BLOCK) * BLOCK - raw
                if cur is None and self._unpart is None:
                    cur = unmuted(self._next(T))
                    if cur is not None:
                        took(cur)
                horizon = getattr(self, "_horizon", None)
            if hush and not self._stop.is_set():  # outside the lock: Stop never waits on it
                with kout.gate:
                    if kout.feeder is self:
                        kout.cancel()
                        self._jumped()
            if self._stop.is_set():  # take-back was slow and Stop came meanwhile: push nothing more
                break
            with self._lock:
                catches = [c for c in self._catches if c[0] == gen]
                self._catches.clear()
            if catches and not any(len(c[1]) for c in catches):  # no notes of theirs to add: nothing taken back,
                for c in catches:  # only their sounding notes (unheard) are added
                    line.add(c[4])
            elif catches:  # tracks unmuted: taken back from the line, pushed again with theirs
                if tm_of is not tmap:
                    tm_of, tm = tmap, _tm_arrays(tmap)
                base = kout._f0 + (t_c - sec - kout._t0) * K_RATE + align
                with getattr(self.player, "resting", contextlib.nullcontext)():
                    held = self._catch_in(kout, catches, line, ahead, held, tmap, tm, base, stamp, table, counts)
            if cur is None:
                self.prof[3] += 1
                if horizon is not None:
                    self.prof[4] = s_now + PUSH_S - tmap.sec(horizon)  # seconds the reading is short of the push
            if cur is None and horizon is not None and tmap.sec(horizon) < s_now - BEHIND_S and self._jump is None:
                self._jump = int(tmap.tick(s_now + JUMP_S + self._place_s)) + 1
            parts = [] if held is None else [held]
            while cur is not None:
                if wall["t"] is not None:
                    f_w = max(least, kout._f0 + (t_c - sec - kout._t0) * K_RATE + align + tmap.sec(wall["t"]) * K_RATE)
                    wall["t"], wall["floor"] = None, f_w
                    n = len(silent)
                    parts.append((np.full(n, int(f_w + 0.5), np.uint64), silent, np.zeros(n, np.uint16),
                                  np.ones(n, np.uint32)))
                ts, ms, ks, i = cur[0], cur[1], cur[2], cur[3]
                dense = cur[4][1] if isinstance(cur[4], tuple) and cur[4][0] == "dense" else None
                i1 = int(np.searchsorted(ts, T, "right") if dense is None else
                         np.searchsorted(ts, T - dense.t0, "right"))
                if i1 > i:
                    if tm_of is not tmap:  # tempo map as arrays for the compiled loop
                        tm_of, tm = tmap, _tm_arrays(tmap)
                    size = i1 - i if dense is None else midi_play.pre_room(ms, dense.cp, i, i1, line.st)
                    line.room(midi_play.ons_in(ms, i, i1) if dense is None else midi_play.pre_nodes(ms, i, i1))
                    fr = np.empty(size, np.uint64)
                    m = np.empty(size, np.uint32)
                    tr = np.empty(size, np.uint16)
                    cp = np.empty(size, np.uint32)
                    counts[:2] = 0  # counts[2] kept: the copy table's generation
                    base = kout._f0 + (t_c - sec - kout._t0) * K_RATE + align
                    # slowed down: no song number, so limits learned at speed 1 are kept
                    song = self._song(tm) if getattr(self.player, "speed", 1.0) == 1.0 else 0
                    if told != (song, round(base)):
                        told = (song, round(base))
                        kout.k.set_song(base, song)
                    t_s = time.perf_counter()
                    if dense is None:
                        n = stamp(ms, ks, i, i1, ts, self.muted, self.tport, *tm, base, float(K_RATE), least,
                                  fr, m, tr, counts, cp, *table, *line.arrays())
                    else:  # read ahead: copies already collapsed
                        n = _loops()[9](ts, ms, ks, dense.cp, dense.t0, i, i1, *tm, base, float(K_RATE),
                                        least, fr, m, tr, cp, counts, False, *line.arrays())
                    self.prof[0] += time.perf_counter() - t_s
                    if wall["floor"]:  # a wall's controllers go after its silence
                        np.maximum(fr[:n], np.uint64(int(wall["floor"] + 0.5)), out=fr[:n])
                    parts.append((fr[:n], m[:n], tr[:n], cp[:n]))
                    self.sent += int(counts[1])
                    self.thinned += int(counts[0] - counts[1])  # muted or too late, counted as in _feeder
                    cur[3] = i = i1
                if i >= len(ts):
                    with self._lock:
                        self._give_back(cur)
                        cur = unmuted(self._next(T)) if self._gen == gen and self._unpart is None else None
                        wall["floor"] = 0.0
                        if cur is not None:
                            took(cur)
                    continue
                break
            if not parts:
                continue
            fr, m, tr, cp = (np.concatenate(a) for a in zip(*parts)) if len(parts) > 1 else parts[0]
            h = len(held[0]) if held is not None and parts[0] is held else 0
            if 0 < h < len(fr) and fr[h - 1] > fr[h]:  # an unmuted track's held notes reach past the stamped ones:
                # merged in order
                fr, m, tr, cp = _merge(tuple(a[:h] for a in (fr, m, tr, cp)), tuple(a[h:] for a in (fr, m, tr, cp)))
            if cur is None and len(fr):  # the last window's last block waits too,
                last = int(fr[-1]) // BLOCK * BLOCK  # so a push isn't split in two.
                # ...but only while the reading may still add to it; once read past its end, it goes now (user
                # 2026-10-27: a rest's offs must not wait for the next note).
                read_to = None if horizon is None else (kout._f0 + (t_c - sec - kout._t0) * K_RATE + align
                                                        + tmap.sec(horizon) * K_RATE)
                if (read_to is None or read_to < last + BLOCK) and last > least + HOLD_BLOCKS * BLOCK:
                    edge = min(edge, last)
            cut = int(np.searchsorted(fr, edge))  # the block still being filled waits
            held = (fr[cut:], m[cut:], tr[cut:], cp[cut:]) if cut < len(fr) else None
            ahead[:] =[c for c in ahead if int(c[0][-1]) >= least]
            # in pieces of PIECE_BLOCKS, earliest first: a big push ranks too slowly, so its blocks came too late
            a = 0
            while a < cut and not self._stop.is_set():
                b = min(cut, int(np.searchsorted(fr, (int(fr[a]) // BLOCK + PIECE_BLOCKS) * BLOCK)))
                t_p = time.perf_counter()
                with kout.gate:
                    if kout.feeder is not self:  # Stop didn't wait and ended the notes: none after that
                        return
                    kout.k.push_copies(fr[a:b], m[a:b], tr[a:b], cp[a:b])
                ahead.append((fr[a:b], m[a:b], tr[a:b], cp[a:b]))
                self.prof[1] += time.perf_counter() - t_p
                self.prof[2] += 1
                a = b
        self._kestrel_end(kout)

    def _kestrel_end(self, kout):
        """Ends this play's notes in Kestrel, once: by the feeder, or by Stop when the feeder is late (a dense part;
        its notes rang on till the next Play)."""
        with kout.gate:
            if kout.feeder is not self:
                return
            kout.feeder = None
            kout.cancel()
            kout.k.set_song(0.0, 0)  # own shapes alone next: no song place
            self.silence()

    def _feeding(self, feeder):
        """Runs a feeder thread; an error stops playing and is logged."""
        try:
            feeder()
        except Exception as e:
            self.error = e
            from files.errors import write_log
            import sys
            write_log(*sys.exc_info(), "(playing a loaded MIDI)")
        finally:
            if hasattr(self.player, "taker_gone"):  # (not a test's stand-in)
                self.player.taker_gone(self)

    def _song(self, tm):
        """Kestrel song number: hash of this MIDI (a counter, not id(): addresses get reused), tempo, mutes, notes and
        shapes."""
        global _SONGS
        no = getattr(self.lm, "_kb_no", None)
        if no is None:
            _SONGS += 1
            no = self.lm._kb_no = _SONGS
        from files.play_dense import key_of
        # same-tempo changes skipped: the clock origin varies per play and would reset limits
        ticks, spt = tm[0], tm[2]
        if len(spt) > 1:
            keep = np.ones(len(spt), bool)
            keep[1:] = spt[1:] != spt[:-1]
            ticks, spt = ticks[keep], spt[keep]
        return hash((no, len(ticks), float(ticks.sum()), float(spt.sum()), self.muted.tobytes(), key_of(self.lm),
                     getattr(self.player, "notes_ver", 0), self.shown.key())) | 1

    def _catch_in(self, kout, catches, line, ahead, held, tmap, tm, base, stamp, table, counts):
        """Kestrel: unmuted tracks taken back and pushed again; late note-ons left out with their offs. Shared keys may
        end a note early or late, but every note sent gets an off. Returns the new held notes."""
        from files.kestrel import RATE as K_RATE
        BLOCK = kout.k.block
        rendered = kout.k.stats()["rendered"]
        t_c = min(int(c[1][0]) if len(c[1]) else 1 << 62 for c in catches)
        f_c = base + tmap.sec(t_c) * K_RATE if t_c < 1 << 62 else 0.0
        at = kout.k.cut(max(int(f_c) // BLOCK, rendered // BLOCK + 2) * BLOCK)
        back = []  # frame order: pushed, then the block not yet pushed
        if at is None:  # nothing taken back: theirs come after everything pushed
            least = float((max((int(c[0][-1]) for c in ahead if len(c[0])), default=rendered) // BLOCK + 1) * BLOCK)
        else:
            if hasattr(kout, "retime"):  # shapes' notes went with the cut: retime them
                kout.retime(at, lambda f: f)
            for c in ahead:
                k = int(np.searchsorted(c[0], at))
                if k < len(c[0]):
                    back.append(tuple(a[k:] for a in c))
            ahead.clear()
            least = float(max(at, rendered + BLOCK))
        if held is not None:
            back.append(held)
        mine = []
        for _, ts, ms, ks, skip in catches:
            line.add(skip)  # their notes sounding at t_c are left out, offs too
            n = len(ts)
            if not n:
                continue
            line.room(midi_play.ons_in(ms, 0, n))
            fr, m, tr, cp = (np.empty(n, np.uint64), np.empty(n, np.uint32), np.empty(n, np.uint16),
                             np.empty(n, np.uint32))
            counts[:2] = 0
            n = stamp(ms, ks, 0, n, ts, self.muted, self.tport, *tm, base, float(K_RATE), least, fr, m, tr, counts,
                      cp, *table, *line.arrays())
            self.sent += int(counts[1])
            if n:
                mine.append((fr[:n], m[:n], tr[:n], cp[:n]))
        back = tuple(np.concatenate(a) for a in zip(*back)) if back else None
        if not mine:
            return back
        mine = tuple(np.concatenate(a) for a in zip(*mine))
        if len(catches) > 1:  # two switches before the feeder looked: sort by frame
            o = np.argsort(mine[0], kind="stable")
            mine = tuple(a[o] for a in mine)
        return mine if back is None else _merge(back, mine)

    def _new_tempo(self, kout, ahead, held):
        """Kestrel: takes up the tempo map asked for (Player._map_wanted): all notes sent ahead, own ones too, and the
        line change over together. Returns the held notes."""
        from files.kestrel import RATE as K_RATE
        pl = self.player
        clock, new = pl._clock, pl._map_wanted
        if clock is None or new is None:
            return held
        differs = any(not np.array_equal(a, b) for a, b in zip(_tm_arrays(clock[2]), _tm_arrays(new)))
        with pl.resting() if differs else contextlib.nullcontext():
            with pl._clock_lock:
                clock, new, play = pl._clock, pl._map_wanted, pl._gen
                pl._map_wanted = None
            if clock is None or new is None:  # a new play began
                return held
            t, sec, old = clock
            now = time.perf_counter()
            line = (now, new.sec(old.tick(sec + now - t)), new)
            if differs:
                base = kout._f0 + (t - sec - kout._t0) * K_RATE + kout.align
                held, start = self._retime(kout, ahead, held, _tm_arrays(old), base, _tm_arrays(new))
                if start is not None:
                    line = (kout._t0 + (start - kout.align - kout._f0) / K_RATE, 0.0, new)
            with pl._clock_lock:
                if pl._gen == play:
                    pl._clock, pl.map = line, new
        return held

    @staticmethod
    def _retime(kout, ahead, held, tm, base, new):
        """Re-times the sound pushed ahead when the tempo changes (Kestrel); returns (held, song start frame; None = no
        answer, nothing moved). The new tempo starts exactly where the old sound ends (frame `at`), not by the clock: a
        clock start made every note in that gap play at once."""
        from files.kestrel import RATE as K_RATE
        BLOCK = kout.k.block
        at = kout.k.cut((kout.k.stats()["rendered"] // BLOCK + 2) * BLOCK)
        if at is None:
            return held, None

        def tick_of(f):  # old tempo: frame -> tick
            ticks, secs, spt = tm
            s = (np.asarray(f, np.float64) - base) / K_RATE
            i = np.maximum(np.searchsorted(secs, s, "right") - 1, 0)
            return ticks[i] + (s - secs[i]) / spt[i]

        def sec_new(t):  # new tempo: tick -> song second
            ticks, secs, spt = new
            j = np.maximum(np.searchsorted(ticks, t, "right") - 1, 0)
            return secs[j] + (t - ticks[j]) * spt[j]
        anchor = at - float(sec_new(tick_of([at]))[0]) * K_RATE
        # own shapes' notes sent ahead: same re-timing (they lie as these: KestrelOut.align)
        if hasattr(kout, "retime"):
            kout.retime(at, lambda f: float(sec_new(tick_of([f]))[0]) * K_RATE + anchor)
        got = []
        for c in ahead + ([held] if held is not None else []):
            k = int(np.searchsorted(c[0], at))
            if k < len(c[0]):
                got.append(tuple(a[k:] for a in c))
        ahead.clear()
        if not got:
            return None, anchor
        fr, m, tr, cp = (np.concatenate(a) for a in zip(*got))
        fr = np.maximum(np.round(anchor + sec_new(tick_of(fr)) * K_RATE), at).astype(np.uint64)
        o = np.argsort(fr, kind="stable")  # held block came last: sort again
        return (fr[o], m[o], tr[o], cp[o]), anchor

    def _read_mutes(self):
        try:
            self.muted = mute_masks(self.muted_of(), len(self.muted))
        except Exception:  # list changed meanwhile: retry next time
            pass

    def _took(self, cur, line):
        """Feeds one window's skipped notes to the line; True = silence everything (a wall stepped over). The caller
        silences only after letting go of the lock: a device hanging in that send would hold Stop on it for good (audit
        2026-12-06)."""
        if cur[4] is None or isinstance(cur[4], tuple) and cur[4][0] == "dense":  # dense part read ahead: its skips
            # come at its end
            return False
        if isinstance(cur[4], tuple):
            line.reset(cur[4][1])
            return True
        line.add(cur[4])
        return False

    # --- start / stop -------------------------------------------------------------------------------------------

    def start(self, t0):
        """Starts the reader and feeder threads from tick t0."""
        self.stop()
        self._stop.clear()
        self.ready.clear()
        self._horizon = None
        self._unpart = None
        self._catches = []
        self._read_mutes()  # before the reader picks parts read ahead: they hold every track
        if self.kind == "kestrel":
            self.out.handle.feeder = self
        self.silence(reset=True)
        feeder = self._feeder_kestrel if self.kind == "kestrel" else self._feeder
        self.threads = [threading.Thread(target=self._reader, args=(int(t0),), daemon=True),
                        threading.Thread(target=self._feeding, args=(feeder,), daemon=True)]
        for th in self.threads:
            th.start()

    def stop(self):
        """Signals the threads to stop; waits at most STOP_WAIT_S, never holds the window. One object per play: a late
        thread would see a cleared stop flag. stuck = a device thread still inside a send."""
        self._stop.set()
        end = time.monotonic() + STOP_WAIT_S
        for th in self.threads:
            th.join(max(0.0, end - time.monotonic()))
        alive = any(th.is_alive() for th in self.threads)
        self.abandoned = alive  # abandoned: a late thread never touches the device
        self.stuck = self.sending and self.kind in ("device", "kdmapi") and alive
        if self.kind == "kestrel" and self.out.handle is not None:
            self._kestrel_end(self.out.handle)
        self.threads = []
        with self._lock:
            self._queue.clear()
