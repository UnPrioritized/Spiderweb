"""A loaded MIDI file (Load MIDI, user 2026-10-23): its notes are never copied into Spiderweb's shapes. The file
stays the boss; Spiderweb keeps what the loading pass found (files/midi_index.py): per track an index to start
reading its notes anywhere, its key range, its own small picture, its tempos / names, and the overview picture of
the whole song. "Keep in memory" keeps the tracks' bytes too (read from there instead of the file).

Loader.run() reads the file once (every track checked + fingerprinted + indexed in the same read, on several
cores), then LoadedMidi holds the result."""

import hashlib
import json
import os
import threading
import time

import numpy as np

from files import midi_index, midi_scan, speed
from files.midi_index import (CC_KINDS, CC_MOST, GO, GRID_MOST, MORE_CC, MORE_CP, MORE_ENT, MORE_GRID, MORE_KEYS,
                              MORE_META, MORE_POOL, META_KEEP, QS, X_CCOVER, X_END, X_FIRST, X_GHI, X_GLO, X_HANG,
                              X_KHI, X_KLO, X_LONG, X_NCC, X_NCP, X_NENT, X_NMETA, X_NOTES, X_ORPHAN, X_STOP, X_TICK,
                              X_ZERO)
from files.midi_read import HASH_KIND, PIECE, Cancelled, MidiError, MidiFile
from notes import loaded_map

PIC_COLS = 1024  # columns at most across a track's picture
PLAIN_MOST = 16 << 20  # max file bytes for plain Python loading (~1-2 MB a second)
MARK_MOST = 1 << 26  # ticks marked per window (a byte each)
MARK_WINDOWS = 64  # windows at most; a longer song: LoadedMidi._sparse_anchors
SPARE = 2 << 30  # "Keep in memory" only with this much memory free (user 2026-10-23)
TEMPO, NAME, PORT, TIME_SIG, KEY_SIG = 0x51, 0x03, 0x21, 0x58, 0x59
PAIRING = "fifo"  # first on, first off, as Domino (user 2026-10-23); saved in project files
NO_LANES = (np.zeros(0, np.int64), np.zeros(0, np.int64))
EXTRACT_ASK, EXTRACT_MOST = 1_000_000, 10_000_000  # Extract: asks past the first count, refuses past the second
NO_SKIP = np.zeros(0, np.int64)
TAKEN_SPARE = 512 << 20  # bytes of Extract reads kept for undo / redo
# buckets across at most file bytes / BYTES_PER_COL, at least SMALL_COLS (else a tiny file could take GBs); a small file
# is walked once first for its length.
SMALL_COLS, BYTES_PER_COL = 4096, 64


class TrackInfo:
    """What the loading pass found in one track."""
    __slots__ = ("number", "notes", "zero", "hang", "orphan", "long", "klo", "khi", "first", "end", "last_tick",
                 "chn", "channel", "cp_off", "cp_tick", "cp_run", "cp_ent", "e_q", "e_cnt", "e_end", "e_vel", "m_tick",
                 "m_type", "m_len", "m_data", "name", "pic", "pic_klo", "pic_glo", "pic_pf", "pic_cols", "data",
                 "limit", "stopped", "c_tick", "c_code", "c_kinds", "cc_over")
    # c_tick / c_code: CC events, none if cc_over; c_kinds: [[channel * CC_KINDS + kind, n]], always filled.

    def metas(self, kind):
        """Kept meta events of one kind: [(tick, data bytes)]."""
        at = np.flatnonzero(self.m_type == kind)
        return [(int(self.m_tick[i]), bytes(self.m_data[i, :min(int(self.m_len[i]), META_KEEP)])) for i in at]


class LoadedMidi:
    def __init__(self, mf, mode, G, infos, levels, seconds, edges=None):
        self.mf, self.path, self.mode = mf, mf.path, mode
        self.ppq, self.G = mf.ppq, G
        self.tracks = infos  # in file order
        self.levels = levels  # [(cnt, top)] per level; level n = buckets of G << n ticks
        # uint8 per bucket: 2 = top track has a note start/end there, 1 = a track under it does
        self.edges = edges if edges is not None else [np.zeros(t.shape, np.uint8) for c, t in levels]
        self.keys = levels[0][0].shape[0]  # 128 or 256
        self.seconds = seconds
        self.from_index = False  # opened from its saved index (files/midi_saved.py)
        self.notes = sum(t.notes for t in infos)
        self.end = max((t.end for t in infos if t.notes), default=0)  # last note's end, in ticks
        self.last_tick = max((t.last_tick for t in infos), default=0)
        self.first = min((t.first for t in infos if t.notes), default=0)
        self._anchors = None  # cache of anchors(), read once
        # Hidden notes (Extract): h_* by track; skip_all[skip_at[n]:skip_at[n+1]] = track n's events left out; hide_ver
        # = changes
        self.boxes, self._taken = (), {}
        self.hide_ver = 0
        self.rechannel = None  # Track Properties' new channels per track; -1 = its own
        self.port_moved = None  # Track Properties' new ports, same way
        self.gone = frozenset()  # tracks removed in the track list: never drawn or played
        self.dense = None  # Kestrel (GPU)'s read-ahead of dense parts (files/play_dense.py)
        self.cc_over = any(t.cc_over for t in infos)  # more CC events than CC_MOST: none kept, only counted
        self._set_hidden(np.zeros(0, np.int64), *(np.zeros(0, np.int64) for _ in range(6)))
        self._level0 = None

    def counts(self):
        """Summary counts as a dict."""
        c = self.mf.counts()
        from files import midi_scan as S
        tempos = int(c[S.C_TEMPO])
        return {"notes": self.notes, "tracks": len(self.tracks),
                "with_notes": sum(1 for t in self.tracks if t.notes),
                "channels": bin(int(c[S.C_CHANNELS])).count("1"), "tempos": tempos,
                "zero": sum(t.zero for t in self.tracks), "hang": sum(t.hang for t in self.tracks),
                "orphan": sum(t.orphan for t in self.tracks), "long": sum(t.long for t in self.tracks),
                "damaged": [t.number for t in self.mf.damaged()], "resynced": list(self.mf.resynced),
                "keys_256": self.keys > 128, "seconds": self.seconds}

    def index_bytes(self):
        """Bytes the index + overview take (track data not counted)."""
        n = sum(a.nbytes for c, t in self.levels for a in (c, t)) + sum(e.nbytes for e in self.edges)
        for t in self.tracks:
            n += sum(getattr(t, k).nbytes for k in ("cp_off", "cp_tick", "cp_run", "cp_ent", "e_q", "e_cnt", "e_end",
                                                    "e_vel", "m_tick", "m_type", "m_len", "m_data", "pic", "c_tick",
                                                    "c_code", "c_kinds"))
        return n

    def held_bytes(self):
        return sum(len(t.data) for t in self.tracks if t.data is not None)

    def anchors(self, cancel=None, progress=None):
        """Note ticks and other ticks as sorted arrays; cancel() True stops it; progress(done, total) in bytes."""
        if self._anchors is not None:
            return self._anchors
        loops = speed.loops()
        marks = loops.midi_note_ticks if loops else midi_scan.note_ticks
        mf, done = self.mf, 0
        span = self.end + 1  # past the last note end nothing is an anchor
        size = min(span, MARK_MOST)
        windows = range(0, span, size)
        if len(windows) > MARK_WINDOWS:  # a huge-tick song: too many windows, so _sparse_anchors
            self._anchors = self._sparse_anchors(cancel, progress)
            return self._anchors
        total = sum(t.size for t in mf.tracks if t.whole) * len(windows)
        mark = np.zeros(size, np.uint8)
        buf = bytearray(PIECE)
        notes, other = [], []
        with open(mf.path, "rb") as f:
            watch = mf.watch()
            for base in windows:
                mark.fill(0)
                for t, info in zip(mf.tracks, self.tracks):
                    if not t.whole:  # damaged: tempo work locked for the file
                        continue
                    st = np.zeros(midi_scan.NT_SIZE, np.int64)
                    if info.data is not None:
                        marks(info.data, 0, len(info.data), True, mark, base, st)
                        done += t.size
                        continue
                    reader = mf.pieces_of(f, t.start, t.size, buf, watch)
                    filled, final = next(reader)
                    while True:
                        if cancel and cancel():
                            raise Cancelled()
                        view = np.frombuffer(buf, np.uint8, filled) if loops else memoryview(buf)[:filled]
                        used = marks(view, 0, filled, final, mark, base, st)
                        del view
                        done += used
                        if progress:
                            progress(done, total)
                        if final and used >= filled:
                            break
                        try:
                            filled, final = reader.send(used)
                        except StopIteration:
                            break
                notes.append(np.flatnonzero(mark & midi_scan.NOTE_TICK).astype(np.int64) + base)
                other.append(np.flatnonzero(mark == midi_scan.OTHER_TICK).astype(np.int64) + base)
        self._anchors = np.concatenate(notes), np.concatenate(other)
        return self._anchors

    def _sparse_anchors(self, cancel=None, progress=None):
        """anchors() for a song of very many ticks: reads events in order, window by window, skipping empty stretches;
        same answers."""
        from files.play_loaded import WANT, LoadedPlayer, _Scratch
        lp = LoadedPlayer(self, None, None)
        lp._sc = _Scratch(self.path if self.mode != "memory" else None)
        lp._file = lp._sc.file
        notes, other = [], []
        try:
            lp._table()
            whole = np.array([self.mf.tracks[int(n)].whole for n in lp.num], bool)
            lp.sk = np.zeros(0, np.int64)  # no event left out: hidden notes are in the file
            lp.sk_end = np.zeros(len(lp.num), np.int64)
            lp.off = ~whole  # damaged tracks: none, as the marks
            lp._placed(0)
            lp.sk_i[:] = 0
            total = int(lp.limit.sum()) or 1
            w0, span, end = 0, max(1, self.ppq), self.end
            while w0 <= end:
                if cancel and cancel():
                    raise Cancelled()
                live = ~lp.done & ~lp.off
                if not live.any():
                    break
                w1 = min(w0 + span, end + 1)
                todo = np.flatnonzero(live & (lp.nxt < w1))
                if not len(todo):  # nothing until the next event: jump there
                    nx = lp.nxt[live]
                    nx = nx[nx >= 0]
                    if not len(nx):
                        break
                    w0 = max(w1, int(nx.min()))
                    continue
                kept = [a.copy() for a in (lp.pos, lp.tick, lp.run, lp.nxt, lp.want, lp.done, lp.sk_i)]
                got = lp._read(todo, w1, None if w1 - w0 <= 1 else 4 * WANT)
                if got is None:  # too many events: retry a shorter window from the same place
                    lp.pos, lp.tick, lp.run, lp.nxt, lp.want, lp.done, lp.sk_i = kept
                    span = max(1, (w1 - w0) // 4)
                    continue
                ts, ms, _ = got
                st = ms & 0xF0
                is_note = (st == 0x80) | (st == 0x90)
                notes.append(np.unique(ts[is_note]))
                other.append(np.unique(ts[~is_note]))
                if progress:
                    progress(int(lp.pos.sum()), total)
                span = max(1, (w1 - w0) // 2) if len(ts) > 2 * WANT else (w1 - w0) * 2 if len(ts) < WANT // 4 \
                    else w1 - w0
                w0 = w1
        finally:
            lp._sc.close()
        n = np.unique(np.concatenate(notes)) if notes else np.zeros(0, np.int64)
        o = np.unique(np.concatenate(other)) if other else np.zeros(0, np.int64)
        return n.astype(np.int64), np.setdiff1d(o, n).astype(np.int64)

    def link(self):
        """What a project keeps to find this MIDI again (never its notes)."""
        return {"path": self.path, "size": self.mf.size, "mtime": self.mf.mtime, "hash": file_hash(self.mf),
                "mode": self.mode, "ppq": self.ppq, "pairing": PAIRING}

    def _set_hidden(self, trk, s, e, lane, vel, on, off):
        """Sort the hidden notes by track, then note-on place."""
        o = np.lexsort((on, trk))
        self.h_trk, self.h_s, self.h_e, self.h_lane, self.h_vel, self.h_on, self.h_off = (
            a[o] for a in (trk, s, e, lane, vel, on, off))
        n = len(self.tracks)
        self.h_at = np.searchsorted(self.h_trk, np.arange(n + 1)).astype(np.int64)
        ev_t = np.concatenate([self.h_trk, self.h_trk[self.h_off >= 0]])
        ev_p = np.concatenate([self.h_on, self.h_off[self.h_off >= 0]])
        o = np.lexsort((ev_p, ev_t))
        self.skip_all = np.ascontiguousarray(ev_p[o], np.int64)
        self.skip_at = np.searchsorted(ev_t[o], np.arange(n + 1)).astype(np.int64)

    def frozen(self, hide=True, spare=()):
        """Copy with the hidden notes frozen (undo / Extract during a background export change nothing in it); hide
        False = none hidden; spare: box keys whose notes stay visible."""
        return Frozen(self, hide, spare)

    def skip_of(self, n):
        """Track n's hidden events: sorted byte places."""
        return self.skip_all[self.skip_at[n]:self.skip_at[n + 1]]

    def hidden_open(self, n, at):
        """(lanes, counts) of track n's hidden notes sounding at byte place at."""
        a, z = self.h_at[n], self.h_at[n + 1]
        if a == z:
            return NO_LANES
        on, off = self.h_on[a:z], self.h_off[a:z]
        k = int(np.searchsorted(on, at))
        open_ = (off[:k] >= at) | (off[:k] < 0)
        if not open_.any():
            return NO_LANES
        return np.unique(self.h_lane[a:z][:k][open_], return_counts=True)

    def channel_of(self, number):
        return self.tracks[number].channel


class Frozen:
    """A frozen view of lm with its hidden notes as they were when made."""
    skip_of, hidden_open = LoadedMidi.skip_of, LoadedMidi.hidden_open

    def __init__(self, lm, hide, spare=()):
        self._lm = lm
        got = [lm._taken[k] for k in spare if k in lm._taken] if hide else []
        src = lm if hide and not got else LoadedMidi.__new__(LoadedMidi)
        if not hide:
            src.tracks = lm.tracks
            z = np.zeros(0, np.int64)
            LoadedMidi._set_hidden(src, z, z, z, z, z, z, z)
        elif got:  # every hidden note but the spared boxes'
            src.tracks = lm.tracks
            code = lm.h_trk * (1 << 40) + lm.h_on
            spared = np.concatenate([g["trk"] * (1 << 40) + g["on"] for g in got])
            keep = ~np.isin(code, spared)
            LoadedMidi._set_hidden(src, *(a[keep] for a in (lm.h_trk, lm.h_s, lm.h_e, lm.h_lane, lm.h_vel, lm.h_on,
                                                           lm.h_off)))
        for k in ("h_trk", "h_s", "h_e", "h_lane", "h_vel", "h_on", "h_off", "h_at", "skip_all", "skip_at"):
            setattr(self, k, getattr(src, k))

    def __getattr__(self, k):
        return getattr(self._lm, k)


def twins(lm):
    """Each track's number among the different ones (exact copies share it), or None = no copies; by fingerprint."""
    got = getattr(lm, "_twins", None)
    if got is None:
        seen, ids = {}, []
        for n, t in enumerate(lm.tracks):
            h = lm.mf.tracks[n].hash
            ids.append(seen.setdefault((h, t.notes, t.first, t.end) if h and t.notes else n, len(seen)))
        got = lm._twins = (ids if len(seen) < len(ids) else None,)
    return got[0]


def track_port(t):
    """Port of a track (its first FF 21 event; 0 if none)."""
    got = t.metas(PORT)
    return got[0][1][0] if got and got[0][1] else 0


def port_numbers(lm):
    """Port of every track, as an array."""
    return np.array([track_port(t) for t in lm.tracks], np.int64)


def file_tempos(lm):
    """The file's tempo changes as [(tick, us)]; on one tick the last in the file wins. Cached on lm."""
    if getattr(lm, "_file_tempos", None) is not None:
        return lm._file_tempos
    got = {}
    for t in lm.tracks:
        for tick, data in t.metas(TEMPO):
            if len(data) >= 3 and int.from_bytes(data[:3], "big"):
                got[tick] = int.from_bytes(data[:3], "big")
    out = []
    for tick, us in sorted(got.items()):
        if not out or out[-1][1] != us:
            out.append((tick, us))
    lm._file_tempos = out
    return out


def conductor_line(lm):
    """Conductor line from the file's tempos, time and key signatures."""
    from notes.meter import clean_keysigs, clean_sigs
    from notes.tempo import clean_tempo, empty
    ppq = lm.ppq or 480

    def every(kind):
        got = {}
        for t in lm.tracks:  # later tracks win on one tick
            for tick, data in t.metas(kind):
                got[tick] = data
        return sorted(got.items())
    line = empty()
    for tick, us in file_tempos(lm):
        # exact beat, never rounded (rounding put ticks a tick late)
        line["points"].append([tick / ppq, 60_000_000 / us, "hold", "", "lin", False, [0.5, 0.5]])
    line["sigs"] = clean_sigs([[round(tick / ppq, 9), d[0], 2 ** d[1]] for tick, d in every(TIME_SIG)
                               if len(d) >= 2 and d[1] <= 7])
    line["keysigs"] = clean_keysigs([[round(tick / ppq, 9), int.from_bytes(d[:1], "big", signed=True), d[1] == 1]
                                     for tick, d in every(KEY_SIG) if len(d) >= 2])
    return clean_tempo(line)


def moved_conductor(lm, saved, tempo, base=120.0):
    """conductor_line for a MIDI with changed bars (saved = app.loaded_map): outside them the file's tempos at shown
    ticks, inside the project's own line (user 2026-11-14)."""
    from notes import tempo as T
    from notes.tempo import clean_tempo
    line = conductor_line(lm)
    ppq = lm.ppq or 480
    tempo = tempo or {}
    chain = loaded_map.links(saved)
    ft = file_tempos(lm)
    if chain and ft:
        at = loaded_map.map_ticks(chain, np.array([x for x, _ in ft], np.int64)).tolist()
        got = {}
        for x, (_, us) in zip(at, ft):  # two on one shown tick: the later wins
            got[x] = us
        line["points"] = [[x / ppq, 60_000_000 / us, "hold", "", "lin", False, [0.5, 0.5]]
                          for x, us in sorted(got.items())]
        own = json.loads(json.dumps(tempo.get("points") or []))
        catch = json.loads(json.dumps(tempo.get("catch") or []))
        keep_catch = []
        for a, b in loaded_map.changed_spans(chain):
            line["points"] = _spliced(line["points"], own, a / ppq, b / ppq, base)
            keep_catch += [c for c in catch if a / ppq - 1e-9 <= c[0] < b / ppq - 1e-9]
        line["catch"] = sorted(keep_catch, key=lambda c: c[0])
        T.drop_loose(line["points"])
        if "every" in tempo:  # Interval of the kept ramps
            line["every"] = tempo["every"]
    line["sigs"] = json.loads(json.dumps(tempo.get("sigs") or line["sigs"]))
    line["keysigs"] = json.loads(json.dumps(tempo.get("keysigs") or line["keysigs"]))
    return clean_tempo(line)


def _spliced(pts, own, a, b, base):
    """pts with beats a..b taken from own; pts from b on after that"""
    from notes import tempo as T
    pts, own = json.loads(json.dumps(pts)), json.loads(json.dumps(own))
    for x in (a, b):
        T.split_at(pts, x, base)
        T.split_at(own, x, base)
    on_a = [p for p in own if abs(p[0] - a) < 1e-9]
    on_b = [p for p in own if abs(p[0] - b) < 1e-9]
    mid = [p for p in own if a + 1e-9 < p[0] < b - 1e-9]
    return [p for p in pts if p[0] < a - 1e-9] + on_a[-1:] + mid + on_b[:1] + _from(pts, b)


def _from(pts, b):
    """pts from beat b on; on b only the last point"""
    on = [p for p in pts if abs(p[0] - b) < 1e-9]
    return on[-1:] + [p for p in pts if p[0] > b + 1e-9]


CONDUCTOR_KEYS = ("points", "catch", "sigs", "keysigs")  # what a Conductor line can change in the file


def same_conductor(tempo, line, keys=CONDUCTOR_KEYS):
    """True if the Conductor line is still the file's own."""
    return all(json.dumps((tempo or {}).get(k) or []) == json.dumps(line.get(k) or []) for k in keys)


def tempo_tracks(lm, kinds=(TEMPO,)):
    """Numbers of the tracks holding meta events of these kinds."""
    return [t.number for t in lm.tracks if np.isin(t.m_type, kinds).any()]


def tempo_new(lm, tempo):
    """True if the Conductor's tempo differs from the file's; its tempo events are then written again."""
    return not same_conductor(tempo, conductor_line(lm), ("points", "catch"))


RETIME_ARRAYS_FROM = 4096  # events + signatures from which retime_for uses arrays


def _meta_table(rows, w):
    a = getattr(rows, "arr", None)  # tempo_file.Rows keeps its table in .arr
    return np.asarray(a if a is not None else list(rows), np.int64).reshape(-1, w)


def _meta_inserts(plan, tempo_on, sigs_on, targets, lm):
    """retime_for's inserts as (ticks, starts, bytes) arrays, same order as its lists; sorted by tick."""
    parts = {}  # track -> [(ticks, bytes (n, 7), sizes)]

    def rows(t, cols):
        b = np.zeros((len(t), 7), np.uint8)
        for i, c in enumerate(cols):
            b[:, i] = c
        return t, b, np.full(len(t), len(cols), np.int64)

    if tempo_on:
        a = _meta_table(plan["events"], 2)
        u = a[:, 1]
        got = rows(a[:, 0], [0xFF, 0x51, 0x03, (u >> 16) & 0xFF, (u >> 8) & 0xFF, u & 0xFF])
        for n in targets:
            parts.setdefault(n, []).append(got)
    if sigs_on:
        had = tempo_tracks(lm, (TIME_SIG, KEY_SIG))
        n = had[0] if had else (targets[0] if targets else 0)
        s, k = _meta_table(plan["sigs"], 3), _meta_table(plan["keys"], 3)
        parts.setdefault(n, []).append(rows(s[:, 0], [0xFF, 0x58, 0x04, s[:, 1], s[:, 2], 24, 8]))
        parts[n].append(rows(k[:, 0], [0xFF, 0x59, 0x02, k[:, 1] & 0xFF, (k[:, 2] != 0).astype(np.int64)]))
    out = {}
    for n, ps in parts.items():
        t = np.concatenate([p[0] for p in ps])
        b = np.concatenate([p[1] for p in ps])
        size = np.concatenate([p[2] for p in ps])
        order = np.argsort(t, kind="stable")
        t, b, size = t[order], b[order], size[order]
        out[n] = (t, np.concatenate([[0], np.cumsum(size)]), b[np.arange(7) < size[:, None]])
    return out


def retime_for(lm, tempo, plan, targets, bp=False):
    """midi_copy.Retime for exporting lm with a changed Conductor line; targets = track numbers for new tempo events; bp
    = time map (default: the plan's). Unchanged events stay as in the file."""
    from files.midi_copy import Retime
    if bp is False:
        bp = plan["bp"]
    keep_map = bp is not None
    tempo_on = tempo_new(lm, tempo) or keep_map  # a moved map: the file's tempos would land wrong
    sigs_on = not same_conductor(tempo, conductor_line(lm), ("sigs", "keysigs")) or keep_map
    drop = ([TEMPO] if tempo_on else []) + ([TIME_SIG, KEY_SIG] if sigs_on else [])
    if len(plan["events"]) + len(plan["sigs"]) >= RETIME_ARRAYS_FROM:  # millions of bars: arrays, not lists
        inserts = _meta_inserts(plan, tempo_on, sigs_on, targets, lm)
        return Retime(bp if keep_map else None, drop, inserts, tempo_tracks(lm, tuple(drop)) if drop else [])
    inserts = {}
    if tempo_on:
        for n in targets:
            inserts[n] = [(t, b"\xff\x51\x03" + int(u).to_bytes(3, "big")) for t, u in plan["events"]]
    if sigs_on:
        had = tempo_tracks(lm, (TIME_SIG, KEY_SIG))
        n = had[0] if had else (targets[0] if targets else 0)
        inserts.setdefault(n, [])
        inserts[n] += [(t, b"\xff\x58\x04" + bytes([top, power, 24, 8])) for t, top, power in plan["sigs"]]
        inserts[n] += [(t, b"\xff\x59\x02" + int(sf).to_bytes(1, "big", signed=True) + bytes([1 if mi else 0]))
                       for t, sf, mi in plan["keys"]]
    for events in inserts.values():
        events.sort(key=lambda e: e[0])  # stable: on one tick the tempo goes first
    return Retime(bp if keep_map else None, drop, inserts, tempo_tracks(lm, tuple(drop)) if drop else [])


def _lane_tops(e, lane):
    """Each lane's latest end so far (e sorted by lane). One pass when ticks span under 2^50 (lanes < 4096 fit 64 bits),
    else lane by lane."""
    if not len(e):
        return e.copy()
    lo = int(e.min())
    if int(e.max()) - lo < 1 << 50:
        shift = lane << 50
        return np.maximum.accumulate(e - lo + shift) - shift + lo
    top = np.empty_like(e)
    cut = np.flatnonzero(np.diff(lane)) + 1
    for a, b in zip(np.concatenate([[0], cut]).tolist(), np.concatenate([cut, [len(e)]]).tolist()):
        top[a:b] = np.maximum.accumulate(e[a:b])
    return top


def own_hits(lm, s, e, lane, cancel=None, progress=None, bp=None):
    """How many of Spiderweb's own notes (s, e, lane = channel x 256 + key) sound with a loaded note on the same channel
    + key. cancel() True = Cancelled; progress(done, total) in bytes; bp = (anchors, where they go) for a moved MIDI (s,
    e then shown ticks)."""
    n = len(s)
    if not n:
        return 0
    use_map = bp is not None
    if use_map:
        bp_n, bp_f = (np.ascontiguousarray(a, np.int64) for a in bp)
        chain = [(bp_n, bp_f)]
        from notes.loaded_shown import first_at
    else:
        bp_n = bp_f = np.zeros(1, np.int64)
        chain = None

    def prepared(s, e, lane):  # returns (s, e, lane, lane_at, top, order), sorted by lane then start
        order = np.lexsort((s, lane))
        s, e, lane = (np.ascontiguousarray(a[order], np.int64) for a in (s, e, lane))
        lane_at = np.searchsorted(lane, np.arange(QS + 1)).astype(np.int64)
        top = _lane_tops(e, lane)
        return s, e, lane, lane_at, top, order
    s, e, lane = (np.asarray(a, np.int64) for a in (s, e, lane))
    whole = prepared(s, e, lane)
    t0, t1 = int(s.min()), int(e.max())
    k_lo, k_hi = int((lane & 255).min()), int((lane & 255).max())
    hit = np.zeros(n, np.uint8)  # in the given order
    loops = speed.loops()
    busy = loops.midi_busy_hits if loops else midi_scan.busy_hits
    mf = lm.mf
    moved = lm.rechannel
    jobs = []
    for num, t in enumerate(lm.tracks):
        if use_map:  # track's span as shown: no overlap outside t0..t1
            t_first, t_end = (int(loaded_map.apply_link(bp_n, bp_f, np.int64(x))) for x in (t.first, t.end))
        else:
            t_first, t_end = t.first, t.end
        if (not t.notes or num in lm.gone or t_end <= t0 or t_first >= t1 or t.khi < k_lo or t.klo > k_hi
                or not len(t.cp_off)):
            continue
        if use_map:  # a checkpoint before t0 as shown
            j = max(0, int(np.searchsorted(t.cp_tick, first_at(chain, t0), "left")) - 1)
        else:
            j = max(0, int(np.searchsorted(t.cp_tick, t0, "right")) - 1)
        if moved is not None and num < len(moved) and moved[num] >= 0:
            # all its notes moved: read as on each channel it was written on
            mine = np.flatnonzero(lane >> 8 == moved[num])
            for ch in np.flatnonzero(t.chn).tolist():
                if len(mine):
                    got = prepared(s[mine], e[mine], ch * 256 + (lane[mine] & 255))
                    jobs.append((num, t, j, int(t.cp_off[j]), got[:5], mine[got[5]]))
        else:
            jobs.append((num, t, j, int(t.cp_off[j]), whole[:5], whole[5]))
    total, done = sum(job[1].limit - job[3] for job in jobs), 0
    buf = bytearray(PIECE)
    with open(mf.path, "rb") as f:
        watch = mf.watch()
        for num, t, j, start, (s, e, lane, lane_at, top), back in jobs:
            got = np.zeros(len(s), np.uint8)  # in this job's order
            cnt, since = np.zeros(QS, np.int64), np.zeros(QS, np.int64)
            e0, e1 = t.cp_ent[j], t.cp_ent[j + 1]
            qs = t.e_q[e0:e1].astype(np.int64)
            cnt[qs] = t.e_cnt[e0:e1]
            since[qs] = (loaded_map.apply_link(bp_n, bp_f, t.cp_tick[j]) if use_map else t.cp_tick[j])
            lanes, counts = lm.hidden_open(num, start)  # extracted notes are not sounding
            cnt[lanes] -= counts
            skip = lm.skip_of(num)
            st = np.zeros(midi_scan.BH_SIZE, np.int64)
            st[midi_scan.BH_TICK], st[midi_scan.BH_RUN] = t.cp_tick[j], t.cp_run[j]
            size = t.limit - start
            if t.data is not None:
                b = t.data[start:t.limit]
                busy(b, 0, len(b), start, skip, t1, st, cnt, since, lane_at, s, e, top, got, bp_n, bp_f, use_map)
                done += size
            elif size > 0:
                reader = mf.pieces_of(f, mf.tracks[num].start + start, size, buf, watch)
                filled, final = next(reader)
                at = start
                while True:
                    if cancel and cancel():
                        raise Cancelled()
                    view = np.frombuffer(buf, np.uint8, filled) if loops else memoryview(buf)[:filled]
                    used = busy(view, 0, filled, at, skip, t1, st, cnt, since, lane_at, s, e, top, got, bp_n, bp_f,
                                use_map)
                    del view
                    at += used
                    done += used
                    if progress:
                        progress(done, total)
                    if st[midi_scan.BH_STOP] or (final and used >= filled):
                        break
                    try:
                        filled, final = reader.send(used)
                    except StopIteration:
                        break
                reader.close()
            # still sounding: to the own notes' end, or the track's end
            at = t1 if st[midi_scan.BH_STOP] else max(int(st[midi_scan.BH_TICK]), t.last_tick)
            if use_map and not st[midi_scan.BH_STOP]:  # the walk's tick is the file's: map it to shown
                at = int(loaded_map.apply_link(bp_n, bp_f, np.int64(at)))
            for q in np.flatnonzero(cnt > 0).tolist():
                a, z = int(lane_at[q]), int(lane_at[q + 1])
                if z > a and at > since[q]:
                    got[a:z] |= ((s[a:z] < at) & (e[a:z] > since[q])).astype(np.uint8)
            hit[back] |= got
    lm.mf.same()
    return int(hit.sum())


def _clean_group(v):
    if not isinstance(v, dict) or not isinstance(v.get("boxes"), list) or not isinstance(v.get("tracks"), list):
        return None
    boxes = [[int(x) for x in b] for b in v["boxes"][:256] if isinstance(b, list) and len(b) == 4
             and all(type(x) is int for x in b) and b[0] < b[1] and b[2] <= b[3]]
    tracks = sorted({int(n) for n in v["tracks"] if type(n) is int and 0 <= n < 65536})
    if not boxes or not tracks:
        return None
    out = {"boxes": boxes, "tracks": tracks}
    chans = clean_chans(v.get("chans"))
    if chans:
        out["chans"] = chans
    if v.get("ports") is True:  # some notes come from tracks on another port (the export writes ports)
        out["ports"] = True
    sig = v.get("sig")  # signature of its notes as made (load_extract.untouched)
    if isinstance(sig, str) and len(sig) == 32 and all(c in "0123456789abcdef" for c in sig):
        out["sig"] = sig
    return out


def clean_chans(v):
    """Box group "chans" as read: sorted unique channels 0-15; none or all 16 = []."""
    chans = sorted({c for c in v if type(c) is int and 0 <= c <= 15}) if isinstance(v, (list, tuple)) else []
    return chans if len(chans) < 16 else []


def extract_groups(v):
    """Shape extract (one group or a list) as a list of groups; bad ones dropped."""
    if isinstance(v, list):
        return [g for g in (_clean_group(x) for x in v[:256]) if g is not None]
    g = _clean_group(v)
    return [g] if g is not None else []


def clean_extract(v):
    """Shape extract checked: one group, a list of groups, or None."""
    groups = extract_groups(v)
    return None if not groups else groups[0] if len(groups) == 1 else groups


def held_extract(sh):
    """All extract groups sh holds, merge parts included, as one extract value or None."""
    groups = extract_groups(sh.get("extract"))
    for p in _parts(sh):
        groups += extract_groups(held_extract(p))
    return clean_extract(groups)


def drop_extract(sh):
    """Remove the extract from sh and from its merge parts, in place."""
    sh.pop("extract", None)
    for p in _parts(sh):
        drop_extract(p)


def _parts(sh):
    return [p for k in ("merge", "unmerge") if isinstance(sh.get(k), dict) and isinstance(sh[k].get("parts"), list)
            for p in sh[k]["parts"] if isinstance(p, dict)]


def shape_boxes(shapes):
    """Every extract box the shapes hold, parts included, in order."""
    out = []
    for sh in shapes:
        out += group_boxes(extract_groups(sh.get("extract")))
        out += shape_boxes(_parts(sh))
    return out


def group_boxes(groups):
    """Boxes of extract-like groups as dicts (t0, t1, k0, k1, tracks, chans)."""
    return [{"t0": b[0], "t1": b[1], "k0": b[2], "k1": b[3], "tracks": g["tracks"],
             **({"chans": g["chans"]} if g.get("chans") else {})} for g in groups for b in g["boxes"]]


def box_groups(boxes):
    """Box dicts as extract-like groups, one per tracks + channels set."""
    out = {}
    for b in boxes:
        k = (tuple(b["tracks"]), tuple(clean_chans(b.get("chans"))))
        out.setdefault(k, []).append([b["t0"], b["t1"], b["k0"], b["k1"]])
    return [{"boxes": bs, "tracks": list(t), **({"chans": list(c)} if c else {})} for (t, c), bs in out.items()]


def extract_ports(shapes):
    """True when an Extract holds notes from another port."""
    return any(g.get("ports") for sh in shapes for g in extract_groups(sh.get("extract"))) or any(
        extract_ports(_parts(sh)) for sh in shapes)


def box_key(box):
    """An Extract box as a comparable tuple."""
    return (int(box["t0"]), int(box["t1"]), int(box["k0"]), int(box["k1"]), tuple(sorted(box["tracks"])),
            tuple(clean_chans(box.get("chans"))))


def boxes_meet(a, b):
    """True when two Extract boxes could hold the same notes."""
    a, b = box_key(a), box_key(b)
    return a[0] < b[1] and b[0] < a[1] and a[2] <= b[3] and b[2] <= a[3] and bool(set(a[4]) & set(b[4])) and (
        not a[5] or not b[5] or bool(set(a[5]) & set(b[5])))


def gather_box(lm, box, cancel=None, progress=None, most=None, held=False, chain=None, every=False):
    """Notes an Extract box takes, sorted by start, as arrays: trk, s, e, lane (channel x 256 + key), vel, on, off (-1 =
    never let go). most: stop past this many notes (Extract refuses). held: also notes from the checkpoint before t0 on,
    plus keys sounding at that checkpoint (held_s = its tick, held_e = latest end, held_lane). chain: box ticks are
    shown ticks; output stays in file ticks."""
    t0, t1, k0, k1, tracks, only = box_key(box)
    if chain:
        from notes.loaded_shown import first_at
        t0, t1 = first_at(chain, t0), first_at(chain, t1)
    loops = speed.loops()
    run = loops.midi_gather if loops else midi_scan.gather
    mf = lm.mf
    chans = np.ones(16, np.uint8)
    if only:
        chans[:] = 0
        chans[list(only)] = 1
    jobs, hold = [], []
    for n in tracks:
        t = lm.tracks[n] if 0 <= n < len(lm.tracks) else None
        if (t is None or not t.notes or t.end <= t0 or t.first >= t1 or t.khi < k0 or t.klo > k1
                or not len(t.cp_off) or not mf.tracks[n].whole):  # damaged tracks are only copied whole
            continue
        # checkpoint before t0, so its tick is shown before the area's start too (held_s)
        j = max(0, int(np.searchsorted(t.cp_tick, t0, "left" if chain else "right")) - 1)
        jobs.append((n, t, j, int(t.cp_off[j]), int(t.cp_tick[j]) if held else t0))
        if held:
            e0, e1 = t.cp_ent[j], t.cp_ent[j + 1]
            lane, end = t.e_q[e0:e1].astype(np.int64), t.e_end[e0:e1].astype(np.int64)
            lane, end = lane[t.e_cnt[e0:e1] > 0], end[t.e_cnt[e0:e1] > 0]
            ok = (chans[lane >> 8] > 0) & ((lane & 255) >= k0) & ((lane & 255) <= k1)
            end = np.where(end < 0, t.last_tick, end)[ok]
            hold.append((np.full(len(end), int(t.cp_tick[j]), np.int64), end, lane[ok]))
    total, done = sum(t.limit - start for _, t, _, start, _ in jobs), 0
    got, taken = [], 0
    buf = bytearray(PIECE)
    with open(mf.path, "rb") as f:
        watch = mf.watch()
        for n, t, j, start, tt0 in jobs:
            old, newer = np.zeros(QS, np.int64), np.zeros(QS, np.int64)
            e0, e1 = t.cp_ent[j], t.cp_ent[j + 1]
            old[t.e_q[e0:e1].astype(np.int64)] = t.e_cnt[e0:e1]  # hidden notes too: gather pairs every note
            head, tail = np.full(QS, -1, np.int64), np.full(QS, -1, np.int64)
            size = 1 << 12
            o = [np.zeros(size, np.int64) for _ in range(8)]  # s, e, lane, vel, on, off, next, was
            o[7] = np.zeros(size, np.uint8)
            st = np.zeros(midi_scan.GA_SIZE, np.int64)
            st[midi_scan.GA_TICK], st[midi_scan.GA_RUN] = t.cp_tick[j], t.cp_run[j]
            skip = NO_SKIP if every else lm.skip_of(n)  # every: hidden notes too (shown_grid)
            limit = t.limit - start
            reader = None
            if t.data is None:
                reader = mf.pieces_of(f, mf.tracks[n].start + start, limit, buf, watch)
                filled, final = next(reader)
            else:
                filled, final = limit, True
            at = 0  # bytes read so far, before the piece
            while True:
                if cancel and cancel():
                    raise Cancelled()
                if reader is None:
                    view = t.data[start + at:t.limit]
                else:
                    view = np.frombuffer(buf, np.uint8, filled) if loops else memoryview(buf)[:filled]
                used = run(view, 0, len(view), start + at, skip, tt0, t1, k0, k1, chans, st, old, newer, head, tail,
                           o[6], o[0], o[1], o[2], o[3], o[4], o[5], o[7])
                del view
                at += used
                done += used
                if progress:
                    progress(done, total)
                if st[midi_scan.GA_DONE]:
                    break
                full = st[midi_scan.GA_N] >= len(o[0])
                if full:  # full: grow the arrays and go on from here
                    if st[midi_scan.GA_N] > EXTRACT_MOST or most is not None and taken + st[midi_scan.GA_N] > most:
                        break
                    o = [np.concatenate([a, np.zeros(len(a), a.dtype)]) for a in o]
                    if reader is None:
                        continue
                elif reader is None or (final and used >= filled):
                    break
                try:
                    filled, final = reader.send(used)
                except StopIteration:
                    break
            if reader is not None:
                reader.close()
            m = int(st[midi_scan.GA_N])
            s, e, lane, vel, on, off, was = (a[:m] for a in (o[0], o[1], o[2], o[3], o[4], o[5], o[7]))
            e = np.where(e < 0, max(int(st[midi_scan.GA_TICK]), t.last_tick), e)  # never let go: its track's end
            keep = was == 0
            got.append((np.full(int(keep.sum()), n, np.int64), s[keep], e[keep], lane[keep], vel[keep], on[keep],
                        off[keep]))
            taken += int(keep.sum())
            if most is not None and taken > most:
                break
    mf.same()
    keys = ("trk", "s", "e", "lane", "vel", "on", "off")
    out = {k: np.zeros(0, np.int64) for k in keys}
    if got:
        cols = [np.concatenate([g[i] for g in got]) for i in range(7)]
        o = np.argsort(cols[1], kind="stable")
        out = {k: c[o] for k, c in zip(keys, cols)}
    if held:
        for i, k in enumerate(("held_s", "held_e", "held_lane")):
            out[k] = np.concatenate([h[i] for h in hold]) if hold else np.zeros(0, np.int64)
    return out


EDO_MOST = 4_000_000  # notes a loaded MIDI may have to play in 31-EDO (all read into memory)


def edo_notes(lm):
    """Every note of lm for 31-EDO, as arrays (track, start, end, key, channel, velocity): removed tracks and hidden
    notes left out. Kept on lm per hidden set. Forced to 31-EDO (user 2026-11-10); instruments and controllers too since
    2026-11-13 (edo_events)."""
    key = (lm.hide_ver, lm.gone)
    got = getattr(lm, "_edo_notes", None)
    if got is not None and got[0] == key:
        return got[1]
    tracks = [n for n in range(len(lm.tracks)) if n not in lm.gone]
    g = gather_box(lm, {"t0": 0, "t1": lm.last_tick + 1, "k0": 0, "k1": 255, "tracks": tracks})
    lane = g["lane"]
    # small types: ~23 bytes a note, not 48
    out = (g["trk"].astype(np.int32), g["s"].astype(np.int64), g["e"].astype(np.int64), (lane & 255).astype(np.uint8),
           (lane >> 8).astype(np.uint8), g["vel"].astype(np.uint8))
    del g, lane
    lm._edo_notes = (key, out)
    return out


def edo_forget(lm):
    """Let go of lm's 31-EDO copies (~0.4 GB at 4 M notes)."""
    for name in ("_edo_notes", "_edo_rows", "_edo_events"):
        if getattr(lm, name, None) is not None:
            setattr(lm, name, None)


def edo_left_out(lm):
    """What 31-EDO playback leaves out of lm's tracks (bends, instrument and controller changes), from the load's
    counts."""
    from files import midi_scan as S
    got = getattr(lm, "_edo_left", None)
    if got is not None and got[0] == lm.gone:
        return got[1]
    c = np.zeros(S.C_CHANNELS, np.int64)
    for n, t in enumerate(lm.mf.tracks):
        if n not in lm.gone and t.counts is not None:
            got = np.asarray(t.counts, np.int64)[:len(c)]
            c[:len(got)] += got
    out = (int(c[S.C_BEND]), int(c[S.C_PROG]), int(c[S.C_CC] + c[S.C_PRESS] + c[S.C_POLY]))
    lm._edo_left = (lm.gone, out)
    return out


def edo_rows(lm, muted, ppq, saved=None):
    """lm's notes as player rows (start, end, key row, velocity, slot, owner -1) in ppq's ticks, muted tracks / channels
    left out. slot = OWN0 + file channel. saved = app.loaded_map: ticks are shown ones."""
    from notes.loaded_shown import map_key, shown
    chain = loaded_map.links(saved)
    key = (lm.hide_ver, lm.gone, tuple(muted), ppq, map_key(saved))
    got = getattr(lm, "_edo_rows", None)
    if got is not None and got[0] == key:
        return got[1]
    trk, s, e, k, ch, vel = edo_notes(lm)
    if len(muted):
        from files.play_loaded import mute_masks
        mask = mute_masks(muted, len(lm.tracks)).astype(np.int64)
        keep = ((mask[trk] >> ch) & 1) == 0
        trk, s, e, k, ch, vel = (a[keep] for a in (trk, s, e, k, ch, vel))
    if chain:  # file ticks through the map: as shown and exported
        s, e = shown(chain, s), shown(chain, e)
    if ppq != lm.ppq:
        s, e = s * ppq // lm.ppq, e * ppq // lm.ppq
    from notes.engine import OWN0
    rows = np.column_stack([s, e, k, vel, OWN0 + ch.astype(np.int64), np.full(len(s), -1, np.int64)]).astype(np.int64)
    lm._edo_rows = (key, rows)
    return rows


EDO_EVENTS_MOST = 2_000_000  # controller events a loaded MIDI may have for 31-EDO playback
_RPN_TUNE = ((0, 1), (0, 2))  # RPN fine / coarse tune: left out in 31-EDO (our tuning wins, user 2026-11-13)


def edo_events(lm, muted, ppq, saved=None):
    """lm's instrument, controller, bend and pressure changes for 31-EDO, as {OWN0 + channel: [(tick, kind, data 1, data
    2)]}; None when too many. Kept on lm like edo_rows. Fine / coarse tune RPN data left out (our tuning wins, user
    2026-11-13)."""
    from notes.loaded_shown import map_key, shown
    chain = loaded_map.links(saved)  # saved = app.loaded_map: ticks are shown ones
    key = (lm.gone, tuple(muted), ppq, map_key(saved))
    got = getattr(lm, "_edo_events", None)
    if got is not None and got[0] == key:
        return got[1]
    ticks, codes, trks = [], [], []
    for n, t in enumerate(lm.tracks):
        if n in lm.gone:
            continue
        if getattr(t, "cc_over", False):
            lm._edo_events = (key, None)
            return None
        c_tick = getattr(t, "c_tick", None)
        if c_tick is not None and len(c_tick):
            ticks.append(np.asarray(c_tick, np.int64))
            codes.append(np.asarray(t.c_code, np.int64)[:len(c_tick)])
            trks.append(np.full(len(c_tick), n, np.int64))
    total = sum(len(a) for a in ticks)
    if total > EDO_EVENTS_MOST:
        lm._edo_events = (key, None)
        return None
    from notes.engine import OWN0
    out = {}
    if total:
        tick, code, trk = (np.concatenate(a) for a in (ticks, codes, trks))
        o = np.argsort(tick, kind="stable")
        tick, code, trk = tick[o], code[o], trk[o]
        ch = code & 15
        if len(muted):
            from files.play_loaded import mute_masks
            mask = mute_masks(muted, len(lm.tracks)).astype(np.int64)
            keep = ((mask[trk] >> ch) & 1) == 0
            tick, code, ch = tick[keep], code[keep], ch[keep]
        kind, one, two = code & 0xF0, code >> 8 & 0x7F, code >> 16 & 0x7F
        keep = np.ones(len(code), bool)
        # drop fine / coarse tune data; an NRPN (99 / 98) clears the RPN pick
        rpn = (kind == 0xB0) & np.isin(one, (101, 100, 99, 98, 6, 38))
        if rpn.any():
            sel = {}
            for i in np.flatnonzero(rpn).tolist():
                c, n_, v = int(ch[i]), int(one[i]), int(two[i])
                if n_ in (101, 100):
                    sel[c, n_] = v
                elif n_ in (99, 98):
                    sel[c, 101] = sel[c, 100] = None
                elif (sel.get((c, 101)), sel.get((c, 100))) in _RPN_TUNE:
                    keep[i] = False
        if chain:  # file ticks through the map: as shown and exported
            tick = shown(chain, tick)
        if ppq != lm.ppq:
            tick = tick * ppq // lm.ppq
        for c in np.unique(ch[keep]).tolist():
            m = keep & (ch == c)
            out[OWN0 + c] = list(zip(tick[m].tolist(), kind[m].tolist(), one[m].tolist(), two[m].tolist()))
    lm._edo_events = (key, out)
    return out


def scrub_ccs(lm, muted, saved=None):
    """lm's controllers, instruments, bends and pressure for right-drag listening (user 2026-12-19) as a
    playback.CcState in shown ticks. Unmuted tracks, channels as Track Properties set them. cc_over tracks left out.
    Kept on lm."""
    from files.playback import CcState
    from notes.loaded_shown import map_key, shown
    moved = lm.rechannel
    key = (lm.gone, tuple(muted), map_key(saved), None if moved is None else tuple(moved))
    got = getattr(lm, "_scrub_ccs", None)
    if got is not None and got[0] == key:
        return got[1]
    ticks, codes, trks = [], [], []
    for n, t in enumerate(lm.tracks):
        c_tick = getattr(t, "c_tick", None)
        if n in lm.gone or c_tick is None or not len(c_tick):
            continue
        ticks.append(np.asarray(c_tick, np.int64))
        codes.append(np.asarray(t.c_code, np.int64)[:len(c_tick)])
        trks.append(np.full(len(c_tick), n, np.int64))
    tick = code = np.zeros(0, np.int64)
    if ticks:
        tick, code, trk = (np.concatenate(a) for a in (ticks, codes, trks))
        o = np.argsort(tick, kind="stable")
        tick, code, trk = tick[o], code[o], trk[o]
        if len(muted):
            from files.play_loaded import mute_masks
            mask = mute_masks(muted, len(lm.tracks)).astype(np.int64)
            keep = ((mask[trk] >> (code & 15)) & 1) == 0
            tick, code, trk = tick[keep], code[keep], trk[keep]
        if moved is not None and len(moved):
            mv = np.full(len(lm.tracks), -1, np.int64)
            mv[:min(len(moved), len(mv))] = np.asarray(moved, np.int64)[:len(mv)]
            to = mv[trk]
            code = np.where(to >= 0, code & ~15 | to, code)
        chain = loaded_map.links(saved)
        if chain:
            tick = shown(chain, tick)
    state = CcState(tick, code)
    lm._scrub_ccs = (key, state)
    return state


def set_boxes(lm, boxes, found=None, chain=None):
    """Hide the notes these Extract boxes took; new boxes are gathered (found: boxes already read). True when
    changed."""
    keys = [box_key(b) for b in boxes]
    if tuple(keys) == lm.boxes:
        return False
    taken = {}
    lm._taken.update(found or {})  # read boxes kept: undo / redo need no re-read
    for b, k in zip(boxes, keys):
        if k in taken:
            continue
        got = lm._taken.pop(k, None)
        if got is None:
            got = gather_box(lm, b, chain=chain)
        taken[k] = lm._taken[k] = got  # newest used last: drops go longest-unused first
    spare = sum(_bytes(g) for k, g in lm._taken.items() if k not in taken)
    for k in [k for k in lm._taken if k not in taken]:
        if spare <= TAKEN_SPARE:
            break
        spare -= _bytes(lm._taken.pop(k))
    lm.boxes = tuple(keys)
    parts = list(taken.values())
    cols = [np.concatenate([np.zeros(0, np.int64)] + [p[c] for p in parts]) for c in
            ("trk", "s", "e", "lane", "vel", "on", "off")]
    if len(parts) > 1:  # boxes may overlap: each note once
        _, first = np.unique(np.column_stack([cols[0], cols[5]]), axis=0, return_index=True)
        if len(first) < len(cols[0]):
            first.sort()
            cols = [c[first] for c in cols]
    lm._set_hidden(*cols)
    _hide_overview(lm, cols[0], cols[1], cols[2], cols[3])
    lm.hide_ver += 1
    return True


def unhide_all(lm):
    """Nothing hidden; boxes get read again later (see loaded_shown.bind)."""
    empty = [np.zeros(0, np.int64) for _ in range(7)]
    lm._set_hidden(*empty)
    _hide_overview(lm, *empty[:4])
    lm.hide_ver += 1


def _bytes(got):
    return sum(a.nbytes for a in got.values())


def edge_levels(etop, levels):
    """Edge levels (2 = top track, 1 = under it, 0 = none) for each overview level, from etop (user 2026-10-25: far
    zoomed out, dense notes must not run as one). Big grids: key rows on several cores."""
    out = [np.empty(t.shape, np.uint8) for c, t in levels]
    _by_rows(levels[0][1], lambda a, b: _edge_rows(etop[a:b], [t[a:b] for c, t in levels], [o[a:b] for o in out]),
             True)
    return out


def _edge_rows(etop, tops, outs):
    for n, (top, out) in enumerate(zip(tops, outs)):
        if n:
            if etop.shape[1] % 2:
                etop = np.concatenate([etop, np.full((etop.shape[0], 1), -1, etop.dtype)], axis=1)
            etop = etop.reshape(etop.shape[0], -1, 2).max(axis=2)
        out[:] = np.where(etop < 0, 0, np.where(etop >= top, 2, 1))


LEVELS_APART = 1 << 21  # overview cells from which the levels are made on several cores


def _by_rows(grid, work, numpy_ok):
    """Runs work(a, b) on key rows a..b, in one go or on several threads (big grids). numpy_ok: work frees the GIL
    without the own loops."""
    from files.midi_read import SCAN_WORKERS
    nk = grid.shape[0]
    n = min(SCAN_WORKERS, nk) if grid.size >= LEVELS_APART and (numpy_ok or speed.loops()) else 1
    if n <= 1:
        work(0, nk)
        return
    cuts = [nk * j // n for j in range(n + 1)]
    errors = []

    def one(a, b):
        try:
            work(a, b)
        except BaseException as e:
            errors.append(e)
    threads = [threading.Thread(target=one, args=(a, b), daemon=True, name="overview")
               for a, b in zip(cuts[:-1], cuts[1:])]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    if errors:
        raise errors[0]


def halved_levels(cnt, top):
    """Overview levels from level 0 (cnt, top): each next level merges two buckets (most sounding, highest track). Big
    overviews: key rows on several cores."""
    loops = speed.loops()
    halve = loops.midi_halve if loops else midi_index.halve
    levels = [(cnt, top)]
    while levels[-1][0].shape[1] > 1:
        n2 = (levels[-1][0].shape[1] + 1) // 2
        levels.append((np.zeros((cnt.shape[0], n2), np.int32), np.zeros((cnt.shape[0], n2), np.int32)))

    def rows(a, b):
        for (c, t), (c2, t2) in zip(levels[:-1], levels[1:]):
            halve(c[a:b], t[a:b], c2[a:b], t2[a:b])
    _by_rows(cnt, rows, False)
    return levels


def _hide_overview(lm, trk, s, e, lane):
    """Overview without the hidden notes: counts taken down, levels made again."""
    if lm._level0 is None:
        if not len(trk):
            return
        lm._level0 = tuple(a.copy() for a in lm.levels[0])
    lm.levels = hidden_levels(lm._level0, lm.G, s, e, lane)


def hidden_levels(level0, G, s, e, lane):
    """Overview levels from level0 (every note) without notes s, e, lane. Ticks as the grid's own."""
    cnt, top = (a.copy() for a in level0)
    ng = cnt.shape[1]
    g0 = s // G
    ok = g0 < GRID_MOST - 1
    if ok.any():
        k = (lane & 255)[ok]
        ee = np.maximum(e, s + 1)[ok]
        a, z = g0[ok], np.minimum((ee - 1) // G + 1, GRID_MOST - 1)
        d = np.zeros((cnt.shape[0], ng + 1), np.int64)
        np.add.at(d, (k, np.minimum(a, ng)), 1)
        np.add.at(d, (k, np.minimum(z, ng)), -1)
        cnt = np.maximum(cnt - np.cumsum(d, axis=1)[:, :ng], 0).astype(cnt.dtype)
        top = np.where(cnt > 0, top, -1).astype(top.dtype)
    return halved_levels(cnt, top)


SHOWN_BYTES = 16 << 20  # bytes read per window in shown_grid (keeps the arrays small)


def shown_grid(lm, chain, cancel=None):
    """Level 0 (cnt, top, etop) again with ticks moved by chain (user 2026-11-14). Same bucket rule as midi_index.grid
    (loading pass): change both. cnt = notes sounding per bucket, top = highest track sounding, etop = highest track
    with an edge. Hidden notes count too. cancel() True = Cancelled."""
    G, nk = lm.G, lm.keys
    G_MOST = GRID_MOST - 1
    ng = max(1, int(loaded_map.map_ticks(chain, int(lm.end))) // G + 1)  # grown below if an end lands later
    ng = min(ng, GRID_MOST)
    cnt = np.zeros((nk, ng), np.int32)
    top = np.full((nk, ng), -1, np.int32)
    etop = np.full((nk, ng), -1, np.int32)
    most, max_ee = 2147483647, 0
    for n, t in enumerate(lm.tracks):
        if not t.notes or not len(t.cp_off) or not lm.mf.tracks[n].whole:
            continue
        cuts = [0]  # windows of SHOWN_BYTES; a window's notes are the note-ons in its ticks
        for j in range(1, len(t.cp_off)):
            if int(t.cp_off[j]) - int(t.cp_off[cuts[-1]]) >= SHOWN_BYTES:
                cuts.append(j)
        bounds = [int(t.cp_tick[j]) for j in cuts] + [1 << 62]
        bounds[0] = 0
        d = e_mark = None
        for w0, w1 in zip(bounds[:-1], bounds[1:]):
            if w1 <= w0:
                continue
            if cancel and cancel():
                raise Cancelled()
            got = gather_box(lm, {"t0": w0, "t1": w1, "k0": 0, "k1": nk - 1, "tracks": [n]}, cancel=cancel,
                             every=True)
            if not len(got["s"]):
                continue
            s = loaded_map.map_ticks(chain, got["s"])
            e = loaded_map.map_ticks(chain, got["e"])
            ee = np.maximum(e, s + 1)
            max_ee = max(max_ee, int(ee.max()))
            g0 = s // G
            keep = g0 < G_MOST
            if not keep.any():
                continue
            k = (got["lane"] & 255)[keep]
            g0, g1 = g0[keep], np.minimum((ee[keep] - 1) // G + 1, G_MOST)
            need = int(g1.max())  # d needs a column past the grid for the ends
            if need > ng:  # an end moved past the guess: grow the grid
                more = need - ng
                cnt = np.concatenate([cnt, np.zeros((nk, more), np.int32)], axis=1)
                top = np.concatenate([top, np.full((nk, more), -1, np.int32)], axis=1)
                etop = np.concatenate([etop, np.full((nk, more), -1, np.int32)], axis=1)
                ng = need
            if d is None or d.shape[1] < ng + 1:
                d0, m0 = d, e_mark
                d = np.zeros((nk, ng + 1), np.int64)
                e_mark = np.zeros((nk, ng), bool)
                if d0 is not None:
                    d[:, :d0.shape[1]] = d0
                    e_mark[:, :m0.shape[1]] = m0
            np.add.at(d, (k, g0), 1)
            np.add.at(d, (k, g1), -1)
            e_mark[k, g0] = True
            e_mark[k, g1 - 1] = True
        if d is None:
            continue
        c = np.cumsum(d[:, :ng], axis=1)
        on = c > 0
        cnt[on] = np.minimum(cnt[on].astype(np.int64) + c[on], most).astype(np.int32)
        top[on] = n
        etop[e_mark[:, :ng]] = n
    w = min(max(1, max_ee // G + 1), GRID_MOST) if max_ee else ng  # width: the last end's bucket, as the loading pass
    if w > ng:
        more = w - ng
        cnt = np.concatenate([cnt, np.zeros((nk, more), np.int32)], axis=1)
        top = np.concatenate([top, np.full((nk, more), -1, np.int32)], axis=1)
        etop = np.concatenate([etop, np.full((nk, more), -1, np.int32)], axis=1)
    return cnt[:, :w], top[:, :w], etop[:, :w]


def levels_of(cnt, top, etop):
    """level-0 counts -> (levels, edges) of the overview"""
    levels = halved_levels(cnt, top)
    return levels, edge_levels(etop, levels)


def file_hash(mf):
    """scanned file -> short code; a project knows the file by it, wherever moved"""
    return HASH_KIND + _joined([t.hash for t in mf.tracks], mf.raw_hash)


def old_file_hash(mf):
    """file_hash as saved before 2026-11-25 (blake2b), or None"""
    if mf.old_raw_hash is None or any(t.old_hash is None for t in mf.tracks):
        return None
    return _joined([t.old_hash for t in mf.tracks], mf.old_raw_hash)


def is_old_hash(h):
    """True for a project link hash in the pre-2026-11-25 format"""
    return bool(h) and not h.startswith(HASH_KIND)


def _joined(hashes, rest):
    h = hashlib.blake2b(digest_size=16)
    for x in hashes:
        h.update(x.encode())
    h.update(str(rest).encode())
    return h.hexdigest()


def clean_link(link):
    """A project file's "loaded" block, cleaned; None when unusable"""
    if not isinstance(link, dict) or not isinstance(link.get("path"), str) or not link["path"]:
        return None
    out = {"path": link["path"], "hash": link.get("hash") if isinstance(link.get("hash"), str) else "",
           "mode": "memory" if link.get("mode") == "memory" else "file",
           "pairing": link.get("pairing") if isinstance(link.get("pairing"), str) else PAIRING}
    for k in ("size", "mtime", "ppq"):
        out[k] = link[k] if type(link.get(k)) is int else 0
    if isinstance(link.get("rel"), str) and link["rel"]:
        out["rel"] = link["rel"]
    return out


def located(link, folder):
    """Where a project's MIDI is now: its own path, else beside the project (same name, or relative to its folder); None
    = not found"""
    tries = [link["path"]]
    if folder:
        if link.get("rel"):
            tries.append(os.path.normpath(os.path.join(folder, link["rel"])))
        tries.append(os.path.join(folder, os.path.basename(link["path"])))
    return next((p for p in tries if os.path.isfile(p)), None)


def memory_need(mf):
    """Bytes "Keep in memory" needs: all tracks' bytes"""
    return sum(t.size for t in mf.tracks)


def can_keep(mf, free):
    """Whether "Keep in memory" is offered; free = bytes free now, None = unknown"""
    return free is not None and memory_need(mf) + SPARE <= free


class _Thread:
    """One reading thread's reused arrays"""

    def __init__(self, nk, ng):
        self.q_hd = np.full(QS, -1, np.int64)
        self.q_tl = np.full(QS, -1, np.int64)
        self.q_rl = np.zeros(QS, np.int64)
        self.q_pos = np.full(QS, -1, np.int64)
        self.q_vel = np.zeros(QS, np.int64)
        self.opened = np.zeros(QS, np.int64)
        self.pt = np.zeros(1 << 14, np.int64)
        self.pn = np.zeros(1 << 14, np.int64)
        self.pw = np.zeros(1 << 14, np.int64)
        self.cov = np.zeros((nk, ng), np.int32)
        self.edg = np.zeros((nk, ng), np.uint8)
        self.chn = np.zeros(16, np.int64)
        self.ccn = np.zeros(16 * CC_KINDS, np.int64)

    def clear(self):
        self.q_hd.fill(-1)
        self.q_tl.fill(-1)
        self.q_rl.fill(0)
        self.q_pos.fill(-1)
        self.chn.fill(0)
        self.ccn.fill(0)


class Loader:
    """Reads a MIDI file once into a LoadedMidi; run() on a thread, .cancelled stops it"""

    def __init__(self, mf, keep):
        self.mf, self.keep = mf, keep
        self.G = max(1, (mf.ppq or 960) // 16)
        self.stage = "wait"  # wait: waiting for the speed-ups
        self.done = 0
        self.total = sum(t.size for t in mf.tracks)
        self._base = 0  # bytes read before this pass (see _wider)
        self.notes_found = 0
        self.tracks_done = 0
        self.cancelled = False
        self.result = None
        self.error = None
        self._lock = threading.Lock()
        self._local = threading.local()
        self._infos = [None] * len(mf.tracks)
        nk = 128
        self.cnt = np.zeros((nk, 1024), np.int32)
        self.top = np.full((nk, 1024), -1, np.int32)
        self.etop = np.full((nk, 1024), -1, np.int32)
        self.started = time.perf_counter()
        self.cc_kept = 0  # CC events kept so far, all tracks; past CC_MOST none are kept
        self.cc_over = False

    def run(self):
        try:
            self.result = self._run()
        except BaseException as e:  # Cancelled = nothing changes
            self.error = e
        self.stage = "done"

    def _run(self):
        while speed.loops() is None and not speed.without_loops():
            if self.cancelled:
                raise Cancelled()
            time.sleep(0.05)
        if speed.loops() is None and self.total > PLAIN_MOST:
            raise MidiError("load.needs_speed")
        self.started = time.perf_counter()  # the reading's time only, not the wait above
        self.stage = "read"
        if not self.keep and not self.mf.old:  # an index saved by an earlier load: no file read; mf.old (older project
            # hashes) needs one
            from files.midi_saved import load_index
            lm = load_index(self.mf)
            if lm is not None:
                lm.seconds, lm.from_index = time.perf_counter() - self.started, True
                self.done, self.tracks_done, self.notes_found = self.total, len(lm.tracks), lm.notes
                return lm
        loops = speed.loops()
        self._index = loops.midi_index if loops else midi_index.index
        self._close = loops.midi_close if loops else midi_index.close
        self._grid = loops.midi_grid if loops else midi_index.grid
        cols = min(GRID_MOST, max(SMALL_COLS, self.total // BYTES_PER_COL))
        if cols < GRID_MOST:  # small file: read its length first, so the buckets fit cols
            self.mf.scan(cancel=lambda: self.cancelled)
            far = max((t.last_tick for t in self.mf.tracks), default=0)
            if far // self.G >= cols - 2:
                self.G = self._fit(far, cols)
        self.mf.scan(progress=self._progress, cancel=lambda: self.cancelled, each=self._each)
        far = max((t.last_tick for t in self.mf.tracks), default=0)
        if far // self.G >= GRID_MOST - 2 and not self.cancelled:  # song past the overview's reach (16,384 beats): read
            # again with wider buckets
            self._wider(far)
            self.mf.scan(progress=self._progress, cancel=lambda: self.cancelled, each=self._each)
        self.stage = "overview"
        if self.cancelled:
            raise Cancelled()
        levels, edges = self._levels(loops)
        if self.cc_over:  # CC limit passed: no track keeps its CCs
            for i in self._infos:
                i.c_tick, i.c_code, i.cc_over = np.zeros(0, np.int64), np.zeros(0, np.int32), True
        return LoadedMidi(self.mf, "memory" if self.keep else "file", self.G, self._infos, levels,
                          time.perf_counter() - self.started, edges)

    def _wider(self, far):
        """Wider buckets reaching ticks up to far; the first read's data is dropped"""
        self.G = self._fit(far, GRID_MOST)
        self._base, self.total = self.total, 2 * self.total  # the progress bar only goes on, never back
        self._infos = [None] * len(self.mf.tracks)
        self.cnt = np.zeros((128, 1024), np.int32)
        self.top = np.full((128, 1024), -1, np.int32)
        self.etop = np.full((128, 1024), -1, np.int32)
        self._local = threading.local()
        self.notes_found = self.tracks_done = self.cc_kept = 0
        self.cc_over = False

    def _fit(self, far, cols):
        """Bucket size in ticks (a multiple of G) fitting ticks up to far in cols buckets"""
        step = -(-(far + 1) // (cols - 4))
        return self.G * -(-step // self.G)

    def _progress(self, done, total):
        self.done = self._base + done

    def _each(self, t):
        th = getattr(self._local, "th", None)
        if th is None:
            th = self._local.th = _Thread(self.cnt.shape[0], 1024)
        return _TrackPass(self, t, th)

    def _levels(self, loops):
        with self._lock:
            ng = max(1, max((i.end for i in self._infos if i and i.notes), default=0) // self.G + 1)
            cnt, top, etop = self.cnt[:, :ng].copy(), self.top[:, :ng].copy(), self.etop[:, :ng].copy()
        self.cnt = self.top = self.etop = None
        return levels_of(cnt, top, etop)

    def grow_grid(self, nk, ng):
        """Grow the overview to at least nk x ng (caller holds the lock)"""
        k0, g0 = self.cnt.shape
        if nk <= k0 and ng <= g0:
            return
        nk, ng = max(nk, k0), max(ng, g0 * 2)
        cnt = np.zeros((nk, ng), np.int32)
        top = np.full((nk, ng), -1, np.int32)
        etop = np.full((nk, ng), -1, np.int32)
        cnt[:k0, :g0] = self.cnt
        top[:k0, :g0] = self.top
        etop[:k0, :g0] = self.etop
        self.cnt, self.top, self.etop = cnt, top, etop


class _TrackPass:
    """One track's pass: pieces in, a TrackInfo out"""

    def __init__(self, loader, t, th):
        self.L, self.t, self.th = loader, t, th
        th.clear()
        self.ix = midi_index.new_state()
        self.cp_off = np.zeros(16, np.int64)
        self.cp_tick = np.zeros(16, np.int64)
        self.cp_run = np.zeros(16, np.int64)
        self.cp_ent = np.zeros(17, np.int64)
        self.e_q = np.zeros(256, np.int64)
        self.e_cnt = np.zeros(256, np.int64)
        self.e_end = np.zeros(256, np.int64)
        self.e_vel = np.zeros(256, np.int64)
        self.e_nx = np.zeros(256, np.int64)
        self.m_tick = np.zeros(8, np.int64)
        self.m_type = np.zeros(8, np.int64)
        self.m_len = np.zeros(8, np.int64)
        self.m_data = np.zeros((8, META_KEEP), np.uint8)
        self.c_tick = np.zeros(16, np.int64)
        self.c_code = np.zeros(16, np.int32)
        self.data = np.empty(t.size, np.uint8) if loader.keep else None
        self.limit = 0

    def piece(self, view, used, at):
        if self.L.cancelled:
            raise Cancelled()
        if self.data is not None:
            self.data[at:at + used] = np.frombuffer(view, np.uint8, used) if isinstance(view, memoryview) else view[:used]
        th, ix = self.th, self.ix
        before = ix[X_NOTES]
        p = 0
        while not ix[X_STOP]:
            status, p = self.L._index(view, p, used, at, self.L.G, ix, th.q_hd, th.q_tl, th.q_rl, th.q_pos, th.q_vel, th.opened,
                                      th.pt, th.pn, th.pw, self.cp_off, self.cp_tick, self.cp_run, self.cp_ent,
                                      self.e_q, self.e_cnt, self.e_end, self.e_vel, self.e_nx, th.cov, th.edg, th.chn,
                                      self.m_tick, self.m_type, self.m_len, self.m_data, self.c_tick, self.c_code,
                                      th.ccn)
            if status == GO:
                break
            self.grow(status)
        self.limit = at + (p if ix[X_STOP] else used)
        with self.L._lock:
            self.L.notes_found += int(ix[X_NOTES] - before)

    def grow(self, status):
        th = self.th
        if status == MORE_POOL:
            n = len(th.pt) * 2
            th.pt, th.pn, th.pw = (np.concatenate([a, np.zeros(n - len(a), np.int64)]) for a in (th.pt, th.pn, th.pw))
        elif status == MORE_CP:
            n = len(self.cp_off) * 2
            self.cp_off, self.cp_tick, self.cp_run = (np.concatenate([a, np.zeros(n - len(a), np.int64)])
                                                      for a in (self.cp_off, self.cp_tick, self.cp_run))
            self.cp_ent = np.concatenate([self.cp_ent, np.zeros(n + 1 - len(self.cp_ent), np.int64)])
        elif status == MORE_ENT:
            n = max(len(self.e_q) * 2, int(self.ix[X_NENT]) + QS)
            self.e_q, self.e_cnt, self.e_end, self.e_vel, self.e_nx = (
                np.concatenate([a, np.zeros(n - len(a), np.int64)])
                for a in (self.e_q, self.e_cnt, self.e_end, self.e_vel, self.e_nx))
        elif status == MORE_META:
            n = len(self.m_tick) * 2
            self.m_tick, self.m_type, self.m_len = (np.concatenate([a, np.zeros(n - len(a), np.int64)])
                                                    for a in (self.m_tick, self.m_type, self.m_len))
            self.m_data = np.concatenate([self.m_data, np.zeros((n - len(self.m_data), META_KEEP), np.uint8)])
        elif status == MORE_CC:
            n = min(len(self.c_tick) * 2, midi_index.CC_MOST)
            self.c_tick = np.concatenate([self.c_tick, np.zeros(n - len(self.c_tick), np.int64)])
            self.c_code = np.concatenate([self.c_code, np.zeros(n - len(self.c_code), np.int32)])
        elif status in (MORE_GRID, MORE_KEYS):
            self.cover(256 if status == MORE_KEYS else th.cov.shape[0], min(th.cov.shape[1] * 2, GRID_MOST))

    def cover(self, nk, ng):
        """Grow this thread's grid to nk x ng, keeping its counts"""
        th = self.th
        k0, g0 = th.cov.shape
        if nk <= k0 and ng <= g0:
            return
        cov = np.zeros((max(nk, k0), max(ng, g0)), np.int32)
        cov[:k0, :g0] = th.cov
        edg = np.zeros(cov.shape, np.uint8)
        edg[:k0, :g0] = th.edg
        th.cov, th.edg = cov, edg

    def done(self):
        L, t, th, ix = self.L, self.t, self.th, self.ix
        self.cover(th.cov.shape[0], min(int(ix[X_TICK]) // L.G + 3, GRID_MOST))
        L._close(ix, L.G, th.q_hd, th.q_rl, th.opened, th.pt, th.pn, th.pw, self.e_end, self.e_nx, th.cov, th.edg)
        i = TrackInfo()
        i.number = t.number
        for name, at in (("notes", X_NOTES), ("zero", X_ZERO), ("hang", X_HANG), ("orphan", X_ORPHAN),
                         ("long", X_LONG)):
            setattr(i, name, int(ix[at]))
        i.first, i.end = (int(ix[X_FIRST]), int(ix[X_END])) if i.notes else (0, 0)
        i.klo, i.khi = (int(ix[X_KLO]), int(ix[X_KHI])) if i.notes else (0, -1)
        i.last_tick = int(ix[X_TICK])
        i.chn = th.chn.copy()
        i.channel = int(np.argmax(i.chn)) if i.notes else None
        ncp, nent, nmeta = int(ix[X_NCP]), int(ix[X_NENT]), int(ix[X_NMETA])
        i.cp_off, i.cp_tick, i.cp_run = self.cp_off[:ncp].copy(), self.cp_tick[:ncp].copy(), self.cp_run[:ncp].copy()
        i.cp_ent = self.cp_ent[:ncp + 1].copy()
        if not ncp:
            i.cp_ent[:] = 0
        i.e_q = self.e_q[:nent].astype(np.int16)
        i.e_cnt = self.e_cnt[:nent].copy()
        i.e_end = self.e_end[:nent].copy()
        i.e_vel = self.e_vel[:nent].astype(np.uint8)
        i.m_tick, i.m_type, i.m_len = self.m_tick[:nmeta].copy(), self.m_type[:nmeta].copy(), self.m_len[:nmeta].copy()
        i.m_data = self.m_data[:nmeta].copy()
        ncc = int(ix[X_NCC])
        kinds = np.flatnonzero(th.ccn)
        i.c_kinds = np.stack([kinds, th.ccn[kinds]], 1).astype(np.int64)
        with L._lock:
            L.cc_kept += ncc
            L.cc_over = L.cc_over or bool(ix[X_CCOVER]) or L.cc_kept > CC_MOST
            i.cc_over = L.cc_over
        i.c_tick = np.zeros(0, np.int64) if i.cc_over else self.c_tick[:ncc].copy()
        i.c_code = np.zeros(0, np.int32) if i.cc_over else self.c_code[:ncc].copy()
        self.c_tick = self.c_code = None
        names = i.metas(NAME)
        i.name = names[0][1].decode("latin-1").strip("\0 ") if names else ""
        i.data = self.data
        i.limit = self.limit
        i.stopped = bool(ix[X_STOP])
        glo, ghi = int(ix[X_GLO]), int(ix[X_GHI])
        if i.notes and glo <= ghi:  # only with notes inside the overview
            pf = 1
            while (ghi - glo + 1 + pf - 1) // pf > PIC_COLS:
                pf *= 2
            cols = (ghi - glo + pf) // pf
            pic = np.zeros((i.khi - i.klo + 1, cols), np.uint8)
            with L._lock:
                L.grow_grid(th.cov.shape[0], ghi + 1)
                L._grid(th.cov, th.edg, glo, ghi, i.klo, i.khi, L.cnt, L.top, L.etop, t.number, pic, pf)
            i.pic, i.pic_klo, i.pic_glo, i.pic_pf, i.pic_cols = np.packbits(pic, axis=1), i.klo, glo, pf, cols
        else:
            i.pic, i.pic_klo, i.pic_glo, i.pic_pf, i.pic_cols = np.zeros((0, 0), np.uint8), 0, 0, 1, 0
        L._infos[t.number] = i
        with L._lock:
            L.tracks_done += 1


def load(path, keep=False, progress=None):
    """Load a MIDI file in one go: a LoadedMidi"""
    mf = MidiFile(path)
    loader = Loader(mf, keep)
    loader.run()
    if loader.error:
        raise loader.error
    return loader.result
