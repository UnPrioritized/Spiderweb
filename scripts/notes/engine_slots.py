"""
Auto channels: which slot (track + channel) each shape's notes go on, and fixing overlaps between notes.

assign_slots / in_rounds / PlacedSpans pick the slots; resolve_overlaps / split_overlaps / winners fix the notes
that overlap. Split out of engine.py, which imports every name here again (engine.assign_slots etc. still work).
"""

import itertools
import math

import numpy as np

from files.speed import loops

# One slot per track: channels in turn, drums skipped (slot 15 = channel 1 again).
CHANNELS = [c for c in range(16) if c != 9]
LAST10 = np.array(CHANNELS + [9], np.int64)  # 16 channels in order, drums last (Use channel 10).
ALL_KEYS = 256


def unique_inverse(a):
    """np.unique(a, return_inverse=True) for a 1-D array; counts instead of sorting for small whole numbers."""
    if a.dtype.kind in "iu" and len(a) and int(a.max()) - int(a.min()) <= max(1 << 20, len(a)):
        lo = int(a.min())
        there = np.bincount(a - lo) > 0
        ids = np.flatnonzero(there)
        at = np.cumsum(there) - 1
        return (ids + lo).astype(a.dtype), at[a - lo]
    ids, which = np.unique(a, return_inverse=True)
    return ids, which.ravel()


def assign_slots(note_lists, split="key", apart=(), first=None, taken=None, shape_of=None, step=15, loose=(),
                 extra=None):
    """Slot per note list: clashing lists get different slots, others the lowest free one. split: "key" = clash on same
    key; "time" = any notes together. apart: groups that always get different slots. first: per list the tick it counts
    from, or None. taken: {list: slot} already set. shape_of: per list its shape; shapes moved whole by step (same
    colours on the next row, user 2026-10-18). loose: shapes moved again later. extra: {list: (start, end)} sounding on
    every key then."""
    n = len(note_lists)
    extra = {i: span for i, span in (extra or {}).items() if span[1] > span[0]}

    every_key = []

    def all_keys():
        """Keys 0-255 plus any other key a note uses; worked out once."""
        if not every_key:
            used = [np.asarray(n, np.int64)[:, 2] for n in note_lists if len(n)]
            base = np.arange(ALL_KEYS, dtype=np.int64)
            if used:
                k = np.concatenate(used)
                if k.min() < 0 or k.max() >= ALL_KEYS:
                    base = np.union1d(base, k)
            every_key.append(base)
        return every_key[0]

    def span_rows(span, owner):
        """An extra span as clashing stretches on each key (split="time": key 0)."""
        keys = all_keys() if split == "key" else np.zeros(1, np.int64)
        return np.column_stack([keys, np.full(len(keys), span[0]), np.full(len(keys), span[1]),
                                np.full(len(keys), owner)]).astype(np.int64)

    def rows(i):
        """List i's stretches, plus its extra span."""
        got = stretches(note_lists[i], i, split)
        return np.concatenate([got, span_rows(extra[i], i)]) if i in extra else got

    busy = range(n)
    group = list(range(n))
    for g in apart:
        low = min(g, default=0)
        for a in g:
            group[a] = low
    if group != list(range(n)):
        # Only lists of groups whose joined stretches clash with another group can clash.
        whole = {}
        for i, notes in enumerate(note_lists):
            whole.setdefault(group[i], []).append(notes)
        joined = [stretches(np.concatenate(ls), g, split) for g, ls in whole.items()]
        joined += [span_rows(span, group[i]) for i, span in extra.items()]
        clashing = set(np.concatenate(clash_arrays(np.concatenate(joined))).tolist())
        busy = [i for i in range(n) if group[i] in clashing]
    parts = [rows(i) for i in busy]
    # clash pairs as arrays: near(i) reads one list's.
    a, b = clash_arrays(np.concatenate(parts) if parts else np.zeros((0, 4), np.int64))
    starts, ends = np.concatenate([b, a]), np.concatenate([a, b])
    by = np.argsort(starts, kind="stable")
    ends = ends[by]
    at = np.searchsorted(starts[by], np.arange(n + 1)).tolist()
    # groups stay groups, not every pair in them: near(i) = its clashes + its groups' lists, itself too.
    member = {}
    for g in apart:
        g = np.asarray(sorted(set(g)), np.int64)
        if len(g) > 1:
            for a in g.tolist():
                member.setdefault(a, []).append(g)

    def near(i):
        own = member.get(i)
        return np.concatenate([ends[at[i]:at[i + 1]]] + own) if own else ends[at[i]:at[i + 1]]

    def alone(i):
        return at[i] == at[i + 1] and i not in member

    first = [f if f is not None else int(notes[:, 0].min()) if len(notes) else math.inf
             for notes, f in zip(note_lists, first or [None] * n)]
    order = sorted(range(n), key=lambda i: (first[i], i))
    slots, done = np.zeros(n, np.int64), np.zeros(n, bool)
    for i, s in (taken or {}).items():
        slots[i] = s
        done[i] = True
    if shape_of is not None:
        shapes, fixed = {}, {}  # shape -> its unplaced lists (by first note) / its placed lists.
        for i in order:
            if not done[i]:
                shapes.setdefault(shape_of[i], []).append(i)
        for i in np.flatnonzero(done).tolist():  # an Add between step made plain notes: its group's other
            fixed.setdefault(shape_of[i], []).append(i)  # steps step round its colour
        roomy = np.array([s not in loose for s in shape_of], bool)  # shapes that may be stepped round.
        own, pinned = np.full(n, -1, np.int64), np.zeros(n, bool)  # -1: not in this shape.
        for key, mine in shapes.items():
            pins = fixed.get(key)  # its placed lists.
            if pins:
                pinned[pins] = True
            for i in mine:
                if alone(i):
                    own[i] = 0
                    continue
                j = near(i)
                own[i] = least_free(np.concatenate([own[j], slots[j[pinned[j]]] % step]))
            rows = set()
            if key not in loose:  # loose shapes move again later (in_rounds): no rows needed.
                for i in mine:
                    if alone(i):
                        continue
                    j = near(i)
                    d = slots[j[done[j] & ~pinned[j] & roomy[j]]] - own[i]
                    rows.update((d[(d >= 0) & (d % step == 0)] // step).tolist())
            # start at the pinned part's row, so the rest stays with it while nothing clashes.
            row = min(int(slots[p]) // step for p in pins) if pins else 0
            while row in rows:
                row += 1
            if pins:
                pinned[pins] = False
            for i in mine:  # one by one: quicker than arrays for a shape's few lists.
                slots[i] = own[i] + row * step
                done[i] = True
                own[i] = -1
        return slots.tolist()
    if member:
        # a group whose lists clash with nothing: each takes the next slot in turn, as the loop below would.
        place = np.empty(n, np.int64)
        place[order] = np.arange(n)
        lone = np.asarray([at[i] == at[i + 1] and not done[i] and len(member[i]) == 1 if i in member else False
                           for i in range(n)], bool)
        for g in apart:
            a = next(iter(g), None)
            g = member[a][0] if a in member and len(member[a]) == 1 else None
            if g is not None and lone[g].all() and not done[g].any():
                slots[g[np.argsort(place[g])]] = np.arange(len(g))
                done[g] = True
    for i in order:
        if not done[i]:
            if not alone(i):
                j = near(i)
                slots[i] = least_free(slots[j[done[j]]])
            done[i] = True
    return slots.tolist()


def least_free(used):
    """The smallest whole number not in used (numbers below 0 don't count)."""
    if len(used) < 64:
        used = set(used.tolist())
        k = 0
        while k in used:
            k += 1
        return k
    # marks, not a sort: the answer is at most len(used).
    seen = np.zeros(len(used) + 1, bool)
    seen[used[(used >= 0) & (used < len(seen))]] = True
    return int(np.argmin(seen))


def stretches(notes, owner, split="key"):
    """One list's notes as (key, start, end, owner) rows; back-to-back notes on a key joined. Notes without length stay
    alone. split="time": every note is key 0."""
    fast = loops()
    if fast and split != "key" and len(notes):
        # by key first (quicker, fewer stretches, same result).
        notes = stretches(notes, owner, "key")[:, [1, 2, 0]]
    if fast:  # compiled loop: same rows.
        notes = np.ascontiguousarray(notes, np.int64)
        out, m = fast.note_stretches(notes, split == "key", owner, np.zeros(0, np.int64))
        if m < 0:
            key = np.ascontiguousarray(notes[:, 2]) if split == "key" else np.zeros(len(notes), np.int64)
            s = np.ascontiguousarray(notes[:, 0])
            out, m = fast.note_stretches(notes, split == "key", owner, fast.key_order_cores(key, s, s, s))
        return shorter(out, m)
    flat = notes[:, 1] <= notes[:, 0]
    key = notes[:, 2] if split == "key" else np.zeros(len(notes), np.int64)
    out = [np.column_stack([key[flat], notes[flat, 0], notes[flat, 1], np.full(int(flat.sum()), owner, np.int64)])]
    a, key = (notes[~flat], key[~flat]) if flat.any() else (notes, key)
    if len(a):
        s, e, k = a[:, 0], a[:, 1], key
        if not ((k[1:] > k[:-1]) | (k[1:] == k[:-1]) & (s[1:] >= s[:-1])).all():  # sort only when not already in order.
            order = np.lexsort((s, k))
            s, e, k = s[order], e[order], k[order]
        run = running_max(e, k)
        new = np.ones(len(s), bool)
        new[1:] = (k[1:] != k[:-1]) | (s[1:] > run[:-1])
        at = np.nonzero(new)[0]
        out.append(np.column_stack([k[at], s[at], np.maximum.reduceat(e, at), np.full(len(at), owner, np.int64)]))
    return np.concatenate(out).astype(np.int64).reshape(-1, 4)


CLASH_TABLE = 1 << 28  # bytes for the compiled loop's owner-pair table (about 46,000 clashing owners).


def clash_pairs(items, chunk=1 << 22):
    """(key, start, end, owner) stretches -> the set of (a, b) owner pairs (a < b) that clash."""
    a, b = clash_arrays(items, chunk)
    return set(zip(a.tolist(), b.tolist()))


def clash_arrays(items, chunk=1 << 22):
    """(key, start, end, owner) stretches -> sorted arrays a, b of clashing owner pairs (a < b). Touching stretches
    don't clash; chunk: pairs per pass."""
    if not len(items):
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    fast = loops()
    if fast:  # compiled loop: same pairs; owners renumbered 0, 1, 2... for it, then back.
        names, inv = np.unique(items[:, 3], return_inverse=True)
        rows = np.array(items, np.int64)
        rows[:, 3] = inv.ravel()
        a, b, ok = fast.clash_pairs(rows, len(names), CLASH_TABLE)
        if ok:
            return names[a].astype(np.int64), names[b].astype(np.int64)
    order =np.lexsort((items[:, 3], items[:, 2], items[:, 1], items[:, 0]))
    k, s, e, o = (items[order, c] for c in range(4))
    vals, rank = np.unique(np.concatenate([s, e]), return_inverse=True)  # ticks as ranks: no overflow.
    rank = rank.ravel()
    row = (k - k.min()) * len(vals)
    ps, pe = row + rank[:len(s)], row + rank[len(s):]
    cnt = np.maximum(np.searchsorted(ps, pe, "left") - np.arange(len(ps)) - 1, 0)  # later notes starting before its
    # end.
    total = np.cumsum(cnt)
    n = int(o.max()) + 1
    kept, pile, piled, start = np.zeros(0, np.int64), [], 0, 0
    while start < len(ps):
        stop = max(start + 1, int(np.searchsorted(total, (total[start - 1] if start else 0) + chunk, "right")))
        c = cnt[start:stop]
        if c.any():
            i = np.repeat(np.arange(start, stop), c)
            j = i + 1 + np.arange(len(i)) - np.repeat(np.cumsum(c) - c, c)
            a, b = o[i], o[j]
            m = a != b
            pile.append(np.unique(np.minimum(a[m], b[m]) * n + np.maximum(a[m], b[m])))
            piled += len(pile[-1])
            if piled > max(len(kept), chunk):  # repeats dropped as they go, not at the end: a pair on every key filled
            # memory.
                kept = np.unique(np.concatenate([kept] + pile))
                pile, piled = [], 0
        start = stop
    code = np.unique(np.concatenate([kept] + pile))
    return code // n, code % n


def shorter(out, m):
    """A compiled loop's first m rows, as they are, or copied when most of the room is wasted."""
    if m == len(out):
        return out
    return out[:m] if m * 10 >= len(out) * 9 else out[:m].copy()


def key_span(*arrays):
    """(lowest, highest) key over the arrays' rows, never narrower than 0-255."""
    lo, hi = 0, ALL_KEYS - 1
    for a in arrays:
        if len(a):
            lo, hi = min(lo, int(a[:, 2].min())), max(hi, int(a[:, 2].max()))
    return lo, hi


def slot_key(notes, span=None):
    """One number per (slot, key) row: slot * 256 + key on the keyboard (0-255), else by key span (span: key_span's
    pair), so keys past 255 don't share numbers."""
    lo, hi = key_span(notes) if span is None else span
    if lo == 0 and hi == ALL_KEYS - 1:
        return notes[:, 4] * ALL_KEYS + notes[:, 2]
    return notes[:, 4] * (hi - lo + 1) + (notes[:, 2] - lo)


def running_max(values, groups):
    """Largest value so far, restarting in each group (groups sorted, each together)."""
    if not len(values):
        return values
    lo = values.min()
    shift = int(values.max() - lo) + 1
    if (int(groups.max() - groups.min()) + 1) * shift >= 2 ** 62:  # huge ticks x many groups: rank first (no overflow).
        vals, rank = np.unique(values, return_inverse=True)
        return vals[running_max(rank.ravel().astype(np.int64), groups)]
    g = (groups - groups.min()) * shift
    return np.maximum.accumulate(values - lo + g) - g + lo


def resolve_overlaps(notes):
    """Same pitch+slot overlaps: earlier cut where the later starts, later stretched to the earlier's end if further.
    One start = one note: top velocity, longest length. (start, end, pitch, velocity, slot, owner) -> grouped by slot +
    key (first-seen order), by start inside."""
    if not len(notes):
        return notes
    fast = loops()
    span = key_span(notes)
    if fast:  # compiled loops: the same notes.
        notes = np.ascontiguousarray(notes, np.int64)
        on_keys = span == (0, ALL_KEYS - 1)  # compiled grouping: keys 0-255 only.
        group, order = fast.overlap_order(notes) if on_keys else (None, ())
        if not len(order):
            group = first_seen(slot_key(notes, span))
            order = np.ascontiguousarray(overlap_order(notes, group), np.int64)
        out, m = fast.overlap_sweep(notes, order, group)
        return shorter(out, m)
    group = first_seen(slot_key(notes, span))  # groups in first-seen order.
    order = overlap_order(notes, group)
    a, group = np.take(notes, order, axis=0), group[order]  # np.take: quicker than indexing.
    s, e = a[:, 0], a[:, 1]
    run = running_max(e, group)  # latest end so far in the group.
    same = np.zeros(len(a), bool)
    same[1:] = group[1:] == group[:-1]
    before = np.concatenate([[0], run[:-1]])
    over = same & (s < before)
    end = np.where(over, np.maximum(e, before), e)  # stretched to where the earlier notes would have ended.
    cut = np.zeros(len(a), bool)
    cut[:-1] = over[1:]
    end[cut] = s[1:][over[1:]]
    last = np.ones(len(a), bool)
    last[:-1] = ~same[1:]
    a[:, 1] = end
    keep = last | (end > s)
    return a if keep.all() else a[keep]


def fixed_already(notes):
    """True when resolve_overlaps(notes) would return these rows unchanged: each slot + key in one block, starts rising,
    each note but the block's last ends after its start and no later than the next starts."""
    n = len(notes)
    if n < 2:
        return True
    g = slot_key(notes)
    same = g[1:] == g[:-1]
    heads = g[np.flatnonzero(~same) + 1]
    first = int(g[0])
    del g
    if len(heads) > n // 4 + 64:  # many blocks: skip the check, the full fix is quick.
        return False
    if len(np.unique(np.append(heads, first))) != len(heads) + 1:  # a slot + key that comes back later: not one block.
        return False
    s, e = notes[:, 0], notes[:, 1]
    ok = s[1:] > s[:-1]
    ok &= e[:-1] <= s[1:]
    ok &= e[:-1] > s[:-1]
    ok |= ~same
    return bool(ok.all())


OVERLAP_WAYS = ("stretch", "split")  # the two ways overlaps can be fixed on Single channel.


def split_overlaps(notes, stretch=False):
    """Single channel's "split around": the later-starting note wins, the earlier is cut where it starts, and its
    leftover after the winner comes back as its own note. stretch=True: the winner is stretched over it instead. Every
    piece is kept, however short (user 2026-11-06)."""
    if not len(notes):
        return notes
    notes = np.asarray(notes, np.int64)
    group = first_seen(slot_key(notes))
    order = overlap_order(notes, group)  # by group, then start: loudest last, longest first on a tie.
    a, g = notes[order], group[order]
    lead = np.ones(len(a), bool)  # first row of each group + start: the row the others merge into.
    lead[1:] = (g[1:] != g[:-1]) | (a[1:, 0] != a[:-1, 0])
    at = np.flatnonzero(lead)
    if len(at) == len(a):
        return winners(a, g, -a[:, 0], stretch, notes)
    last = np.append(at[1:], len(a)) - 1
    one = a[last].copy()  # loudest of a shared start, with the longest length.
    one[:, 1] = np.maximum.reduceat(a[:, 1], at)
    g = g[last]
    return winners(one, g, -one[:, 0], stretch, notes)


def across_tracks(notes, rank, stretch=False):
    """Multi channel's Remove overlaps (user 2026-11-06): same pitch on different slots, lower rank wins; the loser is
    cut around it. Each slot's own overlaps must be fixed already. Every piece kept. rank: per note its slot's place, or
    a function of note places (asked only for overlapping notes)."""
    if not len(notes):
        return notes
    notes = np.asarray(notes, np.int64)
    return winners(notes, notes[:, 2], rank if callable(rank) else np.asarray(rank, np.int64), stretch)


def winners(notes, group, rank, stretch=False, like=None):
    """Per group, only the sounding note with the lowest rank sounds: each note becomes its winning pieces. stretch: a
    piece after its winner goes to that winner. like: notes whose first-seen order sets the groups (default notes)."""
    s, e = notes[:, 0], notes[:, 1]
    # only notes overlapping another in their group need work.
    if ((group[1:] > group[:-1]) | (group[1:] == group[:-1]) & (s[1:] >= s[:-1])).all():
        o = None  # already sorted by group + start (split_overlaps' notes).
        gs, ss, es = group, s, e
    else:
        o = np.lexsort((s, group))
        gs, ss, es = group[o], s[o], e[o]
    same = np.zeros(len(gs), bool)
    same[1:] = gs[1:] == gs[:-1]
    run = running_max(es, gs)
    before = np.concatenate([[0], run[:-1]])
    over = same & (ss < before) & (es > ss)
    touch = over.copy()
    touch[:-1] |= over[1:]  # the overlapped note needn't be the one before: mark whole runs.
    run_id = np.cumsum(~(same & (ss < before)))  # runs of notes sounding back to back.
    busy = np.zeros(run_id[-1] + 1, bool)
    busy[run_id[touch]] = True
    if o is None:
        work = busy[run_id] & (es > ss)
    else:
        work = np.zeros(len(notes), bool)
        work[o] = busy[run_id] & (es > ss)
    like = notes if like is None else like
    if not work.any():
        return regrouped(notes, like)
    rest, w = notes[~work], np.flatnonzero(work)
    wg, ws, we, wr = (np.ascontiguousarray(a, np.int64) for a in (group[w], s[w], e[w],
                                                                  rank(w) if callable(rank) else rank[w]))
    fast = loops()
    if fast:  # compiled loop: same pieces, no stretches in between.
        order = np.lexsort((ws, wg))
        note, ps, pe, m = fast.winner_pieces(wg, ws, we, wr, order)
        note, ps, pe = note[:m], ps[:m], pe[:m]
    else:
        note, ps, pe = winner_stretches(wg, ws, we, wr)
    out = notes[w[note]].copy()
    out[:, 0], out[:, 1] = ps, pe
    if stretch and len(out) > 1:  # a piece coming back after its winner goes to that winner (stretched over it).
        back = out[:, 0] > ws[note]  # always touches its winner.
        keep = np.flatnonzero(~back)
        ends = np.maximum.reduceat(out[:, 1], keep)
        out = out[keep]
        out[:, 1] = ends
    return regrouped(np.concatenate([rest, out]), like)


def winner_stretches(wg, ws, we, wr):
    """winners' pieces, NumPy way (twin of fastloops.winner_pieces): each stretch between edges has one winner; same
    winner's stretches joined. -> (note, start, end) per piece, by group then time."""
    g0 = int(wg.min())
    gk = (wg - g0).astype(np.int64)
    t0 = int(min(ws.min(), 0))
    span = int(max(we.max(), 0)) - t0 + 1
    if span * (int(gk.max()) + 1) >= 1 << 62:  # group numbers too big for one code: renumbered.
        _, gk = np.unique(gk, return_inverse=True)
        gk = gk.reshape(-1).astype(np.int64)
    # sort + drop repeats: np.unique's hashing grew too fast.
    edges = np.sort(np.concatenate([gk * span + (ws - t0), gk * span + (we - t0)]))
    edges = edges[np.concatenate([[True], edges[1:] != edges[:-1]])]
    i0 = np.searchsorted(edges, gk * span + (ws - t0))
    i1 = np.searchsorted(edges, gk * span + (we - t0))
    best = lowest_over(i0, i1, wr, len(edges))
    piece = np.flatnonzero(best[:-1] >= 0)
    piece = piece[edges[piece] // span == edges[piece + 1] // span]  # stretches inside one group only.
    note = best[piece]
    first = np.ones(len(piece), bool)  # one note's stretches side by side = one piece.
    first[1:] = (note[1:] != note[:-1]) | (piece[1:] != piece[:-1] + 1)
    head = np.flatnonzero(first)
    tail = np.append(head[1:], len(piece)) - 1
    return note[head], edges[piece[head]] % span + t0, edges[piece[tail] + 1] % span + t0


def lowest_over(i0, i1, rank, size):
    """For each of size places: the lowest-rank note covering it (note k covers i0[k]..i1[k]-1), -1 for none. Segment
    tree: cost follows the notes, not the places covered (user 2026-11-06: the NumPy way must keep the speed rule
    without the compiled loops too)."""
    out = np.full(size, -1, np.int64)
    if not len(i0) or size <= 0:
        return out
    perm = np.argsort(rank, kind="stable")  # lowest rank first: a note's value = its place in that order.
    dense = np.empty(len(perm), np.int64)
    dense[perm] = np.arange(len(perm))
    width = 1 << max(0, int(size - 1).bit_length())
    none = np.iinfo(np.int64).max
    tree = np.full(2 * width, none, np.int64)
    back = perm[::-1]  # highest value first, so the lowest is written last and kept.
    lo, hi, val = i0[back] + width, i1[back] + width, dense[back]
    while len(lo):
        keep = lo < hi
        if not keep.all():
            lo, hi, val = lo[keep], hi[keep], val[keep]
        left, right = (lo & 1) == 1, (hi & 1) == 1
        tree[lo[left]] = val[left]  # plain writes: the order above makes the lowest win.
        tree[hi[right] - 1] = val[right]
        lo, hi = (lo + left) >> 1, (hi - right) >> 1
    level = 1
    while level < width:  # push each block's lowest down into its halves, top to bottom.
        parent = tree[level:2 * level]
        tree[2 * level:4 * level:2] = np.minimum(tree[2 * level:4 * level:2], parent)
        tree[2 * level + 1:4 * level:2] = np.minimum(tree[2 * level + 1:4 * level:2], parent)
        level *= 2
    leaf = tree[width:width + size]
    got = leaf != none
    out[got] = perm[leaf[got]]
    return out


def regrouped(notes, like=None):
    """notes ordered as resolve_overlaps gives them: by slot + key (first seen in like, default notes), then start."""
    if not len(notes):
        return notes
    span = key_span(notes) if like is None else key_span(notes, like)
    code = slot_key(notes, span)
    g = None
    if like is None:
        g = first_seen(code)
    else:
        had = slot_key(like, span)
        top = max(int(had.max()), int(code.max())) + 1
        if top <= 4 * len(had) + 65536:  # table lookup, no sort.
            rank = seen_ranks(had, top)
            g = rank[code]
            if int(g.min()) < 0:  # an id `like` doesn't have: sort instead.
                g = None
        if g is None:
            o = np.argsort(had, kind="stable")  # one stable sort (np.unique's hashing grew too fast).
            sh = had[o]
            new = np.concatenate([[True], sh[1:] != sh[:-1]])
            ids, at = sh[new], o[new]  # each id's first place (stable: the earliest).
            place = np.empty(len(ids), np.int64)
            place[np.argsort(at, kind="stable")] = np.arange(len(ids))
            g = place[np.searchsorted(ids, code)]
    s = notes[:, 0]
    # notes mostly in time per group already: a stable sort by group alone then gives the same order, quicker.
    if ((g[1:] > g[:-1]) | (g[1:] == g[:-1]) & (s[1:] >= s[:-1])).all():
        return notes.copy()
    o = np.argsort(g, kind="stable")
    gs, ss = g[o], s[o]
    if not ((gs[1:] == gs[:-1]) & (ss[1:] < ss[:-1])).any():
        return np.take(notes, o, axis=0)
    lo, wide = int(s.min()), int(s.max()) - int(s.min()) + 1
    if wide < 1 << 40 and int(g.max()) < 1 << 22:  # one sort on a packed key: same order as lexsort, quicker.
        return notes[np.argsort((g << 40) | (s - lo), kind="stable")]
    return notes[np.lexsort((s, g))]


def first_seen(ids):
    """Ids (whole numbers, not negative) -> each id's rank by first appearance: 0, 1, 2..."""
    top = int(ids.max()) + 1
    if top > 4 * len(ids) + 65536:  # too big a table: sort instead
        _, first, where = np.unique(ids, return_index=True, return_inverse=True)
        return np.argsort(np.argsort(first))[where]
    return seen_ranks(ids, top)[ids]


def seen_ranks(ids, top):
    """Table 0..top-1: each id's rank by first appearance, -1 where absent."""
    first = np.empty(top, np.int64)
    first[ids[::-1]] = np.arange(len(ids) - 1, -1, -1)  # fancy assignment keeps the last write, so the first occurrence
    # wins
    lead = first[ids] == np.arange(len(ids))
    rank = np.full(top, -1, np.int64)
    new = ids[lead]
    rank[new] = np.arange(len(new))
    return rank


def overlap_order(notes, group):
    """Order for resolve_overlaps: group, start, then velocity (loudest last, so it's kept), then longest first. The
    same as np.lexsort((-end, velocity, start, group)); a stable sort on group and start is faster on nearly sorted
    notes."""
    s = notes[:, 0]
    if not len(s) or s.min() < 0 or s.max() >= 1 << 40 or group.max() >= 1 << 22:
        return np.lexsort((-notes[:, 1], notes[:, 3], s, group))
    key = (group << 40) | s
    order = np.argsort(key, kind="stable")
    key = key[order]
    tie = np.zeros(len(key), bool)
    tie[1:] = key[1:] == key[:-1]
    tie[:-1] |= tie[1:]
    at = np.flatnonzero(tie)
    if len(at):
        sub = order[at]
        order[at] = sub[np.lexsort((-notes[sub, 1], notes[sub, 3], key[at]))]
    return order


CHANNEL_MODES = ("raw", "single", "auto")
SPLITS = ("key", "time")


def mapped_slots(slots, use10):
    """assign_slots' slots -> the slots used under use10."""
    if use10 == "all":  # channel 10 last in each 16: the other 15 keep their colours, so ticking changes none
        return slots // 16 * 16 + LAST10[slots % 16]
    if use10 == "order":
        return slots
    if use10:  # skips the slots of channel 10
        return slots + (slots + 6) // 15
    return slots


def unmapped_slot(s, use10):
    """The assign_slots slot that mapped_slots turns into s, or None if skipped (channel 10). Direct: a search per slot
    was slow."""
    block, ch = divmod(s, 16)
    place = ch if ch < 9 else ch - 1  # place among the channels, channel 10 left out
    if use10 == "all":
        return block * 16 + (15 if ch == 9 else place)
    if use10 == "order" or not use10:
        return s
    return None if ch == 9 else block * 15 + place


def pushed_solid(note_lists, pinned, fixed, split, step, use10=False, groups=None):
    """Solid shapes' clashing tracks moved to free slots. Step > 1 (15, or 16 with channel 10) keeps colours; step 1
    (setting "Overlapping shapes keep their colours" off, user 2026-10-20) takes the next free channel. A moved track
    never lands on another of its shape's tracks (user 2026-10-17). groups (step > 1 only): a cut paste's pieces (same
    key) move as one."""
    placed = PlacedSpans()
    out = list(pinned)
    team, first = {}, {}  # key -> its solid shapes; key -> the first of them, where the group is placed
    if groups is not None and step > 1:
        for i, (lst, pin) in enumerate(zip(note_lists, pinned)):
            if fixed[i] == "solid" and pin is not None and len(lst) and groups[i] is not None:
                team.setdefault(groups[i], []).append(i)
                first.setdefault(groups[i], i)
    for i, (lst, pin) in enumerate(zip(note_lists, pinned)):
        if fixed[i] != "solid" or pin is None or not len(lst):
            continue
        members = [i]
        if groups is not None and groups[i] in team and len(team[groups[i]]) > 1:
            if first[groups[i]] != i:
                continue  # placed with the group's first shape
            members = team[groups[i]]
            lst = np.concatenate([note_lists[j] for j in members])
            pin = np.concatenate([pinned[j] for j in members])
        ids, which = unique_inverse(pin)
        now = ids.tolist()  # this shape's tracks' slots now (moved ones included)
        order = np.argsort(which, kind="stable")  # each track's notes in their own order, grouped (no mask per track)
        at = np.searchsorted(which[order], np.arange(len(now) + 1))
        used = {}  # tracks per slot now (counts: no per-track sets)
        for x in now:
            used[x] = used.get(x, 0) + 1
        for k, s in enumerate(ids.tolist()):
            mine = sorted_spans(lst[order[at[k]:at[k + 1]]], split)
            s0, bad, tried = s, None, 0

            def taken(x):  # another of this shape's tracks on x (its own start slot doesn't count)
                return x != s0 and used.get(x, 0) > 0
            while taken(s) or (placed.clashes(mine, s) if bad is None else s in bad):
                tried += not taken(s)  # stepping over the shape's own slots is free
                if bad is None and tried >= 8:
                    bad = placed.clashing(mine)
                u = unmapped_slot(s, use10) if step == 1 else None
                if u is not None:
                    s = int(mapped_slots(np.array([u + 1]), use10)[0])
                    continue
                s += step
                while step == 1 and unmapped_slot(s, use10) is None:
                    s += 1
            placed.add(mine, s)
            used[s0] -= 1
            used[s] = used.get(s, 0) + 1
            now[k] = s
        got = np.asarray(now, pin.dtype)[which]
        at2 = 0
        for j in members:
            out[j] = got[at2:at2 + len(pinned[j])]
            at2 += len(pinned[j])
    return out


SPAN_KEY, SPAN_OFF = 1 << 42, 1 << 40  # span code = key * SPAN_KEY + tick + SPAN_OFF; ticks stay below 2^40


def sorted_spans(notes, split):
    """A track's stretches as sorted (start, end) codes with the key in them; zero-length ones dropped."""
    st = stretches(notes, 0, split)
    st = st[st[:, 2] > st[:, 1]]
    base = st[:, 0] * SPAN_KEY + SPAN_OFF
    order = np.argsort(base + st[:, 1], kind="stable")
    return (base + st[:, 1])[order], (base + st[:, 2])[order], st[:, 1].min(initial=0), st[:, 2].max(initial=0)


class PlacedSpans:
    """Tracks placed so far. Per slot: spans sorted and never overlapping (clashes() relies on it); also in sorted runs
    so a new track is only compared with near spans."""

    def __init__(self):
        self.by_slot = {}  # slot -> (starts, ends, first tick, last tick)
        self.runs, self.coming = [], []  # runs: (starts sorted, ends, slot, longest span); coming: not yet in runs

    def add(self, mine, slot):
        lo, hi, t0, t1 = mine
        if len(lo):
            self.coming.append((lo, hi, slot))
            had = self.by_slot.get(slot)
            if had is not None:
                lo, hi = np.concatenate([had[0], lo]), np.concatenate([had[1], hi])
                order = np.argsort(lo, kind="stable")
                lo, hi, t0, t1 = lo[order], hi[order], min(t0, had[2]), max(t1, had[3])
            self.by_slot[slot] = (lo, hi, t0, t1)

    def clashes(self, mine, slot):
        """mine's spans and a slot -> True if a placed span there overlaps them."""
        lo, hi = mine[0], mine[1]
        had = self.by_slot.get(slot)
        if had is None or not len(lo):
            return False
        at = had[1].searchsorted(lo, "right")  # the slot's first span ending after each of mine starts
        ok = at < len(had[0])
        return bool((had[0][at[ok]] < hi[ok]).any())

    def clashing(self, mine):
        """Slots of placed tracks overlapping mine (touching doesn't count)."""
        lo, hi = mine[0], mine[1]
        out = set()
        if not len(lo):
            return out
        for plo, phi, slot in self.coming:  # built only when asked: most tracks find a free slot first
            self.runs.append((plo, phi, np.full(len(plo), slot, np.int64), int((phi - plo).max())))
            while len(self.runs) > 1 and len(self.runs[-2][0]) <= 2 * len(self.runs[-1][0]):
                (alo, ahi, aslot, al), (blo, bhi, bslot, bl) = self.runs[-2:]
                rlo = np.concatenate([alo, blo])
                order = np.argsort(rlo, kind="stable")
                self.runs[-2:] = [(rlo[order], np.concatenate([ahi, bhi])[order],
                                   np.concatenate([aslot, bslot])[order], max(al, bl))]
        self.coming = []
        for plo, phi, slot, longest in self.runs:
            i0 = plo.searchsorted(lo - longest, "right")  # spans starting before lo - longest can't reach mine
            n = np.maximum(plo.searchsorted(hi, "left") - i0, 0)
            total = int(n.sum())
            if total > len(plo):  # many hits: look each run span up in mine instead
                at = hi.searchsorted(plo, "right")  # mine's first span ending after each run span starts
                hit = at < len(lo)
                hit[hit] = lo[at[hit]] < phi[hit]
                out.update(np.unique(slot[hit]).tolist())
            elif total:
                ends = np.cumsum(n)
                at = np.repeat(i0 - ends + n, n) + np.arange(total)  # every run span starting near each of mine
                hit = phi[at] > np.repeat(lo, n)
                out.update(np.unique(slot[at[hit]]).tolist())
        return out


def in_rounds(note_lists, slot_of, rounds, step, teams=None, stay=None, together=None):
    """Each round of each shape gets its own step-slot blocks past the others' (user 2026-10-17: each round editable
    alone). -> (slots, slot count). teams: an Add between group's steps take rounds together. together: shapes with one
    key alike. stay: per shape, first round keeps its slots (hand-painted colours)."""
    stay = stay or [False] * len(rounds)
    taken = set()
    for s, lst, r, st in zip(slot_of, note_lists, rounds, stay):
        if (r is None or st) and len(lst):
            s = np.broadcast_to(np.asarray(s, np.int64), len(lst))
            taken.update((np.unique(s if r is None else s[np.asarray(r) == 0]) // step).tolist())
    free = (b for b in itertools.count() if b not in taken)
    owners = {}  # a shape, its team, or its key group -> its shapes
    for i, (lst, r) in enumerate(zip(note_lists, rounds)):
        if r is not None and len(lst):
            team = teams[i] if teams else None
            own = ("team", team[0]) if team is not None else (
                ("with", together[i]) if together and together[i] is not None else i)
            owners.setdefault(own, []).append(i)
    out = list(slot_of)
    for mine in owners.values():
        s = np.concatenate([np.broadcast_to(np.asarray(slot_of[i], np.int64), len(rounds[i])) for i in mine])
        rr = np.concatenate([rounds[i] for i in mine])
        move = rr != 0 if any(stay[i] for i in mine) else np.ones(len(s), bool)
        got = s.copy()
        if move.any():
            sm = s[move]
            q = sm // step - int(sm.min()) // step  # block index inside the round
            wide = int(q.max()) + 1
            had, r = np.unique(rr[move], return_inverse=True)  # only the rounds present, no gaps: a sliced piece keeps
            # the whole shape's round numbers (user 2026-10-18)
            blocks = np.fromiter(itertools.islice(free, len(had) * wide), np.int64)
            got[move] = sm % step + step * blocks[r.reshape(-1) * wide + q]
        at = np.cumsum([0] + [len(rounds[i]) for i in mine])
        for k, i in enumerate(mine):
            out[i] = got[at[k]:at[k + 1]]
    return out, max([int(np.max(s)) + 1 for s, lst in zip(out, note_lists) if len(lst)] or [0])
