"""Writing a loaded MIDI file out again (Load MIDI's export). The file itself is the source: every byte that isn't
changed is copied as it is, read again from the file (never rebuilt from what Spiderweb holds), so nothing the
file had can go missing. Written through safefile (temp file, then put in place); checked WHILE writing: each
track's bytes against the hash taken when the file was loaded, so a file changed since, or a copy that came out
different, is never put in place."""

import os
import queue
import shutil
import threading

import numpy as np

from files import midi_scan, safefile, speed
from files.midi_bytes import vlq
from files.midi_out import name_event
from files.midi_read import (BIGGEST_EVENT, M_RMID, PIECE, SCAN_WORKERS, Cancelled, FileChanged, MidiError,
                             TrackHash)
from files.own_tracks import PART, key_track

NAME = 0x03
PORT = 0x21  # meta type 0x21 = MIDI port

ROOM_SPARE = 64 << 20  # free disk space needed beyond the file's size
HELD_TRACK = 64 << 20  # up to this size a track is built in memory; bigger ones are counted first
CHECKS_HELD = 256 << 20  # copy waits for the checks once this many bytes wait
AHEAD = 8
CHECK_APART = 256 << 10  # tracks this big or bigger get their check on another core
SEND_LEAST = 1 << 20  # small pieces are joined up to this size before sending


def same_file(a, b):
    a, b = os.path.abspath(a), os.path.abspath(b)
    if os.path.normcase(a) == os.path.normcase(b):
        return True
    try:
        return os.path.exists(b) and os.path.samefile(a, b)
    except OSError:
        return False


def copy_through(mf, dst, walk=False, progress=None, cancel=None, retime=None, added=None, hidden=None, order=None,
                 props=None):
    """Writes scanned mf to dst with the edits below; returns bytes written. walk: every track written event by event.
    progress(done, all); cancel() True = stop. retime: changed-tempo tracks written again. added: own tracks put after
    the last. hidden(track no.): events left out. order: track numbers in written order; left-out tracks removed. props:
    {track: {name, ch, port, keep, meta}} edits."""
    if not mf.scanned:
        raise ValueError("scan() the file first")
    if same_file(mf.path, dst) or same_file(mf.path, dst + ".tmp"):  # safefile's temp file (writing it would empty the
    # source)
        raise MidiError("midi.same_file")
    folder = os.path.dirname(os.path.abspath(dst))
    try:
        free = shutil.disk_usage(folder).free
    except OSError as e:
        raise MidiError("midi.cant_write", why=e.strerror or str(e)) from None
    need = mf.size + ROOM_SPARE + (added.size + sum(len(c) for cs in added.before.values() for c in cs)
                                   if added is not None else 0)
    if free < need:
        raise MidiError("midi.no_room", need=-(-need // 2 ** 20), free=free // 2 ** 20)
    work = _Work(mf, walk, progress, cancel, retime, added, hidden, order, props)
    if M_RMID in mf.marks and work.changes():  # RMID files: RIFF sizes are not rewritten, so only copies are allowed
        raise MidiError("midi.rmi_changed")
    try:
        safefile.write_bytes(dst, work.pieces())
    except OSError as e:
        raise MidiError("midi.cant_write", why=e.strerror or str(e)) from None
    return work.written


class _Work:
    def __init__(self, mf, walk, progress, cancel, retime=None, added=None, hidden=None, order=None, props=None):
        self.mf, self.walk, self.progress, self.cancel, self.retime = mf, walk, progress, cancel, retime
        self.added = added
        tracks = [what[0] for kind, *what in mf.pieces if kind == "track"]
        by = {t.number: t for t in tracks}
        props = dict(props or {})
        if order is not None:  # damaged track's parts dropped; the track is copied whole
            broken = {k for k in order if k >= PART and (key_track(k) not in by or not by[key_track(k)].whole)}
            order = [k for k in order if k not in broken]
            for k in broken:
                props.pop(k, None)
                if key_track(k) in props:
                    props[key_track(k)] = {x: v for x, v in props[key_track(k)].items() if x != "keep"}
        if order is not None and (len(set(order)) != len(order) or not {key_track(k) for k in order} <= set(by)
                                  or list(order) == [t.number for t in tracks]):
            order = None  # order not valid (repeats, unknown tracks, or the file's own order): copied as it is
        # tracks left out of order are removed: not written; a part = its track with only its channels, as (track, order
        # entry)
        self.order = None if order is None else [(by[key_track(k)], k) for k in order]
        self.hidden = hidden or (lambda n: NO_SKIP)
        self.props = props
        self.done, self.written = 0, 0
        self.buf = bytearray(PIECE)
        self.out = None

    def changes(self):
        """True = the output differs from the file."""
        return (self.retime is not None or self.added is not None or self.order is not None or bool(self.props)
                or any(len(self.hidden(t.number)) for t in self.mf.tracks))

    def step(self, n):
        if self.cancel and self.cancel():
            raise Cancelled()
        self.done += n
        if self.progress:
            self.progress(self.done, self.mf.size)

    def pieces(self):
        """The bytes to write; read ahead on their own thread, so reading and writing overlap."""
        q, stop = queue.Queue(AHEAD), threading.Event()

        def send(item):
            while not stop.is_set():
                try:
                    q.put(item, timeout=0.1)
                    return True
                except queue.Full:
                    pass
            return False

        def read():
            pieces, small, size = self._all(), [], 0
            try:
                for piece in pieces:
                    if len(piece) < SEND_LEAST:  # one hand-over per tiny track was slow (tens of thousands of them)
                        small.append(piece)
                        size += len(piece)
                        if size < SEND_LEAST:
                            continue
                        piece, small, size = b"".join(small), [], 0
                    elif small:
                        if not send(b"".join(small)):
                            return
                        small, size = [], 0
                    if not send(piece):
                        return
                if small and not send(b"".join(small)):
                    return
                send((None, None))
            except BaseException as e:
                send((None, e))
            finally:
                pieces.close()

        th = threading.Thread(target=read, daemon=True, name="midi copy")
        th.start()
        try:
            while True:
                piece = q.get()
                if isinstance(piece, tuple):
                    if piece[1] is not None:
                        raise piece[1]
                    return
                yield piece
        finally:
            stop.set()  # writer stopped early: reading ends at its next piece
            th.join()

    def _all(self):
        mf = self.mf
        self.watch = mf.watch()
        rest = TrackHash()  # everything but the tracks' events; equals mf.raw_hash
        added = self.added
        last = max(i for i, (kind, *_) in enumerate(mf.pieces) if kind == "track")
        if self.order is not None:  # other order: the hash is worked out from the file first
            self.rest_in_order(mf, rest)
        checks = _Checks(min(SCAN_WORKERS, os.cpu_count() or 1))
        try:
            yield from self._pieces(mf, _NoHash() if self.order is not None else rest, added, last, checks)
            bad = checks.finish()
        finally:
            checks.stop()
        if bad:
            raise MidiError("midi.check_failed", track=bad[0] + 1)
        if rest.hexdigest() != mf.raw_hash:  # header etc. changed since loading
            raise FileChanged()
        mf.same()

    def rest_in_order(self, mf, rest):
        """Fills rest from the file in its own order: everything but the tracks' events."""
        with open(mf.path, "rb") as f:
            for kind, *what in mf.pieces:
                if kind == "track":
                    rest.update(self.read_exact(f, what[0].head, 8))
                    continue
                start, size = what
                for at in range(start, start + size, PIECE):
                    rest.update(self.read_exact(f, at, min(PIECE, start + size - at)))

    def _pieces(self, mf, rest, added, last, checks):
        pos = -1  # place among the tracks; the order's track goes there
        with open(mf.path, "rb") as f:
            for i, (kind, *what) in enumerate(mf.pieces):
                if i == last + 1 and added is not None:
                    yield from self.own(added.chunks)
                if kind == "raw":
                    start, size = what
                    written = len(mf.tracks) if self.order is None else len(self.order)
                    for k, piece in enumerate(self.raw(f, start, size)):
                        rest.update(piece)
                        if start == 0 and k == 0:
                            if added is not None:
                                piece = added.header(piece, written)
                            elif written != len(mf.tracks):  # more than one track: format 1 (a format 0 split too)
                                fmt = piece[8:10] if written < 2 or piece[8:10] != b"\x00\x00" else b"\x00\x01"
                                piece = piece[:8] + fmt + written.to_bytes(2, "big") + piece[12:]
                        yield piece
                    continue
                pos += 1
                # order entries past the file's track count (parts) go after its last track
                for at in range(pos, max(pos + 1, len(self.order)) if self.order is not None and i == last
                                else pos + 1):
                    if added is not None and at in added.before:  # your tracks placed before this track
                        yield from self.own(added.before[at])
                    if self.order is not None and at >= len(self.order):  # removed tracks: nothing written here
                        continue
                    t, key = (what[0], what[0].number) if self.order is None else self.order[at]
                    if not (yield from self._track(f, t, key, rest, checks)):
                        return
            if last == len(mf.pieces) - 1 and added is not None:
                yield from self.own(added.chunks)

    def _track(self, f, t, key, rest, checks):
        """Writes track t (key: its order entry); False = a check failed, stop."""
        head = self.read_exact(f, t.head, 8)
        rest.update(head)
        rt = self.retime
        changed = t.whole and ((rt is not None and (rt.bp is not None or t.number in rt.tracks))
                               or len(self.hidden(t.number)) > 0 or key in self.props)
        if (self.walk or changed) and t.whole:
            # changed track: the bytes read are checked; otherwise the bytes written
            h = TrackHash()
            hin = h if changed else None
            if t.size <= HELD_TRACK:  # built in memory once, so its length is known
                pieces = list(self.rewritten(f, t, key, None if changed else h, hin))
                yield b"MTrk" + sum(len(p) for p in pieces).to_bytes(4, "big")
                self.written += 8
                yield from pieces
            else:  # big track: counted first, then written
                size = self.rewritten(f, t, key, None, None, count=True)
                yield b"MTrk" + size.to_bytes(4, "big")
                self.written += 8
                yield from self.rewritten(f, t, key, None if changed else h, hin)
            if changed and h.hexdigest() != t.hash:  # read differently than at load: file changed
                raise FileChanged()
            if h.hexdigest() != t.hash:
                raise MidiError("midi.check_failed", track=t.number + 1)
            return True
        # damaged track: copied only, length as the file has it
        yield head
        self.written += 8
        if t.size < CHECK_APART:  # tiny track: handing it to a check costs more than hashing it
            h = TrackHash()
            for piece in self.raw(f, t.start, t.size):
                h.update(piece)
                yield piece
            if h.hexdigest() != t.hash:
                raise MidiError("midi.check_failed", track=t.number + 1)
            return True
        job = checks.start(t)  # checked on another core while copying
        for piece in self.raw(f, t.start, t.size):
            checks.put(job, piece)
            yield piece
        checks.end(job)
        return not checks.bad  # a failed check stops at the next track

    def own(self, chunks):
        for piece in chunks:
            if self.cancel and self.cancel():
                raise Cancelled()
            self.written += len(piece)
            yield piece

    def read_exact(self, f, start, size):
        self.watch.read(size)
        f.seek(start)
        got = f.read(size)
        if len(got) != size:
            raise FileChanged()
        return got

    def raw(self, f, start, size):
        done = 0
        while done < size:
            n = min(PIECE, size - done)
            piece = self.read_exact(f, start + done, n)
            done += n
            self.written += n
            self.step(n)
            yield piece

    def rewritten(self, f, t, key, h, hin, count=False):
        """count: returns the byte total; else yields t's bytes. h gets the written bytes, hin the bytes read (when
        given)."""
        if count:
            return sum(len(p) for p in self._rewrite(f, t, key, False, None))
        return self._hashed(self._rewrite(f, t, key, True, hin), h)

    def _hashed(self, pieces, h):
        for p in pieces:
            if h is not None:
                h.update(p)
            self.written += len(p)
            yield p

    def out_for(self, n):
        """Write buffer for n bytes read, reused when big enough; one event grows by 10 bytes at most."""
        need = n + 64
        if self.out is None or len(self.out) < need:
            self.out = bytearray(need)
        return self.out

    def _rewrite(self, f, t, key, report, hin):
        loops = speed.loops()
        rewrite = loops.midi_rewrite if loops else midi_scan.rewrite
        rt = self.retime
        none = np.zeros(1, np.int64)
        bp_n, bp_f = rt.bp if rt is not None and rt.bp is not None else (none, none)
        use_map = rt is not None and rt.bp is not None
        drop = rt.drop if rt is not None else np.zeros(128, np.uint8)
        ins_t, ins_at, ins_b = (rt.inserts.get(t.number) if rt is not None else None) or NO_INSERTS
        prop = self.props.get(key) or {}  # a part has its own entry
        keep, meta = int(prop.get("keep", 0xFFFF)), int(prop.get("meta", 1))
        chan = -1 if prop.get("ch") is None else int(prop["ch"])
        if (keep != 0xFFFF or not meta) and len(ins_t):  # part: only inserts on its channels
            ins_t, ins_at, ins_b = keep_inserts(ins_t, ins_at, ins_b, keep, meta)
        # name / port events dropped; the new ones go first
        for kind, ev in ((PORT, bytes([0xFF, PORT, 1, prop["port"]]) if prop.get("port") is not None else None),
                         (NAME, name_event(prop["name"])[1:] if prop.get("name") is not None else None)):
            if ev is None:  # new event goes in at tick 0
                continue
            drop = drop.copy()
            drop[kind] = 1
            ins_t = np.concatenate([np.zeros(1, np.int64), np.asarray(ins_t, np.int64)])
            ins_at = np.concatenate([np.zeros(1, np.int64), np.asarray(ins_at, np.int64) + len(ev)])
            ins_b = np.concatenate([np.frombuffer(ev, np.uint8), np.asarray(ins_b, np.uint8)])
        skip =np.ascontiguousarray(self.hidden(t.number), np.int64)
        buf = self.buf
        out = self.out_for(min(len(buf), t.size) + len(ins_b))  # a new name / tempo must fit whole
        st = np.zeros(midi_scan.RW_SIZE, np.int64)
        reader = self.mf.pieces_of(f, t.start, t.size, buf, self.watch)
        filled, final = next(reader)
        taken = 0
        while True:
            if loops:
                view, oview = np.frombuffer(buf, np.uint8, filled), np.frombuffer(out, np.uint8)
            else:
                view, oview = memoryview(buf)[:filled], out
            used, o = rewrite(view, 0, filled, final, bp_n, bp_f, use_map, drop, ins_t, ins_at, ins_b, oview, 0, st,
                              taken, skip, chan, keep, meta)
            del view, oview
            if hin is not None and used:
                hin.update(memoryview(buf)[:used])
            if o:
                yield bytes(out[:o])
            if report:
                self.step(used)
            taken += used
            if final and used >= filled:
                break
            if used == 0 and o == 0:  # event bigger than the buffer: buffer grows (up to BIGGEST_EVENT)
                grow = min(len(buf), t.size - taken - len(buf))
                if final or len(buf) >= BIGGEST_EVENT or grow <= 0:
                    raise MidiError("midi.check_failed", track=t.number + 1)
                buf.extend(bytes(grow))
                out = self.out_for(len(buf))
            try:
                filled, final = reader.send(used)
            except StopIteration:
                break
        k = int(st[midi_scan.RW_INS])
        if k < len(ins_t):  # no End of Track: leftover inserts go at the end
            done, tail = int(st[midi_scan.RW_DONE]), bytearray()
            for j in range(k, len(ins_t)):
                ev = bytearray(ins_b[ins_at[j]:ins_at[j + 1]])
                if chan >= 0 and ev and 0x80 <= ev[0] < 0xF0:
                    ev[0] = (ev[0] & 0xF0) | chan
                tail += vlq(max(0, int(ins_t[j]) - done)) + bytes(ev)
                done = max(done, int(ins_t[j]))
            yield bytes(tail)


class _Checks:
    """Hashes each copied track on daemon threads while copying (zlib frees the GIL, ~850 MB/s a core). bad = numbers of
    tracks that came out different."""

    def __init__(self, n):
        self.jobs, self.bad, self.held, self.open = queue.Queue(), [], 0, None
        self.cv = threading.Condition()
        self.threads = [threading.Thread(target=self._work, daemon=True, name="midi check") for _ in range(n)]
        for th in self.threads:
            th.start()

    def start(self, t):
        self.open = job = (t, queue.SimpleQueue())
        self.jobs.put(job)
        return job

    def put(self, job, piece):
        with self.cv:
            while self.held > CHECKS_HELD and not self.bad:
                self.cv.wait()
            self.held += len(piece)
        job[1].put(piece)

    def end(self, job):
        job[1].put(None)
        self.open = None

    def _work(self):
        while True:
            job = self.jobs.get()
            if job is None:
                return
            t, pieces = job
            h = TrackHash()
            while True:
                piece = pieces.get()
                if piece is None:
                    break
                h.update(piece)
                with self.cv:
                    self.held -= len(piece)
                    self.cv.notify_all()
            if h.hexdigest() != t.hash:
                with self.cv:
                    self.bad.append(t.number)
                    self.cv.notify_all()

    def finish(self):
        """Waits for all checks; bad tracks' numbers, sorted."""
        for _ in self.threads:
            self.jobs.put(None)
        for th in self.threads:
            th.join()
        return sorted(self.bad)

    def stop(self):
        """Cancelled / failed: ends the open track; threads end without waiting."""
        if self.open is not None:
            self.end(self.open)
        for _ in self.threads:
            self.jobs.put(None)


def keep_inserts(ins_t, ins_at, ins_b, keep, meta):
    """Keeps only the inserts on keep's channels (and the non-channel ones when meta)."""
    ins_t, ins_at, ins_b = (np.asarray(a, np.int64 if k < 2 else np.uint8) for k, a in enumerate((ins_t, ins_at,
                                                                                                    ins_b)))
    s = ins_b[ins_at[:-1]].astype(np.int64)
    ok = np.where(s < 0xF0, (keep >> (s & 15)) & 1 == 1, bool(meta))
    sizes = np.diff(ins_at)[ok]
    take = np.repeat(ok, np.diff(ins_at))
    return ins_t[ok], np.concatenate([[0], np.cumsum(sizes)]).astype(np.int64), ins_b[take]


class Added:
    """Spiderweb's own tracks added to a loaded MIDI. chunks: whole MTrk chunks; count: how many; size: about how many
    bytes; before: {k: chunks} put before the k-th written track (k = place in the written order, not the file's track
    number)."""

    def __init__(self, chunks, count, size=0, before=None):
        self.chunks, self.count, self.size = chunks, count, size
        self.before = before or {}

    def header(self, piece, tracks):
        b = bytearray(piece)
        b[8:12] = (1).to_bytes(2, "big") + (tracks + self.count).to_bytes(2, "big")
        return bytes(b)


class _NoHash:
    def update(self, data):
        pass


NO_SKIP = np.zeros(0, np.int64)
NO_INSERTS = (np.zeros(0, np.int64), np.zeros(1, np.int64), np.zeros(0, np.uint8))


class Retime:
    """A changed tempo's effect on the export. bp: (anchors, new ticks) for Keep timing; None = events stay on their
    tick. drop: meta types left out everywhere. inserts: {track: [(tick, bytes)]} new events. tracks: tracks written
    again."""

    def __init__(self, bp, drop_types, inserts, tracks):
        self.bp = None if bp is None else tuple(np.ascontiguousarray(a, np.int64) for a in bp)
        self.drop = np.zeros(128, np.uint8)
        for k in drop_types:
            self.drop[k] = 1
        self.inserts = {}
        for n, events in inserts.items():
            if isinstance(events, tuple):  # already (ticks, starts, bytes) arrays in time order, from loaded.retime_for
                self.inserts[n] = (np.ascontiguousarray(events[0], np.int64),
                                   np.ascontiguousarray(events[1], np.int64), np.ascontiguousarray(events[2], np.uint8))
                continue
            events = sorted(events, key=lambda e: e[0])
            at = np.zeros(len(events) + 1, np.int64)
            at[1:] = np.cumsum([len(e[1]) for e in events])
            self.inserts[n] = (np.array([e[0] for e in events], np.int64), at,
                               np.frombuffer(b"".join(e[1] for e in events), np.uint8).copy())
        self.tracks = set(tracks) | set(inserts)

    def add(self, extra):
        """Merges more inserts {track: (ticks, starts, bytes)} in time order; existing ones first on a shared tick."""
        for n, (t, at, b) in extra.items():
            if n in self.inserts:
                t0, at0, b0 = self.inserts[n]
                ticks = np.concatenate([t0, t])
                sizes = np.concatenate([np.diff(at0), np.diff(at)])
                parts = [b0[at0[k]:at0[k + 1]] for k in range(len(t0))] + [b[at[k]:at[k + 1]] for k in range(len(t))]
                order = np.argsort(ticks, kind="stable")
                t = ticks[order]
                at = np.zeros(len(order) + 1, np.int64)
                at[1:] = np.cumsum(sizes[order])
                b = np.concatenate([parts[k] for k in order]) if len(order) else np.zeros(0, np.uint8)
            self.inserts[n] = (np.ascontiguousarray(t, np.int64), np.ascontiguousarray(at, np.int64),
                               np.ascontiguousarray(b, np.uint8))
            self.tracks.add(n)
        return self
