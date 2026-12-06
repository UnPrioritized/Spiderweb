"""Rendered ahead's player (PLAN.md R3): plays the blocks files/ahead_pieces.py made, joined, through the sound device.

How it fits in: the MIDI out "Rendered ahead" is a Sink (takes every message, sends nothing), so the usual player
(files/playback.Player) still runs the play line, page turns and edits while playing; AheadPlay makes and plays the
sound, and the window's play tick moves the play line to what is HEARD (Player.follow), so the line waits when the
sound waits.

At the grey (a block not made yet): Slow down to keep up ON = the sound waits (stutters) until it's made; OFF
(default) = skips: silence at the song's speed, the maker jumps past the line (it makes from where the sound is).
FIRST BATCH (user 2026-11-03: the first play stuttered and skipped notes; it must sound like a replay there): the
line waits at Play until START_S of sound is made from it (less near the song's end / with a shorter Render ahead),
silence before the first note too; Lower it by itself may lower only once the first piece is back and the start
has waited START_LOWER_S (a dense start). Stop fades (synth.FADE_MS).
Loudness: OUR limiter over the joined pieces (pieces are made without one: no level jumps at the joins),
App.ahead_opts limiter 0 Off / 1 Brickwall / 2 Balanced + ceiling_db.
Lower it by itself (R1c, Kestrel + BASSMIDI): sound made ahead under LOW_SHARE of Render ahead (at least
LOW_LEAST s) = the next pieces' voice limit x LOWER_STEP; above RISE_SHARE = back up a step every RISE_EVERY s."""

import math
import threading
import time

import numpy as np

from files import errors
from files.ahead_pieces import BLOCK, EdoPart, Maker, Song, same_tempo
from files.playback import AHEAD
from files.synth import RATE, Player, Synth, SynthError

FLOOR_VOICES = {"voices": 1024, "bass_voices": 50}  # lowering never goes under these
RISE_EVERY = 2.0  # seconds between steps back up
FOLLOW_S = 0.02  # the play line moved to the heard sound when it's further off than this
START_S = 5.0  # seconds made from the play line before playing starts (the first batch; user 2026-11-03: 10 too long)
START_LOWER_S = 3.0  # a start waiting longer than this (first piece back): Lower it by itself may lower


def merlin_gap(ccs, fonts):
    """Why Merlin can't make this song yet (a key of "ra.kestrel_*"), or None: more than one soundfont ("fonts"),
    any CC line but pitch bends + their bend range ("cc"): its README says CC7 / CC11 aren't applied properly yet,
    and a pan line (measured, R8: dev/scratch/r8_seams.py) came out different depending on where a piece starts
    (-45 dB, the same every run); bends (31-EDO, Hz bass) measured exact."""
    if len(fonts) > 1:
        return "fonts"
    if any((m & 0xF0) not in (0xE0, 0xB0) or (m & 0xF0) == 0xB0 and (m >> 8) & 0x7F not in _BEND_RANGE
           for _, m in ccs or ()):
        return "cc"
    return None


_BEND_RANGE = (101, 100, 6, 38)  # (RPN 0 = the bend range: its controllers)


def loaded_gap(lm):
    """merlin_gap for a loaded MIDI: "cc" when any of its tracks has a controller other than the bend range (its
    counts per channel x kind, midi_index c_kinds: nothing read). Measured 2026-11-03: a volume + pan line made
    Merlin's piece differ from its whole render by -59 dB."""
    from files.midi_index import CC_KINDS
    for t in lm.tracks:
        kinds = getattr(t, "c_kinds", None)
        if kinds is None or not len(kinds):
            continue
        kinds = np.asarray(kinds).reshape(-1, 2)
        kind = kinds[:, 0] % CC_KINDS
        if ((kind < 128) & ~np.isin(kind, _BEND_RANGE) & (kinds[:, 1] > 0)).any():
            return "cc"
    return None


class DcCompiled:
    """The DC blocker (synth.dc_block, Kestrel's 15 Hz high-pass) compiled: a frame at a time."""

    def __init__(self, fn):
        from files.synth import dc_coefficients
        self.fn, self.c, self.z = fn, dc_coefficients(), np.zeros((2, 2))

    def process(self, x):
        x = np.array(x, np.float32)  # (its own copy, filtered in place)
        self.fn(x, self.c, self.z)
        return x


class DcNumpy:
    """The same filter without the own loops, a CHUNK at a time: its two poles are a conjugate pair p, p*, so the recursive
    part is 2 Re(A v) with v[n] = p v[n-1] + x[n] (A = p / (p - p*)), and v over a chunk = p^k (p v_before +
    cumsum(x p^-j)) (|p|^-CHUNK stays near 2); then b0 w + b1 w[-1] + b2 w[-2]. Matches the compiled one to ~1e-9."""
    CHUNK = 512

    def __init__(self):
        from files.synth import dc_coefficients
        b0, b1, b2, a1, a2 = dc_coefficients()
        self.b = (b0, b1, b2)
        p = complex(-a1 / 2, math.sqrt(max(0.0, a2 - a1 * a1 / 4)))
        self.p, self.A = p, p / (p - p.conjugate())
        k = np.arange(self.CHUNK)
        self.pk, self.pinv = p ** (k + 1), p ** -k.astype(np.float64)
        self.v = np.zeros(2, complex)
        self.w1, self.w2 = np.zeros(2), np.zeros(2)  # (w a frame and two frames back)

    def process(self, x):
        x = np.asarray(x, np.float64)
        out = np.empty((len(x), 2), np.float32)
        b0, b1, b2 = self.b
        for a in range(0, len(x), self.CHUNK):
            c = x[a:a + self.CHUNK]
            n = len(c)
            # v[a + k] = p^(k+1) v_before + sum_j<=k p^(k-j) x_j = p^k (p v_before + cumsum(x p^-j))
            s = np.cumsum(c * self.pinv[:n, None], axis=0)
            v = (self.pk[:n, None] / self.p) * (self.p * self.v[None, :] + s)
            w = 2 * (self.A * v).real
            w_1 = np.concatenate([self.w1[None, :], w[:-1]])
            w_2 = np.concatenate([self.w2[None, :], self.w1[None, :], w[:-2]])[:n]
            out[a:a + n] = b0 * w + b1 * w_1 + b2 * w_2
            self.v = v[-1]
            self.w2 = w[-2] if n > 1 else self.w1
            self.w1 = w[-1]
        return out


class AheadLimiter:
    """Keeps the joined sound under the ceiling. With the Kestrel connector (0.7.0): Kestrel's own output stage
    (kestrel.Stage: DC blocker, Balanced = leveler + look-ahead brickwall, as its renders), DELAY = its look-ahead.
    Without (fallback): looking one block ahead, nothing gets through; Brickwall comes back up quickly (FAST s),
    Balanced slowly (SLOW s); both HOLD the gain HOLD_S first; Off = the sound as it is (it may clip)."""
    BLOCK = 64
    DELAY = 2 * BLOCK
    FAST, SLOW, HOLD_S = 0.05, 0.3, 0.02

    omni = None

    def __init__(self, mode=2, ceiling_db=0.0, dc=True, linked=False):
        self.mode = mode
        # (DC blocker ahead of it, user 2026-11-04: Shinki's wall end is nearly all DC (117 dB of 117.5 dB), the
        # limiter pulled everything down with it: a dark dip before the end, a noisy tail after)
        self.dc = None
        from files import kestrel
        # (user 2026-11-04: KESTREL'S OWN output stage when the connector has it (0.7.0): DC blocker + its Balanced /
        # Brickwall (+ Omni, 0.10.3), exactly as official renders sound; ours below = the fallback (BASSMIDI-only
        # setups))
        self.kestrel = kestrel.Stage.make(mode, ceiling_db, dc, linked)  # (linked: OmniMIDI's two sides together)
        if self.kestrel is not None:
            self.DELAY = self.kestrel.latency
            return
        if mode == kestrel.OMNI:
            # (no stage: Built-in's OmniMIDI-style limiter (synth.live_limit) after our DC blocker, at full volume)
            from files import synth as S
            st = S.limit_state()
            st[S.LIM_ON] = st[S.LIM_MIX] = 1.0  # (on from the start: nothing to fade from)
            self.omni = (st, np.zeros(S.LIM_SLOTS))
            self.DELAY = S.LIM_DELAY
            if dc:
                self.dc = self._own_dc()
            return
        if dc:
            self.dc = self._own_dc()
        self.top = 10 ** (ceiling_db / 20)
        self.inp = np.zeros((self.BLOCK, 2), np.float32)
        self.out = [np.zeros((self.BLOCK, 2), np.float32)]
        self.env, self.gain, self.held = self.top, 1.0, 0
        release = self.FAST if mode == 1 else self.SLOW
        self.fall = math.exp(-self.BLOCK / (release * RATE))
        self.hold = max(1, int(self.HOLD_S * RATE / self.BLOCK))

    @staticmethod
    def _own_dc():
        from files import speed
        fast = speed.loops()
        # (picked once: the two keep their own states, switching mid-song would click)
        return DcCompiled(fast.dc_block) if fast is not None else DcNumpy()

    def process(self, x):
        if self.omni is not None:
            if self.dc is not None and len(x):
                x = self.dc.process(x)
            x = np.array(x, np.float32)
            if len(x):
                from files.synth import live_limit
                live_limit(self.omni[0], x, self.omni[1], 0)
            return x
        if self.kestrel is not None:
            return self.kestrel.process(x)
        if self.dc is not None and len(x):
            x = self.dc.process(x)
        if self.mode == 0:  # (Off: as it is, the same delay so the play line's sums stay right)
            inp = self.inp = np.concatenate([self.inp, x])
            out, self.inp = inp[:len(x)], inp[len(x):]
            return out
        B = self.BLOCK
        inp = self.inp = np.concatenate([self.inp, x])
        k = len(inp) // B - 1
        if k > 0:
            peaks = np.abs(inp[:(k + 1) * B]).reshape(k + 1, -1).max(axis=1)
            ahead = np.maximum(peaks[:-1], peaks[1:])
            env, fall, top, held = self.env, self.fall, self.top, self.held
            gains = np.empty(k + 1)
            gains[0] = self.gain
            for i in range(k):
                a = float(ahead[i])
                if a >= env:
                    env, held = a, self.hold
                elif held:
                    held -= 1
                else:
                    env = max(a, env * fall)
                gains[i + 1] = top / max(env, top)
            self.env, self.gain, self.held = env, gains[-1], held
            t = (np.arange(1, B + 1) / B)[None, :]
            ramp = (gains[:-1, None] * (1 - t) + gains[1:, None] * t).reshape(-1, 1)
            self.out.append(inp[:k * B] * ramp.astype(np.float32))
            self.inp = inp[k * B:]
        out = np.concatenate(self.out)
        self.out = [out[len(x):]]
        return out[:len(x)]


class Sink:
    """The MIDI out "Rendered ahead" for the usual player: messages go nowhere (AheadPlay makes the sound)."""
    lead = 0

    def send(self, msg):
        pass

    def close(self):
        pass


class AheadPlay:
    """Owned by the App (app.ahead_play). The Maker is kept between plays (an unchanged song plays at once from
    what's made) and dropped when the engine / its settings / the soundfonts change."""

    def __init__(self, app):
        self.app = app
        self.maker = None
        self.key = None  # (engine, settings, soundfonts, card) the maker was made for
        self.audio = None  # synth.Player
        self.play_at = 0  # the song frame handed to the sound next
        self.started = False  # (the first batch is made: from then on Slow down OFF skips; set on the window's thread)
        self.since = 0.0  # (when Play was pressed)
        self.gate = threading.Event()
        self.load = None  # a thread opening BASSMIDI's soundfonts
        self.factor = 1.0  # (Lower it by itself: the voice limit's share in use)
        self._rose = 0.0
        self.skipped = 0  # frames skipped (silence) since Play
        self.slow = False  # (the Slow down tick, copied each tick for the sound's thread)
        self.picked = None  # (the Engine dropdown's engine at Play: kept while playing)
        # (M2 Make ahead while stopped: the play line / notes as last seen, since when they rest, the song is old,
        # the frame made from (None = nothing made while stopped), the place a making error was said for)
        self._seen, self._rest_since, self._dirty = None, 0.0, True
        self._edits = 0  # (changes so far: each one starts the rest again)
        self._why_said = None  # (why Kestrel stands in, as last said while stopped)
        self.idle_anchor = None
        self._failed_at = None
        self._edo_part = None  # (31-EDO's Loaded MIDI tick: its notes as Song columns, made once: Song.joined)
        # (the tick Songs are made near: far into a huge-tick song their frames count from just before it; moved
        # only when playing / the line goes where that clock isn't exact any more, then everything is made again)
        self.near = 0

    # ------------------------------------------------------------ settings

    def _want_key(self, engine):
        from window.hz_preview import font_list
        app = self.app
        opts = {k: v for k, v in app.ahead_opts.items() if k not in ("lower", "limiter", "ceiling_db", "while_stopped",
                                                                   "dc_blocker", "omni_linked")}
        from files import playback  # (31-EDO's tuning: in the pieces' bends, so a change = all made again)
        return (engine, tuple(sorted(opts.items())), tuple(font_list(app.hz_preview)), app.kestrel_opts.get("card", ""),
                playback.edo_shift if app.out.edo else 0.0)

    def engine_for(self, ccs):
        """(the engine the song is made with, why Kestrel stands in for Merlin or None). R6: what Merlin can't do yet
        goes to Kestrel by itself: channel volume / expression lines (CC7 / CC11: Merlin doesn't apply them yet),
        more than one soundfont (refused). While playing: the Engine picked at Play (a change waits for the next Play,
        like every other setting; it switched mid-song at the next edit, hunt 2026-11-03)."""
        from window.hz_preview import font_list
        from files.render_ahead import engine_used
        engine = self.picked if self.audio is not None and self.picked else engine_used(self.app.ahead_engine.get())
        lm = self._loaded()
        if engine != "merlin":  # (BASSMIDI with a loaded MIDI: the card's piece files read by BASSMIDI, L4)
            return engine, None
        # (31-EDO's per-note-name tuning: Merlin plays it since our Kestrel fork's per-note tuning, measured equal
        # to Kestrel 2026-11-13, dev/scratch/hear_edo_merlin.py)
        why = merlin_gap(ccs, font_list(self.app.hz_preview)) or (loaded_gap(lm) if lm is not None else None)
        if why == "cc" and not self.app.ahead_opts.get("exact"):  # (user 2026-11-03: speed first unless ticked)
            why = None
        return ("kestrel", why) if why else (engine, None)

    def song(self, rendered, ccs, ports, ppq, bpm, tempo, engine, at=None):
        """What the pieces are made of: your shapes (a Song), with the loaded MIDI along (a LoadedSong: its tracks
        as the track list mutes them) when one is loaded. at = the tick it will play from: a huge-tick song whose
        clock isn't exact there gets one counted from just before it (self.near; playback.TimeMap)."""
        if at is not None:  # (asked on the tempo alone first: the whole song made once, not again after a far jump)
            from files.ahead_pieces import ORIGIN_BACK_S
            from files.playback import TimeMap
            changes = list(tempo) if tempo else [(0, int(round(60e6 / bpm)))]
            if TimeMap(ppq, changes, self.near, ORIGIN_BACK_S).far_from(int(at)):
                self.near = int(at)
        return self._song(rendered, ccs, ports, ppq, bpm, tempo, engine)

    def far_off(self, at):
        """True when the made song's clock isn't exact at tick `at` (a far jump in a huge-tick song): the song is
        made again near it (idle)."""
        song = self.maker.song if self.maker is not None else None
        return song is not None and song.map.far_from(int(at))

    def _song(self, rendered, ccs, ports, ppq, bpm, tempo, engine):
        from files.ahead_loaded import song_for
        edo = self._edo_first(engine)  # (BASSMIDI: one sound a row, as live Built-in play; hunt 2026-11-07)
        one = edo is not None and engine == "bassmidi"
        rows = self.app.edo_loaded_rows(AHEAD) if edo is not None else None  # (31-EDO's Loaded MIDI tick)
        n = len(rows) if rows is not None else 0
        drums = self.app.out.edo_drums  # (31-EDO: channel 10 = drums, Settings → Sound)
        if n and len(rendered) >= n:  # (play_apart puts them after your own: those joined to a part made once)
            if self._edo_part is None or not self._edo_part.fits(rows, edo, one, drums):
                self._edo_part = None  # (the old one let go first: memory)
                self._edo_part = EdoPart(rows, edo, one, drums)
            own = Song.joined(np.asarray(rendered)[:len(rendered) - n], self._edo_part, ccs, ports,
                              self.app.picture_use10, ppq, bpm, tempo, edo, one, drums, near=self.near)
        else:
            own = Song(rendered, ccs, ports, self.app.picture_use10, ppq, bpm, tempo, edo, one_sound=one,
                       drums=drums, near=self.near)
        lm = self._loaded()
        from notes.loaded_map import links
        return song_for(lm, own, self.app.track_list.loaded_mutes() if lm is not None else (),
                        links(self.app.loaded_map) if lm is not None else ())

    def _loaded(self):
        """The loaded MIDI made from its own bytes, or None: none loaded, or 31-EDO's Loaded MIDI tick (its notes
        come in the rows instead, App.play_apart)."""
        from files.playback import AHEAD
        app = self.app
        return None if app.loaded is None or app.edo_loaded(AHEAD) else app.loaded

    def _edo_first(self, engine):
        """31-EDO's first channel for this engine while the 31-EDO + Audio ticks are on, else None: BASSMIDI's after
        the Hz bass ports like live play (96), the graphics card's the highest two ports a loaded MIDI played as
        written leaves free, like live Kestrel (playback.edo_ports; hunt 2026-11-13: on its ports our tuning put its
        notes off key), else the top two (playback.EDO_KESTREL)."""
        from files.playback import EDO_FIRST, EDO_KESTREL, edo_ports
        if not self.app.out.edo:
            return None
        if engine == "bassmidi":
            return EDO_FIRST
        lm = self._loaded()
        if lm is None:
            return EDO_KESTREL
        from files.play_loaded import track_ports
        kit = {0} if self.app.out.edo_drums else set()  # (channel 10's drums: port 1, ahead_pieces.EDO_DRUMS)
        return edo_ports(set((track_ports(lm)[0] % 16).tolist()) | kit)

    def _say_why(self, why):
        if why:
            from files.lang import tr
            self.app.status.config(text=tr("ra.kestrel_" + why))

    def _ensure_maker(self, engine):
        """The Maker for the current settings and this engine (a new one when they changed; the sound playing goes on
        with it). Returns an error text or None."""
        key = self._want_key(engine)
        if self.maker is not None and key == self.key:
            return None
        if self.maker is not None:
            self.maker.close()
        self.maker, self.key = None, None
        engine, _, fonts, card = key[:4]  # (the 5th, 31-EDO's tuning, only makes it new)
        synth = None
        if engine == "bassmidi":
            try:
                if self.app.synth is None:
                    self.app.synth = Synth()
            except SynthError as e:
                return str(e)
            synth = self.app.synth
            if synth.needs_open(list(fonts)) and not (self.load and self.load.is_alive()):
                self.load = threading.Thread(target=self._open_fonts, args=(synth, list(fonts)), daemon=True)
                self.load.error = None
                self.load.start()
        self.maker = Maker(engine, self.app.ahead_opts, fonts, card, synth)
        self.key = key
        self.factor = 1.0
        errors.note("Rendered ahead", f"{engine}, ahead {self.app.ahead_seconds} s")
        return None

    def _open_fonts(self, synth, fonts):
        try:
            synth.set_fonts(fonts)
        except SynthError as e:
            self.load.error = str(e)

    def drop(self):
        """Everything made let go (settings changed, MIDI out changed, closing)."""
        self.stop()
        self.idle_anchor, self._dirty, self._why_said = None, True, None
        if self.maker is not None:
            lm = getattr(self.maker.song, "lm", None)
            if lm is not None:  # (the hand-overs kept on the loaded MIDI let go too: up to ~600 MB, hunt 11-04)
                lm._ahead_carries = None
            self.maker.close()
        self.maker, self.key = None, None
        self._edo_part = None  # (31-EDO's loaded part: made again when needed)
        try:  # (its grey goes at once: another MIDI out picked while making stopped left it, hunt 2026-11-03)
            self.draw_grey()
        except Exception:  # (closing: the window's gone)
            pass

    # ------------------------------------------------------------ playing

    def start(self, rendered, ccs, ports, ppq, bpm, tempo, start_beat):
        """Play from start_beat. Returns an error text, or None."""
        from files.render_ahead import engine_used
        self.stop()  # (the Engine dropdown read anew: engine_for keeps it while playing)
        self.idle_anchor = None  # (made while stopped: kept, played from)
        self.picked = engine_used(self.app.ahead_engine.get())
        engine, why = self.engine_for(ccs)
        err = self._ensure_maker(engine)
        if err:
            return err
        self.maker.error = None  # (each Play tries again: a failed piece's cause may be gone, hunt 2026-11-03)
        self.maker.update_song(self.song(rendered, ccs, ports, ppq, bpm, tempo, engine, at=start_beat * ppq))
        song = self.maker.song
        self._say_why(why)
        try:
            if self.app.synth is None:
                self.app.synth = Synth()
        except SynthError as e:
            return str(e)
        if not self.app.synth.can_play:
            from files.lang import tr
            return tr("synth.no_device")
        self.stop()
        self.play_at = max(0, song.frame(int(round(start_beat * ppq))))
        self.started, self.skipped, self.since = False, 0, time.monotonic()
        self.gate = threading.Event()  # (the play line's Player.ready: set with the first batch)
        from files.render_ahead import take_opts
        o = take_opts(self.app.ahead_opts)
        try:
            self.audio = Player(self.app.synth, self.pull, 1.0, limiter=AheadLimiter(o["limiter"], o["ceiling_db"],
                                                                                    o["dc_blocker"], o["omni_linked"]))
        except SynthError as e:
            self.audio = None
            return str(e)
        self.audio.play(self.play_at)
        self.tick()
        return None

    def changed(self, rendered, ccs, ports, ppq, bpm, tempo):
        """The notes / tempo changed while playing: only the changed stretch (+ its ring) turns grey and is made
        again (R5); playing goes on."""
        if self.maker is None:
            return
        engine, why = self.engine_for(ccs)
        if engine != self.maker.engine:  # (a CC7 / CC11 line drawn or gone: the other engine, all made again)
            err = self._ensure_maker(engine)
            if err:  # (the play waits for a maker that never comes: tick hands this back, the play stops + says it)
                self._switch_err = err
                return
            self._say_why(why)
        old = self.maker.song
        song = self.song(rendered, ccs, ports, ppq, bpm, tempo, engine)
        if old is not None and self.audio is not None and not same_tempo(old, song):
            # (another tempo: the play place and the sound already handed over are on the old tempo's clock; moved
            # to the same beat on the new one, or the line jumped back / ahead, hunt 2026-11-03)
            def moved(f):
                return song.frame(int(round(old.map.tick(max(0, f) / RATE))))
            with self.audio.lock:
                self.play_at = moved(self.play_at)
                self.audio.remap(moved)
        if self.maker.update_song(song):
            self.draw_grey()

    def playing(self):
        return self.audio is not None

    def pull(self, n):
        """(sound's thread) The next frames: made ones, None = wait, silence = skipped (Slow down off)."""
        m = self.maker
        if m is None or m.song is None:  # (an engine switch while playing: the new maker has no song yet. Wait;
            return None  # an empty answer meant "the end" and stopped the play, audit 2026-12-06 row 7)
        if not self.started:  # (the first batch isn't made yet: the line waits, silence before the first note too)
            return None
        got = m.take(self.play_at, n)
        if got is None:
            if self.slow:  # (read on the window's thread: Tk can't be asked from here)
                return None
            k = min(n, BLOCK - self.play_at % BLOCK)  # (to the block's end: the next may be made)
            self.play_at += k
            self.skipped += k
            return np.zeros((k, 2), np.float32)
        self.play_at += len(got)
        return got

    def first_batch(self):
        """(window's thread) True once enough is made from the play line to start: START_S (or what Render ahead /
        free memory / the rest of the song allows), counted from the first note when Play is before it."""
        m = self.maker
        lo, hi = m.span
        if hi <= lo:
            return True
        at = max(self.play_at, lo)
        if at >= hi:
            return True
        need = min(START_S, self.app.ahead_seconds, m.room(), (hi - at) / RATE)
        return m.made_ahead(at) >= need - 1e-6

    def tick(self):
        """(window's thread, every play tick) Pieces looked after; the voice limit lowered / raised. Returns an
        error text when making failed (the caller stops and says it), else None."""
        m = self.maker
        if m is None:
            err, self._switch_err = getattr(self, "_switch_err", None), None
            return err
        self.slow = self.app.slow_ahead.get()
        if self.load is not None:
            if self.load.is_alive():
                return None
            err, self.load = self.load.error, None
            if err:
                return err
        self._lower()
        m.step(self.play_at, self.app.ahead_seconds)
        if not self.started and m.song is not None and self.first_batch():
            self.started = True
            self.gate.set()
        return m.error

    # ------------------------------------------------------------ making while stopped (M2)

    def mark_dirty(self):
        """The notes / tempo / mutes changed while stopped: the song is built again once they rest (each change
        starts the rest again: a tempo point dragged builds it once, after)."""
        self._dirty = True
        self._edits += 1
        self._failed_at = None
        self.forget_closed()

    def forget_closed(self):
        """Stopped, and the MIDI the made sound is of was closed (New, Open, another loaded): its bytes and what was
        made let go now, also with making while stopped off (hunt 2026-11-03: kept until the next Play)."""
        m = self.maker
        lm = getattr(m.song, "lm", None) if m is not None else None
        if self.audio is None and lm is not None and lm is not self.app.loaded:
            m.set_song(None)
        if self.audio is None and self._edo_part is not None and self.app.loaded is None:
            self._edo_part = None  # (31-EDO's loaded part + the sound made with it: that MIDI's gone)
            if m is not None:
                m.set_song(None)

    def idle_wanted(self):
        """True while making ahead while stopped is on for this window (Rendered ahead picked, the tick on, not
        playing, the Hz bass preview not playing: it comes first, hunt 2026-11-03)."""
        from files.playback import AHEAD
        app = self.app
        hz = getattr(app, "hz_window", None)
        preview = getattr(hz, "preview", None) if hz else None
        if preview is not None and preview.playing():
            return False
        return self.audio is None and app.midi_device.get() == AHEAD and bool(app.ahead_opts.get("while_stopped"))

    def idle(self):
        """(window's thread, every IDLE_MS while stopped) Once the play line and the notes rested REST_S: the song
        built again if it changed, then made from the play line up to Render ahead seconds (the grey shows what's
        not made yet). Returns False when it should stop looking (not wanted any more)."""
        from files.render_ahead import REST_S
        app = self.app
        if not self.idle_wanted():
            if self.idle_anchor is not None:
                self.idle_anchor = None
                self.draw_grey()
            return False
        now = time.monotonic()
        seen = (app.playhead, self._edits)
        if seen != self._seen:
            self._seen, self._rest_since = seen, now
        if now - self._rest_since < REST_S or self._failed_at == seen:
            return True
        at = app.playhead * (self.maker.song.ppq if self.maker is not None and self.maker.song is not None else 1)
        if self._dirty or self.maker is None or self.maker.song is None or self.far_off(at):
            parts = app.ahead_parts()  # (rendered, ccs, ports, ppq, bpm, tempo) or None (a number being typed)
            if parts is None:
                return True
            rendered, ccs, ports, ppq, bpm, tempo = parts
            engine, why = self.engine_for(ccs)
            err = self._ensure_maker(engine)
            if err:
                self._failed_at = seen
                app.status.config(text=err)
                return True
            self.maker.error = None
            self.maker.update_song(self.song(rendered, ccs, ports, ppq, bpm, tempo, engine, at=app.playhead * ppq))
            if why != self._why_said:  # (said once, when it's news: hunt 2026-11-03, it replaced every edit's text)
                self._say_why(why)
            self._why_said = why
            self._dirty = False
        m = self.maker
        if m.error:  # (a new rest place or an edit since it failed: tried again, hunt 2026-11-03)
            m.error = None
        if self.load is not None:  # (BASSMIDI's soundfonts opening)
            if self.load.is_alive():
                return True
            err, self.load = self.load.error, None
            if err:
                self._failed_at = self._seen
                app.status.config(text=err)
                return True
        song = m.song
        self.idle_anchor = max(0, song.frame(int(round(app.playhead * song.ppq))))
        m.step(self.idle_anchor, app.ahead_seconds, moving=False)
        if m.error:
            self._failed_at = self._seen
            app.status.config(text=m.error)
        self.draw_grey()
        return True

    def ended(self):
        """True once the sound's end was played (the play line then runs to its own end and stops)."""
        return self.audio is not None and not self.audio.active()

    def _lower(self):
        from files.render_ahead import LOW_LEAST, LOW_SHARE, LOWER_STEP, RISE_SHARE
        m = self.maker
        if m.engine == "merlin" or not self.app.ahead_opts.get("lower") or self.audio is None:
            if self.factor != 1.0:
                self._set_factor(1.0)
            return
        made = m.made_ahead(self.play_at)
        ahead = self.app.ahead_seconds
        now = time.monotonic()
        if not self.started and (not m.took or now - self.since < START_LOWER_S):
            return  # (the first batch: never lowered while the soundfonts load / before a dense start shows)
        if made < max(LOW_LEAST, LOW_SHARE * ahead):
            if now - self._rose > RISE_EVERY / 2:  # (one step per half RISE_EVERY at most)
                self._set_factor(self.factor * LOWER_STEP)
                self._rose = now
        elif made > RISE_SHARE * ahead and self.factor < 1.0 and now - self._rose > RISE_EVERY:
            self._set_factor(min(1.0, self.factor / LOWER_STEP))
            self._rose = now
        elif made > RISE_SHARE * ahead and self.factor == 1.0 and m.low and now - self._rose > RISE_EVERY:
            # (R5: calm at the full limit: blocks made lowered and still far enough ahead are made again at the
            # full limit; the ones nearer than the lowering mark stay, so this can't lower it again by itself)
            near = self.play_at + int((max(LOW_LEAST, LOW_SHARE * ahead) + BLOCK / RATE) * RATE)
            for i in sorted(m.low):
                if i * BLOCK >= near:
                    m.clear(i * BLOCK, (i + 1) * BLOCK)
            self._rose = now

    def _set_factor(self, f):
        m = self.maker
        key = "bass_voices" if m.engine == "bassmidi" else "voices"
        full = self.app.ahead_opts[key]
        f = max(f, min(1.0, FLOOR_VOICES[key] / max(1, full)))
        if f == self.factor:
            return
        self.factor = f
        m.opts[key] = max(1, int(full * f))
        m.lowered = f < 1.0

    def draw_grey(self):
        """The faint grey drawn again on the piano roll and the track list (M4, while shown)."""
        self.app.roll.draw_ahead_grey()
        tracks = getattr(self.app, "track_list", None)
        if tracks is not None:
            tracks.draw_playhead()

    def grey_beats(self, b0, b1):
        """(R4) [(from, to)] beats between b0 and b1 not made yet, while playing; stopped and making ahead (M2):
        only from the play line to Render ahead seconds past it (the whole song in grey would be in the way)."""
        m = self.maker
        song = None if m is None else m.song
        idle = self.audio is None and self.idle_anchor is not None
        if (self.audio is None and not idle) or song is None or not len(song) or b1 <= b0:
            return []
        ppq = song.ppq
        f0, f1 = song.frame(max(0, int(b0 * ppq))), song.frame(max(0, int(math.ceil(b1 * ppq))))
        if idle:
            f0 = max(f0, self.idle_anchor)
            f1 = min(f1, self.idle_anchor + int(min(self.app.ahead_seconds, m.room()) * RATE))
            if f1 <= f0:
                return []
        return [(song.map.tick(a / RATE) / ppq, song.map.tick(b / RATE) / ppq) for a, b in m.grey(f0, f1)]

    def buffer_text(self):
        """(M3, user 2026-11-03) "Audio buffer: 12.4 / 60" at the status line's right end: seconds made in a row
        from the play line, of Render ahead; "(to the end)" once all that's left of the song is made. Only while
        playing or making while stopped; "" otherwise (past the song's end too)."""
        from files.lang import tr
        m = self.maker
        if m is None or m.song is None or not len(m.song):
            return ""
        if self.audio is not None:
            at = self.play_at
        elif self.idle_anchor is not None:
            at = self.idle_anchor
        else:
            return ""
        lo, hi = m.span
        at = max(at, lo)
        if at >= hi:
            return ""
        ahead = self.app.ahead_seconds
        rest = (hi - at) / RATE
        made = min(m.made_ahead(at), rest, ahead)
        if self.audio is not None and not self.started:  # (PLAN F, user: a loading sign at the first Play, as
            # Kestrel's live play says it starts: the play line waits for the soundfont on the card + START_S)
            if m.card_loading():  # (only while the soundfonts really go to the card, hunt 11-04)
                return tr("ra.starting_card")
            need = min(START_S, ahead, m.room(), rest)
            # (one decimal at most: less free memory / the ring's end gave "4.87393", hunt 11-04)
            return tr("ra.starting", n=f"{min(made, need):.1f}", m=f"{need:.1f}".rstrip("0").rstrip("."))
        key = "ra.buffer_end" if rest < ahead and made >= rest - 1e-6 else "ra.buffer"
        return tr(key, n=f"{made:.1f}", m=f"{ahead:,}")

    def heard_sec(self, tmap=None):
        """Seconds on tmap (the play line's TimeMap; None = the Song's own) of the sound heard right now (None:
        silence while waiting for the first / next block). Through the tick: far into a huge-tick song the two
        clocks count from different origins."""
        if self.audio is None:
            return None
        f = self.audio.position()
        return None if f is None else self.sec_on(f, tmap)

    def sec_on(self, f, tmap=None):
        """The song frame f in seconds on tmap, always through the tick: the two maps may count from other origins,
        and a typed BPM's play line uses 60,000,000 / BPM exactly while the pieces use whole microseconds like the
        file (140 BPM: the line fell a beat behind at beat 1,000,000; hunt 2026-11-26)."""
        song = self.maker.song if self.maker is not None else None
        if song is None or tmap is None:
            return f / RATE
        return tmap.sec(song.map.tick(f / RATE))

    def stop(self):
        if self.audio is not None:
            self.audio.stop()
            self.audio = None
        if self.factor != 1.0 and self.maker is not None:
            self._set_factor(1.0)
