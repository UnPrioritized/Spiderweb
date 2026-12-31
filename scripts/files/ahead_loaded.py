"""Rendered ahead with a LOADED MIDI (PLAN.md L1): LoadedSong = what the pieces are made of, the loaded MIDI + your
own shapes (an ahead_pieces.Song) on the same clock (the tempo as heard). A piece of it is a small MIDI file:
- the heard tempo (a track of its own; the file's own tempo events inside the copied bytes are made text),
- each loaded track that plays (not muted / removed, with events there): its port (as live play numbers them), the
  controllers / instruments / bends in force at the piece's early start (the CC events kept in memory), the notes
  sounding there struck where they began (found back over the checkpoints, at most HELD_PRE early), then its own
  bytes COPIED as they are to the piece's end, then up to POST_S past it only the offs of notes still open
  (files/midi_piece.py piece_track),
- your shapes' notes + CC lines (Song.tracks), channel 10 melodic only on ports the loaded MIDI doesn't use.
Measured (dev/scratch/loaded_piece_bytes.py + lp_compare.py): the same sound as Merlin's render of the whole file
over that stretch (-113..-164 dB), 4.5 s of a dense song made in ~2 s."""

import os
import re
import threading
from collections import OrderedDict

import numpy as np

from files import midi_piece, play_map
from files.midi_bytes import vlq as _vlq
from files.ahead_pieces import (FRAME_PPQ, HELD_PRE, PIECE_MOST, POST_S, PRE, PieceMidi, Retime, Song, pedal_moves,
                                pedal_since, porta_moves, swings, vibrato_speeds)
from files.synth import RATE, SynthError


FAR = midi_piece.FAR
PRE_MOST = 64 << 20  # bytes the early start writes at most; less in dense walls
PRE_STEPS = (PRE, 0.5, 0.25, 0.1, 0.05, 0.02)  # early-start lengths in seconds, tried in turn; the last one goes
# whatever it costs
# early starts tried instead of one inside a volume dip (share of the usual length); see LoadedSong.dodge_dips
DIP_STEPS = (0.75, 0.5, 0.25, 0.1, 1.5, 2.0)
DIP_LEVEL = 127 * 16  # CC 7 x CC 11 under this = turned almost silent (-36 dB)
SPAN_LEAST = RATE // 20  # shortest piece span: a piece is never cut shorter, however dense
HELD_EXACT_MOST = 1 << 24  # each copy struck at its own note-on (one tick a key bursts at block edges, +15..+27 dB);
# over this many: one tick a key
GLIDE_READ_MOST = 32 << 20
MERGED_READ_MOST = 512 << 20  # bytes read again for the merged copies; over it, the tracks' own copies are used
MERGED_STEPS_S = (0.25, 2.0)  # look-back stretches before the early start, tried in turn
# the first stretch: busy music's newest copies are in it
CARRY_KEPT_ROWS = 32 << 20  # hand-over rows kept in all; a jump back picks the chain up from the latest one before it
CARRY_KEPT_MOST = 4096  # hand-overs kept at most (the rows above: 19 bytes each)
LEAD_STEP_S = 0.5  # lead-up look-back: first this far, doubling, then halving down to within this
LEAD_MOST = 4 << 30  # bytes a lead-up's dry part copies at most; less when memory is short
_QS_CHANS = np.arange(midi_piece.QS) // 256  # each place's channel
_QS_HIGH = np.arange(midi_piece.QS) % 256 > 127  # places past key 127; made once, not per track per piece


def _loop():
    from files import speed
    fast = speed.loops()
    return fast.piece_track if fast is not None else midi_piece.piece_track


def _note_ons_loop():
    from files import speed
    fast = speed.loops()
    return fast.piece_note_ons if fast is not None else midi_piece.note_ons


def _held_loops():
    from files import speed
    fast = speed.loops()
    if fast is not None:
        return fast.piece_held_ons, fast.piece_held_head
    return midi_piece.held_ons, midi_piece.held_head


class LoadedSong:
    """Loaded MIDI (lm) + own Song + muted tracks in; answers the Maker's Song questions (frame, tick_at, midi, ...)."""

    counts_notes = True  # Merlin pieces send stacks of identical notes once (counted midi)
    release_s = None  # longest soundfont release in seconds; notes ended longer ago are silent and not carried; None =
    # unknown
    late_s = 0.0  # as Song's
    # BASSMIDI (low voice limit): a dense wall starting a piece while the volume dips took the held notes' voices, so
    # they stayed silent once it came back (user 2026-12-29)
    dodge_dips = False
    _dips = None  # _quiet_spans of the song, made when needed

    def counted_here(self):
        """True when pieces can go counted: no own shapes, no moved ticks, and the connector reads repeat marks."""
        from files import kestrel
        return not len(self.own) and not self.shown.on and kestrel.repeat_marks()

    def __init__(self, lm, own, muted=(), chain=()):
        from files.play_loaded import mute_masks, track_ports
        self.lm, self.own = lm, own
        # Ticks leaving this class are shown ticks; the file's ticks are moved where they come in (_f_lo / _f_hi /
        # _moved).
        self.shown = play_map.Shown(chain)
        self.counts_notes = not self.shown.on
        self._porta_kept = self._speeds = None
        self._starts = {}  # piece start per frame, cached
        self._led = set()  # ticks a lead-up was tried for: once each
        self.ppq, self.tempo, self.map, self.edo_first = own.ppq, own.tempo, own.map, own.edo_first
        self.tunes, self.sysex = own.tunes, own.sysex  # 31-EDO's channel tunings
        self.drums = getattr(own, "drums", False)  # 31-EDO: channel 10 plays as drums (your shapes' part)
        n = len(lm.tracks)
        self.masks = mute_masks(muted, n)
        tport, _ = track_ports(lm)
        self.tport = tport % 16  # Kestrel's 16 ports, folded as live play does
        self.file_ports = set(self.tport.tolist())
        self.newch = (np.asarray(lm.rechannel, np.int64) if lm.rechannel is not None else np.full(n, -1, np.int64))
        self.playing = [j for j, t in enumerate(lm.tracks) if j not in lm.gone and self.masks[j] != 0xFFFF
                        and len(t.cp_off) and (t.notes or len(t.c_tick) or t.c_kinds is not None and len(t.c_kinds))]
        # what decides the loaded part's sound: any change makes it again
        self.key = (id(lm), lm.hide_ver, tuple(self.masks.tolist()), tuple(self.newch.tolist()),
                    tuple(self.tport.tolist()), tuple(sorted(lm.gone)), self.shown.key())
        ends = [self.shown.shown(int(lm.tracks[j].end)) for j in self.playing if lm.tracks[j].notes]
        firsts = [self.shown.shown(int(lm.tracks[j].first)) for j in self.playing if lm.tracks[j].notes]
        self.end_tick = max([int(e) for e in ends] + ([int(own.end.max())] if len(own) else []) + [0])
        first = min([int(f) for f in firsts] + ([int(own.start[0])] if len(own) else []) + [FAR])
        self.first = self.frame(first) if first < FAR else 0
        self.last = self.frame(self.end_tick)
        self.end = np.array([self.end_tick], np.int64)  # read by same_tempo and _ends_tick
        self.longest = own.longest

    def __len__(self):
        return len(self.own) + sum(int(self.lm.tracks[j].notes) for j in self.playing)

    def frame(self, tick):
        return int(round(self.map.sec(tick) * RATE))

    def tick_at(self, frame):
        return self.own.tick_at(frame)

    # file ticks vs shown ticks (play_map.Shown); with nothing moved each hands its argument back
    def _f_lo(self, t):
        """First file tick shown at tick t or later; t itself when nothing moved."""
        return t if not self.shown.on or t >= FAR else self.shown.file_start(t)

    def _f_hi(self, t):
        """Last file tick shown at tick t or before; t itself when nothing moved."""
        return t if not self.shown.on or t >= FAR else self.shown.file_start(t + 1) - 1

    def _moved(self, body, f_from, shown_from, f_to):
        """Body bytes with their waits moved to shown ticks; the body itself when nothing moved."""
        if not self.shown.on or not body:
            return body
        from files import midi_scan, speed
        chain = self.shown.chain
        if len(chain) == 1:
            bp_n, bp_f = chain[0]
        else:  # stacked changes: one tick each, exact through the whole chain
            bp_n = np.arange(f_from, max(f_to, f_from) + 1, dtype=np.int64)
            bp_f = self.shown.shown(bp_n)
        fast = speed.loops()
        rw = fast.midi_rewrite if fast is not None else midi_scan.rewrite
        src = np.frombuffer(body, np.uint8) if fast is not None else memoryview(body)  # the NumPy twin wants ints
        st = np.zeros(midi_scan.RW_SIZE, np.int64)
        st[midi_scan.RW_TICK], st[midi_scan.RW_DONE], st[midi_scan.RW_WRUN] = f_from, shown_from, -1
        drop, none = np.zeros(128, np.uint8), np.zeros(0, np.int64)
        parts, p = [], 0
        while p < len(src):
            end = min(len(src), p + (16 << 20))
            out = np.empty(3 * (end - p) + 64, np.uint8) if fast is not None else bytearray(3 * (end - p) + 64)
            used, o = rw(src[p:end], 0, end - p, end == len(src), bp_n, bp_f, True, drop, none, np.zeros(1, np.int64),
                         np.zeros(0, np.uint8), out, 0, st, 0, none)
            parts.append(bytes(out[:o]))
            if used <= 0:  # nothing taken: the body ends in a broken event; keep what's written
                break
            p += used
        return b"".join(parts)

    # ------------------------------------------------------------ a piece

    def _same_file(self):
        """False once the loaded file changed on disk (size or time); sets lm.changed."""
        from files.midi_read import MidiError
        lm = self.lm
        if getattr(lm, "changed", False):
            return False
        try:
            lm.mf.same()
        except MidiError:
            lm.changed = True
            return False
        return True

    def _read(self, f, j, lo, hi):
        """Track j's bytes lo..hi as uint8, from memory or the file."""
        t = self.lm.tracks[j]
        if t.data is not None:
            return np.asarray(t.data[lo:hi], np.uint8)
        f.seek(self.lm.mf.tracks[j].start + lo)
        return np.frombuffer(f.read(hi - lo), np.uint8)

    def _held_starts(self, f, j, c, keys, ends, floor):
        """Start tick of each held key at checkpoint c, searched back; floor if older."""
        t = self.lm.tracks[j]
        out = np.full(len(keys), floor, np.int64)
        todo = {int(q): i for i, q in enumerate(keys.tolist())}
        want = dict(zip(keys.tolist(), ends.tolist()))
        loop, skip = _loop(), self.lm.skip_of(j)
        m = c - 1
        fl = self._f_hi(floor)
        while todo and m >= 0 and t.cp_tick[m + 1] > fl:
            e0, e1 = int(t.cp_ent[m]), int(t.cp_ent[m + 1])
            here = dict(zip(t.e_q[e0:e1].astype(np.int64).tolist(), t.e_end[e0:e1].astype(np.int64).tolist()))
            gone = [q for q in todo if here.get(q) != want[q]]
            if gone:
                lo, hi = int(t.cp_off[m]), int(t.cp_off[m + 1])
                b = self._read(f, j, lo, hi)
                cnt, vel = np.zeros(midi_piece.QS, np.int64), np.zeros(midi_piece.QS, np.int64)
                ontk = np.full(midi_piece.QS, -1, np.int64)
                sk = skip[(skip >= lo) & (skip < hi)]
                loop(b, lo, int(t.cp_tick[m]), int(t.cp_run[m]), FAR, FAR, sk, cnt, vel, ontk,
                     int(self.masks[j]), -1, 0, np.zeros(0, np.uint8), FAR, np.zeros(midi_piece.QS, np.int64), 0, 0,
                     *_NO_EVENTS)
                for q in gone:
                    if ontk[q] >= 0:
                        out[todo[q]] = max(floor, int(self.shown.shown(int(ontk[q]))))
                    del todo[q]
            m -= 1
        return out

    def _held_copies(self, f, j, c, b, lo, sk, cnt, held, vel, floor, t_pre, mask):
        """Copies sounding at t_pre on track j: (start ticks, places, velocities), one row a copy; floor if not
        found."""
        t = self.lm.tracks[j]
        ons, _ = _held_loops()
        if b is None:
            lo = int(t.cp_off[c])
            hi = int(t.cp_off[c + 1]) if c + 1 < len(t.cp_off) else int(t.limit)
            b = self._read(f, j, lo, hi)
            skip = self.lm.skip_of(j)
            sk = skip[(skip >= lo) & (skip < hi)]
        need = np.zeros(midi_piece.QS, np.int64)
        need[held] = cnt[held]
        parts = []

        def take(data, base, tick, run, stop, skp, want):
            off = np.zeros(midi_piece.QS + 1, np.int64)
            off[1:] = np.cumsum(want)
            tk, vl = np.zeros(int(off[-1]), np.int64), np.zeros(int(off[-1]), np.int64)
            pos = np.zeros(midi_piece.QS, np.int64)
            ons(data, base, tick, run, stop, skp, mask, want, off, tk, vl, pos)
            got = np.minimum(pos, want)
            if got.any():  # a ring's first places are filled, wrapped or not
                cum = np.cumsum(got)
                idx = np.repeat(off[:-1], got) + np.arange(int(cum[-1])) - np.repeat(cum - got, got)
                parts.append((self.shown.shown(tk[idx]), np.repeat(np.arange(midi_piece.QS), got), vl[idx]))
            return got

        rest = need - take(b, lo, int(t.cp_tick[c]), int(t.cp_run[c]), self._f_lo(t_pre), sk, need)
        skip = self.lm.skip_of(j)
        m = c - 1
        fl = self._f_hi(floor)
        while rest.any() and m >= 0 and t.cp_tick[m + 1] > fl:
            e0, e1 = int(t.cp_ent[m + 1]), int(t.cp_ent[m + 2])
            there = np.zeros(midi_piece.QS, np.int64)  # sounding at checkpoint m + 1; begun before it at most
            there[t.e_q[e0:e1].astype(np.int64)] = t.e_cnt[e0:e1]
            np.minimum(rest, there, out=rest)
            if not rest.any():
                break
            lo2, hi2 = int(t.cp_off[m]), int(t.cp_off[m + 1])
            rest = rest - take(self._read(f, j, lo2, hi2), lo2, int(t.cp_tick[m]), int(t.cp_run[m]), FAR,
                               skip[(skip >= lo2) & (skip < hi2)], rest)
            m -= 1
        if rest.any():
            keys = np.repeat(np.arange(midi_piece.QS), rest)
            parts.append((np.full(len(keys), floor, np.int64), keys, vel[keys]))
        if not parts:
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0, np.int64)
        tk, qs, vl = (np.concatenate(x) for x in zip(*parts))
        return np.maximum(tk, floor), qs, vl

    _NONE = (np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0, np.int64))

    def _walk_sliced(self, f, j, c, k, t_pre, t_copy, cnt, vel, ontk, t_on, opn, floor, runs, loop, cancel=None):
        """piece_track over checkpoints c..k in slices of about COUNTED_SLICE bytes; returns the body bytes."""
        t = self.lm.tracks[j]
        skip = self.lm.skip_of(j)
        mask, nc, port = int(self.masks[j]), int(self.newch[j]), int(self.tport[j])
        offs, n_cp = t.cp_off, len(t.cp_off)
        parts, last, a = [], t_pre, c
        out = mem = None  # room reused slice after slice
        step = WALK_SLICE if runs is not None and runs.busy_most is None else COUNTED_SLICE
        opn[:] = -1  # copy not started yet (-1)
        while a < k:
            if cancel is not None and cancel.is_set():  # stopped: the caller drops the piece
                break
            e = min(max(int(np.searchsorted(offs, int(offs[a]) + step, "right")) - 1, a + 1), k)
            lo = int(offs[a])
            hi = int(offs[e]) if e < n_cp else int(t.limit)
            if t.data is None:
                if mem is None or len(mem) < hi - lo:
                    mem = np.empty(max(hi - lo, step + (step >> 3)), np.uint8)
                f.seek(self.lm.mf.tracks[j].start + lo)
                b = mem[:f.readinto(memoryview(mem)[:hi - lo])]
            else:
                b = self._read(f, j, lo, hi)
            sk = skip[(skip >= lo) & (skip < hi)]
            if out is None or len(out) < len(b) + len(b) * 2 // 3 + 64:
                out = np.empty(max(len(b), step + (step >> 3)) * 5 // 3 + 64, np.uint8)
            started = opn[0] >= 0
            evs = runs.room(len(b) // 3 + 1) if runs is not None else _NO_EVENTS
            # to the stretch's end, as one walk reads (piece_track stops the same way)
            w, last, _ = loop(b, lo, int(t.cp_tick[a]), int(t.cp_run[a]), t_pre, t_copy, sk,
                              opn.copy() if started else cnt, vel, ontk, mask, nc, int(last), out, t_on, opn, port,
                              floor, *evs)
            if runs is not None:
                runs.took()
            parts.append(out[:w].tobytes())
            del b
            a = e
            if runs is not None and runs.last_track and runs.slabs is not None and e < n_cp:
                # the notes still to come start here
                runs.passed(int(t.cp_tick[e]))
        return b"".join(parts)

    def _gslots(self, j):
        """Track j's places as the synth pairs them: port << 12 | channel << 8 | key; shared per port + channel."""
        nc, port = int(self.newch[j]), int(self.tport[j])
        kept = self.__dict__.setdefault("_gs_kept", {})
        got = kept.get((nc, port))
        if got is None:
            q = np.arange(midi_piece.QS, dtype=np.int64)
            ch = np.full(len(q), nc, np.int64) if nc >= 0 else q >> 8
            got = kept[(nc, port)] = (np.int64(port) << 12) | (ch << 8) | (q & 255)
            got.flags.writeable = False  # shared: read only
        return got

    def _porta(self):
        """Portamento moves of the playing tracks, made once; {} if none."""
        if self._porta_kept is None:
            self._porta_kept = porta_moves(*self._controls(-1, FAR)) if self._has(65) else {}
        return self._porta_kept

    def _swings_at(self, frame, block, moved):
        """Swings for a piece at frame; moved maps the ports your shapes play on."""
        out = swings(self._speeds, frame, block)
        if len(self.own):
            mine = self.own.swings_at(frame, block).reshape(16, 16)
            for p in range(16):
                if p not in self.file_ports or p in moved:
                    q = moved.get(p, p)
                    out[q * 16:q * 16 + 16] = mine[p]
        return out

    def _has(self, cc):
        """Whether a playing track holds controller cc anywhere; reads nothing."""
        from files.midi_index import CC_KINDS
        kinds = (getattr(self.lm.tracks[j], "c_kinds", None) for j in self.playing)
        return any((np.asarray(k).reshape(-1, 2)[:, 0] % CC_KINDS == cc).any() for k in kinds if k is not None and len(k))

    def _glides(self, t_pre, struck):
        """{port: [(tick, status, data 1, data 2)]}: key glides (CC 84) for notes begun before t_pre; {} past
        GLIDE_READ_MOST."""
        lm, porta = self.lm, self._porta()
        tk = np.concatenate([np.asarray(a, np.int64) for a, _ in struck]) if struck else np.zeros(0, np.int64)
        gs = np.concatenate([np.asarray(b, np.int64) for _, b in struck]) if struck else np.zeros(0, np.int64)
        lit = np.zeros(256, bool)
        lit[list(porta)] = True
        mine = lit[gs >> 8]
        tk, gs = tk[mine], gs[mine]
        w0 = self.tick_at(max(0, self.frame(int(min(tk.min() if len(tk) else t_pre, t_pre))) - int(HELD_PRE * RATE)))
        f_to, rows, read = self._f_lo(t_pre), [], 0
        with open(lm.path, "rb") if any(lm.tracks[j].data is None for j in self.playing) else _NoFile() as f:
            for n, j in enumerate(self.playing):
                t, g = lm.tracks[j], self._gslots(j)
                want = (lit[g >> 8] & ((g & 255) < 128)).astype(np.int8)
                if not t.notes or t.first >= f_to or t.last_tick < self._f_lo(w0) or not want.any():
                    continue
                # the checkpoint before w0: one on w0 can sit amid that tick's notes
                m = max(0, int(np.searchsorted(t.cp_tick, self._f_hi(w0), "left")) - 1)
                c = max(0, int(np.searchsorted(t.cp_tick, self._f_hi(t_pre), "right")) - 1)
                lo, hi = int(t.cp_off[m]), int(t.cp_off[c + 1]) if c + 1 < len(t.cp_off) else int(t.limit)
                read += hi - lo
                if read > GLIDE_READ_MOST:
                    return {}
                b, skip = self._read(f, j, lo, hi), lm.skip_of(j)
                a, q, v = (np.zeros(len(b) // 3 + 1, np.int64) for _ in range(3))
                k = _note_ons_loop()(b, lo, int(t.cp_tick[m]), int(t.cp_run[m]), f_to,
                                     skip[(skip >= lo) & (skip < hi)], int(self.masks[j]), want, a, q, v)
                a = self.shown.shown(a[:k]) if self.shown.on else a[:k]
                rows.append((a, np.full(k, n, np.int64), g[q[:k]]))
        out = {}
        if not rows:
            return out
        a, n, g = (np.concatenate(x) for x in zip(*rows))
        o = np.lexsort((np.arange(len(a)), n, a))  # order as a synth merges the tracks
        a, g = a[o], g[o]
        there = np.isin(a << 16 | g, tk << 16 | gs)
        for c, (moves, on) in porta.items():
            i = np.flatnonzero(g >> 8 == c)
            if not len(i):
                continue
            at, key, here = np.append(a[i], t_pre), g[i] & 127, np.append(there[i], True)  # t_pre appended last:
            # whatever comes from t_pre on
            k = np.searchsorted(moves, at, "right") - 1
            for p in np.flatnonzero(here[1:] & ~here[:-1] & (k[1:] >= 0) & on[k[1:]]).tolist():
                out.setdefault(c >> 4, []).append((int(at[p + 1]), 0xB0 | c & 15, 84, int(key[p])))
        return out

    def _merged_copies(self, f, pend, floor, t_pre):
        """{track: (ticks, places, velocities)}: copies sounding at t_pre, paired over all tracks as the synth does;
        None if too much to read."""
        lm = self.lm
        G = np.zeros(1 << 16, np.int64)
        gmap = {}
        for j, p in pend.items():
            gmap[j] = self._gslots(j)
            np.add.at(G, gmap[j][p[1]], p[2])
        ons = _note_ons_loop()
        frame_pre = self.frame(t_pre)
        read = 0

        def stretch(w_from, w_to, limit):
            """Note-ons from w_from to before w_to on slots with limit > 0 -> rows (ticks, gslots, places, velocities,
            tracks); None if over MERGED_READ_MOST."""
            nonlocal read
            want_g = limit > 0
            rows = []
            f_from, f_to, f_from_hi, f_to_hi = (self._f_lo(w_from), self._f_lo(w_to), self._f_hi(w_from),
                                                self._f_hi(w_to))  # file ticks for the same places
            for j in self.playing:
                t = lm.tracks[j]
                if not t.notes or t.first >= f_to or t.last_tick < f_from:
                    continue
                # checkpoint before w_from: a chord's first notes can sit there, else missed
                m0 = max(0, int(np.searchsorted(t.cp_tick, f_from_hi, "left")) - 1)
                c = max(0, int(np.searchsorted(t.cp_tick, f_to_hi, "right")) - 1)
                lo = int(t.cp_off[m0])
                hi = int(t.cp_off[c + 1]) if c + 1 < len(t.cp_off) else int(t.limit)
                read += hi - lo
                if read > MERGED_READ_MOST:
                    return None
                if hi <= lo:
                    continue
                g = gmap.get(j)
                if g is None:
                    g = gmap[j] = self._gslots(j)
                want = want_g[g].astype(np.int8)
                if not want.any():
                    continue
                b = self._read(f, j, lo, hi)
                skip = lm.skip_of(j)
                n = len(b) // 3 + 1
                tk, qq, vv = np.zeros(n, np.int64), np.zeros(n, np.int64), np.zeros(n, np.int64)
                k = ons(b, lo, int(t.cp_tick[m0]), int(t.cp_run[m0]), f_to, skip[(skip >= lo) & (skip < hi)],
                        int(self.masks[j]), want, tk, qq, vv)
                del b
                if self.shown.on:
                    tk[:k] = self.shown.shown(tk[:k])
                m = tk[:k] >= w_from
                tk, qq, vv = tk[:k][m], qq[:k][m], vv[:k][m]
                if not len(tk):
                    continue
                gs = g[qq]
                o = np.lexsort((-tk, gs))
                tk, gs, qq, vv = tk[o], gs[o], qq[o], vv[o]
                keep = np.arange(len(gs)) - np.searchsorted(gs, gs, "left") < limit[gs]
                rows.append((tk[keep], gs[keep].astype(np.int32), qq[keep].astype(np.int16), vv[keep].astype(np.int16),
                             np.full(int(keep.sum()), j, np.int32)))
            return rows

        out = {}
        parts = {}  # track -> [(ticks, places, velocities)]

        def newest(rows, limit):
            """Rows (ticks, gslots, places, velocities, tracks): each slot's newest limit[slot] into parts; returns
            counts taken."""
            if not rows:
                return np.zeros(1 << 16, np.int64)
            tk, gs, qq, vv, tr = (np.concatenate(x) for x in zip(*rows))
            o = np.lexsort((-tk, gs))
            tk, gs, qq, vv, tr = tk[o], gs[o], qq[o], vv[o], tr[o]
            keep = np.arange(len(gs)) - np.searchsorted(gs, gs, "left") < limit[gs]
            tk, gs, qq, vv, tr = tk[keep], gs[keep], qq[keep], vv[keep], tr[keep]
            if not len(tr):  # no copies on slots that need any: nothing taken
                return np.zeros(1 << 16, np.int64)
            o = np.argsort(tr, kind="stable")  # one sort by track, not each track against all
            tr_s = tr[o]
            cut = np.flatnonzero(np.diff(tr_s)) + 1
            for a, b in zip(np.concatenate([[0], cut]).tolist(), np.concatenate([cut, [len(o)]]).tolist()):
                i = o[a:b]
                parts.setdefault(int(tr_s[a]), []).append((tk[i], qq[i].astype(np.int64), vv[i].astype(np.int64)))
            return np.bincount(gs, minlength=1 << 16)

        rest = G.copy()
        w_to = t_pre
        for back in MERGED_STEPS_S:  # the last moment first
            w0 = max(floor, self.tick_at(max(0, frame_pre - int(back * RATE))))
            if w0 >= w_to:
                continue
            rows = stretch(w0, w_to, rest)
            if rows is None:
                return None
            rest -= newest(rows, rest)
            w_to = w0
            if not rest.any():
                break
        if rest.any():  # begun before the stretches: the tracks' own copies, newest first
            old = []
            for j, p in pend.items():
                tk, qq, vv = p[6]
                m = tk < w_to
                if m.any():
                    old.append((tk[m], gmap[j][qq[m]], qq[m], vv[m], np.full(int(m.sum()), j, np.int64)))
            rest -= newest(old, rest)
        if rest.any():  # still short: at the floor, on tracks holding that slot
            for j, p in pend.items():
                held, cn, vl = p[1], p[2], p[3]
                take = np.minimum(cn, rest[gmap[j][held]])
                if take.any():
                    rest[gmap[j][held]] -= take
                    parts.setdefault(j, []).append((np.full(int(take.sum()), floor, np.int64), np.repeat(held, take),
                                                    np.repeat(vl, take)))
        for j, ps in parts.items():
            out[j] = tuple(np.concatenate(x) for x in zip(*ps))
        return out

    def _setup(self, t_pre):
        """{port: [(status, data 1, data 2)]}: controllers in force per port + channel before t_pre, all tracks; muted
        left out. Order: bank at last instrument, then bank now; RPN/NRPN as whole groups; newest wins (same tick: later
        track)."""
        code = self._past(t_pre)[0]
        if not len(code):
            return {}
        out = {}
        chan = code >> 24 << 4 | (code & 15)
        for pc in np.unique(chan).tolist():
            rows = _channel_rows(code[chan == pc])
            if rows:
                out.setdefault(pc >> 4, []).extend(rows)
        return out

    def _past(self, t_to):
        """(codes still mattering, odd-off-pairing port + channel flags, CC 72's top value) before t_to; kept on the
        LoadedMidi from the nearest earlier place."""
        with _PAST_LOCK:  # held while it reads: pieces started together each read the whole song (~200 MB each)
            kept = getattr(self.lm, "_ahead_past", None)
            if kept is None or kept[0] != self.key:
                kept = self.lm._ahead_past = (self.key, {})
            at = kept[1]
            got = at.get(t_to)
            if got is not None:
                return got
            t0 = max((t for t in at if t <= t_to), default=None)
            old, pedal, top = at[t0] if t0 is not None else (np.zeros(0, np.int64), np.zeros(256, bool), 64)
            _, code = self._controls(-1 if t0 is None else t0, t_to)
            pc = ((code >> 24) & 15) * 16 + (code & 15)
            pedal = pedal.copy()
            pedal[np.unique(pc[_pairs_oddly(code)])] = True
            r72 = ((code & 0xF0) == 0xB0) & ((code >> 8 & 127) == 72)
            top = max(top, int((code[r72] >> 16 & 127).max())) if r72.any() else top
            code = np.concatenate([old, code])
            got = (code[_still_matters(code)], pedal, top)
            while len(at) >= PASTS_KEPT:
                del at[next(iter(at))]
            at[t_to] = got
        return got

    def _controls(self, t_from, t_to):
        """Ticks and packed codes (status, data 1, data 2, port) of the playing tracks' controller / instrument / bend /
        channel pressure events (muted channels left out) from t_from to before t_to, in time."""
        ticks, codes, tracks = [], [], []
        for n, j in enumerate(self.playing):
            t = self.lm.tracks[j]
            if not len(t.c_tick):
                continue
            a = int(np.searchsorted(t.c_tick, self._f_lo(t_from), "left")) if t_from > 0 else 0
            k = int(np.searchsorted(t.c_tick, self._f_lo(t_to), "left"))
            if k <= a:
                continue
            c = t.c_code[a:k].astype(np.int64)
            keep = ((c & 0xF0) != 0xA0) & (((int(self.masks[j]) >> (c & 15)) & 1) == 0)
            c = c[keep]
            if not len(c):
                continue
            nc = int(self.newch[j])
            if nc >= 0:
                c = (c & ~np.int64(15)) | nc
            codes.append(c | (np.int64(self.tport[j]) << 24))
            ticks.append(self.shown.shown(t.c_tick[a:k][keep].astype(np.int64)))
            tracks.append(np.full(len(c), n, np.int64))
        if not codes:
            return np.zeros(0, np.int64), np.zeros(0, np.int64)
        tick, code, trk = np.concatenate(ticks), np.concatenate(codes), np.concatenate(tracks)
        order = np.lexsort((np.arange(len(code)), trk, tick))
        return tick[order], code[order]

    def _replay(self, t_from, t_to):
        """{port: [(tick, status, data 1, data 2)]} of the changes from t_from to before t_to, in time. Replayed in
        full, not set to t_to's state at once: a fade-out would silence held copies begun loud, seconds early."""
        tick, code = self._controls(t_from, t_to)
        out = {}
        for tk, c in zip(tick.tolist(), code.tolist()):
            out.setdefault(c >> 24, []).append((tk, c & 0xFF, (c >> 8) & 127, (c >> 16) & 127))
        return out

    def _sysex(self, f, j):
        """Track j's SysEx messages before its first note as [(tick, bytes)], read once per MIDI."""
        kept = getattr(self.lm, "_ahead_sysex", None)
        if kept is None:
            kept = self.lm._ahead_sysex = {}
        got = kept.get(j)
        if got is None:
            limit = int(self.lm.tracks[j].limit)
            size = 4096
            while True:
                got, done = _sysex_before_notes(self._read(f, j, 0, min(limit, size)))
                if done or size >= min(limit, SYSEX_SCAN):
                    break
                size *= 16
            kept[j] = got
        return got

    def bytes_in(self, f0, f1):
        """About how many file bytes the piece f0 .. f1 copies (index only, nothing read; up to f1 only)."""
        return self._span_bytes(self.piece_start(f0)[1], self.tick_at(f1))

    def _span_bytes(self, t_pre, t_copy):
        """About how many bytes the piece from t_pre to t_copy writes (the events copied, not the bytes read)."""
        ticks, cum = self._curve()
        lo, hi = np.interp([t_pre, t_copy], ticks, cum)
        return max(0, int(hi - lo))

    def _curve(self):
        """(ticks, bytes so far) of all playing tracks together, from the index; cached per set of playing tracks."""
        key = (tuple(self.playing), self.shown.key())
        kept = getattr(self.lm, "_ahead_curve", None)
        if kept is not None and kept[0] == key:
            return kept[1]
        tk, ds, jp = [], [], []  # each span: start tick + slope; end tick - slope; no ticks = a jump
        for j in self.playing:
            t = self.lm.tracks[j]
            a = self.shown.shown(np.append(t.cp_tick.astype(np.int64), max(int(t.last_tick), int(t.cp_tick[-1]))))
            o = np.append(t.cp_off.astype(np.float64), float(t.limit))
            da, do = np.diff(a), np.diff(o)
            flat = da <= 0
            slope = np.where(flat, 0.0, do / np.maximum(da, 1))
            tk += [a[:-1], a[1:], a[:-1][flat]]
            ds += [slope, -slope, np.zeros(int(flat.sum()))]
            jp += [np.zeros(len(slope)), np.zeros(len(slope)), do[flat]]
        if not tk:
            got = (np.array([0, 1], np.int64), np.zeros(2))
        else:
            t_all, d_all, j_all = np.concatenate(tk), np.concatenate(ds), np.concatenate(jp)
            order = np.argsort(t_all, kind="stable")
            t_all, d_all, j_all = t_all[order], d_all[order], j_all[order]
            slope = np.cumsum(d_all)
            rise = np.concatenate([[0.0], slope[:-1] * np.diff(t_all)])
            got = (t_all, np.cumsum(rise) + np.cumsum(j_all))
        self.lm._ahead_curve = (key, got)
        return got

    def spans(self, f0, f1, most):
        """[(a, b)] frames f0 .. f1 split so each part copies at most `most` bytes, none shorter than SPAN_LEAST."""
        if f1 - f0 <= SPAN_LEAST or self.bytes_in(f0, f1) <= most:
            return [(f0, f1)]
        mid = f0 + (f1 - f0) // 2
        return self.spans(f0, mid, most) + self.spans(mid, f1, most)

    def blocks_fit(self, first, count, most):
        """How many blocks from `first` (count at most, 1 at least) fit within `most` bytes copied."""
        from files.ahead_pieces import BLOCK
        n = count
        while n > 1 and self.bytes_in(first * BLOCK, (first + n) * BLOCK) > most:
            n -= 1
        return n

    def piece_start(self, f0):
        """(tick the piece starts at, its early start tick) for frame f0; shorter pre-roll in dense stretches."""
        key = (f0, self.late_s, self.dodge_dips)
        hit = self._starts.get(key)
        if hit is not None:
            return hit
        at = min(f0, self.last)
        pre = PRE
        for pre in PRE_STEPS:
            pre += self.late_s
            a = max(0, at - int(pre * RATE))
            if self._span_bytes(self.tick_at(a), self.tick_at(at)) <= PRE_MOST:
                break
        got = self._start_at(f0, at, pre)
        n = self._dipped(got[1]) if self.dodge_dips else 0
        for k in DIP_STEPS if n else ():
            a = max(0, at - int(pre * k * RATE))
            if k > 1 and self._span_bytes(self.tick_at(a), self.tick_at(at)) > PRE_MOST:
                break
            other = self._start_at(f0, at, pre * k)
            m = self._dipped(other[1])
            if m < n:
                got, n = other, m
            if not n:
                break
        if len(self._starts) > 256:
            self._starts.clear()
        self._starts[key] = got
        return got

    def _start_at(self, f0, at, pre):
        """piece_start's answer for an early start of `pre` seconds; at = f0, or the song's last frame."""
        got = self.own.piece_start(f0, self.last, pre)
        # own pedal left out in dense stretches: loaded notes since then are copied again, pieces got tiny
        if self._span_bytes(got[1], self.tick_at(max(0, at - int(pre * RATE)))) > PRE_MOST:
            got = self.own.piece_start(f0, self.last, pre, pedal=False)
        down = self._pedal_since(got[1])
        if down is not None:  # from the pedal's down tick: notes let go under it still sound
            # one tick inside HELD_PRE: on it the floor is the early start and the piece couldn't go counted
            d = max(down, self.tick_at(max(0, at - int(HELD_PRE * RATE))) + 1)
            if d < got[1] and self._span_bytes(d, got[1]) <= PRE_MOST:
                got = (min(got[0], d), d)
        return got

    def _dipped(self, tick):
        """How many port + channels with notes round tick are turned almost silent there."""
        self._pedal_since(tick)  # makes _pc_spans + _dips, once
        if self._dips is None:
            self._dips = _quiet_spans(*self._controls(-1, FAR))
        pc, a, b = self._dips
        there = np.unique(pc[(a <= tick) & (tick < b)]).tolist()
        return sum(any(x < tick < y for x, y in self._pc_spans.get(p, ())) for p in there)

    def _pedal_since(self, tick):
        """Earliest tick a sustain / sostenuto pedal still down at tick went down, on the port + channels with notes
        then; None if none."""
        ev = getattr(self, "_pedals", None)
        if ev is None:  # cached once: pedal changes, and note spans per port + channel
            t, code = self._controls(-1, FAR)
            spans = {}  # port + channel -> [(first note tick, last note end)]
            for j in self.playing:
                tr = self.lm.tracks[j]
                if not tr.notes:
                    continue
                nc = int(self.newch[j])
                chn = getattr(tr, "chn", None)
                chans = [nc] if nc >= 0 else (np.flatnonzero(chn).tolist() if chn is not None else range(16))
                for ch in chans:
                    spans.setdefault(int(self.tport[j]) * 16 + ch, []).append(
                        (int(self.shown.shown(int(tr.first))), int(self.shown.shown(int(tr.end)))))
            self._pc_spans = spans
            if self.dodge_dips:
                self._dips = _quiet_spans(t, code)
            ev = self._pedals = pedal_moves(t, code)
        # no notes on its channel then: nothing let go under it
        return pedal_since(ev, tick, lambda pc, d: any(a < tick and b > d for a, b in self._pc_spans.get(pc, ())))

    def pre_frames(self, f0):
        return f0 - self.frame(self.piece_start(f0)[0])

    def _carries(self, make=True):
        """The carried notes kept for this sound: {tick: what's handed to it}, oldest first; None if another sound's and
        make is off. On the LoadedMidi so a remake or new Play keeps the chain; dropped on mute, hidden-note or tempo
        change."""
        from files.ahead_pieces import same_tempo
        kept = getattr(self.lm, "_ahead_carries", None)
        if kept is None or kept[0] != self.key or not same_tempo(kept[1], self):
            if not make:
                return None
            kept = (self.key, self, OrderedDict())
            self.lm._ahead_carries = kept
        return kept[2]

    def _keep_carry(self, carry):
        """Keeps a piece's hand-over; the oldest go past CARRY_KEPT_ROWS rows or CARRY_KEPT_MOST entries. Nothing kept
        for a changed sound."""
        got = self._carries(make=False)
        if got is None:
            return
        got.pop(carry["at"], None)
        got[carry["at"]] = carry
        rows = sum(len(c["tick"]) for c in got.values())
        while len(got) > 1 and (rows > CARRY_KEPT_ROWS or len(got) > CARRY_KEPT_MOST):
            rows -= len(got.popitem(last=False)[1]["tick"])

    def _held_guess(self, tick):
        """About how many note copies sound at tick (index only)."""
        n = 0
        for j in self.playing:
            t = self.lm.tracks[j]
            if not t.notes or not len(t.cp_tick):
                continue
            c = max(0, int(np.searchsorted(t.cp_tick, self._f_lo(tick), "left")) - 1)
            n += int(t.e_cnt[int(t.cp_ent[c]):int(t.cp_ent[c + 1])].sum())
        return n

    def _lead_up(self, f0, t_pre, cancel=None):
        """Walks the stretch before f0 silently, handing notes on, so held notes decay rather than strike at once (user
        2026-11-04: "you really need to wait it out"). False = not done."""
        kept = self._carries()
        start = max([c["f0"] for at, c in kept.items() if at < t_pre and c["f0"] < f0] + [-1])
        ok, far, back = None, f0, LEAD_STEP_S
        least = max(self.first, int(PRE * RATE) + 1)  # earliest frame: the song's first note or past PRE
        while far > least:  # back from f0 by doubling to a spot holding few enough, then halved down
            a = max(least, f0 - int(back * RATE))
            if a <= start:
                break
            if self._held_guess(self.piece_start(a)[1]) <= HELD_EXACT_MOST:
                ok = a
                break
            far, back = a, back * 2
        if ok is not None:
            while far - ok > int(LEAD_STEP_S * RATE):
                m = (ok + far) // 2
                if self._held_guess(self.piece_start(m)[1]) <= HELD_EXACT_MOST:
                    ok = m
                else:
                    far = m
        start = max(start, -1 if ok is None else ok)
        if start < 0 or start >= f0:
            return False
        from files.system import free_memory
        free = free_memory()
        most = LEAD_MOST if free is None else max(LEAD_MOST >> 4, min(LEAD_MOST, free // 2))  # as Maker.piece_most
        parts = self.spans(start, f0, most)
        k = 0
        while k < len(parts):  # parts are joined with the next when the next piece's early start isn't later
            a, b = parts[k]
            if len(parts) > 1 and self.piece_start(b)[1] <= self.piece_start(a)[1]:
                j = k if k + 1 < len(parts) else k - 1
                parts[j:j + 2] = [(parts[j][0], parts[j + 1][1])]
                k = max(0, j - 1)
                continue
            k += 1
        for a, b in parts:
            if cancel is not None and cancel.is_set():
                return False
            try:
                self.midi(a, b, counted=True, dry=True, cancel=cancel)
            except TooBigPlain:
                return False
            now = self._carries(make=False)  # looked up again: another sound may have started
            if now is None or self.piece_start(b)[1] not in now:  # chain broke: no hand-over
                return False
        return True

    def _walk_group(self, group, runs, t_pre, t_copy, t_on, floor, f_pre, f_copy, f_on, use, cancel, from_file,
                    tally):
        """Walks the tracks of `group` for the piece: (rows, pending copies, held count); None when stopped."""
        lm, loop = self.lm, _loop()
        opn = np.zeros(midi_piece.QS, np.int64)
        got, pend, copies = [], {}, 0
        evs = runs.views if runs is not None else _NO_EVENTS
        with open(lm.path, "rb") if from_file else _NoFile() as f:
            for j, c, k, lo, hi in group:
                if cancel is not None and cancel.is_set():  # stopped: let go now
                    return None
                if runs is not None:
                    runs.last_track = j == group[-1][0]
                t = lm.tracks[j]
                skip = lm.skip_of(j)
                cnt, vel = np.zeros(midi_piece.QS, np.int64), np.full(midi_piece.QS, 64, np.int64)
                ontk = np.full(midi_piece.QS, -1, np.int64)
                ends = np.full(midi_piece.QS, -1, np.int64)
                e0, e1 = int(t.cp_ent[c]), int(t.cp_ent[c + 1])
                qs = t.e_q[e0:e1].astype(np.int64)
                cnt[qs], vel[qs], ends[qs] = t.e_cnt[e0:e1], t.e_vel[e0:e1], t.e_end[e0:e1]
                lanes, counts = lm.hidden_open(j, lo)  # hidden notes sounding here are not struck
                if len(lanes):
                    np.subtract.at(cnt, np.asarray(lanes, np.int64), np.asarray(counts, np.int64))
                    np.maximum(cnt, 0, out=cnt)
                mask = int(self.masks[j])
                if mask:  # muted channels' notes are not struck
                    cnt[((mask >> _QS_CHANS) & 1) == 1] = 0
                cnt[_QS_HIGH] = 0
                if hi - lo > COUNTED_SLICE:  # huge stretch: walked a slice at a time (memory)
                    body = self._walk_sliced(f, j, c, k, f_pre, f_copy, cnt, vel, ontk, f_on, opn, floor, runs, loop,
                                             cancel)
                    if cancel is not None and cancel.is_set():
                        return None
                    body = self._moved(body, f_pre, t_pre, f_copy)
                    w, b, out = len(body), None, None
                else:
                    b = self._read(f, j, lo, hi)
                    sk = skip[(skip >= lo) & (skip < hi)]
                    out = np.zeros(len(b) + len(b) * 2 // 3 + 64, np.uint8)
                    if runs is not None:
                        evs = runs.room(len(b) // 3 + 1)
                    # waits count from t_pre: held notes / controllers are written before it
                    # walk runs in file ticks; copied waits are rewritten in shown ticks (_moved)
                    w, _, bad = loop(b, lo, int(t.cp_tick[c]), int(t.cp_run[c]), f_pre, f_copy, sk, cnt, vel, ontk,
                                     mask, int(self.newch[j]), f_pre, out, f_on, opn, int(self.tport[j]), floor, *evs)
                    if runs is not None:
                        runs.took()
                    body = None
                if self.shown.on:  # note-on ticks of notes begun before the piece, as shown
                    ontk = np.where(ontk >= 0, self.shown.shown(np.maximum(ontk, 0)), -1)
                held = np.flatnonzero(cnt > 0)
                if use is not None and len(held):  # handed over by the piece before: not searched track by track
                    nc = int(self.newch[j])
                    pcs = int(self.tport[j]) * 16 + (np.full(len(held), nc, np.int64) if nc >= 0 else held >> 8)
                    held = held[~use[pcs]]
                if not w and not len(held):
                    continue
                copies += int(cnt[held].sum())
                # copies keep their own note-ons under HELD_EXACT_MOST; one count for all groups (per group: up to 64x
                # the work)
                own = None
                if tally.add(int(cnt[held].sum())) <= HELD_EXACT_MOST:
                    own = self._held_copies(f, j, c, b, lo, None if b is None else sk, cnt, held, vel, floor, t_pre,
                                            mask)
                if body is None:  # own small copy, so the walk's buffer and the read can be freed
                    body = self._moved(out[:w].tobytes(), f_pre, t_pre, f_copy)
                del out, b
                got.append([j, body, None, None, None, None])
                pend[j] = (c, held, cnt[held], vel[held], ontk[held], ends[held], own)
        if runs is not None and runs.slabs is not None:  # finish this thread's own batches
            runs.done()
        return got, pend, copies

    def midi(self, f0, f1, counted=False, dry=False, cancel=None):
        """The piece f0 .. f1 (frames) as (MIDI bytes, frames to drop at its start); (None, 0) = silence or stopped.
        counted: stacked note copies with counts (Merlin); dry: only the hand-over kept; cancel: threading.Event."""
        if cancel is not None and cancel.is_set():
            return None, 0
        lm = self.lm
        if self.shown.on:  # moved ticks: plain pieces only
            counted = False
        t_copy = self.tick_at(f1 + int(POST_S * RATE))
        t0, t_pre = self.piece_start(f0)
        # floor never after t_pre: a later floor gives a negative wait, and _vlq loops forever
        floor = min(t_pre, self.tick_at(max(0, min(f0, self.last) - int(HELD_PRE * RATE))))
        t_on = self.tick_at(f1)  # past it only the offs of notes still open
        f_pre, f_copy, f_on = self._f_lo(t_pre), self._f_hi(t_copy), self._f_hi(t_on)  # file ticks
        # own shapes are unordered against counted notes: those pieces go plain
        runs = None
        can = counted and not len(self.own) and floor < t_pre
        lead = can and not dry and t_pre not in self._carries() and t_pre not in self._led
        if lead and self._held_guess(t_pre) > HELD_EXACT_MOST:
            self._led.add(t_pre)
            self.lead_way = self._lead_up(f0, t_pre, cancel)  # for checks
            if cancel is not None and cancel.is_set():
                self._led.discard(t_pre)  # tried again when wanted again
                return None, 0
        if can:
            runs = _Runs(self, floor, t_pre, t_copy, reorder=counted != "keep order")
            runs.dry = dry
        self.counted_way = "plain" if runs is None else counted  # which way the last piece went (for checks)
        carry, use = None, None  # notes still sounding at t_pre, handed over by the piece before (_Runs._carry)
        if runs is not None:
            got_c = self._carries().get(t_pre)
            if got_c is not None:
                use = got_c["pcs"] & ~runs.pedal
                keep = use[got_c["pk"] >> 7]
                carry = {k: (v[keep] if isinstance(v, np.ndarray) and k != "pcs" else v) for k, v in got_c.items()}
            t_next = self.piece_start(f1)[1]  # where the next piece starts early
            if t_pre < t_next <= t_on:
                runs.carry_at, runs.carry_f = t_next, f1
        self.carried_way = carry is not None  # for checks
        got = []
        pend = {}  # track -> (checkpoint, held places, counts, velocities, newest note-on ticks, ends, own copies)
        copies = 0
        from_file = any(lm.tracks[j].data is None for j in self.playing)
        if from_file and not self._same_file():  # file changed on disk: playing stops
            raise SynthError("load.file_changed")
        todo = []  # tracks with something in the piece: (track, checkpoints c .. k, bytes lo .. hi)
        for j in self.playing:
            t = lm.tracks[j]
            if t.last_tick < f_pre or (t.notes and t.first > f_copy and not len(t.c_tick)):
                continue
            # the checkpoint before t_pre: one on t_pre could sit amid that tick's events, losing their order
            c = max(0, int(np.searchsorted(t.cp_tick, f_pre, "left")) - 1)
            k = int(np.searchsorted(t.cp_tick, f_copy, "right"))
            todo.append((j, c, k, int(t.cp_off[c]), int(t.cp_off[k]) if k < len(t.cp_off) else int(t.limit)))
        stop = _Stop(cancel)  # set too when a walk or merge fails: the others end
        at = (t_pre, t_copy, t_on, floor, f_pre, f_copy, f_on, use, stop, from_file, _Tally())
        # counted: tracks walked on several cores, groups of neighbours joined back in track order
        groups = _groups(todo, WALK_GROUPS * WALK_WORKERS) if runs is not None and WALK_WORKERS > 1 else [todo]
        if len(groups) > 1:
            parts = runs.fork(len(groups), t_pre, t_copy, sum(e[4] - e[3] for e in todo))
            once = [_Once(self._walk_group, g, p, *at) for g, p in zip(groups, parts)]
            walks = []
            try:
                for o in once:
                    walks.append(_walk_pool().submit(o))
            except RuntimeError as e:
                if _closing(e):  # program closing: the pool takes no more
                    stop.set()
                    return None, 0
                # no thread to be had: the rest walk here; _Once makes a queued one run only once
                walks += [_ran(o) for o in once[len(walks):]]
            walked = runs.join(parts, walks, stop)
            del parts, walks, once
        else:
            walked = [self._walk_group(todo, runs, *at)]
        if any(w is None for w in walked):  # stopped
            return None, 0
        for g, p, n in walked:
            got += g
            pend.update(p)
            copies += n
        del walked
        with open(lm.path, "rb") if from_file else _NoFile() as f:
            if lead and copies > HELD_EXACT_MOST and t_pre not in self._led:  # the index guessed fewer copies: lead up
                # now, then make the piece again
                self._led.add(t_pre)
                del got, pend
                self.lead_way = self._lead_up(f0, t_pre, cancel)
                if cancel is not None and cancel.is_set():
                    self._led.discard(t_pre)
                    return None, 0
                return self.midi(f0, f1, counted, cancel=cancel)
            merged = None
            if 0 < copies <= HELD_EXACT_MOST:  # paired across all tracks, as a whole render does
                merged = self._merged_copies(f, pend, floor, t_pre)
            if merged is not None:
                for e in got:
                    e[2:] = list(merged.pop(e[0], self._NONE)) + [None]
                # place looked up once: playing.index per track grew with tracks squared
                place = {j: i for i, j in enumerate(self.playing)}
                for j in sorted(merged, key=place.__getitem__):  # tracks sounding here with nothing else of their own
                    got.append([j, b"", *merged[j], None])
                got.sort(key=lambda e: place[e[0]])
            for e in got:
                if e[2] is not None:
                    continue
                j = e[0]
                c, held, cn, vl, ot, en, own = pend[j]
                if copies <= HELD_EXACT_MOST:  # each track's own copies, at their own note-ons
                    e[2:] = [*own, None]
                else:  # over HELD_EXACT_MOST: one tick per key, at its newest note-on
                    start = ot.copy()
                    old = start < 0  # began before the checkpoint
                    if old.any():
                        start[old] = self._held_starts(f, j, c, held[old], en[old], floor)
                    e[2:] = [np.maximum(start, floor), held, vl, cn]
            sysex = {}  # port -> [(tick, track order, bytes)]
            for n, j in enumerate(self.playing):
                for tk, ev in self._sysex(f, j):
                    tk = int(self.shown.shown(int(tk)))
                    if tk < t_pre:
                        sysex.setdefault(int(self.tport[j]), []).append((tk, n, ev))
        origin = min([t0] + [int(g[2].min()) for g in got if len(g[2])])
        if carry is not None and len(carry["tick"]):
            origin = min(origin, max(floor, int(carry["tick"].min())))
        glides = {}
        if self._porta():
            struck = [(e[2], self._gslots(e[0])[e[3]]) for e in got if len(e[2])]
            if carry is not None:
                pk = carry["pk"].astype(np.int64)
                struck.append((carry["tick"], (pk >> 7) << 8 | pk & 127))
            glides = self._glides(t_pre, struck)
        counted_tracks = []
        if runs is not None:
            # a SysEx copied, or a held copy on t_pre whose order matters: this piece goes plain
            at_pre = [e[0] for e in got if len(e[2]) and runs.clash_at(e[0], e[2], e[3], e[4], t_pre)]
            if runs.sysex or at_pre:
                self.counted_why = ("sysex" if runs.sysex else "held at t_pre", at_pre[:5])  # (for checks)
                if dry:  # no hand-over from here: the lead-up stops
                    return None, 0
                if self.bytes_in(f0, f1) > PIECE_MOST:  # sized for counted notes: plain would take GBs
                    raise TooBigPlain()
                return self.midi(f0, f1, cancel=cancel)
            if carry is not None:
                runs.carried(carry, floor)
            for e in got:  # held copies too, in track order
                if len(e[2]):
                    runs.held(e[0], e[2], e[3], e[4], e[5])
                    e[2:] = [_EMPTY, _EMPTY, _EMPTY, None]
            got = [e for e in got if e[1]]  # a track with only its notes left: none of its own
            counted_tracks = runs.tracks(Retime(self.own, origin, t_copy))
            if counted_tracks is None:  # offs before ons would pair differently: keep the tracks' order
                return self.midi(f0, f1, counted="keep order", dry=dry, cancel=cancel)
            if dry:
                return None, 0
        rows = self._setup(origin)  # state where the piece begins, then every change up to t_pre
        replay = self._replay(origin, t_pre)
        for port, evs in glides.items():  # the file's own glide wins
            replay[port] = sorted(evs + replay.get(port, []), key=lambda e: e[0])
        moved = {}
        own = self.own.tracks(origin, t_pre, t_copy, self.file_ports, moved)
        if not got and not own and not counted_tracks:
            return None, 0
        ports = sorted(set(rows) | set(sysex) | set(replay))
        # runs to t_copy: Merlin lets every note go at the file's end; BASSMIDI plays nothing on its last tick
        count = 1 + len(ports) + len(got) + len(own) + len(counted_tracks)
        # every track rewritten in frames at one tempo: no clock drift
        rt = Retime(self.own, origin, t_copy)  # each track goes straight onto buf
        buf = PieceMidi(b"MThd" + (6).to_bytes(4, "big") + (1).to_bytes(2, "big") + min(65535, count).to_bytes(2, "big")
                        + FRAME_PPQ.to_bytes(2, "big"))
        buf += rt.tempo_track()
        for port in ports:  # each port's set-up first: SysEx in order, then every channel's state
            head = bytearray(b"\x00\xff\x21\x01" + bytes([port]))
            for _, _, ev in sorted(sysex.get(port, ()), key=lambda e: e[:2]):
                head += b"\x00" + ev
            for s, d1, d2 in rows.get(port, ()):
                head += bytes([0, s, d1]) + (b"" if (s & 0xF0) in (0xC0, 0xD0) else bytes([d2]))
            last = origin
            for tk, s, d1, d2 in replay.get(port, ()):
                head += _vlq(tk - last) + bytes([s, d1]) + (b"" if (s & 0xF0) in (0xC0, 0xD0) else bytes([d2]))
                last = tk
            head += b"\x00\xff\x2f\x00"
            rt.append(buf, head)
        got.reverse()  # popped from the end: each body is freed once in buf
        while got:
            j, body, start, held, vel, cnt = got.pop()
            nc = int(self.newch[j])
            head = bytearray(b"\x00\xff\x21\x01" + bytes([int(self.tport[j])]))
            last = origin
            order = np.argsort(start, kind="stable")
            if cnt is None:  # each copy where it began
                if len(order):
                    mem = np.zeros(13 * len(order) + 16, np.uint8)
                    w, last = _held_loops()[1](start[order], held[order], vel[order], nc, origin, mem)
                    head += mem[:w].tobytes()
                    del mem
                last = int(last)
            else:
                for i in order.tolist():  # a key's copies together, at its newest note-on
                    q = int(held[i])
                    ch = nc if nc >= 0 else q >> 8
                    on = bytes([0x90 | ch, q & 255, max(1, int(vel[i]))])
                    head += _vlq(int(start[i]) - last) + on + (b"\x00" + on) * (int(cnt[i]) - 1)
                    last = int(start[i])
            # the copy's first wait counts from t_pre: write the gap from the last held note to t_pre first
            head += _vlq(t_pre - last) + b"\xff\x01\x00"
            if self.sysex:  # 31-EDO: a GM / GS reset wipes our tuning, so it is sent again after it
                body = _retuned(body, int(self.tport[j]), self.sysex)
            rt.append(buf, head, body, b"\x00\xff\x2f\x00")
            del body
        if counted_tracks:
            runs.write(buf, counted_tracks)
        for c in own:
            rt.append(buf, memoryview(c)[8:])
        if self._speeds is None:
            self._speeds = {}
            if self._has(76):
                tick, code = self._controls(-1, FAR)
                at = np.flatnonzero(((code & 0xF0) == 0xB0) & (code >> 8 & 127 == 76))
                self._speeds = vibrato_speeds(self.own.frames(tick[at]), code[at])
        buf.lfo_phases = lambda block: rt.lfo_phases(lambda at, b: self._swings_at(at, b, moved), block)
        return buf, f0 - rt.zero

    def bass_events(self):
        raise NotImplementedError("BASSMIDI pieces of a loaded MIDI: PLAN.md L4")


class TooBigPlain(Exception):
    """A counted-size piece that has to go plain: ahead_pieces.card_piece cuts it to plain sizes."""


class _NoFile:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False


# Empty piece_track arguments (bars, bar_ch, ev_key, ev_sig, nev) for a piece that isn't counted.
_NO_EVENTS = (np.zeros(0, np.int64), np.zeros(256, np.uint8), np.zeros(0, np.int64), np.zeros(0, np.uint8),
              np.zeros(2, np.int64))
_EMPTY = np.zeros(0, np.int64)
COUNTED_BATCH = 4 << 20  # notes gathered before they're sorted + folded
SORT_WORKERS = max(1, min(8, (os.cpu_count() or 2) - 2))  # threads sorting / merging counted batches
_POOL = []


def _sort_pool():
    if not _POOL:
        from concurrent.futures import ThreadPoolExecutor
        _POOL.append(ThreadPoolExecutor(SORT_WORKERS, thread_name_prefix="counted sort"))
    return _POOL[0]


WALK_BATCH = 1 << 20  # notes a walking thread gathers before it sorts them
WALK_SLICE = 2 << 20  # bytes of a big track walked at a time, so its notes fit a batch
SLAB_BYTES = 64 << 20  # about this many bytes of tracks per time slab
SLABS_MOST = 256
WALK_GROUPS = 8  # groups the tracks are cut into; a finished group merges while the rest are walked
WALK_WORKERS = max(1, min(8, (os.cpu_count() or 2) // 2))  # threads walking a counted piece's tracks: half the cores
_WALKERS = []


def _walk_pool():
    """The walking pool, its own: walkers wait for sorting jobs, never the reverse."""
    if not _WALKERS:
        from concurrent.futures import ThreadPoolExecutor
        _WALKERS.append(ThreadPoolExecutor(WALK_WORKERS, thread_name_prefix="counted walk"))
    return _WALKERS[0]


class _Stop:
    """Stop sign for a piece's walking threads: the caller's cancel, or set when one of them fails."""

    def __init__(self, cancel):
        self.cancel, self.own = cancel, threading.Event()

    def is_set(self):
        return self.own.is_set() or (self.cancel is not None and self.cancel.is_set())

    def set(self):
        self.own.set()


class _Tally:
    """Thread-safe count shared by a piece's walking threads."""

    def __init__(self):
        self.n, self.lock = 0, threading.Lock()

    def add(self, n):
        with self.lock:
            self.n += n
            return self.n


class _Once:
    """Runs a job once, whoever calls it; later calls get the same answer or error."""

    def __init__(self, fn, *args):
        self.fn, self.args, self.lock, self.got = fn, args, threading.Lock(), None

    def __call__(self, *more):
        with self.lock:
            if self.got is None:
                try:
                    self.got = (self.fn(*self.args, *more), None)
                except BaseException as e:
                    self.got = (None, e)
                self.args = None
        if self.got[1] is not None:
            raise self.got[1]
        return self.got[0]


def _ran(job):
    """Runs job() now and returns it as a finished pool Future."""
    from concurrent.futures import Future
    f = Future()
    try:
        f.set_result(job())
    except BaseException as e:
        f.set_exception(e)
    return f


def _closing(e):
    """Whether a pool's RuntimeError means it is shut down, not out of threads."""
    return "shutdown" in str(e)


def _groups(todo, most):
    """todo rows cut into about `most` neighbouring groups of similar bytes (at least WALK_SLICE)."""
    size = max(WALK_SLICE, sum(e[4] - e[3] for e in todo) // most + 1)
    out, cur, have = [], [], 0
    for e in todo:
        cur.append(e)
        have += e[4] - e[3]
        if have >= size:
            out.append(cur)
            cur, have = [], 0
    if cur:
        out.append(cur)
    return out


def _merged(a, b):
    """Merges two sorted, folded batches into one; a's runs first on equal keys."""
    (ak, asg, ac), (bk, bsg, bc) = a, b
    size = len(ak) + len(bk)
    ok, osg, oc = np.empty(size, np.int64), np.empty(size, np.uint8), np.empty(size, np.int64)
    got = _counted_loops()[1](ak, asg, ac, len(ak), bk, bsg, bc, len(bk), ok, osg, oc)
    if got < size // 2:  # copy, so the big arrays can be freed
        return ok[:got].copy(), osg[:got].copy(), oc[:got].copy()
    return ok[:got], osg[:got], oc[:got]


class _Batches:
    """Counted notes gathered a batch at a time, sorted + folded, kept in order in `stack` (oldest first)."""

    def __init__(self, bars, bar_ch, bits, busy_most):
        self.bars, self.bar_ch, self.bits, self.busy_most = bars, bar_ch, bits, busy_most
        self.cap, self.n = COUNTED_BATCH, 0
        self.k = self.s = self.c = None
        self.nev = np.zeros(2, np.int64)
        self.stack = []  # sorted lists or their jobs, oldest first
        self.t = None  # the sort's spare lists, kept by a walking thread
        self.sysex = False
        self.slabs = None  # this walker's entry in each time slab
        self.passed_to = 0  # slabs said whole so far
        self.last_track = False  # set on the group's last track: slabs behind it are whole

    def _new(self):
        # empty: the walk fills keys + velocities; took() / held() fill the counts
        self.k = np.empty(self.cap, np.int64)
        self.s = np.empty(self.cap, np.uint8)
        self.c = np.empty(self.cap, np.int64)

    @property
    def views(self):
        if self.k is None:
            self._new()
        return self.bars, self.bar_ch, self.k[self.n:], self.s[self.n:], self.nev

    def room(self, need):
        """Room for `need` more events (at most a track's bytes // 3); returns piece_track's arguments."""
        if self.k is None:
            self.cap = max(self.cap, need)
            self._new()
        elif self.n + need > self.cap:
            self.flush()
            if need > self.cap:
                self.cap = need
                self._new()
        self.nev[:] = 0
        return self.views

    def took(self):
        """After piece_track: counts the events it put in, one each."""
        got = int(self.nev[0])
        self.c[self.n:self.n + got] = 1
        self.n += got
        self.sysex |= bool(self.nev[1])

    def flush(self):
        """Sorts + folds the batch (on a sorting thread, or here for a walker) and pushes it on the stack."""
        if not self.n:
            return
        sort, _, _, _ = _counted_loops()
        n, k, s, c, bits = self.n, self.k, self.s, self.c, self.bits
        self.n = 0
        if self.busy_most is None:
            # walkers sort here: the pool made them wait; their lists are reused, fresh ones cost as much as the walk
            if self.t is None or len(self.t[0]) < n:
                self.t = np.empty(self.cap, np.int64), np.empty(self.cap, np.uint8), np.empty(self.cap, np.int64)
            m = sort(k, s, c, n, *self.t, bits)
            # cut at the slab ticks; each stretch goes onto its slab's stack
            at = [0] + np.searchsorted(k[:m], self.cuts).tolist() + [m]
            with self.lock:
                for e, a, b in zip(self.slabs, at, at[1:]):
                    if b > a:
                        if e.whole:
                            raise RuntimeError("counted notes for a slab said whole")
                        e.stack.append((k[a:b].copy(), s[a:b].copy(), c[a:b].copy()))
                        _tier(e.stack)
            return

        def job():
            m = sort(k, s, c, n, np.empty(n, np.int64), np.empty(n, np.uint8), np.empty(n, np.int64), bits)
            return k[:m].copy(), s[:m].copy(), c[:m].copy()
        # sorted on other cores while the walk goes on
        job = _Once(job)  # run once: the pool may still run a job it refused
        try:
            self.stack.append(_sort_pool().submit(job))
        except RuntimeError:  # program closing: the pool refuses, so run it here
            self.stack.append(job())
        self._new()
        _tier(self.stack)
        busy = [f for f in self.stack if not isinstance(f, tuple) and not f.done()]
        if len(busy) > self.busy_most:  # most unsorted batches held at once (memory)
            busy[0].result()


    def passed(self, tick):
        """Every note still to come is at tick or later: slabs wholly before it are whole for this group."""
        upto = int(np.searchsorted(self.bounds, tick, "right"))
        if upto > self.passed_to:
            self.flush()
            with self.lock:
                for e in self.slabs[self.passed_to:upto]:
                    e.whole = True
            self.passed_to = upto

    def done(self):
        """Group walked: last batch sorted, its slabs whole, lists freed."""
        self.flush()
        with self.lock:
            for e in self.slabs:
                e.whole = True
        self.k = self.s = self.c = self.t = None


class _Slab:
    """One group's sorted batches in one time slab; whole = nothing more will come."""
    __slots__ = ("whole", "stack")

    def __init__(self):
        self.whole, self.stack = False, []


def _settled(st):
    """Stack of sorted batches as one list (None if empty): waits for the jobs, then merges newest and smallest first
    (all at once held every list twice)."""
    from concurrent.futures import FIRST_COMPLETED, wait
    while True:
        busy = _tier(st)
        if not busy:
            break
        wait(busy, None, FIRST_COMPLETED)  # waits on running jobs only: with finished ones too, it never slept
    parts = [f if isinstance(f, tuple) else f.result() for f in st]
    while len(parts) > 1:
        b = parts.pop()
        parts[-1] = _merged(parts[-1], b)
        del b
    st[:] = parts
    return parts[0] if parts else None


def _tier(st):
    """Merges ready neighbours (the later at least half the earlier's size) on another core, so merged lists stay small
    in memory; never waits on a job. Returns the jobs still running."""
    i = len(st) - 2
    while i >= 0:
        a, b = st[i], st[i + 1]
        if (isinstance(a, tuple) or a.done()) and (isinstance(b, tuple) or b.done()):
            a = st[i] = a if isinstance(a, tuple) else a.result()
            b = st[i + 1] = b if isinstance(b, tuple) else b.result()
            if 2 * len(b[0]) >= len(a[0]):
                try:
                    st[i:i + 2] = [_sort_pool().submit(_merged, a, b)]
                except RuntimeError:  # pool closing: merge here instead
                    st[i:i + 2] = [_merged(a, b)]
        i -= 1
    return [f for f in st if not isinstance(f, tuple) and not f.done()]


COUNTED_SLICE = 8 << 20  # bytes of a track walked at a time (checkpoints are at most 0.5 MB apart)
CARRY_ENDED_S = (5.0, 2.0, 1.0, 0.5, 0.25, 0.0)  # seconds of ended notes carried into the next piece (release tails),
# longest first
CARRY_ROWS_MOST = 16 << 20  # fewer carried when the rows would pass this (19 bytes each, ~300 MB)
RELEASE_SPARE_S = 0.1  # extra seconds carried past the longest soundfont release (walls start pieces 0.02 s early)


_PAIRING_CCS = np.array([64, 66, 120, 123, 124, 125, 126, 127])  # controllers that pair note offs: sustain, sostenuto,
# all off, modes
_PAST_LOCK = threading.Lock()
PASTS_KEPT = 64  # places a song's controllers are kept summed up at


def _pairs_oddly(code):
    """Controller events whose note-off pairing counting can't follow (bit 2)."""
    d1 = (code >> 8) & 127
    pressed = ~np.isin(d1, (64, 66)) | (((code >> 16) & 127) >= 64)
    return ((code & 0xF0) == 0xB0) & np.isin(d1, _PAIRING_CCS) & pressed


def _quiet_spans(tick, code):
    """(port + channels, first ticks, ticks after) of the stretches where CC 7 x CC 11 is under DIP_LEVEL."""
    d1 = (code >> 8) & 127
    i = np.flatnonzero(((code & 0xF0) == 0xB0) & ((d1 == 7) | (d1 == 11) | (d1 == _RESET)))
    pc = ((code[i] >> 24) & 15) * 16 + (code[i] & 15)
    out = [(np.zeros(0, np.int64),) * 3]
    for p in np.unique(pc).tolist():
        j = i[pc == p]
        t, n, v = tick[j], d1[j], (code[j] >> 16) & 127
        pos, level = np.arange(len(j)), 1
        for cc, start in ((7, 100), (11, 127)):
            mine = (n == cc) | (cc == 11) & (n == _RESET)  # a reset puts CC 11 back to 127, never CC 7
            last = np.maximum.accumulate(np.where(mine, pos, -1))
            level = level * np.where(last >= 0, np.where(n[last] == _RESET, 127, v[last]), start)
        low = level < DIP_LEVEL
        keep = np.append(t[1:] != t[:-1], True)  # a tick's last event counts
        t, low = t[keep], low[keep]
        turn = np.flatnonzero(np.diff(np.concatenate([[False], low])))  # down, up, down...
        a = t[turn[::2]]
        b = np.append(t[turn[1::2]], [FAR] * (len(turn) & 1))
        out.append((np.full(len(a), p, np.int64), a, b.astype(np.int64)))
    return tuple(np.concatenate(x) for x in zip(*out))


def _rpn_walk(n, v):
    """One channel's RPN / NRPN events (n controllers, v values) -> at, kind (True = RPN), msb, lsb, end: the places in
    force, their selection, and end = (kind or None, MSB place, LSB place, other kind's last place); places -1 =
    none."""
    pos = np.arange(len(n))
    picks = np.isin(n, (98, 99, 100, 101))
    rpn = n >= 100

    def latest(where):  # each event's last match in `where` up to it; -1 = none
        return np.maximum.accumulate(np.where(where, pos, -1)) if len(pos) else pos
    pick = latest(picks)
    kind = np.where(pick >= 0, rpn[pick], False)
    before = latest(picks & (np.r_[False, kind[:-1]] != rpn) | picks & (np.r_[-1, pick[:-1]] < 0))  # where the run of
    # one kind's selections began: the other kind forgets MSB and LSB
    msb, lsb = latest(picks & (n % 2 == 1)), latest(picks & (n % 2 == 0))
    msb, lsb = np.where(msb >= before, msb, -1), np.where(lsb >= before, lsb, -1)
    ok = ~picks & (pick >= 0) & (msb >= 0) & (lsb >= 0)
    ok &= ~((v[msb] == 127) & (v[lsb] == 127))
    at = np.flatnonzero(ok)
    param = (kind[at].astype(np.int64) << 14 | v[msb[at]] << 7 | v[lsb[at]])
    _, k = np.unique((param << 1 | (n[at] == 38))[::-1], return_index=True)
    k = np.sort(len(at) - 1 - k)
    at, param = at[k], param[k]
    if len(at):
        u, inv = np.unique(param, return_inverse=True)
        newest = np.zeros(len(u), np.int64)
        np.maximum.at(newest, inv, at)
        o = np.lexsort((at, newest[inv]))
        at = at[o]
    end = (None, -1, -1, -1)
    if len(pos) and pick[-1] >= 0:
        first = int(before[-1])
        end = (bool(kind[-1]), int(msb[-1]), int(lsb[-1]), int(pick[first - 1]) if first > 0 else -1)
    return at, kind[at], msb[at], lsb[at], end


def rpn_settings(ch, n, v):
    """One channel's RPN / NRPN events -> [(place, rows)] restoring the same state; rows are (status, controller,
    value)."""
    if not len(n):
        return []
    pick = lambda k, a, b: [(0xB0 | ch, 101 if k else 99, a), (0xB0 | ch, 100 if k else 98, b)]
    at, kind, msb, lsb, (now, m, l, _) = _rpn_walk(n, v)
    out, was = [], None
    for i, k, a, b in zip(at.tolist(), kind.tolist(), v[msb].tolist(), v[lsb].tolist()):
        if (k, a, b) != was:
            was = (k, a, b)
            out.append((i, pick(k, a, b)))
        out[-1] = (i, out[-1][1] + [(0xB0 | ch, int(n[i]), int(v[i]))])
    if now is not None and m >= 0 and l >= 0:
        out.append((max(m, l), pick(now, int(v[m]), int(v[l]))))
    elif out:
        out.append((len(n) - 1, pick(True, 127, 127)))  # RPN null (127, 127) after the last setting, as GM advises
    return out


def rpn_rows(ch, n, v):
    """Rows from rpn_settings, without their places."""
    return [r for _, rows in rpn_settings(ch, n, v) for r in rows]


def _still_matters(code):
    """Places (in order) of the codes _channel_rows can still read: each port + channel's last of every controller,
    bend, pressure and instrument, the banks before it, RPN / NRPN values with their selections, and the selection in
    force."""
    if not len(code):
        return np.zeros(0, np.int64)
    st, d1 = code & 0xF0, (code >> 8) & 127
    cc = st == 0xB0
    chan = code >> 24 << 4 | (code & 15)
    pos = np.arange(len(code))
    rpn = cc & np.isin(d1, _RPN)

    def last(where):
        i = pos[where]
        _, k = np.unique((chan[i] << 8 | np.where(cc[i], d1[i], 200 + (st[i] >> 4)))[::-1], return_index=True)
        return i[len(i) - 1 - k]
    keep = [last(~rpn)]
    r = pos[rpn]
    for c in np.unique(chan[r]).tolist():
        i = r[chan[r] == c]
        at, _, msb, lsb, end = _rpn_walk(d1[i], code[i] >> 16 & 127)
        keep.append(i[np.unique(np.concatenate([at, msb, lsb, [p for p in end[1:] if p >= 0]])).astype(np.int64)])
    prog = keep[0][st[keep[0]] == 0xC0]
    if len(prog):
        before = np.full(int(chan.max()) + 1, -1, np.int64)
        before[chan[prog]] = prog
        keep.append(last(cc & np.isin(d1, _BANK) & (pos < before[chan])))
    return np.unique(np.concatenate(keep))


def _counted_loops():
    from files import speed
    fast = speed.loops()
    if fast is not None:
        return fast.piece_runs_sort, fast.piece_runs_merge, fast.piece_counted_track, fast.piece_order_ok
    return midi_piece.runs_sort_fold, midi_piece.runs_merge, midi_piece.counted_track, midi_piece.order_ok


def _open_loop():
    from files import speed
    fast = speed.loops()
    return fast.piece_open_at if fast is not None else midi_piece.open_at


class _Runs(_Batches):
    """A piece's notes from all tracks as sorted, folded stacks with counts; notes on a port + channel with a controller
    at their tick keep the tracks' order."""

    def __init__(self, song, base_t, t_pre, t_copy, reorder=True):
        self.song, self.base = song, base_t
        tick, code = song._controls(t_pre, t_copy + 1)
        pc = ((code >> 24) & 15) * 16 + (code & 15)
        self.bars = np.unique((tick << 8) | pc).astype(np.int64)
        self.bar_ch = np.zeros(256, np.uint8)
        self.bar_ch[np.unique(pc)] = 1
        # Bit 2: offs not sorted before ons at a tick. Set on all channels if asked, else on channels that pressed a
        # pedal, all-notes-off or a mode change (their offs pair oddly). A pedal let go (< 64) doesn't count.
        _, self.pedal, top = song._past(t_copy + 1)  # port + channels never carried
        self.bar_ch[self.pedal] |= 2
        # CC 72 above 64 lengthens every release, as Kestrel does: 6e-5 s x (value - 64)^3.
        self.release_add = 6e-5 * max(0, top - 64) ** 3
        if not reorder:
            self.bar_ch |= 2
        self.carry_at = None  # tick where still-sounding notes pass to the next piece (midi())
        self.carry_f = None  # frame the next piece starts at
        self.dry = False  # lead-up piece: only the hand-over, no tracks written
        _Batches.__init__(self, self.bars, self.bar_ch, int(t_copy - base_t + 1).bit_length() + 16, 2 * SORT_WORKERS)

    def fork(self, groups, t_lo, t_hi, size):
        """One batch set per walking group; the ticks t_lo..t_hi are cut into time slabs, merged across groups once
        passed."""
        n = int(min(SLABS_MOST, max(1, size // SLAB_BYTES)))
        bounds = np.unique(np.linspace(t_lo, t_hi, n + 1)[1:-1].astype(np.int64))
        self.lock = threading.Lock()
        self.chains = [[_Slab() for _ in range(groups)] for _ in range(len(bounds) + 1)]
        parts = []
        for g in range(groups):
            part = _Batches(self.bars, self.bar_ch, self.bits, None)
            part.cap, part.lock, part.bounds, part.cuts = WALK_BATCH, self.lock, bounds, (bounds - self.base) << 16
            part.slabs = [chain[g] for chain in self.chains]
            parts.append(part)
        return parts

    def join(self, parts, walks, stop):
        """Runs _join; on any error stops and waits for the walks, frees every list, then re-raises."""
        from concurrent.futures import wait
        try:
            return self._join(parts, walks)
        except BaseException:
            stop.set()
            wait(walks)
            for p in parts:
                p.slabs = p.k = p.s = p.c = p.t = None
            for chain in self.chains or ():
                for e in chain:
                    e.stack = None
            self.chains, self.stack = None, []
            raise

    def _join(self, parts, walks):
        """Puts the walks' notes ahead of self.stack, in track order. Each slab is merged as soon as its groups are past
        it: kept apart to the end, a dense wall's piece held ~6 GB. Returns what the walks gave."""
        from concurrent.futures import FIRST_COMPLETED, wait
        while True:
            left = [w for w in walks if not w.done()]
            for w in walks:
                if w.done() and w.exception() is not None:  # raised at once, not after the other walks
                    raise w.exception()
            with self.lock:
                for chain in self.chains:
                    k = 0
                    while k < len(chain):
                        e = chain[k]
                        if e.whole:
                            while k + 1 < len(chain) and chain[k + 1].whole:
                                gone = chain.pop(k + 1)  # its walking job still holds it; its lists aren't kept here
                                e.stack += gone.stack
                                gone.stack = None
                            _tier(e.stack)
                        k += 1
            if not left:
                break
            wait(left, 0.1, FIRST_COMPLETED)
        gave = [w.result() for w in walks]  # a walk's error is raised here
        if any(len(chain) != 1 or not chain[0].whole for chain in self.chains):  # a walk stopped half-way
            return [None]
        self.sysex |= any(p.sysex for p in parts)
        for chain in self.chains:  # start every slab's last merges, then wait for each
            _tier(chain[0].stack)
        lists = [x for x in (_settled(chain[0].stack) for chain in self.chains) if x is not None]
        self.chains = None
        if lists:
            self.stack = [lists[0] if len(lists) == 1 else tuple(np.concatenate(col) for col in zip(*lists))] + self.stack
        del lists
        return gave

    def held(self, j, start, qs, vel, cnt):
        """Adds track j's held copies (ticks, channel x 256 + key, velocities, counts or None = one each), in write
        order."""
        song = self.song
        order = np.argsort(start, kind="stable")
        start, qs, vel = start[order], qs[order], vel[order]
        nc = int(song.newch[j])
        ch = np.full(len(qs), nc, np.int64) if nc >= 0 else qs >> 8
        pc = int(song.tport[j]) * 16 + ch
        on = (self.bar_ch[pc] & 2) == 0
        keys = ((start.astype(np.int64) - self.base) << 16) | (pc << 8) | ((qs & 255) << 1) | on
        n = len(keys)
        self.room(n)
        self.k[self.n:self.n + n] = keys
        self.s[self.n:self.n + n] = np.maximum(vel, 1)
        self.c[self.n:self.n + n] = 1 if cnt is None else cnt[order]
        self.n += n

    def _carry_backs(self):
        """How far back ended notes are carried, longest first: CARRY_ENDED_S, or up to the longest release that can
        still sound."""
        most = getattr(self.song, "release_s", None)
        if most is None:
            return CARRY_ENDED_S
        most = most + self.release_add + RELEASE_SPARE_S
        if most >= CARRY_ENDED_S[0]:
            return CARRY_ENDED_S
        return (most,) + tuple(b for b in CARRY_ENDED_S if b < most)

    def _carry(self, ak, asg, ac):
        """The notes still sounding at carry_at, as the synth pairs them (first in first out), saved for the piece
        starting there (song._carried). Port + channels with a pedal / all-notes-off, or a controller in the piece,
        aren't carried: the next piece finds theirs in its tracks."""
        take = np.zeros(len(ak), np.int64)
        lim = (self.carry_at - self.base) << 16
        song = self.song
        at_f = song.frame(self.carry_at)
        for back in self._carry_backs():  # also notes ended this long before: their release tails
            w = max(self.base, song.tick_at(max(0, at_f - int(back * RATE))))
            if _open_loop()(ak, asg, ac, len(ak), lim, (w - self.base) << 16, take) <= CARRY_ROWS_MOST:
                break
        pick = np.flatnonzero(take)
        carried = ~(self.pedal | ((self.bar_ch & 1) == 1))
        pick = pick[carried[(ak[pick] >> 8) & 255]]
        # fields: tick, port + channel x 128 + key, velocity (0 = off), count
        song._keep_carry({"at": self.carry_at, "f0": self.carry_f, "pcs": carried,
                          "tick": (ak[pick] >> 16) + self.base, "pk": ((ak[pick] >> 1) & 32767).astype(np.uint16),
                          "vel": asg[pick].copy(), "cnt": take[pick]})

    def carried(self, carry, floor):
        """The notes handed over by the piece before, added before held(), in the order that piece's synth paired them:
        note-ons (older than floor = at floor) and offs."""
        n = len(carry["tick"])
        if not n:
            return
        pk, vel = carry["pk"].astype(np.int64), carry["vel"]
        pc = pk >> 7
        is_on = vel > 0
        on = ((self.bar_ch[pc] & 2) == 0) & is_on
        tick = np.where(is_on, np.maximum(carry["tick"], floor), carry["tick"])
        keys = ((tick - self.base) << 16) | (pk << 1) | on
        self.room(n)
        self.k[self.n:self.n + n] = keys
        self.s[self.n:self.n + n] = vel
        self.c[self.n:self.n + n] = carry["cnt"]
        self.n += n

    def clash_at(self, j, start, qs, vel, t_pre):
        """True if a held copy starts after t_pre, or on it with a controller of its port + channel there, or with
        counted notes of its key there (any on a channel kept in order, else a note-on of another velocity). Call before
        held()."""
        at = start >= t_pre
        if not at.any():
            return False
        if (start > t_pre).any():
            return True
        nc = int(self.song.newch[j])
        q = qs[at].astype(np.int64)
        pc = int(self.song.tport[j]) * 16 + (np.full(len(q), nc, np.int64) if nc >= 0 else q >> 8)
        if np.isin((t_pre << 8) | pc, self.bars).any():
            return True
        ak, asg, _ = self.acc
        lo = int(np.searchsorted(ak, (t_pre - self.base) << 16))
        hi = int(np.searchsorted(ak, (t_pre - self.base + 1) << 16))
        if lo == hi:
            return False
        there = {}  # -1 = an off
        for k, s in zip((ak[lo:hi] & 0xFFFF).tolist(), asg[lo:hi].tolist()):
            there.setdefault(k >> 1, set()).add(s if k & 1 else -1)
        for p, key, v in zip(pc.tolist(), (q & 255).tolist(), np.maximum(vel[at], 1).tolist()):
            got = there.get((p << 8) | key)
            if got is None:
                continue
            if self.bar_ch[p] & 2 or (got - {-1, v}):
                return True
        return False

    @property
    def acc(self):
        """Everything folded so far as one sorted list: the batches merged, earlier tracks' runs first."""
        self.flush()
        got = _settled(self.stack)
        return got if got is not None else (np.zeros(0, np.int64), np.zeros(0, np.uint8), np.zeros(0, np.int64))

    ROWS = 1 << 22  # counted notes written at a time
    TURN = 1 << 19  # ticks turned into frames at a time, per thread

    def tracks(self, rt):
        """Ports the counted notes sit on, their ticks turned into frames via rt; None if the tick order would pair
        differently."""
        ak, asg, ac = self.acc
        self.k = self.s = self.c = None
        self.stack = []
        out = []
        if not len(ak):
            if self.carry_at is not None:  # nothing sounding: still hand over an empty carry
                self._carry(ak, asg, ac)
            return out
        _, _, write, ok = _counted_loops()
        if not ok(ak, asg, ac, len(ak), self.bar_ch):
            return None
        if self.carry_at is not None:
            self._carry(ak, asg, ac)
        if self.dry:
            return out
        # turned into frames in place, a stretch at a time on the other cores
        self.zero = int(rt.frames_at(np.array([rt.origin], np.int64))[0])  # frame of the first message
        base, zero = self.base, self.zero

        def turn(a):
            k = ak[a:a + self.TURN]  # changed in place, once only (_Once)
            fr = k >> 16
            fr += base
            fr = rt.frames_at(fr)
            fr -= zero
            np.maximum(fr, 0, out=fr)
            fr <<= 16
            k &= 0xFFFF
            ports = np.bincount(k >> 12, minlength=16)
            k |= fr
            return ports
        jobs = [_Once(turn, a) for a in range(0, len(ak), self.TURN)]
        try:
            for j in jobs:
                _sort_pool().submit(j)
        except RuntimeError:  # no thread free or closing: the rest runs here
            pass
        ports = sum(j() for j in jobs)  # each job's answer: waits, or runs here if no thread took it
        self._acc = ak, asg, ac
        return np.flatnonzero(ports).tolist()

    def write(self, buf, ports):
        """Appends each port's counted notes to buf as a track chunk, a stretch at a time; drops them after."""
        ak, asg, ac = self._acc
        self._acc = None
        write, n = _counted_loops()[2], len(ak)
        mem = np.empty(min(n, self.ROWS) * 32 + 16, np.uint8)
        for port in ports:
            at = len(buf)
            buf += b"MTrk\x00\x00\x00\x00" + _vlq(self.zero) + b"\xff\x21\x01" + bytes([port])
            last = 0  # frame of the port's last note written, relative to the first message
            for a in range(0, n, self.ROWS):
                b = min(n, a + self.ROWS)
                w, end = write(ak[a:b], asg[a:b], ac[a:b], b - a, port, -last, mem)
                if w:
                    buf += memoryview(mem)[:w]
                    last += int(end)
            buf += b"\x00\xff\x2f\x00"
            buf[at + 4:at + 8] = (len(buf) - at - 8).to_bytes(4, "big")


SYSEX_SCAN = 1 << 20  # bytes of a track searched for SysEx before its first note
_RPN = (6, 38, 98, 99, 100, 101)  # data entry, NRPN and RPN controllers, kept as groups
_BANK = (0, 32)
_RESET = 121  # reset all controllers
_RESETS = (1, 11, 64, 65, 66, 67)


def _channel_rows(code):
    """One port + channel's packed events -> the rows that set its state at a piece's start (LoadedSong._setup)."""
    st = code & 0xF0
    d1, d2 = (code >> 8) & 127, (code >> 16) & 127
    ch = int(code[0] & 15)
    cc = st == 0xB0
    reset = np.flatnonzero(cc & (d1 == _RESET))
    last_reset = int(reset[-1]) if len(reset) else -1
    pos = np.arange(len(code))
    resets = (cc & np.isin(d1, _RESETS)) | (st == 0xE0) | (st == 0xD0)
    live = ~(resets & (pos < last_reset)) & ~(cc & (d1 == _RESET))
    rows = []
    # instrument: bank before the last program change, the program, then the bank now
    prog = np.flatnonzero(st == 0xC0)
    bank_now = {b: np.flatnonzero(cc & (d1 == b)) for b in _BANK}
    if len(prog):
        p = int(prog[-1])
        for b in _BANK:
            before = bank_now[b][bank_now[b] < p]
            if len(before):
                rows.append((0xB0 | ch, b, int(d2[before[-1]])))
        rows.append((0xC0 | ch, int(d1[p]), 0))
    for b in _BANK:
        if len(bank_now[b]) and (not len(prog) or bank_now[b][-1] > prog[-1]):
            rows.append((0xB0 | ch, b, int(d2[bank_now[b][-1]])))
    # plain controllers, bend, pressure: last of each still in force; 84 (glide start) left out
    plain = live & ((cc & ~np.isin(d1, _RPN + _BANK + (84,))) | (st == 0xE0) | (st == 0xD0))
    idx = np.flatnonzero(plain)
    if len(idx):
        key = np.where(cc[idx], d1[idx], 200 + (st[idx] >> 4))
        _, first = np.unique(key[::-1], return_index=True)
        for i in idx[np.sort(len(idx) - 1 - first)].tolist():
            s = int(st[i])
            rows.append((s | ch, int(d1[i]), 0 if s == 0xD0 else int(d2[i])))
    # RPN / NRPN: last values, each with its selection, then the selection in force
    idx = np.flatnonzero(cc & np.isin(d1, _RPN))
    return rows + rpn_rows(ch, d1[idx], d2[idx])


# GM System On/Off and GS Reset as a file stores them: F0, a one-byte length, the data.
_SYSEX_RESETS = re.compile(rb"\xf0([\x00-\x7f])(?:\x7e[\x00-\x7f]\x09[\x01-\x03]|\x41[\x00-\x7f]\x42\x12\x40\x00\x7f)")


def _retuned(body, port, sysex):
    """The track's bytes with 31-EDO's tuning (sysex: {port: events}) sent again after each reset in it (user's
    rule)."""
    found = list(_SYSEX_RESETS.finditer(body))
    if not found:
        return body
    again = bytearray()
    for p in sorted(sysex):
        again += b"\x00\xff\x21\x01" + bytes([p])
        for ev in sysex[p]:
            again += b"\x00" + ev
    again += b"\x00\xff\x21\x01" + bytes([port])
    out, at = bytearray(), 0
    for m in found:
        end = m.start() + 2 + m.group(1)[0]
        out += body[at:end] + again
        at = end
    out += body[at:]
    return bytes(out)


def _sysex_before_notes(b):
    """Returns ([(tick, SysEx bytes)] before the first note-on, done); done False = b ended early, read more."""
    out, p, n, tick, run = [], 0, len(b), 0, 0
    b = bytes(b)
    while p < n:
        d = 0
        while p < n:
            c = b[p]
            p += 1
            d = (d << 7) | (c & 127)
            if c < 128:
                break
        tick += d
        if p >= n:
            return out, False
        s = b[p]
        if s in (0xF0, 0xF7):
            q, ln = p + 1, 0
            while q < n:
                c = b[q]
                q += 1
                ln = (ln << 7) | (c & 127)
                if c < 128:
                    break
            if q + ln > n:
                return out, False
            out.append((tick, b[p:q + ln]))
            p = q + ln
            continue
        if s == 0xFF:
            if p + 1 >= n:
                return out, False
            if b[p + 1] == 0x2F:
                return out, True
            q, ln = p + 2, 0
            while q < n:
                c = b[q]
                q += 1
                ln = (ln << 7) | (c & 127)
                if c < 128:
                    break
            p = q + ln
            continue
        if s & 0x80:
            run = s
            p += 1
        if run < 0x80:
            return out, True  # broken track: stop looking
        hi = run & 0xF0
        if hi == 0x90:
            if p + 1 >= n:
                return out, False
            if b[p + 1] > 0:
                return out, True  # first note: set-up ends here
        p += 1 if hi in (0xC0, 0xD0) else 2
    return out, False


def song_for(lm, own, muted=(), chain=()):
    """A LoadedSong when lm is given, else own."""
    return own if lm is None else LoadedSong(lm, own, muted, chain)


__all__ = ["LoadedSong", "song_for", "POST_S", "PRE", "Song"]
