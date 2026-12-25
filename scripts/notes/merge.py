"""Gate sensitive merge (user, 2026-10-08, first try: plain notes): two shapes' notes become one. The shape that
stays keeps its notes; each key row of the other one slides sideways in time on its own until its notes meet the
staying shape's note on that key (gate end = next start), lengths kept. Rows with no note of the staying shape on
their key ("leftovers") slide by the smallest slide a row made and are handed back apart (user: their own shape,
to delete or keep).

"Keep shapes separate" (the merge window's tick, user 2026-10-19; any number of shapes): the others stay as they are,
the one that moves becomes fixed notes remembering the shape it was (sh["unmerge"]): Split gives it back
(unmerged); its leftovers are a "Merge leftovers" shape of their own. Also up / down (up_down_plan)."""

import copy
import json
import math

import numpy as np

from files.speed import key_sort, loops


def comes_from_left(stay, slide):
    """True if slide's middle time is before stay's."""
    return np.asarray(slide)[:, :2].mean() < np.asarray(stay)[:, :2].mean()


def _rows(p):
    """p as an int64 2-D array (an empty one has 4 columns)."""
    a = np.asarray(p, np.int64)
    if a.ndim == 2:
        return a
    return a.reshape(len(a), -1) if a.size else a.reshape(0, 4)


def gate_merge(stay, slide, from_left=None, rest_slides=True):
    """Returns (stay + met rows, leftover rows), or None if no row meets. Rows meet the staying shape's outer edge on
    from_left's side (None: the slide's middle side), even inside a hollow shape. rest_slides: leftovers slide by the
    smallest slide."""
    got = _merge(stay, slide, from_left, rest_slides)
    return got and got[:2]


def _merge(stay, slide, from_left, rest_slides=True):
    """Returns (out, rest, smallest slide, shift after tick 0, {key: slide}, room); a list of stays is per shape,
    skipping shapes wholly behind a row."""
    shapes = None
    if isinstance(stay, list):
        shapes = []
        for s in stay:
            s = _rows(s)
            s = s[np.argsort(s[:, 2], kind="stable")]
            shapes.append((s, s[:, 2]))
        stay = np.concatenate([s for s, _ in shapes]) if shapes else np.zeros((0, 4), np.int64)
    stay = np.asarray(stay, np.int64)
    moved = np.array(slide, np.int64, copy=True)
    if not len(stay) or not len(moved):
        return None
    if from_left is None:
        from_left = comes_from_left(stay, moved)
    met = np.zeros(len(moved), bool)
    shifts, by_key, room = [], {}, True
    for key in np.unique(moved[:, 2]):
        rows = moved[:, 2] == key
        behind = []
        if shapes is None:
            here = stay[stay[:, 2] == key]
        else:
            got = []
            for s, keys in shapes:
                h = s[np.searchsorted(keys, key):np.searchsorted(keys, key, "right")]
                if len(h) and (h[:, 1].max() > moved[rows, 0].min() if from_left
                               else h[:, 0].min() < moved[rows, 1].max()):
                    got.append(h)
                elif len(h):
                    behind.append(h)
            here = np.concatenate(got) if got else stay[:0]
        if not len(here):
            continue
        if from_left:
            shift = here[:, 0].min() - moved[rows, 1].max()
        else:
            shift = here[:, 1].max() - moved[rows, 0].min()
        if behind:  # room: a slide must not pass through a shape skipped as wholly behind.
            b = np.concatenate(behind)
            room = room and bool(moved[rows, 0].min() + shift >= b[:, 1].max() if from_left
                                 else moved[rows, 1].max() + shift <= b[:, 0].min())
        moved[rows, :2] += shift
        met |= rows
        shifts.append(int(shift))
        by_key[int(key)] = int(shift)
    if not shifts:
        return None
    least = min(shifts, key=abs)
    if rest_slides:
        moved[~met, :2] += least
    out, rest = np.concatenate([stay, moved[met]]), moved[~met]
    first = min(out[:, 0].min(), rest[:, 0].min() if len(rest) else 0)
    # Keep notes made there: notes before beat 0 stay, so only further-early slides shift all.
    was = min(0, int(stay[:, 0].min()), int(np.asarray(slide, np.int64)[:, 0].min()))
    late = max(0, was - int(first))
    if late:
        out[:, :2] += late
        rest[:, :2] += late
    return out, rest, least, late, by_key, room


def side_plan(stays, slide, right):
    """Returns (each met key's slide {key: ticks}, smallest slide, shift after tick 0, room), or None when no row meets;
    stays: one rows array per shape."""
    got = _merge(list(stays), slide, right)
    return got and (got[4], got[2], got[3], got[5])


def mover(parts, way, skip=None):
    """Which shape moves for way (right / left: earliest / latest middle; up / down: lowest / highest note), not those
    in skip; None if none left."""
    rows = [_rows(p) for p in parts]
    ks = [k for k in range(len(rows)) if k not in (skip or ()) and len(rows[k])]  # empty shapes never move.
    if not ks:
        return None
    if way in ("right", "left"):
        mid = {k: rows[k][:, :2].mean() for k in ks}
        return (min if way == "right" else max)(ks, key=mid.get)
    if way == "up":
        return min(ks, key=lambda k: (rows[k][:, 2].min(), rows[k][:, 2].mean()))
    return max(ks, key=lambda k: (rows[k][:, 2].max(), rows[k][:, 2].mean()))


def spread(first, end, vals, count, low):
    """Per time piece: low (or high) of vals over the notes sounding there; empty = 1 << 40 (low) or -1."""
    empty = (1 << 40) if low else -1
    size = 1 << max(1, (count - 1).bit_length())
    tree = np.full(2 * size, empty, np.int64)
    put = np.minimum.at if low else np.maximum.at
    lo, hi, vals = first + size, end + size, np.asarray(vals, np.int64)
    while len(lo):
        keep = lo < hi
        if keep.sum() * 2 < len(keep):  # drop finished notes now and then only (dropping costs a step).
            lo, hi, vals, keep = lo[keep], hi[keep], vals[keep], keep[keep]
        odd = keep & (lo & 1).astype(bool)
        put(tree, lo[odd], vals[odd])
        lo += odd
        odd = keep & (hi & 1).astype(bool)
        hi -= odd
        put(tree, hi[odd], vals[odd])
        lo >>= 1
        hi >>= 1
    pick = np.minimum if low else np.maximum
    at = 1
    while at < size:  # push each part's value down to its halves.
        top = tree[at:2 * at]
        tree[2 * at:4 * at:2] = pick(tree[2 * at:4 * at:2], top)
        tree[2 * at + 1:4 * at:2] = pick(tree[2 * at + 1:4 * at:2], top)
        at *= 2
    return tree[size:size + count]


def up_down_plan(stays, rows, up, top):
    """Merge up / down plan (user 2026-10-19), for up_down_rows: per time piece its slide in keys (+ = up); None if no
    piece meets. A piece slides until its top note is under the lowest note sounding then; with nothing in its way it
    goes to the top key and becomes a leftover (down: mirrored). moved: any piece moves; room: no piece is blocked;
    slid: smallest met slide."""
    stays = [_rows(s) for s in stays]
    stays = [s for s in stays if len(s)]
    rows = _rows(rows)
    if not stays or not len(rows):
        return None
    rk = rows[:, 2] if up else top - rows[:, 2]  # down = up, upside down.
    sks = [s[:, 2] if up else top - s[:, 2] for s in stays]
    # lift everything so no key is below 0 (kept notes past the keys count too).
    lift = max(0, -min(int(rk.min()), *(int(k.min()) for k in sks)))
    if lift:
        rk, sks, top = rk + lift, [k + lift for k in sks], top + lift
    # cut at the rows' own note ends too (user 2026-10-20: else a shorter bottom row left the rest a key high).
    cuts = np.unique(np.concatenate([s[:, :2].ravel() for s in stays] + [rows[:, :2].ravel()]))
    count = len(cuts) + 1  # time pieces: piece t lies between cuts t-1 and t.

    def sounding(notes):  # time pieces first .. end-1 a note sounds through.
        return np.searchsorted(cuts, notes[:, 0], "right"), np.searchsorted(cuts, notes[:, 1], "left") + 1
    first, end = sounding(rows)
    high, least = spread(first, end, rk, count, False), spread(first, end, rk, count, True)
    far = 1 << 40
    low = np.full(count, far, np.int64)
    under = np.full(count, -1, np.int64)  # highest key of the shapes left out.
    for s, sk in zip(stays, sks):  # a shape wholly below a piece's lowest note is left out there.
        at = sounding(s)
        s_low, s_high = spread(*at, sk, count, True), spread(*at, sk, count, False)
        low = np.where(s_high >= least, np.minimum(low, s_low), low)
        under = np.where(s_high >= least, under, np.maximum(under, s_high))
    used = high >= 0
    met = used & (low < far)
    if not met.any():
        return None
    move = np.where(met, low - 1 - high, top - high)
    # room check: no piece may go below key 0 or through a shape left out.
    room = not (used & ((move < -least) | (least + move <= under))).any()
    move = np.where(used, np.maximum(move, -least), 0)
    wall = used & ~met
    code = move * 2 + wall
    hit = move[met]
    return {"cuts": cuts, "change": cuts[np.flatnonzero(code[1:] != code[:-1])], "move": move, "wall": wall,
            "up": up, "moved": bool((move[used] != 0).any()), "room": room,
            "slid": int(hit[np.argmin(np.abs(hit))]) * (1 if up else -1)}


def up_down_rows(plan, rows):
    """Rows cut where the plan's slide changes and slid -> (rows, True where a leftover)."""
    rows = _rows(rows)
    cuts = plan["change"]
    lo = np.searchsorted(cuts, rows[:, 0], "right")  # cuts strictly inside each note: lo .. hi-1.
    hi = np.searchsorted(cuts, rows[:, 1], "left")
    n = np.maximum(hi - lo, 0) + 1
    src = np.repeat(np.arange(len(rows)), n)
    j = np.arange(len(src)) - np.repeat(np.cumsum(n) - n, n)
    last = max(len(cuts) - 1, 0)
    out = rows[src].copy()
    if len(cuts):
        out[:, 0] = np.where(j == 0, out[:, 0], cuts[np.clip(lo[src] + j - 1, 0, last)])
        out[:, 1] = np.where(j == n[src] - 1, out[:, 1], cuts[np.clip(lo[src] + j, 0, last)])
    at = np.searchsorted(plan["cuts"], out[:, 0], "right")
    out[:, 2] += plan["move"][at] if plan["up"] else -plan["move"][at]
    return out, plan["wall"][at]


def slid_up_down(stay, rows, up, top):
    """Plan and slide in one: (rows slid, True if a piece has nothing in its way), or None."""
    plan = up_down_plan([stay], rows, up, top)
    if plan is None:
        return None
    out, wall = up_down_rows(plan, rows)
    return out, bool(wall.any())


# shortcut: merges of merges keep every level's notes; drop inner ones only if long chains run out of memory.
def merge_parts(sh):
    """The shapes kept inside a merge: sh["merge"]'s or sh["unmerge"]'s parts."""
    return [p for key in ("merge", "unmerge") if isinstance(sh.get(key), dict)
            for p in sh[key].get("parts") or () if isinstance(p, dict)]


def clean_unmerge(u, clean_shape):
    """Saved unmerge memory -> cleaned dict or None. parts: the shape Split gives back; box: notes' box when merged;
    slid / kslid: smallest slide in beats / keys; way; id: leftovers' leftover_of; vrev: flipped sideways an odd number
    of times"""
    try:
        parts = [clean_shape(p) for p in u["parts"] if isinstance(p, dict)]
        box = [[float(b), float(p)] for b, p in u["box"]]
    except (KeyError, TypeError, ValueError):
        return None
    if not parts or not all(parts) or len(box) != 3 or not all(math.isfinite(x) for pt in box for x in pt):
        return None
    out = {"parts": parts, "box": box}
    for k in ("slid", "kslid"):
        if isinstance(u.get(k), (int, float)) and math.isfinite(u[k]):
            out[k] = float(u[k])
    if u.get("way") in ("right", "left", "up", "down"):
        out["way"] = u["way"]
    if isinstance(u.get("id"), str):
        out["id"] = u["id"][:64]
    if u.get("vrev") is True:
        out["vrev"] = True
    return out


def low_corner(box):
    """Earliest time and lowest key over a box's 4 corners (the 4th = 1 + 2 - 0)."""
    b = np.asarray(box, float)
    return np.vstack([b, b[1] + b[2] - b[0]]).min(axis=0)


def unmerged(sh):
    """Split's shape: moved, flipped or stretched like the notes' box, from where it was before its slide (user
    2026-10-19); turned, slanted, or up / down flipped upside down: round its notes."""
    u = sh["unmerge"]
    parts = copy.deepcopy(u["parts"])
    got = box_map(u["box"], sh["pts"])
    if got is None:
        return parts
    L, o = got
    if not np.allclose(L, np.eye(2), atol=1e-9) or u.get("vrev"):
        level = abs(L[0, 1]) < 1e-9 and abs(L[1, 0]) < 1e-9  # level: time still runs along time (flips / stretches).
        d = 0.0 if level else u.get("slid", 0.0)  # turned: first moved as far as it slid (smallest slide).
        # up / down, turned or upside down: also shifted in keys, else it lands off the piano roll.
        dk = 0.0 if level and L[1, 1] > 0 else u.get("kslid", 0.0)
        turned = [mapped_part(p, lambda b, k: [float(x) for x in L @ (b + d, k + dk) + o], L, bool(u.get("vrev")))
                  for p in parts]
        if all(q is not None for q in turned):
            return turned
    db, dp = (float(x) for x in low_corner(sh["pts"]) - low_corner(u["box"]))  # a flip moves the first corner.
    for p in parts:
        p["pts"] = [[b + db, k + dp] for b, k in p["pts"]]
    return parts


def preview_parts(sh, ppq, keys):
    """Each merged part with its slide in beats per key row (None = no slide), for the outline gate's preview; [] =
    can't tell."""
    m = sh["merge"]
    if m.get("way") in ("up", "down"):  # up / down: no key row slides sideways.
        return []
    got = reshaped_parts(sh)
    if got:
        parts, slide, from_left, (L, o, least) = got
        rows = part_rows(parts, ppq, keys)
        upright = abs(L[0, 0]) <= 1e-9 * max(1.0, abs(L[1, 0]))
        done = None if upright else _merge(rows[1 - slide], rows[slide], from_left, rest_slides=False)
        slid = {k: v / ppq for k, v in done[4].items()} if done else {}  # rows not met stay put.
        return [(p, slid if i == slide else None) for i, p in enumerate(parts)]
    sides = made_sides(m)
    if not sides:
        return []
    slide, from_left, least, late = sides
    a, b = part_rows(m["parts"], m["ppq"], m["keys"])
    done = _merge((a, b)[1 - slide], (a, b)[slide], from_left)
    at = m.get("at") or sh["pts"][0]
    db, dp = sh["pts"][0][0] - at[0] + late / m["ppq"], sh["pts"][0][1] - at[1]
    out = []
    for i, p in enumerate(m["parts"]):
        q = mapped_part(p, lambda b, k: [b + db, k + dp])
        if q is None:
            continue
        if i == slide:  # the sliding part: met rows keep their slide, the rest get the smallest.
            ks = np.unique((a, b)[slide][:, 2])
            out.append((q, {int(k) + round(dp): done[4].get(int(k), least) / m["ppq"] for k in ks}))
        else:
            out.append((q, None))
    return out


# (user: the two parts + the way, not the notes) sh["merge"] = {parts, right, ppq, keys, apart}. Loading makes the notes
# again.

def part_rows(parts, ppq, keys, rounds=False, whole=False):
    """Each part's notes as (start, end, pitch, velocity, track) rows, own colours kept (user 2026-10-16); track = Multi
    channel slot, with track k keeping slot k as render counts them, so keep this order. Sustain / subtract / extend
    dropped (the merged shape holds them). rounds: + Colours round column; whole: notes past the keys kept."""
    from notes.custom import ROUND, tracks_apart
    from notes.engine import assign_slots, shape_notes_tracks, unique_inverse, whole_notes_tracks
    if whole:  # uncut, over the top key always: the recipe must come back the same.
        def shape_notes_tracks(p, ppq, keys):  # noqa: F811
            return whole_notes_tracks(p, ppq, keys, over_top=True)
    from notes.gateflip import colours_back, unflipped_starts
    from notes.recolour import is_recoloured
    units, forced, firsts, made, laps, after = [], [], [], [], [], 0
    for p in parts:
        p = {k: v for k, v in p.items() if k not in ("sustain", "subtract", "extend")}
        notes, tracks = shape_notes_tracks(dict(p, _rounds=True) if rounds else p, ppq, keys)
        notes = np.asarray(notes, np.int64).reshape(-1, 4)
        tracks = np.zeros(len(notes), np.int64) if tracks is None or not len(tracks) else np.asarray(tracks, np.int64)
        if rounds:
            # rounds numbered from 0 (a Tiles fill's left rounds go below 0).
            laps.append(unique_inverse(tracks // ROUND)[1].reshape(-1) + after if len(tracks) else tracks)
            tracks = tracks % ROUND
            after = int(laps[-1].max()) + 1 if len(tracks) else after + 1
        ids, which = unique_inverse(tracks) if len(tracks) else (tracks, tracks)
        starts = unflipped_starts(notes) if len(notes) and colours_back(p) else notes[:, 0]
        mine = range(len(units), len(units) + len(ids))
        o = np.argsort(which, kind="stable")  # one sort: each track's notes in order.
        cut = np.searchsorted(which[o], np.arange(len(ids) + 1))
        for k in range(len(ids)):
            units.append(notes[o[cut[k]:cut[k + 1]]])
            firsts.append(int(starts[o[cut[k]:cut[k + 1]]].min()))
        if len(ids) > 1 and (tracks_apart(p) or is_recoloured(p)):  # Recolour colours stay apart, like render.
            forced.append(mine)
        made.append((notes, which, mine.start))
    slots = np.asarray(assign_slots(units, "key", forced, firsts) if units else [], np.int64)
    out = [np.column_stack([notes, slots[at + which] if len(which) else which]) for notes, which, at in made]
    if rounds and not any(has_colours(p, turns=True) for p in parts):
        laps = colour_laps(out, laps)
    return [np.column_stack([o, lap]) for o, lap in zip(out, laps)] if rounds else out


def colour_laps(rows, laps):
    """part_rows' rounds when only hand-given colours repeat: each colour counted on its own (user 2026-10-19)."""
    if not any(len(r) for r in rows):
        return laps
    slot = np.concatenate([r[:, 4] for r in rows])
    lap = np.concatenate(laps)
    pair, at = np.unique(np.column_stack([slot, lap]), axis=0, return_inverse=True)
    rank = np.arange(len(pair)) - np.searchsorted(pair[:, 0], pair[:, 0])  # place among its slot's laps.
    got = rank[at.reshape(-1)]
    return np.split(got, np.cumsum([len(r) for r in rows])[:-1])


def merged(parts, right, ppq, keys):
    """gate_merge of two parts' rows; the left one slides right when right is set."""
    a, b = (_rows(p) for p in parts)
    if len(a) and len(b) and comes_from_left(a, b):
        a, b = b, a
    return gate_merge(b, a, True) if right else gate_merge(a, b, False)


def merged_up_down(parts, up, keys, slide=None, spans=None, was_time=None, need_room=False):
    """Merge up / down of parts' rows -> (merged, leftovers) (user 2026-10-19); None if no piece meets, False if
    need_room and no room. slide: moving part (None: mover's). spans: ticks [start, end] of earlier leftover pieces,
    left out again; new pieces with nothing in their way stay, slid by the smallest slide. was_time: a piece's time back
    to when made."""
    a, b = (_rows(p) for p in parts)
    if not len(a) or not len(b):
        return None
    if slide is None:
        slide = mover([a, b], "up" if up else "down")
    stay, moving = (a, b)[1 - slide], (a, b)[slide]
    plan = up_down_plan([stay], moving, up, keys - 1)
    if plan is None:
        return None
    if need_room and not plan["room"]:  # no room: a piece would pass key 0 or the top key.
        return False
    rows, wall = up_down_rows(plan, moving)
    if spans is not None:
        mid = (rows[:, 0] + rows[:, 1]) / 2
        if was_time is not None:
            mid = was_time(mid)
        s = np.asarray(spans, float).reshape(-1, 2)
        s = s[np.argsort(s[:, 0])]  # the span starting last before each middle.
        at = np.searchsorted(s[:, 0], mid, "right") - 1
        out = (at >= 0) & (mid < s[np.maximum(at, 0), 1]) if len(s) else wall & False
        at = np.searchsorted(plan["cuts"], rows[:, 0], "right")
        back = plan["move"][at] if up else -plan["move"][at]
        rows = rows.copy()
        rows[:, 2] = np.where(wall, rows[:, 2] - back + plan["slid"], rows[:, 2])  # pieces newly with nothing in their
        # way: smallest slide.
        rows, wall = rows[~(wall & out)], wall[~(wall & out)] & False
    return np.concatenate([stay, rows[~wall]]), rows[wall]


def spans_of(rows):
    """[[start, end]] ticks of the rows' covered time, touching ones joined."""
    rows = np.asarray(rows, np.int64)
    if not len(rows):
        return []
    o = np.argsort(rows[:, 0], kind="stable")
    s, e = rows[o, 0], np.maximum.accumulate(rows[o, 1])
    new = np.r_[True, s[1:] > e[:-1]]
    ends = np.r_[np.flatnonzero(new)[1:] - 1, len(s) - 1]
    return [[int(x), int(y)] for x, y in zip(s[new], e[ends])]


def merged_by(parts, m, spans=None, was_time=None):
    """merged_up_down for way up / down (spans in beats), else merged (right / left)."""
    if m.get("way") in ("up", "down"):
        ticks = None if spans is None else (np.asarray(spans, float).reshape(-1, 2) * m["ppq"]).tolist()
        return merged_up_down(parts, m["way"] == "up", m["keys"], m.get("slide"), ticks, was_time)
    return merged(parts, m["right"], m["ppq"], m["keys"])


def edge_moves(m):
    """How far each part's first start and last end moved, [(d0, d1)] in beats, for giving parts velocities on Split."""
    rows = [np.column_stack([r, np.full(len(r), i, np.int64)])  # part index as 6th column.
            for i, r in enumerate(part_rows(m["parts"], m["ppq"], m["keys"]))]
    got = merged_by(rows, m)
    if got is None or not all(len(r) for r in rows):
        return [(0.0, 0.0)] * 2
    now = np.concatenate(got)
    out = []
    for i, was in enumerate(rows):
        mine = now[now[:, 5] == i]
        out.append(((mine[:, 0].min() - was[:, 0].min()) / m["ppq"], (mine[:, 1].max() - was[:, 1].max()) / m["ppq"]))
    return out


def recipe_notes(m):
    """The merged shape's packed notes from its recipe, or None; leftover rows stay in it (user: never removed without
    the user's say)."""
    got = recipe_shape(m)
    return got and got["notes"]


def recipe_shape(m):
    """custom.notes_shape of the recipe's rows, or None (no notes); no row meeting: parts kept as they are."""
    from notes.custom import notes_shape
    out = recipe_rows(m)
    if out is None:
        return None
    notes = np.column_stack([out[:, 0], out[:, 1] - out[:, 0], out[:, 2], out[:, 3], out[:, 4]])
    return notes_shape(notes, m["ppq"], "")


def recipe_rows(m, rounds=False):
    """The recipe's merged (start, end, pitch, velocity, track[, round]) rows in packed order, or None."""
    parts = part_rows(m["parts"], m["ppq"], m["keys"], rounds, m.get("whole") is True)
    if m.get("way") in ("up", "down"):  # up / down: leftovers' times left out, new pieces kept.
        got = merged_by(parts, m, spans=m.get("spans", []))
        out = np.concatenate(parts) if got is None else got[0]
        return out if len(out) else None
    got = merged(parts, m["right"], m["ppq"], m["keys"])
    if got is None:
        out = np.concatenate(parts)
    else:
        out, rest = got
        out = np.concatenate([out, rest[~np.isin(rest[:, 2], m["apart"])]])  # keys in "apart" (made "Merge leftovers")
        # left out.
    return out if len(out) else None


LAP = 1 << 16  # track + LAP x round must fit the packed notes' 32 bits.


def has_colours(sh, turns=False):
    """True if sh or a part takes turns over repeating colours; turns=True: not hand-given ones."""
    from notes.custom import cycling, has_pattern, paints, path_colours
    return (cycling(sh) or has_pattern(sh) or path_colours(sh) or not turns and paints(sh) or bool(sh.get("lapped"))
            or any(isinstance(p, dict) and has_colours(p, turns) for p in (sh.get("merge") or {}).get("parts", ())))


def with_rounds(sh):
    """sh with each note's track = track + LAP x its Colours round (from recipe_rows); None when the notes aren't the
    recipe's."""
    from notes.custom import pack_notes, unpack_notes
    rows = unpack_notes(sh["notes"])
    out = recipe_rows(sh["merge"], True)
    if out is None or len(out) != len(rows) or out[:, 4].max() >= LAP or out[:, 5].max() >= 1 << 14:
        return None
    t0, k0 = int(out[:, 0].min()), int(out[:, 2].min())
    if not np.array_equal(rows[:, :5], np.column_stack([out[:, :2] - t0, out[:, 2] - k0, out[:, 3:5]])):
        return None
    return dict(sh, notes=pack_notes(np.column_stack([rows[:, :4], rows[:, 4] + LAP * out[:, 5]])))


# One custom shape, its outline never edited (user). Panel changes go to both parts (App.custom_targets); refit remakes
# the notes.

BIG_KEYS = ("strokes", "pts", "areas", "polygon", "from", "cut", "text", "notes", "picture", "merge")


def settings_key(m):
    """The parts' settings without their drawings, as one JSON string: a change means refit."""
    return json.dumps([{k: v for k, v in p.items() if k not in BIG_KEYS} for p in m["parts"]], sort_keys=True)


def refit(sh):
    """Make a merged shape again from its parts after a setting changed: new notes, box fitted to them, keeping its
    move, turn, slant and stretch."""
    m = sh["merge"]
    got = recipe_shape(m)
    if not got:
        return
    was = m.get("box")
    mp = box_map(was, sh["pts"]) if was else None
    if mp is None:  # old recipe: only moved
        at = m.get("at") or sh["pts"][0]
        mp = np.eye(2), np.asarray(sh["pts"][0], float) - np.asarray(at, float)
    L, o = mp
    made = [[float(b), float(p)] for b, p in got["pts"]]
    sh["notes"] = got["notes"]
    sh["pts"] = [[float(x) for x in L @ pt + o] for pt in made]
    m["box"], m["at"] = made, list(made[0])


# turn / slant / stretch: both parts get the box's change and merge again, sliding part first at its smallest slide.
# Moved only keeps notes (block_notes); parts that can't turn: turned_notes (user: like one custom shape, gates kept).

def part_notes(m):
    """f(part, ppq, keys) -> the part's (start, end, pitch, velocity) notes as recipe m makes them: cut at the edges, or
    whole if m["whole"] is True."""
    from notes.engine import shape_notes, whole_notes_tracks
    return (lambda p, ppq, keys: whole_notes_tracks(p, ppq, keys, over_top=True)[0]) if m.get("whole") is True \
        else shape_notes


def made_sides(m):
    """(sliding part's index, from the left?, smallest slide, how much later all went) as made, in ticks at m["ppq"];
    None = nothing met."""
    shape_notes = part_notes(m)
    a, b = (shape_notes({k: v for k, v in p.items() if k not in ("sustain", "subtract", "extend")}, m["ppq"], m["keys"])
            for p in m["parts"])
    left = 1 if len(a) and len(b) and comes_from_left(a, b) else 0
    slide = left if m["right"] else 1 - left
    got = _merge((a, b)[1 - slide], (a, b)[slide], m["right"])
    return got and (slide, m["right"], got[2], got[3])


def made_keys(m):
    """(moving part's index, its smallest slide in keys, + = up) as made; None = none met."""
    shape_notes = part_notes(m)
    a, b = (np.asarray(shape_notes({k: v for k, v in p.items() if k not in ("sustain", "subtract", "extend")}, m["ppq"],
                                   m["keys"]),
                       np.int64).reshape(-1, 4) for p in m["parts"])
    if not len(a) or not len(b):
        return None
    up = m["way"] == "up"
    slide = m.get("slide")
    if slide is None:
        slide = mover([a, b], m["way"])
    plan = up_down_plan([(a, b)[1 - slide]], (a, b)[slide], up, m["keys"] - 1)
    return plan and (slide, plan["slid"])


def box_map(was, now):
    """Matrix L and offset o taking box was to box now (beats, keys): x -> L x + o; None if was is flat."""
    w, n = np.asarray(was, float), np.asarray(now, float)
    a = np.column_stack([w[1] - w[0], w[2] - w[0]])
    if abs(np.linalg.det(a)) < 1e-12:
        return None
    L = np.column_stack([n[1] - n[0], n[2] - n[0]]) @ np.linalg.inv(a)
    return L, n[0] - L @ w[0]


def mapped_part(p, f, L=None, vrev=None):
    """Shape p with every point through f(beat, key) -> [beat, key]; None if it can't turn that way. L: the map's
    matrix, passed to flipped_settings."""
    import copy
    from notes.engine import cached_arrays
    from notes.convert import has_tumours
    from notes.tumour import LINE_KINDS
    if p.get("cut") or isinstance(p.get("glue"), list):
        return None  # cut shapes and glue boxes fixed in the song can't be turned
    q = copy.deepcopy(p)
    if p["kind"] == "custom":
        if "notes" in p or p.get("text") or p.get("hz") or p.get("merge"):
            return None
    elif p["kind"] not in LINE_KINDS:
        return None
    elif p["kind"] == "arc" or has_tumours(p) or p.get("shape") or p.get("pattern"):
        paths = cached_arrays(p)  # as drawn, made into points: a turned or slanted arc isn't an arc
        if len(paths) != 1:
            return None
        for k in ("tumour", "tumours", "shape", "pattern", "k", "smooth"):
            q.pop(k, None)
        q.update(kind="poly", pts=[f(b, k) for b, k in paths[0]])
        return flipped_settings(q, L, vrev)
    q["pts"] = [f(b, k) for b, k in p["pts"]]
    return flipped_settings(q, L, vrev)


def flipped_settings(q, L, vrev=None):
    """Settings a Flip / Turn 90° changes with the drawing, done as map L does; changes q. vrev: velocities reversed
    (True / False), counts sideways flips only, not half turns; None = worked out from L (old recipes)."""
    from notes.fx import reverse_velocity
    from notes.gaterange import flipped_range, turned_range
    from notes.recolour import ANTI, CLOCKWISE, SIDEWAYS, UPSIDE, moved
    if vrev:
        reverse_velocity(q)
    if L is None:
        return q
    if abs(L[0, 0]) < abs(L[1, 0]):  # time runs mostly along the keys: quarter turn, clockwise = down
        cw = L[1, 0] < 0
        for k in ("range", "range_kept"):
            if q.get(k):
                q[k] = turned_range(q[k], cw)
        turn = CLOCKWISE if cw else ANTI  # Recolour turns too, last (recolour.py FRAME)
        L = np.array([[0, -1], [1, 0]] if cw else [[0, 1], [-1, 0]], float) @ L  # L with the quarter turn undone, for
        # the rest
    else:
        turn = None
    if np.linalg.det(L) < 0:
        sideways = L[0, 0] < 0
        if sideways and vrev is None:
            reverse_velocity(q)
        for k in ("range", "range_kept"):
            if q.get(k):
                q[k] = flipped_range(q[k], sideways)
        moved(q, SIDEWAYS if sideways else UPSIDE)
    elif L[0, 0] < 0:  # half turn: Range runs the other way on both axes
        for k in ("range", "range_kept"):
            if q.get(k):
                q[k] = flipped_range(flipped_range(q[k], True), False)
        moved(q, SIDEWAYS)
        moved(q, UPSIDE)
    if turn:
        moved(q, turn)
    return q


def velocity_reversed(sh):
    """True when the parts' velocities run the other way: m["vrev"], or worked out from the box for old recipes."""
    m = sh["merge"]
    if "vrev" in m:
        return m["vrev"]
    got = m.get("box") and box_map(m["box"], sh["pts"])
    if not got:
        return False
    L = got[0]
    if abs(L[0, 0]) < abs(L[1, 0]):
        L = np.array([[0, -1], [1, 0]] if L[1, 0] < 0 else [[0, 1], [-1, 0]], float) @ L
    return bool(np.linalg.det(L) < 0 and L[0, 0] < 0)


def reshaped_parts(sh, split=False):
    """(parts turned with the box, sliding part's index, from the left?, (L, o, smallest slide in beats)) or None: only
    moved, old recipe, nothing met, or a part can't turn."""
    m = sh["merge"]
    got = m.get("box") and box_map(m["box"], sh["pts"])
    if not got or np.allclose(got[0], np.eye(2), atol=1e-9) and not m.get("vrev"):
        return None  # moved only; still counts when vrev (velocities turned round)
    L, o = got
    if m.get("way") in ("up", "down"):
        # Up / down: flipped / stretched = both parts from where they were before the slide, merged again (from where
        # it slid, a piece went over the other shape); turned / slanted = only for Split, at the smallest slide.
        level = abs(L[0, 1]) <= 1e-9 and abs(L[1, 0]) <= 1e-9
        if not level and not split:
            return None
        got = made_keys(m)
        if not got:
            return None
        slide, kslid = got
        parts = []
        for i, p in enumerate(m["parts"]):
            d = kslid if i == slide and not level else 0
            q = mapped_part(p, lambda b, k, d=d: [float(x) for x in L @ (b, k + d) + o], L, m.get("vrev"))
            if q is None:
                return None
            parts.append(q)
        return parts, slide, None, (L, o, kslid)
    sides = made_sides(m)
    if not sides:
        return None
    slide, from_left, least, late = sides
    parts = []
    for i, p in enumerate(m["parts"]):
        d = (late + (least if i == slide else 0)) / m["ppq"]
        q = mapped_part(p, lambda b, k, d=d: [float(x) for x in L @ (b + d, k) + o], L, m.get("vrev"))
        if q is None:
            return None
        parts.append(q)
    if abs(L[0, 0]) > 1e-9:  # time flipped: from the other side; upright: None (decided by the middles)
        from_left = from_left == (L[0, 0] > 0)
    else:
        from_left = None
    return parts, slide, from_left, (L, o, least / m["ppq"])


def reshaped_notes(sh, ppq, keys, rounds=False):
    """Rows (start, end, pitch, velocity, track[, round]) of a turned / slanted / stretched merged shape: parts made
    again and merged; rows that meet nothing stay (user); None = see reshaped_parts."""
    got = reshaped_parts(sh)
    if not got:
        return None
    parts, slide, from_left, (L, o, least) = got
    m = sh["merge"]
    rows = part_rows(parts, ppq, keys, rounds, m.get("whole") is True)
    if m.get("way") in ("up", "down"):  # upside down: the other way; leftovers' times found back
        up = (m["way"] == "up") == (L[1, 1] > 0)
        spans = (np.asarray(m.get("spans", []), float).reshape(-1, 2) * ppq).tolist()
        again = merged_up_down(rows, up, keys, slide, spans, lambda t: (t / ppq - o[0]) / L[0, 0] * ppq)
        return np.concatenate(again) if again else np.concatenate(rows)
    stay, moved = rows[1 - slide], rows[slide]
    apart = sh["merge"]["apart"]
    if len(moved) and apart:  # Merge leftovers rows: their notes stay out, found where drawn
        # a row's middle sits ON its key number: flipped rows must be the mirror rows, or the wrong leftover notes are
        # dropped
        mid = np.column_stack([(moved[:, 0] + moved[:, 1]) / (2 * ppq), moved[:, 2].astype(float)])
        was = (mid - o) @ np.linalg.inv(L).T
        moved = moved[~np.isin(np.floor(was[:, 1] + 0.5).astype(np.int64), apart)]
    # a quarter turn: no key row runs along the old ones, so nothing merges again; rows with nothing to meet stay put
    upright = abs(L[0, 0]) <= 1e-9 * max(1.0, abs(L[1, 0]))
    merged_rows = (gate_merge(stay, moved, from_left, rest_slides=False) if len(stay) and len(moved) and not upright
                   else None)
    return np.concatenate(merged_rows) if merged_rows else np.concatenate([stay, moved])


def slid_preview(got, slid, ppq):
    """Edge preview (rows or lines) with each key row moved by slid ({key: beats}); a line goes with the row at its
    middle, nudged to its inner side (up to a quarter key)."""
    kind, a = got
    if kind == "rows":
        a = np.array(a, np.int64, copy=True)
        a[:, :2] += np.round(np.array([slid.get(int(k), 0.0) for k in a[:, 2]]) * ppq).astype(np.int64)[:, None]
        return kind, a
    a = np.array(a, float, copy=True)
    mid = (a[:, 1] + a[:, 3]) / 2
    rows = np.round(mid + np.clip(a[:, 5] - mid, -0.25, 0.25)).astype(np.int64)
    a[:, [0, 2, 4]] += np.array([slid.get(int(k), 0.0) for k in rows])[:, None]
    return kind, a


MOST_SAMPLES = 20_000_000  # key rows x time steps
CHUNK_SPOTS = 1 << 20


def turned_notes(sh, ppq):
    """(start, end, pitch, velocity, track) rows of a turned merged shape, sampled per tick like a turned image, not
    staircases (user); overlapping notes in layers (user 2026-11-08)."""
    from notes.custom import unpack_notes
    rows = unpack_notes(sh["notes"])  # (start, end, key, velocity, track) rows
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    det = (b1 - b0) * (p2 - p0) - (p1 - p0) * (b2 - b0)
    if abs(det) < 1e-12 or not len(rows):
        return np.zeros((0, 5), np.int64)
    t_all, k_all = float(rows[:, 1].max()), float(rows[:, 2].max() + 1)
    # notes alike in start, end and key: sampled once, each copy gets its own velocity and track
    o = key_sort(rows[:, 2], rows[:, 0], rows[:, 1])
    srt = rows[o]
    new = np.ones(len(srt), bool)
    new[1:] = (srt[1:, :3] != srt[:-1, :3]).any(axis=1)
    if new.all():
        return _layered(sh, rows, t_all, k_all, ppq)[0]
    firsts = np.flatnonzero(new)
    out, src = _layered(sh, srt[firsts], t_all, k_all, ppq)
    count = np.diff(np.append(firsts, len(srt)))
    rep = count[src]
    out = np.repeat(out, rep, axis=0)
    at = np.repeat(firsts[src], rep) + np.arange(len(out)) - np.repeat(np.cumsum(rep) - rep, rep)
    out[:, 3:5] = srt[at, 3:5]
    # order: by layer, then key, then start
    layer = np.zeros(len(rows), np.int64) if (lay := overlap_layers(rows)) is None else lay
    return out[key_sort(layer[o][at], out[:, 2], out[:, 0])]


def _layered(sh, rows, t_all, k_all, ppq):
    """turned_notes pieces of these notes and the note each came from; in layers when some overlap on one key."""
    layer = overlap_layers(rows)
    if layer is None:
        return _sampled(sh, rows, t_all, k_all, ppq, src=True)
    outs, srcs = [np.zeros((0, 5), np.int64)], [np.zeros(0, np.int64)]
    # one sort gives every layer's notes; a pass per layer was too slow
    by_layer = key_sort(layer, layer)
    ends = np.cumsum(np.bincount(layer))
    for k in range(len(ends)):
        idx = by_layer[ends[k - 1] if k else 0:ends[k]]
        out, src = _sampled(sh, rows[idx], t_all, k_all, ppq, src=True)
        outs.append(out)
        srcs.append(idx[src])
    return np.concatenate(outs), np.concatenate(srcs)


def overlap_layers(rows):
    """layer of each note (no overlaps within a layer, lowest free one); None when no notes overlap"""
    order = key_sort(rows[:, 2], rows[:, 0])
    s, e, k = rows[order, 0], rows[order, 1], rows[order, 2]
    if len(s) < 2:
        return None
    new_key = np.ones(len(s), bool)
    new_key[1:] = k[1:] != k[:-1]
    seg = np.cumsum(new_key) - 1
    span = int(e.max()) - int(s.min()) + 2
    reach = np.maximum.accumulate(e - s.min() + seg * span) - seg * span + s.min()  # latest end so far on its key
    over = np.zeros(len(s), bool)
    over[1:] = ~new_key[1:] & (s[1:] < reach[:-1])  # starts while an earlier note on its key still sounds
    if not over.any():
        return None
    # a stretch: from the note before its first overlap to the last
    first = over.copy()
    first[:-1] |= over[1:]
    lay = np.zeros(len(s), np.int64)
    fast = loops()
    if fast is not None:  # compiled: same layers as the Python below
        fast.turn_layers(np.ascontiguousarray(s), np.ascontiguousarray(e), np.ascontiguousarray(k),
                         first.view(np.uint8), over.view(np.uint8), lay)
        out = np.empty(len(s), np.int64)
        out[order] = lay
        return out
    import heapq
    # a block of notes starting together: one step when all still sound at its start, else one by one
    joined = np.zeros(len(s), bool)
    joined[1:] = over[1:] & over[:-1] & (s[1:] == s[:-1])
    heads = np.flatnonzero(first & ~joined)
    size = np.diff(np.append(np.flatnonzero(~joined), len(s)))[np.searchsorted(np.flatnonzero(~joined), heads)]
    free, ends, key = [], [], None
    for i, m in zip(heads.tolist(), size.tolist()):
        if not over[i] or k[i] != key:  # new stretch: every layer free again
            free, ends, key = [], [], k[i]
            heapq.heappush(ends, (int(e[i]), 0))
            used = 1
            continue
        si = s[i]
        while ends and ends[0][0] <= si:
            heapq.heappush(free, heapq.heappop(ends)[1])
        if m > 1 and (e[i:i + m] > si).all():
            got = [heapq.heappop(free) for _ in range(min(m, len(free)))]
            got += range(used, used + m - len(got))
            used = max(used, got[-1] + 1)
            lay[i:i + m] = got
            ends.extend(zip(e[i:i + m].tolist(), got))
            heapq.heapify(ends)
            continue
        for i in range(i, i + m):
            while ends and ends[0][0] <= s[i]:
                heapq.heappush(free, heapq.heappop(ends)[1])
            if free:
                j = heapq.heappop(free)
            else:
                j, used = used, used + 1
            lay[i] = j
            heapq.heappush(ends, (int(e[i]), j))
    out = np.empty(len(s), np.int64)
    out[order] = lay
    return out


def _sampled(sh, rows, t_all, k_all, ppq, src=False):
    """turned_notes for notes not overlapping on one key; t_all / k_all = the whole shape's size; src: also each piece's
    source row."""
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    det = ub * vp - up * vb
    cb, cp = [b0, b1, b2, b1 + b2 - b0], [p0, p1, p2, p1 + p2 - p0]
    lo_k, hi_k = int(np.ceil(min(cp) - 1e-9)), int(np.floor(max(cp) + 1e-9))  # edges: see inside below
    t0, span = min(cb), max(cb) - min(cb)
    n = max(1, int(np.ceil(span * ppq)))
    if hi_k < lo_k:
        return (np.zeros((0, 5), np.int64), np.zeros(0, np.int64)) if src else np.zeros((0, 5), np.int64)
    n = min(n, max(1, MOST_SAMPLES // (hi_k - lo_k + 1)))
    step = span / n
    order = key_sort(rows[:, 2], rows[:, 0])  # by key, then start
    srt = rows[order]
    flat = srt[:, 2] * (t_all + 1) + srt[:, 0]
    fast = loops()
    if fast is not None:  # compiled: each spot searched near the last; same numbers
        g = np.array([b0, p0, ub, up, vb, vp, det, t0, step, t_all, k_all, ppq, 1e-9], np.float64)
        start, end, row, val = fast.turn_sample(flat, np.ascontiguousarray(srt[:, 2]), np.ascontiguousarray(srt[:, 1]),
                                                g, lo_k, hi_k, n, True)
        got = srt[val]
        out = np.column_stack([start, end, row, got[:, 3], got[:, 4]])
        return (out, order[val]) if src else out
    bb = t0 + (np.arange(n) + 0.5)[None, :] * step
    # a few key rows at a time: the whole grid held ~1 GB on a big paste
    chunk = max(1, CHUNK_SPOTS // n)
    outs, srcs = [], []
    for c0 in range(lo_k, hi_k + 1, chunk):
        kk = np.arange(c0, min(c0 + chunk, hi_k + 1), dtype=float)[:, None]
        u = ((bb - b0) * vp - (kk - p0) * vb) / det
        v = ((kk - p0) * ub - up * (bb - b0)) / det
        # edge: bottom / left in, top / right out (also after a move a hair off); user: else rows came and went
        e = 1e-9
        inside = (u >= -e) & (u < 1 - e) & (v >= -e) & (v < 1 - e)
        key = np.clip((v * k_all).astype(np.int64), 0, int(k_all) - 1)
        tick = u * t_all
        del u, v
        at = np.searchsorted(flat, key * (t_all + 1) + tick, side="right") - 1
        ok = inside & (at >= 0)
        at = np.clip(at, 0, len(srt) - 1)
        ok &= (srt[at, 2] == key) & (tick < srt[at, 1])
        a = np.where(ok, at, -1)  # key rows x time steps: which note, -1 = none
        del inside, key, tick, at, ok
        change = np.ones(a.shape, bool)
        change[:, 1:] = a[:, 1:] != a[:, :-1]
        ks, ts = np.nonzero(change)
        ends = np.full(len(ts), n)
        ends[:-1] = np.where(ks[1:] == ks[:-1], ts[1:], n)
        val = a[ks, ts]
        on = val >= 0
        start = np.round((t0 + ts * step) * ppq).astype(np.int64)
        end = np.round((t0 + ends * step) * ppq).astype(np.int64)
        got = srt[np.maximum(val, 0)]
        out = np.column_stack([start, end, ks + c0, got[:, 3], got[:, 4]])[on]
        keep = out[:, 1] > out[:, 0]
        outs.append(out[keep])
        if src:
            srcs.append(order[np.maximum(val, 0)][on][keep])
    out = np.concatenate(outs) if len(outs) > 1 else outs[0]
    if src:
        return out, (np.concatenate(srcs) if len(srcs) > 1 else srcs[0])
    return out


def clean_merge(m, clean_shape):
    """A recipe read from a file, cleaned; None if invalid."""
    try:
        parts = [clean_shape(p) if isinstance(p, dict) else None for p in m["parts"]]
        ppq, keys = int(m["ppq"]), int(m["keys"])
        apart = sorted({int(k) for k in m.get("apart", [])})
        at = [float(x) for x in m["at"]] if m.get("at") is not None else None
    except (KeyError, TypeError, ValueError):
        return None
    if len(parts) != 2 or not all(parts) or not 1 <= ppq <= 65535 or keys not in (128, 256):
        return None
    out = {"parts": parts, "right": m.get("right") is True, "ppq": ppq, "keys": keys, "apart": apart}
    if m.get("way") in ("up", "down"):  # Merge up / down: which part moved; leftovers' times in beats
        out["way"] = m["way"]
        if m.get("slide") in (0, 1):
            out["slide"] = m["slide"]
        try:
            spans = [[float(a), float(b)] for a, b in m.get("spans", [])]
        except (TypeError, ValueError):
            spans = []
        out["spans"] = [s for s in spans if all(map(math.isfinite, s))]
    if at and len(at) == 2 and all(map(math.isfinite, at)):
        out["at"] = at  # its box's first corner when made; Split moves the parts as far as it moved
    try:
        box = [[float(b), float(p)] for b, p in m["box"]] if m.get("box") is not None else None
    except (TypeError, ValueError):
        box = None
    if box and len(box) == 3 and all(math.isfinite(x) for pt in box for x in pt):
        out["box"] = box  # its box when made; turned / slanted / stretched since: parts too, merged again
    if m.get("whole") is True:
        out["whole"] = True  # made with "Keep notes made there": notes past the edges merged too
    if "vrev" in m:
        out["vrev"] = m["vrev"] is True  # flipped sideways an odd number of times: velocities reversed
    from notes.gateflip import lifted
    flips = lifted(parts)
    if flips:  # old recipes: both parts gate flipped, so the whole is flipped instead (before 2026-10-11)
        out["lift"] = True
    elif isinstance(m.get("flips"), list) and len(m["flips"]) == 2:
        flips = [f is True for f in m["flips"]]
    if flips and any(flips):
        out["flips"] = flips  # parts gate flipped when merged: Split flips them again (gateflip.put_back)
    return out
