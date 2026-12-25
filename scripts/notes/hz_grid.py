"""Hz bass with effects: KeyGrid works out every key's own repeats and loudness (lateness, waveform hits, wave modes,
voices, OSC B, the Effects tab), all of a key's runs at once."""

import bisect
import math

import numpy as np

from files.speed import loops
from notes.hz_settings import (CRUSH, FM_INDEX, GROWL, NOTE_FX, HEIGHT_FROM, HEIGHT_MOST, HZ_DEFAULTS, MODE_AMOUNTS,
                               MOD_RACK, MOD_SETTINGS, NOT_EACH, OFF_PITCH, OSC2_TUNE, SOFT, SPEED_KNOBS, START_TRACE,
                               SUB, TIME_STEP, TREMOLO, TREMOLO_DEPTH, VEL_FX, VIBRATO, VIBRATO_RATE, VOICES, WAH,
                               WAVES, blend_gains, copies, group_count, height_hits, height_times, layer_trace,
                               osc2_shift, rack_on, trace_hits, trace_line, wave_draws)
from notes.hz_glide import legato_links, links, note_span, pitch
from notes.hz_lines import line_at, note_vel
from notes.hz_modulate import TIMED, fx_at, setting_at, setting_base, setting_most, timed_line
from notes.hz_runs import repeat_grid, repeat_limits, follows, tails, tone_runs


def compress(loud, comp):
    """Loudness 0..1 through the Effects compressor: the picture of a steady level (the notes use
    KeyGrid.comp_curve)."""
    loud = np.asarray(loud, float)
    db = 20.0 * np.log10(np.maximum(loud, 1e-12))
    cut = np.maximum(0.0, db - comp["threshold"]) * (1.0 - 1.0 / comp["ratio"])
    return np.where(loud > 0, np.minimum(1.0, 10.0 ** ((db - cut + comp["gain"]) / 20.0)), 0.0)


def silent_beside(starts, limits, quiet, osc):
    """Repeats too quiet while the other oscillator sounds: left out so they don't cut its notes short. Arrays, one per
    repeat."""
    drop = np.zeros(len(starts), bool)
    for o in (0, 1):
        mine, other = np.flatnonzero(quiet & (osc == o)), np.flatnonzero(osc != o)
        if not len(mine) or not len(other):
            continue
        other = other[np.argsort(starts[other], kind="stable")]
        at = np.searchsorted(starts[other], starts[mine], "right") - 1
        got = other[np.maximum(at, 0)]
        drop[mine] = (at >= 0) & ~quiet[got] & (starts[mine] < limits[got])
    return drop


def fall_off(since, time):
    """Falls from 1 to 0 over `time` beats, fast first (time 0 = stays 1). since = beats (array)."""
    since = np.asarray(since, float)
    if time <= 0:
        return np.ones(since.shape)
    return (1.0 - np.clip(since / time, 0.0, 1.0)) ** 2


def wave_hits(shapes, plain, number, since, mode):
    """Hits per wave: (where 0..1, loudness 0..1), arrays (repeats x hits) for a stretch with a waveform or wave mode.
    shapes: (function, value, on); plain: no waveform; number: place in stretch; since: beats from note start; mode:
    hz['mode']."""
    part = np.arange(SUB) / SUB
    rows, kind = len(plain), mode.get("kind")
    p = np.broadcast_to(part, (rows, SUB))
    moved = mode.get("progress")  # None = Time not moved by the MOD tab; else how far through each repeat.
    if kind == "fm":  # Place in the wave pushed back and forth (FM), counted over the stretch so it runs on.
        depth = FM_INDEX * mode["depth"] * (fall_off(since, mode["time"]) if moved is None else (1.0 - moved) ** 2)
        at = np.asarray(number, float)[:, None] + part[None, :]
        wobble = (mode["ratio"] * at if "turns" not in mode
                  else mode["turns"][:, None] + mode["ratio"][:, None] * at)
        p = np.mod(at + depth[:, None] / (2.0 * np.pi) * np.sin(2.0 * np.pi * wobble), 1.0)
    mix = np.ones((rows, SUB))
    for fn, v, on in shapes:
        mix *= np.where(on[:, None], (1.0 - v[:, None]) * (part == 0) + v[:, None] * fn(p), 1.0)
    if kind == "fm":
        mix[plain] = WAVES["sine"](p[plain])
    elif kind == "pulse":
        mix[plain] = 1.0
    else:
        mix[plain] = part == 0
    if kind == "pulse":
        turns = mode["turns"] if "turns" in mode else mode["rate"] * since
        width = mode["width"] + (0.5 - mode["width"]) * (1.0 - np.cos(2.0 * np.pi * turns)) / 2.0
        mix = mix * (part[None, :] < width[:, None])
    where = np.broadcast_to(part, (rows, SUB))
    if kind == "sync" and rows:  # Hits squeezed into 1 / r of the wave, repeated until it ends.
        r = (1.0 + (mode["amount"] - 1.0) * moved if moved is not None else mode["amount"] if mode["time"] <= 0
             else 1.0 + (mode["amount"] - 1.0) * np.clip(since / mode["time"], 0, 1))
        r = np.broadcast_to(np.asarray(r, float), (rows,))
        cols = np.flatnonzero((mix >= SOFT).any(axis=0))
        k = int(math.ceil(r.max() - 1e-9))
        where = (np.arange(k)[None, :, None] + part[cols][None, None, :]) / r[:, None, None]
        mix = mix[:, None, cols] * (where < 1.0 - 1e-9)
        where, mix = where.reshape(rows, -1), mix.reshape(rows, -1)
    return where, mix


class KeyGrid:
    """Each key's repeats (squares(key)) and how much of the shape's velocity each gets (factor)."""

    def __init__(self, hz, left, ppq, lo, n):
        hz = dict(hz, _memo={})  # Own cache: worked out once for all notes.
        self.lo, self.n, self.got, self.mine = lo, max(1, n), {}, {}
        self.wave_of = {}  # Per key: length (ticks) of the wave each repeat came from.
        self.copies, self.same = copies(hz), bool((hz.get("voice") or {}).get("same"))
        self.gains = blend_gains(hz)
        self.random = (hz.get("voice") or {}).get("random", 0.0)
        self.left = left
        self.mode, self.ppq = hz.get("mode") or {}, ppq
        self.chorus, self.echo, self.reverb, self.flanger, self.comp = (
            rack_on(hz, k) for k in ("chorus", "echo", "reverb", "flanger", "compressor"))
        self.order = [e["kind"] for e in hz.get("rack") or () if not e.get("off")]  # Compressor's place in the rack
        # counts.
        lfo = hz.get("lfo") or {}
        self.trem_in = (lfo.get("tremolo_wait", 0.0), lfo.get("tremolo_rise", 0.0))  # Beats; see LFO.
        self.track = lfo.get("sweep_track", 0.0)  # Key track: Sweep follows each note's pitch.
        self.osc2 = hz.get("osc2") or None
        self.modes = [self.mode, (self.osc2 or {}).get("mode") or {}]
        self.a_off = bool((self.osc2 or {}).get("a_off"))
        self.trace = trace_line(layer_trace(hz)) if layer_trace(hz) else None  # Drawn wave shape: where each key row
        # hits in its wave; bent pieces count as straight.
        fx = hz.get("fx") or {}
        linked = {link["to"] for link in (hz.get("mod") or {}).get("links", ())}
        self.heights = (  # A Height line doing something: each wave gets its own hits; otherwise the fast way.
            any(p[1] != 0.5 for p in fx.get("height", ())) or any(p[1] > 0 for p in fx.get("height_rand", ()))
            or bool({"height", "height_rand"} & linked & set(fx)))
        if self.heights and self.trace is None:  # No drawn shape: straight up, every key at the wave's start.
            self.trace = [list(p) for p in START_TRACE]
        self.height_at = HEIGHT_FROM.get(hz.get("height_from"), 0.5)
        # Knobs the MOD tab moves that aren't lines; each run's values come from made_runs.
        self.hz = hz
        self.moved = {link["to"] for link in (hz.get("mod") or {}).get("links", ())
                      if link["to"] in MOD_SETTINGS and link["to"] not in NOT_EACH
                      and setting_base(hz, link["to"]) is not None}
        self.turned = sorted(name + "_turns" for name in self.moved if name in SPEED_KNOBS)  # Speeds moved: their turns
        # added up.
        # Tremolo Delay / Rise and Modes' Time the MOD tab moves: how far through each repeat.
        self.linked = linked = {link["to"] for link in (hz.get("mod") or {}).get("links", ())}
        self.timed = sorted(name for name, (knobs, read) in TIMED.items()
                            if name.endswith("_in") and linked & set(knobs) and read(hz) is not None)
        self.tune = [name for name in OSC2_TUNE if name in linked] if self.osc2 else []
        n = len(self.copies)
        self.middle = np.isin(np.arange(n), ((n - 1) // 2, n // 2))
        self.runs = [] if self.a_off else self.made_runs(hz, left, ppq, 0)
        if self.osc2:  # OSC B's tune moves its notes; counts from each note stay as the notes have them.
            shift = 100.0 * osc2_shift(self.osc2)
            # Played: the note's own pitch (for the MOD tab's Note).
            moved = dict(hz, _memo={}, tones=[dict(n, cents=n.get("cents", 0.0) + shift, played=pitch(n))
                                              for n in hz["tones"]])
            if abs(self.osc2["fine"]) > 1e-9:  # Fine: alternating gates, else whole-tick gates would round it away.
                moved = {k: v for k, v in moved.items() if k not in ("fixed", "auto")}
                moved["tones"] = [{k: v for k, v in n.items() if k not in ("gate", "auto")} for n in moved["tones"]]
            more = self.made_runs(moved, left, ppq, 1)
            for r in more:
                r["prev"] += len(self.runs) if r["prev"] >= 0 else 0
            self.runs += more
        if self.reverb:
            self.runs += [r for o in (0, 1) for r in self.reverb_runs(hz, left, ppq, [r for r in self.runs
                                                                                        if r["osc"] == o])]
            where = {id(r): i for i, r in enumerate(self.runs)}
            for r in self.runs:
                if "from_run" in r:  # A tail goes on from its note's waves.
                    r["prev"] = where[id(r.pop("from_run"))]
        for r in self.runs:  # A run another goes on from: its last waves are never left out.
            if r["prev"] >= 0:
                self.runs[r["prev"]]["until"] = np.inf
        self.shaped = (any(r["has_" + name].any() for r in self.runs for name in WAVES)
                       or any(m.get("kind") in ("fm", "pulse", "sync") for m in self.modes))
        self.loud = (self.shaped or any(name in (hz.get("fx") or ()) for name in VEL_FX)
                     or bool(self.echo or self.reverb or self.comp) or bool((self.gains != 1.0).any())
                     or "blend" in self.moved or any(np.any(r["level"] != 1.0) for r in self.runs)
                     or any(np.any(r["own"] > 0) for r in self.runs) or bool(hz.get("loud")))
        self.pack()
        self.rack_turns = {name: self.added_up(name) for name in ("chorus_rate", "flanger_rate") if name in self.moved}
        self.starting = self.starting_points() if self.random or "random" in self.moved else None
        self.squeeze = self.comp_curve() if self.comp else None  # Compressor turn-down over time.

    def made_runs(self, hz, left, ppq, osc):
        """One oscillator's runs (0 = OSC A as placed, 1 = OSC B with its tones moved), each a stretch of repeats with
        their values. prev: the run its sound goes on from (-1: none); its counts go on in this one."""
        tail = tails(hz)
        home = hz.get("key", HZ_DEFAULTS["key"]) + hz.get("cents", 0.0) / 100.0  # Key track: from the Hz bass's tone.
        shift = osc2_shift(self.osc2) if osc else 0.0
        b = self.osc2 if osc else None
        # OSC B's tune moved: its tone bent per stretch, as the Pitch line bends it.
        stretches = tone_runs(hz, left, ppq, (lambda beats, tone: self.osc2_keys(hz, beats, tone))
                              if osc and self.tune else None)
        after = follows(hz, [(s[0], e[-1], w[0], w[1]) for s, e, w in stretches])
        runs = [None] * len(stretches)
        for i in sorted(range(len(stretches)), key=lambda i: stretches[i][0][0]):  # Each run after the one it goes on
        # from.
            starts, nexts, whose = stretches[i]
            n0 = whose[0]
            j, chained = after[i]
            prev = runs[j] if j >= 0 else None
            beat = starts / ppq - left
            first = prev["number"][-1] + 1 if prev is not None else 0  # Waves counted along the chain.
            run = {"starts": starts, "waves": nexts - starts, "number": first + np.arange(len(starts)), "beat": beat,
                   "prev": j,
                   "limits": repeat_limits(hz, left, ppq, starts),
                   # Repeats past the tone's end (fall included) are left out: the next tone may touch them.
                   "until": (left + n0["t"] + n0["len"] + tail.get(n0["id"], 0.0)) * ppq if whose[1] is None
                   else np.inf}
            fx = hz.get("fx") or {}
            sources = {}  # MOD tab's sources: worked out once per run.
            for name in NOTE_FX:  # Each tone counts from its own start, like a synth voice.
                run[name] = fx_at(hz, name, beat, n0, sources)
            mono = {}  # Effects tab settings: from the newest note, for the whole sound.
            for name in self.moved:  # MOD tab knobs that aren't lines: from each note too.
                run[name] = (setting_at(hz, name, setting_base(hz, name), beat, None, mono) if name in MOD_RACK
                             else setting_at(hz, name, setting_base(hz, name), beat, n0, sources))
            for name in self.timed:
                run[name] = timed_line(hz, name, beat, n0)
            run["swept"] = np.full(len(beat), "sweep" in fx)  # Sweep at 0: the bump on the lowest key.
            run["has_volume"] = np.full(len(beat), "volume" in fx)
            for name in WAVES:  # Waveform at 0 or none: the plain tone.
                run["has_" + name] = np.full(len(beat), name in fx if b is None else name == b["wave"])
                if b is not None:  # OSC B: its own waveform, not the lines'.
                    shape = run["osc2_shape"] if "osc2_shape" in self.moved else np.full(len(beat), b["shape"])
                    run[name] = shape if name == b["wave"] else np.zeros(len(beat))
            if b is not None:
                run["octave"] = np.zeros(len(beat))  # Octave below is OSC A's.
            run["groups"] = group_count(run["groups"])
            trem = np.cumsum(run["tremolo"] * TREMOLO * run["waves"] / ppq)
            run["turns"] = np.concatenate([[0.0], trem[:-1]])
            if prev is not None and chained:  # Through slides / Legato, as the Vibrato.
                run["turns"] = run["turns"] + prev["turns_end"]
            run["turns_end"] = run["turns"][0] + trem[-1]
            lfo = hz.get("lfo") or {}
            run["vib_rate"] = lfo.get("vibrato_rate", VIBRATO_RATE)
            depth = lfo.get("tremolo_depth")  # No depth set: the old numbers.
            run["trem"] = (0.1, TREMOLO_DEPTH) if depth is None else (1.0 - depth, depth)
            span = note_span(hz, beat, n0)  # Beats from its note's start (chain's first note); for the wave modes.
            run["since"] = beat - (n0["t"] if span is None else span[0])
            run["trem_since"] = run["since"]  # A reverb tail keeps it as at the end.
            if "random" in self.moved:  # Random start moved: read once, at its chain's start.
                head = run["beat"][:1] - run["since"][:1]
                run["random"] = np.full(len(beat), float(setting_at(hz, "random", setting_base(hz, "random"), head,
                                                                    n0, {})[0]))
            for k in self.turned:  # Speeds the MOD tab moves: waves added up repeat by repeat.
                r = run[k[:-6]]
                if k.endswith("fm_ratio_turns"):  # FM wobbles per wave, less Ratio x the wave's number (see wave_hits);
                # added up along the chain.
                    so_far = prev["sum_" + k] if prev is not None else 0.0
                    added = so_far + np.concatenate([[0.0], np.cumsum(r[:-1])])
                    run[k], run["sum_" + k] = added - r * run["number"], added[-1] + r[-1]
                else:  # Speeds times a beat: from the chain's first note, on from the one before.
                    first = (prev[k][-1] + prev[k[:-6]][-1] * (beat[0] - prev["beat"][-1]) if prev is not None
                             and chained else r[0] * run["since"][0])
                    run[k] = first + np.concatenate([[0.0], np.cumsum(r[:-1] * np.diff(beat))])
            run["tone"], run["held"] = n0, whose[1] is None
            run["track"] = pitch(n0) - shift - home  # Keys the note is above the Hz bass's tone.
            # OSC B's Level x the Arpeggio step's loudness.
            level = run["osc2_level"] if b is not None and "osc2_level" in self.moved else (
                b["level"] if b is not None else 1.0)
            run["osc"], run["level"] = osc, level * n0.get("level", 1.0)
            own = note_vel(n0, beat)  # Note's own velocity from its loudness line (of 127); 0 = the Hz bass's.
            run["own"] = own / 127.0 if own is not None else 0.0
            n1 = whose[1]
            if n1 is not None and (n0.get("vel") or n1.get("vel")):  # Slide: from the slid-to note's start on, its
            # velocity line, read at the key press as a synth does.
                into = beat >= n1["t"] - 1e-9
                got = note_vel(n1, beat)
                run["own"] = np.where(into, got / 127.0 if got is not None else 0.0, run["own"])
            run["layer"] = line_at(hz["loud"], beat) if hz.get("loud") else 1.0
            runs[i] = run
        return runs

    def osc2_keys(self, hz, beat, tone):
        """Keys OSC B's tone moves at a beat (array) from its knobs and the MOD tab's Octave / Semi / Fine."""
        sources, got = {}, {}
        for name in OSC2_TUNE:
            k = name[5:]
            v = setting_at(hz, name, self.osc2[k], beat, tone, sources) if name in self.tune else self.osc2[k]
            got[k] = v if k == "fine" else np.round(v)
        return osc2_shift(got) - osc2_shift(self.osc2)

    def starting_points(self):
        """Random start per run and Voice copy (runs x VOICES, 0..1 of a wave), seeded from each chain's start beat, so
        it holds after a Split or a moved left edge."""
        f, at = self.flat, np.minimum(self.each["offsets"], len(self.flat["beat"]) - 1)  # A run with no repeats: any
        # row.
        heads = self.left + f["beat"][at] - f["since"][at] if len(f["beat"]) else np.zeros(len(self.runs))
        drawn = {}
        out = np.zeros((len(self.runs), VOICES))
        for i, h in enumerate(heads):
            seed = int(round(float(h) * 65536)) % (2 ** 32)
            if seed not in drawn:  # OSC A's copies stay as they always were; OSC B's are drawn next.
                drawn[seed] = np.random.default_rng([seed, 7]).random(2 * VOICES)
            o = self.runs[i]["osc"]
            out[i] = drawn[seed][o * VOICES:(o + 1) * VOICES]
        return out

    def reach(self):
        """Keys (below, above) a Height over 100 % can grow onto; cached per KeyGrid."""
        got = self.__dict__.get("_reach")
        if got is None:
            fx, f = self.hz.get("fx") or {}, self.flat
            most = 1.0
            if self.heights and len(f["beat"]):
                most = float(height_times(f["height"]).max()) if "height" in fx else 1.0
                if "height_rand" in fx:
                    most *= 1.0 + float(f["height_rand"].max())
            grow = (min(most, HEIGHT_MOST) - 1.0) * self.n
            got = self._reach = ((math.ceil(self.height_at * grow - 1e-9), math.ceil((1.0 - self.height_at) * grow
                                                                                     - 1e-9)) if grow > 0 else (0, 0))
        return got

    def chain_heads(self):
        """Each run's chain-start beat in the song (as starting_points counts it); cached per KeyGrid."""
        got = self.__dict__.get("_heads")
        if got is None:
            f, at = self.flat, np.minimum(self.each["offsets"], len(self.flat["beat"]) - 1)
            got = self._heads = (self.left + f["beat"][at] - f["since"][at] if len(f["beat"])
                                 else np.zeros(len(self.runs)))
        return got

    def pack(self):
        """Every run's numbers end to end in self.flat (one array each); self.each holds the spans, so made() works all
        of a key's repeats at once."""
        runs = self.runs
        n = np.array([len(r["starts"]) for r in runs], np.int64)
        names = ["starts", "waves", "beat", "limits", "since", "trem_since", "turns", "swept", "has_volume", "groups",
                 "track", "level", "own", "layer", *NOTE_FX, *sorted(self.moved), *self.timed, *self.turned,
                 *("has_" + name for name in WAVES)]
        self.flat = {k: np.concatenate([np.broadcast_to(np.asarray(r[k]), (len(r["starts"]),)) for r in runs])
                     if runs else np.zeros(0) for k in names}
        self.flat["tail_u"] = np.concatenate([r["tail_u"] if "tail_u" in r else np.zeros(len(r["starts"]))
                                              for r in runs]) if runs else np.zeros(0)
        offsets = np.concatenate([[0], np.cumsum(n)[:-1]]).astype(np.int64)
        last = np.maximum(offsets + n - 1, 0)
        f = self.flat
        self.each = {"n": n, "offsets": offsets,
                     "beat0": f["beat"][offsets] if len(f["beat"]) else np.zeros(len(runs)),
                     "end": (f["starts"][last] + f["waves"][last]) if len(f["starts"]) else np.zeros(len(runs)),
                     "moves": np.array([bool(r["offpitch"].any() or r["vibrato"].any()) for r in runs], bool),
                     "until": np.array([r["until"] for r in runs], float),
                     "tail": np.array(["tail_u" in r for r in runs], bool),
                     "prev": np.array([r["prev"] for r in runs], np.int64),
                     "vib_rate": np.array([r["vib_rate"] for r in runs], float),
                     "osc": np.array([r["osc"] for r in runs], np.int64)}

    def reverb_runs(self, hz, left, ppq, runs):
        """Reverb tails: after each chain-ending note its tone goes on for the reverb length (cut where the same pitch
        starts). Made quieter and scattered in made(); tail_u = 0..1 through the tail. runs = one oscillator's."""
        r, tones = self.reverb, hz["tones"]
        soft = SOFT / self.lift("reverb")  # A compressor after it may lift the tail's end, so it runs on further.
        level = self.most("reverb_level", r["level"])  # MOD tab may turn it up: as far as it can go.
        if level ** 2 <= soft:
            return []
        quiet = 1.0 - (soft / level ** 2) ** (1 / 3)  # 0..1 of the tail: past this it's too soft, left out.
        rack = [name for name in self.moved if name in MOD_RACK]  # Effects tab's MOD-moved knobs: applied over the
        # tail, in time.
        leaving = {a["id"] for a, _, _ in links(tones)} | {a["id"] for a, _ in legato_links(hz.get("voice"), tones)}
        last, starts = {}, {}
        for run in runs:  # Each tone's longest held stretch.
            n = run["tone"]
            if run["held"] and len(run["starts"]) and (n["id"] not in last
                                                      or run["starts"][-1] > last[n["id"]]["starts"][-1]):
                last[n["id"]] = run
        for m in tones:
            starts.setdefault(pitch(m), []).append(m["t"])
        for s in starts.values():
            s.sort()
        out = []
        for n in tones:
            src = last.get(n["id"])
            if n["id"] in leaving or src is None:
                continue
            end = n["t"] + n["len"]
            same = starts[pitch(n)]
            k = bisect.bisect_left(same, end - 1e-9)
            nxt = same[k] if k < len(same) else math.inf
            full = r["length"]
            if "reverb_length" in self.linked:  # Length moved: its value when the note ends, from the newest note.
                full = float(setting_at(self.hz, "reverb_length", full, np.array([end]), None, {})[0])
            length = min(full, nxt - end)
            if length <= 1e-9:
                continue
            i = max(0, int(np.searchsorted(src["beat"], end, "right")) - 1)  # Wave in force when the note ends.
            gate, e = float(src["waves"][i]), (left + end) * ppq
            # Tail takes over on the note's own waves (no cut wave) where the fall is quieter; never both on one key
            # row.
            took = len(src["starts"])
            k = max(1, int(np.searchsorted(src["starts"], e - 1e-6)))
            if k < took and src["has_volume"][i]:
                u = np.clip((src["starts"][k:] - e) / (length * ppq), 0.0, 1.0)
                under = np.flatnonzero(src["volume"][k:] < src["volume"][i] * r["level"] ** 2 * (1.0 - u) ** 3)
                k = k + int(under[0]) if len(under) else took
            at = float(src["starts"][k]) if k < took else float(src["starts"][-1] + src["waves"][-1])
            count = int(math.ceil((e + quiet * length * ppq - at) / gate - 1e-9))
            if count <= 0:
                continue
            run = {key: (np.full(count, v[i]) if isinstance(v, np.ndarray) else v) for key, v in src.items()}
            run["starts"] = at + gate * np.arange(count)
            run["waves"], run["number"] = np.full(count, gate), np.arange(count)
            run["beat"] = run["starts"] / ppq - left
            run["since"] = src["since"][i] + (run["starts"] - src["starts"][i]) / ppq
            run["limits"] = np.full(count, math.floor(e + length * ppq + 0.5), np.int64)
            run["until"], run["held"], run["from_run"] = np.inf, False, src
            run["tail_u"] = (run["starts"] - e) / (length * ppq)
            for name in self.turned:  # Speeds as at the note's end, going on from there.
                run[name] = (np.zeros(count) if name.endswith("fm_ratio_turns")
                             else src[name][i] + src[name[:-6]][i] * (run["beat"] - src["beat"][i]))
            mono = {}
            for name in rack:
                run[name] = setting_at(self.hz, name, setting_base(self.hz, name), run["beat"], None, mono)
            if k < took:  # The note's own waves end where the tail takes over.
                for key, v in list(src.items()):
                    if isinstance(v, np.ndarray) and v.shape[:1] == (took,):
                        src[key] = v[:k]
            out.append(run)
        return out

    def added_up(self, name):
        """Waves so far of an Effects Rate the MOD tab moves, as (grid beats, turns), added up step by step so it never
        jumps. Flanger counts from song's start (as the plain one counts: a Split leaves it); coarser before the
        shape."""
        beats = self.flat["beat"]
        end = float(beats.max()) if len(beats) else 0.0

        def summed(a, b):
            dt = max(TIME_STEP, (b - a) / 100000)
            g = a + np.arange(int((b - a) / dt) + 2) * dt
            rate = setting_at(self.hz, name, setting_base(self.hz, name), g, None, {})
            return g, np.concatenate([[0.0], np.cumsum(rate[:-1] * dt)])
        g, turns = summed(0.0, end)
        if name == "flanger_rate" and self.left > 0:
            before = summed(-self.left, 0.0)
            turns = turns + float(np.interp(0.0, *before))
        return g, turns

    def rack_wave(self, name, plain, beat):
        """Waves of an Effects Rate gone by at beat; plain = the Rate as set."""
        if name in self.rack_turns:
            return np.interp(beat, *self.rack_turns[name])
        return plain * beat

    def most(self, name, plain):
        """Highest a knob with no line can go: as far as the MOD tab's links can take it."""
        return setting_most(self.hz, name, plain) if name in self.moved else plain

    def fast_cache(self):
        """cos / sin values of the flat arrays that don't depend on the key row; cached per KeyGrid."""
        c = self.__dict__.get("_fast")
        if c is not None:
            return c
        f, each = self.flat, self.each
        vib_rate = np.repeat(each["vib_rate"], each["n"])
        vib = vib_rate * f["since"]
        vf = 1.0 + VIBRATO * f["vibrato"] * np.sin(2.0 * np.pi * vib)
        trem = self.runs[0]["trem"]
        tf = trem[0] + trem[1] * (1.0 + np.cos(2.0 * np.pi * f["turns"])) / 2.0
        c = self._fast = {"vf": vf, "tf": tf, "one": np.ones(len(f["beat"]))}
        return c

    def fast_ok(self):
        """Whether made_fast can do this KeyGrid (plain settings only); else made()'s NumPy code does."""
        ok = self.__dict__.get("_fast_ok")
        if ok is not None:
            return ok
        f = self.flat
        ok = bool(not self.heights and not self.echo and not self.reverb and not self.comp and not self.shaped and not self.osc2
                  and not self.a_off and not self.flanger and not self.chorus and self.starting is None
                  and not self.moved and not self.track and not any(self.trem_in) and "tremolo_in" not in self.timed
                  and not self.hz.get("loud") and bool(np.all(self.gains == 1.0)) and self.runs
                  and not any(m.get("kind") for m in self.modes)
                  and not self.each["tail"].any() and f["limits"].dtype in (np.float64, np.int64)
                  and f["beat"].dtype == np.float64)
        self._fast_ok = ok
        return ok

    def made_fast(self, key):
        """made() with the compiled loops (same numbers); None = made() does it instead."""
        x = min((self.n - 1) / self.n, max(0.0, (key - self.lo) / self.n))
        xv = min(1.0, max(0.0, (key - self.lo) / max(1, self.n - 1)))
        noise = np.random.default_rng(1000 + key)
        row = key - self.lo
        which = list(range(len(self.copies))) if self.same else [row % len(self.copies)]
        cents = [self.copies[i] for i in which]
        f, each, c = self.flat, self.each, self.fast_cache()
        runs_sel = np.arange(len(self.runs), dtype=np.int64)
        copy_sel = np.array(which, np.int64)
        scale_c = np.array([2.0 ** (-cc / 1200.0) for cc in cents])
        part, number, src, w, st0, run_p, ok = loops().hz_expand(
            runs_sel, copy_sel, scale_c, each["n"], each["offsets"], each["prev"], each["moves"], len(self.runs),
            x, OFF_PITCH, f["offpitch"], c["vf"], f["waves"], f["starts"])
        if not ok or len(part) == 0:
            return None
        hits = np.asarray(trace_hits(self.trace, (key - self.lo + 0.5) / self.n), float) if self.trace else np.zeros(0)
        part2, num2, src2, w2, st2, late, nsrc, noisy_p, place, took = loops().hz_late(
            part, number, src, w, st0, hits, bool(self.trace), x, f["slant"], f["groups"], f["noisy"], len(run_p))
        drawn = noise.random(int(took))
        loud_sw, c1 = c["one"], c["one"]
        if self.loud and f["swept"].any():
            where = f["sweep"]
            swept = 0.08 + 0.92 * np.clip(np.cos(np.pi * (xv - where)), 0.0, 1.0) ** 4
            loud_sw = np.where(f["swept"], swept, 1.0)
        has_wah = bool(self.loud and f["wah"].any())
        if has_wah:
            c1 = 1.0 + np.cos(2.0 * np.pi * WAH * f["wah"] * (xv - 0.5))
        until_p = each["until"][run_p]
        sq, factor, mine, wv, K = loops().hz_finish(
            part2, num2, src2, w2, st2, late, nsrc, noisy_p, place, drawn, until_p, self.gains[copy_sel],
            bool(self.loud), has_wah, f["has_volume"], f["volume"], f["level"], f["octave"], f["own"], f["layer"],
            f["limits"], loud_sw, c1, c["tf"], SOFT)
        if K == 0:
            return None
        if f["limits"].dtype != np.float64:  # Whole-tick limits: the grid is whole too (as repeat_grid makes it).
            sq = sq.astype(f["limits"].dtype)
        self.wave_of[key] = wv
        factor.setflags(write=False)
        mine.setflags(write=False)
        self.mine[key] = mine
        got = self.got[key] = (sq, factor)
        return got

    def made(self, key):
        """A key's repeats as (start, end) ticks in order, none overlapping, each with its share of the velocity. Each
        run x Voice copy is a part; all parts are worked out together (pack)."""
        got = self.got.get(key)
        if got is not None:
            return got
        if loops() and self.fast_ok():
            got = self.made_fast(key)
            if got is not None:
                return got
        x, xv, noise, row, oscs, which, cents, chorus = self._key_place(key)
        run, copy, part, number, src, waves, starts = self._waves_counted(x, oscs, which, cents, chorus)
        part, number, src, waves, starts, late, cap = self._height_hits(key, run, part, number, src, waves, starts)
        starts, fx_late, grid, crushed, osc, tailed, tail_u = self._lateness(
            x, row, noise, run, copy, part, number, src, waves, starts, late)
        (starts, limits, until, hear, fx_late, waves, grid, crushed, osc, fade, gap, env, mix, soft, quiet,
         per) = self._loudness(xv, run, copy, part, number, src, waves, starts, cap, fx_late, grid, crushed, osc,
                               tailed, tail_u)
        keep, all_starts, all_limits, all_env, all_quiet, all_gain, all_waves = self._echoes(
            run, starts, limits, until, hear, fx_late, waves, grid, crushed, fade, gap, env, quiet)
        sq, factor, mine, wv = self._finished(run, oscs, osc, keep, mix, soft, per, all_starts, all_limits, all_env,
                                              all_quiet, all_gain, all_waves)
        self.wave_of[key] = wv
        factor.setflags(write=False)
        mine.setflags(write=False)
        self.mine[key] = mine  # Which repeats take their note's own velocity.
        got = self.got[key] = (sq, factor)
        return got

    def _key_place(self, key):
        """made()'s first step: key position, random numbers, oscillators and Voice copies its row plays, chorus on or
        off."""
        # 0 = lowest key; a Height-grown key counts as the edge row, so Groups / Slant don't push it a wave on.
        x = min((self.n - 1) / self.n, max(0.0, (key - self.lo) / self.n))
        xv = min(1.0, max(0.0, (key - self.lo) / max(1, self.n - 1)))  # Loudness position: 1 = the highest key.
        noise = np.random.default_rng(1000 + key)  # Seeded by the key: the same every time.
        row = key - self.lo
        oscs = [0, 1] if self.osc2 else [0]  # Oscillators this row plays (OSC B's Split keys take turns).
        if self.a_off:
            oscs = [1]
        elif self.osc2 and self.osc2.get("split") and self.n > 1:  # Split: each key row plays one oscillator (one key
        # alone plays both).
            oscs, row = [row % 2], row // 2  # Voice copies' turns: by pairs of rows.
        which = list(range(len(self.copies))) if self.same else [row % len(self.copies)]
        cents = [self.copies[i] for i in which]
        if not self.same:  # Chorus and flanger take turns among the keys of the same copy and oscillator, so every copy
        # has some moved.
            row //= len(self.copies)
        chorus = self.chorus if row % 2 == 1 else None
        return x, xv, noise, row, oscs, which, cents, chorus

    def _waves_counted(self, x, oscs, which, cents, chorus):
        """Each part's repeats with their wave counts along its chain: (run, copy, part, number, src, waves, starts), in
        order."""
        f, each = self.flat, self.each
        runs = np.flatnonzero(np.isin(each["osc"], oscs)) if self.osc2 else np.arange(len(self.runs))
        run = np.repeat(runs, len(cents))
        copy = np.tile(np.array(which, np.int64), len(runs))
        scale = np.tile(np.array([2.0 ** (-c / 1200.0) for c in cents]), len(runs))
        n = each["n"][run]
        # Off pitch and vibrato stretch the waves, counted along the chain like an oscillator's; no waves past a part's
        # end (a held part a slide takes over from would sound on under it).
        first = np.concatenate([[0], np.cumsum(n)[:-1]]).astype(np.int64)  # each part's first repeat, before the
        # counting
        part = np.repeat(np.arange(len(run)), n)
        src = each["offsets"][run][part] + np.arange(len(part)) - first[part]
        wide = np.repeat(scale, n)
        if "detune" in self.moved:  # Detune moved: each repeat's own spread between the copies
            spread = np.tile(np.array([i / (len(self.copies) - 1) - 0.5 for i in which]), len(runs))
            wide = 2.0 ** (-f["detune"][src] * np.repeat(spread, n) / 1200.0)
        if chorus:  # Chorus: up to depth cents and back, counted from the shape's start
            depth = f["chorus_depth"][src] if "chorus_depth" in self.moved else chorus["depth"]
            wide = wide * 2.0 ** (-depth * (1.0 - np.cos(2.0 * np.pi * self.rack_wave("chorus_rate", chorus["rate"],
                                                                                        f["beat"][src])))
                                  / 2.0 / 1200.0)
        scaled = np.bincount(part, wide != 1.0, len(run)) > 0
        moves = (each["moves"][run] | scaled) & (n > 0)
        vib = (f["vibrato_rate_turns"][src] if "vibrato_rate" in self.moved  # Rate moved: turns added up
               else each["vib_rate"][run][part] * f["since"][src])  # otherwise from the note's start, on through slides
               # (user's choice)
        stretch = wide * (1.0 + OFF_PITCH * f["offpitch"][src] * (x - 0.5)) * (
            1.0 + VIBRATO * f["vibrato"][src] * np.sin(2.0 * np.pi * vib))
        inc = np.where(moves[part], 1.0 / stretch, 1.0)  # moved waves each repeat holds (1 when it doesn't move)
        total = np.bincount(part, inc, len(run))
        pos = np.full(len(self.runs), -1, np.int64)
        pos[runs] = np.arange(len(runs))
        up = each["prev"][run]
        up = np.where(up >= 0, pos[np.maximum(up, 0)], -1)
        up = np.where(up >= 0, up * len(cents) + np.tile(np.arange(len(cents)), len(runs)), -1)
        head = np.where(up >= 0, total[np.maximum(up, 0)], 0.0)  # wave count where each part starts, along its chain
        while (up >= 0).any():  # add up along the chain, doubling each pass
            on, safe = up >= 0, np.maximum(up, 0)
            head, up = head + np.where(on, head[safe], 0.0), np.where(on, up[safe], -1)
        counted = moves | (np.abs(head - np.round(head)) > 1e-9)
        j0 = np.ceil(head - 1e-9)
        size = np.where(counted, np.maximum(np.ceil(head + total - 1e-9) - j0, 0), n).astype(np.int64)
        plain = np.flatnonzero(~counted[part])  # parts not counted keep their repeats
        p0 = part[plain]
        got = [(p0, np.round(head[p0]).astype(np.int64) + plain - first[p0], src[plain], f["waves"][src[plain]],
                f["starts"][src[plain]])]
        rows = np.flatnonzero(counted)
        if len(rows):
            k = size[rows]
            p1 = np.repeat(rows, k)
            j = (np.repeat(j0[rows], k) + np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k)).astype(np.int64)
            ends = np.cumsum(inc)
            here = np.concatenate([[0.0], np.cumsum(total)[:-1]])[p1] + (j - head[p1])
            at = np.clip(np.searchsorted(ends, here, "right"), first[p1], first[p1] + n[p1] - 1)
            into = (here - (ends[at] - inc[at])) / inc[at]  # 0..1: how far into the repeat
            got.append((p1, j, src[at], f["waves"][src[at]] / inc[at], f["starts"][src[at]] + into * f["waves"][src[at]]))
        part, number, src, waves, starts = (np.concatenate([g[i] for g in got]) for i in range(5))
        order = np.lexsort((number, part))
        part, number, src, waves, starts = part[order], number[order], src[order], waves[order], starts[order]
        return run, copy, part, number, src, waves, starts

    def _height_hits(self, key, run, part, number, src, waves, starts):
        """Where each wave hits this key row: repeats per hit, their lateness in waves, and the cap in waves."""
        f = self.flat
        late = np.zeros(len(part))
        cap = None  # Height: most waves past its start a note may last
        if self.heights:  # Height: the drawn wave shape squashes or stretches each wave
            times = height_times(f["height"][src]) if "height" in (self.hz.get("fx") or {}) else np.ones(len(src))
            if "height_rand" in (self.hz.get("fx") or {}):  # Height random: each wave gets its own, the same for every
            # key
                u = wave_draws(self.chain_heads()[run[part]], number)
                times = np.clip(times * (1.0 + f["height_rand"][src] * (2.0 * u - 1.0)), 0.0, HEIGHT_MOST)
            again, late = height_hits(self.trace, (key - self.lo + 0.5) / self.n, times, self.height_at, self.n)
            has = np.zeros(len(part), bool)
            has[again] = True  # quiet key: no hit; the note before lasts one wave at most, so a gap shows (user: never
            # held half a wave)
            quiet_next = np.concatenate([(part[1:] != part[:-1]) | ~has[1:], [True]])
            cap = np.where(quiet_next[again], 1.0, np.inf)  # waves from the hit
            part, number, src, waves, starts = part[again], number[again], src[again], waves[again], starts[again]
        elif self.trace:  # drawn wave shape: a wave hits where its line crosses this key row, each hit a repeat of its
        # own
            hits = trace_hits(self.trace, (key - self.lo + 0.5) / self.n)
            if len(hits) != 1:
                again = np.repeat(np.arange(len(part)), len(hits))
                part, number, src, waves, starts = part[again], number[again], src[again], waves[again], starts[again]
            late = np.tile(np.asarray(hits, float), len(part) // max(1, len(hits)))
        return part, number, src, waves, starts, late, cap

    def _lateness(self, x, row, noise, run, copy, part, number, src, waves, starts, late):
        """Each repeat's lateness (Slant, Groups, Random start, Noisy, Growl, flanger, reverb scatter) and the Bitcrush
        grid. Returns (starts, fx_late, grid, crushed, osc, tailed, tail_u)."""
        f, each = self.flat, self.each
        late = late + f["slant"][src] * x + np.floor(x * f["groups"][src]) / f["groups"][src]
        if self.starting is not None:  # Random start: each copy's waves start that far in, all through
            amount = f["random"][src] if "random" in self.moved else self.random
            late = late + amount * self.starting[run, copy][part]
        # random numbers per part, in order: Noisy, then the reverb's
        count = np.bincount(part, minlength=len(run))
        noisy = np.bincount(part, f["noisy"][src] != 0, len(run)) > 0
        tail = each["tail"][run]
        took = count * noisy + count * tail
        base = np.concatenate([[0], np.cumsum(took)[:-1]]).astype(np.int64)
        drawn = noise.random(int(took.sum()))
        place = base[part] + np.arange(len(part)) - np.concatenate([[0], np.cumsum(count)[:-1]]).astype(np.int64)[part]
        if noisy.any():
            on = noisy[part]
            late = np.where(on, late + f["noisy"][src] * drawn[np.where(on, place, 0)], late)
        osc = each["osc"][run][part]
        grid = np.zeros(len(late))  # Bitcrush grid in ticks; 0 = none
        for o in range(len(self.modes)):
            mine = osc == o
            mode = self.mode_now(o, src)
            if mode.get("kind") == "growl" and mine.any():  # Growl: late by 0 to amount turns over `every` waves
                every = int(mode["every"])
                late = np.where(mine, late + GROWL * mode["amount"] * (number % every) / (every - 1), late)
            if mode.get("kind") == "crush" and np.any(mode["amount"] > 0):
                grid = np.where(mine, mode["amount"] ** 2 * CRUSH * self.ppq, grid)
        # Effects lateness: added after Bitcrush, as a synth's FX follow its oscillator
        crushed = grid > 0
        fx_late = np.zeros(len(late))
        fl = self.flanger
        i = row  # row: among the keys of the same copy and oscillator, as the chorus
        mix = f["flanger_mix"][src] if "flanger_mix" in self.moved else fl["mix"] if fl else 0.0
        on = np.floor((i + 1) * mix + 1e-9) > np.floor(i * mix + 1e-9)  # Mix: does this key move (each repeat's own)
        if fl and np.any(on):
            # Depth: late up to depth and back, from the song's start, like Random start; Split keeps it
            depth = f["flanger_depth"][src] if "flanger_depth" in self.moved else fl["depth"]
            if "flanger_rate" in self.rack_turns:  # Rate moved: turns added up from the song's start
                turns = self.rack_wave("flanger_rate", fl["rate"], f["beat"][src])
            else:
                turns = fl["rate"] * (self.left + f["beat"][src])
            moved = depth * (1.0 - np.cos(2.0 * np.pi * turns)) / 2.0
            if np.ndim(on):
                moved = np.where(on, moved, 0.0)
            fx_late = np.where(crushed, fx_late + moved, fx_late)
            late = np.where(crushed, late, late + moved)
        tailed = tail[part]
        tail_u = f["tail_u"][src]  # reverb tail: more and more scattered
        if tailed.any():
            later = place + (count * noisy)[part]
            spread = f["reverb_scatter"][src] if "reverb_scatter" in self.moved else self.reverb["scatter"]
            scatter = spread * 0.5 * tail_u * drawn[np.where(tailed, later, 0)]
            fx_late = np.where(tailed & crushed, fx_late + scatter, fx_late)
            late = np.where(tailed & ~crushed, late + scatter, late)
        starts = starts + late * waves
        fx_late = fx_late * waves  # in ticks
        return starts, fx_late, grid, crushed, osc, tailed, tail_u

    def _loudness(self, xv, run, copy, part, number, src, waves, starts, cap, fx_late, grid, crushed, osc, tailed,
                  tail_u):
        """Each repeat's end limit and loudness. Returns (starts, limits, until, hear, fx_late, waves, grid, crushed,
        osc, fade, gap, env, mix, soft, quiet, per)."""
        f, each = self.flat, self.each
        hear = f["beat"][src]  # beat the compressor's turn-down is read at
        if self.comp and tailed.any() and not self.after("reverb"):  # a tail after the compressor: read at its note's
        # end
            hear = np.where(tailed, each["beat0"][run][part], hear)
        limits = f["limits"][src]
        if cap is not None and np.isfinite(cap).any():
            capped = np.floor(starts + np.where(np.isfinite(cap), cap, 0.0) * waves + 0.5)
            limits = np.where(np.isfinite(cap), np.minimum(limits, capped), limits).astype(limits.dtype)
        until = each["until"][run][part]
        fade = f["echo_fade"][src] if "echo_fade" in self.moved else None  # echo Fade moved: each repeat's own
        gap = f["echo_time"][src] if "echo_time" in self.moved else None
        quiet = np.zeros(len(starts), bool)
        # each note's own velocity of 127 (0 = the Hz bass's), and its layer's loudness line, applied after the effects
        # like a fader
        per = np.column_stack([f["own"][src], f["layer"][src]]) if len(src) else np.zeros((0, 2))
        if self.loud:
            trem = self.trem(src)
            where = f["sweep"][src]
            if self.track or "sweep_track" in self.moved:  # Key track: the sweep moves with each key above the tone
                track = f["sweep_track"][src] if "sweep_track" in self.moved else self.track  # else the Hz bass's own
                # tone
                where = where + track * f["track"][src] / max(1, self.n - 1)
            swept = 0.08 + 0.92 * np.clip(np.cos(np.pi * (xv - where)), 0.0, 1.0) ** 4
            loud = np.where(f["swept"][src], swept, 1.0)
            loud = loud * (1.0 + np.cos(2.0 * np.pi * WAH * f["wah"][src] * (xv - 0.5))) / 2.0
            if any(self.trem_in) or "tremolo_in" in self.timed:  # Tremolo comes in after its Delay, over its Rise, from
            # each note's start
                come = self.trem_come(src)
                d = trem[1] * come
                loud = loud * (1.0 - d * (1.0 - np.cos(2.0 * np.pi * f["turns"][src])) / 2.0)
            else:
                loud = loud * (trem[0] + trem[1] * (1.0 + np.cos(2.0 * np.pi * f["turns"][src])) / 2.0)
            if "blend" in self.moved:  # Blend moved by the MOD tab: each repeat's own
                b, middle = f["blend"][src], self.middle[copy][part]
                gains = np.where(middle, np.minimum(1.0, 2.0 * (1.0 - b)), np.minimum(1.0, 2.0 * b))
            else:
                gains = self.gains[copy][part]
            vol = np.where(f["has_volume"][src], f["volume"][src], 1.0) * (
                gains * f["level"][src])  # Blend and OSC B's Level
            loud = loud * vol
            if tailed.any():  # reverb: starts at its level, then fades
                level = f["reverb_level"][src] if "reverb_level" in self.moved else self.reverb["level"]
                loud = np.where(tailed, loud * level ** 2 * (1.0 - tail_u) ** 3, loud)
            soft = np.where(number % 2 == 1, 1.0 - f["octave"][src], 1.0)  # Octave below: odd waves softer, on the
            # velocity itself
            if self.shaped:  # SUB: hits in every wave, as loud as the waveforms say
                plain = ~np.any([f["has_" + name][src] for name in WAVES], axis=0)
                got = [(np.zeros(0, np.int64), np.zeros(0), np.zeros(0))]
                for o, mode in enumerate(self.modes):
                    sel = np.flatnonzero(osc == o) if self.osc2 else np.arange(len(starts))
                    if not len(sel):
                        continue
                    where, mix = wave_hits([(WAVES[name], f[name][src[sel]], f["has_" + name][src[sel]])
                                            for name in WAVES], plain[sel], number[sel], f["since"][src[sel]],
                                           self.mode_now(o, src[sel]))
                    keep = mix >= SOFT
                    got.append((sel[np.nonzero(keep)[0]], (starts[sel, None] + where * waves[sel, None])[keep],
                                mix[keep]))
                    if not self.osc2:
                        break
                rows = np.concatenate([g[0] for g in got]).astype(np.int64)
                starts = np.concatenate([g[1] for g in got])
                limits, until, hear, fx_late = limits[rows], until[rows], hear[rows], fx_late[rows]
                waves = waves[rows]
                grid, crushed, osc = grid[rows], crushed[rows], osc[rows]
                fade = fade[rows] if fade is not None else None
                gap = gap[rows] if gap is not None else None
                env, mix, soft = loud[rows], np.concatenate([g[2] for g in got]), soft[rows]
                quiet = vol[rows] < SOFT
                per = per[rows]
            else:
                env, mix = loud, np.ones(len(loud))
                quiet = vol < SOFT
        else:
            env, mix, soft = np.ones(len(starts)), np.ones(len(starts)), np.ones(len(starts))
        return (starts, limits, until, hear, fx_late, waves, grid, crushed, osc, fade, gap, env, mix, soft, quiet,
                per)

    def _echoes(self, run, starts, limits, until, hear, fx_late, waves, grid, crushed, fade, gap, env, quiet):
        """Bitcrush grid, repeats kept before the run's end, the compressor and echoes. Returns (keep, then a list each
        of starts, limits, env, quiet, gain, waves: the sound, then each echo)."""
        # velocity part = sqrt(env x mix) x soft x echo gain; the compressor moves only env
        if crushed.any():  # snap to the Bitcrush grid, then add the Effects lateness
            grid = np.where(crushed, grid, 1.0)
            starts = np.where(crushed, np.floor(starts / grid + 0.5) * grid + fx_late, starts)
        keep = starts < until - 1e-6
        late_comp = self.echo is not None and self.after("echo")  # the compressor squeezes the echoes too
        if self.comp:  # one gain for every key row, so the tone across keys stays
            pre = env[keep]
            env[keep] = np.minimum(1.0, pre * self.squeezed(hear[keep]))
        all_starts, all_limits, all_env, all_quiet = [starts[keep]], [limits[keep]], [env[keep]], [quiet[keep]]
        all_gain = [np.ones(int(keep.sum()))]
        all_waves = [waves[keep]]  # each echo copies the sound's wave
        if self.echo and len(run):  # echo: the whole sound again, later and quieter, one line of notes each
            made = all_starts[0], all_limits[0], all_env[0], all_quiet[0]
            most = self.lift("echo")  # the compressor after it may lift a quiet one
            fades = self.echo["fade"] if fade is None else fade[keep]
            times = self.echo["time"] if gap is None else gap[keep]  # Time moved: each repeat's own
            for i in range(1, int(self.echo["repeats"]) + 1):
                gain = fades ** (i / 2.0)  # loudness goes with the velocity squared
                if np.max(gain, initial=0.0) ** 2 * most < SOFT:
                    break
                shift = i * times * self.ppq
                all_starts.append(made[0] + shift)
                all_limits.append(made[1] + (int(math.floor(shift + 0.5)) if gap is None
                                             else np.floor(shift + 0.5).astype(np.int64)))
                if late_comp:  # squeezed as heard then, among the other echoes
                    all_env.append(np.minimum(1.0, pre * gain * gain
                                              * self.squeezed(hear[keep] + i * times)))
                else:
                    all_env.append(made[2])
                all_gain.append(np.full(len(made[0]), 1.0 if late_comp else gain))
                all_quiet.append(made[3])
                all_waves.append(all_waves[0])
        return keep, all_starts, all_limits, all_env, all_quiet, all_gain, all_waves

    def _finished(self, run, oscs, osc, keep, mix, soft, per, all_starts, all_limits, all_env, all_quiet, all_gain,
                  all_waves):
        """Each note's velocity part and layer line, with too-quiet repeats left out and repeats on one grid. Returns
        (sq, factor, mine, wv)."""
        if len(run):
            st, li = np.concatenate(all_starts), np.concatenate(all_limits)
            wv = np.concatenate(all_waves)
            env, qu = np.concatenate(all_env), np.concatenate(all_quiet)
            sets = len(all_starts)  # the sound and its echoes
            mixed = env * np.tile(mix[keep], sets)
            fa = np.sqrt(mixed) * np.tile(soft[keep], sets) * np.concatenate(all_gain)
            if self.comp:  # too quiet even after the compressor: left out
                qu = qu | (mixed * np.concatenate(all_gain) ** 2 < SOFT)
            pe = np.tile(per[keep], (sets, 1))
            if self.hz.get("loud"):  # layer line where each note starts, echoes and reverb tail included, like a fader
                pe[:, 1] = line_at(self.hz["loud"], st / self.ppq - self.left)
            fa = fa * np.where(pe[:, 0] > 0, pe[:, 0], 1.0) * pe[:, 1]
            qu = qu | (pe[:, 1] <= 0)  # layer line at 0 means silence
            if len(oscs) > 1 and qu.any():  # with two oscillators, a quiet repeat is cut only if the other is quiet too
                drop = silent_beside(st, li, qu, np.tile(osc[keep], sets))
                st, li, fa, qu, pe, wv = st[~drop], li[~drop], fa[~drop], qu[~drop], pe[~drop], wv[~drop]
            # Blend / OSC B: per tick the loudest kept, quiet ones last; a tick is left out only if all its repeats are
            # quiet.
            if (self.gains != 1.0).any() or "blend" in self.moved or self.osc2:
                first = np.lexsort((-fa, qu))
                st, li, fa, qu, pe, wv = st[first], li[first], fa[first], qu[first], pe[first], wv[first]
            sq, which = repeat_grid(st, li)
            factor, mine, wv = fa[which], pe[which, 0] > 0, wv[which]
            heard = ~qu[which]  # volume 0: left out
            sq, factor, mine, wv = sq[heard], factor[heard], mine[heard], wv[heard]
        else:
            sq, factor, mine, wv = np.zeros((0, 2), np.int64), np.zeros(0), np.zeros(0, bool), np.zeros(0)
        return sq, factor, mine, wv

    def trem(self, src=slice(None)):
        """Tremolo (steady part, depth) for these repeats (src: places in self.flat): the run's, or each repeat's own
        when moved."""
        if "tremolo_depth" not in self.moved:
            return self.runs[0]["trem"]
        d = self.flat["tremolo_depth"][src]
        return 1.0 - d, d

    def trem_come(self, src=slice(None)):
        """Tremolo come-in (0..1) for these repeats: none for Delay, then over Rise, from each note's start."""
        if "tremolo_in" in self.timed:
            return self.flat["tremolo_in"][src]
        wait, rise = self.trem_in
        since = self.flat["trem_since"][src]
        return np.clip((since - wait) / rise, 0.0, 1.0) if rise > 0 else (since >= wait - 1e-9).astype(float)

    def mode_now(self, o, src):
        """Oscillator o's Mode for these repeats (0 = OSC A, 1 = OSC B): as set, or each repeat's own when moved;
        progress when Time is moved."""
        mode = self.modes[o]
        prefix = "osc2_" if o else ""
        name = prefix + f"{mode.get('kind')}_{MODE_AMOUNTS.get(mode.get('kind'))}"
        if name in self.moved:
            mode = dict(mode, **{MODE_AMOUNTS[mode["kind"]]: self.flat[name][src]})
        if f"{prefix}{mode.get('kind')}_in" in self.timed:
            mode = dict(mode, progress=self.flat[f"{prefix}{mode['kind']}_in"][src])
        speed = {"fm": "ratio", "pulse": "rate"}.get(mode.get("kind"))
        if speed and f"{prefix}{mode['kind']}_{speed}" in self.moved:  # Ratio / Rate moved: turns added up
            name = f"{prefix}{mode['kind']}_{speed}"
            mode = dict(mode, **{speed: self.flat[name][src], "turns": self.flat[name + "_turns"][src]})
        return mode

    def after(self, kind):
        """True when the compressor is on and comes after `kind`."""
        return bool(self.comp and kind in self.order and self.order.index(kind) < self.order.index("compressor"))

    def lift(self, kind):
        """Most times louder the compressor after `kind` can make a sound (its Gain), else 1."""
        return 10.0 ** (self.most("compressor_gain", self.comp["gain"]) / 20.0) if self.after(kind) else 1.0

    def comp_curve(self):
        """Compressor gain per step (Attack / Release smoothing). Hears Volume and tremolo, not each key's Sweep, Wah or
        Blend (its tone). Returns (start beat, step, times as loud at each step); tail and echoes count only when after
        them."""
        f, each, comp = self.flat, self.each, self.comp
        if not len(f["beat"]):
            return None
        lv = np.where(f["has_volume"], f["volume"], 1.0)
        if self.osc2:  # OSC B as loud as its Level
            lv = lv * f["level"]
        trem = self.trem()
        if any(self.trem_in) or "tremolo_in" in self.timed:
            lv = lv * (1.0 - trem[1] * self.trem_come() * (1.0 - np.cos(2.0 * np.pi * f["turns"])) / 2.0)
        else:
            lv = lv * (trem[0] + trem[1] * (1.0 + np.cos(2.0 * np.pi * f["turns"])) / 2.0)
        tails = np.repeat(each["tail"], each["n"])
        if tails.any():
            level = f["reverb_level"] if "reverb_level" in self.moved else self.reverb["level"]
            lv = np.where(tails, lv * level ** 2 * (1.0 - f["tail_u"]) ** 3, lv)
        ends = each["end"] / self.ppq - self.left
        t0 = float(each["beat0"].min())
        t1 = float(ends.max())
        echo = self.echo if self.after("echo") else None
        if echo:
            t1 += echo["repeats"] * self.most("echo_time", echo["time"])
        dt = max(1 / 128, (t1 - t0) / 100000)  # step: fine enough for the tremolo, never too many
        size = int((t1 - t0) / dt) + 2
        power = np.zeros(size)
        faded = echo and "echo_fade" in self.moved  # echo Fade moved: each step's, from the notes sounding
        fades = np.zeros(size) if faded else None
        for r in range(len(self.runs)):  # each note's loudness at every step it sounds; notes add up
            o, n = int(each["offsets"][r]), int(each["n"][r])
            if not n or each["tail"][r] and not self.after("reverb"):
                continue
            b, v = f["beat"][o:o + n], lv[o:o + n]
            k0, k1 = int(math.ceil((b[0] - t0) / dt)), int(math.floor((ends[r] - t0) / dt))
            if k1 >= k0:
                p = np.interp(t0 + np.arange(k0, k1 + 1) * dt, b, v) ** 2
                power[k0:k1 + 1] += p
                if faded:
                    fades[k0:k1 + 1] += p * np.interp(t0 + np.arange(k0, k1 + 1) * dt, b, f["echo_fade"][o:o + n])
        if echo:  # echoes after it count too
            dry = power.copy()
            fade = fades / np.maximum(power, 1e-24) if faded else echo["fade"]
            gaps = None
            if "echo_time" in self.moved:  # Time moved: each step's sound returns after its own gap
                gaps = setting_at(self.hz, "echo_time", echo["time"], t0 + np.arange(size) * dt, None)
            for i in range(1, int(echo["repeats"]) + 1):
                if gaps is not None:
                    k = np.arange(size) + np.round(i * gaps / dt).astype(np.int64)
                    ok = k < size
                    np.add.at(power, k[ok], ((fade[ok] if faded else fade) ** (2 * i)) * dry[ok])
                    continue
                k = int(round(i * echo["time"] / dt))
                if k < size:
                    power[k:] += (fade[:size - k] if faded else fade) ** (2 * i) * dry[:size - k]
        # knobs as the MOD tab moves them, at each step: by the newest note, as a synth's effects.
        at = t0 + np.arange(size) * dt
        thr, ratio, gain = (setting_at(self.hz, f"compressor_{k}", comp[k], at, None) if f"compressor_{k}"
                            in self.moved else comp[k] for k in ("threshold", "ratio", "gain"))
        db = 10.0 * np.log10(np.maximum(power, 1e-24))
        want = np.maximum(0.0, db - thr) * (1.0 - 1.0 / ratio)  # dB to turn down
        down = np.empty(size)
        a = 1.0 - math.exp(-dt / comp["attack"]) if comp["attack"] > 0 else 1.0
        rel = 1.0 - math.exp(-dt / comp["release"]) if comp["release"] > 0 else 1.0
        now = 0.0
        if {"compressor_attack", "compressor_release"} & self.linked:  # Attack / Release moved: each step's own
            a, rel = (np.ones(size) * v if f"compressor_{k}" not in self.linked else np.where(
                t > 0, 1.0 - np.exp(-dt / np.maximum(t, 1e-12)), 1.0) for k, v, t in (
                ("attack", a, setting_at(self.hz, "compressor_attack", comp["attack"], at, None)),
                ("release", rel, setting_at(self.hz, "compressor_release", comp["release"], at, None))))
            for k, (w, up, back) in enumerate(zip(want.tolist(), a.tolist(), rel.tolist())):
                now += (w - now) * (up if w > now else back)
                down[k] = now
        else:
            for k, w in enumerate(want.tolist()):
                now += (w - now) * (a if w > now else rel)
                down[k] = now
        return t0, dt, 10.0 ** ((gain - down) / 20.0)

    def squeezed(self, beat):
        """Times as loud the compressor makes the sound at these beats."""
        if self.squeeze is None:
            return np.full(len(beat), 10.0 ** (self.comp["gain"] / 20.0))
        t0, dt, g = self.squeeze
        return g[np.clip(np.round((np.asarray(beat) - t0) / dt).astype(np.int64), 0, len(g) - 1)]

    def squares(self, key):
        """A key's repeats as (start, end) ticks, in order."""
        return self.made(key)[0]

    def wave_at(self, key, starts):
        """Wave length in ticks of the repeat each of a key's notes (start ticks) starts in; None when the key has no
        repeats."""
        sq = self.made(key)[0]
        if not len(sq):
            return None
        at = np.maximum(np.searchsorted(sq[:, 0], starts, "right") - 1, 0)
        return self.wave_of[key][at]

    def factor(self, key, starts):
        """Velocity factor (0..1) of a key's notes at these start ticks."""
        sq, factor = self.made(key)
        if not len(sq):
            return np.ones(len(starts))
        at = np.minimum(np.searchsorted(sq[:, 0], starts), len(sq) - 1)
        return np.where(sq[at, 0] == starts, factor[at], 1.0)

    def factor_own(self, key, starts):
        """factor and own together, in one search."""
        sq, factor = self.made(key)
        if not len(sq):
            return np.ones(len(starts)), np.zeros(len(starts), bool)
        at = np.minimum(np.searchsorted(sq[:, 0], starts), len(sq) - 1)
        hit = sq[at, 0] == starts
        return np.where(hit, factor[at], 1.0), hit & self.mine[key][at]

    def own(self, key, starts):
        """Which notes take their own velocity from the loudness line (factor then of 127)."""
        sq, _ = self.made(key)
        if not len(sq):
            return np.zeros(len(starts), bool)
        at = np.minimum(np.searchsorted(sq[:, 0], starts), len(sq) - 1)
        return (sq[at, 0] == starts) & self.mine[key][at]
