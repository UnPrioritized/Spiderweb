"""Playback through a MIDI-OUT device: Windows' own (winmm.dll via ctypes, nothing to install) or the built-in synth
(BUILTIN, files/synth.py's Live; the only one elsewhere)."""

import bisect
import ctypes
import heapq
import math
import os
import sys
import threading
import time
import weakref

import numpy as np

from files.lang import tr
from files.midi_bytes import vlq as _vlq
from files.system import WINDOWS, WINE, wintypes
from notes.engine import channels_of, ports_of
from notes.hz_settings import CC_NUMBER, CC_START

MAPPER_NAME = "Windows default (MIDI Mapper)"
BUILTIN = "Built-in BASSMIDI"  # (the user's name for it; like a device's name it's saved, so not translated)
KDMAPI = "OmniMIDI (KDMAPI)"  # (OmniMIDI's own direct way in, skipping Windows' MIDI layers; user's name, saved)
KESTREL = "Kestrel (GPU, Experimental)"  # (the GPU synth through files/kestrel.py; user 2026-10-27: its name may
# show; saved. "Experimental" user 2026-10-28: still rough on the heaviest MIDIs)
MAESTRO = "Maestro (API)"  # (the user's own install, through its API: files/maestro.py; user 2026-11-01; saved)
AHEAD = "Rendered ahead"  # (sound made into audio ahead of the play line: files/render_ahead.py; user 2026-11-02; saved)
OLD_NAMES = {"Kestrel (GPU)": KESTREL}  # (saved MIDI outs under an earlier name)
DEFAULT_DEVICE = MAPPER_NAME if WINDOWS and not WINE else BUILTIN  # (Wine-like systems often have no MIDI device)
MAPPER = 0xFFFFFFFF

# 31-EDO sound (PLAN.md "31-EDO with bends and instruments", user 2026-11-13): row r = 31-EDO step r above C0, played
# on 16 channels of its own from EDO_FIRST (one port laid out as Kestrel's 31-EDO template: groups 1-3, 4-6, 7-9,
# 11-13, 14-16, edo_code), each group's 3 channels RETUNED once (edo_tuning: each of the 12 note names moved up to
# +-100 cents, scale/octave tuning, Kestrel's edo31.rs table) so a channel holds any notes and its own pitch bend,
# CCs and programs (sent to the whole group: edo_fan). A message to channel 16 or past carries its group of 16's
# number in its top byte (synth.Live.send). Channels 16-95 = ports 2-6's (a Hz bass's own channel per note:
# synth.LIVE_PORTS), so 31-EDO's come after them; channel 10 as piano = 3 more from EDO_FIRST + 16.
PACE_EVERY = 2048  # (Kestrel alone: messages in a burst between looks at "fell behind" / a new speed, Player._run)
STOP_WAIT_S = 0.25  # (Stop waits this long for the playing thread, then the window goes on without it)
STACKED = 512  # notes still sounding on one channel at Stop past which it gets one "all notes off" (Player.stop)
EDO = 31
EDO_FIRST = 96  # (synth.LIVE_PORTS x 16)
# (key above C, lane in the group) of each step of an octave: Kestrel's edo31.rs STEPS, the 31-EDO template's
EDO_STEPS = ((0, 0), (0, 1), (1, 0), (1, 1), (2, 2), (2, 0), (2, 1), (3, 0), (3, 1), (4, 2), (4, 0), (4, 1), (5, 2),
             (5, 0), (5, 1), (6, 0), (6, 1), (7, 2), (7, 0), (7, 1), (8, 0), (8, 1), (9, 2), (9, 0), (9, 1), (10, 0),
             (10, 1), (11, 2), (11, 0), (11, 1), (12, 2))
_EDO_KEYS = np.array([k for k, _ in EDO_STEPS], np.int64)
_EDO_STEP_LANE = np.array([lane for _, lane in EDO_STEPS], np.int64)
# 31-EDO tuning (Settings → Sound, user 2026-11-12): C PINNED (default) = step 0 is the usual C, so A (step 23) sits
# EDO_A_BELOW cents under A = 440 (~437.6 Hz), as other 31-EDO players tune it; "A =" moves every step by the same
# cents so step 23 = the Hz typed (sound only: saved MIDI / Domino copies never change). Its whole keys move the
# notes (edo_keys_moved), the rest (at most 50 cents) rides on the channels' tuning on top of each note name's own
# (at most ~46), so a note name stays inside the +-100 cents a tuning can move it.
EDO_A_BELOW = 900 - 23 * 1200 / EDO  # (9.68 cents)
EDO_A_RANGE = (401.0, 477.0)
EDO_A_DEFAULT = 440.0
edo_shift = 0.0  # cents added to every 31-EDO step now (0 = C pinned); set by set_edo_a


def edo_shift_for(a_hz):
    """Cents every 31-EDO step moves so step 23 (A4) sounds at a_hz; None / 0 = C pinned (no shift)."""
    return 1200 * math.log2(a_hz / 440) + EDO_A_BELOW if a_hz else 0.0


def set_edo_a(a_hz):
    """31-EDO's A from now on (None = C pinned): later edo_tuning carries it. Returns True when it changed."""
    global edo_shift
    new = edo_shift_for(a_hz)
    changed = new != edo_shift
    edo_shift = new
    return changed


def edo_keys_moved(shift=None):
    """Whole keys every 31-EDO note moves for the tuning picked (edo_shift): the rest of the shift (at most 50 cents)
    rides on the channels' tuning (edo_cents)."""
    return int(round((edo_shift if shift is None else shift) / 100))


def edo_cents(lane, shift=0.0):
    """[cents for each of the 12 note names] of a group's lane-th channel, every step moved `shift` cents less its
    whole keys (edo_keys_moved; names no step of the lane uses: that rest alone)."""
    whole = edo_keys_moved(shift)
    rest = shift - 100 * whole
    cents = [rest] * 12
    for s, (key, ln) in enumerate(EDO_STEPS):
        if ln == lane:  # (moved by whole keys, a step plays under another note name: its tuning goes along)
            cents[(key + whole) % 12] = 1200 * s / EDO - 100 * key + rest
    return cents


def edo_tuning(first=EDO_FIRST):
    """[(channel, 12 cents)] retuning 31-EDO's channels from first (edo_code: its 16 + channel 10 as piano's 3 after
    them; not its channel 10, drums), the tuning picked now (edo_shift) included."""
    lanes = [edo_cents(n, edo_shift) for n in range(3)]
    out = [(first + c, lanes[int(EDO_LANE[c])]) for c in range(16) if c != 9]
    return out + [(first + 16 + n, lanes[n]) for n in range(3)]


def edo_sysex(first=EDO_FIRST):
    """{port: [SMF SysEx events (F0, length, data .. F7)]} tuning 31-EDO's channels from first in a piece file (the
    track playing on that port starts with them): edo_tuning as scale/octave messages, one per lane."""
    out = {}
    for ch, cents in edo_tuning(first):
        out.setdefault(ch >> 4, {}).setdefault(tuple(cents), []).append(ch & 15)
    events = {}
    for port, by in out.items():
        for cents, chans in by.items():
            raw = tuning_sysex(chans, cents)
            events.setdefault(port, []).append(b"\xf0" + _vlq(len(raw) - 1) + raw[1:])
    return events


def tuning_sysex(chans, cents):
    """The scale/octave tuning message (MTS, 2-byte form, real-time: F0 7F 7F 08 09 ...) giving channels chans (0-15)
    the 12 note names' cents, as raw bytes F0 .. F7 (Rendered ahead's piece files, Kestrel)."""
    mask = 0
    for c in chans:
        mask |= 1 << (c & 15)
    out = bytearray([0xF0, 0x7F, 0x7F, 0x08, 0x09, (mask >> 14) & 3, (mask >> 7) & 0x7F, mask & 0x7F])
    for c in cents:
        v = max(0, min(16383, int(round(8192 + c * 8192 / 100))))
        out += bytes([v >> 7, v & 0x7F])
    return bytes(out + b"\xf7")


# Kestrel (13g): 16 ports of its own and no Hz bass channels, so 31-EDO goes on the TOP two ports (15-16), or the
# highest two a loaded MIDI leaves free (hunt 2026-10-29: Lagtester's 8 ports shared 7-8 = drums + bends clashed)
EDO_KESTREL = 14 * 16


def edo_ports(used):
    """Kestrel's first 31-EDO channel: the highest two ports in a row a loaded MIDI doesn't use (`used`: its ports
    0..15), else the top two."""
    for p in range(14, -1, -1):
        if p not in used and p + 1 not in used:
            return p * 16
    return EDO_KESTREL


# The 31-EDO template's channel groups (user 2026-11-10: pitches as Kestrel 1.4.0 + the 256-key Domino's dispatcher
# play them, edo31.rs map_note): channels 1-3, 4-6, 7-9, 11-13, 14-16 are groups of three; row r on a group's n-th
# channel = r's step above MIDI key 0 + 2 x n octaves (the higher channels reach the top keys), sounding on the
# group's channel for the step's lane (EDO_STEPS). Channel 10 = drums: keys as written (key & 127), unless "Channel
# 10 as piano" (Settings → Sound): then a group of its own (3 channels after the 16).
EDO_LANE = np.array([0, 1, 2, 0, 1, 2, 0, 1, 2, 0, 0, 1, 2, 0, 1, 2], np.int64)  # (a channel's place in its group)


def edo_code(rows, first=EDO_FIRST, ch=None, drums=None):
    """channel | key << 8 (+ channel group << 24) of rows (a NumPy array or one int) in 31-EDO, channels from first.
    ch = the channel 0-15 each note is played on (None = a group's first channel); drums = the code (group << 24 |
    channel) channel 10's notes go to as plain drum keys, None = channel 10 played as rows too. Keys past 127 = 127
    (as Kestrel plays them)."""
    rows = np.asarray(rows, np.int64)
    step = rows % EDO
    key = 12 * (rows // EDO) + _EDO_KEYS[step] + edo_keys_moved()  # (A = Hz: its whole keys)
    lane = _EDO_STEP_LANE[step]
    ch = np.zeros_like(rows) if ch is None else np.asarray(ch, np.int64) & 15
    place = EDO_LANE[ch]
    key = key + 24 * place
    c = np.where(ch == 9, first + 16 + lane, first + ch - place + lane)
    code = (c & 15) | np.clip(key, 0, 127) << 8 | (c >> 4) << 24
    if drums is not None:
        code = np.where(ch == 9, drums | (rows & 127) << 8, code)
    return code


def edo_fan(msg, first=EDO_FIRST, drums=True):
    """A channel message (CC, bend, program...) to a note colour's channel (its low 4 bits; port byte dropped) ->
    the same message on every channel of its 31-EDO group (Kestrel's triplet rule, user 2026-11-13); channel 10:
    drums = the drum channel's code (edo_code's drums; True = port 1 channel 10): there, as the drum notes (volume,
    pan, kit of a loaded MIDI's drums, hunt 2026-11-13); None / False = channel 10 as piano's group."""
    ch = msg & 15
    if ch == 9:
        if drums is not None and drums is not False:
            return [msg & 0xFFFFF0 | (9 if drums is True else int(drums))]
        chans = [first + 16 + n for n in range(3)]
    else:
        start = first + ch - int(EDO_LANE[ch])
        chans = [start, start + 1, start + 2]
    body = msg & 0xFFFFF0
    return [body | c & 15 | (c >> 4) << 24 for c in chans]

try:
    _winmm = ctypes.WinDLL("winmm")
except (AttributeError, OSError):
    _winmm = None


class _Caps(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("vDriverVersion", wintypes.UINT),
                ("szPname", wintypes.WCHAR * 32), ("wTechnology", wintypes.WORD), ("wVoices", wintypes.WORD),
                ("wNotes", wintypes.WORD), ("wChannelMask", wintypes.WORD), ("dwSupport", wintypes.DWORD)]


if _winmm:
    _winmm.midiOutGetNumDevs.restype = wintypes.UINT
    _winmm.midiOutGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(_Caps), wintypes.UINT]
    _winmm.midiOutOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT, ctypes.c_size_t,
                                   ctypes.c_size_t, wintypes.DWORD]
    _winmm.midiOutShortMsg.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _winmm.midiOutReset.argtypes = [wintypes.HANDLE]
    _winmm.midiOutClose.argtypes = [wintypes.HANDLE]


def _winmm_devices():
    out = []
    for i in range(_winmm.midiOutGetNumDevs() if _winmm else 0):
        caps = _Caps()
        ok = _winmm.midiOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0
        out.append(caps.szPname if ok else tr("playback.device", i=i + 1))
    return out


def _kdmapi_path():
    """Where OmniMIDI's library is, or None. Windows: the system folder (a 32-bit Python is sent to SysWOW64 by
    Windows itself, so the bitness matches). Linux (OmniMIDI 2's libOmniMIDI.so, untested): the usual places."""
    if WINDOWS:
        path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OmniMIDI.dll")
        return path if os.path.isfile(path) else None
    if not _found:  # (the search starts other programs, ~0.1 s: done once, not at every dropdown opening)
        import ctypes.util
        _found.append(ctypes.util.find_library("OmniMIDI"))
    return _found[0]


_found = []  # (Linux: [the search's answer] once searched)
_kdmapi = None  # (OmniMIDI's library once loaded: loaded at the first open, after our BASS, see MidiOut.open)


def _load_kdmapi():
    """OmniMIDI's library with KDMAPI's calls set up, or raises OSError / AttributeError."""
    global _kdmapi
    if _kdmapi is None:
        path = _kdmapi_path()
        if not path:
            raise OSError("not found")
        lib = (ctypes.WinDLL if WINDOWS else ctypes.CDLL)(path)
        for f in ("IsKDMAPIAvailable", "InitializeKDMAPIStream", "TerminateKDMAPIStream"):
            getattr(lib, f).restype = ctypes.c_int
            getattr(lib, f).argtypes = []
        lib.SendDirectData.argtypes = [ctypes.c_uint32]
        lib.SendDirectData.restype = None
        lib.ResetKDMAPIStream.argtypes = []
        lib.ResetKDMAPIStream.restype = None
        _kdmapi = lib
    return _kdmapi


def devices():
    """Names of the MIDI-OUT devices: Windows' default first, then the built-in synths (Built-in BASSMIDI, Kestrel,
    Rendered ahead: always, its BASSMIDI engine works everywhere), then other programs' ways in when installed
    (OmniMIDI's KDMAPI, Maestro; user 2026-11-01), then Windows' devices."""
    from files import kestrel, maestro
    own = [BUILTIN] + ([KESTREL] if kestrel.available() is None else []) + [AHEAD]
    own += [KDMAPI] if _kdmapi_path() else []
    own += [MAESTRO] if maestro.lib_path() else []
    return [MAPPER_NAME] + own + _winmm_devices() if _winmm else own


def keep_saved(name):
    """A saved MIDI out to pick again: on Windows any (an unplugged device is told about at Play), elsewhere only
    what's there (a Windows device saved in a settings file brought over is dropped)."""
    return bool(_winmm) or OLD_NAMES.get(name, name) in devices()


_maestro_closing = []  # (threads closing a Maestro: the next open waits for them, one engine at a time)
_kdmapi_closing = []  # (threads closing OmniMIDI that didn't answer: a reopen waits, else its late Terminate kills it)
KDMAPI_CLOSE_WAIT_S = 1.5  # (a reopen waits this long for them, then says "still closing")
MAESTRO_WINDOW_WAIT_S = 0.25  # (a Maestro opened on the window's thread waits this long for one still closing)


def close_maestro_apart(handle):
    """handle.close() on a thread (Maestro's close waits for its settings thread: freeze hunt 2026-11-29)."""
    t = threading.Thread(target=handle.close, daemon=True, name="maestro-close")
    _maestro_closing[:] = [x for x in _maestro_closing if x.is_alive()] + [t]
    t.start()


def maestro_closed(most):
    """(closing Spiderweb) Waits for Maestros closing on their threads, `most` seconds at most in all."""
    end = time.monotonic() + most
    for t in list(_maestro_closing):
        t.join(max(0.0, end - time.monotonic()))


def make_maestro():
    """A MaestroOut opened (seconds: it loads the soundfonts on the calling thread; measured ~5 s), after any Maestro
    still closing has ended. Raises maestro.MaestroError / OSError. Callable from any thread."""
    from files import maestro
    for t in list(_maestro_closing):
        t.join()
    return maestro.MaestroOut()


class MidiOut:
    """One open MIDI-OUT device, kept open until another is picked. handle = winmm's, or the built-in synth's Live."""

    def __init__(self, make_live=None, make_kestrel=None):
        self.handle = None
        self.name = None
        self.make_live = make_live  # () -> a started synth.Live (or raises SynthError)
        self.make_kestrel = make_kestrel  # () -> a playing kestrel.KestrelOut (or raises SynthError)
        self.edo = False  # the project's notes played in 31-EDO (the app's 31-EDO + Audio ticks): see tuned
        self.edo_first = EDO_FIRST  # (its first channel on this out: Kestrel's moves, App.kestrel_parts)
        self.edo_bent = None  # (Kestrel: the first channel its 31-EDO bends were sent from, None = none bent)
        self.edo_drums = True  # (31-EDO: channel 10 = drums, keys as written; False = rows too, Settings → Sound)
        self.maestro_opening = None  # () -> True while a Maestro opens apart (App.maestro_first)
        self.take_maestro = None  #() -> a MaestroOut (or its error) opened apart, None = none (App.take_maestro)
        # (Built-in BASSMIDI with a loaded MIDI playing: the group's own-shapes synth (LiveGroup.own) gets what send()
        # sends, so one limiter hears the whole mix; None = the main synth. App.route_to / drop_route)
        self.route = None
        # (a Windows MIDI device refused a send (unplugged): the play stops and says so, the next open opens it anew;
        # its sends had failed quietly, the same device kept dead until another was picked, audit 2026-12-06 row 7)
        self.failed = False

    @property
    def drum_code(self):
        """31-EDO: where channel 10's drum notes go (edo_code's drums): Built-in BASSMIDI's own drum channel, Kestrel's
        port 1 channel 10 (made drums at each Play, App.kestrel_parts); None = channel 10 played as rows."""
        if not self.edo_drums:
            return None
        if self.name == BUILTIN:
            from files.synth import LIVE_DRUMS_CODE
            return LIVE_DRUMS_CODE
        return 9

    @property
    def tuned(self):
        """True when the piano roll's notes are played in 31-EDO now (Built-in BASSMIDI, Kestrel: 13g, user
        2026-10-29; Kestrel's channels get their bends at open and each Play, App.kestrel_parts)."""
        return self.edo and self.name in (BUILTIN, KESTREL, AHEAD)  # (Rendered ahead: its pieces, R6)

    def open(self, name):
        """Open the device called name. Returns an error message, or None when it's ready."""
        if self.handle and self.name == name and not self.failed:
            return None
        self.close()
        err = self._open(name)
        from files import errors
        errors.note("MIDI out", name if err is None else f"{name} (couldn't open)")
        return err

    def tune_edo(self, first=None):
        """(Built-in BASSMIDI, Kestrel) 31-EDO's channels retuned from `first` (None = keep edo_first; edo_tuning),
        the ones tuned before put back first when they were others; first False = only put back (not tuned now)."""
        if self.name not in (BUILTIN, KESTREL) or not self.handle:
            return
        new = self.edo_first if first is None else first
        if self.edo_bent is not None and self.edo_bent != new:
            self.handle.tune([(c, [0.0] * 12) for c, _ in edo_tuning(self.edo_bent)])
            self.edo_bent = None
        if new is False:
            return
        self.edo_first = new
        self.handle.tune(edo_tuning(new))  # (sent again each time: a restart / reset may have put them back)
        self.edo_bent = new

    @property
    def lead(self):
        """Seconds early a player sends (send_at), 0 = at the time itself (send)."""
        return self.handle.lead if self.name in (KESTREL, MAESTRO) and self.handle else 0

    def send_at(self, msg, when, length=None):
        """(lead > 0) msg to sound at perf_counter time `when`; length = a note-on's in seconds."""
        self.handle.send_at(msg, when, length)

    def flush(self):
        """(lead > 0) what send_at queued, pushed in whole blocks."""
        if self.name == KESTREL and self.handle:
            self.handle.flush()

    def cancel(self):
        """(lead > 0) what was sent ahead forgotten (its note-offs sound now); Maestro: played first."""
        if self.name in (KESTREL, MAESTRO) and self.handle:
            self.handle.cancel()

    def _open(self, name):
        if name in (BUILTIN, KESTREL):
            from files.synth import SynthError
            try:
                self.handle = (self.make_live if name == BUILTIN else self.make_kestrel)()
            except SynthError as e:
                return str(e)
            self.name = name
            self.edo_first = EDO_KESTREL if name == KESTREL else EDO_FIRST
            self.edo_bent = None
            if self.edo:  # (listening before any Play: 31-EDO's channels tuned already)
                self.tune_edo()
            return None
        if name == MAESTRO:
            return self._open_maestro()
        if name == AHEAD:  # (the usual player runs the play line; files/ahead_play.py makes + plays the sound)
            from files.ahead_play import Sink
            self.handle, self.name = Sink(), name
            return None
        if name == KDMAPI:
            from files.synth import SynthError, load_dlls
            try:
                load_dlls()  # (ours first, as for the Windows devices below)
            except SynthError:
                pass
            end = time.monotonic() + KDMAPI_CLOSE_WAIT_S
            for t in list(_kdmapi_closing):
                t.join(max(0.0, end - time.monotonic()))
            if any(t.is_alive() for t in _kdmapi_closing):
                return tr("playback.kdmapi_closing")
            _kdmapi_closing.clear()
            try:
                lib = _load_kdmapi()
                ok = lib.IsKDMAPIAvailable() and lib.InitializeKDMAPIStream()
            except (OSError, AttributeError):
                ok = False
            if not ok:
                return tr("playback.kdmapi_failed")
            self.handle, self.name = lib, name
            return None
        if not _winmm:
            return tr("playback.midi_playback_only_works_on_windows")
        names = _winmm_devices()
        if name != MAPPER_NAME and name not in names:
            return tr("playback.the_midi_device_isn_t_there", name=name)
        dev = MAPPER if name == MAPPER_NAME else names.index(name)
        # The preview synth's BASS is loaded first: some MIDI-out devices run on BASS too and load theirs by name;
        # loaded before ours, the preview can't make sound (measured with one, 2026-10-01). Loaded after, they
        # share ours and both work.
        from files.synth import SynthError, load_dlls
        try:
            load_dlls()
        except SynthError:
            pass
        h = wintypes.HANDLE()
        err = _winmm.midiOutOpen(ctypes.byref(h), dev, 0, 0, 0)
        if err:  # (Wine-like systems: usually no device at all, so "another program" would mislead)
            return tr("playback.couldn_t_open_no_device" if WINE else "playback.couldn_t_open_windows_error_another",
                      name=name, err=err)
        self.handle, self.name = h, name
        return None

    def _open_maestro(self):
        from files import maestro
        from files.synth import SynthError, load_dlls
        try:
            load_dlls()  # (ours first: Maestro uses a BASS already loaded, ours, rather than a second copy)
        except SynthError:
            pass
        made = self.take_maestro() if self.take_maestro else None  # (opened apart by the window: App.maestro_first)
        if made is None and self.maestro_opening is not None and self.maestro_opening():
            return tr("playback.maestro_still_opening")  # (one is opening for a Play: never a second engine)
        if made is None and threading.current_thread() is threading.main_thread():
            # (listening keys / Settings open it on the window's thread: an earlier Maestro still closing (up to
            # ~1.5 s for its queued sound) is waited for MAESTRO_WINDOW_WAIT_S at most, audit 2026-12-06 row 7)
            end = time.monotonic() + MAESTRO_WINDOW_WAIT_S
            for t in list(_maestro_closing):
                t.join(max(0.0, end - time.monotonic()))
            if any(t.is_alive() for t in _maestro_closing):
                return tr("playback.maestro_still_closing")
        try:
            if isinstance(made, Exception):
                raise made
            self.handle = made or make_maestro()
        except maestro.MaestroError as e:
            if e.disabled:
                return tr("playback.maestro_disabled")
            return tr("playback.maestro_failed_why", why=str(e) or "?")
        except (OSError, AttributeError):
            return tr("playback.maestro_failed")
        self.name = MAESTRO
        return None

    def send(self, msg):
        h = self.handle
        if h:
            if self.route is not None and self.name == BUILTIN:
                self.route.send(msg)
            elif self.name in (BUILTIN, KESTREL, MAESTRO, AHEAD):
                h.send(msg)
            elif self.name == KDMAPI:
                h.SendDirectData(msg)
            elif _winmm.midiOutShortMsg(h, msg):
                self.failed = True

    def note(self, ch, pitch, vel, rows=False):
        """Note on (vel 0 = note off). Keys above 127 (256 keys) can't be sent: skipped. rows = pitch is a piano
        roll row: played in 31-EDO while tuned (ch = the channel it's played on: its group's octaves, edo_code)."""
        if rows and self.tuned:
            self.send(0x90 | int(edo_code(pitch, self.edo_first, ch, self.drum_code)) | vel << 16)
        elif pitch <= 127:
            self.send(0x90 | ch | pitch << 8 | vel << 16)

    @staticmethod
    def _let_go(h, name):
        if name == MAESTRO:  # (waits for Maestro's settings thread: closed on a thread of its own)
            close_maestro_apart(h)
        elif name in (BUILTIN, KESTREL, AHEAD):
            h.close()
        elif name == KDMAPI:
            h.ResetKDMAPIStream()
            h.TerminateKDMAPIStream()
        else:
            _winmm.midiOutReset(h)
            _winmm.midiOutClose(h)

    def close(self):
        if self.handle:
            self._let_go(self.handle, self.name)
        self.handle = self.name = self.route = None
        self.failed = False

    def close_apart(self):
        """(Kestrel stopped / stuck while playing, or a device not answering) close() without waiting: the handle
        let go on a thread of its own (closing a Kestrel stuck in the graphics drivers waits for it for good: the
        window froze, hunt 2026-11-29; a winmm device / OmniMIDI that never answers a send does the same)."""
        h, name = self.handle, self.name
        self.handle = self.name = self.route = None
        self.failed = False
        if h is None:
            return
        if hasattr(h, "close_apart"):  # (a Kestrel closes itself apart and counts as stuck: kestrel.start_blocked)
            h.close_apart()
        else:
            t = threading.Thread(target=self._let_go, args=(h, name), daemon=True, name="out-close")
            if name == KDMAPI:
                _kdmapi_closing[:] = [x for x in _kdmapi_closing if x.is_alive()] + [t]
            t.start()


class _Ons:
    """The notes to play, in the order they start: only the order is worked out (the notes stay where they are, so
    millions take little memory), and they're turned into Python numbers a batch at a time as they're played."""

    def __init__(self, notes, t0, t1, use10, tune=False, ports=0, edo_first=EDO_FIRST, drums=None):
        s = notes[:, 0]
        if tune:  # (31-EDO: every row fits in the synth's 128 keys)
            keep = np.flatnonzero((s >= t0) & (s < t1))
        else:
            keep = np.flatnonzero((s >= t0) & (s < t1) & (notes[:, 2] <= 127))  # (a synth has 128 keys)
        starts = s[keep]
        if len(starts) > 1 and not (starts[1:] >= starts[:-1]).all():
            order = np.argsort(starts, kind="stable")
            keep, starts = keep[order], starts[order]
            del order
        self.notes, self.keep, self.starts, self.use10, self.tune = notes, keep, starts, use10, tune
        self.edo_first = edo_first  # (31-EDO's first channel on this out: MidiOut.edo_first)
        self.drums = drums  # (31-EDO: channel 10's drum channel, MidiOut.drum_code)
        self.ports = ports  # (the synth's ports, 0 = none: each slot on its port's channels as the MIDI
        # export writes them, engine.slot_ports, round again past the last)

    def __len__(self):
        return len(self.keep)

    def first_after(self, tick):
        """Index of the first note starting after tick."""
        return int(np.searchsorted(self.starts, tick, "right"))

    def batch(self, i, size=4096):
        """Notes i.. as (start, end, channel | key << 8, velocity) tuples."""
        return self._tuples(self.notes[self.keep[i:i + size]])

    def sounding(self, tick):
        """{channel | key << 8: [ends, sorted]} of the notes started at / before tick still sounding after it."""
        idx = self.keep[:self.first_after(tick)]
        idx = idx[self.notes[idx, 1] > tick]
        got = {}
        for s, e, key, vel in self._tuples(self.notes[idx]):
            got.setdefault(key, []).append(e)
        for ends in got.values():
            ends.sort()
        return got

    def _tuples(self, part):
        if self.tune:  # (each note's channel as the export writes it: its group's octaves; a loaded MIDI's rows
            # carry their file channel in the slot, notes.loaded.edo_rows)
            code = edo_code(part[:, 2], self.edo_first, channels_of(part[:, 4], self.use10), self.drums)
            return list(zip(part[:, 0].tolist(), part[:, 1].tolist(), code.tolist(), part[:, 3].tolist()))
        slot = part[:, 4]
        ch = channels_of(slot, self.use10)
        if self.ports:
            ch = ch | ports_of(slot, self.use10, self.ports) << 24
        return list(zip(part[:, 0].tolist(), part[:, 1].tolist(), (ch | part[:, 2] << 8).tolist(),
                        part[:, 3].tolist()))


RPN = (101, 100, 6, 38)  # (the CCs that set the bend range: sent in their order, never thinned out)
# RPN / NRPN steps (select, data, data +1 / -1): caught up in the file's order, never thinned out (an NRPN's data
# went on as a bend range once the selections were sent ahead of it, hunt 2026-11-13)
STEPS = RPN + (99, 98, 96, 97)
# what a Hz bass's CC lines are put back to on a channel when playing stops (hz_settings.CC_START: where players
# start them, user: nothing left on the channel), the bend range back to 2 keys
CC_RESET = [(CC_NUMBER[n], CC_START[n]) for n in CC_NUMBER]
# + a loaded MIDI's in 31-EDO (hunt 2026-11-13: "reset controllers" leaves reverb, chorus, the sound controllers
# and portamento time as the file set them): modulation, portamento time / switch, pedals, sound controllers,
# portamento control, reverb, chorus back to where players start them
CC_RESET += [(1, 0), (5, 0), (65, 0), (66, 0), (67, 0), (71, 64), (72, 64), (73, 64), (75, 64), (76, 64), (77, 64),
             (78, 64), (84, 0), (91, 40), (93, 0)]
RANGE_RESET = [(101, 0), (100, 0), (6, 2), (38, 0), (101, 127), (100, 127)]


def cc_list(messages, use10, ports=0):
    """{slot: [(tick, status, data 1, data 2)]} (hz_cc.slot_events) -> [(tick, message)] in time order, each a short
    MIDI message on its slot's channel (as _Ons.batch / slot_track_channel; ports = the synth's ports: + its port
    << 24)."""
    out = []
    for slot, events in messages.items():
        ch = int(channels_of(slot, use10))
        if ports:  # (the port its notes are on: _Ons.batch)
            ch |= int(ports_of(slot, use10, ports)) << 24
        out += [(e[0], e[1] | ch | e[2] << 8 | e[3] << 16) for e in events
                if e[1] is not None]  # (a pasted Domino event without a MIDI message: none)
    out.sort(key=lambda e: e[0])
    return out


# what a reset all controllers (CC 121) puts back, as messages on channel 1: modulation, expression, pedals, bend, pressure
RESET_BACK = (0xB0 | 1 << 8, 0xB0 | 11 << 8 | 127 << 16, *(0xB0 | n << 8 for n in (64, 65, 66, 67)), 0xE0 | 64 << 16, 0xD0)


def cc_before(ccs, tick):
    """The messages of ccs (cc_list) before tick a player starting there sends first: each CC's and the pitch
    bend's last value on each channel (RPN / NRPN steps all), IN THE ORDER THEY CAME (a bank select stays before its
    program, an NRPN's data after its selection: hunt 2026-11-13). Sounds / notes off, reset controllers and the
    mode messages (CC 120-127) are one-off: only heard when the line passes them (an edit while playing sent a
    file's "all notes off" again and cut what sounded, hunt 2026-11-13). But a reset controllers (CC 121) puts what it
    resets back to where a channel starts here too: a fade-out, pedal or bend before it came back (hunt 2026-12-24)."""
    last, out = {}, []

    def key(m):  # (its port + channel + kind)
        return m & (0xFF007FFF if m & 0xF0 == 0xB0 else 0xFF0000FF)
    for i, (t, m) in enumerate(ccs):
        if t >= tick:
            break
        kind = m & 0xF0
        if kind == 0xB0:
            n = (m >> 8) & 0x7F
            if n == 121:
                for r in RESET_BACK:
                    r |= m & 0xFF00000F
                    if key(r) in last:
                        last[key(r)] = (i, r)
            if n >= 120 or n == 84:  # (84 = the key the NEXT note glides from: the note it was for took it)
                continue
            if n in STEPS:
                out.append((i, m))
                continue
        last[key(m)] = (i, m)
    out += last.values()
    out.sort()
    return [m for _, m in out]


class CcState:
    """Right-drag listening's controllers (user 2026-12-19): each row's (channel's) last CC value (0-119),
    instrument, pitch bend (14 bits) and channel pressure at or before a tick, like Play's catch-up (cc_before),
    from messages in tick order. Snapshots every SNAP events keep a look-up quick over a loaded MIDI's millions.
    Rows: channels 0-15 + DRUMS (Built-in BASSMIDI's drum channel, filled by the caller). The RPN / NRPN steps
    (STEPS) are followed per channel as a synth does: only data meant for the bend range (RPN 0 0 selected) counts,
    kept as RANGE (semitones) / RANGE_C (cents); other settings' data left out (hunt 2026-12-19: a file setting 12
    with CC 6 alone was heard at 2, a value meant for another setting was taken as the range)."""
    SNAP = 4096
    PROGRAM, BEND, PRESSURE, RANGE, RANGE_C, COLS = 128, 129, 130, 131, 132, 133
    DRUMS, ROWS = 16, 17

    def __init__(self, ticks, codes):
        """codes = status | channel | data 1 << 8 | data 2 << 16."""
        code = np.asarray(codes, np.int64).reshape(-1)
        st, d1, d2 = code & 0xF0, code >> 8 & 127, code >> 16 & 127
        kind = np.select([(st == 0xB0) & (d1 < 120), st == 0xC0, st == 0xE0, st == 0xD0],
                         [d1, self.PROGRAM, self.BEND, self.PRESSURE], -1)  # (120-127: one-off, never caught up)
        kind[(st == 0xB0) & (d1 == 84)] = -1  # (the next note's glide: spent by it, as in cc_before)
        steps = np.flatnonzero((st == 0xB0) & np.isin(d1, STEPS))
        if len(steps):
            kind[steps] = -1
            sel = {}  # channel -> (RPN MSB, LSB), None = an NRPN picked
            for i, c, n, v in zip(steps.tolist(), (code[steps] & 15).tolist(), d1[steps].tolist(),
                                  d2[steps].tolist()):
                if n in (101, 100):
                    was = sel.get(c) or (127, 127)
                    sel[c] = (v, was[1]) if n == 101 else (was[0], v)
                elif n in (99, 98):
                    sel[c] = None
                elif n in (6, 38) and sel.get(c) == (0, 0):  # (+1 / -1 steps (96 / 97): left out)
                    kind[i] = self.RANGE if n == 6 else self.RANGE_C
        t = np.asarray(ticks, np.int64).reshape(-1)
        reset = np.flatnonzero((st == 0xB0) & (d1 == 121))
        if len(reset):  # (a reset all controllers puts back what it resets, as cc_before: hunt 2026-12-24)
            back = np.array(RESET_BACK, np.int64)
            n = np.ones(len(code), np.int64)
            n[reset] = len(back)
            first = (np.cumsum(n) - n)[reset]
            t, code, st, d1, d2, kind = (np.repeat(a, n) for a in (t, code, st, d1, d2, kind))
            at = (first[:, None] + np.arange(len(back))).ravel()
            b = np.tile(back, len(reset))
            st[at], d1[at], d2[at] = b & 0xF0, b >> 8 & 127, b >> 16 & 127
            kind[at] = np.where(st[at] == 0xB0, d1[at], np.where(st[at] == 0xE0, self.BEND, self.PRESSURE))
        keep = kind >= 0
        self.t = t[keep]
        self.key = ((code & 15) * self.COLS + kind)[keep]
        self.val = np.where(st == 0xB0, d2, np.where(st == 0xE0, d1 | d2 << 7, d1))[keep].astype(np.int32)
        size = self.ROWS * self.COLS
        m = len(self.t) // self.SNAP
        self.snap_v = np.full((m + 1, size), -1, np.int32)
        self.snap_t = np.full((m + 1, size), -1, np.int64)
        for j in range(1, m + 1):
            self.snap_v[j], self.snap_t[j] = self.snap_v[j - 1], self.snap_t[j - 1]
            self._apply(self.snap_v[j], self.snap_t[j], (j - 1) * self.SNAP, j * self.SNAP)

    def __len__(self):
        return len(self.t)

    def _apply(self, v, t, a, b):
        if b <= a:
            return
        u, first = np.unique(self.key[a:b][::-1], return_index=True)
        at = b - 1 - first  # (each one's last)
        v[u], t[u] = self.val[at], self.t[at]

    def at(self, tick):
        """(values, ticks set) of every row x kind at tick (-1 = none yet), rows x COLS each."""
        i = int(np.searchsorted(self.t, tick, "right"))
        j = i // self.SNAP
        v, t = self.snap_v[j].copy(), self.snap_t[j].copy()
        self._apply(v, t, j * self.SNAP, i)
        return v.reshape(self.ROWS, self.COLS), t.reshape(self.ROWS, self.COLS)


# where right-drag listening puts a controller back (none before the mouse / the drag let go): as players start
# them (CC_RESET, play_loaded.START), banks 0; others are left as they are
SCRUB_START = {0: 0, 32: 0, 2: 0, 4: 0, 7: 100, 8: 64, 10: 64, 11: 127, 64: 0, 68: 0, 69: 0, 74: 64, 79: 64, 94: 0,
               95: 0, **dict(CC_RESET)}
_SCRUB_ORDER = [0, 32] + [k for k in range(120) if k not in (0, 32) + STEPS]


def control_messages(ch, now, was):
    """The messages taking a channel's controllers from was to now (CcState.at rows; -1 = none: put back, SCRUB_START)
    in a safe order: banks, the CCs, the bend range as one whole setting (picked, semitones, cents, unpicked; none
    = 2 keys), then the instrument (after its bank), bend, pressure. ch = the channel part of a message (Built-in's
    drum channel: LIVE_DRUMS_CODE)."""
    changed = now != was
    if changed[[0, 32]].any():  # (a bank takes effect with the next program change)
        changed[CcState.PROGRAM] = True
    out = []
    for k in _SCRUB_ORDER:
        if not changed[k]:
            continue
        v = int(now[k]) if now[k] >= 0 else SCRUB_START.get(k)
        if v is not None:
            out.append(0xB0 | ch | k << 8 | v << 16)
    if changed[[CcState.RANGE, CcState.RANGE_C]].any():
        semi = int(now[CcState.RANGE]) if now[CcState.RANGE] >= 0 else 2
        cents = max(0, int(now[CcState.RANGE_C]))
        out += [0xB0 | ch | n << 8 | v << 16 for n, v in ((101, 0), (100, 0), (6, semi), (38, cents), (101, 127),
                                                           (100, 127))]
    if changed[CcState.PROGRAM] and (now[CcState.PROGRAM] >= 0 or was[CcState.PROGRAM] >= 0):
        out.append(0xC0 | ch | max(0, int(now[CcState.PROGRAM])) << 8)
    if changed[CcState.BEND]:
        b = int(now[CcState.BEND]) if now[CcState.BEND] >= 0 else 8192
        out.append(0xE0 | ch | (b & 127) << 8 | (b >> 7) << 16)
    if changed[CcState.PRESSURE]:
        out.append(0xD0 | ch | max(0, int(now[CcState.PRESSURE])) << 8)
    return out


def _cc_kind(m):
    """(channel, CC number / "bend") of a message cc_list made, for Player.stop's putting back; None: one of the
    bend range's (put back with the pitch bend)."""
    ch = m & 0xFF00000F  # (with its port)
    if m & 0xF0 == 0xE0:
        return ch, "bend"
    if m & 0xF0 in (0xC0, 0xD0):  # (a loaded MIDI's in 31-EDO: back to the piano, no pressure)
        return ch, "program" if m & 0xF0 == 0xC0 else "pressure"
    if m & 0xF0 == 0xA0:
        return ch, None
    n = (m >> 8) & 0x7F
    if n in dict(CC_RESET):
        return ch, n
    # (any other controller, a loaded MIDI's in 31-EDO: all controllers reset + sustain let go, no pedal left down)
    return (ch, None) if n in RPN or n in (0, 32) or n >= 120 else (ch, "ctl")


def cc_reset(kinds):
    """The messages putting (channel, CC number / "bend") kinds (_cc_kind's) back to where players start them."""
    out = []
    for ch, kind in sorted(kinds, key=str):
        if kind == "bend":
            out.append(0xE0 | ch | 64 << 16)
            out += [0xB0 | ch | n << 8 | v << 16 for n, v in RANGE_RESET]
        elif kind == "program":  # (bank 0, program 0: the piano Spiderweb's own notes play)
            out += [0xB0 | ch, 0xB0 | ch | 32 << 8, 0xC0 | ch]
        elif kind == "pressure":
            out.append(0xD0 | ch)
        elif kind == "ctl":
            out += [0xB0 | ch | 121 << 8, 0xB0 | ch | 64 << 8]
        elif kind is not None:
            out.append(0xB0 | ch | kind << 8 | dict(CC_RESET)[kind] << 16)
    return out


# (song seconds past which a TimeMap counts from an origin near where it plays, see TimeMap; 2^30 s = 34 years,
# where a decimal second is still exact to ~0.0001 frame)
FAR_S = float(1 << 30)


def _whole(us):
    """Microseconds a beat (ints, or floats: a speed's u / v) as whole numbers over one shared power of two:
    (numerators, the power). Exact: a float is a whole number over a power of two."""
    if all(type(u) is int for u in us):
        return list(us), 0
    pairs = [(u, 1) if type(u) is int else float(u).as_integer_ratio() for u in us]
    p = max(d.bit_length() - 1 for _, d in pairs)
    return [n << (p - (d.bit_length() - 1)) for n, d in pairs], p


_EXACT_FLOAT = 1 << 53


def _sums(ticks, whole):
    """[0, span x microseconds summed ...] in whole numbers: NumPy when every sum fits a decimal exactly (normal
    songs; 200 k tempo changes summed one by one took ~60 ms), else Python's unbounded ints (huge-tick songs)."""
    n = len(ticks)
    if n > 64 and all(type(t) is int for t in (ticks[0], ticks[-1])):
        try:
            tk = np.asarray(ticks, np.int64)
            wh = np.asarray(whole, np.int64)
        except (OverflowError, TypeError, ValueError):
            tk = wh = None
        if tk is not None and tk.dtype == np.int64 and wh.dtype == np.int64 and int(tk[-1]) - int(tk[0]) < _EXACT_FLOAT:
            dt = np.diff(tk)
            # (the whole sum as a decimal first: under 2^52 = every partial sum fits, each product too)
            if float(np.dot(dt.astype(np.float64), wh[:-1].astype(np.float64))) < _EXACT_FLOAT / 2:
                out = np.zeros(n, np.int64)
                np.cumsum(dt * wh[:-1], out=out[1:])
                return out.tolist()
    from itertools import accumulate
    from operator import mul, sub
    return list(accumulate(map(mul, map(sub, ticks[1:], ticks[:-1]), whole), initial=0))


def _quick(ppq, changes, v):
    """(ticks, whole us, sums, seconds a tick) as lists in one NumPy pass, when every tick and us is a whole number
    and the sums fit a decimal exactly (normal songs with many tempo changes); None = the plain way."""
    if len(changes) <= 64:
        return None
    try:
        a = np.asarray(changes)
    except (OverflowError, ValueError):
        return None
    if a.ndim != 2 or a.dtype.kind not in "iu" or a.dtype.itemsize > 8:
        return None
    tk, us = a[:, 0].astype(np.int64), a[:, 1].astype(np.int64)
    dt = np.diff(tk)
    if int(tk[-1]) - int(tk[0]) >= _EXACT_FLOAT or \
            float(np.dot(dt.astype(np.float64), us[:-1].astype(np.float64))) >= _EXACT_FLOAT / 2:
        return None
    sums = np.zeros(len(tk), np.int64)
    np.cumsum(dt * us[:-1], out=sums[1:])
    spt = us / 1e6 / ppq
    return tk.tolist(), us.tolist(), sums.tolist(), (spt / v if v != 1.0 else spt).tolist()


def _secs(sums, den, v):
    """Each whole-number sum in seconds (divided once; a speed v divides once more)."""
    if len(sums) > 64 and den < _EXACT_FLOAT and max(sums[-1], -sums[0]) < _EXACT_FLOAT \
            and min(sums[0], sums[-1]) > -_EXACT_FLOAT:
        out = np.asarray(sums, np.float64) / den  # (exact sums as decimals: one rounding, the same as int / int)
        return (out / v if v != 1.0 else out).tolist()
    return [s / den / v for s in sums] if v != 1.0 else [s / den for s in sums]


class TimeMap:
    """Seconds into the song at each tick, from tempo changes [(tick, microseconds a beat)] (tick 0 first): one BPM
    is one change; the Tempo pane's line = tempo_file.heard_tempo.
    EXACT FAR OUT (huge-tick MIDIs): the sums are whole numbers (tick span x microseconds), each change's seconds
    rounded once. A song whose seconds at `near` (a tick, e.g. the play start) pass FAR_S counts its seconds from
    the ORIGIN tick `near` instead of tick 0 (self.origin; a change put there), so the seconds handed to the players
    and loops stay small and exact (decimals from tick 0 drifted ~68 ms at 2^52 ticks). Everything else: origin 0,
    the same seconds as ever."""

    def __init__(self, ppq, changes, near=0, back=0.0, speed=1.0):
        """back = seconds before near the origin goes (Rendered ahead: room for pieces made a little earlier).
        speed = the song played that many times as fast (Player.speed: every second / speed)."""
        v = float(speed)
        got = _quick(ppq, changes, v)  # (normal songs: one NumPy pass, the same numbers)
        if got is not None:
            ticks, whole, sums, self.spt = got
            p = 0
        else:
            # (NumPy whole numbers as Python's: theirs overflow past 2^63 in the sums)
            ticks = [int(t) if isinstance(t, np.integer) else t for t, _ in changes]
            us = [int(u) if isinstance(u, np.integer) else u for _, u in changes]
            self.spt = [u / 1e6 / ppq / v for u in us] if v != 1.0 else [u / 1e6 / ppq for u in us]  # s a tick
            whole, p = _whole(us)
            sums = _sums(ticks, whole)  # (tick span x whole microseconds from tick 0, exact)
        den = ppq * 1_000_000 << p
        self.origin = 0
        near = int(near)  # (a whole tick: a beat x PPQ may come with decimals)
        if near > 0:
            i = max(0, bisect.bisect_right(ticks, near) - 1)
            at = sums[i] + (near - ticks[i]) * whole[i]
            # (far out, in played seconds like far_from: the origin at near, a change put there so its run starts
            # at it)
            if at / den / v > FAR_S:
                if back > 0:  # (the tick `back` seconds earlier: whole numbers again)
                    at = max(0, at - int(back * v * den))  # (played seconds: a speed v stretches them)
                    i = max(0, bisect.bisect_right(sums, at) - 1)
                    near = ticks[i] + (at - sums[i]) // whole[i]
                    at = sums[i] + (near - ticks[i]) * whole[i]
                self.origin = near
                if ticks[i] != near:
                    ticks.insert(i + 1, near)
                    sums.insert(i + 1, at)
                    self.spt.insert(i + 1, self.spt[i])
                    whole.insert(i + 1, whole[i])
                sums = [s - at for s in sums]
        self.ticks = ticks
        self.secs = _secs(sums, den, v)  # (whole numbers divided once: rounded once, exact sums)

    def far_from(self, tick):
        """True when seconds at tick would no longer be exact on this map (before its origin, or more than FAR_S
        from it): a map made with near=tick is needed there (that one never is far from tick). Never on normal
        songs."""
        return tick < self.origin or abs(self.sec(tick)) > FAR_S

    def sec(self, tick):
        i = max(0, bisect.bisect_right(self.ticks, tick) - 1)
        return self.secs[i] + (tick - self.ticks[i]) * self.spt[i]

    def tick(self, sec):
        i = max(0, bisect.bisect_right(self.secs, sec) - 1)
        return self.ticks[i] + (sec - self.secs[i]) / self.spt[i]


class Player:
    """Plays notes on a background thread so the window stays responsive; position() says where it is. The notes
    and tempo can change while it plays (update): it plays on with the new ones from where it is."""

    def __init__(self, out):
        self.out = out
        self.thread = None
        self._stop = threading.Event()
        self._switch = sys.getswitchinterval()
        self.held = {}  # (channel | key << 8) -> how many notes on it are sounding right now
        self.cc_sent = set()  # (channel, CC number or "bend") a Hz bass's CC lines sent a value on: put back at stop
        self.tune = False  # (31-EDO: see start)
        self.edo_first = EDO_FIRST
        self.edo_drums = None  # (31-EDO: channel 10's drum channel, see start)
        self.shared = False  # (set before start: overlapping notes may share a channel, a key sounds until its last)
        self.along = False  # (set before start: a loaded MIDI plays along, its feeder re-times Kestrel's pushes)
        self.ports = False  # (see start)
        self.cc_again = False  # (set by a loaded MIDI's feeder: LoadedPlayer._jumped)
        self._clock = None
        self.map = None  # the tempo as a TimeMap (start; None until the first start), slowed down by speed
        self.speed = 1.0  # (13f: under 1 = the song plays that much slower, every tempo's beat longer; set_speed)
        self._speed_wanted = None  # (Kestrel alone: a speed the playing thread takes up, _take_speed)
        self._tempo_wanted = None  # (Kestrel alone: a tempo (bpm, tempo) the playing thread takes up, _take_tempo)
        self.device_stuck = False  # (Stop found the playing thread stuck in a send: the out was let go, see stop)
        self._tempo = (120, None)  # (bpm, tempo) as handed over, before the speed
        self._swap = None  # new notes ready for the playing thread (_Ons)
        self._wanted = None  # new notes waiting to be put in order (notes, use10)
        self._sorting = False  # a thread is putting them in order (cleared by it under _lock as it ends)
        self._lock = threading.Lock()
        self._clock_lock = threading.Lock()  # (_kestrel_wait vs the window's tempo / note changes moving the clock)
        self._gen = 0  # one for each start (a sort left from an earlier play is thrown away)
        self.ready = None  # a threading.Event the line waits for before it starts (play_loaded.LoadedPlayer.ready)
        # (seconds the line stands at its start once it may go: a loaded MIDI on Built-in BASSMIDI's synths sends each
        # note synth.GROUP_BUFFER ahead, so the notes right at the start get that head start too; they came ~30 ms
        # late, the next note sounded too soon: user 2026-11-18, measured by recording both starts)
        self.head = 0.0
        # (seconds early each message goes out, no stamp: the own shapes in the loaded MIDI's group (MidiOut.route)
        # are heard GROUP_BUFFER later, as the feeder's notes, so they're sent that far ahead like those; hunt 11-30)
        self.early = 0.0
        self.notes_ver = 0  # (+1 each time other notes are handed over: Kestrel's remembered note limits start over)
        self._notes_of = None
        self._fanned = None  # (31-EDO: (the cc list handed over, its channels, it fanned to the groups), _edo_cc)

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, notes, ppq, bpm, start_beat, stop_beat, use10=False, cc=(), ports=0, tempo=None):
        """Play from start_beat until stop_beat (notes: rendered [start, end, pitch, vel, slot, ...] in ticks, never
        changed in place; use10: the slots use channel 10 too, engine.slot_track_channel; cc = other MIDI messages,
        cc_list: the values before start_beat are sent first; ports: the synth's ports, each slot on its port's
        channels (engine.slot_ports; Built-in BASSMIDI only, synth.LIVE_PORTS). 31-EDO: each cc on every channel of
        its colour's group (edo_fan). tempo = [(tick, us)] tempo changes instead of the one bpm (the Tempo pane's)."""
        self.ports = 0 if self.out.tuned else ports
        self.stop()
        self._new_notes(notes)
        self.ppq, self.start_beat, self.stop_beat = ppq, start_beat, stop_beat
        self.tune = self.out.tuned  # (31-EDO: kept until the next start, so note-offs match their note-ons)
        self.edo_first = getattr(self.out, "edo_first", EDO_FIRST)  # (outs without 31-EDO: the usual)
        self.edo_drums = getattr(self.out, "drum_code", None) if self.tune else None
        self.speed, self._speed_wanted, self._tempo_wanted = 1.0, None, None
        self.map = self._time_map(bpm, tempo)
        self._clock = None  # (the line waits at the start while the notes are put in order)
        self._gen += 1
        self._swap = self._wanted = None
        self._stop = stop = threading.Event()  # (its own: a thread Stop didn't wait for never wakes up again)
        stop.sending = False  # (the thread is inside a send to the device: Stop's check for a device not answering)
        sys.setswitchinterval(0.001)  # hand the thread the processor quickly while the window redraws
        self.thread = threading.Thread(target=self._run, args=(notes, use10, self._edo_cc(cc), stop), daemon=True)
        self.thread.start()
        from files import errors
        errors.note("playing", "yes")  # (the next start's crash message: was it playing?)

    def update(self, notes, bpm, stop_beat, use10=False, cc=(), ports=0, tempo=None):
        """The notes / tempo changed while playing (same PPQ): play on with them. Notes already sounding end where
        they end NOW (deleted = at once, shortened = at the new end; hunt 2026-10-28); new notes starting before the
        line aren't played (like a start from the line)."""
        if not self.running:
            return
        self._new_notes(notes)
        self.ports = 0 if self.tune else ports
        self.stop_beat = stop_beat
        new = self._time_map(bpm, tempo)
        with self._clock_lock:
            clock = self._clock
            if clock is not None:  # (the same spot in the song now, at the new speed)
                now = time.perf_counter()
                t, sec, old = clock
                self._clock = (now, new.sec(old.tick(sec + now - t)), new)
        self.map = new
        with self._lock:  # (a thread just ending would miss these notes: it says it's done under the same lock)
            self._wanted = (self._gen, notes, use10, self._edo_cc(cc))
            if not self._sorting:
                self._sorting = True
                threading.Thread(target=self._sort, daemon=True).start()

    def _edo_cc(self, cc):
        """cc as played: 31-EDO = each message on every channel of its colour's group (edo_fan), else as it is."""
        if not self.tune or not cc:
            return cc
        # (the same list as last time = the same fanned one: a loaded MIDI's millions of controllers in 31-EDO were
        # fanned again at every Play and every edit while playing, ~2 s; hunt 2026-11-13)
        key = (self.edo_first, self.edo_drums)
        got = self._fanned
        if got is not None and got[0] is cc and got[1] == key:
            return got[2]
        out = [(t, m2) for t, m in cc for m2 in edo_fan(m, self.edo_first, self.edo_drums)]
        self._fanned = (cc, key, out)
        return out

    def _new_notes(self, notes):
        """notes_ver goes up when these notes aren't the ones handed over last (the same array = unchanged). Held
        weakly: the same array can only come again while someone else keeps it, and after Stop the player held a
        big loaded MIDI's 31-EDO rows (~190 MB at 4 M notes) for nothing."""
        old = self._notes_of() if self._notes_of is not None else None
        if notes is not old:
            try:
                self._notes_of = weakref.ref(notes)
            except TypeError:  # (a list: kept as it is)
                self._notes_of = lambda kept=notes: kept
            self.notes_ver += 1

    def _time_map(self, bpm, tempo):
        """The TimeMap played: the tempo handed over (kept for set_speed), each beat 1 / speed as long."""
        self._tempo = (bpm, tempo)
        v = self.speed
        # (near = where this play started: far into a huge-tick song the seconds count from there, TimeMap; the same
        # tick for every map of one play, so a later map's seconds line up with the clock's)
        return TimeMap(self.ppq, tempo or [(0, 60_000_000 / bpm)], near=self.start_beat * self.ppq, speed=v)

    def set_speed(self, v):
        """13f: play on from the same spot at v times the song's speed (1 = as written), the pitch unchanged. Goes
        the way of a tempo change while playing (Kestrel: what was sent ahead sent again at the new speed). Kestrel
        playing own shapes alone: done by the playing thread (hunt 2026-10-29: Kestrel's take-back waits for its next
        block, longest while overloaded, and the window waited with it)."""
        if v == (self._speed_wanted if self._speed_wanted is not None else self.speed):
            return
        if self.running and getattr(self.out, "name", None) == KESTREL and not self.along:
            self._speed_wanted = v
            return
        self._speed_wanted = None
        self.speed = v
        if self.running:
            self.set_tempo(*self._tempo)

    def _take_speed(self, stop=None):
        """(the playing thread) A speed asked for by set_speed, now. stop = this run's own Event: a thread Stop
        didn't wait for leaves what was asked for to the next play and writes nothing of its own."""
        if stop is not None and stop.is_set():
            return
        v, self._speed_wanted = self._speed_wanted, None
        if v is not None and v != self.speed:
            self.speed = v
            self._apply_tempo(*self._tempo, stop=stop)

    def set_tempo(self, bpm, tempo=None):
        """Only the tempo changed while playing: on at the new speed from the same spot, the notes untouched."""
        if not self.running:
            return
        alone = getattr(self.out, "name", None) == KESTREL and not self.along
        if alone and threading.current_thread() is not self.thread:
            # (Kestrel alone: its take-back can wait up to a second, so the playing thread does it, like a speed)
            self._tempo = (bpm, tempo)
            self._tempo_wanted = (bpm, tempo)
            return
        self._apply_tempo(bpm, tempo)

    def _take_tempo(self, stop=None):
        """(the playing thread) A tempo asked for by set_tempo, now (stop: see _take_speed)."""
        if stop is not None and stop.is_set():
            return
        w, self._tempo_wanted = self._tempo_wanted, None
        if w is not None:
            self._apply_tempo(*w, stop=stop)

    def _apply_tempo(self, bpm, tempo, stop=None):
        """stop = the run's own Event when the playing thread does this: Kestrel's take-back is slow, and a Stop +
        new Play may have come meanwhile: then nothing is written (the clock and map are the new play's)."""
        new = self._time_map(bpm, tempo)
        with self._clock_lock:
            clock = self._clock
            if clock is not None:
                now = time.perf_counter()
                t, sec, old = clock
                k = self.out.handle if getattr(self.out, "name", None) == KESTREL and not self.along else None
                # (alone: the loaded MIDI's feeder does this when one plays along, play_loaded._retime)
                if k is None:
                    self._clock = (now, new.sec(old.tick(sec + now - t)), new)
                else:
                    done = self._kestrel_retime(k, clock, new, stop)
                    if done is None:
                        return  # (Stop came meanwhile)
                    if not done:
                        self._clock = (now, new.sec(old.tick(sec + now - t)), new)
        if stop is not None and stop.is_set():
            return
        self.map = new

    def follow(self, sec):
        """(Rendered ahead) The play line to song second sec now: it goes on from there (the heard sound leads)."""
        with self._clock_lock:
            if self._clock is not None and self.map is not None:
                self._clock = (time.perf_counter(), sec, self.map)

    def kestrel_wait(self, k):
        """Kestrel fell behind (handed out silence while it caught up, so all later sound comes later): the play line
        waits as long, so it stays with the sound (13e, always on; Built-in BASSMIDI never falls behind). k = the
        KestrelOut; called by the thread that sends to it (the loaded MIDI's feeder when one plays along)."""
        with self._clock_lock:
            d = k.waited()
            clock = self._clock
            if d and clock is not None:
                self._clock = (clock[0] + d, clock[1], clock[2])

    def _kestrel_retime(self, k, clock, new, stop=None):
        """Kestrel (own shapes alone): what was sent ahead at the old tempo taken back from a couple of blocks on
        and sent again at the new one; the new tempo starts exactly where the sound made at the old one ends, the
        clock set to match (as play_loaded._retime; hunt 2026-10-28: ~0.2 s at the old speed, a note rang on)."""
        from files.kestrel import RATE
        B = k.k.block
        at = k.k.cut((k.k.stats()["rendered"] // B + 2) * B)
        if stop is not None and stop.is_set():
            return None  # (stopped while it waited: the new play's clock is not ours to move)
        if at is None:  # (no answer: on as before, the clock alone)
            return False
        t, sec, old = clock
        base = k._f0 + (t - sec - k._t0) * RATE  # (frame of song second 0 at the old tempo)
        anchor = at - new.sec(old.tick((at - base) / RATE)) * RATE
        k.retime(at, lambda f: round(anchor + new.sec(old.tick((f - base) / RATE)) * RATE))
        self._clock = (k._t0 + (anchor - k._f0) / RATE, 0.0, new)
        return True

    def _sort(self):
        while True:
            with self._lock:
                if self._wanted is None:
                    self._sorting = False
                    return
                (gen, notes, use10, cc), self._wanted = self._wanted, None
            ons = _Ons(notes, self.start_beat * self.ppq, self.stop_beat * self.ppq, use10, self.tune, self.ports,
                       self.edo_first, self.edo_drums)
            if self._wanted is None and gen == self._gen:  # (changed again meanwhile: those first)
                self._swap = (ons, cc)

    def position(self):
        """Current beat."""
        clock = self._clock
        if clock is None:
            return self.start_beat
        t, sec, tmap = clock
        return min(self.stop_beat, tmap.tick(sec + max(0.0, time.perf_counter() - t)) / self.ppq)

    def _run(self, notes, use10, ccs=(), stop=None):
        clock, sleep = time.perf_counter, time.sleep
        stop = stop or self._stop  # (this run's own: Stop may not have waited for it)
        out = self.out
        send = out.send
        # (Kestrel: each message sent `lead` seconds early, stamped with when it sounds: exact times, whole blocks)
        lead = getattr(out, "lead", 0)
        send_at = out.send_at if lead else None

        # (nothing goes to the device once Stop was pressed, whatever this thread is doing: Stop may have gone on
        # without it, sent its own note-offs and let a new Play start; stop.sending = "inside a send", for Stop)
        # (True when it went out: a skipped note-off leaves the note in `held`, so Stop's own note-offs cover it)
        def emit(m, when, length=None):
            stop.sending = True
            if stop.is_set():
                stop.sending = False
                return False
            try:
                if lead:
                    send_at(m, when, length)
                else:
                    send(m)
            finally:
                stop.sending = False
            return True

        if lead:
            flush = out.flush
        else:
            def flush():
                pass
        if lead:
            raw_flush = flush

            def flush():  # (a hung Kestrel inside flush counts as "inside a send" for Stop too)
                stop.sending = True
                try:
                    raw_flush()
                finally:
                    stop.sending = False
        t0 = self.start_beat * self.ppq
        tune = self.tune
        # (Kestrel ends one note per note-off, oldest first: every note gets its own, else the later one rang on, hunt
        # 2026-10-28; BASSMIDI ends every note of the key at one)
        shared = (tune or self.shared) and getattr(out, "name", None) != KESTREL
        self.one_sound = shared  # (Stop: one note-off ends a key, hunt 2026-11-07)
        ons = _Ons(notes, t0, self.stop_beat * self.ppq, use10, tune, self.ports, self.edo_first, self.edo_drums)
        del notes
        if stop.is_set():  # (Stop right after Play: the sort was all it waited for before; now it never does)
            return
        ready = self.ready  # (a loaded MIDI playing along: the line waits until its first notes are read)
        while ready is not None and not ready.wait(0.01):
            if stop.is_set():
                return
        # (Maestro sends ahead too, with nothing of Kestrel's; no handle: nothing open, like MidiOut's own checks)
        kestrel = getattr(out, "name", None) == KESTREL and getattr(out, "handle", None) is not None
        if kestrel:
            out.handle.resync()
        # (Kestrel falling behind = the line waits: here when alone, else the loaded MIDI's feeder does it)
        behind = out.handle if kestrel and not self.along else None
        # (the CC lines' values where it starts, worked out BEFORE the line's clock starts: a loaded MIDI's millions of
        # controllers in 31-EDO took ~1 s here and the first notes came too late to play, hunt 2026-11-13)
        first = cc_before(ccs, t0)
        j = bisect.bisect_left(ccs, (t0,)) if ccs else 0
        if stop.is_set():
            return
        # (Kestrel: the line starts `lead` from now, so the first notes are sent ahead too)
        self._clock = (clock() + lead + self.head, self.map.sec(t0), self.map)
        ahead = lead or self.early  # (read after the wait: the loaded MIDI's group is made before its gate opens)
        held = self.held = {}
        sent = self.cc_sent = set()
        for m in first:
            sent.add(_cc_kind(m))  # (before the send: Stop puts it back even when the send was cut short)
            if not emit(m, self._clock[0]):
                return
        del first
        offs = []  # (end tick, channel | key << 8) of the notes sounding
        batch, k, i = [], 0, 0
        done = t0 - 1  # the last tick played
        ons_at = [done, 0]  # (the tick of the last note-on handled, how many on it so far)
        def pace():
            """Kestrel alone: the line waits where it fell behind (13e); a tempo / speed asked for is taken up (13f)."""
            self.kestrel_wait(behind)
            if self._tempo_wanted is not None:
                self._take_tempo(stop)
            if self._speed_wanted is not None:
                self._take_speed(stop)
        # (asked when about to sleep, and every PACE_EVERY messages in a burst that never sleeps: asked at every
        # message it cost dense own shapes most of their notes, hunt 2026-10-29)
        busy = 0
        while True:
            if stop.is_set():
                return
            if behind is not None:
                busy += 1
                if busy >= PACE_EVERY:
                    busy = 0
                    pace()
            if self.cc_again:  # (a loaded MIDI's jump put every channel back: the CC lines' values here sent again)
                self.cc_again = False
                t_now, sec_now, tmap = self._clock
                for m in cc_before(ccs, done + 1):
                    if not emit(m, t_now + tmap.sec(done) - sec_now):
                        return
            if self._swap is not None:
                was, was_ports = ccs, ons.ports
                (ons, ccs), self._swap = self._swap, None
                # (on from the notes of the tick it's on that weren't sent yet, not the next tick: a big chord
                # mid-way keeps its other notes)
                i = ons.first_after(done)
                if ons_at[0] == done:
                    i = min(i, ons.first_after(done - 1) + ons_at[1])
                batch, k = [], 0
                # (notes sounding now: let go where they end NOW, a deleted one at once, a shortened one at its new
                # end; they rang on to their old ends: "what you see is what you hear", hunt 2026-10-28)
                # (the ports changed (Built-in: the first CC line came or the last went): every note's key moved, so
                # sounding ones ring to the ends they had; matched by key they'd all count as deleted and stop, audit
                # 2026-12-06 row 7)
                if held and ons.ports == was_ports:
                    now_ends = ons.sounding(done)
                    t_now, sec_now, tmap = self._clock
                    when = t_now + tmap.sec(done) - sec_now
                    offs.clear()
                    for key, n in list(held.items()):
                        ends = now_ends.get(key, [])[:n]
                        gone = n - len(ends)
                        if gone and (not shared or not ends):
                            for _ in range(1 if shared else gone):
                                if not emit(0x80 | key, when):
                                    return  # (Stop: this note stays in `held`, Stop lets it go)
                        if ends:
                            held[key] = len(ends)
                            offs.extend((e, key) for e in ends)
                        else:
                            del held[key]
                    heapq.heapify(offs)
                if ccs is was:  # (the same messages: nothing to send again, j stays; a loaded MIDI's millions in
                    continue    # 31-EDO took ~2 s here at every edit and notes came too late, hunt 2026-11-13)
                j = bisect.bisect_left(ccs, (done + 1,)) if ccs else 0
                # (the CC lines changed: each channel's values where it is now, heard at once; channels the lines
                # no longer use put back, so nothing is left on them for what plays there)
                now = cc_before(ccs, done + 1)
                kinds = {_cc_kind(m) for _, m in ccs}
                kinds |= {(ch, None) for ch, kind in kinds if kind == "bend"}
                t_now, sec_now, tmap = self._clock
                when = t_now + tmap.sec(done) - sec_now
                for m in cc_reset({kind for kind in sent - kinds if kind[1] is not None}):
                    if not emit(m, when):
                        return  # (`sent` unchanged: Stop puts them all back)
                sent &= kinds
                for m in now:
                    sent.add(_cc_kind(m))
                    if not emit(m, when):
                        return
            if k == len(batch) and i < len(ons):
                batch, k = ons.batch(i), 0
                i += len(batch)
            on = batch[k] if k < len(batch) else None
            c = ccs[j] if j < len(ccs) else None
            # (on the same tick: note-offs, then the other messages, then note-ons)
            off = bool(offs) and (on is None or offs[0][0] <= on[0]) and (c is None or offs[0][0] <= c[0])
            other = not off and c is not None and (on is None or c[0] <= on[0])
            tick = offs[0][0] if off else c[0] if other else on[0] if on is not None else None
            t_now, sec_now, tmap = self._clock
            t1 = self.stop_beat * self.ppq
            if tick is None or tick >= t1:  # nothing more to play: wait for the end
                wait = t_now + tmap.sec(t1) - sec_now - clock()
                if wait <= 0:
                    return
                flush()
                if behind is not None:
                    pace()
                sleep(min(wait, 0.01))
                continue
            when = t_now + tmap.sec(tick) - sec_now
            wait = when - clock()
            if wait > ahead:
                flush()
                if behind is not None:
                    pace()
                sleep(min(wait - ahead, 0.01))
                continue  # (stopped, new notes or a new tempo meanwhile: looked at again)
            done = tick
            if other:
                sent.add(_cc_kind(c[1]))
                if not emit(c[1], when):
                    return
                j += 1
                continue
            if off:
                key = heapq.heappop(offs)[1]
                n = held.get(key, 0) - 1
                # (31-EDO: every colour's notes on a row share its one channel, so the row sounds until its last
                # note ends, like the colours' own channels do in 12-tone; shapes keeping their colours the same)
                if (n <= 0 or not shared) and not emit(0x80 | key, when):
                    return  # (Stop: the note stays in `held`, Stop lets it go)
                if n > 0:
                    held[key] = n
                else:
                    held.pop(key, None)
                continue
            k += 1
            ons_at = [tick, ons_at[1] + 1] if ons_at[0] == tick else [tick, 1]
            if wait < -0.1:
                continue  # far behind (too many notes at once): skip late notes instead of smearing them
            s, e, key, vel = on
            if shared and held.get(key):
                # (the key sounding already: let go first, ONE sound a key. Every on stacked a voice while the off
                # waited for the last note: rows never quiet piled ~49 k voices and playback froze, 2026-10-31)
                if not emit(0x80 | key, when):
                    return
            # (its length: Kestrel's note budget keeps the longest start of a key, a held note beside spam)
            # (counted before the send: Stop's note-off covers it even when the send is cut short)
            held[key] = held.get(key, 0) + 1
            heapq.heappush(offs, (e, key))
            if not emit(0x90 | key | vel << 16, when, tmap.sec(e) - tmap.sec(s) if lead else None):
                return

    def stop(self):
        if self.thread is not None:
            stop, th = self._stop, self.thread
            stop.set()
            th.join(STOP_WAIT_S)  # (never longer: it may sit in a send the device never answers, or a long sort)
            self.thread = None
            if th.is_alive() and getattr(stop, "sending", False) and \
                    getattr(self.out, "name", None) not in (BUILTIN, AHEAD):
                # (stuck inside a send: the device isn't answering. Nothing more goes to it from here; it's let go on
                # a thread of its own, and the next Play opens it anew. What it sounds can't be put right: it's
                # closed. The thread sends nothing after it wakes up: stop is set)
                self.device_stuck = True
                self.held, self.cc_sent = {}, set()
                self._swap = self._wanted = None
                sys.setswitchinterval(self._switch)
                self.out.close_apart()
                from files import errors
                errors.note("playing", "no")
                return
            getattr(self.out, "cancel", lambda: None)()  # (Kestrel: what was sent ahead goes)
            # ordinary note-offs for what's still sounding, so the synth plays its release (a reset cuts it off);
            # one for each note on a key (overlapping notes there each got a note-on). A channel with very many
            # (Sustain's stacked notes: sustain.py) gets one "all notes off" instead, also a release: one by one, a
            # million held notes kept Stop waiting
            held = dict(self.held)  # (a copy: a thread Stop didn't wait for may still be ending its last step)
            per = {}
            for key, n in held.items():
                ch = key & ~0xFFFF00  # (the channel, with its group in the top byte)
                per[ch] = per.get(ch, 0) + n
            # (channels past 16 take "all notes off" as an event too: synth.Live.send's _EV_CC)
            many = {ch for ch, n in per.items() if n > STACKED}
            # (one sound a key (31-EDO rows, keep colours sharing): one note-off ends it)
            one = getattr(self, "one_sound", False)
            for key, n in held.items():
                if key & ~0xFFFF00 not in many and n > 0:
                    for _ in range(1 if one else n):
                        self.out.send(0x80 | key)
            for ch in many:
                self.out.send(0xB0 | ch | 123 << 8)
            # (a Hz bass's CC lines: every channel they sent a value on gets its start values back, user)
            for m in cc_reset(self.cc_sent):
                self.out.send(m)
            self.cc_sent = set()
            self.held = {}
            self._swap = self._wanted = None
            sys.setswitchinterval(self._switch)
            from files import errors
            errors.note("playing", "no")
