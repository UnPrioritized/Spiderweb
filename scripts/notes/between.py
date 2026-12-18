"""Add between: in-between shapes ("steps") that change step by step from one open line into another.

Every shape of a group carries sh["between"] = {"id": the group, "role": "first" / "last" / "step" / "key", ...}:
- the first shape keeps the group's settings in "set" = {"steps": how many in-between shapes, "graph": [[u, y]]
  (u = the step's place from the first shape to the last, y = how far it has changed: 0 = like the first, 1 = like
  the last), "rev": the last shape's points paired the other way round, "colours": each shape its own channel colour,
  taking turns over this many (0 = off), "smooth": keys gone through without a corner (Steps)};
- the first, last shape and keys may have "push" = [x, y]: which way and how hard the steps leave it (push_of);
- steps and keys have "at" = their place along the group (0 = the first shape, 1 = the last);
- a step has "sig" = a fingerprint of how it was made: a step changed by hand (it no longer matches) becomes a "key"
  shape the steps around it change towards (user). Keys are never remade; "Not a key any more" makes one a step again.
  A step whose velocity alone was changed stays a step with its own velocity, "vel" = {vel0, vel1, vel_env?} (user).
The first and last shape (and the keys) are the user's own shapes; the steps are remade from them whenever they
change (sync_groups), keeping their place in the shape list. A group whose first or last shape is gone is unlinked:
the rest become plain shapes.

How a step is made (blend): the two shapes as Bézier curves (joined.to_bezier; a shape formula is baked in), anchors
added to the one with fewer at the other's places along it (so the look doesn't change), then every point moved
part of the way. Two lines / two polylines with as many points / two arcs stay that kind. Velocities, tumours, the
pattern formula and note pages change step by step too: a tumour / pattern only one has, or two that can't change
into each other, shrink to nothing by the middle step and the other one grows from there (user). Settings that are
only on or off switch at the middle step."""

import hashlib
import json
import marshal
import math
import uuid

import numpy as np

ROLES = ("first", "last", "step", "key")
KINDS = ("line", "poly", "curve", "arc", "free")  # the lines that can be used (user: open lines, no funnels;
# freehand + drawn shapes since 2026-11-25: between_draw.py)
STEPS_DEFAULT = 10
MOST_STEPS = 500
STRAIGHT = [[0.0, 0.0], [1.0, 1.0]]
SETTINGS_DEFAULT = {"steps": STEPS_DEFAULT, "graph": STRAIGHT, "rev": False, "colours": 15}
MOST_TURN = 3600.0  # (Turn by: ten spins each way)
COLOURS_MOST = 16 # (16 with "Use channel 10"; the window allows areas.most_colours)
_made = {}  # remembered steps: (the pair, f) -> (the step, its fingerprint)


# ---------------------------------------------------------------- reading from a file

def clean_settings(s):
    s = s if isinstance(s, dict) else {}
    out = json.loads(json.dumps(SETTINGS_DEFAULT))
    try:
        out["steps"] = max(1, min(MOST_STEPS, int(s.get("steps", STEPS_DEFAULT))))
    except (TypeError, ValueError):
        pass
    try:
        g = [[min(1.0, max(0.0, float(u))), min(1.0, max(0.0, float(y)))] for u, y in s.get("graph", STRAIGHT)]
        if len(g) >= 2 and all(math.isfinite(a) for p in g for a in p):
            g[0][0], g[-1][0] = 0.0, 1.0
            g[0][1], g[-1][1] = 0.0, 1.0  # (the ends are the first and last shapes themselves)
            for a, b in zip(g, g[1:]):
                b[0] = max(b[0], a[0])
            out["graph"] = g
    except (TypeError, ValueError):
        pass
    out["rev"] = s.get("rev") is True
    try:
        out["colours"] = max(0, min(COLOURS_MOST, int(s.get("colours", 15))))
    except (TypeError, ValueError):
        pass
    out["smooth"] = s.get("smooth") is True  # (off for groups saved before it: they keep their look)
    try:  # (Turn by, drawn shapes: degrees typed, + = clockwise; missing / None = found by itself, between_draw)
        turn = float(s["turn"]) if s.get("turn") is not None else None
        if turn is not None and math.isfinite(turn):
            out["turn"] = round(max(-MOST_TURN, min(MOST_TURN, turn)), 6)
    except (TypeError, ValueError):
        pass
    return out


def clean_between(b):
    """A shape's sh["between"] from a file made valid, or None."""
    if not isinstance(b, dict) or b.get("role") not in ROLES or not isinstance(b.get("id"), str) or not b["id"]:
        return None
    out = {"id": b["id"], "role": b["role"]}
    if b["role"] != "step" and _clean_push(b.get("push")):
        out["push"] = _clean_push(b["push"])
    if b["role"] == "first":
        out["set"] = clean_settings(b.get("set"))
    elif b["role"] in ("step", "key"):
        try:
            at = float(b.get("at"))
        except (TypeError, ValueError):
            return None
        if not 0 < at < 1:
            return None
        out["at"] = at
        if b["role"] == "step" and isinstance(b.get("sig"), str):
            out["sig"] = b["sig"]
        if b["role"] == "step" and isinstance(b.get("vel"), dict) and _clean_vel(b["vel"]):
            out["vel"] = _clean_vel(b["vel"])
        if b["role"] == "step" and "sus" in b:  # (its own Sustain: a setting, or False = off)
            from notes.sustain import clean_sustain
            sus = False if b["sus"] is False else clean_sustain(b["sus"])
            if sus is not None:
                out["sus"] = sus
        if b["role"] == "step" and "sub" in b:  # (its own Gate subtract, alike)
            from notes.subtract import clean_subtract
            sub = False if b["sub"] is False else clean_subtract(b["sub"])
            if sub is not None:
                out["sub"] = sub
        if b["role"] == "step" and "ext" in b:  # (its own Gate extend, alike)
            from notes.extend import clean_extend
            ext = False if b["ext"] is False else clean_extend(b["ext"])
            if ext is not None:
                out["ext"] = ext
        if b["role"] == "step" and isinstance(b.get("fxvel"), list):  # (velocity lines drawn after its pages)
            from notes.fx import clean_pts
            try:
                got = [{"tool": "vel", "pts": clean_pts(s["pts"])} for s in b["fxvel"]]
            except (KeyError, TypeError, ValueError, IndexError):
                got = []
            if got and all(s["pts"] for s in got):
                out["fxvel"] = got
                if isinstance(b.get("ord"), list) and all(isinstance(k, str) for k in b["ord"]):
                    out["ord"] = list(b["ord"])
    return out


# ---------------------------------------------------------------- which shapes

def closed(sh):
    pts = sh["pts"]
    if sh["kind"] == "arc":
        return _same(pts[0], pts[2])
    if sh["kind"] in ("poly", "curve"):
        return len(pts) > 2 and _same(pts[0], pts[-1])
    return False


def _same(p, q):
    return abs(p[0] - q[0]) < 1e-9 and abs(p[1] - q[1]) < 1e-9


def usable(sh):
    """A shape Add between can start from, not in a group already: an open line, polyline, freehand line, curve
    (joined: only one continuous piece) or arc, or a drawn shape (between_draw.morphable: not text, pasted notes,
    pictures or Hz bass; user 2026-11-25)."""
    if "between" in sh:
        return False
    from notes.between_draw import morphable
    if morphable(sh):
        return True
    return sh["kind"] in KINDS and not sh.get("gaps") and not closed(sh) and len(sh["pts"]) >= 2


def closed_line(sh):
    """A closed line shape not in a group: usable only with a drawn shape at the other end (one closed piece)."""
    return (sh["kind"] in KINDS and closed(sh) and not sh.get("gaps") and "between" not in sh
            and len(sh["pts"]) >= 2)


def group_of(sh):
    return (sh.get("between") or {}).get("id")


def members(shapes, gid):
    """The numbers of the shapes in group gid."""
    return [i for i, sh in enumerate(shapes) if group_of(sh) == gid]


def ordered(shapes, gid):
    """The group's shape numbers from the first shape, through its steps / keys by place, to the last."""
    return in_order(shapes, members(shapes, gid))


def in_order(shapes, got):
    """A group's shape numbers got (in list order) sorted as ordered gives them."""
    rank = {"first": -1.0, "last": 2.0}
    return sorted(got, key=lambda i: rank.get(shapes[i]["between"]["role"], shapes[i]["between"].get("at", 0.5)))


def first_of(shapes, gid):
    return next((sh for sh in shapes if group_of(sh) == gid and sh["between"]["role"] == "first"), None)


def settings_of(shapes, gid):
    sh = first_of(shapes, gid)
    return clean_settings(sh["between"].get("set") if sh else None)


def new_id():
    return uuid.uuid4().hex[:12]


# ---------------------------------------------------------------- blending two shapes

def _bezier(sh):
    """(curve points, sharp anchors) of a shape (its shape formula baked in, not its pattern: that one changes as a
    setting)."""
    from notes.joined import to_bezier
    plain = {k: v for k, v in sh.items() if k != "pattern"}
    pts, sharp = to_bezier(plain, 1.0)
    return [list(map(float, p)) for p in pts], list(sharp)


def _seg_lengths(pts, n=32):
    from notes.bezier import sample, segments
    out = []
    for seg in segments(pts):
        a = np.asarray(sample(seg, n), float)
        out.append(float(np.hypot(*np.diff(a, axis=0).T).sum()))
    return out


def _fractions(pts):
    """Where each anchor is along the curve, 0 .. 1 (by length; evenly when it has none)."""
    ln = _seg_lengths(pts)
    total = sum(ln)
    if total <= 1e-12:
        n = len(ln)
        return [i / n for i in range(n + 1)]
    return [0.0] + (np.cumsum(ln) / total).tolist()


def _t_at(seg, share, n=64):
    """The curve parameter on one segment at `share` (0..1) of its length."""
    from notes.bezier import sample
    a = np.asarray(sample(seg, n), float)
    ln = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(a, axis=0).T))])
    if ln[-1] <= 1e-12:
        return share
    return float(np.interp(share * ln[-1], ln, np.linspace(0.0, 1.0, n + 1)))


def _split_at(pts, sharp, fracs, at):
    """The curve with anchors added at the places `at` (fractions along it, as in fracs = its anchors' places)."""
    from notes.bezier import split
    out, new_sharp, offset = [list(pts[0])], [], 0
    segs = len(fracs) - 1
    for s in range(segs):
        f0, f1 = fracs[s], fracs[s + 1]
        inside = [f for f in at if f0 + 1e-9 < f < f1 - 1e-9]
        seg = [list(p) for p in pts[3 * s:3 * s + 4]]
        done = 0.0  # (the part of the segment already split off, in its curve parameter)
        for f in inside:
            t = _t_at([tuple(p) for p in pts[3 * s:3 * s + 4]], (f - f0) / (f1 - f0) if f1 > f0 else 0.5)
            local = (t - done) / (1 - done) if done < 1 else 0.0
            two = split(seg, 0, min(1.0, max(0.0, local)))
            out += two[1:4]
            seg = two[3:]
            done = t
            offset += 1
        out += seg[1:]
        if s + 1 < segs and (s + 1) in sharp:
            new_sharp.append(s + 1 + offset)
    return out, new_sharp


def matched(a, b):
    """Two curves (pts, sharp) given the same number of anchors: each gets the other's at its places along it."""
    na, nb = (len(a[0]) - 1) // 3, (len(b[0]) - 1) // 3
    if na == nb:
        return a, b
    fa, fb = _fractions(a[0]), _fractions(b[0])
    a = _split_at(a[0], set(a[1]), fa, fb[1:-1])
    b = _split_at(b[0], set(b[1]), fb, fa[1:-1])
    na, nb = (len(a[0]) - 1) // 3, (len(b[0]) - 1) // 3
    if na != nb:  # (two places too close together to tell apart: matched by count instead)
        while na < nb:
            a = _split_at(a[0], set(a[1]), _fractions(a[0]), [_longest(a[0])])
            na += 1
        while nb < na:
            b = _split_at(b[0], set(b[1]), _fractions(b[0]), [_longest(b[0])])
            nb += 1
    return a, b


def _longest(pts):
    """The middle of the longest segment, as a place along the curve."""
    fr = _fractions(pts)
    s = max(range(len(fr) - 1), key=lambda i: fr[i + 1] - fr[i])
    return (fr[s] + fr[s + 1]) / 2


class Pair:
    """Two shapes ready to be blended: their points matched ONCE, then each step only moves them part of the way
    (matching long curves for every step made 500 steps take half a minute)."""

    def __init__(self, a, b, rev, turn=None):
        self.a, self.b, self.rev = a, b, rev
        self.draw = None
        from notes.between_draw import DrawPair, drawn
        if drawn(a) or drawn(b):  # (a drawn shape at either end: each piece into the nearest piece, between_draw;
            self.draw = DrawPair(a, b, turn)  # turn: the Turn by box, None = found by itself)
            self.kind, self.sharp, self.d = "custom", [], self.draw.d
            return
        plain = not (a.get("shape") or b.get("shape"))
        pa, pb = a["pts"], b["pts"][::-1] if rev else b["pts"]
        if plain and a["kind"] == b["kind"] and len(pa) == len(pb) and a["kind"] in ("line", "poly", "arc"):
            self.kind, self.sharp = a["kind"], []
        else:
            from notes.joined import reversed_bezier
            ca, cb = _bezier(a), _bezier(b)
            if rev:
                cb = reversed_bezier(*cb)
            ca, cb = matched(ca, cb)
            pa, pb = ca[0], cb[0]
            self.kind, self.sharp = "curve", sorted(set(ca[1]) | set(cb[1]))
        self.pa = np.asarray(pa, float).reshape(-1, 2)
        self.d = np.asarray(pb, float).reshape(-1, 2) - self.pa

    def geometry(self, f):
        """The step's kind and points (and sharp anchors / k; a drawn step: its box, strokes and fill settings)."""
        if self.draw is not None:
            return self.draw.geometry(f)
        a, b = self.a, self.b
        out = {"kind": self.kind, "pts": (self.pa + self.d * f).tolist()}
        if self.kind == "arc":
            out["k"] = a.get("k", 1.0) + (b.get("k", 1.0) - a.get("k", 1.0)) * f
        if self.sharp:
            out["sharp"] = list(self.sharp)
        return out

    def at(self, f):
        """The shape f of the way from a to b (see blend)."""
        from notes.engine import clean_shape
        a, b, rev = self.a, self.b, self.rev
        out = self.geometry(f)
        out.update(_velocity(a, b, f))
        out["end_dot"] = a.get("end_dot", False) if f < 0.5 else b.get("end_dot", False)
        x, y = a.get("by_snap"), b.get("by_snap")  # (Notes by snap: both on = the step length blends, else halfway)
        snap = x + (y - x) * f if x and y else x if f < 0.5 else y
        if snap:
            out["by_snap"] = snap
            end = next((e for e in ((a, b) if f < 0.5 else (b, a)) if e.get("by_snap") == snap), None)
            if end and end.get("by_snap_name"):  # (a note length typed at that end: shown so)
                out["by_snap_name"] = end["by_snap_name"]
            near = (a if f < 0.5 else b) if (a if f < 0.5 else b).get("by_snap") else end
            if near and near.get("by_snap_end"):  # (Line's end: the nearer end's, switching halfway)
                out["by_snap_end"] = near["by_snap_end"]
        tm = _tumour(a, b, f, rev)
        if tm:
            out["tumour"] = tm
        if out["kind"] in ("line", "poly", "arc", "curve"):
            p = _pattern(a, b, f, rev)
            if p:
                out["pattern"] = p
            from notes.pen import pen_between  # (Thickness blends step by step, user 2026-11-19)
            out.update(pen_between(a, b, f))
        for key in ("glue", "fx", "cycle"):  # (only when both have the same: the numbers change step by step, user)
            x, y = a.get(key), b.get(key)
            if key == "cycle" and x and y:  # (Diagonal / Each key row missing at one end = 0 / Off: they blend)
                x, y = _full_cycle(x), _full_cycle(y)
                if alike(dict(x, rows=None), dict(y, rows=None)):  # (Each key row switches at the middle)
                    out[key] = mix(x, y, f)
                continue
            if key == "fx" and x is not None and y is not None and not alike(x, y):
                # (velocity lines drawn after an end's pages (trailing "vel" steps) are that end's own, like a line
                # drawn on a step: the pages compared without them. Drawn on one end, every step lost its pages,
                # sweep 488597830)
                xs, ys = _no_trailing_vel(x), _no_trailing_vel(y)
                if xs and ys and alike(xs, ys):
                    out[key] = mix(xs, ys, f)
                continue
            if x is not None and y is not None and alike(x, y):
                out[key] = mix(x, y, f)
        x, y = a.get("sustain"), b.get("sustain")
        if x is not None and y is not None:  # (both ends sustained: typed gaps change step by step, else the middle)
            out["sustain"] = mix(x, y, f)
        x, y = a.get("subtract"), b.get("subtract")
        if x is not None and y is not None:  # (both ends with Gate subtract: amounts / graph step by step, each side)
            from notes.subtract import mixed_subtract
            out["subtract"] = mixed_subtract(x, y, f, mix)
        x, y = a.get("extend"), b.get("extend")
        if x is not None and y is not None:  # (both ends with Gate extend: step by step when in the same unit)
            from notes.extend import mixed_extend
            out["extend"] = mixed_extend(x, y, f, mix)
        from notes.recolour import (BLEND_DEFAULTS, KEEP, KEEP_KEYS, blend_sizes, clean_recolour, full_stir,
                                    size_parts, stir_stack)
        x, y = clean_recolour(a.get("recolour")), clean_recolour(b.get("recolour"))
        # (Off + a Stir at one end, plain Off at the other: the stir fades out step by step, hunt 2026-11-02)
        if x and not y and x["mode"] == KEEP:
            y = {"mode": KEEP, "seed": x["seed"]}
        elif y and not x and y["mode"] == KEEP:
            x = {"mode": KEEP, "seed": y["seed"]}
        clumps_off = False  # (Clumps at one end only: it switches on halfway, PLAN.md "Order of colour settings" G)
        ends = (x, y)  # (each end's own steps: the steps' order comes from them, blend_order)
        if x and y and x["mode"] != y["mode"] and KEEP in (x["mode"], y["mode"]):
            # (Shuffle / Scattered / Clumps at one end only, the other Off with colour effects: its step fades in like
            # any other step only one end has: Amount 0 = Off exactly; Clumps colours every note at any Amount, so it
            # switches halfway; user 2026-11-10 "an effect only one end has fades in / out")
            has, lacks = (x, y) if y["mode"] == KEEP else (y, x)
            pad = dict(lacks, **{k: v for k, v in has.items() if k not in KEEP_KEYS}, mode=has["mode"])
            if has["mode"] != "clumps":
                pad["amount"] = 0.0
            elif (lacks is x) == (f < 0.5):
                clumps_off = True
            x, y = (pad, y) if lacks is x else (x, pad)
        if x and y and x["mode"] == y["mode"]:  # (both ends recoloured alike: the numbers step by step, a setting
            near = x if f < 0.5 else y  # only one end has its default there; choices, dice, flips: the nearer end's)
            # (stacked stirs: the shorter stack padded, so an extra one fades in. A stir with nothing to blend with
            # meets a copy of itself with no Turn / Twist (and no squeeze: that end shows none), so it fades where
            # it is: inside its circle too; plain stirs switched the circle off halfway, hunt 11-03)
            n = max(len(stir_stack(x.get("stir"))), len(stir_stack(y.get("stir"))), 1)
            plain = full_stir(None)
            sx, sy = ((stir_stack(r.get("stir")) + [plain] * n)[:n] for r in (x, y))
            calm = lambda s: dict(s, turn=0.0, twist=0.0, squeeze=False, flip_side=False, flip_up=False,
                                  reverse=False, bulge=0.0, polar=0.0, ripple=0.0, kaleido=0, wring=0.0)
            sized = []  # (stirs whose Size counts another way at each end: blend_sizes)
            for j in range(n):
                if sx[j] == plain and sy[j] != plain:
                    sx[j] = calm(sy[j])
                elif sy[j] == plain and sx[j] != plain:
                    sy[j] = calm(sx[j])
                # (the screen look ("seen") blends only when both ends use it for the same round ticks; else
                # each step takes the look of the end whose ticks it has (they switch halfway), hunt 11-04)
                # (an area with its own spot at one end only: the other end's sits on its Centre point, so the area
                # slides from one to the other, PLAN C1)
                if sx[j]["reach"] is not None and sy[j]["reach"] is not None and \
                        (sx[j]["spot"] is None) != (sy[j]["spot"] is None):
                    sx[j], sy[j] = (dict(s, spot=s["spot"] or list(s["centre"])) for s in (sx[j], sy[j]))
                if sx[j]["reach"] is not None and sy[j]["reach"] is not None and \
                        size_parts(sx[j]) != size_parts(sy[j]):  # (Size counted another way at each end: the
                    # steps count part way, so the area grows smoothly, hunt 11-05 6; its REAL size blends straight,
                    # worked out after the numbers below: recolour.blend_sizes, hunt 11-06)
                    sized.append(j)
                if sx[j]["shape"] != sy[j]["shape"]:  # (two drawn areas never blend point by point: they switch
                    # halfway, like the area itself, PLAN C2)
                    shape = (sx[j] if f < 0.5 else sy[j])["shape"]
                    sx[j], sy[j] = dict(sx[j], shape=shape), dict(sy[j], shape=shape)
                # (the area's Angle turns the short way: 170° to -170° goes through 180°, not 0°, hunt C 10)
                ta = sx[j]["tilt"]
                tb = ta + (sy[j]["tilt"] - ta + 180.0) % 360.0 - 180.0
                shift = -360.0 if max(ta, tb) > 360 else 360.0 if min(ta, tb) < -360 else 0.0  # (kept in +-360)
                sx[j], sy[j] = dict(sx[j], tilt=ta + shift), dict(sy[j], tilt=tb + shift)
                # (Twist along a line's angle the short way too; Kaleidoscope's turn the short way within one slice
                # (the pattern repeats every 360 / slices), hunt 11-07: 170 -> -170 swung through 0)
                same = sx[j]["kaleido"] == sy[j]["kaleido"] and sx[j]["kaleido"] >= 2
                for key, turn in (("wring_angle", 360.0), ("kaleido_turn", 360.0 / sx[j]["kaleido"] if same
                                                            else 360.0)):
                    ta = sx[j][key]
                    tb = ta + (sy[j][key] - ta + turn / 2) % turn - turn / 2
                    shift = -360.0 if max(ta, tb) > 360 else 360.0 if min(ta, tb) < -360 else 0.0
                    sx[j], sy[j] = dict(sx[j], **{key: ta + shift}), dict(sy[j], **{key: tb + shift})
                uses = lambda s: (bool(s["round"] and s["reach"] is not None), bool(s["spin"]))
                if uses(sx[j]) != uses(sy[j]):
                    seen = (sx[j] if f < 0.5 else sy[j])["seen"]
                    sx[j], sy[j] = dict(sx[j], seen=seen), dict(sy[j], seen=seen)
            stacks = {id(x): sx, id(y): sy}
            x, y = ({k: stacks[id(r)] if k == "stir" else r.get(k, BLEND_DEFAULTS.get(k))
                     for k in set(x) | set(y)} for r in (x, y))
            got = {k: mix(x[k], y[k], f) for k in x
                   if k not in ("seed", "frame", "whole", "cut_frame", "liquify", "warp", "order", "turned", "turns",
                                "stir_held")}
            # (the colour steps' order + Reverse swaps: the nearer end's for now (swaps never blend), PLAN.md "Order of
            # colour settings" stage G)
            got.update({k: near[k] for k in ("seed", "frame", "whole", "cut_frame", "order", "turned", "turns",
                                             "stir_held") if k in near})
            from notes.liquify import blend  # (Liquify: the bend maps blended spot by spot, one end's fades)
            lb = blend(x.get("liquify"), y.get("liquify"), f)
            if lb:
                got["liquify"] = lb
            from notes.warp import blend as warp_blend  # (Warp: the points' offsets blended, one end's fades)
            wb = warp_blend(x.get("warp"), y.get("warp"), f)
            if wb:
                got["warp"] = wb
            if sized:
                steps = got["stir"] if isinstance(got["stir"], list) else [got["stir"]]
                for j in sized:
                    steps[j] = dict(steps[j], size_mix=blend_sizes(sx[j], sy[j], steps[j]["reach"], f))
            if clumps_off:
                got["mode"] = KEEP
            got = clean_recolour(got)
            if got:  # (the steps in order: the nearer end's, the far end's own ones where they sit there)
                from notes.fx import pages
                pa, pb = len(pages(a.get("fx"))), len(pages(b.get("fx")))
                near_end, far_end = (ends[0], pa), (ends[1], pb)
                if f >= 0.5:
                    near_end, far_end = far_end, near_end
                got = blend_order(near_end, far_end, got, len(pages(out.get("fx"))))
            out["recolour"] = got
        from notes.steps import carried
        carried(out, a if f < 0.5 else b)  # (its steps' order + ones switched off: the nearer end's for now, steps.py)
        if self.draw is not None and len(out.get("strokes") or ()) > 1:
            # (a drawn step's strokes are made clean already (polylines of floats, looks from clean strokes): only
            # the rest checked, a quarter of the time with big drawings)
            strokes = out["strokes"]
            got = clean_shape(dict(out, strokes=strokes[:1]))
            if got is not None:
                got["strokes"] = strokes
            return got
        return clean_shape(out)


def blend_order(near, far, got, n_pages):
    """An Add between step's Recolour got (clean) with its colour steps in order (user 2026-11-10: matching steps
    blend, one only one end has fades in / out, the order switches halfway where the ends differ): the nearer end's
    order, each step only the far end has put right after the step it follows there (first when none). near / far =
    (that end's clean Recolour or None, its note tool pages); n_pages = the step's own pages (none when the ends'
    pages differ: they switch off)."""
    from notes.recolour import PAGE, full_order, order_counts, tags_of, turns_of, with_order
    want = dict(order_counts(got), turned=len(turns_of(got)))
    want[PAGE] = n_pages

    def tags(end):
        rc, n = end
        o = full_order(rc, n)[0] if rc else []
        return [t for t in tags_of(o) if t[1] < want.get(t[0], 0)]
    out, far_tags = tags(near), tags(far)
    for p, t in enumerate(far_tags):
        if t in out:
            continue
        before = next((u for u in reversed(far_tags[:p]) if u in out), None)
        out.insert(out.index(before) + 1 if before else 0, t)
    return with_order(got, [k for k, _ in out])


def _full_cycle(c):
    """A Colours setting with Diagonal [0, 1] / Each key row False filled in where it has none (clean_cycle drops them
    again), so a step can blend one end's into the other's."""
    from notes.custom import cycle_effect
    c = cycle_effect(c)
    return dict(c, shift=c.get("shift", [0, 1]), rows=c.get("rows", False))


def mix(a, b, f):
    """Any two settings f of the way from a to b: numbers in between (whole numbers stay whole), the same lists /
    dicts number by number, anything else (or things that don't match) switches at the middle."""
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return a if f < 0.5 else b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        v = a + (b - a) * f
        return round(v) if isinstance(a, int) and isinstance(b, int) else v
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [mix(x, y, f) for x, y in zip(a, b)]
    if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
        return {k: mix(a[k], b[k], f) for k in a}
    return a if f < 0.5 else b


def _form(x):
    """x with every number as 0: two settings of the same form change into each other number by number."""
    if isinstance(x, bool) or x is None or isinstance(x, str):
        return x
    if isinstance(x, (int, float)):
        return 0
    if isinstance(x, list):
        return [_form(v) for v in x]
    if isinstance(x, dict):
        return {k: _form(v) for k, v in x.items()}
    return x


def alike(a, b):
    return json.dumps(_form(a), sort_keys=True) == json.dumps(_form(b), sort_keys=True)


def _no_trailing_vel(fx):
    """fx without the velocity lines drawn after its pages (the "vel" steps at its end)."""
    k = len(fx)
    while k and fx[k - 1].get("tool") == "vel":
        k -= 1
    return fx[:k]


def _env(sh):
    from notes.envelope import velocity_env
    return [[float(u), float(v)] for u, v in velocity_env(sh)]


def _velocity(a, b, f):
    if not (a.get("vel_env") or b.get("vel_env")):
        return {"vel0": a["vel0"] + (b["vel0"] - a["vel0"]) * f, "vel1": a["vel1"] + (b["vel1"] - a["vel1"]) * f}
    from notes.envelope import env_values
    ea, eb = _env(a), _env(b)
    us = sorted({round(u, 9) for u, _ in ea + eb})
    va, vb = env_values(ea, np.array(us)), env_values(eb, np.array(us))
    env = [[u, float(x + (y - x) * f)] for u, x, y in zip(us, va, vb)]
    return {"vel0": env[0][1], "vel1": env[-1][1], "vel_env": env}


def _grown(tm, key, share):
    """A copy of a tumour / pattern setting with its size (key) times share."""
    tm = json.loads(json.dumps(tm))
    tm[key] = tm[key] * share
    return tm


def _swap(x, y, f, key):
    """x shrinking to nothing by the middle step, then y growing from there (either may be None)."""
    if f < 0.5:
        return _grown(x, key, 1 - 2 * f) if x else None
    return _grown(y, key, 2 * f - 1) if y else None


TUMOUR_SAME = ("shape", "side", "wrap", "fit", "mirror")  # tumours that differ in these can't change into each other


def _tumour(a, b, f, rev):
    from notes.joined import reversed_tumour, shown_tumour
    ta, tb = shown_tumour(a), shown_tumour(b)
    ta = ta if ta and ta.get("on", True) else None
    tb = tb if tb and tb.get("on", True) else None
    if tb and rev:
        tb = reversed_tumour(tb)
    if ta and tb and all(ta.get(k) == tb.get(k) for k in TUMOUR_SAME) and alike(ta.get("graphs"), tb.get("graphs")):
        out = mix(ta, tb, f)
        out["seed"] = ta.get("seed", 1)
        return out
    return _swap(ta, tb, f, "size")


PATTERN_SAME = ("formula", "along", "loop", "preset", "sym", "mirror")
# (on the other side: shrinks to nothing, then grows on the other side, like a tumour: user)


def _pattern(a, b, f, rev):
    pa, pb = a.get("pattern"), b.get("pattern")
    if pb and rev:  # (the line runs the other way: the pattern stays on the same side, its graphs end to end)
        pb = dict(pb, mirror=not pb["mirror"])
        if pb.get("graphs"):
            pb["graphs"] = {key: [[1.0 - u, v] for u, v in reversed(g)] for key, g in pb["graphs"].items()}
    if pa and pb and all(pa.get(k) == pb.get(k) for k in PATTERN_SAME) and alike(pa["vars"], pb["vars"]):
        from notes.pattern import SOFT_DEFAULT
        flat = {}  # (Flatten / Softness blend too: a missing one = 0 / the shown 50, so both ends have them)
        if any(p.get(k) is not None for p in (pa, pb) for k in ("flatten", "soft")):
            flat = {k: [p.get(k, d) for p in (pa, pb)] for k, d in (("flatten", 0.0), ("soft", SOFT_DEFAULT))}
        out = mix(dict(pa, graphs=None, **{k: v[0] for k, v in flat.items()}),
                  dict(pb, graphs=None, **{k: v[1] for k, v in flat.items()}), f)
        if not out.get("flatten", 1):
            out.pop("flatten")
        graphs = _mix_graphs(pa.get("graphs"), pb.get("graphs"), f)
        if graphs:
            out["graphs"] = graphs
        else:
            out.pop("graphs", None)
        return out
    return _swap(pa, pb, f, "scale")


def _mix_graphs(ga, gb, f):
    """Two patterns' graphs (pattern.py) f of the way from ga to gb, point for point at every place either has a
    point (a number without a graph = flat 100 %); a sudden jump (two points at one place) stays a jump, the
    values just before and just after it blended apart. None when none are left."""
    from notes.tumour import clean_graph

    def sides(g, u):
        """g's value just before and just after u."""
        at = [v for w, v in g if abs(w - u) < 1e-9]
        if at:
            return at[0], at[-1]
        x = float(np.interp(u, [w for w, _ in g], [v for _, v in g]))
        return x, x
    ga, gb = ga or {}, gb or {}
    out = {}
    for key in sorted(set(ga) | set(gb)):
        a = ga.get(key) or [[0.0, 1.0], [1.0, 1.0]]
        b = gb.get(key) or [[0.0, 1.0], [1.0, 1.0]]
        pts = []
        for u in sorted({round(float(u), 9) for u, _ in a + b}):
            (a0, a1), (b0, b1) = sides(a, u), sides(b, u)
            before, after = a0 + (b0 - a0) * f, a1 + (b1 - a1) * f
            pts.append([u, float(before)])
            if abs(after - before) > 1e-12:
                pts.append([u, float(after)])
        g = clean_graph(pts)
        if g:
            out[key] = [list(q) for q in g]
    return out or None


def blend(a, b, f, rev=False):
    """The shape f of the way from shape a to shape b (0 = a, 1 = b; the points of b paired the other way round when
    rev). A plain shape (no "between"), cleaned like one read from a file."""
    out = Pair(a, b, rev).at(f)
    out.pop("own_name", None)
    return out


# ---------------------------------------------------------------- groups

def _plain(sh):
    """A step as compared for hand edits: without its group mark and its own name (a name changes no note: a
    renamed step stays a step; hunt 2026-11-30)."""
    return {k: v for k, v in sh.items() if k not in ("between", "own_name")}


def fingerprint(sh):
    return hashlib.md5(json.dumps(_plain(sh), sort_keys=True).encode()).hexdigest()[:16]


_PRINTS = {}  # id(step) -> (step, marshal bytes of it, its fingerprint): the steps of the last sync_groups


def step_print(sh, kept):
    """fingerprint(sh) of a step in the shape list, known by its bytes when nothing in it changed since the last
    sync_groups (marshal: exact, any change in place too; a 500-step drawn group wrote ~2.4 M points out as JSON at
    every edit). kept: this pass's own memory (the next one's _PRINTS)."""
    try:
        now = marshal.dumps(sh)
    except ValueError:
        return fingerprint(sh)
    got = _PRINTS.get(id(sh))
    sig = got[2] if got is not None and got[0] is sh and got[1] == now else fingerprint(sh)
    kept[id(sh)] = (sh, now, sig)
    return sig


VEL_KEYS = ("vel0", "vel1", "vel_env")


def _no_vel(sh):
    return {k: v for k, v in sh.items() if k not in VEL_KEYS and k != "between"}


def with_vel(step, vel):
    """A made step with a step's own velocity (one changed by hand, e.g. a velocity line drawn over the group: it
    stays a step, user)."""
    out = {k: v for k, v in step.items() if k != "vel_env"}
    out.update(json.loads(json.dumps(vel)))
    return out


def _no_own(sh):
    """sh without what a step may have of its own and stay a step: velocity, Sustain and Gate subtract."""
    return {k: v for k, v in _no_vel(sh).items() if k not in OWN}


OWN = {"sustain": "sus", "subtract": "sub", "extend": "ext"}  # a step's own settings -> their marks in sh["between"]


def with_sus(step, sus, key="sustain"):
    """A made step with a step's own Sustain (sustain.py; False = off) or Gate subtract (key "subtract"): changed on
    a step by hand keeps it a step, like its velocity."""
    out = {k: v for k, v in step.items() if k != key}
    if sus is not False:
        out[key] = json.loads(json.dumps(sus))
    return out


def with_own(step, b):
    """A made step with every own setting its mark in b (sh["between"]) holds."""
    for key, mark in OWN.items():
        if mark in b:
            step = with_sus(step, b[mark], key)
    if b.get("fxvel"):  # (velocity lines drawn on it after its pages: its own, like its velocity, sweep 69812094)
        from notes.fx import pages
        if pages(step.get("fx")):
            step = dict(step, fx=list(step["fx"]) + json.loads(json.dumps(b["fxvel"])))
            if b.get("ord"):
                step["order"] = list(b["ord"])
    return step


OWN_MARKS = ("sus", "sub", "ext", "fxvel", "ord")  # (every own mark kept in sh["between"])


def own_fx_vel(mine, want):
    """mine (a step as it is) = want (as made) but for velocity lines drawn after its pages (fx "vel" steps at the
    end, and the step order that put them there)? -> those vel steps, else None."""
    from notes.fx import pages
    fx = list(mine.get("fx") or [])
    k = len(fx)
    while k and fx[k - 1].get("tool") == "vel":
        k -= 1
    # (the step as made may end in velocity lines of its own already (its ends' trailing "vel" steps): only the ones
    # past those are drawn on it; sweep 206580853, every trailing one was taken and it became a key)
    wfx = list(want.get("fx") or [])
    if k < len(wfx) < len(fx) and close(fx[:len(wfx)], wfx):
        k = len(wfx)
    if k == len(fx) or not pages(fx[:k]):
        return None
    core = dict(mine, fx=fx[:k])
    core.pop("order", None)
    base = {key: v for key, v in want.items() if key != "order"}
    wk = len(wfx)
    while wk and wfx[wk - 1].get("tool") == "vel":
        wk -= 1
    if wk < len(wfx) == len(fx) and wk == k:  # (a line drawn over the one an end handed down REPLACED it, fx.
        base["fx"] = wfx[:wk]                 # with_velocity: the same steps but that line; sweep 192809668)
    if not close(_no_own(core), _no_own(base)):
        return None
    return fx[k:]


def _clean_vel(v):
    from notes.engine import clean_basics
    try:
        out = {k: x for k, x in clean_basics(v).items() if k in ("vel0", "vel1")}
        if v.get("vel_env"):
            out["vel_env"] = [[float(u), max(1.0, min(127.0, float(y)))] for u, y in v["vel_env"]]
        return out
    except (TypeError, ValueError, AttributeError):
        return None


def close(a, b, tol=1e-6):
    """a and b (shapes / settings) the same, numbers within tol."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= tol * max(1.0, abs(a), abs(b))
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(close(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(close(a[k], b[k], tol) for k in a)
    return a == b


def change_at(graph, u):
    """How far a step at place u has changed from the first shape (0) to the last (1)."""
    return float(np.interp(u, [p[0] for p in graph], [p[1] for p in graph]))


def anchors(shapes, gid):
    """[(place, shape)]: the first shape, the keys by place, the last shape."""
    got = [(0.0 if shapes[i]["between"]["role"] == "first" else 1.0 if shapes[i]["between"]["role"] == "last"
            else shapes[i]["between"]["at"], shapes[i]) for i in ordered(shapes, gid)
           if shapes[i]["between"]["role"] != "step"]
    return got


PUSH_REACH = 4.0  # a full push (pad at its edge) = the path leaving this many times the group's size per whole group
PUSH_FLOOR = (1.0, 12.0)  # (the group's size counts as at least 1 beat wide and 12 keys high: a flat group can still
# be pushed up / down)
PUSH_MOST = 4.0  # (the pad goes to 1; a small group stretched can need more: keep_pushes)


def push_of(sh):
    """A shape's push [x, y] (the pad's edge = 1 long; [0, 0] = none): which way and how hard the steps leave it."""
    return _clean_push((sh.get("between") or {}).get("push")) or [0.0, 0.0]


def _clean_push(p):
    """A push from a file made valid, or None when there is none."""
    try:
        x, y = float(p[0]), float(p[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)) or math.hypot(x, y) < 1e-9:
        return None
    n = math.hypot(x, y) / PUSH_MOST
    return [x / n, y / n] if n > 1 else [x, y]


def _size(marks):
    """How far a full push reaches, in beats and keys: the group's size (anchors' points) x PUSH_REACH."""
    pts = np.asarray([p for _, sh in marks for p in sh["pts"]], float).reshape(-1, 2)
    return np.maximum(pts.max(0) - pts.min(0), PUSH_FLOOR) * PUSH_REACH


def whole_groups(shapes, idx):
    """The groups all of whose shapes are among the shape numbers idx."""
    idx = set(idx)
    gids = {group_of(shapes[i]) for i in idx} - {None}
    return [g for g in sorted(gids) if set(members(shapes, g)) <= idx]


def push_sizes(shapes, gids):
    """{group: _size} before a whole-group flip / turn / stretch (keep_pushes)."""
    return {g: _size(anchors(shapes, g)) for g in gids}


def keep_pushes(shapes, sizes, fn):
    """After whole groups were flipped / turned / stretched: their pushes changed the same way (fn: a push's reach
    [beats, keys] -> the new one), so the steps still match what the group makes (else every step became a key,
    hunt 2026-10-08). sizes = push_sizes from before."""
    for g, old in sizes.items():
        marks = anchors(shapes, g)
        if not marks:
            continue
        new = _size(marks)
        for _, sh in marks:
            p = push_of(sh)
            if p != [0.0, 0.0]:
                v = fn(np.asarray(p) * old)
                p = _clean_push([float(v[0] / new[0]), float(v[1] / new[1])])
                if p:
                    sh["between"]["push"] = p
                else:
                    sh["between"].pop("push", None)


def _capped(extra, d, reach):
    """An extra speed over a part of length d, cut so it bends the path no further than reach (each axis: how far
    the shapes move over the key's two parts)."""
    lim = reach + 1e-9
    return np.clip(extra * d, -lim, lim) / d


def _h10(f):
    return f * f * f - 2 * f * f + f


def _h11(f):
    return f * f * f - f * f


class Steps:
    """A group's steps as its anchors (first shape, keys, last shape) and settings make them now: each pair of
    anchors written out once, not once per step (it was slow with many steps of long curves).

    Push (user): each anchor can push the steps a way (push_of); the steps then travel on a curve, not straight. The
    curve of every point is a Hermite curve whose speed at an anchor is its straight speed plus the push, so the
    pushes only move each step as a whole (a shift, worked out once per step): no pushes = exactly the straight
    steps. A key with a push (or every key, with "Smooth through keys" on) is gone through without a corner: the
    speeds on its two sides are made the same (their average) before the push is added."""

    def __init__(self, shapes, gid, s):
        self.marks, self.s, self.keys = anchors(shapes, gid), s, {}
        self.bends = self._bends()

    def _part(self, i):
        """Anchors i and i + 1: (the pair's key for made, the part's length in the graph's change)."""
        (u0, a), (u1, b) = self.marks[i], self.marks[i + 1]
        rev = self.s["rev"] and b["between"]["role"] == "last"
        # (a key runs the way the first shape does, like the steps it was made from: Reverse pairs the last shape
        # the other way round with the first shape AND with a key)
        k = (id(a), id(b), rev)
        graph = self.s["graph"]
        dy = change_at(graph, u1) - change_at(graph, u0)
        if k not in self.keys:  # (Turn by: the group's turn; with keys each part turns its share of it, by how much
            turn = self.s.get("turn")  # of the change it holds: a key stopped the turning, hunt 2026-11-25)
            if len(self.marks) > 2:
                total = turn if turn is not None else self._found()
                turn = total * dy if total else None
            self.keys[k] = json.dumps([_plain(a), _plain(b), bool(rev), turn], sort_keys=True)
        return self.keys[k], (dy if abs(dy) > 1e-12 else u1 - u0)

    def _found(self):
        """The angle Turn by finds by itself between the group's first and last shape (0 for lines)."""
        if not hasattr(self, "_found_at"):
            a, b = self.marks[0][1], self.marks[-1][1]
            self._found_at = 0.0
            if a["kind"] == "custom" or b["kind"] == "custom":
                self._found_at = _pair(json.dumps([_plain(a), _plain(b), False, None], sort_keys=True)).draw.found
        return self._found_at

    def _bends(self):
        """Each part's (extra speed leaving its first anchor, extra speed arriving at its last) as [x, y], or None
        when no part bends (the steps straight, as before pushes)."""
        marks = self.marks
        pushes = [push_of(sh) for _, sh in marks]
        smooth = self.s.get("smooth") and len(marks) > 2
        if not smooth and not any(p != [0.0, 0.0] for p in pushes):
            return None
        size = _size(marks)
        push = [np.asarray(p) * size for p in pushes]
        parts = [self._part(i) for i in range(len(marks) - 1)]
        moves = [_pair(key).d.mean(0) for key, _ in parts]  # (each part's move of the shape as a whole: its middle)
        out = [[push[i].copy(), push[i + 1].copy()] for i in range(len(parts))]
        for j in range(1, len(marks) - 1):  # (the keys)
            if not (smooth or pushes[j] != [0.0, 0.0]):
                continue
            d0, d1 = parts[j - 1][1], parts[j][1]
            if abs(d0 + d1) < 0.5 * (abs(d0) + abs(d1)) or abs(d0) < 1e-12 or abs(d1) < 1e-12:
                continue  # (the graph turning back at the key, or a part with no length: a corner)
            # (the speed through the key = the move over both parts / both parts' length, weighted by length: a short
            # part's huge speed no longer flings the steps on the other side far off, hunt 2026-10-08)
            mid = (moves[j - 1] + moves[j]) / (d0 + d1)
            reach = np.abs(moves[j - 1]) + np.abs(moves[j])
            out[j - 1][1] += _capped(mid - moves[j - 1] / d0, d0, reach)
            out[j][0] += _capped(mid - moves[j] / d1, d1, reach)
        return out

    def at(self, at):
        """(the step at place `at` between the anchors around it, its fingerprint): remembered, don't change it."""
        marks = self.marks
        lo = min(max([i for i in range(len(marks)) if marks[i][0] <= at] or [0]), len(marks) - 2)
        u0, u1 = marks[lo][0], marks[lo + 1][0]
        if u1 - u0 <= 1e-12:
            return made(self._part(lo)[0], 0.0)
        graph = self.s["graph"]
        y, y0, y1 = change_at(graph, at), change_at(graph, u0), change_at(graph, u1)
        f = (y - y0) / (y1 - y0) if abs(y1 - y0) > 1e-12 else (at - u0) / (u1 - u0)
        key, d = self._part(lo)
        step, sig = made(key, f)
        if self.bends is None:
            return step, sig
        e0, e1 = self.bends[lo]
        off = d * (_h10(f) * e0 + _h11(f) * e1)
        if not off.any():
            return step, sig
        step = dict(step, pts=(np.asarray(step["pts"], float) + off).tolist())
        return step, fingerprint(step)


_pairs = {}  # remembered Pairs: their two shapes + Reverse as JSON -> Pair


def _pair(key):
    pair = _pairs.get(key)
    if pair is None:
        if len(_pairs) > 64:
            _pairs.clear()
        a, b, rev, turn = json.loads(key)
        pair = _pairs[key] = Pair(a, b, rev, turn)
    return pair


def found_turn(shapes, gid):
    """(the angle Turn by finds by itself for the group's first and last shape, can it be typed): (None, False) when
    neither end is drawn (Turn by greyed). With keys each part turns its share (Steps._part)."""
    marks = anchors(shapes, gid)
    a, b = marks[0][1], marks[-1][1]
    if a["kind"] != "custom" and b["kind"] != "custom":
        return None, False
    key = json.dumps([_plain(a), _plain(b), False, None], sort_keys=True)
    return _pair(key).draw.found, True


def made(key, f):
    """(blend, its fingerprint) of the pair `key` (Steps.at) at f, remembered (dragging an end remakes every step at
    every mouse move)."""
    k = (key, round(f, 12))
    got = _made.get(k)
    if got is None:
        pair = _pair(key)
        if len(_made) > 4000:
            _made.clear()
        step = pair.at(f)
        step.pop("own_name", None)  # (steps never take an end's own name: the group's name is its first shape's)
        got = _made[k] = (step, fingerprint(step))
    return got


def unlink(shapes, gid):
    """The group's shapes become plain shapes."""
    for sh in shapes:
        if group_of(sh) == gid:
            del sh["between"]


def sync_groups(shapes):
    """Every group's steps remade from its first / last shape and keys, in place (the shapes keep their numbers). A
    step changed by hand becomes a key (only its velocity changed: it keeps that velocity and stays a step); a
    group missing its first or last shape is unlinked. True if anything changed."""
    global _PRINTS
    changed = False
    gids, kept = [], {}
    for sh in shapes:
        g = group_of(sh)
        if g and g not in gids:
            gids.append(g)
    for gid in gids:
        roles = [sh["between"]["role"] for sh in shapes if group_of(sh) == gid]
        if roles.count("first") != 1 or roles.count("last") != 1:
            unlink(shapes, gid)
            changed = True
            continue
        s = settings_of(shapes, gid)
        steps = [shapes[i] for i in ordered(shapes, gid) if shapes[i]["between"]["role"] == "step"]
        now = Steps(shapes, gid, s)
        prints = [step_print(sh, kept) for sh in steps]
        keyed = False
        for sh, sig in zip(steps, prints):  # changed by hand since it was made (not by moving the whole group)
            b = sh["between"]
            if not b.get("sig") or b["sig"] == sig:
                continue
            want = now.at(b["at"])[0]
            if b.get("vel"):
                want = with_vel(want, b["vel"])
            want = with_own(want, b)
            mine = _plain(sh)
            if close(mine, want):
                continue
            plain = with_own(now.at(b["at"])[0], {k: v for k, v in b.items() if k not in ("fxvel", "ord")})
            vels = own_fx_vel(mine, plain)
            if vels is not None:  # (a velocity line drawn on it after its pages: its own too, it stays a step)
                b["fxvel"] = json.loads(json.dumps(vels))
                if mine.get("order"):
                    b["ord"] = list(mine["order"])
                else:
                    b.pop("ord", None)
                mine = dict(mine, fx=[s for s in mine["fx"]][:len(mine["fx"]) - len(vels)])
                mine.pop("order", None)
                plain = {k: v for k, v in plain.items() if k != "order"}
                pfx = list(plain.get("fx") or [])
                if len(pfx) > len(mine["fx"]) and all(s.get("tool") == "vel" for s in pfx[len(mine["fx"]):]):
                    plain["fx"] = pfx[:len(mine["fx"])]  # (the line replaced the end's: sweep 192809668)
            if close(_no_own(mine), _no_own(want if vels is None else plain)):
                # (only its velocity / Sustain / Gate subtract: its own, user)
                if not close(mine, dict(_no_vel(mine), **{k: want[k] for k in VEL_KEYS if k in want})):
                    b["vel"] = {k: sh[k] for k in VEL_KEYS if k in sh}
                for key, mark in OWN.items():
                    if mine.get(key) != want.get(key):
                        b[mark] = json.loads(json.dumps(mine.get(key, False)))
                continue
            b["role"] = "key"
            for k in ("sig", "vel", *OWN_MARKS):
                b.pop(k, None)
            changed = keyed = True
        if keyed:
            now = Steps(shapes, gid, s)
        for sh, old in zip(steps, prints):
            b = sh["between"]
            if b["role"] != "step":
                continue
            new, sig = now.at(b["at"])
            if b.get("vel"):
                new = with_vel(new, b["vel"])
            new = with_own(new, b)
            if b.get("vel") or any(m in b for m in OWN_MARKS):
                sig = fingerprint(new)
            if b.get("sig") == sig and old == sig:
                continue
            own = sh.get("own_name")  # (a step's own name stays when it's remade)
            sh.clear()
            sh.update(json.loads(json.dumps(new)))
            if own:
                sh["own_name"] = own
            sh["between"] = dict({"id": gid, "role": "step", "at": b["at"], "sig": sig},
                                 **({"vel": b["vel"]} if b.get("vel") else {}),
                                 **{m: b[m] for m in OWN_MARKS if m in b})
            changed = True
    _PRINTS = kept
    return changed


def slots(n):
    """The places of n steps, from the first shape (0) to the last (1)."""
    return [i / (n + 1) for i in range(1, n + 1)]


def places(n, keys):
    """The places of the steps when n in-between shapes are wanted and some are keys (at their own places, in
    keys): the parts between the keys share the steps by their length, each part's steps evenly spread (user)."""
    ks = sorted(k for k in keys if 0 < k < 1)
    free = max(0, n - len(ks))
    edges = [0.0] + ks + [1.0]
    want = [free * (b - a) for a, b in zip(edges, edges[1:])]
    got = [math.floor(w + 1e-9) for w in want]
    for i in sorted(range(len(got)), key=lambda i: (got[i] - want[i], i))[:free - sum(got)]:
        got[i] += 1
    return [a + (b - a) * j / (c + 1) for a, b, c in zip(edges, edges[1:], got) for j in range(1, c + 1)]


def rebuild(shapes, gid, s, remake=None):
    """Settings s put on the group (on its first shape) and its steps made again: only remade from scratch when
    the step count changed (or remake): keys stay at their places, the steps spread between them (places);
    otherwise the steps there are stay (a deleted one stays gone, user). Returns the new shape list (new steps right
    after the first shape) and the numbers of the group's shapes in it."""
    first = first_of(shapes, gid)
    old = clean_settings(first["between"].get("set"))["steps"]
    first["between"]["set"] = clean_settings(s)
    s = first["between"]["set"]
    if remake is None:
        remake = s["steps"] != old
    if not remake:
        out = list(shapes)
        sync_groups(out)
        return out, ordered(out, gid)
    keys = [sh["between"]["at"] for sh in shapes if group_of(sh) == gid and sh["between"]["role"] == "key"]
    out = [sh for sh in shapes if not (group_of(sh) == gid and sh["between"]["role"] == "step")]
    at = next(i for i, sh in enumerate(out) if sh is first) + 1
    out[at:at] = [_blank(gid, u) for u in places(s["steps"], keys)]
    sync_groups(out)
    return out, ordered(out, gid)


def _blank(gid, at):
    """A step still to be made (sync_groups)."""
    return {"kind": "line", "pts": [[0, 0], [1, 1]], "between": {"id": gid, "role": "step", "at": at}}


def start_group(shapes, i, j, colours=15):
    """Shapes i and j become the first and last shape of a new group (the one starting earlier first; Reverse on
    when pairing the ends the other way round travels less; colours = turns, 16 with "Use channel 10"). Returns
    (new shape list, the group's id)."""
    a, b = shapes[i], shapes[j]
    if min(p[0] for p in b["pts"]) < min(p[0] for p in a["pts"]):
        a, b = b, a
    s = clean_settings({"colours": colours})
    s["rev"] = ends_cross(a, b)
    s["smooth"] = True
    gid = new_id()
    a["between"] = {"id": gid, "role": "first", "set": s}
    b["between"] = {"id": gid, "role": "last"}
    return rebuild(shapes, gid, s, remake=True)[0], gid


def ends_cross(a, b):
    """True when a's start is nearer b's end than b's start (pairing them the other way round travels less). A drawn
    shape: False (its pieces find their own way round, between_draw)."""
    if a["kind"] == "custom" or b["kind"] == "custom":
        return False
    a0, a1, b0, b1 = a["pts"][0], a["pts"][-1], b["pts"][0], b["pts"][-1]
    return math.dist(a0, b1) + math.dist(a1, b0) < math.dist(a0, b0) + math.dist(a1, b1) - 1e-9


def turns(shapes, laps=None):
    """Each shape's (group, colour turn) when its group gives each shape its own colour, else None. A shape with
    Colours on keeps its own Colours (user: Colours always comes first). laps: a list, filled with each shape's
    round of its group's colours (0 = the first time through; None = not a step of a group's colours: "New
    channels each Colours round")."""
    out = [None] * len(shapes)
    if laps is not None:
        laps[:] = [None] * len(shapes)
    done = set()
    for i, sh in enumerate(shapes):
        if "team" in sh and not sh.get("cycle"):  # (its group unlinked by Turn into plain notes: its turn kept, and
            out[i] = tuple(sh["team"][:2])  # its repeat when kept: a plain-notes shape keeps only its turn, hunt)
            if laps is not None and len(sh["team"]) > 2:
                laps[i] = sh["team"][2]
        gid = group_of(sh)
        if not gid or gid in done:
            continue
        done.add(gid)
        n = settings_of(shapes, gid)["colours"]
        if n:
            for k, i in enumerate(ordered(shapes, gid)):
                if not shapes[i].get("cycle"):
                    out[i] = (gid, k % n)
                    if laps is not None:  # (one colour never repeats, hunt)
                        laps[i] = k // n if n > 1 else 0
    return out


def copied(shapes, start=0):
    """shapes[start:] are copies (pasted / duplicated): a group copied with its first and last shape stays a group
    (a new one; copied without any of its steps: they're made again, added at the end); otherwise the copies are
    plain shapes (user)."""
    copies = shapes[start:]
    for sh in copies:  # (a kept colour turn: the shape's own, not its copies')
        sh.pop("team", None)
    gids = {group_of(sh) for sh in copies} - {None}
    count = len(shapes)
    for gid in sorted(gids):
        roles = [sh["between"]["role"] for sh in copies if group_of(sh) == gid]
        if "first" in roles and "last" in roles:
            fresh = new_id()
            for sh in copies:
                if group_of(sh) == gid:
                    sh["between"]["id"] = fresh
            if "step" not in roles:  # (keys copied without steps too: the steps spread between them, hunt 2026-10-08)
                keys = [sh["between"]["at"] for sh in copies if group_of(sh) == fresh and sh["between"]["role"] == "key"]
                shapes += [_blank(fresh, u) for u in places(settings_of(copies, fresh)["steps"], keys)]
        else:
            for sh in copies:
                if group_of(sh) == gid:
                    del sh["between"]
    if len(shapes) > count:
        sync_groups(shapes)
