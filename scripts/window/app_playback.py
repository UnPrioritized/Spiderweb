"""Mixed into App: playing the notes (Space), right-drag listening and the MIDI out, Built-in BASSMIDI's
soundfont and settings."""

import collections
import heapq
import math
import os
import threading
import time
from tkinter import messagebox

import numpy as np

from files import errors
from files.lang import tr, trn
from files.ahead_play import FOLLOW_S
from files.playback import AHEAD, BUILTIN, EDO_LANE, KDMAPI, KESTREL, MAESTRO, cc_list
from files.synth import LIVE_DRUMS_CODE, LIVE_PORTS, Live, Synth, SynthError
from notes.engine import channels_of
from notes.hz_cc import cc_apart
from notes.hzbass import has_cc
from notes import loaded_map
from notes.tempo_file import heard_tempo
from window.hz_preview import VOICES, font_list
from window.widgets import bad, good, read_number

STUCK_PLAY_S = 5.0  # seconds Kestrel may go silent while playing (its driver stuck) before it is stopped
QUIET_S = 3.0  # seconds after the last key or click before a question may show (quiet_now)
SCRUB_POLL_MS = 50  # right-drag listening held still: listened to again this often until exact
# red Overloaded text: held OVER_HOLD_S after an overload; number updates at most every OVER_EVERY_S, averaged over
# OVER_AVG_S (user 2026-10-29: it flashed)
MAESTRO_LATE = 100.0  # Maestro's render load above this = its sound falls behind
MAESTRO_EVERY_S = 0.25  # window (s) over which note-ons sent to Maestro are counted; over its lowered limit = notes
# left out
OVER_HOLD_S, OVER_EVERY_S, OVER_AVG_S = 4.0, 1.0, 4.0  # shorter tries leave notes out every 2-3 s
EASY_S = 1.5  # a loaded MIDI asking for almost no notes this long = its busy part is over: back to 1x
GROUP_MOST = 16  # most synths side by side for a loaded MIDI (Settings → Sound)
GROUP_DEFAULT = max(1, min(GROUP_MOST, (os.cpu_count() or 4) // 2))  # starting value: half the cores (user 2026-10-24:
# every core would halt the PC)


def font_sig(path):
    """Soundfont file -> key of its size, time changed and path (None: no path, or unreadable)"""
    try:
        st = os.stat(path) if path else None
    except OSError:
        return None
    return f"{st.st_size}:{int(st.st_mtime)}:{os.path.normpath(path)}" if st else None


def fonts_sig(paths):
    """Soundfont list -> font_sig keys joined by "|" (None: none, or one missing). The whole list on purpose: keying the
    top one missed changes under it."""
    sigs = [font_sig(p) for p in paths]
    return "|".join(sigs) if sigs and None not in sigs else None


def kestrel_voices_top(err):
    """Kestrel's refusal text -> the voice cap it names (None: no cap in it)"""
    import re
    m = re.search(r"max-voices at (\d+)", str(err or ""))
    return int(m.group(1)) if m else None


def _same_opts(a, b):
    """Same Kestrel settings? "lower" is ignored: it changes while open; Realtime simulation's boxes while it's off"""
    def heard(o):
        return {k: v for k, v in o.items() if k != "lower" and (o.get("rts") or not k.startswith("rts_"))}
    return heard(a) == heard(b)


def scrub_note(out, ch, p, vel):
    """Right-drag note on / off: None or -1-n = a 31-EDO row (on channel 0 / n), else the channel as written"""
    if ch is None or ch < 0:
        out.note(0 if ch is None else -1 - ch, p, vel, rows=True)
    else:
        out.note(ch, p, vel)


def edo_place(ch):
    """channel -> its place in its 31-EDO group (0-2); channel 10 stays 9 (drums)"""
    return 9 if ch == 9 else int(EDO_LANE[ch & 15])


def swept_keys(notes, tuned, use10):
    """Notes -> {(channel, key): (start, velocity)} of each key's latest note, keys in first-come order; tuned = 31-EDO
    places. Vectorised on purpose: a per-note loop took 24-82 ms a mouse step."""
    if not len(notes):
        return {}
    notes = np.asarray(notes, np.int64)
    s, p, v = notes[:, 0], notes[:, 2], notes[:, 3]
    v = np.where(v <= -2, -2 - v, v)
    ch = channels_of(notes[:, 4], use10)
    if tuned:
        ch = -1 - np.where(ch == 9, 9, np.asarray(EDO_LANE, np.int64)[ch & 15])
    code = (ch + 64) * (1 << 20) + (p + (1 << 19))
    at = np.arange(len(notes))
    o = np.lexsort((at, -s, code))  # latest start first per key, then the earliest of those
    head = np.flatnonzero(np.r_[True, code[o][1:] != code[o][:-1]])
    win = o[head]
    first = np.minimum.reduceat(at[o], head)  # where each key first comes in the input
    win = win[np.argsort(first, kind="stable")]
    return dict(zip(zip(ch[win].tolist(), p[win].tolist()), zip(s[win].tolist(), v[win].tolist())))


def readable(n):
    """n rounded to 3 figures (466,814 -> 467,000) so the status text stays readable"""
    n = int(round(n))
    return n if n < 1000 else int(round(n, 3 - len(str(n))))


TAP_VELOCITY = 100  # velocity of a piano key tapped while picking Glissando keys
READ_AHEAD_MS = 800  # wait after a loaded MIDI's tracks changed before its dense parts are read ahead again (ms)
AHEAD_IDLE_MS = 150  # how often Rendered ahead's making is checked while stopped (ms)
READY_AFTER_MS = 1500  # ms after the start that Built-in BASSMIDI is made ready (ready_builtin); None = never (tests)
END_SHARE = 0.9  # End key: the play line this far across the view (share of its width)
STOP_MODES = ("stay", "back", "back_still")  # Settings → Sound "When playback stops" choices (stopped_back; user
# 2026-11-23)
LIVE_SETTLE_S = 0.4  # seconds a freshly opened synth runs before the first notes (a new BASSMIDI stream lost its first
# 12-46 ms)


class Playback:
    """Mixed into App."""

    def waiting_play(self):
        """True while a Play waits for Built-in's or Maestro's background open."""
        return bool(self._live_job and self._live_job["play"]) or bool(self._maestro_job and self._maestro_job["play"])

    def forget_waiting_play(self):
        """Drops the Play waiting for a background open (the open itself is kept)."""
        if self._live_job:
            self._live_job["play"] = None
        if self._maestro_job:
            self._maestro_job["play"] = None

    def toggle_play(self):
        if self.waiting_play():  # Space while waiting = Stop
            self.forget_waiting_play()
            return
        if self.player.running:
            self.stop_play()
            self.stopped_back()
        else:
            self.start_play()

    def stopped_back(self):
        """After the user's Stop or song end (not the program's own stops): stay, or back to the play line (back scrolls
        there), per Settings → Sound (user 2026-11-23, like Domino's)."""
        mode = self.stop_mode.get()
        if mode not in ("back", "back_still"):
            return
        self.playhead = max(0.0, self.play_from)
        if mode == "back":
            self.see_playhead()
        self.roll.show_playhead()
        self.schedule_autosave()

    def see_playhead(self, right=False):
        """Scrolls the piano roll and track list so the play line shows; right = line near the right edge (End key; user
        2026-11-23: last notes stay in view)"""
        roll = self.roll
        if roll.sx is not None:
            x = roll.t2x(self.playhead)
            if x < roll.kb_w or x > roll.winfo_width() - 6 * roll.scale:
                back = (roll.winfo_width() - roll.kb_w) * END_SHARE / roll.sx if right else 0.0
                roll.view_t = math.floor((self.playhead - back) * roll.sx) / roll.sx
                roll.clamp_view()
                roll.request_redraw()
        tracks = getattr(self, "track_list", None)
        if tracks is not None and tracks.sx is not None and tracks.winfo_ismapped():
            x = tracks.t2x(self.playhead)
            if x < tracks.name_w or x > tracks.winfo_width() - 6 * self.scale:
                back = (tracks.winfo_width() - tracks.name_w) * END_SHARE / tracks.sx if right else 0.0
                tracks.view_t = self.playhead - back
                tracks.clamp()
                tracks.request_redraw()

    def playhead_key(self, end):
        """Home / End: play line to the start / last note's end; playing goes on from there (user 2026-11-23)"""
        if end:
            n = self.rendered
            beat = int(n[:, 1].max()) / self.ppq if len(n) else 0.0
            if self.loaded is not None:
                from notes.loaded_shown import shown_end
                beat = max(beat, shown_end(self) / self.loaded.ppq)
        else:
            beat = 0.0
        playing = self.player.running
        if playing:
            self.stop_play()
        self.set_playhead(beat)
        self.see_playhead(right=end)
        if playing:
            self.start_play(keep=True)

    def start_play(self, keep=False):
        """keep = restarted at once (line moved while playing): Built-in keeps its self-lowered voice limit"""
        self.scrub_end()
        if not keep:
            self.play_from = self.playhead
        self.colour_edit_leave()  # a colour step being edited plays whole, its later steps back
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError as e:
            messagebox.showerror(tr("app.spiderweb_2"), str(e))
            return
        dev = self.midi_device.get()
        if dev in (BUILTIN, KESTREL, AHEAD) and not self.hz_preview["font"] and not self.pick_soundfont():
            return
        self.fresh_builtin()
        made = self._kestrel_made
        if dev == KESTREL and made is not None and made[0] is not None and (
                not _same_opts(made[0].opts, self.kestrel_opts) or list(made[2]) != font_list(self.hz_preview)):
            # a setting or soundfont changed during its start: started again in the small window (the main one froze)
            made[0].close()
            self._kestrel_made = None
        if dev == KESTREL and not (self.out.handle and self.out.name == dev) and self._kestrel_made is None:
            self.kestrel_first(keep)  # plays once Kestrel is started
            return
        if dev == MAESTRO and not (self.out.handle and self.out.name == dev) and self._maestro_made is None:
            self.maestro_first(keep)  # plays once Maestro is open
            return
        fresh = dev == BUILTIN and not (self.out.handle and self.out.name == dev)
        err = self.out.open(dev)
        if err and dev == BUILTIN and self._live_job is not None:  # opening in the background: the play goes on when
        # ready
            self._live_job["play"] = (keep,)
            return
        while err and dev in (BUILTIN, KESTREL) and self.font_failed:  # soundfont moved, gone or broken: offer another
            if not messagebox.askyesno(tr("app.spiderweb_2"), err + "\n\n" + tr("synth.pick_other"), parent=self) \
                    or not self.pick_soundfont(self.font_failed):
                return
            err = self.out.open(dev)
        if err is None and self.out.name == MAESTRO:  # re-read Maestro's delay; off or stopped = said
            err = self.maestro_problem(self.out.handle.refresh())
        if err:
            messagebox.showerror(tr("app.spiderweb_2"), err)
            return
        if fresh and self.out.handle:  # just opened here, not by ready_builtin: waits a moment to settle
            time.sleep(LIVE_SETTLE_S)
        if self.hz_window:  # one thing plays at a time (user)
            self.hz_window.preview.stop_play()
            self.hz_window.draw_preview()
        # overlapping shapes on one key share a channel, so they keep their colours
        self.player.shared = self.rows_apart()
        # Rendered ahead makes the loaded MIDI ahead, not live (files/ahead_loaded.py)
        # 31-EDO's loaded MIDI goes along with your notes instead (play_apart)
        along = self.loaded is not None and self.out.name != AHEAD and not self.edo_loaded()
        self.player.along = along
        rendered, ccs, ports = self.play_parts(ppq, bpm)
        end, tempo = self.end_and_tempo(ppq, bpm, beats, self.playhead)
        self.player.ready = None
        self.player.head = 0.0  # start_loaded sets it for Built-in
        self.player.stop()
        self.drop_route()  # after the Stop's note-offs went to the last group
        if self.player.device_stuck:  # a send never came back: device let go, reopened for this Play
            self.device_not_answering()
            err = self.out.open(dev)
            if err:
                messagebox.showerror(tr("app.spiderweb_2"), err)
                return
        self.player._clock = None  # the loaded MIDI's feeder waits for this play's line
        self.player.map = None  # Player.start sets it for this play's tempo
        self.piano_back()
        if self.out.name == KESTREL and self.out.handle:
            self.out.handle.fresh()
        if along:  # the play line waits until the first notes are read
            self.start_loaded(int(round(self.playhead * ppq)))
        elif self.edo_loaded() and self.out.name == BUILTIN:  # 31-EDO: its instruments load before playing
            self.edo_preload()
        self.kestrel_parts()
        self.slow_down.reset()  # each Play starts at the song's own speed
        self._pace_seen = self._pace_seen_b = None  # Kestrel's silence / BASSMIDI's thinned notes, last seen
        self._k_drops = None  # Kestrel's notes left out by its own lowering: count, last growth
        self._thin_hist = collections.deque()  # (time, notes left out, sent) per check, for notes_left_text
        # forget the last play's left-out count and hold (else a red Overloaded showed ~5 s)
        self._thin_seen, self._easy_since, self._ov_last = (0, 0.0), None, float("-inf")
        if self.out.name == AHEAD:  # Rendered ahead: files/ahead_play.py runs the line
            err = self.ahead_play.start(rendered, ccs, ports, ppq, bpm, tempo, self.playhead)
            if err:
                messagebox.showerror(tr("app.spiderweb_2"), err, parent=self)
                return
            self.player.ready = self.ahead_play.gate  # the line waits until the first batch is made
        self.player.start(rendered, ppq, bpm, self.playhead, end, self.picture_use10, ccs, ports, tempo)
        if self.out.name == BUILTIN:
            self.overload.start(self.out.route or self.out.handle, self.play_voices, self.play_guard.get(), keep)
        elif self.out.edo and not self.out.tuned:
            self.status.config(text=tr("app.edo31_audio_builtin_only"))
        if self.edo_loaded():  # 31-EDO: too many controllers to keep; what the tuned play leaves out is said on the
        # status line (user)
            left = self.edo_left_text() if self.edo_loaded_events() is None else ""
            if left:
                self.status.config(text=left)
        elif self.edo_loaded_wanted():  # too many notes to hold: played as written, said on the status line (Rendered
        # ahead too)
            self.status.config(text=tr("app.edo31_loaded_too_many", n=f"{self.edo_most():,}"))
        self.play_btn.config(text=tr("app.stop_space"))
        self.roll.show_playhead(start=True)
        if self.loaded is not None:  # redraw now: the loaded notes' pictures read ahead (roll_loaded._keep_ahead)
            self.roll.request_redraw()
        self._play_job = self.after(15, self._play_tick)
        if self.out.name == AHEAD:  # first time only: explains the faint grey and the wait at Play
            self.after_idle(lambda: self.tips.show("ahead", wait=True))

    def edo_left_text(self):
        """31-EDO's status "left out" text: counts of pitch bends, instrument and controller changes (only kinds
        present); "" if none"""
        from notes.loaded import edo_left_out
        parts = [trn(k, n, n=n) for k, n in zip(("n.pitch_bends", "n.instrument_changes", "n.controller_changes"),
                                                edo_left_out(self.loaded)) if n]
        return tr("app.edo31_loaded_left", list=tr("app.edo31_left_sep").join(parts)) if parts else ""

    def kestrel_stuck(self, live, now):
        """True when Kestrel made no sound for STUCK_PLAY_S while the speakers took it (its render hung; user
        2026-10-29)"""
        st = live.k.stats()
        seen = getattr(self, "_k_made", None)
        if seen is None or seen[0] is not live or st["rendered"] != seen[1] or st["handed"] == seen[2]:
            self._k_made = (live, st["rendered"], st["handed"], now)  # making sound, or nothing taken: reset
            return False
        if st["handed"] < seen[2]:
            self._k_made = None
            return False
        return now - seen[3] > STUCK_PLAY_S

    def maestro_problem(self, why):
        """Maestro's problem() -> the message to show (None: fine)"""
        if why is None:
            return None
        if self.player.thread is None:
            self.out.close()
        return tr("playback.maestro_disabled" if why == "disabled" else "playback.maestro_stopped")

    def kestrel_parts(self):
        """Each Play: channel 10 a normal instrument on every port, as Built-in plays Spiderweb's own shapes, except the
        loaded MIDI's ports (drums there); Maestro the same (user picked 2026-11-01)"""
        if self.out.name not in (KESTREL, MAESTRO) or not self.out.handle:
            return
        lp = self.loaded_play
        files_ports = set((lp.tport % 16).tolist()) if lp is not None and lp.tport is not None else set()
        if self.out.name == MAESTRO:
            self.out.handle.drum_parts(files_ports)
            return
        from files.kestrel import PART_TYPE
        # 31-EDO: its drum notes go to the first port (MidiOut.drum_code), drums there
        kit = {0} if self.out.tuned and self.out.drum_code is not None else set()
        for port in range(16):
            self.out.handle.send(PART_TYPE | 9 << 8 | (1 if port in files_ports | kit else 0) << 16 | port << 24)
        # 31-EDO: channels tuned on the highest ports the loaded MIDI leaves free; else the last ones put back
        from files.playback import edo_ports
        self.out.tune_edo(edo_ports(files_ports | kit) if self.out.tuned else False)
        if files_ports and not self.out.tuned:  # not for 31-EDO: its ports are free already
            self.out.handle.own_apart(files_ports)

    def play_end(self, ppq, beats, start):
        """Play's end beat: one beat after the last note (or the play line), rounded up to a beat line (user 2026-11-03:
        a quarter bar was half a beat in 2/4)"""
        out = self.outgoing()  # plus wrapped kept notes
        last = (int(out[:, 1].max()) if len(out) else 0) / ppq
        if self.loaded is not None:
            # the loaded file's last tick as shown (visual time signature moves it)
            last = max(last, int(loaded_map.map_ticks(loaded_map.links(self.loaded_map), int(self.loaded.end))) / ppq)
        return float(math.ceil(max(last, start) + 1.0 - 1e-9))

    def end_and_tempo(self, ppq, bpm, beats, start, device=None):
        """Returns (end in beats, heard tempo); Rendered ahead adds the ring's TAIL so the release isn't cut (user
        2026-11-03: a quarter bar cut it short)"""
        end = self.play_end(ppq, beats, start)
        tempo = heard_tempo(self.tempo, bpm, ppq, int(end * ppq) + 1, self.file_heard())
        if (device or self.out.name) == AHEAD:
            from files.ahead_pieces import TAIL
            fastest = max([bpm] + [60e6 / us for _, us in (tempo or ()) if us > 0])
            end += (TAIL + 2.0) * fastest / 60.0
            tempo = heard_tempo(self.tempo, bpm, ppq, int(end * ppq) + 1, self.file_heard())
        return end, tempo

    def file_heard(self):
        """The loaded MIDI's own tempo for heard_tempo, else None"""
        from notes.loaded import file_tempos
        if self.loaded is None:
            return None
        return loaded_map.heard(self.loaded_map, file_tempos(self.loaded))  # the moved bars, as shown

    def start_loaded(self, t0):
        """Starts the loaded MIDI from tick t0 (files/play_loaded.py); the line waits for its first notes"""
        from files.play_loaded import instruments, preload
        self.stop_loaded()
        synth = self.synth if self.out.name == BUILTIN else None
        if synth is None or not synth.presets_missing(*instruments(self.loaded)):
            self._start_loaded_now(t0)
            return
        # instruments load in the background first (a whole piano froze the window); the line waits, "Loading…" shown
        gate, me, lm = threading.Event(), object(), self.loaded
        self.player.ready = gate
        self._instruments_job = me
        self.busy(tr("app.loading_instruments"))
        job = threading.Thread(target=preload, args=(synth, lm), daemon=True)
        job.start()

        def done():
            if job.is_alive():
                self.after(30, done)
                return
            if self._instruments_job is not me:
                return  # stopped or played again meanwhile: leave it
            self._instruments_job = None
            self.busy(None)
            if self.player.running and self.loaded is lm:
                self._start_loaded_now(t0, gate)
        self.after(30, done)

    def edo_preload(self):
        """31-EDO on Built-in: the file's instruments load in the background before the line starts, never while playing
        (its program changes go to the main synth)."""
        from files.play_loaded import instruments, preload
        synth, lm = self.synth, self.loaded
        if synth is None or lm is None or not synth.presets_missing(*instruments(lm)):
            return
        gate, me = threading.Event(), object()
        self.player.ready = gate
        self._instruments_job = me
        self.busy(tr("app.loading_instruments"))
        job = threading.Thread(target=preload, args=(synth, lm), daemon=True)
        job.start()

        def done():
            if job.is_alive():
                self.after(30, done)
                return
            if self._instruments_job is me:
                self._instruments_job = None
                self.busy(None)
            gate.set()
        self.after(30, done)

    def _start_loaded_now(self, t0, gate=None):
        """start_loaded once the instruments are loaded; gate: the line waits on it"""
        from files.play_loaded import LoadedPlayer
        from files.playback import KDMAPI
        from files.synth import LiveGroup
        sinks, kind = None, {KDMAPI: "kdmapi", KESTREL: "kestrel", MAESTRO: "maestro"}.get(self.out.name, "device")
        if self.out.name == BUILTIN and self.synth is not None:
            try:
                self.loaded_group = LiveGroup(self.synth, self.loaded_synths, self.play_voices,
                                              limiter=self.builtin_limiter(), own=True)
                sinks, kind = self.loaded_group.lives, "group"
                from files.synth import GROUP_BUFFER
                self.player.head = GROUP_BUFFER  # the feeder sends this far ahead, the first notes too
                self.route_to(self.loaded_group)
            except SynthError as e:  # shapes still play; the error goes on the status line
                self.status.config(text=str(e))
                if gate is not None:
                    gate.set()
                return
        if kind == "kestrel" and not self.loaded_map:  # densest parts read ahead once, in the background
        # (files/play_dense.py)
            from files.play_dense import ensure
            ensure(self.loaded)
            if getattr(self, "_ahead_job", None) is None:  # asked after playing, never at Play
                self._ahead_job = self.after(1000, self.watch_ahead)
        tl = self.track_list
        lp = self.loaded_play = LoadedPlayer(self.loaded, self.player, self.out, sinks, kind,
                                             muted=tl.loaded_mutes, chain=loaded_map.links(self.loaded_map))
        if gate is None:
            self.player.ready = lp.ready
        else:  # the line already waits on gate: opened once these notes are read, or stopped
            def pass_on():
                while not lp.ready.wait(0.01) and self.loaded_play is lp:
                    pass
                gate.set()
            threading.Thread(target=pass_on, daemon=True).start()
        lp.start(t0)

    def stop_loaded(self):
        if getattr(self, "_instruments_job", None) is not None:  # instruments still loading: that play is off
            self._instruments_job = None
            self.busy(None)
        if self.loaded_play is not None:
            lp, self.loaded_play = self.loaded_play, None
            lp.stop()  # all notes off: notes release, like the shapes' note-offs
            if lp.stuck:
                self.device_not_answering()
        if self.loaded_group is not None:
            g, self.loaded_group = self.loaded_group, None
            if g is self.route_group and self.player.running:
                return  # the shapes keep playing in this group; let go at their Stop
            # rings on, closed once quiet (closing at once cut the releases in 60 ms; user 2026-11-29)
            if g is self.route_group:
                self.drop_route()
            else:
                self.ring_out(g)

    def route_to(self, group):
        """Own shapes go to the loaded MIDI's group synth, sent early like its notes (one limiter for both)"""
        from files.synth import GROUP_BUFFER
        self.drop_route()
        if getattr(group, "own", None) is None:  # no own synth: shapes stay on the main one
            return
        self.route_group = group
        self.out.route = group.own
        self.player.early = GROUP_BUFFER
        if self.overload.running:  # "Lower it by itself" watches the synth the shapes play on
            self.overload.start(group.own, self.play_voices, self.play_guard.get(), True)

    def drop_route(self):
        """Shapes back on the main synth; the group rings out unless the loaded MIDI still plays in it"""
        g, self.route_group = self.route_group, None
        self.out.route = None
        self.player.early = 0.0
        if g is not None and g is not self.loaded_group:
            self.ring_out(g)

    def device_not_answering(self):
        """Stop found a send that never came back: device let go on a thread, reopened at the next Play; says so"""
        self.player.device_stuck = False
        if self.out.handle is not None:
            self.out.close_apart()
        self.status.config(text=tr("app.midi_device_stopped_answering"))

    RING_POLL_MS = 100
    RING_MOST_S = 30.0  # a longer release is cut

    def ring_out(self, group):
        """Let a stopped group's synths ring out; closed once silent or after RING_MOST_S"""
        self._ringing.append((group, time.monotonic() + self.RING_MOST_S))
        if len(self._ringing) == 1:
            self.after(self.RING_POLL_MS, self._ring_check)

    def _ring_check(self):
        now, left = time.monotonic(), []
        for group, until in self._ringing:
            try:
                quiet = now >= until or group.voices_playing() == 0
            except Exception:
                quiet = True
            if quiet:
                group.close()
            else:
                left.append((group, until))
        self._ringing = left
        if left:
            self.after(self.RING_POLL_MS, self._ring_check)

    def close_ringing(self):
        """Closes the synths of stopped loaded MIDIs when Spiderweb closes."""
        for group, _ in self._ringing:
            group.close()
        self._ringing = []

    def play_changed(self):
        """Notes or project numbers changed while playing: play on from here (a new PPQ restarts from here). Stopped:
        Rendered ahead is made again."""
        if not self.player.running:
            self.ahead_play.mark_dirty()
            self.kick_ahead()
            return
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError:
            return  # a number half typed: play on as it was.
        if ppq != self.player.ppq or ppq != self.ppq:
            self.stop_play()
            if ppq == self.ppq:
                self.start_play(keep=True)
            return
        # the end is never before the playhead, so deleting the last note doesn't stop it at once.
        rendered, ccs, ports = self.play_parts(ppq, bpm)
        end, tempo = self.end_and_tempo(ppq, bpm, beats, self.player.position())
        self.player.update(rendered, bpm, end, self.picture_use10, ccs, ports, tempo)
        if self.out.name == AHEAD:
            self.ahead_play.changed(rendered, ccs, ports, ppq, bpm, tempo)

    def play_tempo(self):
        """Tempo line changed while playing: the player goes on at the new speed, notes kept."""
        self._tempo_play_job = None
        if not self.player.running:
            return
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError:
            return
        if ppq != self.player.ppq:
            return self.play_changed()
        end = int(self.player.stop_beat * ppq) + 1
        if self.out.name == AHEAD:  # Rendered ahead's sound is made again at the new tempo.
            return self.play_changed()
        self.player.set_tempo(bpm, heard_tempo(self.tempo, bpm, ppq, end, self.file_heard()))

    def play_parts(self, ppq, bpm, device=None):
        """(rendered, CC lines, ports) for the player; 31-EDO's controllers list is made once and reused while
        unchanged."""
        rendered, msgs, ports, edo_ev = self.play_apart(ppq, bpm, device, edo_apart=True)
        own = cc_list(msgs, self.picture_use10, ports) if msgs else []
        if not edo_ev:
            return rendered, own, ports
        key = (edo_ev, self.picture_use10, ports)
        got = getattr(self, "_edo_cc_list", None)
        if got is None or got[0][0] is not edo_ev or got[0][1:] != key[1:]:
            self._edo_cc_list = got = (key, cc_list(edo_ev, self.picture_use10, ports))
        if not own:
            return rendered, got[1], ports
        return rendered, list(heapq.merge(own, got[1], key=lambda e: e[0])), ports

    def ahead_parts(self):
        """(rendered, ccs, ports, ppq, bpm, tempo) for Rendered ahead from the play line while stopped; None while a
        project number is being typed."""
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError:
            return None
        rendered, ccs, ports = self.play_parts(ppq, bpm, AHEAD)
        _, tempo = self.end_and_tempo(ppq, bpm, beats, self.playhead, AHEAD)
        return rendered, ccs, ports, ppq, bpm, tempo

    def kick_ahead(self):
        """Starts Rendered ahead's idle loop when it's wanted and not running yet."""
        if getattr(self, "_ahead_idle_job", None) is None and self.ahead_play.idle_wanted():
            self._ahead_idle_job = self.after(AHEAD_IDLE_MS, self._ahead_idle)

    def _ahead_idle(self):
        self._ahead_idle_job = None
        if self.edit_shown:  # a colour step is being edited: wait until its later steps are back (else the whole result
        # is made again at each change).
            self._ahead_idle_job = self.after(AHEAD_IDLE_MS, self._ahead_idle)
            return
        try:
            go = self.ahead_play.idle()
        except Exception as e:  # logged and said once: never a dead loop with no word.
            errors.write_log(type(e), e, e.__traceback__, "Rendered ahead while stopped")
            return
        if not self.player.running:
            self.show_overload()  # Also shows "Audio buffer" while making stopped.
        if go:
            self._ahead_idle_job = self.after(AHEAD_IDLE_MS, self._ahead_idle)

    def play_apart(self, ppq, bpm, device=None, edo_apart=False):
        """(notes, CC lines {slot: messages}, ports) for the player. ports: Built-in BASSMIDI's slots as the MIDI export
        does. device: MIDI out to plan for (None: open one). edo_apart: 31-EDO's loaded messages come back as a 4th
        item."""
        per_shape = {i: self.cc_messages(ppq, bpm, {i}) for i, sh in enumerate(self.shapes)
                     if has_cc(sh.get("hz") or {})}
        per_shape = {i: got for i, got in per_shape.items() if got}
        # pasted notes' CCs too, on the channels they keep.
        pasted = self.cc_messages(ppq, bpm, {i for i, sh in enumerate(self.shapes) if "cc" in sh}) \
            if any("cc" in sh for sh in self.shapes) else {}
        # muted tracks not played; wrapped kept notes (App.outgoing) come in too.
        heard = self.track_list.unmuted(self.outgoing())
        edo = self.edo_loaded_rows(device)  # 31-EDO's Loaded MIDI notes as rows, beside your own.
        edo_ev = self.edo_loaded_events(device) if edo is not None else None  # plus its instruments and controllers.
        if edo_ev and not edo_apart:  # a copy: the lists are not changed.
            pasted = {s: list(ms) for s, ms in pasted.items()}
            for s, ms in edo_ev.items():
                pasted[s] = pasted.get(s, []) + ms

        def with_edo(notes):
            if edo is None or not len(edo):
                return notes
            return np.concatenate([np.asarray(notes, np.int64).reshape(-1, edo.shape[1]), edo])

        def done(notes, msgs, ports):
            return (notes, msgs, ports, edo_ev or None) if edo_apart else (notes, msgs, ports)
        ports = LIVE_PORTS if (device or self.out.name) in (BUILTIN, KESTREL, MAESTRO, AHEAD) else 0
        if not per_shape and not any(pasted.values()):
            return done(with_edo(heard), {}, ports if edo_apart and edo_ev else 0)
        if per_shape and self.edo_heard(device or self.out.name):
            # 31-EDO played tuned: its CC lines go to every channel of its group (the channel sets the octave;
            # playback.edo_fan).
            rendered, msgs = heard, {}
            for messages in per_shape.values():
                for s, events in messages.items():
                    msgs.setdefault(s, []).extend(events)
            for events in msgs.values():
                events.sort(key=lambda e: e[0])
        else:
            rendered, msgs = cc_apart(heard, per_shape, self.picture_use10, ports) if per_shape else (heard, {})
        for s, ms in pasted.items():
            if ms:
                msgs.setdefault(s, []).extend(ms)
                msgs[s].sort(key=lambda e: e[0])
        return done(with_edo(rendered), msgs, ports)

    def _play_tick(self):
        self._play_job = None
        self.playhead = self.player.position()
        if not self.player.running:
            self.stop_play()
            self.stopped_back()  # the song's end.
            return
        lp = self.loaded_play
        if lp is not None and lp.error is not None:  # its reading failed: stop, never play on silent (user).
            self.stop_play()
            messagebox.showerror(tr("app.spiderweb_2"), tr("app.loaded_play_failed"), parent=self)
            return
        if self.out.failed:  # the device refused a send (unplugged): never play on silent.
            self.stop_play()
            self.device_not_answering()
            return
        live = self.out.handle if self.out.name == KESTREL else None
        now = time.perf_counter()
        if live is not None and now - getattr(self, "_k_checked", 0.0) > 0.25:  # its engine is dead.
            self._k_checked = now
            why = live.k.error()
            if why is None and self.kestrel_stuck(live, now):  # its graphics driver hung: no error comes.
                why = "stuck"
            if why is not None:  # silence with "Overloaded" flickering, even on every later Play: stopped and said.
                self.stop_play()
                self.out.close_apart()  # never waits: a stuck driver would hold the window.
                self.kestrel_failed(SynthError("playback.kestrel_failed", err=why), during=True)
                return
            from files.kestrel import DEVICE_GONE_S, STALL_S
            stalled = live.stalled_for()
            if stalled > DEVICE_GONE_S:  # the sound device waited this long: stopped and said.
                self.stop_play()  # Kestrel stays open; the next Play waits for the device again.
                messagebox.showerror(tr("app.spiderweb_2"), tr("playback.device_takes_nothing"), parent=self)
                return
            if stalled > STALL_S and not getattr(self, "_device_wait_said", False):
                self.status.config(text=tr("playback.waiting_for_device"))
            self._device_wait_said = stalled > STALL_S
        if self.out.name == MAESTRO and self.out.handle is not None:  # Maestro turned off or its engine stopped:
            # stopped and said.
            err = self.maestro_problem(self.out.handle.problem())
            if err:
                self.stop_play()
                self.out.close()  # the next Play opens it again.
                messagebox.showerror(tr("app.spiderweb_2"), err, parent=self)
                return
        if self.out.name == AHEAD and self.ahead_play.playing():
            err = self.ahead_play.tick()
            if err:  # a piece could not be made: stopped and said.
                self.stop_play()
                if getattr(err, "low_memory", False):
                    self.ask_room(self, tr("app.spiderweb_2"), err, self.play_builtin, self.start_play)
                    return
                messagebox.showerror(tr("app.spiderweb_2"), err, parent=self)
                return
            if self.ahead_play.ended():  # the ring died away: stops there (user 2026-11-03).
                self.stop_play()
                self.stopped_back()
                return
            pmap = self.player.map
            if pmap is not None:
                sec = self.ahead_play.heard_sec(pmap)
                # silence while waiting: the line holds where the sound waits (the next frame handed out). Held at
                # "where it is now" it crept a tick at a time (user 2026-11-03).
                now_sec = self.ahead_play.sec_on(self.ahead_play.play_at, pmap) if sec is None else sec
                if sec is None or abs(pmap.sec(self.playhead * self.player.ppq) - sec) > FOLLOW_S:
                    self.player.follow(now_sec)
        self.pace_play(now)
        self.roll.show_playhead()
        self.show_overload()
        self._play_job = self.after(15, self._play_tick)

    def slowing(self):
        """The Slow down tick of the MIDI out in use; other outs have none."""
        return self.slow_kestrel.get() if self.out.name == KESTREL else \
            self.slow_builtin.get() if self.out.name == BUILTIN else False

    def on_slow_down(self):
        """Slow down ticked: off goes back to the song's speed at once."""
        if not self.slowing() and self.player.speed != 1.0:
            self.player.set_speed(1.0)
        self.slow_down.reset()
        self.show_overload()

    def pace_play(self, now):
        """Sets the speed from the synth's load while Slow down is on (files/slow_down.py). "Lower it by itself" waits
        until the slowest speed (user: slow down first) or where slowing stopped helping (user 2026-10-29), and gives
        notes / voices back before the speed climbs."""
        from files.slow_down import FIT
        on = self.slowing()
        if not on and self.player.speed != 1.0:
            self.player.set_speed(1.0)
        self._pace_fit = FIT  # fit: Kestrel's block time; BASSMIDI: play_load.
        self._pace_lower = True  # False: what's overloaded is something Lower it by itself can't help.
        load, behind, easy, lowered, effort = self.play_load()
        if on:
            can_lower = (self.kestrel_opts["lower"] if self.out.name == KESTREL else self.play_guard.get()) and \
                self._pace_lower
            v = self.slow_down.step(load, now, behind, easy=easy, hold=lowered, effort=effort, can_lower=can_lower,
                                    fit=self._pace_fit)
            if v is not None:
                self.player.set_speed(v)
        free = not on or self.slow_down.floored or lowered  # at 10 %, or where slowing stopped helping.
        if self.overload.running:
            guard = self.play_guard.get() and free
            if self.overload.guard != guard:
                self.overload.set_guard(guard)
        if self.out.name == KESTREL and self.out.handle and self.player.running:
            self.out.handle.k.set_lower(self.kestrel_opts["lower"] and free)  # the render thread reads this flag.

    def play_load(self):
        """(load, behind, easy, lowered, effort): load = sound time / its length (None: unknown); behind = broke up
        lately; easy = room to spare; lowered = Lower it by itself holds back; effort = how hard it works (None:
        unknown)."""
        if self.out.name == KESTREL and self.out.handle:
            from files.kestrel import RATE as K_RATE
            from files.slow_down import queue_load
            k = self.out.handle.k
            st = k.stats()
            seen, self._pace_seen = getattr(self, "_pace_seen", None), st["silence"]
            behind = seen is not None and st["silence"] > seen
            # easy is never set: quick blocks at 10 % say nothing about 30 %.
            easy = False
            # its own lowering never returns to "no limit" while on; holding back = notes left out in the last second.
            drops = st.get("budget_dropped", 0)
            was = getattr(self, "_k_drops", None) or (drops, float("-inf"))
            now = time.perf_counter()
            self._k_drops = (drops, now if drops > was[0] else was[1])
            lowered = now - self._k_drops[1] < 1.0
            # judged by the blocks made ahead still waiting: a slow block with all of them ready is heard fine.
            effort = st["last_block_us"] / (k.block / K_RATE * 1e6) if st.get("last_block_us") else None
            return queue_load((st["rendered"] - st["handed"]) / k.block, k.ahead), behind, easy, lowered, effort
        if self.out.name == BUILTIN:  # read by the Overload watcher and the loaded MIDI's feeder; never BASS here.
            lp, o = self.loaded_play, self.overload
            loads = [x for x in (o.load, lp.load if lp is not None else None) if x is not None]
            thinned = lp.thinned if lp is not None else 0
            seen, self._pace_seen_b = getattr(self, "_pace_seen_b", None), thinned
            # sound missing in the last second, as Overloaded judges it; or notes left out since the last look.
            behind = bool(getattr(o, "over", False)) or (seen is not None and thinned > seen)
            lowered = bool(getattr(o, "guard", False)) and getattr(o, "now_limit", 0) < getattr(o, "limit", 0)
            if not loads:
                return None, behind, False, lowered, None
            # a busy synth that still makes its sound in time is not heard (user 2026-10-29: "fine means no
            # stuttering"). Counts from 95 % only; under 90 % with nothing lost it may speed up again.
            c = max(loads)
            # its work: how fast to climb back (user 2026-10-29: slow, Kestrel's fast) and whether slowing helps. Busy
            # side: own shapes' synth (CPU; Lower it by itself can lower its voices), or a loaded MIDI's note budget
            # (chords come in one go; Lower it by itself never touches those notes, slowing goes on to 10 %).
            from files.slow_down import FIT_CPU
            asked = lp.asked if lp is not None and lp.sinks else None
            main = o.load if o.load is not None else 0.0
            own = asked is None or main >= asked
            effort = main if own else max(asked, lp.load or 0.0)
            self._pace_fit = FIT_CPU if own else None
            self._pace_lower = own
            # the busy part is over: straight back only after EASY_S of a quiet loaded MIDI, none left out, own synth
            # calm too.
            now = time.perf_counter()
            # own shapes' CPU as at 1x: calm at 73 % speed can still overload at 1x.
            quiet = asked is not None and asked < 0.05 and not behind and main / max(self.player.speed, 0.1) < FIT_CPU
            self._easy_since = (getattr(self, "_easy_since", None) or now) if quiet else None
            easy = quiet and now - self._easy_since >= EASY_S
            return (c if c >= 0.95 else 0.75 if c >= 0.9 else 0.3), behind, easy, lowered, effort
        return None, False, False, False, None

    def stop_play(self):
        self.forget_waiting_play()
        if self._play_job:
            self.after_cancel(self._play_job)
            self._play_job = None
        if self.player.running or self.player.thread is not None:
            self.playhead = self.player.position()
            self.player.stop()
            if self.player.device_stuck:
                self.device_not_answering()
            self.roll.show_playhead()
            self.stopped_at = time.monotonic()  # autosave waits a few quiet seconds after Stop.
            self.schedule_autosave()
        self.drop_route()  # after Stop's note-offs go to the group, which rings out with them.
        self.ahead_play.stop()  # fades out; the made sound is kept for the next Play.
        self.ahead_play.forget_closed()  # unless its MIDI was closed (New closes it first).
        self.ahead_play.draw_grey()  # its grey goes; making while stopped shows its own.
        self.kick_ahead()
        self.stop_loaded()
        self.piano_back()
        self.overload.stop()
        self.show_overload()
        self.play_btn.config(text=tr("app.play_space"))

    def piano_back(self):
        """For Windows MIDI devices and OmniMIDI: bank 0 + piano on every channel at each Play's start and stop, so a
        loaded MIDI's instruments never stay on for the shapes (user: own shapes always the piano). Not for Built-in
        BASSMIDI or Kestrel."""
        if self.out.handle is None or self.out.name in (BUILTIN, KESTREL):
            return
        # Maestro: the loaded MIDI's tracks on their own ports (all 16); shapes on the first LIVE_PORTS.
        for port in range(16 if self.out.name == MAESTRO else 1):
            for ch in range(16):
                for m in (0xB0 | ch, 0xB0 | ch | 32 << 8, 0xC0 | ch):
                    self.out.send(m | port << 24)

    def notes_left_text(self, lp, now):
        """Text "Overloaded: N notes left out a second (P %)" over the last second, for a loaded MIDI on Built-in
        BASSMIDI (user 2026-10-29: the number and the share)."""
        hist = self._thin_hist  # filled each play tick by show_overload; averaged over OVER_AVG_S.
        t0, th0, se0 = hist[0] if hist else (now, lp.thinned, lp.sent)
        if now - t0 < 0.2:
            return tr("app.overloaded")
        left, sent = lp.thinned - th0, lp.sent - se0
        if left <= 0:
            return tr("app.overloaded")
        return tr("app.overloaded_notes", n=f"{readable(left / (now - t0)):,}",
                  p=max(1, round(100 * left / max(1, left + sent))))

    def show_overload(self):
        """Sets the red "Overloaded" text at the status line's right end (and in Settings, Sound): with the voice count
        when Lower it by itself cut them, and notes left out a second (user 2026-10-29)."""
        text = self.overload.text()
        lp = self.loaded_play
        if lp is not None:  # a loaded MIDI's notes thinned in the last second also count as overloaded.
            now = time.perf_counter()
            hist = self._thin_hist
            hist.append((now, lp.thinned, lp.sent))
            while len(hist) > 2 and now - hist[0][0] > OVER_AVG_S:
                hist.popleft()
            if lp.thinned != self._thin_seen[0]:
                self._thin_seen = (lp.thinned, now)
            if not text and now - self._thin_seen[1] < 1.0:
                text = self.notes_left_text(lp, now) if lp.sinks else tr("app.overloaded")
        if self.out.name == KESTREL and self.out.handle and self.player.running:
            # Kestrel: notes left out, or gaps in the sound, in the last second.
            now = time.perf_counter()
            st = self.out.handle.k.stats()
            seen = getattr(self, "_k_seen", (None, 0.0))
            key = (st["late"], st["budget_dropped"])
            if seen[0] is not None and key != seen[0]:
                seen = (key, now)
            elif seen[0] is None:
                seen = (key, 0.0)
            self._k_seen = seen
            if not text and now - seen[1] < 1.0:
                # its lowering cut the voices: how many sound now (same text as Built-in BASSMIDI).
                top = self.out.handle.opts.get("voices", self.kestrel_opts["voices"])
                cap = st.get("voice_cap", 0)
                m = f"{top:,}"  # of your Max voices (user 2026-10-29).
                text = (tr("app.overloaded_1", m=m) if cap == 1 else
                        tr("app.overloaded_n", n=f"{readable(cap):,}", m=m)) if 0 < cap < top else tr("app.overloaded")
        elif self.out.name == MAESTRO and self.out.handle and self.player.running and not text:
            # over its limit or sound behind: notes left out. nps_limit: 0 = none; the meaning changed in 0.2.4.
            h, now = self.out.handle, time.perf_counter()
            seen = getattr(self, "_m_ons", None)
            if seen is None or seen[0] is not h or h.ons < seen[1]:
                seen = self._m_ons = (h, h.ons, now, 0.0)
            elif now - seen[2] >= MAESTRO_EVERY_S:  # note-ons a second, measured every MAESTRO_EVERY_S.
                seen = self._m_ons = (h, h.ons, now, (h.ons - seen[1]) / (now - seen[2]))
            st = h.stats()
            if st and (st["load"] > MAESTRO_LATE or st["nps_limit"] and seen[3] > st["nps_limit"]):
                text = tr("app.overloaded")
        elif not self.player.running:
            self._k_seen = (None, 0.0)
        # Steady (user 2026-10-29: it flashed in and out): kept for OVER_HOLD_S after the last overload; wording changes
        # at most every OVER_EVERY_S; Stop clears it at once.
        now, shown = time.perf_counter(), self.overload_text
        if self.player.running:
            if text:
                self._ov_last = now
            elif shown and now - getattr(self, "_ov_last", 0.0) < OVER_HOLD_S:
                text = shown
            if text and shown and text != shown and now - getattr(self, "_ov_changed", 0.0) < OVER_EVERY_S:
                text = shown
        if text != shown:
            self._ov_changed = now
        v = self.player.speed
        slowed = tr("app.slowed", n=max(1, round(v * 100))) if self.player.running and v < 1.0 else ""
        buf = self.ahead_play.buffer_text() if self.midi_device.get() == AHEAD else ""
        if text != self.overload_text or slowed != self.slowed_text or buf != self.buffer_text:
            self.overload_text, self.slowed_text, self.buffer_text = text, slowed, buf
            self.overload_label.config(text=text)
            self.slowed_label.config(text=slowed)
            self.buffer_label.config(text=buf)
            self.place_status_marks()
            if self.builtin_window is not None:
                self.builtin_window.refresh()

    def place_status_marks(self):
        """Puts the status line's right-end texts right to left: buffer, Overloaded, Slowed to; a long status message
        stops short of them."""
        free, first = 0, True
        for label, text in ((self.buffer_label, self.buffer_text), (self.overload_label, self.overload_text),
                            (self.slowed_label, self.slowed_text)):
            if text:
                label.place(relx=1.0, rely=0.5, anchor="e", x=-6 - free)
                free += label.winfo_reqwidth() + (18 if first and label is not self.buffer_label else 12)
                first = False
            else:
                label.place_forget()
        self.status.keep_free(free)

    def midi_device_picked(self):
        """Another MIDI out picked: the old one stops and closes. Picking the same one changes nothing, except a Windows
        MIDI device while stopped: closed, reopened at the next Play."""
        if self.midi_device.get() == self._device_was:
            if self.out.name not in (None, BUILTIN, KESTREL, AHEAD, MAESTRO, KDMAPI) and not self.player.running:
                self.out.close()
            return
        self._device_was = self.midi_device.get()
        self.stop_play()
        self.scrub_back()
        self.out.close()
        self.close_unused_made()
        side, self._scrub_side = getattr(self, "_scrub_side", None), None  # the Kestrel or Rendered ahead listening
        # synth.
        if side is not None:  # never left running beside another out.
            self._scrub_held.clear()
            side.close()
        from files import kestrel
        if self._device_was != AHEAD:  # drops Rendered ahead's made sound (memory).
            self.ahead_play.drop()
            kestrel.merlin_let_go()  # also Merlin's kept card devices (~500 MB; user 2026-11-29).
        if self._device_was != KESTREL:
            self.drop_read_ahead()
            if self._kestrel_job is not None:  # a Kestrel start on its way: its window closes, it gives up.
                self._kestrel_job["close"]()
            if self._device_was != AHEAD:  # Rendered ahead's pieces share the card's soundfonts.
                kestrel.let_go()  # frees its soundfonts (kept loaded; user 2026-10-28).
        self.sync_builtin()
        self.edo_warn()
        self.edo_loaded_tidy()
        if self.hz_window:
            self.hz_window.show_cc()  # 16 channels or plenty.
        self.schedule_autosave()
        if READY_AFTER_MS is not None:
            self.after(300, self.ready_builtin)
        self.read_ahead()
        self.ahead_play.mark_dirty()
        self.kick_ahead()

    def read_ahead(self):
        """Kestrel picked with a MIDI loaded: reads its densest parts ahead in the background (files/play_dense.py), so
        the first Play has them (user 2026-10-27). Only once Kestrel has started on this PC."""
        if self.loaded is not None and self.midi_device.get() == KESTREL and getattr(self, "kestrel_ok", False) \
                and not self.loaded_map:  # moved ticks: read live, not ahead (the ahead parts use the file's own
                # ticks).
            from files.play_dense import ensure
            ensure(self.loaded)
            self.watch_ahead()

    def read_ahead_soon(self):
        """read_ahead() once the loaded tracks have stayed as they are for READ_AHEAD_MS: each change makes the old one
        useless, and Play right before a dense part would read it live."""
        if getattr(self, "_ahead_soon", None) is not None:
            self.after_cancel(self._ahead_soon)

        def go():
            self._ahead_soon = None
            if not self.player.running:  # Play makes its own
                self.read_ahead()
        self._ahead_soon = self.after(READ_AHEAD_MS, go)

    def drop_read_ahead(self):
        """Stops and lets go of the loaded MIDI's read-ahead when its MIDI goes or another out is picked (it could keep
        up to 3 GB). Picking Kestrel again reads again."""
        for name in ("_ahead_job", "_ahead_soon"):
            job = getattr(self, name, None)
            if job is not None:
                self.after_cancel(job)
                setattr(self, name, None)
        lm = self.loaded
        if getattr(lm, "dense", None) is not None:
            lm.dense.stop()
            lm.dense = None

    def quiet_now(self):
        """True when a question may pop up: not playing or starting Kestrel, no mouse button held, no key or click for
        QUIET_S, no other window or question in use."""
        if not getattr(self, "_quiet_bound", False):
            self._quiet_bound = True
            self._input_at, self._buttons_down = time.perf_counter(), 0

            def press(e):  # getattr: the watch outlives its counts when the window is reset (tests).
                self._input_at = time.perf_counter()
                self._buttons_down = getattr(self, "_buttons_down", 0) + 1

            def release(e):
                self._input_at = time.perf_counter()
                self._buttons_down = max(0, getattr(self, "_buttons_down", 0) - 1)
            from window.notes_wait import watch_input  # every key and button, shortcuts too; never waits for notes.
            watch_input(self, "ButtonPress", press)
            watch_input(self, "ButtonRelease", release)
            watch_input(self, "KeyPress", lambda e: setattr(self, "_input_at", time.perf_counter()))
            return False
        return (not self.player.running and self._kestrel_job is None and self._kestrel_made is None
                and not self._buttons_down and time.perf_counter() - self._input_at >= QUIET_S
                and not self.window_in_use())

    def window_in_use(self):
        """True while a question, a system dialog or a MIDI being loaded is up, or the keyboard is in another window of
        Spiderweb's (Settings...)."""
        from window import lost_release
        if lost_release.any_waiting() or self.grab_current() is not None or getattr(self, "_finding", None) is not None:
            return True
        at = str(self.tk.call("focus"))  # ("" = another program has the keyboard)
        return bool(at) and str(self.tk.call("winfo", "toplevel", at)) != str(self)

    def watch_ahead(self):
        """Once the read-ahead is done, asks whether to keep it on disk (never unasked; user 2026-10-28: 3 GB). Waits
        while playing."""
        if getattr(self, "_ahead_job", None) is not None:
            self.after_cancel(self._ahead_job)
        self._ahead_job = None
        lm = self.loaded
        d = lm.dense if lm is not None else None
        if d is None:
            return
        if not d.done() or (d.unsaved and not self.quiet_now()):
            self._ahead_job = self.after(1000, self.watch_ahead)
            return
        if not d.unsaved:
            return
        from files.play_dense import decline, kept_bytes, may_keep, save
        from window.load_midi import ask_choice, size_text
        # "Not now" lasts while this MIDI is loaded. Extract, channels or removed tracks since the read: never asked;
        # offered again at the next load.
        if getattr(lm, "ahead_later", False) or not may_keep(d):
            d.unsaved = False
            return
        size = kept_bytes(lm)
        answer = ask_choice(self, tr("ks.keep_title"),
                            tr("ks.keep_ask", name=os.path.basename(lm.path), size=size_text(size),
                               s=f"{d.took:.0f}"),
                            [("keep", tr("ks.keep_yes")), ("never", tr("ks.keep_never")),
                             ("later", tr("ks.keep_later"))], focus="later")  # Space and Enter never keep 3 GB.
        if self.loaded is not lm or lm.dense is not d or not d.unsaved or not may_keep(d):
            return
        if answer == "keep":
            d.unsaved = False
            got = []
            th = threading.Thread(target=lambda: got.append(save(d)), daemon=True, name="kestrel-dense-save")
            th.start()
            self.status.config(text=tr("ks.keeping_status", size=size_text(size)))

            def said():  # status shows the real outcome once the writing ends (user 2026-11-25)
                if th.is_alive():
                    self.after(500, said)
                elif self.winfo_exists():
                    self.status.config(text=tr("ks.kept_status" if got and got[0] else "ks.keep_failed",
                                               size=size_text(got[0] if got and got[0] else size)))
            self.after(500, said)
        elif answer == "never":
            decline(d)
        else:
            d.unsaved, lm.ahead_later = False, True  # asked again the next time the MIDI is loaded

    def make_live(self):
        """Returns a Live built-in synth for playing; raises SynthError if it can't open."""
        self.font_failed = None
        fonts = font_list(self.hz_preview)
        if not fonts:
            raise SynthError("synth.no_font")
        made, self._live_made = self._live_made, None
        if made is not None:  # opened earlier by live_apart
            if made[1] == fonts:
                made[0].set_voices(self.play_voices)  # Settings may have changed since it opened
                made[0].set_limiter(*self.builtin_limiter())
                self.note_builtin()
                self.ring_check()
                return made[0]
            made[0].close()
        if self._live_job is not None:  # still opening: try again
            raise SynthError("synth.still_opening")
        if self.synth is None:
            self.synth = Synth()
        if self.synth.busy_now():  # busy reading samples: opened on a thread instead, so the window doesn't freeze
            self.live_apart(fonts)
            raise SynthError("synth.still_opening")
        self.busy(tr("app.opening_soundfont"))
        try:
            if self.synth.needs_open(fonts):
                try:
                    self.synth.set_fonts(fonts)
                except SynthError as e:
                    self.font_failed = e.path or fonts[0]
                    raise
            live = Live(self.synth, self.play_voices, limiter=self.builtin_limiter())
            self.note_builtin()
            self.ring_check()  # measures Auto's CC run-on if not known yet
            return live
        finally:
            self.busy(None)

    def close_unused_made(self):
        """Closes a synth opened apart that nobody took, once the MIDI out changes."""
        dev = self.midi_device.get()
        if self._live_made is not None and dev not in (BUILTIN, KESTREL, AHEAD):  # these use it
            live, self._live_made = self._live_made[0], None
            live.close()
        if self._maestro_made is not None and dev != MAESTRO:
            made, self._maestro_made = self._maestro_made, None
            if not isinstance(made, Exception):
                from files.playback import close_maestro_apart
                close_maestro_apart(made)

    def maestro_open_end(self, most):
        """Closes the apart or untaken Maestro at exit, waiting up to `most` seconds."""
        from files.playback import close_maestro_apart
        job = self._maestro_job
        made, self._maestro_made = self._maestro_made, None
        if made is not None and not isinstance(made, Exception):
            close_maestro_apart(made)
        if job is None:
            return
        job["play"] = None
        thread = job["thread"]
        end = time.monotonic() + most
        while thread.is_alive() and time.monotonic() < end:
            time.sleep(0.02)
        if thread.is_alive():
            def late():
                thread.join()
                if job["made"] is not None and not isinstance(job["made"], Exception):
                    job["made"].close()
            threading.Thread(target=late, daemon=True, name="maestro-late").start()
        elif job["made"] is not None and not isinstance(job["made"], Exception):
            close_maestro_apart(job["made"])

    def take_maestro(self):
        """Returns the apart Maestro (or its error) and forgets it."""
        made, self._maestro_made = self._maestro_made, None
        return made

    def maestro_first(self, keep):
        """Opens Maestro on a thread for a play; the play goes on once it's open."""
        if self._maestro_job is not None:
            return
        from files.playback import close_maestro_apart, make_maestro
        from files.synth import SynthError, load_dlls
        try:
            load_dlls()  # our DLLs load first
        except SynthError:
            pass
        job = self._maestro_job = {"made": None, "play": (keep,)}
        self.busy(tr("app.opening_maestro"))

        def work():
            try:
                job["made"] = make_maestro()
            except Exception as e:  # the error is reported like a failed open
                job["made"] = e
        thread = threading.Thread(target=work, daemon=True, name="maestro-open")
        job["thread"] = thread
        thread.start()

        def done():
            if thread.is_alive():
                self.after(30, done)
                return
            self._maestro_job = None
            if not self.winfo_exists():
                if not isinstance(job["made"], Exception):
                    job["made"].close()
                return
            self.busy(None)
            if self.midi_device.get() != MAESTRO or self.out.handle is not None:  # the MIDI out changed meanwhile
                if not isinstance(job["made"], Exception):
                    close_maestro_apart(job["made"])
                return
            self._maestro_made = job["made"]
            if job["play"] is not None and not self.player.running:  # stopped meanwhile: kept for the next open
                self.start_play(keep)
        self.after(30, done)

    def live_apart(self, fonts):
        """Opens the built-in synth on a thread; a waiting Play goes on once it's ready."""
        synth, voices, limiter = self.synth, self.play_voices, self.builtin_limiter()
        job = self._live_job = {"play": None, "live": None, "err": None}
        self.busy(tr("app.opening_soundfont"))

        def work():
            try:
                if synth.needs_open(fonts):
                    synth.set_fonts(fonts)
                job["live"] = Live(synth, voices, limiter=limiter)
            except SynthError as e:
                job["err"] = e
            except Exception as e:  # reported as a failed start
                job["err"] = SynthError("synth.failed", err=e)
        thread = threading.Thread(target=work, daemon=True, name="live-open")
        thread.start()

        def done():
            if thread.is_alive():
                self.after(30, done)
                return
            self._live_job = None
            if not self.winfo_exists():
                return
            self.busy(None)
            live, err, play = job["live"], job["err"], job["play"]
            if err is not None:
                self.font_failed = err.path
                if play is not None:
                    messagebox.showerror(tr("app.spiderweb_2"), str(err), parent=self)
                else:
                    self.status.config(text=str(err))
                return
            if font_list(self.hz_preview) != fonts or self.midi_device.get() not in (BUILTIN, KESTREL, AHEAD):
                live.close()  # stale (font or MIDI out changed): closed; opens again at the next note
                return
            self._live_made = (live, fonts)
            if play is not None and not self.player.running:
                self.start_play(play[0])
        self.after(30, done)

    def ready_builtin(self):
        """Opens the built-in synth in the background so the first play has no delay (user 2026-10-25). Warms the piano
        samples first: a live stream can't load them ahead, so the first notes would stutter. Does nothing on
        failure."""
        if self.midi_device.get() != BUILTIN or self.out.handle is not None:
            return
        fonts = font_list(self.hz_preview)
        if not fonts or not all(os.path.isfile(p) for p in fonts):
            return
        try:
            if self.synth is None:
                self.synth = Synth()
        except SynthError:
            return
        synth, me = self.synth, object()
        self._ready_job = me

        def work():
            try:
                synth.set_fonts(fonts)
                synth.warm_piano()
            except SynthError:
                pass
        job = threading.Thread(target=work, daemon=True)
        job.start()

        def done():
            if job.is_alive():
                self.after(100, done)
                return
            if (self._ready_job is me and self.winfo_exists() and self.midi_device.get() == BUILTIN
                    and self.out.handle is None and not self.player.running and font_list(self.hz_preview) == fonts
                    and not synth.needs_open(fonts)):
                self.out.open(BUILTIN)  # soundfonts are already open: quick
        self.after(100, done)

    def sync_builtin(self):
        """Shows the Sound settings of the built-in, Kestrel and Rendered ahead outs only while one of them is the MIDI
        out."""
        on = self.midi_device.get() in (BUILTIN, KESTREL, AHEAD)
        w = self.builtin_window  # the Sound panel, if open
        if w is not None and w.winfo_exists():
            if on:
                w.refresh()  # shows the soundfont name
            else:
                w.take_voices()
            w.master.winfo_toplevel().show_builtin()

    def fresh_builtin(self):
        """Closes the open built-in or Kestrel synth when its soundfonts or options differ from the current ones."""
        live = self.out.handle
        opened = getattr(live, "font_paths", None) or [p for p in [getattr(live, "font_path", None)] if p]
        if self.out.name in (BUILTIN, KESTREL) and live and list(opened) != font_list(self.hz_preview):
            self.out.close()
        elif self.out.name == KESTREL and live and not _same_opts(live.opts, self.kestrel_opts):
            self.out.close()

    def soundfont_changed(self, again=True, added=None):
        """Reacts to changed shared soundfonts. again: reopen even if open; added: new soundfont paths (None: the main
        one)."""
        if self.out.name in (BUILTIN, KESTREL, AHEAD):  # Rendered ahead too: its pieces would read the old list
            # mid-song
            self.stop_play()
            self.scrub_end()
            self.out.close()
        if self._live_made is not None:  # a synth opened apart still holds the old soundfonts: let go
            self._live_made[0].close()
            self._live_made = None
        from files import kestrel  # Kestrel keeps its own soundfont copies: only changed ones are read again
        kestrel.stop_starts()  # a start still reading the old list is given up
        # Rendered ahead and Hz preview pieces stop first: they hold the card queue; the Hz preview makes them again
        self.ahead_play.drop()
        if self.hz_window:
            self.hz_window.preview.clear()
        # never waits on a start stuck in the drivers (user 2026-11-29)
        kestrel.fonts_changed(font_list(self.hz_preview), added if again and added else ())
        if getattr(self, "_scrub_side", None) is not None:  # its right-drag synth reopens with the new fonts
            self.scrub_end()
            self._scrub_side.close()
        self.sync_builtin()
        if self.synth is not None and again:
            self.synth.stale = True  # reopened, so samples put back since are found
        sfz = [p for p in ([self.hz_preview["font"]] if added is None else added) if p.lower().endswith(".sfz")]
        self.check_samples(sfz)
        self.ring_check()
        if READY_AFTER_MS is not None:
            self.after(300, self.ready_builtin)

    def on_play_voices(self, left=False):
        e = self.voices_entry
        v = read_number(self.voices_var.get(), VOICES[0], VOICES[1], whole=True)
        if v is None:
            if e is not None and e.winfo_exists():
                bad(e)
            return
        if e is not None and e.winfo_exists():
            good(e)
        if str(v) != self.voices_var.get():
            self.voices_var.set(str(v))
        if v != self.play_voices:
            self.play_voices = v
            if self.overload.running:
                self.overload.set_limit(v)  # the watcher thread sends it: heard at once
            elif self.out.name == BUILTIN and self.out.handle:
                self.out.handle.set_voices(v)
            if self.loaded_group is not None:
                self.loaded_group.set_voices(v)
            if self.side_synth() is not None:
                self.side_synth().set_voices(v)
            self.note_builtin()
            self.schedule_autosave()
            self.after(150, self.fresh_overload_text)  # the "of M" text updates once the watcher has the new limit

    def on_loaded_synths(self):
        """Saves the loaded MIDI's synth count typed in Settings → Sound; used from the next Play."""
        e = self.synths_entry
        v = read_number(self.synths_var.get(), 1, GROUP_MOST, whole=True)
        if v is None:
            if e is not None and e.winfo_exists():
                bad(e)
            return
        if e is not None and e.winfo_exists():
            good(e)
        if str(v) != self.synths_var.get():
            self.synths_var.set(str(v))
        if v != self.loaded_synths:
            self.loaded_synths = v
            self.schedule_autosave()

    def on_ahead_seconds(self):
        """Applies the Render ahead seconds box; a bad number turns it red."""
        from files.render_ahead import read_seconds
        e = getattr(self, "ahead_entry", None)
        try:
            v = read_seconds(self.ahead_var.get())
        except ValueError:
            if e is not None and e.winfo_exists():
                bad(e)
            return
        if e is not None and e.winfo_exists():
            good(e)
        if str(v) != self.ahead_var.get():
            self.ahead_var.set(str(v))
        if v != self.ahead_seconds:
            self.ahead_seconds = v
            self.schedule_autosave()
            self.kick_ahead()

    def on_ahead_opt(self, key=None):
        """Applies one Rendered ahead engine setting (key) or the Engine / Slow down box; bad numbers turn red."""
        if key is not None:
            from files.render_ahead import BLOCKS, check_opt
            var, e = self.ahead_vars[key], self.ahead_entries.get(key)
            raw = var.get()
            try:
                v = check_opt(key, BLOCKS[raw] if key == "block" else raw)
            except (ValueError, IndexError):
                if e is not None and e.winfo_exists():
                    bad(e)
                return
            if e is not None and e.winfo_exists():
                good(e)
            if v == self.ahead_opts[key]:
                self.show_ahead_opts(key)  # shows the stored value, not the typed text
                return
            self.ahead_opts[key] = v
            self.show_ahead_opts(key)
        self.schedule_autosave()
        if not self.player.running:  # making while stopped: remade with the new settings, or stopped by its tick box
            self.ahead_play.mark_dirty()
            self.kick_ahead()

    def show_ahead_opts(self, only=None):
        """Puts app.ahead_opts into the rows' fields (only key `only` if given)."""
        from files.render_ahead import BLOCKS, BOOLS
        for k, v in self.ahead_opts.items():
            if only is None or k == only:
                shown = BLOCKS.index(v) if k == "block" else v if k in ("interpolation", "limiter") + BOOLS \
                    else f"{v:g}" if k == "ceiling_db" else str(v)
                if self.ahead_vars[k].get() != shown:
                    self.ahead_vars[k].set(shown)

    def take_ahead_opts(self, saved):
        """Loads saved Rendered ahead engine settings, checked, into app.ahead_opts."""
        from files.render_ahead import take_opts
        self.ahead_opts = take_opts(saved)
        self.show_ahead_opts()

    def on_play_guard(self):
        self.overload.set_guard(self.play_guard.get())
        self.lower_changed()
        self.note_builtin()
        self.schedule_autosave()

    def lower_changed(self):
        """Lower-it-by-itself tick changed: frees Slow down's floor and refreshes the red text."""
        self.slow_down.free_floor()
        self.fresh_overload_text()

    def fresh_overload_text(self):
        """Makes the red overload text refresh at the next play tick."""
        self._ov_last = self._ov_changed = float("-inf")

    def builtin_limiter(self):
        """Returns the limiter, ceiling (dB) and linked-sides setting as the streams take them."""
        return self.play_limiter.get(), self.play_ceiling_db, self.play_omni_linked.get()

    def on_play_ceiling(self):
        """Reads the Ceiling box; a wrong number goes back to the one in use."""
        from files.kestrel import DECIMALS
        lo, hi = DECIMALS["ceiling_db"]
        try:
            v = round(float(self.play_ceiling.get().strip()), 1) + 0.0
        except ValueError:
            v = None
        if v is not None and lo <= v <= hi and v != self.play_ceiling_db:
            self.play_ceiling_db = v
            self.ceiling_later()
        if self.play_ceiling.get() != f"{self.play_ceiling_db:g}" and not self.scrubbing_now():
            self.play_ceiling.set(f"{self.play_ceiling_db:g}")  # shows -1, not -1.0

    def scrubbing_now(self):
        return getattr(self, "scrubbing", False) or getattr(self, "held_scrub", None) is not None

    def ceiling_later(self):
        """Applies a Ceiling change once the drag is let go, not on every step."""
        job = getattr(self, "_ceiling_job", None)
        if job is not None:
            self.after_cancel(job)
        self._ceiling_job = None
        if self.scrubbing_now():
            self._ceiling_job = self.after(150, self.ceiling_later)
            return
        self.on_play_limiter()

    def on_play_limiter(self):
        """Sends the limiter to every open built-in synth at once."""
        if self.out.name == BUILTIN and self.out.handle:
            self.out.handle.set_limiter(*self.builtin_limiter())
        if self.loaded_group is not None:
            self.loaded_group.set_limiter(*self.builtin_limiter())
        if self.side_synth() is not None:
            self.side_synth().set_limiter(*self.builtin_limiter())
        self.note_builtin()
        self.schedule_autosave()

    def side_synth(self):
        """Returns right-drag listening's built-in synth handle, or None."""
        side = getattr(self, "_scrub_side", None)
        return side.handle if side is not None and side.name == BUILTIN and side.handle else None

    def on_edo10_piano(self):
        """Applies the 31-EDO channel 10 tick; restarts playing from here if playing."""
        playing = self.player.running
        if playing:
            self.stop_play()
        self.scrub_end()
        self.out.edo_drums = not self.edo10_piano.get()
        if playing:
            self.start_play(keep=True)
        else:
            self.play_changed()  # Rendered ahead's sound is out of date now
        self.schedule_autosave()

    def on_edo_tuning(self, ev=None):
        """Applies the 31-EDO tuning from Settings → Sound; a wrong Hz goes back to the one in use (user 2026-11-12)."""
        from files.playback import EDO_A_RANGE, edo_tuning, set_edo_a
        try:
            v = round(float(self.edo_a_var.get().strip().replace(",", ".")), 1)
            ok = EDO_A_RANGE[0] <= v <= EDO_A_RANGE[1]
        except ValueError:
            ok = False
        if ok:
            self.edo_a = v
        self.edo_a_var.set(f"{self.edo_a:g}")
        playing = self.player.running
        if not set_edo_a(self.edo_a if self.edo_pin_a.get() else None):
            self.schedule_autosave()
            return
        if playing:
            self.stop_play()
        self.scrub_end()
        if self.out.name == BUILTIN and self.out.handle:  # tuned only at open, so tune again now
            self.out.handle.tune(edo_tuning())
        elif self.out.edo_bent is not None:
            self.out.tune_edo()
        # right-drag synth tuned too
        side = getattr(self, "_scrub_side", None)
        if side is not None and side is not self.out and side.handle is not None and hasattr(side.handle, "tune"):
            side.handle.tune(edo_tuning())
        if playing:
            self.start_play(keep=True)
        else:
            self.play_changed()  # Rendered ahead's sound is out of date now
        self.schedule_autosave()

    def note_builtin(self):
        """Writes the built-in synth's settings to the log once it has opened."""
        if self.synth is not None:
            errors.note("Built-in BASSMIDI", f"voice limit {self.play_voices}, lower it by itself "
                                             f"{'on' if self.play_guard.get() else 'off'}, limiter "
                                             f"{self.limiter_heard()} (ceiling {self.play_ceiling_db:g} dB)")

    def limiter_heard(self):
        """Returns the limiter's name as it plays, for the log; falls back to our own limiter when Kestrel's stage is
        missing."""
        from files.kestrel import linked_here, omni_here
        from files.synth import LIMIT_OFF, LIMIT_OMNI, stage_ready
        mode = self.play_limiter.get()
        name = ("off", "brickwall", "balanced", "omnimidi")[mode]
        if mode != LIMIT_OFF and (not stage_ready() or (mode == LIMIT_OMNI and not omni_here())):
            return "omnimidi (own)" if mode == LIMIT_OMNI else f"omnimidi (own; {name} unavailable)"
        if mode == LIMIT_OMNI and linked_here():
            name += ", left and right linked" if self.play_omni_linked.get() else ", left and right apart"
        return name

    def set_playhead(self, beat):
        self.playhead = self.play_from = max(0.0, beat)
        self.roll.show_playhead()
        self.schedule_autosave()

    def scrub(self, t_from, t_to):
        """Right-drag listening: sounds the notes under the mouse at tick t_to and those swept past; returns False if
        the device can't open."""
        self.fresh_builtin()
        out = self.scrub_out()
        if not out.handle:
            err = out.open(self.scrub_device())
            if err:
                self.status.config(text=err)
                return False
        lo, hi = min(t_from, t_to), max(t_from, t_to)
        now = {}  # (channel, key) -> (latest note start, velocity); channel -1 - n = 31-EDO row n
        from roll.roll_draw import TRACK_FADE
        seen = TRACK_FADE[0] > 0  # every note shown is heard, faint tracks too
        near = self.roll.visible_notes(lo, hi)  # faint 0 % = not shown, not heard (user 2026-11-01)
        if not seen:
            near = near[near[:, 3] >= -1]
        wrapped = self.scrub_wrapped()  # Wrap on: the kept notes where they land, as Play hears them
        if len(wrapped):
            ws, we = wrapped[:, 0], wrapped[:, 1]
            wrapped = wrapped[((lo <= ws) & (ws <= hi)) | ((ws <= t_to) & (t_to < we))]
            if len(wrapped):
                near = np.concatenate([np.asarray(near, np.int64), np.asarray(wrapped, np.int64)])
        s_, e_ = near[:, 0], near[:, 1]
        tuned = out.tuned  # 31-EDO: row + channel's place in its group
        now.update(swept_keys(near[((lo <= s_) & (s_ <= hi)) | ((s_ <= t_to) & (t_to < e_))], tuned,
                              self.picture_use10))
        held = self._scrub_held
        vels = self.__dict__.setdefault("_scrub_vels", {})  # each held key's velocity as struck
        restrike, near_tol = False, 0
        # loaded MIDI notes drawn on top; our own win a key both sound; 31-EDO: loaded notes play as written, ours tuned
        # beside them
        if self.loaded is not None:
            from roll.roll_loaded import scrub_notes
            ppq_lm = self.loaded.ppq / self.ppq  # in its own ticks; faint tracks at 0 % are skipped
            got, rough = scrub_notes(self.roll, self.loaded, lo * ppq_lm, hi * ppq_lm, t_to * ppq_lm, seen,
                                     (t_to > t_from) - (t_to < t_from))
            # read off another picture than last move (e.g. zoomed): a start within its column is the same note
            src, was = getattr(self.roll, "_scrub_src", None), getattr(self, "_scrub_src_was", None)
            if src and was and src[0] != was[0]:
                near_tol = max(src[1], was[1])
            self._scrub_src_was = src
            # exact after rough: a key sounding at rough loudness is struck again
            restrike = getattr(self, "_scrub_was_rough", False) and not rough
            self._scrub_was_rough = rough
            drums = out.name == BUILTIN  # channel 10 = drums, as playback plays it, on the built-in synth
            edo = tuned and self.edo_loaded()  # other outs' channel 10 already plays as drums
            for (ch, p), (s, v) in got.items():  # 31-EDO loaded-MIDI tick: rows as playback plays them
                k = (-1 - edo_place(ch), p) if edo else (LIVE_DRUMS_CODE if drums and ch == 9 else ch, p)
                if k not in now:  # sounding without a start this sweep: held as it is; a new key sounds
                    now[k] = (held.get(k, -1) if s is None else -2 - s, v)
            if rough:  # too many notes to read in time: every key at one loudness (user 2026-10-25)
                self.status.config(text=tr("app.scrub_rough"))
                self.scrub_wait(t_to)  # asked again while held still; exact once read
            else:  # exact again once the read-ahead arrives
                self.scrub_rough_gone()
        if out.edo and out.name != BUILTIN and now and not held:
            self.status.config(text=tr("app.edo31_audio_builtin_only"))
        self.scrub_controls(out, t_to)  # before the notes: they sound with the channel's settings
        for k in [k for k in held if k not in now]:
            scrub_note(out, *k, 0)
            del held[k]
            vels.pop(k, None)
        for k, (s, v) in now.items():
            h = held.get(k)
            same = h == s or (near_tol and h is not None and s is not None and h < -1 and s < -1
                              and abs(h - s) < near_tol)
            if not same or (restrike and vels.get(k) != v):  # new note on this key; back-to-back notes each sound
                if k in held:  # stop the held one first
                    scrub_note(out, *k, 0)
                scrub_note(out, *k, v)
                vels[k] = v
            held[k] = s
        self.roll.scrub_t = t_to / self.ppq  # own line: the play line stays where it is (user)
        self.roll.draw_playhead()
        return True

    def tap_key(self, key):
        """Play a Glissando key's note on the listening MIDI out until let go (user 2026-11-02: as long as it's
        held)."""
        self.tap_end()
        self.scrub_back()
        self.fresh_builtin()
        out = self.scrub_out()
        if not out.handle:
            err = out.open(self.scrub_device())
            if err:
                self.status.config(text=err)
                return
        ch = None if out.tuned else 0
        scrub_note(out, ch, key, TAP_VELOCITY)
        self._tap = (out, ch, key)

    def tap_end(self):
        """Note-off for the key held by tap_key, if one sounds."""
        tap, self._tap = getattr(self, "_tap", None), None
        if tap and tap[0].handle:  # port may be closed: nothing sounds
            scrub_note(*tap, 0)

    def scrub_device(self):
        """Listening MIDI out: Built-in BASSMIDI for Kestrel (Kestrel sounds ~0.1 s late) and Rendered ahead (user
        2026-11-03: it can't render what the mouse decides ahead), else the one picked."""
        dev = self.midi_device.get()
        return BUILTIN if dev in (KESTREL, AHEAD) else dev

    def scrub_out(self):
        """MIDI out for right-drag listening (piano keys, Hz bass keys): the one picked, but Kestrel (GPU) and Rendered
        ahead use Built-in BASSMIDI's own synth (user 2026-10-27; 2026-11-03: no second soundfont copy, it shares
        make_live's synth)."""
        if self.midi_device.get() not in (KESTREL, AHEAD):
            return self.out
        side = getattr(self, "_scrub_side", None)
        if side is None:
            from files.playback import MidiOut
            side = self._scrub_side = MidiOut(self.make_live)
        side.edo = self.out.edo  # so 31-EDO sounds here too
        side.edo_drums = self.out.edo_drums
        return side

    def scrub_wait(self, t):
        """Listen at tick t. While the drag holds still, listen again every SCRUB_POLL_MS so the exact notes replace the
        rough ones."""
        self._scrub_at = t
        if getattr(self, "_scrub_poll", None) is None:
            self._scrub_poll = self.after(SCRUB_POLL_MS, self._scrub_again)

    def _scrub_again(self):
        self._scrub_poll = None
        if self.roll.scrub_t is not None:
            self.scrub(self._scrub_at, self._scrub_at)

    def scrub_rough_gone(self):
        """Clear the "listening roughly" status if it is still the one shown."""
        if self.status.cget("text") == tr("app.scrub_rough"):
            self.status.config(text="")

    def scrub_controls(self, out, t_to):
        """Send each channel's controllers (CCs, instrument, bend, pressure) at tick t_to, like Play's catch-up (user
        2026-12-19). The later change wins; only changes are sent. Skipped in 31-EDO."""
        if out.tuned:
            return
        got = getattr(self, "_scrub_cc", None)
        if got is None:
            got = self._scrub_cc = self._scrub_states()
        if not got:
            self.scrub_back()  # last drag's controllers may still stand
            return
        v = t = None
        for state, scale, loaded in got:
            sv, st = state.at(int(t_to * scale))
            if loaded and out.name == BUILTIN:  # loaded MIDI's channel 10 goes to Built-in's drum channel, as its notes
            # do
                sv, st = sv.copy(), st.copy()
                sv[state.DRUMS], st[state.DRUMS] = sv[9], st[9]
                sv[9], st[9] = -1, -1
            st = np.where(sv >= 0, st / scale, -1.0)
            if v is None:
                v, t = sv.copy(), st
            else:  # later change wins; ties go to the later state
                win = (sv >= 0) & (st >= t)
                v[win], t[win] = sv[win], st[win]
        sent, on = getattr(self, "_scrub_sent", None), (out, out.handle, out.route)
        if sent is None or self._scrub_on != on:  # new synth or reopened port: it has none of them
            sent = self._scrub_sent = np.full_like(v, -1)
            self._scrub_on = on
        self._send_controls(out, v, sent)

    @staticmethod
    def _send_controls(out, v, sent):
        """Send control_messages for each row of v that differs from sent; update sent."""
        from files.playback import CcState, control_messages
        for r in np.flatnonzero((v != sent).any(axis=1)).tolist():
            ch = LIVE_DRUMS_CODE if r == CcState.DRUMS else r
            for m in control_messages(ch, v[r], sent[r]):
                out.send(m)
            sent[r] = v[r]

    def _scrub_states(self):
        """List of (CcState, ticks per project tick, loaded?) for scrub_controls: the loaded MIDI's, then pasted notes'
        and Hz basses' (made once per drag)."""
        from files.playback import CcState
        got = []
        if self.loaded is not None:
            from notes.loaded import scrub_ccs
            try:
                state = scrub_ccs(self.loaded, self.track_list.loaded_mutes(), self.loaded_map)
                if len(state):
                    got.append((state, self.loaded.ppq / self.ppq, True))
            except Exception:  # file changed or gone: no controllers, the notes still sound
                import sys
                errors.write_log(*sys.exc_info(), "(right-drag listening: a loaded MIDI's controllers)")
        mine = {i for i, sh in enumerate(self.shapes) if "cc" in sh or has_cc(sh.get("hz") or {})}
        if mine:
            try:
                _, bpm, _ = self.read_project()
            except ValueError:  # a project number still being typed
                return got
            msgs = cc_list(self.cc_messages(self.ppq, bpm, mine), self.picture_use10)
            if msgs:
                got.append((CcState([t for t, _ in msgs], [m & 0xFFFFFF for _, m in msgs]), 1.0, False))
        return got

    def scrub_back(self):
        """Put back every controller that right-drag listening changed, before anything else sounds on that MIDI out."""
        sent, self._scrub_sent = getattr(self, "_scrub_sent", None), None
        if sent is None:
            return
        out = self._scrub_on[0]
        if out.handle and self._scrub_on == (out, out.handle, out.route):
            self._send_controls(out, np.full_like(sent, -1), sent)
        self._scrub_on = None

    def scrub_end(self, ring=False):
        """End right-drag listening. ring = mouse let go: notes fade out with their controllers kept (user 2026-12-25:
        putting a low volume back at once made the fade loud); only the pedals go up now (else their notes never end);
        scrub_back puts the rest back later. While playing, all go back now: the song shares the channels."""
        out = self.scrub_out()
        for ch, p in self._scrub_held:
            scrub_note(out, ch, p, 0)
        self._scrub_held.clear()
        sent = getattr(self, "_scrub_sent", None)
        if not ring or self.player.running:
            self.scrub_back()
        elif sent is not None and self._scrub_on == (out, out.handle, out.route):
            up = sent.copy()
            up[:, [64, 66, 69]] = -1  # sustain, sostenuto, hold 2
            self._send_controls(out, up, sent)
        self._scrub_cc = None
        self.scrub_rough_gone()
        poll = getattr(self, "_scrub_poll", None)
        if poll is not None:
            self.after_cancel(poll)
        self._scrub_poll = self._scrub_src_was = None
        self._scrub_was_rough = False
        self.__dict__.get("_scrub_vels", {}).clear()
        job = getattr(self.roll, "_scrub_job", None)
        if job is not None and not job.done:  # stop its read on let go; the roll reads its own
            job.stop = True
        if self.roll.scrub_t is not None:
            self.roll.scrub_t = None
            self.roll.draw_playhead()
