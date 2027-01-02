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
import sys
import threading
import time

import numpy as np

from files import errors
from files.ahead_pieces import BLOCK, EdoPart, Maker, Song, same_tempo
from files.playback import AHEAD
from files.synth import RATE, Player, Synth, SynthError

FLOOR_VOICES = {"voices": 1024, "bass_voices": 50}  # the lowest voice limits Lower it by itself uses
RISE_EVERY = 2.0  # seconds between steps back up
FOLLOW_S = 0.02  # seconds; the play line snaps to the heard sound beyond this gap
START_S = 5.0  # seconds made before playing starts (user 2026-11-03: 10 was too long)
LOWER_REST_S = 10.0  # seconds after a stop for low memory before Lower it by itself may act
START_LOWER_S = 3.0  # seconds a start waits before Lower it by itself may act


def merlin_gap(fonts):
    """Why Merlin can't make this song (a "ra.kestrel_*" key) or None: more than one soundfont. CC lines are fine since
    Kestrel 1.5.0 (within 0.1 dB of Kestrel; their tick removed: user)."""
    return "fonts" if len(fonts) > 1 else None


class DcCompiled:
    """The DC blocker (synth.dc_block) compiled."""

    def __init__(self, fn):
        from files.synth import dc_coefficients
        self.fn, self.c, self.z = fn, dc_coefficients(), np.zeros((2, 2))

    def process(self, x):
        x = np.array(x, np.float32)  # copy: the filter works in place
        self.fn(x, self.c, self.z)
        return x


class DcNumpy:
    """The same DC blocker in NumPy, a chunk at a time (matches the compiled one to ~1e-9). CHUNK keeps |p|^-CHUNK near
    2: a bigger chunk loses precision."""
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
        self.w1, self.w2 = np.zeros(2), np.zeros(2)  # w1 / w2: the last two frames' w

    def process(self, x):
        x = np.asarray(x, np.float64)
        out = np.empty((len(x), 2), np.float32)
        b0, b1, b2 = self.b
        for a in range(0, len(x), self.CHUNK):
            c = x[a:a + self.CHUNK]
            n = len(c)
            # closed form of the recursion over one chunk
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
    """Keeps the joined sound under the ceiling: Kestrel's output stage when there, else our own look-ahead limiter."""
    BLOCK = 64
    DELAY = 2 * BLOCK
    FAST, SLOW, HOLD_S = 0.05, 0.3, 0.02

    omni = None

    def __init__(self, mode=2, ceiling_db=0.0, dc=True, linked=False):
        self.mode = mode
        # DC blocker before it (user 2026-11-04: DC dragged the limiter down: a dark dip, a noisy tail)
        self.dc = None
        from files import kestrel
        # Kestrel's own output stage when the connector has it (0.7.0), so renders sound the same; ours below =
        # BASSMIDI-only fallback (user 2026-11-04)
        self.kestrel = kestrel.Stage.make(mode, ceiling_db, dc, linked)  # linked: both sides together (OmniMIDI)
        if self.kestrel is not None:
            self.DELAY = self.kestrel.latency
            return
        if mode == kestrel.OMNI:
            # No stage: Built-in's OmniMIDI-style limiter (synth.live_limit) after our DC blocker, at full volume
            from files import synth as S
            st = S.limit_state()
            st[S.LIM_ON] = st[S.LIM_MIX] = 1.0  # on from the start, nothing to fade in
            self.omni = (st, np.zeros(S.LIM_SLOTS), S.live_limiter())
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
        # picked once: switching mid-song would click
        return DcCompiled(fast.dc_block) if fast is not None else DcNumpy()

    def process(self, x):
        if self.omni is not None:
            if self.dc is not None and len(x):
                x = self.dc.process(x)
            x = np.array(x, np.float32)
            if len(x):
                self.omni[2](self.omni[0], x, self.omni[1], 0)
            return x
        if self.kestrel is not None:
            return self.kestrel.process(x)
        if self.dc is not None and len(x):
            x = self.dc.process(x)
        if self.mode == 0:  # Off: as it is, same delay so the play line stays in step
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
    """The MIDI out "Rendered ahead": takes messages and sends nothing; AheadPlay makes the sound."""
    lead = 0

    def send(self, msg):
        pass

    def close(self):
        pass


class AheadPlay:
    """Owned by the App. The Maker is kept between plays and dropped when the engine, settings or soundfonts change."""

    def __init__(self, app):
        self.app = app
        self.maker = None
        self.key = None  # engine, settings, soundfonts, card: what the Maker is made for
        self.audio = None  # synth.Player
        self.play_at = 0  # next song frame for the sound
        self.started = False  # first batch made (set on the window's thread)
        self.since = 0.0  # when Play was pressed
        self.gate = threading.Event()
        self.load = None  # thread opening BASSMIDI's soundfonts
        self.factor = 1.0  # share of the voice limit in use (Lower it by itself)
        self._rose = 0.0
        self.skipped = 0
        self.slow = False  # Slow down tick, copied each tick for the sound thread
        self.picked = None  # Engine dropdown's choice at Play; kept while playing
        # making while stopped: what was last seen, when it rested, whether the song is stale (dirty)
        self._seen, self._rest_since, self._dirty = None, 0.0, True
        self._edits = 0  # edit count; each edit restarts the rest
        self._why_said = None  # why Kestrel stands in, last said while stopped
        self.idle_anchor = None
        self._failed_at = None
        self._tried = None  # play line + edits making was last tried at after a stop for low memory
        self._no_lower_till = 0.0  # Lower it by itself rests: making had stopped for low memory
        self._keep_short = False  # playing just stopped short of memory: not tried again at once
        self._edo_part = None  # 31-EDO's Loaded MIDI notes as Song columns, made once
        # tick the Songs are made near (huge-tick songs: their clock is exact only near it)
        self.near = 0
        errors.every_poll(self._look_at_card)

    # ------------------------------------------------------------ settings

    def _want_key(self, engine):
        from window.hz_preview import font_list
        app = self.app
        opts = {k: v for k, v in app.ahead_opts.items() if k not in ("lower", "limiter", "ceiling_db", "while_stopped",
                                                                   "dc_blocker", "omni_linked")}
        if not self.rts_on(engine):  # its boxes change nothing then
            opts = {k: v for k, v in opts.items() if not k.startswith("rts")}
        from files import playback  # 31-EDO tuning: in the bends, so a change makes all again
        return (engine, tuple(sorted(opts.items())), tuple(font_list(app.hz_preview)), app.kestrel_opts.get("card", ""),
                playback.edo_shift if app.out.edo else 0.0)

    def engine_picked(self):
        """The Engine setting; while playing, the one picked at Play."""
        from files.render_ahead import engine_used
        return self.picked if self.audio is not None and self.picked else engine_used(self.app.ahead_engine.get())

    def rts_on(self, engine):
        """True when Realtime simulation is used: ticked, with Kestrel picked (not standing in for Merlin, where the
        tick is greyed)."""
        from files.kestrel import rts_here
        return bool(self.app.ahead_opts["rts"]) and engine == self.engine_picked() == "kestrel" and rts_here()

    def engine_for(self):
        """Returns (engine, reason Kestrel stands in or None); while playing, the engine picked at Play."""
        from window.hz_preview import font_list
        engine = self.engine_picked()
        why = merlin_gap(font_list(self.app.hz_preview)) if engine == "merlin" else None
        return ("kestrel", why) if why else (engine, None)

    def song(self, rendered, ccs, ports, ppq, bpm, tempo, engine, at=None):
        """Song of your shapes plus the loaded MIDI (tracks as muted); at = tick it plays from."""
        if at is not None:  # tempo alone first: the song is made once, not again after a far jump
            from files.ahead_pieces import ORIGIN_BACK_S
            from files.playback import TimeMap
            changes = list(tempo) if tempo else [(0, int(round(60e6 / bpm)))]
            if TimeMap(ppq, changes, self.near, ORIGIN_BACK_S).far_from(int(at)):
                self.near = int(at)
        return self._song(rendered, ccs, ports, ppq, bpm, tempo, engine)

    def far_off(self, at):
        """True when the made song's clock isn't exact at tick `at`."""
        song = self.maker.song if self.maker is not None else None
        return song is not None and song.map.far_from(int(at))

    def _song(self, rendered, ccs, ports, ppq, bpm, tempo, engine):
        from files.ahead_loaded import song_for
        edo = self._edo_first(engine)  # BASSMIDI: one sound per row, like live Built-in play.
        one = edo is not None and engine == "bassmidi"
        rows = self.app.edo_loaded_rows(AHEAD) if edo is not None else None
        n = len(rows) if rows is not None else 0
        drums = self.app.out.edo_drums  # 31-EDO: channel 10 = drums (Settings → Sound)
        if n and len(rendered) >= n:  # play_apart puts them after your own notes: joined to a part made once.
            if self._edo_part is None or not self._edo_part.fits(rows, edo, one, drums):
                self._edo_part = None  # let the old part go first (memory)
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
        """The loaded MIDI, or None when none is loaded or 31-EDO's Loaded MIDI tick carries it."""
        from files.playback import AHEAD
        app = self.app
        return None if app.loaded is None or app.edo_loaded(AHEAD) else app.loaded

    def _edo_first(self, engine):
        """31-EDO's first channel for this engine (None unless the 31-EDO + Audio ticks are on): BASSMIDI after the Hz
        bass ports, Kestrel on free high ports."""
        from files.playback import EDO_FIRST, EDO_KESTREL, edo_ports
        if not self.app.out.edo:
            return None
        if engine == "bassmidi":
            return EDO_FIRST
        lm = self._loaded()
        if lm is None:
            return EDO_KESTREL
        from files.play_loaded import track_ports
        kit = {0} if self.app.out.edo_drums else set()  # channel 10's drums: port 1 (ahead_pieces.EDO_DRUMS)
        return edo_ports(set((track_ports(lm)[0] % 16).tolist()) | kit)

    def _say_why(self, why):
        if why:
            from files.lang import tr
            self.app.status.config(text=tr("ra.kestrel_" + why))

    def _ensure_maker(self, engine):
        """The Maker for the current settings and engine (a new one when they changed). Returns an error text or
        None."""
        key = self._want_key(engine)
        if self.maker is not None and key == self.key:
            return None
        if self.maker is not None:
            self.maker.close()
        self.maker, self.key = None, None
        engine, _, fonts, card = key[:4]  # the 5th item (31-EDO tuning) only makes the key new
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
        self.maker = Maker(engine, {**self.app.ahead_opts, "rts": self.rts_on(engine)}, fonts, card, synth)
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
        """Lets go of everything made (settings, MIDI out changed, closing)."""
        self.stop()
        self.idle_anchor, self._dirty, self._why_said = None, True, None
        if self.maker is not None:
            lm = getattr(self.maker.song, "lm", None)
            if lm is not None:  # the hand-overs kept on the loaded MIDI too (up to ~600 MB)
                lm._ahead_carries = lm._ahead_past = None
            self.maker.close()
        self.maker, self.key = None, None
        self._edo_part = None  # 31-EDO loaded part: made again when needed
        try:  # the grey goes at once (else a MIDI out change left it)
            self.draw_grey()
        except Exception:  # closing: the window may be gone
            pass

    # ------------------------------------------------------------ playing

    def start(self, rendered, ccs, ports, ppq, bpm, tempo, start_beat):
        """Play from start_beat. Returns an error text, or None."""
        from files.render_ahead import engine_used
        self.stop()  # Engine read anew: engine_for keeps it while playing.
        self.idle_anchor = None  # made while stopped is kept and played from
        self.picked = engine_used(self.app.ahead_engine.get())
        engine, why = self.engine_for()
        err = self._ensure_maker(engine)
        if err:
            return err
        self.maker.error = None  # each Play tries again (a failed piece's cause may be gone)
        self.maker.try_now(last=False)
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
        self.gate = threading.Event()  # Player.ready: set with the first batch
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
        """Notes or tempo changed while playing: only the changed stretch (+ ring) is made again; playing goes on."""
        if self.maker is None:
            return
        engine, why = self.engine_for()
        if engine != self.maker.engine:  # CC7 / CC11 line drawn or gone: other engine, all made again
            err = self._ensure_maker(engine)
            if err:  # tick hands this back; the play stops and says it
                self._switch_err = err
                return
            self._say_why(why)
        old = self.maker.song
        song = self.song(rendered, ccs, ports, ppq, bpm, tempo, engine)
        if old is not None and self.audio is not None and not same_tempo(old, song):
            # another tempo: the play place and the sound handed over move to the same beat on the new clock (else the
            # line jumps)
            def moved(f):
                return song.frame(int(round(old.map.tick(max(0, f) / RATE))))
            with self.audio.lock:
                self.play_at = moved(self.play_at)
                self.audio.remap(moved)
        if self.maker.update_song(song):
            if self.maker.short:  # stopped for low memory: a change is tried at once, the line waits for it
                self.maker.try_now()
                if self.maker.take(self.play_at, 1) is None:
                    self.started = False
            self.draw_grey()

    def playing(self):
        return self.audio is not None

    def pull(self, n):
        """Sound thread: next frames; None = wait; silence = skipped (Slow down off)."""
        m = self.maker
        if m is None or m.song is None:  # engine switch while playing: the new maker has no song yet
            return None  # an empty answer would mean the end and stop the play (audit 2026-12-06)
        if not self.started:  # first batch not made yet: the line waits (silence before the first note too)
            return None
        got = m.take(self.play_at, n)
        if got is None:
            if self.slow:  # slow copied each tick: Tk can't be asked from this thread
                return None
            k = min(n, BLOCK - self.play_at % BLOCK)  # skip to the block's end, where the next may be made
            self.play_at += k
            self.skipped += k
            return np.zeros((k, 2), np.float32)
        self.play_at += len(got)
        return got

    def first_batch(self):
        """True once START_S (or what Render ahead / free memory / the rest of the song allows) is made from the play
        line."""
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
        """Window thread, every play tick: looks after pieces, lowers / raises the voice limit. Returns an error text
        when making failed (kestrel's SynthError when the soundfonts don't fit in memory), else None."""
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
        if m.short and m.song is not None and not m.error:  # what's made plays on; said once the line gets past it
            if m.take(self.play_at, 1) is not None:
                self.started = True
                self.gate.set()
            elif not m._busy(self.play_at // BLOCK):
                if not m.try_once():
                    from files.lang import tr
                    return m.no_room or tr("ra.no_memory")
                self.started = False  # the line waits for it, as at Play
        return m.error

    # ------------------------------------------------------------ making while stopped (M2)

    def mark_dirty(self):
        """Notes / tempo / mutes changed while stopped: the song is built again once they rest."""
        self._dirty = True
        self._edits += 1
        self._failed_at = None
        self.forget_closed()

    def forget_closed(self):
        """Stopped and the MIDI the sound was made of is closed: its bytes and the made sound let go now, even with
        making while stopped off (2026-11-03: else kept until the next Play)."""
        m = self.maker
        lm = getattr(m.song, "lm", None) if m is not None else None
        if self.audio is None and lm is not None and lm is not self.app.loaded:
            m.set_song(None)
        if self.audio is None and self._edo_part is not None and self.app.loaded is None:
            self._edo_part = None  # 31-EDO loaded part and its sound: that MIDI is gone
            if m is not None:
                m.set_song(None)

    def idle_wanted(self):
        """True while making ahead while stopped is on: Rendered ahead picked, the tick on, not playing, and the Hz bass
        preview not playing."""
        from files.playback import AHEAD
        app = self.app
        hz = getattr(app, "hz_window", None)
        preview = getattr(hz, "preview", None) if hz else None
        if preview is not None and preview.playing():
            return False
        return self.audio is None and app.midi_device.get() == AHEAD and bool(app.ahead_opts.get("while_stopped"))

    def idle(self):
        """Window thread, every IDLE_MS while stopped: once the play line and notes rested REST_S, the song is built
        again if changed, then made ahead. Returns False to stop looking."""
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
        if now - self._rest_since < REST_S:
            return True
        if self._failed_at == seen:
            if self.maker is not None and self.maker.error and self.maker.step(self.idle_anchor or 0, app.ahead_seconds):
                self.draw_grey()  # a piece made beside the failed one (an error starts no new ones)
            return True
        at = app.playhead * (self.maker.song.ppq if self.maker is not None and self.maker.song is not None else 1)
        if self._dirty or self.maker is None or self.maker.song is None or self.far_off(at):
            parts = app.ahead_parts()  # parts tuple, or None while a number is being typed
            if parts is None:
                return True
            rendered, ccs, ports, ppq, bpm, tempo = parts
            engine, why = self.engine_for()
            err = self._ensure_maker(engine)
            if err:
                self._failed_at = seen
                app.status.config(text=err)
                return True
            self.maker.error = None
            self.maker.update_song(self.song(rendered, ccs, ports, ppq, bpm, tempo, engine, at=app.playhead * ppq))
            if why != self._why_said:  # said once, when it's news (else it replaced every edit's text)
                self._say_why(why)
            self._why_said = why
            self._dirty = False
        m = self.maker
        if m.error:  # a new rest place or edit since it failed: tried again
            m.error = None
        if self.load is not None:
            if self.load.is_alive():
                return True
            err, self.load = self.load.error, None
            if err:
                self._failed_at = self._seen
                app.status.config(text=err)
                return True
        if self._keep_short:
            self._keep_short, self._tried = False, seen
        if self._tried != seen:  # a new place or edit: tried at once, as after an error
            self._tried = seen
            m.try_now()
        song = m.song
        self.idle_anchor = max(0, song.frame(int(round(app.playhead * song.ppq))))
        m.step(self.idle_anchor, app.ahead_seconds, moving=False)
        if m.error:
            self._failed_at = self._seen
            app.status.config(text=m.error)
        self.draw_grey()
        return True

    def _look_at_card(self):
        """Every errors.POLL_MS: Merlin's kept card memory given back once nothing plays or is made for LET_GO_S, whoever
        used it (this, an older engine, the Hz preview): 0.2-0.7 GB; the next piece takes ~0.2 s longer (user 2026-12-31)."""
        kestrel = sys.modules.get("files.kestrel")  # (never loaded = nothing kept)
        if kestrel is None or self.audio is not None:
            return
        from files.render_ahead import LET_GO_S
        if not kestrel.merlin_rested(LET_GO_S):
            return
        preview = getattr(getattr(self.app, "hz_window", None), "preview", None)
        if preview is not None and preview.playing() or \
                self.maker is not None and any(t.is_alive() for t in self.maker.threads):
            return
        kestrel.merlin_let_go()

    def ended(self):
        """True once the sound's end was played."""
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
        if m.short:  # the made stretch shrinks for memory, not a slow card
            self._no_lower_till = now + LOWER_REST_S
        if now < self._no_lower_till:
            return
        if not self.started and (not m.took or now - self.since < START_LOWER_S):
            return  # first batch: never lowered while soundfonts load
        if made < max(LOW_LEAST, LOW_SHARE * ahead):
            if now - self._rose > RISE_EVERY / 2:
                self._set_factor(self.factor * LOWER_STEP)
                self._rose = now
        elif made > RISE_SHARE * ahead and self.factor < 1.0 and now - self._rose > RISE_EVERY:
            self._set_factor(min(1.0, self.factor / LOWER_STEP))
            self._rose = now
        elif made > RISE_SHARE * ahead and self.factor == 1.0 and m.low and now - self._rose > RISE_EVERY:
            # remakes lowered blocks far ahead of the play line; near ones stay lowered, so it won't lower again by
            # itself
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
        """Redraws the faint grey on the piano roll and track list."""
        self.app.roll.draw_ahead_grey()
        tracks = getattr(self.app, "track_list", None)
        if tracks is not None:
            tracks.draw_playhead()

    def grey_beats(self, b0, b1):
        """[(from, to)] beats between b0 and b1 not made yet; stopped, only up to Render ahead seconds past the play
        line."""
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
        """user 2026-11-03: "Audio buffer: n / m" at the status line's right end: seconds made in a row ahead; "(to the
        end)" once the song's rest is made; "" when not playing or making ahead."""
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
        if self.audio is not None and not self.started:  # user: a loading sign at the first Play, while the play line
            # waits for the soundfont
            if m.card_loading():  # only while soundfonts go to the card
                return tr("ra.starting_card")
            need = min(START_S, ahead, m.room(), rest)
            # one decimal at most: long floats looked bad
            return tr("ra.starting", n=f"{min(made, need):.1f}", m=f"{need:.1f}".rstrip("0").rstrip("."))
        key = "ra.buffer_low" if m.short else "ra.buffer_end" if rest < ahead and made >= rest - 1e-6 else "ra.buffer"
        return tr(key, n=f"{made:.1f}", m=f"{ahead:,}")

    def heard_sec(self, tmap=None):
        """Seconds on tmap of the sound heard now (None: silence); through the tick, since the two clocks count from
        different origins."""
        if self.audio is None:
            return None
        f = self.audio.position()
        return None if f is None else self.sec_on(f, tmap)

    def sec_on(self, f, tmap=None):
        """Song frame f in seconds on tmap, through the tick: the maps count from different origins and round
        differently (a typed BPM drifted a beat by beat 1,000,000 at 140 BPM)."""
        song = self.maker.song if self.maker is not None else None
        if song is None or tmap is None:
            return f / RATE
        return tmap.sec(song.map.tick(f / RATE))

    def stop(self):
        if self.audio is not None:
            self.audio.stop()
            self.audio = None
            self._keep_short = self.maker is not None and self.maker.short is not None
            # a setting changed while playing: what's made is for the old one, made again while stopped
            if self.maker is not None and self.key != self._want_key(self.engine_for()[0]):
                self._dirty = True
        if self.factor != 1.0 and self.maker is not None:
            self._set_factor(1.0)
