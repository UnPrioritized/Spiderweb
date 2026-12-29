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
from collections import deque

import numpy as np

from files import errors, sfz
from files.about import PARTS
from files.system import MAC, WINDOWS

RATE = 48000
PREROLL = 1.0  # seconds rendered before a stretch, then thrown away; joins differ from one long render by about -25 dB,
# no clicks
# with no preroll the first 0.25 s come out 34 % off
PIECE = RATE // 20  # frames BASS gives per call; progress is reported this often
FADE_MS = 60  # fade-out when stopping: a sudden stop clicks

# constants from BASS's bass.h, bassmidi.h and bassmix.h
_MIXER_NONSTOP, _ATTRIB_MIXER_THREADS = 0x20000, 0x15001
_DEVICE_NONE, _DEVICE_DEFAULT = 0, -1
_ERROR_ALREADY = 14
_ERROR_CODEC = 44
_NO_DEVICE = 0xFFFFFFFF  # BASS_GetDevice's "no device" value
# file types for the picker; Linux matches capitals exactly
FONT_TYPES = "*.sf2 *.sf3 *.sfz *.sf2pack" + ("" if WINDOWS else " *.SF2 *.SF3 *.SFZ *.SF2PACK")
_SAMPLE_FLOAT, _STREAM_DECODE, _UNICODE = 0x100, 0x200000, 0x80000000
_DATA_FLOAT, _POS_BYTE, _STREAMPROC_END = 0x40000000, 0, 0x80000000
_MIDI_DECAYEND, _MIDI_NOFX, _MIDI_ASYNC = 0x1000, 0x2000, 0x400000
# stops BASSMIDI cutting a file at its last note-off: a Rendered ahead piece's last chord was silent (user 2026-11-18)
_MIDI_NOCROP = 0x8000
_FILE_MEM = 1  # file kept in memory while the stream lives
_ATTRIB_MIDI_VOICES, _ATTRIB_MIDI_VOICES_ACTIVE = 0x12003, 0x12004
_ATTRIB_MIDI_CPU, _ATTRIB_MIDI_SRC, _ATTRIB_MIDI_KILL, _ATTRIB_MIDI_QUEUE_ASYNC = 0x12001, 0x12006, 0x12007, 0x1200d
_ATTRIB_MIDI_QUEUED_ASYNC = 0x12010
_ATTRIB_VOL, _ATTRIB_BUFFER, _ATTRIB_CPU = 2, 13, 7
_CONFIG_UPDATEPERIOD = 1
GROUP_QUEUE = 8 << 20  # bytes of messages a LiveGroup's synth holds while waiting (dense MIDI: millions a second)
# seconds of sound a LiveGroup's mix keeps ready; its synths run side by side on the mixer's threads
# without it (BUFFER 0) BASS's one mixing thread ran the synths in turn: stutter in busy parts (user 2026-10-24: 0.03 s
# fixed it). The loaded MIDI's notes are sent this much early (play_loaded), so they still sound on time.
GROUP_BUFFER = 0.03
# ms between BASS's buffer refills (5 = its least); notes sent within one refill start together, so fast spam goes
# uneven (user 2026-10-24: OmniMIDI is smoother, it makes sound in small slices)
GROUP_PERIOD = 5
_CONFIG_MIDI_COMPACT = 0x10400
_FONTLOAD_TIME = 8  # FontLoadEx's time in ms
WARM_MS = 500  # start of each piano loaded ahead, so a first play doesn't wait on a slow disk
_EV_END, _EV_NOTE, _EV_PROGRAM, _EV_PITCH, _EV_DRUMS, _EV_TEMPO = 0, 1, 2, 4, 6, 62
_EV_PITCHRANGE = 5
_EV_SCALETUNING = 63  # 31-EDO's channels (Live.tune)
MOST_CHANNELS = 128  # a BASSMIDI stream's most channels: 129+ is refused, and an event list's notes past 127 go silent
STREAM_PORTS = MOST_CHANNELS // 16  # ports (16 channels each) in the Hz preview's stream
LIVE_PORTS = 6  # Live's ports; then 31-EDO's channels (playback.EDO_FIRST)
LIVE_CHANNELS = MOST_CHANNELS
LIVE_DRUMS = 127  # Live's last channel: drums, for a loaded MIDI's channel 10 heard by right-drag listening
# (user 2026-10-25: playback plays them as drums; channel 10 here stays a piano)
LIVE_DRUMS_CODE = (LIVE_DRUMS >> 4) << 24 | LIVE_DRUMS & 15  # channel as Live.send takes it: group << 24 | channel
# control changes of a Hz bass (hz_cc.py) as BASSMIDI events: volume, pan, expression, cutoff
_EV_CC = {7: 12, 10: 13, 11: 14, 74: 25}
# + other controllers BASSMIDI has events for; past channel 16 only events work, not raw messages
_EV_CC.update({0: 10, 1: 11, 5: 20, 32: 70, 64: 15, 65: 19, 66: 76, 67: 60, 71: 26, 72: 27, 73: 28, 75: 29,
               76: 80, 77: 81, 78: 82, 84: 21, 91: 23, 93: 24, 120: 16, 121: 17, 123: 18})
_EV_CHANPRES, _EV_KEYPRES = 3, 71
_EVENTS_RAW, _EVENTS_CANCEL = 0x10000, 0x4000000

EVENT = np.dtype([("event", "<u4"), ("param", "<u4"), ("chan", "<u4"), ("tick", "<u4"), ("pos", "<u4")])


class SynthError(Exception):
    """Error to show the user; str() is its en.json text for self.key"""

    def __init__(self, key, **values):
        super().__init__(key)
        self.key, self.values = key, values
        self.path = None  # the soundfont that couldn't be read (set_fonts)

    def __str__(self):
        from files.lang import tr
        return tr(self.key, **self.values)


class _Font(ctypes.Structure):
    _fields_ = [("font", ctypes.c_uint), ("preset", ctypes.c_int), ("bank", ctypes.c_int)]


# WINFUNCTYPE is Windows-only; elsewhere BASS uses plain C calling
_STREAMPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                                                               ctypes.c_uint, ctypes.c_void_p)
_DSPPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(None, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                                                            ctypes.c_uint, ctypes.c_void_p)
_dlls = None


def _pin(*paths):
    """Windows: keeps the DLLs loaded until exit; a MIDI-out device unloading them crashed the next stream."""
    k32 = ctypes.WinDLL("kernel32")
    k32.GetModuleHandleExW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)]
    for path in paths:
        k32.GetModuleHandleExW(1, path, ctypes.byref(ctypes.c_void_p()))  # flag 1 = GET_MODULE_HANDLE_EX_FLAG_PIN


def load_dlls():
    """Returns the (bass, midi, mix) DLL handles, loaded once; SynthError if they can't load."""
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
        else:  # Linux: a user reports it works. libbassmidi needs libbass's names, so libbass loads first. Mac the same
            # way, untested.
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
    # BASSMIDI's compacting off (a user's crash log 2026-10-13: freeing samples while another stream loaded them
    # crashed). Samples stay loaded until their soundfont closes.
    bass.BASS_SetConfig(_CONFIG_MIDI_COMPACT, 0)
    # atexit: BASS stops while Python still answers; else its sound thread crashed Linux at shutdown
    atexit.register(bass.BASS_Free)
    return _dlls


def cc_events(messages):
    """Hz bass CC messages (tick, status, data 1, data 2, channel) as a BASSMIDI EVENT array: pitch bend, the _EV_CC
    controllers, bend range via RPN 0; the rest dropped."""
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
        elif status == 0xB0 and one in (99, 98):  # NRPN (99 / 98): its data isn't the bend range
            rpn[ch, 101] = rpn[ch, 100] = None
        elif status == 0xB0 and one == 6 and rpn.get((ch, 101)) == 0 and rpn.get((ch, 100)) == 0:
            out.append((_EV_PITCHRANGE, two, ch, tick, 0))
    return np.array(out, EVENT) if out else np.zeros(0, EVENT)


def events(notes, ppq, bpm, chans=None, cc=None, exact=False, tempo=None, orig=None):
    """Notes (start, end, key, velocity) as BASSMIDI's event array; keys above 127 dropped. chans: no 10's (exact: the
    stream's channels as they are). tempo: [(tick, us)]. cc: BASSMIDI events, after ends, before starts. orig: song
    ticks for frames; keep the song's order on a shared frame (else a 1-tick note's end cuts the next same-key note)"""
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
    body["param"][n:] = notes[:, 2]  # velocity 0 ends the note
    if chans is not None and exact:
        body["chan"][:n] = body["chan"][n:] = np.asarray(chans, np.int64)[keep]
    elif chans is not None:
        c = np.minimum(np.asarray(chans, np.int64)[keep], 14)
        body["chan"][:n] = body["chan"][n:] = c + (c >= 9)
    if cc is not None and len(cc):
        ev = np.zeros(2 * n + len(cc) + 3, EVENT)
        ev[0], ev[1] = (_EV_TEMPO, int(round(60e6 / bpm)), 0, 0, 0), (_EV_PROGRAM, 0, 0, 0, 0)
        body = np.concatenate([body, cc])
        kind = np.r_[np.full(n, 2), np.zeros(n), np.ones(len(cc))]  # ends, then CCs, then starts
    else:
        kind = np.r_[np.ones(n), np.zeros(n)]
    if orig is not None:  # frames: on a shared frame, the song's order first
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
    """Silent sample files as message text: the first 8, an "and N more" line, and what missing means."""
    from files.lang import tr, trn
    folder = os.path.dirname(path)

    def shown(name):
        try:
            return os.path.relpath(name, folder)
        except ValueError:  # other drive: no relative path
            return name
    lines = [tr("synth.silent_" + why, file=shown(name)) for name, why in bad[:8]]
    if len(bad) > 8:
        lines.append(trn("synth.silent_more", len(bad) - 8, n=f"{len(bad) - 8:,}"))
    return "\n".join(lines) + "\n\n" + tr("synth.silent_why")


def _paths(paths):
    """Soundfont path(s) as a tuple, each once (first kept)."""
    return tuple(dict.fromkeys([paths] if isinstance(paths, str) else paths))


class Synth:
    """BASS, started once, with a list of soundfonts (user 2026-10-25: a later one overrides an earlier one; none =
    silent). font: handles in list order; font_paths: their files; font_path: the first file. can_play: False without a
    sound device (render still works)."""

    def __init__(self):
        self.bass, self.midi, self.mix = load_dlls()
        self.play_device = None  # BASS's number for the sound device, once opened
        if not self._init(_DEVICE_DEFAULT):
            self._init(_DEVICE_NONE)  # no device: sound still renders; the device is asked again later
        self.font, self.font_paths, self.font_path = (), (), None
        self.opened = 0  # set_fonts calls so far; the same file opened again counts as new (see font_key)
        self.stale = False  # True = reopen even the same file (it was picked again)
        self._lock = threading.Lock()
        self._users = {}  # font -> renders using it now; an old font closes when none are left
        self._old = set()  # replaced fonts, closed once unused
        self._loading = threading.Lock()  # one thread at a time for sample loading (see _load_samples)
        self._presets = set()  # (preset, bank) pairs load_presets has loaded for the open soundfonts
        self._opening = threading.RLock()  # one set_fonts at a time (Hz preview thread, Space key)

    def _load_samples(self, h):
        """Loads stream h's samples, one thread at a time: parallel loads into one soundfont crashed (with compacting
        on). Loaded ones cost nothing."""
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
        """True when a sound device is ready for this thread's next stream; asked again if none was there at the
        start."""
        if self.play_device is None:
            self._init(_DEVICE_DEFAULT)
            if self.play_device is None:
                return False
        if self.play_device != _NO_DEVICE:
            self.bass.BASS_SetDevice(self.play_device)
        return True

    def set_font(self, path):
        """Opens one soundfont alone (see set_fonts)."""
        self.set_fonts([path])

    def set_fonts(self, paths):
        """Opens the soundfonts in list order (later ones override earlier); unlisted ones close, listed ones stay open.
        Stale = all reopen after a pick. SynthError if one can't be read (the old ones stay). One call at a time."""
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
            self._presets = set()  # another list: sounds may now come from other soundfonts
        self._free_unused()

        def size(path):
            try:
                return f"{os.path.getsize(path) / 2 ** 20:.0f} MB"
            except OSError:
                return "size ?"
        errors.note("soundfont", "; ".join(f"{os.path.basename(p)}, {size(p)}" for p in paths))

    def _open(self, path):
        """BASSMIDI handle for one soundfont, checked; SynthError if it can't be read."""
        if path.lower().endswith(".sfz"):
            try:
                spaced = sfz.read(path)[1]
            except OSError:
                spaced = False  # BASSMIDI then reports the error
            if spaced:  # spaced SFZ: opens silent and crashes when closed, so it is refused before BASSMIDI sees it
                raise SynthError("synth.sfz_spaced", name=os.path.basename(path))
        font = self._font_init(path)
        if not font:
            err = self.bass.BASS_ErrorGetCode()
            try:
                bad = self.silent_samples(path)[1] if path.lower().endswith(".sfz") else []
            except OSError:
                bad = []  # the .sfz is gone or unreadable: plain "couldn't be read"
            if bad:  # SFZ with nothing playable left: list the files to blame
                raise SynthError("synth.bad_font_files", name=os.path.basename(path), files=silent_list(path, bad))
            raise SynthError("synth.bad_font", name=os.path.basename(path), err=err)
        # sf2pack opens even when a codec is missing (FLAC / WavPack need add-ons we don't ship), so the piano is loaded
        # to test it
        if path.lower().endswith(".sf2pack") and not self.midi.BASS_MIDI_FontLoad(font, 0, 0) and \
                self.bass.BASS_ErrorGetCode() == _ERROR_CODEC:
            self.midi.BASS_MIDI_FontFree(font)
            raise SynthError("synth.pack_codec", name=os.path.basename(path))
        return font

    def _close_first(self):
        """Drops the open soundfonts before their files reopen: BASSMIDI shares samples between copies, so a failed
        sample may stay silent until the old copy ends. Never waits (a sleep froze the window); copies in use close
        later in _give."""
        with self._lock:
            old, self.font, self.font_paths, self.font_path = self.font, (), (), None
            self._old |= set(old)
            self._presets = set()
        self._free_unused()

    def busy_now(self):
        """True when opening a soundfont or loading samples would wait on another thread (the window then opens the
        synth apart)."""
        for lock in (self._opening, self._loading):
            if not lock.acquire(blocking=False):
                return True
            lock.release()
        return False

    def _font_init(self, path):
        """BASSMIDI handle for the soundfont at path (0 = unreadable); names UTF-16 on Windows, UTF-8 elsewhere."""
        return (self.midi.BASS_MIDI_FontInit(path, _UNICODE) if WINDOWS else
                self.midi.BASS_MIDI_FontInit(os.fsencode(path), 0))

    def needs_open(self, paths):
        """True when paths aren't the open soundfonts, or were picked again (a failed sample stays silent until
        reopened)."""
        return self.font_paths != _paths(paths) or self.stale

    @property
    def font_key(self):
        """Which opening of which soundfonts is in use (None = none); recordings stay good while it's the same."""
        return (self.font_paths, self.opened) if self.font_paths else None

    def set_stream_fonts(self, h, fonts):
        """Makes stream h play from fonts, every preset; reversed, since BASSMIDI takes the first given first."""
        arr = (_Font * len(fonts))(*[_Font(f, -1, 0) for f in reversed(fonts)])
        self.midi.BASS_MIDI_StreamSetFonts(h, arr, len(fonts))

    def silent_samples(self, path, cancel=None):
        """For an .sfz: (count, [(file, "missing" / "unreadable")], refused). Each file is opened to test it; refused =
        nothing plays."""
        try:
            names, spaced = sfz.read(path, cancel)
        except sfz.Stopped:
            return 0, [], False
        bad = []
        for i, name in enumerate(names):
            if cancel is not None and i % 50 == 0 and cancel():
                return 0, [], False  # stopped: the SFZ isn't opened either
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
        if bad and not spaced:  # never opened when spaced: freeing crashes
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
        """Loads the piano (program 0) now, so the first sound doesn't wait for it."""
        ev = events(np.array([[0, 1, 60, 1]]), 960, 120)
        h = self.midi.BASS_MIDI_StreamCreateEvents(ev.ctypes.data, 960, _STREAM_DECODE | _SAMPLE_FLOAT, RATE)
        if h:
            used = self._take()
            self.set_stream_fonts(h, used)
            self._load_samples(h)
            self.bass.BASS_StreamFree(h)
            self._give(used)

    def warm_piano(self, ms=WARM_MS):
        """First ms of each piano sound (program 0) loaded now, from the last soundfont that has it (user 2026-10-25: a
        stutter at each start from a hard disk). A live BASSMIDI stream can't load ahead itself."""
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
        """Loads whole sounds of these programs (every bank) and drum kits (bank 128), each from the last soundfont that
        has it, one thread at a time. Done up front: loading while a file plays crashed with an SFZ. Done once per set
        of soundfonts."""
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
                        if self.font == fonts:  # only while still the same soundfonts
                            self._presets.add(key)
        finally:
            self._give(fonts)

    def ring_after(self, keys, most):
        """Seconds of ring after a note is let go: the longest of `keys`, each played alone, capped at `most`."""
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
        """`frames` frames from song frame `start` as float32 (left, right) rows. cancel: Event (set = None).
        progress(frames done). stats: "voices", "end". pre: frames dropped first (None = PREROLL; more if a note is
        still held, or it never sounds)."""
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
            # Past the last note: the stream can't jump there, so start PREROLL before it ends (the ring is heard).
            length = bass.BASS_ChannelGetLength(h, _POS_BYTE) // 8
            pre = int(PREROLL * RATE) if pre is None else max(0, int(pre))
            at = min(start - min(start, pre), max(0, length - int(PREROLL * RATE)))
            early = start - at
            out = np.zeros((early + frames, 2), np.float32)
            if at and not bass.BASS_ChannelSetPosition(h, at * 8, _POS_BYTE):
                return out[early:]  # silence: after a failed jump it would play the song's start instead
            return self._decode(h, out, at, early, cancel, progress, stats)
        finally:
            bass.BASS_StreamFree(h)
            self._give(sf)

    def _decode(self, h, out, at, early, cancel, progress, stats):
        """Decodes stream h into out, dropping the first `early` frames; at = the song frame out starts at."""
        bass = self.bass
        done, most, used = 0, 0.0, ctypes.c_float()
        while done < len(out):
            if cancel is not None and cancel.is_set():
                return None
            n = min(PIECE, len(out) - done)
            got = bass.BASS_ChannelGetData(h, out[done:].ctypes.data, (n * 8) | _DATA_FLOAT)
            if got <= 0:  # no more sound: the ring has died away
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
        """A MIDI file in memory made into sound: the first `skip` frames are made and dropped, then `frames` frames, as
        render. start = song frame the kept part starts at. Ports over 7 fold onto 0-7. A bytearray is EMPTIED once
        opened."""
        if not self.font:
            raise SynthError("synth.no_font")
        bass = self.bass
        held = (ctypes.c_char * len(data)).from_buffer(data) if isinstance(data, bytearray) else \
            ctypes.create_string_buffer(bytes(data), len(data))
        flags = _STREAM_DECODE | _SAMPLE_FLOAT | _MIDI_DECAYEND | _MIDI_NOCROP | (_MIDI_NOFX if nofx else 0)
        h = self.midi.BASS_MIDI_StreamCreateFile(_FILE_MEM, ctypes.addressof(held), 0, len(data), flags, RATE)
        if not h:
            raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
        del held
        if isinstance(data, bytearray):  # BASSMIDI has its own copy; a dense piece is 100+ MB
            data.clear()
        sf = self._take()
        try:
            self.set_stream_fonts(h, sf)
            bass.BASS_ChannelSetAttribute(h, _ATTRIB_MIDI_VOICES, float(voices))
            self._load_samples(h)  # load every instrument the piece uses first, never on demand
            skip = max(0, int(skip))
            return self._decode(h, np.zeros((skip + frames, 2), np.float32), start - skip, skip, cancel, progress,
                                stats)
        finally:
            bass.BASS_StreamFree(h)
            self._give(sf)

    def close(self):
        """Frees the fonts and BASS. Only after every render has finished."""
        for f in self._old | set(self.font):
            self.midi.BASS_MIDI_FontFree(f)
        self._old.clear()
        self.font, self.font_paths, self.font_path = (), (), None
        self.bass.BASS_Free()


class Limiter:
    """Keeps sound under CEILING: turns down at once, looking one block ahead; comes back up over RELEASE. Output is
    DELAY frames late."""
    BLOCK = 64
    DELAY = 2 * BLOCK
    CEILING = 0.5
    RELEASE = 0.3  # seconds to come back up by about two thirds

    def __init__(self):
        self.inp = np.zeros((self.BLOCK, 2), np.float32)  # the last block waits for the next one
        self.out = [np.zeros((self.BLOCK, 2), np.float32)]  # processed, not yet handed out
        self.env, self.gain = self.CEILING, 1.0
        self.fall = math.exp(-self.BLOCK / (self.RELEASE * RATE))

    def process(self, x):
        """Takes float32 rows (left, right); returns as many, DELAY frames late."""
        B = self.BLOCK
        inp = self.inp = np.concatenate([self.inp, x])
        k = len(inp) // B - 1  # blocks with a next block to look at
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
    """Plays sound on the default device. pull(n): up to n float32 rows from BASS; None = not ready (silence), empty =
    the end. Limiter and volume (0..1) on the way out. position(): song frame heard now. buffer: seconds BASS keeps
    ready."""

    def __init__(self, synth, pull, volume=0.8, buffer=None, limiter=None):
        self.synth, self.pull, self.volume = synth, pull, volume
        self.limiter = limiter or Limiter()  # anything with process(x) and DELAY works
        self.heard = deque()  # (stream frame, song frame or None = silence, count) handed to BASS
        self.written = 0
        self.fed = 0  # song frames handed over; the limiter holds the last DELAY of them
        self.lock = threading.Lock()  # held while filling; remap() moves frames between fills
        self._proc = _STREAMPROC(self._fill)  # kept alive: BASS calls it
        self.handle = synth.bass.BASS_StreamCreate(RATE, 2, _SAMPLE_FLOAT, self._proc, None)
        if not self.handle:
            raise SynthError("synth.failed", err=synth.bass.BASS_ErrorGetCode())
        if buffer is not None:
            synth.bass.BASS_ChannelSetAttribute(self.handle, _ATTRIB_BUFFER, float(buffer))
            # BASS refills every update period: set to a quarter of the buffer, or the sound stutters.
            ms = max(5, int(buffer * 1000 / 4))
            if synth.bass.BASS_GetConfig(_CONFIG_UPDATEPERIOD) > ms:
                synth.bass.BASS_SetConfig(_CONFIG_UPDATEPERIOD, ms)

    def _fill(self, handle, buffer, length, user):
        with self.lock:
            return self._fill_now(buffer, length)

    def remap(self, f):
        """Moves the song frames handed over by f (old song frame -> new, e.g. a tempo change while playing). Call with
        self.lock held."""
        self.fed = int(f(self.fed))
        self.heard = deque((w, None if s is None else int(f(s)), n) for w, s, n in self.heard)

    def _fill_now(self, buffer, length):
        n = length // 8
        out = np.frombuffer((ctypes.c_float * (n * 2)).from_address(buffer), np.float32).reshape(n, 2)
        if not self.handle:  # after stop: nothing more from pull
            out[:] = 0
            return length
        parts, m, end = [], 0, False  # pull may return less than asked: ask again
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
        if m < n:  # not made yet: silence, and the song waits
            out[m:] = 0
            self.heard.append((self.written, None, n - m))
            self.written += n - m
        return length

    def play(self, start=0):
        """Starts playing; start = the song frame of pull's first call (used by position)."""
        self.fed = start
        self.synth.bass.BASS_ChannelPlay(self.handle, 0)

    def position(self):
        """The song frame heard now; None = silence (e.g. waiting for the render)."""
        now = self.synth.bass.BASS_ChannelGetPosition(self.handle, _POS_BYTE) // 8
        while len(self.heard) > 1 and self.heard[1][0] <= now:
            self.heard.popleft()
        if not self.heard:
            return None
        at, song, n = self.heard[0]
        return None if song is None else song + min(now - at, n)

    def active(self):
        """False once the end was played or it was stopped."""
        return bool(self.handle) and self.synth.bass.BASS_ChannelIsActive(self.handle) != 0

    def stop(self, fade=True):
        """Stops with a quick fade (FADE_MS, so no click), then frees the stream."""
        h, self.handle = self.handle, 0
        if not h:
            return
        bass = self.synth.bass
        if fade and bass.BASS_ChannelIsActive(h) and bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, -1.0, FADE_MS):
            # -1 = stop when faded; the timer keeps this Player alive while BASS may still call _proc.
            timer = threading.Timer(FADE_MS / 1000 + 0.1, lambda: (bass.BASS_StreamFree(h), self))
            timer.daemon = True
            timer.start()
        else:
            bass.BASS_ChannelStop(h)
            bass.BASS_StreamFree(h)


# Built-in BASSMIDI's limiter: Limiter's gain per block, full-volume ceiling, compiled (the own loops' limit_dsp) so
# BASS's thread never waits for Python, else live_limit. On/off fades over LIM_FADE. A loaded MIDI's synths mix into ONE
# stream
# (LiveGroup's BASSmix) and are limited there, like the driver (user 2026-10-30: per-synth limiting added up past full
# volume). Streams limited apart share _LIM_ALL, turning down together.
LIM_BLOCK, LIM_DELAY, LIM_RING = 64, 128, 256  # frames: gain block size, delay of the limited sound, ring length
LIM_N, LIM_ON, LIM_MIX, LIM_ENV, LIM_G0, LIM_G1, LIM_PEAK, LIM_PREV = range(8)  # a stream's row: its indexes, then the
# kept frames
LIM_HEAD = 8
LIM_SIZE = LIM_HEAD + 2 * LIM_RING
LIM_CEILING = 1.0  # full volume, as the driver's limiter at its defaults
LIM_FALL = math.exp(-LIM_BLOCK / (Limiter.RELEASE * RATE))
LIM_FADE = 0.005  # seconds
LIM_STEP = 1 / (LIM_FADE * RATE)
LIM_SLOTS = 64  # streams limited at once: the main synth + groups' mixers
LIM_TOP = 2 * LIM_SLOTS  # _LIM_ALL layout: handles, then loudness, then each slot's row
LIM_ALL = LIM_TOP + LIM_SLOTS * LIM_SIZE
_LIM_ALL = np.zeros(LIM_ALL)  # never freed: BASS's threads read it
_lim_lock = threading.Lock()
DC_HZ = 15.0  # DC blocker: high-pass at this frequency, as Kestrel's --dc-blocker


def dc_coefficients(hz=DC_HZ):
    """2nd-order high-pass (RBJ cookbook, Q = 1/sqrt 2), as Kestrel's DcBlocker. Returns b0, b1, b2, a1, a2."""
    w0 = 2 * math.pi * hz / RATE
    sin, cos = math.sin(w0), math.cos(w0)
    alpha = sin / math.sqrt(2)
    a0 = 1 + alpha
    return np.array([(1 + cos) / 2 / a0, -(1 + cos) / a0, (1 + cos) / 2 / a0, -2 * cos / a0, (1 - alpha) / a0])


def dc_block(x, c, z):
    """Filters x (frames, 2) float32 in place. c = dc_coefficients(); z = (2, 2) float64 state, kept between calls. The
    own loops library has a compiled copy."""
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
    """A free slot for this stream's limiter (row reset), or None when all are used."""
    with _lim_lock:
        for i in range(LIM_SLOTS):
            if not _LIM_ALL[i]:
                _LIM_ALL[LIM_TOP + i * LIM_SIZE:LIM_TOP + (i + 1) * LIM_SIZE] = limit_state()
                _LIM_ALL[LIM_SLOTS + i] = 0.0
                _LIM_ALL[i] = handle  # last, so the sound thread finds the slot only when ready
                return i
    return None


def lim_give(slot):
    with _lim_lock:
        _LIM_ALL[slot] = 0.0
        _LIM_ALL[LIM_SLOTS + slot] = 0.0


def lim_row(slot):
    return _LIM_ALL[LIM_TOP + slot * LIM_SIZE:LIM_TOP + (slot + 1) * LIM_SIZE]


def live_limiter():
    """live_limit, or the own library's compiled copy when loaded (lim.rs, same sound and state). Returns a function
    (st, x, loud, slot) like live_limit."""
    from files import native, speed
    dll = getattr(speed.loops(), "dll", None)
    if dll is None or native.limiter(dll) is None:
        return live_limit

    def run(st, x, loud, slot):
        ok = (x.dtype == np.float32 and x.ndim == 2 and x.shape[1] == 2 and x.flags.c_contiguous
              and st.dtype == np.float64 and st.flags.c_contiguous and len(st) == LIM_SIZE
              and loud.dtype == np.float64 and loud.flags.c_contiguous and len(loud) >= LIM_SLOTS)
        if not ok or dll.sw_limit_live(st.ctypes.data, x.ctypes.data, len(x), loud.ctypes.data, slot) != 0:
            live_limit(st, x, loud, slot)  # the library refuses only before any change, on bad numbers
    return run


def live_limit(st, x, loud, slot):
    """The limiter in NumPy: x = float32 rows (left, right), changed in place; st = limit_state()'s row; loud = each
    limited stream's loudness; slot = this one's."""
    ring = st[LIM_HEAD:].reshape(LIM_RING, 2)
    m, i = len(x), 0
    while i < m:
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
        if n % LIM_BLOCK == 0:  # a whole block made: the next block's gain, from the loudness so far
            if n >= 2 * LIM_BLOCK:
                st[LIM_ENV] = max(st[LIM_PREV], st[LIM_PEAK], st[LIM_ENV] * LIM_FALL)
                loud[slot] = st[LIM_ENV]
                st[LIM_G0], st[LIM_G1] = st[LIM_G1], LIM_CEILING / max(loud.sum(), LIM_CEILING)
            st[LIM_PREV], st[LIM_PEAK] = st[LIM_PEAK], 0.0
        i += k


# Built-in BASSMIDI's limiter list (user 2026-11-30: the same list as Kestrel's and Rendered ahead's, each its own
# pick). Connector numbers: 0 Off, 1 Brickwall, 2 Balanced; 3 = the OmniMIDI-style one (LIM_*).
LIMIT_OFF, LIMIT_BRICKWALL, LIMIT_BALANCED, LIMIT_OMNI = 0, 1, 2, 3
LIMITER_ORDER = (2, 1, 3, 0)  # menu order: Balanced, Brickwall, OmniMIDI, Off
STAGE_SWAP_S = 0.01  # dip length when Balanced / Brickwall go on or off while playing (no click)


def stage_ready():
    """True if Kestrel's stage can run here (own loops bridge + connector): Balanced / Brickwall / OmniMIDI. False = our
    own OmniMIDI-style limiter for all."""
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
    """Kestrel's output stage for a BASS stream, as (kestrel.Stage, DSP); None without the connector (0.7.0) or the
    64-bit own loops, and the caller falls back."""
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
    """The driver's optional limiter on a playing stream (a Live or a LiveGroup's mixer). synth, handle and _lock belong
    to the owner; set_limiter turns it on or off."""
    synth: "Synth"
    handle: int
    _lock: threading.Lock
    dsp, st, _proc, slot = 0, None, None, None
    _clip_proc = None
    # Kestrel's stage, its DSP, the two numbers BASS hands it, mode + ceiling
    stage, stage_dsp, _stage_proc, _stage_user, stage_key, _stage_gen = None, 0, None, None, None, 0
    _dipped, _full_vol = False, 1.0  # a swap's volume dip under way; the stream's own volume (set by Live)

    def set_limiter(self, mode, ceiling_db=0.0, linked=False):
        """mode = LIMIT_*; ceiling_db = the stage's ceiling. Balanced / Brickwall / OmniMIDI use Kestrel's stage
        (OmniMIDI = its Omni, user 2026-11-30: as Kestrel live's, ceiling used). Without it, our own OmniMIDI-style
        limiter (full volume, no ceiling). True = that one always; False / None = off."""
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
        """Puts Kestrel's stage on (made) or off (None). While playing, the sound dips for STAGE_SWAP_S (a straight swap
        clicks); the old stage is freed once BASS can't call it."""
        with self._lock:
            if not self.handle:
                if made is not None:
                    made[0].close()
                return
            self._stage_gen += 1
            gen, h, bass = self._stage_gen, self.handle, self.synth.bass
            self.stage_key = key
            # back to the stream's own volume, by the newest change only (quick changes once left it silent)
            playing = self._dipped or bass.BASS_ChannelIsActive(h) == 1
            if playing:
                self._dipped = True
                bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, 0.0, round(STAGE_SWAP_S * 1000))

        def put():
            old = None
            with self._lock:
                if gen != self._stage_gen or not self.handle:  # a later change or close came first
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
                    if d:  # kept alive: BASS calls it with the numbers
                        self.stage, self.stage_dsp, self._stage_proc, self._stage_user = st, d, proc, user
                    else:
                        st.close()
                        self.stage_key = None
                if self._dipped:
                    self._dipped = False
                    bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, self._full_vol, round(STAGE_SWAP_S * 1000))
            if old is not None:  # BASS may be inside its DSP now: freed a moment later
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
        """Cuts every sample past full volume, after the limiter, so Windows' mixer never has to (user 2026-11-18: a
        dense wall was ~40 dB over and the mixer let it creep back up for seconds). The own loops' C function only;
        without it the sound goes out as made."""
        from files import speed
        fast = speed.loops()
        clip = getattr(fast, "clip_dsp", None) if fast is not None else None
        if clip is None or struct.calcsize("P") != 8:
            return
        self._clip_proc = _DSPPROC(clip.address)  # kept alive: BASS calls it
        self.synth.bass.BASS_ChannelSetDSP(self.handle, self._clip_proc, None, -1000)  # lowest priority: runs after the
        # limiter

    def _no_limiter(self):
        self.dsp, self.st, self._proc, self.slot = 0, None, None, None  # _proc kept: BASS holds on to it

    def _set_omni(self, on):
        """The OmniMIDI-style limiter: on, it fades in over LIM_FADE; off, it leaves the stream once faded out."""
        with self._lock:
            if not self.handle:
                return
            if on and not self.dsp:
                slot = lim_take(self.handle)
                if slot is None:  # all LIM_SLOTS in use: this one plays as made
                    return
                from files import speed
                fast = speed.loops()
                dsp = getattr(fast, "limit_dsp", None) if fast is not None else None
                if dsp is not None and struct.calcsize("P") == 8:  # compiled code is called the plain C way: 64-bit
                # only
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
            if self.st[LIM_MIX] > 0:  # not faded out yet: the sound device stalled
                self._let_go_later()
                return
            self.synth.bass.BASS_ChannelRemoveDSP(self.handle, self.dsp)
            self.dsp = 0
            lim_give(self.slot)
            self.slot = None

    def _limit(self, dsp, channel, buf, length, user):
        """Limit one piece in place, in BASS's sound thread."""
        try:
            slot = self.slot
            if slot is not None:
                live_limit(lim_row(slot), np.ctypeslib.as_array(ctypes.cast(buf, ctypes.POINTER(ctypes.c_float)),
                                                                (length // 8, 2)), _LIM_ALL[LIM_SLOTS:LIM_TOP], slot)
        except Exception:  # Errors stay here: the piece plays as made.
            pass

    def _fade_free(self, free):
        """Fade out, then free(handle) and release the limiter slot (after the fade). The timer keeps self: the
        limiter's _proc must live while BASS may still call it. A cut mid-sound clicked."""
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
            if stage is not None:
                stage.close()

        if bass.BASS_ChannelIsActive(h) and bass.BASS_ChannelSlideAttribute(h, _ATTRIB_VOL, -1.0, FADE_MS):
            timer = threading.Timer(FADE_MS / 1000 + 0.1, lambda: (done(), self))
            timer.daemon = True
            timer.start()
        else:
            done()


class Live(_Limited):
    """A BASSMIDI stream sounding each message the moment it's sent, set up like the common BASSMIDI driver (user
    2026-10-07). LIVE_CHANNELS: 0-15 (10 is a piano too), 16-95 = ports 2-6, 96-114 = 31-EDO's.
    No Python in the sound thread, so a busy window can't starve it; at the voice limit notes are killed, not faded, and
    voices drop rather than stutter. Holds the soundfont open until close(). BASS's own compressor is useless as the
    limiter: past +6 dB it lets sound through."""
    CPU = 95  # % of the time it may spend making sound (above it, voices drop).
    QUEUE = 65536 * 4  # Bytes of messages waiting for the sound thread.
    plain, decode, mixer = False, False, 0  # mixer: the group's mix handle, once added.

    def __init__(self, synth, voices, volume=1.0, nofx=False, limiter=False, plain=False, drums=False, decode=False):
        """Make the stream; plain = a group's synth (raw messages, mixed by the group), drums = channel 10 drums, decode
        = mixed by the group."""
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
        self._full_vol = float(volume)  # Volume to return to after a limiter swap.
        self.set_voices(voices)
        self._no_limiter()
        self._lock = threading.Lock()
        if limiter and not decode:  # limiter: (mode, ceiling dB), or True = the OmniMIDI-style one.
            self.set_limiter(*(limiter if isinstance(limiter, tuple) else (limiter,)))
        # Channel 10 plays the piano too (user decided 2026-10-11: nothing here is meant as drums).
        for port in range(1 if plain else LIVE_PORTS):
            midi.BASS_MIDI_StreamEvent(h, port * 16 + 9, _EV_DRUMS, 1 if drums else 0)
        if not plain:  # Drum kit on the LIVE_DRUMS channel; set before the samples load.
            midi.BASS_MIDI_StreamEvent(h, LIVE_DRUMS, _EV_DRUMS, 1)
        synth._load_samples(h)  # Load samples now so the first notes don't wait.
        self._rpn = {}  # Pending bend-range RPN per channel past 16.
        if not plain:  # 31-EDO channels: tuned even when 31-EDO is off.
            from files.playback import edo_tuning
            self.tune(edo_tuning())
        if not decode:
            self._clip_on()
        if not decode and not bass.BASS_ChannelPlay(h, 0):
            err = bass.BASS_ErrorGetCode()
            self.close()
            raise SynthError("synth.failed", err=err)

    def set_voices(self, voices):
        self.voices = voices
        self.synth.bass.BASS_ChannelSetAttribute(self.handle, _ATTRIB_MIDI_VOICES, float(voices))

    def send(self, msg):
        """Send one packed MIDI message; channels past 16 carry their port in bits 24+ and go as events: raw messages
        with a port all land on its first channel (measured 2026-10-10)."""
        if not self.handle:
            return
        if msg < 1 << 24:  # Program and pressure take 2 bytes, not 3.
            n = 2 if msg & 0xE0 == 0xC0 else 3
            self.synth.midi.BASS_MIDI_StreamEvents(self.handle, _EVENTS_RAW, ctypes.byref(ctypes.c_uint32(msg)), n)
            return
        ch, kind, a, b = (msg >> 24) * 16 + (msg & 15), msg & 0xF0, (msg >> 8) & 0x7F, (msg >> 16) & 0x7F
        event = self.synth.midi.BASS_MIDI_StreamEvent
        if kind == 0xE0:
            event(self.handle, ch, _EV_PITCH, a | b << 7)
        elif kind in (0x80, 0x90):
            event(self.handle, ch, _EV_NOTE, a | (b << 8 if kind == 0x90 else 0))
        elif kind == 0xC0:  # A loaded MIDI in 31-EDO: its instruments load first (App.edo_preload).
            event(self.handle, ch, _EV_PROGRAM, a)
        elif kind == 0xD0:
            event(self.handle, ch, _EV_CHANPRES, a)
        elif kind == 0xA0:
            event(self.handle, ch, _EV_KEYPRES, a | b << 8)
        elif kind == 0xB0 and a in _EV_CC:
            event(self.handle, ch, _EV_CC[a], b)
        elif kind == 0xB0 and a in (101, 100):
            self._rpn[ch, a] = b
        elif kind == 0xB0 and a in (99, 98):  # An NRPN cancels the bend-range RPN, so its data isn't taken for it.
            self._rpn[ch, 101] = self._rpn[ch, 100] = None
        elif kind == 0xB0 and a == 6 and self._rpn.get((ch, 101)) == 0 and self._rpn.get((ch, 100)) == 0:
            event(self.handle, ch, _EV_PITCHRANGE, b)

    def tune(self, tunings):
        """Set per-note tuning: [(channel, 12 cents)], each within +-100 cents."""
        if not self.handle:
            return
        event = self.synth.midi.BASS_MIDI_StreamEvent
        for ch, cents in tunings:
            for n, c in enumerate(cents):
                event(self.handle, ch, _EV_SCALETUNING, max(0, min(16383, int(round(8192 + c * 8192 / 100)))) | n << 16)

    def send_raw(self, at, size):
        """Send size bytes of raw MIDI messages at address at, in one call."""
        with self._lock:
            if self.handle:
                self.synth.midi.BASS_MIDI_StreamEvents(self.handle, _EVENTS_RAW, at, size)

    def drop_waiting(self):
        """Drop queued messages and release every note on the 16 channels."""
        raw = bytes(b for ch in range(16) for b in (0xB0 | ch, 64, 0, 0xB0 | ch, 123, 0))
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        with self._lock:
            if self.handle:
                self.synth.midi.BASS_MIDI_StreamEvents(self.handle, _EVENTS_RAW | _EVENTS_CANCEL,
                                                       ctypes.addressof(buf), len(raw))

    def cpu(self):
        """Its CPU % (over 100 = it can't keep up)."""
        got = ctypes.c_float()
        if not self.handle or not self.synth.bass.BASS_ChannelGetAttribute(self.handle, _ATTRIB_CPU,
                                                                            ctypes.byref(got)):
            return 0.0
        return float(got.value)

    def queued(self):
        """Bytes of messages waiting for the sound thread."""
        got = ctypes.c_float()
        if not self.handle or not self.synth.bass.BASS_ChannelGetAttribute(self.handle, _ATTRIB_MIDI_QUEUED_ASYNC,
                                                                            ctypes.byref(got)):
            return 0
        return int(got.value)

    def position(self):
        """Bytes of sound played so far (8 a frame; a group's synth reads its mix)."""
        h = self.mixer or self.handle
        return self.synth.bass.BASS_ChannelGetPosition(h, _POS_BYTE) if h else 0

    def voices_playing(self):
        used = ctypes.c_float()
        if not self.handle or not self.synth.bass.BASS_ChannelGetAttribute(self.handle, _ATTRIB_MIDI_VOICES_ACTIVE,
                                                                            ctypes.byref(used)):
            return 0
        return int(used.value)

    def close(self):
        """Fade out and free; a group's synth is freed at once."""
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
    """Voice limit per synth: 4x its share, never above the whole limit. Not the whole limit each: 16,000 voices is more
    than this PC makes (measured 2026-10-24, ~10,000 at most)."""
    return max(1, min(voices, voices * 4 // count))


class LiveGroup(_Limited):
    """Plain Live synths in one BASSmix stream, each on its own thread; own = an extra synth for the own shapes in the
    same mix, so one limiter sees the whole sound (two limiters held at the ceiling went ~+4-6 dB over). Never in lives
    (the loaded MIDI's routing)."""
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
        at(h, _ATTRIB_MIXER_THREADS, float(min(count, 16)))  # One thread per synth, or they share a core.
        try:
            for _ in range(count):
                live = Live(synth, group_voices(voices, count), volume, nofx, plain=True, drums=drums)
                self.lives.append(live)
                if not synth.mix.BASS_Mixer_StreamAddChannel(h, live.handle, 0):
                    raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
                live.mixer = h
            if own:  # The main synth gets the whole voice limit.
                self.own = Live(synth, voices, volume, nofx, decode=True)
                if not synth.mix.BASS_Mixer_StreamAddChannel(h, self.own.handle, 0):
                    raise SynthError("synth.failed", err=bass.BASS_ErrorGetCode())
                self.own.mixer = h
            if limiter:  # limiter: (mode, ceiling dB), or True = the OmniMIDI-style one.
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
        """Busiest synth's CPU %."""
        return max((live.cpu() for live in self._all()), default=0.0)

    def voices_playing(self):
        return sum(live.voices_playing() for live in self._all())

    def close(self):
        """Fade out the mix, then free it and its synths."""
        lives, self.lives = self._all(), []

        def free(h):
            for live in lives:
                live.mixer = 0
            self.synth.bass.BASS_StreamFree(h)
            for live in lives:
                live.close()

        if self.handle:
            self._fade_free(free)
