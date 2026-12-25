"""Hz bass settings: every limit and starting value, and the checks that clean saved settings (hzbass.py's
docstring says what each setting does)."""

import bisect
import math

import numpy as np


HZ_DEFAULTS = {"key": 33, "cents": 0.0}
MIN_LEN = 1 / 65536  # beats: shortest tone; under one tick at the highest PPQ
BPM_LIMITS = (60_000_000 / 0xFFFFFF * 0.999, 60_000_000.0)  # BPM a MIDI file can hold (notes.tempo's limits)
LONGEST = 1e7  # beats: a tone past this is a changed file (engine.BEATS_FAR); left out
TUNE = 50.0  # cents: how far a placed tone can be tuned, either way
AUTO = 3.0  # cents: Auto gates' starting threshold
AUTO_MOST = 50.0  # cents: Auto gates' highest threshold; past half a key the tone is nearer the next key
RING_MOST = 60.0  # seconds: longest CC run-on typed (hz["ring"])
VEL_FX = ("volume", "sweep", "wah", "tremolo", "octave")  # effects that change velocity
WAVES = {"sine": lambda p: (1.0 + np.cos(2.0 * np.pi * p)) / 2.0,  # waveforms: loudness at p (0..1) over one wave
         "square": lambda p: (p < 0.5).astype(float),
         "saw": lambda p: 1.0 - p,
         "triangle": lambda p: 1.0 - np.abs(2.0 * p - 1.0)}
# effects that change the notes
NOTE_FX = ("slant", "groups", "offpitch", "noisy", "height", "height_rand", "vibrato", "pitch") + VEL_FX + tuple(WAVES)
# CC lines: no notes; sent as MIDI controllers on the notes' channels (hz_cc.py)
CC_FX = ("cc_cutoff", "cc_expression", "cc_volume", "cc_pan", "cc_wheel")
FX = NOTE_FX + CC_FX
WHEEL_KEYS = 12  # Pitch wheel line: keys up / down at its ends (sent as the bend range)
CC_DB = 60.0  # Expression / Channel volume: dB from silent (0) to full (top)
# value where an effect does nothing (0 for the others); CC lines: where a player starts (CC_START)
NEUTRAL = {"volume": 1.0, "pitch": 0.5, "height": 0.5, "cc_cutoff": 0.5, "cc_expression": 1.0, "cc_volume": 0.93,
           "cc_pan": 0.5, "cc_wheel": 0.5}
FLAT, RAMP, FULL = [[0.0, 0.5], [1.0, 0.5]], [[0.0, 0.0], [1.0, 1.0]], [[0.0, 1.0], [1.0, 1.0]]
# line an effect starts with, u 0..1 over the tones (or the view if none); CC lines flat
FX_START = dict({name: RAMP for name in NOTE_FX}, offpitch=FLAT, tremolo=FLAT, vibrato=FLAT, volume=FULL, pitch=FLAT,
                height=FLAT, **{name: [[0.0, NEUTRAL[name]], [1.0, NEUTRAL[name]]] for name in CC_FX})
CC_NUMBER = {"cc_cutoff": 74, "cc_expression": 11, "cc_volume": 7, "cc_pan": 10}  # (Pitch wheel is a pitch bend, so not
# here)
CC_START = {"cc_cutoff": 64, "cc_expression": 127, "cc_volume": 100, "cc_pan": 64, "cc_wheel": 8192}  # players' own
# starting values; every channel goes back to these after the CC lines (user)


def cc_midi(name, value):
    """CC line values (0..1) in, MIDI values out (an array)."""
    v = np.clip(np.asarray(value, float), 0.0, 1.0)
    if name == "cc_wheel":
        return np.minimum(16383, np.floor(v * 16384)).astype(np.int64)
    if name in ("cc_expression", "cc_volume"):
        with np.errstate(divide="ignore"):
            cc = np.round(127.0 * 10.0 ** ((v - 1.0) * CC_DB / 40.0))
        return np.where(v <= 0.0, 0, cc).astype(np.int64)
    return np.minimum(127, np.floor(v * 128)).astype(np.int64)


def cc_db(value):
    """CC line value in, its dB out (None when silent)."""
    cc = int(cc_midi("cc_volume", value))
    return 40.0 * math.log10(cc / 127.0) if cc else None
SUB = 16  # waveforms: hits per wave
SOFT = 0.003  # hits quieter than this share of full are left out
VIBRATO = 0.05  # vibrato at 1: pitch moves this share of the tone up and down
VIBRATO_RATE = 2.5  # per beat, unless hz["lfo"]["vibrato_rate"]
WAH = 8.0  # wah at 1: loud stripes over the keys
TREMOLO = 8.0  # tremolo at 1: times per beat
TREMOLO_DEPTH = 0.9  # how much quieter at the bottom, unless hz["lfo"]["tremolo_depth"]
# hz["lfo"]: tremolo_wait / tremolo_rise = beats before it starts / to reach full depth; sweep_track = how far the Sweep
# follows the note's key (-1 down, 1 up); bend_range = keys the Pitch line goes up at 1 and down at 0 (missing = PITCH)
LFO = {"vibrato_rate": (0.0, 64.0), "tremolo_depth": (0.0, 1.0), "tremolo_wait": (0.0, 64.0),
       "tremolo_rise": (0.0, 64.0), "sweep_track": (-1.0, 1.0), "bend_range": (1.0, 48.0)}
# Rate knob snapping (vibrato_timing / tremolo_timing; missing = free): free, or note lengths (straight, triplet,
# dotted)
TIMINGS = ("free", "straight", "triplet", "dotted")
BEND = 0.98  # how far a line between two points can bend (1 = a step)
LOOP = (1 / 256, 1024.0)  # beats: shortest and longest one repeat can be
FROM_MODES = ("note", "restart")  # hz["from"]: counted from each note's start once, or restarting at each note
# ready-made repeat shapes (u 0..1, value); sine and steps are made in loop_shape
LOOP_SHAPES = {"sine": None, "triangle": [(0, 0), (0.5, 1), (1, 0)], "saw_up": [(0, 0), (1, 1)],
               "saw_down": [(0, 1), (1, 0)], "square": [(0, 1), (0.5, 1), (0.5, 0), (1, 0)],
               "pump": [(0, 0), (0.1, 0.35), (0.35, 0.85), (1, 1)], "steps": None}
# envelopes, one per note, made in loop_shape
ENVELOPES = ("drop", "rise", "pluck")
FAST = 0.5  # their bend: fast first, then settling ((1 - u)^2, the drop the user heard best)
GROUPS = 6  # "groups" at 1: this many groups
NOTE_BEND_MOST = 127.0  # keys a note's own bend line goes each way at most (tone["bend"])
# the Range knob only moves the Pitch line, not this (user 2026-10-28)
WOBBLE_SHAPES = ("sine", "triangle", "saw", "square", "random", "pluck")  # wobble wave shapes; missing = sine
# (hz_lines.wave_of)
# Random wobble seed: a whole number of these; the wave there starts on the line; a cut or continued run adds the waves
# gone by, so heights stay the same
WOBBLE_SEED_STEP = 1 << 16
WOBBLE_RATE = 4.0  # default waves a beat for a new wobble (user 2026-10-28)
WOBBLE_RATE_MOST = 64.0  # most waves a beat
PITCH = 12.0  # "pitch" line: keys up at 1, down at 0 (0.5 = as placed); hz["lfo"]["bend_range"] overrides
OFF_PITCH = 0.02  # "offpitch" at 1: the highest key sits this share of the tone below the lowest
HEIGHT_MOST = 4.0  # "height" at 1: drawn wave this many times as tall (0.5 = as drawn, 0 = flat)
# hz["height_from"]: key row that stays put as the height changes (0..1 among keys; missing = middle)
HEIGHT_FROM = {"middle": 0.5, "bottom": 0.0, "top": 1.0}
# hz["mode"]: kind -> its settings (lowest, highest, where its knob starts); times in beats, rates in times a beat.
# fm: the wave's place pushed by a wobble ratio x the tone, depth falling to 0 over time (0: stays)
# pulse: only the first width of each wave, widening to half and back at rate
# sync: the wave restarted amount times as fast, rising over time
# growl: every repeat late by turns over every waves, up to amount x GROWL of a wave
# crush: notes moved onto a grid of amount^2 x CRUSH beats
MODES = {"fm": {"depth": (0.0, 1.0, 0.4), "ratio": (0.25, 16.0, 1.0), "time": (0.0, 64.0, 0.0)},
         "pulse": {"width": (0.02, 0.5, 0.25), "rate": (0.0, 64.0, 0.0)},
         "sync": {"amount": (1.0, 8.0, 3.0), "time": (0.0, 64.0, 0.0)},
         "growl": {"amount": (0.0, 1.0, 0.5), "every": (2.0, 8.0, 2.0)},
         "crush": {"amount": (0.0, 1.0, 0.5)}}
FM_INDEX = 5.0
GROWL = 0.5
CRUSH = 1 / 40
# hz["osc2"] (OSC B): octave / semi = octaves / keys from the note; fine = cents; level = loudness; shape = waveform
# amount
OSC2 = {"shape": (0.0, 1.0, 1.0), "octave": (-3.0, 3.0, 0.0), "semi": (-12.0, 12.0, 0.0), "fine": (-100.0, 100.0, 0.0),
        "level": (0.0, 1.0, 1.0)}
# hz["rack"] (Effects tab, in the order added; "off": True = switched off, kept): kind -> its settings (lowest, highest,
# where its knob starts). Times in beats, rates in times a beat:
# chorus: every other key up to depth cents higher and back; echo: repeats, time apart, each fade as loud as the one
# before; reverb: rings on for length, starting level as loud, waves scattered up to scatter x half a wave; flanger: a
# mix share of the keys
# (0.5 = every other key) hits late by up to depth x a wave and back; compressor: over threshold dB cut to 1 / ratio of
# how far it's over (reached in attack, let go in release), then gain dB louder
RACK = {"chorus": {"depth": (0.0, 100.0, 15.0), "rate": (0.0, 64.0, 0.5)},
        "flanger": {"rate": (0.0, 64.0, 0.25), "depth": (0.0, 1.0, 0.5), "mix": (0.0, 1.0, 0.5)},
        "echo": {"time": (1 / 64, 64.0, 0.75), "repeats": (1.0, 8.0, 3.0), "fade": (0.0, 1.0, 0.5)},
        "reverb": {"length": (1 / 16, 64.0, 2.0), "scatter": (0.0, 1.0, 0.5), "level": (0.0, 1.0, 0.5)},
        "compressor": {"threshold": (-48.0, 0.0, -12.0), "ratio": (1.0, 20.0, 4.0), "attack": (0.0, 64.0, 0.0),
                       "release": (0.0, 64.0, 0.25), "gain": (0.0, 24.0, 9.0)}}
# hz["arp"] (only while on): notes become fast runs through their pitches. chord = "placed" or chord steps; octaves =
# repeats up; pattern = order; speed = notes a beat; gate = share of each step played; swing = off-grid steps come late
ARP = {"speed": (0.25, 32.0, 4.0), "octaves": (1.0, 4.0, 1.0), "gate": (0.05, 1.0, 1.0), "swing": (0.0, 1.0, 0.0)}
ARP_PATTERNS = ("up", "down", "updown", "random", "steps")
# hz["arp"]["steps"]: own steps, looped; each = {note: held note (0 = rest), octave, level 0..1, length: share of Gate,
# tie: True = lasts into the next}; count = how many play
STEPS = 16
STEP = {"note": (0, 8, 1), "octave": (-2, 2, 0), "level": (0.0, 1.0, 1.0), "length": (0.05, 1.0, 1.0)}
START_STEPS = tuple({"note": 1 + i % 4, "octave": 0, "level": 1.0, "length": 1.0} for i in range(STEPS))  # starting
# steps: notes 1 to 4 in turn
START_COUNT = 8  # how many of them play at first
# scale: the run's notes snap to the nearest scale note (from hz["arp"]["root"], 0 = C)
SCALES = {"major": (0, 2, 4, 5, 7, 9, 11), "minor": (0, 2, 3, 5, 7, 8, 10), "harmonic": (0, 2, 3, 5, 7, 8, 11),
          "dorian": (0, 2, 3, 5, 7, 9, 10), "phrygian": (0, 1, 3, 5, 7, 8, 10), "mixolydian": (0, 2, 4, 5, 7, 9, 10),
          "pentatonic": (0, 2, 4, 7, 9), "minor_pentatonic": (0, 3, 5, 7, 10), "blues": (0, 3, 5, 6, 7, 10)}
CHORDS = {"placed": (0,), "octave": (0, 12), "fifth": (0, 7), "major": (0, 4, 7), "minor": (0, 3, 7),
          "seventh": (0, 4, 7, 10), "sus4": (0, 5, 7)}
OFF_BOXES = ("volume", "wave", "pitch", "vibrato", "tremolo", "tone", "filter", "character", "voice")  # boxes that can
# be switched off
VOICES = 8  # hz["voice"]: most copies
DETUNE = 100.0  # most cents between the lowest and highest copy
GLIDE = 64.0  # longest glide, in beats
SLIDE_BEND = 0.95  # a slide's own bend each way (1 would be a jump)
GLIDE_CURVE = 0.5  # glide curve when none is set: -1 slow first, 0 straight, 1 fast first
BLEND = 0.5  # middle copies' loudness next to the outer ones when no blend is set
TRACE_POINTS = 256  # hz["trace"]: most points of a drawn wave shape
START_TRACE = ((0.0, 0.0), (0.0, 1.0))  # trace at start: straight up at the wave's start
CURVE_STEPS = 24  # straight pieces a bent piece is made of (trace_line)
FULL_LENGTH = {"pct": 100.0}  # hz["length"]: repeat length; left out of the save when full
LENGTH_BEATS = 1 << 16  # most beats; never past the note
LENGTH_WAVE = 0.001  # shortest share of a wave, {"wave": 0..1}


def group_count(value):
    """Groups value (array or number) -> how many groups the keys take turns in."""
    return 1 + np.floor(np.asarray(value) * (GROUPS - 1) + 0.5).astype(np.int64)


def hz_of(key, cents=0.0):
    """key and cents -> tone in Hz (key 69 = 440 Hz)."""
    return 440.0 * 2.0 ** ((key - 69 + cents / 100.0) / 12.0)


def hz_gate(hz, bpm):
    """Hz bass and BPM -> its spam gate in beats (sounds like its tone)."""
    return max(1e-6, float(f"{bpm / (60.0 * hz_of(hz['key'], hz['cents'])):.12g}"))  # 12 digits, as saved


def clean_tempo_steps(steps):
    """Tempo steps [[beat, BPM], ...] -> checked tempo line (user 2026-10-23: follows the Conductor's tempo); None when
    bad or steady."""
    out = []
    for p in steps if isinstance(steps, list) else ():
        try:
            b, v = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            return None
        if not (math.isfinite(b) and b >= 0 and BPM_LIMITS[0] <= v <= BPM_LIMITS[1]) or (out and b <= out[-1][0]):
            return None
        if not out or v != out[-1][1]:
            out.append([b, v])
    return out if len(out) > 1 and out[0][0] == 0 else None


_LINES = {}  # id of a tempo line -> its beats, BPMs and key; read once, not per wave
_KEYED = {}  # tempo key -> the line


def _line(steps):
    got = _LINES.get(id(steps))
    if got is None or got[0] is not steps or len(got[1]) != len(steps):
        if len(_LINES) > 64:
            _LINES.clear()
        at, vals = [b for b, _ in steps], [v for _, v in steps]
        got = _LINES[id(steps)] = (steps, at, vals, np.array(at), np.array(vals), hash((tuple(at), tuple(vals))))
    return got


def tempo_key(steps):
    """Tempo line -> a short key for its content (keyed_tempo gives the line back)."""
    key = _line(steps)[5]
    if key not in _KEYED:
        if len(_KEYED) > 64:
            _KEYED.clear()
        _KEYED[key] = steps
    return key


def keyed_tempo(key):
    return _KEYED[key]


def tempo_at(hz, beats):
    """Hz bass and beats (number or array) -> its BPM there; held before the first step and after the last."""
    steps = hz.get("tempo")
    if not steps:
        return hz["bpm"] if np.isscalar(beats) else np.full(np.shape(beats), float(hz["bpm"]))
    _, at, vals, at_a, vals_a, _ = _line(steps)
    if np.isscalar(beats):
        return float(vals[max(bisect.bisect_right(at, beats + 1e-9) - 1, 0)])
    return vals_a[np.maximum(np.searchsorted(at_a, np.asarray(beats, float) + 1e-9, "right") - 1, 0)]


def tempo_changes(hz, b0, b1):
    """Hz bass and span b0..b1 -> beats inside it where the tempo changes, in order ([] = steady)."""
    steps = hz.get("tempo")
    if not steps:
        return []
    at = _line(steps)[1]
    return at[max(bisect.bisect_right(at, b0 + 1e-9), 1):bisect.bisect_left(at, b1 - 1e-9)]


def shifted_tempo(steps, d):
    """Tempo steps and d -> the line for the left edge moved d beats (d < 0: right); None when steady."""
    if not steps:
        return None
    moved = [[b + d, v] for b, v in steps]
    out = [[0.0, [v for b, v in moved if b <= 1e-9][-1] if moved[0][0] <= 1e-9 else moved[0][1]]]
    out += [[b, v] for b, v in moved if b > 1e-9]
    return clean_tempo_steps(out)


def clean_point(p):
    """Point [beat, value(, bend or "hold")] -> the checked point; None when bad."""
    u, v = float(p[0]), float(p[1])
    if not (math.isfinite(u) and math.isfinite(v)):
        return None
    out = [max(0.0, u), min(1.0, max(0.0, v))]
    if len(p) > 2:
        if p[2] == "hold":
            out.append("hold")
        elif math.isfinite(float(p[2])) and abs(float(p[2])) > 1e-9:
            out.append(min(BEND, max(-BEND, float(p[2]))))
    return out


def clean_line(pts):
    """Layer loudness points -> checked and sorted; [] when bad."""
    try:
        got = [clean_point(p) for p in pts or ()]
    except (TypeError, ValueError, AttributeError, IndexError):
        return []
    return sorted((p for p in got if p), key=lambda p: p[0])


def clean_vel(pts):
    """Velocity points [[u, velocity]] -> checked and sorted; None when bad or empty."""
    try:
        got = [[float(u), float(v)] for u, v in pts or ()]
    except (TypeError, ValueError):
        return None
    got = [[u, min(127.0, max(1.0, v))] for u, v in got if math.isfinite(u) and math.isfinite(v)]
    return sorted(got, key=lambda p: p[0]) or None


def clean_handles(h):
    """Handles [in share, in keys, out share, out keys] -> checked; None when bad or all 0."""
    try:
        f0, k0, f1, k1 = (float(v) for v in h)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (f0, k0, f1, k1)):
        return None
    most = 2.0 * NOTE_BEND_MOST
    got = [min(SHARE_MOST, max(0.0, f0)), min(most, max(-most, k0)), min(SHARE_MOST, max(0.0, f1)),
           min(most, max(-most, k1))]
    return got if any(abs(v) > 1e-12 for v in got) else None


SHARE_MOST = 64.0  # most a handle's share of its piece (past 1 only after an exact split)


def goes_forward(s1, s2):
    """Handle shares s1, s2 of one piece -> True when time only moves forward (user took A, 2026-11-13)."""
    return 1.0 - s1 - s2 >= -math.sqrt(max(0.0, s1 * s2)) - 1e-12


def keep_forward(pts):
    """Bend points -> the same list, each piece made to run forward in time (in place)."""
    for p, q in zip(pts, pts[1:]):
        hp = p[-1].get("h") if len(p) > 2 and isinstance(p[-1], dict) else None
        hq = q[-1].get("h") if len(q) > 2 and isinstance(q[-1], dict) else None
        s1, s2 = (hp[2] if hp else 0.0), (hq[0] if hq else 0.0)
        if (s1 > 1.0 or s2 > 1.0) and not goes_forward(s1, s2):
            if hp:
                hp[2] = min(1.0, hp[2])
            if hq:
                hq[0] = min(1.0, hq[0])
    return pts


def clean_bend(pts):
    """Note bend points [[u, keys, curve, "s", handles]] -> checked and sorted; None when bad or empty."""
    most = NOTE_BEND_MOST
    out = []
    try:
        for p in pts or ():
            h = p[-1].get("h") if len(p) > 2 and isinstance(p[-1], dict) else None
            p = [v for v in p if not isinstance(v, dict)]
            u, k = float(p[0]), float(p[1])
            curve = float(p[2]) if len(p) > 2 else 0.0
            if math.isfinite(u) and math.isfinite(k) and math.isfinite(curve):
                got = [min(1.0, max(0.0, u)), min(most, max(-most, k))]
                if curve:
                    got.append(min(SLIDE_BEND, max(-SLIDE_BEND, curve)))
                    if len(p) > 3 and p[3] == "s":  # an S curve (hz_lines.S_CURVE)
                        got.append("s")
                h = clean_handles(h) if h is not None else None
                if h:
                    if len(got) == 2:
                        got.append(0.0)
                    got.append({"h": h})
                out.append(got)
    except (TypeError, ValueError, IndexError, AttributeError):
        return None
    return keep_forward(sorted(out, key=lambda p: p[0])) or None


def clean_env(pts):
    """Wobble depth points [[share, keys(, curve)]] -> checked; None when bad or no better than a plain start / end
    pair."""
    out = []
    try:
        for p in pts or ():
            u, k = float(p[0]), float(p[1])
            curve = float(p[2]) if len(p) > 2 else 0.0
            if math.isfinite(u) and math.isfinite(k) and math.isfinite(curve):
                got = [min(1.0, max(0.0, u)), min(NOTE_BEND_MOST, max(0.0, k))]
                if curve:
                    got.append(min(SLIDE_BEND, max(-SLIDE_BEND, curve)))
                out.append(got)
    except (TypeError, ValueError, IndexError):
        return None
    out.sort(key=lambda p: p[0])
    if len(out) < 2:
        return None
    out[0][0], out[-1][0] = 0.0, 1.0
    del out[-1][2:]  # no piece after the last point
    return out if len(out) > 2 or len(out[0]) > 2 else None


def clean_speed(pts):
    """Wobble speed points [[share, speed(, curve)]] -> checked; None when bad or plain full speed."""
    out = []
    try:
        for p in pts or ():
            u, v = float(p[0]), float(p[1])
            curve = float(p[2]) if len(p) > 2 else 0.0
            if math.isfinite(u) and math.isfinite(v) and math.isfinite(curve):
                got = [min(1.0, max(0.0, u)), min(1.0, max(0.0, v))]
                if curve:
                    got.append(min(SLIDE_BEND, max(-SLIDE_BEND, curve)))
                out.append(got)
    except (TypeError, ValueError, IndexError):
        return None
    out.sort(key=lambda p: p[0])
    if len(out) < 2:
        return None
    out[0][0], out[-1][0] = 0.0, 1.0
    del out[-1][2:]
    return None if len(out) == 2 and len(out[0]) == 2 and out[0][1] == out[1][1] == 1.0 else out


SPEED_LOCKS = ("start", "end", "both")  # wobble "lock": which end of the speed line keeps its speed
WAVE_DRAWN = "drawn"  # wobble "shape" for a hand-drawn wave (kept in "wave")
WAVE_POINTS_MOST = 128  # most points a drawn wave keeps


def clean_wave(pts):
    """Wave points [[x 0..1, y -1..1(, curve)]] -> checked and sorted; None when bad."""
    out = []
    try:
        for p in pts or ():
            x, y = float(p[0]), float(p[1])
            curve = float(p[2]) if len(p) > 2 else 0.0
            if math.isfinite(x) and math.isfinite(y) and math.isfinite(curve):
                got = [round(min(1.0, max(0.0, x)), 6), round(min(1.0, max(-1.0, y)), 6)]
                if curve:
                    got.append(round(min(SLIDE_BEND, max(-SLIDE_BEND, curve)), 4))
                out.append(got)
    except (TypeError, ValueError, IndexError):
        return None
    out.sort(key=lambda p: p[0])  # stable: a jump's two points keep their order
    if len(out) < 2 or len(out) > WAVE_POINTS_MOST:
        return None
    out[0][0], out[-1][0] = 0.0, 1.0
    del out[-1][2:]
    return out


def clean_wobble(runs):
    """A note's wobbles tone["wobble"] checked (runs with no length or depth left out; None = none left):
    [{"at": [u0, u1] along the note, "depth": [keys at u0, at u1] each way, "rate": waves a beat, and maybe:
    "shape": WOBBLE_SHAPES but sine, "flip": going down first, "phase": waves gone before u0, "free": speed set with
    Ctrl, "nudge": how far the user moved its wave (0..1), "seed": a Random wave's heights, "env": the depth line
    (clean_env), "speed": its speed line (clean_speed), "lock": SPEED_LOCKS, "wave": the drawn wave (clean_wave) of
    shape WAVE_DRAWN}]"""
    out = []
    for w in runs or ():
        try:
            u0, u1 = sorted(min(1.0, max(0.0, float(u))) for u in w["at"][:2])
            d = [min(NOTE_BEND_MOST, max(0.0, float(k))) for k in w["depth"][:2]]
            env = clean_env(w.get("env"))
            rate = min(WOBBLE_RATE_MOST, float(w["rate"]))
            phase = float(w.get("phase", 0.0)) % 1.0
            nudge = float(w.get("nudge", 0.0)) % 1.0
            seed = w.get("seed")
        except (TypeError, ValueError, KeyError, IndexError, AttributeError):
            continue
        if env:  # the depth line's points win over "depth"
            d = [env[0][1], env[-1][1]]
        if not (len(d) == 2 and all(map(math.isfinite, d + [u0, u1, rate, phase, nudge]))) or u1 - u0 <= 1e-9 \
                or rate <= 0 or max([*d, *(p[1] for p in env or ())]) <= 0:
            continue
        run = {"at": [u0, u1], "depth": d, "rate": rate}
        if env:
            run["env"] = env
        if w.get("shape") in WOBBLE_SHAPES[1:]:
            run["shape"] = w["shape"]
        elif w.get("shape") == WAVE_DRAWN and clean_wave(w.get("wave")):  # a drawn wave is kept in the wobble
            run["shape"], run["wave"] = WAVE_DRAWN, clean_wave(w["wave"])  # so a project opens without the shape bank
        if w.get("flip") is True:
            run["flip"] = True
        if w.get("free") is True:  # speed set with Ctrl; fit_wobbles leaves it alone
            run["free"] = True
        if phase:
            run["phase"] = phase
        if round(nudge, 9) % 1.0:
            run["nudge"] = round(nudge, 9)
        if isinstance(seed, int) and not isinstance(seed, bool) and 0 <= seed < 1 << 40:
            run["seed"] = seed
        speed = clean_speed(w.get("speed"))
        if speed:
            run["speed"] = speed
        if w.get("lock") in SPEED_LOCKS:
            run["lock"] = w["lock"]
        out.append(run)
    return sorted(out, key=lambda w: w["at"]) or None


def clean_fx(fx):
    """Effects {name: [[beat, value(, bend)]]} -> checked; values 0..1, empty effects left out."""
    out = {}
    for name in FX:
        try:
            pts = [clean_point(p) for p in fx.get(name) or ()]
        except (TypeError, ValueError, AttributeError, IndexError):
            continue
        pts = sorted((p for p in pts if p), key=lambda p: p[0])  # two points at one beat make a step
        if pts:
            out[name] = pts
    return out


def clean_loop(loop, fx):
    """Repeats {effect: beats} -> checked, for the effects in fx; fx's points moved inside one repeat (fx changed)."""
    out = {}
    for name, every in (loop.items() if isinstance(loop, dict) else ()):
        try:
            every = float(every)
        except (TypeError, ValueError):
            continue
        if name in fx and math.isfinite(every) and LOOP[0] <= every <= LOOP[1]:
            out[name] = every
            fx[name] = [[min(p[0], every), *p[1:]] for p in fx[name]]
    return out


def clean_from(froms, loop):
    """Counted-from-note modes {effect: mode} -> checked, for repeating effects only."""
    froms = froms if isinstance(froms, dict) else {}
    return {name: froms[name] for name in FX if name in loop and froms.get(name) in FROM_MODES}


def clean_fit(fit, froms):
    """Stretched effects list -> checked, in FX order, only those counted from each note."""
    fit = fit if isinstance(fit, list) else ()
    return [name for name in FX if name in froms and name in fit]


def clean_lfo(lfo):
    """Synth window's wobble settings (hz["lfo"]) -> the valid ones."""
    out = {}
    for key, (lo, hi) in LFO.items():
        try:
            v = float(lfo[key])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(v):
            out[key] = min(hi, max(lo, float(round(v)) if key == "bend_range" else v))
    for key in ("vibrato_timing", "tremolo_timing"):
        if isinstance(lfo, dict) and lfo.get(key) in TIMINGS[1:]:
            out[key] = lfo[key]
    return out


def bend_range(hz):
    """hz -> the pitch line's bend range (the Pitch box's Range)."""
    return (hz.get("lfo") or {}).get("bend_range", PITCH)


def clean_voice(voice):
    """hz["voice"] -> the Voice box's settings that do something, checked."""
    voice = voice if isinstance(voice, dict) else {}
    out = {}

    def num(key, plain):
        try:
            v = float(voice.get(key, plain))
        except (TypeError, ValueError):
            return plain
        return v if math.isfinite(v) else plain
    n, detune, glide = int(num("voices", 1.0)), num("detune", 0.0), num("glide", 0.0)
    if n >= 2:
        out["voices"] = min(VOICES, n)
        out["detune"] = min(DETUNE, max(0.0, detune))
        if voice.get("same") is True:
            out["same"] = True
        blend = min(1.0, max(0.0, num("blend", BLEND)))
        if abs(blend - BLEND) > 1e-9:
            out["blend"] = blend
    random = min(1.0, max(0.0, num("random", 0.0)))
    if random > 0:
        out["random"] = random
    if glide > 0:
        out["glide"] = min(GLIDE, glide)
        if voice.get("touching") is True:
            out["touching"] = True
        curve = min(1.0, max(-1.0, num("curve", GLIDE_CURVE)))
        if abs(curve - GLIDE_CURVE) > 1e-9:
            out["curve"] = curve
    if voice.get("legato") is True:
        out["legato"] = True
    return out


def clean_mode(mode):
    """hz["mode"] -> {"kind", its settings} checked, or {} for no mode."""
    if not isinstance(mode, dict) or mode.get("kind") not in MODES:
        return {}
    return {"kind": mode["kind"], **clean_settings(mode, MODES[mode["kind"]])}


def clean_settings(got, table):
    """Each setting clamped to its (lowest, highest, start) range; counts rounded to whole."""
    out = {}
    for key, (lo, hi, start) in table.items():
        try:
            v = float(got.get(key, start))
        except (TypeError, ValueError):
            v = start
        v = min(hi, max(lo, v if math.isfinite(v) else start))
        out[key] = float(round(v)) if key in ("every", "repeats", "octaves", "octave", "semi") else v
    return out


def clean_osc2(osc):
    """hz["osc2"] -> OSC B checked: wave ("none" if unknown), its settings, split and a_off (only when True), mode (only
    with one); {} when off."""
    if not isinstance(osc, dict):
        return {}
    out = {"wave": osc["wave"] if osc.get("wave") in WAVES else "none", **clean_settings(osc, OSC2)}
    for flag in ("split", "a_off"):
        if osc.get(flag) is True:
            out[flag] = True
    mode = clean_mode(osc.get("mode"))
    if mode:
        out["mode"] = mode
    return out


def osc2_shift(osc):
    """OSC B's pitch offset in keys: octave, semitones and fine cents added up."""
    return 12.0 * osc["octave"] + osc["semi"] + osc["fine"] / 100.0


def clean_arp(arp):
    """hz["arp"] -> the Arpeggio box's settings checked, or {} when off; scale and root only with a scale, steps only
    with the "steps" pattern."""
    if not isinstance(arp, dict):
        return {}
    out = {"pattern": arp.get("pattern") if arp.get("pattern") in ARP_PATTERNS else "up",
           "chord": arp.get("chord") if arp.get("chord") in CHORDS else "placed", **clean_settings(arp, ARP)}
    if not out["swing"]:
        del out["swing"]
    if arp.get("scale") in SCALES:
        out["scale"] = arp["scale"]
        root = arp.get("root")
        good = isinstance(root, (int, float)) and not isinstance(root, bool) and root in range(12)
        out["root"] = int(root) if good else 0
    if out["pattern"] == "steps":
        out["steps"] = clean_steps(arp.get("steps"))
        out["count"] = clean_count(arp.get("count"), arp.get("steps"))
    return out


def clean_count(count, steps=None):
    """Step count (1..STEPS); without one, the steps given, else START_COUNT."""
    if isinstance(count, (int, float)) and not isinstance(count, bool) and math.isfinite(count):
        return int(min(STEPS, max(1, round(count))))
    given = len([s for s in steps if isinstance(s, dict)]) if isinstance(steps, list) else 0
    return min(STEPS, given) if given else START_COUNT


def clean_steps(steps):
    """Arpeggio steps checked, padded to STEPS with START_STEPS."""
    out = []
    for s in steps if isinstance(steps, list) else ():
        if not isinstance(s, dict) or len(out) >= STEPS:
            continue
        step = {}
        for k, (lo, hi, start) in STEP.items():
            v = s.get(k)
            good = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            v = min(hi, max(lo, v)) if good else start
            step[k] = int(round(v)) if isinstance(lo, int) else float(v)
        if s.get("tie") is True:
            step["tie"] = True
        out.append(step)
    return out + [dict(s) for s in START_STEPS[len(out):]]


def clean_rack(rack):
    """hz["rack"] -> effects checked, in order, each kind once; "off" kept only when True."""
    out, seen = [], set()
    for e in rack if isinstance(rack, list) else ():
        if isinstance(e, dict) and e.get("kind") in RACK and e["kind"] not in seen:
            seen.add(e["kind"])
            out.append({"kind": e["kind"], **clean_settings(e, RACK[e["kind"]]),
                        **({"off": True} if e.get("off") is True else {})})
    return out


def rack_on(hz, kind):
    """The effect of `kind` from hz's rack if it's on, else None."""
    return next((e for e in hz.get("rack") or () if e["kind"] == kind and not e.get("off")), None)


def clean_extra(hz):
    """hz -> the synth window's settings (EXTRAS) that do something, checked, by name."""
    out = {}
    for name in EXTRAS:
        got = CLEAN_EXTRA[name](hz.get(name))
        if got:
            out[name] = got
    return out


def clean_trace(trace):
    """hz["trace"] -> the drawn wave as [x, y] points (2 to TRACE_POINTS; the straight start line kept as its 2 points),
    bent points as [x, y, bx, by]."""
    out = []
    for p in trace if isinstance(trace, list) else ():
        try:
            x, y = float(p[0]), float(p[1])
            bx, by = (float(p[2]), float(p[3])) if len(p) >= 4 else (0.0, 0.0)
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if math.isfinite(x) and math.isfinite(y):
            q = [min(1.0, max(0.0, x)), min(1.0, max(0.0, y))]
            if out and math.isfinite(bx) and math.isfinite(by) and max(abs(bx), abs(by)) > 1e-9:
                q += [min(1.0, max(-1.0, bx)), min(1.0, max(-1.0, by))]
            out.append(q)
    out = out[:TRACE_POINTS]
    return out if len(out) >= 2 else []  # Under 2 points: [] (the trace then counts as not drawn). A straight 2-point
    # line is kept: it overrides the main shape.


def layer_trace(hz):
    """hz -> the wave shape a layer plays: its own, else the Hz bass's main one (every layer's; user 2026-10-14); None =
    straight up."""
    got = hz.get("trace") or hz.get("main_trace")
    return None if not got or got == [list(p) for p in START_TRACE] else got


def clean_length(length):
    """hz length -> one of {"wave"}, {"pct"}, {"beats"} checked and clamped (a beats length kept in beats so a PPQ
    change keeps the look, user); None when broken."""
    if not isinstance(length, dict):
        return None
    for unit, lo, hi in (("wave", LENGTH_WAVE, 1.0), ("pct", 1.0, 100.0), ("beats", MIN_LEN, LENGTH_BEATS)):
        v = length.get(unit)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            v = max(lo, min(hi, v))
            return {unit: float(round(v)) if unit == "pct" else float(v)}  # whole % (user).
    return None


def length_ticks(length, ppq):
    """A {"beats"} length -> whole ticks at this PPQ, at least 1."""
    return max(1, math.floor(length["beats"] * ppq + 0.5))


def trace_line(trace, steps=CURVE_STEPS):
    """Wave shape -> straight [x, y] pieces; bent pieces cut into `steps` along their curve."""
    out = [[trace[0][0], trace[0][1]]]
    for a, b in zip(trace, trace[1:]):
        if len(b) >= 4:
            cx = 2.0 * b[2] + (a[0] + b[0]) / 2.0  # pull point: twice the bend off the middle, so the curve's middle
            # lands on the bend.
            cy = 2.0 * b[3] + (a[1] + b[1]) / 2.0
            for i in range(1, steps):
                t = i / steps
                u = 1.0 - t
                out.append([min(1.0, max(0.0, u * u * a[0] + 2 * u * t * cx + t * t * b[0])),
                            min(1.0, max(0.0, u * u * a[1] + 2 * u * t * cy + t * t * b[1]))])
        out.append([b[0], b[1]])
    return out


def trace_hits(line, y):
    """Key row at y -> the wave positions (0..1) where the stretched line crosses it."""
    a = np.asarray(line, float)
    lo, hi = a[:, 1].min(), a[:, 1].max()
    if hi - lo < 1e-12:
        return [float(a[0, 0])]
    y = lo + y * (hi - lo)
    x0, y0, x1, y1 = a[:-1, 0], a[:-1, 1], a[1:, 0], a[1:, 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        t = (y - y0) / (y1 - y0)
    last = np.arange(len(t)) == len(t) - 1
    keep = (y0 != y1) & (((t >= 0.0) & (t < 1.0)) | ((t == 1.0) & last))
    return (x0[keep] + t[keep] * (x1[keep] - x0[keep])).tolist()


def height_times(v):
    """Height line value (0..1) -> times as tall as drawn (0.5 = 1x, 0 flat, 1 = HEIGHT_MOST)."""
    v = np.asarray(v, float)
    return np.where(v <= 0.5, 2.0 * v, 1.0 + (v - 0.5) * 2.0 * (HEIGHT_MOST - 1.0))


def height_value(times):
    """Times as tall -> the height line value (0..1); inverse of height_times."""
    times = min(HEIGHT_MOST, max(0.0, float(times)))
    return times / 2.0 if times <= 1.0 else 0.5 + (times - 1.0) / (2.0 * (HEIGHT_MOST - 1.0))


def clean_height_from(got):
    """hz["height_from"] -> "bottom", "top", or None (the middle)."""
    return got if got in ("bottom", "top") else None


def height_hits(line, y, times, at, rows):
    """Hits of every repeat at once, the shape stretched to `times` x as tall round row `at` -> (repeat of each hit,
    position in its wave 0..1). Times never below one key row (1/rows), so row `at` still plays."""
    a = np.asarray(line, float)
    lo, hi = a[:, 1].min(), a[:, 1].max()
    times = np.maximum(np.asarray(times, float), 1.0 / max(1, rows))
    level = at + (y - at) / times  # row's place on the drawn line (0..1 from its lowest point).
    level = np.where(np.abs(level) < 1e-9, 0.0, np.where(np.abs(level - 1.0) < 1e-9, 1.0, level))
    inside = (level >= 0.0) & (level <= 1.0)
    if hi - lo < 1e-12:  # a flat line: each key once, at its first point.
        which = np.flatnonzero(inside)
        return which, np.full(len(which), float(a[0, 0]))
    x0, y0, x1, y1 = a[:-1, 0], a[:-1, 1], a[1:, 0], a[1:, 1]
    last = np.arange(len(x0)) == len(x0) - 1
    which, xs = [], []
    rows_of = np.flatnonzero(inside)
    step = max(1, 4_000_000 // max(1, len(x0)))  # chunks of repeats, so the array stays small.
    for s in range(0, len(rows_of), step):
        r = rows_of[s:s + step]
        yy = (lo + level[r] * (hi - lo))[:, None]
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (yy - y0) / (y1 - y0)
        keep = (y0 != y1) & (((t >= 0.0) & (t < 1.0)) | ((t == 1.0) & last))
        i, p = np.nonzero(keep)
        which.append(r[i])
        xs.append(x0[p] + t[i, p] * (x1[p] - x0[p]))
    if not which:
        return np.zeros(0, np.int64), np.zeros(0)
    return np.concatenate(which), np.concatenate(xs)


def wave_draws(head, number):
    """Wave head + number -> a fixed random 0..1 per wave, same for every key row and every rebuild."""
    z = (np.round(np.asarray(head, float) * 65536).astype(np.int64).astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)
         + np.asarray(number, np.int64).astype(np.uint64) * np.uint64(0xBF58476D1CE4E5B9) + np.uint64(0x94D049BB133111EB))
    z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    z = z ^ (z >> np.uint64(31))
    return (z >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def copies(hz):
    """hz -> each Voice copy's detune in cents ([0] for one copy)."""
    v = hz.get("voice") or {}
    n = v.get("voices", 1)
    if n < 2:
        return [0.0]
    return [v["detune"] * (i / (n - 1) - 0.5) for i in range(n)]


def blend_gains(hz):
    """hz -> each Voice copy's loudness (copies' order) for Blend: below BLEND the outer copies fade, above it the
    middle ones; all full at BLEND."""
    v = hz.get("voice") or {}
    n, b = v.get("voices", 1), v.get("blend", BLEND)
    if n < 3:  # two copies are both middle: nothing to blend.
        return np.ones(n)
    middle = np.isin(np.arange(n), ((n - 1) // 2, n // 2))
    return np.where(middle, min(1.0, 2.0 * (1.0 - b)), min(1.0, 2.0 * b))


def clean_bypass(kept):
    """hz["bypass"] -> the switched-off boxes' settings checked: mode, voice, and the boxes (OFF_BOXES), kept while
    off."""
    kept = kept if isinstance(kept, dict) else {}
    out = {}
    for name, clean in (("mode", clean_mode), ("voice", clean_voice)):
        got = clean(kept.get(name))
        if got:
            out[name] = got
    boxes = kept.get("boxes") if isinstance(kept.get("boxes"), list) else ()
    boxes = [b for b in OFF_BOXES if b in boxes]
    if boxes:
        out["boxes"] = boxes
    return out


def clean_kept(kept):
    """hz["kept"] -> knob values that do nothing right now, checked, kept as in a synth (user); at most 200."""
    out = {}
    for k, v in (kept.items() if isinstance(kept, dict) else ()):
        if not isinstance(k, str) or len(k) > 40 or len(out) >= 200:
            continue
        if k == "arp_steps":  # Arpeggio steps kept while another pattern is picked.
            if isinstance(v, list) and v:
                out[k] = clean_steps(v)
        elif isinstance(v, bool) or isinstance(v, str) and len(v) <= 40:
            out[k] = v
        elif isinstance(v, (int, float)) and math.isfinite(v):
            out[k] = float(v)
    return out


MACROS = 4


def clean_macro(macro):
    """hz["macro"] -> {"values" (0..1 each), "links" [macro, knob, amount], "base" {knob: its own value}} checked. Only
    the window reads it: the knobs' lines already hold what the macros do."""
    macro = macro if isinstance(macro, dict) else {}
    vals = macro.get("values") if isinstance(macro.get("values"), list) else []
    vals = [min(1.0, max(0.0, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v) else 0.0 for v in vals[:MACROS]]
    vals += [0.0] * (MACROS - len(vals))
    links, seen = [], set()
    for link in macro.get("links") if isinstance(macro.get("links"), list) else ():
        if (isinstance(link, list) and len(link) == 3 and link[0] in range(MACROS) and not isinstance(link[0], bool)
                and isinstance(link[1], str) and len(link[1]) <= 40 and isinstance(link[2], (int, float))
                and not isinstance(link[2], bool) and math.isfinite(link[2]) and (link[0], link[1]) not in seen
                and len(links) < 200):
            seen.add((link[0], link[1]))
            links.append([int(link[0]), link[1], min(1.0, max(-1.0, float(link[2])))])
    linked = {k for _, k, _ in links}
    base = {k: float(v) for k, v in (macro.get("base").items() if isinstance(macro.get("base"), dict) else ())
            if k in linked and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)}
    if not links and not any(vals):
        return {}
    return {"values": vals, "links": links, "base": base}


# hz["mod"], the MOD tab: sources moving effect lines over time, each gives 0..1 (LFO 1 / 2 = Vibrato / Tremolo, ENV 1 =
# the Volume box).
# MOD_LFO_MODES: "free" = counted from the shape's left edge, "restart" = starting over at each note, "once" = one wave
# from each note's start, then staying on its last value. Envelopes in beats from each note's start; "velocity" = the
# note's own loudness, "note" = its pitch (key / 127).
MOD_LFOS, MOD_ENVS = ("lfo3", "lfo4"), ("env2", "env3")
MOD_SOURCES = MOD_LFOS + MOD_ENVS + ("velocity", "note")
MOD_LFO = {"rate": (0.0, 64.0, 1.0)}
MOD_LFO_SHAPES = tuple(LOOP_SHAPES)
MOD_LFO_MODES = ("free", "restart", "once")
MOD_ENV = {"attack": (0.0, 64.0, 0.0), "decay": (0.0, 64.0, 1.0), "sustain": (0.0, 1.0, 0.0),
           "release": (0.0, 64.0, 0.0)}
MOD_LINKS = 64
# Effects that only move while their box is on (Sweep ticked, a waveform picked).
MOD_NEED_LINE = ("sweep", "wave") + tuple(WAVES)
MOD_LINES = FX + ("wave",)  # "wave" = the line of the waveform picked in the Wave box.
# knobs with no line that links can move too (engine rework, user 2026-10-09).
# knob -> (lowest, highest, curve top or None = straight); a link adds amount x the knob's whole turn, kept in range.
# each Mode's amount knob (MODE_AMOUNTS), with an "osc2_" prefix for OSC B.
MODE_AMOUNTS = {"fm": "depth", "pulse": "width", "sync": "amount", "growl": "amount", "crush": "amount"}
MOD_SETTINGS = dict({"tremolo_depth": (*LFO["tremolo_depth"], None), "sweep_track": (*LFO["sweep_track"], None),
                     "blend": (0.0, 1.0, None), "osc2_shape": (*OSC2["shape"][:2], None),
                     "osc2_level": (*OSC2["level"][:2], None)},
                    **{f"{osc}{kind}_{k}": (*MODES[kind][k][:2], None) for osc in ("", "osc2_")
                       for kind, k in MODE_AMOUNTS.items()})
# Effects tab knobs (MOD_RACK): the effects act on the whole sound, so per-note sources follow the newest note.
TIME_TOP, TIME_MOST = 4.0, 64.0  # time knobs: beats; curve up to TIME_TOP, typed up to TIME_MOST.
RATE_TOP = 10.0  # Rate knobs: times a beat, along a curve up to this.
# Chorus / Flanger rates: their waves add up over the whole sound.
# Echo time: each repeat's spacing is read when it plays; Reverb length: as each note ends.
RACK_MOD = {"chorus": ("depth", "rate"), "flanger": ("depth", "mix", "rate"), "echo": ("fade", "time"),
            "reverb": ("level", "scatter", "length"),
            "compressor": ("threshold", "ratio", "gain", "attack", "release")}
RACK_CURVES = {("compressor", "ratio"): RACK["compressor"]["ratio"][1],  # curve tops of the curved knobs.
               ("compressor", "attack"): TIME_TOP, ("compressor", "release"): TIME_TOP,
               ("chorus", "rate"): RATE_TOP, ("flanger", "rate"): RATE_TOP, ("echo", "time"): TIME_TOP,
               ("reverb", "length"): TIME_TOP}
MOD_RACK = {f"{kind}_{k}": (kind, k) for kind, ks in RACK_MOD.items() for k in ks}
MOD_SETTINGS.update({name: (*RACK[kind][k][:2], RACK_CURVES.get((kind, k))) for name, (kind, k) in MOD_RACK.items()})
# Time knobs that stretch a running envelope (timed_line); the Volume box's ADSR_KNOBS only while its line is as the
# knobs make it.
ADSR_KNOBS = ("attack", "decay", "release")
MOD_SETTINGS.update({name: (0.0, TIME_MOST, TIME_TOP) for name in ADSR_KNOBS})
# Filter box: its knobs as written to the Cutoff line (hz["filter"]); MOD moves them; these CC lines make no notes.
FILTER_START = {"cutoff": 0.5, "amount": 0.0, "attack": 0.0, "decay": 0.5, "sustain": 0.0, "release": 0.0}
FILTER_KNOBS = ("filter_attack", "filter_decay", "filter_release", "filter_amount", "filter_sustain")
CC_TARGETS = CC_FX + FILTER_KNOBS  # MOD targets that only change MIDI CC.
TIME_STEP = 1 / 1024  # beats per step for a moved envelope; fewer steps on very long notes.
# Box each effect sits in; a box switched off (bypass) stops its links too.
MOD_BOXES = dict({w: "wave" for w in tuple(WAVES) + ("wave", "octave")}, volume="volume", pitch="pitch", vibrato="vibrato",
                 tremolo="tremolo", sweep="tone", wah="tone", slant="character", offpitch="character",
                 noisy="character", groups="character", height="character", height_rand="character",
                 cc_cutoff="filter")


def mod_start():
    """hz["mod"] at its start: every source at its knobs' start, no links."""
    lfo = dict({k: s for k, (_, _, s) in MOD_LFO.items()}, shape="sine", mode="free", timing="free")
    return {"lfo": [dict(lfo) for _ in MOD_LFOS], "env": [{k: s for k, (_, _, s) in MOD_ENV.items()}
                                                          for _ in MOD_ENVS], "links": []}


def clean_mod(mod):
    """hz["mod"] (the MOD tab) checked, {} when all as it starts: "lfo": [LFO 3, LFO 4], "env": [ENV 2, ENV 3], "phase":
    beats the Free LFOs count late by, "links": [{"from": MOD_SOURCES, "to": MOD_TARGETS, "amount": -1..1 of the line's
    height, "bipolar": swings both ways, "knob": where it was linked (only the window reads it)}]"""
    mod = mod if isinstance(mod, dict) else {}
    out = mod_start()
    for i, got in enumerate((mod.get("lfo") if isinstance(mod.get("lfo"), list) else [])[:len(MOD_LFOS)]):
        if isinstance(got, dict):
            lfo = out["lfo"][i]
            lfo.update(clean_settings(got, MOD_LFO))
            for key, ok in (("shape", MOD_LFO_SHAPES), ("mode", MOD_LFO_MODES), ("timing", TIMINGS)):
                if got.get(key) in ok:
                    lfo[key] = got[key]
    for i, got in enumerate((mod.get("env") if isinstance(mod.get("env"), list) else [])[:len(MOD_ENVS)]):
        if isinstance(got, dict):
            out["env"][i].update(clean_settings(got, MOD_ENV))
    seen = set()
    for link in mod.get("links") if isinstance(mod.get("links"), list) else ():
        if isinstance(link, dict) and link.get("to") in WAVES:  # a waveform name as the target means "wave".
            link = dict(link, to="wave")
        if not (isinstance(link, dict) and link.get("from") in MOD_SOURCES and link.get("to") in MOD_TARGETS):
            continue
        if link["to"] == f"{link['from']}_rate":  # an LFO can't move its own rate.
            continue
        a = link.get("amount")
        if (isinstance(a, (int, float)) and not isinstance(a, bool) and math.isfinite(a)
                and (link["from"], link["to"]) not in seen and len(out["links"]) < MOD_LINKS):
            seen.add((link["from"], link["to"]))
            out["links"].append(dict({"from": link["from"], "to": link["to"], "amount": min(1.0, max(-1.0, float(a)))},
                                     **({"bipolar": True} if link.get("bipolar") is True else {}),
                                     **({"knob": link["knob"]} if isinstance(link.get("knob"), str)
                                        and len(link["knob"]) <= 40 else {})))
    phase = mod.get("phase")
    if isinstance(phase, (int, float)) and not isinstance(phase, bool) and math.isfinite(phase) and phase:
        out["phase"] = float(phase)
    return {} if {k: v for k, v in out.items() if k != "phase"} == mod_start() else out


def clean_filter(f):
    """hz["filter"] -> the Filter box's knobs checked, or None."""
    if not isinstance(f, dict):
        return None
    out = {}
    for k, plain in FILTER_START.items():
        v = f.get(k, plain)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        lo, hi = (-1.0, 1.0) if k == "amount" else (0.0, TIME_MOST) if k in ("attack", "decay", "release") else (0.0, 1.0)
        out[k] = min(hi, max(lo, float(v)))
    return out


# Boost with CC (user 2026-10-23): the Tremolo / Volume boost knob makes an Expression line (CC 11) on top of the notes.
BOOST_FX = ("tremolo", "volume")


def clean_boost(b):
    """hz["boost"] -> {effect: 0..1} for those boosted, else None."""
    if not isinstance(b, dict):
        return None
    out = {}
    for name in BOOST_FX:
        v = b.get(name)
        if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and v > 0:
            out[name] = min(1.0, float(v))
    return out or None


def boosted(src):
    """Layer's effects its CC boost reaches: heard, not switched off, and on placed notes."""
    boost, fx, off = src.get("boost") or {}, src.get("fx") or {}, src.get("off") or ()
    if not src.get("tones"):
        return []
    return [n for n in BOOST_FX if boost.get(n) and n in fx and n not in off
            and not (n == "volume" and "volume" not in (src.get("loop") or {}) and all(p[1] == 1.0 for p in fx[n]))]


CLEAN_EXTRA = {"voice": clean_voice, "mode": clean_mode, "rack": clean_rack, "arp": clean_arp, "bypass": clean_bypass,
               "kept": clean_kept, "macro": clean_macro, "osc2": clean_osc2, "mod": clean_mod, "trace": clean_trace,
               "own_length": clean_length, "height_from": clean_height_from, "filter": clean_filter, "boost": clean_boost}
EXTRAS = tuple(CLEAN_EXTRA)  # synth window settings that aren't lines.


def clean_sustain(sustain, loop, froms, fit):
    """Sustain points -> {effect: beat in its repeat} for per-note effects only, checked."""
    out = {}
    for name, b in (sustain.items() if isinstance(sustain, dict) else ()):
        try:
            b = float(b)
        except (TypeError, ValueError):
            continue
        if froms.get(name) == "note" and name not in fit and math.isfinite(b):
            out[name] = min(loop[name], max(0.0, b))
    return {name: out[name] for name in FX if name in out}


def without_cc(hz):
    """hz (every layer) without its CC lines and their MOD links; hz itself when it has none."""
    def strip(src):
        links = (src.get("mod") or {}).get("links") or ()
        if (not any(n in CC_FX for n in src.get("fx") or ()) and not any(l.get("to") in CC_TARGETS for l in links)
                and "filter" not in src and "boost" not in src):
            return src
        out = dict(src)
        out.pop("filter", None)
        out.pop("boost", None)
        for key in ("fx", "loop", "from", "sustain", "amount"):
            if isinstance(src.get(key), dict):
                out[key] = {k: v for k, v in src[key].items() if k not in CC_FX}
        for key in ("fit", "off"):
            if isinstance(src.get(key), list):
                out[key] = [k for k in src[key] if k not in CC_FX]
        for key in ("fx", "loop", "from", "sustain", "amount", "fit", "off"):
            if key in out and not out[key]:
                del out[key]
        if links:
            out["mod"] = dict(src["mod"], links=[l for l in links if l.get("to") not in CC_TARGETS])
        out.pop("_memo", None)
        return out
    out = strip(hz)
    if isinstance(hz.get("layers"), list):
        layers = [strip(e) if isinstance(e, dict) else e for e in hz["layers"]]
        if any(a is not b for a, b in zip(layers, hz["layers"])):
            out = dict(out, layers=layers)
    return out


def has_cc(hz):
    """True when a heard layer sends CC: a line not switched off, a CC boost, or a MOD link to the Filter's knobs while
    the box is on."""
    for src in heard_layers(hz):
        off = src.get("off") or ()
        if any(n in CC_FX and n not in off for n in src.get("fx") or ()) or boosted(src) or (
                "filter" not in (src.get("bypass") or {}).get("boxes", ()) and any(
                    link.get("to") in CC_TARGETS for link in (src.get("mod") or {}).get("links") or ())):
            return True
    return False


def own_channels(hz):
    """True when each note gets its own channel: the Own channel flag, CC sent, and notes placed."""
    return (isinstance(hz, dict) and hz.get("cc_own") is True and has_cc(hz)
            and any(l.get("tones") for l in layers_of(hz)))


def clean_off(off, fx):
    """Switched-off effects that are in fx, in FX order."""
    off = off if isinstance(off, list) else ()
    return [name for name in FX if name in fx and name in off]


# line name -> its time knobs (the MOD tab moves them)
TIMED_NAMES = {"volume": ADSR_KNOBS, "pitch": ("time",), "sweep": ("sweep_time",), "cc_cutoff": FILTER_KNOBS,
               "vibrato": ("vibrato_wait", "vibrato_delay"), "tremolo_in": ("tremolo_wait", "tremolo_rise"),
               **{f"{osc}{kind}_in": (f"{osc}{kind}_time",) for osc in ("", "osc2_") for kind in ("fm", "sync")}}
TIMED_KNOBS = {k: line for line, knobs in TIMED_NAMES.items() for k in knobs}
MOD_SETTINGS.update({name: (0.0, TIME_MOST, TIME_TOP) for name in TIMED_KNOBS},
                    glide=(0.0, GLIDE, TIME_TOP), curve=(-1.0, 1.0, None))
MOD_SETTINGS.update(filter_amount=(-1.0, 1.0, None), filter_sustain=(0.0, 1.0, None))  # not times
# speed knobs: added up repeat by repeat, so a change never makes the wave jump
SPEED_KNOBS = ("vibrato_rate",) + tuple(f"{osc}{k}" for osc in ("", "osc2_") for k in ("pulse_rate", "fm_ratio"))
MOD_SETTINGS.update(vibrato_rate=(*LFO["vibrato_rate"], RATE_TOP),
                    **{f"{osc}pulse_rate": (*MODES["pulse"]["rate"][:2], RATE_TOP) for osc in ("", "osc2_")},
                    **{f"{osc}fm_ratio": (*MODES["fm"]["ratio"][:2], MODES["fm"]["ratio"][1]) for osc in ("", "osc2_")})
# the MOD tab's LFO rates (an LFO never moves its own)
LFO_RATES = {f"{src}_rate": src for src in MOD_LFOS}
MOD_SETTINGS.update({name: (*MOD_LFO["rate"][:2], RATE_TOP) for name in LFO_RATES})
# Detune (each repeat's own spread), Random start (read once, as each note starts)
# OSC B's Octave / Semi / Fine: bends its tone like the Pitch line
# read by KeyGrid.osc2_keys
OSC2_TUNE = ("osc2_octave", "osc2_semi", "osc2_fine")
MOD_SETTINGS.update(detune=(0.0, DETUNE, None), random=(0.0, 1.0, None),
                    **{name: (*OSC2[name[5:]][:2], None) for name in OSC2_TUNE})
# Arpeggio Speed (added up like the wave speeds), Gate and Swing (read per step)
ARP_KNOBS = ("arp_speed", "arp_gate", "arp_swing")
MOD_SETTINGS.update(arp_speed=(*ARP["speed"][:2], ARP["speed"][1]), arp_gate=(*ARP["gate"][:2], None),
                    arp_swing=(*ARP["swing"][:2], None))
MOD_TARGETS = MOD_LINES + tuple(MOD_SETTINGS)
# read once per note or sound, not per repeat (KeyGrid.moved skips them)
NOT_EACH = set(TIMED_KNOBS) | {"glide", "curve", "compressor_attack", "compressor_release", "reverb_length",
                               *LFO_RATES, *OSC2_TUNE, *ARP_KNOBS}


def old_fx(tones):
    """Old per-tone effects joined into one line per effect, in beats."""
    out = {}
    for n in sorted((n for n in tones if isinstance(n, dict) and isinstance(n.get("fx"), dict)),
                    key=lambda n: n.get("t", 0)):
        try:
            t, span = float(n["t"]), float(n["len"])
            for name, pts in clean_fx(n["fx"]).items():
                out.setdefault(name, []).extend([t + min(1.0, p[0]) * span, *p[1:]] for p in pts)
        except (KeyError, TypeError, ValueError):
            continue
    return clean_fx(out)


def has_fx(hz):
    """True when each key needs its own repeats (KeyGrid); CC lines and their links don't count."""
    arp = hz.get("arp") or {}
    quiet = (any(n.get("level", 1.0) != 1.0 or n.get("vel") for n in hz.get("tones") or ())
             or any(s["level"] != 1.0 for s in (arp.get("steps") or ())[:arp.get("count", STEPS)])
             or bool(hz.get("loud")))  # loudness lines (note's and layer's)
    return ((any(name not in CC_FX for name in hz.get("fx") or ()) or len(copies(hz)) > 1
             or bool((hz.get("voice") or {}).get("random"))
             or bool(hz.get("mode")) or bool(hz.get("osc2")) or bool(layer_trace(hz)) or quiet
             or any(link["to"] not in CC_TARGETS for link in (hz.get("mod") or {}).get("links", ()))
             or any(not e.get("off") for e in hz.get("rack") or ())) and bool(hz.get("tones")))


def clean_slide(s):
    """A saved slide checked: {"id", "out", "in"} plus optional "bend" and "kind"; raises when broken."""
    out = {"id": int(s["id"]), "out": max(0.0, float(s["out"])), "in": max(0.0, float(s["in"]))}
    try:  # a broken bend is dropped; the slide follows the Glide curve
        bend = float(s["bend"]) if s.get("bend") is not None else math.nan
    except (TypeError, ValueError):
        bend = math.nan
    if math.isfinite(bend):
        out["bend"] = min(SLIDE_BEND, max(-SLIDE_BEND, bend))
    if s.get("kind") == "double":
        out["kind"] = "double"
    return out


def clean_tones(tones):
    """Placed tones checked, sorted by start then key."""
    out, old = [], []
    for n in tones if isinstance(tones, list) else ():
        try:
            tone = {"t": max(0.0, float(n["t"])), "len": max(MIN_LEN, float(n["len"])), "key": int(n["key"]),
                    "cents": max(-TUNE, min(TUNE, float(n.get("cents", 0.0))))}
            leads = (max(0.0, float(n.get("in", 0.0))), max(0.0, float(n.get("out", 0.0))))
            tone["id"] = int(n.get("id", 0))
            if n.get("auto") is not None:
                tone["auto"] = max(0.0, min(AUTO_MOST, float(n["auto"])))
            if n.get("gate") in ("fixed", "mixed"):
                tone["gate"] = n["gate"]
            tone["to"] = [clean_slide(s) for s in n.get("to") or ()]
            vel = clean_vel(n.get("vel")) if n.get("vel") else None
            if vel:
                tone["vel"] = vel
            bend = clean_bend(n.get("bend")) if n.get("bend") else None
            if bend:
                tone["bend"] = bend
            wobble = clean_wobble(n.get("wobble")) if n.get("wobble") else None
            if wobble:
                tone["wobble"] = wobble
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
        ok = all(math.isfinite(v) for v in [tone["t"], tone["len"], tone["cents"], tone.get("auto", 0.0), *leads]
                 + [v for s in tone["to"] for v in (s["out"], s["in"])])
        if 0 <= tone["key"] <= 127 and ok and tone["t"] <= LONGEST and tone["len"] <= LONGEST:
            out.append(tone)
            old.append(leads if "id" not in n else None)
    order = sorted(range(len(out)), key=lambda i: (out[i]["t"], out[i]["key"]))
    out, old = [out[i] for i in order], [old[i] for i in order]
    seen = set()
    for n in out:
        if n["id"] <= 0 or n["id"] in seen:
            n["id"] = max([m["id"] for m in out] + [0]) + 1
        seen.add(n["id"])
    # old saves: a tone's lead in/out became a slide to the next tone on its line
    lines = []
    for n, leads in zip(out, old):
        if leads is None:
            continue
        for line in lines:
            a, a_leads = line[-1]
            if a["t"] + a["len"] <= n["t"] + 1e-9:
                if a_leads[1] > 0 or leads[0] > 0:
                    a["to"].append({"id": n["id"], "out": a_leads[1], "in": leads[0]})
                line.append((n, leads))
                break
        else:
            lines.append([(n, leads)])
    for n in out:  # drop slides to gone tones and repeats
        kept = {}
        for s in n["to"]:
            if s["id"] in seen and s["id"] != n["id"]:
                kept.setdefault(s["id"], s)
        n["to"] = list(kept.values())
    return out


def clean_hz(hz):
    """A saved hz checked; None when broken."""
    try:
        out = {"key": int(hz["key"]), "cents": float(hz.get("cents", 0.0)), "bpm": float(hz["bpm"])}
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None
    if not (0 <= out["key"] <= 255 and abs(out["cents"]) <= 1200 and BPM_LIMITS[0] <= out["bpm"] <= BPM_LIMITS[1]):
        return None
    steps = clean_tempo_steps(hz.get("tempo"))
    if steps:  # with a changing tempo, bpm = its first step
        out["tempo"], out["bpm"] = steps, steps[0][1]
        if isinstance(hz.get("tempo_ppq"), int) and 1 <= hz["tempo_ppq"] <= 65535:  # the PPQ the tempo was read at
            out["tempo_ppq"] = hz["tempo_ppq"]
    if hz.get("fixed") is True:
        out["fixed"] = True
    else:
        try:
            auto = float(hz["auto"]) if hz.get("auto") is not None else None
        except (TypeError, ValueError):
            auto = None
        if auto is not None and math.isfinite(auto):
            out["auto"] = max(0.0, min(AUTO_MOST, auto))
    tones = clean_tones(hz.get("tones"))
    fx = clean_fx(hz["fx"]) if isinstance(hz.get("fx"), dict) else old_fx(hz.get("tones") or ())
    if fx:
        out["fx"] = fx
        loop = clean_loop(hz.get("loop"), fx)
        if loop:
            out["loop"] = loop
        off = clean_off(hz.get("off"), fx)
        if off:
            out["off"] = off
        amount = clean_fx(hz["amount"]) if isinstance(hz.get("amount"), dict) else {}
        amount = {k: v for k, v in amount.items() if k in loop}
        if amount:
            out["amount"] = amount
        froms = clean_from(hz.get("from"), loop)
        if froms:
            out["from"] = froms
        fit = clean_fit(hz.get("fit"), froms)
        if fit:
            out["fit"] = fit
        sustain = clean_sustain(hz.get("sustain"), loop, froms, fit)
        if sustain:
            out["sustain"] = sustain
    lfo = clean_lfo(hz.get("lfo") or {}) if isinstance(hz.get("lfo") or {}, dict) else {}
    if lfo:
        out["lfo"] = lfo
    out.update(clean_extra(hz))
    if tones:
        out["tones"] = tones
    length = clean_length(hz.get("length"))
    if length and length != FULL_LENGTH:
        out["length"] = length
    if hz.get("stick") is True:
        out["stick"] = True
    if hz.get("cc_own") is True:
        out["cc_own"] = True
    if hz.get("fine") is True:  # finer gates for the export only (hz_fine.py)
        out["fine"] = True
    ring = hz.get("ring")  # CC run-on, seconds; missing = Auto
    if isinstance(ring, (int, float)) and not isinstance(ring, bool) and math.isfinite(ring):
        out["ring"] = max(0.0, min(RING_MOST, float(ring)))
    main_trace = clean_trace(hz.get("main_trace"))
    if main_trace and main_trace != [list(p) for p in START_TRACE]:
        out["main_trace"] = main_trace
    loud = clean_line(hz.get("loud")) if isinstance(hz.get("loud"), list) else []
    if any(p[1] != 1.0 for p in loud):  # all 100 %: changes nothing, so left out
        out["loud"] = loud
    layers = clean_layers(hz, out)
    if layers:
        out["layers"], out["layer"] = layers
    if any(l.get("tones") for l in layers_of(out)):
        for flag in ("grow", "own"):
            if hz.get(flag) is True:
                out[flag] = True
    return out


# ---------------------------------------------------------------- layers

# Copy sound copies SOUND minus NOT_SOUND (its notes, loudness line, Note length).
SOUND = ("tones", "fx", "loop", "off", "amount", "from", "fit", "sustain", "lfo", "loud") + EXTRAS
NOT_SOUND = ("tones", "loud", "own_length")
LAYERS = 64  # the most layers in one Hz bass (user 2026-10-09: 64, was 16)
LAYER_NAME = 40  # longest layer name, in characters


def clean_layers(hz, out):
    """hz["layers"] checked: (layers, picked) or None. Each layer: {"name", "colour", "mute"?, "solo"?, + sound unless
    picked}; the picked one's notes and sound stay in hz itself."""
    got = hz.get("layers")
    if not isinstance(got, list) or not got:
        return None
    try:
        picked = int(hz.get("layer", 0))
    except (TypeError, ValueError):
        picked = 0
    picked = max(0, min(len(got[:LAYERS]) - 1, picked))
    shared = {k: out[k] for k in ("key", "cents", "bpm")}
    layers = []
    for i, entry in enumerate(got[:LAYERS]):
        entry = entry if isinstance(entry, dict) else {}
        name = entry.get("name")
        try:
            colour = max(0, int(entry.get("colour", i)))
        except (TypeError, ValueError, OverflowError):
            colour = i
        info = {"name": name[:LAYER_NAME] if isinstance(name, str) else "", "colour": colour}
        for flag in ("mute", "solo"):
            if entry.get(flag) is True:
                info[flag] = True
        if i != picked:
            own = clean_hz(dict(shared, **{k: entry[k] for k in SOUND if k in entry}))
            info.update({k: own[k] for k in SOUND if k in own})
        layers.append(info)
    return layers, picked


def layers_of(hz):
    """Each layer as a Hz bass of its own, in order; [hz] when there are no layers."""
    got = hz.get("layers")
    if not got:
        return [hz]
    picked = hz.get("layer", 0)
    shared = {k: v for k, v in hz.items() if k not in SOUND and k not in ("layers", "layer", "_memo")}
    return [dict(shared, **{k: src[k] for k in SOUND if k in src}) for src in
            (hz if i == picked else entry for i, entry in enumerate(got))]


def heard_layers(hz):
    """Layers that make notes (not muted; only soloed ones if any solo); the picked one or hz when none has notes."""
    every = layers_of(hz)
    if not hz.get("layers") or not any(l.get("tones") for l in every):
        return [every[hz.get("layer", 0)] if hz.get("layers") else hz]
    solo = any(e.get("solo") for e in hz["layers"])
    return [l for l, e in zip(every, hz["layers"]) if l.get("tones") and (e.get("solo") if solo else not e.get("mute"))]


def all_tones(hz):
    """Notes of every layer, one list."""
    return [n for l in layers_of(hz) for n in l.get("tones") or ()]


def with_layers(hz, every, picked=None):
    """hz rebuilt from layers_of's list; picked (default: as it was) becomes the top sound."""
    if not hz.get("layers"):
        return every[0]
    picked = hz.get("layer", 0) if picked is None else picked
    out = {k: v for k, v in hz.items() if k not in SOUND and k != "_memo"}
    out.update({k: every[picked][k] for k in SOUND if k in every[picked]})
    out.update({k: v for k, v in every[picked].items() if k not in SOUND and k not in ("layers", "layer")})
    out["layers"] = [{k: v for k, v in e.items() if k not in SOUND} if i == picked else
                     dict({k: v for k, v in e.items() if k not in SOUND}, **{k: every[i][k] for k in SOUND if k in every[i]})
                     for i, e in enumerate(hz["layers"])]
    out["layer"] = picked
    return out


def each_layer(hz, fn):
    """hz with fn applied to every layer's Hz bass."""
    return with_layers(hz, [fn(l) for l in layers_of(hz)])


# ---------------------------------------------------------------- stretched in time (Change visual time signature)

def stretched_hz(hz, f):
    """hz stretched f times in beats, tempo x f (user 2026-11-12: same sound, other bar lines); times x f, rates / f,
    seconds / Hz / cents / shares unchanged; a copy."""
    import copy
    if abs(f - 1.0) < 1e-12:
        return hz
    out = copy.deepcopy({k: v for k, v in hz.items() if k != "_memo"})
    out["bpm"] = out["bpm"] * f
    if out.get("tempo"):
        out["tempo"] = [[b * f, v * f] for b, v in out["tempo"]]
    return each_layer(out, lambda src: _stretched_layer(src, f))


def _times(d, keys, f, rate=False):
    """d's numbers under keys x f (rate: / f)"""
    if not isinstance(d, dict):
        return
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            d[k] = v / f if rate else v * f


def _stretched_layer(src, f):
    src = dict(src)
    tones = []
    for n in src.get("tones") or ():
        n = dict(n, t=n["t"] * f, len=n["len"] * f)
        n["to"] = [dict(s, out=s["out"] * f, **{"in": s["in"] * f}) for s in n.get("to") or ()]
        if n.get("wobble"):
            n["wobble"] = [dict(w, rate=w["rate"] / f) for w in n["wobble"]]
        tones.append(n)
    if "tones" in src:
        src["tones"] = tones
    if src.get("fx"):  # effect points: beats from the left edge, or within one repeat
        src["fx"] = {k: [[p[0] * f, *p[1:]] for p in pts] for k, pts in src["fx"].items()}
    for key in ("loop", "sustain"):  # repeat length and sustain points: beats
        if src.get(key):
            src[key] = {k: v * f for k, v in src[key].items()}
    if src.get("loud"):
        src["loud"] = [[p[0] * f, *p[1:]] for p in src["loud"]]
    for key in ("lfo", "voice", "mode", "arp", "mod", "filter", "osc2", "rack", "bypass", "own_length", "length"):
        if isinstance(src.get(key), (dict, list)):
            src[key] = copy_of(src[key])
    fx = src.get("fx") or {}
    if "vibrato" in fx:  # rate in times a beat, the knob's or the default
        lfo = src["lfo"] = dict(src.get("lfo") or {})
        lfo["vibrato_rate"] = min(LFO["vibrato_rate"][1], lfo.get("vibrato_rate", VIBRATO_RATE) / f)
    if "tremolo" in fx and all(p[1] / f <= 1.0 for p in fx["tremolo"]):  # Tremolo line = speed in TREMOLO times a beat;
    # scaled only if every point stays at 1 or below.
        fx["tremolo"] = [[p[0], p[1] / f, *p[2:]] for p in fx["tremolo"]]
    _times(src.get("lfo"), ("tremolo_wait", "tremolo_rise"), f)
    for voice in (src.get("voice"), (src.get("bypass") or {}).get("voice")):
        _times(voice, ("glide",), f)
    for mode in (src.get("mode"), (src.get("osc2") or {}).get("mode"), (src.get("bypass") or {}).get("mode")):
        _times(mode, ("time",), f)
        _times(mode, ("rate",), f, rate=True)
        if isinstance(mode, dict) and mode.get("kind") == "crush":  # crush grid = amount^2 x CRUSH beats, so amount x
        # sqrt(f), at most 1
            mode["amount"] = min(1.0, mode["amount"] * math.sqrt(f))
    _times(src.get("arp"), ("speed",), f, rate=True)
    for e in src.get("rack") or ():
        _times(e, ("rate",), f, rate=True)
        _times(e, ("time", "length", "attack", "release"), f)
    mod = src.get("mod")
    if isinstance(mod, dict):
        for lfo in mod.get("lfo") or ():
            _times(lfo, ("rate",), f, rate=True)
        for env in mod.get("env") or ():
            _times(env, ("attack", "decay", "release"), f)
        _times(mod, ("phase",), f)
    _times(src.get("filter"), ("attack", "decay", "release"), f)
    for key in ("length", "own_length"):
        _times(src.get(key), ("beats",), f)
    return src


def copy_of(v):
    import copy
    return copy.deepcopy(v)
