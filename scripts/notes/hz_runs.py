"""Hz bass tones into repeats: the lines as heard (live), each tone's run of waves (held part, slides, glides, falls
after the note), Auto / fixed / mixed gates, and the red line (heard)."""

import bisect
import functools
import json
import math

import numpy as np

from notes.hz_settings import (ADSR_KNOBS, FILTER_KNOBS, FILTER_START, GLIDE_CURVE, MOD_BOXES, MOD_NEED_LINE,
                               NEUTRAL, NOTE_BEND_MOST, VIBRATO, VIBRATO_RATE, bend_range, clean_tempo_steps, hz_of, tempo_at,
                               tempo_changes, tempo_key, keyed_tempo)
from notes.hz_lines import adsr_line, bends, filter_line, note_bend
from notes.hz_glide import cached, chains, glide, glide_left, legato_links, links, note_span, pitch, slide_part
from notes.hz_modulate import fx_at, longest_fall, plain_base, rack_tail, setting_at
from notes.hz_arp import arpeggiated


def live(hz, left=0.0):
    """hz as heard: Arpeggio played out, switched-off effects removed; left = the shape's left edge"""
    if hz.get("arp") and hz.get("tones"):  # arp dropped, so a second live() does not play it again
        arp = hz["arp"]
        hz = {k: v for k, v in hz.items() if k not in ("arp", "_memo")}  # _memo dropped too: it caches the old tones
        hz["tones"] = arpeggiated(hz["tones"], arp, left, hz)
    fx = hz.get("fx") or {}
    boxes_off = (hz.get("bypass") or {}).get("boxes", ())
    if ("volume" not in fx and "volume" not in boxes_off and any(
            link["to"] in ADSR_KNOBS for link in (hz.get("mod") or {}).get("links", ()))):
        # no Volume line but the ADSR knobs are linked: a full, flat Volume line
        pts, at, every = adsr_line(0.0, 0.0, 1.0, 0.0)
        hz = {k: v for k, v in hz.items() if k != "_memo"}
        hz.update(fx=dict(fx, volume=pts), loop=dict(hz.get("loop") or {}, volume=every),
                  sustain=dict(hz.get("sustain") or {}, volume=at), **{"from": dict(hz.get("from") or {}, volume="note")})
        fx = hz["fx"]
    if ("cc_cutoff" not in fx and "filter" not in boxes_off and any(
            link["to"] in FILTER_KNOBS for link in (hz.get("mod") or {}).get("links", ()))):
        # no Cutoff line but the Filter knobs are linked: a flat line in the middle
        hz = {k: v for k, v in hz.items() if k not in ("_memo", "filter")}
        hz["fx"] = fx = dict(fx, cc_cutoff=filter_line(**FILTER_START)[0])
    missing =[link["to"] for link in (hz.get("mod") or {}).get("links", ()) if link["to"] in MOD_BOXES
               and link["to"] not in fx and link["to"] not in MOD_NEED_LINE and MOD_BOXES[link["to"]] not in boxes_off]
    if missing:  # missing lines start where they do nothing; the MOD tab's links move them from there
        hz = dict(hz, fx=dict(fx, **{name: [[0.0, NEUTRAL.get(name, 0.0)]] for name in missing}))
        hz.pop("_memo", None)
    off = hz.get("off")
    if not off:
        return hz
    out = {k: v for k, v in hz.items() if k not in ("fx", "loop", "off", "amount", "from", "fit", "sustain")}
    fx = {k: v for k, v in (hz.get("fx") or {}).items() if k not in off}
    loop = {k: v for k, v in (hz.get("loop") or {}).items() if k in fx}
    amount = {k: v for k, v in (hz.get("amount") or {}).items() if k in loop}
    froms = {k: v for k, v in (hz.get("from") or {}).items() if k in loop}
    fit = [k for k in hz.get("fit") or () if k in froms]
    sustain = {k: v for k, v in (hz.get("sustain") or {}).items() if k in froms}
    return dict(out, **({"fx": fx} if fx else {}), **({"loop": loop} if loop else {}),
                **({"amount": amount} if amount else {}), **({"from": froms} if froms else {}),
                **({"fit": fit} if fit else {}), **({"sustain": sustain} if sustain else {}))


def tails(hz):
    """{tone id: beats its sound goes on past its end}: falls after a slide chain's end, cut where the same pitch starts
    again (else both tones repeat: twice as many)"""
    hz = live(hz)
    fall = longest_fall(hz)
    tones = hz.get("tones") or ()
    if fall <= 1e-12 or not tones:
        return {}
    joined = legato_links(hz.get("voice"), tones)
    got = chains(tones, joined)
    starts = {}
    for n in tones:
        starts.setdefault(pitch(n), []).append(n["t"])
    for s in starts.values():
        s.sort()
    leaving = {a["id"] for a, _, _ in links(tones)} | {a["id"] for a, _ in joined}
    out = {}
    for n in tones:
        end = n["t"] + n["len"]
        if n["id"] in leaving or end < got[n["id"]][1] - 1e-9:  # only the last tone of a chain gets a tail
            continue
        same = starts[pitch(n)]
        k = bisect.bisect_left(same, end - 1e-9)
        nxt = same[k] if k < len(same) else math.inf
        if min(fall, nxt - end) > 1e-9:
            out[n["id"]] = min(fall, nxt - end)
    return out


def sound_span(hz):
    """beats until the tones, their falls and the effects' tail (rack_tail) are all over"""
    hz = live(hz)
    got, tones = tails(hz), hz.get("tones") or ()
    end = max((n["t"] + n["len"] + got.get(n["id"], 0.0) for n in tones), default=0.0)
    return end + rack_tail(hz) if tones else end


def glides(hz):
    """{tone id: [pitch it glides in from, ...]}, from glide_tones"""
    return {k: [pitch(a) for a in v] for k, v in glide_tones(hz).items()}


def glide_tones(hz):
    """{tone id: [tones it glides in from]}: the notes that ended last before it starts ("touching": only right where it
    starts); chord to chord none, not into a slid-to note, not from the same pitch"""
    voice = hz.get("voice") or {}
    tones = hz.get("tones") or ()
    if not (voice.get("glide") or glide_moved(hz)) or len(tones) < 2:
        return {}
    slid = {b["id"] for _, b, _ in links(tones)}
    ended = sorted(tones, key=lambda n: n["t"] + n["len"])
    ends = [n["t"] + n["len"] for n in ended]
    out, i = {}, 0
    order = sorted(tones, key=lambda n: n["t"])
    while i < len(order):
        t = order[i]["t"]
        j = i
        while j < len(order) and order[j]["t"] <= t + 1e-9:
            j += 1
        chord, i = order[i:j], j
        k = bisect.bisect_right(ends, t + 1e-9)
        if not k or (voice.get("touching") and ends[k - 1] < t - 1e-9):
            continue
        last, before = ends[k - 1], []
        while k and ends[k - 1] >= last - 1e-9:
            before.append(ended[k - 1])
            k -= 1
        if len(before) > 1 and len(chord) > 1:
            continue
        for b in chord:
            got = [a for a in before if abs(pitch(a) - pitch(b)) > 1e-9]
            if got and b["id"] not in slid:
                out[b["id"]] = got
    return out


def glide_moved(hz):
    """True when the MOD tab moves Glide and its box is on: notes may glide at Glide 0"""
    return (any(link["to"] == "glide" for link in (hz.get("mod") or {}).get("links", ()))
            and plain_base(hz, "glide") is not None)


def glide_of(hz, n, key):
    """note n's glide time or curve (key): as set, or as the MOD tab moves it at the note's start"""
    base = plain_base(hz, key)
    if base is None:
        return 0.0 if key == "glide" else GLIDE_CURVE
    return float(setting_at(hz, key, base, np.array([n["t"]]), n)[0])


def slide_knob(hz, a):
    """curve an untouched slide out of tone a follows (hz_glide.slide_part); None = straight, when Glide is off for a"""
    return glide_of(hz, a, "curve") if glide_of(hz, a, "glide") > 0 else None


def wave(hz, ppq, key, limit=None, whole=None, bpm=None):
    """Gate in ticks of one wave of key's tone. limit: Auto's threshold in cents; a tone held still within it gets whole
    ticks. whole: True / False forces whole ticks or not. bpm: tempo there, else hz["bpm"]."""
    gate = ppq * (hz["bpm"] if bpm is None else bpm) / 60.0 / hz_of(key, hz["cents"])
    if whole is None:
        whole = hz.get("fixed") or (limit is not None and off_cents(gate) <= limit + 1e-9)
    return max(1.0, math.floor(gate + 0.5) if whole else gate)


def off_cents(gate):
    """cents a whole-tick gate is off the exact gate (in ticks)"""
    whole = max(1.0, math.floor(gate + 0.5))
    return abs(1200.0 * math.log2(gate / whole))


def own_gate(n):
    """tone's own gate: True = fixed, False = mixed, None = the Hz bass's"""
    return {"fixed": True, "mixed": False}.get((n or {}).get("gate"))


def held_fixed(hz, ppq, n):
    """True when held tone n gets fixed gates"""
    own = own_gate(n)
    if own is not None:
        return own
    got = auto_state(hz, ppq, n)
    return bool(hz.get("fixed")) if got is None else got[2]


def threshold(hz, n=None):
    """Auto threshold in cents for tone n, or None when the gates aren't Auto"""
    if hz.get("auto") is None:
        return None
    return (n or {}).get("auto", hz["auto"])


def auto_state(hz, ppq, n):
    """held tone n with Auto or own gates: (off cents, threshold, gets fixed gates); None when neither"""
    limit, own = threshold(hz, n), own_gate(n)
    if own is not None:
        limit = None
    elif limit is None:
        return None
    off = off_cents(ppq * tempo_at(hz, n["t"]) / 60.0 / hz_of(pitch(n), hz["cents"]))
    if own is None and tempo_changes(hz, n["t"], n["t"] + n["len"]):  # the tempo moves under it: mixed (user)
        return off, limit, False
    return off, limit, own if own is not None else off <= limit + 1e-9


def auto_picks(hz, ppq):
    """True / False per tone for fixed gates under Auto (one for a Hz bass with no tones); None without Auto; the same
    picks give the same notes"""
    if hz.get("auto") is None:
        return None
    if not hz.get("tones"):
        return (off_cents(ppq * hz["bpm"] / 60.0 / hz_of(hz["key"], hz["cents"])) <= hz["auto"] + 1e-9,)
    return tuple(auto_state(hz, ppq, n)[2] for n in hz["tones"])


# shortcut: Arpeggio with a fall reads lines per note (~1.5 s at 4,096 notes); read once per run if long arpeggios get
# used
def tone_runs(hz, left, ppq, keys=None):
    """Tone stretches as [(start ticks, next wave's start, whose)], whose = (tone, None) or (slid from, slid to);
    unrounded. A wave runs on across a join like a synth's oscillator (no cut there). Worked out in time order, each
    bent by the Pitch line as made; keys = an extra bend (OSC B's tune)"""
    tones = hz["tones"]
    ls = links(tones)
    tail = tails(hz)
    gl = glide_tones(hz)
    legato = {}
    for p, n in legato_links(hz.get("voice"), tones):
        legato.setdefault(n["id"], p)  # several to one: the first wins
    ins, outs = {}, {}
    for i, (a, b, s) in enumerate(ls):
        ins.setdefault(b["id"], []).append(min(s["in"], b["len"]))
        outs.setdefault(a["id"], []).append(i)
    pitched = "pitch" in (hz.get("fx") or {})
    most = NOTE_BEND_MOST  # a note's own bend has no Range knob
    moving = bool(hz.get("tempo"))  # under a tempo line: each wave at the tempo where it starts
    bend = pitched or keys is not None or any(bends(n) for n in tones) or moving

    def bpm(t):  # tempo at tick t; None = hz["bpm"]
        return tempo_at(hz, t / ppq - left) if moving else None
    own, made = {}, {}

    def own_bend(n, beat):  # tone n's own bend line at beat, in keys
        got = note_bend(n, np.array([beat]), most)
        return 0.0 if got is None else float(got[0])
    held = {}  # tone id -> held part (waves, start, gate, end)
    carry = {}  # tone id with no held part -> (where what reached it ended, where placed)
    reach = {}  # tone id -> (end of the first slide into it, end as placed)

    def run(starts, nexts, whose):
        starts, nexts = np.asarray(starts, float), np.asarray(nexts, float)
        if pitched:
            starts, nexts = bent(hz, left, ppq, starts, nexts, whose[0])
        mine = whose[0] if whose[1] is None and bends(whose[0]) else None  # a note's own bend: its held part and glides
        # in
        if keys is not None or mine is not None:
            starts, nexts = bent(hz, left, ppq, starts, nexts, keys=lambda b: (
                (keys(b, whose[0]) if keys is not None else 0.0)
                + (note_bend(mine, b, most) if mine is not None else 0.0)))
        return starts, nexts, whose

    def next_wave(p, at):  # tick where tone p's sound next ends a wave at or after `at`; None if not sounding
        h = held.get(p["id"])
        if h is None:
            c = carry.get(p["id"])
            return c[0] if c is not None and c[0] >= at - 1e-6 else None
        starts, nexts, s, gate, e = h
        if e < at - 1e-6 or at < s:
            return None
        if not bend:
            return s + math.ceil((at - s) / gate - 1e-9) * gate
        ends = np.append(starts[:1], nexts)
        return float(ends[min(int(np.searchsorted(ends, at - 1e-6)), len(ends) - 1)])

    for n in sorted(tones, key=lambda n: (n["t"], n["t"] + n["len"])):
        me = n["id"]
        a = n["t"] + min(ins.get(me, ()), default=0.0)
        took = glide_of(hz, n, "glide") if me in gl else 0.0
        lead = None  # where the glide / Legato into it ends; the held part goes on from there
        at = (left + n["t"]) * ppq
        if took > 0:
            s, e = at, (left + n["t"] + min(took, n["len"])) * ppq
            if n["t"] + min(took, n["len"]) >= a - 1e-9 and len(gl[me]) == 1:
                a = n["t"] + min(took, n["len"])
                lead = e
            a = max(a, n["t"] + min(took, n["len"]))
            curve = glide_of(hz, n, "curve")
            for p in gl[me]:
                # from p's bent pitch; run adds n's own bend, so subtract it here
                k0 = pitch(p) + own_bend(p, n["t"]) - own_bend(n, n["t"])
                t = next_wave(p, at)
                part, after, t = [], [], s if t is None else t
                while t < e:
                    part.append(t)
                    t += wave(hz, ppq, pitch(n) + (k0 - pitch(n)) * glide_left((t - s) / (e - s), curve), bpm=bpm(t))
                    after.append(t)
                if part:
                    got = run(part, after, (n, None))
                    own.setdefault(id(n), []).append(got)
                    t = got[1][-1]
                if lead is not None:
                    lead = t
        elif me in legato and me not in ins:
            lead = next_wave(legato[me], at)
        b = n["t"] + n["len"] - min([min(ls[i][2]["out"], n["len"]) for i in outs.get(me, ())], default=0.0)
        b += tail.get(me, 0.0)
        placed, e = (left + a) * ppq, (left + b) * ppq
        r = reach.get(me)
        s = r[0] if r is not None and abs(r[1] - placed) < 1e-6 else placed if lead is None else lead
        if b > a and s < e:
            cuts = tempo_changes(hz, s / ppq - left, e / ppq - left) if moving else []
            if cuts:  # tempo changes: Auto gives mixed gates; Fixed or own fixed gives whole ticks
                whole = own_gate(n) if own_gate(n) is not None else bool(hz.get("fixed"))
                gate = wave(hz, ppq, pitch(n), whole=whole, bpm=bpm(s))
            else:
                gate = wave(hz, ppq, pitch(n), threshold(hz, n), own_gate(n), bpm=bpm(s))
            if gate == math.floor(gate) and s != placed:  # whole-tick waves start on a whole tick
                s = math.ceil(s - 1e-9)
            if cuts:  # each tempo stretch gets its own gate; a wave playing at a change finishes first
                parts, t = [], s
                for lo, hi in zip([s] + [(left + c) * ppq for c in cuts], [(left + c) * ppq for c in cuts] + [e]):
                    g = wave(hz, ppq, pitch(n), whole=whole, bpm=bpm(lo))
                    k = max(0, int(math.ceil((hi - t) / g - 1e-9)))
                    parts.append((t + g * np.arange(k), g))
                    t += g * k
                starts = np.concatenate([p for p, _ in parts])
                nexts = np.concatenate([p + g for p, g in parts])
            else:
                # - 1e-9: an exact N-wave tone must not get an extra wave at its end
                starts = s + gate * np.arange(max(1, int(math.ceil((e - s) / gate - 1e-9))))
                nexts = starts + gate
            got = run(starts, nexts, (n, None))
            own.setdefault(id(n), []).append(got)
            held[me] = (got[0], got[1], s, gate, e)
        elif s != placed:  # what reached it runs past its end: no held part
            carry[me] = (s, placed)
        for i in outs.get(me, ()):  # slides out of it, in step with it
            _, c, link = ls[i]
            x0, x1, k0, k1 = glide(n, c, link)
            if x1 - x0 < 1e-12:
                continue
            k0, k1 = k0 + own_bend(n, x0), k1 + own_bend(c, x1)  # from / to the bent pitches
            knob = slide_knob(hz, n)
            s0, e0 = (left + x0) * ppq, (left + n["t"] + n["len"]) * ppq
            s1, e1 = (left + c["t"]) * ppq, (left + x1) * ppq
            t = s0
            if me in held and s0 >= held[me][2]:
                t = next_wave(n, s0)
            elif me in carry and carry[me][1] <= s0 + 1e-6:
                t = max(s0, carry[me][0])
            gap = s1 - e0 > 1e-6
            made[i] = []
            for end in (e0, e1) if gap else (e1,):
                part, after = [], []
                while t < end:
                    part.append(t)
                    t += wave(hz, ppq, k0 + (k1 - k0) * slide_part((t - s0) / (e1 - s0), link, knob), bpm=bpm(t))
                    after.append(t)
                if part:
                    got = run(part, after, (n, c))
                    made[i].append(got)
                    t = got[1][-1]
                t = max(t, s1)
            if c["id"] not in reach and abs((left + c["t"] + min(ins[c["id"]])) * ppq - e1) < 1e-6:
                reach[c["id"]] = (t, e1)
    out = [got for n in tones for got in own.get(id(n), ())]
    for i in range(len(ls)):
        out.extend(made.get(i, ()))
    return out


def follows(hz, items):
    """Per stretch: (index of the stretch its sound goes on from or -1, chained?); chained = same chain of slides /
    Legato"""
    tones = hz.get("tones") or ()
    span = cached(hz, "chains", lambda: chains(tones, legato_links(hz.get("voice"), tones)))
    gl = {k: {p["id"] for p in v} for k, v in glide_tones(hz).items()}
    order = sorted(range(len(items)), key=lambda i: items[i][1])
    ends = [items[i][1] for i in order]
    out = []
    for i, (s, _, n0, _) in enumerate(items):
        got, k = (-1, False), bisect.bisect_right(ends, s + 1e-6)
        while k > 0 and ends[k - 1] > s - 1.0 - 1e-6:
            k -= 1
            j = order[k]
            m0, m1 = items[j][2], items[j][3]
            if j == i:
                continue
            chained = span.get(m0["id"]) is not None and span.get(m0["id"]) == span.get(n0["id"])
            if chained or (m1 or m0)["id"] in gl.get(n0["id"], ()):
                got = (j, chained)
                break
        out.append(got)
    return out


def bent(hz, left, ppq, starts, nexts, tone=None, keys=None):
    """moves a stretch's repeats by the pitch line (or keys) -> (starts, nexts) in ticks; spaced by adding up the tone
    over time, so a big bend keeps its timing. tone: for a per-note line; keys: another bend, beats -> keys (OSC B's
    tune)"""
    t = np.append(starts, nexts[-1])
    up = ((fx_at(hz, "pitch", t / ppq - left, tone) - 0.5) * 2.0 * bend_range(hz) if keys is None
          else keys(t / ppq - left))
    f = 2.0 ** (up / 12.0)
    phase = np.concatenate([[0.0], np.cumsum((f[:-1] + f[1:]) / 2.0)])  # waves in placed-wave units (1 at f = 1)
    n = max(1, int(math.ceil(phase[-1] - 1e-9)))
    at = np.interp(np.arange(n + 1, dtype=float), phase, t)
    past = np.arange(n + 1) > phase[-1]  # past the last placed end, the wave carries on at the last rate
    at[past] = t[-1] + (np.arange(n + 1)[past] - phase[-1]) * (nexts[-1] - starts[-1]) / f[-1]
    return at[:-1], at[1:]


def repeat_limits(hz, left, ppq, starts):
    """per repeat start: the tick its sound ends (touching tones' end, falls included)"""
    at, ends = cached(hz, ("limits", left, ppq), lambda: _spans(hz, left, ppq))
    return ends[np.maximum(np.searchsorted(at, starts, "right") - 1, 0)]


def _spans(hz, left, ppq):
    """joined sounding stretches: (start ticks a hair early, end ticks), falls included"""
    spans, tail = [], tails(hz)
    for n in sorted(hz["tones"], key=lambda n: n["t"]):
        end = n["t"] + n["len"] + tail.get(n["id"], 0.0)
        if spans and n["t"] <= spans[-1][1] + 1e-9:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([n["t"], end])
    at = np.array([(left + a) * ppq for a, _ in spans]) - 1e-6
    return at, np.array([math.floor((left + b) * ppq + 0.5) for _, b in spans], np.int64)


def _whole(v):
    return np.floor(v + 0.5).astype(np.int64)


def vibrato_keys(hz, beat, tone, before=None):
    """Vibrato keys at beat (0 without it) and (last beat, turns, Rate) for the next stretch; red line only before:
    (last beat, turns, Rate) of the stretch before in its chain"""
    depth = fx_at(hz, "vibrato", beat, tone) if "vibrato" in (hz.get("fx") or {}) and len(beat) else None
    if depth is None or not np.any(depth):
        return 0.0, None
    span = note_span(hz, beat, tone)
    since = beat - (tone["t"] if span is None else span[0])
    base = plain_base(hz, "vibrato_rate")
    if any(link["to"] == "vibrato_rate" for link in (hz.get("mod") or {}).get("links", ())) and base is not None:
        rate = setting_at(hz, "vibrato_rate", base, beat, tone)
        first = rate[0] * since[0] if before is None else before[1] + before[2] * (beat[0] - before[0])
        turns = first + np.concatenate([[0.0], np.cumsum(rate[:-1] * np.diff(beat))])
        last = (float(beat[-1]), float(turns[-1]), float(rate[-1]))
    else:
        turns, last = (hz.get("lfo") or {}).get("vibrato_rate", VIBRATO_RATE) * since, None
    return -12.0 * np.log2(1.0 + VIBRATO * depth * np.sin(2.0 * np.pi * turns)), last


@functools.lru_cache(maxsize=16)
def _heard(hz_json, left, ppq, bpm):
    hz = dict(hz_of_text(hz_json), _memo={})
    played = {"bpm": keyed_tempo(bpm[1])[0][1], "tempo": keyed_tempo(bpm[1])} if isinstance(bpm, tuple) \
        else {"bpm": bpm}
    out, runs = [], list(tone_runs(hz, left, ppq))
    after = follows(hz, [(s[0], e[-1], w[0], w[1]) for s, e, w in runs])
    lasts = {}
    for i in sorted(range(len(runs)), key=lambda i: runs[i][0][0]):  # by start: the stretch a stretch goes on from
    # comes first
        starts, nexts, whose = runs[i]
        limits = repeat_limits(hz, left, ppq, starts)
        j, chained = after[i]
        wobble, lasts[i] = vibrato_keys(hz, starts / ppq - left, whose[0], lasts.get(j) if chained else None)
        mean = nexts - starts  # mean wave length: mixed gates average to this
        starts, nexts = _whole(starts), _whole(nexts)
        gates = np.maximum(nexts - starts, 1)  # whole-tick gate, at least 1 tick
        now = tempo_at(played, starts / ppq - left)
        keys, mean = (69.0 + 12.0 * np.log2(ppq * now / 60.0 / 440.0 / g) - hz["cents"] / 100.0 + wobble
                      for g in (gates, mean))
        ends = np.minimum(nexts, limits)
        keep = ends > starts
        if keep.any():
            out.append((i, starts[keep] / ppq - left, ends[keep] / ppq - left, keys[keep], mean[keep]))
    return [got[1:] for got in sorted(out, key=lambda got: got[0])]


def heard(hz, left, ppq, bpm):
    """placed tones as heard at this PPQ and BPM (red line): per stretch (start beat, end beat, keys, average keys).
    Whole-tick repeats are off a little: keep it, it is what is heard. Mixed gates average to the wanted pitch. bpm:
    number or tempo line"""
    if isinstance(bpm, (list, tuple)):
        steps = bpm if _cleaned(bpm) else clean_tempo_steps([list(p) for p in bpm])
        bpm = ("tempo", tempo_key(steps)) if steps else float(bpm[0][1])
    return _heard(hz_text(live(hz, left)), left, ppq, bpm if isinstance(bpm, tuple) else float(bpm))


def hz_text(hz):
    """hz as cache-key text; tempo line as a key (hz_of_text reverses it)"""
    return json.dumps(dict(hz, tempo=tempo_key(hz["tempo"])) if hz.get("tempo") else hz, sort_keys=True)


def hz_of_text(text):
    hz = json.loads(text)
    if isinstance(hz.get("tempo"), int):
        hz["tempo"] = keyed_tempo(hz["tempo"])
    return hz


_CLEAN = {}  # id(tempo line) -> line, once found clean


def _cleaned(steps):
    if _CLEAN.get(id(steps)) is steps:
        return True
    if not isinstance(steps, list) or clean_tempo_steps([list(p) for p in steps]) != steps:
        return False
    if len(_CLEAN) > 16:
        _CLEAN.clear()
    _CLEAN[id(steps)] = steps
    return True


@functools.lru_cache(maxsize=16)
def repeat_squares(hz_json, left, ppq):
    hz = dict(hz_of_text(hz_json), _memo={})
    got = [s for s, _, _ in tone_runs(hz, left, ppq)]
    if not got:
        return np.zeros((0, 2), np.int64)
    starts = np.concatenate(got)
    return repeat_grid(starts, repeat_limits(hz, left, ppq, starts))[0]


def repeat_grid(starts, limits):
    """repeats (start, sound end ticks) -> whole-tick (start, end) rows, each ending at the next start; and the repeat
    index of each row"""
    if not len(starts):
        return np.zeros((0, 2), np.int64), np.zeros(0, np.int64)
    starts = _whole(starts)
    order = np.argsort(starts, kind="stable")
    starts, limits = starts[order], limits[order]
    first = np.concatenate([[True], starts[1:] != starts[:-1]])
    at = np.flatnonzero(first)
    order = order[at]
    starts, limits = starts[at], np.maximum.reduceat(limits, at)  # two lines on one tick = one note (longest limit)
    ends = np.minimum(np.concatenate([starts[1:], limits[-1:]]), limits)
    keep = ends > starts
    out = np.column_stack([starts, ends])[keep]
    out.setflags(write=False)
    return out, order[keep]
