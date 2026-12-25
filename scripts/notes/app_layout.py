"""Making all the notes of the shapes together: overlaps / channels worked out, shapes laid on tracks, the wrap
rule for notes past the edges, the CC times (moved out of window/app.py; touches no Tk)."""

import json
import numpy as np
from notes.areas import ALL_COLOURS, most_colours
from notes.engine import CLASH, OWN0, aligned_ch, auto_count, heard_way, keeps_laps, off_part, own_slot, past_edges, pasted_notes, remove_across, render, resolve_overlaps, split_overlaps
from files.own_tracks import FILE0, into_ids
from notes.custom import ROUND, capped_colours, has_pattern, tracks_apart, wrap_sliced
from notes.mask import as_used, is_mask, picture_like, pinned_slots, silent, slot_rule
from notes.between import turns as between_turns
from notes.hz_cc import cc_spans
from notes.gateflip import colours_back, unflipped_starts
from notes.recolour import counted_starts, first_starts, is_recoloured, with_most, without_recolour
from notes.sliced import cut_group
from notes.strips import gap_of, has_strips, strip_laps, strip_spans
from notes.hzbass import has_cc, own_channels
from notes.merge import has_colours
from notes import hz_cc
from notes.passengers import spans as passenger_spans
from notes.paths import rows_up_to
from notes.sustain import sustain_on
from notes.tumour import LINE_KINDS
from roll.roll_draw import track_ranks


class Stopped(Exception):
    """Background notes no longer wanted (App.notes_rested)."""


def can_go_in(sh):
    """True if the shape can go into a track you added (not pictures, masks, Hz basses or strip shapes).
      Pasted notes with CC events go in too (user 2026-10-29: what you copy is what you get)."""
    return not (picture_like(sh) or is_mask(sh) or "hz" in sh or has_strips(sh))


def recolour_alone(sh):
    """sh for notes made outside Multi channel: Recolour left out, except a Domino paste (its tracks kept in every
    mode)."""
    if "recolour" not in sh:
        return sh
    if pasted_notes(sh):
        return with_most(sh, False)
    from notes.shape_bend import shape_only, shape_places  # Stir tabs that bend the shape itself stay in every mode.
    from notes.steps import COLOURS
    keep = shape_only(sh["recolour"])
    out = without_recolour(sh)
    if keep:
        out["recolour"] = keep
    if sh.get("off"):  # Off switches follow the kept Shape tabs (renumbered); other colour steps' go with them.
        places = shape_places(sh["recolour"]) if keep else []
        off = []
        for e in sh["off"]:
            if isinstance(e, list) and len(e) == 2 and e[0] in COLOURS:
                if e[0] == "stir" and e[1] in places:
                    off.append(["stir", places.index(e[1])])
                elif e[0] in ("warp", "liquify") and keep and e[0] in keep:  # warp / liquify set to Shape: kept.
                    off.append(list(e))
            else:
                off.append(e)
        if off:
            out["off"] = off
        else:
            out.pop("off", None)
    return out


def colours_apart(sh, mode):
    """True if each colour keeps its own track here: Multi channel always; else Extracts, pictures and Domino pastes
    (user 2026-10-29 / 2026-11-01: what you copy is what you get)."""
    return mode == "auto" or bool(pinned_slots(sh, mode)) or pasted_notes(sh)


def placed_on(sh, own):
    """Tracks the shape is laid on: its into_ids up to the first track of yours that's gone; [] = automatic.
      Each entry: your track's id (>= 0), or -1 - n for an automatic track's slot."""
    out = []
    if not can_go_in(sh):
        return out
    for v in into_ids(sh):
        if v >= 0 and v not in (own or {}):
            break
        out.append(v)
    return out


class Known:
    """Track ids placed_on can see: yours (by_id: {id: track}) and a loaded MIDI's (files)."""

    def __init__(self, by_id, files):
        self.by_id, self.files = by_id, files

    def __contains__(self, v):
        return v in self.by_id or v >= FILE0 and v - FILE0 in self.files

    def __bool__(self):
        return True


def entry_slot(v, own, rule, use10):
    """A placed_on entry's slot now: own_slot for yours, the project's channel rule for automatic tracks."""
    if v >= 0:
        return own_slot(v, own[v])
    return int(as_used(np.array([-1 - v], np.int64), rule, use10)[0])


def laid_slots_of(sh, ids, own, use10):
    """Each placed_on entry's slot now, in order. A colour keeps its own channel (into_ch) while it stays on its home
    track and that track has no channel set in Track Properties; else the track's channel."""
    rule = sh.get("slots10") if isinstance(sh.get("slots10"), bool) else None
    chs = sh.get("into_ch") if isinstance(sh.get("into_ch"), list) else []
    home = sh.get("into_home") if isinstance(sh.get("into_home"), list) else None
    fixed = getattr(own, "fixed", ())

    def own_ch(k, v):
        return (v >= 0 and k < len(chs) and chs[k] >= 0 and v not in fixed
                and (home is None or k < len(home) and home[k] == v))
    return [own_slot(v, chs[k]) if own_ch(k, v) else entry_slot(v, own, rule, use10) for k, v in enumerate(ids)]


def own_chs(sh):
    """(channels, homes), one per "into" entry; -1 = the track's channel."""
    into = into_ids(sh)
    got = aligned_ch(dict(sh, into=into)) if "into_ch" in sh else {}
    chs = got.get("into_ch", [-1] * len(into))
    return chs, got.get("into_home", [v if c >= 0 else -1 for v, c in zip(into, chs)])


def put_rest_ch(sh, chs, homes):
    """Keep the resting colours' channels on the shape; drop them when none has one."""
    if any(c >= 0 for c in chs):
        sh["into_rest_ch"], sh["into_rest_home"] = list(chs), list(homes)
    else:
        sh.pop("into_rest_ch", None)
        sh.pop("into_rest_home", None)


def keep_home(sh):
    """Keep the tracks an Extract's colours came from (into_home) before they are laid elsewhere."""
    if isinstance(sh.get("into_ch"), list) and not isinstance(sh.get("into_home"), list):
        sh["into_home"] = [v for v in into_ids(sh)]


class Channels(dict):
    """{id: channel} of your tracks; fixed = loaded tracks given a channel in Track Properties."""
    fixed = frozenset()


def wrap_landing(n, keys):
    """Wrap rule (user 2026-11-08: Wrap them around): (notes that land, ok = which rows of n land).
      Start cut at beat 0; key mod the project's keys. Export and the piano roll use it too."""
    n = np.array(n, copy=True)
    n[:, 0] = np.maximum(n[:, 0], 0)
    ok = n[:, 1] > n[:, 0]
    n = n[ok]
    n[:, 2] %= keys
    return n, ok


def landing_clashes(rows, real):
    """(start, end, key) of each landing note that overlaps a real note on its key; none when nothing meets."""
    empty = np.zeros((0, 3), np.int64)
    if not len(rows) or not len(real):
        return empty
    real = np.asarray(real)
    k, s, e = real[:, 2].astype(np.int64), real[:, 0].astype(np.int64), real[:, 1].astype(np.int64)
    order = np.lexsort((s, k))
    k, s, e = k[order], s[order], e[order]
    far = int(max(np.abs(s).max(), np.abs(e).max(), np.abs(rows[:, :2]).max())) + 2
    lift = np.int64(2 * far + 1)  # Keys kept apart in one number line: searches never cross keys.
    base = k * lift + far
    place = base + s
    ends = np.maximum.accumulate(base + e)
    rk, rs, re = rows[:, 2].astype(np.int64), rows[:, 0].astype(np.int64), rows[:, 1].astype(np.int64)
    rb = rk * lift + far
    # Latest end of real notes on this key that start before this one ends.
    upto = np.searchsorted(place, rb + re, "left")
    late = np.where(upto > 0, ends[np.maximum(upto - 1, 0)] - rb, rs - 1)
    hit = late > rs
    if not hit.any():
        return empty
    # Clash starts at its own start if one already sounds there, else at the next real start.
    at = np.searchsorted(place, rb + rs, "left")
    before = np.where(at > 0, ends[np.maximum(at - 1, 0)] - rb, rs - 1)
    first = s[np.minimum(at, len(s) - 1)]
    lo = np.where(before > rs, rs, np.maximum(rs, first))
    hi = np.minimum(re, late)
    return np.column_stack([lo, hi, rk])[hit & (hi > lo)]


def wrapped_in(sh, notes, tracks, ppq, keys, notes_tracks):
    """(notes, tracks) with the notes past the keys wrapped back inside (user 2026-11-08: Wrap them around).
      Added before channels and overlaps are worked out, so they're fixed like any note."""
    out = past_edges(sh, keys, ppq)
    if out is None:
        return notes, tracks
    lifted, up, room, later = out
    with rows_up_to(room - 1):
        n, t = notes_tracks(lifted, room)
    if not len(n):
        return notes, tracks
    n, t = off_part(n, t, up, keys, round(later * ppq))
    n, ok = wrap_landing(n, keys)
    if not ok.any():
        return notes, tracks
    if tracks is None and t is None:
        both, tt = np.concatenate([np.asarray(notes).reshape(-1, n.shape[1]), n]), None
    else:
        a = np.zeros(len(notes), np.int64) if tracks is None else np.asarray(tracks, np.int64).ravel()
        b = np.zeros(len(n), np.int64) if t is None else np.asarray(t, np.int64)[ok]
        both, tt = np.concatenate([np.asarray(notes).reshape(-1, n.shape[1]), n]), np.concatenate([a, b])
    order = np.argsort(both[:, 0], kind="stable")
    return both[order].astype(np.asarray(notes).dtype if len(notes) else both.dtype, copy=False), \
        None if tt is None else tt[order]


def whole_tracks(sh, tracks, ppq, keys, notes_tracks):
    """Sorted tracks of a laid shape's colours, counting its kept notes past the keys; None when it has none there."""
    out = past_edges(sh, keys, ppq)
    if out is None:
        return None
    lifted, up, room, later = out
    with rows_up_to(room - 1):
        n, t = notes_tracks(lifted, room)
    if not len(n) or t is None:
        return None
    n, t = off_part(n, t, up, keys, round(later * ppq))
    if not len(n):
        return None
    parts = [np.asarray(t, np.int64).ravel()] + ([np.asarray(tracks, np.int64).ravel()] if tracks is not None else [])
    return np.unique(np.concatenate(parts))


def with_kept(sh, notes, tracks, ppq, keys, make):
    """(notes, tracks) with the notes past the keys / before beat 0 added where they really are.
      A note across beat 0 stays whole (two pieces clashed with notes starting on beat 0)."""
    out = past_edges(sh, keys, ppq)
    if out is None:
        return notes, tracks
    lifted, up, room, later = out
    with rows_up_to(room - 1):
        n, t = make(lifted, room)
    if not len(n):
        return notes, tracks
    n = np.array(n, np.int64, copy=True)[:, :4]
    n[:, 2] -= up
    n[:, :2] -= round(later * ppq)
    inkeys = (n[:, 2] >= 0) & (n[:, 2] < keys)
    off = ~inkeys | (n[:, 0] < 0)
    across = inkeys & (n[:, 0] < 0) & (n[:, 1] > 0)
    a = np.asarray(notes, np.int64).reshape(-1, 4)[:, :4] if len(notes) else np.zeros((0, 4), np.int64)
    ta = np.zeros(len(a), np.int64) if tracks is None else np.asarray(tracks, np.int64).ravel()
    t = None if t is None else np.asarray(t, np.int64).ravel()
    if across.any() and len(a):  # The pieces from beat 0 start at 0; the rest stays the same.
        want = {}
        for r, tr_ in zip(n[across].tolist(), (t[across] if t is not None else np.zeros(int(across.sum()),
                                                                                         np.int64)).tolist()):
            k = (r[1], r[2], r[3], tr_ if tracks is not None else 0)
            want[k] = want.get(k, 0) + 1
        drop = np.zeros(len(a), bool)
        for j in np.flatnonzero(a[:, 0] == 0).tolist():
            k = (int(a[j, 1]), int(a[j, 2]), int(a[j, 3]), int(ta[j]))
            if want.get(k):
                want[k] -= 1
                drop[j] = True
        a, ta = a[~drop], ta[~drop]
    n = n[off]
    if not len(n):
        return notes, tracks
    both = np.concatenate([a, n])
    if tracks is None and t is None:
        tt = None
    else:
        tt = np.concatenate([ta, np.zeros(len(n), np.int64) if t is None else t[off]])
    order = np.argsort(both[:, 0], kind="stable")
    return both[order], None if tt is None else tt[order]


def tall_world(shapes, ppq, keys, notes_tracks):
    """Keep notes made there (user 2026-11-18): all notes laid out as if the roll were taller and the song began earlier.
      Returns (maker, up, later, room), or None when no shape reaches past an edge. Only moved, never spread."""
    lifts = [g for g in (past_edges(sh, keys, ppq) for sh in shapes) if g is not None]
    if not lifts:
        return None
    up = max(g[1] for g in lifts)
    up = -(-up // 12) * 12
    later = max(round(g[3] * ppq) for g in lifts)
    room = up + max([keys] + [g[2] - g[1] for g in lifts])

    def make(s, *more):
        if more:
            return notes_tracks(s, *more)
        n, t = notes_tracks(s)
        n, t = with_kept(s, n, t, ppq, keys, notes_tracks)
        if up or later:
            n = np.array(n, np.int64, copy=True).reshape(-1, 4) if len(n) else np.zeros((0, 4), np.int64)
            n[:, 2] += up
            n[:, :2] += later
        return n, t
    return make, up, later, room


def tall_back(made, shapes, own, up, later, keys, stash, strips=True):
    """all_notes' answer from the tall world, put back: notes inside the keys from beat 0 kept, the rest go to stash["off"].
      Automatic tracks with only kept notes count as having notes."""
    rows = made[2]
    if up or later:
        rows = rows.copy()
        rows[:, 2] -= up
        rows[:, :2] -= later
    inkeys = (rows[:, 2] >= 0) & (rows[:, 2] < keys)
    out = ~inkeys | (rows[:, 0] < 0)
    across = inkeys & (rows[:, 0] < 0) & (rows[:, 1] > 0)  # A note across beat 0 keeps its part from beat 0.
    off = rows[out].copy()
    off[inkeys[out] & (off[:, 1] > 0), 1] = 0
    keep = ~out | across
    rendered = rows[keep]
    if across.any():
        rendered = rendered.copy()
        rendered[across[keep], 0] = 0
    vs = made[4]
    if strips and later:
        vs = {i: ({k: [(s, a - later, b - later) for s, a, b in v] for k, v in s_.items()}
                  if isinstance(i, tuple) and i and i[0] == "strips" else s_) for i, s_ in vs.items()}
    emptied = made[6]
    laid = [i for i, sh in enumerate(shapes) if placed_on(sh, own)]
    if laid and len(off):
        there = np.unique(off[np.isin(off[:, 5], laid), 4])
        there = there[(there >= 0) & (there < OWN0)]
        if len(there):
            emptied = emptied | frozenset(int(s) for s in np.setdiff1d(there, rendered[:, 4]).tolist())
    if stash is not None:
        stash["off"] = off
    # Slots from the heard notes plus automatic tracks holding notes, as the track list counts them.
    auto = [s for s in emptied if 0 <= s < OWN0]
    slots = min(made[3], max(auto_count(rendered[:, 4]), max(auto, default=-1) + 1))
    return made[0], made[1], rendered, slots, vs, made[5], emptied


def all_notes(shapes, ppq, keys, mode, split, all16, notes_tracks, quiet=False, rounds=False, order=False,
              keep=False, busy=None, own=None, stash=None, overlaps=None, wrap=False, kept=False):
    """All shapes' notes together, overlaps / channels worked out. Touches no Tk. Returns (wanted, use10, rendered,
    slots, voice slots, need, emptied). Params: all16 = channel 10 for all; quiet = masks' own notes left out; rounds =
    new channels each Colours round; order = channels 1-16 in order; keep = overlaps keep colours; busy = CC send times;
    own = your tracks; stash = for lay_again; overlaps = Single split / Multi Remove; wrap / kept = notes past the keys
    put back inside / laid with others. Laid shapes: others never step round them; their own overlaps are fixed (not As
    drawn, nor a Domino paste's)."""
    if stash is not None:
        stash.pop("off", None)
        stash.pop("tall", None)
    world = tall_world(shapes, ppq, keys, notes_tracks) if kept and not wrap else None
    if world is not None:
        make, up, later, room = world
        if busy is not None and later:  # CC times move later with the notes.
            busy = [None if b is None else {t: (s + later, e + later) for t, (s, e) in b.items()} for b in busy]
        made = all_notes(shapes, ppq, room, mode, split, all16, make, quiet, rounds, order, keep, busy, own, stash,
                         overlaps)
        if stash is not None:
            stash["tall"] = (up, later, keys)
        return tall_back(made, shapes, own, up, later, keys, stash)
    team_laps = []
    across = bool(overlaps and overlaps.get("across")) and mode == "auto"  # Multi channel's Remove overlaps.
    teams = between_turns(shapes, team_laps)
    # Colours shapes' notes made with their rounds, then taken off the tracks (render's rounds).
    rounds = rounds and mode == "auto"
    took = [rounds and has_colours(sh) and team is None for sh, team in zip(shapes, teams)]
    wide = all16 and mode == "auto"  # Nested / Tiles / Ripples fills with Colours: their pairs go round 16 colours.
    shapes_as = [dict(sh, _most=ALL_COLOURS) if wide and has_pattern(sh) and sh.get("cycle") else sh for sh in shapes]
    asked = [dict(sh, _rounds=True) if r else sh for sh, r in zip(shapes_as, took)]
    got = [notes_tracks(s) for s in asked]
    if wrap:  # Wrap them around: notes past the keys put back inside (App.outgoing).
        got = [wrapped_in(s, n, t, ppq, keys, notes_tracks) for s, (n, t) in zip(asked, got)]
    laps = [np.asarray(t, np.int64) // ROUND if r and t is not None else None for (_, t), r in zip(got, took)]
    got = [(n, t % ROUND) if lap is not None else (n, t) for (n, t), lap in zip(got, laps)]
    if rounds:
        laps = [np.full(len(n), tl, np.int64) if tl is not None else lap
                for (n, _), lap, tl in zip(got, laps, team_laps)]
    # Channel per strip: each strip of a pasted track gets its own round (strips.py).
    strips = [mode == "auto" and has_strips(sh) and t is not None for sh, (_, t) in zip(shapes, got)]
    laps = [strip_laps(n, t, gap_of(sh)) if s else lap for sh, (n, t), lap, s in zip(shapes, got, laps, strips)]
    # Pieces sliced from one paste with one setting are worked out together (one channel per strip).
    together = [(sh["paste"], gap_of(sh)) if s and isinstance(sh.get("paste"), str) else None
                for sh, s in zip(shapes, strips)]
    for key in {k for k in together if k is not None}:
        mine = [i for i, k in enumerate(together) if k == key]
        if len(mine) > 1:
            joined = strip_laps(np.concatenate([got[i][0] for i in mine]),
                                np.concatenate([np.asarray(got[i][1], np.int64) for i in mine]), key[1])
            at = np.cumsum([0] + [len(got[i][0]) for i in mine])
            for k, i in enumerate(mine):
                laps[i] = joined[at[k]:at[k + 1]]
    # Masks whose own notes don't sound get none (mask.py).
    off = [silent(sh) or quiet and is_mask(sh) for sh in shapes]
    got = [(n[:0], None if t is None else t[:0]) if o else (n, t) for o, (n, t) in zip(off, got)]
    laps = [lap[:0] if o and lap is not None else lap for o, lap in zip(off, laps)]
    into = [placed_on(sh, own) for sh in shapes]
    # New channels each Colours round: each round's colours get their own tracks (user 2026-10-26).
    inside = {i: (got[i][0], np.asarray(got[i][1], np.int64) + laps[i] * ROUND) if rounds and laps[i] is not None
              and got[i][1] is not None else got[i] for i, p in enumerate(into) if p}
    got = [(n[:0], None if t is None else t[:0]) if i in inside else (n, t) for i, (n, t) in enumerate(got)]
    laps = [lap[:0] if i in inside and lap is not None else lap for i, lap in enumerate(laps)]
    # Keep notes made there: a laid shape's colours counted over its notes past the keys too (user 2026-11-14).
    whole = {i: whole_tracks(asked[i], inside[i][1], ppq, keys, notes_tracks) for i in inside} if kept else None
    # At most 15 colours (user: a MIDI player shows no more either); extras merge into the last.
    # Hz bass layers clashing with another's: another channel, not a colour.
    # Hz bass with its own channel per note: one channel per voice, not a colour.
    wanted = [0 if t is None or "notes" in sh or own_channels(sh.get("hz")) else len(np.unique(np.asarray(t) % CLASH))
              for sh, (_, t) in zip(shapes, got)]
    most = most_colours(all16)
    got = [(n, capped_colours(t % CLASH, most) + t // CLASH * CLASH if w > most else t) for (n, t), w in zip(got, wanted)]
    # Pictures using channel 10: one project setting, kept with each picture; Apply mask copies too.
    # Turn into plain notes / plain shapes: "solid", other shapes step round its channels.
    pins = [pinned_slots(sh, mode) and ("solid" if sh.get("made") in ("plain", "path", "leftovers") else True)
            for sh in shapes]
    rules = [slot_rule(sh) if pin else None for sh, pin in zip(shapes, pins)]
    use10 = any(r is True for r in rules) or any(shapes[i].get("slots10") is True for i in inside)
    # Pinned tracks made with channel 10 skipped stay on their channels while it's used.
    got = [(n, as_used(t, r, use10 or all16)) for (n, t), r in zip(got, rules)]
    # With all16, shapes use channel 10 too, but only as their 16th (render's "all" / "order").
    # Merged shapes and Nested / Tiles / Ripples fills take channels by colour number, not by start (a flipped or moved
    # copy keeps its colours, user). Pasted notes go by track: channel order kept (user 2026-10-22).
    # Pasted notes' passengers: each track's on its slot; a Domino paste's in every mode.
    voice_slots = {i: None for i, sh in enumerate(shapes) if own_channels(sh.get("hz")) or "cc" in sh} \
        if mode == "auto" else {i: None for i, sh in enumerate(shapes) if "cc" in sh and pasted_notes(sh)}
    note_slots = {i: None for i, (sh, s) in enumerate(zip(shapes, strips)) if s and "cc" in sh}
    # A sliced piece with Colours: by colour number too, so it keeps the whole's colours (user 2026-11-02: a piece
    # starting on the 3rd colour began again from the 1st).
    # Wrapped slices: slice 1 = the shape's own colour, the next ones in order (user 2026-11-23).
    ordered = [bool(sh.get("merge")) or has_pattern(sh) or "notes" in sh or wrap_sliced(sh)
               or bool(sh.get("cut") or sh.get("cut_of")) and has_colours(sh, turns=True) for sh in shapes]
    # A recoloured shape's colours each count as starting where they did before (keep channels).
    backs = [recolour_back(s, notes_tracks, dict(s_as, _rounds=True) if r else s_as, n, t)
             if mode == "auto" and not o and t is not None and is_recoloured(s) else colours_back(s)
             for s, s_as, r, o, (n, t) in zip(shapes, shapes_as, took, ordered, got)]
    # A one-colour piece gets one track too, so its whole's pieces share it.
    rendered, slots = render([n for n, _ in got], mode, split,
                             [np.zeros(len(n), np.int64) if t is None and mode == "auto" and len(n) and cut_group(sh)
                              else t for (n, t), sh in zip(got, shapes)],
                             [tracks_apart(sh) or is_recoloured(sh) for sh in shapes],  # Split: from one colour.
                             pins, ("order" if order else "all") if all16 else use10, teams,
                             # A cut shape's pieces like a paste's: one channel per colour across them.
                             [sh.get("paste") if "notes" in sh else ("cut", cut_group(sh)) if cut_group(sh) else None
                              for sh in shapes],
                             # A Domino paste keeps its own overlaps outside Single channel (user 2026-10-30), not with
                             # Remove overlaps ticked (user 2026-11-06).
                             [sustain_on(sh) or sh.get("held") is True or mode == "auto" and keeps_laps(sh)
                              and not across for sh in shapes],
                             backs, ordered, laps, keep,
                             [s or r and not has_colours(sh, turns=True) for sh, r, s in zip(shapes, took, strips)],
                             voice_slots,
                             busy, together, note_slots, [pasted_notes(sh) for sh in shapes],
                             # Keep colours: a cut shape's pieces move as one shape.
                             groups=[cut_group(sh) for sh in shapes] if keep else None,
                             overlaps=overlaps and {"way": overlaps.get("way", "stretch")})
    way = (overlaps or {}).get("way", "stretch")
    if stash is not None:  # What App.fit_into's lay_again needs, kept in the stash.
        stash.update(inside=inside, rendered=rendered, slots=slots, base10=any(r is True for r in rules),
                     all16=all16, mode=mode, overlaps=overlaps if across else None, way=way, whole=whole)
    rendered, slots, need, laid, only_kept = lay_inside(rendered, slots, inside, shapes, own, use10 or all16, mode,
                                                        way, whole)
    emptied = frozenset()
    if across and len(rendered):  # Remove overlaps: after the laid shapes are in, so your tracks take part too.
        rendered, emptied = cut_across(rendered, shapes, overlaps)
    emptied = emptied | only_kept  # Tracks with only notes past the keys: listed and written like emptied ones.
    voice_slots.update(laid)
    for i, s in note_slots.items():  # Channel per strip with CCs: each strip's slot + time (App.cc_messages).
        if s is not None and len(s):
            voice_slots[("strips", i)] = strip_spans(got[i][0], got[i][1], s)
    if stash is not None:
        stash["voice_slots"] = voice_slots
    return (wanted, use10 or all16, rendered, slots, {i: s for i, s in voice_slots.items() if s is not None}, need,
            emptied)


def cut_across(rendered, shapes, overlaps):
    """all_notes' Remove overlaps step (engine.remove_across): returns (notes, automatic tracks left without notes).
      Track order is the list's as it was before the cut (user 2026-11-06), so nothing moves.
      Emptied tracks still count as having notes (App.cut_emptied). Loaded MIDI tracks come first, in list order."""
    held = np.flatnonzero([sustain_on(sh) or sh.get("held") is True for sh in shapes])
    before = np.unique(rendered[:, 4])
    files = overlaps.get("files") or ()
    out = remove_across(rendered, np.isin(rendered[:, 5], held), overlaps,
                        lambda n: track_ranks(n[:, 4], overlaps.get("own") or (), files=files)[0])
    gone = np.setdiff1d(before, np.unique(out[:, 4]) if len(out) else before[:0])
    return out, frozenset(int(s) for s in gone.tolist() if s < OWN0)


def lay_inside(rendered, slots, inside, shapes, own, use10, mode, way="stretch", whole=None):
    """Puts the shapes laid on tracks on them, after the other notes. Returns (rendered, slots, need, laid, only_kept).
    need: colours per shape; laid: {shape: {pasted track: slot}} for CC events (Multi only); whole: whole_tracks'
    colours, or None."""
    need, laid, past = {}, {}, set()
    if not inside:
        return rendered, slots, need, laid, frozenset()
    parts, together = [rendered], []
    for i, (n, t) in inside.items():
        sh = shapes[i]
        every = None if whole is None else whole.get(i)
        if every is not None and len(every) and t is not None:
            colour = np.searchsorted(every, np.asarray(t, np.int64)).astype(np.int64)
            need[i] = len(every)
        else:
            colour = (np.unique(np.asarray(t, np.int64), return_inverse=True)[1].ravel() if t is not None and len(n)
                      else np.zeros(len(n), np.int64))
            need[i] = int(colour.max()) + 1 if len(n) else 0
            if every is not None and len(every):  # All its notes on the keys make one colour; more past them.
                need[i] = max(need[i], len(every))
        ids = placed_on(sh, own)
        if not ids:
            continue
        on = np.array(laid_slots_of(sh, ids, own, use10), np.int64)
        # Single channel / As drawn: every colour on its first track. An Extract keeps its channels, pasted notes their
        # tracks (user 2026-10-29: what you copy is what you get).
        kept = colours_apart(sh, mode)
        if not kept:
            colour = np.zeros_like(colour)
        if every is not None and len(every):
            past.update(int(on[min(k, len(ids) - 1) if kept else 0]) for k in range(len(every)))
        if kept and "cc" in sh and t is not None and len(n):  # Each pasted track's CC events go with its colour.
            tracks = np.unique(np.asarray(t, np.int64))
            laid[i] = {int(u): int(on[min(k, len(ids) - 1)]) for k, u in enumerate(tracks.tolist())}
        # A Domino paste keeps its own overlaps in Multi channel too, as copied (user 2026-10-30).
        fix = mode != "raw" and not sustain_on(sh) and sh.get("held") is not True and not (
            mode == "auto" and keeps_laps(sh))
        if mode == "single" and fix:  # Single channel: no overlaps between shapes on one track either (user
        # 2026-10-26).
            together.append(in_track(n, on[np.minimum(colour, len(ids) - 1)], i, False))
        else:
            parts.append(in_track(n, on[np.minimum(colour, len(ids) - 1)], i, fix, way))
    if together:  # Pinned on one of Spiderweb's tracks: with the notes already there.
        together = np.concatenate(together)
        there = np.isin(rendered[:, 4], np.unique(together[together[:, 4] < OWN0, 4]))
        if there.any():  # Sustained / held shapes and pictures keep their overlaps, as in render.
            keeps = np.array([sustain_on(s) or s.get("held") is True or picture_like(s) for s in shapes] + [True])
            there &= ~keeps[np.minimum(rendered[:, 5], len(shapes))]
        if there.any():
            parts[0] = rendered[~there]
            together = np.concatenate([rendered[there], together])
        parts.append(fix_rows(together, way))
    rendered = np.concatenate(parts)
    # Automatic tracks holding only a laid shape's notes past the keys count as having notes, like emptied ones (user
    # 2026-11-14).
    only_kept = frozenset(s for s in past if 0 <= s < OWN0) - set(np.unique(rendered[:, 4]).tolist())
    return rendered, max(slots, auto_count(rendered[:, 4])), need, laid, only_kept  # Automatic tracks the shapes were
    # pinned on.


def lay_again(made, stash, shapes, own):
    """all_notes' answer again when only laid shapes moved; None = run all_notes again."""
    inside = stash.get("inside")
    if inside is None or {i for i, sh in enumerate(shapes) if placed_on(sh, own)} != set(inside):
        return None
    use10 = stash["base10"] or any(shapes[i].get("slots10") is True for i in inside)
    if (use10 or stash["all16"]) != made[1]:
        return None
    rendered, slots, need, laid, only_kept = lay_inside(stash["rendered"], stash["slots"], inside, shapes, own,
                                                        made[1], stash["mode"], stash.get("way", "stretch"),
                                                        stash.get("whole"))
    emptied = frozenset()
    if stash.get("overlaps") and len(rendered):  # overlaps are cut again after laying out
        rendered, emptied = cut_across(rendered, shapes, stash["overlaps"])
    emptied = emptied | only_kept
    got = made[0], made[1], rendered, slots, {**made[4], **laid}, need, emptied
    if stash.get("tall"):  # tall layouts are put back the same way (strips=False: made[4] is back already)
        up, later, keys = stash["tall"]
        return tall_back(got, shapes, own, up, later, keys, stash, strips=False)
    return got


def in_track(notes, slots, owner, fix, way="stretch"):
    """A shape's notes on hand-added tracks as rendered rows; fix = resolve their overlaps per track."""
    rows = np.zeros((len(notes), 6), np.int64)
    rows[:, :4], rows[:, 5], rows[:, 4] = notes, owner, slots
    return fix_rows(rows, way) if fix else rows


def as_heard(sh, mode, rule, kept=False):
    """sh as made in this Channels mode, under its own _heard key so each mode's notes are kept apart; kept: cut line
    notes before beat 0 count too."""
    way = heard_way(sh, mode, rule)
    if way:
        return dict(sh, _heard=way)
    if (mode != "raw" and isinstance(sh.get("cut"), dict) and sh.get("kind") in LINE_KINDS and not sustain_on(sh)
            and sh.get("held") is not True):
        # cut line piece with its overlaps fixed: its cut half reads the velocity heard in this mode (user 2026-11-19:
        # lines' own overlaps)
        out = dict(sh, _cut_heard=(rule or {}).get("way") or "stretch")  # stretch or split
        if kept:
            out["_cut_kept"] = True
        if mode == "auto":  # Multi: a cut half hears only its own piece's notes
            out["_cut_own"] = True  # user 2026-11-20, case 111186177
        return out
    return sh


def fix_rows(rows, way="stretch"):
    """Rendered rows with overlaps fixed per track: stretch (default) or split (way "split")."""
    if not len(rows):
        return rows
    rows = rows.copy()
    ids, rows[:, 4] = np.unique(rows[:, 4], return_inverse=True)  # small ids while fixing: owner numbers are huge
    rows = split_overlaps(rows) if way == "split" else resolve_overlaps(rows)
    rows[:, 4] = ids[rows[:, 4]]
    return rows


def recolour_back(sh, notes_tracks, made_as, notes, tracks):
    """render's back for a recoloured shape (Amount 0 = Off's channels)."""
    bn, bt = notes_tracks(without_recolour(made_as))
    if bt is None or not len(bn):
        return colours_back(sh)
    back = colours_back(sh)  # counted by unflipped start
    return counted_starts(notes, tracks, first_starts(bn, bt, unflipped_starts(bn) if back else None),
                          unflipped_starts(notes) if back else None)


def sends_cc(sh):
    """Hz bass shape -> True when it sends CC lines."""
    return sh.get("kind") is not None and has_cc(sh.get("hz") or {})


def cc_busy(shapes, ppq, mode):
    """Per shape: {track: (start, end)} of the CC lines holding its channel, else None (user 2026-10-21: either
    split)."""
    if mode != "auto":  # Domino paste's tracks: Multi channel rules in every mode
        if not any("cc" in sh and pasted_notes(sh) for sh in shapes):
            return None
        return [passenger_spans(sh, ppq) or None if "cc" in sh and pasted_notes(sh) else None for sh in shapes]
    if not any(sends_cc(sh) or "cc" in sh for sh in shapes):
        return None
    # pasted notes' CCs too: channel held from first to last event
    return [cc_spans(sh, ppq, float(sh["hz"]["bpm"])) or None if sends_cc(sh) else
            passenger_spans(sh, ppq) or None if "cc" in sh else None for sh in shapes]


def cc_texts(shapes, mode):
    """Cache key for cc_busy: run-on ring and each CC Hz bass's text (_memo left out)."""
    if mode != "auto" or not any(sends_cc(sh) for sh in shapes):
        return None
    return (hz_cc.auto_ring, tuple(json.dumps(dict(sh, hz={k: v for k, v in sh["hz"].items() if k != "_memo"}),
                                              sort_keys=True, default=repr) if sends_cc(sh) else None
                                   for sh in shapes))
