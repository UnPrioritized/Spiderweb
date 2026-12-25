"""Tempo jumps that follow the melody (PLAN.md, planned feature #12): where the jumps go in an area of the Conductor
pane. Melody notes = the highlighted track's (or only its selected ones); each note start is an ANCHOR (notes starting
together count once). Notes shorter than "shortest" are skipped (fast runs / trills would make wild jumps); a rest
longer than "rest" ends a RUN (the tempo goes back to normal there). Every snap step = anchors on the grid instead,
no melody needed (also with All tracks). All in beats."""

import bisect

import numpy as np

SHORTEST = 0.125  # beats: start value of "Skip notes shorter than" (1/32)
REST = 1.0  # beats: start value of "Back to the normal tempo after a rest longer than"
MOST_ANCHORS = 100_000  # more jumps than this in one area = refused (a million froze for minutes)
CATCH_LEAST = 4  # ticks: shortest gap a catch-up fits in (1-2 never fit)


def melody_runs(starts, ends, a, b, shortest=SHORTEST, rest=REST, every=1):
    """[(anchor beats, run end beat)] per run for the notes starting in a..b (beats). shortest: notes shorter than this
    are left out. rest: a longer gap starts a new run; a run ends at its last note's end (at most b). every: only each
    n-th anchor jumps, the first one too, counted again after each rest (user 2026-10-29)."""
    starts, ends = np.asarray(starts, float), np.asarray(ends, float)
    keep = (starts >= a) & (starts < b) & (ends - starts >= shortest - 1e-9)
    s, e = starts[keep], ends[keep]
    if not len(s):
        return []
    o = np.lexsort((e, s))
    s, e = s[o], e[o]
    reach = np.maximum.accumulate(e)
    cut = np.flatnonzero(s[1:] - reach[:-1] > rest + 1e-9) + 1
    out = []
    every = max(1, int(every))
    for lo, hi in zip(np.r_[0, cut], np.r_[cut, len(s)]):
        out.append((np.unique(s[lo:hi])[::every], min(float(reach[hi - 1]), b)))
    return out


def top_notes(starts, ends, keys):
    """Bool per note: True when no higher note sounds at its start (a chord's top note; user 2026-10-29)."""
    s, e, k = np.asarray(starts, float), np.asarray(ends, float), np.asarray(keys, np.int64)
    top = np.ones(len(s), bool)
    if len(s) < 2:
        return top
    for key in np.unique(k)[::-1]:
        mine = k == key
        lower = np.flatnonzero((k < key) & top)
        if not len(lower):
            break
        ms, me = s[mine], e[mine]
        o = np.argsort(ms, kind="stable")
        ms, me = ms[o], np.maximum.accumulate(me[o])  # overlaps count as one stretch
        q = s[lower]
        j = np.searchsorted(ms, q, "right") - 1
        covered = (j >= 0) & (me[np.maximum(j, 0)] > q)
        top[lower[covered]] = False
    return top


def anchor_keys(starts, ends, keys, runs, shortest=SHORTEST):
    """Per run: the highest key starting on each anchor (a chord's top note); notes shorter than shortest are
    skipped."""
    s, k = np.asarray(starts, float), np.asarray(keys, np.int64)
    ok = np.asarray(ends, float) - s >= shortest - 1e-9
    s, k = s[ok], k[ok]
    o = np.lexsort((-k, s))
    s, k = s[o], k[o]
    out = []
    for xs, _ in runs:
        j = np.searchsorted(s, np.asarray(xs, float), "left")
        out.append(k[np.minimum(j, len(k) - 1)] if len(k) else np.zeros(len(xs), np.int64))
    return out


def pitch_sizes(run_keys, lowest):
    """Jump share (0..1) per anchor for "Higher notes jump further" (user 2026-10-29): highest key 1, lowest = lowest;
    one key = all 1."""
    every = np.concatenate([np.asarray(r, float) for r in run_keys]) if run_keys else np.zeros(0)
    if not len(every) or every.max() == every.min():
        return [np.ones(len(r)) for r in run_keys]
    k0, k1 = every.min(), every.max()
    return [lowest + (1.0 - lowest) * (np.asarray(r, float) - k0) / (k1 - k0) for r in run_keys]


def snap_runs(step, a, b, ppq):
    """One run: an anchor every step ticks from the area's start (not beat 0; user 2026-10-29) up to b, ending at b."""
    step = int(step)
    t0, t1 = round(a * ppq), round(b * ppq)
    if step < 1 or t1 <= t0:
        return []
    n = (t1 - t0 - 1) // step + 1
    if n > MOST_ANCHORS:
        n = MOST_ANCHORS + 1  # (+1 so the caller refuses it: never made)
    return [((t0 + np.arange(n, dtype=np.int64) * step) / ppq, float(b))]


def step_runs(step0, step1, pts, scale, a, b, ppq):
    """Run from a, each step read from graph pts (0 = step0, 1 = step1; scale lin = straight, exp = doubling); whole
    ticks, at least 1 (user 2026-10-29)."""
    step0, step1 = max(1, int(step0)), max(1, int(step1))
    t0, t1 = round(a * ppq), round(b * ppq)
    if t1 <= t0:
        return []
    # steps read a chunk at a time (one read per jump froze ~1 s; a chunk keeps a huge area's memory small)
    span, chunk, steps, c0 = t1 - t0, 1 << 20, [], None
    out, t = [], t0
    while t < t1 and len(out) <= MOST_ANCHORS:
        out.append(t)
        k = t - t0
        if c0 is None or not c0 <= k < c0 + len(steps):
            c0 = k
            h = graph_at(pts, np.arange(k, min(span, k + chunk)) / span)
            s = step0 * (step1 / step0) ** h if scale == "exp" else step0 + (step1 - step0) * h
            steps = np.maximum(1, np.floor(s + 0.5)).astype(np.int64).tolist()  # halves round up
        t += steps[k - c0]
    return [(np.array(out, np.int64) / ppq, float(b))]


def heard_points(tempo, base, ppq, a, b):
    """What was heard over beats a..b (catch-ups and Keep timing parts included) as [[beat, bpm, "hold", ...]] points;
    each BPM a whole number of microseconds, so it plays back exact."""
    from notes.tempo import BEND, _put_many, base_us, beat_tick, file_segments, layout
    from notes.tempo_ramp import Ramp
    ta, tb = beat_tick(a, ppq), max(beat_tick(b, ppq), beat_tick(a, ppq) + 1)
    if not tempo["points"] and not tempo["catch"]:  # no tempo line: the project's BPM all along
        return [[ta / ppq, 60_000_000 / base_us(base), "hold", "", "lin", False, list(BEND)]]
    lay = layout(tempo, base, ppq)
    segs, _ = file_segments(tempo, base, ppq, tb)
    puts = []
    for n, (_, ka, ke, _) in enumerate(lay["keeps"]):
        ke = tb if ke is None else min(ke, tb)
        if ke > ka:
            puts.append((ka, ke, lay["keep_segs"](n, ka, ke)))
    segs = _put_many(segs, puts)
    out, last = [], None
    for a0, b0, u in segs:
        s, e = max(a0, ta), min(b0, tb)
        if e <= s:
            continue
        if isinstance(u, (int, np.integer)):
            spots = [(s, int(u))]
        elif isinstance(u, Ramp):  # a ramp: its changes come step by step
            part = u[s - a0:e - a0]
            t, v = part.changes()
            spots = list(zip((t + (s - part.a)).tolist(), v.tolist()))
        else:
            vals = np.asarray(u, np.int64)[s - a0:e - a0]
            change = np.flatnonzero(np.diff(vals)) + 1
            spots = [(s, int(vals[0]))] + [(s + int(k), int(vals[k])) for k in change]
        for t, us in spots:
            if us != last:
                out.append([t / ppq, 60_000_000 / us, "hold", "", "lin", False, list(BEND)])
                last = us
    return out


def anchor_count(runs):
    return sum(len(at) for at, _ in runs)


# ---------------------------------------------------------------- the tempo made (group B)

SHAPES = ("burst", "jump", "updown", "random", "drawn")  # shape of each gap between two jumps (lo = first box, hi =
# second)
# burst lo->hi (higher first = reverse); jump lo then normal; updown lo/hi in turns; random between; drawn: My drawn one
HOWS = ("audio", "catch")  # audio: keep the sound time of the notes; catch: a catch-up after each jump
HOLD = 50.0  # % of each gap the show tempo holds before its catch-up starts (catch-up way)
CATCH_SHAPES = ("flat", "ease", "rise", "ramp")  # catch-up shapes offered (the pane's, minus drawn / formula)


def gap_values(shape, k, lo, hi, rng, snap=0.0):
    """(BPM leaving the jump, BPM arriving or None = held) for gap k. snap: BPM step for Random only."""
    if shape == "burst":
        return lo, hi
    if shape == "updown":
        return (lo if k % 2 == 0 else hi), None
    if shape == "random":
        v = lo + (hi - lo) * rng.random()
        return (max(snap, round(v / snap) * snap) if snap else v), None
    return lo, None  # jump and any other shape: the first box only


GRAPH_POINTS = 200  # most points a jump graph keeps (My drawn one / Strength)


def graph_at(pts, t):
    """A jump graph's height (0..1) at t (array, 0..1): points [along, height, bend] joined by bent stretches; two
    points on one spot = a jump."""
    from notes.tempo import bent
    t = np.clip(np.asarray(t, float), 0.0, 1.0)
    out = np.full(t.shape, float(pts[-1][1]))
    for (u0, p0, m), (u1, p1, _) in zip(pts, pts[1:]):
        inside = (t >= u0) & (t < u1) if u1 > u0 else np.zeros(t.shape, bool)
        out[inside] = p0 + (p1 - p0) * bent((t[inside] - u0) / (u1 - u0), [0.5, m])
    return out


def fill_clip(runs, a, b, shape, lo, hi, normal, how="audio", hold=HOLD, catch_shape="flat", rng=None,
              snap=0.0, plain=(), heard=None, drawn=None, strength=None, sizes=None):
    """Tempo over beats a..b as a Conductor pane copy {length, points, catch, spans}. runs: melody_runs / snap_runs.
    normal: BPM between runs. audio: one Keep timing run playing the heard tempo. catch: gaps held at the show tempo,
    then a catch-up. plain: gaps (run, k) left at normal. snap: BPM snap for Random. drawn: My drawn one's graph over
    each gap. strength: graph first to last jump, from normal (user 2026-10-29). sizes: per-run jump shares
    (pitch_sizes)."""
    import random
    from notes.tempo import BEND, catch_set, clamp_bpm
    rng = rng or random.Random()
    keep = how == "audio"
    pts, cs, gaps = [], [], []  # (run, gap) of each catch-up
    line = [[q[0] - a] + list(q[1:]) for q in heard or ()]

    # Strength runs from the first jump to the last (user 2026-10-29: Grow's last jump stopped at 75 %); one jump:
    # across the area
    jumps = [float(x) for xs, _ in runs for x in xs]
    s0, s1 = (min(jumps), max(jumps)) if len(jumps) > 1 and max(jumps) > min(jumps) else (a, b)

    size = [1.0]  # pitch share of the gap being made

    def point(x, bpm, curve="hold", formula="", scale=None, bend=BEND):
        scale = scale or ("exp" if curve == "line" else "lin")
        share = size[0]
        if strength is not None and s1 > s0:
            share *= float(graph_at(strength, [(x - s0) / (s1 - s0)])[0])
        if share != 1.0:
            bpm = normal + (bpm - normal) * share
        p = [x - a, clamp_bpm(bpm), curve, formula, scale, keep, list(bend)]
        if keep and line:
            p.append({"line": [list(q) for q in line]})
        pts.append(p)

    if keep and (not runs or runs[0][0][0] > a + 1e-9):  # audio kept from the area's start too
        point(a, normal)
    for r, (xs, end) in enumerate(runs):
        xs = [float(x) for x in xs]
        for k, x in enumerate(xs):
            nxt = xs[k + 1] if k + 1 < len(xs) else end
            if nxt <= x + 1e-9:
                continue
            if (r, k) in plain:
                point(x, normal)
                continue
            size[0] = float(sizes[r][k]) if sizes is not None else 1.0
            v0, v1 = gap_values(shape, k, lo, hi, rng, snap)
            stop = nxt if keep else x + (nxt - x) * min(max(hold, 1.0), 99.0) / 100.0
            made = len(pts)
            if shape == "drawn" and drawn:
                bl, bh = min(lo, hi), max(lo, hi)
                for j, (u, p, m) in enumerate(drawn):
                    nxt_p = drawn[j + 1][1] if j + 1 < len(drawn) else p
                    point(x + (stop - x) * u, bl + (bh - bl) * p, "line" if nxt_p != p else "hold", "", "lin",
                          [0.5, m])
            elif shape == "jump" and keep:
                point(x, v0)
                point(x + (nxt - x) / 2, normal)
            elif v1 is None:
                point(x, v0)
            else:
                point(x, v0, "line")
                point(stop, v1)  # arriving: the next jump / the catch-up line leaves from the same beat
            if not keep and all(p[1] == clamp_bpm(normal) for p in pts[made:]):  # no jump left (Strength 0 % or lowest
            # note): no catch-up to pay back
                del pts[made:]
                point(x, normal)
                continue
            if not keep:
                item = [stop - a, catch_shape, ""]
                catch_set(item, 3, x - a)  # its yellow area starts at the jump; back-to-back stretches chain
                cs.append(item)
                gaps.append((r, k))
        size[0] = 1.0
        point(end, normal)
    pts.sort(key=lambda p: p[0])  # stable: arriving points stay before leaving ones on the same beat
    held = []  # a held point repeating the one before is dropped, unless a catch-up ends between them
    lines = sorted(c[0] for c in cs)  # catch-up ends: back-to-back catch-ups chain through these
    for p in pts:
        q = held[-1] if held else None
        if q is not None and q[2] == "hold" and p[2] == "hold" and q[1] == p[1] and q[0] < p[0] \
                and bisect.bisect_right(lines, q[0]) == bisect.bisect_right(lines, p[0]):
            continue
        held.append(p)
    return {"length": b - a, "points": held, "catch": cs, "spans": [(0.0, b - a)], "gaps": gaps}
