"""Playback through a MIDI-OUT device: Windows' own (winmm.dll via ctypes, nothing to install) or the built-in synth
(BUILTIN, files/synth.py's Live; the only one elsewhere)."""

import contextlib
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
BUILTIN = "Built-in BASSMIDI"  # Saved as a device name, so not translated.
KDMAPI = "OmniMIDI (KDMAPI)"  # Skips Windows' MIDI layers. Saved name.
KESTREL = "Kestrel (GPU, Experimental)"  # GPU synth through files/kestrel.py. Saved name. User 2026-10-27: its name may
# show. User 2026-10-28: 'Experimental' stays, still rough on the heaviest MIDIs.
MAESTRO = "Maestro (API)"  # Maestro's API, the user's own install (files/maestro.py). Saved. User 2026-11-01.
AHEAD = "Rendered ahead"  # Sound rendered ahead of the play line (files/render_ahead.py). Saved. User 2026-11-02.
OLD_NAMES = {"Kestrel (GPU)": KESTREL}
DEFAULT_DEVICE = MAPPER_NAME if WINDOWS and not WINE else BUILTIN  # Wine-like systems often have no MIDI device.
MAPPER = 0xFFFFFFFF

# 31-EDO (user 2026-11-13): row r = step r above C0, on 16 channels from EDO_FIRST (one port, laid out like Kestrel's
# template). Each group of 3 is retuned once (edo_tuning) and takes any notes, bends, CCs and programs (edo_fan).
# Channel 16+ carries its group number in the top byte (synth.Live.send). Channels 16-95 = ports 2-6.
PACE_EVERY = 2048  # Kestrel only: messages sent between checks for falling behind or a new speed (Player._run).
STOP_WAIT_S = 0.25  # How long Stop waits for the playing thread, then goes on without it.
STACKED = 512  # Notes still sounding on a channel at Stop past this get one 'all notes off' (Player.stop).
EDO = 31
EDO_FIRST = 96  # synth.LIVE_PORTS x 16.
# Each step of an octave as (key above C, lane), from Kestrel's edo31.rs.
EDO_STEPS = ((0, 0), (0, 1), (1, 0), (1, 1), (2, 2), (2, 0), (2, 1), (3, 0), (3, 1), (4, 2), (4, 0), (4, 1), (5, 2),
             (5, 0), (5, 1), (6, 0), (6, 1), (7, 2), (7, 0), (7, 1), (8, 0), (8, 1), (9, 2), (9, 0), (9, 1), (10, 0),
             (10, 1), (11, 2), (11, 0), (11, 1), (12, 2))
_EDO_KEYS = np.array([k for k, _ in EDO_STEPS], np.int64)
_EDO_STEP_LANE = np.array([lane for _, lane in EDO_STEPS], np.int64)
# Settings → Sound, user 2026-11-12. C pinned (default): step 0 is the usual C, so A (step 23) sits
# EDO_A_BELOW cents under 440 Hz (~437.6), as other 31-EDO players tune it. "A =" moves every step alike, in the sound
# only: saved MIDIs / Domino copies never change. Its whole keys move the notes, the rest rides on the channels' tuning.
EDO_A_BELOW = 900 - 23 * 1200 / EDO
EDO_A_RANGE = (401.0, 477.0)
EDO_A_DEFAULT = 440.0
edo_shift = 0.0  # Cents added to every 31-EDO step (0 = C pinned); set by set_edo_a.


def edo_shift_for(a_hz):
    """a_hz -> cents every 31-EDO step moves so step 23 sounds at a_hz (None / 0 = none)."""
    return 1200 * math.log2(a_hz / 440) + EDO_A_BELOW if a_hz else 0.0


def set_edo_a(a_hz):
    """Sets the 31-EDO A (None = C pinned). Returns True when it changed."""
    global edo_shift
    new = edo_shift_for(a_hz)
    changed = new != edo_shift
    edo_shift = new
    return changed


def edo_keys_moved(shift=None):
    """Whole keys the 31-EDO notes move for edo_shift (nearest, so the rest is at most 50 cents; that keeps each name
    inside a tuning's +-100); the rest goes to edo_cents."""
    return int(round((edo_shift if shift is None else shift) / 100))


def edo_cents(lane, shift=0.0):
    """lane, shift -> the 12 note names' cents on that lane's channel. Names no step uses get the rest alone."""
    whole = edo_keys_moved(shift)
    rest = shift - 100 * whole
    cents = [rest] * 12
    for s, (key, ln) in enumerate(EDO_STEPS):
        if ln == lane:  # A step moved by whole keys plays under another name; its tuning goes along.
            cents[(key + whole) % 12] = 1200 * s / EDO - 100 * key + rest
    return cents


def edo_tuning(first=EDO_FIRST):
    """first -> [(channel, 12 cents)] for 31-EDO's channels, the tuning picked now included. Drum channel 10 left
    out."""
    lanes = [edo_cents(n, edo_shift) for n in range(3)]
    out = [(first + c, lanes[int(EDO_LANE[c])]) for c in range(16) if c != 9]
    return out + [(first + 16 + n, lanes[n]) for n in range(3)]


def edo_sysex(first=EDO_FIRST):
    """first -> {port: [SysEx events]} for a piece file: edo_tuning as scale/octave messages, one per lane."""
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
    """chans (0-15), 12 cents -> the real-time 2-byte scale/octave SysEx (MTS) as raw bytes."""
    mask = 0
    for c in chans:
        mask |= 1 << (c & 15)
    out = bytearray([0xF0, 0x7F, 0x7F, 0x08, 0x09, (mask >> 14) & 3, (mask >> 7) & 0x7F, mask & 0x7F])
    for c in cents:
        v = max(0, min(16383, int(round(8192 + c * 8192 / 100))))
        out += bytes([v >> 7, v & 0x7F])
    return bytes(out + b"\xf7")


# Kestrel: 31-EDO goes on the top two ports, or the highest two a loaded MIDI leaves free.
EDO_KESTREL = 14 * 16


def edo_ports(used):
    """used (its ports 0-15) -> Kestrel's first 31-EDO channel: the highest free pair of ports, else the top two."""
    for p in range(14, -1, -1):
        if p not in used and p + 1 not in used:
            return p * 16
    return EDO_KESTREL


# User 2026-11-10: pitches as Kestrel 1.4.0 and the 256-key Domino play them. Groups of three: channels 1-3, 4-6, 7-9,
# 11-13, 14-16. Row r on a group's n-th channel = its step above key 0 + 2 x n octaves, on the lane's channel
# (EDO_STEPS). Channel 10: drums as written, or its own group after the 16 when set as piano.
EDO_LANE = np.array([0, 1, 2, 0, 1, 2, 0, 1, 2, 0, 0, 1, 2, 0, 1, 2], np.int64)


def edo_code(rows, first=EDO_FIRST, ch=None, drums=None):
    """rows (NumPy array or int), first, ch, drums -> packed code (channel | key << 8 | group << 24). drums = channel
    10's drum code, None = rows. Keys past 127 = 127."""
    rows = np.asarray(rows, np.int64)
    step = rows % EDO
    key = 12 * (rows // EDO) + _EDO_KEYS[step] + edo_keys_moved()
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
    """msg, first, drums -> the message on every channel of its 31-EDO group (Kestrel's triplet rule, user 2026-11-13).
    Channel 10 goes to the drum channel (True = port 1 channel 10) so volume, pan and kit of a loaded MIDI's drums work;
    None / False = the piano group."""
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
    """Path of OmniMIDI's library or None. Windows: System32 (bitness matches). Linux: the usual places (untested)."""
    if WINDOWS:
        path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OmniMIDI.dll")
        return path if os.path.isfile(path) else None
    if not _found:  # The search starts other programs (~0.1 s): done once.
        import ctypes.util
        _found.append(ctypes.util.find_library("OmniMIDI"))
    return _found[0]


_found = []  # Linux: the search's answer, kept after one search.
_kdmapi = None  # OmniMIDI's library once loaded (at the first open, after our BASS).


def _load_kdmapi():
    """-> OmniMIDI's library with KDMAPI calls set up (raises OSError / AttributeError)."""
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
    """-> MIDI-OUT device names: Windows' default, the built-in synths (always, BASSMIDI works everywhere), other
    programs' ways in when installed (OmniMIDI, Maestro; user 2026-11-01), then Windows' devices."""
    from files import kestrel, maestro
    own = [BUILTIN] + ([KESTREL] if kestrel.available() is None else []) + [AHEAD]
    own += [KDMAPI] if _kdmapi_path() else []
    own += [MAESTRO] if maestro.lib_path() else []
    return [MAPPER_NAME] + own + _winmm_devices() if _winmm else own


def keep_saved(name):
    """name -> True if a saved MIDI out can be picked again (Windows: any; else only if listed)."""
    return bool(_winmm) or OLD_NAMES.get(name, name) in devices()


_maestro_closing = []  # Threads closing a Maestro; the next open waits for them.
_kdmapi_closing = []  # Threads closing OmniMIDI that didn't answer; a reopen waits for them (a late Terminate would
# kill it).
KDMAPI_CLOSE_WAIT_S = 1.5  # How long a reopen waits for them, then says 'still closing'.
MAESTRO_WINDOW_WAIT_S = 0.25  # How long a Maestro opened on the window's thread waits for one still closing.


def close_maestro_apart(handle):
    """handle.close() on its own thread: Maestro's close waits for its settings thread (a freeze)."""
    t = threading.Thread(target=handle.close, daemon=True, name="maestro-close")
    _maestro_closing[:] = [x for x in _maestro_closing if x.is_alive()] + [t]
    t.start()


def maestro_closed(most):
    """most (seconds) -> waits for closing Maestros, at most that long in all."""
    end = time.monotonic() + most
    for t in list(_maestro_closing):
        t.join(max(0.0, end - time.monotonic()))


def make_maestro():
    """-> a MaestroOut, after closing Maestros end (takes ~5 s: loads soundfonts). Raises maestro.MaestroError /
    OSError."""
    from files import maestro
    for t in list(_maestro_closing):
        t.join()
    return maestro.MaestroOut()


class MidiOut:
    """One open MIDI-OUT device, kept until another is picked. handle = winmm's or the synth's Live."""

    def __init__(self, make_live=None, make_kestrel=None):
        self.handle = None
        self.name = None
        self.make_live = make_live  # () -> a started synth.Live (raises SynthError).
        self.make_kestrel = make_kestrel  # () -> a playing kestrel.KestrelOut (raises SynthError).
        self.edo = False  # The project's notes played in 31-EDO (see tuned).
        self.edo_first = EDO_FIRST  # First channel on this out (Kestrel moves it: App.kestrel_parts).
        self.edo_bent = None  # Kestrel: first channel its 31-EDO bends were sent from; None = none sent.
        self.edo_drums = True  # Channel 10 = drums, keys as written; False = rows too (Settings → Sound).
        self.maestro_opening = None  # () -> True while a Maestro opens apart (App.maestro_first).
        self.take_maestro = None  # () -> a MaestroOut (or its error) opened apart; None = none (App.take_maestro).
        # Built-in with a loaded MIDI playing: sends go to LiveGroup.own, so one limiter hears the mix (App.route_to /
        # drop_route).
        self.route = None
        # A Windows device refused a send (unplugged): play stops and says so; the next open reopens it.
        self.failed = False

    @property
    def drum_code(self):
        """-> drum code for channel 10's notes: Built-in's drum channel, else port 1 channel 10 (App.kestrel_parts);
        None = as rows."""
        if not self.edo_drums:
            return None
        if self.name == BUILTIN:
            from files.synth import LIVE_DRUMS_CODE
            return LIVE_DRUMS_CODE
        return 9

    @property
    def tuned(self):
        """True when the piano roll plays 31-EDO now (Built-in BASSMIDI, Kestrel; user 2026-10-29). Kestrel's channels
        get their bends at open and each Play."""
        return self.edo and self.name in (BUILTIN, KESTREL, AHEAD)  # Rendered ahead counts too (its pieces).

    def open(self, name):
        """name -> None when it's ready, else an error message."""
        if self.handle and self.name == name and not self.failed:
            return None
        self.close()
        err = self._open(name)
        from files import errors
        errors.note("MIDI out", name if err is None else f"{name} (couldn't open)")
        return err

    def tune_edo(self, first=None):
        """first (None = keep edo_first, False = only undo): tunes 31-EDO's channels, undoing the earlier ones first."""
        if self.name not in (BUILTIN, KESTREL) or not self.handle:
            return
        new = self.edo_first if first is None else first
        if self.edo_bent is not None and self.edo_bent != new:
            self.handle.tune([(c, [0.0] * 12) for c, _ in edo_tuning(self.edo_bent)])
            self.edo_bent = None
        if new is False:
            return
        self.edo_first = new
        self.handle.tune(edo_tuning(new))  # Sent each time: a restart or reset may have undone them.
        self.edo_bent = new

    @property
    def lead(self):
        """Seconds ahead a player sends (send_at); 0 = now (send)."""
        return self.handle.lead if self.name in (KESTREL, MAESTRO) and self.handle else 0

    def send_at(self, msg, when, length=None):
        """msg, when (perf_counter time), length (note-on, seconds) -> queued to sound then (lead > 0)."""
        self.handle.send_at(msg, when, length)

    def flush(self):
        """Pushes what send_at queued, in whole blocks (lead > 0)."""
        if self.name == KESTREL and self.handle:
            self.handle.flush()

    def cancel(self):
        """Forgets what was sent ahead (its note-offs sound now); Maestro plays it first."""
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
            if self.edo:  # Tune now: listening can start before any Play.
                self.tune_edo()
            return None
        if name == MAESTRO:
            return self._open_maestro()
        if name == AHEAD:  # The usual player runs the play line; files/ahead_play.py makes the sound.
            from files.ahead_play import Sink
            self.handle, self.name = Sink(), name
            return None
        if name == KDMAPI:
            from files.synth import SynthError, load_dlls
            try:
                load_dlls()  # Ours first, as for the Windows devices below.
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
        # Our BASS loads first: a device loading its own BASS by name would silence the preview if it came first.
        from files.synth import SynthError, load_dlls
        try:
            load_dlls()
        except SynthError:
            pass
        h = wintypes.HANDLE()
        err = _winmm.midiOutOpen(ctypes.byref(h), dev, 0, 0, 0)
        if err:  # Wine-like systems: usually no device at all, so 'another program' would mislead.
            return tr("playback.couldn_t_open_no_device" if WINE else "playback.couldn_t_open_windows_error_another",
                      name=name, err=err)
        self.handle, self.name = h, name
        return None

    def _open_maestro(self):
        from files import maestro
        from files.synth import SynthError, load_dlls
        try:
            load_dlls()  # Ours first: Maestro uses this BASS, not a second copy.
        except SynthError:
            pass
        made = self.take_maestro() if self.take_maestro else None  # Opened apart by the window (App.maestro_first).
        if made is None and self.maestro_opening is not None and self.maestro_opening():
            return tr("playback.maestro_still_opening")  # One opening for a Play: never a second engine.
        if made is None and threading.current_thread() is threading.main_thread():
            # Keys / Settings open it on the window's thread: waits at most MAESTRO_WINDOW_WAIT_S for a Maestro still
            # closing.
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
        """Note on (vel 0 = off); keys above 127 skipped. rows: pitch is a piano roll row, played in 31-EDO when
        tuned."""
        if rows and self.tuned:
            self.send(0x90 | int(edo_code(pitch, self.edo_first, ch, self.drum_code)) | vel << 16)
        elif pitch <= 127:
            self.send(0x90 | ch | pitch << 8 | vel << 16)

    @staticmethod
    def _let_go(h, name):
        if name == MAESTRO:  # Maestro's close waits for its settings thread, so it gets a thread of its own.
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
        """close() without waiting, for a stuck Kestrel or a device that doesn't answer: the handle is let go on its own
        thread."""
        h, name = self.handle, self.name
        self.handle = self.name = self.route = None
        self.failed = False
        if h is None:
            return
        if hasattr(h, "close_apart"):  # Kestrel closes itself apart and counts as stuck (kestrel.start_blocked).
            h.close_apart()
        else:
            t = threading.Thread(target=self._let_go, args=(h, name), daemon=True, name="out-close")
            if name == KDMAPI:
                _kdmapi_closing[:] = [x for x in _kdmapi_closing if x.is_alive()] + [t]
            t.start()


class _Ons:
    """Notes in start order. Only the order is stored (notes stay put, so millions use little memory); played in
    batches."""

    def __init__(self, notes, t0, t1, use10, tune=False, ports=0, edo_first=EDO_FIRST, drums=None):
        s = notes[:, 0]
        if tune:  # 31-EDO: every row fits the synth's 128 keys, so no key filter.
            keep = np.flatnonzero((s >= t0) & (s < t1))
        else:
            keep = np.flatnonzero((s >= t0) & (s < t1) & (notes[:, 2] <= 127))
        starts = s[keep]
        if len(starts) > 1 and not (starts[1:] >= starts[:-1]).all():
            order = np.argsort(starts, kind="stable")
            keep, starts = keep[order], starts[order]
            del order
        self.notes, self.keep, self.starts, self.use10, self.tune = notes, keep, starts, use10, tune
        self.edo_first = edo_first  # 31-EDO's first channel on this out (MidiOut.edo_first).
        self.drums = drums  # Channel 10's drum channel (MidiOut.drum_code).
        self.ports = ports  # The synth's ports (0 = none): each slot on its port's channels as the MIDI export writes
        # them (engine.slot_ports).

    def __len__(self):
        return len(self.keep)

    def first_after(self, tick):
        """tick -> index of the first note starting after it."""
        return int(np.searchsorted(self.starts, tick, "right"))

    def batch(self, i, size=4096):
        """i, size -> notes from i as (start, end, channel | key << 8, velocity) tuples."""
        return self._tuples(self.notes[self.keep[i:i + size]])

    def sounding(self, tick):
        """Notes started at or before tick and still sounding after it: {channel | key << 8: sorted end ticks}."""
        idx = self.keep[:self.first_after(tick)]
        idx = idx[self.notes[idx, 1] > tick]
        got = {}
        for s, e, key, vel in self._tuples(self.notes[idx]):
            got.setdefault(key, []).append(e)
        for ends in got.values():
            ends.sort()
        return got

    def _tuples(self, part):
        if self.tune:  # 31-EDO: the channel as the export writes it; a loaded MIDI keeps its file channel in the slot.
            code = edo_code(part[:, 2], self.edo_first, channels_of(part[:, 4], self.use10), self.drums)
            return list(zip(part[:, 0].tolist(), part[:, 1].tolist(), code.tolist(), part[:, 3].tolist()))
        slot = part[:, 4]
        ch = channels_of(slot, self.use10)
        if self.ports:
            ch = ch | ports_of(slot, self.use10, self.ports) << 24
        return list(zip(part[:, 0].tolist(), part[:, 1].tolist(), (ch | part[:, 2] << 8).tolist(),
                        part[:, 3].tolist()))


RPN = (101, 100, 6, 38)  # CCs that set the bend range: sent in their order, never thinned out.
# RPN / NRPN steps (select, data, data +1 / -1): caught up in file order, never thinned out.
STEPS = RPN + (99, 98, 96, 97)
# What a Hz bass's CC lines go back to when playing stops (user: nothing left on the channel); bend range back to 2
# keys.
CC_RESET = [(CC_NUMBER[n], CC_START[n]) for n in CC_NUMBER]
# Also for a loaded MIDI in 31-EDO: modulation, portamento, pedals, sound controllers, reverb, chorus back to start
# values.
CC_RESET += [(1, 0), (5, 0), (65, 0), (66, 0), (67, 0), (71, 64), (72, 64), (73, 64), (75, 64), (76, 64), (77, 64),
             (78, 64), (84, 0), (91, 40), (93, 0)]
RANGE_RESET = [(101, 0), (100, 0), (6, 2), (38, 0), (101, 127), (100, 127)]


def cc_list(messages, use10, ports=0):
    """{slot: [(tick, status, data 1, data 2)]} -> [(tick, message)] in time order, each on its slot's channel (+ port
    << 24 when ports)."""
    out = []
    for slot, events in messages.items():
        ch = int(channels_of(slot, use10))
        if ports:
            ch |= int(ports_of(slot, use10, ports)) << 24
        out += [(e[0], e[1] | ch | e[2] << 8 | e[3] << 16) for e in events
                if e[1] is not None]  # a pasted Domino event with no MIDI message: skipped.
    out.sort(key=lambda e: e[0])
    return out


# What CC 121 (reset all controllers) puts back on channel 1: modulation, expression, pedals, bend, pressure.
RESET_BACK = (0xB0 | 1 << 8, 0xB0 | 11 << 8 | 127 << 16, *(0xB0 | n << 8 for n in (64, 65, 66, 67)), 0xE0 | 64 << 16, 0xD0)


def cc_before(ccs, tick):
    """ccs before tick -> what a player starting there sends first, in the order they came (a bank before its program):
    last CC and bend per channel, RPN / NRPN steps, what CC 121 puts back. Sounds / notes off / mode messages only when
    passed."""
    last, out = {}, []

    def key(m):  # port, channel and kind of a message.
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
            if n >= 120 or n == 84:  # CC 84 = the glide's start key; spent by the note it was for.
                continue
            if n in STEPS:
                out.append((i, m))
                continue
        last[key(m)] = (i, m)
    out += last.values()
    out.sort()
    return [m for _, m in out]


class CcState:
    """Right-drag listening's controllers (user 2026-12-19): last CC (0-119), instrument, pitch bend and pressure per
    row (channels 0-15, DRUMS) at or before a tick."""
    SNAP = 4096
    PROGRAM, BEND, PRESSURE, RANGE, RANGE_C, COLS = 128, 129, 130, 131, 132, 133
    DRUMS, ROWS = 16, 17

    def __init__(self, ticks, codes):
        """ticks, codes (status | channel | data 1 << 8 | data 2 << 16) of the messages, in tick order."""
        code = np.asarray(codes, np.int64).reshape(-1)
        st, d1, d2 = code & 0xF0, code >> 8 & 127, code >> 16 & 127
        kind = np.select([(st == 0xB0) & (d1 < 120), st == 0xC0, st == 0xE0, st == 0xD0],
                         [d1, self.PROGRAM, self.BEND, self.PRESSURE], -1)  # 120-127 (mode messages): one-off, never
                         # caught up.
        kind[(st == 0xB0) & (d1 == 84)] = -1  # CC 84 (glide): spent by the note it was for, as in cc_before.
        steps = np.flatnonzero((st == 0xB0) & np.isin(d1, STEPS))
        if len(steps):
            kind[steps] = -1
            sel = {}  # channel -> (RPN MSB, LSB); None = an NRPN is selected.
            for i, c, n, v in zip(steps.tolist(), (code[steps] & 15).tolist(), d1[steps].tolist(),
                                  d2[steps].tolist()):
                if n in (101, 100):
                    was = sel.get(c) or (127, 127)
                    sel[c] = (v, was[1]) if n == 101 else (was[0], v)
                elif n in (99, 98):
                    sel[c] = None
                elif n in (6, 38) and sel.get(c) == (0, 0):  # +1 / -1 steps (96 / 97) never set the bend range.
                    kind[i] = self.RANGE if n == 6 else self.RANGE_C
        t = np.asarray(ticks, np.int64).reshape(-1)
        reset = np.flatnonzero((st == 0xB0) & (d1 == 121))
        if len(reset):  # a reset controllers (121) also puts back what it resets, as in cc_before.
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
        at = b - 1 - first  # each key's last value in the slice.
        v[u], t[u] = self.val[at], self.t[at]

    def at(self, tick):
        """(values, ticks) of every row x kind at tick; -1 = none yet, rows x COLS each."""
        i = int(np.searchsorted(self.t, tick, "right"))
        j = i // self.SNAP
        v, t = self.snap_v[j].copy(), self.snap_t[j].copy()
        self._apply(v, t, j * self.SNAP, i)
        return v.reshape(self.ROWS, self.COLS), t.reshape(self.ROWS, self.COLS)


# where right-drag listening puts a controller back when nothing set it before the mouse, or the drag is let go: as
# players start it, banks 0; others untouched
SCRUB_START = {0: 0, 32: 0, 2: 0, 4: 0, 7: 100, 8: 64, 10: 64, 11: 127, 64: 0, 68: 0, 69: 0, 74: 64, 79: 64, 94: 0,
               95: 0, **dict(CC_RESET)}
_SCRUB_ORDER = [0, 32] + [k for k in range(120) if k not in (0, 32) + STEPS]


def control_messages(ch, now, was):
    """Messages taking a channel's controllers from was to now (CcState.at rows; -1 = put back), in a safe order: banks,
    CCs, bend range, instrument (after its bank), bend, pressure. ch = channel part (Built-in drums:
    LIVE_DRUMS_CODE)."""
    changed = now != was
    if changed[[0, 32]].any():  # a bank takes effect at the next program change.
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
    """(channel, CC number / 'bend' / 'program' / 'pressure' / 'ctl') of a cc_list message, for putting back at
    Player.stop; None = nothing to put back (the bend range comes with the bend)."""
    ch = m & 0xFF00000F  # channel with its port.
    if m & 0xF0 == 0xE0:
        return ch, "bend"
    if m & 0xF0 in (0xC0, 0xD0):  # A loaded MIDI in 31-EDO: back to the piano, no pressure.
        return ch, "program" if m & 0xF0 == 0xC0 else "pressure"
    if m & 0xF0 == 0xA0:
        return ch, None
    n = (m >> 8) & 0x7F
    if n in dict(CC_RESET):
        return ch, n
    # Other controllers (a loaded MIDI in 31-EDO): reset all controllers and let sustain go.
    return (ch, None) if n in RPN or n in (0, 32) or n >= 120 else (ch, "ctl")


def cc_reset(kinds):
    """(channel, kind) pairs from _cc_kind -> the messages putting each back to where players start it."""
    out = []
    for ch, kind in sorted(kinds, key=str):
        if kind == "bend":
            out.append(0xE0 | ch | 64 << 16)
            out += [0xB0 | ch | n << 8 | v << 16 for n, v in RANGE_RESET]
        elif kind == "program":  # bank 0, program 0: the piano Spiderweb's own notes use.
            out += [0xB0 | ch, 0xB0 | ch | 32 << 8, 0xC0 | ch]
        elif kind == "pressure":
            out.append(0xD0 | ch)
        elif kind == "ctl":
            out += [0xB0 | ch | 121 << 8, 0xB0 | ch | 64 << 8]
        elif kind is not None:
            out.append(0xB0 | ch | kind << 8 | dict(CC_RESET)[kind] << 16)
    return out


# Seconds past which a TimeMap counts from an origin near the play (2^30 s: still exact to ~0.0001 frame).
FAR_S = float(1 << 30)


def _whole(us):
    """Microseconds a beat (ints or floats) -> (whole numerators over one shared power of two, that power)."""
    if all(type(u) is int for u in us):
        return list(us), 0
    pairs = [(u, 1) if type(u) is int else float(u).as_integer_ratio() for u in us]
    p = max(d.bit_length() - 1 for _, d in pairs)
    return [n << (p - (d.bit_length() - 1)) for n, d in pairs], p


_EXACT_FLOAT = 1 << 53


def _sums(ticks, whole):
    """Running sums of tick span x whole microseconds from 0: NumPy when every sum fits exactly, else Python ints
    (huge-tick songs)."""
    n = len(ticks)
    if n > 64 and all(type(t) is int for t in (ticks[0], ticks[-1])):
        try:
            tk = np.asarray(ticks, np.int64)
            wh = np.asarray(whole, np.int64)
        except (OverflowError, TypeError, ValueError):
            tk = wh = None
        if tk is not None and tk.dtype == np.int64 and wh.dtype == np.int64 and int(tk[-1]) - int(tk[0]) < _EXACT_FLOAT:
            dt = np.diff(tk)
            # the total is checked first as a float: under 2^52 every partial sum fits.
            if float(np.dot(dt.astype(np.float64), wh[:-1].astype(np.float64))) < _EXACT_FLOAT / 2:
                out = np.zeros(n, np.int64)
                np.cumsum(dt * wh[:-1], out=out[1:])
                return out.tolist()
    from itertools import accumulate
    from operator import mul, sub
    return list(accumulate(map(mul, map(sub, ticks[1:], ticks[:-1]), whole), initial=0))


def _quick(ppq, changes, v):
    """(ticks, whole us, sums, seconds a tick) as lists from one NumPy pass; None when the numbers are not whole or too
    big to be exact."""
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
    """Whole-number sums -> seconds (divided by den, then by speed v)."""
    if len(sums) > 64 and den < _EXACT_FLOAT and max(sums[-1], -sums[0]) < _EXACT_FLOAT \
            and min(sums[0], sums[-1]) > -_EXACT_FLOAT:
        out = np.asarray(sums, np.float64) / den  # one rounding, the same as int / int.
        return (out / v if v != 1.0 else out).tolist()
    return [s / den / v for s in sums] if v != 1.0 else [s / den for s in sums]


class TimeMap:
    """Seconds at each tick from tempo changes [(tick, microseconds a beat)], tick 0 first. Far out (huge ticks) it
    counts from self.origin, so the seconds stay exact."""

    def __init__(self, ppq, changes, near=0, back=0.0, speed=1.0):
        """back = seconds before near the origin may go (room for pieces rendered a little earlier); speed = played that
        many times as fast."""
        v = float(speed)
        got = _quick(ppq, changes, v)  # normal songs: one NumPy pass.
        if got is not None:
            ticks, whole, sums, self.spt = got
            p = 0
        else:
            # NumPy whole numbers as Python's: NumPy's would overflow past 2^63 in the sums.
            ticks = [int(t) if isinstance(t, np.integer) else t for t, _ in changes]
            us = [int(u) if isinstance(u, np.integer) else u for _, u in changes]
            self.spt = [u / 1e6 / ppq / v for u in us] if v != 1.0 else [u / 1e6 / ppq for u in us]  # seconds a tick
            # (divided by speed).
            whole, p = _whole(us)
            sums = _sums(ticks, whole)
        den = ppq * 1_000_000 << p
        self.origin = 0
        near = int(near)  # a beat x PPQ can come with decimals.
        if near > 0:
            i = max(0, bisect.bisect_right(ticks, near) - 1)
            at = sums[i] + (near - ticks[i]) * whole[i]
            # far out: origin at near, with a tempo change put there so its run starts at it.
            if at / den / v > FAR_S:
                if back > 0:  # the tick `back` seconds earlier, in whole numbers.
                    at = max(0, at - int(back * v * den))  # played seconds: a speed v stretches them.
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
        self.secs = _secs(sums, den, v)  # whole sums divided once: rounded once.

    def far_from(self, tick):
        """True when seconds at tick are not exact on this map (before its origin or past FAR_S): needs a map made with
        near=tick."""
        return tick < self.origin or abs(self.sec(tick)) > FAR_S

    def sec(self, tick):
        i = max(0, bisect.bisect_right(self.ticks, tick) - 1)
        return self.secs[i] + (tick - self.ticks[i]) * self.spt[i]

    def tick(self, sec):
        i = max(0, bisect.bisect_right(self.secs, sec) - 1)
        return self.ticks[i] + (sec - self.secs[i]) / self.spt[i]


class Player:
    """Plays notes on a background thread; position() says where it is. update() changes notes / tempo while it
    plays."""

    def __init__(self, out):
        self.out = out
        self.thread = None
        self._stop = threading.Event()
        self._switch = sys.getswitchinterval()
        self.held = {}  # channel | key << 8 -> notes sounding on it now.
        self.cc_sent = set()  # (channel, CC number or 'bend') a Hz bass's CC lines sent a value on; put back at stop.
        self.tune = False  # 31-EDO (set by start).
        self.edo_first = EDO_FIRST
        self.edo_drums = None  # 31-EDO: channel 10's drum channel.
        self.shared = False  # set before start: overlapping notes may share a channel; a key sounds until its last note
        # ends.
        self.along = False  # set before start: a loaded MIDI plays along (its feeder re-times Kestrel's pushes).
        self.ports = False
        self.cc_again = False  # set by a loaded MIDI's feeder after a jump.
        self._clock = None
        self.map = None  # tempo as a TimeMap (slowed by speed); None before the first start.
        self.speed = 1.0  # 1 = as written; under 1 = slower.
        self._speed_wanted = None  # Kestrel alone: speed asked for, taken up by the playing thread.
        self._tempo_wanted = None  # Kestrel alone: tempo (bpm, tempo) asked for, taken up by the playing thread.
        # Kestrel with a loaded MIDI along: its feeder (taker) takes up a new tempo (map) with the notes sent ahead, own
        # notes resting meanwhile (_pause; user 2026-12-26: some played twice, some jumped).
        self.taker = self._map_wanted = self._pause = None
        self.device_stuck = False  # Stop found the playing thread stuck in a send; the out was let go.
        self._tempo = (120, None)  # (bpm, tempo) as handed over, before the speed.
        self._swap = None  # new notes ready for the playing thread.
        self._wanted = None  # new notes waiting to be put in order: (notes, use10).
        self._sorting = False  # a thread is putting them in order; cleared under _lock when it ends.
        self._lock = threading.Lock()
        self._clock_lock = threading.Lock()  # Kestrel's wait vs the window's tempo / note changes moving the clock.
        self._gen = 0  # +1 per start; a sort left from an earlier play is dropped.
        self.ready = None  # threading.Event the line waits for before it starts.
        # Seconds the line stands at its start before going; the first notes of a loaded MIDI on Built-in BASSMIDI get
        # this head start too (user 2026-11-18, measured).
        self.head = 0.0
        # Seconds early each message goes out: a loaded MIDI's own shapes sound GROUP_BUFFER late, so they go that early
        # too.
        self.early = 0.0
        self.notes_ver = 0  # +1 each time other notes are handed over; Kestrel's remembered note limits start over.
        self._notes_of = None
        self._fanned = None  # 31-EDO cache for _edo_cc: (cc list, its key, fanned list).

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, notes, ppq, bpm, start_beat, stop_beat, use10=False, cc=(), ports=0, tempo=None):
        """Play from start_beat to stop_beat. notes: [start, end, pitch, vel, slot, ...] in ticks, never changed; use10:
        slots also on channel 10; cc: cc_list, sent first from before start_beat; ports: synth ports; tempo: [(tick,
        us)] for bpm."""
        self.ports = 0 if self.out.tuned else ports
        self.stop()
        self._new_notes(notes)
        self.ppq, self.start_beat, self.stop_beat = ppq, start_beat, stop_beat
        self.tune = self.out.tuned  # 31-EDO: kept until the next start, so note-offs match their note-ons.
        self.edo_first = getattr(self.out, "edo_first", EDO_FIRST)  # default for outs without 31-EDO.
        self.edo_drums = getattr(self.out, "drum_code", None) if self.tune else None
        self.speed, self._speed_wanted, self._tempo_wanted = 1.0, None, None
        self.map = self._time_map(bpm, tempo)
        self._map_wanted = None
        self._clock = None  # the line waits at its start while notes are put in order.
        self._gen += 1
        self._swap = self._wanted = None
        self._stop = stop = threading.Event()  # own Event per run: a thread Stop didn't wait for never wakes again.
        stop.sending = False  # the thread is inside a send to the device; Stop checks for a device not answering.
        sys.setswitchinterval(0.001)  # give the thread the processor quickly while the window redraws.
        self.thread = threading.Thread(target=self._run, args=(notes, use10, self._edo_cc(cc), stop), daemon=True)
        self.thread.start()
        from files import errors
        errors.note("playing", "yes")  # the next start's crash message says whether it was playing.

    def update(self, notes, bpm, stop_beat, use10=False, cc=(), ports=0, tempo=None):
        """Notes / tempo changed while playing (same PPQ): play on with them. Sounding notes end at once if deleted, at
        the new end if shortened; new notes before the line aren't played."""
        if not self.running:
            return
        self._new_notes(notes)
        self.ports = 0 if self.tune else ports
        self.stop_beat = stop_beat
        self._on_map(self._time_map(bpm, tempo))
        with self._lock:  # a thread just ending would miss these notes; it marks itself done under this lock.
            self._wanted = (self._gen, notes, use10, self._edo_cc(cc))
            if not self._sorting:
                self._sorting = True
                threading.Thread(target=self._sort, daemon=True).start()

    def _on_map(self, new):
        """The line goes on from the same spot on another tempo map; the taker does it, if any."""
        with self._clock_lock:
            clock = self._clock
            if clock is not None and self.taker is not None:
                self._map_wanted = new
                return
            if clock is not None:
                now = time.perf_counter()
                t, sec, old = clock
                self._clock = (now, new.sec(old.tick(sec + now - t)), new)
            self.map = new

    def taker_gone(self, taker):
        """The loaded MIDI's feeder ended: a tempo it hadn't taken up yet starts now."""
        with self._clock_lock:
            if self.taker is not taker:
                return
            self.taker, new, self._map_wanted = None, self._map_wanted, None
        if new is not None:
            self._on_map(new)

    @contextlib.contextmanager
    def resting(self):
        """While inside, the playing thread sends nothing (the feeder takes notes back and sends them again)."""
        self._pause = p = threading.Event()
        end = time.perf_counter() + 0.5  # it looks every 10 ms at most; not playing yet / stuck: not waited for
        try:
            while self.running and not p.wait(0.005) and time.perf_counter() < end:
                pass
            yield
        finally:
            self._pause = None

    def _edo_cc(self, cc):
        """cc as played: 31-EDO puts each message on every channel of its group (edo_fan); otherwise as given."""
        if not self.tune or not cc:
            return cc
        # the same list as last time gives the same fanned one (fanning a loaded MIDI's millions took ~2 s each time).
        key = (self.edo_first, self.edo_drums)
        got = self._fanned
        if got is not None and got[0] is cc and got[1] == key:
            return got[2]
        out = [(t, m2) for t, m in cc for m2 in edo_fan(m, self.edo_first, self.edo_drums)]
        self._fanned = (cc, key, out)
        return out

    def _new_notes(self, notes):
        """notes_ver +1 when these notes aren't the ones handed over last. Held weakly, so a stopped player doesn't keep
        a big loaded MIDI's rows."""
        old = self._notes_of() if self._notes_of is not None else None
        if notes is not old:
            try:
                self._notes_of = weakref.ref(notes)
            except TypeError:  # a list can't be weakly held: kept as it is.
                self._notes_of = lambda kept=notes: kept
            self.notes_ver += 1

    def _time_map(self, bpm, tempo):
        """TimeMap for the tempo handed over; each beat 1 / speed as long."""
        self._tempo = (bpm, tempo)
        v = self.speed
        # near = where this play started; the same for every map of one play, so their seconds line up.
        return TimeMap(self.ppq, tempo or [(0, 60_000_000 / bpm)], near=self.start_beat * self.ppq, speed=v)

    def set_speed(self, v):
        """Play on from the same spot at v times the speed (1 = as written), pitch unchanged. Kestrel alone: the playing
        thread takes it up, as its take-back can wait."""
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
        """(playing thread) Takes up the speed set_speed asked for. stop = this run's Event; a stopped run writes
        nothing."""
        if stop is not None and stop.is_set():
            return
        v, self._speed_wanted = self._speed_wanted, None
        if v is not None and v != self.speed:
            self.speed = v
            self._apply_tempo(*self._tempo, stop=stop)

    def set_tempo(self, bpm, tempo=None):
        """Tempo changed while playing: play on from the same spot, notes untouched."""
        if not self.running:
            return
        alone = getattr(self.out, "name", None) == KESTREL and not self.along
        if alone and threading.current_thread() is not self.thread:
            # Kestrel alone: its take-back can wait a second, so the playing thread does it.
            self._tempo = (bpm, tempo)
            self._tempo_wanted = (bpm, tempo)
            return
        self._apply_tempo(bpm, tempo)

    def _take_tempo(self, stop=None):
        """(playing thread) Takes up the tempo set_tempo asked for; stop as in _take_speed."""
        if stop is not None and stop.is_set():
            return
        w, self._tempo_wanted = self._tempo_wanted, None
        if w is not None:
            self._apply_tempo(*w, stop=stop)

    def _apply_tempo(self, bpm, tempo, stop=None):
        """stop = the run's own Event when the playing thread calls this; if a Stop + new Play came meanwhile, nothing
        is written."""
        new = self._time_map(bpm, tempo)
        k = self.out.handle if getattr(self.out, "name", None) == KESTREL and not self.along else None
        if k is None:  # (Kestrel with a loaded MIDI along: its feeder)
            self._on_map(new)
            return
        with self._clock_lock:
            clock = self._clock
            if clock is not None:
                now = time.perf_counter()
                t, sec, old = clock
                done = self._kestrel_retime(k, clock, new, stop)
                if done is None:
                    return  # Stop came meanwhile.
                if not done:
                    self._clock = (now, new.sec(old.tick(sec + now - t)), new)
        if stop is not None and stop.is_set():
            return
        self.map = new

    def follow(self, sec):
        """Play line now at song second sec; the heard sound leads."""
        with self._clock_lock:
            if self._clock is not None and self.map is not None:
                self._clock = (time.perf_counter(), sec, self.map)

    def kestrel_wait(self, k):
        """Kestrel fell behind: the play line waits as long. k = the KestrelOut."""
        with self._clock_lock:
            d = k.waited()
            clock = self._clock
            if d and clock is not None:
                self._clock = (clock[0] + d, clock[1], clock[2])

    def _kestrel_retime(self, k, clock, new, stop=None):
        """Re-times Kestrel's sent-ahead sound to the new tempo: True when done, False on no answer, None when
        stopped."""
        from files.kestrel import RATE
        B = k.k.block
        at = k.k.cut((k.k.stats()["rendered"] // B + 2) * B)
        if stop is not None and stop.is_set():
            return None  # stopped while it waited: a new play's clock is not ours to move
        if at is None:  # no answer: nothing changed
            return False
        t, sec, old = clock
        base = k._f0 + (t - sec - k._t0) * RATE  # frame of song second 0 at the old tempo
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
            if self._wanted is None and gen == self._gen:  # a newer request is sorted first
                self._swap = (ons, cc)

    def position(self):
        """Current beat, at most the stop beat."""
        clock = self._clock
        if clock is None:
            return self.start_beat
        t, sec, tmap = clock
        return min(self.stop_beat, tmap.tick(sec + max(0.0, time.perf_counter() - t)) / self.ppq)

    def _run(self, notes, use10, ccs=(), stop=None):
        clock, sleep = time.perf_counter, time.sleep
        stop = stop or self._stop  # this run's own: Stop may have gone on without it
        out = self.out
        send = out.send
        # Kestrel: messages sent `lead` seconds early, stamped with their sound time
        lead = getattr(out, "lead", 0)
        send_at = out.send_at if lead else None

        # nothing goes out once Stop is pressed; stop.sending marks a send in progress
        # True when sent; a skipped note-off stays in held for Stop's note-offs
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

            def flush():  # a hung flush counts as a send for Stop too
                stop.sending = True
                try:
                    raw_flush()
                finally:
                    stop.sending = False
        t0 = self.start_beat * self.ppq
        tune = self.tune
        # Kestrel: one note-off ends one note, oldest first; BASSMIDI: one ends all the key's notes
        shared = (tune or self.shared) and getattr(out, "name", None) != KESTREL
        self.one_sound = shared  # Stop: one note-off ends a key
        ons = _Ons(notes, t0, self.stop_beat * self.ppq, use10, tune, self.ports, self.edo_first, self.edo_drums)
        del notes
        if stop.is_set():
            return
        ready = self.ready  # a loaded MIDI playing along: wait until its first notes are read
        while ready is not None and not ready.wait(0.01):
            if stop.is_set():
                return
        # Kestrel with an open handle (Maestro sends ahead too, without this)
        kestrel = getattr(out, "name", None) == KESTREL and getattr(out, "handle", None) is not None
        if kestrel:
            out.handle.resync()
        from files.kestrel import RATE as K_RATE
        rest = getattr(out.handle, "hold", 0) / K_RATE if kestrel else 0.0
        # Kestrel falling behind: this line waits when alone, else the loaded MIDI's feeder does
        behind = out.handle if kestrel and not self.along else None
        # CC values at the start, worked out before the clock starts (a big load here made the first notes late)
        first = cc_before(ccs, t0)
        j = bisect.bisect_left(ccs, (t0,)) if ccs else 0
        if stop.is_set():
            return
        # Kestrel: the line starts `lead` seconds ahead, so the first notes go early too
        line = (clock() + lead + self.head, self.map.sec(t0), self.map)
        if kestrel:  # before the clock is set: a loaded MIDI's feeder sends as soon as it is
            out.handle.line_start(line[0], line[1], whole_blocks=self.along)
        self._clock = line
        ahead = lead or self.early  # read after the wait: a loaded MIDI's group is made before its gate opens
        held = self.held = {}
        sent = self.cc_sent = set()
        for m in first:
            sent.add(_cc_kind(m))  # marked before the send: Stop puts it back even if the send is cut short
            if not emit(m, self._clock[0]):
                return
        del first
        offs = []  # (end tick, channel | key << 8) of the notes sounding
        batch, k, i = [], 0, 0
        done = t0 - 1  # the last tick played
        ons_at = [done, 0]  # tick of the last note-on handled, and how many on that tick
        def pace():
            """Kestrel alone: wait where it fell behind; take up a tempo or speed asked for."""
            self.kestrel_wait(behind)
            if self._tempo_wanted is not None:
                self._take_tempo(stop)
            if self._speed_wanted is not None:
                self._take_speed(stop)
        # asked before a sleep and every PACE_EVERY messages in a busy burst (asking at every message cost dense shapes
        # most notes)
        busy = 0
        while True:
            p = self._pause
            if p is not None:
                p.set()
                while self._pause is p and not stop.is_set():
                    sleep(0.001)
            if stop.is_set():
                return
            if behind is not None:
                busy += 1
                if busy >= PACE_EVERY:
                    busy = 0
                    pace()
            if self.cc_again:  # after a loaded MIDI's jump: send the CC values here again
                self.cc_again = False
                t_now, sec_now, tmap = self._clock
                for m in cc_before(ccs, done + 1):
                    if not emit(m, t_now + tmap.sec(done) - sec_now):
                        return
            if self._swap is not None:
                was, was_ports = ccs, ons.ports
                (ons, ccs), self._swap = self._swap, None
                # carry on from the unsent notes of the current tick, not the next one
                i = ons.first_after(done)
                if ons_at[0] == done:
                    i = min(i, ons.first_after(done - 1) + ons_at[1])
                batch, k = [], 0
                # sounding notes end where they end now: deleted ones at once, shortened ones at the new end
                # ports changed: keys moved, so sounding notes ring to their old ends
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
                                    return  # Stop: the note stays in held; Stop lets it go
                        if ends:
                            held[key] = len(ends)
                            offs.extend((e, key) for e in ends)
                        else:
                            del held[key]
                    heapq.heapify(offs)
                if ccs is was:  # same messages: nothing to send again, j stays
                    continue
                j = bisect.bisect_left(ccs, (done + 1,)) if ccs else 0
                # CC lines changed: each channel's values now, heard at once; unused channels put back
                now = cc_before(ccs, done + 1)
                kinds = {_cc_kind(m) for _, m in ccs}
                kinds |= {(ch, None) for ch, kind in kinds if kind == "bend"}
                t_now, sec_now, tmap = self._clock
                when = t_now + tmap.sec(done) - sec_now
                for m in cc_reset({kind for kind in sent - kinds if kind[1] is not None}):
                    if not emit(m, when):
                        return  # `sent` unchanged: Stop puts them all back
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
            # same tick: note-offs, then other messages, then note-ons
            off = bool(offs) and (on is None or offs[0][0] <= on[0]) and (c is None or offs[0][0] <= c[0])
            other = not off and c is not None and (on is None or c[0] <= on[0])
            tick = offs[0][0] if off else c[0] if other else on[0] if on is not None else None
            t_now, sec_now, tmap = self._clock
            t1 = self.stop_beat * self.ppq
            if tick is None or tick >= t1:  # nothing left to play: wait for the end
                # Realtime simulation can hold the last notes back: the line rests at the end till they sounded
                wait = t_now + tmap.sec(t1) - sec_now - clock() + rest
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
                continue  # stop, new notes or a new tempo meanwhile: look again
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
                # 31-EDO: a row's colours share one channel, so the row sounds until its last note ends
                if (n <= 0 or not shared) and not emit(0x80 | key, when):
                    return  # Stop: the note stays in held; Stop lets it go
                if n > 0:
                    held[key] = n
                else:
                    held.pop(key, None)
                continue
            k += 1
            ons_at = [tick, ons_at[1] + 1] if ons_at[0] == tick else [tick, 1]
            if wait < -0.1:
                continue  # far behind: skip late notes instead of smearing them
            s, e, key, vel = on
            if shared and held.get(key):
                # key already sounding: let go first, one sound a key (else voices pile up and playback freezes)
                if not emit(0x80 | key, when):
                    return
            # Kestrel's note budget keeps a key's longest note
            # counted before the send: Stop's note-off covers it if the send is cut short
            held[key] = held.get(key, 0) + 1
            heapq.heappush(offs, (e, key))
            if not emit(0x90 | key | vel << 16, when, tmap.sec(e) - tmap.sec(s) if lead else None):
                return

    def stop(self):
        if self.thread is not None:
            stop, th = self._stop, self.thread
            stop.set()
            th.join(STOP_WAIT_S)  # never longer: a send may hang, or a long sort
            self.thread = None
            if th.is_alive() and getattr(stop, "sending", False) and \
                    getattr(self.out, "name", None) not in (BUILTIN, AHEAD):
                # device stuck in a send: nothing more goes to it; it is closed on its own thread, and the next Play
                # opens it anew
                self.device_stuck = True
                self.held, self.cc_sent = {}, set()
                self._swap = self._wanted = None
                sys.setswitchinterval(self._switch)
                self.out.close_apart()
                from files import errors
                errors.note("playing", "no")
                return
            if getattr(self.out, "name", None) == KESTREL and self.out.handle:
                self.out.handle.line_stop()  # its note-offs below sound at once
            getattr(self.out, "cancel", lambda: None)()  # Kestrel: what was sent ahead is cancelled
            # note-offs for sounding notes, so the synth releases (a reset would cut it off); one per note on a key
            # a channel with very many notes gets one all-notes-off instead (also a release; one by one kept Stop
            # waiting) (sustain.py)
            held = dict(self.held)  # a copy: a thread Stop didn't wait for may still be running
            per = {}
            for key, n in held.items():
                ch = key & ~0xFFFF00  # the channel, with its group in the top byte
                per[ch] = per.get(ch, 0) + n
            # channels past 16 take all-notes-off as an event too (synth.Live.send's _EV_CC)
            many = {ch for ch, n in per.items() if n > STACKED}
            # one sound a key (31-EDO rows, keep colours sharing): one note-off ends it
            one = getattr(self, "one_sound", False)
            for key, n in held.items():
                if key & ~0xFFFF00 not in many and n > 0:
                    for _ in range(1 if one else n):
                        self.out.send(0x80 | key)
            for ch in many:
                self.out.send(0xB0 | ch | 123 << 8)
            # every channel a CC line sent a value on gets its start values back (user)
            for m in cc_reset(self.cc_sent):
                self.out.send(m)
            self.cc_sent = set()
            self.held = {}
            self._swap = self._wanted = None
            sys.setswitchinterval(self._switch)
            from files import errors
            errors.note("playing", "no")
