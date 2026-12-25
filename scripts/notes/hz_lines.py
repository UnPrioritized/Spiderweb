"""Hz bass effect lines: a line's value at a beat (bends, holds, repeats), sustain points, the ready-made repeat
shapes and envelopes."""

import copy
import math

import numpy as np

from files.speed import compiled
from notes.envelope import env_values
from notes.hz_settings import (FAST, LOOP, LOOP_SHAPES, SHARE_MOST, WAVE_DRAWN, WOBBLE_RATE_MOST, WOBBLE_SEED_STEP,
                               keep_forward)


def bent_part(u, bend):
    """How far (0..1) a bent piece has come at u (0..1 of the way): bend nan = hold; above 0 early, below 0 late;
    S_CURVE + b = an S."""
    bend = np.asarray(bend, float)
    if not bend.any():  # straight lines only: a hold (nan) counts as set
        u = np.asarray(u, float)
        return np.array(np.broadcast_to(u, np.broadcast(u, bend).shape), float)
    double = bend >= S_CURVE - 1.0  # an S: bend_of's S_CURVE + b, from S_CURVE - 1 up
    if np.any(double):
        b = np.where(double, bend - S_CURVE, bend)
        u = np.asarray(u, float)
        one = bent_part(np.where(u < 0.5, 2.0 * u, 2.0 - 2.0 * u), b)
        return np.where(double, np.where(u < 0.5, 0.5 * one, 1.0 - 0.5 * one), bent_part(u, b))
    m = (1.0 + np.nan_to_num(bend)) / 2.0
    with np.errstate(divide="ignore", invalid="ignore"):
        early = 1.0 - (1.0 - u) ** (np.log(1.0 - m) / np.log(0.5))
        late = u ** (np.log(m) / np.log(0.5))
    out = np.where(bend > 0, early, np.where(bend < 0, late, u))
    return np.where(np.isnan(bend), (u >= 1.0).astype(float), out)


S_CURVE = 4.0  # an S point ([u, value, b, "s"]) has bend S_CURVE + b (bend_of)


def bend_of(p):
    """A point's bend as a number (nan = hold; S_CURVE + bend for an S, as bent_part reads it)."""
    if len(p) <= 2:
        return 0.0
    if p[2] == "hold":
        return math.nan
    return float(p[2]) + (S_CURVE if len(p) > 3 and p[3] == "s" else 0.0)


def handles(p):
    """A bend point's Bézier handles [in share, in keys, out share, out keys] (hz_settings.clean_handles), or None."""
    return p[-1]["h"] if len(p) > 2 and isinstance(p[-1], dict) else None


def with_handles(p, h):
    """A copy of bend point p with handles h (None / all 0 = none); curve 0 is dropped when there are no handles."""
    q = [v for v in p if not isinstance(v, dict)]
    if h and any(abs(v) > 1e-12 for v in h):
        if len(q) == 2:
            q.append(0.0)
        q.append({"h": [float(v) for v in h]})
    elif len(q) == 3 and not isinstance(q[2], str) and q[2] == 0:
        del q[2:]
    return q


def side_handles(p, keep_in=True, keep_out=True):
    """Bend point p with its in / out handles kept or dropped (a copy)."""
    h = handles(p)
    if not h:
        return [v for v in p if not isinstance(v, dict)]
    return with_handles(p, [h[0] if keep_in else 0.0, h[1] if keep_in else 0.0,
                            h[2] if keep_out else 0.0, h[3] if keep_out else 0.0])


def bez_piece(a, b):
    """True when the piece a -> b is a Bézier: a's out or b's in handle is set."""
    ha, hb = handles(a), handles(b)
    return bool(ha and (ha[2] or ha[3]) or hb and (hb[0] or hb[1]))


def piece_curved(pts, j):
    """True when piece j (point j to j + 1) is curved: a curve number or Bézier handles."""
    return j + 1 < len(pts) and (bool(bend_of(pts[j])) or bez_piece(pts[j], pts[j + 1]))


def line_curved(pts):
    """True when any piece is curved (piece_curved)."""
    return any(piece_curved(pts, j) for j in range(len(pts) - 1))


def bez_controls(a, b):
    """(c1u, c1k, c2u, c2k): the Bézier piece a -> b's two inner control points (u, keys), from a's out and b's in
    handles."""
    ha, hb = handles(a) or (0.0, 0.0, 0.0, 0.0), handles(b) or (0.0, 0.0, 0.0, 0.0)
    w = b[0] - a[0]
    return a[0] + ha[2] * w, a[1] + ha[3], b[0] - hb[0] * w, b[1] + hb[1]


BEZ_ROUNDS = 40  # halvings for a Bézier's spot (2^-40 of the piece)


def bez_at(x, x0, c1x, c2x, x1, v0, c1v, c2v, v1):
    """A Bézier piece's value at time x (arrays): solved by time (it only grows along it, hz_settings.keep_forward),
    then read there."""
    x = np.asarray(x, float)
    # power form: B(t) = a t^3 + b t^2 + c t + p0
    ax, bx, cx = x1 - x0 + 3.0 * (c1x - c2x), 3.0 * (x0 - 2.0 * c1x + c2x), 3.0 * (c1x - x0)
    w = np.where(x1 - x0 > 0, x1 - x0, 1.0)
    t = np.clip((x - x0) / w, 0.0, 1.0)
    lo, hi = np.zeros(x.shape), np.ones(x.shape)
    for _ in range(NEWTON_ROUNDS):  # Newton, kept inside the bracket lo..hi; halving where it would leave it. Plain
    # halving (40 rounds) was 20x slower.
        f = ((ax * t + bx) * t + cx) * t + x0 - x
        lo, hi = np.where(f < 0, t, lo), np.where(f < 0, hi, t)
        d = (3.0 * ax * t + 2.0 * bx) * t + cx
        with np.errstate(divide="ignore", invalid="ignore"):
            step = t - f / d
        t = np.where((d > 1e-300) & (step >= lo) & (step <= hi), step, (lo + hi) / 2.0)
    s = 1.0 - t
    return s * s * s * v0 + 3.0 * s * s * t * c1v + 3.0 * s * t * t * c2v + t * t * t * v1


NEWTON_ROUNDS = 12  # guarded Newton rounds (exact well before the end)


def split_bez(a, b, u):
    """Bézier piece a -> b split at time u (de Casteljau): (a's handles, the new point [u, keys] with its handles, b's
    handles); other sides kept."""
    c1u, c1k, c2u, c2k = bez_controls(a, b)
    x0, x1 = a[0], b[0]
    t_lo, t_hi = 0.0, 1.0

    def cubic(t, p0, p1, p2, p3):
        s = 1.0 - t
        return s * s * s * p0 + 3.0 * s * s * t * p1 + 3.0 * s * t * t * p2 + t * t * t * p3
    for _ in range(BEZ_ROUNDS + 10):
        mid = (t_lo + t_hi) / 2.0
        t_lo, t_hi = (mid, t_hi) if cubic(mid, x0, c1u, c2u, x1) < u else (t_lo, mid)
    t = (t_lo + t_hi) / 2.0
    P = [(x0, a[1]), (c1u, c1k), (c2u, c2k), (x1, b[1])]

    def lerp(p, q):
        return p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t
    p01, p12, p23 = lerp(P[0], P[1]), lerp(P[1], P[2]), lerp(P[2], P[3])
    p012, p123 = lerp(p01, p12), lerp(p12, p23)
    m = lerp(p012, p123)
    ha, hb = handles(a) or [0.0] * 4, handles(b) or [0.0] * 4
    w0, w1 = max(u - x0, 1e-15), max(x1 - u, 1e-15)

    def share(v):  # shares past 1 allowed (a long handle reaches past its piece); clamping to 0..1 breaks the exact
    # split (halves must go forward).
        return min(SHARE_MOST, max(0.0, v))
    a_h = [ha[0], ha[1], share((p01[0] - x0) / w0), p01[1] - a[1]]
    m_h = [share((u - p012[0]) / w0), p012[1] - m[1], share((p123[0] - u) / w1), p123[1] - m[1]]
    b_h = [share((x1 - p23[0]) / w1), p23[1] - b[1], hb[2], hb[3]]
    return a_h, [u, m[1]], m_h, b_h


def note_vel(n, beat):
    """A note's own velocity at beat (array) from its loudness line (tone["vel"], flat before / after it), or None when
    it has none (the Hz bass's velocity is used)."""
    pts = n.get("vel")
    if not pts:
        return None
    u = np.clip((np.asarray(beat, float) - n["t"]) / max(n["len"], 1e-12), 0.0, 1.0)
    return env_values(pts, u)


def vel_part(n, t, span):
    """Note n's loudness line from beat t for span beats, as a line of its own (u 0..1), or None when it has none (for
    arpeggio steps, cut notes)."""
    pts = n.get("vel")
    if not pts:
        return None
    u0, u1 = (t - n["t"]) / max(n["len"], 1e-12), (t + span - n["t"]) / max(n["len"], 1e-12)
    if u1 - u0 <= 1e-12:
        return [[0.0, float(note_vel(n, t))]]
    a, b = env_values(pts, np.clip([u0, u1], 0.0, 1.0))
    return ([[0.0, float(a)]] + [[(p[0] - u0) / (u1 - u0), p[1]] for p in pts if u0 < p[0] < u1]
            + [[1.0, float(b)]])


def bends(n):
    """True when note n has a bend line or wobble of its own."""
    return bool(n.get("bend") or n.get("wobble"))


def tone_keys(n):
    """(lowest, highest) keys note n reaches with its bend line and wobbles (wobble depth counted each way)."""
    k = n["key"] + n.get("cents", 0.0) / 100.0
    vals = [p[1] for p in n.get("bend") or ()] or [0.0]
    # Bézier pieces stay inside their control points: handle ends count too.
    vals += [p[1] + h[i] for p in n.get("bend") or () if (h := handles(p)) for i in (1, 3)]
    deep = max((depth_most(w) for w in n.get("wobble") or ()), default=0.0)
    return k + min(vals) - deep, k + max(vals) + deep


def note_bend(n, beat, most):
    """Keys the note's own bend line and wobbles add at beat (array; flat before / after the note), each way at most
    `most` (NOTE_BEND_MOST); None when it has none. bend_at = (start, length) to spread the line over (another note's
    arpeggio step)."""
    pts, wob = n.get("bend"), n.get("wobble")
    if not pts and not wob:
        return None
    t, span = n.get("bend_at") or (n["t"], n["len"])
    u = np.clip((np.asarray(beat, float) - t) / max(span, 1e-12), 0.0, 1.0)
    got = line_at(pts, u) if pts else np.zeros(np.shape(u))
    if wob:
        got = got + wobble_keys(wob, u, span)
    return np.clip(got, -most, most)


def random_heights(j):
    """Random wobble height (-1..1) at whole wave j (int array): the same every time; 0 at each WOBBLE_SEED_STEP
    multiple."""
    j = np.asarray(j, np.int64)
    with np.errstate(over="ignore"):
        x = j.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)
        x ^= x >> np.uint64(31)
        x *= np.uint64(0xBF58476D1CE4E5B9)
        x ^= x >> np.uint64(29)
    h = (x >> np.uint64(11)).astype(float) / float(1 << 53) * 2.0 - 1.0
    return np.where(j % WOBBLE_SEED_STEP == 0, 0.0, h)


def wave_of(shape, c, seed=0, wave=None):
    """A wobble's wave (-1..1) at c cycles from its start (array), by shape. Random (user 2026-11-13: smooth): an eased
    glide to a new height each wave. Pluck (user 2026-11-13): each wave kicks to the top, then falls to the middle.
    WAVE_DRAWN: the drawn `wave` read along each wave."""
    c = np.asarray(c, float)
    f = c % 1.0
    if shape == WAVE_DRAWN and wave:
        return line_at(wave, f)
    if shape == "triangle":
        return np.where(f < 0.25, 4.0 * f, np.where(f < 0.75, 2.0 - 4.0 * f, 4.0 * f - 4.0))
    if shape == "saw":
        return np.where(f < 0.5, 2.0 * f, 2.0 * f - 2.0)
    if shape == "square":
        return np.where(f < 0.5, 1.0, -1.0)
    if shape == "pluck":
        return (1.0 - f) ** PLUCK_FALL
    if shape == "random":
        k = np.floor(c).astype(np.int64) + int(seed)
        a, b = random_heights(k), random_heights(k + 1)
        return a + (b - a) * (1.0 - np.cos(math.pi * f)) / 2.0
    return np.sin(2.0 * math.pi * f)


PLUCK_FALL = 3.0  # Pluck falls like (1 - x) to this power
WAVE_GAP = 1e-9  # waves read at most this far before a run's end
HALF_NEAR = 1e-6  # wave counts this near a half wave are that half wave
POINT_NEAR = 1e-7  # wobble ends this near a bend point (parts of the note) snap onto it
U_NEAR = 1e-12  # this near a run's start / end (parts of the note) counts as on it


def wave_start(w):
    """A run's wave count at its u0: "phase" (waves gone before) + the user's Phase nudge ("nudge")."""
    return w.get("phase", 0.0) + w.get("nudge", 0.0)


SPEED_SAMPLES = 512  # even spots read per speed line (plus its points)
_SPEED_TABLES = {}


def speed_table(pts):
    """(shares, waves gone) of a speed line [[share 0..1, speed 0..1 (, curve)], ...]: speed summed from the run's start
    (1 at the end = waves at full speed); cached."""
    key = repr(pts)
    got = _SPEED_TABLES.get(key)
    if got is None:
        xs = np.sort(np.concatenate([np.linspace(0.0, 1.0, SPEED_SAMPLES + 1), [p[0] for p in pts]]))
        v = line_at(pts, xs)
        cum = np.concatenate([[0.0], np.cumsum((v[1:] + v[:-1]) / 2.0 * np.diff(xs))])
        if len(_SPEED_TABLES) > 500:
            _SPEED_TABLES.clear()
        got = _SPEED_TABLES[key] = (xs, cum)
    return got


def speed_gone(w, share):
    """Waves come at share (0..1 of a run, array): share itself at an even speed, else its speed line summed to
    there."""
    if not w.get("speed"):
        return share
    xs, cum = speed_table(w["speed"])
    return np.interp(share, xs, cum)


def speed_mean(w):
    """Average speed of a run's speed line (1 = even / none)."""
    return float(speed_table(w["speed"])[1][-1]) if w.get("speed") else 1.0


def speed_share(w, g):
    """speed_gone turned round: the share where the waves have come g (0..speed_mean)."""
    if not w.get("speed"):
        return np.asarray(g, float)
    xs, cum = speed_table(w["speed"])
    return np.interp(g, cum, xs)


def run_waves(w, u, span):
    """Waves run w has gone from its u0 to u (parts of the note, array) over span beats; phase / nudge not counted."""
    if not w.get("speed"):  # old saves sound the same this way
        return w["rate"] * (np.asarray(u, float) - w["at"][0]) * span
    u0, u1 = w["at"]
    share = np.clip((np.asarray(u, float) - u0) / max(u1 - u0, 1e-12), 0.0, 1.0)
    return w["rate"] * (u1 - u0) * span * speed_gone(w, share)


def waves_spot(w, waves, span):
    """run_waves turned round: the u where run w has gone `waves` waves."""
    u0, u1 = w["at"]
    if not w.get("speed"):
        return u0 + np.asarray(waves, float) / (w["rate"] * span)
    full = w["rate"] * (u1 - u0) * span
    return u0 + (u1 - u0) * speed_share(w, np.asarray(waves, float) / max(full, 1e-12))


SPEED_LEAST = 1e-6  # speed lines averaging less than this count as this (all stopped)


def fit_speed(w, beats, waves):
    """Run w (beats long) set to go through `waves` waves (phase not counted); returns w. lock = start / end / both
    (user 2026-11-13): which end keeps its speed; the speed line tilts from it (both: middle bows). Speeds stay
    0..WOBBLE_RATE_MOST; the rate grows when a point would pass the top. No lock, or can't get there: the rate
    instead."""
    lock, pts = w.get("lock"), w.get("speed")
    if abs(w["rate"] * beats * speed_mean(w) - waves) < 1e-9:
        return w
    if lock and pts and beats > 1e-12:
        pts = [list(p) for p in pts]
        if lock == "both" and len(pts) == 2:
            pts.insert(1, [0.5, round(float(line_at(pts, 0.5)), 6)])
        s = np.array([p[0] for p in pts])
        lift = s if lock == "start" else 1.0 - s if lock == "end" else 4.0 * s * (1.0 - s)
        v = np.array([p[1] for p in pts]) * w["rate"]

        def made(c):
            got = np.clip(v + c * lift, 0.0, WOBBLE_RATE_MOST)
            return got, beats * float(speed_table([[q[0], g, *q[2:]] for q, g in zip(pts, got.tolist())])[1][-1])
        lo, hi = -WOBBLE_RATE_MOST * 8.0, WOBBLE_RATE_MOST * 8.0
        if made(lo)[1] <= waves <= made(hi)[1]:
            for _ in range(60):
                mid = (lo + hi) / 2.0
                lo, hi = (mid, hi) if made(mid)[1] < waves else (lo, mid)
            got = made((lo + hi) / 2.0)[0]
            top = max(w["rate"], float(got.max()))
            if top > 0:
                w["rate"] = top
                w["speed"] = [[q[0], round(g / top, 9), *q[2:]] for q, g in zip(pts, got.tolist())]
                return w
    if speed_mean(w) < SPEED_FIT_LEAST:  # a stopped line keeps its speed (else a half wave raced it to the top)
        return w
    w["rate"] = min(WOBBLE_RATE_MOST, max(0.01, waves / (beats * max(speed_mean(w), SPEED_LEAST))))
    return w


SPEED_FIT_LEAST = 0.05  # a speed line averaging under this share of full speed keeps its rate


def speed_cut(w, a, b):
    """Run w's speed line cut from share a to b, laid over 0..1; curves become short straight pieces (the waves must add
    up the same); None when none."""
    pts = w.get("speed")
    if not pts:
        return None
    got = bend_part({"bend": pts, "t": 0.0, "len": 1.0}, a, b - a, bits=32)
    if got is None:
        return [[0.0, 0.0], [1.0, 0.0]]
    return got


def wave_end(w, span):
    """waves a run has gone at its end (+ phase); a hair off a half wave counts as that half wave (rounding; user's
    picture 2026-10-28: a sliver drawn as a spike)."""
    end = wave_start(w) + w["rate"] * (w["at"][1] - w["at"][0]) * span * speed_mean(w)
    half = round(end * 2.0) / 2.0
    return half if abs(end - half) < HALF_NEAR else end


def depth_pts(w):
    """A run's depth line: its "env" points [[share 0..1, keys (, curve)], ...], else a straight line from "depth" start
    to end."""
    return w.get("env") or [[0.0, w["depth"][0]], [1.0, w["depth"][1]]]


def depth_at(w, share):
    """A run's depth (keys each way) at share (0..1, array)."""
    return line_at(depth_pts(w), share)


def depth_most(w):
    """A run's deepest depth (its points; curves stay between them)."""
    return max(p[1] for p in depth_pts(w))


def set_depth(w, pts):
    """Run w's depth line set to pts ([[share, keys (, curve)], ...], first at 0, last at 1): kept as "env" when it has
    inner points or a curve, else the plain "depth" pair; "depth" always holds the two ends."""
    pts = [[round(float(p[0]), 9), round(max(0.0, float(p[1])), 4), *p[2:3]] for p in pts]
    w["depth"] = [pts[0][1], pts[-1][1]]
    if len(pts) > 2 or any(len(p) > 2 for p in pts[:-1]):
        w["env"] = pts
    else:
        w.pop("env", None)
    return w


def depth_cut(w, a, b):
    """Run w's depth line from share a to b, laid over 0..1 (curves become short straight pieces, as bend_part does)."""
    pts = w.get("env")
    if not pts:
        d0, d1 = w["depth"]
        return [[0.0, round(d0 + (d1 - d0) * a, 4)], [1.0, round(d0 + (d1 - d0) * b, 4)]]
    got = bend_part({"bend": pts, "t": 0.0, "len": 1.0}, a, b - a)
    return got or [[0.0, 0.0], [1.0, 0.0]]


def cut_depth(w, a, b):
    """A new dict: run w cut to share a..b (depth and speed lines)."""
    run = dict(w)
    run.pop("env", None)
    if w.get("speed"):
        run["speed"] = speed_cut(w, a, b)
    return set_depth(run, depth_cut(w, a, b))


def wobble_keys(runs, u, span):
    """Keys the wobbles (tone["wobble"], see hz_settings.clean_wobble) add at u (0..1, array) of a note span beats long;
    each run's depth follows its depth line, `rate` waves a beat from its start (+ "phase")."""
    u = np.asarray(u, float)
    out = np.zeros(u.shape)
    for w in runs:
        u0, u1 = w["at"]
        if u1 - u0 <= 1e-12:
            continue
        share = np.clip((u - u0) / (u1 - u0), 0.0, 1.0)
        depth = depth_at(w, share)
        # stays a hair under the end's wave count: else rounding reads the next half wave there (user's picture
        # 2026-10-28: a square ending in a dip)
        end = wave_end(w, span)
        wave = wave_of(w.get("shape"), np.minimum(wave_start(w) + run_waves(w, u, span), end - WAVE_GAP),
                       w.get("seed", 0), w.get("wave"))
        # up to its end, not on it: the next piece takes over there (user's picture 2026-10-28); the note's own end too
        # (user).
        inside = (u >= u0 - U_NEAR) & (u < u1 - U_NEAR)  # u from beats may land a hair off (rounding)
        out += np.where(inside, depth * wave * (-1.0 if w.get("flip") else 1.0), 0.0)
    return out


def wobble_edges(n, most, lo=-math.inf, hi=math.inf):
    """Beats (lo..hi) where note n's wobbles turn or jump (quarter waves, run ends); none when more than `most`. For
    drawing wobbles exactly."""
    t, span = n.get("bend_at") or (n["t"], n["len"])
    out = []
    for w in n.get("wobble") or ():
        u0, u1 = w["at"]
        b0, b1 = t + u0 * span, t + u1 * span
        phase = wave_start(w)
        out += [b for b in (b0, b1) if lo <= b <= hi]
        a, b = max(b0, lo), min(b1, hi)
        if b <= a:
            continue
        if w.get("speed"):  # speed line points: corners in the wave's pace
            out += [b0 + p[0] * (b1 - b0) for p in w["speed"] if a < b0 + p[0] * (b1 - b0) < b]

        def gone(beat):
            if not w.get("speed"):
                return phase + w["rate"] * (beat - b0)
            return phase + float(run_waves(w, np.array([u0 + (beat - b0) / max(span, 1e-12)]), span)[0])
        g0, g1 = gone(a), (wave_end(w, span) if b >= b1 else gone(b))
        first, last = math.floor(g0 * 4) + 1, math.ceil(g1 * 4)
        spots = [k / 4 for k in range(first, last)]
        if w.get("shape") == WAVE_DRAWN and w.get("wave"):  # drawn wave: its own points' corners and jumps too
            xs = sorted({p[0] % 1.0 for p in w["wave"]})
            if (math.ceil(g1) - math.floor(g0) + 1) * len(xs) > most:
                return []
            spots += [k + x for k in range(math.floor(g0), math.ceil(g1) + 1) for x in xs if g0 < k + x < g1]
        if len(out) + len(spots) > most:
            return []
        if not spots:
            continue
        if not w.get("speed"):
            out += [b0 + (g - phase) / w["rate"] for g in spots]
        else:
            out += (t + waves_spot(w, np.array(spots) - phase, span) * span).tolist()
    return out


def went_on(w, waves):
    """phase (and a Random run's seed) of the part of run w starting `waves` waves after its start: same heights, in
    step."""
    gone = w.get("phase", 0.0) + waves
    out = {"phase": round(gone % 1.0, 9)}
    if "seed" in w or w.get("shape") == "random":
        out["seed"] = w.get("seed", 0) + int(math.floor(round(gone, 9)))
    return out


def split_wobbles(n, u):
    """A wobble across u (0..1) on note n becomes two there, the second going on in step. A wobble may run over several
    pieces; points don't split it."""
    out = []
    for w in n.get("wobble") or ():
        u0, u1 = w["at"]
        if not u0 + ON_POINT < u < u1 - ON_POINT:
            out.append(w)
            continue
        s = (u - u0) / (u1 - u0)
        first = dict(cut_depth(w, 0.0, s), at=[u0, u])
        second = dict(cut_depth(w, s, 1.0), at=[u, u1], **went_on(w, float(run_waves(w, u, n["len"]))))
        out += [first, second]
    if out:
        n["wobble"] = out


def wobble_points(n):
    """Adds a bend point where a wobble starts / ends without one (a wobble runs point to point; nothing heard
    changes). Inside a curved piece: left (a split curve isn't exact)."""
    runs = n.get("wobble")
    if not runs:
        return
    pts = [list(p) for p in n.get("bend") or ([0.0, 0.0], [1.0, 0.0])]
    changed = False
    for u in sorted({u for w in runs for u in w["at"]}):
        if any(abs(p[0] - u) < ON_POINT for p in pts):
            continue
        if u < pts[0][0]:
            pts.insert(0, [round(u, 9), pts[0][1]])
        elif u > pts[-1][0]:
            pts.append([round(u, 9), pts[-1][1]])
        else:
            j = next(k for k in range(1, len(pts)) if pts[k][0] > u)
            if bez_piece(pts[j - 1], pts[j]):  # a Bézier piece splits exactly
                a_h, mid, m_h, b_h = split_bez(pts[j - 1], pts[j], u)
                pts[j - 1], pts[j] = with_handles(pts[j - 1], a_h), with_handles(pts[j], b_h)
                pts.insert(j, with_handles([round(u, 9), round(mid[1], 6)], m_h))
                changed = True
                continue
            if bend_of(pts[j - 1]) and abs(pts[j][1] - pts[j - 1][1]) > 1e-9:
                continue
            pts.insert(j, [round(u, 9), pts[j - 1][1] if pts[j][1] == pts[j - 1][1] else
                           round(float(line_at(pts, u)), 6)])
        changed = True
    if changed:
        n["bend"] = pts


def merge_wobbles(n, lo, u, hi):
    """Joins the wobbles on either side of point u into one: far ends kept, the first one's settings (user
    2026-10-28)."""
    runs = n.get("wobble") or ()
    before = [w for w in runs if abs(w["at"][1] - u) < ON_POINT]
    after = [w for w in runs if abs(w["at"][0] - u) < ON_POINT]
    mine = before + after
    if not mine:
        return
    a = min(w["at"][0] for w in before) if before else lo
    b = max(w["at"][1] for w in after) if after else hi
    kept = dict(min(mine, key=lambda w: w["at"][0]), at=[a, b])
    n["wobble"] = sorted([w for w in runs if not any(w is m for m in mine)] + [kept], key=lambda w: w["at"])


def run_copy(run, beats, a, b, length, same_speed=False):
    """Copy of wobble `run` over a..b of a note `length` beats long: same waves (default) or same speed (same_speed); no
    phase."""
    w = copy.deepcopy(run)
    w.pop("phase", None)
    w["at"] = [a, b]
    if not same_speed:
        waves = run["rate"] * beats * speed_mean(run)
        w["rate"] = round(min(WOBBLE_RATE_MOST, max(0.01, waves / max((b - a) * length * speed_mean(w), 1e-12))), 9)
    return w


def fit_wobbles(n):
    """Makes each wobble end on its line with whole half waves (speed nudged); free (Ctrl) ones kept; a continued one
    starts where the last ends (user 2026-10-28). An end a hair off a point snaps onto it (cut rounding left one
    0.000000001 short)."""
    us = [p[0] for p in n.get("bend") or ([0.0], [1.0])]
    runs = sorted(n.get("wobble") or (), key=lambda w: w["at"])
    for w in runs:
        w["at"] = [min(us, key=lambda p: abs(p - a)) if min(abs(p - a) for p in us) < POINT_NEAR else a
                   for a in w["at"]]
    end = None  # (u, waves there, the run) where the run before ends
    for w in runs:
        beats = (w["at"][1] - w["at"][0]) * n["len"]
        if beats <= 1e-12:
            continue
        # going on from the run before: a phase, or a Random seed not on a whole step
        going = w.get("phase") or w.get("seed", 0) % WOBBLE_SEED_STEP
        if going and end and abs(end[0] - w["at"][0]) < ON_POINT:
            w.update(went_on(end[2], end[1] - end[2].get("phase", 0.0)))
            if not w["phase"]:
                del w["phase"]
        phase = w.get("phase", 0.0)
        if not w.get("free"):  # rounds to whole half waves unless free
            waves = max(phase + 0.5, round(2.0 * (phase + w["rate"] * beats * speed_mean(w))) / 2.0)
            fit_speed(w, beats, waves - phase)
        end = (w["at"][1], phase + w["rate"] * beats * speed_mean(w), w)


def wobble_part(n, t, span):
    """Note n's wobbles from beat t for span beats, cut to that part (u 0..1), or None if none is left."""
    size, off = max(n["len"], 1e-12), t - n["t"]
    out = []
    for w in n.get("wobble") or ():
        a, b = w["at"][0] * size, w["at"][1] * size  # beats from the note's start
        lo, hi = max(a, off), min(b, off + span)
        if hi - lo <= 1e-9 or b - a <= 1e-12:
            continue
        run = dict(cut_depth(w, (lo - a) / (b - a), (hi - a) / (b - a)),
                   at=[round((lo - off) / span, 9), round((hi - off) / span, 9)])
        if lo > a + 1e-12:
            run.update(went_on(w, w["rate"] * (lo - a) if not w.get("speed") else
                               float(run_waves(w, w["at"][0] + (lo - a) / size, size))))
        out.append(run)
    return out or None


ON_POINT = 1e-9  # a cut this close to a point counts as on it (saved points are rounded to 9 places)


def bend_part(n, t, span, bits=8):
    """Note n's bend line from beat t for span beats as its own line (u 0..1), or None if flat at 0. A curved cut piece
    becomes `bits` straight ones."""
    pts = n.get("bend")
    if not pts:
        return None
    size = max(n["len"], 1e-12)
    u0, u1 = (t - n["t"]) / size, (t + span - n["t"]) / size

    def at(u):
        return float(line_at(pts, min(1.0, max(0.0, u))))
    if u1 - u0 <= 1e-12:
        out = [[0.0, at(u0)]]
    else:
        xs = [p[0] for p in pts]
        # piece the cut starts in; -1 = before the line
        first = int(np.searchsorted(xs, u0 + ON_POINT, side="right")) - 1
        # nodes: cut start, points inside, cut end; (beat, value, curved, on a point, handle back)
        on = 0 <= first < len(pts) - 1 and abs(xs[first] - u0) < ON_POINT
        # curved by its curve number or Bézier handles
        nodes = [(u0, pts[first][1] if on else at(u0), piece_curved(pts, first) if 0 <= first < len(pts) - 1 else
                  False, on, pts[first][2:] if on else ())]
        inside = [j for j, x in enumerate(xs) if u0 + ON_POINT < x < u1 - ON_POINT]
        for j in inside:  # the last point too: its handle back stays for a note made longer (2026-11-13)
            nodes.append((xs[j], pts[j][1], piece_curved(pts, j), True, pts[j][2:]))
        # end on a point: its value (on a jump, the first one's); handle back kept
        last = next((p for p in pts if abs(p[0] - u1) < ON_POINT), None)
        nodes.append((u1, at(u1) if last is None else last[1], False, last is not None,
                      last[2:] if last is not None else ()))
        out, whole = [], []  # whole[k]: piece out[k] -> out[k + 1] is an uncut piece of the line
        for (a, va, curve, on_a, tail), (b, _, _, on_b, _) in zip(nodes, nodes[1:]):
            if curve and not (on_a and on_b) and b > a:  # a curve cut through is sampled into short straight pieces
                out.append(with_handles([a, va], handles([0, 0, *tail])))  # the start point keeps its handle back
                # (2026-11-13)
                out += [[a + (b - a) * i / bits, at(a + (b - a) * i / bits)] for i in range(1, bits)]
                whole += [False] * bits
            else:
                out.append([a, va] + (list(tail) if curve or handles([0, 0, *tail]) else []))
                whole.append(on_a and on_b)
        out.append(with_handles([u1, nodes[-1][1]], handles([0, 0, *nodes[-1][4]])))
        # handles only on whole pieces; a cut piece gets plain points
        out = [side_handles(p, k > 0 and whole[k - 1], k < len(whole) and whole[k]) if handles(p) else p
               for k, p in enumerate(out)]
        out = [with_handles(p, None) if len(p) > 2 and not handles(p) and not bend_of(p) else p for p in out]
        out = keep_forward([[(p[0] - u0) / (u1 - u0), *p[1:]] for p in out])
    return out if any(abs(p[1]) > 1e-9 or (h := handles(p)) and (abs(h[1]) > 1e-9 or abs(h[3]) > 1e-9)
                      for p in out) else None


def bend_from(n):
    """Fields a note made from note n (an arpeggio step) takes to play n's bend and wobbles by time."""
    if not bends(n):
        return {}
    return dict({f: n[f] for f in ("bend", "wobble") if n.get(f)},
                bend_at=list(n.get("bend_at") or (n["t"], n["len"])))


class LineArrays(tuple):
    """(beats, values, bends) of a line; .bez = (on, c1 beat, c1 value, c2 beat, c2 value) per piece when the line has
    handles, else None."""
    bez = None


def line_arrays(pts, every=None):
    """line_at's points as arrays (beats, values, bends), for many calls on one line."""
    if every:
        pts = [[pts[-1][0] - every, *pts[-1][1:]]] + list(pts) + [[pts[0][0] + every, *pts[0][1:]]]
    got = LineArrays((np.array([p[0] for p in pts], float), np.array([p[1] for p in pts], float),
                      np.array([bend_of(p) for p in pts])))
    if any(len(p) > 2 and isinstance(p[-1], dict) for p in pts):
        on = np.zeros(len(pts), bool)
        c = np.zeros((4, len(pts)))
        for j, (a, b) in enumerate(zip(pts, pts[1:])):
            if bez_piece(a, b) and b[0] > a[0]:
                on[j] = True
                c[:, j] = bez_controls(a, b)
        got.bez = (on, *c) if on.any() else None
    return got


def line_at(pts, beat, every=None, arrays=None):
    """A line's value at beat(s): through its points, flat outside; every = repeat length; arrays = a line_arrays result
    to reuse."""
    if every:
        beat = np.mod(np.asarray(beat, float), every)
    arrays = line_arrays(pts, every) if arrays is None else arrays
    xs, vs, bends = arrays
    beat = np.asarray(beat, float)
    if len(xs) == 1:
        return np.full(beat.shape, vs[0])
    j = np.clip(np.searchsorted(xs, beat, side="right") - 1, 0, len(xs) - 2)
    w = xs[j + 1] - xs[j]
    u = np.where(w > 0, np.clip((beat - xs[j]) / np.where(w > 0, w, 1.0), 0.0, 1.0), 1.0)
    out = vs[j] + (vs[j + 1] - vs[j]) * bent_part(u, bends[j])
    bez = getattr(arrays, "bez", None)
    if bez is not None:  # Bézier pieces: a Sketch point's handles (2026-11-13)
        on = bez[0][j] & (w > 0)
        if on.any():
            k = j[on]
            x = xs[k] + u[on] * w[on]
            out = np.array(out, float)
            args = (x, xs[k], bez[1][k], bez[3][k], xs[k + 1], vs[k], bez[2][k], bez[4][k], vs[k + 1])
            fast = compiled("bez_solve")
            if fast is not None:  # compiled loop, same bits, about 2/3 the time (2026-11-13)
                got = np.empty(len(x))
                fast.bez_solve(*(np.ascontiguousarray(a, float) for a in args), NEWTON_ROUNDS, got)
                out[on] = got
            else:
                out[on] = bez_at(*args)
    return out


def sustained(pts, every, at, u, held):
    """Value u beats into a note held `held` beats: the line is held at `at` until the note ends, then falls back over
    the rest."""
    u = np.maximum(0.0, np.asarray(u, float))
    held = np.broadcast_to(np.asarray(held, float), u.shape)
    d = u - held
    fall = every - at
    top = float(line_at(pts, at))
    gone = np.clip(d / fall, 0.0, 1.0) if fall > 1e-12 else np.ones(u.shape)
    after = line_at(pts, at + np.clip(d, 0.0, max(fall, 0.0))) + (line_at(pts, np.minimum(held, at)) - top) * (1 - gone)
    after = np.clip(after, 0.0, 1.0)  # a fast fall can go under 0: clipped
    return np.where(d < 0, line_at(pts, np.minimum(u, at)), after)


def same_points(a, b):
    """True if two lines' points match to a millionth."""
    def same(x, y):
        return x == y if isinstance(x, str) or isinstance(y, str) else abs(x - y) < 1e-6
    return len(a) == len(b) and all(len(p) == len(q) and all(map(same, p, q)) for p, q in zip(a, b))


def adsr_line(attack, decay, sustain, release):
    """ADSR envelope as (points, sustain point, length) in beats; rise late, drops fast, like the ready-made
    envelopes."""
    pts = [[0.0, 0.0, -FAST]] if attack > 0 else []
    if decay > 0:
        pts.append([attack, 1.0, FAST])
    at = attack + decay
    pts.append([at, sustain, FAST] if release > 0 else [at, sustain])
    if release > 0:
        pts.append([at + release, 0.0])
    return pts, at, max(LOOP[0], at + release)


def filter_line(cutoff, amount, attack, decay, sustain, release):
    """Filter Cutoff line for Amount x ADSR from each note's start: (points, sustain point, length); None, None when
    flat at Cutoff."""
    if abs(amount) < 1e-9:
        return [[0.0, cutoff]], None, None
    pts, at, every = adsr_line(attack, decay, sustain, release)
    return [[p[0], min(1.0, max(0.0, cutoff + amount * p[1])), *p[2:]] for p in pts], at, every


def env_line(e, x):
    """adsr_line's line at x beats, worked out directly (faster than line_at: its bends are squares)."""
    a, d, s, r = e["attack"], e["decay"], e["sustain"], e["release"]
    at = a + d
    top = 1.0 if d > 0 else s  # no decay: rise straight to the sustain level
    rise = top * np.clip(x / a, 0.0, 1.0) ** 2 if a > 0 else np.full(x.shape, top)
    fall = 1.0 + (s - 1.0) * (1.0 - (1.0 - np.clip((x - a) / d, 0.0, 1.0)) ** 2) if d > 0 else rise
    out = np.where(x < a, rise, fall)
    if r > 0:
        out = np.where(x < at, out, s * (1.0 - np.clip((x - at) / r, 0.0, 1.0)) ** 2)
    return out


def env_value(e, u, held):
    """MOD tab envelope u beats after the note's start for a note held `held` beats (as sustained, on adsr_line)."""
    u = np.maximum(0.0, u)
    held = np.broadcast_to(np.asarray(held, float), u.shape)
    at = e["attack"] + e["decay"]
    fall = max(LOOP[0], at + e["release"]) - at
    dd = u - held
    gone = np.clip(dd / fall, 0.0, 1.0) if fall > 1e-12 else np.ones(u.shape)
    after = env_line(e, at + np.clip(dd, 0.0, max(fall, 0.0))) + (env_line(e, np.minimum(held, at))
                                                                  - e["sustain"]) * (1 - gone)
    return np.where(dd < 0, env_line(e, np.minimum(u, at)), np.clip(after, 0.0, 1.0))


def loop_on(pts, every):
    """A line squeezed into one repeat of `every` beats: first point at 0, last at the end."""
    a, b = pts[0][0], pts[-1][0]
    if b - a < 1e-9:
        return [[0.0, pts[0][1]], [every, pts[0][1]]]
    return [[(p[0] - a) / (b - a) * every, *p[1:]] for p in pts]


def loop_off(pts, every, a, b):
    """Undoes loop_on: one repeat's points stretched back to a line from beat a to b."""
    return [[a + p[0] / every * (b - a), *p[1:]] for p in pts]


def loop_shape(kind, every, seed=None, name=None):
    """One repeat's points for a shape kind or effect `name`; envelopes end where the effect does nothing; Volume rises
    late (user)."""
    top, still = (1.0, 0.5) if name == "pitch" else (1.0, 0.0)
    if kind == "drop":
        pts = [(0, top, FAST), (1, still)]
    elif kind == "rise":
        pts = [(0, 0.0, -FAST if name == "volume" else FAST), (1, still if name == "pitch" else top)]
    elif kind == "pluck":
        pts = [(0, still), (0.15, 0.8 if name == "pitch" else top, FAST), (1, still)]
    elif kind == "sine":  # quarter waves as bent lines; the bend b puts the middle at sin 45 degrees
        b = math.sqrt(2.0) - 1.0
        pts = [(0, 0.5, b), (0.25, 1, -b), (0.5, 0.5, b), (0.75, 0, -b), (1, 0.5, b)]
    elif kind == "steps":  # a step = two points at one spot
        pts = []
        for i, v in enumerate(np.random.default_rng(seed).random(8)):
            pts += [(i / 8, float(v)), ((i + 1) / 8, float(v))]
    else:
        pts = LOOP_SHAPES[kind]
    return [[p[0] * every, round(p[1], 4), *p[2:]] for p in pts]


def shifted_line(pts, d):
    """An effect line's points d beats later; before beat 0 it starts at its value there."""
    if not pts:
        return pts
    moved = [[p[0] + d, *p[1:]] for p in pts]
    if moved[0][0] >= 0:
        return moved
    keep = [p for p in moved if p[0] > 0]
    head = [0.0, float(line_at(pts, -d))]
    last = [p for p in moved if p[0] <= 0][-1]  # keeps the bend of the last point cut off
    if keep and len(last) > 2:
        head.append(last[2])
    return [head] + keep


def turned_repeat(pts, d, every):
    """One repeat's points for a repeat starting d beats later: points past its end wrap round to its start."""
    s = d % every
    if s < 1e-12 or every - s < 1e-12:
        return pts
    moved = [[p[0] + s, *p[1:]] for p in pts]
    over = [[p[0] - every, *p[1:]] for p in moved if p[0] >= every - 1e-12]
    return [[max(0.0, p[0]), *p[1:]] for p in over] + [p for p in moved if p[0] < every - 1e-12]
