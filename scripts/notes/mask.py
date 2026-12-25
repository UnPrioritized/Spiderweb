"""Masks (user, 2026-10-12): a shape drawn with the toolbar's Mask tick shows a note pattern through it.

A mask is a PREVIEW only: the shapes under it stay whole and keep sounding; the piano roll draws their notes outside
the mask as faint ghost notes. Every shape a mask touches is covered (not other masks: a mask is never masked).
Its area, on each key row, comes from its own notes:
  Fill / Spam custom shapes   the whole inside (the rows its Fill notes cover)
  other closed shapes         "inside" (default): between its own notes, inside its outline (as the cookie cutter:
                              the pattern never overlaps them), plus the band below when the thickness isn't 0
  "line" / open lines         a band round its notes
The band is a round brush `size` keys across, measured in the shape's own proportions (`k` beats per key, the screen's
when it became a mask), so a circle gets an even ring whatever the zoom later (user).
Invert = the other way round: the pattern shows everywhere but there (a hole). While its own notes sound (a border),
the pattern never overlaps them (user), inverted or not. A note across the edge is cut exactly
there and every piece kept, however short (user: dropping short pieces made long notes vanish while short ones showed).
sh["mask"] = {"size": keys, "k": beats per key, "invert": bool, "own": bool (its own notes sound, a border; False =
silent, only its line shows), "show": "inside" / "line" (missing = inside for closed shapes), and in a group (right-click
Combine masks, user): "group": number, "mode": "add" / "subtract" / "intersect", "colour": the group's line colour}.
A group's members are worked through in the Shapes list's order, top first; the first always adds (user, like After
Effects); Apply on any member = the whole group. A group left with one member = a mask on its own."""

import math
import random

import numpy as np

from notes.mould import mould_rows

MASK_DEFAULTS = {"size": 2.0, "k": 0.0625, "invert": False, "own": True}
MOST_SIZE = 127.0  # thickness box's top, in keys
SOLID = ("fill", "spam")
SHOWS = ("inside", "line")
MODES = ("add", "subtract", "intersect")
GROUP_COLOURS = 6  # look.MASK_GROUPS; groups may share one (user)
OFF = 1 << 40  # row * ROW + tick + OFF: one sorted list for all key rows
ROW = 1 << 42


THICKNESS = ("size",)  # what a new mask copies from the last: never Invert / own (user)


def is_mask(sh):
    return bool(sh.get("mask"))


def can_mask(sh):
    """Can sh become a mask? Not Hz bass boxes (user)."""
    return not sh.get("hz")


def pinned_slots(sh, mode):
    """Keeps its channel slots: a picture, own_slots True, or a list in mode auto (user 2026-10-12: colours swapped once
    moved)."""
    if "picture" in sh:
        return True
    o = sh.get("own_slots")
    if o is True:
        return True
    return isinstance(o, list) and mode == "auto"


SKIP10 = [c for c in range(16) if c != 9]  # channels when channel 10 is skipped (engine.CHANNELS)


def slot_rule(sh):
    """True: channel 10 used, False: skipped, None: project's now. From a picture's Use channel 10, else
    sh["slots10"]."""
    if "picture" in sh:
        return sh["picture"]["set"].get("use10", False) is True
    got = sh.get("slots10")
    return got if isinstance(got, bool) else None


def as_used(tracks, rule, use10):
    """Tracks moved to the same channel of 16 when channel 10 is now used and was skipped when made."""
    if rule is not False or not use10 or tracks is None:
        return tracks
    t = np.asarray(tracks, np.int64)
    return t // 15 * 16 + np.array(SKIP10, np.int64)[t % 15]


def slot_pal(pal, rule, use10):
    """Picture palette, colour k moved to the slot as_used gives track k."""
    if not pal or rule is not False or not use10:
        return pal
    out = ["C0C0C0"] * 16
    for k, h in enumerate(pal[:15]):
        out[SKIP10[k]] = h
    return out


def picture_like(sh):
    """Painted in picture colours: a picture, or notes copied from one."""
    return "picture" in sh or "picture_notes" in sh


def is_solid(sh):
    """True for a Fill / Spam custom shape that shows its whole inside."""
    return sh["kind"] == "custom" and sh.get("fill") in SOLID and "notes" not in sh


def silent(sh):
    """Mask whose own notes stay silent (a pure cutter)."""
    return is_mask(sh) and not sh["mask"].get("own", True)


def clean_mask(m):
    """Valid sh["mask"] from a file; None if not a mask."""
    if not isinstance(m, dict):
        return None
    try:
        if "size" not in m and "keys" in m:  # old files' keys + beats sideways: converted to size and k
            keys, beats = float(m["keys"]), float(m.get("beats", 0))
            m = dict(m, size=keys, k=beats / keys if keys > 0 and beats > 0 else MASK_DEFAULTS["k"])
        size = float(m.get("size", MASK_DEFAULTS["size"]))
        k = float(m.get("k", MASK_DEFAULTS["k"]))
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(size) and math.isfinite(k)):
        return None
    out = {"size": min(MOST_SIZE, max(0.0, size)), "k": min(1e4, max(1e-6, k)), "invert": m.get("invert") is True,
           "own": m.get("own") is not False}
    if m.get("show") in SHOWS:
        out["show"] = m["show"]
    g, c = m.get("group"), m.get("colour")
    if isinstance(g, (int, float)) and not isinstance(g, bool) and math.isfinite(g) and g == int(g) and 0 < g < 1e9:
        out["group"] = int(g)
        out["mode"] = m["mode"] if m.get("mode") in MODES else "add"
        ok = isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) and c == int(c)
        out["colour"] = int(c) % GROUP_COLOURS if ok else 0
    return out


def mask_units(shapes):
    """Lists of shape numbers: one per group (members top first) or lone mask."""
    units, groups = [], {}
    for i, sh in enumerate(shapes):
        if is_mask(sh):
            g = sh["mask"].get("group")
            if g is None:
                units.append([i])
            elif g in groups:
                groups[g].append(i)
            else:
                groups[g] = [i]
                units.append(groups[g])
    return units


GROUP_KEYS = ("group", "mode", "colour")


def new_group_id(shapes):
    """Random group number no mask here uses, never reused later or elsewhere (a pasted mask joins its own group if it's
    still there)."""
    used = {sh["mask"].get("group") for sh in shapes if is_mask(sh)}
    while True:
        g = random.randrange(1, 10 ** 9)
        if g not in used:
            return g


def tidy_groups(shapes):
    """Drops group settings from a lone mask; a group's first member becomes Add. True if anything changed."""
    changed = False
    for u in mask_units(shapes):
        m = shapes[u[0]]["mask"]
        if "group" not in m:
            continue
        if len(u) == 1:
            shapes[u[0]]["mask"] = {k: v for k, v in m.items() if k not in GROUP_KEYS}
            changed = True
        elif m.get("mode", "add") != "add":
            shapes[u[0]]["mask"] = dict(m, mode="add")
            changed = True
    return changed


def same_mask(a, b):
    """Two masks alike apart from their groups (Join / merge keep the first's)."""
    return {k: v for k, v in a.items() if k not in GROUP_KEYS} == {k: v for k, v in b.items() if k not in GROUP_KEYS}


def unit_of(units, i):
    return next((u for u in units if i in u), None)


def loops_of(sh):
    """Outline loops (beat, key arrays) of a closed shape; [] for an open line."""
    from notes.slice import cutter_loops
    return cutter_loops(sh)


def shows_inside(sh):
    """True if a closed shape's mask shows its inside (show not "line")."""
    show = sh["mask"].get("show")
    return show != "line" and bool(loops_of(sh))


def area_source(sh):
    """Shape whose notes give the area: Fill / Spam as plain Fill, else sh itself."""
    if not is_solid(sh):
        return sh
    out = {k: v for k, v in sh.items() if k not in ("fx", "glue", "sustain", "subtract", "extend", "cycle", "edge", "areas",
                                                    "order", "off")}
    out["fill"] = "fill"
    return out


def merged(starts, ends):
    """Sorted spans joined where they touch or overlap: (starts, ends)."""
    if not len(starts):
        return starts, ends
    order = np.argsort(starts, kind="stable")
    a, b = starts[order], ends[order]
    reach = np.maximum.accumulate(b)
    new = np.ones(len(a), bool)
    new[1:] = a[1:] > reach[:-1]
    first = np.flatnonzero(new)
    last = np.append(first[1:], len(a)) - 1
    return a[first], reach[last]


def minus(a, b, c, d):
    """Spans (a, b) with spans (c, d) taken out: (starts, ends)."""
    if not len(c) or not len(a):
        return a, b
    pos = np.concatenate([a, b, c, d])
    ones_a, ones_c = np.ones(len(a), np.int64), np.ones(len(c), np.int64)
    ins = np.concatenate([ones_a, -ones_a, ones_c * 0, ones_c * 0])  # +1 at a start, -1 at an end
    out = np.concatenate([ones_a * 0, ones_a * 0, ones_c, -ones_c])  # the spans (c, d) taken out
    order = np.argsort(pos, kind="stable")
    pos, ins, out = pos[order], np.cumsum(ins[order]), np.cumsum(out[order])
    last = np.append(pos[1:] != pos[:-1], True)  # count after the last change at each spot
    pos, ins, out = pos[last], ins[last], out[last]
    keep = (ins[:-1] > 0) & (out[:-1] == 0)
    return merged(pos[:-1][keep], pos[1:][keep])


def area(notes, size, tpk, nkeys, band=True, gaps=()):
    """Coded spans (starts, ends) of the notes, widened by a round brush of size keys if band; gaps: extra [key, from,
    to] spans."""
    notes = np.asarray(notes, np.int64)
    parts_a, parts_b = [], []
    if len(gaps):
        g = np.asarray(gaps, np.int64)
        ok = (g[:, 0] >= 0) & (g[:, 0] < nkeys)
        parts_a.append(g[ok, 0] * ROW + g[ok, 1] + OFF)
        parts_b.append(g[ok, 0] * ROW + g[ok, 2] + OFF)
    if band and len(notes):
        # runs first: far fewer spans to widen, same area
        a, b = merged(notes[:, 2] * ROW + notes[:, 0] + OFF, notes[:, 2] * ROW + notes[:, 1] + OFF)
        k = (a - OFF) // ROW
        s, e = a - OFF - k * ROW, b - OFF - k * ROW
        r = size / 2
        for dk in range(-int(math.floor(r + 1e-9)), int(math.floor(r + 1e-9)) + 1):
            # rows further off reach less far sideways
            reach = int(round(tpk * math.sqrt(max(0.0, r * r - dk * dk))))
            row = k + dk
            ok = (row >= 0) & (row < nkeys)
            parts_a.append(row[ok] * ROW + s[ok] - reach + OFF)
            parts_b.append(row[ok] * ROW + e[ok] + reach + OFF)
    if not parts_a:
        z = np.zeros(0, np.int64)
        return z, z
    return merged(np.concatenate(parts_a), np.concatenate(parts_b))


def kept_parts(notes, a, b, invert):
    """(hit, note rows, part starts, part ends) for the notes the area (a, b) touches; every piece kept, however short
    (user)."""
    notes = np.asarray(notes)
    n = len(notes)
    if not n or not len(a):
        z = np.zeros(0, np.int64)
        return np.zeros(n, bool), z, z, z
    s, e, k = notes[:, 0].astype(np.int64), notes[:, 1].astype(np.int64), notes[:, 2].astype(np.int64)
    base = k * ROW + OFF
    lo = np.searchsorted(b, base + s, "right")  # first span ending after the note starts
    hi = np.searchsorted(a, base + e, "left")  # past the last span starting before the note ends
    c = np.maximum(hi - lo, 0)
    hit = c > 0
    per = c + 1 if invert else c  # inverted: pieces between the spans, one more than them
    idx = np.repeat(np.arange(n), per)
    j = np.arange(int(per.sum())) - np.repeat(np.cumsum(per) - per, per)
    at = lo[idx] + j
    if invert:
        start = np.where(j == 0, s[idx], b[np.clip(at - 1, 0, len(b) - 1)] - base[idx])
        end = np.where(j == c[idx], e[idx], a[np.clip(at, 0, len(a) - 1)] - base[idx])
    else:
        start, end = a[at] - base[idx], b[at] - base[idx]
    ps, pe = np.maximum(start, s[idx]), np.minimum(end, e[idx])
    keep = pe > ps
    return hit, idx[keep], ps[keep], pe[keep]


_areas = {}
_room = [16]  # areas kept; mask_view makes it room for every mask


def mask_area(sh, ppq, nkeys, notes_of):
    """Area and reach, each (starts, ends); cached. Reach = the area before its own notes are cut out (which shapes it
    covers). notes_of(shape) gives its notes."""
    return mask_parts(sh, ppq, nkeys, notes_of)[:4]


def own_area(sh, ppq, nkeys, notes_of):
    """Spans of its own sounding notes the pattern never overlaps; empty if none."""
    return mask_parts(sh, ppq, nkeys, notes_of)[4:]


def mask_parts(sh, ppq, nkeys, notes_of):
    from notes.engine import shape_key
    m = sh["mask"]
    src = area_source(sh)
    key = (shape_key(src), ppq, nkeys)  # cache key: notes as strings, quick even for big pastes
    got = _areas.pop(key, None)
    if got is not None:
        _areas[key] = got  # moved to the end: kept longest
    else:
        while len(_areas) > _room[0]:  # oldest go first; big areas run to many MB
            _areas.pop(next(iter(_areas)))
        notes = notes_of(src)
        tpk = m["k"] * ppq
        if is_solid(sh):  # Fill / Spam: its notes are the inside
            got = area(notes, 0, 0, nkeys)
        elif shows_inside(sh):  # between its notes, inside the outline; widened outwards by the thickness
            gaps = [[k, round(b0 * ppq), round(b1 * ppq)] for k, b0, b1 in
                    mould_rows(np.asarray(notes)[:, :3], loops_of(sh), ppq)] if len(notes) else []
            got = area(notes, m["size"], tpk, nkeys, band=m["size"] > 0, gaps=gaps)
        else:
            got = area(notes, m["size"], tpk, nkeys)
        reach = got
        own = area((), 0, 0, nkeys)
        if m["own"] and not is_solid(sh) and len(notes):
            # sounding own notes: the pattern never overlaps them, whatever the thickness or gate (user)
            own = area(notes, 0, 0, nkeys)
            got = joined(got, own) if m["invert"] else minus(*got, *own)
        got = _areas[key] = got + reach + own
    return got


def joined(x, y):
    """Spans in x or y."""
    return merged(np.concatenate([x[0], y[0]]), np.concatenate([x[1], y[1]]))


def common(x, y):
    """Spans in both x and y."""
    return minus(*x, *minus(*x, *y))


def _mode(m):
    """(mode, Invert) a member joins its unit with: Subtract = Intersect with Invert flipped; no group = Intersect."""
    mode, nx = m.get("mode", "add") if "group" in m else "intersect", m["invert"]
    return ("intersect", not nx) if mode == "subtract" else (mode, nx)


def _with(cur, neg, x, nx, mode):
    """(spans, neg) after joining x by mode; neg = everything but the spans."""
    if mode == "add":
        if not neg and not nx:
            return joined(cur, x), False
        if neg and nx:  # not a or not b = not (a and b)
            return common(cur, x), True
        if neg:  # not a or b = not (a - b)
            return minus(*cur, *x), True
        return minus(*x, *cur), True  # a or not b = not (b - a)
    if not neg and not nx:
        return common(cur, x), False
    if neg and nx:  # not a and not b = not (a or b)
        return joined(cur, x), True
    if neg:  # not a and b = b - a
        return minus(*x, *cur), False
    return minus(*cur, *x), False


def is_hole(shapes, unit):
    """True if the unit shows everything but its area (Invert, or its group's modes)."""
    neg = shapes[unit[0]]["mask"]["invert"]
    for i in unit[1:]:
        mode, nx = _mode(shapes[i]["mask"])
        neg = (neg or nx) if mode == "add" else (neg and nx)
    return neg


def unit_area(shapes, unit, ppq, nkeys, notes_of):
    """Area of a unit: (starts, ends, reach starts, reach ends, inverted); the first adds (user). Holes joined by
    worked_units are each worked out, then cut together as Intersect."""
    first = shapes[unit[0]]
    if len(unit) == 1:
        a, b, ra, rb = mask_area(first, ppq, nkeys, notes_of)
        return a, b, ra, rb, first["mask"]["invert"]
    parts = {}
    for i in unit:  # group members together; a mask in no group alone
        g = shapes[i]["mask"].get("group")
        parts.setdefault(("g", g) if g is not None else ("m", i), []).append(i)
    cur = neg = reach = own = None
    for part in parts.values():
        x, nx, r, o = _part_area(shapes, part, ppq, nkeys, notes_of)
        if cur is None:
            cur, neg, reach, own = x, nx, r, o
        else:
            cur, neg = _with(cur, neg, x, nx, "intersect")
            reach, own = joined(reach, r), joined(own, o)
    cur = joined(cur, own) if neg else minus(*cur, *own)
    return cur[0], cur[1], reach[0], reach[1], neg


def _part_area(shapes, unit, ppq, nkeys, notes_of):
    """One group's or lone mask's (spans, inverted, reach, own spans) for unit_area."""
    first = shapes[unit[0]]
    a, b, ra, rb = mask_area(first, ppq, nkeys, notes_of)
    cur, neg, reach = (a, b), first["mask"]["invert"], (ra, rb)
    own = own_area(first, ppq, nkeys, notes_of)
    for i in unit[1:]:
        sh = shapes[i]
        a, b, ra, rb = mask_area(sh, ppq, nkeys, notes_of)
        reach, own = joined(reach, (ra, rb)), joined(own, own_area(sh, ppq, nkeys, notes_of))
        mode, nx = _mode(sh["mask"])
        cur, neg = _with(cur, neg, (a, b), nx, mode)
    return cur, neg, reach, own


def reach_box(sh, ppq, nkeys, notes_of):
    """Box round a mask's reach: (lowest key, highest key, first tick, last tick); None if empty."""
    ra, rb = mask_area(sh, ppq, nkeys, notes_of)[2:]
    if not len(ra):
        return None
    rows = (ra - OFF) // ROW
    return int(rows.min()), int(rows.max()), int((ra - OFF - rows * ROW).min()), int((rb - OFF - rows * ROW).max())


def free_colour(shapes, members, ppq, nkeys, notes_of):
    """First colour no overlapping group uses (user); all taken: the least used there."""
    def boxes(idx):
        return [b for b in (reach_box(shapes[i], ppq, nkeys, notes_of) for i in idx) if b]

    mine, used = boxes(members), []
    for u in mask_units(shapes):
        rest = [i for i in u if i not in members]  # the group as it stays once these members leave
        if len(rest) > 1 and any(x[0] <= y[1] and y[0] <= x[1] and x[2] < y[3] and y[2] < x[3]
                                 for x in mine for y in boxes(rest)):
            used.append(shapes[rest[0]]["mask"].get("colour", 0))
    return next((c for c in range(GROUP_COLOURS) if c not in used),
                min(range(GROUP_COLOURS), key=used.count))


def unmasked(rendered, shapes):
    """Rendered rows a mask can cover: not the masks' own (a mask is never masked)."""
    return rendered[~np.isin(rendered[:, 5], [i for i, sh in enumerate(shapes) if is_mask(sh)])]


def unit_shown(notes, shapes, unit, ppq, nkeys, notes_of, lookup=None):
    """Notes the unit shows (as shown_in); Apply mask makes exactly these."""
    return shown_in(notes, unit_area(shapes, unit, ppq, nkeys, notes_of), lookup)


class Lookup:
    """Rendered notes indexed by key row and by shape, each sorted on first use."""

    def __init__(self, notes):
        self.notes, self._by = notes, {}

    def _sorted(self, col):
        """(row numbers sorted by column col, where each value starts); None if any value is negative."""
        if col not in self._by:
            v = self.notes[:, col]
            got = None
            if v.min() >= 0:
                small = v.astype(np.uint16) if v.max() < 1 << 16 else v  # 16-bit values: stable sort runs as radix
                got = np.argsort(small, kind="stable"), np.concatenate([[0], np.cumsum(np.bincount(v))])
            self._by[col] = got
        return self._by[col]

    def near(self, lo_k, hi_k, lo_t, hi_t):
        """Rows of notes on keys lo_k..hi_k sounding between lo_t and hi_t, in order."""
        got = self._sorted(2)
        notes = self.notes
        if got is None:
            return np.flatnonzero((notes[:, 2] >= lo_k) & (notes[:, 2] <= hi_k) & (notes[:, 1] > lo_t)
                                  & (notes[:, 0] < hi_t))
        order, starts = got
        lo_k, hi_k = max(int(lo_k), 0), min(int(hi_k), len(starts) - 2)
        if lo_k > hi_k:
            return np.zeros(0, np.int64)
        rows = order[starts[lo_k]:starts[hi_k + 1]]
        return np.sort(rows[(notes[rows, 1] > lo_t) & (notes[rows, 0] < hi_t)])

    def of(self, owners):
        """Rows of the notes of these shapes, sorted."""
        got = self._sorted(5)
        if got is None:
            return np.flatnonzero(np.isin(self.notes[:, 5], owners))
        order, starts = got
        return np.sort(np.concatenate([order[starts[o]:starts[o + 1]] for o in owners.tolist()
                                       if o < len(starts) - 1] or [np.zeros(0, np.int64)]))


def covers(notes, ra, rb, lookup=None, rows_too=False):
    """Sorted shape numbers a reach (ra, rb) covers; rows_too: also the note rows looked at."""
    none = np.zeros(0, np.int64)
    if not len(ra) or not len(notes):
        return (none, none) if rows_too else none
    # only notes near the reach are checked closely
    rows = (ra - OFF) // ROW
    lo_t, hi_t = int((ra - OFF - rows * ROW).min()), int((rb - OFF - rows * ROW).max())
    if lookup is None:
        near = np.flatnonzero((notes[:, 2] >= rows.min()) & (notes[:, 2] <= rows.max()) & (notes[:, 1] > lo_t)
                              & (notes[:, 0] < hi_t))
    else:
        near = lookup.near(rows.min(), rows.max(), lo_t, hi_t)
    hit = kept_parts(notes[near], ra, rb, False)[0]  # notes touching the reach
    mine = np.unique(notes[near[hit], 5]) if hit.any() else none
    return (mine, near) if rows_too else mine


def worked_units(shapes, notes, ppq, nkeys, notes_of, lookup=None, known=None):
    """mask_units, with holes sharing a covered shape joined into one unit (user 2026-10-16); known: cache of covers,
    filled in."""
    from notes.engine import shape_key
    units = mask_units(shapes)
    holes = [n for n, u in enumerate(units) if is_hole(shapes, u)]
    if len(holes) < 2:
        return units
    parent = {n: n for n in holes}

    def root(n):
        while parent[n] != n:
            parent[n] = n = parent[parent[n]]
        return n
    owner = {}  # covered shape -> first hole over it
    for n in holes:
        for i in units[n]:
            key = (shape_key(shapes[i]), ppq, nkeys)
            got = None if known is None else known.get(key)
            if got is None:
                got = covers(notes, *mask_area(shapes[i], ppq, nkeys, notes_of)[2:], lookup)
                if known is not None:
                    known[key] = got
            for o in got.tolist():
                if o in owner:
                    parent[root(n)] = root(owner[o])
                else:
                    owner[o] = n
    joined_up = {}
    for n in holes:
        joined_up.setdefault(root(n), []).append(n)
    out = []
    for n, u in enumerate(units):
        if n in parent:
            together = joined_up[root(n)]
            if together[0] == n:  # once, at the unit's first member
                out.append(sorted(i for m in together for i in units[m]))
        else:
            out.append(u)
    return out


def shown_in(notes, got, lookup=None):
    """What an area shows of notes: (shapes covered, rows shown, start and end trimmed)."""
    none = np.zeros(0, np.int64), notes[:0]
    a, b, ra, rb, invert = got
    mine, near = covers(notes, ra, rb, lookup, rows_too=True)
    if not len(mine):
        return none
    if invert:  # inverted: every note of the touched shapes
        near = np.flatnonzero(np.isin(notes[:, 5], mine)) if lookup is None else lookup.of(mine)
    _, idx, ps, pe = kept_parts(notes[near], a, b, invert)
    got = notes[near[idx]].copy()
    got[:, 0], got[:, 1] = ps, pe
    return mine, got


_shown = {"notes": None, "units": {}, "covers": {}, "joined": []}  # last mask_view run's state


def mask_joined():
    """Units of more than one mask at mask_view's last run."""
    return _shown["joined"]


def _same_notes(notes):
    """Whether notes match mask_view's last run."""
    was = _shown["notes"]
    return was is not None and was.shape == notes.shape and np.array_equal(was, notes)


def worked_now(shapes, notes, ppq, nkeys, notes_of):
    """(worked_units, shown(unit)) for Apply mask; reuses mask_view's last work while notes are unchanged."""
    from notes.engine import shape_key
    same = _same_notes(notes)
    lookup = Lookup(notes)
    last = _shown["units"] if same else {}
    units = worked_units(shapes, notes, ppq, nkeys, notes_of, lookup, dict(_shown["covers"]) if same else {})

    def shown(unit):
        key = (tuple(shape_key(shapes[i]) for i in unit), ppq, nkeys)
        return last.get(key) or unit_shown(notes, shapes, unit, ppq, nkeys, notes_of, lookup)
    return units, shown


def mask_view(rendered, shapes, ppq, nkeys, notes_of, pattern=None, faint=True):
    """Rows as drawn with the masks: (rows, covered shapes); pattern = notes without the masks' own."""
    units = mask_units(shapes)
    _room[0] = max(16, 2 * sum(map(len, units)))
    if not units or not len(rendered):
        _shown.update(notes=None, units={}, covers={}, joined=[])  # not kept: many MB
        return rendered, set()
    from notes.engine import shape_key
    owner = rendered[:, 5]
    notes = unmasked(rendered if pattern is None else pattern, shapes)
    covered, parts = set(), []
    lookup = Lookup(notes) if len(units) > 1 else None  # sorting once costs about one mask's pass
    # only changed masks are worked out again
    same = _same_notes(notes)
    last = _shown["units"] if same else {}
    keys = {shape_key(shapes[i]) for u in units for i in u}  # covered shapes of holes; only for masks still here
    known = {k: v for k, v in _shown.get("covers", {}).items() if k[0] in keys} if same else {}
    units = worked_units(shapes, notes, ppq, nkeys, notes_of, lookup, known)
    shown = {}
    for unit in units:
        key = (tuple(shape_key(shapes[i]) for i in unit), ppq, nkeys)
        mine, got = shown[key] = last.get(key) or unit_shown(notes, shapes, unit, ppq, nkeys, notes_of, lookup)
        if len(mine):
            covered.update(mine.tolist())
            parts.append(got)
    _shown.update(notes=notes, units=shown, covers=known, joined=[u for u in units if len(u) > 1])
    if not covered:
        return rendered, set()
    under = np.isin(owner, list(covered))
    if not faint:
        return np.concatenate([rendered[~under]] + parts), covered
    ghosts = rendered[under].copy()
    ghosts[:, 3] = -1
    return np.concatenate([rendered[~under], ghosts] + parts), covered
