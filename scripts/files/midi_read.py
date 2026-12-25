"""Reading any MIDI file safely (Load MIDI): its layout, a check of every track and its fingerprint. Never holds the
file whole in memory nor keeps it open or mapped: tracks go through one reused buffer, piece by piece, so a 17 GB
file reads like a small one. The file's size + time are checked before every piece; a file changed meanwhile =
FileChanged (nothing read from it is trusted any more).

A MIDI file here = its pieces in order: "raw" bytes (the header, unknown chunks, anything between or after) kept
exactly as they are, and "track" chunks (MTrk). A RIFF MIDI (.rmi) is read through its "data" chunk."""

import hashlib
import os
import struct
import threading
import zlib

import numpy as np

from files import midi_scan, speed
from files.midi_scan import (AFTER_EOT, BAD, C_SIZE, CUT, NO_EOT, ST_AFTER, ST_EOT, ST_FLAGS, ST_GOOD, ST_SIZE,
                             ST_TICK)

PIECE = 16 << 20
BIGGEST_EVENT = 1 << 30  # a bigger event = the track can't be read
SCAN_WORKERS = max(1, min(8, (os.cpu_count() or 2) // 2))  # tracks read side by side: half the threads, 8 at most
JOB_BYTES = 4 << 20
JOB_TRACK = 4096  # extra bytes counted per track when grouping
M_RMID = "rmid"  # RIFF MIDI (.rmi) file
M_SMPTE = "smpte"  # time in frames, not ticks per beat
M_FORMAT = "format"  # format not 0 / 1 (2: separate songs)
M_COUNT = "count"
M_CUT = "cut"  # last chunk runs past the file's end
M_JUNK = "junk"  # bytes that aren't a chunk (kept as is)
M_LONG_HEAD = "long_head"
M_RESYNC = "resync"  # a track's length was wrong: next track found by its MTrk


class MidiError(Exception):
    """Not a MIDI file or unreadable: key = lang text key, info = its places."""

    def __init__(self, key, **info):
        super().__init__(key)
        self.key, self.info = key, info


class FileChanged(MidiError):
    def __init__(self):
        super().__init__("midi.changed")


class Cancelled(Exception):
    pass


class TrackHash:
    """CRC-32 + Adler-32 + length of the bytes fed in; hexdigest() gives a string starting with HASH_KIND. Finds
    accidental changes only, never tampering."""
    __slots__ = ("c", "a", "n")

    def __init__(self):
        self.c, self.a, self.n = 0, 1, 0

    def update(self, b):
        self.c = zlib.crc32(b, self.c)
        self.a = zlib.adler32(b, self.a)
        self.n += len(b)

    def hexdigest(self):
        return f"{HASH_KIND}{self.c:08x}{self.a:08x}{self.n:x}"


HASH_KIND = "z."  # (blake2b hashes before 2026-11-25 are plain hex, no ".")


class _BothHash:
    """TrackHash + the old blake2b, for projects saved before 2026-11-25."""
    __slots__ = ("new", "old")

    def __init__(self):
        self.new, self.old = TrackHash(), hashlib.blake2b(digest_size=16)

    def update(self, b):
        self.new.update(b)
        self.old.update(b)


class Track:
    """One MTrk chunk and what reading it found."""
    __slots__ = ("number", "head", "start", "size", "declared", "flags", "counts", "last_tick", "after", "hash",
                 "old_hash")

    def __init__(self, number, head, start, size, declared):
        self.number = number
        self.head = head
        self.start, self.size = start, size  # size: the events really there
        self.declared = declared  # the length the chunk says; more than size = the file ends inside it
        self.flags = 0
        self.counts = None  # midi_scan.C_* counts, set by scan()
        self.last_tick = 0
        self.after = 0  # bytes after End of Track
        self.hash = None
        self.old_hash = None  # blake2b, only when MidiFile.old

    @property
    def whole(self):
        """Read to its end with nothing missing; only such tracks are written event by event."""
        return not self.flags & (BAD | CUT) and self.size == self.declared


class MidiFile:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.marks = set()
        self.tracks = []
        self.resynced = []  # numbers of tracks with a wrong length (M_RESYNC)
        self.pieces = []  # file order: ("raw", start, size) or ("track", Track)
        self.scanned = False
        self.raw_hash = None  # hash of everything except track events; set by scan()
        self.old = False  # set before scan(): also keep the old blake2b hashes
        self.old_raw_hash = None
        try:
            stat = os.stat(self.path)
        except OSError as e:
            raise MidiError("midi.cant_open", why=e.strerror or str(e)) from None
        self.size, self.mtime = stat.st_size, stat.st_mtime_ns
        try:
            with open(self.path, "rb") as f:
                self._layout(f)
        except OSError as e:
            raise MidiError("midi.cant_open", why=e.strerror or str(e)) from None

    # ------------------------------------------------------------------ layout

    def _layout(self, f):
        first = f.read(12)
        base, top = 0, self.size
        if first[:4] == b"RIFF" and first[8:12] == b"RMID":
            base, top = self._rmid(f)
            self.marks.add(M_RMID)
        f.seek(base)
        head = f.read(14)
        if len(head) < 14 or head[:4] != b"MThd":
            raise MidiError("midi.not_midi")
        length = struct.unpack(">I", head[4:8])[0]
        if length < 6:
            raise MidiError("midi.not_midi")
        if length > 6:
            self.marks.add(M_LONG_HEAD)
        self.format, self.declared, division = struct.unpack(">HHH", head[8:14])
        if division & 0x8000:
            self.marks.add(M_SMPTE)
            self.ppq = None
        else:
            self.ppq = division
            if division == 0:
                raise MidiError("midi.not_midi")
        if self.format > 1:
            self.marks.add(M_FORMAT)
        pos = base + 8 + length
        raw_from = 0
        while pos + 8 <= top:
            f.seek(pos)
            h = f.read(8)
            if len(h) < 8:  # file got shorter while reading
                raise FileChanged()
            kind, size = h[:4], struct.unpack(">I", h[4:8])[0]
            if not all(65 <= c <= 90 or 97 <= c <= 122 or 48 <= c <= 57 or c == 32 for c in kind):
                if self._resync(f, top):  # wrong length before: go on from the next MTrk
                    t = self.tracks[-1]
                    raw_from, pos = t.start + t.size, t.start + t.size
                    continue
                self.marks.add(M_JUNK)  # no chunk: the rest is kept as is
                break
            if kind == b"MTrk":
                if pos > raw_from:
                    self.pieces.append(("raw", raw_from, pos - raw_from))
                have = min(size, top - pos - 8)
                t = Track(len(self.tracks), pos, pos + 8, have, size)
                self.tracks.append(t)
                self.pieces.append(("track", t))
                raw_from = pos + 8 + have
                if have < size and self._resync(f, top):
                    t = self.tracks[-1]
                    raw_from, pos = t.start + t.size, t.start + t.size
                    continue
                if have < size:
                    self.marks.add(M_CUT)
            pos += 8 + size
            if pos > top:
                break
        if pos < top and pos + 8 > top:
            self.marks.add(M_JUNK)
        if raw_from < self.size:
            self.pieces.append(("raw", raw_from, self.size - raw_from))
        if len(self.tracks) != self.declared:
            self.marks.add(M_COUNT)
        if not self.tracks:
            raise MidiError("midi.no_tracks")

    def _resync(self, f, top):
        """Last track's length is wrong: take the next "MTrk" as the next track and warn (user 2026-10-23). True =
        found."""
        if not self.tracks:
            return False
        found = False
        while self._resync_one(f, top):  # a loop, not a call per track
            found = True
            n = self.tracks[-1]
            if n.size >= n.declared:
                return True
        if found:  # the last track found runs past the end too
            self.marks.add(M_CUT)
        return found

    def _resync_one(self, f, top):
        """Takes the next "MTrk" after the last track's start as a track. True = found."""
        t = self.tracks[-1]
        at = t.start
        tail = b""
        while at < top:
            f.seek(at)
            block = f.read(min(PIECE, top - at))
            if not block:
                raise FileChanged()
            hay = tail + block
            i = hay.find(b"MTrk")
            while i >= 0:
                x = at - len(tail) + i
                if x + 8 <= top:
                    size = struct.unpack(">I", hay[i + 4:i + 8])[0] if i + 8 <= len(hay) else None
                    if size is None:
                        f.seek(x + 4)
                        size = struct.unpack(">I", f.read(4))[0]
                    t.size = x - t.start
                    self.marks.add(M_RESYNC)
                    self.resynced.append(t.number)
                    have = min(size, top - x - 8)
                    n = Track(len(self.tracks), x, x + 8, have, size)
                    self.tracks.append(n)
                    self.pieces.append(("track", n))
                    return True
                i = hay.find(b"MTrk", i + 1)
            tail = hay[-3:]
            at += len(block)
        return False

    def _rmid(self, f):
        """(start, end) of the SMF in a RIFF MIDI's data chunk."""
        pos = 12
        while pos + 8 <= self.size:
            f.seek(pos)
            h = f.read(8)
            if len(h) < 8:
                raise FileChanged()
            size = struct.unpack("<I", h[4:8])[0]
            if h[:4] == b"data":
                return pos + 8, min(self.size, pos + 8 + size)
            pos += 8 + size + (size & 1)
        raise MidiError("midi.not_midi")

    # ------------------------------------------------------------------ reading

    def same(self):
        """Raises FileChanged when the file isn't the one read (size or time)."""
        try:
            stat = os.stat(self.path)
        except OSError:
            raise FileChanged() from None
        if stat.st_size != self.size or stat.st_mtime_ns != self.mtime:
            raise FileChanged()

    def watch(self):
        """Checks the file's size + time once per PIECE bytes read, not per track (per-track checks were slow)."""
        return _Watch(self)

    def pieces_of(self, f, start, size, buf, watch=None):
        """Generator: reads size bytes from start into buf, a piece at a time; yields (filled, final); the caller sends
        back the bytes used."""
        done, keep = 0, 0
        watch = watch or self.watch()
        while True:
            want = min(len(buf) - keep, size - done)
            watch.read(want)
            f.seek(start + done)
            got = f.readinto(memoryview(buf)[keep:keep + want]) if want else 0
            if got != want:
                raise FileChanged()
            done += got
            used = yield keep + got, done >= size
            keep = keep + got - used
            if keep:
                buf[:keep] = buf[used:used + keep]
            if done >= size and not keep:
                return

    def scan(self, progress=None, cancel=None, workers=None, each=None):
        """Checks, counts and hashes every track (side by side when compiled loops exist). progress, cancel and
        each(track)'s piece() / done() are called from the reading threads: keep them thread-safe."""
        loops = speed.loops()
        walk = loops.midi_walk if loops else midi_scan.walk
        total = sum(t.size for t in self.tracks)
        lock, done, stop = threading.Lock(), [0], threading.Event()

        def step(n):
            if stop.is_set() or (cancel and cancel()):
                stop.set()
                raise Cancelled()
            if n:
                with lock:
                    done[0] += n
                    now = done[0]
                if progress:
                    progress(now, total)

        jobs = scan_jobs(self.tracks)
        most = min(workers or SCAN_WORKERS, os.cpu_count() or 1)
        n = 1 if not loops else min(most, len(jobs))
        spare = _Spare(most - n if loops and each else 0)  # threads left for a big track's Load MIDI pass

        def one(job):
            watch = self.watch()
            with open(self.path, "rb") as f:
                for t in job:
                    step(0)  # stop before each track on cancel or error
                    more = each and each(t)
                    if more is not None and t.size >= AHEAD_BYTES and spare.take():
                        more = _Ahead(more, spare)
                    self._scan_track(f, t, walk, bool(loops), step, watch, more)

        if n <= 1:
            for job in jobs:
                one(job)
        else:
            _side_by_side(jobs, one, n, stop, spare)
        h = self._hash_raw()
        self.raw_hash = self._digest(h)
        if self.old:
            self.old_raw_hash = h.old.hexdigest()
        self.same()
        self.scanned = True
        return self

    def _scan_track(self, f, t, walk, compiled, step, watch, more=None):
        try:
            self._scan_one(f, t, walk, compiled, step, watch, more)
        finally:
            if isinstance(more, _Ahead):
                more.stop()  # ends the helper thread too on error

    def _scan_one(self, f, t, walk, compiled, step, watch, more):
        st = np.zeros(ST_SIZE, np.int64)
        cnt = np.zeros(C_SIZE, np.int64)
        h = self._hasher()
        buf = bytearray(max(1, min(PIECE, t.size)))
        reader = self.pieces_of(f, t.start, t.size, buf, watch)
        filled, final = next(reader) if t.size else (0, True)
        hashed, taken = 0, 0  # bytes of buf already hashed; bytes of the track read so far
        while True:
            view = np.frombuffer(buf, np.uint8, filled) if compiled else memoryview(buf)[:filled]
            with memoryview(buf) as m:
                h.update(m[hashed:filled])
            used = walk(view, 0, filled, final, t.size - taken - filled, st, cnt)
            if more is not None and min(used, st[ST_GOOD]) > 0:  # damaged track: only its good part goes to each
                more.piece(view, int(min(used, st[ST_GOOD])), taken)
            del view
            if used == 0 and not final and not st[ST_FLAGS] & BAD:  # an event bigger than buf: grow buf (or mark BAD at
            # the limit)
                grow = min(len(buf), t.size - taken - len(buf))  # grow no further than the track's bytes left
                if len(buf) >= BIGGEST_EVENT or grow <= 0:
                    st[ST_FLAGS] |= BAD
                else:
                    buf.extend(bytes(grow))
            if st[ST_FLAGS] & (BAD | CUT) and not final:  # unreadable from here: only hash the rest
                reader.close()
                step(t.size - taken)
                h = self._hash_track(f, t, buf)
                break
            taken += used
            step(used)
            hashed = filled - used
            if not t.size:
                break
            try:
                filled, final = reader.send(used)
            except StopIteration:
                break
        if not st[ST_EOT]:
            st[ST_FLAGS] |= NO_EOT
        t.flags = int(st[ST_FLAGS])
        t.counts = cnt
        t.last_tick = int(st[ST_TICK])
        t.after = int(st[ST_AFTER])
        t.hash = self._digest(h)
        if self.old:
            t.old_hash = h.old.hexdigest()
        if more is not None:
            more.done()

    def _hasher(self):
        return _BothHash() if self.old else TrackHash()

    @staticmethod
    def _digest(h):
        return (h.new if isinstance(h, _BothHash) else h).hexdigest()

    def _hash_track(self, f, t, buf):
        """Hash of the whole track, read again (for a damaged track whose reading stopped part way)."""
        h = self._hasher()
        done = 0
        with memoryview(buf) as m:
            while done < t.size:
                self.same()
                f.seek(t.start + done)
                got = f.readinto(m[:min(len(buf), t.size - done)])
                if not got:
                    raise FileChanged()
                h.update(m[:got])
                done += got
        return h

    def _hash_raw(self):
        """One hash of every byte that isn't a track's events (header, track heads, other chunks, junk)."""
        h = self._hasher()
        watch = self.watch()
        with open(self.path, "rb") as f:
            for kind, *what in self.pieces:
                start, size = (what[0].head, 8) if kind == "track" else what
                done = 0
                while done < size:
                    watch.read(min(PIECE, size - done))
                    f.seek(start + done)
                    piece = f.read(min(PIECE, size - done))
                    if not piece:
                        raise FileChanged()
                    h.update(piece)
                    done += len(piece)
        return h

    # ------------------------------------------------------------------ summary

    def fingerprint(self):
        """What a project saves to know the file again: path, size, time, track hashes, rest hash."""
        return {"path": self.path, "size": self.size, "mtime": self.mtime,
                "tracks": [t.hash for t in self.tracks], "rest": self.raw_hash}

    def counts(self):
        """Sum of all tracks' counts (midi_scan.C_*): channels, programs and kits as bits."""
        out = np.zeros(C_SIZE, np.int64)
        bits = [midi_scan.C_CHANNELS, midi_scan.C_PROGS, midi_scan.C_PROGS + 1, midi_scan.C_KITS, midi_scan.C_KITS + 1]
        for t in self.tracks:
            if t.counts is not None:
                out[:midi_scan.C_ADDED] += t.counts[:midi_scan.C_ADDED]
                out[bits] |= t.counts[bits]
        return out

    def programs(self):
        """(programs, drum kits) used, as sets; program 0 / kit 0 counted only when set."""
        c = self.counts()

        def of(at):
            return {k for k in range(128) if int(c[at + (k >> 6)]) >> (k & 63) & 1}
        return of(midi_scan.C_PROGS), of(midi_scan.C_KITS)

    def damaged(self):
        """Tracks that can't be read to their end (BAD / CUT)."""
        return [t for t in self.tracks if t.flags & (BAD | CUT)]


class _Watch:
    def __init__(self, mf):
        self.mf, self.since = mf, PIECE

    def read(self, n):
        self.since += n
        if self.since >= PIECE:
            self.since = 0
            self.mf.same()


def scan_jobs(tracks):
    """Groups tracks into side-by-side jobs: big ones alone, small ones together up to JOB_BYTES."""
    jobs, small, size = [], [], 0
    for t in sorted(tracks, key=lambda t: -t.size):
        if t.size >= JOB_BYTES:
            jobs.append([t])
            continue
        small.append(t)
        size += t.size + JOB_TRACK
        if size >= JOB_BYTES:
            jobs.append(small)
            small, size = [], 0
    if small:
        jobs.append(small)
    return jobs


class _Spare:
    """Reading threads not busy with a track: a big track's Load MIDI pass may take one (_Ahead)."""

    def __init__(self, n):
        self.n, self.lock = n, threading.Lock()

    def take(self):
        with self.lock:
            if self.n <= 0:
                return False
            self.n -= 1
            return True

    def give(self):
        with self.lock:
            self.n += 1


AHEAD_BYTES = 2 * PIECE  # tracks this big may get their Load MIDI pass on a thread of their own (_Ahead)


class _Ahead:
    """Runs a big track's Load MIDI pass on its own thread, one piece behind the reading; done() waits for it; its
    errors re-raise on the reading thread."""

    def __init__(self, more, spare):
        import queue
        self.more, self.spare = more, spare
        self.q = queue.Queue(2)  # 2 pieces at most: memory stays a few PIECEs
        self.error = None
        self.stopped = False
        self.th = threading.Thread(target=self._run, daemon=True, name="midi pass")
        self.th.start()

    def _run(self):
        while True:
            got = self.q.get()
            if got is None:
                return
            if self.error is None:
                try:
                    self.more.piece(*got)
                except BaseException as e:
                    self.error = e

    def piece(self, view, used, at):
        if self.error is not None:
            raise self.error
        self.q.put((np.array(view[:used]), used, at))

    def stop(self):
        if not self.stopped:
            self.stopped = True
            self.q.put(None)
            self.th.join()
            self.spare.give()

    def done(self):
        self.stop()
        if self.error is not None:
            raise self.error
        self.more.done()


def _side_by_side(jobs, one, n, stop, spare=None):
    """Runs one(job) per job on n daemon threads; the first error stops the rest and is raised here."""
    lock, errors, left = threading.Lock(), [], list(reversed(jobs))

    def work():
        while True:
            with lock:
                if not left or stop.is_set():
                    if spare is not None:
                        spare.give()
                    return
                job = left.pop()
            try:
                one(job)
            except BaseException as e:
                stop.set()
                with lock:
                    errors.append(e)
                return

    threads = [threading.Thread(target=work, daemon=True, name="midi scan") for _ in range(n)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    if errors:
        cancelled = [e for e in errors if not isinstance(e, Cancelled)]
        raise (cancelled or errors)[0]


def flag_names(flags):
    names = {BAD: "bad", CUT: "cut", NO_EOT: "no_eot", midi_scan.LONG_GAP: "long_gap",
             midi_scan.RUN_AFTER_META: "run_after_meta", AFTER_EOT: "after_eot", midi_scan.ODD_TEMPO: "odd_tempo",
             midi_scan.HIGH_DATA: "keys_256"}
    return [n for bit, n in names.items() if flags & bit]
