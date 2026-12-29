"""Kestrel (GPU) and a loaded MIDI's densest parts (user 2026-10-27: live as close to their 2B-voice render as can
be). Where the file's bytes come faster than the live reader keeps up (DENSE_MBS a song second or less, by this PC's
measured speed: limit_for; worked out from every
track's checkpoints: one song's run-up + wall, 4.6 GB in 1.2 s; there the reader fell 2.8 s
behind and 142 M notes came too late), the part is read ONCE ahead, in the background, its exact copies collapsed as
midi_play.stamp does live (that wall: 1.2 billion events -> 10.6 M, ~14 s on 4 threads), and the
Kestrel feeder plays it from that (midi_play.stamp_pre; play_loaded's reader steps over it). Kept with the loaded MIDI
(lm.dense) while its hidden notes, removed tracks and track channels stay as they were. Muted tracks: that play reads
the parts live as before (the read-ahead holds every track)."""

import json
import os
import threading
import time

import numpy as np

from files import midi_play, speed

DENSE_MBS = 100  # MB of file per song second above which a part is read ahead (2026-10-28: was 200; the live feeder
# fell behind from ~100), on a PC quick enough for it (limit_for)
LIMITS = (DENSE_MBS, 50, 25)  # the limits a PC may get; whole steps, so the same PC plans the same parts each time
LIVE_SHARE = 0.45  # share of the measured speed a limit may ask for: the synth and the drawing need the rest (live fell
# behind from ~100 on a PC timed at 330-430)
TIMED_MB = 16  # MB read at each place timed
TIMED_PLACES = 3
TRIES = 3  # a timing giving less than the usual limit is taken again (the PC may be busy just then) ...
TRY_AGAIN_S = 2.0  # ... this much later (s)
PART_MB = 600  # MB of file a part holds at most; cut there
DENSE_SHARE = 0.25  # share of free memory at start the read-ahead may keep (user 2026-10-28: capped; densest parts
# first, the rest read live)
JOIN_BEATS = 1.0  # dense stretches this close (beats) join into one part
EARLY_BEATS = 0.25  # each part starts this many beats before its first dense stretch
PART_MOST = 1 << 26  # events a part keeps after collapsing (~1.2 GB at most); more = read live
GROUP_TRACKS = 64  # one tick holding more than a window: its tracks read this many at a time
SLICE = 1 << 22  # events collapsed at a time
HOLDS = (64, 66, 72)  # controllers that change what a note's end does: sustain, sostenuto, release time (+ 120-127)
PART_TICKS = 1 << 30  # ticks a part spans at most (its times are 32-bit from its start)
PLAN_BUCKETS = 1 << 22  # 1/16 beats above which plan works by runs (_runs_plan): one entry per 1/16 beat would use too
# much memory.
EXACT_RUN = 1 << 16  # a run of at most this many 1/16 beats is added up one at a time, as plan does
SAVED_VER = 3  # saved read-ahead format: a new number when parts are read or collapsed differently
SAVED_END = ".dense.npz"  # file kept beside the saved index (<index name>.dense.npz)
DECLINED_END = ".dense.no"  # marker beside the saved index: the user said No to keeping it
PART_ARRAYS = ("ts", "ms", "tr", "cp", "s0_q", "s0_n")  # each part's arrays, saved as <name><part number>
EVENT_BYTES = 9  # bytes per event in memory: ts + ms + tr, plus cp's 2 or 4
BYTE_ROWS = ("ms", "cp")  # saved as byte rows; older kept files open as they are


def stretches(lm, tmap):
    """Ticks (t0, t1) of the parts to read ahead, as plan() gives them."""
    return plan(lm, tmap)[0]


def plan(lm, tmap, mbs=None):
    """lm, tmap -> ([(t0, t1)] ticks of the parts to read ahead, [MB of file a song second each]); mbs: from how many MB
    a second (None = DENSE_MBS)"""
    mbs = DENSE_MBS if mbs is None else mbs
    G = max(1, lm.ppq // 16)
    nb = lm.last_tick // G + 2
    pos, add = [], []
    for n, tr in enumerate(lm.tracks):
        if n in lm.gone or not len(tr.cp_tick):
            continue
        ticks = np.append(tr.cp_tick, tr.last_tick + 1).astype(np.int64)
        offs = np.append(tr.cp_off, tr.limit).astype(np.float64)
        a = ticks[:-1] // G
        b = np.maximum(ticks[1:] // G, a + 1)
        per = (offs[1:] - offs[:-1]) / (b - a)
        pos += [np.minimum(a, nb), np.minimum(b, nb)]
        add += [per, -per]
    if nb > PLAN_BUCKETS:
        return _runs_plan(lm, tmap, G, nb, pos, add, mbs)
    dens = np.zeros(nb + 1, np.float64)
    for p, v in zip(pos, add):
        np.add.at(dens, p, v)
    per_g = np.cumsum(dens)[:nb]
    edges = np.array([tmap.sec(int(k) * G) for k in range(nb + 1)])
    over = np.flatnonzero(per_g / np.maximum(np.diff(edges), 1e-9) > mbs * 1e6)
    out = []
    for k in over.tolist():
        t0, t1 = k * G, (k + 1) * G
        if out and t0 - out[-1][1] <= JOIN_BEATS * lm.ppq:
            out[-1][1] = t1
        else:
            out.append([t0, t1])
    early = int(EARLY_BEATS * lm.ppq)
    parts, rates = [], []
    for a, b in out:
        a = max(0, a - early)
        k0, k1 = a // G, max(a // G + 1, b // G)
        cum = np.cumsum(per_g[k0:k1])
        start, used = a, 0.0
        for j in range(k1 - k0):
            if (cum[j] - used > PART_MB * 1e6 or (k0 + j + 1) * G - start > PART_TICKS) and (k0 + j) * G > start:
                cut = (k0 + j) * G
                parts.append((start, cut))
                start, used = cut, cum[j - 1] if j else 0.0
        parts.append((start, b))
    for a, b in parts:
        k0, k1 = a // G, max(a // G + 1, b // G)
        rates.append(float(per_g[k0:k1].sum()) / 1e6 / max(1e-9, float(edges[k1] - edges[k0])))
    return parts, rates


def _runs_plan(lm, tmap, G, nb, pos, add, mbs):
    """plan() for songs of very many 1/16 beats: same parts, worked out by runs where nothing changes"""
    tc = np.asarray(tmap.ticks, np.int64) // G
    u = np.unique(np.concatenate(pos + [np.array([0, nb], np.int64), np.clip(tc, 0, nb), np.clip(tc + 1, 0, nb)]))
    at = np.zeros(len(u), np.float64)
    for p, v in zip(pos, add):
        np.add.at(at, np.searchsorted(u, p), v)
    val = np.cumsum(at)[:-1]  # run r spans 1/16 beats u[r] .. u[r + 1] - 1
    lo, hi = u[:-1], u[1:]
    dur = np.array([tmap.sec((int(k) + 1) * G) - tmap.sec(int(k) * G) for k in lo.tolist()])
    over = val / np.maximum(dur, 1e-9) > mbs * 1e6
    out = []
    for r in np.flatnonzero(over).tolist():
        t0, t1 = int(lo[r]) * G, int(hi[r]) * G
        if out and t0 - out[-1][1] <= JOIN_BEATS * lm.ppq:
            out[-1][1] = t1
        else:
            out.append([t0, t1])
    early = int(EARLY_BEATS * lm.ppq)
    most = PART_MB * 1e6

    def runs_in(k0, k1):
        """Pieces (first, end, value) of the runs inside 1/16 beats k0 .. k1 - 1."""
        r = int(np.searchsorted(u, k0, "right")) - 1
        while r < len(lo) and lo[r] < k1:
            yield max(k0, int(lo[r])), min(k1, int(hi[r])), float(val[r])
            r += 1
    parts, rates = [], []
    for a, b in out:
        a = max(0, a - early)
        k0, k1 = a // G, max(a // G + 1, b // G)
        start, used, cum = a, 0.0, 0.0  # cum: bytes before the run piece being looked at, from k0
        for s, e, v in runs_in(k0, k1):
            if e - s <= EXACT_RUN:  # short runs: one 1/16 beat at a time, as plan does (same cuts)
                c = np.cumsum(np.concatenate([[cum], np.full(e - s, v)]))[1:]
                ks = np.arange(s, e, dtype=np.int64)
                while True:
                    cut = np.flatnonzero(((c - used > most) | ((ks + 1) * G - start > PART_TICKS)) & (ks * G > start))
                    if not len(cut):
                        break
                    j = int(cut[0])
                    parts.append((start, int(ks[j]) * G))
                    start, used = int(ks[j]) * G, (c[j - 1] if j else cum)
                cum = float(c[-1])
                continue
            while True:
                jt = (start + PART_TICKS) // G  # first 1/16 beat ending past PART_TICKS from start
                jb = s + int((most + used - cum) // v) if v > 0 else e  # first 1/16 beat taking the bytes past PART_MB
                j = max(min(jt, jb), start // G + 1, s)
                if j >= e:
                    break
                parts.append((start, j * G))
                used = cum + (j - s) * v
                start = j * G
            cum += (e - s) * v
        parts.append((start, b))
    for a, b in parts:
        k0, k1 = a // G, max(a // G + 1, b // G)
        got = sum((e - s) * v for s, e, v in runs_in(k0, k1))
        rates.append(got / 1e6 / max(1e-9, float(tmap.sec(k1 * G) - tmap.sec(k0 * G))))
    return parts, rates


def key_of(lm):
    """lm -> what a read-ahead depends on besides the file."""
    return (lm.hide_ver, lm.gone, None if lm.rechannel is None else tuple(lm.rechannel),
            None if lm.port_moved is None else tuple(lm.port_moved))


class Part:
    """One part read ahead, ticks t0..t1: its events (ts from t0, ms, tr, cp copy counts), all note-offs kept, and the
    notes sounding at t0 (s0_q, s0_n)."""

    def __init__(self, t0, t1, ts, ms, tr, cp, s0=None, s0_q=None, s0_n=None):
        self.t0, self.t1 = t0, t1
        self.ts, self.ms, self.tr, self.cp = ts, ms, tr, cp
        self.s0_q = np.flatnonzero(s0) if s0 is not None else s0_q
        self.s0_n = s0[self.s0_q] if s0 is not None else s0_n

    def unheard(self, tick):
        """Notes sounding at tick: the file's from before t0 and the part's own; their offs are left out when play
        starts there (else the earlier notes' offs end other notes early)."""
        from files.play_loaded import SKIP
        skip = np.zeros(SKIP, np.int64)
        skip[self.s0_q] = self.s0_n
        line = midi_play.Line(midi_play.OPEN + 1)  # dry run: every note left out
        line.add(skip)
        i = int(np.searchsorted(self.ts, tick - self.t0, "left"))
        if i:
            _stamp_pre()(self.ts, self.ms, self.tr, self.cp, self.t0, 0, i, np.zeros(1, np.int64),
                         np.zeros(1, np.float64), np.zeros(1, np.float64), 0.0, 0.0, 0.0, np.zeros(0, np.uint64),
                         np.zeros(0, np.uint32), np.zeros(0, np.uint16), np.zeros(0, np.uint32),
                         np.zeros(3, np.int64), True, *line.arrays())
        return line.left_out()


def narrow_tr(tr):
    """A part's voice groups (channel + port % 16 < 256) as 1 byte each."""
    return tr.astype(np.uint8)


def narrow_cp(cp):
    """A part's copy counts as 2 bytes when all fit, else 4: nothing split, so the same events reach stamp_pre."""
    return cp.astype(np.uint16) if not len(cp) or int(cp.max()) <= 0xFFFF else cp.astype(np.uint32)


def _stamp_pre():
    fast = speed.loops()
    return fast.play_stamp_pre if fast is not None else midi_play.stamp_pre


def _condense():
    fast = speed.loops()
    return fast.play_condense if fast is not None else midi_play.condense


def copies(lm, tport, todo):
    """Per track, the track whose reading stands for it while the parts todo are read (itself, or an exact copy on the
    same port + channel before it); None = no copies. A copy with controllers inside a part is read itself (which track's
    comes last on a tick matters), and one with stray note-offs (they may end another track's note)."""
    from notes.loaded import twins
    ids = twins(lm)
    if ids is None or not todo or lm.cc_over or speed.loops() is not None and speed.compiled("play_condense_times") is None:
        return None  # (a library older than that loop, or controllers' places not kept: every copy read)
    a, b = np.array(todo, np.int64).T
    of, first = np.arange(len(lm.tracks)), {}
    for n, t in enumerate(lm.tracks):
        if n in lm.gone or lm.h_at[n] != lm.h_at[n + 1] or t.orphan:
            continue
        if len(t.c_tick) and (np.searchsorted(t.c_tick, a) < np.searchsorted(t.c_tick, b)).any():
            continue
        of[n] = first.setdefault((ids[n], int(tport[n]), -1 if lm.rechannel is None else int(lm.rechannel[n])), n)
    return of if (of != np.arange(len(of))).any() else None


class Copies:
    """copies()' answer (of) as the reader needs it."""

    def __init__(self, lm, tport, of):
        n = len(of)
        self.of, self.n = of, n
        self.left = np.flatnonzero(of != np.arange(n))  # not read
        self.times = np.bincount(of, minlength=n).astype(np.int64)  # how often each track's notes count
        self.times[self.left] = 0
        # rows with a track number past n count once (in_place)
        self.many = np.concatenate([self.times, np.ones(n, np.int64)])
        self.tport = np.concatenate([tport, tport])
        o = np.argsort(of, kind="stable")  # each read track's copies, itself first
        self.each, self.at = o, np.searchsorted(of[o], np.arange(n + 1))
        keys = [np.zeros(0, np.int64)]
        for k, t in enumerate(lm.tracks):
            if k in lm.gone or not len(t.c_tick):
                continue
            code = np.asarray(t.c_code, np.int64)
            cc = code >> 8 & 127
            on = ((code & 0xF0) == 0xB0) & (np.isin(cc, HOLDS) | (cc >= 120))
            ch = code[on] & 15
            if lm.rechannel is not None and lm.rechannel[k] >= 0:
                ch = np.full(len(ch), int(lm.rechannel[k]))
            keys.append(np.stack([t.c_tick[on], int(tport[k]) % 16 * 16 + ch]))
        got = np.unique(np.concatenate([k for k in keys if k.ndim == 2], 1), axis=1) if len(keys) > 1 else None
        self.c_tick, self.c_ch = (got[0], got[1]) if got is not None else (keys[0], keys[0])

    def parts(self, ts, ms, ks):
        """in_place()'s events, whole ticks at a time: about SLICE at most, copies counted."""
        if not len(ts):
            return
        a, b = np.searchsorted(self.c_tick, [ts[0], ts[-1] + 1])
        if a == b:
            yield ts, ms, ks
            return
        w = np.cumsum(self.times[ks])
        at = np.searchsorted(w, np.arange(SLICE, int(w[-1]), SLICE))
        cuts = np.unique(np.concatenate([[0], np.searchsorted(ts, ts[at], "left"), [len(ts)]]))
        for x, y in zip(cuts[:-1].tolist(), cuts[1:].tolist()):
            yield self.in_place(ts[x:y], ms[x:y], ks[x:y])

    def in_place(self, ts, ms, ks):
        """A window's events (by tick, then track) with the copies' note-offs put back in their own tracks' places on
        every tick with a pedal (HOLDS) on their channel: one pressed between two copies holds only the later one's."""
        a, b = np.searchsorted(self.c_tick, [ts[0], ts[-1] + 1])
        at = np.unique(self.c_tick[a:b])
        lo, hi = np.searchsorted(ts, at, "left"), np.searchsorted(ts, at, "right")
        size = hi - lo
        rows = np.repeat(lo - np.cumsum(size) + size, size) + np.arange(int(size.sum()))  # every event on those ticks
        m = ms[rows]
        hi4 = m & 0xF0
        rows = rows[((hi4 == 0x80) | (hi4 == 0x90) & ((m >> 16 & 127) == 0)) & (self.times[ks[rows]] > 1)]
        if len(rows):
            ch = self.tport[ks[rows]] % 16 * 16 + (ms[rows] & 15)
            # (tick's place in at) x 256 + port and channel: small numbers however far the tick
            have = np.searchsorted(at, self.c_tick[a:b]) * 256 + self.c_ch[a:b]
            rows = rows[np.isin(np.searchsorted(at, ts[rows]) * 256 + ch, have)]
        if not len(rows):
            return ts, ms, ks
        k = ks[rows]
        many = self.times[k]
        first = np.cumsum(many) - many
        src = np.repeat(rows, many)
        own = self.each[np.repeat(self.at[k] - first, many) + np.arange(len(src))]  # the copy each one belongs to
        keep = np.ones(len(ts), bool)
        keep[rows] = False
        rest = np.flatnonzero(keep)
        # only the ticks touched are sorted again; a track's own events keep their order
        t0 = np.unique(ts[rows])
        busy = np.zeros(len(ts), bool)
        for x, y in zip(np.searchsorted(ts, t0, "left").tolist(), np.searchsorted(ts, t0, "right").tolist()):
            busy[x:y] = True
        near = rest[busy[rest]]
        idx = np.concatenate([near, src])
        trk = np.concatenate([ks[near].astype(np.int64), own])
        o = np.lexsort((idx, trk, ts[idx]))
        put_t, put_m = ts[idx][o], ms[idx][o]
        put_k = np.concatenate([ks[near].astype(np.int64), own + self.n])[o]
        far = rest[~busy[rest]]
        where = np.searchsorted(ts[far], put_t, "left")  # (no far event shares a tick with these)
        p = where + np.arange(len(put_t))
        spot = np.ones(len(far) + len(put_t), bool)
        spot[p] = False
        made = []
        for x, y in ((ts, put_t), (ms, put_m), (ks, put_k)):
            z = np.empty(len(spot), x.dtype)
            z[p], z[spot] = y, x[far]
            made.append(z)
        return tuple(made)


_fastest = [0.0]  # MB a second, this run's best timing: one taken while the PC was busy (playing) reads too low
_sure = [False]  # whether all TRIES were taken this run: later MIDIs are timed once


def limit_for(mb_s):
    """MB a song second this PC plays live at most: the highest of LIMITS its measured speed allows."""
    return next((m for m in LIMITS if m <= mb_s * LIVE_SHARE), LIMITS[-1])


def live_speed(rd, tmap, places):
    """MB a second the live way gets through at places [(tick, MB a song second there)], rd a LoadedPlayer ready to read:
    the slower of its two threads (reading + sorting, stamping), at the best place; None = nothing timed."""
    from files.kestrel import RATE
    from files.play_loaded import WINDOW_MOST, _loops, _tm_arrays
    best = None
    for tick, rate in places:
        rd._place(tick)
        w1 = max(tick + 1, int(tmap.tick(tmap.sec(tick) + TIMED_MB / rate)))
        was = rd.pos.copy()
        began = time.perf_counter()
        got = rd._read_side(np.flatnonzero(~rd.done & (rd.nxt < rd.shown.file_start(w1))), w1, WINDOW_MOST)
        if got is None:  # one tick holding more than a window
            continue
        ts, ms, ks, arrays = rd._sorted(got, tick, w1)
        read_s = time.perf_counter() - began
        rd._pool[:] = [arrays]
        n, mb = len(ts), float((rd.pos - was).sum()) / 1e6
        if mb < 1:
            continue
        line = midi_play.Line()
        line.room(n)
        out = np.empty(n, np.uint64), np.empty(n, np.uint32), np.empty(n, np.uint16)
        table = (np.zeros(midi_play.COPY_TABLE, np.uint32), np.zeros(midi_play.COPY_TABLE, np.int64),
                 np.zeros(midi_play.COPY_TABLE, np.int64))
        began = time.perf_counter()
        _loops()[5](ms, ks, 0, n, ts, rd.muted, rd.tport, *_tm_arrays(tmap), 0.0, float(RATE), 0.0, *out,
                    np.zeros(3, np.int64), np.empty(n, np.uint32), *table, *line.arrays())
        got_mbs = mb / max(read_s, time.perf_counter() - began, 1e-9)
        best = got_mbs if best is None else max(best, got_mbs)
    return best


class Dense:
    """A loaded MIDI's read-ahead, on its own thread; `parts` grows in song order, whole parts only."""

    def __init__(self, lm, tmap):
        self.lm, self.key, self.tmap = lm, key_of(lm), tmap
        self.todo, self.rates = [], []  # plan()'s, once the thread has timed this PC
        self.mbs = DENSE_MBS
        self.parts = []
        self.failed = 0  # parts left to read live: too many events, a failed read, or over the memory cap
        self.capped = 0  # of those, the ones over the memory cap
        self.error = None
        self.unsaved = False  # all read, not yet kept on disk; the user is asked first
        self.took = 0.0
        self.stale = False  # read here, not kept: a kept file beside the index is out of date
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="kestrel-dense")
        self.thread.start()

    def done(self):
        return not self.thread.is_alive()

    def stop(self):
        self._stop.set()

    def part_at(self, tick):
        """Part read ahead holding tick, else None."""
        for p in tuple(self.parts):
            if p.t0 <= tick < p.t1:
                return p
        return None

    def start_in(self, t0, t1):
        """Start of the first part read ahead between t0 and t1 (a reading window stops there), else None."""
        for p in tuple(self.parts):
            if t0 < p.t0 < t1:
                return p.t0
        return None

    def _run(self):
        from concurrent.futures import ThreadPoolExecutor
        from files.play_loaded import WINDOW_MOST, LoadedPlayer, _Scratch, helper_count
        lm = self.lm
        began = time.perf_counter()
        try:
            saved = _load(lm, lambda mbs: plan(lm, self.tmap, mbs)[0])
        except Exception:  # (unreadable plan: said below, once)
            saved = None

        def kept():
            self.parts, self.failed, self.mbs, _, self.todo = saved
        if saved is not None and saved[3]:  # kept from an earlier session, beside the saved index, made for this PC
            return kept()  # (a lower limit too, however quick the PC is now: it only holds more than needed)
        rd = LoadedPlayer(lm, None, None, None, "kestrel")
        path = lm.path if lm.mode != "memory" else None
        try:
            rd._sc = _Scratch(path)
            rd._file = rd._sc.file
            rd._helpers = [_Scratch(path) for _ in range(helper_count())]
            rd._pool_x = ThreadPoolExecutor(max(1, len(rd._helpers)), thread_name_prefix="kestrel-dense")
            rd._table()
            mbs = self._timed_limit(rd)
            if self._stop.is_set():
                return
            if saved is not None and saved[2] == mbs:  # kept by a version that didn't time the PC: right for it
                return kept()
            self.mbs = mbs
            saved, self.stale = None, True  # a kept file beside it can't be used: may_keep offers it again
            self.todo, self.rates = plan(lm, self.tmap, self.mbs)
            of = copies(lm, rd.tport, self.todo)
            if of is not None:
                rd.copies = Copies(lm, rd.tport, of)
                rd._table(frozenset(rd.copies.left.tolist()))
            from files.system import free_memory
            free = free_memory()
            cap = DENSE_SHARE * free if free else float("inf")  # free memory unknown: no cap
            used = 0
            # densest first, so the memory cap leaves the lighter parts live
            for k in sorted(range(len(self.todo)), key=lambda k: -self.rates[k]):
                t0, t1 = self.todo[k]
                if self._stop.is_set():
                    return
                if used >= cap:
                    self.failed += 1
                    self.capped += 1
                    continue
                part = self._part(rd, t0, t1, WINDOW_MOST)
                if part is None:
                    self.failed += 1
                else:
                    used += sum(a.nbytes for a in (part.ts, part.ms, part.tr, part.cp))
                    # song order; a whole new list, so the reader never sees a half-made one
                    self.parts = sorted(self.parts + [part], key=lambda p: p.t0)
            # kept on disk only if the user says so (App.ask_keep_ahead; user 2026-10-28: it wrote 3 GB unasked)
            self.took = time.perf_counter() - began
            self.unsaved = not self._stop.is_set()  # (App.watch_ahead asks may_keep, once this thread has ended)
        except Exception as e:  # file gone or changed: the parts not done are read live
            self.error = e
            from files.errors import write_log
            import sys
            write_log(*sys.exc_info(), "(Kestrel: reading a dense part ahead)")
        finally:
            if rd._pool_x is not None:
                rd._pool_x.shutdown(wait=True)
            for sc in [rd._sc] + rd._helpers:
                sc.close()

    def _timed_limit(self, rd):
        """The limit for this PC, timed at the parts nearest the usual one: as dense as what the live way must manage."""
        light, rates = plan(self.lm, self.tmap, LIMITS[-1])  # every part any PC would read ahead
        if not light or speed.loops() is None:  # (plain Python would time for minutes)
            return DENSE_MBS
        near = sorted(range(len(light)), key=lambda k: abs(rates[k] - DENSE_MBS))[:TIMED_PLACES]
        places = [(sum(light[k]) // 2, max(rates[k], 1.0)) for k in near]
        for n in range(TRIES):
            timed = live_speed(rd, self.tmap, places)
            if timed is None:
                return DENSE_MBS
            _fastest[0] = max(_fastest[0], timed)
            if limit_for(_fastest[0]) == LIMITS[0] or _sure[0] or n < TRIES - 1 and self._stop.wait(TRY_AGAIN_S):
                break
        else:
            _sure[0] = True
        return limit_for(_fastest[0])

    def _part(self, rd, t0, t1, most):
        """One part read and collapsed; None if stopped or too much kept."""
        from files.play_loaded import SKIP
        condense, tport, extra, same = _condense(), rd.tport, (), rd.copies
        if same is not None:
            fast = speed.loops()
            condense = fast.play_condense_times if fast is not None else midi_play.condense_times
            tport, extra = same.tport, (same.many,)
        s0, _ = rd._place(t0)  # notes sounding at t0 (for a play starting inside the part)
        last_on = np.full(SKIP, -1, np.int64)
        counts = np.array([0, 0, 0, -1], np.int64)
        tab = (np.zeros(midi_play.COPY_TABLE, np.uint32), np.zeros(midi_play.COPY_TABLE, np.int64),
               np.zeros(midi_play.COPY_TABLE, np.int64))
        cap = 1 << 22
        out = (np.empty(cap, np.int64), np.empty(cap, np.uint32), np.empty(cap, np.uint16), np.empty(cap, np.uint32))
        n = 0
        span = max(1, rd.lm.ppq // 8)
        w0 = t0

        def room(n, more):
            nonlocal out, cap
            if n + more <= cap:
                return True
            if n + more > PART_MOST:
                return False
            cap = max(n + more, 2 * cap)
            out = tuple(np.concatenate([a[:n], np.empty(cap - n, a.dtype)]) for a in out)
            return True

        def take(ts, ms, ks):
            """Collapse events into out, a slice at a time (a read can be far bigger than what it keeps)."""
            nonlocal n
            # shortcut: a tick over a window (its tracks read in groups) has its copies sorted within a group only
            for ts, ms, ks in ((ts, ms, ks),) if same is None else same.parts(ts, ms, ks):
                for s in range(0, len(ts), SLICE):
                    z = min(SLICE, len(ts) - s)
                    if not room(n, z):
                        return False
                    n = condense(ts[s:s + z], ms[s:s + z], ks[s:s + z], tport, *extra, n, *out, *tab, counts, last_on)
            return True
        while w0 < t1:
            if self._stop.is_set():
                return None
            w1 = min(w0 + span, t1)
            todo = np.flatnonzero(~rd.done & (rd.nxt < w1))
            kept = [a.copy() for a in (rd.pos, rd.tick, rd.run, rd.nxt, rd.want, rd.done, rd.sk_i)]
            got = rd._read_side(todo, w1, most)
            if got is None:
                rd.pos, rd.tick, rd.run, rd.nxt, rd.want, rd.done, rd.sk_i = kept
                if w1 - w0 > 1:
                    span = max(1, (w1 - w0) // 4)
                    continue
                # one tick bigger than a window: its tracks a group at a time, all into the same table (counts[3] keeps
                # the tick)
                for lo in range(0, len(todo), GROUP_TRACKS):
                    if self._stop.is_set():
                        return None
                    for ts, ms, ks in rd._read_side(todo[lo:lo + GROUP_TRACKS], w1, 1 << 62):
                        if not take(ts, ms, ks):
                            return None
                w0 = w1
                continue
            ts, ms, ks, arrays = rd._sorted(got, w0, w1)
            if not take(ts, ms, ks):
                return None
            rd._pool[:] = [arrays]  # the next window sorts into the same arrays
            span = w1 - w0
            if len(ts) > 2 * 4_000_000:
                span = max(1, span // 2)
            elif len(ts) < 1_000_000 and span < (1 << 21):
                span *= 2
            w0 = w1
        return Part(t0, t1, (out[0][:n] - t0).astype(np.int32), out[1][:n].copy(), narrow_tr(out[2][:n]),
                    narrow_cp(out[3][:n]), s0)


def saved_file(index):
    """The saved read-ahead beside a MIDI's saved index (user 2026-10-27: read once per MIDI, not on each load)."""
    return index[:-4] + SAVED_END


def declined_file(index):
    """Marker beside a saved index: the user said No to keeping its read-ahead; not asked again."""
    return index[:-4] + DECLINED_END


def keepable(d):
    """True when d is all read with parts, none left out for the memory cap (else those would never be read ahead again
    while kept), and lm as loaded."""
    try:
        return (d is not None and d.done() and d.error is None and bool(d.parts) and not getattr(d, "capped", 0)
                and _as_loaded(d.lm) and d.key == key_of(d.lm))
    except Exception:
        return False


def may_keep(d):
    """True when d (all read) may be offered for keeping: lm as loaded, a saved index, none kept yet, not declined."""
    lm = d.lm
    try:
        from files import midi_saved
        if not keepable(d) or not midi_saved.has_index(lm.mf):
            return False
        index = midi_saved.index_file(lm.mf.path, lm.mf.size)
        # a kept file that couldn't be used (older format) is offered again and kept over
        kept = os.path.exists(saved_file(index)) and not getattr(d, "stale", False)
        return not kept and not os.path.exists(declined_file(index))
    except Exception:
        return False


def decline(d):
    """Records No to keeping d's read-ahead for this MIDI's saved index: not asked again."""
    d.unsaved = False
    try:
        from files import midi_saved
        from files.safefile import write_text
        write_text(declined_file(midi_saved.index_file(d.lm.mf.path, d.lm.mf.size)), "")
    except Exception:
        pass


def _as_loaded(lm):
    """True when lm is as loaded: nothing hidden, removed or moved to other channels / ports (only then is a read-ahead
    saved or used)."""
    k = key_of(lm)
    return lm.mode == "file" and k[0] == 0 and not k[1] and all(x is None for x in k[2:])


def _saved_head(lm, mbs):
    from files.midi_saved import _layout
    mf = lm.mf
    return {"ver": SAVED_VER, "size": mf.size, "mtime": mf.mtime, "layout": _layout(mf),
            "rules": [mbs, JOIN_BEATS, EARLY_BEATS, PART_MOST, PART_MB]}


def kept_bytes(lm):
    """Compressed bytes Save Index writes for lm's read-ahead, guessed from a sample (user 2026-11-25: shown as
    "about"); 0 when none is written (not keepable, or declined)."""
    d = getattr(lm, "dense", None)
    if not keepable(d):
        return 0
    try:
        from files import midi_saved
        if os.path.exists(declined_file(midi_saved.index_file(lm.mf.path, lm.mf.size))):
            return 0
    except Exception:
        return 0
    ps = d.parts
    got = getattr(d, "_guess", None)
    if got is None or got[0] is not ps:
        from files.midi_saved import AHEAD_SLICES, packed_guess
        got = d._guess = (ps, packed_guess([[getattr(p, k) for p in ps] for k in PART_ARRAYS], AHEAD_SLICES,
                                           [PART_ARRAYS.index(k) for k in BYTE_ROWS]))
    return got[1]


def leftovers(folder):
    """Deletes half-written read-aheads in folder, left by a close during saving (hidden from Settings), not ones being
    written now."""
    try:
        names = [n for n in os.listdir(folder) if n.endswith(SAVED_END + ".tmp")]
    except OSError:
        return
    for n in names:
        f = os.path.join(folder, n)
        if f not in SAVING:
            try:
                os.remove(f)
            except OSError:
                pass


SAVING = set()  # temp files being written now; never deleted as leftovers


def save(d):
    """Keeps d beside lm's saved index; returns the bytes written, else False (errors go to errors.log)."""
    lm = d.lm
    try:
        from files import midi_saved
        if not _as_loaded(lm) or d.key != key_of(lm) or not midi_saved.has_index(lm.mf):
            return False
        ps = d.parts
        head = dict(_saved_head(lm, d.mbs), timed=True,  # (its limit fits this PC)
                    todo=[list(map(int, t)) for t in d.todo], failed=d.failed,
                    parts=[[int(p.t0), int(p.t1), len(p.ts), len(p.s0_q)] for p in ps],
                    rows={k: [str(getattr(p, k).dtype) for p in ps] for k in BYTE_ROWS})  # each part's own dtypes (cp 2
        # or 4 bytes)
        arrays = [("head", lambda: np.frombuffer(json.dumps(head).encode("utf-8"), np.uint8))]
        for i, p in enumerate(ps):  # each part's arrays and byte rows one at a time; all at once would need another
            # copy of the read-ahead
            for k in PART_ARRAYS:
                arrays.append((f"{k}{i}", (lambda a=getattr(p, k): midi_saved.byte_rows(a)) if k in BYTE_ROWS
                               else (lambda a=getattr(p, k): a)))
        # straight to a temp file beside it, then put in place (safefile's way); in memory it ran the PC out of memory
        index = midi_saved.index_file(lm.mf.path, lm.mf.size)
        path = saved_file(index)
        tmp = path + ".tmp"
        SAVING.add(tmp)
        try:
            with open(tmp, "wb") as f:  # compressed on half the cores (user 2026-11-25)
                midi_saved.write_npz(f, arrays)
                f.flush()
                os.fsync(f.fileno())
                size = f.tell()
            if not os.path.exists(index):  # index deleted meanwhile: not kept (it would be a hidden 3 GB file)
                os.remove(tmp)
                return False
            os.replace(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        finally:
            SAVING.discard(tmp)
        return size
    except Exception:  # disk full or folder gone: read again next time
        import sys
        from files.errors import write_log
        write_log(*sys.exc_info(), "(Kestrel: saving a read-ahead)")
        return False


def _load(lm, plan_at):
    """(parts, failed, its limit, whether the limit was timed, the plan it was made with) of lm's saved read-ahead, else
    None. plan_at(limit) -> the parts to read ahead."""
    if not _as_loaded(lm):
        return None
    from files import midi_saved
    try:
        with np.load(saved_file(midi_saved.index_file(lm.mf.path, lm.mf.size)), allow_pickle=False) as z:
            head = json.loads(bytes(z["head"]).decode("utf-8"))
            mbs = (head.get("rules") or [None])[0]
            if mbs not in LIMITS or {k: head.get(k) for k in ("ver", "size", "mtime", "layout", "rules")} != \
                    json.loads(json.dumps(_saved_head(lm, mbs))) or \
                    head.get("todo") != [list(map(int, t)) for t in plan_at(mbs)]:
                return None
            # row types: one dtype for all parts (old files) or one per part
            rows = {k: v if isinstance(v, list) else [v] * len(head["parts"]) for k, v in head.get("rows", {}).items()}
            from files.system import free_memory
            free = free_memory()  # same cap as reading: over it, read again, densest first
            cps = [np.dtype(t).itemsize for t in rows["cp"]] if "cp" in rows else [4] * len(head["parts"])
            if free and sum(int(p[2]) * (EVENT_BYTES + c) for p, c in zip(head["parts"], cps)) > DENSE_SHARE * free:
                return None
            parts = []
            for i, (t0, t1, n, k) in enumerate(head["parts"]):
                a = {key: midi_saved.from_rows(z[f"{key}{i}"], np.dtype(rows[key][i])) if key in rows else
                     z[f"{key}{i}"] for key in PART_ARRAYS}
                if any(len(a[key]) != n for key in ("ts", "ms", "tr", "cp")) or len(a["s0_q"]) != k:
                    return None
                tr = a["tr"] if a["tr"].dtype == np.uint8 else narrow_tr(a["tr"])  # older kept files: narrow them now
                cp = a["cp"] if a["cp"].dtype == np.uint16 else narrow_cp(a["cp"])
                parts.append(Part(t0, t1, a["ts"], a["ms"], tr, cp, s0_q=a["s0_q"], s0_n=a["s0_n"]))
    except Exception:  # none or damaged: read again
        return None
    return parts, head["failed"], mbs, bool(head.get("timed")), [tuple(t) for t in head["todo"]]


def ensure(lm):
    """lm's read-ahead: the kept one, or a new one started when missing or stale."""
    d = lm.dense
    if d is not None and d.key == key_of(lm) and (d.error is None or not d.done()):
        return d
    if d is not None:
        d.stop()
    from files.playback import TimeMap
    from notes.loaded import conductor_line, file_tempos
    from notes.tempo_file import heard_tempo
    heard = heard_tempo(conductor_line(lm), 120, lm.ppq, lm.end + 1, file_tempos(lm))
    tmap = TimeMap(lm.ppq, heard or [(0, 500_000)])  # a file without a tempo = 120 BPM
    lm.dense = Dense(lm, tmap)
    return lm.dense
