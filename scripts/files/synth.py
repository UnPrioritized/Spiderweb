"""The built-in synth (the Hz bass preview): BASS + BASSMIDI by Un4seen Developments through ctypes.

The DLLs sit in scripts/bass/x64 and x86 (the one matching this Python is used; the exe's data/<version>
holds the 64-bit ones); Linux's .so files in scripts/bass/linux-x64 (64-bit PCs only), macOS's .dylib files (Intel + Apple chips in
one) in scripts/bass/mac (untested). They are free for non-commercial use only (README). Nothing here needs a MIDI-out device.

Sound is made ahead of time, not live: render() turns a stretch of the notes into sound (48 kHz stereo floats) and
can run in several threads at once, each on its own core (the DLL lets go of Python while it works). Speed depends
on the voice limit, hardly on the note count (measured: 1000 voices = about 4x real time on one core). A stretch
starts PREROLL seconds early and that part is thrown away, so notes from before it still sound and the voice limit
is already full, as in one long render. Player plays sound from anywhere (it asks for it piece by piece) through
Limiter, which keeps the level in bounds (raw BASSMIDI output peaks 10-16 times too loud with many keys).
Live is the other way: notes sounded the moment they're sent, like a MIDI-out device ("Built-in BASSMIDI" under
MIDI out: playback, listening with the mouse, the Hz window's keys), played by BASS itself without Player."""

import atexit
import ctypes
import math
import os
import struct
import sys
import threading
import time
from collections import deque

import numpy as np

from files import errors, sfz
from files.about import PARTS
from files.system import MAC, WINDOWS

RATE = 48000  # frames a second
PREROLL = 1.0  # seconds rendered before a stretch and thrown away. Measured: joined stretches differ from one long
# render by about -25 dB all through (partly reverb), no clicks where they meet; with no preroll the first 0.25 s
# are 34 % off.
PIECE = RATE // 20  # frames asked of BASS at a time (progress is told this often)
FADE_MS = 60  # stopping fades out this long (a sudden stop clicks)

# bass.h / bassmidi.h / bassmix.h
_MIXER_NONSTOP, _ATTRIB_MIXER_THREADS = 0x20000, 0x15001
_DEVICE_NONE, _DEVICE_DEFAULT = 0, -1
_ERROR_ALREADY = 14
_ERROR_CODEC = 44
_NO_DEVICE = 0xFFFFFFFF  # (BASS_GetDevice's "none")
# The soundfont picker's file types (Linux's picker matches capitals exactly: SGM.SF2 was hidden)
FONT_TYPES = "*.sf2 *.sf3 *.sfz *.sf2pack" + ("" if WINDOWS else " *.SF2 *.SF3 *.SFZ *.SF2PACK")
_SAMPLE_FLOAT, _STREAM_DECODE, _UNICODE = 0x100, 0x200000, 0x80000000
_DATA_FLOAT, _POS_BYTE, _STREAMPROC_END = 0x40000000, 0, 0x80000000
_MIDI_DECAYEND, _MIDI_NOFX, _MIDI_ASYNC = 0x1000, 0x2000, 0x400000
# (BASSMIDI's file player cuts a file off at its last note-off: notes after it whose offs aren't in the file never
# sounded. A Rendered ahead piece leaves out offs past its end: a song's last chord, its offs 8 beats on, was silent
# (user 2026-11-18; test ahead_last_chord))
_MIDI_NOCROP = 0x8000
_FILE_MEM = 1  # (BASS_MIDI_StreamCreateFile: the file is in memory, kept there while the stream lives)
_ATTRIB_MIDI_VOICES, _ATTRIB_MIDI_VOICES_ACTIVE = 0x12003, 0x12004
_ATTRIB_MIDI_CPU, _ATTRIB_MIDI_SRC, _ATTRIB_MIDI_KILL, _ATTRIB_MIDI_QUEUE_ASYNC = 0x12001, 0x12006, 0x12007, 0x1200d
_ATTRIB_MIDI_QUEUED_ASYNC = 0x12010
_ATTRIB_VOL, _ATTRIB_BUFFER, _ATTRIB_CPU = 2, 13, 7
_CONFIG_UPDATEPERIOD = 1
GROUP_QUEUE = 8 << 20  # bytes of messages a LiveGroup's synth holds waiting (a black MIDI wall: millions a second)
# seconds of sound a LiveGroup's mix keeps ready, its synths made side by side on the mixer's threads. Without one
# (BUFFER 0) the sound device's ONE mixing thread made them one after another: all 8 lost ~100 ms a second together
# in the Lagtester's busy parts at ~20 % load each (user heard stutter, 2026-10-24); 0.03 s already fixed it. The
# loaded MIDI's notes are sent this much early (play_loaded) so they still sound on the play line.
GROUP_BUFFER = 0.03
# ms between BASS's refills of those buffers: notes sent within one refill all start at its beginning, so a long one
# makes fast spam uneven (user 2026-10-24: smoother in OmniMIDI, which makes sound in small slices). 5 = BASS's least.
GROUP_PERIOD = 5
_CONFIG_MIDI_COMPACT = 0x10400
_FONTLOAD_TIME = 8  # (BASS_MIDI_FontLoadEx: the length in ms)
WARM_MS = 500  # warm_piano: the start of every piano sound loaded ahead (hunt 2026-10-25: 0.5 s of a 460 MB piano the
# disk hadn't read took 0.8 s and 22 MB, and the first play then lost no sound)
_EV_END, _EV_NOTE, _EV_PROGRAM, _EV_PITCH, _EV_DRUMS, _EV_TEMPO = 0, 1, 2, 4, 6, 62
_EV_PITCHRANGE = 5
_EV_SCALETUNING = 63  # (31-EDO's channels: Live.tune)
MOST_CHANNELS = 128  # a BASSMIDI stream's most channels (measured 2026-10-21: 129+ refused, error 20; an event
# list's notes past 127 silent)
STREAM_PORTS = MOST_CHANNELS // 16  # ports (16 channels each) the Hz preview's stream has
LIVE_PORTS = 6  # ... Live's: then 31-EDO's channels (playback.EDO_FIRST)
LIVE_CHANNELS = MOST_CHANNELS
LIVE_DRUMS = 127  # Live's last channel (past 31-EDO's): drums, for a loaded MIDI's channel 10 heard by right-drag
# listening (user 2026-10-25: playback plays them as drums; Spiderweb's own channel 10 stays a piano)
LIVE_DRUMS_CODE = (LIVE_DRUMS >> 4) << 24 | LIVE_DRUMS & 15  # (Live.send's channel part: group << 24 | channel)
# the control changes a Hz bass's CC lines send (hz_cc.py) as BASSMIDI's own events: Volume, Pan, Expression, Cutoff
_EV_CC = {7: 12, 10: 13, 11: 14, 74: 25}
# + every other controller BASSMIDI has an event for (a loaded MIDI's in 31-EDO, PLAN.md 2026-11-13: its channels
# past 16 take events, not raw messages): bank, modulation, portamento, sustain, sostenuto, soft, sound controllers,
# vibrato, reverb, chorus, sounds / controllers / notes off
_EV_CC.update({0: 10, 1: 11, 5: 20, 32: 70, 64: 15, 65: 19, 66: 76, 67: 60, 71: 26, 72: 27, 73: 28, 75: 29,
               76: 80, 77: 81, 78: 82, 84: 21, 91: 23, 93: 24, 120: 16, 121: 17, 123: 18})
_EV_CHANPRES, _EV_KEYPRES = 3, 71
_EVENTS_RAW, _EVENTS_CANCEL = 0x10000, 0x4000000

EVENT = np.dtype([("event", "<u4"), ("param", "<u4"), ("chan", "<u4"), ("tick", "<u4"), ("pos", "<u4")])


class SynthError(Exception):
    """Something the user should be told: str() = the text (key = its en.json key)."""

    def __init__(self, key, **values):
        super().__init__(key)
        self.key, self.values = key, values
        self.path = None  # (Synth.set_fonts: the soundfont that couldn't be read)

    def __str__(self):
        from files.lang import tr
        return tr(self.key, **self.values)


class _Font(ctypes.Structure):
    _fields_ = [("font", ctypes.c_uint), ("preset", ctypes.c_int), ("bank", ctypes.c_int)]


# (WINFUNCTYPE is Windows-only: elsewhere BASS uses the plain C way of calling)
_STREAMPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                                                               ctypes.c_uint, ctypes.c_void_p)
_DSPPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(None, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                                                            ctypes.c_uint, ctypes.c_void_p)
_dlls = None


def _pin(*paths):
    """(Windows) The DLLs stay loaded until Spiderweb ends. A MIDI-out device running on BASS (one measured 2026-10-07)
    shares ours and unloads them once too often as it closes: loaded again at its next use, BASSMIDI then
    crashed at the built-in synth's next stream (access violation)."""
    k32 = ctypes.WinDLL("kernel32")
    k32.GetModuleHandleExW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)]
    for path in paths:
        k32.GetModuleHandleExW(1, path, ctypes.byref(ctypes.c_void_p()))  # (1 = GET_MODULE_HANDLE_EX_FLAG_PIN)


def load_dlls():
    """(bass, bassmidi, bassmix), loaded once. SynthError when they can't be."""
    global _dlls
    if _dlls:
        return _dlls
    arch = "x64" if struct.calcsize("P") == 8 else "x86"
    folder = os.path.join(PARTS, "bass",
                          arch if WINDOWS else "mac" if MAC else "linux-" + arch)
    ending = ".dylib" if MAC else ".so"
    try:
        if WINDOWS:
            bass = ctypes.WinDLL(os.path.join(folder, "bass.dll"))
            midi = ctypes.WinDLL(os.path.join(folder, "bassmidi.dll"))
            mix = ctypes.WinDLL(os.path.join(folder, "bassmix.dll"))
            _pin(*(os.path.join(folder, name) for name in ("bass.dll", "bassmidi.dll", "bassmix.dll")))
        else:  # (Linux, a Linux user says it works: libbassmidi.so needs libbass.so's names, so that one is shared
            # first; Mac the same way, untested)
            bass = ctypes.CDLL(os.path.join(folder, "libbass" + ending), mode=ctypes.RTLD_GLOBAL)
            midi = ctypes.CDLL(os.path.join(folder, "libbassmidi" + ending))
            mix = ctypes.CDLL(os.path.join(folder, "libbassmix" + ending))
    except (AttributeError, OSError) as e:
        raise SynthError("synth.no_dll", err=e) from None
    u, i, p, f = ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_float
    for name, args, res in (("BASS_Init", [i, u, u, p, p], i), ("BASS_Free", [], i), ("BASS_ErrorGetCode", [], i),
                            ("BASS_StreamCreate", [u, u, u, _STREAMPROC, p], u), ("BASS_StreamFree", [u], i),
                            ("BASS_ChannelPlay", [u, i], i), ("BASS_ChannelStop", [u], i),
                            ("BASS_ChannelIsActive", [u], u),
                            ("BASS_ChannelGetData", [u, p, u], i),
                            ("BASS_ChannelSetPosition", [u, ctypes.c_uint64, u], i),
                            ("BASS_ChannelGetPosition", [u, u], ctypes.c_uint64),
                            ("BASS_ChannelGetLength", [u, u], ctypes.c_uint64),
                            ("BASS_ChannelSetAttribute", [u, u, f], i),
                            ("BASS_ChannelSlideAttribute", [u, u, f, u], i),
                            ("BASS_ChannelGetAttribute", [u, u, ctypes.POINTER(f)], i),
                            ("BASS_ChannelSetDSP", [u, _DSPPROC, p, i], u), ("BASS_ChannelRemoveDSP", [u, u], i),
                            ("BASS_SetConfig", [u, u], i), ("BASS_GetConfig", [u], u),
                            ("BASS_SetDevice", [u], i), ("BASS_GetDevice", [], u),
                            ("BASS_StreamCreateFile", [u, p, ctypes.c_uint64, ctypes.c_uint64, u], u)):
        fn = getattr(bass, name)
        fn.argtypes, fn.restype = args, res
    for name, args, res in (("BASS_MIDI_FontInit", [ctypes.c_wchar_p if WINDOWS else ctypes.c_char_p, u], u), ("BASS_MIDI_FontFree", [u], i),
                            ("BASS_MIDI_StreamCreateEvents", [p, u, u, u], u),
                            ("BASS_MIDI_StreamCreateFile", [u, p, ctypes.c_uint64, ctypes.c_uint64, u, u], u),
                            ("BASS_MIDI_StreamCreate", [u, u, u], u), ("BASS_MIDI_StreamEvents", [u, u, p, u], u),
                            ("BASS_MIDI_StreamEvent", [u, u, u, u], i),
                            ("BASS_MIDI_StreamSetFonts", [u, p, u], i), ("BASS_MIDI_StreamLoadSamples", [u], i),
                            ("BASS_MIDI_FontLoad", [u, i, i], i), ("BASS_MIDI_FontLoadEx", [u, i, i, u, u], i)):
        fn = getattr(midi, name)
        fn.argtypes, fn.restype = args, res
    for name, args, res in (("BASS_Mixer_StreamCreate", [u, u, u], u), ("BASS_Mixer_StreamAddChannel", [u, u, u], i)):
        fn = getattr(mix, name)
        fn.argtypes, fn.restype = args, res
    _dlls = bass, midi, mix
    # BASSMIDI's own "compacting" off: 2 s after any stream closes it throws away the samples no stream uses, in its
    # own thread. The preview's pieces open and close streams all the time, each loading its samples: one freed while
    # being loaded crashed Spiderweb (heap corruption in StreamLoadSamples, a user's crash log 2026-10-13; measured
    # with a big SFZ piano, 2 of 3 runs crashed in the first seconds, none with this off). The help file advises it
    # off when StreamLoadSamples is used. Samples now stay loaded until their soundfont is closed.
    bass.BASS_SetConfig(_CONFIG_MIDI_COMPACT, 0)
    # BASS stopped while Python can still answer: its sound thread asking a player for sound while Python shuts
    # down crashed the program on Linux (measured in WSL, a song playing when the window closed)
    atexit.register(bass.BASS_Free)
    return _dlls


def cc_events(messages):
    """MIDI messages [(tick, status, data 1, data 2, channel)] (a Hz bass's CC lines, hz_cc.py) as BASSMIDI events:
    pitch bend, the CCs in _EV_CC, and the bend range set with RPN 0 (CC 101 / 100 = 0, then CC 6); the rest left
    out. An EVENT array (pos 0), in their order."""
    out, rpn = [], {}
    for tick, status, one, two, ch in messages:
        if status == 0xE0:
            out.append((_EV_PITCH, one | two << 7, ch, tick, 0))
        elif status == 0xC0:
            out.append((_EV_PROGRAM, one, ch, tick, 0))
        elif status == 0xD0:
            out.append((_EV_CHANPRES, one, ch, tick, 0))
        elif status == 0xA0:
            out.append((_EV_KEYPRES, one | two << 8, ch, tick, 0))
        elif status == 0xB0 and one in _EV_CC:
            out.append((_EV_CC[one], two, ch, tick, 0))
        elif status == 0xB0 and one in (101, 100):
            rpn[ch, one] = two
        elif status == 0xB0 and one in (99, 98):  # (an NRPN picked: its data isn't the bend range, hunt 2026-11-13)
            rpn[ch, 101] = rpn[ch, 100] = None
        elif status == 0xB0 and one == 6 and rpn.get((ch, 101)) == 0 and rpn.get((ch, 100)) == 0:
            out.append((_EV_PITCHRANGE, two, ch, tick, 0))
    return np.array(out, EVENT) if out else np.zeros(0, EVENT)


def events(notes, ppq, bpm, chans=None, cc=None, exact=False, tempo=None, orig=None):
    """The notes (rows start, end, key, velocity, ... in ticks) as BASSMIDI's event list: one channel (chans: each
    note's channel, never 10's; exact: chans are the stream's channels as they are, past 16 too), program 0, one
    tempo (tempo: the Conductor pane's as heard, [(tick, us)] from tick 0, tempo_file.heard_tempo: each change on
    its tick, before anything else there). At the same tick a note's end comes before the next start. Keys above
    127 are left out. cc = BASSMIDI events (cc_events) put among them: on a shared tick after the notes' ends, before
    their starts. orig = (each note's start, end, each cc event's tick) in the SONG's ticks when the ticks given are
    frames (ahead_pieces.FRAME_PPQ, no tempo): events sharing a frame keep the song's order (hunt 2026-11-22: a
    1-tick note's end after the next same-key note's start cut that note)."""
    if tempo and orig is not None:
        raise ValueError("orig is for frames at one tempo")
    if tempo:
        changes = np.array([(_EV_TEMPO, int(u), 0, int(t), 0) for t, u in tempo[1:]], EVENT)
        cc = changes if cc is None or not len(cc) else np.concatenate([changes, cc])
        bpm = 60e6 / tempo[0][1]
    notes = np.asarray(notes)
    keep = notes[:, 2] <= 127 if len(notes) else np.zeros(0, bool)
    notes = notes[keep] if len(notes) else notes.reshape(0, 4)
    n = len(notes)
    ev = np.zeros(2 * n + 3, EVENT)
    ev[0] = (_EV_TEMPO, int(round(60e6 / bpm)), 0, 0, 0)
    ev[1] = (_EV_PROGRAM, 0, 0, 0, 0)
    body = np.zeros(2 * n, EVENT)
    body["event"] = _EV_NOTE
    body["tick"][:n], body["tick"][n:] = notes[:, 0], notes[:, 1]
    body["param"][:n] = notes[:, 2] | (np.clip(notes[:, 3], 1, 127) << 8)
    body["param"][n:] = notes[:, 2]  # (velocity 0 = the note ends)
    if chans is not None and exact:
        body["chan"][:n] = body["chan"][n:] = np.asarray(chans, np.int64)[keep]
    elif chans is not None:
        c = np.minimum(np.asarray(chans, np.int64)[keep], 14)
        body["chan"][:n] = body["chan"][n:] = c + (c >= 9)
    if cc is not None and len(cc):
        ev = np.zeros(2 * n + len(cc) + 3, EVENT)
        ev[0], ev[1] = (_EV_TEMPO, int(round(60e6 / bpm)), 0, 0, 0), (_EV_PROGRAM, 0, 0, 0, 0)
        body = np.concatenate([body, cc])
        kind = np.r_[np.full(n, 2), np.zeros(n), np.ones(len(cc))]  # (ends, then the CCs, then starts)
    else:
        kind = np.r_[np.ones(n), np.zeros(n)]
    if orig is not None:  # (ticks are frames: on a shared frame the song's own order first, then the rule above)
        o_s, o_e, o_c = (np.asarray(a, np.int64) for a in orig)
        if len(o_s) != len(keep) or len(o_e) != len(keep) or len(o_c) != (0 if cc is None else len(cc)):
            raise ValueError("orig doesn't match the notes / cc")
        key = np.r_[o_s[keep], o_e[keep], o_c]
        ev[2:-1] = body[np.lexsort((kind, key, body["tick"]))]
    else:
        ev[2:-1] = body[np.lexsort((kind, body["tick"]))]
    ev[-1] = (_EV_END, 0, 0, ev[-2]["tick"], 0)
    return ev


def silent_list(path, bad):
    """Synth.silent_samples' files as text for a message: the first 8 by their place in the soundfont's folder,
    "…and N more", what missing / can't be read means."""
    from files.lang import tr, trn
    folder = os.path.dirname(path)

    def shown(name):
        try:
            return os.path.relpath(name, folder)
        except ValueError:  # (another drive)
            return name
    lines = [tr("synth.silent_" + why, file=shown(name)) for name, why in bad[:8]]
    if len(bad) > 8:
        lines.append(trn("synth.silent_more", len(bad) - 8, n=f"{len(bad) - 8:,}"))
    return "\n".join(lines) + "\n\n" + tr("synth.silent_why")


def _paths(paths):
    """A soundfont path or a list of them as a tuple, each once (the first place kept)."""
    return tuple(dict.fromkeys([paths] if isinstance(paths, str) else paths))


class Synth:
    """BASS started once, with a list of soundfonts (user 2026-10-25, like a MIDI driver's: each overrides the ones
    above it, so a note plays from the LAST one in the list that has its instrument; none = silent, as in other
    players). font = their handles in the list's order (() = none), font_paths = their files, font_path = the first
    one's. can_play = False when there's no sound device (render still works)."""

    def __init__(self):
        self.bass, self.midi, self.mix = load_dlls()
        self.play_device = None  # (BASS's number for the sound device, once it opened)
        if not self._init(_DEVICE_DEFAULT):
            self._init(_DEVICE_NONE)  # (sound can still be made, not played: the device is asked for again)
        self.font, self.font_paths, self.font_path = (), (), None
        self.opened = 0  # set_fonts calls so far (the same file opened again is a new font: see font_key)
        self.stale = False  # True = open the soundfont again even if it's the same file (it was picked again)
        self._lock = threading.Lock()
        self._users = {}  # font -> renders using it now (an old font is only closed when none are left)
        self._old = set()  # fonts replaced, to close once unused
        self._loading = threading.Lock()  # samples loaded by one thread at a time (see _load_samples)
        self._presets = set()  # (preset, bank) load_presets has loaded for the soundfonts open now
        self._opening = threading.RLock()  # set_fonts one at a time (Hz preview's thread, Space on the window's)

    def _load_samples(self, h):
        """The samples stream h needs, loaded one thread at a time: six at once into one soundfont crashed (with
        compacting on; together with it off, as safe as it gets). Already loaded ones cost nothing."""
        with self._loading:
            self.midi.BASS_MIDI_StreamLoadSamples(h)

    def _init(self, device):
        ok = bool(self.bass.BASS_Init(device, RATE, 0, None, None)) or \
            (self.bass.BASS_ErrorGetCode() == _ERROR_ALREADY and device == _DEVICE_DEFAULT)
        if ok and device == _DEVICE_DEFAULT:
            self.play_device = self.bass.BASS_GetDevice()
        return ok

    @property
    def can_play(self):
        """True when there's a sound device to play through, made this thread's for the stream about to be made.
        Not there at the start (headphones off) = asked again each time (hunt 2026-10-09: it stayed silent, with no
        message, until a restart)."""
        if self.play_device is None:
            self._init(_DEVICE_DEFAULT)
            if self.play_device is None:
                return False
        if self.play_device != _NO_DEVICE:
            self.bass.BASS_SetDevice(self.play_device)
        return True

    def set_font(self, path):
        """Opens one soundfont (.sf2 / .sfz) alone, see set_fonts."""
        self.set_fonts([path])

    def set_fonts(self, paths):
        """Opens the soundfonts (in the list's order: each overrides the ones before it); ones no longer listed are
        closed, ones still listed stay open (a big one takes a while), all opened again after a pick (stale).
        SynthError if one can't be read: then the ones open before stay. One call at a time (hunt 2026-10-25: the
        Hz preview's thread and Space could each take the other's closed soundfont into the list); already open as
        asked = nothing to do."""
        paths = _paths(paths)
        with self._opening:
            if self.stale or self.font_paths != paths:
                self._set_fonts(paths)

    def _set_fonts(self, paths):
        if self.stale:
            self._close_first()
        have = dict(zip(self.font_paths, self.font))
        fonts, opened = [], []
        try:
            for path in paths:
                if path not in have:
                    have[path] = self._open(path)
                    opened.append(have[path])
                fonts.append(have[path])
        except SynthError as e:
            e.path = path
            for f in opened:
                self.midi.BASS_MIDI_FontFree(f)
            raise
        with self._lock:
            old = set(self.font) - set(fonts)
            self.font, self.font_paths, self.font_path = tuple(fonts), paths, paths[0] if paths else None
            self.opened, self.stale = self.opened + 1, False
            self._old |= old
            self._presets = set()  # (another list: each sound may be heard from another soundfont now)
        self._free_unused()

        def size(path):
            try:
                return f"{os.path.getsize(path) / 2 ** 20:.0f} MB"
            except OSError:
                return "size ?"
        errors.note("soundfont", "; ".join(f"{os.path.basename(p)}, {size(p)}" for p in paths))

    def _open(self, path):
        """BASSMIDI's handle for one soundfont, checked. SynthError if it can't be read."""
        if path.lower().endswith(".sfz"):
            try:
                spaced = sfz.read(path)[1]
            except OSError:
                spaced = False  # (BASSMIDI says it can't be read)
            if spaced:  # (opens, silent, and crashed Spiderweb when it was closed: refused before BASSMIDI sees it)
                raise SynthError("synth.sfz_spaced", name=os.path.basename(path))
        font = self._font_init(path)
        if not font:
            err = self.bass.BASS_ErrorGetCode()
            try:
                bad = self.silent_samples(path)[1] if path.lower().endswith(".sfz") else []
            except OSError:
                bad = []  # (the .sfz itself gone or unreadable: the plain "couldn't be read")
            if bad:  # (an SFZ with nothing left that plays: the files to blame listed)
                raise SynthError("synth.bad_font_files", name=os.path.basename(path), files=silent_list(path, bad))
            raise SynthError("synth.bad_font", name=os.path.basename(path), err=err)
        # A packed soundfont opens even when its samples' format can't be read (FLAC / WavPack need BASS add-ons
        # we don't ship): its notes would be silent, so the piano is loaded now to find out
        if path.lower().endswith(".sf2pack") and not self.midi.BASS_MIDI_FontLoad(font, 0, 0) and \
                self.bass.BASS_ErrorGetCode() == _ERROR_CODEC:
            self.midi.BASS_MIDI_FontFree(font)
            raise SynthError("synth.pack_codec", name=os.path.basename(path))
        return font

    def _close_first(self):
        """The open soundfonts let go before the same files are opened again: BASSMIDI shares sample files between
        open copies, so a sample that failed stays silent while any copy is open (measured 2026-10-16). Never waits
        (it slept up to 3 s on the window's thread, freeze hunt 2026-11-29): copies still making sound (a ringing
        loaded MIDI, pieces) are closed by _give once nothing uses them. TRADE-OFF: until then a fresh copy may still
        share a failed sample with the old one (silent until the old sound has died away); every copy not in use is
        closed right here as before."""
        with self._lock:
            old, self.font, self.font_paths, self.font_path = self.font, (), (), None
            self._old |= set(old)
            self._presets = set()
        self._free_unused()

    def busy_now(self):
        """True when taking a soundfont open or the sample loading right now would wait for another thread (Rendered
        ahead / Hz preview pieces, warm_piano, load_presets, ready_builtin): the window opens the synth apart then."""
        for lock in (self._opening, self._loading):
            if not lock.acquire(blocking=False):
                return True
            lock.release()
        return False

    def _font_init(self, path):
        """BASSMIDI's handle for the soundfont at path (0 = it can't be read). File names: UTF-16 on Windows, UTF-8
        bytes elsewhere."""
        return (self.midi.BASS_MIDI_FontInit(path, _UNICODE) if WINDOWS else
                self.midi.BASS_MIDI_FontInit(os.fsencode(path), 0))

    def needs_open(self, paths):
        """True when paths (one or a list) aren't the open soundfonts, or they were picked again (BASSMIDI keeps a
        sample that failed once silent until the font is opened anew, also after the file comes back: hunt
        2026-10-16)."""
        return self.font_paths != _paths(paths) or self.stale

    @property
    def font_key(self):
        """Which opening of which soundfonts is in use (None = none): recordings of it are good while it's the same."""
        return (self.font_paths, self.opened) if self.font_paths else None

    def set_stream_fonts(self, h, fonts):
        """Stream h plays from fonts (handles in the list's order: each overrides the ones before it, so BASSMIDI,
        which uses the first it's given first, gets them backwards), every preset of each."""
        arr = (_Font * len(fonts))(*[_Font(f, -1, 0) for f in reversed(fonts)])
        self.midi.BASS_MIDI_StreamSetFonts(h, arr, len(fonts))

    def silent_samples(self, path, cancel=None):
        """(An .sfz) (samples, [(file name, "missing" / "unreadable")], refused): the sample files it names that the
        synth can't play, so their sounds are missing. BASSMIDI opens such an SFZ without a word, unless nothing
        is left that plays (refused = True: set_font then says "couldn't be read" with the list). Which formats
        play depends on the PC (measured on Windows: WAV, OGG, MP3, FLAC through Windows' own decoder yes; Opus
        no), so each file is opened, not judged by its name. cancel() = True stops early (what was found so far)."""
        try:
            names, spaced = sfz.read(path, cancel)
        except sfz.Stopped:
            return 0, [], False
        bad = []
        for i, name in enumerate(names):
            if cancel is not None and i % 50 == 0 and cancel():
                return 0, [], False  # (stopped: the SFZ isn't opened either)
            if not os.path.isfile(name):
                bad.append((name, "missing"))
                continue
            h = self.bass.BASS_StreamCreateFile(0, name if WINDOWS else os.fsencode(name), 0, 0,
                                                _STREAM_DECODE | (_UNICODE if WINDOWS else 0))
            if h:
                self.bass.BASS_StreamFree(h)
            else:
                bad.append((name, "unreadable"))
        refused = spaced
        if bad and not spaced:  # (never opened when spaced: freeing it crashes)
            font = self._font_init(path)
            refused = not font
            if font:
                self.midi.BASS_MIDI_FontFree(font)
        return len(names), bad, refused

    def _take(self):
        """The fonts to use, counted as in use until _give."""
        with self._lock:
            fonts = self.font
            for f in fonts:
                self._users[f] = self._users.get(f, 0) + 1
        return fonts

    def _give(self, fonts):
        with self._lock:
            for f in fonts:
                self._users[f] -= 1
        self._free_unused()

    def _free_unused(self):
        with self._lock:
            gone = [f for f in self._old if not self._users.get(f)]
            self._old.difference_update(gone)
        for f in gone:
            self.midi.BASS_MIDI_FontFree(f)

    def warm_up(self):
        """Loads the soundfont's piano (program 0) now, so the first piece of sound doesn't wait for it."""
        ev = events(np.array([[0, 1, 60, 1]]), 960, 120)
        h = self.midi.BASS_MIDI_StreamCreateEvents(ev.ctypes.data, 960, _STREAM_DECODE | _SAMPLE_FLOAT, RATE)
        if h:
            used = self._take()
            self.set_stream_fonts(h, used)
            self._load_samples(h)
            self.bass.BASS_StreamFree(h)
            self._give(used)

    def warm_piano(self, ms=WARM_MS):
        """The first ms of every piano (program 0) sound loaded now, from the soundfont it's heard from (the last in
        the list that has one). Built-in BASSMIDI's own stream is a live one: BASSMIDI can't load its sounds ahead
        (StreamLoadSamples does nothing there), so the first play read them from the disk while playing and
        stuttered (user 2026-10-25: at every Spiderweb start, soundfonts on a hard disk; hunt measured up to 2.1 ms
        of each 5 ms piece the first time, 0.1 ms after). The rest of each sound loads as it plays, quickly."""
        fonts = self._take()
        try:
            with self._loading:
                for f in reversed(fonts):
                    if self.midi.BASS_MIDI_FontLoadEx(f, 0, 0, ms, _FONTLOAD_TIME):
                        break
        finally:
            self._give(fonts)

    @staticmethod
    def _wanted(programs, kits):
        return [(p, -1) for p in sorted(programs)] + [(k, 128) for k in sorted(kits)]

    def presets_missing(self, programs, kits):
        """True when load_presets still has something to load for these."""
        return any(key not in self._presets for key in self._wanted(programs, kits))

    def load_presets(self, programs, kits):
        """The whole sounds of these programs (every bank) and drum kits (bank 128) loaded now, each from the
        soundfont it's heard from (the last in the list that has it; hunt 2026-10-25: loading it into every one
        took seconds and memory for nothing), one thread at a time (_load_samples' rule), so playing a file that
        switches to them never loads any (a loaded MIDI's program changes, play_loaded.preload; whole sounds: up to
        16 synths play it side by side, and sounds loading while they play is what crashed with an SFZ). Ones no
        soundfont has: skipped. Done once per set of soundfonts (set_fonts starts again)."""
        fonts = self._take()
        try:
            with self._loading:
                for key in self._wanted(programs, kits):
                    if key in self._presets:
                        continue
                    for f in reversed(fonts):
                        if self.midi.BASS_MIDI_FontLoad(f, *key):
                            break
                    with self._lock:
                        if self.font == fonts:  # (still the soundfonts it was loaded for)
                            self._presets.add(key)
        finally:
            self._give(fonts)

    def ring_after(self, keys, most):
        """Seconds the soundfont's sound (program 0, no reverb / chorus) goes on after a note is let go: the longest
        of `keys`, each played loud alone, at most `most` (one still sounding then counts as most)."""
        gate, longest = RATE // 4, 0.0
        for k in keys:
            st = {}
            self.render(events(np.array([[0, gate, k, 127]]), RATE, 60), RATE, 0, gate + int(most * RATE), 64,
                        nofx=True, stats=st)
            if "end" not in st:
                return float(most)
            longest = max(longest, (st["end"] - gate) / RATE)
        return longest

    def render(self, ev, ppq, start, frames, voices, nofx=False, cancel=None, progress=None, stats=None, pre=None):
        """`frames` frames of sound from `start` (frames from the song's start) as float32 rows (left, right).
        cancel = a threading.Event (set = stop: returns None); progress(frames done) after every piece;
        stats (a dict) gets "voices" = the most voices used at once, and "end" = the frame where all sound has died
        away after the last note, if that's in this stretch. pre = frames made before `start` and thrown away
        (None = PREROLL; more for a note still held there: BASSMIDI never sounds a note struck before the start)."""
        if not self.font:
            raise SynthError("synth.no_font")
        bass = self.bass
        flags = _STREAM_DECODE | _SAMPLE_FLOAT | _MIDI_DECAYEND | (_MIDI_NOFX if nofx else 0)
        h = self.midi.BASS_MIDI_StreamCreateEvents(ev.ctypes.data, ppq, flags, RATE)
        if not h:
            raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
        sf = self._take()
        try:
            self.set_stream_fonts(h, sf)
            bass.BASS_ChannelSetAttribute(h, _ATTRIB_MIDI_VOICES, float(voices))
            self._load_samples(h)
            # past the last note (the stream can't jump there): from PREROLL before the last note ends, so the
            # ring after it is heard
            length = bass.BASS_ChannelGetLength(h, _POS_BYTE) // 8
            pre = int(PREROLL * RATE) if pre is None else max(0, int(pre))
            at = min(start - min(start, pre), max(0, length - int(PREROLL * RATE)))
            early = start - at
            out = np.zeros((early + frames, 2), np.float32)
            if at and not bass.BASS_ChannelSetPosition(h, at * 8, _POS_BYTE):
                return out[early:]  # (a failed jump would start from the song's start instead)
            return self._decode(h, out, at, early, cancel, progress, stats)
        finally:
            bass.BASS_StreamFree(h)
            self._give(sf)

    def _decode(self, h, out, at, early, cancel, progress, stats):
        """Stream h's sound into out (early frames thrown away at its start); at = the song frame out starts at."""
        bass = self.bass
        done, most, used = 0, 0.0, ctypes.c_float()
        while done < len(out):
            if cancel is not None and cancel.is_set():
                return None
            n = min(PIECE, len(out) - done)
            got = bass.BASS_ChannelGetData(h, out[done:].ctypes.data, (n * 8) | _DATA_FLOAT)
            if got <= 0:  # (the ring after the last note has died away: silence from here)
                if stats is not None:
                    stats["end"] = at + done
                break
            done += got // 8
            if stats is not None and bass.BASS_ChannelGetAttribute(h, _ATTRIB_MIDI_VOICES_ACTIVE,
                                                                   ctypes.byref(used)):
                most = max(most, used.value)
            if progress and done > early:
                progress(done - early)
        if stats is not None:
            stats["voices"] = int(most)
        return out[early:]

    def render_file(self, data, skip, frames, voices, start, cancel=None, progress=None, stats=None, nofx=False):
        """A piece MIDI FILE in memory (Rendered ahead with a loaded MIDI, PLAN.md L4: the same bytes the graphics
        card gets, ahead_loaded.LoadedSong.midi) made into sound: its first `skip` frames made and thrown away (the
        early start, where the notes still held are struck), then `frames` frames, as render's. start = the song
        frame the kept part starts at (stats "end"). BASSMIDI reads the file's port events itself (ports over 7 fold
        onto 0-7)."""
        if not self.font:
            raise SynthError("synth.no_font")
        bass = self.bass
        held = (ctypes.c_char * len(data)).from_buffer(data) if isinstance(data, bytearray) else \
            ctypes.create_string_buffer(bytes(data), len(data))
        flags = _STREAM_DECODE | _SAMPLE_FLOAT | _MIDI_DECAYEND | _MIDI_NOCROP | (_MIDI_NOFX if nofx else 0)
        h = self.midi.BASS_MIDI_StreamCreateFile(_FILE_MEM, ctypes.addressof(held), 0, len(data), flags, RATE)
        if not h:
            raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
        sf = self._take()
        try:
            self.set_stream_fonts(h, sf)
            bass.BASS_ChannelSetAttribute(h, _ATTRIB_MIDI_VOICES, float(voices))
            self._load_samples(h)  # (every instrument the piece uses: before its sound is made, never on demand)
            skip = max(0, int(skip))
            return self._decode(h, np.zeros((skip + frames, 2), np.float32), start - skip, skip, cancel, progress,
                                stats)
        finally:
            bass.BASS_StreamFree(h)
            self._give(sf)
            del held

    def close(self):
        """(After every render has finished.)"""
        for f in self._old | set(self.font):
            self.midi.BASS_MIDI_FontFree(f)
        self._old.clear()
        self.font, self.font_paths, self.font_path = (), (), None
        self.bass.BASS_Free()


class Limiter:
    """Keeps the sound under CEILING, like a mastering limiter: turns down at once where it's too loud (looking one
    block ahead, so nothing gets through) and back up slowly (RELEASE). Output is DELAY frames late."""
    BLOCK = 64
    DELAY = 2 * BLOCK
    CEILING = 0.5
    RELEASE = 0.3  # seconds to come back up by about two thirds

    def __init__(self):
        self.inp = np.zeros((self.BLOCK, 2), np.float32)  # not turned yet (the last block waits for the next one)
        self.out = [np.zeros((self.BLOCK, 2), np.float32)]  # turned, not handed out yet
        self.env, self.gain = self.CEILING, 1.0
        self.fall = math.exp(-self.BLOCK / (self.RELEASE * RATE))

    def process(self, x):
        """x = float32 rows (left, right); returns as many rows, DELAY frames late."""
        B = self.BLOCK
        inp = self.inp = np.concatenate([self.inp, x])
        k = len(inp) // B - 1  # blocks that have the next block to look at
        if k > 0:
            peaks = np.abs(inp[:(k + 1) * B]).reshape(k + 1, -1).max(axis=1)
            ahead = np.maximum(peaks[:-1], peaks[1:])
            env, fall, top = self.env, self.fall, self.CEILING
            gains = np.empty(k + 1)
            gains[0] = self.gain
            for i in range(k):
                env = max(float(ahead[i]), env * fall)
                gains[i + 1] = top / max(env, top)
            self.env, self.gain = env, gains[-1]
            t = (np.arange(1, B + 1) / B)[None, :]
            ramp = (gains[:-1, None] * (1 - t) + gains[1:, None] * t).reshape(-1, 1)
            self.out.append(inp[:k * B] * ramp.astype(np.float32))
            self.inp = inp[k * B:]
        out = np.concatenate(self.out)
        self.out = [out[len(x):]]
        return out[:len(x)]


class Player:
    """Plays sound through the default sound device. pull(n) is asked for up to n frames (float32 rows) at a
    time, from BASS's own thread: rows = play them, None = not ready yet (silence; the song waits there), an empty
    array = the end. Limiter + volume (0..1) on the way out. position() = the frame of pull's sound heard now.
    buffer = seconds of sound BASS keeps ready (None: its own half second; the live keys want a short one)."""

    def __init__(self, synth, pull, volume=0.8, buffer=None, limiter=None):
        self.synth, self.pull, self.volume = synth, pull, volume
        self.limiter = limiter or Limiter()  # (anything with process(x) and DELAY: Rendered ahead's own)
        self.heard = deque()  # (stream frame, song frame or None = silence, count): what was handed to BASS
        self.written = 0
        self.fed = 0  # song frames handed over (the limiter holds the last Limiter.DELAY of them)
        self.lock = threading.Lock()  # (held while filling: remap() moves the song frames between fills)
        self._proc = _STREAMPROC(self._fill)  # (kept: BASS calls it)
        self.handle = synth.bass.BASS_StreamCreate(RATE, 2, _SAMPLE_FLOAT, self._proc, None)
        if not self.handle:
            raise SynthError("synth.failed", err=synth.bass.BASS_ErrorGetCode())
        if buffer is not None:
            synth.bass.BASS_ChannelSetAttribute(self.handle, _ATTRIB_BUFFER, float(buffer))
            # BASS refills every "update period" (100 ms to start): one longer than the buffer plays it, then
            # silence till the next refill (measured: 0.06 s buffer = 60 % of the sound, a 10-a-second stutter)
            ms = max(5, int(buffer * 1000 / 4))
            if synth.bass.BASS_GetConfig(_CONFIG_UPDATEPERIOD) > ms:
                synth.bass.BASS_SetConfig(_CONFIG_UPDATEPERIOD, ms)

    def _fill(self, handle, buffer, length, user):
        with self.lock:
            return self._fill_now(buffer, length)

    def remap(self, f):
        """The song frames already handed over (heard / fed) turned by f (old song frame -> new: a tempo change while
        playing, Rendered ahead). Call with self.lock held (no fill in between)."""
        self.fed = int(f(self.fed))
        self.heard = deque((w, None if s is None else int(f(s)), n) for w, s, n in self.heard)

    def _fill_now(self, buffer, length):
        n = length // 8
        out = np.frombuffer((ctypes.c_float * (n * 2)).from_address(buffer), np.float32).reshape(n, 2)
        if not self.handle:  # (fading out after stop: nothing more from pull)
            out[:] = 0
            return length
        parts, m, end = [], 0, False  # (pull may hand over less than asked, e.g. up to the end of a piece: ask again)
        while m < n:
            try:
                got = self.pull(n - m)
            except Exception:
                from files.errors import write_log
                write_log(*sys.exc_info(), "synth player")
                got = np.zeros((0, 2), np.float32)
            if got is None:
                break
            if not len(got):
                end = True
                break
            parts.append(np.asarray(got, np.float32))
            m += len(got)
        if m:
            out[:m] = self.limiter.process(np.concatenate(parts)) * self.volume
            self.heard.append((self.written, self.fed - self.limiter.DELAY, m))
            self.written += m
            self.fed += m
        if end:
            return (m * 8) | _STREAMPROC_END
        if m < n:  # (not made yet: silence, and the song waits)
            out[m:] = 0
            self.heard.append((self.written, None, n - m))
            self.written += n - m
        return length

    def play(self, start=0):
        """Starts playing; start = the song frame pull() will be asked for first (only used by position)."""
        self.fed = start
        self.synth.bass.BASS_ChannelPlay(self.handle, 0)

    def position(self):
        """The song frame heard right now (None = silence is playing, e.g. waiting for the render)."""
        now = self.synth.bass.BASS_ChannelGetPosition(self.handle, _POS_BYTE) // 8
        while len(self.heard) > 1 and self.heard[1][0] <= now:
            self.heard.popleft()
        if not self.heard:
            return None
        at, song, n = self.heard[0]
        return None if song is None else song + min(now - at, n)

    def active(self):
        """False once the end was played (or it was stopped)."""
        return bool(self.handle) and self.synth.bass.BASS_ChannelIsActive(self.handle) != 0

    def stop(self, fade=True):
        """Stops: a quick fade out (FADE_MS, so it doesn't click), then the stream is freed."""
        h, self.handle = self.handle, 0
        if not h:
            return
        bass = self.synth.bass
        if fade and bass.BASS_ChannelIsActive(h) and bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, -1.0, FADE_MS):
            # (-1 = stops when faded; the timer keeps this Player, so its _proc lives while BASS may still call it)
            timer = threading.Timer(FADE_MS / 1000 + 0.1, lambda: (bass.BASS_StreamFree(h), self))
            timer.daemon = True
            timer.start()
        else:
            bass.BASS_ChannelStop(h)
            bass.BASS_StreamFree(h)


# Built-in BASSMIDI's limiter (Live.set_limiter): Limiter's way (gain worked out per block, looking one block ahead,
# ceiling at full volume) but with all it keeps in one row of numbers, so BASS's sound thread can run it as compiled
# code that never waits for Python (the own loops' limit_dsp, native.limiter) or else live_limit below (the same
# maths; dev/tests/live_limiter.py compares them). Switched on / off, it fades between the plain and the limited
# sound over LIM_FADE (a cut clicks: the limited sound is LIM_DELAY frames late); the first LIM_DELAY frames after
# it's put on the stream stay plain (nothing late to fade to yet).
# A loaded MIDI's synths are mixed into ONE stream first (LiveGroup's mixer, BASSmix) and limited there, on the real
# mix like the driver (user 2026-10-30: each synth limited alone added up past full volume and clipped; then turning
# down by the sum of all their peaks was up to 6 dB quieter than the driver: dev/scratch/limiter_loopback.py).
# Streams still limited apart (the main synth beside a group's mixer) share _LIM_ALL: each has a slot (its handle,
# its loudness lately, its row) and turns down by their loudness together (the sum of their peaks is never under the
# peak of their sum). One stream alone = its own loudness only.
LIM_BLOCK, LIM_DELAY, LIM_RING = 64, 128, 256  # frames: a gain per block, the limited sound this late, frames kept
LIM_N, LIM_ON, LIM_MIX, LIM_ENV, LIM_G0, LIM_G1, LIM_PEAK, LIM_PREV = range(8)  # (the row: then the kept frames)
LIM_HEAD = 8
LIM_SIZE = LIM_HEAD + 2 * LIM_RING
LIM_CEILING = 1.0  # full volume (the driver's limiter plugin at its defaults)
LIM_FALL = math.exp(-LIM_BLOCK / (Limiter.RELEASE * RATE))
LIM_FADE = 0.005  # seconds
LIM_STEP = 1 / (LIM_FADE * RATE)
LIM_SLOTS = 64  # (streams limited at once: the main synth + groups' mixers, one closing while the next opens)
LIM_TOP = 2 * LIM_SLOTS  # (_LIM_ALL: handles, then loudness, then each slot's row)
LIM_ALL = LIM_TOP + LIM_SLOTS * LIM_SIZE
_LIM_ALL = np.zeros(LIM_ALL)  # (never freed: BASS's threads read it)
_lim_lock = threading.Lock()
DC_HZ = 15.0  # DC blocker (Rendered ahead): a high-pass this low, as Kestrel's --dc-blocker


def dc_coefficients(hz=DC_HZ):
    """The RBJ cookbook's 2nd-order high-pass at Q = 1/sqrt(2) (Kestrel's DcBlocker): b0, b1, b2, a1, a2."""
    w0 = 2 * math.pi * hz / RATE
    sin, cos = math.sin(w0), math.cos(w0)
    alpha = sin / math.sqrt(2)
    a0 = 1 + alpha
    return np.array([(1 + cos) / 2 / a0, -(1 + cos) / a0, (1 + cos) / 2 / a0, -2 * cos / a0, (1 - alpha) / a0])


def dc_block(x, c, z):
    """x (frames, 2) float32 high-passed in place: c = dc_coefficients(), z = (2, 2) float64 state (z1, z2 a
    channel), kept between calls. Compiled: the own loops library's dc_block."""
    b0, b1, b2, a1, a2 = c[0], c[1], c[2], c[3], c[4]
    for i in range(x.shape[0]):
        for ch in range(2):
            s = np.float64(x[i, ch])
            y = b0 * s + z[ch, 0]
            z[ch, 0] = b1 * s - a1 * y + z[ch, 1]
            z[ch, 1] = b2 * s - a2 * y
            x[i, ch] = y


def limit_state():
    st = np.zeros(LIM_SIZE)
    st[LIM_G0], st[LIM_G1] = 1.0, 1.0
    return st


def lim_take(handle):
    """A free slot for this stream's limiter (its row reset), or None when all are in use."""
    with _lim_lock:
        for i in range(LIM_SLOTS):
            if not _LIM_ALL[i]:
                _LIM_ALL[LIM_TOP + i * LIM_SIZE:LIM_TOP + (i + 1) * LIM_SIZE] = limit_state()
                _LIM_ALL[LIM_SLOTS + i] = 0.0
                _LIM_ALL[i] = handle  # (last: the sound thread finds the slot only once it's ready)
                return i
    return None


def lim_give(slot):
    with _lim_lock:
        _LIM_ALL[slot] = 0.0
        _LIM_ALL[LIM_SLOTS + slot] = 0.0


def lim_row(slot):
    return _LIM_ALL[LIM_TOP + slot * LIM_SIZE:LIM_TOP + (slot + 1) * LIM_SIZE]


def live_limiter():
    """live_limit, by the own library when it's loaded (lim.rs, the very same sound and state; ~40x quicker:
    Rendered ahead's OmniMIDI limiter took ~12 ms a second of sound in NumPy, 2026-12-18), else live_limit. x =
    contiguous float32 rows (left, right), changed in place, as live_limit; anything else = live_limit."""
    from files import native, speed
    dll = getattr(speed.loops(), "dll", None)
    if dll is None or native.limiter(dll) is None:
        return live_limit

    def run(st, x, loud, slot):
        ok = (x.dtype == np.float32 and x.ndim == 2 and x.shape[1] == 2 and x.flags.c_contiguous
              and st.dtype == np.float64 and st.flags.c_contiguous and len(st) == LIM_SIZE
              and loud.dtype == np.float64 and loud.flags.c_contiguous and len(loud) >= LIM_SLOTS)
        if not ok or dll.sw_limit_live(st.ctypes.data, x.ctypes.data, len(x), loud.ctypes.data, slot) != 0:
            live_limit(st, x, loud, slot)  # (the library refuses only before any change: bad numbers)
    return run


def live_limit(st, x, loud, slot):
    """The limiter without the own loops: x = float32 rows (left, right), changed in place; st = limit_state()'s row,
    loud = every limited stream's loudness lately (slot = this one's)."""
    ring = st[LIM_HEAD:].reshape(LIM_RING, 2)
    m, i = len(x), 0
    while i < m:  # (in pieces ending at block ends)
        n = int(st[LIM_N])
        k = min(m - i, LIM_BLOCK - n % LIM_BLOCK)
        a = x[i:i + k].astype(np.float64)
        r = n % LIM_RING
        ring[r:r + k] = a
        st[LIM_PEAK] = max(st[LIM_PEAK], np.abs(a).max())
        d = n - LIM_DELAY
        steps = LIM_STEP * np.arange(1, k + 1)
        if st[LIM_ON]:
            mix = np.minimum(1.0, st[LIM_MIX] + steps) if d >= 0 else np.full(k, st[LIM_MIX])
        else:
            mix = np.maximum(0.0, st[LIM_MIX] - steps)
        if d >= 0:
            t = (d % LIM_BLOCK + np.arange(1, k + 1)) / LIM_BLOCK
            gain = st[LIM_G0] * (1 - t) + st[LIM_G1] * t
            r = d % LIM_RING
            y = ring[r:r + k] * gain[:, None]
            x[i:i + k] = a * (1 - mix)[:, None] + y * mix[:, None]
        else:
            x[i:i + k] = a * (1 - mix)[:, None]
        st[LIM_MIX] = mix[-1]
        n += k
        st[LIM_N] = n
        if n % LIM_BLOCK == 0:  # a block made: the gain at the end of the one before it (the next to come out)
            if n >= 2 * LIM_BLOCK:
                st[LIM_ENV] = max(st[LIM_PREV], st[LIM_PEAK], st[LIM_ENV] * LIM_FALL)
                loud[slot] = st[LIM_ENV]
                st[LIM_G0], st[LIM_G1] = st[LIM_G1], LIM_CEILING / max(loud.sum(), LIM_CEILING)
            st[LIM_PREV], st[LIM_PEAK] = st[LIM_PEAK], 0.0
        i += k


# Built-in BASSMIDI's Limiter list (user 2026-11-30: the same list as Kestrel's + Rendered ahead's, each its own pick):
# the connector's numbers 0 Off / 1 Brickwall / 2 Balanced, then 3 = the OmniMIDI-style one above (LIM_*)
LIMIT_OFF, LIMIT_BRICKWALL, LIMIT_BALANCED, LIMIT_OMNI = 0, 1, 2, 3
LIMITER_ORDER = (2, 1, 3, 0)  # (shown Balanced, Brickwall, OmniMIDI, Off)
STAGE_SWAP_S = 0.01  # (Balanced / Brickwall put on or taken off while playing: the sound dipped this long, no click)


def stage_ready():
    """Built-in BASSMIDI can use Kestrel's stage here (the own loops' bridge + a connector with it): Balanced /
    Brickwall / OmniMIDI with a ceiling; False = our own OmniMIDI-style limiter for all (Settings' tip says so)."""
    from files import speed
    fast = speed.loops()
    if getattr(fast, "stage_dsp", None) is None or struct.calcsize("P") != 8:
        return False
    from files import kestrel
    try:
        return getattr(kestrel.load(), "kb_stage_new", None) is not None
    except SynthError:
        return False


def _make_stage(mode, ceiling_db, linked=False):
    """Kestrel's own output stage for a BASS stream: (kestrel.Stage, the own loops' sw_stage_dsp), or None without
    the connector (0.7.0) or the own loops (64-bit): the caller falls back to the OmniMIDI-style limiter."""
    from files import speed
    fast = speed.loops()
    dsp = getattr(fast, "stage_dsp", None) if fast is not None else None
    if dsp is None or struct.calcsize("P") != 8:
        return None
    from files import kestrel
    if mode == LIMIT_OMNI and not kestrel.omni_here():
        return None
    st = kestrel.Stage.make(mode, ceiling_db, False, linked)
    return (st, dsp) if st is not None else None


class _Limited:
    """The driver's optional limiter on a playing stream (a Live, or a LiveGroup's mixer): synth, handle and _lock are
    the owner's; set_limiter puts it on or takes it off."""
    synth: "Synth"
    handle: int
    _lock: threading.Lock
    dsp, st, _proc, slot = 0, None, None, None
    _clip_proc = None
    # (Balanced / Brickwall / OmniMIDI: Kestrel's stage, its DSP, the two numbers BASS hands it, mode + ceiling)
    stage, stage_dsp, _stage_proc, _stage_user, stage_key, _stage_gen = None, 0, None, None, None, 0
    _dipped, _full_vol = False, 1.0  # (a swap's volume dip under way; the stream's own volume, Live sets it)

    def set_limiter(self, mode, ceiling_db=0.0, linked=False):
        """mode = LIMIT_*; ceiling_db = the stage's ceiling. Balanced / Brickwall / OmniMIDI = Kestrel's own stage
        (OmniMIDI = its Omni, user 2026-11-30: the same as Kestrel live's, ceiling used); without the connector or the
        own loops = our own OmniMIDI-style one below (full volume, no ceiling). True = that own one always (older
        callers, its tests), False / None = off."""
        own_only = mode is True
        mode = LIMIT_OMNI if mode is True else LIMIT_OFF if mode is False or mode is None else int(mode)
        key, made = None, None
        if mode != LIMIT_OFF and not own_only:
            key = (mode, round(float(ceiling_db), 1), bool(linked) and mode == LIMIT_OMNI)
            if key != self.stage_key:
                made = _make_stage(*key)
                if made is None:
                    key = None
        self._set_omni(mode != LIMIT_OFF and key is None)
        if key != self.stage_key:
            self._swap_stage(made, key)

    def _swap_stage(self, made, key):
        """Kestrel's stage put on (made) / taken off (None). While playing the sound dips for STAGE_SWAP_S around it
        (its sound is late by the stage's look-ahead: a straight swap clicks); the old stage freed once BASS can't
        call it any more."""
        with self._lock:
            if not self.handle:
                if made is not None:
                    made[0].close()
                return
            self._stage_gen += 1
            gen, h, bass = self._stage_gen, self.handle, self.synth.bass
            self.stage_key = key
            # (back up to the stream's own volume, never one read mid-dip, and only by the NEWEST change: quick
            # changes once left it at half / silent for good, hunt 2026-11-30)
            playing = self._dipped or bass.BASS_ChannelIsActive(h) == 1
            if playing:
                self._dipped = True
                bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, 0.0, round(STAGE_SWAP_S * 1000))

        def put():
            old = None
            with self._lock:
                if gen != self._stage_gen or not self.handle:  # (a later change / closed meanwhile)
                    if made is not None:
                        made[0].close()
                    return
                if self.stage_dsp:
                    bass.BASS_ChannelRemoveDSP(h, self.stage_dsp)
                    old = self.stage
                self.stage, self.stage_dsp = None, 0
                if made is not None:
                    st, dsp = made
                    user = (ctypes.c_uint64 * 2)(ctypes.cast(st.d.kb_stage_process, ctypes.c_void_p).value, st.handle)
                    proc = _DSPPROC(dsp.address)
                    d = bass.BASS_ChannelSetDSP(h, proc, ctypes.addressof(user), 0)
                    if d:  # (kept: BASS calls the proc with the numbers)
                        self.stage, self.stage_dsp, self._stage_proc, self._stage_user = st, d, proc, user
                    else:
                        st.close()
                        self.stage_key = None
                if self._dipped:
                    self._dipped = False
                    bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, self._full_vol, round(STAGE_SWAP_S * 1000))
            if old is not None:  # (BASS may be inside its DSP right now: freed a moment later)
                timer = threading.Timer(0.5, old.close)
                timer.daemon = True
                timer.start()

        if playing:
            timer = threading.Timer(STAGE_SWAP_S + 0.01, put)
            timer.daemon = True
            timer.start()
        else:
            put()

    def _clip_on(self):
        """Every sample past full volume cut to it, after the limiter (on or off), the rest as made: a dense wall went
        ~40 dB over and Windows' own mixer limited it, then let it creep back up for seconds (user 2026-11-18,
        test live_clip). Only the own loops' C function (BASS's sound thread never waits for Python);
        without it the sound goes out as made, as before."""
        from files import speed
        fast = speed.loops()
        clip = getattr(fast, "clip_dsp", None) if fast is not None else None
        if clip is None or struct.calcsize("P") != 8:
            return
        self._clip_proc = _DSPPROC(clip.address)  # (kept: BASS calls it)
        self.synth.bass.BASS_ChannelSetDSP(self.handle, self._clip_proc, None, -1000)  # (lowest: after the limiter)

    def _no_limiter(self):
        self.dsp, self.st, self._proc, self.slot = 0, None, None, None  # (_proc kept: BASS holds on to it)

    def _set_omni(self, on):
        """The OmniMIDI-style limiter: heard at once (faded over LIM_FADE). Turned off, it leaves the stream once
        faded out."""
        with self._lock:
            if not self.handle:
                return
            if on and not self.dsp:
                slot = lim_take(self.handle)
                if slot is None:  # (64 streams limited at once: this one plays as made)
                    return
                from files import speed
                fast = speed.loops()
                dsp = getattr(fast, "limit_dsp", None) if fast is not None else None
                if dsp is not None and struct.calcsize("P") == 8:  # (compiled code calls the plain C way: 64-bit)
                    self._proc = _DSPPROC(dsp.address)
                else:
                    self._proc = _DSPPROC(self._limit)
                self.slot, self.st = slot, lim_row(slot)
                self.dsp = self.synth.bass.BASS_ChannelSetDSP(self.handle, self._proc, _LIM_ALL.ctypes.data, 0)
                if not self.dsp:
                    lim_give(slot)
                    self.slot = None
            if self.dsp:
                self.st[LIM_ON] = 1.0 if on else 0.0
                if not on:
                    self._let_go_later()

    def _let_go_later(self):
        timer = threading.Timer(LIM_FADE + 0.05, self._let_go)
        timer.daemon = True
        timer.start()

    def _let_go(self):
        with self._lock:
            if not self.dsp or not self.handle or self.st[LIM_ON]:
                return
            if self.st[LIM_MIX] > 0:  # (not faded out yet: the sound device stalled)
                self._let_go_later()
                return
            self.synth.bass.BASS_ChannelRemoveDSP(self.handle, self.dsp)
            self.dsp = 0
            lim_give(self.slot)
            self.slot = None

    def _limit(self, dsp, channel, buf, length, user):
        """(BASS's sound thread, without the own loops) A piece just made, turned down in place where too loud."""
        try:
            slot = self.slot
            if slot is not None:
                live_limit(lim_row(slot), np.ctypeslib.as_array(ctypes.cast(buf, ctypes.POINTER(ctypes.c_float)),
                                                                (length // 8, 2)), _LIM_ALL[LIM_SLOTS:LIM_TOP], slot)
        except Exception:  # (never into BASS's thread: that piece just plays as made)
            pass

    def _fade_free(self, free):
        """Takes the handle away and calls free(handle) after a quick fade out like Player.stop (cut off mid-sound
        it clicked; the timer keeps self, so the limiter's _proc lives while BASS may still call it), then lets go of
        the limiter's slot (it works to the end of the fade)."""
        with self._lock:
            h, self.handle = self.handle, 0
            slot, self.slot = self.slot, None
            stage, self.stage, self.stage_key = self.stage, None, None
        if not h:
            return
        bass = self.synth.bass

        def done():
            free(h)
            if slot is not None:
                lim_give(slot)
            if stage is not None:  # (its stream freed: BASS calls its DSP no more)
                stage.close()

        if bass.BASS_ChannelIsActive(h) and bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, -1.0, FADE_MS):
            timer = threading.Timer(FADE_MS / 1000 + 0.1, lambda: (done(), self))
            timer.daemon = True
            timer.start()
        else:
            done()


class Live(_Limited):
    """A BASSMIDI stream with LIVE_CHANNELS channels (0-15 as on any GM synth, but 10 is a piano too; 16-95 =
    ports 2-6's channels, 16 each, for a Hz bass's own channel per note; 96-114 = 31-EDO's, each retuned once
    here, playback.edo_tuning) that sounds each message the moment it's sent, set up like the
    common BASSMIDI MIDI-out driver (user, 2026-10-07: Player's Limiter + Python feeding the sound pumped and stuttered next to it): BASS plays the stream itself, straight into the sound device's mix (no
    Python in the sound thread, so a busy window can't starve it), full volume and no limiter (too loud = clipped,
    as there), linear sample interpolation, notes killed rather than faded at the voice limit, voices dropped
    rather than stuttering when it can't keep up. Holds the soundfont open until close(). set_limiter = the
    driver's optional limiter (a limiter plugin at its defaults: catches only what goes past full volume), handed
    each piece by BASS as it makes it (see LIM_BLOCK; BASS's own compressor measured useless here: at full volume it
    does nothing, past +6 dB it lets sound through). Without the own loops that step is Python: it waits while the
    window is busy and the sound breaks up then (hunt 2026-10-08: editing while playing, 150 ms of 6 s missing)."""
    CPU = 95  # % of the time it may spend making sound before voices are dropped (the driver's default)
    QUEUE = 65536 * 4  # bytes of messages waiting for the sound thread (the driver's default)
    plain, decode, mixer = False, False, 0  # (mixer: a group's synth, its group's mix once added)

    def __init__(self, synth, voices, volume=1.0, nofx=False, limiter=False, plain=False, drums=False, decode=False):
        """plain = one of a LiveGroup's synths: 16 channels, no 31-EDO channels, messages sent raw (send_raw), its
        sound pulled by the group's mixer (which plays it, limiter there: no limiter or playing here).
        drums = channel 10 plays drums (a loaded MIDI's, like players; its samples loaded here, never mid-play).
        decode = a group's synth for the OWN SHAPES (LiveGroup own=True): every channel of the main one, but pulled by
        the group's mixer like plain ones (one limiter on the whole mix, hunt 2026-11-30)."""
        if not synth.font:
            raise SynthError("synth.no_font")
        if not synth.can_play:
            raise SynthError("synth.no_device")
        bass, midi = synth.bass, synth.midi
        self.synth, self.font_path, self.font_paths, self.plain = synth, synth.font_path, synth.font_paths, plain
        self.decode = decode = decode or plain
        self.handle = midi.BASS_MIDI_StreamCreate(16 if plain else LIVE_CHANNELS,
                                                  _SAMPLE_FLOAT | _MIDI_ASYNC | (_MIDI_NOFX if nofx else 0)
                                                  | (_STREAM_DECODE if decode else 0), RATE)
        if not self.handle:
            raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
        self.font = synth._take()
        synth.set_stream_fonts(self.handle, self.font)
        h, at = self.handle, bass.BASS_ChannelSetAttribute
        for attr, value in (((_ATTRIB_BUFFER, 0),) if not decode else ()) + (
                (_ATTRIB_MIDI_SRC, 0), (_ATTRIB_MIDI_KILL, 1), (_ATTRIB_MIDI_CPU, self.CPU),
                (_ATTRIB_MIDI_QUEUE_ASYNC, GROUP_QUEUE if plain else self.QUEUE), (_ATTRIB_VOL, volume)):
            at(h, attr, float(value))
        self._full_vol = float(volume)  # (a limiter swap's dip comes back to it)
        self.set_voices(voices)
        self._no_limiter()
        self._lock = threading.Lock()
        if limiter and not decode:  # ((mode, ceiling dB), or True = the OmniMIDI-style one)
            self.set_limiter(*(limiter if isinstance(limiter, tuple) else (limiter,)))
        # channel 10 plays the piano like the others (user, 2026-10-11: "Use channel 10" is for its colour; nothing
        # in Spiderweb is meant as drums)
        for port in range(1 if plain else LIVE_PORTS):  # (every port's channel 10)
            midi.BASS_MIDI_StreamEvent(h, port * 16 + 9, _EV_DRUMS, 1 if drums else 0)
        if not plain:  # (before the samples load: its drum kit with them, never mid-play)
            midi.BASS_MIDI_StreamEvent(h, LIVE_DRUMS, _EV_DRUMS, 1)
        synth._load_samples(h)  # (program 0: no wait at the first notes; one stream at a time, see _load_samples)
        self._rpn = {}  # (channel past 16, CC 101 / 100: the bend range being set, send)
        if not plain:  # (31-EDO's own channels, used by nothing else: tuned whether it's on or not)
            from files.playback import edo_tuning
            self.tune(edo_tuning())
        if not decode:
            self._clip_on()
        if not decode and not bass.BASS_ChannelPlay(h, 0):
            err = bass.BASS_ErrorGetCode()
            self.close()
            raise SynthError("synth.failed", err=err)

    def set_voices(self, voices):
        self.voices = voices  # (play_loaded keeps what it learned per voice limit)
        self.synth.bass.BASS_ChannelSetAttribute(self.handle, _ATTRIB_MIDI_VOICES, float(voices))

    def send(self, msg):
        """One short MIDI message (status | data1 << 8 | data2 << 16, as a MIDI-out device takes it; channels past 16:
        + its group of 16's number << 24 (= its port), the status naming the channel within it). Those go one event
        at a time naming the channel: raw messages with the group added to the mode all land on the group's FIRST
        channel (measured 2026-10-10). Only note on / off, pitch bend, programs, pressure, the CCs in _EV_CC and the bend range (RPN 0)
        are sent there."""
        if not self.handle:
            return
        if msg < 1 << 24:  # (program / pressure are 2 bytes: a 3rd 0 read as a 2nd message = program 0)
            n = 2 if msg & 0xE0 == 0xC0 else 3
            self.synth.midi.BASS_MIDI_StreamEvents(self.handle, _EVENTS_RAW, ctypes.byref(ctypes.c_uint32(msg)), n)
            return
        ch, kind, a, b = (msg >> 24) * 16 + (msg & 15), msg & 0xF0, (msg >> 8) & 0x7F, (msg >> 16) & 0x7F
        event = self.synth.midi.BASS_MIDI_StreamEvent
        if kind == 0xE0:
            event(self.handle, ch, _EV_PITCH, a | b << 7)
        elif kind in (0x80, 0x90):
            event(self.handle, ch, _EV_NOTE, a | (b << 8 if kind == 0x90 else 0))
        elif kind == 0xC0:  # (a loaded MIDI's in 31-EDO: its instruments loaded before playing, App.edo_preload)
            event(self.handle, ch, _EV_PROGRAM, a)
        elif kind == 0xD0:
            event(self.handle, ch, _EV_CHANPRES, a)
        elif kind == 0xA0:
            event(self.handle, ch, _EV_KEYPRES, a | b << 8)
        elif kind == 0xB0 and a in _EV_CC:
            event(self.handle, ch, _EV_CC[a], b)
        elif kind == 0xB0 and a in (101, 100):
            self._rpn[ch, a] = b
        elif kind == 0xB0 and a in (99, 98):  # (an NRPN picked: the data after it isn't the bend range, hunt 2026-11-13)
            self._rpn[ch, 101] = self._rpn[ch, 100] = None
        elif kind == 0xB0 and a == 6 and self._rpn.get((ch, 101)) == 0 and self._rpn.get((ch, 100)) == 0:
            event(self.handle, ch, _EV_PITCHRANGE, b)

    def tune(self, tunings):
        """[(channel, 12 cents)] (playback.edo_tuning): the tuning of each of a channel's 12 note names (scale/octave
        tuning, +-100 cents)."""
        if not self.handle:
            return
        event = self.synth.midi.BASS_MIDI_StreamEvent
        for ch, cents in tunings:
            for n, c in enumerate(cents):
                event(self.handle, ch, _EV_SCALETUNING, max(0, min(16383, int(round(8192 + c * 8192 / 100)))) | n << 16)

    def send_raw(self, at, size):
        """size bytes of raw MIDI messages at address at (each with its status byte; channels 1-16) in one go."""
        with self._lock:
            if self.handle:
                self.synth.midi.BASS_MIDI_StreamEvents(self.handle, _EVENTS_RAW, at, size)

    def drop_waiting(self):
        """Messages still waiting are thrown away and every note on its 16 channels let go (a synth far behind in a
        black MIDI wall: what waits is too late anyway), sustain off first."""
        raw = bytes(b for ch in range(16) for b in (0xB0 | ch, 64, 0, 0xB0 | ch, 123, 0))
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        with self._lock:
            if self.handle:
                self.synth.midi.BASS_MIDI_StreamEvents(self.handle, _EVENTS_RAW | _EVENTS_CANCEL,
                                                       ctypes.addressof(buf), len(raw))

    def cpu(self):
        """% of the time making this one's sound takes (over 100 = it can't keep up)."""
        got = ctypes.c_float()
        if not self.handle or not self.synth.bass.BASS_ChannelGetAttribute(self.handle, _ATTRIB_CPU,
                                                                            ctypes.byref(got)):
            return 0.0
        return float(got.value)

    def queued(self):
        """Bytes of messages waiting for its sound thread (BASS_ATTRIB_MIDI_QUEUED_ASYNC): many = it's behind (a
        full queue makes the next send wait)."""
        got = ctypes.c_float()
        if not self.handle or not self.synth.bass.BASS_ChannelGetAttribute(self.handle, _ATTRIB_MIDI_QUEUED_ASYNC,
                                                                            ctypes.byref(got)):
            return 0
        return int(got.value)

    def position(self):
        """Bytes of sound made so far (8 a frame). A group's synth: its mix's played so far (the mixer pulls the
        synth in steps of a refill, ~5 ms: read every 0.1 s that passed for lost sound, play_loaded LOST_S)."""
        h = self.mixer or self.handle
        return self.synth.bass.BASS_ChannelGetPosition(h, _POS_BYTE) if h else 0

    def voices_playing(self):
        used = ctypes.c_float()
        if not self.handle or not self.synth.bass.BASS_ChannelGetAttribute(self.handle, _ATTRIB_MIDI_VOICES_ACTIVE,
                                                                            ctypes.byref(used)):
            return 0
        return int(used.value)

    def close(self):
        """Faded out, then freed (a group's synth: freed at once, its group fades the mix out before)."""
        def free(h):
            self.synth.bass.BASS_StreamFree(h)
            self.synth._give(self.font)

        if not self.decode:
            self._fade_free(free)
            return
        with self._lock:
            h, self.handle = self.handle, 0
        if h:
            free(h)


def group_voices(voices, count):
    """Each of a LiveGroup's synths' voice limit: 4x its share of the user's limit (shared out evenly, a file's
    notes on a few of them sounded thinner than one synth; the whole limit each = 16,000 voices with 16, more
    than this PC makes: measured 2026-10-24, ~10,000 at most), never more than the limit itself."""
    return max(1, min(voices, voices * 4 // count))


class LiveGroup(_Limited):
    """Several plain Live synths side by side (a loaded MIDI's playback, Load MIDI group D), mixed into one playing
    stream by BASSmix (handle), each made on its own mixing thread. One BASSMIDI stream makes sound on one core and
    slows down with its voice count: measured 2026-10-24 (dev/scratch/play_measure*.py), one stream kept up with
    ~1 M notes a second at 1,000 voices, 16 side by side with 10 M at 2,000 voices in all (each ~10 % busy). Voices
    each: group_voices. Which synth a note goes to: files/play_loaded.py (all of a channel's notes on one key always
    the same one). The limiter works on the mix (see LIM_BLOCK).
    own = one more synth in the mix for the OWN SHAPES while it plays (MidiOut.route; hunt 2026-11-30: the main
    synth beside the group had a limiter of its own, and both held at the ceiling went ~+4-6 dB over together):
    every limiter sees the whole sound. Never in lives (the loaded MIDI's routing)."""
    own = None

    def __init__(self, synth, count, voices, volume=1.0, nofx=False, limiter=False, drums=True, own=False):
        bass = synth.bass
        self.synth, self.lives, self._lock = synth, [], threading.Lock()
        self._no_limiter()
        if not synth.can_play:
            raise SynthError("synth.no_device")
        self.handle = synth.mix.BASS_Mixer_StreamCreate(RATE, 2, _SAMPLE_FLOAT | _MIXER_NONSTOP)
        if not self.handle:
            raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
        h, at = self.handle, bass.BASS_ChannelSetAttribute
        if bass.BASS_GetConfig(_CONFIG_UPDATEPERIOD) > GROUP_PERIOD:
            bass.BASS_SetConfig(_CONFIG_UPDATEPERIOD, GROUP_PERIOD)
        at(h, _ATTRIB_BUFFER, GROUP_BUFFER)
        at(h, _ATTRIB_MIXER_THREADS, float(min(count, 16)))  # (each synth on its own thread: else all on one core)
        try:
            for _ in range(count):
                live = Live(synth, group_voices(voices, count), volume, nofx, plain=True, drums=drums)
                self.lives.append(live)
                if not synth.mix.BASS_Mixer_StreamAddChannel(h, live.handle, 0):
                    raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
                live.mixer = h
            if own:  # (the main synth's voice limit: not a share)
                self.own = Live(synth, voices, volume, nofx, decode=True)
                if not synth.mix.BASS_Mixer_StreamAddChannel(h, self.own.handle, 0):
                    raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
                self.own.mixer = h
            if limiter:  # ((mode, ceiling dB), or True = the OmniMIDI-style one)
                self.set_limiter(*(limiter if isinstance(limiter, tuple) else (limiter,)))
            self._clip_on()
            if not bass.BASS_ChannelPlay(h, 0):
                raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
        except SynthError:
            self.close()
            raise

    def __len__(self):
        return len(self.lives)

    def set_voices(self, voices):
        for live in self.lives:
            live.set_voices(group_voices(voices, len(self.lives)))
        if self.own is not None:
            self.own.set_voices(voices)

    def _all(self):
        return self.lives + ([self.own] if self.own is not None else [])

    def cpu(self):
        """The busiest synth's % (BASS_ATTRIB_CPU)."""
        return max((live.cpu() for live in self._all()), default=0.0)

    def voices_playing(self):
        return sum(live.voices_playing() for live in self._all())

    def close(self):
        """The mix faded out, then it and its synths freed."""
        lives, self.lives = self._all(), []

        def free(h):
            for live in lives:
                live.mixer = 0
            self.synth.bass.BASS_StreamFree(h)
            for live in lives:
                live.close()

        if self.handle:
            self._fade_free(free)
