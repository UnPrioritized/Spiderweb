"""Change visual time signature (user 2026-11-12; plan: PLAN.md / dev/data/rebar-status.md): a stretch of whole bars
gets a new time signature, each old bar becoming ONE new bar. Its notes stretch in beats and its tempo scales by
the same amount, so it SOUNDS EXACTLY THE SAME; the old signature + old tempo come back after it and everything
after moves along. Only the bar lines change.

Factor of a bar = new bar length / old bar length in quarter notes (4/4 at 100 BPM -> 6/4 = x1.5 = 150 BPM).
Mixed signatures inside = each old bar its own factor (user 2026-11-12: 4/4 x1.5, 3/4 x2 for 6/4).

This file is the maths only (no window): plan() works out the bars and the beat map, tempo_of() the new tempo line
(points, catch-ups, signatures, key signatures), map_beats / map_ticks move times. A catch-up or Keep timing part
that crosses the stretch's edge (or a change of factor inside it) can't keep its sound: refused (user 2026-11-12),
tempo_of returns {"why": code, "at": beat}."""

import bisect
import copy
import math

import numpy as np

from notes import meter, tempo as T

EPS = 1e-9
WHY = ("catch", "keep", "limit", "empty")  # refusal codes: catch-up or Keep timing across an edge, BPM out of range,
# nothing to change


def heard(tempo, base, ppq, end):
    """never None: a song with no tempo points plays the start BPM (user 2026-11-12)"""
    from notes.tempo_file import heard_tempo
    return heard_tempo(tempo, base, ppq, end) or [(0, round(60_000_000 / base))]


def grow(sigs, lo, hi):
    """(a, b) beats: lo..hi grown out to whole bars; an empty box = its bar"""
    lo, hi = max(0.0, min(lo, hi)), max(0.0, max(lo, hi))
    a = meter.bar_line(sigs, lo)
    b = meter.bar_line(sigs, hi, after=True)
    if b <= a + EPS:
        b = meter.bar_line(sigs, a + EPS, after=True)
    return a, b


def old_bars(sigs, a, b):
    """[(start, end)] of the old bars from a to b; a short bar cut by a signature is its own bar"""
    starts = [x for x, _ in meter.bar_lines(sigs, a - EPS, b - EPS)]
    starts = [x for x in starts if a - EPS <= x < b - EPS]
    if not starts or abs(starts[0] - a) > EPS:
        starts.insert(0, a)
    return [(s, starts[i + 1] if i + 1 < len(starts) else b) for i, s in enumerate(starts)]


def plan(sigs, lo, hi, top, bottom):
    """The change worked out: a, b = old stretch (whole bars); new_b = its new end; shift = beats everything after moves
    runs = (old a, old b, new a, new b, factor), same-factor bars joined; bars = (first, last) from 0; count; sig;
    factors"""
    a, b = grow(sigs, lo, hi)
    n = meter.bar_len(top, bottom)
    bars = old_bars(sigs, a, b)
    runs, at, factors = [], a, []
    for s, e in bars:
        f = n / (e - s)
        factors.append(f)
        if runs and abs(runs[-1][4] - f) <= EPS * f:
            r = runs[-1]
            runs[-1] = (r[0], e, r[2], at + n, r[4])
        else:
            runs.append((s, e, at, at + n, f))
        at += n
    first = meter.where(sigs, a + EPS)[0]
    return {"a": a, "b": b, "new_b": at, "shift": at - b, "runs": runs, "bars": (first, first + len(bars) - 1),
            "count": len(bars), "sig": [int(top), int(bottom)], "factors": factors}


def _edges(pl):
    return [r[0] for r in pl["runs"]] + [pl["b"]]


def factor_at(pl, x, side=1):
    """factor at beat x (side 1: just after, -1: just before); 1 outside the stretch"""
    y = x + side * EPS * 10
    if not pl["a"] <= y < pl["b"]:
        return 1.0
    return pl["runs"][_run(pl, y)][4]


def _run(pl, x):
    """index of the run holding beat x, found by bisect"""
    if "starts" not in pl:
        pl["starts"] = [r[0] - EPS for r in pl["runs"]]
    return max(0, bisect.bisect_right(pl["starts"], x) - 1)


def map_beat(pl, x):
    """old beat -> new beat; exact on the runs' edges"""
    if x < pl["a"] - EPS:
        return x
    if x >= pl["b"] - EPS:
        return pl["new_b"] + (x - pl["b"]) if abs(x - pl["b"]) > EPS else pl["new_b"]
    oa, ob, na, nb, f = pl["runs"][_run(pl, x)]
    return na if abs(x - oa) <= EPS else na + (x - oa) * f


def map_beats(pl, xs):
    """map_beat over an array of beats (NumPy, for many notes)"""
    xs = np.asarray(xs, float)
    out = xs.copy()
    after = xs >= pl["b"] - EPS
    out[after] = xs[after] + pl["shift"]
    on = (xs >= pl["a"] - EPS) & ~after
    if on.any():  # bisect: a scan of all runs per note is too slow
        oa, na, f = (np.array([r[k] for r in pl["runs"]], float) for k in (0, 2, 4))
        i = np.maximum(np.searchsorted(oa - EPS, xs[on], "right") - 1, 0)
        out[on] = na[i] + (xs[on] - oa[i]) * f[i]
    return out


def map_ticks(pl, ticks, ppq):
    """old ticks -> new ticks; before the stretch unchanged, after it shifted by the ticks it grew"""
    t = np.asarray(ticks, np.int64)
    # one pass: each piece's start, new start and factor
    b_t = round(pl["b"] * ppq)
    starts = np.array([-2 ** 62] + [round(r[0] * ppq) for r in pl["runs"]] + [b_t], np.int64)
    new0 = np.array([-2 ** 62] + [round(r[2] * ppq) for r in pl["runs"]] + [round(pl["new_b"] * ppq)], np.int64)
    f = np.array([1.0] + [r[4] for r in pl["runs"]] + [1.0])
    i = np.searchsorted(starts, t, "right") - 1
    d = t - starts[i]
    out = new0[i] + np.where(f[i] == 1.0, d, np.rint(d * f[i]).astype(np.int64))
    snd = pl.get("sound")
    if snd:  # ramps whose steps can't stay on whole ticks: placed by when they sound
        from notes.tempo_file import seconds_at, ticks_at
        on = np.zeros(t.shape, bool)
        for lo, hi in pl["sound_spans"]:
            on |= (t >= lo) & (t < hi)
        if on.any():
            out = np.array(out, np.int64, ndmin=1) if np.ndim(out) == 0 else out
            tt = np.atleast_1d(t)
            o = np.atleast_1d(on)
            out[o] = np.rint(ticks_at(snd[1], ppq, seconds_at(snd[0], ppq, tt[o].astype(float)))).astype(np.int64)
    dm = pl.get("dense_map")
    if dm:  # notes too close for one tick each get their own (dense_fix)
        out = np.array(out, np.int64, ndmin=1) if np.ndim(out) == 0 else out
        keys, vals = dm
        tt = np.atleast_1d(t)
        i = np.minimum(np.searchsorted(keys, tt), len(keys) - 1)
        hit = keys[i] == tt
        out[hit] = vals[i[hit]]
    return int(np.atleast_1d(out)[0]) if np.ndim(ticks) == 0 else out


def _inside_run(pl, lo, hi):
    """lo..hi lies inside one run (same factor throughout)"""
    if not pl["a"] - EPS <= lo < pl["b"] + EPS:
        return False
    return hi <= pl["runs"][_run(pl, lo)][1] + EPS


def _run_end(pl, x):
    """end of the run beat x is in"""
    return pl["runs"][_run(pl, x)][1]


def check(tempo, base, pl):
    """None if every catch-up and Keep timing part keeps its sound. A catch-up lies wholly before or after the stretch,
    or inside one run short of its end (past it the next run's tempo is read); Keep timing alike, not on a run's first
    beat."""
    a, b = pl["a"], pl["b"]
    for st in T.stretches(tempo, base):
        if st["end"] is None:
            continue
        lo, end = st["from"], st["end"]
        read = st["read"] if st["read"] is not None else end
        hi = max(end, read, st["line"])
        if hi < a - EPS or (abs(hi - a) <= EPS and read < a - EPS):
            continue
        if lo >= b - EPS:
            continue
        if _inside_run(pl, lo, hi) and read < _run_end(pl, lo) - EPS:
            continue
        return {"why": "catch", "at": st["line"]}
    pts = tempo["points"]
    for i in T.keep_points(pts):
        lo = pts[i][0]
        hi = pts[i + 1][0] if i + 1 < len(pts) else math.inf
        if hi <= a + EPS or lo > b + EPS:
            continue
        if lo < b - EPS:  # user 2026-11-14: Keep timing and a time signature change never share bars
            return {"why": "keep_in", "at": max(lo, a)}  # even a part wholly inside a run that keeps its sound
        return {"why": "keep", "at": lo}
    return None


def _pair(pts, x, beats):
    """At beat x: the arrival and leaving points (a pair on one beat), so each side scales on its own"""
    on = T.on_beat(pts, x, beats)
    if len(on) >= 2:
        return pts[on[0]], pts[on[-1]]
    p = pts[on[0]]
    arrive = [p[0], p[1], "hold", "", "lin", False, list(T.BEND)]
    pts.insert(on[0], arrive)
    beats.insert(on[0], p[0])
    return arrive, p


def _scale_heard(p, pl):
    h = T.heard_of(p)
    if not h:
        return
    hl = h["line"]
    hb = [q[0] for q in hl]
    for x in _edges(pl):
        if hl and hb[0] < x:  # cut at the edges; before its first point it reads the part's
            T.split_at(hl, x, hl[0][1], hb)
    for q in hl:
        q[1] = T.clamp_bpm(q[1] * factor_at(pl, q[0]))
        q[0] = map_beat(pl, q[0])
    if "end" in h:
        h["end"] = T.clamp_bpm(h["end"] * factor_at(pl, p[0]))


def tempo_of(tempo, base, pl, ppq=None):
    """The new tempo line (a copy) or {"why", "at"} if the sound can't be kept. base = project BPM before the first
    point; ppq = the file's ticks, for nudge"""
    out = _tempo_of(tempo, base, pl, ppq)
    if ppq and "why" not in out:
        if pl.get("sound_spans") or pl.get("off_ticks"):  # stretched steps on whole ticks already end in time
            nudge(tempo, out, base, ppq, pl)  # only sound-placed ramps and off-tick points need it
        _sound_map(tempo, out, base, ppq, pl)
    return out


NUDGE_ROUNDS = 8  # each round scales every run's tempo by how far its bars' end is still off
NUDGE_TICKS = 0.25  # off by less than this share of a tick: left alone


def nudge(old, new, base, ppq, pl):
    """Scales the runs' tempo a hair each so every run's bars end exactly when they did (plan section 1). Curved parts
    step from their own start, so cut glides shift their reads; the first run and the part after the bars take up the
    difference. Returns how many were nudged."""
    from notes.tempo_file import seconds_at
    pts = new["points"]
    shift_t = round(pl["new_b"] * ppq) - round(pl["b"] * ppq)
    # parts: each piece's ticks and the points it scales
    parts, beats = [], [p[0] for p in pts]
    for oa, ob, na, nb, f in pl["runs"]:  # runs cut at tempo points, which may land between two ticks
        ta, tn, te = round(oa * ppq), round(na * ppq), round(nb * ppq)
        lo, hi = bisect.bisect_right(beats, na + EPS), bisect.bisect_left(beats, nb - EPS)
        cuts = sorted({T.beat_tick(pts[i][0], ppq) for i in range(lo, hi)} - {tn, te})
        edges = [tn] + [c for c in cuts if tn < c < te] + [te]
        owned = _owned(pts, beats, na, nb)
        run = []
        for n0, n1 in zip(edges, edges[1:]):
            own = [i for i in owned if T.beat_tick(pts[i][0], ppq) == n0 and (
                i + 1 >= len(pts) or abs(pts[i + 1][0] - pts[i][0]) > EPS)]  # the point leaving its start
            if n1 == te:  # last piece: also the point arriving at the end
                own += [i for i in owned if T.beat_tick(pts[i][0], ppq) == te and i not in own
                        and i + 1 < len(pts) and abs(pts[i + 1][0] - pts[i][0]) <= EPS]
            # a curve running into the next piece's point: scaled as one piece so its ends move alike
            if run and run[-1][3] and _bends_into(pts, run[-1][3][0]):
                run[-1][0], run[-1][2], run[-1][3] = ta + (n1 - tn) / f, n1, run[-1][3] + own
                run[-1][5] = True
            else:
                run.append([ta + (n1 - tn) / f, n0, n1, own, ta + (n0 - tn) / f, False])
        parts += run
    nb = pl["new_b"]
    after = [i for i, p in enumerate(pts) if p[0] > nb + EPS]
    if after:  # part after the bars: the point leaving the end, up to the next point
        nxt = pts[after[0]][0]
        leave = [i for i, p in enumerate(pts) if abs(p[0] - nb) <= EPS][-1:]
        if leave:
            t1 = round(nxt * ppq)
            parts.append([t1 - shift_t, round(nb * ppq), t1, leave, round(pl["b"] * ppq), False])
    if not parts:
        return 0
    caught = [(T.beat_tick(st["from"], ppq), T.beat_tick(st["end"], ppq)) for st in T.stretches(new, base)
              if st["end"] is not None]  # catch-up stretches are worked out to the tick, never nudged
    for p in parts:
        if any(lo < p[2] and p[1] < hi for lo, hi in caught):
            p[3] = []
    spans = pl.get("sound_spans") or []  # a curve placed by sound scales with the piece after it;
    for p in parts:  # that piece's notes are placed by sound too (its start moves with the curve)
        if p[5] and any(lo < p[0] and p[4] < hi for lo, hi in spans):
            spans.append((int(math.floor(p[4])), int(math.ceil(p[0]))))
    pl["sound_spans"] = spans
    end_o, end_n = int(max(p[0] for p in parts)) + 2, max(p[2] for p in parts) + 1
    ro = heard(old, base, ppq, end_o)
    want = seconds_at(ro, ppq, np.array([p[0] for p in parts], float)).tolist()  # when each part must end: the old
    # music's second at that place
    n0s = np.array([p[1] for p in parts], np.int64)
    n1s = np.array([p[2] for p in parts], np.int64)
    nudged, last_worst = set(), math.inf
    for _ in range(NUDGE_ROUNDS):  # all pieces once a round, in order; each makes up only what earlier pieces leave
        rn = heard(new, base, ppq, end_n)  # a piece's points scale up or down together
        s0, s1, s1b, s1a = (seconds_at(rn, ppq, x).tolist() for x in (n0s, n1s, n1s - 1, n1s + 1))
        tick = min(min(a - b, c - a) for a, b, c in zip(s1, s1b, s1a))  # shortest tick at any piece's end
        moves, gained = [], 0.0  # so the music after doesn't drift
        for k, (o1, n0, n1, own, *_) in enumerate(parts):
            got, need = s1[k] - s0[k], want[k] - (s0[k] + gained)
            if abs(got - need) > NUDGE_TICKS * tick and own and need > 0:
                s = min(2.0, max(0.5, got / need))  # a nudge is a hair: capped at 0.5 to 2 times
                moves.append((k, s))
                gained += got / s - got
        worst = max((abs(s1[k] - want[k]) for k in range(len(parts))), default=0.0)
        if not moves or worst >= last_worst:  # stop when settled or no better than last round
            break
        last_worst = worst
        for k, s in moves:
            for i in parts[k][3]:
                pts[i][1] = T.clamp_bpm(pts[i][1] * s)
            nudged.add(k)
    return len(nudged)


def _bends_into(pts, i):
    """True if point i is a curve running into the next part (no jump): scaling one alone would bend it"""
    return (i + 2 < len(pts) and pts[i][2] != "hold" and pts[i][1] != pts[i + 1][1]
            and abs(pts[i + 2][0] - pts[i + 1][0]) > EPS)


def _owned(pts, beats, na, nb):
    """Indexes of a run's own points: inside it, the one leaving its start, the one arriving at its end"""
    lo, hi = bisect.bisect_left(beats, na - EPS), bisect.bisect_right(beats, nb + EPS)
    out = []
    for i in range(lo, hi):
        b = pts[i][0]
        last_on = i + 1 >= len(pts) or abs(pts[i + 1][0] - b) > EPS
        first_on = i == 0 or abs(pts[i - 1][0] - b) > EPS
        if na + EPS < b < nb - EPS or abs(b - na) <= EPS and last_on or abs(b - nb) <= EPS and first_on \
                and not last_on:
            out.append(i)
    return out

def _tempo_of(tempo, base, pl, ppq=None):
    why = check(tempo, base, pl)
    if why:
        return why
    out = copy.deepcopy(tempo)
    pts = out["points"]
    beats = [p[0] for p in pts]
    edges = _edges(pl)
    own_old, every = None, tempo.get("every", T.EVERY)  # ramps' own Intervals live in their points (T.step_of)
    sound = []  # old tick spans placed by sound: ramps whose steps can't stay on whole ticks
    if ppq:
        for x in edges:  # a ramp cut by an edge is cut on its own steps, so each piece keeps them
            _grid_cut(out, x, base, ppq, own_old, every, sound, tempo)
        beats[:] = [p[0] for p in pts]
    for x in edges:  # cut the line at each edge (it looks the same)
        T.split_at(pts, x, base, beats)
    arrivals = []
    for x in edges:
        fl, fr = factor_at(pl, x, -1), factor_at(pl, x, 1)
        if abs(fl - fr) > EPS:
            arrive, leave = _pair(pts, x, beats)
            arrivals.append(arrive)
            arrive[1] *= fl
            leave[1] *= fr
            arrive[0] = leave[0] = x
    was = {id(p): p[0] for p in pts}  # each point's old beat, for the ramps' Intervals below
    on_edge = {id(p) for x in edges for i in T.on_beat(pts, x, beats) for p in (pts[i],)}
    for p in pts:
        if id(p) not in on_edge:
            p[1] *= factor_at(pl, p[0])
    for p in pts:
        _scale_heard(p, pl)
        p[0] = map_beat(pl, p[0])
    place = {id(p): i for i, p in enumerate(pts)} if arrivals else {}
    for arrive in arrivals:  # a curved part arriving at its own BPM is held flat, so the arrival can go
        k = place[id(arrive)]  # and it never glides on to the leaving point
        prev = pts[k - 1] if k > 0 else None
        if prev is not None and prev[2] != "hold" and abs(prev[1] - arrive[1]) <= 1e-12 * arrive[1]:
            prev[2] = "hold"
    T.drop_loose(pts)
    for p in pts:  # only BPMs that play (an edge's arrival copy nothing glides into is gone by now)
        if not T.MIN_BPM - 1e-9 <= p[1] <= T.MAX_BPM:
            return {"why": "limit", "at": was.get(id(p), p[0])}  # the old beat, as the bars are now
        p[1] = T.clamp_bpm(p[1])
    if ppq:
        _own_steps(out, pl, ppq, was, own_old, every, sound, tempo)
        for st in T.stretches(tempo, base):  # a catch-up inside is worked out by its own time, not stretched,
            if st["end"] is not None and pl["a"] - EPS <= st["line"] < pl["b"] - EPS:  # so it goes by sound
                sound.append((T.beat_tick(st["line"], ppq), T.beat_tick(st["end"], ppq)))
    pl["sound_spans"] = sound
    for c in out["catch"]:
        c[0] = map_beat(pl, c[0])
        for k in (3, 4):
            v = T.catch_get(c, k)
            if v is not None:
                T.catch_set(c, k, map_beat(pl, v))
    out["sigs"] = sigs_of(tempo, pl)
    out["keysigs"] = [[map_beat(pl, m[0]), *m[1:]] for m in tempo.get("keysigs") or []]
    # every catch-up's stretch must be the old one moved (edge points can end one or move its start)
    for o, n in zip(T.stretches(tempo, base), T.stretches(out, base)):
        for k in ("from", "line", "end", "read"):
            if (o[k] is None) != (n[k] is None) or (o[k] is not None and abs(map_beat(pl, o[k]) - n[k]) > 1e-6):
                return {"why": "catch", "at": n["line"]}
    return out


_BEATS = {}  # cache: old points' id -> (points, beats), once per change


def _orig_beats(tempo):
    pts = tempo["points"]
    got = _BEATS.get(id(pts))
    if got is None or got[0] is not pts or len(got[1]) != len(pts):
        _BEATS.clear()
        got = _BEATS[id(pts)] = (pts, [p[0] for p in pts])
    return got[1]


def _steps_of(tempo, beat, ppq, own, every):
    """(Interval, tick its steps count from) of the original part holding old beat `beat`; cut pieces keep their ramp's
    steps"""
    pts, beats = tempo["points"], _orig_beats(tempo)
    i = max(0, bisect.bisect_right(beats, beat + EPS) - 1)
    while i > 0 and abs(pts[i - 1][0] - pts[i][0]) <= EPS and pts[i][0] > beat - EPS:
        i -= 1
    if not pts:
        return every, None
    j = i  # Interval comes from the last point on that beat
    while j + 1 < len(pts) and abs(pts[j + 1][0] - pts[i][0]) <= EPS:
        j += 1
    e, off = T.step_of(pts[j], every)
    return e, T.beat_tick(pts[i][0], ppq) + off


def _grid_cut(out, x, base, ppq, own, every, sound, tempo):
    """Cuts the old line at edge x so a ramp crossing or ending on x keeps its steps: the step running at x is HELD up
    to x (user 2026-11-12: ramps keep their old staircase, stretched), so the piece before x ends on its own steps and
    the piece after carries on from the next step. A ramp ending at a jump can't be cut so: its span goes to sound."""
    pts = out["points"]
    beats = [p[0] for p in pts]
    i = bisect.bisect_left(beats, x - EPS) - 1
    if i < 0 or i + 1 >= len(pts):
        return
    p, q = pts[i], pts[i + 1]
    if p[2] == "hold" or p[1] == q[1] or q[0] < x - EPS:
        return
    inside = q[0] > x + EPS
    if not inside and T.to_jump(pts, i):  # ends at a jump: kept whole
        return
    x_t, q0 = round(x * ppq), T.beat_tick(q[0], ppq)
    if T.to_jump(pts, i):
        sound.append((T.beat_tick(p[0], ppq), q0))
        return
    e, origin = _steps_of(tempo, p[0], ppq, own, every)
    p0 = T.beat_tick(p[0], ppq)
    g_prev = origin + (x_t - 1 - origin) // e * e  # the step running at x starts here
    g_next = origin + -(-(x_t - origin) // e) * e  # next step at or after x
    if g_prev < p0:  # first step held from the piece's start
        g_prev = p0
    # all cuts first, on the curve as it is
    gp = T.split_at(pts, g_prev / ppq, base)
    xp = T.split_at(pts, x, base) if inside else None
    if inside and x_t < g_next < q0:
        T.split_at(pts, g_next / ppq, base)
    value = float(T.drawn_bpm({"points": tempo["points"]}, base, [max(g_prev, origin) / ppq])[0])  # BPM of the old step
    gp[1], gp[2] = value, "hold"
    if xp is not None and g_next > x_t:
        xp[1], xp[2] = value, "hold"


def _own_steps(out, pl, ppq, was, own, every, sound, tempo):
    """Each ramp's own staircase after the change. Inside a run: Interval x factor from the moved first step (24 -> 36
    at x1.5) when whole ticks; else whole-tick steps and its span goes to sound. Outside: old staircase moved along."""
    pts = out["points"]
    starts = [r[0] for r in pl["runs"]]
    shift_t = round(pl["new_b"] * ppq) - round(pl["b"] * ppq)
    pl["off_ticks"] = False  # a tempo change between two ticks: bar ends need the nudge
    for p in pts:
        ob = was.get(id(p))
        if ob is not None and pl["a"] - EPS <= ob <= pl["b"] + EPS:
            oa, _, na, _, f = pl["runs"][max(0, bisect.bisect_right(starts, ob + EPS) - 1)]
            want = round(na * ppq) + (T.beat_tick(ob, ppq) - round(oa * ppq)) * f
            if abs(want - round(want)) > 1e-6:
                pl["off_ticks"] = True
                break
    for i, p in enumerate(pts[:-1]):
        q = pts[i + 1]
        if p[2] == "hold" or p[1] == q[1] or id(p) not in was:
            continue
        ob = was[id(p)]
        e, origin = _steps_of(tempo, ob, ppq, own, every)
        first = T.beat_tick(p[0], ppq)
        if pl["a"] - EPS <= ob < pl["b"] - EPS:
            oa, _, na, _, f = pl["runs"][max(0, bisect.bisect_right(starts, ob + EPS) - 1)]
            new_origin = round(na * ppq) + (origin - round(oa * ppq)) * f
            step = e * f
            p_old = T.beat_tick(ob, ppq)
            want = round(na * ppq) + (p_old - round(oa * ppq)) * f
            if (abs(step - round(step)) < 1e-6 and step >= 1 and abs(new_origin - round(new_origin)) < 1e-6
                    and abs(want - first) < 1e-6):
                step, new_origin = int(round(step)), int(round(new_origin))
            else:  # steps can't stretch to whole ticks: whole-tick steps from its own start, notes by sound
                sound.append((p_old, T.beat_tick(was[id(q)], ppq) if id(q) in was else p_old))
                step, new_origin = e, first
        else:
            step, new_origin = e, origin + (shift_t if ob >= pl["b"] - EPS else 0)
        if step != every or new_origin != first or T.own_step(p) is not None:
            T.set_step(p, step, new_origin - first)

def dense_spots(pl, ticks, ppq):
    """Old note ticks the change brings under a tick apart: [[old ticks], ...]; a note pushed on by the one before joins
    its group (4 notes over 3 new ticks = one group of 4)."""
    ticks = np.unique(np.asarray(ticks, np.int64))
    if len(ticks) < 2:
        return []
    new = np.asarray(map_ticks(dict(pl, dense_map=None), ticks, ppq))
    # all at once: tick = k + running max of (new - k); a per-note loop was most of a squeeze on dense MIDI
    k = np.arange(len(new))
    took = k + np.maximum.accumulate(new - k)
    pushed = np.zeros(len(new), bool)
    pushed[1:] = new[1:] <= took[:-1]
    if not pushed.any():
        return []
    edge = np.diff(pushed.astype(np.int8))
    starts = np.flatnonzero(edge == 1) + 1  # each run of pushed notes, plus the note before it
    ends = np.flatnonzero(edge == -1) + 1
    if len(ends) < len(starts):
        ends = np.append(ends, len(new))
    old = ticks.tolist()
    return [old[s - 1:e] for s, e in zip(starts.tolist(), ends.tolist())]

def dense_fix(old, new, base, ppq, pl, ticks):
    """Gives each note under a tick apart its own tick, with short BPM changes there (user 2026-11-12: Keep timing's
    dense way). Each held BPM lasts the old gap; one more up to the next note or bars' end takes the rest. Edits new in
    place; pl["dense_map"] = (old, new ticks). A spot with no room stays rounded. Returns notes given a tick."""
    from notes.tempo_file import seconds_at
    groups = dense_spots(pl, ticks, ppq)
    if not groups:
        pl["dense_map"] = None
        return 0
    allt = np.unique(np.asarray(ticks, np.int64))
    pts = new["points"]
    pt_ticks = sorted(T.beat_tick(p[0], ppq) for p in pts)
    b_t = round(pl["new_b"] * ppq)
    ro = heard(old, base, ppq, int(allt.max()) + 2)
    rn = heard(new, base, ppq, int(map_ticks(pl, int(allt.max()), ppq)) + ppq)
    keys, vals, puts, done = [], [], [], 0
    firsts = map_ticks(pl, np.array([g[0] for g in groups], np.int64), ppq)  # every spot's reads at once
    nexts = np.searchsorted(allt, [g[-1] for g in groups], "right")  # one read per spot was too slow
    nxt_new = map_ticks(pl, allt[np.minimum(nexts, len(allt) - 1)], ppq)
    ends = []
    for k, g in enumerate(groups):
        n0 = int(firsts[k])
        j = bisect.bisect_right(pt_ticks, n0)  # next tempo point after it (bisect)
        ends.append(min([b_t] + ([int(nxt_new[k])] if nexts[k] < len(allt) else []) + pt_ticks[j:j + 1]))
    flat = np.concatenate([np.array(g, float) for g in groups])
    so_all = seconds_at(ro, ppq, flat)
    sn0, snr = seconds_at(rn, ppq, firsts.astype(float)), seconds_at(rn, ppq, np.array(ends, float))
    at = 0
    for k, g in enumerate(groups):
        so, at = so_all[at:at + len(g)], at + len(g)
        n0, r = int(firsts[k]), ends[k]
        last = n0 + len(g) - 1
        if r - last < 1:  # no room before what comes next (note, tempo point or bar end): left rounded
            continue
        total = snr[k] - sn0[k]  # total time kept, so everything after stays
        gaps = np.diff(so)
        rest = total - gaps.sum()
        if rest <= 0 or (gaps <= 0).any():
            continue
        bpms = [60.0 / (d * ppq) for d in gaps] + [60.0 * (r - last) / (rest * ppq)]
        if not all(T.MIN_BPM <= v <= T.MAX_BPM for v in bpms):
            continue
        puts.append((n0, bpms, r))
        keys += g
        vals += list(range(n0, n0 + len(g)))
        done += len(g)
    beats = [p[0] for p in pts]
    # spots between held tempos (the usual case): points made at once, merged in one pass; cutting per spot is too slow
    adds, hard, sets = [], [], []  # hard: a curve runs into or through the spot; sets: points already taking a BPM
    # (applied after every read)
    for n0, bpms, r in puts:
        i0 = bisect.bisect_left(beats, n0 / ppq - EPS) - 1  # part running into the spot
        ir = bisect.bisect_right(beats, r / ppq + EPS) - 1  # part holding its end
        on_r = ir >= 0 and abs(beats[ir] - r / ppq) <= EPS
        if _curved(pts, i0) or (not on_r and _curved(pts, ir)):
            hard.append((n0, bpms, r))
            continue
        if not on_r:
            src = pts[ir] if ir >= 0 else None
            adds.append([r / ppq, src[1] if src else base] + (copy.deepcopy(src[2:]) if src else
                                                              ["hold", "", "lin", False, list(T.BEND)]))
        for j, v in enumerate(bpms):
            b = (n0 + j) / ppq
            on = T.on_beat(pts, b, beats)
            if on:  # a point there already takes the BPM
                sets.append((on[-1], T.clamp_bpm(v)))
            else:
                adds.append([b, T.clamp_bpm(v), "hold", "", "lin", False, list(T.BEND)])
    for i, v in sets:
        pts[i][1], pts[i][2] = v, "hold"
    if adds:
        pts[:] = sorted(pts + adds, key=lambda p: p[0])  # stable: points on one beat keep their order
        beats[:] = [p[0] for p in pts]
    for n0, bpms, r in hard:  # cut the line at the spot's end first, so later tempo stays
        i = bisect.bisect_left(beats, r / ppq - EPS) - 1
        if 0 <= i < len(pts) - 1 and pts[i][2] != "hold" and pts[i][1] != pts[i + 1][1]:
            # a curve cut at the spot's end: its step held on from there, then the curve from its next step, so its
            # steps stay put
            e, off = T.step_of(pts[i], new.get("every", T.EVERY))
            p0 = T.beat_tick(pts[i][0], ppq)
            origin = p0 + off
            q0 = T.beat_tick(pts[i + 1][0], ppq)
            g_prev = origin + (r - origin) // e * e
            g_next = g_prev + e if g_prev < r else r
            step_bpm = float(T.drawn_bpm(new, base, [max(g_prev, p0) / ppq])[0])
            if g_next < q0:  # piece from the next step: the ramp's own Interval
                T.split_at(pts, g_next / ppq, base, beats)
            rp = T.split_at(pts, r / ppq, base, beats)
            if g_next > r:
                rp[1], rp[2] = step_bpm, "hold"
        else:
            T.split_at(pts, r / ppq, base, beats)
        for j, v in enumerate(bpms):
            q = T.split_at(pts, (n0 + j) / ppq, base, beats)
            k = T.on_beat(pts, q[0], beats)[-1]
            p = pts[k - 1] if j == 0 and k > 0 else None
            if p is not None and p[2] != "hold" and p[1] != q[1] and p[0] < q[0]:
                # a curve runs into the spot: its last step held up to it, so it doesn't glide into the new BPM
                e, off = T.step_of(p, new.get("every", T.EVERY))
                p0 = T.beat_tick(p[0], ppq)
                origin = p0 + off
                s = max(p0, origin + (n0 - 1 - origin) // e * e)
                held = T.split_at(pts, s / ppq, base, beats)
                held[2] = "hold"
            q[1], q[2] = T.clamp_bpm(v), "hold"
    o = np.argsort(keys)
    pl["dense_map"] = (np.array(keys, np.int64)[o], np.array(vals, np.int64)[o]) if keys else None
    if puts and pl.get("sound_spans"):  # sound-placed notes: read again after the BPM changes
        _sound_map(old, new, base, ppq, pl)
    return done


BETWEEN_SEC = 1e-5  # a note kept exact by between_fix: heard within this of its old second, else undone


def between_spots(pl, ticks, ppq):
    """Old ticks whose new place falls between two ticks, sorted, each once (user 2026-11-14: short BPM changes for them
    too); sound-span and dense ones left out."""
    t = np.unique(np.asarray(ticks, np.int64))
    a_t, b_t = round(pl["a"] * ppq), round(pl["b"] * ppq)
    t = t[(t >= a_t) & (t < b_t)]
    if not len(t):
        return t
    ta = np.array([round(r[0] * ppq) for r in pl["runs"]], np.int64)
    f = np.array([r[4] for r in pl["runs"]], float)
    i = np.maximum(np.searchsorted(ta, t, "right") - 1, 0)
    ex = (t - ta[i]) * f[i]
    off = np.abs(ex - np.rint(ex)) > 1e-6
    if not off.any():
        return t[off]
    for lo, hi in pl.get("sound_spans") or ():
        off &= ~((t >= lo) & (t < hi))
    groups = dense_spots(pl, t, ppq)
    if groups:
        off &= ~np.isin(t, np.concatenate([np.array(g[1:], np.int64) for g in groups]))
    return t[off]


def between_fix(old, new, base, ppq, pl, ticks):
    """Keeps notes between two ticks at their exact time with short held BPMs (user 2026-11-14); returns the count."""
    from notes.tempo_file import seconds_at
    pl["between_done"] = None
    offs = between_spots(pl, ticks, ppq)
    if not len(offs):
        return 0
    a_t, b_t = round(pl["a"] * ppq), round(pl["b"] * ppq)
    b_new = round(pl["new_b"] * ppq)
    inside = np.unique(np.asarray(ticks, np.int64))
    inside = inside[(inside >= a_t) & (inside < b_t)]
    groups = dense_spots(pl, inside, ppq)
    if groups:  # dense_fix's pushed-on notes: only each group's first one counts.
        inside = inside[~np.isin(inside, np.concatenate([np.array(g[1:], np.int64) for g in groups]))]
    nn = map_ticks(dict(pl, dense_map=None), inside, ppq)
    pts = new["points"]
    pt_beats = [p[0] for p in pts]
    whole = {round(b * ppq) for b in pt_beats if abs(b * ppq - round(b * ppq)) < 1e-6}
    lone = sorted(b for b in pt_beats if abs(b * ppq - round(b * ppq)) >= 1e-6)
    edge = {a_t, b_new} | {t for t in whole if a_t <= t <= b_new}
    is_off = np.isin(inside, offs) & ~np.isin(nn, list(edge))  # a note on a point's tick: the point holds it
    seq = np.union1d(nn, np.array(sorted(edge), np.int64))
    off_new, off_old = nn[is_off], inside[is_off]  # new tick -> old tick (nn rises with inside)
    on = np.isin(seq, off_new)
    old_of = np.zeros(len(seq), np.int64)
    old_of[on] = off_old[np.searchsorted(off_new, seq[on])]
    ro = heard(old, base, ppq, b_t + 2)
    rn = heard(new, base, ppq, b_new + ppq)
    tn = seconds_at(rn, ppq, seq.astype(float))
    want = tn.copy()  # seconds to keep: a between note's old one, else the new line's
    want[on] = seconds_at(ro, ppq, old_of[on].astype(float))
    # runs of between notes, with the exact ticks either side: [first, last + 1]
    step = np.diff(on.astype(np.int8))
    s_at = np.flatnonzero(step == 1)  # exact tick before a run
    e_at = np.flatnonzero(step == -1) + 1  # exact tick after a run
    s_at = s_at[:len(e_at)]  # a run with nothing after it is dropped
    seq_l = seq.tolist()
    chains = [(s, e) for s, e in zip(s_at.tolist(), e_at.tolist())
              if _chain_ok(pts, pt_beats, lone, seq_l[s:e + 1], ppq)]
    keep = chains
    for _ in range(3):  # spots that miss stay rounded; up to 3 tries
        if not keep:
            break
        trial = copy.deepcopy(new)
        puts = _chains_us(keep, seq, want, ppq)
        keep = [c for c, p in zip(keep, puts) if p is not None]
        _put_chains(trial["points"], [p for p in puts if p is not None], ppq, base)
        fixed = np.zeros(len(seq), bool)
        for s, e in keep:
            fixed[s + 1:e] = True
        rn2 = heard(trial, base, ppq, b_new + ppq)
        got = seconds_at(rn2, ppq, seq.astype(float))
        miss = np.abs(got - np.where(fixed, want, tn)) > BETWEEN_SEC
        if not miss.any():
            if not keep:
                break
            new["points"][:] = trial["points"]
            done = np.sort(old_of[fixed])
            pl["between_done"] = done.astype(np.int64)
            if pl.get("sound_spans"):
                _sound_map(old, new, base, ppq, pl)
            return len(done)
        hit = np.concatenate([[0], np.cumsum(miss)])  # a chain with any miss stays rounded
        keep = [(s, e) for s, e in keep if hit[e + 1] == hit[s]]
    return 0


def _chain_ok(pts, beats, lone, c, ppq):
    """Whether a spot can take held BPMs: one part, held (no curve, no Keep timing), no point between its ticks."""
    lo, hi = c[0] / ppq, c[-1] / ppq
    j = bisect.bisect_right(lone, lo + EPS)
    if j < len(lone) and lone[j] < hi - EPS:
        return False
    i = bisect.bisect_right(beats, lo + EPS) - 1
    if i >= 0 and (_curved(pts, i) or (len(pts[i]) > 5 and pts[i][5])):
        return False
    return i + 1 >= len(pts) or pts[i + 1][0] >= hi - EPS


def _chains_us(chains, seq, want, ppq):
    """Per spot: ([(tick, us a beat)], last tick), or None if a BPM is out of range or times run out of order."""
    if not chains:
        return []
    s = np.array([c[0] for c in chains], np.int64)
    n = np.array([c[1] - c[0] for c in chains], np.int64)
    ok = np.ones(len(s), bool)
    now = want[s].copy()
    us_all = np.zeros((len(s), int(n.max())), np.int64)
    for k in range(int(n.max())):
        go = ok & (k < n)
        i = s[go] + k
        t0, t1, w = seq[i], seq[i + 1], want[i + 1]
        bad = w <= want[i]  # wants out of order in time
        with np.errstate(all="ignore"):
            us = np.rint((w - now[go]) * ppq * 1e6 / (t1 - t0))
            fine = (~bad) & (us >= 1) & (us <= 0xFFFFFF)
            u = np.where(fine, us, 1).astype(np.int64)
            bpm = 60_000_000 / u
        fine &= (bpm >= T.MIN_BPM) & (bpm <= T.MAX_BPM)
        sub = ok[go]
        sub &= fine
        ok[go] = sub
        us_all[go, k] = u
        now[go] = now[go] + (t1 - t0) * u / (ppq * 1e6)
    seq_l = seq.tolist()
    out = []
    for j, (a, e) in enumerate(chains):
        if not ok[j]:
            out.append(None)
            continue
        out.append((list(zip(seq_l[a:e], us_all[j, :e - a].tolist())), seq_l[e]))
    return out


def _put_chains(pts, puts, ppq, base):
    """Puts the spots' held BPMs into the points in place, and the old BPM back after each spot."""
    beats = [p[0] for p in pts]
    starts = {t for put, _ in puts for t, _ in put}
    backs = {}
    for _, r in puts:
        if r in starts:
            continue
        i = bisect.bisect_right(beats, r / ppq + EPS) - 1
        if i >= 0 and abs(beats[i] - r / ppq) <= EPS:
            continue
        src = pts[i] if i >= 0 else None
        backs[r] = [r / ppq, src[1] if src else base] + (copy.deepcopy(src[2:]) if src else
                                                        ["hold", "", "lin", False, list(T.BEND)])
    adds = list(backs.values())
    tu = [(t, us) for put, _ in puts for t, us in put]
    if tu:  # points near all ticks found at once (numpy, not one by one)
        ta = np.array([t for t, _ in tu], np.int64)
        ba = ta / ppq
        ua = np.array([u for _, u in tu], np.int64)
        va = (60_000_000 / ua).tolist()
        bl = np.asarray(beats, float)
        near = np.searchsorted(bl, ba - 2e-9, "left") < np.searchsorted(bl, ba + 2e-9, "right")
        bt = ba.tolist()
        bend = T.BEND
        new = [None if n else [b, v, "hold", "", "lin", False, list(bend)]  # no point there: a new one at this BPM
               for b, v, n in zip(bt, va, near.tolist())]
        for k in np.flatnonzero(near).tolist():
            b, v = bt[k], va[k]
            on = T.on_beat(pts, b, beats)
            if on and not (len(on) == 1 and _curved(pts, on[0] - 1)):
                pts[on[-1]][1], pts[on[-1]][2] = v, "hold"
            else:  # a curve arrives there: a new point instead
                new[k] = [b, v, "hold", "", "lin", False, list(bend)]
        adds += [p for p in new if p is not None]  # in the order they came
    if adds:
        pts[:] = sorted(pts + adds, key=_beat_of)  # stable sort: an arriving point stays first


def _beat_of(p):
    return p[0]


def _curved(pts, i):
    return 0 <= i < len(pts) - 1 and pts[i][2] != "hold" and pts[i][1] != pts[i + 1][1]


def _sound_map(old, new, base, ppq, pl):
    """Old and new heard tempo for the sound-placed ramps (pl["sound_spans"]), so map_ticks keeps the same second."""
    spans = [s for s in pl.get("sound_spans") or () if s[1] > s[0]]
    pl["sound_spans"] = spans
    if not spans:
        pl.pop("sound", None)
        return
    end_o = max(b for _, b in spans) + 1
    pl["sound"] = (heard(old, base, ppq, end_o),
                   heard(new, base, ppq, map_ticks(dict(pl, sound=None), end_o, ppq) + ppq))

def sigs_of(tempo, pl):
    """New time signatures: picked at the start, the old one back at the end, inside ones dropped, later ones moved. No
    new repeat of the one in effect (old marks, repeats too, stay)."""
    old = meter.sigs_of(tempo)
    a, b = pl["a"], pl["b"]
    back = meter.at_beat(old, b)
    out = [list(m) for m in old if m[0] < a - EPS]
    if not out or out[-1][1:] != pl["sig"] or a < EPS:
        out.append([a, *pl["sig"]])
    after = [[m[0] + pl["shift"], *m[1:]] for m in old if m[0] >= b - EPS]
    if not (after and abs(after[0][0] - pl["new_b"]) <= EPS) and back[1:] != pl["sig"]:
        out.append([pl["new_b"], *back[1:]])
    out += after
    return out
