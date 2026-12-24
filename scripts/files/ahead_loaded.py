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
over that stretch (-113..-164 dB), Shinki 4.5 s of music made in ~2 s."""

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
PRE_MOST = 64 << 20  # bytes the early start (PRE) writes at most: shorter in dense walls (Shinki 440 s: 0.5 s) ...
PRE_STEPS = (PRE, 0.5, 0.25, 0.1, 0.05, 0.02)  # ... trying these seconds (the last one goes whatever it costs)
SPAN_LEAST = RATE // 20  # (50 ms: a piece is never cut shorter, however dense: each part reads ~320 MB again on
# a 2,788-track MIDI)
HELD_EXACT_MOST = 1 << 24  # held copies a piece strikes EACH AT ITS OWN NOTE-ON (PLAN B1, 2026-11-04: all of a key's
# copies struck at one tick = a burst of that key at block edges, +15..+27 dB, Shinki 442 s); over it (Shinki's end
# holds 788 M copies = 12 GB of starts) the rest go the old way: one tick a key
GLIDE_READ_MOST = 32 << 20  # bytes _glides reads at most (~20 bytes of memory for each)
MERGED_READ_MOST = 512 << 20  # bytes read again to find the copies sounding as all tracks pair them (PLAN B3); more
# = each track's own copies (B1)
MERGED_STEPS_S = (0.25, 2.0)  # ... over these stretches before the early start, the slots still short only in the
# next (older copies: each track's own); busy music finds its newest copies in the first quarter second
CARRY_KEPT_ROWS = 32 << 20  # rows of hand-overs kept in all (PLAN E: a jump back or a remake picks the chain up from
CARRY_KEPT_MOST = 4096  # ... the latest one before it; 19 bytes a row: ~600 MB at most) and at most this many of them
LEAD_STEP_S = 0.5  # (a lead-up looks back this far first, doubling; then halves down to within this)
LEAD_MOST = 4 << 30  # bytes a lead-up's dry part copies at most, less with little free memory (as a counted piece,
# ahead_pieces.COUNTED_MOST: Shinki's wall in 82 ms parts took 6 x 8 s, each reading the tracks' checkpoints again)
_QS_CHANS = np.arange(midi_piece.QS) // 256  # (each place's channel, and the places past key 127: made once, not
_QS_HIGH = np.arange(midi_piece.QS) % 256 > 127  # per track per piece)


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
    """lm = the LoadedMidi; own = a Song of your shapes (its tempo = the heard tempo, ticks = the file's, the
    project's PPQ is the file's); muted = TrackList.loaded_mutes()' list (track numbers, (track, channel) pairs).
    Answers what the Maker asks a Song (frame / tick_at / first / last / midi / ...)."""

    counts_notes = True  # (midi(counted=True) for our Merlin: stacks of identical notes sent once, PLAN D2)
    release_s = None  # (the soundfonts' longest release, kestrel.Loaded.longest_release, set by the piece's maker:
    # notes ended longer ago than that are silent, so they aren't carried; None = not known, CARRY_ENDED_S)

    def counted_here(self):
        """Merlin pieces of this song go counted (PLAN D2): our connector reads repeat marks, and no shapes of your
        own ride along (their tracks can't be ordered against counted notes). The Maker sizes them bigger. Not with
        the file's ticks moved by Change visual time signature: its counted runs are made from the file's own ticks,
        so those pieces go plain (every note exact, a dense wall's piece bigger)."""
        from files import kestrel
        return not len(self.own) and not self.shown.on and kestrel.repeat_marks()

    def __init__(self, lm, own, muted=(), chain=()):
        from files.play_loaded import mute_masks, track_ports
        self.lm, self.own = lm, own
        # (Change visual time signature over the loaded MIDI, loaded_map.links(app.loaded_map): everything here that
        # leaves this class is in SHOWN ticks, the clock's; the file's ticks are moved at each place they come in:
        # the early ticks of a piece = file_start / _f_hi, the ticks read = shown, the copied bytes = _moved)
        self.shown = play_map.Shown(chain)
        self.counts_notes = not self.shown.on
        self._porta_kept = self._speeds = None  # (_porta; vibrato_speeds of the file: midi)
        self._starts = {}  # (piece_start per frame: asked again by bytes_in / spans / midi)
        self._led = set()  # (ticks a lead-up was tried for, PLAN E: once each)
        self.ppq, self.tempo, self.map, self.edo_first = own.ppq, own.tempo, own.map, own.edo_first
        self.tunes, self.sysex = own.tunes, own.sysex  # (31-EDO's channel tunings: Song._edo_set)
        self.drums = getattr(own, "drums", False)  # (31-EDO's channel 10 as drums: your shapes' part)
        n = len(lm.tracks)
        self.masks = mute_masks(muted, n)
        tport, _ = track_ports(lm)
        self.tport = tport % 16  # (Kestrel's 16 ports, as live play folds them)
        self.file_ports = set(self.tport.tolist())
        self.newch = (np.asarray(lm.rechannel, np.int64) if lm.rechannel is not None else np.full(n, -1, np.int64))
        self.playing = [j for j, t in enumerate(lm.tracks) if j not in lm.gone and self.masks[j] != 0xFFFF
                        and len(t.cp_off) and (t.notes or len(t.c_tick) or t.c_kinds is not None and len(t.c_kinds))]
        # (what decides the loaded part's sound: any change = made again, L3)
        self.key = (id(lm), lm.hide_ver, tuple(self.masks.tolist()), tuple(self.newch.tolist()),
                    tuple(self.tport.tolist()), tuple(sorted(lm.gone)), self.shown.key())
        ends = [self.shown.shown(int(lm.tracks[j].end)) for j in self.playing if lm.tracks[j].notes]
        firsts = [self.shown.shown(int(lm.tracks[j].first)) for j in self.playing if lm.tracks[j].notes]
        self.end_tick = max([int(e) for e in ends] + ([int(own.end.max())] if len(own) else []) + [0])
        first = min([int(f) for f in firsts] + ([int(own.start[0])] if len(own) else []) + [FAR])
        self.first = self.frame(first) if first < FAR else 0
        self.last = self.frame(self.end_tick)
        self.end = np.array([self.end_tick], np.int64)  # (same_tempo / _ends_tick read song.end)
        self.longest = own.longest

    def __len__(self):
        return len(self.own) + sum(int(self.lm.tracks[j].notes) for j in self.playing)

    def frame(self, tick):
        return int(round(self.map.sec(tick) * RATE))

    def tick_at(self, frame):
        return self.own.tick_at(frame)

    # (the file's ticks and the shown ones, play_map.Shown: with nothing moved every one of these hands its argument
    # back and nothing changes)
    def _f_lo(self, t):
        """The first file tick shown at tick t or later (the file's ticks before it are the ones shown before t)."""
        return t if not self.shown.on or t >= FAR else self.shown.file_start(t)

    def _f_hi(self, t):
        """The last file tick shown at tick t or before (the file's ticks after it are the ones shown after t)."""
        return t if not self.shown.on or t >= FAR else self.shown.file_start(t + 1) - 1

    def _moved(self, body, f_from, shown_from, f_to):
        """A copied track body (piece_track's bytes: waits in the FILE's ticks from file tick f_from) written again
        with every wait in shown ticks from shown tick shown_from (midi_scan.rewrite, the very rule Export MIDI
        writes with: loaded_map.apply_link). f_to = the file tick of its last event at most. No moves: body."""
        if not self.shown.on or not body:
            return body
        from files import midi_scan, speed
        chain = self.shown.chain
        if len(chain) == 1:
            bp_n, bp_f = chain[0]
        else:  # (stacked changes: a tick each, every one exact through the whole chain)
            bp_n = np.arange(f_from, max(f_to, f_from) + 1, dtype=np.int64)
            bp_f = self.shown.shown(bp_n)
        fast = speed.loops()
        rw = fast.midi_rewrite if fast is not None else midi_scan.rewrite
        src = np.frombuffer(body, np.uint8) if fast is not None else memoryview(body)  # (the NumPy twin wants ints)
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
            if used <= 0:  # (nothing taken: the body ends in a broken event; what is written stays)
                break
            p += used
        return b"".join(parts)

    # ------------------------------------------------------------ a piece

    def _same_file(self):
        """The loaded file is still the one read (size + time, as the piano roll asks: roll_loaded.still_same);
        lm.changed once it isn't (the piano roll then says it once too)."""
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
        """Track j's bytes lo .. hi (places in the track) as uint8: from memory (Keep in memory) or the file."""
        t = self.lm.tracks[j]
        if t.data is not None:
            return np.asarray(t.data[lo:hi], np.uint8)
        f.seek(self.lm.mf.tracks[j].start + lo)
        return np.frombuffer(f.read(hi - lo), np.uint8)

    def _held_starts(self, f, j, c, keys, ends, floor):
        """Where the notes on these keys sounding at track j's checkpoint c began: back over the checkpoints while
        each key still sounds there with the same newest end (= the same note); the stretch where that changes is
        walked for its last note-on. Older than floor = floor."""
        t = self.lm.tracks[j]
        out = np.full(len(keys), floor, np.int64)
        todo = {int(q): i for i, q in enumerate(keys.tolist())}
        want = dict(zip(keys.tolist(), ends.tolist()))
        loop, skip = _loop(), self.lm.skip_of(j)
        m = c - 1
        fl = self._f_hi(floor)  # (the file's ticks past it are the ones shown past floor)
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
        """(PLAN B1) Each copy sounding at t_pre on track j, where it began: (ticks, places, velocities), one row a
        copy. Notes pair first in, first out, so a place's n copies there are its NEWEST n note-ons before t_pre:
        found from checkpoint c (bytes b from byte place lo), then back over the checkpoints for the ones begun
        earlier (at most as many as the checkpoint says still sound). Older than floor / not found = floor, the
        newest velocity."""
        t = self.lm.tracks[j]
        ons, _ = _held_loops()
        if b is None:  # (read again: checkpoint c's stretch)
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
            if got.any():  # (a ring's first got places are filled, wrapped or not)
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
            there = np.zeros(midi_piece.QS, np.int64)  # (sounding at checkpoint m + 1: begun before it at most)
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
        """(PLAN D2, counted pieces) piece_track over track j's checkpoints c .. k, about COUNTED_SLICE bytes at a
        time (a 2 GB track's stretch: its read + room for all its notes was GBs, 10.7 GB at Shinki's 457 s). Each
        slice starts at a checkpoint (its tick + running status); carried on: the counts before t_pre (cnt) until
        the copy starts, then the notes open (opn), and the last tick written. Returns the track's body (bytes)."""
        t = self.lm.tracks[j]
        skip = self.lm.skip_of(j)
        mask, nc, port = int(self.masks[j]), int(self.newch[j]), int(self.tport[j])
        offs, n_cp = t.cp_off, len(t.cp_off)
        parts, last, a = [], t_pre, c
        out = mem = None  # (the walk's and the read's room, used again slice after slice: fresh ones cost time)
        step = WALK_SLICE if runs.busy_most is None else COUNTED_SLICE
        opn[:] = -1  # (the copy not started yet: piece_track sets opn from cnt when it starts)
        while a < k:
            if cancel is not None and cancel.is_set():  # (stopped: the caller lets the piece go)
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
            evs = runs.room(len(b) // 3 + 1)
            # (to the stretch's end, as one walk reads: piece_track says the same when it ran past t_copy and when
            # its bytes simply ended)
            w, last, _ = loop(b, lo, int(t.cp_tick[a]), int(t.cp_run[a]), t_pre, t_copy, sk,
                              opn.copy() if started else cnt, vel, ontk, mask, nc, int(last), out, t_on, opn, port,
                              floor, *evs)
            runs.took()
            parts.append(out[:w].tobytes())
            del b
            a = e
            if runs.last_track and runs.slabs is not None and e < n_cp:  # (the notes still to come: from there on)
                runs.passed(int(t.cp_tick[e]))
        return b"".join(parts)

    def _gslots(self, j):
        """Track j's places (channel x 256 + key) as the synth pairs them: port << 12 | channel played << 8 | key.
        Shared by every track with the same port + channel (only read; a piece asked once per track: 2,000 tracks
        built 2,000 tables of 65,536, 2026-12-18)."""
        nc, port = int(self.newch[j]), int(self.tport[j])
        kept = self.__dict__.setdefault("_gs_kept", {})
        got = kept.get((nc, port))
        if got is None:
            q = np.arange(midi_piece.QS, dtype=np.int64)
            ch = np.full(len(q), nc, np.int64) if nc >= 0 else q >> 8
            got = kept[(nc, port)] = (np.int64(port) << 12) | (ch << 8) | (q & 255)
            got.flags.writeable = False  # (shared: never changed in place)
        return got

    def _porta(self):
        """porta_moves of the playing tracks, made once ({}: no track turns portamento on)."""
        if self._porta_kept is None:
            self._porta_kept = porta_moves(*self._controls(-1, FAR)) if self._has(65) else {}
        return self._porta_kept

    def _swings_at(self, frame, block, moved):
        """swings of a piece starting at frame; moved = the ports your own shapes play on in it (Song.tracks)."""
        out = swings(self._speeds, frame, block)
        if len(self.own):
            mine = self.own.swings_at(frame, block).reshape(16, 16)
            for p in range(16):
                if p not in self.file_ports or p in moved:
                    q = moved.get(p, p)
                    out[q * 16:q * 16 + 16] = mine[p]
        return out

    def _has(self, cc):
        """Whether a playing track holds controller cc anywhere (the index's counts: nothing read)."""
        from files.midi_index import CC_KINDS
        kinds = (getattr(self.lm.tracks[j], "c_kinds", None) for j in self.playing)
        return any((np.asarray(k).reshape(-1, 2)[:, 0] % CC_KINDS == cc).any() for k in kinds if k is not None and len(k))

    def _glides(self, t_pre, struck):
        """{port: [(tick, status, data 1, data 2)]}: as Song._glides, for the loaded MIDI: the key (CC 84) each note
        begun before the piece's early start t_pre glides from when the note before it on its channel isn't among
        them (struck = [(ticks, gslots)]), and the first note from t_pre on. Looked for HELD_PRE back at most, in
        GLIDE_READ_MOST bytes (else none: the glide lost as before)."""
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
                # (the checkpoint BEFORE w0: one on it can sit amid that tick's notes, as in _merged_copies)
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
        o = np.lexsort((np.arange(len(a)), n, a))  # (as a synth merges the tracks)
        a, g = a[o], g[o]
        there = np.isin(a << 16 | g, tk << 16 | gs)
        for c, (moves, on) in porta.items():
            i = np.flatnonzero(g >> 8 == c)
            if not len(i):
                continue
            at, key, here = np.append(a[i], t_pre), g[i] & 127, np.append(there[i], True)  # (the last: whatever
            k = np.searchsorted(moves, at, "right") - 1  # comes from t_pre on)
            for p in np.flatnonzero(here[1:] & ~here[:-1] & (k[1:] >= 0) & on[k[1:]]).tolist():
                out.setdefault(c >> 4, []).append((int(at[p + 1]), 0xB0 | c & 15, 84, int(key[p])))
        return out

    def _merged_copies(self, f, pend, floor, t_pre):
        """(PLAN B3) {track: (ticks, places, velocities)}: the copies sounding at t_pre as a whole render pairs them.
        The synth pairs ALL tracks together (an off ends its port + channel + key's OLDEST copy, whichever track:
        Kestrel / Merlin / BASSMIDI alike), so the copies sounding = each slot's NEWEST G note-ons over all tracks,
        G = the tracks' counts added up (Shinki 313 s: per track a key held 11,316 copies a whole render had ended).
        No rounds over everything: all tracks' note-ons of the last MERGED_STEPS_S[0] before t_pre (read again; busy
        music holds its newest copies there) give each slot's newest G exactly; slots with fewer there look in the
        next stretch (only they); still short = the rest from the tracks' own copies (B1, pend's 7th) begun
        before, newest first; then at the floor. None = more than MERGED_READ_MOST to read again (the caller uses the own copies)."""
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
            """Every track's note-ons from w_from to before w_to on slots with limit > 0, each track's newest
            limit[slot] a slot (more never needed) -> rows (ticks, gslots, places, velocities, tracks) or None
            (over MERGED_READ_MOST)."""
            nonlocal read
            want_g = limit > 0
            rows = []
            f_from, f_to, f_from_hi, f_to_hi = (self._f_lo(w_from), self._f_lo(w_to), self._f_hi(w_from),
                                                self._f_hi(w_to))  # (the file's own ticks of the same places)
            for j in self.playing:
                t = lm.tracks[j]
                if not t.notes or t.first >= f_to or t.last_tick < f_from:
                    continue
                # (the checkpoint BEFORE w_from, as midi's own walk: one on it can sit amid that tick's chord, whose
                # first notes were then never read = struck at the floor, ~30 s early and long died away)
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
                if g is None:  # (setdefault built the table even when kept)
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
            """rows (ticks, gslots, places, velocities, tracks): each slot's newest limit[slot] -> parts; returns
            how many each slot took."""
            if not rows:
                return np.zeros(1 << 16, np.int64)
            tk, gs, qq, vv, tr = (np.concatenate(x) for x in zip(*rows))
            o = np.lexsort((-tk, gs))
            tk, gs, qq, vv, tr = tk[o], gs[o], qq[o], vv[o], tr[o]
            keep = np.arange(len(gs)) - np.searchsorted(gs, gs, "left") < limit[gs]
            tk, gs, qq, vv, tr = tk[keep], gs[keep], qq[keep], vv[keep], tr[keep]
            if not len(tr):  # (only copies on slots that need none: nothing taken; the cut below read tr_s[0])
                return np.zeros(1 << 16, np.int64)
            o = np.argsort(tr, kind="stable")  # (by track, one sort: not each track against all)
            tr_s = tr[o]
            cut = np.flatnonzero(np.diff(tr_s)) + 1
            for a, b in zip(np.concatenate([[0], cut]).tolist(), np.concatenate([cut, [len(o)]]).tolist()):
                i = o[a:b]
                parts.setdefault(int(tr_s[a]), []).append((tk[i], qq[i].astype(np.int64), vv[i].astype(np.int64)))
            return np.bincount(gs, minlength=1 << 16)

        rest = G.copy()
        w_to = t_pre
        for back in MERGED_STEPS_S:  # (the last moment first: busy music finds its newest copies there)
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
        if rest.any():  # (begun before the stretch: the tracks' own copies, newest first)
            old = []
            for j, p in pend.items():
                tk, qq, vv = p[6]
                m = tk < w_to
                if m.any():
                    old.append((tk[m], gmap[j][qq[m]], qq[m], vv[m], np.full(int(m.sum()), j, np.int64)))
            rest -= newest(old, rest)
        if rest.any():  # (still short: at the floor, on tracks holding that slot)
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
        """{port: [(status, data 1, data 2)]}: what's in force on each port + channel before t_pre, from ALL the
        playing tracks together (hunt 2026-11-03: a set-up track, or one that ended, set a channel's instrument /
        volume for the others: per track it was lost after the first piece). Newest wins (same tick: the later
        track). Order kept where it matters: the bank as it was at the last instrument, then the bank now; pitch
        bend range / other RPN / NRPN as whole select + value groups, then the selection in force; "reset all
        controllers" drops what it resets. Muted channels left out, Track Properties' channel / port followed."""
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
        """(codes, pedal, release) of the controllers before t_to, for _setup and _Runs: only the events that still
        matter there (_still_matters, in order: the same _channel_rows as all of them), the port + channels (bools)
        with one that pairs offs oddly (_pairs_oddly), CC 72's highest value (64 at least). Summed up on from the
        nearest place asked before (all of them again for every piece took longer the further into the song, 0.7 s a
        piece a minute into 4 M controllers, 2026-12-24); kept on the LoadedMidi, so an edit doesn't start over."""
        with _PAST_LOCK:  # (two pieces may be prepared at once)
            kept = getattr(self.lm, "_ahead_past", None)
            if kept is None or kept[0] != self.key:
                kept = self.lm._ahead_past = (self.key, {})
            at = kept[1]
            got = at.get(t_to)
            t0 = max((t for t in at if t <= t_to), default=None)
            old, pedal, top = at[t0] if t0 is not None else (np.zeros(0, np.int64), np.zeros(256, bool), 64)
        if got is None:
            _, code = self._controls(-1 if t0 is None else t0, t_to)
            pc = ((code >> 24) & 15) * 16 + (code & 15)
            pedal = pedal.copy()
            pedal[np.unique(pc[_pairs_oddly(code)])] = True
            r72 = ((code & 0xF0) == 0xB0) & ((code >> 8 & 127) == 72)
            top = max(top, int((code[r72] >> 16 & 127).max())) if r72.any() else top
            code = np.concatenate([old, code])
            got = (code[_still_matters(code)], pedal, top)
            with _PAST_LOCK:
                while len(at) >= PASTS_KEPT:  # (the oldest asked for)
                    del at[next(iter(at))]
                at[t_to] = got
        return got

    def _controls(self, t_from, t_to):
        """(ticks, codes) of ALL the playing tracks' controller / instrument / bend / pressure events from t_from to
        before t_to, in time (same tick: track order, then file); code = status | data 1 << 8 | data 2 << 16 | port
        << 24. Muted channels left out, Track Properties' channel / port followed, key pressure left out."""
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
        """{port: [(tick, status, data 1, data 2)]}: the controller changes from t_from to before t_to, in time (PLAN
        B3, 2026-11-04: a piece's held copies begun before its early start get the volume / instrument / bend of
        THEIR note-on, as a whole render gives them; set to t_to's state at once, a fade-out held the copies begun
        loud at the faded volume = silent seconds early)."""
        tick, code = self._controls(t_from, t_to)
        out = {}
        for tk, c in zip(tick.tolist(), code.tolist()):
            out.setdefault(c >> 24, []).append((tk, c & 0xFF, (c >> 8) & 127, (c >> 16) & 127))
        return out

    def _sysex(self, f, j):
        """Track j's SysEx messages before its first note (GM / GS / XG resets, drum part settings: set-up, hunt
        2026-11-03: lost after the first piece) as [(tick, the event's bytes after its wait)], read once a MIDI."""
        kept = getattr(self.lm, "_ahead_sysex", None)
        if kept is None:
            kept = self.lm._ahead_sysex = {}
        got = kept.get(j)
        if got is None:
            limit = int(self.lm.tracks[j].limit)
            size = 4096  # (most tracks reach their first note in a few bytes: read more only when needed)
            while True:
                got, done = _sysex_before_notes(self._read(f, j, 0, min(limit, size)))
                if done or size >= min(limit, SYSEX_SCAN):
                    break
                size *= 16
            kept[j] = got
        return got

    def bytes_in(self, f0, f1):
        """About how many of the file's bytes a piece f0 .. f1 copies: each playing track's checkpoints around it
        (the index only, nothing read; from the same early start as midi(), clamped before the last note). Up to
        f1 only: past it a piece copies just the offs of notes still open (PLAN B2: a few bytes)."""
        return self._span_bytes(self.piece_start(f0)[1], self.tick_at(f1))

    def _span_bytes(self, t_pre, t_copy):
        """About how many bytes the piece from tick t_pre to t_copy WRITES (the events copied: what Merlin gets and
        holds). M1 2026-11-03: not what's READ (each track from its checkpoint: Shinki's 2,788 tracks read ~320 MB
        for ANY piece, freed track by track), so a short piece isn't counted as big."""
        ticks, cum = self._curve()
        lo, hi = np.interp([t_pre, t_copy], ticks, cum)
        return max(0, int(hi - lo))

    def _curve(self):
        """(ticks, bytes so far) of all playing tracks together, straight between each track's checkpoints (the
        index only; kept on the LoadedMidi per set of playing tracks: a Play with the same mutes reuses it)."""
        key = (tuple(self.playing), self.shown.key())
        kept = getattr(self.lm, "_ahead_curve", None)
        if kept is not None and kept[0] == key:
            return kept[1]
        tk, ds, jp = [], [], []  # (each span: its start tick + slope, its end tick - slope; no ticks = a jump)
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
            slope = np.cumsum(d_all)  # (the slope after each point)
            rise = np.concatenate([[0.0], slope[:-1] * np.diff(t_all)])
            got = (t_all, np.cumsum(rise) + np.cumsum(j_all))
        self.lm._ahead_curve = (key, got)
        return got

    def spans(self, f0, f1, most):
        """[(a, b)] frames f0 .. f1 cut so each part's piece copies at most `most` bytes (M1: Shinki's wall held 5 GB
        in one 2 s block; the parts are made one after another and joined), none under SPAN_LEAST."""
        if f1 - f0 <= SPAN_LEAST or self.bytes_in(f0, f1) <= most:
            return [(f0, f1)]
        mid = f0 + (f1 - f0) // 2
        return self.spans(f0, mid, most) + self.spans(mid, f1, most)

    def blocks_fit(self, first, count, most):
        """How many of the blocks from block `first` (count at most, 1 at least) one piece takes within `most`
        bytes copied (Maker: dense parts in shorter pieces)."""
        from files.ahead_pieces import BLOCK
        n = count
        while n > 1 and self.bytes_in(first * BLOCK, (first + n) * BLOCK) > most:
            n -= 1
        return n

    def piece_start(self, f0):
        """(the tick the piece starts at, the early start's tick): PRE early, LESS in dense walls (the early part
        copies at most PRE_MOST bytes: Shinki's end holds ~1.1 GB a second, M1 2026-11-03; held notes are struck
        from their start either way), your held notes from their start (Song.piece_start); the loaded MIDI's held
        ones are found in midi()."""
        key = (f0,)
        hit = self._starts.get(key)
        if hit is not None:
            return hit
        at = min(f0, self.last)
        pre = PRE
        for pre in PRE_STEPS:
            a = max(0, at - int(pre * RATE))
            if self._span_bytes(self.tick_at(a), self.tick_at(at)) <= PRE_MOST:
                break
        got = self.own.piece_start(f0, self.last, pre)
        # (your own pedal: the loaded notes since then are copied again too, so not in a dense stretch, as its own
        # pedal below: a wall was cut in tiny parts copying 30 s each, 16 s for one, hunt 2026-12-24)
        if self._span_bytes(got[1], self.tick_at(max(0, at - int(pre * RATE)))) > PRE_MOST:
            got = self.own.piece_start(f0, self.last, pre, pedal=False)
        down = self._pedal_since(got[1])
        if down is not None:  # (PLAN E4: from where the pedal went down: the notes let go under it still sound)
            # (one tick inside HELD_PRE: on it the floor = the early start, and the piece couldn't go counted: hunt
            # 11-04, a pedal held 30 s+ made pieces plain, handing nothing on)
            d = max(down, self.tick_at(max(0, at - int(HELD_PRE * RATE))) + 1)
            if d < got[1] and self._span_bytes(d, got[1]) <= PRE_MOST:
                got = (min(got[0], d), d)
        if len(self._starts) > 256:
            self._starts.clear()
        self._starts[key] = got
        return got

    def _pedal_since(self, tick):
        """The earliest tick a sustain / sostenuto pedal still down at tick went down (Merlin's down: >= 64), over
        the port + channels with notes between then and tick (hunt 11-04: a pedal on a channel without notes there
        pulled pieces up to 30 s early); None = none. (A piece starting early at tick strikes only notes still held
        there: ones let go under the pedal were missing, 7 dB off a whole render, dev/scratch/pedal_check.py.)"""
        ev = getattr(self, "_pedals", None)
        if ev is None:  # (every pedal change of the playing tracks + each port + channel's tracks' note spans, once)
            t, code = self._controls(-1, FAR)
            spans = {}  # port + channel -> [(first note tick, last note end)] of its tracks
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
            ev = self._pedals = pedal_moves(t, code)
        # (no notes on its channel meanwhile: nothing let go under it)
        return pedal_since(ev, tick, lambda pc, d: any(a < tick and b > d for a, b in self._pc_spans.get(pc, ())))

    def pre_frames(self, f0):
        return f0 - self.frame(self.piece_start(f0)[0])

    def _carries(self, make=True):
        """The carried notes kept for this sound (PLAN E): {tick a piece starts early at: what's handed to it}, oldest
        first. On the LoadedMidi (a remake or a new Play makes a new LoadedSong: the chain goes on), dropped when the
        mutes / hidden notes / tempo change: a piece of the new sound starting makes them anew (make); None when
        they're another sound's and make is off."""
        from files.ahead_pieces import same_tempo
        kept = getattr(self.lm, "_ahead_carries", None)
        if kept is None or kept[0] != self.key or not same_tempo(kept[1], self):
            if not make:
                return None
            kept = (self.key, self, OrderedDict())
            self.lm._ahead_carries = kept
        return kept[2]

    def _keep_carry(self, carry):
        """A piece's hand-over kept (_Runs._carry); the oldest let go past CARRY_KEPT_ROWS rows in all. A piece of a
        sound changed since (a mute while it was made) keeps nothing (hunt 11-04: it swapped the new sound's kept
        hand-overs out, its lead-up then stopped halfway or ran again)."""
        got = self._carries(make=False)
        if got is None:
            return
        got.pop(carry["at"], None)
        got[carry["at"]] = carry
        rows = sum(len(c["tick"]) for c in got.values())
        while len(got) > 1 and (rows > CARRY_KEPT_ROWS or len(got) > CARRY_KEPT_MOST):
            rows -= len(got.popitem(last=False)[1]["tick"])

    def _held_guess(self, tick):
        """About how many note copies sound at tick (each playing track's checkpoint before it: the index only)."""
        n = 0
        for j in self.playing:
            t = self.lm.tracks[j]
            if not t.notes or not len(t.cp_tick):
                continue
            c = max(0, int(np.searchsorted(t.cp_tick, self._f_lo(tick), "left")) - 1)
            n += int(t.e_cnt[int(t.cp_ent[c]):int(t.cp_ent[c + 1])].sum())
        return n

    def _lead_up(self, f0, t_pre, cancel=None):
        """(PLAN E) Nothing handed over at t_pre and more held there than HELD_EXACT_MOST (the first piece after a
        Play / jump / remake in a dense wall's ring: the newest-note-on guess struck them all at once, "128 keys
        pressed" instead of the decay; user 11-04: "you really need to wait it out"): the stretch before is walked
        counted without making sound (dry pieces, each handing its notes to the next), from the latest kept
        hand-over or a spot holding few enough, so this piece gets them as a chain of pieces would. False = not
        done (cancelled, nothing to start from, or a part couldn't go counted: the guess then)."""
        kept = self._carries()
        start = max([c["f0"] for at, c in kept.items() if at < t_pre and c["f0"] < f0] + [-1])
        ok, far, back = None, f0, LEAD_STEP_S
        least = max(self.first, int(PRE * RATE) + 1)  # (a piece starting early at the song's tick 0 isn't counted)
        while far > least:  # (back from f0, doubling, to a spot holding few enough; then halved down to it)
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
        most = LEAD_MOST if free is None else max(LEAD_MOST >> 4, min(LEAD_MOST, free // 2))  # (as Maker.piece_most)
        parts = self.spans(start, f0, most)
        k = 0
        while k < len(parts):  # (a part hands over where the next starts early: after its own early start, else
            a, b = parts[k]    # joined with the next; a wall's parts start 0.02 s early, the next piece 1 s)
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
            now = self._carries(make=False)  # (looked up again: another sound may have started meanwhile, hunt 11-04)
            if now is None or self.piece_start(b)[1] not in now:  # (the chain broke there: no hand-over)
                return False
        return True

    def _walk_group(self, group, runs, t_pre, t_copy, t_on, floor, f_pre, f_copy, f_on, use, cancel, from_file,
                    tally):
        """(midi's part, maybe on a thread of its own) The tracks of `group` (midi's todo rows, neighbours in the
        song's order) walked for the piece: (got rows [track, body, None x 4], pend, held copies counted), None
        when stopped. runs = where their counted notes go (a _Batches of this group's own), None = a plain piece."""
        lm, loop = self.lm, _loop()
        opn = np.zeros(midi_piece.QS, np.int64)
        got, pend, copies = [], {}, 0
        evs = runs.views if runs is not None else _NO_EVENTS
        with open(lm.path, "rb") if from_file else _NoFile() as f:
            for j, c, k, lo, hi in group:
                if cancel is not None and cancel.is_set():  # (stopped: let go now, hunt 11-04)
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
                lanes, counts = lm.hidden_open(j, lo)  # (hidden notes sounding there: not struck)
                if len(lanes):
                    np.subtract.at(cnt, np.asarray(lanes, np.int64), np.asarray(counts, np.int64))
                    np.maximum(cnt, 0, out=cnt)
                mask = int(self.masks[j])
                if mask:  # (muted channels' notes: not struck)
                    cnt[((mask >> _QS_CHANS) & 1) == 1] = 0
                cnt[_QS_HIGH] = 0
                if runs is not None and hi - lo > COUNTED_SLICE:  # (a huge track's stretch: a slice at a time)
                    body = self._walk_sliced(f, j, c, k, t_pre, t_copy, cnt, vel, ontk, t_on, opn, floor, runs, loop,
                                             cancel)
                    if cancel is not None and cancel.is_set():
                        return None
                    w, b, out = len(body), None, None
                else:
                    b = self._read(f, j, lo, hi)
                    sk = skip[(skip >= lo) & (skip < hi)]
                    out = np.zeros(len(b) + len(b) * 2 // 3 + 64, np.uint8)
                    if runs is not None:
                        evs = runs.room(len(b) // 3 + 1)
                    # (the copy's waits count from t_pre: the held notes / controllers are written before it)
                    # (moved ticks: the walk is in the FILE's ticks, its limits the file ticks shown there; the copied
                    # waits are written again in shown ticks below, _moved)
                    w, _, bad = loop(b, lo, int(t.cp_tick[c]), int(t.cp_run[c]), f_pre, f_copy, sk, cnt, vel, ontk,
                                     mask, int(self.newch[j]), f_pre, out, f_on, opn, int(self.tport[j]), floor, *evs)
                    if runs is not None:
                        runs.took()
                    body = None
                if self.shown.on:  # (the notes begun before the piece: their note-on ticks as shown)
                    ontk = np.where(ontk >= 0, self.shown.shown(np.maximum(ontk, 0)), -1)
                held = np.flatnonzero(cnt > 0)
                if use is not None and len(held):  # (handed over by the piece before: not found track by track)
                    nc = int(self.newch[j])
                    pcs = int(self.tport[j]) * 16 + (np.full(len(held), nc, np.int64) if nc >= 0 else held >> 8)
                    held = held[~use[pcs]]
                if not w and not len(held):
                    continue
                copies += int(cnt[held].sum())
                # (each copy at its own note-on, PLAN B1: while the PIECE stays under HELD_EXACT_MOST, all its
                # groups counted together: each group for itself worked out up to 64 x as many, for nothing)
                own = None
                if tally.add(int(cnt[held].sum())) <= HELD_EXACT_MOST:
                    own = self._held_copies(f, j, c, b, lo, None if b is None else sk, cnt, held, vel, floor, t_pre,
                                            mask)
                if body is None:  # (its own small copy: the walk's buffer (1.67x the read) and the read let go, M1)
                    body = self._moved(out[:w].tobytes(), f_pre, t_pre, f_copy)
                del out, b
                got.append([j, body, None, None, None, None])
                pend[j] = (c, held, cnt[held], vel[held], ontk[held], ends[held], own)
        if runs is not None and runs.slabs is not None:  # (a walking thread's own batches)
            runs.done()
        return got, pend, copies

    def midi(self, f0, f1, counted=False, dry=False, cancel=None):
        """The piece f0 .. f1 (frames) as MIDI file bytes + the frames to drop at its start (None: silence).
        counted = for our Merlin (kestrel.repeat_marks()): the notes of all tracks sent as stacks with a count (PLAN
        D2: a dense wall's piece held 253 M note-ons, 402 k of them different), the rest as before. dry = counted,
        only its hand-over to the next piece kept, nothing written (_lead_up: (None, 0)); cancel = a threading.Event:
        set = stopped at the next track / slice, (None, 0) back (hunt 11-04: a wall's piece let go only when done)."""
        if cancel is not None and cancel.is_set():
            return None, 0
        lm = self.lm
        if self.shown.on:  # (moved ticks: plain pieces, see counted_here)
            counted = False
        t_copy = self.tick_at(f1 + int(POST_S * RATE))
        t0, t_pre = self.piece_start(f0)
        # (past the last note the piece starts PRE before it: the floor from there too, never after t_pre; a
        # floor after it gave a negative wait = _vlq's endless loop, 22 GB on Shinki's ring-out)
        floor = min(t_pre, self.tick_at(max(0, min(f0, self.last) - int(HELD_PRE * RATE))))
        t_on = self.tick_at(f1)  # (past it only the offs of notes still open, PLAN B2)
        f_pre, f_copy, f_on = self._f_lo(t_pre), self._f_hi(t_copy), self._f_hi(t_on)  # (the file's own ticks there)
        # (your own shapes ride in tracks of their own, unordered against the counted notes: those pieces plain)
        runs = None
        can = counted and not len(self.own) and floor < t_pre
        lead = can and not dry and t_pre not in self._carries() and t_pre not in self._led
        if lead and self._held_guess(t_pre) > HELD_EXACT_MOST:
            self._led.add(t_pre)
            self.lead_way = self._lead_up(f0, t_pre, cancel)  # (for checks)
            if cancel is not None and cancel.is_set():
                self._led.discard(t_pre)  # (tried again when the piece is wanted again)
                return None, 0
        if can:
            runs = _Runs(self, floor, t_pre, t_copy, reorder=counted != "keep order")
            runs.dry = dry
        self.counted_way = "plain" if runs is None else counted  # (which way the last piece went: for checks)
        carry, use = None, None  # (the notes still sounding at t_pre, handed over by the piece before: _Runs._carry)
        if runs is not None:
            got_c = self._carries().get(t_pre)
            if got_c is not None:
                use = got_c["pcs"] & ~runs.pedal
                keep = use[got_c["pk"] >> 7]
                carry = {k: (v[keep] if isinstance(v, np.ndarray) and k != "pcs" else v) for k, v in got_c.items()}
            t_next = self.piece_start(f1)[1]  # (where the piece after this one starts early)
            if t_pre < t_next <= t_on:
                runs.carry_at, runs.carry_f = t_next, f1
        self.carried_way = carry is not None  # (for checks)
        got = []
        pend = {}  # track -> (checkpoint, its held places, counts, velocities, newest on ticks, ends, own copies)
        copies = 0
        from_file = any(lm.tracks[j].data is None for j in self.playing)
        if from_file and not self._same_file():  # (L3: changed on disk = nothing more read, said: playing stops)
            raise SynthError("load.file_changed")
        todo = []  # (the tracks with something in the piece: track, its checkpoints c .. k, their bytes lo .. hi)
        for j in self.playing:
            t = lm.tracks[j]
            if t.last_tick < f_pre or (t.notes and t.first > f_copy and not len(t.c_tick)):
                continue
            # (the checkpoint BEFORE t_pre: one on t_pre can sit amid that tick's events, the notes struck there
            # before it then held copies on t_pre = order against the counted notes lost, Shinki 458 s)
            c = max(0, int(np.searchsorted(t.cp_tick, f_pre, "left")) - 1)
            k = int(np.searchsorted(t.cp_tick, f_copy, "right"))
            todo.append((j, c, k, int(t.cp_off[c]), int(t.cp_off[k]) if k < len(t.cp_off) else int(t.limit)))
        stop = _Stop(cancel)  # (the piece's own: set too when a walk or a merge fails, the others end)
        at = (t_pre, t_copy, t_on, floor, f_pre, f_copy, f_on, use, stop, from_file, _Tally())
        # (counted: the tracks walked on several cores, each group of neighbours into batches of its own, joined in
        # the tracks' order = the same notes in the same order; Shinki's 457 s: one core walked 9 s of the piece's 15)
        groups = _groups(todo, WALK_GROUPS * WALK_WORKERS) if runs is not None and WALK_WORKERS > 1 else [todo]
        if len(groups) > 1:
            parts = runs.fork(len(groups), t_pre, t_copy, sum(e[4] - e[3] for e in todo))
            once = [_Once(self._walk_group, g, p, *at) for g, p in zip(groups, parts)]
            walks = []
            try:
                for o in once:
                    walks.append(_walk_pool().submit(o))
            except RuntimeError as e:
                if _closing(e):  # (the program is closing: its pool won't take more)
                    stop.set()
                    return None, 0
                # (no new thread to be had, memory nearly full: the rest walked here. The refused one may still
                # sit in the pool's queue: _Once runs it once only, whoever comes first)
                walks += [_ran(o) for o in once[len(walks):]]
            walked = runs.join(parts, walks, stop)
            del parts, walks, once
        else:
            walked = [self._walk_group(todo, runs, *at)]
        if any(w is None for w in walked):  # (stopped)
            return None, 0
        for g, p, n in walked:
            got += g
            pend.update(p)
            copies += n
        del walked
        with open(lm.path, "rb") if from_file else _NoFile() as f:
            if lead and copies > HELD_EXACT_MOST and t_pre not in self._led:  # (the index's guess said fewer: a
                # track's checkpoints far apart; walked, the true count is over: led up now, the piece made again)
                self._led.add(t_pre)
                del got, pend
                self.lead_way = self._lead_up(f0, t_pre, cancel)
                if cancel is not None and cancel.is_set():
                    self._led.discard(t_pre)
                    return None, 0
                return self.midi(f0, f1, counted, cancel=cancel)
            merged = None
            if 0 < copies <= HELD_EXACT_MOST:  # (as a whole render pairs them: all tracks together, PLAN B3)
                merged = self._merged_copies(f, pend, floor, t_pre)
            if merged is not None:
                for e in got:
                    e[2:] = list(merged.pop(e[0], self._NONE)) + [None]
                # (each track's place looked up once: playing.index per track grew with tracks squared, ~12 s a piece
                # at 65,535 tracks, audit 2026-12-06 row 7)
                place = {j: i for i, j in enumerate(self.playing)}
                for j in sorted(merged, key=place.__getitem__):  # (tracks sounding there with nothing else)
                    got.append([j, b"", *merged[j], None])
                got.sort(key=lambda e: place[e[0]])
            for e in got:
                if e[2] is not None:
                    continue
                j = e[0]
                c, held, cn, vl, ot, en, own = pend[j]
                if copies <= HELD_EXACT_MOST:  # (each track's own copies, PLAN B1)
                    e[2:] = [*own, None]
                else:  # (over HELD_EXACT_MOST: one tick a key, the newest note-on)
                    start = ot.copy()
                    old = start < 0  # (began before the checkpoint)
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
            # (a SysEx copied, or a held copy on t_pre itself whose order there matters (a controller on its
            # channel at t_pre, or a note of its key at t_pre: written as a track holds it only): this piece plain)
            at_pre = [e[0] for e in got if len(e[2]) and runs.clash_at(e[0], e[2], e[3], e[4], t_pre)]
            if runs.sysex or at_pre:
                self.counted_why = ("sysex" if runs.sysex else "held at t_pre", at_pre[:5])  # (for checks)
                if dry:  # (no hand-over from here: the lead-up stops)
                    return None, 0
                if self.bytes_in(f0, f1) > PIECE_MOST:  # (sized for counted notes: plain it would take GBs)
                    raise TooBigPlain()
                return self.midi(f0, f1)
            if carry is not None:
                runs.carried(carry, floor)
            for e in got:  # (held copies too, in track order: the order a synth reads them in)
                if len(e[2]):
                    runs.held(e[0], e[2], e[3], e[4], e[5])
                    e[2:] = [_EMPTY, _EMPTY, _EMPTY, None]
            got = [e for e in got if e[1]]  # (a track left with nothing but its notes: none of its own)
            counted_tracks = runs.tracks(Retime(self.own, origin, t_copy))
            if counted_tracks is None:  # (offs before ons would pair differently somewhere: tracks' order kept)
                return self.midi(f0, f1, counted="keep order", dry=dry, cancel=cancel)
            if dry:
                return None, 0
        rows = self._setup(origin)  # (the state where the piece begins, then every change up to t_pre: PLAN B3)
        replay = self._replay(origin, t_pre)
        for port, evs in glides.items():  # (theirs first: a glide the file names wins)
            replay[port] = sorted(evs + replay.get(port, []), key=lambda e: e[0])
        moved = {}
        own = self.own.tracks(origin, t_pre, t_copy, self.file_ports, moved)
        if not got and not own and not counted_tracks:
            return None, 0
        ports = sorted(set(rows) | set(sysex) | set(replay))
        # (the file runs to t_copy: the tempo track ends there, Retime.tempo_track; was PLAN E4's own track, only with
        # a pedal down. Merlin lets every note go at the file's end, BASSMIDI never plays notes on its last tick)
        count = 1 + len(ports) + len(got) + len(own) + len(counted_tracks)
        # (every track written again in frames at one tempo, so no player's clock drifts: ahead_pieces.Retime)
        rt = Retime(self.own, origin, t_copy)  # (each track straight onto buf: rt.append)
        buf = PieceMidi(b"MThd" + (6).to_bytes(4, "big") + (1).to_bytes(2, "big") + min(65535, count).to_bytes(2, "big")
                        + FRAME_PPQ.to_bytes(2, "big"))
        buf += rt.tempo_track()
        for port in ports:  # (each port's set-up first: SysEx in order, then every channel's state; hunt 11-03)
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
        got.reverse()  # (popped from the end: each track's body let go once it's in buf)
        while got:
            j, body, start, held, vel, cnt = got.pop()
            nc = int(self.newch[j])
            head = bytearray(b"\x00\xff\x21\x01" + bytes([int(self.tport[j])]))
            last = origin
            order = np.argsort(start, kind="stable")
            if cnt is None:  # (each copy where it began, PLAN B1)
                if len(order):
                    mem = np.zeros(13 * len(order) + 16, np.uint8)
                    w, last = _held_loops()[1](start[order], held[order], vel[order], nc, origin, mem)
                    head += mem[:w].tobytes()
                    del mem
                last = int(last)
            else:
                for i in order.tolist():  # (a key's copies together, at its newest note-on)
                    q = int(held[i])
                    ch = nc if nc >= 0 else q >> 8
                    on = bytes([0x90 | ch, q & 255, max(1, int(vel[i]))])
                    head += _vlq(int(start[i]) - last) + on + (b"\x00" + on) * (int(cnt[i]) - 1)
                    last = int(start[i])
            # (the copy's first wait was counted from t_pre: the gap from the last held note to t_pre first)
            head += _vlq(t_pre - last) + b"\xff\x01\x00"
            if self.sysex:  # (31-EDO: a GM / GS reset in the file wipes our tuning too: sent again right after it)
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
    """A piece sized for counted notes (Maker.piece_most, COUNTED_MOST) that has to go plain: the caller cuts it to
    plain sizes (ahead_pieces.card_piece)."""


class _NoFile:
    def __enter__(self):
        return None

    def __exit__(self, *a):
        return False


# (piece_track's counted-notes arguments when a piece isn't counted: bars, bar_ch, ev_key, ev_sig, nev)
_NO_EVENTS = (np.zeros(0, np.int64), np.zeros(256, np.uint8), np.zeros(0, np.int64), np.zeros(0, np.uint8),
              np.zeros(2, np.int64))
_EMPTY = np.zeros(0, np.int64)
COUNTED_BATCH = 4 << 20  # notes gathered before they're sorted + folded (PLAN D2: ~70 MB; the folded runs stay)
SORT_WORKERS = max(1, min(8, (os.cpu_count() or 2) - 2))  # threads sorting / merging counted batches (PLAN E3: the
# compiled loops let go of Python's lock; a piece is made one at a time, on the graphics card, so they're free)
_POOL = []


def _sort_pool():
    if not _POOL:
        from concurrent.futures import ThreadPoolExecutor
        _POOL.append(ThreadPoolExecutor(SORT_WORKERS, thread_name_prefix="counted sort"))
    return _POOL[0]


WALK_BATCH = 1 << 20  # notes a walking thread gathers before it sorts them (each thread has lists that long)
WALK_SLICE = 2 << 20  # ... and the bytes of a big track it walks at a time (so a slice's notes fit a batch)
SLAB_BYTES = 64 << 20  # a time slab of a counted piece: about this many bytes of the tracks (_Runs.fork)
SLABS_MOST = 256
WALK_GROUPS = 8  # groups of tracks a walking thread (walked in the song's order: the ones done are merged into one
# list while the rest are walked, so only the groups being walked hold their notes unfolded)
WALK_WORKERS = max(1, min(8, (os.cpu_count() or 2) // 2))  # threads walking a counted piece's tracks (half the cores:
# the walk, its reads and the sorting let go of Python's lock; the card's own piece runs beside them)
_WALKERS = []


def _walk_pool():
    """(its own pool: a walker waits for the sorting pool's jobs, never the other way round)"""
    if not _WALKERS:
        from concurrent.futures import ThreadPoolExecutor
        _WALKERS.append(ThreadPoolExecutor(WALK_WORKERS, thread_name_prefix="counted walk"))
    return _WALKERS[0]


class _Stop:
    """A piece's stop sign for its walking threads: the caller's cancel (a threading.Event or None), or set here
    when one of them fails (the others end at their next track / slice instead of walking a dead piece)."""

    def __init__(self, cancel):
        self.cancel, self.own = cancel, threading.Event()

    def is_set(self):
        return self.own.is_set() or (self.cancel is not None and self.cancel.is_set())

    def set(self):
        self.own.set()


class _Tally:
    """A count shared by a piece's walking threads."""

    def __init__(self):
        self.n, self.lock = 0, threading.Lock()

    def add(self, n):
        with self.lock:
            self.n += n
            return self.n


class _Once:
    """A job run once, whoever calls it (a pool that refused it may still hold it in its queue and run it later,
    beside the caller doing it itself): a second call waits for the first and gives its answer."""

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
    """job() run here, as a finished pool job (its answer or its error inside)."""
    from concurrent.futures import Future
    f = Future()
    try:
        f.set_result(job())
    except BaseException as e:
        f.set_exception(e)
    return f


def _closing(e):
    """Whether a pool's RuntimeError says it is shut (the program closing), not that no thread could be started."""
    return "shutdown" in str(e)


def _groups(todo, most):
    """midi's todo rows cut into at most about `most` groups of neighbours, each about as many bytes to walk (never
    under WALK_SLICE: a group has batches of its own)."""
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
    """Two sorted, folded batches (keys, velocities, counts) as one: a's runs first where the keys are the same."""
    (ak, asg, ac), (bk, bsg, bc) = a, b
    size = len(ak) + len(bk)
    ok, osg, oc = np.empty(size, np.int64), np.empty(size, np.uint8), np.empty(size, np.int64)
    got = _counted_loops()[1](ak, asg, ac, len(ak), bk, bsg, bc, len(bk), ok, osg, oc)
    if got < size // 2:  # (folded to under half: its own small copy, the big lists let go)
        return ok[:got].copy(), osg[:got].copy(), oc[:got].copy()
    return ok[:got], osg[:got], oc[:got]


class _Batches:
    """Counted notes gathered a batch at a time (piece_track puts them in), each batch sorted + folded on another
    core and kept in order in `stack` (oldest = earlier tracks first). A _Runs is one; a walking thread has one of
    its own (_Runs.fork), joined back in the tracks' order."""

    def __init__(self, bars, bar_ch, bits, busy_most):
        self.bars, self.bar_ch, self.bits, self.busy_most = bars, bar_ch, bits, busy_most
        self.cap, self.n = COUNTED_BATCH, 0
        self.k = self.s = self.c = None  # (made at the first room())
        self.nev = np.zeros(2, np.int64)
        self.stack = []  # (folded lists or their jobs, oldest first: flush)
        self.t = None  # (the sort's own lists, kept by a walking thread's batches)
        self.sysex = False
        self.slabs = None  # (a walking thread's: its own entry in each time slab, _Runs.fork)
        self.passed_to = 0  # (... the slabs it has said are whole)
        self.last_track = False  # (... walking its group's last track: slabs behind it are whole)

    def _new(self):
        # (nothing filled in: the walk writes keys + velocities, took() / held() the counts)
        self.k = np.empty(self.cap, np.int64)
        self.s = np.empty(self.cap, np.uint8)
        self.c = np.empty(self.cap, np.int64)

    @property
    def views(self):
        if self.k is None:
            self._new()
        return self.bars, self.bar_ch, self.k[self.n:], self.s[self.n:], self.nev

    def room(self, need):
        """Room for `need` more (a track's read // 3: an event takes 3 bytes at least); piece_track's arguments."""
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
        """After piece_track: what it put in counted (one each)."""
        got = int(self.nev[0])
        self.c[self.n:self.n + got] = 1
        self.n += got
        self.sysex |= bool(self.nev[1])

    def flush(self):
        """The batch sorted + folded (on a sorting thread; a walking thread's own: here), kept in order in the stack
        (oldest = earlier tracks first); merged down as neighbours get ready (_tier) and in _Runs.acc (Shinki's
        457 s, 359 batches merged one by one took 50 s)."""
        if not self.n:
            return
        sort, _, _, _ = _counted_loops()
        n, k, s, c, bits = self.n, self.k, self.s, self.c, self.bits
        self.n = 0
        if self.busy_most is None:
            # (one of several walking threads sorts its own: handed over, they mostly waited for the sorting
            # threads. Its lists and the sort's are used again batch after batch: fresh ones cost as much as the walk)
            if self.t is None or len(self.t[0]) < n:
                self.t = np.empty(self.cap, np.int64), np.empty(self.cap, np.uint8), np.empty(self.cap, np.int64)
            m = sort(k, s, c, n, *self.t, bits)
            # (cut at the slabs' ticks, each stretch onto this group's stack in its slab: _Runs.join)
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
        # (PLAN E3: sorted on the other cores while the walk goes on; Shinki's 432 s, 137 batches = 9 s on one)
        job = _Once(job)  # (sorted in place: never twice, were it refused yet still run by the pool)
        try:
            self.stack.append(_sort_pool().submit(job))
        except RuntimeError:  # (the program is closing: its pool won't take more, hunt 11-04: errors.log at close)
            self.stack.append(job())
        self._new()
        _tier(self.stack)
        busy = [f for f in self.stack if not isinstance(f, tuple) and not f.done()]
        if len(busy) > self.busy_most:  # (batches waiting to be sorted held at most this many: memory)
            busy[0].result()


    def passed(self, tick):
        """(a walking thread's, on its group's last track) Every note still to come is on `tick` or later: the
        slabs wholly before it are whole for this group (merged with its neighbours' right away, _Runs.join)."""
        upto = int(np.searchsorted(self.bounds, tick, "right"))
        if upto > self.passed_to:
            self.flush()
            with self.lock:
                for e in self.slabs[self.passed_to:upto]:
                    e.whole = True
            self.passed_to = upto

    def done(self):
        """(a walking thread's) Its group is walked: the last batch sorted, every slab whole, its lists let go."""
        self.flush()
        with self.lock:
            for e in self.slabs:
                e.whole = True
        self.k = self.s = self.c = self.t = None


class _Slab:
    """One group's sorted batches inside one time slab (oldest first), and whether more can still come."""
    __slots__ = ("whole", "stack")

    def __init__(self):
        self.whole, self.stack = False, []


def _settled(st):
    """A stack of sorted batches (lists or their jobs) as one list (None when empty): what is being sorted / merged
    waited for, neighbours merged as they come (_tier), the rest one after another from the newest, smallest ones
    (all pairs at once held every list twice)."""
    from concurrent.futures import FIRST_COMPLETED, wait
    while True:
        busy = _tier(st)
        if not busy:
            break
        wait(busy, None, FIRST_COMPLETED)  # (only the jobs still running: with finished ones too it never slept)
    parts = [f if isinstance(f, tuple) else f.result() for f in st]
    while len(parts) > 1:
        b = parts.pop()
        parts[-1] = _merged(parts[-1], b)
        del b
    st[:] = parts
    return parts[0] if parts else None


def _tier(st):
    """A stack of sorted batches (lists or their jobs, oldest first): neighbours both ready, the later one at least
    half the earlier one's size, merged now on another core (the same stacks of notes come from track after track,
    so merged lists stay small: Shinki's 440 s held 128 batches, ~8 GB, until the piece's end). Only ready ones: no
    job ever waits for another. Returns the jobs still running."""
    i = len(st) - 2
    while i >= 0:
        a, b = st[i], st[i + 1]
        if (isinstance(a, tuple) or a.done()) and (isinstance(b, tuple) or b.done()):
            a = st[i] = a if isinstance(a, tuple) else a.result()
            b = st[i + 1] = b if isinstance(b, tuple) else b.result()
            if 2 * len(b[0]) >= len(a[0]):
                try:
                    st[i:i + 2] = [_sort_pool().submit(_merged, a, b)]
                except RuntimeError:  # (closing)
                    st[i:i + 2] = [_merged(a, b)]
        i -= 1
    return [f for f in st if not isinstance(f, tuple) and not f.done()]


COUNTED_SLICE = 8 << 20  # bytes of a track walked at a time in a counted piece (checkpoints are <= 0.5 MB apart)
CARRY_ENDED_S = (5.0, 2.0, 1.0, 0.5, 0.25, 0.0)  # seconds of notes ended before a piece handed to it too (their release
# tails: Shinki 470 s needed 5 s, 1 s left a click; a dense wall starts its pieces 0.02 s early), less when ...
CARRY_ROWS_MOST = 16 << 20  # ... that is more than this many rows (19 bytes each: ~300 MB at most)
RELEASE_SPARE_S = 0.1  # carried past the soundfonts' longest release too (pieces start up to 0.02 s early in walls)


_PAIRING_CCS = np.array([64, 66, 120, 123, 124, 125, 126, 127])  # (sustain, sostenuto, all sound / notes off, modes)
_PAST_LOCK = threading.Lock()
PASTS_KEPT = 64  # places a song's controllers are kept summed up at (LoadedSong._past)


def _pairs_oddly(code):
    """Which controller events pair offs in ways counting can't follow (_Runs.__init__, bit 2)."""
    d1 = (code >> 8) & 127
    pressed = ~np.isin(d1, (64, 66)) | (((code >> 16) & 127) >= 64)
    return ((code & 0xF0) == 0xB0) & np.isin(d1, _PAIRING_CCS) & pressed


def _rpn_walk(n, v):
    """One channel's RPN / NRPN events (_RPN controllers n, their values v, in time): which of them put a parameter's
    value in force = its last (places, each parameter's together, the newest set last), each one's selection (kind:
    True = RPN, MSB, LSB), the places of the two events that selected it, and the end's selection (kind or None, the
    places of its MSB / LSB or -1, the last selection of the other kind before it or -1)."""
    pos = np.arange(len(n))
    picks = np.isin(n, (98, 99, 100, 101))
    rpn = n >= 100

    def latest(where):  # (each event's last one in `where` up to it, -1 = none)
        return np.maximum.accumulate(np.where(where, pos, -1)) if len(pos) else pos
    pick = latest(picks)
    kind = np.where(pick >= 0, rpn[pick], False)
    before = latest(picks & (np.r_[False, kind[:-1]] != rpn) | picks & (np.r_[-1, pick[:-1]] < 0))  # (where the run of
    # selections of one kind began: picking the other kind forgets the MSB and LSB)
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
    """One channel's RPN / NRPN events (as _rpn_walk) -> [(the place it was set at, rows)] that put it in the same
    state, rows = (status, controller, value): each parameter's last values with its own selection, the newest set
    last, then the selection in force."""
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
        out.append((len(n) - 1, pick(True, 127, 127)))  # (as GM advises after setting one)
    return out


def rpn_rows(ch, n, v):
    """rpn_settings' rows alone."""
    return [r for _, rows in rpn_settings(ch, n, v) for r in rows]


def _still_matters(code):
    """The events (LoadedSong._controls' codes, in time) that _channel_rows can still read whatever comes after them,
    as places in code, in order: each port + channel's last of every controller / bend / pressure / instrument, the
    banks before that instrument, each RPN / NRPN parameter's last values with the selections they went to, and the
    selection in force."""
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
    """(PLAN D2) A Merlin piece's notes from all its tracks as stacks with a count: gathered a batch at a time
    (piece_track puts them in), each batch sorted by tick + place (stable: the tracks' order kept, as a synth merges
    them) and folded (identical ones back to back = one with a count), merged into what came before. Notes on a port +
    channel with a controller at that tick inside the tracks' own bytes stay there (bars: the order between tracks
    matters there). Memory: a batch + the folded runs (a dense wall's piece: 402 k of 253 M)."""

    def __init__(self, song, base_t, t_pre, t_copy, reorder=True):
        self.song, self.base = song, base_t
        tick, code = song._controls(t_pre, t_copy + 1)
        pc = ((code >> 24) & 15) * 16 + (code & 15)
        self.bars = np.unique((tick << 8) | pc).astype(np.int64)
        self.bar_ch = np.zeros(256, np.uint8)
        self.bar_ch[np.unique(pc)] = 1
        # (bit 2: a tick's offs NOT sorted before its ons: everywhere when asked, else on channels that ever had a
        # pedal pressed / all-notes-off / mode change: they pair offs in ways counting can't follow,
        # midi_piece.order_ok. A pedal only LET GO (value < 64: Merlin's down is >= 64, and up then changes nothing)
        # doesn't count: Shinki lets go of it on 11 channels at 1.5 s, which left them out of the carried notes and
        # rang a tail on after the end)
        _, self.pedal, top = song._past(t_copy + 1)  # (port + channels never carried)
        self.bar_ch[self.pedal] |= 2
        # (CC 72 Release time above 64 lengthens every release: Kestrel adds 6e-5 s x (value - 64)^3, bank.rs TimeMod)
        self.release_add = 6e-5 * max(0, top - 64) ** 3
        if not reorder:
            self.bar_ch |= 2
        self.carry_at = None  # (a tick the notes still sounding at are handed to the next piece: midi())
        self.carry_f = None  # (... the frame that next piece starts at)
        self.dry = False  # (a lead-up's piece: only the hand-over, no tracks written)
        _Batches.__init__(self, self.bars, self.bar_ch, int(t_copy - base_t + 1).bit_length() + 16, 2 * SORT_WORKERS)

    def fork(self, groups, t_lo, t_hi, size):
        """Batches of their own for each of `groups` walking jobs (join() takes them back). The piece's ticks t_lo ..
        t_hi (`size` bytes to walk) are cut into SLAB_BYTES time slabs: each job files its sorted notes by slab, and
        a slab is merged across neighbouring groups as soon as they are past it."""
        n = int(min(SLABS_MOST, max(1, size // SLAB_BYTES)))
        bounds = np.unique(np.linspace(t_lo, t_hi, n + 1)[1:-1].astype(np.int64))  # (where a slab ends, the next starts)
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
        """_join, and on any error (a walk's read, a merge out of memory): the other walks stopped and waited for,
        every list let go, then the error passed on (they walked the dead piece to its end and its lists stayed)."""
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
        """The walking jobs' notes (parts, each with its walk's job, in the tracks' order) put before whatever comes
        after them. While they walk, in every slab the neighbouring groups that are past it become one stack and
        are merged down (_tier): the same stacks of notes come from track after track, and kept apart to the end a
        wall's piece held ~6 GB of lists (a giant track's own notes fold only against the other tracks'). The
        slabs don't share a tick, so at the end they are put one after another. Returns what the walks gave."""
        from concurrent.futures import FIRST_COMPLETED, wait
        while True:
            left = [w for w in walks if not w.done()]
            for w in walks:
                if w.done() and w.exception() is not None:  # (said at once, not after the others' walks)
                    raise w.exception()
            with self.lock:
                for chain in self.chains:
                    k = 0
                    while k < len(chain):
                        e = chain[k]
                        if e.whole:
                            while k + 1 < len(chain) and chain[k + 1].whole:
                                gone = chain.pop(k + 1)  # (its walking job still holds it: its lists not kept there)
                                e.stack += gone.stack
                                gone.stack = None
                            _tier(e.stack)
                        k += 1
            if not left:
                break
            wait(left, 0.1, FIRST_COMPLETED)
        gave = [w.result() for w in walks]  # (a walk's error raised here)
        if any(len(chain) != 1 or not chain[0].whole for chain in self.chains):  # (a walk stopped half-way)
            return [None]
        self.sysex |= any(p.sysex for p in parts)
        for chain in self.chains:  # (every slab's last merges started, then each waited for)
            _tier(chain[0].stack)
        lists = [x for x in (_settled(chain[0].stack) for chain in self.chains) if x is not None]
        self.chains = None
        if lists:
            self.stack = [lists[0] if len(lists) == 1 else tuple(np.concatenate(col) for col in zip(*lists))] + self.stack
        del lists
        return gave

    def held(self, j, start, qs, vel, cnt):
        """Track j's held copies (start ticks, channel x 256 + key, velocities, counts or None = one each), in the
        order its head would write them."""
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
        """How far back ended notes are carried, longest first (fewer when that is too many rows): CARRY_ENDED_S, or
        no further than the soundfonts' longest release can still sound (+ CC 72 lengthening it, + RELEASE_SPARE_S).
        Shinki's end: 1.6 G carried copies Merlin re-rendered gave a ~-60 dBFS rounding tail for ~4 s."""
        most = getattr(self.song, "release_s", None)
        if most is None:
            return CARRY_ENDED_S
        most = most + self.release_add + RELEASE_SPARE_S
        if most >= CARRY_ENDED_S[0]:
            return CARRY_ENDED_S
        return (most,) + tuple(b for b in CARRY_ENDED_S if b < most)

    def _carry(self, ak, asg, ac):
        """The notes still sounding at carry_at, as this piece's synth pairs them (held copies + every note up to
        there, first in first out), handed to the piece starting there (song._carried): each at its own note-on with
        its count, all tracks together (over HELD_EXACT_MOST a key's copies were struck at its newest note-on: after
        Shinki's wall 800 M copies begun at 457.5 s struck again at every piece, a held chord instead of a decay).
        Port + channels with a pedal / all-notes-off, or a controller in the piece (notes left in the tracks' bytes),
        aren't carried: the next piece finds theirs track by track."""
        take = np.zeros(len(ak), np.int64)
        lim = (self.carry_at - self.base) << 16
        song = self.song
        at_f = song.frame(self.carry_at)
        for back in self._carry_backs():  # (notes ended this long before too: their release tails, 0.02 s early in walls)
            w = max(self.base, song.tick_at(max(0, at_f - int(back * RATE))))
            if _open_loop()(ak, asg, ac, len(ak), lim, (w - self.base) << 16, take) <= CARRY_ROWS_MOST:
                break
        pick = np.flatnonzero(take)
        carried = ~(self.pedal | ((self.bar_ch & 1) == 1))
        pick = pick[carried[(ak[pick] >> 8) & 255]]
        # (19 bytes a row: tick, port + channel x 128 + key, velocity (0 = an off), count)
        song._keep_carry({"at": self.carry_at, "f0": self.carry_f, "pcs": carried,
                          "tick": (ak[pick] >> 16) + self.base, "pk": ((ak[pick] >> 1) & 32767).astype(np.uint16),
                          "vel": asg[pick].copy(), "cnt": take[pick]})

    def carried(self, carry, floor):
        """The notes handed over by the piece before (_carry), into this piece (before held(): all before t_pre, in
        the order that piece's synth paired them): note-ons (vel > 0; older than floor = at floor) and offs."""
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
        """Whether track j's held copies (start ticks, channel x 256 + key, velocities) hold one on t_pre (or after)
        whose order there matters (call before held()). One on t_pre = struck at t_pre before the checkpoint there
        (Shinki 458 s: notes begun and ended at t_pre, a checkpoint between). Written in its track's head it comes
        after the tracks before it and before the rest's events at t_pre; counted, after every track's. The same
        then when: no controller of its port + channel at t_pre (those stay in the tracks), and among the counted
        notes of its port + channel + key at t_pre no note-on of another velocity (an order between note-ons decides
        which copy an off ends later; offs before ons: midi_piece.order_ok checks them), none at all on a channel
        kept in order (bar_ch bit 2: ons and offs there in the order put in)."""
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
        there = {}  # port + channel + key -> velocities of its note-ons at t_pre (0 = an off, or kept in order)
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
        """Everything folded so far as one list: the sorted batches merged, neighbours only (the earlier tracks'
        runs first)."""
        self.flush()
        got = _settled(self.stack)
        return got if got is not None else (np.zeros(0, np.int64), np.zeros(0, np.uint8), np.zeros(0, np.int64))

    ROWS = 1 << 22  # (counted notes written at a time)
    TURN = 1 << 19  # (... turned into frames at a time, on each core: a few lists that long each)

    def tracks(self, rt):
        """The ports the counted notes are on (write() makes each one's track), their ticks turned into the piece's
        frames (rt = its Retime). None when a tick's offs sorted before its ons would pair differently (the caller
        keeps the tracks' order)."""
        ak, asg, ac = self.acc
        self.k = self.s = self.c = None
        self.stack = []
        out = []
        if not len(ak):
            if self.carry_at is not None:  # (nothing sounding: an empty hand-over, the chain goes on)
                self._carry(ak, asg, ac)
            return out
        _, _, write, ok = _counted_loops()
        if not ok(ak, asg, ac, len(ak), self.bar_ch):
            return None
        if self.carry_at is not None:
            self._carry(ak, asg, ac)
        if self.dry:
            return out
        # (in frames here, a stretch at a time on the other cores, in place: written as ticks and then again in
        # frames (Retime.append), a wall's 500 MB track was walked twice and held ~4.5 GB more at once)
        self.zero = int(rt.frames_at(np.array([rt.origin], np.int64))[0])  # (the frame its first message is on)
        base, zero = self.base, self.zero

        def turn(a):
            k = ak[a:a + self.TURN]  # (changed in place: never twice, _Once)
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
        except RuntimeError:  # (closing, or no new thread to be had: the rest done here)
            pass
        ports = sum(j() for j in jobs)  # (each one's answer: waited for, or done here when no thread took it yet)
        self._acc = ak, asg, ac
        return np.flatnonzero(ports).tolist()

    def write(self, buf, ports):
        """Each port's counted notes (tracks() said which) as a track chunk onto the end of buf, a stretch at a
        time; the notes let go of after."""
        ak, asg, ac = self._acc
        self._acc = None
        write, n = _counted_loops()[2], len(ak)
        mem = np.empty(min(n, self.ROWS) * 32 + 16, np.uint8)
        for port in ports:
            at = len(buf)
            buf += b"MTrk\x00\x00\x00\x00" + _vlq(self.zero) + b"\xff\x21\x01" + bytes([port])
            last = 0  # (the frame of the port's last note written, from the first message's)
            for a in range(0, n, self.ROWS):
                b = min(n, a + self.ROWS)
                w, end = write(ak[a:b], asg[a:b], ac[a:b], b - a, port, -last, mem)
                if w:
                    buf += memoryview(mem)[:w]
                    last += int(end)
            buf += b"\x00\xff\x2f\x00"
            buf[at + 4:at + 8] = (len(buf) - at - 8).to_bytes(4, "big")


SYSEX_SCAN = 1 << 20  # bytes of a track looked through for SysEx before its first note (set-up sits at the start)
_RPN = (6, 38, 98, 99, 100, 101)  # data entry MSB / LSB, NRPN LSB / MSB, RPN LSB / MSB: kept as groups
_BANK = (0, 32)
_RESET = 121  # reset all controllers: drops these (GM's list) where they came before it
_RESETS = (1, 11, 64, 65, 66, 67)


def _channel_rows(code):
    """One port + channel's events (status | data 1 << 8 | data 2 << 16, in time order) -> the rows that put it in
    the same state at a piece's start (see LoadedSong._setup)."""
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
    # instrument: the bank as it was at the last program change, the program, then the bank now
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
    # plain controllers, bend, pressure: the last of each still in force (84 = the key the next note glides from: spent)
    plain = live & ((cc & ~np.isin(d1, _RPN + _BANK + (84,))) | (st == 0xE0) | (st == 0xD0))
    idx = np.flatnonzero(plain)
    if len(idx):
        key = np.where(cc[idx], d1[idx], 200 + (st[idx] >> 4))
        _, first = np.unique(key[::-1], return_index=True)
        for i in idx[np.sort(len(idx) - 1 - first)].tolist():
            s = int(st[i])
            rows.append((s | ch, int(d1[i]), 0 if s == 0xD0 else int(d2[i])))
    # RPN / NRPN: each parameter's last values, sent with its own selection; then the selection in force
    idx = np.flatnonzero(cc & np.isin(d1, _RPN))
    return rows + rpn_rows(ch, d1[idx], d2[idx])


# GM System On / Off (7E <dev> 09 01..03) and GS Reset (41 <dev> 42 12 40 00 7F) as a file stores them (F0, a
# one-byte length, the data): the resets a synth's scale tuning goes with (Kestrel's sysex_event: ResetParts)
_SYSEX_RESETS = re.compile(rb"\xf0([\x00-\x7f])(?:\x7e[\x00-\x7f]\x09[\x01-\x03]|\x41[\x00-\x7f]\x42\x12\x40\x00\x7f)")


def _retuned(body, port, sysex):
    """body (a track's copied bytes) with 31-EDO's tuning (sysex = {port: SMF SysEx events}, playback.edo_sysex)
    sent again right after each reset in it, on our tuned ports (a port change around them, then back to the
    track's own port): a GM / GS reset mid-song wiped the tuning of the rows played in 31-EDO until the next piece
    (hunt 2026-11-13; the user's rule: our tuning sent again after a reset). Bytes looking like a reset that aren't
    one only send the same tuning again (harmless)."""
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
    """([(tick, F0 / F7 event bytes)] in a track's bytes up to its first note-on, done): done = it got there (or
    to the track's end / a broken event); False = b ended first (read more)."""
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
            return out, True  # (a broken track: stop looking)
        hi = run & 0xF0
        if hi == 0x90:
            if p + 1 >= n:
                return out, False
            if b[p + 1] > 0:
                return out, True  # (the first note: set-up is before it)
        p += 1 if hi in (0xC0, 0xD0) else 2
    return out, False


def song_for(lm, own, muted=(), chain=()):
    """A LoadedSong (lm not None) or own itself."""
    return own if lm is None else LoadedSong(lm, own, muted, chain)


__all__ = ["LoadedSong", "song_for", "POST_S", "PRE", "Song"]
