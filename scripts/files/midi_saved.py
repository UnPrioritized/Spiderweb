"""Saved indexes of loaded MIDIs (Load MIDI group E step 12; user 2026-10-23: asked first, user/midi-index/).
Loading reads a whole file once to learn where everything is (Shinki: ~30 s, the disk); the index it leaves
(checkpoints, meta events, small pictures, the overview: Shinki ~7.5 MB compressed, 121 MB not) can be kept, so opening the same file
again ("Read it from the MIDI file") takes a moment. Never the notes themselves.

One .npz per MIDI (name from its path + size), its "head" = JSON: the MIDI's path, size, time, the layout of its
chunks, pairing rule, index version and every track's numbers; the arrays of all tracks put end to end per kind.
Used only while the MIDI's size + time and chunk layout are the same as when it was saved (else it's left alone,
read the usual way, and offered again). declined.json = the files the user said not to ask about again."""

import hashlib
import io
import json
import os

import numpy as np

from files.about import USER
from files.safefile import write_bytes, write_text

FOLDER = os.path.join(USER, "midi-index")
INDEX_VER = 6  # older versions don't fit: offered again (bump when the saved layout changes)
SLOW_S = 10.0  # loads slower than this offer to save the index
DECLINED = "declined.json"
ARRAYS = ("chn", "cp_off", "cp_tick", "cp_run", "cp_ent", "e_q", "e_cnt", "e_end", "e_vel", "m_tick", "m_type",
          "m_len", "m_data", "pic", "c_tick", "c_code", "c_kinds")
SCALARS = ("number", "notes", "zero", "hang", "orphan", "long", "klo", "khi", "first", "end", "last_tick", "channel",
           "name", "pic_klo", "pic_glo", "pic_pf", "pic_cols", "limit", "stopped", "cc_over")


def index_file(path, size):
    """path, size -> where the index of that file is kept"""
    key = f"{os.path.normcase(os.path.abspath(path))}|{size}".encode("utf-8", "surrogatepass")
    return os.path.join(FOLDER, hashlib.blake2b(key, digest_size=10).hexdigest() + ".npz")


def _plain(v):
    """number -> a JSON-safe value (numpy types as Python ones)"""
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    return int(v) if isinstance(v, np.integer) else v


def _layout(mf):
    return [[t.head, t.start, t.size, t.declared] for t in mf.tracks]


# slices (count, bytes) that size guesses sample per stream: many small ones for the index, big ones for the read-ahead
INDEX_SLICES, AHEAD_SLICES = (256, 1 << 14), (16, 1 << 20)


PACK_PIECE = 4 << 20  # bytes of one piece compressed on its own thread


def write_npz(f, items, workers=None):
    """items [(name, make)] -> written into f as an np.savez_compressed zip (np.load reads it); pieces packed on half
    the cores, one deflate stream, zip64 sizes (user 2026-11-25: Kestrel's read-ahead took ~13.5 s on one core)"""
    import struct
    import zlib
    from concurrent.futures import ThreadPoolExecutor
    workers = workers or max(1, (os.cpu_count() or 2) // 2)
    when = (0, (0 << 9) | (1 << 5) | 1)  # fixed at 1 Jan 1980 (the clock is never read: a PC clock outside 1980-2107
    # couldn't save)

    def pack(piece, last):
        c = zlib.compressobj(6, zlib.DEFLATED, -15)
        return c.compress(piece) + c.flush(zlib.Z_FINISH if last else zlib.Z_SYNC_FLUSH)
    central = []
    start = f.tell()
    with ThreadPoolExecutor(workers, thread_name_prefix="npz-pack") as pool:
        for name, make in items:
            a = np.ascontiguousarray(make())
            hb = io.BytesIO()
            np.lib.format.write_array_header_1_0(hb, np.lib.format.header_data_from_array_1_0(a))
            raw = [hb.getvalue()]
            body = memoryview(a.reshape(-1).view(np.uint8)) if a.size else memoryview(b"")
            raw += [body[i:i + PACK_PIECE] for i in range(0, len(body), PACK_PIECE)]
            jobs = [pool.submit(pack, p, k == len(raw) - 1) for k, p in enumerate(raw)]
            crc = 0
            for p in raw:  # while the pool packs the pieces
                crc = zlib.crc32(p, crc)
            packed = [j.result() for j in jobs]
            plain, size = sum(len(p) for p in raw), sum(len(p) for p in packed)
            nm = (name + ".npy").encode("utf-8")
            at = f.tell() - start
            f.write(struct.pack("<IHHHHHIIIHH", 0x04034B50, 45, 0, 8, when[0], when[1], crc, 0xFFFFFFFF, 0xFFFFFFFF,
                                len(nm), 20) + nm + struct.pack("<HHQQ", 1, 16, plain, size))
            for p in packed:
                f.write(p)
            central.append(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 45, 45, 0, 8, when[0], when[1], crc,
                                       0xFFFFFFFF, 0xFFFFFFFF, len(nm), 28, 0, 0, 0, 0, 0xFFFFFFFF) + nm
                           + struct.pack("<HHQQQ", 1, 24, plain, size, at))
            del a, raw, packed, body
    cd_at = f.tell() - start
    for c in central:
        f.write(c)
    cd_size = f.tell() - start - cd_at
    end64 = f.tell() - start
    n = len(central)
    f.write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, n, n, cd_size, cd_at))
    f.write(struct.pack("<IIQI", 0x07064B50, 0, end64, 1))
    f.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(n, 0xFFFF), min(n, 0xFFFF), 0xFFFFFFFF, 0xFFFFFFFF, 0))


def byte_rows(a):
    """numbers -> their bytes as rows (all first bytes, then all second...): packs much smaller"""
    a = np.ascontiguousarray(a).reshape(-1)
    return np.ascontiguousarray(a.view(np.uint8).reshape(-1, a.itemsize).T)


def from_rows(r, dtype):
    """rows -> the numbers again (undoes byte_rows)"""
    return np.ascontiguousarray(r.T).view(dtype).reshape(-1)


def packed_guess(streams, slices=INDEX_SLICES, rows=()):
    """streams, rows -> guessed compressed size in bytes (rows = streams stored as byte_rows; big streams sampled in
    slices); the save question says "about" (user 2026-11-25)"""
    import zlib
    GUESS_SLICES, GUESS_SLICE = slices
    total = 0
    work = []  # byte-row streams: one group per item size (parts of one size compressed together)
    for s, parts in enumerate(streams):
        if s in rows and parts:
            work += [([a for a in parts if a.itemsize == w], w) for w in sorted({a.itemsize for a in parts})]
        else:
            work.append((parts, 1))
    for parts, w in work:
        parts = [np.ascontiguousarray(a).reshape(-1).view(np.uint8) for a in parts]
        size = sum(len(p) for p in parts)
        if size <= GUESS_SLICES * GUESS_SLICE:
            total += len(zlib.compress(b"".join((p.reshape(-1, w).T if w > 1 else p).tobytes() for p in parts), 6))
            continue
        if len(parts) > 1 and size // len(parts) < GUESS_SLICE:  # many small pieces: joined first (slices cut at each
            # piece's end guessed far too high)
            parts = [np.concatenate(parts)]
        ends = np.cumsum([len(p) for p in parts])
        packed = taken = 0
        for at in np.linspace(0, size - GUESS_SLICE, GUESS_SLICES).astype(np.int64).tolist():
            n = int(np.searchsorted(ends, at, "right"))  # the part holding at (slices don't cross parts)
            p = parts[n]
            a = at - (int(ends[n - 1]) if n else 0)
            a -= a % w
            piece = p[a:a + GUESS_SLICE - GUESS_SLICE % w]
            if w > 1:
                piece = np.ascontiguousarray(piece[:len(piece) - len(piece) % w].reshape(-1, w).T)
            packed += len(zlib.compress(piece, 6))
            taken += piece.size
        total += int(size * packed / max(1, taken))
    return total


def _arrays(lm):
    """lm -> the arrays the index is saved as, by name"""
    level0 = lm._level0 if lm._level0 is not None else lm.levels[0]  # the loaded grid, never the Extract one
    arrays = {"head": _head_bytes(lm), "cnt": level0[0], "top": level0[1],
              "edges": np.concatenate([e.reshape(-1) for e in lm.edges])}  # every level's edges, made here (their grids
              # aren't kept)
    for k in ARRAYS:
        parts = [getattr(i, k).reshape(-1) for i in lm.tracks]
        arrays[k] = np.concatenate(parts) if parts else np.zeros(0, np.int64)
    return arrays


def disk_guess(lm, ahead=True):
    """lm, ahead -> guessed bytes Save Index writes (+ the read-ahead when ahead)"""
    from files.play_dense import kept_bytes
    level0 = lm._level0 if lm._level0 is not None else lm.levels[0]
    streams = [[level0[0]], [level0[1]], list(lm.edges)] + [[getattr(i, k) for i in lm.tracks] for k in ARRAYS]
    # the head: per-track text, most of it with thousands of tracks
    return packed_guess(streams + [[_head_bytes(lm)]]) + (kept_bytes(lm) if ahead else 0)


def _head_bytes(lm):
    """lm -> the head as JSON bytes"""
    from notes.loaded import PAIRING
    mf = lm.mf
    head = {"ver": INDEX_VER, "pairing": PAIRING, "path": mf.path, "size": mf.size, "mtime": mf.mtime,
            "layout": _layout(mf), "G": lm.G, "seconds": lm.seconds, "raw_hash": mf.raw_hash,
            "marks": sorted(mf.marks), "resynced": list(mf.resynced),
            "tracks": [{"flags": int(t.flags), "counts": t.counts.tolist() if t.counts is not None else None,
                        "last_tick": int(t.last_tick), "after": int(t.after), "hash": t.hash} for t in mf.tracks],
            "infos": [{k: _plain(getattr(i, k)) for k in SCALARS} for i in lm.tracks],
            "shapes": {k: [list(getattr(i, k).shape) for i in lm.tracks] for k in ARRAYS}}
    return np.frombuffer(json.dumps(head).encode("utf-8"), np.uint8)


def save_index(lm, ahead=False):
    """lm, ahead -> writes lm's index compressed (user 2026-11-25), its read-ahead too when ahead (never unasked);
    returns the size"""
    data = io.BytesIO()
    write_npz(data, [(k, lambda a=a: a) for k, a in _arrays(lm).items()])  # older uncompressed indexes still open
    # (user: keep them readable)
    data = data.getvalue()
    os.makedirs(FOLDER, exist_ok=True)
    write_bytes(index_file(lm.mf.path, lm.mf.size), data)
    from files.play_dense import kept_bytes, may_keep, save
    d = getattr(lm, "dense", None)
    more = kept_bytes(lm) if ahead else 0
    lm.dense_job = None
    if more:  # read-ahead written in the background: a ~3 GB one held the window
        import threading
        d.unsaved = False
        got = []
        th = threading.Thread(target=lambda: got.append(save(d)), daemon=True, name="kestrel-dense-save")
        lm.dense_job = [th, got, len(data)]
        th.start()
    elif d is not None and d.done() and may_keep(d):
        d.unsaved = True  # App.watch_ahead asks: Keep it / Don't keep it / Not now
    return len(data) + more


def _fits(head, mf):
    """head, mf -> True if the saved head fits mf as it is now"""
    from notes.loaded import PAIRING
    return (head.get("ver") == INDEX_VER and head.get("pairing") == PAIRING and head.get("size") == mf.size
            and head.get("mtime") == mf.mtime and head.get("layout") == _layout(mf))


def has_index(mf):
    """mf -> True if a saved index fits it (only the head is read)"""
    try:
        with np.load(index_file(mf.path, mf.size), allow_pickle=False) as z:
            return _fits(json.loads(bytes(z["head"]).decode("utf-8")), mf)
    except Exception:  # no index, or a damaged file
        return False


def load_index(mf):
    """mf -> its LoadedMidi from the saved index, or None (then the usual read)"""
    from notes.loaded import LoadedMidi, TrackInfo, halved_levels
    path = index_file(mf.path, mf.size)
    try:
        with np.load(path, allow_pickle=False) as z:
            head = json.loads(bytes(z["head"]).decode("utf-8"))
            if not _fits(head, mf):
                return None
            from files.midi_index import GRID_MOST
            far = max([s["last_tick"] for s in head["tracks"]] + [0])
            if far // max(1, int(head["G"])) >= GRID_MOST - 2:  # older overview: songs past its reach (Loader._wider)
            # need a new read
                return None  # read the usual way
            arrays = {k: z[k] for k in ARRAYS}
            cnt, top, edges = z["cnt"], z["top"], z["edges"]
    except Exception:  # damaged: read the usual way
        return None
    for t, s in zip(mf.tracks, head["tracks"]):
        t.flags, t.last_tick, t.after, t.hash = s["flags"], s["last_tick"], s["after"], s["hash"]
        t.counts = np.array(s["counts"], np.int64) if s["counts"] is not None else None
    mf.raw_hash, mf.resynced = head["raw_hash"], list(head["resynced"])
    mf.marks |= set(head["marks"])
    mf.scanned = True
    infos = []
    at = {k: 0 for k in ARRAYS}
    for n, sc in enumerate(head["infos"]):
        i = TrackInfo()
        for k in SCALARS:
            setattr(i, k, sc[k])
        for k in ARRAYS:
            shape = head["shapes"][k][n]
            size = int(np.prod(shape)) if shape else 1
            setattr(i, k, arrays[k][at[k]:at[k] + size].reshape(shape))
            at[k] += size
        i.data = None
        infos.append(i)
    levels = halved_levels(cnt, top)
    cut = np.cumsum([0] + [t.size for c, t in levels])
    if cut[-1] != edges.size:  # edges don't fit the levels: damaged
        return None
    edges = [edges[a:b].reshape(t.shape) for a, b, (c, t) in zip(cut[:-1], cut[1:], levels)]
    return LoadedMidi(mf, "file", head["G"], infos, levels, head["seconds"], edges)


def saved_list():
    """-> [(MIDI path, index file, bytes)] for every saved index, newest first"""
    from files.play_dense import SAVED_END, leftovers, saved_file
    leftovers(FOLDER)
    out = []
    try:
        names = [n for n in os.listdir(FOLDER) if n.endswith(".npz") and not n.endswith(SAVED_END)]
    except OSError:
        return out
    for n in names:
        f = os.path.join(FOLDER, n)
        try:
            with np.load(f, allow_pickle=False) as z:
                path = json.loads(bytes(z["head"]).decode("utf-8")).get("path", "")
        except Exception:  # damaged: listed under its own file name, so it can be deleted
            path = f
        try:
            size = os.path.getsize(f)
            if os.path.exists(saved_file(f)):  # the read-ahead's size counts too
                size += os.path.getsize(saved_file(f))
            out.append((os.path.getmtime(f), path, f, size))
        except OSError:
            continue
    return [(p, f, s) for _, p, f, s in sorted(out, reverse=True)]


def delete_index(f):
    from files.play_dense import SAVING, declined_file, saved_file
    half = saved_file(f) + ".tmp"  # a read-ahead being written now: its save drops it once the index is gone
    for g in (f, saved_file(f), declined_file(f)) + (() if half in SAVING else (half,)):
        try:
            os.remove(g)
        except OSError:
            pass


def _declined():
    try:
        with open(os.path.join(FOLDER, DECLINED), encoding="utf-8") as fh:
            got = json.load(fh)
        return set(got) if isinstance(got, list) else set()
    except (OSError, ValueError):
        return set()


def offer(lm):
    """lm -> True if a save of its index should be offered (slow file read, no fitting index saved, not declined)"""
    return (lm.mode == "file" and lm.seconds > SLOW_S and not has_index(lm.mf)
            and os.path.normcase(os.path.abspath(lm.path)) not in _declined())


def decline(path):
    """path -> never offer a save for this MIDI again ("Don't ask again")"""
    got = _declined() | {os.path.normcase(os.path.abspath(path))}
    os.makedirs(FOLDER, exist_ok=True)
    write_text(os.path.join(FOLDER, DECLINED), json.dumps(sorted(got)))
