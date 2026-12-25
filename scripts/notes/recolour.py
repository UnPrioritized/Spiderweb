"""Recolour (side panel under Colours, window/panel_recolour.py; asked by a user for their note art, 2026-10-25):
a shape's notes keep their keys, starts and gates, only which colour each one has changes.

Shuffle: the colours the shape already has go round its notes. Amount (0-100 %) = how many notes get a new one,
each picked at random among its set's colours (by their Shares). STEADY: each note's dice come from the note
itself (start, end, key counted from the shape's first tick and lowest key, its colour before) and the shape's seed
(New shuffle = another seed), so drawing again or moving the shape gives the same colours and an edit only changes
the notes it touches (a copy looks the same until its own New shuffle). Each note keeps its Colours round ("Repeated
colours get new channels"). The notes are first settled as they sound with Recolour off (settled: a note cut by
a later one of its colour stays cut), then two notes on one key sounding together (different colours, else they'd
have been settled) never end up on one colour (they'd cut or merge each other); touching end to start is fine.
Only in Multi channel (App.notes_tracks leaves it out otherwise: in one channel it could only change overlaps).

The shape's colours keep the channels they had before (App all_notes: each colour counted as starting where it
started before, render's back), so Amount 0 looks like Off.

Everything is worked out on the colours WITHOUT their Colours round, each note's round put back after: "Repeated
colours get new channels" moves channels, never colours (user 2026-10-25: ticking it shifted the colours).
COLOUR SETS (colour_sets): a shape with more than SET colours (pasted notes' tracks) is cut into sets of SET in
track order (never by Use channel 10 / the rounds tick: both change no colour). Each note is shuffled within its own
set unless "Mix across sets" (rc "mix"). Shares (rc "shares", % by place in the set) = how likely each colour is
for a note that changes; "colours" = how many each set uses, its own ones first, then new ones (new channels; at
most rc "most": 15, 16 with Use channel 10).
SPLIT (works from one colour; Colours not set = 2): Split: Scattered ("scatter") = Amount of the notes torn off their
colour onto another one (never their own, by Shares). Split: Clumps ("clumps") = the shape's box cut into colour
areas (areas: bands / swirl / wedges, Shares = each area's size), Amount = how rough their edges are.
Per chord / Per run (rc "by"): the notes of one chord (one start) / one run (touching end to start on a key) share
one throw of the dice, the first note's, so they change together and take one colour.
"""

import heapq
import json
import math
import random
import weakref
from collections import OrderedDict

import numpy as np

from files.speed import key_sort, loops
from notes.basics import number
from notes.custom import ROUND


def _numpy_atan2_exact():
    """True if NumPy's arctan2 gives the same floats as math.atan2 here. With AVX-512 on Linux it can be a last digit
    off, and the Stir's spots then differ from the own loops'."""
    q = np.linspace(-7.3, 7.9, 4001)
    p = q[::-1] * 1.37 + 0.11
    return all(float(a) == math.atan2(y, x) for a, y, x in zip(np.arctan2(q, p), q, p))


_EXACT_ATAN2 = np.frompyfunc(math.atan2, 2, 1)


def atan2(y, x):
    """arctan2 of y, x: NumPy's, or math.atan2 per item where NumPy differs."""
    if _ATAN2_SAME:
        return np.arctan2(y, x)
    return _EXACT_ATAN2(y, x).astype(np.float64)


_ATAN2_SAME = _numpy_atan2_exact()

MODES = ("shuffle", "scatter", "clumps")
KEEP = "keep"  # No colour step: only the stir, warp or liquify runs.
KEEP_KEYS = ("mode", "seed", "stir", "frame", "whole", "most", "ppq", "turned", "turns", "liquify", "warp", "order",
             "stir_held", "_upto")  # What mode KEEP reads.
# "liquify": the Liquify brush's bend map (notes/liquify.py), applied after the stirs and the Warp.
# "warp": the Warp grid (notes/warp.py): after the stirs, before the Liquify (user decided on 2026-11-09: fixed order).
# "turned": colours swapped by Reverse track order: [[before, now], ...], moved colours only. Runs after the stir: the
# stir reads
# the colours before the swap, so stirring the swapped colours again gives another pattern.
SPLIT = ("scatter", "clumps")  # Split modes: start from one colour (two when Colours is unset).
BY = ("note", "chord", "run")
PATTERNS = ("bands", "swirl", "wedges")  # Split: Clumps' area shapes.
TIGHT, MOST_TIGHT = 1.0, 50.0  # Swirl tightness: turns from the centre to the edge.
MOST_PUSH = 8  # Push steps each way.
MOST_SEED = 2 ** 31 - 1
STIR_DEFAULTS = {
    "turn": 0.0,  # degrees
    "twist": 0.0,  # whole turns, most near the Centre point
    "centre": [50.0, 50.0],  # % across, % up the colour box
    "sets": "stay",  # STIR_SETS
    "edge": "escape",  # STIR_EDGES
    "squeeze": True,  # the colours' middle taken to the Centre point; off = only the turn / twist happens there
    "reach": None,  # the area's diameter, % of the colour box; None = the whole shape
    "area": "circle",  # the area's shape, STIR_AREAS / DRAWN (user's own idea 2026-11-04)
    "round": False,  # the area measured as "seen" (user's own idea 2026-11-04)
    "stretch": 100.0,  # the area's width %, with or without "round" (user picked "works either way")
    "stretch_up": 100.0,  # its height % (user 2026-11-06: Size = the base, both stretched from it)
    "spin": False,  # Turn / Twist measured as "seen" too
    "seen": None,  # beats per key on screen when a "round" tick was ticked; zoom never changes it afterwards
    "flip_side": False,  # colours mirrored at the notes' outline
    "flip_up": False,
    "spot": None,  # the area's own middle [% across, % up]; None = on the Centre point (user 2026-11-04)
    "shape": None,  # a drawn area's own copy (user 2026-11-04): {"name", "loops" in a 0..1 box (v up), "aspect"}
    "tilt": 0.0,  # the area turned, degrees counterclockwise
    "skew": 0.0,  # the area's top slid along by this much of its height
    "hard": False,  # cut clean at the area's edge, else a soft fade
    "area_turn": True,  # (area_...: the area limits that part, else it works on the whole shape)
    "area_twist": True,
    "area_squeeze": True,
    "reverse": False,  # the tracks' order turned round inside the area
    "flip_in": "whole",  # FLIP_IN
    "flip_by": "time",  # FLIP_BY
    "mirror": "shape",  # MIRROR
    "size_of": "box",  # SIZE_OF
    "size_mix": None,  # only Add between's steps, never set from the window: part way between two SIZE_OF kinds
    "flip_of": "before",  # FLIP_OF
    "smooth": 0.0,  # Smooth corners for the flips, % of the height (width upside down); 0 = sharp, a straight seam
    "bend_smooth": 0.0,  # the same for Bend with the outline (user picked a setting)
    "bulge": 0.0,  # %: + swells out from the middle, - pinched in; laid over the finished bend
    "area_bulge": True,
    "polar": 0.0,  # Straight to round, % (this one to "area_wring": user 2026-11-07)
    "ripple": 0.0,  # wave height, % of the box
    "ripple_len": 10.0,  # wave length, % of the box
    "ripple_kind": "side",  # RIPPLE_KINDS
    "kaleido": 0,  # slices, 0 = off
    "kaleido_turn": 0.0,  # degrees
    "wring": 0.0,  # Twist along a line: turns at its far end
    "wring_angle": 0.0,  # that line's angle, degrees
    "round_edge": "cut",  # how polar / kaleido end at the area's edge; "fade" smeared them (user: "it can be a choice")
    "area_polar": True,
    "area_ripple": True,
    "area_kaleido": True,
    "area_wring": True,
    "moves": "colours",  # STIR_MOVES (user 2026-11-16: one choice per tab)
    "bulge_out": None,  # Bulge reaches past the box; None = on for Shape tabs, off for Colours (user 2026-11-17)
    "bend_colours": True,  # Shape tabs: notes keep the colours they came with (user 2026-11-17: on)
    "chop": True,  # Shape tabs: Cut notes where bent (user 2026-11-17: on); off = the outline bent, notes laid again
    "shape_edge": "escape",  # SHAPE_EDGES; its own key: "edge" must not cut a tab switched to Shape (user 2026-11-24)
    "fit_way": "keep",  # FIT_WAYS
}
# shape_edge, notes past the box: left / cut at its sides / shrunk inside / mirrored back / the same, edge rows twice /
# in again from the other side.
# Bends in this order, as SEEN: Turn / Twist, polar, wring, ripple, kaleido, bulge; each round the Centre point, or the
# area's middle.
SHAPE_EDGES = ("escape", "cut", "fit", "bounce", "bounce2", "wrap")  # (user: Bounce / Wrap too; after each tab's own bend)
FIT_WAYS = ("keep", "stretch")
STIR_MOVES = ("colours", "shape")
RIPPLE_KINDS = ("side", "up", "rings")
ROUND_EDGES = ("cut", "fade")
MOST_SLICES = 32
MOST_RIPPLE, MOST_RIPPLE_LEN, LEAST_RIPPLE_LEN = 100.0, 200.0, 0.5
MOST_WRING = 50.0
SETTINGS_ONLY = {"smooth", "bend_smooth", "ripple_len", "ripple_kind", "kaleido_turn", "wring_angle", "bulge_out",
                 "bend_colours", "chop", "shape_edge", "fit_way"}  # (alone: no stir; "moves" alone IS kept)
MOST_BULGE = 1000.0  # (past ~300 thin stripes turn to confetti; user 2026-11-07: room for big shapes)
MOST_SMOOTH, NEW_SMOOTH = 100.0, 20.0  # (new stirs start at 20: the least that took a tester's seams away)
MOST_REACH_INSIDE = 2000.0  # (Size counted by the circle inside: as far as the box's own 200 %)
FLIP_BY = ("time", "order")  # (order: each key row's 1st note <-> its last; old ways stay the defaults: user)
MIRROR = ("shape", "area")  # (area: only that part flips, in place)
FLIP_OF = ("before", "after")  # (flips mirror the colours before this stir bends them / its finished pattern)
SIZE_OF = ("box", "inside", "around")  # (100 % = the box / the circle inside it / round its corners: user 2026-11-05)
SIZE_SHARE = {"box": 0.0, "inside": 1.0, "around": -1.0}  # (each one's place on size_mix's line)
FLIP_IN = ("whole", "inside", "outside")
MOST_SKEW = 10.0
SPOT_LEAST, SPOT_MOST = -1000.0, 1100.0  # (% of the box; far away = gently curved bands, user 2026-11-10)
MOST_REACH, LEAST_REACH = 200.0, 0.01  # (% of the box, however Size is counted: user 2026-11-06)
MOST_TURN = 360000.0  # (only so a file can't hold nonsense; user 2026-11-04 dropped +-360)
MOST_STRETCH, LEAST_STRETCH = 1000.0, 10.0
STIR_AREAS = ("circle", "square", "diamond")  # (Size = its width / side / tip to tip)
DRAWN = "drawn"  # (an area shaped like a library drawing)
MOST_SHAPE_POINTS = 20000  # (a drawn area's outline points; more = the shape dropped)
MAKE_SHAPE_POINTS = 2000  # (a new one's: every undo step carries the outline, the fade looks the same)
FIELD_STEPS = 200  # (spots along a drawn area's longer side its distances are worked out on)
FIELD_PIECES = 600  # (outline pieces they are worked out from, at most)
MOST_STIRS = 20
STIR_SETS = ("stay", "move")  # (with 2+ colour sets: each note keeps its set / takes the found colour itself)
STIR_EDGES = (  # (colours stirred past the edge)
    "escape",  # gone
    "wrap",  # back in on the other side of the NOTES (each key row's own span)
    "repeat",  # the same, by whole repeats of the colours (user 2026-11-10)
    "bounce",  # run backwards, end note once: 1 2 3 2 1 (user 2026-11-10)
    "bounce2",  # end note twice: 1 2 3 3 2 1
    "cut",  # back in on the other side of the BOX, the outline cutting it out
    "bend",  # each key row stretched to the box first
)
BOUNCES = ("bounce", "bounce2")
WRAPS = ("wrap", "repeat") + BOUNCES  # Edges that Rows.wrapped brings back in.
BLEND_DEFAULTS = {"angle": 0.0, "tight": TIGHT, "centre": [50.0, 50.0], "push": [0, 0],
                  "stir": STIR_DEFAULTS}  # Defaults left out when saved; Add between blends from them.
MOST = 15  # Colours a set may use (16 with Use channel 10).
SET = 15  # Colours in one colour set (always 15: the channel 10 tick changes no colour).


def clean_recolour(r):
    """Saved sh["recolour"] -> clean dict, or None. mode, amount, seed; then (when set) shares, pins, colours, mix, by,
    pattern, angle, tight, centre, push, frame, cut_frame, whole, stir, liquify, warp, turned, turns, stir_held,
    order."""
    if not isinstance(r, dict) or r.get("mode") not in MODES + (KEEP,):
        return None
    stir = clean_stir(r.get("stir"))
    from notes.liquify import clean_liquify
    liquify = clean_liquify(r.get("liquify"))
    from notes.warp import clean_warp
    warp = clean_warp(r.get("warp"))
    a = r.get("amount", 100)
    if not number(a):
        a = 100
    s = r.get("seed", 1)
    if not number(s):
        s = 1
    out = {"mode": r["mode"], "amount": round(min(max(float(a), 0.0), 100.0), 3),
           "seed": int(min(max(s, 0), MOST_SEED))}
    sh = r.get("shares")
    if isinstance(sh, list) and 0 < len(sh) <= 16 and all(number(x) and x >= 0 for x in sh) and sum(sh) > 0:
        out["shares"] = [round(min(float(x), 100.0), 3) for x in sh]
    n = r.get("colours")
    if number(n) and n == int(n) and 2 <= n <= 16:
        out["colours"] = int(n)
    pins = r.get("pins")
    if isinstance(pins, list):
        pins = sorted({int(p) for p in pins if number(p) and p == int(p) and 0 <= p < 16})
        if pins:
            out["pins"] = pins
    if r.get("mix") is True:
        out["mix"] = True
    if r.get("by") in BY[1:]:
        out["by"] = r["by"]
    if r.get("pattern") in PATTERNS[1:]:
        out["pattern"] = r["pattern"]
    a = r.get("angle")
    if number(a) and abs(a) <= 360 and round(a, 3):
        out["angle"] = round(float(a), 3)
    t = r.get("tight")
    if number(t) and 0 <= t <= MOST_TIGHT and round(t, 3) != TIGHT:
        out["tight"] = round(float(t), 3)
    c = r.get("centre")
    if isinstance(c, list) and len(c) == 2 and all(number(x) and 0 <= x <= 100 for x in c) and c != [50, 50]:
        out["centre"] = [round(float(x), 3) for x in c]
    p = r.get("push")
    if isinstance(p, list) and len(p) == 2 and all(number(x) and x == int(x) and abs(x) <= MOST_PUSH for x in p) \
            and any(p):
        out["push"] = [int(x) for x in p]
    f = r.get("frame")
    if isinstance(f, list) and all(number(x) for x in f) and tuple(f) in FRAMES and tuple(f) != SAME:
        out["frame"] = [int(x) for x in f]
    f = r.get("cut_frame")  # Frame of a Stir piece when cut: its whole's frame, or SAME.
    if isinstance(f, list) and all(number(x) for x in f) and tuple(f) in FRAMES:
        out["cut_frame"] = [int(x) for x in f]
    w = r.get("whole")
    if isinstance(w, list) and len(w) == 6 and all(number(x) and x == int(x) and abs(x) < 1 << 40 for x in w) \
            and w[4] >= 0 and w[5] >= 0 and any(w[:4]):
        out["whole"] = [int(x) for x in w]
    if stir:
        out["stir"] = stir
    if liquify:
        out["liquify"] = liquify
    if warp:
        out["warp"] = warp
    tw = clean_turned(r.get("turned"))
    if tw:
        out["turned"] = tw
    ts = r.get("turns")  # One swap per Reverse step; old files have only turned.
    if isinstance(ts, list):
        ts = [x for x in (clean_turned(t) for t in ts[:MOST_TURNS]) if x]
        if ts != ([tw] if tw else []):
            out["turns"] = ts
    if out["mode"] == KEEP and not stir and not liquify and not warp and not turns_of(out):
        return None  # Off with nothing left; a Reverse step alone stays.
    a = r.get("stir_held")  # Stir tabs back at defaults, kept in the order (user decided on 2026-11-10: they keep their
    # places).
    if number(a) and a == int(a) and 1 <= a <= MOST_STIRS and not stir:
        out["stir_held"] = int(a)
    o = r.get("order")
    if o is not None:
        o = order_of(dict(out, order=o))
        if not is_default_order(o, out):
            out["order"] = o
    return out


# Order of colour steps: mode, stir (nth Stir tab), warp, liquify, turned. Saved only when not default_order; new steps
# go last (user decided on 2026-11-10).
# page: the nth note tool page; colour steps before it run on the notes before that page (user decided on 2026-11-10).
# Pages missing from the order go after the last page entry (first if none). Pages keep their tab order among
# themselves.
ORDER_KINDS = ("mode", "stir", "warp", "liquify", "turned")
PAGE = "page"
MOST_PAGES = 2000  # Same as fx.MAX_STEPS.
MOST_TURNS = 20  # Most Reverse steps a shape may hold.


def turns_of(rc):
    """Reverse swaps of rc in order: its turns, or the one turned (old files)."""
    rc = rc or {}
    if "turns" in rc:
        return list(rc["turns"])
    return [rc["turned"]] if rc.get("turned") else []


def moves_colours(kind, d):
    """Does this Liquify / Warp move colours? Not with a freeze mask or split lines alone; hidden or at strength 0 still
    counts."""
    if not d:
        return False
    if kind == "liquify":
        return bool(d.get("map"))
    return (any(v for p in d.get("pts", ()) for v in p) or any(e[2] or e[3] for e in d.get("h", ()))
            or bool(d.get("in")))


def order_counts(rc):
    """Steps of each kind in rc (a Stir counts once per tab, or stir_held)."""
    rc = rc or {}
    st = rc.get("stir")
    n = len(st) if isinstance(st, list) else int(bool(st))
    return {"mode": int(rc.get("mode") in MODES), "stir": n or int(rc.get("stir_held") or 0),
            "warp": int(moves_colours("warp", rc.get("warp"))),
            "liquify": int(moves_colours("liquify", rc.get("liquify"))),
            "turned": len(turns_of(rc))}


def default_order(rc):
    """Default order of rc's steps: mode, every Stir tab, Warp, Liquify, Reverse."""
    n = order_counts(rc)
    return [k for k in ORDER_KINDS for _ in range(n[k])]


def order_of(rc, base=None):
    """rc's steps in run order: saved order (or base) cleaned against rc's counts; missing ones go last in default
    order. Page entries kept."""
    rc = rc or {}
    o = base if base is not None else rc.get("order")
    if not isinstance(o, list):
        return default_order(rc)
    n, out = order_counts(rc), []
    seen = dict.fromkeys(ORDER_KINDS, 0)
    pages_ = 0
    for k in o:
        if k == PAGE and pages_ < MOST_PAGES:
            pages_ += 1
            out.append(k)
        elif isinstance(k, str) and k in n and seen[k] < n[k]:
            seen[k] += 1
            out.append(k)
    return out + [k for k in ORDER_KINDS for _ in range(n[k] - seen[k])]


def is_default_order(o, rc):
    """Is o the default order of rc: pages first, then default_order?"""
    p = 0
    while p < len(o) and o[p] == PAGE:
        p += 1
    return o[p:] == default_order(rc)


def with_order(rc, o):
    """rc with order o, saved only when not the default. rc is not changed."""
    if rc is None:
        return None
    out = {k: v for k, v in rc.items() if k != "order"}
    o = order_of(out, o)
    if not is_default_order(o, out):
        out["order"] = o
    return out


def full_order(rc, n_pages):
    """rc's order with exactly n_pages page entries, and each place's index in order_of(rc) (None for a new page)."""
    o = order_of(rc) if rc else []
    have = o.count(PAGE)
    places = list(range(len(o)))
    if have > n_pages:  # Extra pages: the last ones dropped.
        drop, k = have - n_pages, len(o)
        while drop:
            k -= 1
            if o[k] == PAGE:
                del o[k]
                del places[k]
                drop -= 1
    elif have < n_pages:
        at = (max(i for i, k in enumerate(o) if k == PAGE) + 1) if have else 0
        o[at:at] = [PAGE] * (n_pages - have)
        places[at:at] = [None] * (n_pages - have)
    return o, places


def page_added(rc, n_pages):
    """rc after a note tool page is added: its place at the end of the order (user decided on 2026-11-10: a page added
    after a colour effect goes after it)."""
    if not rc:
        return rc
    o, _ = full_order(rc, n_pages)
    return with_order(rc, o + [PAGE])


def page_removed(rc, j, n_pages):
    """rc after page j is removed: its entry goes."""
    if not rc:
        return rc
    o, _ = full_order(rc, n_pages)
    seen = -1
    for k in range(len(o)):
        if o[k] == PAGE:
            seen += 1
            if seen == j:
                return with_order(rc, o[:k] + o[k + 1:])
    return rc


def shape_order(sh):
    """Shape sh's full order: colour steps and note tool pages."""
    from notes.fx import pages
    return full_order(clean_recolour(sh.get("recolour")), len(pages(sh.get("fx"))))[0]


def pages_before(rc, n_pages, kind, n=0):
    """Pages running before rc's nth step of kind (all of them if the step is missing)."""
    o, _ = full_order(rc, n_pages)
    seen, p = -1, 0
    for k in o:
        if k == PAGE:
            p += 1
        elif k == kind:
            seen += 1
            if seen == n:
                return p
    return n_pages


def tags_of(o):
    """Steps of order o as (kind, n), n = count of that kind before it."""
    return [(k, o[:p].count(k)) for p, k in enumerate(o)]


def page_split(r, n_pages):
    """Split saved rc on n_pages pages into (inner, final, keep): inner = {page j: clean Recolour of the steps before
    it}, final = steps after the last page or None, keep = pages that run. None = no split needed."""
    if not r or not n_pages:
        return None
    o, places = full_order(r, n_pages)
    u = r.get("_upto")
    if isinstance(u, int) and not isinstance(u, bool) and u in places:
        cut = places.index(u) + 1
        o, places = o[:cut], places[:cut]
    keep = o.count(PAGE)
    tags = tags_of(o)
    before, seg, j = {}, [], 0
    for kind, n in tags:
        if kind == PAGE:
            if seg:
                before[j] = seg
            seg = []
            j += 1
        else:
            seg.append((kind, n))
    if not before and keep == n_pages:
        return None
    base = {k: v for k, v in r.items() if k != "_upto"}
    first = min(before) if before else None
    inner = {jj: p for jj, p in ((jj, part_of(base, tg, jj == first)) for jj, tg in before.items()) if p}
    final = part_of(base, seg, first is None) if seg else None
    return inner, final, keep


def part_of(r, tags, first):
    """Clean Recolour of only the steps tagged (kind, n) in r, run apart; None if it does nothing. first: the first
    part, which undoes the stored colour swap."""
    got = _restacked(r, tags)
    if got is None:
        return None
    if isinstance(got.get("liquify"), dict) and "frozen" in got["liquify"]:  # A freeze mask makes no notes: drop it.
        got = dict(got, liquify={a: b for a, b in got["liquify"].items() if a != "frozen"})
    if not first and got.get("turned"):  # Undo the stored swap once, in the first part only.
        o2 = order_of(got)
        got = with_order(clean_recolour(dict(got, turns=turns_of(got), turned=None)), o2)
    if got is not None and r.get("most") == 16:
        got = dict(got, most=16)
    return got


def ordered(old, new):
    """new Recolour with old's order carried on: kept steps keep their places, new ones go last. An order already set on
    new is kept."""
    if not new:
        return new
    old = old or {}
    if new.get("order") != old.get("order"):
        return new
    return with_order(new, order_of(old))


def stir_removed(rc, i):
    """rc's order with Stir tab i taken out; call BEFORE the tab goes, then give the result to the new Recolour as its
    "order"."""
    o = order_of(rc)
    seen = -1
    for j, k in enumerate(o):
        if k == "stir":
            seen += 1
            if seen == i:
                return o[:j] + o[j + 1:]
    return o


def order_moved(rc, a, b):
    """rc with step a moved to place b; a Stir never passes another Stir."""
    o = order_of(rc)
    if not (0 <= a < len(o) and 0 <= b < len(o)):
        return rc
    k = o.pop(a)
    if k == "stir" and "stir" in o[min(a, b):max(a, b)]:
        o.insert(a, k)
        return rc
    o.insert(b, k)
    return with_order(rc, o)


def step_tags(rc):
    """rc's order as (kind, n): n = the nth step of its kind."""
    o = order_of(rc)
    return [(k, o[:p].count(k)) for p, k in enumerate(o)]


def _restacked(rc, tags):
    """rc with its steps put in tags' order; Stir tabs and Reverse swaps follow their steps."""
    out = {k: v for k, v in rc.items() if k not in ("stir", "stir_held", "turns", "order")}
    st = rc.get("stir")
    stack = st if isinstance(st, list) else [st] if st else []
    held = int(rc.get("stir_held") or 0)
    stirs = [n for k, n in tags if k == "stir"]
    if stack:
        new = [stack[n] for n in stirs if n < len(stack)]
        if any(new):
            out["stir"] = new if len(new) > 1 else new[0]
        elif new:
            out["stir_held"] = len(new)
    elif held and stirs:
        out["stir_held"] = len(stirs)
    turns = turns_of(rc)
    out["turns"] = [turns[n] for k, n in tags if k == "turned" and n < len(turns)]
    for kind in ("warp", "liquify"):
        if kind in rc and (kind, 0) not in tags and moves_colours(kind, rc.get(kind)):
            out.pop(kind, None)
    if out.get("mode") in MODES and ("mode", 0) not in tags:
        out["mode"] = KEEP
    got = clean_recolour(out)
    return with_order(got, [k for k, _ in tags]) if got else None


def step_moved(rc, a, b):
    """rc (clean) with the step at place a moved to place b; rc itself when nothing moves."""
    tags = step_tags(rc)
    if not (0 <= a < len(tags) and 0 <= b < len(tags)) or a == b:
        return rc
    tags.insert(b, tags.pop(a))
    return _restacked(rc, tags)


def step_removed(rc, a):
    """rc (clean) without the step at place a; None = no Recolour left. Removing a Reverse: the caller puts its notes
    back too (App.colour_step_removed)."""
    tags = step_tags(rc)
    if not 0 <= a < len(tags):
        return rc
    kind, _ = tags.pop(a)
    out = dict(rc)
    if kind in ("warp", "liquify"):
        out.pop(kind, None)
    return _restacked(out, tags)


def shape_moved(sh, a, b):
    """Shape sh's clean Recolour with its step at place a moved to place b; pages keep their order."""
    rc = clean_recolour(sh.get("recolour"))
    o = shape_order(sh)
    if not rc or not (0 <= a < len(o) and 0 <= b < len(o)) or a == b:
        return rc
    if o[a] == PAGE and PAGE in o[min(a, b):max(a, b) + 1][1 if b > a else 0:None if b > a else -1]:
        return rc
    tags = tags_of(o)
    tags.insert(b, tags.pop(a))
    return _restacked(rc, tags)


def shape_step_removed(sh, a):
    """Shape sh's clean Recolour without the colour step at place a; a page there only loses its place (the caller takes
    the page off sh["fx"])."""
    rc = clean_recolour(sh.get("recolour"))
    o = shape_order(sh)
    if not rc or not 0 <= a < len(o):
        return rc
    tags = tags_of(o)
    kind, n = tags.pop(a)
    if kind == PAGE:
        return with_order(rc, [k for k, _ in tags])
    out = dict(rc)
    if kind in ("warp", "liquify"):
        out.pop(kind, None)
    return _restacked(out, tags)


def hidden_by_clumps(rc, o=None):
    """Places in rc's order hidden by Split: Clumps running after them (user: greyed in the Colour effects window)."""
    o = order_of(rc) if o is None else o
    if (rc or {}).get("mode") != "clumps" or "mode" not in o:
        return set()
    return {p for p in range(o.index("mode")) if o[p] != PAGE}


def steps_of(rc):
    """The colour steps that run now: order_of(rc) cut at rc["_upto"] while an earlier step is edited (user 2026-11-10:
    the later ones stay off until the user leaves it), pages left out."""
    o = order_of(rc)
    u = (rc or {}).get("_upto")
    o = o[:u + 1] if isinstance(u, int) and 0 <= u < len(o) - 1 else o
    return [k for k in o if k != PAGE]


def step_place(rc, kind, n=0):
    """Place in rc's order of the n-th step of kind (stir n = Stir tab n), or None."""
    seen = -1
    for j, k in enumerate(order_of(rc)):
        if k == kind:
            seen += 1
            if seen == n:
                return j
    return None


EDIT_SKIP = ("stir", "warp", "liquify", "turned", "turns", "order", "stir_held", "frame", "whole", "most", "ppq")


def stirs_of(rc):
    """rc's Stir tabs in order, every setting filled in (held tabs at their defaults too)."""
    rc = rc or {}
    return stir_stack(rc.get("stir")) or [full_stir(None)] * int(rc.get("stir_held") or 0)


def edited_step(old, new):
    """Colour step a change old -> new edited: ("stir", tab), ("warp" or "liquify", 0), ("mode", 0), or None."""
    old, new = old or {}, new or {}
    if order_counts(old) != order_counts(new) or order_of(old) != order_of(new):
        return None
    a, b = stirs_of(old), stirs_of(new)
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return "stir", i
    for kind in ("warp", "liquify"):
        x, y = old.get(kind), new.get(kind)
        if x != y and not (kind == "liquify" and {k: v for k, v in (x or {}).items() if k != "frozen"}
                           == {k: v for k, v in (y or {}).items() if k != "frozen"}):
            return kind, 0
    if new.get("mode") in MODES and any(old.get(k) != new.get(k) for k in set(old) | set(new) if k not in EDIT_SKIP):
        return "mode", 0
    return None


def clean_turned(tw):
    """Saved rc["turned"] -> sorted [[before, now], ...] of one-for-one swaps, or None."""
    if not isinstance(tw, list) or not tw or len(tw) > ROUND:
        return None
    pairs = []
    for p in tw:
        if not (isinstance(p, list) and len(p) == 2 and all(number(x) and x == int(x) and 0 <= x < ROUND for x in p)):
            return None
        if int(p[0]) != int(p[1]):
            pairs.append([int(p[0]), int(p[1])])
    a, b = [p[0] for p in pairs], [p[1] for p in pairs]
    if not pairs or len(set(a)) != len(a) or set(a) != set(b):
        return None
    return sorted(pairs)


def turned_map(tw, back=False):
    """f(colours) for a "turned" list (back: the other way); colours not in it stay."""
    a = np.array([p[0] for p in tw], np.int64)
    b = np.array([p[1] for p in tw], np.int64)
    if back:
        a, b = b, a
    o = np.argsort(a)
    a, b = a[o], b[o]

    def f(x):
        x = np.asarray(x, np.int64)
        j = np.clip(np.searchsorted(a, x), 0, len(a) - 1)
        return np.where(a[j] == x, b[j], x)
    return f


def turn_again(tw, swap):
    """The "turned" list after one more swap on top of tw; None when all is back to the start."""
    before = {now: was for was, now in (tw or [])}
    out = {}
    for now, new in swap.items():
        out[before.pop(now, now)] = new
    for now, was in before.items():
        out[was] = now
    return clean_turned([[a, b] for a, b in out.items()])


def clean_stir(s):
    """Saved rc["stir"] (one stir, or a list of stacked stirs, at most MOST_STIRS) -> clean stir(s), or None."""
    if isinstance(s, list):
        items = [one_stir(x) or {} for x in s[:MOST_STIRS] if isinstance(x, dict)]
        if not any(items):
            return None
        return items if len(items) > 1 else items[0]
    return one_stir(s)


def stir_stack(s):
    """Saved rc["stir"] -> its stirs in order, each with every setting filled in ([] = none)."""
    s = clean_stir(s)
    return [] if not s else [full_stir(x) for x in (s if isinstance(s, list) else [s])]


def one_stir(s):
    """One saved stir -> its non-default settings (keys of STIR_DEFAULTS) as a dict, or None."""
    if not isinstance(s, dict):
        return None
    out = {}
    a = s.get("turn")
    if number(a) and abs(a) <= MOST_TURN and round(a, 3):
        out["turn"] = round(float(a), 3)
    t = s.get("twist")
    if number(t) and abs(t) <= MOST_TIGHT and round(t, 3):
        out["twist"] = round(float(t), 3)
    b = s.get("bulge")
    if number(b) and abs(b) <= MOST_BULGE and round(b, 3):
        out["bulge"] = round(float(b), 3)
    for k, lo, hi, plain in (("polar", 0.0, 100.0, 0.0), ("ripple", -MOST_RIPPLE, MOST_RIPPLE, 0.0),
                             ("ripple_len", LEAST_RIPPLE_LEN, MOST_RIPPLE_LEN, 10.0),
                             ("kaleido_turn", -360.0, 360.0, 0.0), ("wring", -MOST_WRING, MOST_WRING, 0.0),
                             ("wring_angle", -360.0, 360.0, 0.0)):
        v = s.get(k)
        if number(v) and lo <= round(v, 3) <= hi and round(v, 3) != plain:
            out[k] = round(float(v), 3)
    v = s.get("kaleido")
    if number(v) and 2 <= round(v) <= MOST_SLICES:
        out["kaleido"] = int(round(v))
    if s.get("ripple_kind") in RIPPLE_KINDS[1:]:
        out["ripple_kind"] = s["ripple_kind"]
    if s.get("moves") in STIR_MOVES[1:]:
        out["moves"] = s["moves"]
    v = s.get("bulge_out")
    if isinstance(v, bool) and v != (out.get("moves") == "shape"):  # default is on only for the "shape" move.
        out["bulge_out"] = v
    if s.get("bend_colours") is False:
        out["bend_colours"] = False
    if s.get("chop") is False:
        out["chop"] = False
    if s.get("shape_edge") in SHAPE_EDGES[1:]:
        out["shape_edge"] = s["shape_edge"]
    if s.get("fit_way") in FIT_WAYS[1:]:
        out["fit_way"] = s["fit_way"]
    c = s.get("centre")
    if isinstance(c, list) and len(c) == 2 and all(number(x) and SPOT_LEAST <= x <= SPOT_MOST for x in c) and \
            [round(x, 3) for x in c] != [50, 50]:
        out["centre"] = [round(float(x), 3) for x in c]
    if s.get("sets") == "move":
        out["sets"] = "move"
    if s.get("edge") in STIR_EDGES[1:]:
        out["edge"] = s["edge"]
    if s.get("squeeze") is False:
        out["squeeze"] = False
    for k in ("flip_side", "flip_up"):
        if s.get(k) is True:
            out[k] = True
    if s.get("flip_by") in FLIP_BY[1:]:
        out["flip_by"] = s["flip_by"]
    if s.get("flip_of") in FLIP_OF[1:]:
        out["flip_of"] = s["flip_of"]
    for k in ("smooth", "bend_smooth"):
        v = s.get(k)
        if number(v) and 0 < round(v, 3) <= MOST_SMOOTH:
            out[k] = round(float(v), 3)
    r = s.get("reach")
    mixed = clean_size_mix(s.get("size_mix"))
    if number(r) and LEAST_REACH <= round(r, 3) <= (MOST_REACH_INSIDE if s.get("size_of") == "inside" or
                                                     mixed is not None else MOST_REACH):
        out["reach"] = round(float(r), 3)
        if s.get("area") in STIR_AREAS[1:]:
            out["area"] = s["area"]
        elif s.get("area") == DRAWN:
            shape = clean_area_shape(s.get("shape"))
            if shape:
                out["area"], out["shape"] = DRAWN, shape
        for key in ("stretch", "stretch_up"):
            w = s.get(key)
            if number(w) and LEAST_STRETCH <= round(w, 3) <= MOST_STRETCH and round(w, 3) != 100:
                out[key] = round(float(w), 3)
        p = s.get("spot")
        if isinstance(p, list) and len(p) == 2 and all(number(x) and SPOT_LEAST <= x <= SPOT_MOST for x in p):
            out["spot"] = [round(float(x), 3) for x in p]
        a = s.get("tilt")
        if number(a) and abs(a) <= 360 and round(a, 3) % 360:
            out["tilt"] = round(float(a), 3)
        a = s.get("skew")
        if number(a) and abs(a) <= MOST_SKEW and round(a, 4):
            out["skew"] = round(float(a), 4)
        for k in ("hard", "reverse"):
            if s.get(k) is True:
                out[k] = True
        for k in ("area_turn", "area_twist", "area_squeeze", "area_bulge", "area_polar", "area_ripple",
                  "area_kaleido", "area_wring"):
            if s.get(k) is False:
                out[k] = False
        if s.get("round_edge") in ROUND_EDGES[1:]:
            out["round_edge"] = s["round_edge"]
        if s.get("flip_in") in FLIP_IN[1:]:
            out["flip_in"] = s["flip_in"]
        if s.get("mirror") in MIRROR[1:]:
            out["mirror"] = s["mirror"]
        if s.get("size_of") in SIZE_OF[1:]:
            out["size_of"] = s["size_of"]
        if isinstance(mixed, list) or (mixed is not None and mixed != SIZE_SHARE[out.get("size_of", "box")]):
            out["size_mix"] = mixed
    v = s.get("seen")
    if number(v) and 1e-9 < v < 1e9:
        if s.get("round") is True and "reach" in out:
            out["round"] = True
        if s.get("spin") is True:
            out["spin"] = True
        if out.get("round") or out.get("spin"):
            out["seen"] = float(v)
    # SETTINGS_ONLY keys alone (smoothing, a bend's second number...) stir nothing: no stir.
    if set(out) <= SETTINGS_ONLY:
        return None
    return out


_CLEAN_SHAPES = OrderedDict()  # id -> (saved object, its clean copy); cache for clean_recolour, which runs at every
# redraw.
_SAME_SHAPES = OrderedDict()  # content -> the one clean copy, so equal shapes are one object.


def clean_area_shape(d):
    """A saved stir["shape"] -> {"name", "loops" (3+ points each), "aspect"}, or None; equal drawings give the same
    object."""
    got = _CLEAN_SHAPES.get(id(d))
    if got is not None and got[0] is d:
        _CLEAN_SHAPES.move_to_end(id(d))
        return got[1]
    out = None
    if isinstance(d, dict) and isinstance(d.get("loops"), list) and number(d.get("aspect")) and \
            1e-3 <= d["aspect"] <= 1e3:
        loops = []
        try:
            for lp in d["loops"][:1000]:
                a = np.asarray(lp, np.float64)
                if a.ndim == 2 and a.shape[1] == 2 and len(a) >= 3 and np.isfinite(a).all() and \
                        np.abs(a).max() < 100 and np.ptp(a, 0).max() > 1e-6:  # a size-less loop would divide by 0 in
                    # the drag.
                    loops.append(np.round(a, 5).tolist())
        except (TypeError, ValueError):
            loops = []
        if loops and sum(len(lp) for lp in loops) <= MOST_SHAPE_POINTS:
            out = {"name": str(d.get("name", ""))[:200], "loops": loops, "aspect": round(float(d["aspect"]), 6)}
            key = json.dumps(out)
            out = _SAME_SHAPES.setdefault(key, out)
            _SAME_SHAPES.move_to_end(key)
            while len(_SAME_SHAPES) > 64:
                _SAME_SHAPES.popitem(last=False)
    while len(_CLEAN_SHAPES) > 1024:
        _CLEAN_SHAPES.popitem(last=False)
    _CLEAN_SHAPES[id(d)] = (d, out)
    if out is not None:
        _CLEAN_SHAPES[id(out)] = (out, out)
    return out


def full_stir(s):
    """One stir with every setting filled in."""
    s = one_stir(s) or {}
    out = {k: s.get(k, STIR_DEFAULTS[k]) for k in STIR_DEFAULTS}
    if out["bulge_out"] is None:
        out["bulge_out"] = out["moves"] == "shape"
    return out


# rc "whole" (carried on a sliced piece): [first start, last end, lowest key, highest key] of the shape it was cut from,
# from the piece's own box, + box width (ticks) and height (keys). Keeps its colours wherever it goes.


def carried(whole_rc, whole, piece):
    """A piece's Recolour, cut from the whole's (whole_rc): remembers the whole's box (rc "whole"); nothing when the
    shape was turned since."""
    rc = dict(whole_rc)
    a, b, _, d = rc.get("frame") or SAME
    if b:
        rc.pop("whole", None)
        rc.pop("cut_frame", None)
        return clean_recolour(rc)
    # flips made before the cut count in; only later flips are mirrored back (engine.stirred_piece).
    rc["cut_frame"] = list(rc.get("frame") or SAME)
    S, P = [int(v) for v in whole], [int(v) for v in piece]
    o = rc.get("whole") or [0, 0, 0, 0]  # previous whole's box (zeros: none).
    B = [S[i] + o[i] for i in range(4)]  # where the whole's colours count, as its notes are mirrored back.
    # mirror offsets (ct, ck): a flipped whole mirrors in its own box, not the piece's.
    ct = S[0] + S[1] - P[0] - P[1] if a < 0 else 0
    ck = S[2] + S[3] - P[2] - P[3] if d < 0 else 0
    rc["whole"] = [B[0] - ct - P[0], B[1] - ct - P[1], B[2] - ck - P[2], B[3] - ck - P[3], P[1] - P[0], P[3] - P[2]]
    return clean_recolour(rc)


# rc "frame" [a, b, c, d]: flip / turn since Recolour set; a place shown (x, y, -0.5..0.5 from the box middle) was at
# (a*x+b*y, c*x+d*y). Clumps stay as typed.
SAME = (1, 0, 0, 1)
SIDEWAYS, UPSIDE = (-1, 0, 0, 1), (1, 0, 0, -1)  # the matrix that undoes each move.
CLOCKWISE, ANTI = (0, -1, 1, 0), (0, 1, -1, 0)
FRAMES = {(a, 0, 0, d) for a in (1, -1) for d in (1, -1)} | {(0, b, c, 0) for b in (1, -1) for c in (1, -1)}


def moved(sh, back):
    """sh's Recolour told the shape was flipped / turned (back: that move undone); changes sh."""
    r = sh.get("recolour")
    if not isinstance(r, dict):
        return
    a, b, c, d = r.get("frame") or SAME
    e, f, g, h = back
    m = [a * e + b * g, a * f + b * h, c * e + d * g, c * f + d * h]
    sh["recolour"] = {k: v for k, v in r.items() if k != "frame"}
    if tuple(m) != SAME:
        sh["recolour"]["frame"] = m


def rule_of(r):
    """clean_recolour plus "most" (colours per set) and "_upto"."""
    rc = clean_recolour(r)
    if rc is not None:
        rc["most"] = 16 if r.get("most") == 16 else MOST
        u = r.get("_upto")
        if isinstance(u, int) and not isinstance(u, bool) and 0 <= u < len(order_of(rc)) - 1:
            rc["_upto"] = u  # steps after u skipped while edited (App.edit_shapes); never saved.
    return rc


def with_most(sh, all16):
    """sh with its Recolour set to 16 colours a set when Multi channel uses channel 10 (App.notes_tracks)."""
    r = sh.get("recolour")
    return dict(sh, recolour=dict(r, most=16)) if all16 and isinstance(r, dict) else sh


def can_recolour(sh):
    """Whether sh can have a Recolour: not a Hz bass (its tracks are voices and layers)."""
    return not sh.get("hz")


def is_recoloured(sh):
    return clean_recolour(sh.get("recolour")) is not None and can_recolour(sh)


def without_recolour(sh):
    """sh without its Recolour; its other steps keep their places in its own order."""
    out = {k: v for k, v in sh.items() if k != "recolour"}
    if sh.get("order") is not None and "recolour" in sh:
        from notes.steps import COLOURS, FX, GLUE, order_of, with_order
        with_order(out, [t for t in order_of(sh) if t[0] not in COLOURS])
        if FX in sh["order"] and FX not in (out.get("order") or ()) and not sh.get("fx"):
            # a piece with its whole's pages: keep them in the order, so steps placed before them still run inside the
            # whole (steps.in_whole).
            out["order"] = [k for k in sh["order"] if k not in COLOURS]
        elif GLUE in sh["order"] and GLUE not in (out.get("order") or ()) and not sh.get("glue") and (
                (sh.get("cut") or {}).get("whole") or {}).get("glue"):
            # same for a piece whose whole has Glue boxes: steps placed before the Glue stay inside the whole.
            out["order"] = [k for k in sh["order"] if k not in COLOURS]
    return out


def new_seed():
    return random.randint(1, MOST_SEED)


def _mixed(x):
    """splitmix64 on a uint64 array: scrambles each value."""
    with np.errstate(over="ignore"):
        x = x + np.uint64(0x9E3779B97F4A7C15)
        x = (x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return x ^ (x >> np.uint64(31))


def dice(notes, low, seed, salt, corner):
    """One number 0 <= u < 1 per note: from the note (from corner: moving the shape keeps it), its colour before (never
    with its Colours round: a repeat tick change would reshuffle) and the seed."""
    t0, k0 = corner
    cols = [np.asarray(notes[:, 0], np.int64) - t0, np.asarray(notes[:, 1], np.int64) - t0,
            np.asarray(notes[:, 2], np.int64) - k0, np.asarray(low, np.int64)]
    fast = loops()
    if fast and len(notes):  # compiled mix: same numbers.
        out = np.empty(len(notes), np.float64)
        fast.dice_mix(np.uint64(seed * 2 + salt), *(np.ascontiguousarray(c).view(np.uint64) for c in cols), out)
        return out
    with np.errstate(over="ignore"):
        x = np.full(len(notes), np.uint64(seed * 2 + salt), np.uint64)
        t = np.empty(len(notes), np.uint64)
        for c in cols:  # done in place: no new arrays per step.
            x ^= c.view(np.uint64)
            x += np.uint64(0x9E3779B97F4A7C15)
            x ^= np.right_shift(x, np.uint64(30), out=t)
            x *= np.uint64(0xBF58476D1CE4E5B9)
            x ^= np.right_shift(x, np.uint64(27), out=t)
            x *= np.uint64(0x94D049BB133111EB)
            x ^= np.right_shift(x, np.uint64(31), out=t)
        x >>= np.uint64(11)
    return x.astype(np.float64) / float(1 << 53)


def colour_sets(low):
    """(each note's set number, each set's colours) for low colours: every SET colours in order make a set."""
    from notes.engine import unique_inverse
    ids, inv = unique_inverse(np.asarray(low, np.int64))  # np.unique's result, faster for millions of notes.
    set_of = np.arange(len(ids)) // SET
    if len(ids) > SET and len(ids) % SET == 1:  # a lone last colour joins the set before.
        set_of[-1] -= 1
    return set_of[inv.reshape(-1)], [ids[set_of == s] for s in range(int(set_of.max()) + 1)]


def palettes(owns, n, most=MOST):
    """Each set's colours to shuffle among: its own, then new ones after all shape colours, up to n (at most most)."""
    out, nxt = [], max((int(o[-1]) + 1 for o in owns), default=0)
    for own in owns:
        extra = max(0, min(n or 0, most) - len(own))
        out.append(np.concatenate([own, np.arange(nxt, nxt + extra, dtype=np.int64)]) if extra else own)
        nxt += extra
    return out


def weights(n, shares):
    """Chances of a set's n colours (shares by place, missing ones average), summing to 1."""
    if shares:
        w = np.array([shares[i] if i < len(shares) else sum(shares) / len(shares) for i in range(n)], np.float64)
    else:
        w = np.ones(n)
    if w.sum() <= 0:
        w = np.ones(n)
    return w / w.sum()


def picked(w, u):
    """Place each throw u (0 <= u < 1) lands on, given chances w (a 0 never picked)."""
    return np.minimum(np.searchsorted(np.cumsum(w), u, side="right"), len(w) - 1)


def leaders(notes, by):
    """Index of each note's group leader: "chord" = notes starting together (lowest key first), "run" = notes chained
    end to start on one key."""
    s, e, k = (np.asarray(notes[:, c], np.int64) for c in (0, 1, 2))
    if by == "chord":
        o = np.lexsort((k, s))
        new = np.ones(len(o), bool)
        new[1:] = s[o][1:] != s[o][:-1]
        lead = np.empty(len(o), np.int64)
        lead[o] = o[np.flatnonzero(new)[np.cumsum(new) - 1]]
        return lead
    # run: each note follows a note on its key ending where it starts; past notes overlapping in between count too.
    ends = k * (1 << 40) + e
    o = np.argsort(ends, kind="stable")
    at = np.searchsorted(ends[o], k * (1 << 40) + s)
    found = at < len(o)
    found[found] = ends[o][at[found]] == (k * (1 << 40) + s)[found]
    lead = np.arange(len(s))
    before = o[np.minimum(at, len(o) - 1)]
    ok = found & (s[before] < s)  # a chain must start earlier, so it never loops.
    lead[ok] = before[ok]
    while True:  # each note to its chain's first note (pointer jumping).
        nxt = lead[lead]
        if (nxt == lead).all():
            return lead
        lead = nxt


def wanted(rc):
    """rc -> how many colours each set uses (Colours, else 2 for Split), or None."""
    return rc.get("colours") or (2 if rc.get("mode") in SPLIT else None)


def plan(tracks, rc):
    """tracks, rc -> (each note's set, each set's colours), or None when nothing to shuffle."""
    if tracks is None or not len(tracks):
        return None
    which, owns = colour_sets(np.asarray(tracks, np.int64) % ROUND)
    pals = palettes(owns, wanted(rc), rc.get("most", MOST))
    return (which, pals) if enough(pals, rc.get("mix")) else None


def enough(pals, mix):
    """pals, mix -> True when something can be shuffled (a set with 2 colours, or Mix across sets)."""
    if not pals:
        return False
    return (sum(len(p) for p in pals) if mix and len(pals) > 1 else max(len(p) for p in pals)) >= 2


def centre_spot(rc, notes, own, c):
    """rc, notes, own, c -> (tick, key) on the piano roll of the Centre point c (% of the colours' box)."""
    S = box_of(notes)
    B, F = colour_box(notes, rc, own)
    a, b, f2, d = rc.get("frame") or SAME
    if not b:
        t, k = B[0] + c[0] / 100 * (B[1] - B[0]), B[2] + c[1] / 100 * (B[3] - B[2])
        return (S[0] + S[1] - t if a < 0 else t), (S[2] + S[3] - k if d < 0 else k)
    (a0, a1), (b0, b1) = whole_shares(rc)
    u, v = a0 + c[0] / 100 * (a1 - a0) - 0.5, b0 + c[1] / 100 * (b1 - b0) - 0.5
    x, y = 0.5 + f2 * v, 0.5 + b * u  # turn undone: rows and columns swapped
    return F[0] + x * (F[1] - F[0]), F[2] + y * (F[3] - F[2])


def centre_at(rc, notes, own, t, k, one_key=False):
    """(tick, key) -> Centre point (% of the colours' box); one_key: a box one key tall, so up / down survives."""
    S = box_of(notes)
    B, F = colour_box(notes, rc, own)
    a, b, f2, d = rc.get("frame") or SAME
    if not b:
        t, k = (S[0] + S[1] - t if a < 0 else t), (S[2] + S[3] - k if d < 0 else k)
        flat = 100 * (k - B[2]) + 50.0 if one_key else 50.0
        return [100 * (t - B[0]) / max(B[1] - B[0], 1), 100 * (k - B[2]) / (B[3] - B[2]) if B[3] > B[2] else flat]
    x, y = (t - F[0]) / max(F[1] - F[0], 1) - 0.5, ((k - F[2]) / (F[3] - F[2]) if F[3] > F[2]
                                                   else (k - F[2] + 0.5 if one_key else 0.5)) - 0.5
    u, v = 0.5 + b * y, 0.5 + f2 * x
    (a0, a1), (b0, b1) = whole_shares(rc)
    return [100 * (u - a0) / max(a1 - a0, 1e-12), 100 * (v - b0) / (b1 - b0) if b1 > b0 else 50.0]


_BOXES = OrderedDict()  # id(notes) -> (weak link, box)


def box_of(notes):
    """notes -> (first start, last end, lowest key, highest key); big arrays' boxes are remembered, so notes must never
    change in place."""
    big = isinstance(notes, np.ndarray) and len(notes) > 20000
    if big:
        got = _BOXES.get(id(notes))
        if got is not None and got[0]() is notes:
            _BOXES.move_to_end(id(notes))
            return got[1]
    box = int(notes[:, 0].min()), int(notes[:, 1].max()), int(notes[:, 2].min()), int(notes[:, 2].max())
    if big:
        try:
            _BOXES[id(notes)] = (weakref.ref(notes), box)
        except TypeError:  # views of another array can't be weakly linked: not remembered
            return box
        if len(_BOXES) > 64:
            _BOXES.popitem(last=False)
    return box


def places_of(notes, rc, gate, box):
    """(notes, rc, gate, box) -> each note's place before the gate and frame flips (user's rule: rows reversed, colours
    too)."""
    if gate:
        from notes.gateflip import mirrored_runs
        notes = mirrored_runs(notes, None, True)[0]
    a, b, _, d = rc.get("frame") or SAME
    if b or (a > 0 and d > 0):
        return notes
    p = np.array(notes, np.int64)
    if a < 0:
        w = box[0] + box[1]
        p[:, 0], p[:, 1] = w - p[:, 1], w - p[:, 0]
    if d < 0:
        p[:, 2] = box[2] + box[3] - p[:, 2]
    return p


def recoloured(notes, tracks, rc, held=False, gate=False, own=None):
    """_recoloured_all, then drop the remembered kept_apart work (_APART)."""
    try:
        return _recoloured_all(notes, tracks, rc, held, gate, own)
    finally:
        _APART.clear()


def _recoloured_all(notes, tracks, rc, held=False, gate=False, own=None):
    """notes, tracks, rc, held, gate, own -> the notes and tracks after Recolour rc. Notes are settled first, as heard
    with Recolour off (a new colour never frees a cut note), unless held; own: box without the roll's edges, so a shape
    pushed to an edge keeps its colours."""
    rc = kept_rule(rc)
    if (rc.get("stir") or rc.get("liquify") or rc.get("warp")) and tracks is not None \
            and len(notes) >= BEFORE_STIR_LEAST and keeping():
        if gate and (rc.get("liquify") or rc.get("warp")):  # Liquify / Warp work on where notes show
        # (liquify.shown_places)
            rc = dict(rc, _gate=True)
        b = _kept_before(notes, tracks, rc, held, gate, own)
        if b is None:
            return notes, tracks
        notes2, lap = b[0], b[1]
        head, rest = split_order(steps_of(rc))
        now, _, laps = _kept_run(b, rc, rest, head.count("turned"), laps_of(lap))
        # callers may change it
        return notes2.copy(), laps_now(lap, laps) + now
    return _recoloured(notes, tracks, rc, held, gate, own)


def laps_of(lap):
    """lap -> each note's round for the bends to carry, or None when all share one round; a note takes its colour's
    round (user 2026-11-10)."""
    if lap is None:
        return None
    lap = np.asarray(lap)
    return [lap] if len(lap) and (lap != lap[0]).any() else None


def laps_now(lap, laps):
    """lap, laps -> the notes' rounds after the bends carried laps; lap itself when nothing was carried."""
    return lap if laps is None else laps[0]


def carry(laps, src, idx=None, lead=None):
    """laps, src, idx, lead -> rounds after notes idx took notes src's colours; lead: each group takes its first note's
    round."""
    if laps is None:
        return
    r = laps[0]
    if idx is None:
        r = r[src]
    else:
        r = r.copy()
        r[idx] = r[src]
    laps[0] = r if lead is None else r[lead]


def kept_rule(rc):
    """rc -> KEEP mode's rc: only the keep keys, seed fixed at 1 (never random)."""
    if rc["mode"] == KEEP:
        rc = {k: v for k, v in rc.items() if k in KEEP_KEYS}
        rc["seed"] = 1
    return rc


def before_liquify(notes, tracks, rc, held=False, gate=False, own=None):
    """(notes, tracks, rc, held, gate, own) -> the work before the Liquify: (rc, notes, rounds, pending turn,
    all_stirred's args), or None. The Liquify must be the last step but a Reverse (liquify_last) or none at all."""
    rc = kept_rule(rc)
    if gate and (rc.get("liquify") or rc.get("warp")):  # Liquify / Warp work on where notes show (liquify.shown_places)
        rc = dict(rc, _gate=True)
    steps = steps_of(rc)
    head, rest = split_order(steps)
    body, end_turn, _ = bend_tail(rest)
    if tracks is None or len(notes) < BEFORE_STIR_LEAST or not keeping():
        b = _before_stir(notes, tracks, rc, held, gate, own) if tracks is not None or rc["mode"] in SPLIT else None
        if b is None:
            return None
        notes2, lap, _, (n, at, low, now, which, pals, pick, box, own2) = b
        laps = laps_of(lap)
        now, pick = run_steps(body, n, at, low, now, rc, which, pals, pick, box, own2, laps=laps,
                              turn0=head.count("turned"))
    else:
        b = _kept_before(notes, tracks, rc, held, gate, own)
        if b is None:
            return None
        notes2, lap, _, (n, at, low, now, which, pals, pick, box, own2) = b
        now, pick, laps = _kept_run(b, rc, body, head.count("turned"), laps_of(lap), keep_end=True)
    tw = turn_swap(turns_of(rc)[steps.count("turned") - 1], pals) if end_turn else None
    return rc, notes2, laps_now(lap, laps), tw, (n, at, low, now, which, pals, pick, box, own2)


def _kept_before(notes, tracks, rc, held, gate, own):
    """(notes, tracks, rc, held, gate, own) -> _before_stir's result, kept for a big shape while nothing before its
    first Stir / Warp / Liquify changes (user 2026-11-07)."""
    head, _ = split_order(steps_of(rc))
    key = (json.dumps({k: v for k, v in rc.items() if k not in ("stir", "liquify", "warp", "_upto")}, sort_keys=True),
           json.dumps(head), held, gate, None if own is None else tuple(own))
    got = _BEFORE_STIR.get("got")
    if got is None or got[0]() is not notes or got[1]() is not tracks or got[2] != key:
        # weak links: the kept work goes when the notes or tracks go
        gone = lambda ref: any(r is ref for r in _BEFORE_STIR.get("got", ())[:2]) and forget_kept()
        got = (weakref.ref(notes, gone), weakref.ref(tracks, gone), key,
               _before_stir(notes, tracks, rc, held, gate, own))
        _BEFORE_STIR["got"] = got
        _BEFORE_STIR.pop("chain", None)
    return got[3]


CHAIN_MOST = 8  # kept steps at most: each one copies every note's colour


def _step_key(k, rc, i_stir, i_turn):
    """(k, rc, i_stir, i_turn) -> the step's own settings as text."""
    if k == "stir":
        st = rc.get("stir")
        stirs = st if isinstance(st, list) else [st] if st else []
        return "stir" + json.dumps(stirs[i_stir] if i_stir < len(stirs) else None, sort_keys=True)
    if k == "turned":
        turns = turns_of(rc)
        return "turned" + json.dumps(turns[i_turn] if i_turn < len(turns) else None)
    if k in ("warp", "liquify"):
        return k + json.dumps(rc.get(k), sort_keys=True)
    return k  # mode settings are in _kept_before's key


def _kept_run(b, rc, steps, turn0, laps, keep_end=False):
    """(b, rc, steps, turn0, laps, keep_end) -> (now, pick, laps) after the steps, reusing the longest kept run
    (read-only)."""
    n, at, low, now, which, pals, pick, box, own = b[3]
    chain = _BEFORE_STIR.get("chain")
    if chain is None or chain[0] is not b:
        chain = _BEFORE_STIR["chain"] = (b, [])
    kept = chain[1]
    keys, ns, nt = [], 0, turn0
    for k in steps:
        keys.append(_step_key(k, rc, ns, nt))
        ns += k == "stir"
        nt += k == "turned"
    start = 0
    for e in reversed(kept):  # longest kept run first
        i = e[0]
        if i < len(steps) and e[1] == tuple(keys[:i + 1]):
            start = i + 1
            now, pick = e[2], e[3]
            laps = None if e[4] is None else [e[4]]
            break
    del kept[sum(1 for e in kept if e[0] < start):]
    ns = steps[:start].count("stir")
    nt = turn0 + steps[:start].count("turned")
    last = len(steps) - 1
    for i in range(start, len(steps)):
        k = steps[i]
        now, pick = run_steps([k], n, at, low, now, rc, which, pals, pick, box, own, laps=laps, turn0=nt, stir0=ns)
        ns += k == "stir"
        nt += k == "turned"
        if i == last and not keep_end:
            break
        if i < last and (all(x == "turned" for x in steps[i + 1:])
                         or k == "stir" and steps[i + 1] == "stir" and i + 1 < last):
            continue
        if len(kept) >= CHAIN_MOST:
            continue
        for a in (now, pick, None if laps is None else laps[0]):
            if isinstance(a, np.ndarray) and a.flags.writeable:
                a.setflags(write=False)
        kept.append((i, tuple(keys[:i + 1]), now, pick, None if laps is None else laps[0]))
    return now, pick, laps


BEFORE_STIR_LEAST = 100_000  # smaller shapes: nothing kept
_BEFORE_STIR = {}  # 'got': (weak notes, weak tracks, key, _before_stir's result) of the last big stirred shape
_KEEP_WHILE = [None]  # a function: True = keep quick work now (a Stir / Warp / Liquify window open)


def keep_while(fn):
    """fn -> sets whether quick work is kept (fn() True = keep; None = always)."""
    _KEEP_WHILE[0] = None if fn is None else weakref.WeakMethod(fn) if hasattr(fn, "__self__") else lambda: fn


def keeping():
    ref = _KEEP_WHILE[0]
    fn = None if ref is None else ref()
    return True if fn is None else bool(fn())


def forget_kept():
    """Drop everything kept for quick Stir changes (New / Open / Stir window closed / notes gone)."""
    _BEFORE_STIR.clear()
    _SORTED.clear()
    _ROWS.clear()
    from notes import shape_bend
    shape_bend._LQ_KEPT[0] = None  # Liquify's kept pieces too


def _before_stir(notes, tracks, rc, held, gate, own):
    """(notes, tracks, rc, held, gate, own) -> (settled notes, rounds, turns, all_stirred's args), or None; arrays
    read-only."""
    out = []
    _recoloured(notes, tracks, rc, held, gate, own, lambda *a: out.append(a))
    if not out:
        return None
    notes2, lap, tw, args = out[0]
    mine = {}  # copy the caller's arrays: theirs stay theirs

    def own(a):
        if not isinstance(a, np.ndarray):
            return a
        if id(a) not in mine:
            b = a.copy() if any(np.shares_memory(a, x) for x in (notes, tracks) if isinstance(x, np.ndarray)) else a
            if b is not a:
                _apart_copied(a, b)
            b.setflags(write=False)
            mine[id(a)] = b
        return mine[id(a)]
    return own(notes2), own(lap), tw, tuple(own(x) for x in args)


def _recoloured(notes, tracks, rc, held, gate, own, keep=None):
    """Recolour's own work; keep(...) takes the result instead of stirring."""
    if tracks is None and len(notes) and rc["mode"] in SPLIT:  # no tracks: Split works on one colour
        tracks = np.zeros(len(notes), np.int64)
    if tracks is None or not len(notes) or plan(tracks, rc) is None:
        return notes, tracks
    if gate and (rc.get("liquify") or rc.get("warp")):  # Liquify / Warp work on where notes show (liquify.shown_places)
        rc = dict(rc, _gate=True)
    t = np.asarray(tracks, np.int64)
    if not held:
        notes, t = settled(notes, t)
    # a Reverse's swap is undone first (earlier steps work from the colours before it) and made again at its place in
    # the order (run_steps)
    tw = rc.get("turned")
    if tw:
        t = t - t % ROUND + turned_map(tw, back=True)(t % ROUND)
    which, pals = plan(t, rc)
    low = t % ROUND
    lap = t - low  # round set aside, put back after
    box, own = colour_box(notes, rc, own)
    at = places_of(notes, rc, gate, box_of(notes))
    pick = dice(at, low, rc["seed"], 1, (box[0], box[2]))
    order = steps_of(rc)
    if keep:  # steps before the first bend run here; the rest is the caller's, with the last Reverse's swap
        head, rest = split_order(order)
        now, pick = run_steps(head, notes, at, low, low, rc, which, pals, pick, box, own)
        last = turn_swap(turns_of(rc)[order.count("turned") - 1], pals) if "turned" in rest else None
        return keep(notes, lap, last, (notes, at, low, now, which, pals, pick, box, own))
    laps = laps_of(lap)
    now, _ = run_steps(order, notes, at, low, low, rc, which, pals, pick, box, own, laps=laps)
    return notes, laps_now(lap, laps) + now


def split_order(order):
    """order -> (leading Shuffle / Split and Reverse steps, the rest from the first Stir / Warp / Liquify)."""
    i = 0
    while i < len(order) and order[i] in ("mode", "turned"):
        i += 1
    return order[:i], order[i:]


def bend_tail(rest):
    """rest -> (rest without a last Reverse and Liquify, Reverse last?, Liquify last?)."""
    end_turn = bool(rest) and rest[-1] == "turned"
    body = rest[:-1] if end_turn else rest
    end_liq = bool(body) and body[-1] == "liquify"
    return (body[:-1] if end_liq else body), end_turn, end_liq


def liquify_last(rc, kind="liquify"):
    """True when kind (liquify or warp) is rc's last colour step, or only a Reverse follows it: the brush's Live work
    needs that."""
    _, rest = split_order(steps_of(rc))
    body = rest[:-1] if rest and rest[-1] == "turned" else rest
    return bool(body) and body[-1] == kind


def shown_colours(pals):
    """pals -> every colour the sets can show, sorted (what a Reverse turns round)."""
    return np.unique(np.concatenate(pals)) if pals else np.zeros(0, np.int64)


def reversal(cols):
    """cols -> the swap turning cols round (first <-> last), or None for fewer than 2."""
    cols = [int(c) for c in cols]
    return clean_turned([[a, b] for a, b in zip(cols, cols[::-1])])


def reverse_list(r, tracks, all16=False):
    """r, tracks, all16 -> every colour r's sets show, Colours / Split additions included (tracks: stored colours, any
    rounds)."""
    rc = rule_of(dict(r, most=16) if all16 else r)
    t = np.asarray(tracks, np.int64) % ROUND
    if rc is None:
        return np.unique(t)
    rc = kept_rule(rc)
    if rc.get("turned"):
        t = turned_map(rc["turned"], back=True)(t)
    p = plan(t, rc)
    return np.unique(t) if p is None else shown_colours(p[1])


def reversed_rc(r, tracks, swap, all16=False):
    """r, tracks, swap, all16 -> saved Recolour r after one more Reverse press (a second press in a row cancels the
    first)."""
    rc = clean_recolour(r) or {"mode": KEEP, "seed": 1}  # no Recolour yet: start from KEEP
    S = reversal(reverse_list(rc, tracks, all16))
    out = {k: v for k, v in rc.items() if k not in ("turned", "turns", "order")}
    stored = turn_again(rc.get("turned"), swap)
    if stored:
        out["turned"] = stored
    turns, o = turns_of(rc), order_of(rc)
    if o and o[-1] == "turned" and turns:
        c = turn_again(turns[-1], {a: b for a, b in S}) if S else turns[-1]
        turns, o = turns[:-1] + ([c] if c else []), o[:-1] + (["turned"] if c else [])
    elif S:
        turns, o = turns + [S], o + ["turned"]
    out["turns"] = turns
    return with_order(clean_recolour(out), o)


def turn_swap(tw, pals):
    """tw, pals -> tw as it works on these sets, or the shown colours turned round when tw names colours the sets
    lack."""
    if not tw:
        return tw
    cols = set(shown_colours(pals).tolist())
    if all(b in cols for a, b in tw if a in cols):
        return tw
    return reversal(sorted(cols))


def run_steps(steps, notes, at, low, now, rc, which, pals, pick, box, own, laps=None, turn0=0, stir0=0):
    """steps -> now after these colour steps in order, plus the dice for the later ones; turn0 / stir0: Reverses / Stirs
    before them (user 2026-11-10)."""
    st = rc.get("stir")
    stirs = st if isinstance(st, list) else [st] if st else []
    turns = turns_of(rc)
    n, nt = stir0, turn0
    for k in steps:
        if k == "mode":
            now, pick = _mode_step(notes, at, low, now, rc, which, pals, pick, box, own)
        elif k == "stir":
            one = stirs[n] if n < len(stirs) else None
            n += 1
            if one:
                now = stirred(notes, at, low, now, dict(rc, stir=one), which, pals, pick, box, own, laps=laps)
        elif k == "warp":
            now = warped_now(notes, at, low, now, rc, which, pals, pick, box, own, laps=laps)
        elif k == "liquify":
            now = liquified_now(notes, at, low, now, rc, which, pals, pick, box, own, laps=laps)
        elif k == "turned":
            tw = turn_swap(turns[nt], pals) if nt < len(turns) else None
            nt += 1
            if tw:
                now = turned_map(tw)(now)
    return now, pick


def _mode_step(notes, at, low, cur, rc, which, pals, pick, box, own):
    """cur -> (new colours, dice for the later steps) after Scattered / Clumps; low = the colours before Recolour."""
    if rc["mode"] not in MODES:
        return cur, pick
    corner = (box[0], box[2])
    if cur is not low:  # after a Stir / Reverse, a note's set = its colour now
        ids, first = np.unique(low, return_index=True)
        which = np.asarray(which)[first][np.clip(np.searchsorted(ids, cur), 0, len(ids) - 1)]
    roll = dice(at, low, rc["seed"], 0, corner)
    clumps = rc["mode"] == "clumps"
    if clumps:  # Clumps: each note takes its area's colour
        n = sum(len(p) for p in pals) if rc.get("mix") and len(pals) > 1 else max(len(p) for p in pals)
        pick, roll = areas(at, rc, pick, n, box, own), np.zeros(len(notes))
    if rc.get("by"):
        lead = leaders(at, rc["by"])
        pick, roll = pick[lead], roll[lead]
    change = roll < (1.0 if clumps else rc["amount"] / 100)
    shares = rc.get("shares")
    take = torn if rc["mode"] == "scatter" else lambda p, w, own, u: p[picked(w, u)]
    if rc.get("mix") and len(pals) > 1:
        pool = np.concatenate(pals)  # each set weighed by its colour count (even shares: every colour alike)
        w = np.concatenate([weights(len(p), shares) * len(p) for p in pals])
        new = np.where(change, take(pool, w / w.sum(), cur, pick), cur)
        return kept_apart(notes, cur, new, np.unique(pool), pick), pick
    new = cur.copy()
    for s, p in enumerate(pals):
        m = np.flatnonzero(which == s)
        if len(p) < 2 or not len(m):
            continue
        if len(m) == len(cur):  # one set holds every note: no copies, so kept_apart finds its remembered plan
            got = np.where(change, take(p, weights(len(p), shares), cur, pick), cur)
            return kept_apart(notes, cur, got, p, pick), pick
        got = np.where(change[m], take(p, weights(len(p), shares), cur[m], pick[m]), cur[m])
        new[m] = kept_apart(notes[m], cur[m], got, p, pick[m])
    return new, pick


def all_stirred(notes, at, low, now, rc, which, pals, pick, box, own, laps=None):
    """(notes, rc, now) -> now after all Stirs, then the Warp, then the Liquify (fixed order)."""
    now = stirs_only(notes, at, low, now, rc, which, pals, pick, box, own, laps=laps)
    now = warped_now(notes, at, low, now, rc, which, pals, pick, box, own, laps=laps)
    return liquified_now(notes, at, low, now, rc, which, pals, pick, box, own, laps=laps)


def warped_now(notes, at, low, now, rc, which, pals, pick, box, own, laps=None):
    """(notes, rc, now) -> now after rc's Warp (notes/warp.py), or as it is without one."""
    if not rc.get("warp"):
        return now
    from notes.warp import warped
    return warped(notes, at, low, now, rc, which, pals, pick, box, own, laps=laps)


def liquified_now(notes, at, low, now, rc, which, pals, pick, box, own, laps=None):
    """(notes, rc, now) -> now after rc's Liquify (notes/liquify.py), or as it is without one."""
    if not rc.get("liquify"):
        return now
    from notes.liquify import liquified
    return liquified(notes, at, low, now, rc, which, pals, pick, box, own, laps=laps)


def stirs_only(notes, at, low, now, rc, which, pals, pick, box, own, laps=None):
    """(notes, rc, now) -> now after every Stir of rc in order; a stir at its defaults is skipped."""
    st = rc.get("stir")
    for one in (st if isinstance(st, list) else [st] if st else []):
        if one:
            now = stirred(notes, at, low, now, dict(rc, stir=one), which, pals, pick, box, own, laps=laps)
    return now


def stirred(notes, at, low, now, rc, which, pals, pick, box, own, laps=None):
    """Each note takes the colour of the note found where Stir brings it from. sets "stay" (default): the colour in the
    same place of its own set, so the pattern bends whole (a user's feedback 2026-11-02: it broke into patches); "move":
    that note's colour itself."""
    st = rc.get("stir")
    if not st or not len(at):
        return now
    full = full_stir(st)
    inside = area_inside(at, rc, box, own) if full["reach"] and (full["reverse"] or full["flip_in"] != "whole") \
        else None
    after = full["flip_of"] == "after" and (full["flip_side"] or full["flip_up"])
    if after:  # mirrored stir: each note looks where its mirror spot looks; flips use the notes' own spots
        mid = (np.asarray(at[:, 0], np.float64) + np.asarray(at[:, 1], np.float64)) / 2
        key = np.asarray(at[:, 2], np.float64)
    else:
        mid, key = stir_from(at, rc, box, own, colours=now)
    there = None
    if inside is not None and full["flip_in"] != "whole":  # flips only inside or outside the area
        there = inside if full["flip_in"] == "inside" else ~inside
    # area mirror: flips in place; 'by order' swaps each key row's notes by their order
    part = there if there is not None and full["mirror"] == "area" and there.any() else None
    order = full["flip_side"] and full["flip_by"] == "order"
    side, up, smooth = full["flip_side"] and not order, full["flip_up"], full["smooth"]
    if part is not None:  # inside: flip across the overlap, row by row / time by time; outside: each piece flips across
        # itself
        fm, fk = area_mirrored(at, mid, key, rc, box, own, side, up, smooth, full["flip_in"] == "outside")
    else:
        fm, fk = flipped(at, mid, key, side, up, smooth)
    if side or up:  # spots the mirror pushed past a row's end bounce back in; a spot already past before stays
        fm, fk = bounced(at, fm, fk, side, up, mid, key)
    if there is not None:
        fm, fk = np.where(there, fm, mid), np.where(there, fk, key)
    mid, key = stir_from(at, rc, box, own, (fm, fk), now) if after else (fm, fk)
    src = nearest(at, mid, key)
    if order:  # the found note's twin's colour (after: the colour the note's own twin found)
        twin = row_twins(at, now, part)
        got = src[twin] if after else twin[src]
        src = got if there is None else np.where(there, got, src)
    move = st.get("sets") == "move" or len(pals) < 2
    if move:
        new = now[src]
    else:  # colours come in blocks of 'most' (e.g. 15 / 16 with channel 10): the note's own block, the found one's
    # colour
        per = rc.get("most", MOST)
        pool = np.concatenate(pals)
        set_of = np.repeat(np.arange(len(pals)), [len(p) for p in pals])
        o = np.argsort(pool, kind="stable")
        want = now // per * per + now[src] % per
        i = o[np.clip(np.searchsorted(pool[o], want), 0, len(pool) - 1)]
        # no such colour in the block: the found note's colour, as Move does
        new = np.where(pool[i] == want, want, now[src])
    lead = leaders(at, rc["by"]) if rc.get("by") else None
    if lead is not None:
        new = new[lead]
    carry(laps, src, lead=lead)  # rounds follow the colours
    if inside is not None and full["reverse"] and inside.any():  # inside the area each set's colours turn round: first
        # <-> last
        new = new.copy()
        sets = [np.sort(np.asarray(p, np.int64)) for p in pals]
        flat = np.concatenate(sets)
        if len(np.unique(flat)) == len(flat):  # one look-up for all sets when no colour sits in two; else set by set
            o = np.argsort(flat, kind="stable")
            fs, rv = flat[o], np.concatenate([p[::-1] for p in sets])[o]
            j = np.clip(np.searchsorted(fs, new), 0, len(fs) - 1)
            m = inside & (fs[j] == new)
            new[m] = rv[j[m]]
        else:
            for p in sets:
                if len(p) < 2:
                    continue
                j = np.clip(np.searchsorted(p, new), 0, len(p) - 1)
                m = inside & (p[j] == new)
                new[m] = p[::-1][j[m]]
    if move and len(pals) > 1:
        return kept_apart(notes, low, new, np.unique(np.concatenate(pals)), pick)
    if move:
        return kept_apart(notes, low, new, pals[0], pick) if len(pals[0]) >= 2 else new
    mine = set_of[o[np.clip(np.searchsorted(pool[o], new), 0, len(pool) - 1)]]  # Per chord: the leader's set
    by_set = np.argsort(mine, kind="stable")  # each set's notes in order, sorted once (a pass per set was slow with
    # many sets)
    ends = np.cumsum(np.bincount(mine, minlength=len(pals)))
    for s, p in enumerate(pals):
        m = by_set[ends[s - 1] if s else 0:ends[s]]
        if len(p) >= 2 and len(m):
            new[m] = kept_apart(notes[m], low[m], new[m], p, pick[m])
    return new


def from_whole(notes, tracks, wn, wt, held=False, back=None, rounds=False):
    """Notes and tracks of a piece cut from a stirred whole: each note takes the whole's colour at its spot; rounds: the
    round follows too."""
    t = np.asarray(tracks, np.int64)
    if not held:
        notes, t = settled(notes, t)
    if not len(notes) or not len(wn) or wt is None:
        return notes, t
    at = back(notes) if back else notes
    mid = (np.asarray(at[:, 0], np.float64) + np.asarray(at[:, 1], np.float64)) / 2
    key = np.asarray(at[:, 2], np.int64)
    got = nearest(wn, mid, key, own=False)
    # a cut sliver's middle can sit nearer the next note: the covering note wins
    ws, we, wk = (np.asarray(wn[:, c], np.int64) for c in (0, 1, 2))
    o = np.lexsort((ws, wk))
    line = wk[o].astype(np.float64) * 2.0 ** 42 + ws[o]
    j = np.searchsorted(line, key.astype(np.float64) * 2.0 ** 42 + mid, side="right") - 1
    ok = j >= 0
    c = o[np.maximum(j, 0)]
    ok &= (wk[c] == key) & (we[c] > mid)
    got = np.where(ok, c, got)
    # stacked notes all covering the middle: the one it was cut from wins (same start, else same end + velocity)
    ps, pe = np.asarray(at[:, 0], np.int64), np.asarray(at[:, 1], np.int64)
    k64 = key.astype(np.int64) << 41
    line = (wk[o] << 41) + ws[o]
    j = np.minimum(np.searchsorted(line, k64 + ps), len(o) - 1)
    c = o[j]
    same_start = (line[j] == k64 + ps) & (we[c] >= pe)
    if np.asarray(wn).shape[1] > 3 and np.asarray(notes).shape[1] > 3:
        wv = np.asarray(wn[:, 3], np.int64)
        oe = np.lexsort((wv, we, wk))
        line_e = (((wk[oe] << 41) + we[oe]) << 7) + wv[oe]
        want = ((k64 + pe) << 7) + np.asarray(notes[:, 3], np.int64)
        je = np.minimum(np.searchsorted(line_e, want), len(oe) - 1)
        ce = oe[je]
        same_end = (line_e[je] == want) & (ws[ce] <= ps)
        got = np.where(same_end & ~same_start, ce, got)
    got = np.where(same_start, c, got)
    if rounds:
        return notes, np.asarray(wt, np.int64)[got]
    return notes, t - t % ROUND + np.asarray(wt, np.int64)[got] % ROUND


def unit_xy(mid, key, rc, box, own):
    """(note middle in ticks, key) -> (x, y) 0..1 in the colour box, with flip, turn and whole-box shares taken in."""
    f = rc.get("frame")
    turned = bool(f and f[1])
    t0, t1, k0, k1 = own if turned else box
    x = (np.asarray(mid, np.float64) - t0) / max(t1 - t0, 1.0)
    y = (np.asarray(key, np.float64) - k0) / (k1 - k0) if k1 > k0 else np.full(len(x), 0.5)
    if turned:
        x, y = 0.5 + f[1] * (y - 0.5), 0.5 + f[2] * (x - 0.5)
        (a0, a1), (b0, b1) = whole_shares(rc)
        x, y = (x - a0) / max(a1 - a0, 1e-12), (y - b0) / max(b1 - b0, 1e-12) if b1 > b0 else y
    return x, y


def from_unit(x, y, rc, box, own):
    """unit_xy's way back: (x, y) in the colour box -> (middle in ticks, key)."""
    f = rc.get("frame")
    turned = bool(f and f[1])
    t0, t1, k0, k1 = own if turned else box
    if turned:
        (a0, a1), (b0, b1) = whole_shares(rc)
        x, y = a0 + x * (a1 - a0), b0 + y * (b1 - b0) if b1 > b0 else y
        x, y = 0.5 + f[2] * (y - 0.5), 0.5 + f[1] * (x - 0.5)  # f[1], f[2] are +-1: each is its own inverse
    return t0 + x * max(t1 - t0, 1.0), (k0 + y * (k1 - k0) if k1 > k0 else np.full(np.shape(x), float(k0)))


def stir_from(at, rc, box, own, spots=None, colours=None):
    """(middle ticks, key) each note's colour comes from under rc's Stir: its box place turned back by Turn + Twist,
    then un-squeezed if Squeeze is on; spots / colours replace the notes' own places / colours."""
    st = full_stir(rc.get("stir"))
    if spots is None:
        s, e, k = (np.asarray(at[:, c], np.float64) for c in (0, 1, 2))
        mid = (s + e) / 2
    else:
        mid, k = (np.asarray(v, np.float64) for v in spots)
    edge = st["edge"]
    rep = None
    if edge in WRAPS or edge == "bend":  # Bend rows: Smooth corners round an outline's corner, no seam.
        rows = rows_of(at, st["bend_smooth"] if edge == "bend" else 0.0)
        t0, t1 = float(at[:, 0].min()), float(at[:, 1].max())
        if edge == "repeat" and colours is not None:
            rep = rows.repeat_of(at, colours)
        elif edge in BOUNCES and colours is not None and len(at):
            rep = rows.bounce_of(at, colours, edge == "bounce2")
    if edge == "bend":  # stretch each key row to the notes' full width, so no empty spot is left to take colour from
        mid = rows.stretched(mid, k, t0, t1)
    x, y = unit_xy(mid, k, rc, box, own)
    cx, cy = (v / 100 for v in st["centre"])
    dx, dy = x - cx, y - cy
    turn = st["turn"] / 360
    reach = st["reach"]
    (kx, ky), (rx, ry) = area_scales(st, lambda u, v: from_unit(u / 100, v / 100, rc, box, own), rc.get("ppq"))
    fast = loops()
    if fast and len(x) and not (reach and st["area"] == DRAWN) and not bulge_out_on(st):  # compiled walk, same numbers
        # as the Python path (files/fastloops.stir_spots); user decided 2026-11-07: fast even at 3 M notes
        fp, ip = stir_numbers(st, (cx, cy), (kx, ky), (rx, ry))
        x, y = np.ascontiguousarray(x, np.float64), np.ascontiguousarray(y, np.float64)
        ox, oy = np.empty_like(x), np.empty_like(y)
        fast.stir_spots(x, y, fp, ip, ox, oy)
        mid, key = from_unit(ox, oy, rc, box, own)
        if edge in WRAPS:
            mid, key = rows.wrapped(mid, key, rep, edge)
        elif edge == "bend":
            mid = rows.unstretched(mid, key, t0, t1)
        return mid, key
    if st["bulge"]:  # Bulge lens: spots look nearer the middle (bulge) or farther (pinch).
        x, y = bulged(x, y, st, (cx, cy), (kx, ky))
        dx, dy = x - cx, y - cy
    seen_x, seen_y = x, y  # where the note is seen: the Area fade for Turn / Twist / Squeeze is measured here.
    if bends(st):  # bends are seen after Turn / Twist and send spots far: the Area is measured before them (seen_x).
        x, y = bent(x, y, st, (cx, cy), (kx, ky), (rx, ry))
        dx, dy = x - cx, y - cy
    whole_twist = st["twist"] and not (reach and st["area_twist"])
    if reach:  # Area: Twist winds out to the edge and fades to none there (Hard edge: cut clean); unticked area parts
        # act on the whole shape.
        q = area_spot_q(seen_x, seen_y, st, (kx, ky))
        w = (q < 1).astype(np.float64) if st["hard"] else 1 - q * q * (3 - 2 * q)
        if st["area_turn"]:
            turn = turn * w
        if st["twist"] and st["area_twist"]:
            turn = turn + st["twist"] * np.sqrt(q) * w
    if whole_twist:
        far = max(np.hypot((X - cx) * rx, (Y - cy) * ry) for X in (0, 1) for Y in (0, 1))
        turn = turn + st["twist"] * np.sqrt(np.hypot(dx * rx, dy * ry) / max(far, 1e-12))
    a = -2 * np.pi * np.asarray(turn, np.float64)
    ca, sa = np.cos(a), np.sin(a)
    X, Y = dx * rx, dy * ry  # spin: turned as seen (rx, ry); else 1, 1 = the box's own way
    x, y = cx + (X * ca - Y * sa) / rx, cy + (X * sa + Y * ca) / ry
    if edge in WRAPS:  # left as it is: Rows.wrapped brings it back by the notes' repeat (user decided 2026-11-10)
        pass
    elif edge != "escape":  # out one side comes back in the other: the colours tile (user decided 2026-11-02).
        out = lambda v: (v < -1e-9) | (v > 1 + 1e-9)  # a hair past the edge still counts as inside
        x = np.clip(np.where(out(x), np.mod(x, 1.0), x), 0, 1)
        y = np.clip(np.where(out(y), np.mod(y, 1.0), y), 0, 1)
    else:  # escape: clipped to the edge, so the edge colours stretch in.
        x, y = np.clip(x, 0, 1), np.clip(y, 0, 1)
    if st["squeeze"]:
        sx = np.where(x < cx, 0.5 * x / max(cx, 1e-12), 0.5 + 0.5 * (x - cx) / max(1 - cx, 1e-12))
        sy = np.where(y < cy, 0.5 * y / max(cy, 1e-12), 0.5 + 0.5 * (y - cy) / max(1 - cy, 1e-12))
        if reach and st["area_squeeze"]:  # the Area's squeeze fades too: outside it nothing moves.
            sx, sy = x + (sx - x) * w, y + (sy - y) * w
        x, y = sx, sy
    mid, key = from_unit(x, y, rc, box, own)
    if edge in WRAPS:  # wrap: past the key rows comes back in the far side (whole rows / repeat, so colour turns line
        # up); bounce: off the ends.
        mid, key = rows.wrapped(mid, key, rep, edge)
    elif edge == "bend":
        mid = rows.unstretched(mid, key, t0, t1)
    return mid, key


def stir_numbers(st, c, k, r):
    """Stir st -> (float array, int array) for the compiled walk (files/fastloops.stir_spots), worked out as stir_from
    and the bends do."""
    (cx, cy), (kx, ky), (rx, ry) = c, k, r
    reach = st["reach"]
    area = reach is not None
    turn = st["turn"] / 360
    whole_twist = bool(st["twist"] and not (reach and st["area_twist"]))
    per_note = bool((reach and st["area_turn"]) or (reach and st["twist"] and st["area_twist"]) or whole_twist)
    a0 = -2 * np.pi * np.asarray(turn, np.float64)
    ca0, sa0 = float(np.cos(a0)), float(np.sin(a0))
    far_twist = float(max(np.hypot((X - cx) * rx, (Y - cy) * ry) for X in (0, 1) for Y in (0, 1)))
    am = tuple(v / 100 for v in (st["spot"] or st["centre"]))

    def far(m):
        return max(math.hypot((X - m[0]) * rx, (Y - m[1]) * ry) for X in (0, 1) for Y in (0, 1)) or 1.0
    f = [0.0] * 32
    f[0:9] = [cx, cy, rx, ry, turn, st["twist"], ca0, sa0, far_twist]
    if area:
        tilt = math.radians(st["tilt"]) if st["tilt"] else 0.0
        f[9:19] = [am[0], am[1], kx, ky, reach / 200 * size_scale(st, k), math.cos(tilt), math.sin(tilt),
                   st["skew"], st["stretch"] / 100, st["stretch_up"] / 100]
    m = bulge_size(st["bulge"]) if st["bulge"] else 1.0
    f[19:21] = [m, m - 1]
    if st["kaleido"] >= 2:
        wedge = 2 * np.pi / st["kaleido"]
        f[21:24] = [math.radians(st["kaleido_turn"]), wedge, wedge / 2]
    f[24:26] = [st["ripple"] / 100, st["ripple_len"] / 100]
    wa = math.radians(st["wring_angle"])
    f[26:29] = [math.cos(wa), math.sin(wa), 2 * np.pi * st["wring"]]
    f[29:32] = [st["polar"] / 100, far((cx, cy)), far(am)]
    kinds = {"square": 1, "diamond": 2}
    i = [int(area), int(st["hard"]), kinds.get(st["area"], 0), int(bool(st["tilt"])), int(bool(st["skew"])),
         int(st["area_turn"]), int(st["area_twist"]), int(st["area_squeeze"]), int(st["area_bulge"]),
         int(bool(st["bulge"])), int(st["kaleido"] >= 2),
         ("side", "up", "rings").index(st["ripple_kind"]) if st["ripple"] else -1, int(bool(st["wring"])),
         int(bool(st["polar"])), int(st["area_kaleido"]), int(st["area_ripple"]), int(st["area_wring"]),
         int(st["area_polar"]), int(st["round_edge"] == "cut"), int(whole_twist), int(per_note),
         {"escape": 1, "wrap": 2, "repeat": 2, "bounce": 2, "bounce2": 2}.get(st["edge"], 0),
         int(st["squeeze"])]  # 0 = tiled, 1 = clipped (escape), 2 = neither (wraps, bounces)
    return np.array(f, np.float64), np.array(i, np.int64)


def bulge_size(b):
    """Bulge % -> the middle's magnification: +100 % = 2, -100 % = 1/2, 0 = 1."""
    m = 1 + abs(b) / 100
    return m if b > 0 else 1 / m


def bulged(x, y, st, c, k):
    """Spots (x, y) -> where stir st's Bulge has them look: a lens (middle m times, edge 1/m), inside the reach's
    outline; the Area's middle, or the Centre point's oval inside the box (its edge made creases)."""
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    m = bulge_size(st["bulge"])
    mx, my, q = bulge_q(x, y, st, c, k)
    ok = (q < 1) & (q > 1e-12)
    g = np.ones_like(q)
    g[ok] = 1 / (m - (m - 1) * q[ok])  # ratio of new to old distance
    return mx + (x - mx) * g, my + (y - my) * g


def bulge_q(x, y, st, c, k):
    """Bulge's middle (mx, my) and each spot's distance q (1 = the lens edge): the Area's own if area_bulge, else the
    box-sides oval round Centre point c (bulge_out: grown through the corners, q / sqrt 2; default on for Shape tabs,
    user decided 2026-11-17)."""
    if st["reach"] and st["area_bulge"]:
        mx, my = (v / 100 for v in (st["spot"] or st["centre"]))
        return mx, my, area_spot_q(x, y, st, k)
    mx, my = c
    dx, dy = x - mx, y - my
    q = np.hypot(np.where(dx > 0, dx / max(1 - mx, 1e-12), -dx / max(mx, 1e-12)),
                 np.where(dy > 0, dy / max(1 - my, 1e-12), -dy / max(my, 1e-12)))
    return mx, my, (q / math.sqrt(2) if st.get("bulge_out") else q)


def bulge_out_on(st):
    """True when stir st's Bulge reaches past the box (not Area bulge): the compiled walk can't do that."""
    return bool(st["bulge"] and st.get("bulge_out") and not (st["reach"] and st["area_bulge"]))


def bends(st):
    """Whether stir st has any bend (polar, ripple, kaleidoscope, wring) on."""
    return bool(st["polar"] or st["ripple"] or st["kaleido"] >= 2 or st["wring"])


def flip_of_matters(st):
    """Whether Flip what can change stir st: it flips and also moves colours (stir_from's terms), or flips both ways in
    Note order; else the window greys it (user decided 2026-11-09)."""
    if not (st["flip_side"] or st["flip_up"]):
        return False
    return bool(st["turn"] or st["twist"] or st["bulge"] or bends(st)
                or (st["squeeze"] and list(st["centre"]) != [50.0, 50.0])
                or (st["flip_side"] and st["flip_up"] and st["flip_by"] == "order"))


def bent(x, y, st, c, k, r):
    """Spots (x, y) -> where stir st's bends have them look, undone in the seen order (Kaleidoscope, Ripple, Twist along
    a line, Straight to round); round c, or the Area's middle when its tick is on."""
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    rx, ry = r
    area = st["reach"] is not None
    if area:
        q = area_spot_q(x, y, st, k)
        hard = (q < 1).astype(np.float64)
        soft = hard if st["hard"] else 1 - q * q * (3 - 2 * q)
        am = tuple(v / 100 for v in (st["spot"] or st["centre"]))

    def where(key, rnd=False):
        """(middle, weight; None = everywhere) of one bend."""
        if area and st["area_" + key]:
            return am, (hard if rnd and st["round_edge"] == "cut" else soft)
        return c, None

    def seen(m):
        return (x - m[0]) * rx, (y - m[1]) * ry

    def put(m, X, Y, w, share=1.0):
        nx, ny = m[0] + X / rx, m[1] + Y / ry
        f = share if w is None else w * share
        return x + (nx - x) * f, y + (ny - y) * f

    def far(m):
        return max(math.hypot((X - m[0]) * rx, (Y - m[1]) * ry) for X in (0, 1) for Y in (0, 1)) or 1.0

    if st["kaleido"] >= 2:  # Kaleidoscope: each wedge mirrored round the middle.
        m, w = where("kaleido", True)
        X, Y = seen(m)
        t = math.radians(st["kaleido_turn"])
        wedge = 2 * np.pi / st["kaleido"]
        a = np.mod(atan2(Y, X) - t, wedge)
        a = np.where(a > wedge / 2, wedge - a, a) + t
        R = np.hypot(X, Y)
        x, y = put(m, R * np.cos(a), R * np.sin(a), w)
    if st["ripple"]:  # Ripple: shifts along a wave (sideways or up stripes, or rings).
        m, w = where("ripple")
        X, Y = seen(m)
        h, L = st["ripple"] / 100, st["ripple_len"] / 100
        kind = st["ripple_kind"]
        if kind == "side":
            X = X + h * np.sin(2 * np.pi * Y / L)
        elif kind == "up":
            Y = Y + h * np.sin(2 * np.pi * X / L)
        else:
            R = np.hypot(X, Y)
            g = np.where(R > 1e-12, (R + h * np.sin(2 * np.pi * R / L)) / np.maximum(R, 1e-12), 1.0)
            X, Y = X * g, Y * g
        x, y = put(m, X, Y, w)
    if st["wring"]:  # Twist along a line: turns more the farther along the line.
        m, w = where("wring")
        X, Y = seen(m)
        a = math.radians(st["wring_angle"])
        ca, sa = math.cos(a), math.sin(a)
        u, v = X * ca + Y * sa, Y * ca - X * sa
        phi = 2 * np.pi * st["wring"] * u / far(m)
        u, v = u + v * np.sin(phi), v * np.cos(phi)
        x, y = put(m, u * ca - v * sa, u * sa + v * ca, w)
    if st["polar"]:  # Straight to round: angle -> across, distance -> up (stripes become rays / rings).
        m, w = where("polar", True)
        X, Y = seen(m)
        across = (atan2(Y, X) + np.pi) / (2 * np.pi)
        up = area_spot_q(x, y, st, k) if w is not None else np.hypot(X, Y) / far(m)
        f = st["polar"] / 100 * (1.0 if w is None else w)
        x, y = x + (across - x) * f, y + (up - y) * f
    return x, y


def area_spot_q(x, y, st, k):
    """area_q of spots (x, y) for stir st's Area, from its own spot or Centre point: 0 in the middle, 1 on the
    outline."""
    ax, ay = (v / 100 for v in (st["spot"] or st["centre"]))
    # rounded: a note exactly on the outline counts as out on both sides.
    return np.clip(np.round(area_q(*area_local(x - ax, y - ay, st, k), st), 9), 0.0, 1.0)


def area_inside(at, rc, box, own):
    """Which notes in at sit inside rc's Stir area (before any stir), as bools; None = no area."""
    st = full_stir(rc.get("stir"))
    if not st["reach"]:
        return None
    s, e, k = (np.asarray(at[:, c], np.float64) for c in (0, 1, 2))
    x, y = unit_xy((s + e) / 2, k, rc, box, own)
    kxy = area_scales(st, lambda u, v: from_unit(u / 100, v / 100, rc, box, own), rc.get("ppq"))[0]
    return area_spot_q(x, y, st, kxy) < 1


def area_dist(dx, dy, area):
    """Distance (dx, dy) from the Centre point, in the Stir area's measure: outline at 1 (circle, square or diamond)."""
    if area == "square":
        return np.maximum(np.abs(dx), np.abs(dy))
    if area == "diamond":
        return np.abs(dx) + np.abs(dy)
    return np.hypot(dx, dy)


def area_scales(st, spot, ppq):
    """((kx, ky), (rx, ry)) per stir: the box's across / up distances in the area's measure (round) and the spin's;
    spot(u, v) = (tick, key) of % of the box. Without seen or PPQ: 1, 1."""
    c = st["seen"]
    if not c or not ppq or not (st["round"] or st["spin"]):
        return (1.0, 1.0), (1.0, 1.0)
    t, k = spot(np.array([0.0, 100.0, 0.0]), np.array([0.0, 0.0, 100.0]))
    lx = math.hypot((t[1] - t[0]) / ppq, (k[1] - k[0]) * c)  # box sides as seen, in beats
    ly = math.hypot((t[2] - t[0]) / ppq, (k[2] - k[0]) * c)
    big = max(lx, ly, 1e-12)
    lx, ly = max(lx, 1e-9 * big) / big, max(ly, 1e-9 * big) / big
    area = (lx, ly) if st["round"] else (1.0, 1.0)
    return area, ((lx, ly) if st["spin"] else (1.0, 1.0))


def area_local(dx, dy, st, k):
    """(dx, dy) from the area's middle (colour box 0..1) -> the area's own (X, Y), outline at about 1: undoes k, Angle
    (tilt), slant (skew) and Stretch; tilt 0 / skew 0 = the old way."""
    r = st["reach"] / 200 * size_scale(st, k)
    X, Y = np.asarray(dx, np.float64) * k[0] / r, np.asarray(dy, np.float64) * k[1] / r
    if st["tilt"]:
        a = math.radians(st["tilt"])
        X, Y = X * math.cos(a) + Y * math.sin(a), Y * math.cos(a) - X * math.sin(a)
    if st["skew"]:
        X = X - st["skew"] * Y
    return X / (st["stretch"] / 100), Y / (st["stretch_up"] / 100)


def area_global(X, Y, st, k):
    """area_local's way back: the area's own (X, Y) -> (dx, dy) from its middle, in the colour box 0..1."""
    X, Y = np.asarray(X, np.float64) * (st["stretch"] / 100), np.asarray(Y, np.float64) * (st["stretch_up"] / 100)
    if st["skew"]:
        X = X + st["skew"] * Y
    if st["tilt"]:
        a = math.radians(st["tilt"])
        X, Y = X * math.cos(a) - Y * math.sin(a), X * math.sin(a) + Y * math.cos(a)
    r = st["reach"] / 200 * size_scale(st, k)
    return X * r / k[0], Y * r / k[1]


MOST_SIZE_PARTS = 8  # at most this many [share, weight] parts in a step's size_mix


def clean_size_mix(v):
    """A saved size_mix (old: one share number; now: [share, weight] parts) -> cleaned, or None if invalid."""
    if number(v):
        return round(float(v), 6) if -1 < round(v, 6) < 1 else None
    if isinstance(v, list) and 0 < len(v) <= MOST_SIZE_PARTS and all(
            isinstance(p, list) and len(p) == 2 and number(p[0]) and number(p[1]) and -1 <= p[0] <= 1
            and 0 < p[1] <= 1 for p in v):
        return [[round(float(a), 6), round(float(w), 9)] for a, w in v]
    return None


def size_parts(st):
    """Stir st's Size as [share, weight] parts (one part for a single kind)."""
    v = st.get("size_mix")
    if isinstance(v, list):
        return [list(p) for p in v]
    return [[SIZE_SHARE.get(st["size_of"], 0.0) if v is None else v, 1.0]]


def blend_sizes(a, b, reach, f):
    """size_mix for an Add between step f from stir a to b: the area's real size (Size x what 100 % is) blends straight;
    blending the two apart swelled the middle steps. One part of weight 1 = a plain number."""
    got = {}
    for s, w in ((a, (1 - f) * a["reach"] / reach), (b, f * b["reach"] / reach)):
        for share, part in size_parts(s):
            if part * w > 0:
                got[share] = got.get(share, 0.0) + part * w
    total = sum(got.values()) or 1.0
    parts = sorted([sh, w / total] for sh, w in got.items())  # the Size number is rounded: weights made to add up to 1
    if len(parts) == 1:
        return parts[0][0]
    return parts[:MOST_SIZE_PARTS]


def size_scale(st, k):
    """What 100 % Size is, in the area's measure (k = area_scales' (kx, ky)): the box's longer side, or the circle
    inside (share 0..1) / around (share 0..-1) the box, blended by size_mix (user decided 2026-11-05 on the circle
    around)."""
    short = min(k) / max(max(k), 1e-12)
    out = 0.0
    for share, w in size_parts(st):  # each part's counting, weighted (blend_sizes)
        out += w * (1.0 + (short - 1.0) * share if share >= 0 else 1.0 + (math.hypot(1.0, short) - 1.0) * -share)
    return out


def most_reach(st, k):
    """Largest Size for stir st (k = area_scales' (kx, ky)): 200 % of the box however Size is counted (user decided
    2026-11-06), the circle around never under 100 % (user decided 2026-11-05), the circle inside up to
    MOST_REACH_INSIDE; the window and the piano roll drags both use it."""
    scale = size_scale(st, k)
    return min(max(MOST_REACH / scale, 100.0), MOST_REACH_INSIDE)


def area_aspect(st):
    """The area's width over height before Stretch: a drawing's as drawn, else 1."""
    return st["shape"]["aspect"] if st["area"] == DRAWN and st["shape"] else 1.0


def area_corners(st, k):
    """The area's box corners (dx, dy) from its middle in the colour box 0..1, from (-, -), (+, -), (+, +), (-, +) of
    its own (X, Y)."""
    h = 1 / area_aspect(st)
    return area_global(np.array([-1.0, 1.0, 1.0, -1.0]), np.array([-h, -h, h, h]), st, k)


def area_from_box(st, p0, pu, pv, k, keep="size"):
    """Area settings from a dragged box (corners in % of the colour box) -> {middle, reach, stretch, stretch_up, tilt,
    skew}, or None if flat / inside out; keep: "size" (Size stays) or "stretch" (Stretch up stays); user decided
    2026-11-06: a side dragged = its own stretch."""
    p0, pu, pv = (np.asarray(p, np.float64) / 100 for p in (p0, pu, pv))
    c1, c2 = (pu - p0) / 2 * k, (pv - p0) / 2 * k  # half width / height in the area's measure
    tilt = math.atan2(c1[1], c1[0])
    cw, sw = math.cos(tilt), math.sin(tilt)
    wx, wy = c2[0] * cw + c2[1] * sw, c2[1] * cw - c2[0] * sw
    h = wy * area_aspect(st)  # height in Size's measure, before Stretch up
    if h <= 1e-9:
        return None
    scale = size_scale(st, k)
    r = st["reach"] / 200 * scale if keep == "size" else h / (st["stretch_up"] / 100)
    middle = (pu + pv) / 2 * 100
    return {"middle": [float(v) for v in middle], "reach": 200 * r / scale,
            "stretch": 100 * math.hypot(*c1) / r, "stretch_up": 100 * h / r,
            "tilt": math.degrees(tilt), "skew": wx / wy}


def fit_reach(got, most):
    """got (Size kept) with Size moved just enough that both Stretches fit LEAST..MOST_STRETCH, within
    LEAST_REACH..most, so the area stays put on screen; Stretches clamp only when no Size can hold them."""
    r, sx, sy = got["reach"], got["stretch"], got["stretch_up"]
    lo, hi = max(sx, sy) * r / MOST_STRETCH, min(sx, sy) * r / LEAST_STRETCH
    r2 = min(max(min(max(r, lo), hi) if lo <= hi else r, LEAST_REACH), most)
    clamp = lambda v: min(max(v * r / r2, LEAST_STRETCH), MOST_STRETCH)
    return dict(got, reach=r2, stretch=clamp(sx), stretch_up=clamp(sy))


def area_outline(area, n):
    """The Stir area's outline at distance 1 as closed (dx, dy) arrays: n + 1 points round a circle; corners only for a
    square or diamond."""
    if area == "square":
        return np.array([1.0, -1.0, -1.0, 1.0, 1.0]), np.array([1.0, 1.0, -1.0, -1.0, 1.0])
    if area == "diamond":
        return np.array([1.0, 0.0, -1.0, 0.0, 1.0]), np.array([0.0, 1.0, 0.0, -1.0, 0.0])
    a = np.linspace(0, 2 * np.pi, n + 1)
    return np.cos(a), np.sin(a)


def area_outlines(st, n):
    """area_outline per loop for one stir: a drawn area has one line per loop."""
    if st["area"] != DRAWN or not st["shape"]:
        return [area_outline(st["area"], n)]
    return [(lp[:, 0].copy(), lp[:, 1].copy()) for lp in drawn_loops(st["shape"], True)]


def area_q(X, Y, st):
    """Distance (X, Y) from the area's middle to its edge in the area's own measure: 0 at the middle, 1 on the outline
    and past it."""
    if st["area"] == DRAWN and st["shape"]:
        return drawn_q(X, Y, st["shape"])
    return area_dist(X, Y, st["area"])


def drawn_loops(shape, closed=False):
    """A drawn area's loops in its own measure: -1..1 across, up 1/aspect (aspect = width / height), middle 0; closed =
    each loop ends on its first point."""
    a = shape["aspect"]
    out = []
    for lp in shape["loops"]:
        p = np.asarray(lp, np.float64)
        p = np.column_stack((2 * p[:, 0] - 1, (2 * p[:, 1] - 1) / a))
        if closed and (p[0] != p[-1]).any():
            p = np.vstack((p, p[:1]))
        out.append(p)
    return out


_FIELDS = {}  # drawn outline (json) -> distance grid, worked out once per shape
_FIELD_IDS = {}  # id -> (shape, field): skips the json on each make


def drawn_field(shape):
    """Grid of area_q for a drawn area: (lo, step, q), q[j, i] at lo + (i, j) * step; 1 outside. Measured along the ray
    from the middle (the user picked this: a star's arms stir out to their tips)."""
    got = _FIELD_IDS.get(id(shape))
    if got is not None and got[0] is shape:
        return got[1]
    key = json.dumps([shape["loops"], shape["aspect"]])
    got = _FIELDS.get(key)
    if got is not None:
        _FIELD_IDS[id(shape)] = (shape, got)
        return got
    loops = drawn_loops(shape, True)
    a = np.concatenate([lp[:-1] for lp in loops])
    b = np.concatenate([lp[1:] for lp in loops])
    lo, hi = np.minimum(a.min(0), b.min(0)), np.maximum(a.max(0), b.max(0))
    pad = 0.02 * max(hi - lo) + 1e-6
    lo, hi = lo - pad, hi + pad
    step = max(hi - lo) / (FIELD_STEPS - 1)
    nx, ny = (int(math.ceil((hi[k] - lo[k]) / step)) + 1 for k in (0, 1))
    xs, ys = lo[0] + np.arange(nx) * step, lo[1] + np.arange(ny) * step
    gx, gy = np.meshgrid(xs, ys)
    px, py = gx.ravel(), gy.ravel()
    m = np.hypot(px, py)
    ux, uy = px / np.maximum(m, 1e-12), py / np.maximum(m, 1e-12)
    ux[m < 1e-12] = 1.0  # the middle itself: any direction
    s_in = np.zeros(len(px))  # last crossing before the spot on the ray; 0 = none
    s_out = np.full(len(px), np.inf)
    beyond = np.zeros(len(px), np.int64)  # crossings past the spot: odd = inside
    a, b = field_segments(loops)  # fewer pieces: speed on busy outlines
    e = b - a
    for k in range(0, len(a), 64):  # chunks of 64 pieces: keeps the grid-by-piece arrays small
        ax, ay, ex, ey = a[k:k + 64, 0], a[k:k + 64, 1], e[k:k + 64, 0], e[k:k + 64, 1]
        den = ux[:, None] * ey - uy[:, None] * ex
        ok = np.abs(den) > 1e-15
        den = np.where(ok, den, 1.0)
        s = (ax * ey - ay * ex) / den  # where along the ray the piece is crossed
        u = (ax * uy[:, None] - ay * ux[:, None]) / den  # where on the piece: 0..1
        hit = ok & (u >= 0) & (u < 1) & (s > 0)
        past = hit & (s > m[:, None])
        beyond += past.sum(1)
        s_out = np.minimum(s_out, np.where(past, s, np.inf).min(1))
        s_in = np.maximum(s_in, np.where(hit & ~past, s, 0.0).max(1))
    inside = beyond % 2 == 1
    # 0 at the middle or halfway across a piece away from it (a frame round a hole); 1 at the outline and at each piece
    # end.
    t = (m - s_in) / np.maximum(s_out - s_in, 1e-12)
    q = np.where(s_in > 0, np.abs(2 * t - 1), m / np.maximum(s_out, 1e-12))
    got = (lo, step, np.where(inside & np.isfinite(s_out), np.clip(q, 0.0, 1.0), 1.0).reshape(ny, nx))
    while len(_FIELDS) > 16:
        _FIELDS.pop(next(iter(_FIELDS)))
    _FIELDS[key] = got
    while len(_FIELD_IDS) > 256:
        _FIELD_IDS.pop(next(iter(_FIELD_IDS)))
    _FIELD_IDS[id(shape)] = (shape, got)
    return got


def field_segments(loops):
    """(starts, ends) of the outline's pieces, at most FIELD_PIECES in all (each loop keeps every k-th point)."""
    total = sum(len(lp) - 1 for lp in loops)
    k = max(1, -(-total // FIELD_PIECES))
    a, b = [], []
    for lp in loops:
        n = len(lp) - 1
        step = min(k, max(1, n // 8))
        p = lp[:-1:step]
        p = np.vstack((p, lp[-1:]))
        a.append(p[:-1])
        b.append(p[1:])
    return np.concatenate(a), np.concatenate(b)


def drawn_q(X, Y, shape):
    """area_q of a drawn area at X, Y (bilinear from drawn_field): 0 in the middle, 1 on the outline and outside."""
    lo, step, qs = drawn_field(shape)
    X, Y = np.asarray(X, np.float64), np.asarray(Y, np.float64)
    ny, nx = qs.shape
    fx, fy = (X - lo[0]) / step, (Y - lo[1]) / step
    inb = (fx >= 0) & (fx <= nx - 1) & (fy >= 0) & (fy <= ny - 1)
    i = np.clip(np.floor(fx), 0, nx - 2).astype(np.int64)
    j = np.clip(np.floor(fy), 0, ny - 2).astype(np.int64)
    tx, ty = np.clip(fx - i, 0.0, 1.0), np.clip(fy - j, 0.0, 1.0)
    q = (qs[j, i] * (1 - tx) * (1 - ty) + qs[j, i + 1] * tx * (1 - ty) + qs[j + 1, i] * (1 - tx) * ty +
         qs[j + 1, i + 1] * tx * ty)
    return np.where(inb, q, 1.0)


def drawn_gauge(X, Y, shape):
    """How big the drawn area must be to pass (X, Y): the distance from the middle over the outline's farthest crossing
    that way (the area line's drag)."""
    r = math.hypot(X, Y)
    if r < 1e-12:
        return 0.0
    dx, dy = X / r, Y / r
    best = 0.0
    for p in drawn_loops(shape, True):
        a, b = p[:-1], p[1:]
        ex, ey = b[:, 0] - a[:, 0], b[:, 1] - a[:, 1]
        den = dx * ey - dy * ex
        ok = np.abs(den) > 1e-12
        den = np.where(ok, den, 1.0)
        s = (a[:, 0] * ey - a[:, 1] * ex) / den
        u = (a[:, 0] * dy - a[:, 1] * dx) / den
        hit = ok & (s > 0) & (u >= -1e-9) & (u <= 1 + 1e-9)
        if hit.any():
            best = max(best, float(s[hit].max()))
    if best <= 0:  # no crossing that way: the farthest outline point
        best = max(float(np.hypot(p[:, 0], p[:, 1]).max()) for p in drawn_loops(shape))
    return r / best


def flipped(at, mid, key, side, up, smooth=0.0):
    """Mirror spots (mid, key) across the notes: sideways per key row (first start <-> last end), then upside down per
    time (lowest <-> highest key). smooth: Smooth corners, %."""
    if side:
        mid = Rows(at, smooth).mirrored(mid, key)
    if up:
        key = Cols(at, smooth).mirrored(mid, key)
    return mid, key


def bounce(v, lo, hi):
    """v folded back into lo..hi like a mirror (no width: lo)."""
    v, lo, hi = (np.asarray(x, np.float64) for x in (v, lo, hi))
    w = np.maximum(hi - lo, 0.0)
    u = np.mod(v - lo, np.maximum(2 * w, 1e-12))
    return np.where(w > 0, lo + np.where(u > w, 2 * w - u, u), lo)


def bounced(at, mid, key, side, up, mid0, key0):
    """Bounce mirrored spots back onto the notes: mid off its key row's first / last middle, key off the time's lowest /
    highest key. Only for spots that were on the notes before the mirror (mid0, key0)."""
    if side:
        rows = Rows(at)
        g = rows.g  # first / last middle, not the ends
        r0 = rows.row(key0)
        was = (mid0 >= rows.a[r0] + g[r0] - 1e-9) & (mid0 <= rows.b[r0] - g[r0] + 1e-9)
        r = rows.row(key)
        mid = np.where(was, bounce(mid, rows.a[r] + g[r], rows.b[r] - g[r]), mid)
    if up:
        cols = Cols(at)
        s0 = cols.slice(mid0)
        was = (key0 >= cols.lo[s0] - 1e-9) & (key0 <= cols.hi[s0] + 1e-9)
        s = cols.slice(mid)
        key = np.where(was, bounce(key, cols.lo[s], cols.hi[s]), key)
    return mid, key


_CHORDS = OrderedDict()  # chord_ends results, kept per area + notes


def chord_ends(test, a, b, n):
    """First and last spot where test is True on each line a[j]..b[j] (bisected 30 times to the exact end); NaN where
    none. n: spots tried per line."""
    m = len(a)
    u = np.linspace(0.0, 1.0, n)
    P = np.asarray(a, np.float64)[:, None] + (np.asarray(b, np.float64) - a)[:, None] * u[None, :]
    ins = test(P.ravel(), np.repeat(np.arange(m), n)).reshape(m, n)
    has = ins.any(axis=1)
    lines = np.arange(m)
    out = []
    for idx, step in ((np.argmax(ins, axis=1), -1), (n - 1 - np.argmax(ins[:, ::-1], axis=1), 1)):
        pin = P[lines, idx]
        pout = P[lines, np.clip(idx + step, 0, n - 1)]
        for _ in range(30):
            mm = (pin + pout) / 2
            got = test(mm, lines)
            pin, pout = np.where(got, mm, pin), np.where(got, pout, mm)
        out.append(np.where(has, pin, np.nan))
    return out


def area_mirrored(at, mid, key, rc, box, own, side, up, smooth=0.0, outside=False):
    """Mirror spots (mid, key) across the Stir area's overlap with the notes, as the piano roll shows them: sideways
    along the key row, then upside down along the keys at the spot's time; spots the area doesn't reach stay. smooth:
    Smooth corners, % (height; width upside down). outside: mirror the notes beside the area across themselves
    instead."""
    st = full_stir(rc.get("stir"))
    kxy = area_scales(st, lambda u, v: from_unit(u / 100, v / 100, rc, box, own), rc.get("ppq"))[0]

    def inside(t, k):
        x, y = unit_xy(np.asarray(t, np.float64), np.asarray(k, np.float64), rc, box, own)
        return area_spot_q(np.asarray(x, np.float64), np.asarray(y, np.float64), st, kxy) < 1

    sig = (st["reach"], st["area"], id(st["shape"]), st["stretch"], st["stretch_up"], st["tilt"], st["skew"],
           tuple(st["spot"] or st["centre"]), st["round"], st["seen"], st["size_of"], json.dumps(st.get("size_mix")),
           tuple(float(v) for v in box), tuple(float(v) for v in own), json.dumps(rc.get("frame")),
           json.dumps(rc.get("whole")), rc.get("ppq"))
    mid, key = np.array(mid, np.float64), np.array(key, np.float64)
    if side:
        rows = Rows(at)
        ks = rows.keys.astype(np.float64)
        lo, hi = _chords(("rows", sig, rows.keys.tobytes(), rows.a.tobytes(), rows.b.tobytes()),
                         lambda: chord_ends(lambda p, j: inside(p, ks[j]), rows.a, rows.b, 256))
        los, his = lo, hi
        if smooth > 0 and len(ks) > 2:
            reach = smooth / 100 * float(ks[-1] - ks[0]) / 2
            los, his = smooth_ends(ks, lo, reach), smooth_ends(ks, hi, reach)
        r = rows.row(key)
        ok = np.isfinite(lo[r])
        if outside:
            whole = Rows(at, smooth)
            mid = pieces_mirrored(mid, (rows.a[r], rows.b[r], lo[r], hi[r]),
                                  (whole.a[r], whole.b[r], los[r], his[r]), ok)
        else:
            mid = np.where(ok, soft_mirror(mid, lo[r], hi[r], los[r], his[r]), mid)
    if up:
        cols = Cols(at)
        tc = cols.t0 + (np.arange(cols.n) + 0.5) * cols.w
        lo, hi = _chords(("cols", sig, cols.t0, cols.w, cols.lo.tobytes(), cols.hi.tobytes()),
                         lambda: chord_ends(lambda p, j: inside(tc[j], p), cols.lo, cols.hi, 64))
        los, his = lo, hi
        if smooth > 0:
            reach = smooth / 100 * cols.n / 2
            los, his = smooth_ends(np.arange(cols.n), lo, reach), smooth_ends(np.arange(cols.n), hi, reach)
        s = cols.slice(mid)
        ok = np.isfinite(lo[s])
        if outside:
            whole = Cols(at, smooth)
            key = pieces_mirrored(key, (cols.lo[s], cols.hi[s], lo[s], hi[s]),
                                  (whole.lo[s], whole.hi[s], los[s], his[s]), ok)
        else:
            key = np.where(ok, soft_mirror(key, lo[s], hi[s], los[s], his[s]), key)
    return mid, key


def soft_mirror(v, lo, hi, los, his):
    """v mirrored across lo..hi, with the ends moved to los..his (Smooth corners); a squeeze over the line's last
    quarter keeps it from folding back past the real end. Plain folding (bounce) here makes a crease."""
    v, lo, hi = (np.nan_to_num(np.asarray(x, np.float64)) for x in (v, lo, hi))
    w = np.maximum(hi - lo, 0.0)
    d = np.clip(np.nan_to_num(np.asarray(los, np.float64) + his) - (lo + hi), -w / 4, w / 4)
    x = lo + hi - v + d
    e = np.abs(d)
    L = np.maximum(w / 4, 2 * e)
    sign = np.where(d > 0, 1.0, -1.0)
    start = np.where(d > 0, hi, lo) + sign * (e - L)  # where the squeeze starts
    s = (x - start) * sign
    u = np.clip(s, 0.0, L)
    squeezed = start + sign * (u - e * (u / np.maximum(L, 1e-12)) ** 2)
    return np.where((e > 0) & (s > 0), np.where(s <= L, squeezed, x - d), x)


def pieces_mirrored(v, real, soft, ok):
    """Mirror spots v across the line's piece beside the area: real / soft = (a, b, lo, hi) without / with Smooth
    corners; ok False where the area doesn't reach (the whole line a..b then). No-width piece: spot stays."""
    a, b, lo, hi = (np.nan_to_num(np.asarray(x, np.float64)) for x in real)
    sa, sb, slo, shi = (np.nan_to_num(np.asarray(x, np.float64)) for x in soft)
    before = v < (lo + hi) / 2
    p0, q0 = np.where(ok, np.where(before, a, hi), a), np.where(ok, np.where(before, sa, shi), sa)
    p1, q1 = np.where(ok, np.where(before, lo, b), b), np.where(ok, np.where(before, slo, sb), sb)
    return np.where(p1 > p0, soft_mirror(v, p0, p1, q0, q1), v)


def _chords(k, make):
    got = _CHORDS.get(k)
    if got is None:
        got = _CHORDS[k] = make()
        while len(_CHORDS) > 32:
            _CHORDS.popitem(last=False)
    else:
        _CHORDS.move_to_end(k)
    return got


def row_twins(at, colours, among=None):
    """Each note's twin for the sideways colour flip by Note order: per key row, by start then colour, 1st <-> last, 2nd
    <-> 2nd-last and so on; a one-note row keeps its own. among: mask, only those notes count. Exact copies count as
    one."""
    n = len(at)
    twin = np.arange(n)
    idx = twin.copy() if among is None else np.flatnonzero(among)
    if not len(idx):
        return twin
    k = np.asarray(at[idx, 2], np.int64)
    s, e = np.asarray(at[idx, 0], np.int64), np.asarray(at[idx, 1], np.int64)
    c = np.asarray(colours)[idx]
    o = np.lexsort((e, c, s, k))
    ks, ss, es, cs = k[o], s[o], e[o], c[o]
    new_row = np.r_[True, ks[1:] != ks[:-1]]
    new_place = new_row | np.r_[True, (ss[1:] != ss[:-1]) | (es[1:] != es[:-1]) | (cs[1:] != cs[:-1])]
    place = np.cumsum(new_place) - 1  # each sorted note's place (copies share one)
    at_place = np.flatnonzero(new_place)  # each place's first note
    starts = np.flatnonzero(new_row[at_place])  # each row's first place
    sizes = np.diff(np.r_[starts, len(at_place)])
    first = np.repeat(starts, sizes)
    last = first + np.repeat(sizes, sizes) - 1
    got = idx[o]
    twin[got] = got[at_place[(first + last - np.arange(len(at_place)))[place]]]
    return twin


def smooth_ends(pos, vals, r):
    """vals (at sorted places pos) averaged TWICE over the places within r / sqrt 2 (one pass bent corners into a kinked
    arc), reach easing near the ends (a full reach at once made a crease on discs); straight lines stay exact. NaN left
    out, stays NaN."""
    vals = np.asarray(vals, np.float64)
    ok = np.isfinite(vals)
    if r <= 0 or ok.sum() < 3:
        return vals
    p, v = np.asarray(pos, np.float64)[ok], vals[ok]
    full = r / np.sqrt(2.0)
    x = np.minimum(p - p[0], p[-1] - p) / full
    reach = full * np.where(x <= 0.5, x, np.where(x >= 1.5, 1.0, x - (x - 0.5) ** 2 / 2))
    lo = np.searchsorted(p, p - reach - 1e-9, side="left")
    hi = np.searchsorted(p, p + reach + 1e-9, side="right")
    for _ in range(2):
        c = np.concatenate([[0.0], np.cumsum(v)])
        v = (c[hi] - c[lo]) / (hi - lo)
    out = vals.copy()
    out[ok] = v
    return out


_PLACES = {}  # places_count's last answer (a weak link to at)


def places_count(at):
    """How many different places (start, end, key) at's notes sit on: exact copies count once. Counting every note would
    shift Cols' slices when hidden copies are merged, so the upside-down flip moves."""
    a = np.asarray(at)
    n = len(a)
    mark = (n, float(a[:, :3].sum())) if n else (0, 0.0)  # an array changed in place since: worked out again
    got = _PLACES.get("got")
    if got is not None and got[0]() is at and got[2] == mark:
        return got[1]
    count = n
    if n > 1:
        k, s, e = a[:, 2], a[:, 0], a[:, 1]
        if a.dtype == np.int64 and np.abs(a[:, :2]).max() < 1 << 52:
            o = key_sort(np.asarray(k, np.int64), s + e)  # by key, then middle; compiled when present
        else:
            o = np.lexsort((s + e, k))
        ks, ss, es = k[o], s[o], e[o]
        tie = (ks[1:] == ks[:-1]) & (ss[1:] + es[1:] == ss[:-1] + es[:-1])
        if tie.any():
            same = tie & (ss[1:] == ss[:-1])
            if (tie == same).all():  # every tie is an exact copy of the one before
                count = n - int(same.sum())
            else:  # one middle, different starts: counted exactly
                grp = np.zeros(n, bool)
                grp[1:] |= tie
                grp[:-1] |= tie
                rows = np.column_stack([ks[grp], ss[grp], es[grp]])
                count = n - int(grp.sum()) + len(np.unique(rows, axis=0))
    try:
        _PLACES["got"] = (weakref.ref(at), count, mark)
    except TypeError:  # a plain list: nothing kept
        pass
    return count


class Cols:
    """Lowest and highest key around each time (notes sliced by their middle; an empty slice takes the nearest one with
    notes). smooth: Smooth corners, % of the width."""

    def __init__(self, at, smooth=0.0):
        mid = (np.asarray(at[:, 0], np.float64) + np.asarray(at[:, 1], np.float64)) / 2
        k = np.asarray(at[:, 2], np.float64)
        self.t0 = float(mid.min())
        self.n = int(max(1, min(1024, places_count(at) // 8)))  # about 8 notes a slice
        self.w = max(float(mid.max()) - self.t0, 1.0) / self.n
        b = self.slice(mid)
        lo, hi = np.full(self.n, np.inf), np.full(self.n, -np.inf)
        np.minimum.at(lo, b, k)
        np.maximum.at(hi, b, k)
        full = np.flatnonzero(np.isfinite(lo))
        i = np.clip(np.searchsorted(full, np.arange(self.n)), 0, len(full) - 1)
        j = np.maximum(i - 1, 0)
        near = full[np.where(np.abs(full[j] - np.arange(self.n)) <= np.abs(full[i] - np.arange(self.n)), j, i)]
        self.lo, self.hi = self.lo0, self.hi0 = lo[near], hi[near]
        if smooth > 0:
            at_ = np.arange(self.n, dtype=np.float64)
            r = smooth / 100 * self.n / 2
            self.lo, self.hi = smooth_ends(at_, self.lo, r), smooth_ends(at_, self.hi, r)
        self.sum = self.lo + self.hi

    def slice(self, mid):
        return np.clip(((np.asarray(mid, np.float64) - self.t0) / self.w).astype(np.int64), 0, self.n - 1)

    def mirrored(self, mid, key):
        s = self.slice(mid)
        return soft_mirror(key, self.lo0[s], self.hi0[s], self.lo[s], self.hi[s])


class Rows:
    """Each key row's span (first start, last end) of at; a key without notes takes the nearest row (lower on a tie).
    smooth: Smooth corners, % of the height; never for Wrap around."""

    def __init__(self, at, smooth=0.0):
        from notes.engine import unique_inverse
        k = np.asarray(at[:, 2], np.int64)
        fast = getattr(loops(), "row_bounds", None)
        got = None if fast is None else fast(k, at[:, 0], at[:, 1], np.asarray(at[:, 1] - at[:, 0], np.float64) / 2)
        if got is not None:  # compiled, same numbers
            self.keys, self.a, self.b, self.g = got
        else:
            self.keys, inv = unique_inverse(k)  # np.unique's, counted: fast for millions of notes
            self.a = np.full(len(self.keys), np.inf)
            self.b = np.full(len(self.keys), -np.inf)
            np.minimum.at(self.a, inv, np.asarray(at[:, 0], np.float64))
            np.maximum.at(self.b, inv, np.asarray(at[:, 1], np.float64))
            self.g = np.full(len(self.keys), np.inf)  # half the shortest note: first / last middle
            np.minimum.at(self.g, inv, np.asarray(at[:, 1] - at[:, 0], np.float64) / 2)
        self.a0, self.b0 = self.a, self.b
        self.at = at  # kept until bw is first asked for
        if smooth > 0 and len(self.keys) > 2:
            r = smooth / 100 * float(self.keys[-1] - self.keys[0]) / 2
            self.a, self.b = smooth_ends(self.keys, self.a, r), smooth_ends(self.keys, self.b, r)

    def row(self, key):
        q = np.rint(np.asarray(key, np.float64))
        i = np.clip(np.searchsorted(self.keys, q), 0, len(self.keys) - 1)
        j = np.maximum(i - 1, 0)
        return np.where(np.abs(self.keys[j] - q) <= np.abs(self.keys[i] - q), j, i)

    @property
    def bw(self):
        """Each key row's REPEAT end for Wrap around (user 2026-11-10: colours shifted at the seam): last note's start +
        the row's median start step, so colours come round whole. One start: last end; never before it."""
        got = getattr(self, "_bw", None)
        if got is None:
            got, self._bounce = repeat_ends(self.at, self.keys, self.a0, self.b0)
            self._bw = got
            self.at = None
        return got

    def bounce_lines(self, twice=False):
        """(lo, hi) per key row that Bounce back turns at: first / last note's middle (1 2 3 2 1); twice: half a step
        further out (1 2 3 3 2 1)."""
        self.bw
        return self._bounce[2:] if twice else self._bounce[:2]

    def key_wrapped(self, key, h=None):
        """Keys past the lowest / highest key row wrap round every h keys (default: the rows' span + 1); h: Repeat the
        colours' key height."""
        base = float(self.keys[0]) - 0.5
        if h is None:
            h = float(self.keys[-1] - self.keys[0]) + 1.0
        key = np.asarray(key, np.float64)
        fast = getattr(loops(), "key_wrap", None) if key.ndim == 1 else None
        got = None if fast is None else fast(key, base, h)
        if got is not None:  # compiled, same numbers
            return got
        return np.where((key < base) | (key >= base + h), base + np.mod(key - base, h), key)

    def key_bounced(self, key, twice=False, lines=None):
        """Keys past the lowest / highest key row bounce back off it (twice: off its outer edge, half a gap out). lines:
        (lowest, highest) to use instead. One row: keys past it = it."""
        k0, k1 = key_lines(self.keys, twice) if lines is None else lines
        base, h = float(k0), float(k1) - float(k0)
        key = np.asarray(key, np.float64)
        out = (key < base) | (key > base + h)
        if h <= 0:
            return np.where(out, base, key)
        u = np.mod(key - base, 2 * h)
        return np.where(out, base + np.where(u > h, 2 * h - u, u), key)

    def repeat_of(self, at, colours):
        """Repeat the colours (user 2026-11-10: a colour cycle shifted at the seam): (window start, window end, key
        height) for wrapped, each a whole number of repeats. Kept for these notes + colours."""
        got = getattr(self, "_rep", None)
        c = np.asarray(colours)
        if got is not None and (got[0] is colours or (len(got[1]) == len(c) and np.array_equal(got[1], c))):
            return got[2]
        bw = self.bw
        rep = row_repeats(at, self.keys, self.a, bw, c) + (key_repeat(at, self.keys, self.a0, self.b0, c),)
        self._rep = (colours, c, rep)
        return rep

    def bounce_of(self, at, colours, twice=False):
        """Bounce back's lines (row starts, row ends, lowest key, highest key) on these colours; None = the plain lines.
        Kept for these notes + colours."""
        if colours is None or not len(self.keys):
            return self.bounce_lines(twice) + key_lines(self.keys, twice)
        kept = getattr(self, "_bnc", None)
        if kept is None:
            kept = self._bnc = {}
        got = kept.get(twice)
        c = np.asarray(colours)
        if got is not None and (got[0] is colours or (len(got[1]) == len(c) and np.array_equal(got[1], c))):
            return got[2]
        lines = self.bounce_lines(False) + self.bounce_lines(True)
        out = row_bounces(at, self.keys, c, lines, twice) + key_bounces(at, self.keys, self.a0, self.b0, c, twice)
        kept[twice] = (colours, c, out)
        return out

    def wrapped(self, mid, key, rep=None, edge=None):
        """(middle, key) of spots past the notes brought back in: Wrap around, or Bounce back (edge 'bounce' /
        'bounce2'). rep: repeat_of's window instead; None = the plain ones."""
        bounce = edge in BOUNCES
        if bounce:  # rep: bounce_of's lines; None = plain
            if rep is None:
                rep = self.bounce_of(None, None, edge == "bounce2")
            key = self.key_bounced(key, edge == "bounce2", rep[2:])
            aw, bw = rep[:2]
        else:
            key = self.key_wrapped(key, None if rep is None else rep[2])
            aw, bw = (self.a, self.bw) if rep is None else rep[:2]
        fast = loops()
        if fast and len(mid):  # compiled: fastloops.stir_wrap / stir_bounce, same numbers
            to = np.ascontiguousarray
            out = np.empty(len(mid), np.float64)
            (fast.stir_bounce if bounce else fast.stir_wrap)(
                to(self.keys, np.int64), to(aw, np.float64), to(bw, np.float64), to(mid, np.float64),
                to(key, np.float64), out)
            return out, key
        r = self.row(key)
        a, b = aw[r], bw[r]
        w = np.maximum(b - a, 1.0)
        if bounce:
            u = np.mod(mid - a, 2 * w)
            return np.where((mid < a) | (mid > b), a + np.where(u > w, 2 * w - u, u), mid), key
        return np.where((mid < a) | (mid > b), a + np.mod(mid - a, w), mid), key

    def mirrored(self, mid, key):
        r = self.row(key)
        g = self.g[r]  # ends squeezed to the first / last note's middle
        return soft_mirror(mid, self.a0[r] + g, self.b0[r] - g, self.a[r] + g, self.b[r] - g)

    def stretched(self, mid, key, t0, t1):
        r = self.row(key)
        a, b = self.a[r], self.b[r]
        return t0 + (mid - a) / np.maximum(b - a, 1.0) * (t1 - t0)

    def unstretched(self, mid, key, t0, t1):
        r = self.row(key)
        a, b = self.a[r], self.b[r]
        return a + (mid - t0) / max(t1 - t0, 1.0) * (b - a)


def repeat_ends(at, keys, starts, ends):
    """Notes (at, keys, starts, ends) -> (each row's repeat end, (lo, hi, lo2, hi2) Bounce back lines)."""
    from files.speed import key_sort
    k = np.asarray(at[:, 2], np.int64)
    s = np.asarray(at[:, 0])
    whole = s.dtype == np.int64
    fast = getattr(loops(), "repeat_rows", None)
    if fast is not None and len(k) and (not whole or -(1 << 53) < int(s.min()) and int(s.max()) < 1 << 53):
        # compiled path: same numbers; whole starts are exact below 2^53
        got = fast(k, s, at[:, 1], keys, starts, ends)
        if got is not None:
            return got[0], (got[1], got[2], got[3], got[4])
    o = key_sort(k, s) if whole else np.lexsort((np.asarray(s, np.float64), k))
    ks, ss = k[o], s[o]
    row = np.searchsorted(keys, ks)
    last = np.full(len(keys), -np.inf)
    np.maximum.at(last, row, np.asarray(ss, np.float64))
    same = ks[1:] == ks[:-1]
    step = (ss[1:] - ss[:-1])[same]
    srow = row[1:][same]
    keep = step > 0
    step, srow = step[keep], srow[keep]
    out = np.asarray(ends, np.float64).copy()
    lo, hi = np.asarray(starts, np.float64).copy(), out.copy()
    lo2, hi2 = lo.copy(), hi.copy()
    if len(step):
        o2 = key_sort(srow.astype(np.int64), step) if whole else np.lexsort((np.asarray(step, np.float64), srow))
        step, srow = np.asarray(step[o2], np.float64), srow[o2]
        count = np.bincount(srow, minlength=len(keys))
        first = np.concatenate([[0], np.cumsum(count)[:-1]])
        has = count > 0
        med = step[(first + (count - 1) // 2)[has]]
        out[has] = np.maximum(out[has], last[has] + med)
        mids = (np.asarray(ss, np.float64) + np.asarray(at[o, 1], np.float64)) / 2
        cut = np.flatnonzero(np.r_[True, ks[1:] != ks[:-1]])
        m0, m1 = np.minimum.reduceat(mids, cut), np.maximum.reduceat(mids, cut)
        lo[has], hi[has] = m0[has], m1[has]
        lo2[has], hi2[has] = m0[has] - med / 2, m1[has] + med / 2
    return out, (lo, hi, lo2, hi2)


REPEAT_TRIES = 64  # lengths tried per row
REPEAT_LOOK = 256  # notes each length is checked on first
KEY_LOOKS = 512  # spots along the time sampled per key row


def row_repeats(at, keys, a, bw, colours):
    """Notes, row keys, a, bw, colours -> (window start, window end) per key row for Repeat the colours; rows without a
    repeat keep (a, bw)."""
    from files.speed import key_sort
    lo = np.asarray(a, np.float64).copy()
    out = np.asarray(bw, np.float64).copy()
    if not len(at):
        return lo, out
    k = np.asarray(at[:, 2], np.int64)
    s = np.asarray(at[:, 0])
    whole = s.dtype == np.int64
    o = key_sort(k, s) if whole else np.lexsort((np.asarray(s, np.float64), k))
    ks, ss, cs = k[o], s[o], np.asarray(colours)[o]
    es = np.asarray(at[:, 1])[o]
    first = np.flatnonzero(np.concatenate([[True], ks[1:] != ks[:-1]]))
    last = np.append(first[1:], len(ks))
    row = np.searchsorted(keys, ks[first])
    for r, i0, i1 in zip(row.tolist(), first.tolist(), last.tolist()):
        c, t = cs[i0:i1], ss[i0:i1]
        p = row_period(c, t, whole)
        if p:
            P = float(t[p] - t[0])
            # halfway between the first note's middle and note p - 1, one repeat back
            m0, mp = (float(t[0]) + float(es[i0])) / 2, (float(t[p - 1]) + float(es[i0 + p - 1])) / 2 - P
            lo[r] = (m0 + mp) / 2
            out[r] = lo[r] + P * (len(c) // p)
    return lo, out


def row_period(c, t, whole):
    """Colours c (sorted by start t) -> shortest exact repeat p (in notes); 0 = none."""
    n = len(c)
    if n < 4 or not (t[1:] > t[:-1]).all():  # two starting together: no single order to repeat by
        return 0
    runs = np.flatnonzero(c[1:] != c[:-1]) + 1
    if len(runs) < 2:  # one colour or one change: same as plain Wrap around
        return 0
    r1 = int(runs[0])  # first whole run's start (the first run may be cut short)
    tries = runs[1:][c[runs[1:]] == c[r1]] - r1
    for q in tries[tries <= n // 2][:REPEAT_TRIES].tolist():
        m = min(REPEAT_LOOK, n - q)
        P = t[q] - t[0]
        tol = 0 if whole else 1e-6 * max(1.0, abs(float(P)))  # whole ticks: exact
        if not (np.array_equal(c[:m], c[q:q + m]) and (np.abs(t[q:q + m] - t[:m] - P) <= tol).all()):
            continue
        if np.array_equal(c[:n - q], c[q:]) and (np.abs(t[q:] - t[:n - q] - P) <= tol).all():
            return q
    return 0


def _run_at(bounds, i, n):
    """(first, last) note of the colour run holding note i (bounds: run starts, first left out)."""
    j = int(np.searchsorted(bounds, i, "right"))
    return (int(bounds[j - 1]) if j else 0), (int(bounds[j]) - 1 if j < len(bounds) else n - 1)


def _whole_run(edges):
    """Length of the end run as if whole (edges from the end inward; a shorter run next to two alike ones counts as
    theirs)."""
    e = np.asarray(edges, np.int64)
    if len(e) >= 4:
        l0, l1, l2 = abs(int(e[1] - e[0])), abs(int(e[2] - e[1])), abs(int(e[3] - e[2]))
        if l1 == l2 and l0 < l1:
            return l1
    return abs(int(e[1] - e[0]))


def row_bounces(at, keys, colours, lines, twice):
    """Per key row (lo, hi) for Bounce back on colours; user 2026-11-10: the end colour's run shows once, at its own
    width (twice: turns at the run's outer end)."""
    from files.speed import key_sort
    lo, hi = (np.asarray(v, np.float64).copy() for v in (lines[2:] if twice else lines[:2]))
    if not len(at):
        return lo, hi
    k = np.asarray(at[:, 2], np.int64)
    s = np.asarray(at[:, 0])
    whole = s.dtype == np.int64
    o = key_sort(k, s) if whole else np.lexsort((np.asarray(s, np.float64), k))
    ks, ss, cs = k[o], s[o], np.asarray(colours)[o]
    ms = (np.asarray(ss, np.float64) + np.asarray(at[:, 1], np.float64)[o]) / 2
    first = np.flatnonzero(np.concatenate([[True], ks[1:] != ks[:-1]]))
    last = np.append(first[1:], len(ks))
    row = np.searchsorted(keys, ks[first])
    for r, i0, i1 in zip(row.tolist(), first.tolist(), last.tolist()):
        n = i1 - i0
        c, t, m = cs[i0:i1], ss[i0:i1], ms[i0:i1]
        if n < 2 or not (t[1:] > t[:-1]).all():
            continue
        bounds = np.flatnonzero(c[1:] != c[:-1]) + 1
        if not len(bounds):  # one colour: any line does
            continue
        p = row_period(c, t, whole)
        if p:
            P = float(t[p] - t[0])

            def mid(i):  # note i's middle, repeated both ways
                q = i // p
                return float(m[i - q * p]) + P * q
            a0, a1 = _run_at(bounds, p, n)  # first colour's run, in the second repeat, as whole
            a0, a1 = a0 - p, a1 - p
            b0, b1 = _run_at(bounds, n - 1 - p, n)  # last colour's run, one repeat back, as whole
            b0, b1 = b0 + p, b1 + p
            if twice:
                L, H = (mid(a0 - 1) + mid(a0)) / 2, (mid(b1) + mid(b1 + 1)) / 2
            else:
                L, H = (mid(a0) + mid(a1)) / 2, (mid(b0) + mid(b1)) / 2
        else:  # no repeat: end runs as the row has them; a run cut short next to two whole runs of its length counts as
            # whole
            d = np.sort(np.diff(np.asarray(t, np.float64)))
            st = float(d[(len(d) - 1) // 2])
            a0, a1, b0, b1 = 0, int(bounds[0]) - 1, int(bounds[-1]), n - 1
            a0, b1 = a1 + 1 - _whole_run(np.r_[0, bounds, n]), b0 - 1 + _whole_run(np.r_[n, bounds[::-1], 0])

            def mid(i):  # middle; past the row's ends: continues at the usual step
                return float(m[0]) + i * st if i < 0 else float(m[n - 1]) + (i - n + 1) * st if i >= n else float(m[i])
            if twice:
                L, H = mid(a0) - st / 2, mid(b1) + st / 2
            else:
                L, H = (mid(a0) + mid(a1)) / 2, (mid(b0) + mid(b1)) / 2
        if H > L:
            lo[r], hi[r] = L, H
    return lo, hi


def key_lines(keys, twice):
    """(lowest, highest) key line Bounce back bounces off; edge twice adds half a key gap past each (user
    2026-11-10)."""
    k0, k1 = float(keys[0]), float(keys[-1])
    if not twice:
        return k0, k1
    d = np.diff(np.asarray(keys, np.float64))
    g = float(np.sort(d)[(len(d) - 1) // 2]) if len(d) else 1.0  # median gap (lower of two on even counts)
    return k0 - g / 2, k1 + g / 2


def key_bounces(at, keys, a0, b0, colours, twice):
    """Like key_lines on the colours: (lo, hi) key bounce lines from the lowest / highest key run; a repeating pattern
    takes its end runs as whole."""
    k0, k1 = key_lines(keys, twice)
    if len(keys) < 2:
        return k0, k1
    got, inside = _key_looks(at, keys, a0, b0, colours)
    nk = len(keys)
    least = max(1, KEY_LOOKS // 16)

    def same(i, j):  # too little in common counts as alike; only a real colour change ends a run
        both = inside[i] & inside[j]
        return both.sum() < least or bool((got[i][both] == got[j][both]).all())
    v = _key_period(_key_grid(keys, got, inside))
    kl = np.asarray(keys)
    gap = (k1 - float(keys[-1])) * 2  # edge twice's gap; 0 for Bounce back

    def run(i):  # (first, last) key row of the rows alike around row i; neighbours compared, not row i (far-apart rows
        # share too little time)
        a = i
        while a > 0 and same(a - 1, a):
            a -= 1
        b = i
        while b < nk - 1 and same(b + 1, b):
            b += 1
        return a, b
    lo, hi = k0, k1
    if v:
        ib, it = np.searchsorted(kl, kl[0] + v), np.searchsorted(kl, kl[-1] - v)
        if ib < nk and kl[ib] == kl[0] + v and kl[it] == kl[-1] - v:
            a, b = run(int(ib))
            if not (a == 0 and b == nk - 1):
                lo = float(kl[a]) - v - gap / 2 if twice else (float(kl[a]) + float(kl[b])) / 2 - v
            a, b = run(int(it))
            if not (a == 0 and b == nk - 1):
                hi = float(kl[b]) + v + gap / 2 if twice else (float(kl[a]) + float(kl[b])) / 2 + v
            return (lo, hi) if hi > lo else (k0, k1)
    # no repeat: end runs as they are; a cut-short one counts as whole, as above
    g = (float(np.sort(np.diff(kl.astype(np.float64)))[(nk - 2) // 2]))
    edges = [0]
    while edges[-1] < nk and len(edges) < 4:
        edges.append(run(edges[-1])[1] + 1)
    a, b = 0, edges[1] - 1
    if b == nk - 1:  # all one run: any line does
        return k0, k1
    first = float(kl[b]) - (_whole_run(edges) - 1) * g
    lo = first - g / 2 if twice else (first + float(kl[b])) / 2
    edges = [nk - 1]
    while edges[-1] >= 0 and len(edges) < 4:
        edges.append(run(edges[-1])[0] - 1)
    a = edges[1] + 1
    top = float(kl[a]) + (_whole_run(edges) - 1) * g
    hi = top + g / 2 if twice else (float(kl[a]) + top) / 2
    return (lo, hi) if hi > lo else (k0, k1)


def key_repeat(at, keys, a0, b0, colours):
    """Key height for Repeat the colours: the smallest up / down step v the colours repeat by, times the whole repeats
    in the key rows; None = none (plain Wrap around's height)."""
    if len(keys) < 2:
        return None
    v = _key_period(_key_grid(keys, *_key_looks(at, keys, a0, b0, colours)))
    h = int(keys[-1]) - int(keys[0]) + 1
    return float(v * (h // v)) if v else None


def _key_looks(at, keys, a0, b0, colours):
    """(colours, inside) per key row at the shared time spots, and which of them lie in its notes."""
    t = np.linspace(float(np.min(a0)), float(np.max(b0)), KEY_LOOKS)
    kk = np.repeat(np.asarray(keys, np.float64), KEY_LOOKS)
    tt = np.tile(t, len(keys))
    got = np.asarray(colours)[nearest(at, tt, kk, own=False)].reshape(len(keys), KEY_LOOKS)
    inside = (t[None, :] >= np.asarray(a0)[:, None]) & (t[None, :] <= np.asarray(b0)[:, None])
    return got, inside


def _key_grid(keys, got, inside):
    """Looks on every key, lowest .. highest (-1 = no note there)."""
    lo = int(keys[0])
    grid = np.full((int(keys[-1]) - lo + 1, KEY_LOOKS), -1, np.int64)
    grid[np.asarray(keys) - lo] = np.where(inside, got, -1)
    return grid


def _key_period(grid):
    """Smallest v (keys) the grid repeats by, over two repeats; 0 = none."""
    h = len(grid)
    for v in range(1, h // 2 + 1):
        x, y = grid[:-v], grid[v:]
        both = (x >= 0) & (y >= 0)
        if both.sum() < KEY_LOOKS // 4:  # too few shared spots to judge
            continue
        if (x[both] == y[both]).all():
            return v
    return 0


_ROWS = {}  # smooth -> (at, Rows) for the last big at


def rows_of(at, smooth=0.0):
    """Rows(at, smooth), cached for the last big unchanged at (Stir knob turns)."""
    got = _ROWS.get(smooth)
    if got is not None and got[0] is at:
        return got[1]
    rows = Rows(at, smooth)
    if len(at) >= BEFORE_STIR_LEAST and not at.flags.writeable and keeping():
        if any(g[0] is not at for g in _ROWS.values()):
            _ROWS.clear()
        _ROWS[smooth] = (at, rows)
    return rows


_SORTED = {}  # (at, sorted notes) of the last big read-only at


def _sorted_notes(at):
    """Notes sorted by key, then middle, as one line (each key row its own stretch); cached for the last big unchanged
    at (user 2026-11-07)."""
    got = _SORTED.get("got")
    if got is not None and got[0] is at:
        return got[1]
    n = len(at)
    nk = np.asarray(at[:, 2], np.int64)
    nm = (np.asarray(at[:, 0], np.float64) + np.asarray(at[:, 1], np.float64)) / 2
    a = np.asarray(at)
    if a.dtype == np.int64 and n and np.abs(a[:, :2]).max() < 1 << 52:
        # whole ticks: start + end gives the middle order too
        o = key_sort(nk, a[:, 0] + a[:, 1])
    else:
        o = np.lexsort((nm, nk))
    ks, ms = nk[o], nm[o]
    new = np.ones(n, bool)
    new[1:] = ks[1:] != ks[:-1]
    first = np.flatnonzero(new)
    keys = ks[first]
    last = np.append(first[1:], n)
    base, top = float(ms.min()), float(ms.max())
    gap = 2 * (top - base) + 2
    line = ms - base + np.repeat(np.arange(len(keys)) * gap, last - first)
    out = (nk, nm, o, ks, ms, keys, first, last, line, base, top, gap)
    if n >= BEFORE_STIR_LEAST and not at.flags.writeable and keeping():
        _SORTED["got"] = (at, out)
    return out


def nearest(at, mid, key, own=True, kept=None):
    """For spots (mid, key): index of the nearest note, on the nearest key with notes. own: a note's own spot finds
    itself; kept: _sorted_notes() already made."""
    n = len(at)
    nk, nm, o, ks, ms, keys, first, last, line, base, top, gap = kept or _sorted_notes(at)
    fast = loops()
    if fast and len(mid):  # compiled search (fastloops.stir_nearest); same notes
        to = np.ascontiguousarray
        out = np.empty(len(mid), np.int64)
        fast.stir_nearest(to(keys, np.int64), to(first, np.int64), to(last, np.int64), to(line, np.float64),
                          to(ms, np.float64), to(nk, np.int64), to(nm, np.float64), to(o, np.int64), float(base),
                          float(top), float(gap), to(mid, np.float64), to(key, np.float64), bool(own), out)
        return out
    q = np.rint(np.asarray(key, np.float64))
    i = np.clip(np.searchsorted(keys, q), 0, len(keys) - 1)
    j = np.maximum(i - 1, 0)
    row = np.where(np.abs(keys[j] - q) <= np.abs(keys[i] - q), j, i)  # nearer key with notes; lower key on a tie
    lo, hi = first[row], last[row]
    mid = np.asarray(mid, np.float64)
    # spots past the ends search from the end; distances use the real spot
    p = np.clip(np.searchsorted(line, np.clip(mid, base, top) - base + row * gap), lo, hi - 1)
    p0 = np.maximum(p - 1, lo)
    p = np.where(np.abs(ms[p0] - mid) <= np.abs(ms[p] - mid), p0, p)
    got = o[p]
    if not own:
        return got
    mine = (nk == keys[row]) & (np.abs(nm - mid) <= np.abs(ms[p] - mid) + 1e-9)
    return np.where(mine, np.arange(n), got)


def whole_shares(rc):
    """((start, end) across, (bottom, top) up) of the whole's box, in shares of the piece's own box (0, 1 = its own)."""
    w = rc.get("whole")
    if not w:
        return (0.0, 1.0), (0.0, 1.0)
    wd, ht = max(w[4], 1), max(w[5], 1)
    return (w[0] / wd, 1 + w[1] / wd), (w[2] / ht, 1 + w[3] / ht)


def colour_box(notes, rc, own=None):
    """(box, own) the colours are worked out in, for notes as shown; own = their box without the piano roll's edges."""
    S = box_of(notes)
    F = list(own or S)
    a, b, _, d = rc.get("frame") or SAME
    if not b:
        if a < 0:
            F[0], F[1] = S[0] + S[1] - F[1], S[0] + S[1] - F[0]
        if d < 0:
            F[2], F[3] = S[2] + S[3] - F[3], S[2] + S[3] - F[2]
    w = rc.get("whole")
    B = (F[0] + w[0], F[1] + w[1], F[2] + w[2], F[3] + w[3]) if w and not b else tuple(F)
    return B, tuple(F)


def areas(notes, rc, u, n, box=None, own=None):
    """Notes, u (random per note) -> each note's place 0..1 across the Split: Clumps areas, in the shape's box."""
    s, e, k = (np.asarray(notes[:, c], np.float64) for c in (0, 1, 2))
    f = rc.get("frame")
    turned = bool(f and f[1])
    t0, t1, k0, k1 = (own if turned else box) or box_of(notes)  # own box when turned, else box
    x = ((s + e) / 2 - t0) / max(t1 - t0, 1.0)
    y = (k - k0) / (k1 - k0) if k1 > k0 else np.full(len(k), 0.5)
    if turned:  # turned: map back to the shape's box, then into the whole's box
        x, y = 0.5 + f[1] * (y - 0.5), 0.5 + f[2] * (x - 0.5)
        (a0, a1), (b0, b1) = whole_shares(rc)
        x, y = (x - a0) / max(a1 - a0, 1e-12), (y - b0) / max(b1 - b0, 1e-12) if b1 > b0 else y
    cx, cy = (v / 100 for v in rc.get("centre", (50, 50)))
    px, py = rc.get("push", (0, 0))
    gx, gy = 2 ** (px / 2), 2 ** (py / 2)  # push: exponent per axis, bunches the areas toward one side
    x, cx = np.clip(x, 0, 1) ** gx, cx ** gx
    y, cy = np.clip(y, 0, 1) ** gy, cy ** gy
    turn = rc.get("angle", 0.0) / 360
    pattern = rc.get("pattern", "bands")
    dx, dy = x - cx, y - cy
    if pattern == "bands":
        a = turn * 2 * np.pi
        ca, sa = round(np.cos(a), 12), round(np.sin(a), 12)  # exact at 90 degrees: a row on a cut stays one colour
        q = dx * ca + dy * sa
        ends = [(X - cx) * ca + (Y - cy) * sa for X in (0, 1) for Y in (0, 1)]
        place = (q - min(ends)) / max(max(ends) - min(ends), 1e-12)
    else:
        place = np.arctan2(dy, dx) / (2 * np.pi) - turn
        if pattern == "swirl":
            far = max(np.hypot(X - cx, Y - cy) for X in (0, 1) for Y in (0, 1))
            place = place + rc.get("tight", TIGHT) * np.sqrt(np.hypot(dx, dy) / max(far, 1e-12))
    rough = rc["amount"] / 100
    if rough:
        seed = rc["seed"]
        wobble = 0.65 * _noise(x, y, seed, 6) + 0.35 * _noise(x, y, seed + 1, 17)
        place = place + rough / n * (2.2 * (wobble - 0.5) + 0.4 * (u - 0.5))
    if pattern == "bands":
        return np.clip(place, 0.0, np.nextafter(1.0, 0))
    return np.mod(place, 1.0)


def _noise(x, y, seed, cells):
    """Smooth value 0..1 over the box (cells bumps across), the same for the same seed."""
    gx, gy = x * cells, y * cells
    ix, iy = np.floor(gx), np.floor(gy)
    fx, fy = gx - ix, gy - iy
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    ix, iy = ix.astype(np.int64), iy.astype(np.int64)
    a, b = np.meshgrid(np.arange(cells + 2, dtype=np.int64), np.arange(cells + 2, dtype=np.int64), indexing="ij")
    with np.errstate(over="ignore"):  # each corner value made once (every note looks it up)
        v = _mixed(_mixed(np.full(a.size, np.uint64(seed * 2 + 7), np.uint64) ^ a.reshape(-1).view(np.uint64))
                   ^ b.reshape(-1).view(np.uint64))
    grid = ((v >> np.uint64(11)).astype(np.float64) / float(1 << 53)).reshape(a.shape)
    ix, iy = np.clip(ix, 0, cells), np.clip(iy, 0, cells)
    top = grid[ix, iy + 1] * (1 - fx) + grid[ix + 1, iy + 1] * fx
    bottom = grid[ix, iy] * (1 - fx) + grid[ix + 1, iy] * fx
    return bottom * (1 - fy) + top * fy


def torn(p, w, own, u):
    """Split: Scattered: each note's colour drawn from p (chances w) but never its own; no other chance = its own."""
    order = np.argsort(p)
    at = np.minimum(np.searchsorted(p[order], own), len(p) - 1)
    mine = np.where(p[order][at] == own, order[at], -1)
    wo = np.where(mine >= 0, w[np.maximum(mine, 0)], 0.0)
    before = np.where(mine >= 0, (np.cumsum(w) - w)[np.maximum(mine, 0)], 2.0)
    v = u * (1 - wo)
    v = np.where(v >= before, v + wo, v)  # skip over its own colour's stretch
    got = p[picked(w, np.minimum(v, np.nextafter(1.0, 0)))]
    return np.where((1 - wo > 1e-9) & (got != own), got, own)


def settled(notes, t):
    """Notes with each track's overlaps fixed as render does (resolve_overlaps); other columns kept."""
    from notes.engine import OVERLAP_GROUPS_MOST, resolve_overlaps
    fast = loops()
    if fast is not None and len(notes) > 1 and notes.dtype == np.int64 and notes.flags.c_contiguous:
        # no overlaps and every note longer than 0: nothing to fix. It can only tell when each track + key's notes come
        # in start order, else the fix below
        k = notes[:, 2]
        lo, hi = int(k.min()), int(k.max())
        nk = hi - lo + 1
        tt = np.asarray(t, np.int64)
        if int(tt.min()) >= 0 and (int(tt.max()) + 1) * nk <= OVERLAP_GROUPS_MOST \
                and bool((notes[:, 1] > notes[:, 0]).all()) and fast.any_overlap(notes, tt * nk + (k - lo),
                                                                                (int(tt.max()) + 1) * nk) == 0:
            return notes, t
    vel = notes[:, 3] if notes.shape[1] > 3 else np.full(len(notes), 100)  # (start, end, key) only: all velocities
    # alike
    rows = np.column_stack([np.asarray(notes[:, :3], np.int64), np.asarray(vel, np.int64), t, np.arange(len(notes))])
    got = resolve_overlaps(rows)
    if len(got) == len(rows) and (got[:, 1] == rows[got[:, 5], 1]).all():
        return notes, t
    idx = got[:, 5]
    out = np.array(notes[idx])
    out[:, 1] = got[:, 1]
    return out, t[idx]


def same_rows(rows):
    """Rows (start, end, key, before, now) -> (first row of each equal group, each row's group), like np.unique's
    return_index / return_inverse but compiled; group numbers differ from np.unique's order."""
    n = len(rows)
    o1 = np.argsort(rows[:, 4], kind="stable")
    r1 = rows[o1]
    order = o1[key_sort(r1[:, 2], r1[:, 0], r1[:, 1], r1[:, 3])]  # equal rows keep their order
    sr = rows[order]
    new = np.ones(n, bool)
    new[1:] = (sr[1:] != sr[:-1]).any(1)
    inv = np.empty(n, np.int64)
    inv[order] = np.cumsum(new) - 1
    return order[new], inv


class _Apart:
    """Position-only sorting, kept per notes array (_apart_plan), passed down (_apart_fewer). o: notes by key, start;
    ks, ss, es: key, start, end. over: overlaps the one before (None = none); ib: possible copies; place: number, -1 =
    unused."""
    __slots__ = ("e", "o", "ks", "ss", "es", "over", "ib", "place", "unique", "__weakref__")


_APART = OrderedDict()  # id(notes) -> (weak link, _Apart), big notes only, newest few
APART_KEPT = [True]  # False = plain way (same_rows), nothing kept; test apart_kept_same


def _apart_sorted(p):
    """Fills p.over and p.ib from its sorted columns (o, ks, ss, es)."""
    ks, ss = p.ks, p.ss
    reach = np.maximum.accumulate(p.es + ks * (1 << 40))  # latest end so far; key * 2^40 keeps keys apart
    over = np.zeros(len(p.o), bool)
    over[1:] = ss[1:] + ks[1:] * (1 << 40) < reach[:-1]
    over[1:] &= ks[1:] == ks[:-1]
    p.over = over if over.any() else None
    p.ib = None
    if p.over is not None:
        # copies share key and start with the note before: only those can be stacked copies
        twin = over[1:] & (ss[1:] == ss[:-1])
        if twin.any():
            both = np.zeros(len(p.o), bool)
            both[1:] |= twin
            both[:-1] |= twin
            p.ib = p.o[both]


def _apart_plan(notes):
    """The _Apart plan of notes: remembered for big arrays, else made anew. Notes are never changed in place (a
    remembered plan would go stale)."""
    big = isinstance(notes, np.ndarray) and len(notes) > 20000 and APART_KEPT[0]
    if big:
        got = _APART.get(id(notes))
        if got is not None and got[0]() is notes:
            _APART.move_to_end(id(notes))
            return got[1]
    p = _Apart()
    s, e, k = (np.asarray(notes[:, c], np.int64) for c in (0, 1, 2))
    p.e = e
    p.o = o = key_sort(k, s)
    p.ks, p.ss, p.es = k[o], s[o], e[o]
    _apart_sorted(p)
    p.place, p.unique = None, False
    if p.ib is not None and APART_KEPT[0]:
        ib = p.ib
        si, ei, ki = s[ib], e[ib], k[ib]
        order = key_sort(ki, si, ei)
        si, ei, ki = si[order], ei[order], ki[order]
        new = np.ones(len(ib), bool)
        new[1:] = (si[1:] != si[:-1]) | (ei[1:] != ei[:-1]) | (ki[1:] != ki[:-1])
        p.place = np.full(len(s), -1, np.int64)
        p.place[ib[order]] = np.cumsum(new) - 1
    if big:
        _apart_keep(notes, p)
    return p


def _apart_keep(notes, p):
    """Remember plan p for a notes array; keeps the newest 2."""
    key = id(notes)

    def gone(ref):
        if _APART.get(key, (None,))[0] is ref:
            del _APART[key]
    try:
        _APART[key] = (weakref.ref(notes, gone), p)
    except TypeError:  # a view can't be weakly linked: not kept
        return
    while len(_APART) > 2:
        _APART.popitem(last=False)


def _apart_copied(a, b):
    """Give copy b the remembered plan of notes array a, if any."""
    got = _APART.get(id(a)) if isinstance(a, np.ndarray) and APART_KEPT[0] else None
    if got is not None and got[0]() is a:
        _apart_keep(b, got[1])


def _apart_fewer(p, keep):
    """The _Apart of the kept rows of p (keep: bool mask over notes)."""
    q = _Apart()
    rank = np.cumsum(keep) - 1
    m = keep[p.o]
    q.o = rank[p.o[m]]
    q.ks, q.ss, q.es = p.ks[m], p.ss[m], p.es[m]
    q.e = p.e[keep]
    _apart_sorted(q)
    q.place = p.place[keep]
    q.unique = True  # one row per place and colour pair: no duplicates left
    return q


def _apart_groups(p, ib, oi, ni):
    """Groups of the rows of ib by (place, colour before, colour now): first row and group per row; None if a row has no
    place."""
    pl = p.place[ib]
    if not len(pl) or pl.min() < 0:
        return None
    if p.unique:  # handed-down plan: each row its own group
        every = np.arange(len(ib))
        return every, every
    order = key_sort(pl, oi, ni)  # stable: equal rows keep their order
    a, b, c = pl[order], oi[order], ni[order]
    new = np.ones(len(ib), bool)
    new[1:] = (a[1:] != a[:-1]) | (b[1:] != b[:-1]) | (c[1:] != c[:-1])
    inv = np.empty(len(ib), np.int64)
    inv[order] = np.cumsum(new) - 1
    return order[new], inv


def kept_apart(notes, old, new, colours, pick, plan=None):
    """new colours with clashes fixed: notes overlapping on a key whose colours before differ never share one (its own
    colour when all are taken); same colour before may share (sustained). plan: notes' _Apart, if at hand."""
    p = _apart_plan(notes) if plan is None else plan
    if p.over is None:
        return new
    o, ss, es, e, over = p.o, p.ss, p.es, p.e, p.over
    # exact copies (same place and colours) count once
    ib = np.empty(0, np.int64) if p.ib is None else p.ib
    if len(ib):
        oi, ni = np.asarray(old, np.int64)[ib], np.asarray(new, np.int64)[ib]
        got = _apart_groups(p, ib, oi, ni) if APART_KEPT[0] and p.place is not None else None
        if got is None:
            s, k = np.asarray(notes[:, 0], np.int64), np.asarray(notes[:, 2], np.int64)
            got = same_rows(np.column_stack([s[ib], e[ib], k[ib], oi, ni]))
        first, inv = got
    if len(ib) and len(first) < len(ib):
        keep = np.ones(len(notes), bool)
        keep[ib] = False
        keep[ib[first]] = True
        out = np.array(new, copy=True)
        fewer = _apart_fewer(p, keep) if APART_KEPT[0] and p.place is not None else None
        out[keep] = kept_apart(notes[keep], np.asarray(old)[keep], np.asarray(new)[keep], colours,
                               np.asarray(pick)[keep], plan=fewer)
        out[ib] = out[ib[first][np.ravel(inv)]]
        return out
    new = new.copy()
    # colour before not in colours: use its dice's colour (the compiled walk reads past the list)
    colours = np.asarray(colours)
    nc = len(colours)
    there = colours[np.clip(np.searchsorted(colours, old), 0, nc - 1)] == old
    if not there.all():
        old = np.where(there, old, colours[np.minimum((np.asarray(pick) * nc).astype(np.int64), nc - 1)])
    burst = np.cumsum(~over) - 1  # each note's burst (a run of overlapping notes on one key)
    size = np.bincount(burst)
    pair = over & (size[burst] == 2)  # second note of a pair
    if pair.any():
        b = o[pair]
        a = o[np.flatnonzero(pair) - 1]
        clash = (old[a] != old[b]) & (new[a] == new[b])
        a, b = a[clash], b[clash]
        if len(b):
            n = len(colours)
            other = colours[(np.searchsorted(colours, new[a]) + 1
                             + np.minimum((pick[b] * (n - 1)).astype(np.int64), n - 2)) % n]
            new[b] = np.where(old[b] != new[a], old[b], other)
    starts = np.flatnonzero(~over)
    big = np.flatnonzero(size > 2)
    fast = loops()
    if fast and len(big):  # compiled version of the loop below, same colours
        to = np.ascontiguousarray
        old_c, new_c = np.searchsorted(colours, old), np.searchsorted(colours, new)
        fast.recolour_apart(to(o, np.int64), to(ss), to(e), to(old_c, np.int64), new_c, to(pick, np.float64),
                            to(starts[big], np.int64), to(size[big], np.int64), len(colours))
        return colours[new_c]
    lst = colours.tolist()
    for w in big.tolist():
        sounding = []  # heap of (end, note) still sounding
        now, pair = {}, {}  # counts of sounding notes: per colour now, per (before, now) pair
        for j in range(int(starts[w]), int(starts[w]) + int(size[w])):
            i = int(o[j])
            while sounding and sounding[0][0] <= ss[j]:  # ends where this starts: touching is fine
                x = heapq.heappop(sounding)[1]
                now[int(new[x])] -= 1
                pair[int(old[x]), int(new[x])] -= 1
            mine = int(old[i])
            taken = {c for c, m in now.items() if m - pair.get((mine, c), 0) > 0}
            if int(new[i]) in taken:
                free = [c for c in lst if c not in taken]
                if not free or mine in free:
                    new[i] = mine
                else:
                    new[i] = free[min(int(pick[i] * len(free)), len(free) - 1)]
            c = int(new[i])
            now[c] = now.get(c, 0) + 1
            pair[mine, c] = pair.get((mine, c), 0) + 1
            heapq.heappush(sounding, (int(es[j]), i))
    return new


def first_starts(notes, tracks, starts=None):
    """{colour: first start tick} before recolouring; starts: start to count by."""
    if tracks is None or not len(notes):
        return {}
    low = np.asarray(tracks, np.int64) % ROUND
    s = np.asarray(notes[:, 0] if starts is None else starts, np.int64)
    from notes.engine import unique_inverse
    ids, which = unique_inverse(low)
    first = np.full(len(ids), np.iinfo(np.int64).max)
    np.minimum.at(first, which.reshape(-1), s)
    return dict(zip(ids.tolist(), first.tolist()))


def counted_starts(notes, tracks, firsts, own=None):
    """Each note's start for render: its colour's first start (firsts), else its own start (own overrides)."""
    low = np.asarray(tracks, np.int64) % ROUND
    own = np.asarray(notes[:, 0] if own is None else own, np.int64)
    if not firsts:
        return own
    ids = np.array(sorted(firsts), np.int64)
    vals = np.array([firsts[i] for i in ids.tolist()], np.int64)
    at = np.clip(np.searchsorted(ids, low), 0, len(ids) - 1)
    return np.where(ids[at] == low, vals[at], own)
