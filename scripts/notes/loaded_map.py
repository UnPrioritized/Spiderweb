"""A loaded MIDI moved by Change visual time signature (PLAN.md 2026-11-14, user picked "visual only until it gets
exported", like Keep timing): the file itself never changes; app.loaded_map says where each of its ticks is SHOWN,
and every reader (drawing, playback, Extract...) moves the file's ticks through map_ticks; Export MIDI writes the
very same moves into the file (midi_scan.rewrite's map). Screen and export must match PIXEL FOR PIXEL (user), so the
one rule here IS rewrite's (and its compiled twin's): anchors exactly, between two anchors the same share of the
way rounded with rint (round half to even), never back onto the anchor before when there's room.

app.loaded_map = a list of LINKS, one per change, oldest first ([] = none); a link = {"n": text, "f": text}: its
anchors (old ticks, strictly rising) and where they go (never falling), each int64 array delta-packed + zlib +
base64 (JSON-safe: undo steps, the project file). A later change's link works on the ticks the earlier ones made
(the chain), so stacked changes are exact without ever merging them. links() turns the texts into arrays
(remembered by text)."""

import base64
import zlib

import numpy as np

from files.midi_scan import MOST_TICK

MOST_ANCHORS = 1 << 24  # anchors a link may hold (16 M = 128 MB a side; a by-sound span gives one a tick)
_known = {}  # text -> array, the last few (undo steps share texts)
_KNOWN_MOST = 64


def pack(a):
    """int64 array -> text (deltas, zlib, base64)."""
    a = np.ascontiguousarray(a, np.int64)
    d = np.diff(a, prepend=np.int64(0)) if len(a) else a
    return base64.b64encode(zlib.compress(d.tobytes(), 6)).decode("ascii")


def unpack(text):
    """pack's text -> int64 array; None when unreadable or too big."""
    got = _known.get(text)
    if got is not None:
        return got
    try:
        raw = base64.b64decode(text.encode("ascii"), validate=True)
        z = zlib.decompressobj()
        data = z.decompress(raw, MOST_ANCHORS * 8 + 1)
        if z.unconsumed_tail or len(data) > MOST_ANCHORS * 8 or len(data) % 8:
            return None
    except (ValueError, zlib.error, UnicodeEncodeError, AttributeError):
        return None
    a = np.cumsum(np.frombuffer(data, np.int64), dtype=np.int64)
    a.flags.writeable = False
    if len(_known) >= _KNOWN_MOST:
        _known.pop(next(iter(_known)))
    _known[text] = a
    return a


def make_link(n, f):
    """anchors (n, f) -> saved link dict."""
    return {"n": pack(n), "f": pack(f)}


def _good(n, f):
    return (n is not None and f is not None and len(n) == len(f) and len(n) >= 1 and int(n[0]) >= 0
            and bool(np.all(n[1:] > n[:-1])) and bool(np.all(f[1:] >= f[:-1])) and int(f[0]) >= 0
            and int(n[-1]) <= MOST_TICK and int(f[-1]) <= MOST_TICK)  # damaged file: no tick past any MIDI's end


def clean(raw):
    """saved loaded_map -> list of good links; a damaged one drops them all (they work only as a chain)."""
    if not isinstance(raw, list):
        return []
    out = []
    for ln in raw:
        if not (isinstance(ln, dict) and isinstance(ln.get("n"), str) and isinstance(ln.get("f"), str)):
            return []
        if not _good(unpack(ln["n"]), unpack(ln["f"])):
            return []
        out.append({"n": ln["n"], "f": ln["f"]})
    return out


_chain = [((), [])]  # last map as (texts, arrays), set in one step: the notes thread reads it too.


def links(saved):
    """app.loaded_map -> [(n, f)] int64 arrays, oldest first; the last map is cached (redraws reuse it)."""
    key = tuple((ln["n"], ln["f"]) for ln in saved or ())
    had, got = _chain[0]
    if had != key:
        got = [(unpack(n), unpack(f)) for n, f in key]
        _chain[0] = (key, got)
    return list(got)


def apply_link(n, f, ticks):
    """ticks through one link, exactly as midi_scan.rewrite (Python and compiled); floats avoid 64-bit wrap."""
    t = np.asarray(ticks, np.int64)
    i = np.maximum(np.searchsorted(n, t, "right") - 1, 0)
    ni, fi = n[i], f[i]
    out = fi + (t - ni)
    j = np.minimum(i + 1, len(n) - 1)
    gd, fd = n[j] - ni, f[j] - fi
    mid = (j > i) & (t > ni) & (gd > 0) & (fd != gd)
    if np.any(mid):
        share = fi + np.rint((t - ni).astype(np.float64) * fd / np.maximum(gd, 1)).astype(np.int64)
        share = np.where(share == fi, fi + np.minimum(fd, 1), share)
        out = np.where(mid, share, out)
    return out


def map_ticks(chain, ticks):
    """file ticks -> shown ticks through every link in turn; scalar in = int out."""
    scalar = np.ndim(ticks) == 0
    t = np.asarray(ticks, np.int64)
    for n, f in chain:
        t = apply_link(n, f, t)
    if scalar:
        return int(t)
    return t


def changed_spans(chain):
    """[(a, b)] shown spans where a link does more than shift ticks; sorted, joined."""
    spans = []
    for k, (n, f) in enumerate(chain):
        gd, fd = np.diff(n), np.diff(f)
        bad = np.flatnonzero(gd != fd)
        if not len(bad):
            continue
        # adjacent rows joined (a by-sound span gives one a tick)
        cut = np.flatnonzero(np.diff(bad) > 1) + 1
        lo = bad[np.concatenate([[0], cut])]
        hi = bad[np.concatenate([cut - 1, [len(bad) - 1]])] + 1
        a, b = f[lo], f[hi]
        for n2, f2 in chain[k + 1:]:
            a, b = apply_link(n2, f2, a), apply_link(n2, f2, b)
        spans += list(zip(a.tolist(), b.tolist()))
    spans.sort()
    out = []
    for a, b in spans:
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def keep_clash(saved, tempo, ppq):
    """saved = links after the change -> {"why": "keep_loaded", "at": beat} or None. Keep timing there can't stay exact
    (tempo isn't whole us a tick); user 2026-11-14: refuse the change, never the export."""
    from notes import tempo as T
    spans = changed_spans(links(saved))
    if not spans:
        return None
    pts = tempo.get("points") or []
    starts = [a for a, _ in spans]
    for i in T.keep_points(pts):
        lo = int(round(pts[i][0] * ppq))
        hi = int(round(pts[i + 1][0] * ppq)) if i + 1 < len(pts) else 1 << 62
        k = int(np.searchsorted(starts, hi, "left")) - 1
        if k >= 0 and spans[k][1] > lo:
            return {"why": "keep_loaded", "at": pts[i][0]}
    return None


def heard(saved, file_tempo):
    """file tempo [(tick, us)] -> as shown: ticks moved, us scaled by the stretch (rounded, so keep_clash refuses Keep
    timing there)."""
    chain = links(saved)
    if not chain or not file_tempo:
        return file_tempo
    t = np.array([x for x, _ in file_tempo], np.int64)
    us = np.array([u for _, u in file_tempo], np.float64)
    for n, f in chain:
        i = np.maximum(np.searchsorted(n, t, "right") - 1, 0)
        j = np.minimum(i + 1, len(n) - 1)
        gd, fd = (n[j] - n[i]).astype(np.float64), (f[j] - f[i]).astype(np.float64)
        scale = np.where((j > i) & (gd > 0) & (fd > 0), gd / np.maximum(fd, 1), 1.0)
        us = us * scale
        t = apply_link(n, f, t)
    out = []
    for x, u in zip(t.tolist(), np.rint(us).astype(np.int64).tolist()):
        u = max(1, min(u, 0xFFFFFF))
        if out and out[-1][0] == x:
            out[-1] = (x, u)
        elif not out or out[-1][1] != u:
            out.append((x, u))
    return out


FIT_ROUNDS = 6


def link_of(pl, ppq, ticks=None, pairs=None):
    """Rebar plan (after tempo_of) -> one link over the loaded MIDI's shown ticks. ticks: note starts / ends that must
    land where the plan puts them; extra anchors where the run's rule misses one. pairs: (starts, ends) of loaded notes;
    an end that would land on its start's tick goes one tick later when the room allows."""
    link = _link_of(pl, ppq)
    if ticks is None or not len(ticks):
        return link
    from notes.rebar import map_ticks as plan_ticks
    n, f = unpack(link["n"]), unpack(link["f"])
    t = np.asarray(ticks, np.int64)
    if pairs is not None and len(pairs[0]):
        t = np.concatenate([t, pairs[0], pairs[1]])
    t = np.unique(t)
    want = np.maximum.accumulate(np.asarray(plan_ticks(pl, t, ppq), np.int64))
    if pairs is not None and len(pairs[0]):
        want = _ends_kept(t, want, pairs, n, f)
    for k in range(FIT_ROUNDS + 1):
        miss = apply_link(n, f, t) != want
        if not miss.any():
            break
        if k == FIT_ROUNDS:  # still bending after the last round: every note gets an anchor.
            miss[:] = True
        nn = np.concatenate([t[miss], n])  # a missed note's own place wins on its tick.
        ff = np.concatenate([want[miss], f])
        prio = np.concatenate([np.zeros(int(miss.sum())), np.ones(len(n))])
        order = np.lexsort((prio, nn))
        n, f = _rising(*_firsts(nn[order], ff[order]))
    return make_link(n, f)


def _ends_kept(t, want, pairs, n, f):
    """want with each short note end moved one tick past its start, where the room after it allows."""
    s, e = np.asarray(pairs[0], np.int64), np.asarray(pairs[1], np.int64)
    ok = e > s
    s, e = s[ok], e[ok]
    if not len(s):
        return want
    i, j = np.searchsorted(t, s), np.searchsorted(t, e)
    ws = want[i]
    short = want[j] <= ws
    if not short.any():
        return want
    j, goal = j[short], ws[short] + 1
    room = np.where(j + 1 < len(t), want[np.minimum(j + 1, len(t) - 1)], np.iinfo(np.int64).max)
    k = np.searchsorted(n, t[j], "right")  # the link's next anchor after that end (bars' end, a run start).
    room = np.minimum(room, np.where(k < len(n), f[np.minimum(k, len(n) - 1)], np.iinfo(np.int64).max))
    fit = goal <= room
    if not fit.any():
        return want
    want = want.copy()
    np.maximum.at(want, j[fit], goal[fit])
    return np.maximum.accumulate(want)


def _link_of(pl, ppq):
    from notes.rebar import map_ticks as plan_ticks
    rn = [0] + [round(r[0] * ppq) for r in pl["runs"]] + [round(pl["b"] * ppq)]
    rf = [0] + [round(r[2] * ppq) for r in pl["runs"]] + [round(pl["new_b"] * ppq)]
    base_n, base_f = _rising(*_firsts(np.array(rn, np.int64), np.array(rf, np.int64)))
    extra = []
    for lo, hi in pl.get("sound_spans") or ():  # a ramp placed by sound: every tick its own anchor.
        if hi > lo:
            extra.append(np.arange(int(lo), int(hi), dtype=np.int64))
    dm = pl.get("dense_map")
    keys = np.asarray(dm[0], np.int64) if dm else np.zeros(0, np.int64)
    if extra or len(keys):
        own = np.unique(np.concatenate(extra + [keys]))
        own_f = np.asarray(plan_ticks(pl, own, ppq), np.int64)
        near = np.setdiff1d(np.concatenate([keys - 1, keys + 1]), np.concatenate([own, base_n]))
        near = near[near >= 0]
        near_f = apply_link(base_n, base_f, near)
        n = np.concatenate([base_n, own, near])
        f = np.concatenate([base_f, own_f, near_f])
        # on one tick, the dense / by-sound place wins over the run's rule.
        prio = np.concatenate([np.zeros(len(base_n)), np.full(len(own), 2), np.ones(len(near))])
        order = np.lexsort((-prio, n))
        base_n, base_f = _rising(*_firsts(n[order], f[order]))
    return make_link(base_n, base_f)


def _firsts(n, f):
    """sorted anchors, one per tick (the first of each)."""
    first = np.concatenate([[True], n[1:] != n[:-1]])
    return n[first], f[first]


def _rising(n, f):
    """anchors kept never falling (rounding can't put a later tick before an earlier one)."""
    return n, np.maximum.accumulate(f)


def is_shift(n, f):
    """True when the link moves nothing."""
    return bool(np.all(np.diff(n) == np.diff(f))) and int(f[0]) == int(n[0])


def add(saved, link):
    """saved links + one more -> new list (undo keeps the old); a link that moves nothing adds nothing."""
    n, f = unpack(link["n"]), unpack(link["f"])
    if is_shift(n, f):
        return list(saved or [])
    return list(saved or []) + [link]


def scaled(saved, old_ppq, new_ppq):
    """links at another PPQ: every anchor and move x new / old; None when one doesn't land on a whole tick."""
    out = []
    for n, f in links(saved):
        if n is None or f is None:
            return None
        if max(int(n[-1]), int(f[-1])) * new_ppq // old_ppq > MOST_TICK:  # past any MIDI's ticks: can't follow.
            return None
        moved = []
        for a in (n, f):  # x new / old via divmod: n * new could pass 64 bits far out (garbage anchors).
            q, r = np.divmod(a, old_ppq)
            r = r * new_ppq
            if np.any(r % old_ppq):
                return None
            moved.append(q * new_ppq + r // old_ppq)
        out.append(make_link(*moved))
    return out


def export_bp(saved, keep_bp=None, ticks=None, loose=None):
    """Map for midi_scan.rewrite (Retime.bp): file ticks -> written ticks; None = none. keep_bp: Keep timing's map;
    ticks: note starts / ends; loose: CC ticks. Stacked links / Keep timing on top: anchors at every given tick, so
    notes and CCs land exactly where shown."""
    chain = links(saved)
    if not chain:
        return keep_bp
    if len(chain) == 1 and keep_bp is None:
        return chain[0]
    parts = [chain[0][0]]
    for a in (ticks, loose):
        if a is not None and len(a):
            parts.append(np.asarray(a, np.int64))
    x = np.unique(np.concatenate(parts))
    x = x[x >= 0]
    y = map_ticks(chain, x)
    if keep_bp is not None:
        y = apply_link(np.asarray(keep_bp[0], np.int64), np.asarray(keep_bp[1], np.int64), y)
    return x, np.maximum.accumulate(y)
