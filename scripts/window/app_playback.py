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

STUCK_PLAY_S = 5.0  # Kestrel made no new sound this long while playing: stopped and said (its driver stuck)
QUIET_S = 3.0  # (a question nobody asked for waits this long after the last key / click: quiet_now)
SCRUB_POLL_MS = 50  # rough right-drag listening held still: listened to again this often till exact
# the red "Overloaded" text kept steady (user 2026-10-29: it flashed): on this long after the last overload, its
# number changing at most this often, a loaded MIDI's notes left out averaged over this long
MAESTRO_LATE = 100.0  # (Maestro's render load: above = its sound falls behind)
MAESTRO_EVERY_S = 0.25  # (note-ons a second sent to Maestro: counted over this; more than its lowered limit =
# it's leaving notes out)
OVER_HOLD_S, OVER_EVERY_S, OVER_AVG_S = 4.0, 1.0, 4.0  # (tries faster leave a few notes out every 2-3 s)
EASY_S = 1.5  # Slow down: a loaded MIDI asking for almost no notes this long = its busy part is over, straight to 1x
GROUP_MOST = 16  # synths side by side playing a loaded MIDI at most (Settings → Sound)
GROUP_DEFAULT = max(1, min(GROUP_MOST, (os.cpu_count() or 4) // 2))  # ... to start: half the cores (user
# 2026-10-24: every core would halt the PC)


def font_sig(path):
    """The soundfont file as its size, time changed and path (Auto's run-on measured for exactly it), None: none."""
    try:
        st = os.stat(path) if path else None
    except OSError:
        return None
    return f"{st.st_size}:{int(st.st_mtime)}:{os.path.normpath(path)}" if st else None


def fonts_sig(paths):
    """font_sig of every soundfont in the list ("|" between; one soundfont = its own font_sig), None: none / one
    missing. Auto's run-on is made by the whole list (hunt 2026-10-25: keyed on the top one, changes under it were
    never measured again)."""
    sigs = [font_sig(p) for p in paths]
    return "|".join(sigs) if sigs and None not in sigs else None


def kestrel_voices_top(err):
    """The most voices this graphics card takes, from Kestrel's refusal to open with more ("... cap --max-voices at
    16519104 ..."), else None."""
    import re
    m = re.search(r"max-voices at (\d+)", str(err or ""))
    return int(m.group(1)) if m else None


def _same_opts(a, b):
    """Kestrel opened with settings a = with b ("lower" changes while open: never counts)."""
    return {k: v for k, v in a.items() if k != "lower"} == {k: v for k, v in b.items() if k != "lower"}


def scrub_note(out, ch, p, vel):
    """Right-drag listening's note on / off: channel None = a piano roll row played in 31-EDO, -1 - n = a row played
    on channel n (31-EDO's channel groups: its octaves), else as it is (a loaded MIDI's notes stay as written then,
    like playback)."""
    if ch is None or ch < 0:
        out.note(0 if ch is None else -1 - ch, p, vel, rows=True)
    else:
        out.note(ch, p, vel)


def edo_place(ch):
    """A channel as right-drag listening tells 31-EDO rows apart: its place in its group (0-2: channels 1 and 4 sound
    a row alike, so one key; "Overlaps keep their pitch" puts overlaps there), channel 10 as itself (drums)."""
    return 9 if ch == 9 else int(EDO_LANE[ch & 15])


def swept_keys(notes, tuned, use10):
    """Right-drag listening: {(channel, key): (start, velocity)} of the latest note to start on each key among these
    rows (the first of them when several start together), keys in the order they first come; a faint track's copy
    (velocity -2 - v) at its own velocity; tuned (31-EDO) = the channel's place in its group (edo_place). All at once:
    one note at a time took 24-82 ms a mouse step over millions of notes."""
    if not len(notes):
        return {}
    notes = np.asarray(notes, np.int64)
    s, p, v = notes[:, 0], notes[:, 2], notes[:, 3]
    v = np.where(v <= -2, -2 - v, v)
    ch = channels_of(notes[:, 4], use10)
    if tuned:
        ch = -1 - np.where(ch == 9, 9, np.asarray(EDO_LANE, np.int64)[ch & 15])
    code = (ch + 64) * (1 << 20) + (p + (1 << 19))  # (one number per (channel, key))
    at = np.arange(len(notes))
    o = np.lexsort((at, -s, code))  # (each key: latest start first, then the first of those)
    head = np.flatnonzero(np.r_[True, code[o][1:] != code[o][:-1]])
    win = o[head]
    first = np.minimum.reduceat(at[o], head)  # (where each key first comes)
    win = win[np.argsort(first, kind="stable")]
    return dict(zip(zip(ch[win].tolist(), p[win].tolist()), zip(s[win].tolist(), v[win].tolist())))


def readable(n):
    """n to 3 figures for the status line's red text (466,814 -> 467,000: it changes every moment, unreadable)."""
    n = int(round(n))
    return n if n < 1000 else int(round(n, 3 - len(str(n))))


TAP_VELOCITY = 100  # a piano key pressed while picking Glissando keys (tap_key)
AHEAD_IDLE_MS = 150  # Rendered ahead's making while stopped looks this often (M2)
READY_AFTER_MS = 1500  # Built-in BASSMIDI made ready this long after the start (ready_builtin); None = never (tests)
END_SHARE = 0.9  # End: the play line this far across the view (the last notes in view before it)
STOP_MODES = ("stay", "back", "back_still")  # Settings → Sound "When playback stops" (stopped_back; user 2026-11-23)
LIVE_SETTLE_S = 0.4  # a synth opened right at Space runs this long before the notes (hunt 2026-10-25: a new BASSMIDI
# stream lost its first 12-46 ms; notes 0.4 s after it opened lost none)


class Playback:
    """Mixed into App."""

    def waiting_play(self):
        """A Play is waiting for Built-in's or Maestro's background open."""
        return bool(self._live_job and self._live_job["play"]) or bool(self._maestro_job and self._maestro_job["play"])

    def forget_waiting_play(self):
        """Stop / Esc / Space / another MIDI out: the Play waiting for a background open never starts (what opens
        is kept for the next open, or closed by midi_device_picked)."""
        if self._live_job:
            self._live_job["play"] = None
        if self._maestro_job:
            self._maestro_job["play"] = None

    def toggle_play(self):
        if self.waiting_play():  # (Space while it waits = Stop)
            self.forget_waiting_play()
            return
        if self.player.running:
            self.stop_play()
            self.stopped_back()
        else:
            self.start_play()

    def stopped_back(self):
        """After the user's Stop / the song's end (never a stop the program makes to start again): Settings → Sound
        "When playback stops" (user 2026-11-23, like Domino's): stay / back to where the play line was set last
        (scrolled there) / back there without scrolling (the next Play scrolls)."""
        mode = self.stop_mode.get()
        if mode not in ("back", "back_still"):
            return
        self.playhead = max(0.0, self.play_from)
        if mode == "back":
            self.see_playhead()
        self.roll.show_playhead()
        self.schedule_autosave()

    def see_playhead(self, right=False):
        """The piano roll (and a shown track list) scrolled so the play line shows, like a page turn; zoom kept.
        right: the line near the right edge (End: the last notes before it stay in view, user 2026-11-23)."""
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
        """Home = the play line to the start, End = to the last note's end (user 2026-11-23); shown, and playing goes
        on from there."""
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
        """keep = started again at once (play line moved while playing, new PPQ): Built-in BASSMIDI keeps a voice
        limit lowered by itself."""
        self.scrub_end()
        if not keep:  # (a "back" stop mode returns here: stopped_back)
            self.play_from = self.playhead
        self.colour_edit_leave()  # (a colour step being edited: heard whole, its later steps back; PLAN.md stage C)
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
            # (a setting / the soundfonts changed while it started: started again with the small window, never in
            # the main one, which froze for its seconds, hunts 2026-10-28)
            made[0].close()
            self._kestrel_made = None
        if dev == KESTREL and not (self.out.handle and self.out.name == dev) and self._kestrel_made is None:
            self.kestrel_first(keep)  # (plays once it's started)
            return
        if dev == MAESTRO and not (self.out.handle and self.out.name == dev) and self._maestro_made is None:
            self.maestro_first(keep)  # (plays once it's open)
            return
        fresh = dev == BUILTIN and not (self.out.handle and self.out.name == dev)
        err = self.out.open(dev)
        if err and dev == BUILTIN and self._live_job is not None:  # (opening apart: the play goes on when it's ready)
            self._live_job["play"] = (keep,)
            return
        while err and dev in (BUILTIN, KESTREL) and self.font_failed:  # (moved, gone, broken: offer another)
            if not messagebox.askyesno(tr("app.spiderweb_2"), err + "\n\n" + tr("synth.pick_other"), parent=self) \
                    or not self.pick_soundfont(self.font_failed):
                return
            err = self.out.open(dev)
        if err is None and self.out.name == MAESTRO:  # (its delay read again; turned off / stopped = said)
            err = self.maestro_problem(self.out.handle.refresh())
        if err:
            messagebox.showerror(tr("app.spiderweb_2"), err)
            return
        if fresh and self.out.handle:  # (opened just now, not ahead by ready_builtin: it runs a moment first)
            time.sleep(LIVE_SETTLE_S)
        if self.hz_window:  # (one thing plays at a time, user)
            self.hz_window.preview.stop_play()
            self.hz_window.draw_preview()
        # (Overlapping shapes keep their colours: shapes overlapping on a key share its channel, render keep)
        self.player.shared = self.rows_apart()
        # (Rendered ahead: the loaded MIDI is made ahead with the rest, files/ahead_loaded.py; not played live too)
        # (31-EDO's Loaded MIDI tick: its notes go along with your own instead, play_apart)
        along = self.loaded is not None and self.out.name != AHEAD and not self.edo_loaded()
        self.player.along = along
        rendered, ccs, ports = self.play_parts(ppq, bpm)
        end, tempo = self.end_and_tempo(ppq, bpm, beats, self.playhead)
        self.player.ready = None
        self.player.head = 0.0  # (start_loaded sets it for Built-in BASSMIDI's synths)
        self.player.stop()
        self.drop_route()  # (after the Stop's note-offs went to the last play's group)
        if self.player.device_stuck:  # (a send never came back: the device was let go, opened anew for this Play)
            self.device_not_answering()
            err = self.out.open(dev)
            if err:
                messagebox.showerror(tr("app.spiderweb_2"), err)
                return
        self.player._clock = None  # (the loaded MIDI's feeder waits for the new line, never the last play's)
        self.player.map = None  # (its reader waits for this play's tempo: Player.start sets it)
        self.piano_back()
        if self.out.name == KESTREL and self.out.handle:
            self.out.handle.fresh()
        if along:  # (first: the play line waits until its first notes are read)
            self.start_loaded(int(round(self.playhead * ppq)))
        elif self.edo_loaded() and self.out.name == BUILTIN:  # (31-EDO's: its instruments loaded before playing)
            self.edo_preload()
        self.kestrel_parts()
        self.slow_down.reset()  # (each Play at the song's own speed: Player.start too)
        self._pace_seen = self._pace_seen_b = None  # (Kestrel's silence / BASSMIDI's notes thinned, seen)
        self._k_drops = None  # (Kestrel's notes left out by its own lowering: count, when it last grew)
        self._thin_hist = collections.deque()  # (a loaded MIDI's (time, notes left out, sent): notes_left_text)
        # (the last play's count of notes left out forgotten: the new play's starts at 0, read as "left out" it showed
        # a red Overloaded for ~5 s, hunt 2026-10-29); the steady text's hold too
        self._thin_seen, self._easy_since, self._ov_last = (0, 0.0), None, float("-inf")
        if self.out.name == AHEAD:  # (the sound made ahead: files/ahead_play.py; the player runs the line)
            err = self.ahead_play.start(rendered, ccs, ports, ppq, bpm, tempo, self.playhead)
            if err:
                messagebox.showerror(tr("app.spiderweb_2"), err, parent=self)
                return
            self.player.ready = self.ahead_play.gate  # (the line waits there until the first batch is made)
        self.player.start(rendered, ppq, bpm, self.playhead, end, self.picture_use10, ccs, ports, tempo)
        if self.out.name == BUILTIN:
            self.overload.start(self.out.route or self.out.handle, self.play_voices, self.play_guard.get(), keep)
        elif self.out.edo and not self.out.tuned:
            self.status.config(text=tr("app.edo31_audio_builtin_only"))
        if self.edo_loaded():  # (its controllers too many to keep: what the tuned play leaves out, said; user)
            left = self.edo_left_text() if self.edo_loaded_events() is None else ""
            if left:
                self.status.config(text=left)
        elif self.edo_loaded_wanted():  # (too many notes to hold: as written, said; Rendered ahead too, hunt)
            self.status.config(text=tr("app.edo31_loaded_too_many", n=f"{self.edo_most():,}"))
        self.play_btn.config(text=tr("app.stop_space"))
        self.roll.show_playhead(start=True)
        if self.loaded is not None:  # (a redraw now: the loaded notes' exact pictures start reading ahead the way
            self.roll.request_redraw()  # it plays before the first page turn, roll_loaded._keep_ahead)
        self._play_job = self.after(15, self._play_tick)
        if self.out.name == AHEAD:  # (the first time: what the faint grey and the wait at Play are)
            self.after_idle(lambda: self.tips.show("ahead", wait=True))

    def edo_left_text(self):
        """The status line's "left out" text for 31-EDO's Loaded MIDI tick: the loaded MIDI's pitch bends, instrument
        changes and controller changes counted (only the kinds it has), "" when it has none."""
        from notes.loaded import edo_left_out
        parts = [trn(k, n, n=n) for k, n in zip(("n.pitch_bends", "n.instrument_changes", "n.controller_changes"),
                                                edo_left_out(self.loaded)) if n]
        return tr("app.edo31_loaded_left", list=tr("app.edo31_left_sep").join(parts)) if parts else ""

    def kestrel_stuck(self, live, now):
        """Kestrel made no new sound for STUCK_PLAY_S while the speakers kept taking it (silence handed out): its
        render is stuck (a hung graphics driver never reports an error; the play line would wait forever, user
        2026-10-29). The speakers not taking any (the sound device) doesn't count."""
        st = live.k.stats()
        seen = getattr(self, "_k_made", None)
        if seen is None or seen[0] is not live or st["rendered"] != seen[1] or st["handed"] == seen[2]:
            self._k_made = (live, st["rendered"], st["handed"], now)  # (making sound, or nothing taken: reset)
            return False
        if st["handed"] < seen[2]:
            self._k_made = None
            return False
        return now - seen[3] > STUCK_PLAY_S

    def maestro_problem(self, why):
        """Maestro's problem() as the message shown, or None. A Play refused closes it (opened again next time)."""
        if why is None:
            return None
        if self.player.thread is None:
            self.out.close()
        return tr("playback.maestro_disabled" if why == "disabled" else "playback.maestro_stopped")

    def kestrel_parts(self):
        """Kestrel: channel 10 a normal instrument on every port, as Built-in BASSMIDI plays Spiderweb's own shapes
        (it made them drums: a GM soundfont's snare, hunt 2026-10-28), except the ports a loaded MIDI uses: its
        channel 10 stays drums there. Each Play: the last play's choice never carries over. Maestro the same (hunt
        2026-11-01, user picked)."""
        if self.out.name not in (KESTREL, MAESTRO) or not self.out.handle:
            return
        lp = self.loaded_play
        files_ports = set((lp.tport % 16).tolist()) if lp is not None and lp.tport is not None else set()
        if self.out.name == MAESTRO:
            self.out.handle.drum_parts(files_ports)
            return
        from files.kestrel import PART_TYPE
        # (31-EDO: channel 10's drum notes go to port 1's channel 10, MidiOut.drum_code: drums there)
        kit = {0} if self.out.tuned and self.out.drum_code is not None else set()
        for port in range(16):
            self.out.handle.send(PART_TYPE | 9 << 8 | (1 if port in files_ports | kit else 0) << 16 | port << 24)
        # 31-EDO (13g): its channels tuned for this play on the highest two ports the loaded MIDI leaves free (hunt
        # 2026-10-29: on its ports they played as drums / bent its notes), else the last ones put back
        from files.playback import edo_ports
        self.out.tune_edo(edo_ports(files_ports | kit) if self.out.tuned else False)
        if files_ports and not self.out.tuned:  # (31-EDO's: on free ports already)
            self.out.handle.own_apart(files_ports)

    def play_end(self, ppq, beats, start):
        """Where playing stops: one beat after the last note ends (a loaded MIDI's too; or after the play line if
        already past it), rounded up to the next beat line, whatever the time signature (user 2026-11-03: a
        quarter bar was half a beat in 2/4)."""
        out = self.outgoing()  # (+ wrapped kept notes)
        last = (int(out[:, 1].max()) if len(out) else 0) / ppq
        if self.loaded is not None:
            # (the file's last tick as shown: Change visual time signature moves it)
            last = max(last, int(loaded_map.map_ticks(loaded_map.links(self.loaded_map), int(self.loaded.end))) / ppq)
        return float(math.ceil(max(last, start) + 1.0 - 1e-9))

    def end_and_tempo(self, ppq, bpm, beats, start, device=None):
        """(play end in beats, heard tempo). Rendered ahead: the sound decides the end (Play stops once the ring
        died away, AheadPlay.ended), so the line's own end is put past the longest ring (TAIL at the fastest tempo);
        a quarter bar cut the soundfont's release short (user 2026-11-03). device = the MIDI out to plan for (None:
        the open one)."""
        end = self.play_end(ppq, beats, start)
        tempo = heard_tempo(self.tempo, bpm, ppq, int(end * ppq) + 1, self.file_heard())
        if (device or self.out.name) == AHEAD:
            from files.ahead_pieces import TAIL
            fastest = max([bpm] + [60e6 / us for _, us in (tempo or ()) if us > 0])
            end += (TAIL + 2.0) * fastest / 60.0
            tempo = heard_tempo(self.tempo, bpm, ppq, int(end * ppq) + 1, self.file_heard())
        return end, tempo

    def file_heard(self):
        """A loaded MIDI's own tempo for heard_tempo (its notes keep their file time in Keep timing parts), else
        None."""
        from notes.loaded import file_tempos
        if self.loaded is None:
            return None
        return loaded_map.heard(self.loaded_map, file_tempos(self.loaded))  # (the moved bars: as SHOWN)

    def start_loaded(self, t0):
        """The loaded MIDI plays along from tick t0, the play line (files/play_loaded.py): Built-in BASSMIDI = its
        own synths side by side (a LiveGroup, opened for each play), other MIDI outs = the same device. The Player
        starts its line once the first notes are read (Player.ready)."""
        from files.play_loaded import instruments, preload
        self.stop_loaded()
        synth = self.synth if self.out.name == BUILTIN else None
        if synth is None or not synth.presets_missing(*instruments(self.loaded)):
            self._start_loaded_now(t0)
            return
        # the file's instruments loaded first, in the background (hunt 2026-10-25: a whole piano from a hard disk
        # froze the window for seconds at the first Space); the play line waits for them (gate), "Loading…" shown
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
                return  # (stopped meanwhile, or played again: that one goes on)
            self._instruments_job = None
            self.busy(None)
            if self.player.running and self.loaded is lm:
                self._start_loaded_now(t0, gate)
        self.after(30, done)

    def edo_preload(self):
        """31-EDO's Loaded MIDI tick on Built-in BASSMIDI: the file's instruments loaded in the background before the
        play line starts (its program changes go to the main synth now: never loaded while playing, as start_loaded;
        PLAN.md 2026-11-13), "Loading…" shown meanwhile."""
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
        """start_loaded once the file's instruments are loaded. gate = the play line's waiting (opened once the
        loaded MIDI's first notes are read)."""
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
                self.player.head = GROUP_BUFFER  # (the feeder sends that far ahead: the first notes too)
                self.route_to(self.loaded_group)
            except SynthError as e:  # (its own shapes still play: told on the status line)
                self.status.config(text=str(e))
                if gate is not None:
                    gate.set()
                return
        if kind == "kestrel" and not self.loaded_map:  # (its densest parts read ahead in the background, once: files/play_dense.py)
            from files.play_dense import ensure
            ensure(self.loaded)
            if getattr(self, "_ahead_job", None) is None:  # (asked after playing, never as Play is pressed)
                self._ahead_job = self.after(1000, self.watch_ahead)
        tl = self.track_list
        lp = self.loaded_play = LoadedPlayer(self.loaded, self.player, self.out, sinks, kind,
                                             muted=tl.loaded_mutes, chain=loaded_map.links(self.loaded_map))
        if gate is None:
            self.player.ready = lp.ready
        else:  # (the line already waits on gate: opened once this one's first notes are read, or it's stopped)
            def pass_on():
                while not lp.ready.wait(0.01) and self.loaded_play is lp:
                    pass
                gate.set()
            threading.Thread(target=pass_on, daemon=True).start()
        lp.start(t0)

    def stop_loaded(self):
        if getattr(self, "_instruments_job", None) is not None:  # (instruments still loading: that play is off)
            self._instruments_job = None
            self.busy(None)
        if self.loaded_play is not None:
            lp, self.loaded_play = self.loaded_play, None
            lp.stop()  # (its "all notes off": the notes play their release, like the shapes' note-offs)
            if lp.stuck:
                self.device_not_answering()
        if self.loaded_group is not None:
            g, self.loaded_group = self.loaded_group, None
            if g is self.route_group and self.player.running:
                return  # (the MIDI stopped, the shapes play on in its group's own synth: let go at their Stop)
            # (user 2026-11-29: closing it at once faded the releases out in 60 ms; it rings on, closed once quiet)
            if g is self.route_group:
                self.drop_route()
            else:
                self.ring_out(g)

    def route_to(self, group):
        """Built-in BASSMIDI: the own shapes go to the loaded MIDI's group (its own synth, LiveGroup.own) while it
        plays, sent GROUP_BUFFER early like the MIDI's notes (Player.early): ONE limiter on everything heard (hunt
        2026-11-30: the main synth's own limiter beside the group's let both together go ~+4-6 dB over)."""
        from files.synth import GROUP_BUFFER
        self.drop_route()
        if getattr(group, "own", None) is None:  # (no own synth: the shapes stay on the main one, as before)
            return
        self.route_group = group
        self.out.route = group.own
        self.player.early = GROUP_BUFFER
        if self.overload.running:  # ("Lower it by itself" watches the synth the shapes play on)
            self.overload.start(group.own, self.play_voices, self.play_guard.get(), True)

    def drop_route(self):
        """The own shapes back on the main synth (after the Player's Stop sent its note-offs to the group); the group
        rings out unless the loaded MIDI still plays in it."""
        g, self.route_group = self.route_group, None
        self.out.route = None
        self.player.early = 0.0
        if g is not None and g is not self.loaded_group:
            self.ring_out(g)

    def device_not_answering(self):
        """(Stop found a send to the MIDI device that never came back, Player.stop / LoadedPlayer.stop) the device is
        let go on a thread of its own and never sent to again from here; the next Play opens it anew. Says so."""
        self.player.device_stuck = False
        if self.out.handle is not None:
            self.out.close_apart()
        self.status.config(text=tr("app.midi_device_stopped_answering"))

    RING_POLL_MS = 100
    RING_MOST_S = 30.0  # (a release longer than this is cut, like the Hz preview's TAIL)

    def ring_out(self, group):
        """A stopped loaded MIDI's synths (LiveGroup) left playing their releases, closed once no voice sounds (or
        after RING_MOST_S; at once when Spiderweb closes: close_ringing). Another Play meanwhile opens new ones."""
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
        """Every stopped loaded MIDI's synths closed now (Spiderweb closing)."""
        for group, _ in self._ringing:
            group.close()
        self._ringing = []

    def play_changed(self):
        """The notes or the project's numbers changed while playing: it plays on with them from where it is (a new
        PPQ: started again from there). Stopped: Rendered ahead's making while stopped builds its song again."""
        if not self.player.running:
            self.ahead_play.mark_dirty()
            self.kick_ahead()
            return
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError:
            return  # (a number being typed: plays on as it was)
        if ppq != self.player.ppq or ppq != self.ppq:
            self.stop_play()
            if ppq == self.ppq:
                self.start_play(keep=True)
            return
        # (the end: never before where it is, so a note deleted at the end doesn't stop it at once)
        rendered, ccs, ports = self.play_parts(ppq, bpm)
        end, tempo = self.end_and_tempo(ppq, bpm, beats, self.player.position())
        self.player.update(rendered, bpm, end, self.picture_use10, ccs, ports, tempo)
        if self.out.name == AHEAD:
            self.ahead_play.changed(rendered, ccs, ports, ppq, bpm, tempo)

    def play_tempo(self):
        """The tempo line changed while playing: the player goes on at the new speed (the notes stay)."""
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
        if self.out.name == AHEAD:  # (the sound is made at the new tempo: made again)
            return self.play_changed()
        self.player.set_tempo(bpm, heard_tempo(self.tempo, bpm, ppq, end, self.file_heard()))

    def play_parts(self, ppq, bpm, device=None):
        """play_apart's, the CC lines as the player's messages (cc_list). 31-EDO's Loaded MIDI tick: its controllers'
        list made once and handed over as the SAME list while nothing of it changed (a loaded MIDI's millions took ~2 s
        at every Play and edit while playing, hunt 2026-11-13; the Player then knows it's unchanged), your own merged
        into it when there are any."""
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
        """(rendered, ccs, ports, ppq, bpm, tempo) as Play would hand Rendered ahead from the play line, while
        stopped (M2: the MIDI out isn't open then); None while a project number is being typed."""
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError:
            return None
        rendered, ccs, ports = self.play_parts(ppq, bpm, AHEAD)
        _, tempo = self.end_and_tempo(ppq, bpm, beats, self.playhead, AHEAD)
        return rendered, ccs, ports, ppq, bpm, tempo

    def kick_ahead(self):
        """Making ahead while stopped (M2): its loop started when it's wanted and not running yet."""
        if getattr(self, "_ahead_idle_job", None) is None and self.ahead_play.idle_wanted():
            self._ahead_idle_job = self.after(AHEAD_IDLE_MS, self._ahead_idle)

    def _ahead_idle(self):
        self._ahead_idle_job = None
        if self.edit_shown:  # (a colour step being edited: made once its later steps are back, PLAN.md stage C;
            self._ahead_idle_job = self.after(AHEAD_IDLE_MS, self._ahead_idle)  # the whole result each change
            return                                                               # undid the speed-up)
        try:
            go = self.ahead_play.idle()
        except Exception as e:  # (never a dead loop with no word: logged, said once)
            errors.write_log(type(e), e, e.__traceback__, "Rendered ahead while stopped")
            return
        if not self.player.running:
            self.show_overload()  # (M3: "Audio buffer" while making stopped; gone once not wanted)
        if go:
            self._ahead_idle_job = self.after(AHEAD_IDLE_MS, self._ahead_idle)

    def play_apart(self, ppq, bpm, device=None, edo_apart=False):
        """(the notes, the Hz basses' CC lines {slot: messages}, the synth's ports) for the player: Built-in BASSMIDI
        puts slots on its ports as the MIDI export does (engine.slot_ports; other MIDI outs have one port: 16 channels). A Hz
        bass's CC lines never reach other shapes' notes while there's a free channel (hz_cc.cc_apart; files keep
        their channels). device = the MIDI out to plan for (None: the open one). edo_apart: 31-EDO's loaded MIDI
        messages NOT merged in but handed back as a 4th item (play_parts keeps their list)."""
        per_shape = {i: self.cc_messages(ppq, bpm, {i}) for i, sh in enumerate(self.shapes)
                     if has_cc(sh.get("hz") or {})}
        per_shape = {i: got for i, got in per_shape.items() if got}
        # (pasted notes' CCs too, hunt 2026-10-22: as the files have them; their channels are kept for them already)
        pasted = self.cc_messages(ppq, bpm, {i for i, sh in enumerate(self.shapes) if "cc" in sh}) \
            if any("cc" in sh for sh in self.shapes) else {}
        # (tracks muted in the track list: not played; + wrapped kept notes, App.outgoing)
        heard = self.track_list.unmuted(self.outgoing())
        edo = self.edo_loaded_rows(device)  # (31-EDO's Loaded MIDI tick: its notes as rows, beside your own)
        edo_ev = self.edo_loaded_events(device) if edo is not None else None  # (+ its instruments / controllers)
        if edo_ev and not edo_apart:  # (a copy: neither one's lists changed)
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
            # (31-EDO played tuned: the channel sets the octave, so a moved Hz bass jumped 2 / 4 octaves; its CC lines
            # go to every channel of its channel's group, like the files' players: playback.edo_fan)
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
            self.stopped_back()  # (the song's end)
            return
        lp = self.loaded_play
        if lp is not None and lp.error is not None:  # (its reading failed: stop, never play on silent; user)
            self.stop_play()
            messagebox.showerror(tr("app.spiderweb_2"), tr("app.loaded_play_failed"), parent=self)
            return
        if self.out.failed:  # (the MIDI device refused a send: unplugged; never playing on silent)
            self.stop_play()
            self.device_not_answering()
            return
        live = self.out.handle if self.out.name == KESTREL else None
        now = time.perf_counter()
        if live is not None and now - getattr(self, "_k_checked", 0.0) > 0.25:  # (its engine dead: hunt 10-28)
            self._k_checked = now
            why = live.k.error()
            if why is None and self.kestrel_stuck(live, now):  # (its graphics driver hung: no error ever comes)
                why = "stuck"
            if why is not None:  # (silence with "Overloaded" flickering, every later Play too: stopped, said)
                self.stop_play()
                self.out.close_apart()  # (never waits: a stuck driver held the window, hunt 2026-11-29)
                self.kestrel_failed(SynthError("playback.kestrel_failed", err=why), during=True)
                return
            from files.kestrel import DEVICE_GONE_S, STALL_S
            stalled = live.stalled_for()
            if stalled > DEVICE_GONE_S:  # (the line waited that long for the sound device: stopped, said; Kestrel
                self.stop_play()  # stays open, the next Play waits for the device again)
                messagebox.showerror(tr("app.spiderweb_2"), tr("playback.device_takes_nothing"), parent=self)
                return
            if stalled > STALL_S and not getattr(self, "_device_wait_said", False):
                self.status.config(text=tr("playback.waiting_for_device"))
            self._device_wait_said = stalled > STALL_S
        if self.out.name == MAESTRO and self.out.handle is not None:  # (turned off / its engine stopped meanwhile:
            # stopped and said, never playing on silent)
            err = self.maestro_problem(self.out.handle.problem())
            if err:
                self.stop_play()
                self.out.close()  # (the next Play opens it again: works again once it's back)
                messagebox.showerror(tr("app.spiderweb_2"), err, parent=self)
                return
        if self.out.name == AHEAD and self.ahead_play.playing():
            err = self.ahead_play.tick()
            if err:  # (a piece couldn't be made: stopped and said, never playing on silent)
                self.stop_play()
                messagebox.showerror(tr("app.spiderweb_2"), err, parent=self)
                return
            if self.ahead_play.ended():  # (the ring died away: stops there, user 2026-11-03)
                self.stop_play()
                self.stopped_back()
                return
            pmap = self.player.map
            if pmap is not None:
                sec = self.ahead_play.heard_sec(pmap)
                # (the line = the heard sound; silence while waiting = the line held where the sound waits: the
                # frame handed out next. Held at "where it is now" it crept on a tick at a time, user 2026-11-03)
                now_sec = self.ahead_play.sec_on(self.ahead_play.play_at, pmap) if sec is None else sec
                if sec is None or abs(pmap.sec(self.playhead * self.player.ppq) - sec) > FOLLOW_S:
                    self.player.follow(now_sec)
        self.pace_play(now)
        self.roll.show_playhead()
        self.show_overload()
        self._play_job = self.after(15, self._play_tick)

    def slowing(self):
        """The Slow down tick of the MIDI out in use (13f; other MIDI outs have none)."""
        return self.slow_kestrel.get() if self.out.name == KESTREL else \
            self.slow_builtin.get() if self.out.name == BUILTIN else False

    def on_slow_down(self):
        """A Slow down tick changed: off = back to the song's own speed at once."""
        if not self.slowing() and self.player.speed != 1.0:
            self.player.set_speed(1.0)
        self.slow_down.reset()
        self.show_overload()

    def pace_play(self, now):
        """13f: the synth's load -> the speed the song plays at (files/slow_down.py), while its tick is on.
        "Lower it by itself" (both synths) waits until it's at the slowest (user: slow down first), or where slowing
        stopped helping (SlowDown.floor, user 2026-10-29), and on the way
        back gives its notes / voices back BEFORE the speed climbs (hunt 2026-10-29: handed back at 11 %, the full
        limit came back at once and the stutter with it)."""
        from files.slow_down import FIT
        on = self.slowing()
        if not on and self.player.speed != 1.0:
            self.player.set_speed(1.0)
        self._pace_fit = FIT  # (Kestrel: its block time; BASSMIDI: play_load)
        self._pace_lower = True  # (play_load: False = what's overloaded is something "Lower it by itself" can't help)
        load, behind, easy, lowered, effort = self.play_load()
        if on:
            can_lower = (self.kestrel_opts["lower"] if self.out.name == KESTREL else self.play_guard.get()) and \
                self._pace_lower
            v = self.slow_down.step(load, now, behind, easy=easy, hold=lowered, effort=effort, can_lower=can_lower,
                                    fit=self._pace_fit)
            if v is not None:
                self.player.set_speed(v)
        free = not on or self.slow_down.floored or lowered  # (at 10 %, or where slowing stopped helping)
        if self.overload.running:
            guard = self.play_guard.get() and free
            if self.overload.guard != guard:
                self.overload.set_guard(guard)
        if self.out.name == KESTREL and self.out.handle and self.player.running:
            self.out.handle.k.set_lower(self.kestrel_opts["lower"] and free)  # (a flag the render thread reads)

    def play_load(self):
        """(the synth's load = time making the sound / the time it lasts, None = not known; whether the sound broke
        up lately; clearly room to spare; "Lower it by itself" still holding notes / voices back; how hard the synth
        works, to see whether slowing helps, None = not known)."""
        if self.out.name == KESTREL and self.out.handle:
            from files.kestrel import RATE as K_RATE
            from files.slow_down import queue_load
            k = self.out.handle.k
            st = k.stats()
            seen, self._pace_seen = getattr(self, "_pace_seen", None), st["silence"]
            behind = seen is not None and st["silence"] > seen
            # (never "easy" either: quick blocks at 10 % say nothing about 30 %, real Lagtester at 1 M voices
            # 2026-10-29: it forgot the speed that broke up, climbed to 31 % and broke up again)
            easy = False
            # (its own lowering never goes back to "no limit" while on, only climbs past what's asked: holding back =
            # notes left out within the last second)
            drops = st.get("budget_dropped", 0)
            was = getattr(self, "_k_drops", None) or (drops, float("-inf"))
            now = time.perf_counter()
            self._k_drops = (drops, now if drops > was[0] else was[1])
            lowered = now - self._k_drops[1] < 1.0
            # (by the blocks made ahead still waiting, as its own "Lower it by itself" judges: a slow block with
            # every ready block still there is heard fine)
            effort = st["last_block_us"] / (k.block / K_RATE * 1e6) if st.get("last_block_us") else None
            return queue_load((st["rendered"] - st["handed"]) / k.block, k.ahead), behind, easy, lowered, effort
        if self.out.name == BUILTIN:  # (read by the Overload watcher / the loaded MIDI's feeder: never BASS here)
            lp, o = self.loaded_play, self.overload
            loads = [x for x in (o.load, lp.load if lp is not None else None) if x is not None]
            thinned = lp.thinned if lp is not None else 0
            seen, self._pace_seen_b = getattr(self, "_pace_seen_b", None), thinned
            # (sound missing within the last second, judged as "Overloaded" is; or notes left out since the last look)
            behind = bool(getattr(o, "over", False)) or (seen is not None and thinned > seen)
            lowered = bool(getattr(o, "guard", False)) and getattr(o, "now_limit", 0) < getattr(o, "limit", 0)
            if not loads:
                return None, behind, False, lowered, None
            # (a busy synth that still makes its sound in time isn't heard, user 2026-10-29: "fine means no
            # stuttering": from 95 % only; under 90 % with nothing lost = calm, it may speed up again (hunt: between 50
            # and 95 % it stayed slowed for good))
            c = max(loads)
            # (its work, to climb back as fast as fits (user 2026-10-29: slow, Kestrel's fast) and to see whether
            # slowing helps. WHICH SIDE is busy (hunt 2026-10-29): own shapes' synth (its CPU: the measured climb, and
            # "Lower it by itself" can lower its voices) or a loaded MIDI's note budget (note-ons asked / budget: its
            # chords come in one go at any speed, so careful tries; "Lower it by itself" never touches those notes:
            # no hand-over, slowing goes on to 10 %)
            from files.slow_down import FIT_CPU
            asked = lp.asked if lp is not None and lp.sinks else None
            main = o.load if o.load is not None else 0.0
            own = asked is None or main >= asked
            effort = main if own else max(asked, lp.load or 0.0)
            self._pace_fit = FIT_CPU if own else None
            self._pace_lower = own
            # (the busy part over = straight back: only after EASY_S of the loaded MIDI asking for almost nothing,
            # none left out, own shapes' synth calm too (hunt 2026-10-29: one 0.1 s look between two chords said
            # "over", it swung 100 % <-> 54 % every beat; over a quiet intro own spam swung too))
            now = time.perf_counter()
            # (own shapes' CPU as it would be at 1x: calm at 73 % speed can be overloaded at 1x)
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
            self.stopped_at = time.monotonic()  # (the autosave waits a few quiet seconds after Stop: project.autosave)
            self.schedule_autosave()
        self.drop_route()  # (after the Stop's note-offs went to the group: the group rings out with them)
        self.ahead_play.stop()  # (fades out; what's made is kept for the next Play)
        self.ahead_play.forget_closed()  # (... unless its MIDI was closed: New closes it first, hunt 2026-11-03)
        self.ahead_play.draw_grey()  # (its grey goes; making while stopped shows its own, M2)
        self.kick_ahead()
        self.stop_loaded()
        self.piano_back()
        self.overload.stop()
        self.show_overload()
        self.play_btn.config(text=tr("app.play_space"))

    def piano_back(self):
        """(A Windows MIDI device / OmniMIDI: the loaded MIDI and the shapes share its 16 channels) bank 0 + the
        piano on every channel, at every play's start and stop: a loaded MIDI's instruments never stay on for the
        shapes (hunt 2026-10-25; user: own shapes always the piano). Built-in BASSMIDI plays a loaded MIDI on synths
        of its own; Kestrel: KestrelOut.fresh."""
        if self.out.handle is None or self.out.name in (BUILTIN, KESTREL):
            return
        # (Maestro: the loaded MIDI's tracks on their own ports, the shapes on the first LIVE_PORTS: all 16 ports)
        for port in range(16 if self.out.name == MAESTRO else 1):
            for ch in range(16):
                for m in (0xB0 | ch, 0xB0 | ch | 32 << 8, 0xC0 | ch):
                    self.out.send(m | port << 24)

    def notes_left_text(self, lp, now):
        """A loaded MIDI on Built-in BASSMIDI: "Overloaded: 12,000 notes left out a second (24 %)" over the last
        second (its note budget leaves note starts out; user 2026-10-29: the number and the share)."""
        hist = self._thin_hist  # (filled every play tick by show_overload: an average over OVER_AVG_S)
        t0, th0, se0 = hist[0] if hist else (now, lp.thinned, lp.sent)
        if now - t0 < 0.2:
            return tr("app.overloaded")
        left, sent = lp.thinned - th0, lp.sent - se0
        if left <= 0:
            return tr("app.overloaded")
        return tr("app.overloaded_notes", n=f"{readable(left / (now - t0)):,}",
                  p=max(1, round(100 * left / max(1, left + sent))))

    def show_overload(self):
        """The red text at the status line's right end (and in Settings → Sound): "Overloaded", with the
        voices playing when the limit was lowered by itself (Kestrel's too), a loaded MIDI's notes left out a second
        on Built-in BASSMIDI (user 2026-10-29)."""
        text = self.overload.text()
        lp = self.loaded_play
        if lp is not None:  # (a loaded MIDI's notes thinned for the synth within the last second: overloaded too)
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
            # (Kestrel (GPU): notes left out to keep up, or gaps in the sound, within the last second)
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
                # (its own lowering cut the voices: how many it lets sound now, as Built-in BASSMIDI's text)
                top = self.out.handle.opts.get("voices", self.kestrel_opts["voices"])
                cap = st.get("voice_cap", 0)
                m = f"{top:,}"  # (of your Max voices, user 2026-10-29)
                text = (tr("app.overloaded_1", m=m) if cap == 1 else
                        tr("app.overloaded_n", n=f"{readable(cap):,}", m=m)) if 0 < cap < top else tr("app.overloaded")
        elif self.out.name == MAESTRO and self.out.handle and self.player.running and not text:
            # (more notes a second than its limit lets through, or its sound falling behind: notes left out, hunt
            # 2026-11-01; Spiderweb's own sending follows its limit, play_loaded. nps_limit: <= 0.2.3 = its load
            # limiter's lowered limit, 0 while not lowered; 0.2.4 = the limit set in Maestro, 0 = none)
            h, now = self.out.handle, time.perf_counter()
            seen = getattr(self, "_m_ons", None)
            if seen is None or seen[0] is not h or h.ons < seen[1]:
                seen = self._m_ons = (h, h.ons, now, 0.0)
            elif now - seen[2] >= MAESTRO_EVERY_S:  # (note-ons a second it was asked for, lately)
                seen = self._m_ons = (h, h.ons, now, (h.ons - seen[1]) / (now - seen[2]))
            st = h.stats()
            if st and (st["load"] > MAESTRO_LATE or st["nps_limit"] and seen[3] > st["nps_limit"]):
                text = tr("app.overloaded")
        elif not self.player.running:
            self._k_seen = (None, 0.0)
        # (steady, user 2026-10-29: it flashed in and out): shown on for OVER_HOLD_S after the last overload, its
        # wording / number changing at most every OVER_EVERY_S; Stop clears it at once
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
        """The texts at the status line's right end, right to left: Rendered ahead's buffer, red "Overloaded",
        orange "Slowed to"; a long status message stops short of them with "…" instead of running under them. (The
        red off-range count sits after the note count instead: App.update_status.)"""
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
        """MIDI out picked: the old one stops and closes (the same one picked again changes nothing, but a Windows MIDI
        device picked again while stopped is opened anew at the next Play: plugged back in, audit 2026-12-06 row 7)."""
        if self.midi_device.get() == self._device_was:
            if self.out.name not in (None, BUILTIN, KESTREL, AHEAD, MAESTRO, KDMAPI) and not self.player.running:
                self.out.close()
            return
        self._device_was = self.midi_device.get()
        self.stop_play()
        self.scrub_back()
        self.out.close()
        self.close_unused_made()
        side, self._scrub_side = getattr(self, "_scrub_side", None), None  # (Kestrel / Rendered ahead's listening
        if side is not None:  # synth: never left running beside another out, audit 2026-12-06 row 7)
            self._scrub_held.clear()
            side.close()
        from files import kestrel
        if self._device_was != AHEAD:  # (Rendered ahead's made sound: let go, memory)
            self.ahead_play.drop()
            kestrel.merlin_let_go()  # (+ Merlin's kept card devices, ~500 MB: user 2026-11-29)
        if self._device_was != KESTREL:  # (only Kestrel uses it)
            self.drop_read_ahead()
            if self._kestrel_job is not None:  # (a start on its way: its window closes at once, it gives up)
                self._kestrel_job["close"]()
            if self._device_was != AHEAD:  # (Rendered ahead's pieces use the same soundfonts on the card)
                kestrel.let_go()  # (its soundfonts kept loaded: freed, user 2026-10-28)
        self.sync_builtin()
        self.edo_warn()
        self.edo_loaded_tidy()
        if self.hz_window:
            self.hz_window.show_cc()  # (16 channels or plenty)
        self.schedule_autosave()
        if READY_AFTER_MS is not None:
            self.after(300, self.ready_builtin)
        self.read_ahead()
        self.ahead_play.mark_dirty()
        self.kick_ahead()

    def read_ahead(self):
        """Kestrel (GPU) picked with a MIDI loaded: its densest parts read ahead now, in the background (files/
        play_dense.py; ~20 s for Shinki), so the FIRST play has them too (user 2026-10-27; it was started by Play).
        Only once Kestrel has started on this PC (hunt 2026-10-28: a minute and ~3 GB for one that never could)."""
        if self.loaded is not None and self.midi_device.get() == KESTREL and getattr(self, "kestrel_ok", False) \
                and not self.loaded_map:  # (moved ticks: read live, the parts are the file's own ticks)
            from files.play_dense import ensure
            ensure(self.loaded)
            self.watch_ahead()

    def drop_read_ahead(self):
        """The loaded MIDI's read-ahead stopped and let go (its MIDI going, or another MIDI out picked): it read on
        for a minute and kept up to 3 GB after New / another MIDI / Built-in BASSMIDI (hunt 2026-10-28). Kestrel
        picked again = read again (a second when kept on disk)."""
        job = getattr(self, "_ahead_job", None)
        if job is not None:
            self.after_cancel(job)
            self._ahead_job = None
        lm = self.loaded
        if getattr(lm, "dense", None) is not None:
            lm.dense.stop()
            lm.dense = None

    def quiet_now(self):
        """A good moment for a question nobody asked for (hunt 2026-10-28: it popped up as Space was pressed, mid-drag,
        as Kestrel started): not playing or starting Kestrel, no mouse button held, no key / click for QUIET_S."""
        if not getattr(self, "_quiet_bound", False):
            self._quiet_bound = True
            self._input_at, self._buttons_down = time.perf_counter(), 0

            def press(e):  # (getattr: the watch outlives its counts when the window is set back as new, tests)
                self._input_at = time.perf_counter()
                self._buttons_down = getattr(self, "_buttons_down", 0) + 1

            def release(e):
                self._input_at = time.perf_counter()
                self._buttons_down = max(0, getattr(self, "_buttons_down", 0) - 1)
            from window.notes_wait import watch_input  # (every key / button, shortcuts too; never waits for notes)
            watch_input(self, "ButtonPress", press)
            watch_input(self, "ButtonRelease", release)
            watch_input(self, "KeyPress", lambda e: setattr(self, "_input_at", time.perf_counter()))
            return False
        return (not self.player.running and self._kestrel_job is None and self._kestrel_made is None
                and not self._buttons_down and time.perf_counter() - self._input_at >= QUIET_S)

    def watch_ahead(self):
        """Once the loaded MIDI's read-ahead is all read: asks whether to keep it on disk (play_dense.may_keep;
        never written unasked, user 2026-10-28: 3 GB). Waits while playing (a question mid-song)."""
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
        if not may_keep(d):  # (Extract, channels, removed tracks since it was read: never asked, hunt 2026-11-25 =
            # "about 0.1 MB" then "couldn't be kept"; offered again at the next load)
            d.unsaved = False
            return
        size = kept_bytes(lm)
        answer = ask_choice(self, tr("ks.keep_title"),
                            tr("ks.keep_ask", name=os.path.basename(lm.path), size=size_text(size),
                               s=f"{d.took:.0f}"),
                            [("keep", tr("ks.keep_yes")), ("never", tr("ks.keep_never")),
                             ("later", tr("ks.keep_later"))], focus="later")  # (Space / Enter never keep 3 GB)
        if self.loaded is not lm or lm.dense is not d or not d.unsaved or not may_keep(d):  # (changed while asked)
            return
        if answer == "keep":
            d.unsaved = False
            got = []
            th = threading.Thread(target=lambda: got.append(save(d)), daemon=True, name="kestrel-dense-save")
            th.start()
            self.status.config(text=tr("ks.keeping_status", size=size_text(size)))

            def said():  # (the line says how it ended: "kept" showed before the writing was done, hunt 10-28; the
                # real size written, the question's was a guess, user 2026-11-25)
                if th.is_alive():
                    self.after(500, said)
                elif self.winfo_exists():
                    self.status.config(text=tr("ks.kept_status" if got and got[0] else "ks.keep_failed",
                                               size=size_text(got[0] if got and got[0] else size)))
            self.after(500, said)
        elif answer == "never":
            decline(d)
        else:
            d.unsaved = False  # (asked again the next time the MIDI is loaded)

    def make_live(self):
        """(MidiOut.open) The built-in synth started for playing, with the soundfont (the Hz bass preview's) and
        voice limit set now. Raises SynthError (font_failed = the soundfont that couldn't be read, else None)."""
        self.font_failed = None
        fonts = font_list(self.hz_preview)
        if not fonts:
            raise SynthError("synth.no_font")
        made, self._live_made = self._live_made, None
        if made is not None:  # (opened apart by live_apart)
            if made[1] == fonts:
                made[0].set_voices(self.play_voices)  # (opened apart: Settings may have changed meanwhile)
                made[0].set_limiter(*self.builtin_limiter())
                self.note_builtin()
                self.ring_check()
                return made[0]
            made[0].close()
        if self._live_job is not None:  # (still opening apart: this call is told to try again)
            raise SynthError("synth.still_opening")
        if self.synth is None:
            self.synth = Synth()
        if self.synth.busy_now():  # (pieces / warming still read samples: waiting for them froze the window, freeze
            # hunt 2026-11-29; opened on a thread, the play goes on when it's ready)
            self.live_apart(fonts)
            raise SynthError("synth.still_opening")
        self.busy(tr("app.opening_soundfont"))  # (a big soundfont takes a moment)
        try:
            if self.synth.needs_open(fonts):
                try:
                    self.synth.set_fonts(fonts)
                except SynthError as e:
                    self.font_failed = e.path or fonts[0]
                    raise
            live = Live(self.synth, self.play_voices, limiter=self.builtin_limiter())
            self.note_builtin()
            self.ring_check()  # (Auto's CC run-on: measured from it now if it isn't known)
            return live
        finally:
            self.busy(None)

    def close_unused_made(self):
        """The MIDI out changed: a synth opened apart that nobody took is closed (Maestro's on a thread)."""
        dev = self.midi_device.get()
        if self._live_made is not None and dev not in (BUILTIN, KESTREL, AHEAD):  # (those listen on it)
            live, self._live_made = self._live_made[0], None
            live.close()
        if self._maestro_made is not None and dev != MAESTRO:
            made, self._maestro_made = self._maestro_made, None
            if not isinstance(made, Exception):
                from files.playback import close_maestro_apart
                close_maestro_apart(made)

    def maestro_open_end(self, most):
        """(closing Spiderweb) A Maestro opening apart or opened and not taken: waits up to `most` seconds, then
        closes it; one still opening is closed by a thread once it arrives."""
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
        if thread.is_alive():  # (still opening: a thread of its own closes it when it arrives)
            def late():
                thread.join()
                if job["made"] is not None and not isinstance(job["made"], Exception):
                    job["made"].close()
            threading.Thread(target=late, daemon=True, name="maestro-late").start()
        elif job["made"] is not None and not isinstance(job["made"], Exception):
            close_maestro_apart(job["made"])

    def take_maestro(self):
        """(MidiOut.open) The Maestro opened apart by maestro_first (a MaestroOut or its error), once."""
        made, self._maestro_made = self._maestro_made, None
        return made

    def maestro_first(self, keep):
        """Maestro opened on a thread for a play (it loads its soundfonts for seconds: the window waited, freeze hunt
        2026-11-29), "Opening Maestro…" on the status line meanwhile; the play goes on once it's open. Play again
        while it opens = nothing new."""
        if self._maestro_job is not None:
            return
        from files.playback import close_maestro_apart, make_maestro
        from files.synth import SynthError, load_dlls
        try:
            load_dlls()  # (ours first, as MidiOut._open_maestro does)
        except SynthError:
            pass
        job = self._maestro_job = {"made": None, "play": (keep,)}
        self.busy(tr("app.opening_maestro"))

        def work():
            try:
                job["made"] = make_maestro()
            except Exception as e:  # (said by MidiOut._open_maestro like a failed open)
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
            if self.midi_device.get() != MAESTRO or self.out.handle is not None:  # (another out meanwhile)
                if not isinstance(job["made"], Exception):
                    close_maestro_apart(job["made"])
                return
            self._maestro_made = job["made"]
            if job["play"] is not None and not self.player.running:  # (Stop meanwhile: kept for the next open)
                self.start_play(keep)
        self.after(30, done)

    def live_apart(self, fonts):
        """Built-in BASSMIDI's synth opened on a thread (make_live found the soundfonts / samples busy): the status
        line says so; a Play waiting for it (start_play sets job["play"]) goes on once it's ready, else the next
        open takes it (_live_made)."""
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
            except Exception as e:  # (said like a failed start)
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
                live.close()  # (picked again / another MIDI out meanwhile: opened anew at the next note)
                return
            self._live_made = (live, fonts)
            if play is not None and not self.player.running:
                self.start_play(play[0])
        self.after(30, done)

    def ready_builtin(self):
        """Built-in BASSMIDI made ready before the first Space (user 2026-10-25: "the first play after the app is
        opened will always make the wonky sound", soundfonts on a hard disk): the soundfonts opened and the start
        of every piano sound loaded in the background (Synth.warm_piano: its live stream can't load them ahead,
        they came from the disk while playing), then the synth itself opened, so it already runs at the first
        note (a new one lost its first moments). After the start (READY_AFTER_MS), a soundfont change and picking
        Built-in BASSMIDI. Anything wrong = nothing done here: said when it plays."""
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
                self.out.open(BUILTIN)  # (quick now: the soundfonts are open)
        self.after(100, done)

    def sync_builtin(self):
        """Settings → Sound shows Built-in BASSMIDI's / Kestrel's / Rendered ahead's settings only while it's the MIDI
        out."""
        on = self.midi_device.get() in (BUILTIN, KESTREL, AHEAD)
        w = self.builtin_window  # (in Settings → Sound while that's open)
        if w is not None and w.winfo_exists():
            if on:
                w.refresh()  # (the soundfont's name)
            else:
                w.take_voices()
            w.master.winfo_toplevel().show_builtin()

    def fresh_builtin(self):
        """Built-in BASSMIDI open with another soundfont than the shared one (one picked where nobody told this
        window, e.g. the Hz window asking when its file is gone): closed, so it opens the new one."""
        live = self.out.handle
        opened = getattr(live, "font_paths", None) or [p for p in [getattr(live, "font_path", None)] if p]
        if self.out.name in (BUILTIN, KESTREL) and live and list(opened) != font_list(self.hz_preview):
            self.out.close()
        elif self.out.name == KESTREL and live and not _same_opts(live.opts, self.kestrel_opts):
            self.out.close()  # (Settings → Sound changed one of Kestrel's: opened again with it)

    def soundfont_changed(self, again=True, added=None):
        """The shared soundfonts were changed (set_soundfonts): Built-in BASSMIDI opens them at the next note. again
        = opened anew even if open (picked again); added = the new ones (None: the top one) checked (.sfz)."""
        if self.out.name in (BUILTIN, KESTREL, AHEAD):  # (Rendered ahead too: its pieces read the old list back onto
            # the graphics card mid-song, a silent gap, hunt 2026-11-03)
            self.stop_play()
            self.scrub_end()
            self.out.close()
        if self._live_made is not None:  # (opened apart, not used yet: the old soundfonts let go)
            self._live_made[0].close()
            self._live_made = None
        from files import kestrel  # (Kestrel's kept soundfonts: only ones no longer listed / picked again read anew)
        kestrel.stop_starts()  # (a start reading the old list: given up, never read again for nothing)
        # (Rendered ahead's + the Hz preview's pieces on the card stopped first: a piece holds the card queue,
        # drop_loaded waits for it; the Hz preview makes them again with the new soundfonts)
        self.ahead_play.drop()
        if self.hz_window:
            self.hz_window.preview.clear()
        # (never waits: a start stuck in the drivers = done once it lets go, user 2026-11-29)
        kestrel.fonts_changed(font_list(self.hz_preview), added if again and added else ())
        if getattr(self, "_scrub_side", None) is not None:  # (Kestrel's listening synth: opens them anew)
            self.scrub_end()
            self._scrub_side.close()
        self.sync_builtin()
        if self.synth is not None and again:
            self.synth.stale = True  # (picked again = opened again: samples put back since then are found)
        sfz = [p for p in ([self.hz_preview["font"]] if added is None else added) if p.lower().endswith(".sfz")]
        self.check_samples(sfz)
        self.ring_check()
        if READY_AFTER_MS is not None:
            self.after(300, self.ready_builtin)

    def on_play_voices(self, left=False):
        e = self.voices_entry  # (in Settings → Sound)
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
                self.overload.set_limit(v)  # (its thread sends it: heard at once)
            elif self.out.name == BUILTIN and self.out.handle:
                self.out.handle.set_voices(v)
            if self.loaded_group is not None:
                self.loaded_group.set_voices(v)
            if self.side_synth() is not None:
                self.side_synth().set_voices(v)
            self.note_builtin()
            self.schedule_autosave()
            self.after(150, self.fresh_overload_text)  # ("of M" = the new limit: once the watcher has it)

    def on_loaded_synths(self):
        """Synths for a loaded MIDI typed (Settings → Sound): heard from the next Play."""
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
        """Rendered ahead's "Render ahead" box (Settings → Sound): whole seconds in render_ahead.SECONDS, typed wrong
        = red, Settings closed = back to the one in use (BuiltinPanel.take_voices)."""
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
        """Rendered ahead's Engine / Slow down (key None) or one of its engine rows (app.ahead_vars[key]) changed:
        saved, used from the next Play. A number typed wrong = red, Settings closed = back to the one in use."""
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
                self.show_ahead_opts(key)  # ("1m" shown as the number)
                return
            self.ahead_opts[key] = v
            self.show_ahead_opts(key)
        self.schedule_autosave()
        if not self.player.running:  # (making while stopped: with the new settings, or stopped by the tick)
            self.ahead_play.mark_dirty()
            self.kick_ahead()

    def show_ahead_opts(self, only=None):
        """app.ahead_opts into the rows' vars (lists by place, the ceiling as "-1", not "-1.0")."""
        from files.render_ahead import BLOCKS, BOOLS
        for k, v in self.ahead_opts.items():
            if only is None or k == only:
                shown = BLOCKS.index(v) if k == "block" else v if k in ("interpolation", "limiter") + BOOLS \
                    else f"{v:g}" if k == "ceiling_db" else str(v)
                if self.ahead_vars[k].get() != shown:
                    self.ahead_vars[k].set(shown)

    def take_ahead_opts(self, saved):
        """Saved Rendered ahead engine settings (autosave window / settings.ini: "ahead_" + key), checked."""
        from files.render_ahead import take_opts
        self.ahead_opts = take_opts(saved)
        self.show_ahead_opts()

    def on_play_guard(self):
        self.overload.set_guard(self.play_guard.get())
        self.lower_changed()
        self.note_builtin()
        self.schedule_autosave()

    def lower_changed(self):
        """A "Lower it by itself" tick changed (either synth's): Slow down may go on to 10 % again (unticked after
        the hand-over it stayed where it was and stuttered), the red text follows at once (hunt 2026-10-29)."""
        self.slow_down.free_floor()
        self.fresh_overload_text()

    def fresh_overload_text(self):
        """The red text says what's true now, not held steady (a setting it shows just changed): from the next play
        tick (15 ms)."""
        self._ov_last = self._ov_changed = float("-inf")

    def builtin_limiter(self):
        """Built-in BASSMIDI's Limiter (synth.LIMIT_*) + Ceiling (dB) + OmniMIDI's two sides together, as its streams
        take them."""
        return self.play_limiter.get(), self.play_ceiling_db, self.play_omni_linked.get()

    def on_play_ceiling(self):
        """The Ceiling box (typed, Enter / leaving it / scrubbed): a wrong number goes back to the one in use."""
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
            self.play_ceiling.set(f"{self.play_ceiling_db:g}")  # ("-1", not "-1.0")

    def scrubbing_now(self):
        return getattr(self, "scrubbing", False) or getattr(self, "held_scrub", None) is not None

    def ceiling_later(self):
        """A Ceiling change heard: a label drag only once let go, like Kestrel's rows (hunt 2026-11-30: every step
        swapped the limiter, the sound stuttered)."""
        job = getattr(self, "_ceiling_job", None)
        if job is not None:
            self.after_cancel(job)
        self._ceiling_job = None
        if self.scrubbing_now():
            self._ceiling_job = self.after(150, self.ceiling_later)
            return
        self.on_play_limiter()

    def on_play_limiter(self):
        """Heard at once while Built-in BASSMIDI is open."""
        if self.out.name == BUILTIN and self.out.handle:
            self.out.handle.set_limiter(*self.builtin_limiter())
        if self.loaded_group is not None:
            self.loaded_group.set_limiter(*self.builtin_limiter())
        if self.side_synth() is not None:
            self.side_synth().set_limiter(*self.builtin_limiter())
        self.note_builtin()
        self.schedule_autosave()

    def side_synth(self):
        """Right-drag listening's own open Built-in synth (Kestrel / Rendered ahead picked: scrub_out), or None."""
        side = getattr(self, "_scrub_side", None)
        return side.handle if side is not None and side.name == BUILTIN and side.handle else None

    def on_edo10_piano(self):
        """Settings → Sound's 31-EDO channel 10 tick: heard from now on (playing: started again from where it is,
        like the 31-EDO ticks; sounding notes end first, their offs where their ons went)."""
        playing = self.player.running
        if playing:
            self.stop_play()
        self.scrub_end()
        self.out.edo_drums = not self.edo10_piano.get()
        if playing:
            self.start_play(keep=True)
        else:
            self.play_changed()  # (Rendered ahead's sound made while stopped: old)
        self.schedule_autosave()

    def on_edo_tuning(self, ev=None):
        """Settings → Sound's 31-EDO tuning (C pinned / A = Hz; user 2026-11-12): a wrong Hz goes back to the one in
        use; a change is heard at once (playing: started again from where it is, like the channel 10 tick)."""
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
        if self.out.name == BUILTIN and self.out.handle:  # (its 31-EDO channels are tuned at open: again now)
            self.out.handle.tune(edo_tuning())
        elif self.out.edo_bent is not None:  # (Kestrel: tuned again now)
            self.out.tune_edo()
        # (Kestrel / Rendered ahead: right-drag listening's own Built-in synth too, hunt 2026-11-13: it kept the
        # tuning it opened with while the keys moved by the new whole keys)
        side = getattr(self, "_scrub_side", None)
        if side is not None and side is not self.out and side.handle is not None and hasattr(side.handle, "tune"):
            side.handle.tune(edo_tuning())
        if playing:
            self.start_play(keep=True)
        else:
            self.play_changed()  # (Rendered ahead's sound made while stopped: old)
        self.schedule_autosave()

    def note_builtin(self):
        """Built-in BASSMIDI's settings in the logs (errors.note), once it has been opened."""
        if self.synth is not None:
            errors.note("Built-in BASSMIDI", f"voice limit {self.play_voices}, lower it by itself "
                                             f"{'on' if self.play_guard.get() else 'off'}, limiter "
                                             f"{self.limiter_heard()} (ceiling {self.play_ceiling_db:g} dB)")

    def limiter_heard(self):
        """Built-in's limiter as it plays (without Kestrel's stage = our own OmniMIDI-style one)."""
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
        """Right-drag listening: sound the notes under the mouse (tick t_to) and any it just swept past."""
        self.fresh_builtin()
        out = self.scrub_out()
        if not out.handle:
            err = out.open(self.scrub_device())
            if err:
                self.status.config(text=err)
                return False
        lo, hi = min(t_from, t_to), max(t_from, t_to)
        now = {}  # (channel, key) -> (start of the latest note there, velocity); channel -1 - n = a 31-EDO row on n
        from roll.roll_draw import TRACK_FADE
        seen = TRACK_FADE[0] > 0  # (like Domino: every note shown is heard, the track list's faint tracks too;
        near = self.roll.visible_notes(lo, hi)  # Faint 0 % = not shown, not heard; user 2026-11-01)
        if not seen:
            near = near[near[:, 3] >= -1]
        wrapped = self.scrub_wrapped()  # (Wrap on: the kept notes where they land, heard like Play hears them)
        if len(wrapped):
            ws, we = wrapped[:, 0], wrapped[:, 1]
            wrapped = wrapped[((lo <= ws) & (ws <= hi)) | ((ws <= t_to) & (t_to < we))]
            if len(wrapped):
                near = np.concatenate([np.asarray(near, np.int64), np.asarray(wrapped, np.int64)])
        s_, e_ = near[:, 0], near[:, 1]
        tuned = out.tuned  # (31-EDO: a row + its channel's place in its group: scrub_note)
        now.update(swept_keys(near[((lo <= s_) & (s_ <= hi)) | ((s_ <= t_to) & (t_to < e_))], tuned,
                              self.picture_use10))
        held = self._scrub_held
        vels = self.__dict__.setdefault("_scrub_vels", {})  # (each held key's velocity as struck)
        restrike, near_tol = False, 0
        # (a loaded MIDI's notes drawn on top there; Spiderweb's own win a key both sound; 31-EDO: its notes played
        # as written, like playback plays them, Spiderweb's own rows tuned beside them; Loaded MIDI ticked: tuned too)
        if self.loaded is not None:
            from roll.roll_loaded import scrub_notes
            ppq_lm = self.loaded.ppq / self.ppq  # (its own ticks; faint tracks at 0 %: not shown, not heard)
            got, rough = scrub_notes(self.roll, self.loaded, lo * ppq_lm, hi * ppq_lm, t_to * ppq_lm, seen,
                                     (t_to > t_from) - (t_to < t_from))
            # (read off another picture than the last move: a start within its column is the same note, hunt
            # 2026-12-19: zooming while dragging struck one twice)
            src, was = getattr(self.roll, "_scrub_src", None), getattr(self, "_scrub_src_was", None)
            if src and was and src[0] != was[0]:
                near_tol = max(src[1], was[1])
            self._scrub_src_was = src
            # (exact after rough: keys still sounding at the rough loudness struck again as shown, hunt 2026-12-19)
            restrike = getattr(self, "_scrub_was_rough", False) and not rough
            self._scrub_was_rough = rough
            drums = out.name == BUILTIN  # (its channel 10 = drums, as playback plays it: Built-in BASSMIDI's
            edo = tuned and self.edo_loaded()  # own drum channel; other MIDI outs' channel 10 is drums already;
            for (ch, p), (s, v) in got.items():  # 31-EDO's Loaded MIDI tick: rows, like playback plays them)
                k = (-1 - edo_place(ch), p) if edo else (LIVE_DRUMS_CODE if drums and ch == 9 else ch, p)
                if k not in now:  # (sounding without a start in this sweep: held on as it is, a new key sounds)
                    now[k] = (held.get(k, -1) if s is None else -2 - s, v)
            if rough:  # (too many notes to read in time: every key drawn, one loudness; user 2026-10-25)
                self.status.config(text=tr("app.scrub_rough"))
                self.scrub_wait(t_to)  # (asked again while held still: exact as soon as it's read)
            else:  # (exact again: the read-ahead came, hunt 2026-12-19)
                self.scrub_rough_gone()
        if out.edo and out.name != BUILTIN and now and not held:
            self.status.config(text=tr("app.edo31_audio_builtin_only"))
        self.scrub_controls(out, t_to)  # (before the notes: they sound with the channel's settings there)
        for k in [k for k in held if k not in now]:
            scrub_note(out, *k, 0)
            del held[k]
            vels.pop(k, None)
        for k, (s, v) in now.items():
            h = held.get(k)
            same = h == s or (near_tol and h is not None and s is not None and h < -1 and s < -1
                              and abs(h - s) < near_tol)
            if not same or (restrike and vels.get(k) != v):  # a new note on this key (back-to-back spam notes
                if k in held:                                # each sound)
                    scrub_note(out, *k, 0)
                scrub_note(out, *k, v)
                vels[k] = v
            held[k] = s
        self.roll.scrub_t = t_to / self.ppq  # (a line of its own: the play line stays where it is, user)
        self.roll.draw_playhead()
        return True

    def tap_key(self, key):
        """A piano key pressed while picking Glissando keys: it sounds until the button is let go (tap_end; user
        11-02: as long as it's held) on the MIDI out right-drag listening uses."""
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
        """The held piano key's note-off (tap_key), if one sounds."""
        tap, self._tap = getattr(self, "_tap", None), None
        if tap and tap[0].handle:  # (closed meanwhile: nothing is sounding)
            scrub_note(*tap, 0)

    def scrub_device(self):
        """The MIDI out listening opens: Built-in BASSMIDI for Kestrel (sounds ~0.1 s late) and Rendered ahead (can't
        make what the mouse decides ahead; user 2026-11-03), else the one picked."""
        dev = self.midi_device.get()
        return BUILTIN if dev in (KESTREL, AHEAD) else dev

    def scrub_out(self):
        """Right-drag listening's MIDI out (piano keys, the Hz bass window's keys too): the one picked, but with
        Kestrel (GPU) or Rendered ahead picked Built-in BASSMIDI's own synth (user 2026-10-27: listening stays on
        BASSMIDI; Kestrel sounds ~0.1 s late; 2026-11-03: Rendered ahead too, never a second copy of the soundfont:
        make_live opens it on the app's one Synth, the one Rendered ahead's BASSMIDI engine uses)."""
        if self.midi_device.get() not in (KESTREL, AHEAD):
            return self.out
        side = getattr(self, "_scrub_side", None)
        if side is None:
            from files.playback import MidiOut
            side = self._scrub_side = MidiOut(self.make_live)
        side.edo = self.out.edo  # (31-EDO's sound works there)
        side.edo_drums = self.out.edo_drums
        return side

    def scrub_wait(self, t):
        """Rough listening at tick t: listened to again there every SCRUB_POLL_MS while the drag holds still, so the
        exact notes are heard (and the next read started) as soon as they're read (hunt 2026-12-19: held still it
        stayed rough for good)."""
        self._scrub_at = t
        if getattr(self, "_scrub_poll", None) is None:
            self._scrub_poll = self.after(SCRUB_POLL_MS, self._scrub_again)

    def _scrub_again(self):
        self._scrub_poll = None
        if self.roll.scrub_t is not None:  # (the drag still on)
            self.scrub(self._scrub_at, self._scrub_at)

    def scrub_rough_gone(self):
        """The "listening roughly" status taken away while it's still the one shown."""
        if self.status.cget("text") == tr("app.scrub_rough"):
            self.status.config(text="")

    def scrub_controls(self, out, t_to):
        """Right-drag listening's controllers (user 2026-12-19): each channel's CCs, instrument, bend and pressure as
        they stand at the mouse (tick t_to), like Play's catch-up: a loaded MIDI's unmuted tracks', pasted notes' and
        Hz basses' own (the later change wins a channel's control); only what changed is sent, put back by
        scrub_back. Not in 31-EDO (its channels are laid out apart)."""
        if out.tuned:
            return
        got = getattr(self, "_scrub_cc", None)
        if got is None:
            got = self._scrub_cc = self._scrub_states()
        if not got:
            self.scrub_back()  # (the last drag's may still stand)
            return
        v = t = None
        for state, scale, loaded in got:
            sv, st = state.at(int(t_to * scale))
            if loaded and out.name == BUILTIN:  # (its channel 10 on Built-in's drum channel, as its notes)
                sv, st = sv.copy(), st.copy()
                sv[state.DRUMS], st[state.DRUMS] = sv[9], st[9]
                sv[9], st[9] = -1, -1
            st = np.where(sv >= 0, st / scale, -1.0)
            if v is None:
                v, t = sv.copy(), st
            else:  # (the later change wins; on the same tick your own)
                win = (sv >= 0) & (st >= t)
                v[win], t[win] = sv[win], st[win]
        sent, on = getattr(self, "_scrub_sent", None), (out, out.handle, out.route)
        if sent is None or self._scrub_on != on:  # (another synth, or opened anew: it has none of them)
            sent = self._scrub_sent = np.full_like(v, -1)
            self._scrub_on = on
        self._send_controls(out, v, sent)

    @staticmethod
    def _send_controls(out, v, sent):
        """control_messages for every row of v (CcState.at's) differing from sent; sent updated."""
        from files.playback import CcState, control_messages
        for r in np.flatnonzero((v != sent).any(axis=1)).tolist():
            ch = LIVE_DRUMS_CODE if r == CcState.DRUMS else r
            for m in control_messages(ch, v[r], sent[r]):
                out.send(m)
            sent[r] = v[r]

    def _scrub_states(self):
        """[(CcState, its ticks a project tick, a loaded MIDI's)] for scrub_controls: the loaded MIDI's (kept on it)
        and the pasted notes' + Hz basses' own (made once a drag)."""
        from files.playback import CcState
        got = []
        if self.loaded is not None:
            from notes.loaded import scrub_ccs
            try:
                state = scrub_ccs(self.loaded, self.track_list.loaded_mutes(), self.loaded_map)
                if len(state):
                    got.append((state, self.loaded.ppq / self.ppq, True))
            except Exception:  # (a file that changed / went: no controllers, the notes still sound)
                import sys
                errors.write_log(*sys.exc_info(), "(right-drag listening: a loaded MIDI's controllers)")
        mine = {i for i, sh in enumerate(self.shapes) if "cc" in sh or has_cc(sh.get("hz") or {})}
        if mine:
            try:
                _, bpm, _ = self.read_project()
            except ValueError:  # (a project number being typed)
                return got
            msgs = cc_list(self.cc_messages(self.ppq, bpm, mine), self.picture_use10)
            if msgs:
                got.append((CcState([t for t, _ in msgs], [m & 0xFFFFFF for _, m in msgs]), 1.0, False))
        return got

    def scrub_back(self):
        """Every channel's controllers right-drag listening changed back as players start them (SCRUB_START): before
        anything else sounds on that MIDI out."""
        sent, self._scrub_sent = getattr(self, "_scrub_sent", None), None
        if sent is None:
            return
        out = self._scrub_on[0]
        if out.handle and self._scrub_on == (out, out.handle, out.route):
            self._send_controls(out, np.full_like(sent, -1), sent)
        self._scrub_on = None

    def scrub_end(self, ring=False):
        """Right-drag listening over. ring = the mouse let go: the notes fade out with their controllers still as they
        were (user 2026-12-25: a very low volume put back at once made the fade-out loud), scrub_back later; only the
        pedals go up now (their notes would never end). While playing: all back now, the song shares the channels."""
        out = self.scrub_out()
        for ch, p in self._scrub_held:
            scrub_note(out, ch, p, 0)
        self._scrub_held.clear()
        sent = getattr(self, "_scrub_sent", None)
        if not ring or self.player.running:
            self.scrub_back()
        elif sent is not None and self._scrub_on == (out, out.handle, out.route):
            up = sent.copy()
            up[:, [64, 66, 69]] = -1  # (sustain, sostenuto, hold 2)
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
        if job is not None and not job.done:  # (let go: its read stopped, hunt 2026-12-19; the roll reads its own)
            job.stop = True
        if self.roll.scrub_t is not None:
            self.roll.scrub_t = None
            self.roll.draw_playhead()
