"""Kestrel live: the GPU SoundFont synth Kestrel (by thtstickyboi; live interface by mbms) through Spiderweb's own
connector DLL (native/kestrel_bridge, scripts/kestrel/x64/kestrel_bridge.dll), by ctypes like BASS.

Messages go in with the output FRAME each should sound at (frames counted from 0 at open, 48 kHz): tempo is
Spiderweb's to work out, Kestrel never sees ticks. Sound comes out through one BASS stream whose STREAMPROC is the
connector's own kb_streamproc, so no Python runs in the audio path. The connector keeps a few blocks made ahead;
a message for a frame already made sounds at the start of the next block.

64-bit Windows only for now (Linux = a quiet fix later; no Mac, no 32-bit): available() says why not."""

import contextlib
import ctypes
import math
import os
import struct
import sys
import tempfile
import threading
import time
import weakref

import numpy as np

from files.about import HERE, PARTS
from files.synth import LIVE_PORTS, RATE, SynthError, _ATTRIB_BUFFER, _SAMPLE_FLOAT, _STREAMPROC
from files.system import WINDOWS

DLL_NAME = "kestrel_bridge.dll"
# Linux build (Vulkan). Untested on a real Linux PC.
SO_NAME = "libkestrel_bridge.so"
BLOCK = 512  # frames per block (~11 ms)
AHEAD = 6  # blocks made ahead of the speakers; 3 left gaps when the note budget swung
MAX_VOICES = 1 << 20
BLOCKS = (256, 512, 1024, 2048)  # Settings → Sound's block sizes
VOICES_RANGE = (1024, 1 << 26)  # Settings → Sound's Max voices
# Settings → Sound rows; "lower" applies while open, the rest at the next open.
LIVE_VOICES = 300_000  # Max voices to start with (user 2026-10-28): Kestrel's own 1 M fell behind on heavy MIDIs.
KESTREL_DEFAULTS = {"voices": LIVE_VOICES, "lower": True, "block": BLOCK,
                    # Balanced first and default (user 2026-11-02); 0 Off, 1 Brickwall, 2 Balanced; ceiling in dB.
                    "limiter": 2, "ceiling_db": 0.0, "dc_blocker": True,
                    # Kestrel's own defaults (user 2026-10-29). card = "backend:name" from cards(); "" = Kestrel's pick.
                    # Changing card resends the soundfonts.
                    "card": "", "interpolation": 1, "min_velocity": 0,
                    # OmniMIDI's two sides turned down together (user 2026-11-30); off = as the original.
                    "omni_linked": False,
                    # Realtime simulation = Kestrel's --rts (user 2026-12-26), as Rendered ahead's; Kestrel's defaults.
                    "rts": False, "rts_hz": 60, "rts_tol": 50, "rts_hitch": 0, "rts_seed": 0}
RTS_HZ = (30, 60, 120, 240)  # Frames a second's list (user 2026-12-26); any whole number in RTS_RANGES can be typed
RTS_RANGES = {"rts_hz": (1, 1000), "rts_tol": (0, 200), "rts_hitch": (0, 120), "rts_seed": (0, 999999)}
# Removed as player settings (user 2026-10-29); _options still takes them at Kestrel's defaults. A row back needs: its
# KESTREL_DEFAULTS key, CHOICES / RANGES entry, settings.APP_KEYS line, BuiltinPanel row and texts (filter also needs
# loaded_for's filter).
# list places = the connector's numbers: Nearest / Linear / Cubic
CHOICES = {"interpolation": 3, "limiter": 4}
# OMNI = 3, same list as Built-in's (synth.LIMIT_*; user 2026-11-30). Connector 0.10.3+: Kestrel's Omni (a port of the
# OmniMIDI limiter), then brickwall. Older connectors play it as Brickwall. Our limiter after the stage would do
# nothing: the stage's last step clips at full volume.
OMNI = 3
LIMITER_ORDER = (2, 1, 3, 0)  # Shown order: Balanced, Brickwall, OmniMIDI, Off.
RANGES = {"min_velocity": (0, 127), **RTS_RANGES}
DECIMALS = {"ceiling_db": (-24.0, 0.0)}  # Number boxes that take decimals and a minus sign.


def card_id(name, backend):
    """Card name and backend -> the saved "backend:name" text."""
    return f"{backend}:{name}"


_cards_seen = None  # cards()' last answer; the cards rarely change while Spiderweb runs.
# One card check at a time: a second caller waits for the first one's answer (asking twice at once hung the program,
# 2026-11-14).
_cards_lock = threading.Lock()
_cards_ask = None  # [Event, answer] of the check running now
_cards_broken = False  # Drivers crashed or got stuck: never asked again this run.
CARD_STUCK_S = 10.0  # A card check longer than this = stuck: let go (see _OpenLock).
# Cards asked by a run of its own (user 2026-11-29), so a crash or hang ends only that run. False = asked here (tests'
# fake connectors).
CARDS_APART = True
CARDS_OUT = "SPIDERWEB_CARDS_OUT"  # Env var the run of its own writes the list to.


def cards():
    """Cards best first as [(name, backend, kind)], no OpenGL or other kinds; [] if none, None if unknown. Takes up to a
    second: call it off the window's thread (seen_cards() = last answer)."""
    global _cards_ask
    with _cards_lock:
        if _cards_broken:
            return None
        ask = _cards_ask
        mine = ask is None
        if mine:
            ask = _cards_ask = [threading.Event(), None]
    if not mine:
        while not ask[0].wait(0.5):
            if cards_given_up():
                return None
        return ask[1]
    try:
        ask[1] = _ask_cards()
    finally:
        ask[0].set()
        with _cards_lock:
            if _cards_ask is ask:
                _cards_ask = None
    return ask[1]


def cards_given_up():
    """True when the card list can't be asked this run."""
    _OPENING.drop_stuck()
    return _cards_broken


def _ask_cards():
    """The real ask behind cards(); one at a time."""
    global _cards_seen, _cards_broken
    try:
        dll = load()
    except SynthError:
        return None
    # Waits its turn in the card queue for CARD_STUCK_S at most; a start stuck in the drivers gives None, asked again
    # next time.
    lk = _OPENING.acquire(cards=True, timeout=CARD_STUCK_S)
    if lk is None:
        return None
    try:
        if _cards_broken:
            return None
        text = _cards_apart() if CARDS_APART else dll.kb_cards()
    except CardsHung:  # The run hung: never asked again this run (asking again would hold the queue).
        _cards_broken = True
        _cards_seen = []
        return None
    except OSError:
        if CARDS_APART:  # Run crashed (user 2026-11-29): "can't say" now, asked again the next time Settings → Sound is
            # built.
            return None
        # In-process crash in the drivers' listing (user 2026-11-13 + 2026-11-14): never asked again, the locks may stay
        # held. "Can't say" = Automatic only.
        _cards_broken = True
        _cards_seen = []
        return None
    finally:
        _OPENING.release(lk)
    if text is None or _cards_broken:
        return None
    out = []
    for line in text.decode("utf-8", "replace").splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0] and parts[1] != "gl" and parts[2] != "other":
            out.append(tuple(parts))
    _cards_seen = out
    return out


class CardsHung(OSError):
    """The card check's run of its own got stuck and was killed."""


def _cards_apart():
    """Card list bytes from a run of its own; None if it can't say, OSError if it crashed, CardsHung if stuck."""
    import subprocess
    from files.about import run_of_its_own
    fd, path = tempfile.mkstemp(".txt", "spiderweb-cards-")
    os.close(fd)
    try:
        try:
            p = subprocess.Popen(run_of_its_own("--cards-check"), env=dict(os.environ, **{CARDS_OUT: path}),
                                 cwd=HERE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):  # Couldn't start: Automatic only.
            return None
        try:
            code = p.wait(CARD_STUCK_S)
        except subprocess.TimeoutExpired:
            try:
                p.kill()
            except OSError:
                pass
            raise CardsHung("the card check got stuck in the graphics drivers") from None
        if code == 0:
            with open(path, "rb") as f:
                return f.read()
        if code in (2, 3):  # Connector can't say / can't load.
            return None
        raise OSError(f"the card check crashed in the graphics drivers (code {code & 0xFFFFFFFF:#x})")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def cards_child():
    """Run of its own: writes the card list to CARDS_OUT; exit 0 written, 2 can't say, 3 no connector."""
    from files import safefile
    try:
        dll = load()
    except SynthError:
        return 3
    text = dll.kb_cards()
    if text is None:
        return 2
    safefile.write_bytes(os.environ[CARDS_OUT], text)
    return 0


def seen_cards():
    """Last cards() answer; None before any ask."""
    return _cards_seen


BACKEND_NAMES = {"vulkan": "Vulkan", "dx12": "DirectX 12", "metal": "Metal"}


def card_name(card):
    """Saved card text to dropdown label, e.g. "NVIDIA ... (Vulkan)"; None for Automatic."""
    if not card:
        return None
    backend, _, name = card.partition(":")
    return f"{name} ({BACKEND_NAMES.get(backend, backend)})"


def read_voices(text):
    """Typed max voices (user 2026-10-28): "300k", "1.5M", "1,000,000" -> int; ValueError if unreadable."""
    import math
    import re
    t = text.strip().lower().replace("_", "").replace(" ", "")
    # A comma before exactly three digits groups thousands; any other comma is the decimal point ("1,5m" = 1.5 million).
    t = re.sub(r",(?=\d{3}(?!\d))", "", t).replace(",", ".")
    m = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)(k|m|mil|million)?", t)
    if not m or len(m.group(1)) > 30:  # Caps the length: a pasted huge number overflowed.
        raise ValueError(text)
    v = float(m.group(1)) * {None: 1, "k": 1e3}.get(m.group(2), 1e6)
    if not math.isfinite(v):
        raise ValueError(text)
    return int(round(v))
PART_TYPE = 0xF5  # Connector status: data1 = channel, data2 = 0 melodic / 1 drums.
UNKNOWN_LEN = 0xFFFFFFFF  # Length of a note whose length isn't known.
# The graphics drivers take one thing at a time: card checks, soundfont loads and frees, Kestrel open / close, Max
# voices' top, the fonts' longest release, a Rendered ahead piece's whole life. Two starts at once can hang.
class _OpenLock:
    """The card queue: `with _OPENING:` or acquire() / release(lk). Re-entrant per thread; a card check stuck past
    CARD_STUCK_S is let go."""

    def __init__(self):
        self._swap = threading.Lock()  # Guards _lock, _owner, _depth, cards_since.
        self._lock = threading.Lock()
        self._owner, self._depth = None, 0  # Thread holding _lock, and how many times it took it.
        self._mine = threading.local()  # Each thread's taken locks, newest last.
        self.cards_since = None  # When the card check got the lock; None = none.
        # When a short driver call got the lock; None = none, a piece, or the card check.
        self.call_since = None

    def acquire(self, cards=False, piece=False, timeout=None):
        """Wait for the lock; returns it (for release), None on timeout. piece = held for a piece's whole life (never a
        stuck call)."""
        me = threading.get_ident()
        end = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._swap:
                lk = self._lock
                if self._owner == me:
                    self._depth += 1
                    return lk
            if lk.acquire(timeout=0.25):
                with self._swap:
                    if lk is self._lock:
                        self._owner, self._depth = me, 1
                        if cards:
                            self.cards_since = time.monotonic()
                        elif not piece:
                            self.call_since = time.monotonic()
                        return lk
                lk.release()  # A let-go check's old lock freed late: take the current one.
                continue
            self.drop_stuck()
            if end is not None and time.monotonic() >= end:
                return None

    def release(self, lk):
        with self._swap:
            if lk is self._lock:
                self._depth -= 1
                if self._depth > 0:
                    return
                self._owner, self.cards_since, self.call_since = None, None, None
        lk.release()

    def busy(self):
        """True while anything holds the card queue."""
        return self._lock.locked()

    def stuck_call(self):
        """True if a short driver call has held the queue BLOCKED_S or longer."""
        since = self.call_since
        return since is not None and time.monotonic() - since >= BLOCKED_S

    def drop_stuck(self):
        """Let go of a card check that held the lock past CARD_STUCK_S."""
        global _cards_broken, _cards_seen
        with self._swap:
            since = self.cards_since
            if since is None or time.monotonic() - since <= CARD_STUCK_S:
                return
            self._lock = threading.Lock()
            self._owner, self._depth, self.cards_since = None, 0, None
            if not CARDS_APART:  # A run of its own is ended by _cards_apart; asked again next time.
                _cards_broken = True
                _cards_seen = []

    def __enter__(self):
        held = getattr(self._mine, "held", None)
        if held is None:
            held = self._mine.held = []
        held.append(self.acquire())
        return self

    def __exit__(self, *exc):
        self.release(self._mine.held.pop())
        return False


_OPENING = _OpenLock()

# Window thread's wait for the card queue; on timeout QueueBusy: the caller goes on a thread or a background start.
WINDOW_WAIT_S = 0.25


class QueueBusy(Exception):
    """The card queue stayed busy for the window's thread."""


def _on_window():
    return threading.current_thread() is threading.main_thread()


@contextlib.contextmanager
def _card_queue():
    """`with _OPENING:` that raises QueueBusy after WINDOW_WAIT_S on the window's thread."""
    lk = _OPENING.acquire(timeout=WINDOW_WAIT_S) if _on_window() else _OPENING.acquire()
    if lk is None:
        raise QueueBusy()
    try:
        yield
    finally:
        _OPENING.release(lk)


class _Options(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("sample_rate", ctypes.c_uint32), ("block_frames", ctypes.c_uint32),
                ("ahead_blocks", ctypes.c_uint32), ("max_voices", ctypes.c_uint32),
                ("lower_by_itself", ctypes.c_uint32), ("limiter", ctypes.c_uint32),
                ("limiter_ceiling_db", ctypes.c_float), ("dc_blocker", ctypes.c_uint32),
                ("dc_blocker_hz", ctypes.c_float), ("interpolation", ctypes.c_uint32),
                ("steal_rule", ctypes.c_uint32), ("release_floor_db", ctypes.c_float),
                ("min_velocity", ctypes.c_uint32), ("admit_rule", ctypes.c_uint32),
                ("max_steal_percent", ctypes.c_uint32), ("max_layers", ctypes.c_uint32), ("filter", ctypes.c_uint32),
                ("lfo", ctypes.c_uint32), ("mod_env", ctypes.c_uint32),
                ("clock_seed", ctypes.c_double),  # Connector 0.9.0+; older ones read only the fields before it.
                ("omni_linked", ctypes.c_uint32),  # Connector 0.10.4+.
                ("lfo_phases", ctypes.c_double * 256),  # Connector 0.11.0+.
                ("rts_hz", ctypes.c_double), ("rts_tolerance", ctypes.c_double),  # Connector 0.12.0+, to the end.
                ("rts_hitches", ctypes.c_double), ("rts_seed", ctypes.c_uint64), ("rts_origin", ctypes.c_uint64)]


def _options(block=BLOCK, ahead=AHEAD, voices=MAX_VOICES, lower=True, limiter=2, ceiling_db=0.0, dc_blocker=True,
             dc_blocker_hz=0.0, interpolation=1, steal=2, release_floor=-100, min_velocity=0, admit=0, max_steal=25,
             max_layers=16, filter=True, lfo=True, mod_env=True, card="", clock_seed=0.0, omni_linked=False,
             lfo_phases=None, rts=False, rts_hz=60, rts_tol=50, rts_hitch=0, rts_seed=0, rts_origin=0):
    """Kestrel's keywords (App.kestrel_opts) -> the connector's options struct."""
    limiter = int(limiter) if int(limiter) in (0, 1, 2, OMNI) else 0
    return _Options(ctypes.sizeof(_Options), RATE, block, ahead, voices, int(lower), limiter, float(ceiling_db),
                    int(dc_blocker), dc_blocker_hz, interpolation, steal, release_floor, min_velocity, admit, max_steal,
                    max_layers, int(filter), int(lfo), int(mod_env), float(clock_seed), int(bool(omni_linked)),
                    (ctypes.c_double * 256)(*(lfo_phases if lfo_phases is not None else ())), rts_hz if rts else 0, rts_tol, rts_hitch,
                    rts_seed, rts_origin)


class _Stats(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("rendered", "handed", "silence", "late", "voices",
                                                      "budget_dropped", "kestrel_dropped", "stolen")] + \
               [(name, ctypes.c_uint32) for name in ("last_block_us", "worst_block_us", "allowance", "failed",
                                                      "last_prep_us", "voice_cap", "cuts")] + \
               [(name, ctypes.c_uint64) for name in ("keys_wanted", "keys_kept", "fast_blocks", "merged")] + \
               [(name, ctypes.c_float) for name in ("merge_mean", "merge_max")]


class _PieceStatus(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("state", ctypes.c_uint32), ("frames", ctypes.c_uint64),
                ("progress", ctypes.c_float), ("wall_ms", ctypes.c_uint32)]


_dll = None


def dll_path():
    base = os.path.join(PARTS, "kestrel")
    return os.path.join(base, "x64", DLL_NAME) if WINDOWS else os.path.join(base, "linux-x64", SO_NAME)


def available():
    """None if Kestrel works here, else the text key saying why not."""
    import platform
    if not (WINDOWS or sys.platform.startswith("linux")) or struct.calcsize("P") != 8 or \
            platform.machine().lower() not in ("amd64", "x86_64"):
        return "playback.kestrel_not_here"
    if not os.path.isfile(dll_path()):
        return "playback.kestrel_missing"
    return None


def load():
    """Loads the connector once; SynthError if it can't."""
    global _dll
    if _dll:
        return _dll
    why = available()
    if why:
        raise SynthError(why)
    try:
        d = ctypes.CDLL(dll_path())
    except OSError as e:
        raise SynthError("playback.kestrel_failed", err=e) from None
    p, u32 = ctypes.c_void_p, ctypes.c_uint32
    for name, args, res in (("kb_version", [], ctypes.c_char_p), ("kb_error", [p], ctypes.c_char_p),
                            ("kb_open", [ctypes.POINTER(ctypes.c_char_p), u32, ctypes.POINTER(_Options)], p),
                            ("kb_push", [p, p, p, p, u32], None), ("kb_push_len", [p, p, p, p, p, u32], None),
                            ("kb_push_copies", [p, p, p, p, p, p, u32], None),
                            ("kb_cancel", [p], None), ("kb_song", [p, ctypes.c_double, u32], None),
                            ("kb_cut", [p, ctypes.c_uint64], ctypes.c_uint64),
                            ("kb_set_lower", [p, u32], None), ("kb_stats", [p, ctypes.POINTER(_Stats)], None),
                            ("kb_fill", [p, p, u32], None), ("kb_close", [p], None),
                            ("kb_font_load", [ctypes.c_char_p, u32], p), ("kb_font_free", [p], None),
                            ("kb_load", [ctypes.POINTER(p), u32], p), ("kb_unload", [p], None),
                            ("kb_font_load_with", [ctypes.c_char_p, u32, u32], p),
                            ("kb_load_on", [ctypes.POINTER(p), u32, ctypes.c_char_p, ctypes.c_char_p], p),
                            ("kb_cards", [], ctypes.c_char_p),
                            ("kb_voices_top", [p, ctypes.POINTER(_Options)], u32),
                            ("kb_open_on", [p, ctypes.POINTER(_Options)], p)):
        fn = getattr(d, name)
        fn.argtypes, fn.restype = args, res
    # Rendered ahead piece calls: connector 0.4.0+; pieces as bytes from 0.5.0. Older DLLs lack them (pieces_here()).
    for name, args, res in (("kb_piece_start", [p, ctypes.c_char_p, ctypes.POINTER(_Options), u32, ctypes.c_uint64,
                                                ctypes.c_uint64], p),
                            ("kb_piece_start_bytes", [p, ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(_Options), u32,
                                                      ctypes.c_uint64, ctypes.c_uint64], p),
                            ("kb_piece_status", [p, ctypes.POINTER(_PieceStatus)], None),
                            ("kb_piece_wait", [p, u32], u32), ("kb_piece_cancel", [p], None),
                            ("kb_piece_audio", [p, ctypes.POINTER(ctypes.c_uint64)], ctypes.POINTER(ctypes.c_float)),
                            ("kb_piece_error", [p], ctypes.c_char_p), ("kb_piece_free", [p], None),
                            ("kb_repeat_marks", [], u32),
                            ("kb_longest_release", [p, ctypes.POINTER(_Options)], ctypes.c_double),  # Connector 0.8.0+.
                            # Output stage calls for Rendered ahead, connector 0.7.0+.
                            ("kb_stage_new", [ctypes.POINTER(_Options)], p), ("kb_stage_latency", [p], u32),
                            ("kb_stage_process", [p, p, u32], None), ("kb_stage_free", [p], None),
                            # 31-EDO channel tunings, connector 0.10.0+.
                            ("kb_tune", [p, u32, u32, ctypes.c_int32], None),
                            # Merlin's kept card devices let go, connector 0.10.2+.
                            ("kb_rts", [p, ctypes.c_int64, u32], None),
                            ("kb_merlin_let_go", [], ctypes.c_int32),
                            ("kb_sfz_files", [ctypes.c_char_p], ctypes.c_char_p)):
        fn = getattr(d, name, None)
        if fn is not None:
            fn.argtypes, fn.restype = args, res
    _dll = d
    return d


class Stage:
    """Kestrel's output stage over a joined sound (user 2026-11-04). Our own simpler limiter let a dense wall's fading
    end go dull, so don't replace it. process(x) returns float32 frames, held back by latency."""

    def __init__(self, d, handle):
        self.d, self.handle = d, handle
        self.latency = int(d.kb_stage_latency(handle))

    @classmethod
    def make(cls, limiter=2, ceiling_db=0.0, dc_blocker=True, omni_linked=False):
        try:
            d = load()
        except SynthError:
            return None
        if getattr(d, "kb_stage_new", None) is None:
            return None
        opts = _options(limiter=limiter, ceiling_db=ceiling_db, dc_blocker=dc_blocker, omni_linked=omni_linked)
        h = d.kb_stage_new(ctypes.byref(opts))
        return cls(d, h) if h else None

    def process(self, x):
        out = np.ascontiguousarray(x, np.float32).copy()
        if len(out) and self.handle:
            self.d.kb_stage_process(self.handle, out.ctypes.data, len(out))
        return out

    def close(self):
        if self.handle:
            self.d.kb_stage_free(self.handle)
            self.handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def repeat_marks():
    """Whether the connector reads Merlin's repeat marks (0.6.0+); older ones get them written out."""
    try:
        d = load()
    except SynthError:
        return False
    fn = getattr(d, "kb_repeat_marks", None)
    return fn is not None and fn() == 1


def version():
    """Connector version text, e.g. "0.1.0; Kestrel 1.3.0"; None if it can't load."""
    try:
        return load().kb_version().decode("utf-8", "replace")
    except SynthError:
        return None


def _at_least(want):
    v = version()
    try:
        return v is not None and tuple(int(n) for n in v.split(";")[0].strip().split(".")) >= want
    except ValueError:
        return False


def omni_here():
    """True if the connector has Kestrel's Omni (0.10.3+)."""
    return _at_least((0, 10, 3))


def linked_here():
    """True if the connector can link Omni's two sides (0.10.4+); the tick is hidden otherwise."""
    return _at_least((0, 10, 4))


def rts_here():
    """True if the connector has Kestrel's realtime simulation (0.13.0+); its ticks are hidden otherwise."""
    return _at_least((0, 13, 0))


def rts_late(opts):
    """Seconds Realtime simulation can hold an event back: the longest frame, + freezes (0.05-0.25 s each, but one
    can start inside another: 0.9 s in a row in 6 h of the most, 120 a minute)."""
    if not opts.get("rts"):
        return 0.0
    return (1 + opts["rts_tol"] / 200) / opts["rts_hz"] + (1.0 if opts["rts_hitch"] else 0.0)


def _error(d, h=None):
    text = d.kb_error(h)
    return text.decode("utf-8", "replace") if text else "?"


def plain_reason(err):
    """The error's reason as a lang key, in plain words."""
    key = getattr(err, "key", None)
    if key in ("playback.kestrel_missing", "playback.kestrel_not_here", "playback.kestrel_no_sound_device"):
        return key
    text = str(getattr(err, "values", {}).get("err", err)).lower()
    if text == "stuck":  # Set by App.kestrel_stuck: no sound, no error.
        return "ks.why_stuck"
    if text == BLOCKED_ERR.lower():
        return "ks.why_blocked"
    if getattr(err, "path", None):  # A soundfont that couldn't be read (no card asked yet).
        return "ks.why_memory" if any(w in text for w in ("out of memory", "allocat")) else "ks.why_font"
    for words, why in ((("out of memory", "outofmemory", "allocat"), "ks.why_memory"),
                       (("device lost", "devicelost", "device removed", "device reset"), "ks.why_lost"),
                       (("no usable gpu", "adapter", "no non-software", "vulkan", "dx12", "d3d12", "driver",
                         "request_device", "requestdevice", "gpu"), "ks.why_no_gpu"),
                       (("soundfont", "smpl", ".sf2", ".sfz", "riff", "sample"), "ks.why_font"),
                       (("winerror", "not found", "function", "dll", ".so"), "ks.why_connector"),
                       (("in time", "timed out"), "ks.why_slow")):
        if any(w in text for w in words):
            return why
    return "ks.why_other"


# Read soundfonts kept between starts (_banks: path -> (stamp, handle)); _kept = the card's copy. _BANKS is taken before
# _OPENING, never the reverse.
_BANKS = threading.Lock()
_banks = {}
_kept = None
# One start at a time: a later one waits on _STARTING and reuses the kept one.
# stop_starts() bumps _era; a start from before it stops between soundfonts.
_STARTING = threading.Lock()
_era = 0


def _given_up(era):
    """A start begun at era stops: SynthError marked .cancelled (said to nobody)."""
    if era != _era:
        err = SynthError("playback.kestrel_failed", err="start given up")
        err.cancelled = True
        raise err


# A card-queue call held this long = stuck. Soundfont file reads don't count.
BLOCKED_S = 10.0
BLOCKED_ERR = "Kestrel is stuck in the graphics driver"


PIECE_STUCK_S = 5.0  # A piece still there this long after cancel or free = stuck (a slow card: _patience).
DEAD_CLOSE_S = 3.0  # A close sent apart still running this long = stuck (a slow card: _patience).
STUCK_MOST_S = 30.0  # No card gets longer than this before the user is told.
_took = {"piece": 0.0, "close": 0.0}  # Longest stop of a piece / close of a Kestrel that did end, this run (s).
_dead_closes = {}  # Kestrel id -> time.monotonic() when its close went apart; None = waiting its turn, not counted.
_count_lock = threading.Lock()
_FREEING = {}  # Piece id -> time.monotonic() when its free began.
_ASKED = weakref.WeakSet()  # Pieces cancelled and not closed yet.


def _patience(least, kind):
    """Seconds before a stop counts as stuck: at least `least`, on a slow card twice what its slowest one took."""
    return max(least, min(STUCK_MOST_S, 2 * _took[kind]))


def pieces_stuck():
    """No input; True when a piece is stuck (see PIECE_STUCK_S)."""
    now, most = time.monotonic(), _patience(PIECE_STUCK_S, "piece")
    if any(now - t >= most for t in list(_FREEING.values())):
        return True
    for p in list(_ASKED):
        if p.asked_at and now - p.asked_at >= most and p.handle:
            # Short lock wait: a busy lock counts as not stuck this time.
            if p._lock.acquire(timeout=0.1):
                try:
                    st = _PieceStatus(ctypes.sizeof(_PieceStatus))
                    if p.handle:
                        p.dll.kb_piece_status(p.handle, ctypes.byref(st))
                        if st.state == RUNNING:
                            return True
                finally:
                    p._lock.release()
    return False


def stop_starts():
    """Starts on their way give up."""
    global _era
    _era += 1


def start_blocked():
    """(user 2026-11-29) True when Kestrel is stuck for good: a card-queue call held BLOCKED_S or more, a close apart or
    a piece stuck. Only a restart helps."""
    return _OPENING.stuck_call() or dead_closing(_patience(DEAD_CLOSE_S, "close")) or pieces_stuck()


def dead_closing(older=0.0):
    """True when a close sent apart has run `older` seconds or more (0 = any, waiting ones too)."""
    now = time.monotonic()
    return any(not older or t is not None and now - t >= older for t in list(_dead_closes.values()))


def apart_closed(most):
    """Wait up to `most` seconds for closes sent apart; True when none is left."""
    end = time.monotonic() + most
    while dead_closing() and time.monotonic() < end:
        time.sleep(0.02)
    return not dead_closing()


def starting():
    """True while a start runs."""
    return _STARTING.locked()


def _stamp(path, filter=True):
    """The file's (size, mtime, filter) stamp, to see if it changed."""
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns, bool(filter)


def _font_bank(path, filter=True):
    """Handle of a soundfont in memory (kept if unchanged); SynthError with .path on failure. Called holding _BANKS."""
    d = load()
    try:
        stamp = _stamp(path, filter)
    except OSError as e:
        err = SynthError("playback.kestrel_failed", err=e)
        err.path = path
        raise err from None
    old = _banks.get(path)
    if old is not None and old[0] == stamp:
        return old[1]
    _BANKS.release()  # Let go while reading: it takes seconds.
    try:
        h = d.kb_font_load_with(os.fsdecode(path).encode("utf-8"), RATE, int(bool(filter)))
        why = None if h else _error(d)
    finally:
        _BANKS.acquire()
    if not h:
        err = SynthError("playback.kestrel_failed", err=why)
        err.path = path
        raise err
    old = _banks.get(path)
    if old is not None:
        d.kb_font_free(old[1])
    _banks[path] = (stamp, h)
    return h


class Loaded:
    """Spiderweb's soundfont list on the graphics card, made by loaded_for(). SynthError if a font can't be read (.path)
    or the card can't start."""

    def __init__(self, fonts, era=None, card="", filter=True):
        d = self.dll = load()
        self.fonts = list(fonts)
        self.card, self.filter = card or "", bool(filter)
        self.card_wanted, self.card_why = self.card, None  # Picked card; card_why says why another card was used.
        self.handle = None
        era = _era if era is None else era
        with _BANKS:
            while True:  # Read each font; again if one was freed while a later one read.
                hs = []
                for f in self.fonts:
                    _given_up(era)  # A given-up start reads no more.
                    hs.append(_font_bank(f, filter))
                if all(_banks.get(f, (0, None))[1] == h for f, h in zip(self.fonts, hs)):
                    break
            _given_up(era)
            self.stamps = [_banks[f][0] for f in self.fonts]
            arr = (ctypes.c_void_p * max(1, len(hs)))(*hs)
            backend, _, name = self.card.partition(":")
            with _OPENING:
                h = d.kb_load_on(arr, len(hs), backend.encode("utf-8") or None, name.encode("utf-8") or None)
        if not h:
            raise SynthError("playback.kestrel_failed", err=_error(d))
        self.handle = h

    def fits(self, fonts, card="", filter=True):
        """True when loaded for exactly these fonts and card, none changed on disk since."""
        if self.handle is None or list(fonts) != self.fonts or (card or "") != self.card:
            return False
        try:
            return [_stamp(f, filter) for f in fonts] == self.stamps
        except OSError:
            return False

    def voices_top(self, block=BLOCK):
        """Most voices the card takes at this block size; None if unknown."""
        if self.handle is None:
            return None
        opts = _options(block=block, ahead=3, voices=1, lower=False)
        with _card_queue():  # Window's thread: QueueBusy after WINDOW_WAIT_S (see make_kestrel).
            top = self.dll.kb_voices_top(self.handle, ctypes.byref(opts)) if self.handle else 0
        return top or None

    def longest_release(self):
        """Seconds the longest note rings after note-off; None if unknown. Asked once."""
        if not hasattr(self, "_release"):
            fn = getattr(self.dll, "kb_longest_release", None)
            got = -1.0
            if fn is not None and self.handle:
                opts = _options(block=BLOCK, ahead=3, voices=1, lower=False)
                with _card_queue():
                    got = fn(self.handle, ctypes.byref(opts)) if self.handle else -1.0
            self._release = got if got >= 0 else None
        return self._release

    def close(self):
        """Frees the card's copy; open synths keep their own."""
        with _OPENING:
            if self.handle:
                self.dll.kb_unload(self.handle)
                self.handle = None


def loaded_for(fonts, card="", filter=True):
    """The kept Loaded if it fits these fonts, card and filter; else a new one, the old one closed first."""
    global _begun
    era = _era
    _begun += 1  # Queued frees from before this start are skipped.
    with _STARTING:  # Later starts find this one's kept.
        return _loaded_for(era, fonts, card, filter)


CARD_ROOM = 300 << 20  # bytes a load takes besides the samples (driver, card start; measured ~230 MB)
POOL_MOST = 2 << 30  # Kestrel's own limit: bigger soundfonts are read at half the sample rate (sample_pool_budget)
_anyway = []  # Sets of soundfonts the user picked "Load anyway" for; this run only.
_sizes = {}  # Soundfont path -> (stamp, _font_bytes' answer).


def _sf2_bytes(path):
    """Bytes an SF2's samples take once read at RATE (from its sample list, unused ones too); 0 if it can't be told."""
    with open(path, "rb") as f:
        end = os.fstat(f.fileno()).st_size
        start = f.read(12)
        if start[:4] != b"RIFF" or start[8:] != b"sfbk":
            return 0
        at, last = 12, end
        while at + 12 <= last:
            f.seek(at)
            name, size, kind = struct.unpack("<4sI4s", f.read(12))
            if name == b"LIST" and kind == b"pdta":
                at, last = at + 12, min(end, at + 8 + size)
            elif name == b"shdr":
                f.seek(at + 8)
                raw = f.read(min(size, last - at - 8))
                row = np.dtype([("name", "S20"), ("start", "<u4"), ("end", "<u4"), ("loop", "<u4", 2), ("rate", "<u4"),
                                ("rest", "S6")])
                got = np.frombuffer(raw, row, len(raw) // row.itemsize)[:-1]  # The last is the list's end mark.
                got = got[got["rate"] > 0]  # A broken one would count as hours of sound.
                long = np.maximum(got["end"].astype(np.int64) - got["start"], 0)
                need = int((long * (2.0 * RATE) / got["rate"]).sum())
                while need > POOL_MOST:
                    need //= 2
                return need
            elif name == bytes(4):  # An unfinished download: zeros to its end.
                return 0
            else:
                at += 8 + size + (size & 1)
    return 0


def _sample_bytes(path):
    """Bytes an SFZ's WAV / FLAC file takes unpacked at RATE, two sides at most; 0 if it can't be told."""
    with open(path, "rb") as f:
        end = os.fstat(f.fileno()).st_size
        rate = sides = frames = 0
        start = f.read(26)
        if start[:4] == b"fLaC":
            about = int.from_bytes(start[18:26], "big")  # 20 bits rate, 3 sides - 1, 5 depth - 1, 36 length
            rate, sides, frames = about >> 44, (about >> 41 & 7) + 1, about & (1 << 36) - 1
            frames = frames or end // sides  # Length left out: packed to about half.
        elif start[:4] == b"RIFF":
            at, frame = 12, 0
            while at + 8 <= end and not frames:
                f.seek(at)
                name, size = struct.unpack("<4sI", f.read(8))
                if name == b"fmt ":
                    _, sides, rate, _, frame = struct.unpack("<HHIIH", f.read(14))
                elif name == b"data":
                    frames = min(size, end - at - 8) // max(1, frame)
                at += 8 + size + (size & 1)
    return frames * min(sides, 2) * 2 * RATE // rate if rate else 0


def _sfz_files(path):
    """The sample files an SFZ names, as Kestrel finds them (connector 0.13.4+; else as BASSMIDI does)."""
    fn = getattr(load(), "kb_sfz_files", None)
    if fn is None:
        from files import sfz
        return sfz.read(path)[0]
    got = fn(os.fsdecode(path).encode("utf-8"))
    return got.decode("utf-8", "replace").split("\n") if got else []


def _font_bytes(path):
    """About how many bytes a soundfont's samples take once read; 0 if it can't be told (never refused for it)."""
    try:
        stamp = _stamp(path)
        if _sizes.get(path, (None,))[0] != stamp:
            sfz = path.lower().endswith(".sfz")
            _sizes[path] = stamp, sum(map(_part_bytes, _sfz_files(path))) if sfz else _sf2_bytes(path)
        return _sizes[path][1]
    except (OSError, ValueError, struct.error, SynthError):
        return 0


def _part_bytes(path):
    try:
        return _sample_bytes(path)
    except (OSError, struct.error):  # Gone or cut short: the others still count.
        return 0


def room_needed(fonts, filter=True):
    """About how many bytes of the PC's memory loading these soundfonts takes at its highest, over what's in use now."""
    sizes = {f: _font_bytes(f) for f in fonts}
    read = {f for f, (stamp, _) in list(_banks.items()) if f in sizes and _unchanged(f, stamp, filter)}
    # An SFZ's samples are gathered in a list that doubles as it grows: up to twice their size.
    need = sum(n * (2 if f.lower().endswith(".sfz") else 1) for f, n in sizes.items() if f not in read)
    return int(need + 1.1 * sum(sizes[f] for f in fonts)) + CARD_ROOM  # + their copy for the card


def _unchanged(path, stamp, filter):
    try:
        return _stamp(path, filter) == stamp
    except OSError:
        return False


def _check_room(fonts, filter):
    """SynthError (.low_memory, .fonts) when the PC hasn't the memory to load these: running out inside Kestrel ends
    the program, nothing can catch it."""
    from files.system import memory_left
    if any(set(fonts) <= ok for ok in _anyway):
        return
    left = memory_left()
    if left is None or left >= (need := room_needed(fonts, filter)):
        return
    merlin_let_go_now()
    left = memory_left()
    if left is None or left >= need:
        return
    # Rounded apart: a near miss never reads as if it fits.
    err = SynthError("ks.why_pc_memory", need=f"{math.ceil(need / 2**30 * 10) / 10:.1f}",
                     left=f"{math.floor(left / 2**30 * 10) / 10:.1f}")
    err.low_memory, err.fonts = True, list(fonts)
    raise err


def check_room_first(fonts, card=""):
    """_check_room ahead of work that needs the soundfonts; skipped (the load itself checks) while another start runs or
    other soundfonts are still held."""
    if kept_for(fonts, card) is not None or not _STARTING.acquire(blocking=False):
        return
    try:
        if _kept is None and all(f in fonts for f in list(_banks)):
            _check_room(fonts, True)
    finally:
        _STARTING.release()


def load_anyway(fonts):
    """The user wants these soundfonts loaded, all or some of them, whatever the memory check says."""
    _anyway.append(set(fonts))


def _loaded_for(era, fonts, card, filter):
    """loaded_for's work; holds _STARTING."""
    global _kept
    _given_up(era)
    _tidy_due()  # Queued font-list changes run before this start looks at the kept one.
    wanted, card = card, card_in_use(card)
    kept = _kept
    if kept is not None and kept.fits(fonts, card, filter):
        return kept
    drop_loaded()
    forget(keep=fonts)
    _check_room(fonts, filter)
    try:
        new = Loaded(fonts, era, card, filter)
    except SynthError as e:
        # Card missing or failed: fall back to Kestrel's own pick; card_why says which.
        if not card or getattr(e, "cancelled", False):
            raise
        why = str(e.values.get("err", ""))
        missing = "no gpu adapter matched" in why
        if not missing:
            _bad_cards[card] = why
        new = Loaded(fonts, era, "", filter)
        new.card_why = "missing" if missing else "failed"
    new.card_wanted = wanted
    if era != _era:  # Given up while on the card: close it and keep nothing.
        new.close()
        _given_up(era)
    _kept = new
    return new


def kept_for(fonts, card="", filter=True):
    """The kept Loaded if it fits, else None; never reads."""
    kept = _kept
    return kept if kept is not None and kept.fits(fonts, card_in_use(card), filter) else None


_bad_cards = {}  # Cards that failed this run: card -> why; retried after a Spiderweb restart.


def card_in_use(card):
    """The card to start on: "" (Kestrel's pick) if the picked one failed this run."""
    return "" if card in _bad_cards else card or ""


def drop_loaded():
    """Frees the card's copy; fonts stay read in memory."""
    global _kept
    kept, _kept = _kept, None
    if kept is not None:
        kept.close()


def forget(keep=None, paths=None):
    """Frees read soundfonts: all but keep (None = all), or just paths."""
    if not _banks:
        return
    with _BANKS:
        for p in list(_banks):
            if (p in paths) if paths is not None else (keep is None or p not in keep):
                _, h = _banks.pop(p)
                load().kb_font_free(h)


# (user 2026-11-29) Freeing runs at once when nothing is starting, else on a helper thread; the window never waits.
_tidy_lock = threading.Lock()
_tidy_jobs = []  # (begun-at count or None = always run, fn), in order.
_tidy_on = False  # The helper thread is working through the queue.
_begun = 0  # Starts begun so far.


def _tidy(fn, stale_ok=True):
    """Queues fn() for the helper thread; never waits."""
    global _tidy_on
    with _tidy_lock:
        _tidy_jobs.append((_begun if stale_ok else None, fn))
        if not _tidy_on:
            _tidy_on = True
            threading.Thread(target=_tidy_run, daemon=True, name="kestrel-tidy").start()


def _tidy_run():
    global _tidy_on
    while True:
        with _STARTING:  # A start on its way finishes first.
            with _tidy_lock:
                if not _tidy_jobs:
                    _tidy_on = False
                    return
                begun, fn = _tidy_jobs.pop(0)
            if begun is None or begun == _begun:
                try:
                    fn()
                except Exception:  # noqa: BLE001 (into errors.log, no console in the exe; the next jobs still run)
                    from files import errors
                    errors.write_log(*sys.exc_info(), "(Kestrel: freeing in the background)")


def _tidy_due():
    """Holding _STARTING: runs the always-run jobs now; the rest stay queued."""
    with _tidy_lock:
        due = [fn for begun, fn in _tidy_jobs if begun is None]
        _tidy_jobs[:] = [(b, fn) for b, fn in _tidy_jobs if b is not None]
    for fn in due:
        try:
            fn()
        except Exception:  # noqa: BLE001 (into errors.log, as on the helper)
            from files import errors
            errors.write_log(*sys.exc_info(), "(Kestrel: freeing before a start)")


def tidy_waiting():
    """Freeing still queued on the helper (tests)."""
    return bool(_tidy_jobs) or _tidy_on


def _let_go_now():
    drop_loaded()
    forget()


def let_go():
    """Frees everything kept; starts on their way give up. Never waits."""
    stop_starts()
    _tidy(_let_go_now)


_merlin_at = None  # time.monotonic() a Merlin piece last began or ended; None = Merlin keeps nothing.
_merlin_live = 0  # Merlin pieces not closed yet.
_merlin_asked = 0.0  # when letting go was last asked (the ask can be skipped or time out: asked again later).
_merlin_lock = threading.Lock()


def _merlin_piece(n):
    """A Merlin piece began (1) or was closed (-1)."""
    global _merlin_at, _merlin_live
    with _merlin_lock:
        _merlin_live += n
        _merlin_at = time.monotonic()


def merlin_rested(secs):
    """True when Merlin's kept memory can go: no piece for secs, not asked for just now."""
    now = time.monotonic()
    return _merlin_at is not None and not _merlin_live and now - _merlin_at >= secs and \
        now - _merlin_asked > MERLIN_LET_GO_WAIT_S


MERLIN_LET_GO_WAIT_S = 10.0  # Longest wait for the card queue; a stuck piece is left for next time.


def merlin_let_go():
    """(user 2026-11-29) Frees the device memory Merlin keeps between pieces; soundfonts stay. Helper thread, after
    pieces still being made: closing a device beside them clashes on the card."""
    global _merlin_asked
    _merlin_asked = time.monotonic()
    _tidy(merlin_let_go_now)


def merlin_let_go_now():
    """merlin_let_go's work, on this thread (never the window's)."""
    global _merlin_at, _merlin_asked
    d = _dll
    fn = getattr(d, "kb_merlin_let_go", None) if d is not None else None
    if fn is None:
        return
    lk = _OPENING.acquire(timeout=MERLIN_LET_GO_WAIT_S)
    if lk is None:
        return
    try:
        fn()
        with _merlin_lock:
            if not _merlin_live:
                _merlin_at, _merlin_asked = None, 0.0
    finally:
        _OPENING.release(lk)


def drop_loaded_soon():
    """drop_loaded on the helper thread; never waits."""
    _tidy(drop_loaded)


def fonts_changed(keep, again=()):
    """Font list changed: frees the card's part, unlisted fonts and `again` (picked again: read anew). Never waits."""
    stop_starts()

    def job():
        drop_loaded()
        forget(keep=keep)
        if again:
            forget(paths=again)
    _tidy(job, stale_ok=False)


# Rendered ahead's pieces: MIDI made into audio by Merlin or Kestrel on a Loaded's soundfonts. Merlin refuses 31-EDO,
# Velocity threshold and 2+ soundfonts (FAILED); the caller then uses Kestrel.
PIECE_BLOCK = 4096  # Block size; Merlin uses at most 2048.
ENGINES = {"kestrel": 0, "merlin": 1}
RUNNING, DONE, FAILED, CANCELLED = 0, 1, 2, 3


def pieces_here():
    """True when the connector can make pieces."""
    try:
        return hasattr(load(), "kb_piece_start")
    except SynthError:
        return False


class Piece:
    """One piece, started at once. midi = path or bytes; skip / most = frames dropped at start / kept after (0 = all);
    opts: limiter Off by default (Spiderweb's own limiter runs over the joined pieces). close() waits for its thread:
    not on the window's thread."""

    asked_at = 0.0  # time.monotonic() when cancel() was first asked; 0 = not.

    def __init__(self, loaded, midi, engine="merlin", skip=0, most=0, delete_midi=False, **opts):
        d = self.dll = load()
        if not pieces_here():
            raise SynthError("playback.kestrel_failed", err="this connector can't render pieces")
        self.midi, self.delete_midi, self.engine = midi, delete_midi, engine
        o = dict(block=PIECE_BLOCK, limiter=0, dc_blocker=False)
        o.update(opts)
        self._opts = _options(**o)  # Kept alive while the connector reads it.
        self._lock = threading.Lock()
        self.handle, self._queue = None, None
        if loaded is None or not loaded.handle:
            raise SynthError("playback.kestrel_failed", err="no soundfonts loaded")
        if isinstance(midi, (bytes, bytearray)) and not hasattr(d, "kb_piece_start_bytes"):
            fd, path = tempfile.mkstemp(".mid", "spiderweb-piece-")  # Older connector: write the bytes to a temp file.
            with os.fdopen(fd, "wb") as f:
                f.write(midi)
            self.midi, self.delete_midi, midi = path, True, path
        # Card queue held until close(): Merlin opens its own device.
        self._queue = _OPENING.acquire(piece=True)
        try:
            if not loaded.handle:  # Let go while waiting its turn.
                raise SynthError("playback.kestrel_failed", err="no soundfonts loaded")
            if isinstance(midi, (bytes, bytearray)):  # Bytes go straight to the connector, never to disk.
                self.midi = None
                # Bytearray handed over in place, no copy here.
                held = (ctypes.c_char * len(midi)).from_buffer(midi) if isinstance(midi, bytearray) else midi
                self.handle = d.kb_piece_start_bytes(loaded.handle, held, len(midi), ctypes.byref(self._opts),
                                                     ENGINES[engine], int(skip), int(most))
                del held
            else:
                self.handle = d.kb_piece_start(loaded.handle, os.fsdecode(midi).encode("utf-8"),
                                               ctypes.byref(self._opts), ENGINES[engine], int(skip), int(most))
            if not self.handle:
                raise SynthError("playback.kestrel_failed", err=_error(d))
            if engine == "merlin":
                _merlin_piece(1)
        except BaseException:
            self._let_queue_go()
            raise

    def _let_queue_go(self):
        q, self._queue = self._queue, None
        if q is not None:
            _OPENING.release(q)

    def status(self):
        """Dict: state (RUNNING/DONE/FAILED/CANCELLED), frames, progress 0..1, seconds (0 while running)."""
        st = _PieceStatus(ctypes.sizeof(_PieceStatus))
        with self._lock:
            if not self.handle:
                return {"state": CANCELLED, "frames": 0, "progress": 0.0, "seconds": 0.0}
            self.dll.kb_piece_status(self.handle, ctypes.byref(st))
        return {"state": st.state, "frames": st.frames, "progress": st.progress, "seconds": st.wall_ms / 1000}

    def wait(self, timeout=None):
        """Waits until finished or timeout; returns the state."""
        end = None if timeout is None else time.monotonic() + timeout
        while True:  # Short waits so close() can run between them.
            left = 0.05 if end is None else max(0.0, min(0.05, end - time.monotonic()))
            with self._lock:
                if not self.handle:
                    return CANCELLED
                state = self.dll.kb_piece_wait(self.handle, int(left * 1000))
            if state != RUNNING or (end is not None and time.monotonic() >= end):
                return state

    def cancel(self):
        """Asks it to stop; it turns CANCELLED soon."""
        with self._lock:
            if self.handle:
                if not self.asked_at:
                    self.asked_at = time.monotonic()  # When cancel() was first asked; see pieces_stuck.
                    _ASKED.add(self)
                self.dll.kb_piece_cancel(self.handle)

    def audio(self):
        """Finished audio as float32 (frames, 2), a copy; None before DONE."""
        n = ctypes.c_uint64()
        with self._lock:
            if not self.handle:
                return None
            ptr = self.dll.kb_piece_audio(self.handle, ctypes.byref(n))
            if not ptr:
                return None
            if not n.value:
                return np.zeros((0, 2), np.float32)
            return np.ctypeslib.as_array(ptr, shape=(n.value * 2,)).reshape(-1, 2).copy()

    def error(self):
        """Why it failed (text); None if not."""
        with self._lock:
            text = self.dll.kb_piece_error(self.handle) if self.handle else None
        return text.decode("utf-8", "replace") if text else None

    def close(self):
        """Stops, frees, removes the MIDI if asked; waits for its thread."""
        with self._lock:
            h, self.handle = self.handle, None
        _ASKED.discard(self)
        if h:
            began = _FREEING[id(self)] = time.monotonic()  # Freeing began; see pieces_stuck.
            try:
                self.dll.kb_piece_free(h)
            finally:
                if self.engine == "merlin":
                    _merlin_piece(-1)
                _FREEING.pop(id(self), None)
                _took["piece"] = max(_took["piece"], time.monotonic() - began)
        if getattr(self, "_queue", None) is not None:  # Card queue let go once the thread has ended.
            self._let_queue_go()
        if self.delete_midi:
            try:
                os.remove(self.midi)
            except OSError:
                pass
            self.delete_midi = False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class Kestrel:
    """One Kestrel synth, open until close(). fonts = soundfont list, top first; loaded = a Loaded for them, None = read
    here; synth = files.synth.Synth. SynthError if it can't open. Slow without loaded: not on the window's thread."""

    def __init__(self, synth, fonts, block=BLOCK, ahead=None, loaded=None, **sound):
        """Opens the connector on fonts; sound = the _options keywords."""
        d = self.dll = load()
        self.bass = synth.bass
        self.block = block
        self.handle = None
        # calls inside the connector now: a close waits for them, else a call reads freed memory
        self._calls = threading.Condition()
        self._busy = 0
        if ahead is None:  # same time made ahead at any block size: 3 blocks at least
            ahead = max(3, -(-AHEAD * BLOCK // block))
        self.ahead = ahead
        opts = _options(block=block, ahead=ahead, **sound)
        names = (ctypes.c_char_p * max(1, len(fonts)))(*[os.fsdecode(f).encode("utf-8") for f in fonts])
        self.stream = 0
        if not synth.can_play:  # checked before the card is touched, so nothing to close
            raise SynthError("playback.kestrel_no_sound_device")
        with _card_queue():  # window's thread: QueueBusy, see make_kestrel
            if loaded is None:
                h = d.kb_open(names, len(fonts), ctypes.byref(opts))
            elif loaded.handle:
                h = d.kb_open_on(loaded.handle, ctypes.byref(opts))
            else:  # let go meanwhile: the start is cancelled, not reported
                err = SynthError("playback.kestrel_failed", err="start given up")
                err.cancelled = True
                raise err
        if not h:
            raise SynthError("playback.kestrel_failed", err=_error(d))
        self.handle = h
        # connector's own function as the stream proc; buffer 0, as it keeps blocks ready
        self._proc = _STREAMPROC(ctypes.cast(d.kb_streamproc, ctypes.c_void_p).value)
        self.stream = self.bass.BASS_StreamCreate(RATE, 2, _SAMPLE_FLOAT, self._proc, h)
        if self.stream:
            self.bass.BASS_ChannelSetAttribute(self.stream, _ATTRIB_BUFFER, 0.0)
        # a device that can't start plays silent: check the start, close through the card queue
        if not self.stream or not self.bass.BASS_ChannelPlay(self.stream, 0):
            err = self.bass.BASS_ErrorGetCode()
            self._close()
            raise SynthError("synth.failed", err=err)

    def _call(self, fn, *args, default=None):
        """Calls fn(handle, *args); default once closed."""
        with self._calls:
            h = self.handle
            if not h:
                return default
            self._busy += 1
        try:
            return fn(h, *args)
        finally:
            with self._calls:
                self._busy -= 1
                self._calls.notify_all()

    def push_copies(self, frames, msgs, tracks, copies):
        """Pushes copies[i] exact copies per note-on (caller leaves out their note-offs); arrays uint64, uint32, uint16,
        uint32 (in that order) and contiguous."""
        n = len(msgs)
        if n:
            self._call(self.dll.kb_push_copies, frames.ctypes.data, msgs.ctypes.data, tracks.ctypes.data, None,
                       copies.ctypes.data, n)

    def push(self, frames, msgs, tracks, lens=None):
        """Queues frames (output frame each), msgs (status | data1 << 8 | data2 << 16 | port << 24), tracks (note budget
        share), lens (note-on length in frames; UNKNOWN_LEN = unknown). Whole blocks, well ahead."""
        n = len(msgs)
        if not n or not self.handle:
            return
        f = np.ascontiguousarray(frames, np.uint64)
        m = np.ascontiguousarray(msgs, np.uint32)
        t = np.ascontiguousarray(tracks, np.uint16)
        if lens is None:
            self._call(self.dll.kb_push, f.ctypes.data, m.ctypes.data, t.ctypes.data, n)
        else:
            ln = np.ascontiguousarray(lens, np.uint32)
            self._call(self.dll.kb_push_len, f.ctypes.data, m.ctypes.data, t.ctypes.data, ln.ctypes.data, n)

    def cancel(self):
        """Forgets messages not made into sound yet; sounding notes keep going."""
        self._call(self.dll.kb_cancel)

    def tune(self, tunings):
        """tunings = [(channel, 12 cents)] from the next block on; False if the connector has no kb_tune."""
        fn = getattr(self.dll, "kb_tune", None)
        if fn is None or not self.handle:
            return False
        for ch, cents in tunings:
            for pc, c in enumerate(cents):
                self._call(fn, int(ch), pc, int(round(c * 2048)))
        return True

    def cut(self, frame):
        """Takes back what was sent from frame on; returns the frame it took back from, or None."""
        at = self._call(self.dll.kb_cut, int(frame))
        return None if at is None or at == 2 ** 64 - 1 else int(at)

    def set_song(self, origin, song):
        """song number (0 = none) and the frame its time 0 falls on; places keep the note limits of their first play."""
        self._call(self.dll.kb_song, float(origin), int(song) & 0xFFFFFFFF)

    def set_rts(self, origin):
        """Realtime simulation holds messages back from now on, the song's time 0 at frame origin; None = not now."""
        fn = getattr(self.dll, "kb_rts", None)
        if fn is not None:
            self._call(fn, 0 if origin is None else int(origin), int(origin is not None))

    def set_lower(self, on):
        self._call(self.dll.kb_set_lower, int(on))

    def stats(self):
        """The connector's counters as a dict (KbStats in native/kestrel_bridge)."""
        s = _Stats()
        self._call(self.dll.kb_stats, ctypes.byref(s))
        return {name: getattr(s, name) for name, _ in _Stats._fields_}

    def frame(self):
        """Frame being handed to the speakers now."""
        return self.stats()["handed"]

    def error(self):
        """The render's error text once it failed, else None."""
        return self._call(lambda h: _error(self.dll, h)) if self.stats()["failed"] else None

    def anchor(self, ms=30):
        """(perf_counter time, frame) the speakers get then: the reading over ms that puts the frame furthest ahead (the
        device pulls in jumps)."""
        best = None
        end = time.perf_counter() + ms / 1000
        while True:
            now = time.perf_counter()
            f = self.frame()
            if best is None or f - (now - best[0]) * RATE > best[1]:
                best = (now, f)
            if now >= end:
                return best
            time.sleep(0.001)

    def health(self, wait=0.3):
        """alive: rendered counter moves; dead: device pulls but it doesn't; unknown: device takes no sound (not a
        failure)."""
        st = self.stats()
        first = st["rendered"]
        pulled = st["handed"] + st["silence"]
        end = time.monotonic() + wait
        while time.monotonic() < end:
            time.sleep(0.01)
            st = self.stats()
            if st["rendered"] != first:
                return "alive"
        return "dead" if st["handed"] + st["silence"] != pulled else "unknown"

    def close(self):
        """Frees the stream, then the connector; on the window's thread a stuck one is closed apart (a close there can
        hang forever)."""
        # shortcut: a silent device costs health()'s 0.3 s here; if that pause is ever noticed, skip it when KestrelOut
        # already counts the device stalled.
        if _on_window() and self.handle and self.health() != "alive":
            self.close_apart(dead=True)  # a silent device closes apart too
            return
        self._close()

    def _close(self):
        if self.stream:
            self.bass.BASS_StreamFree(self.stream)
            self.stream = 0
        if self.handle:
            def clock(t):  # a dead close's time so far: a slow start ahead of it in the queue isn't its own
                with _count_lock:
                    if id(self) in _dead_closes:
                        _dead_closes[id(self)] = t
            clock(None)
            try:
                with _card_queue():  # frees its part of the card; never beside a start
                    clock(time.monotonic())
                    with self._calls:
                        # window's thread waits WINDOW_WAIT_S for calls still inside, then closes apart
                        if not self._calls.wait_for(lambda: not self._busy,
                                                    WINDOW_WAIT_S if _on_window() else None):
                            raise QueueBusy
                        h, self.handle = self.handle, None
                    if h:
                        began = time.monotonic()
                        self.dll.kb_close(h)
                        _took["close"] = max(_took["close"], time.monotonic() - began)
            except QueueBusy:
                self.close_apart()

    def close_apart(self, dead=False):
        """close() on its own thread, not waited for; dead = it isn't making sound: start_blocked() is True once
        that close has run DEAD_CLOSE_S (maybe never ends)."""
        if not self.handle and not self.stream:
            return
        if dead:
            with _count_lock:
                _dead_closes[id(self)] = time.monotonic()

        def run():
            try:
                self._close()
            except Exception:  # noqa: BLE001 (nobody to tell: errors.log)
                from files import errors
                errors.write_log(*sys.exc_info(), "(Kestrel: closing in the background)")
            finally:
                if dead:
                    with _count_lock:
                        _dead_closes.pop(id(self), None)
        threading.Thread(target=run, daemon=True, name="kestrel-close").start()


LEAD = 0.2  # player's send-ahead in seconds; more than the blocks made ahead (64 ms)
GAP_S = 0.01  # how often waited() asks for the silence handed out
STALL_S = 0.3  # device taking no sound this long: the line waits
NOW = 0  # frame of a message for the next block made: a clock's frame runs ahead of the sound when Kestrel is behind,
# and a tempo change's cut still waiting would take it back
DEVICE_GONE_S = 10.0  # device silent this long: playing stops with a message


class KestrelOut:
    """Kestrel as a MIDI out: send() sounds now; send_at(msg, when) sounds at an exact perf_counter time."""

    lead = LEAD
    own_ports = None  # port each own port plays on; None = as sent
    hold = 0  # frames Realtime simulation can hold a message back; 0 = off
    feeder = None  # the LoadedPlayer whose notes go in; only it pushes them, under gate
    align = 0.0  # frames own notes are moved by to lie as the loaded MIDI's (line_start)
    _pulled, _pulled_at, _stall_from = None, 0.0, None  # frames the device took; set by resync

    def __init__(self, synth, fonts, loaded=None, **kw):
        self.k = Kestrel(synth, fonts, loaded=loaded, **kw)
        self.opts = dict(kw)  # kept for App.fresh_builtin: changed settings reopen it
        # past the made-ahead blocks + 3: at block 2048 a shorter lead came late
        self.lead = max(LEAD, (self.k.ahead + 3) * self.k.block / RATE)
        self.font_paths = list(fonts)  # kept for App.fresh_builtin: another font list reopens it
        self._lock = threading.Lock()
        self.gate = threading.Lock()
        self._frames, self._msgs, self._lens = [], [], []
        self._offs = []  # note-offs pushed ahead; cancel() sends them again
        self._own = []  # pushed ahead; retime() takes them back and pushes again
        self.late = 0  # messages that came too late (frame already made)
        self.hold = int(rts_late(kw) * RATE)  # frames Realtime simulation can hold a message back
        self.resync()

    def fresh(self):
        """Resets every channel for a new Play, clock lined up first (after sleep, messages went far ahead)."""
        from files.play_loaded import ALL_BACK, on_ports
        with self.gate:
            self.feeder = None
        self.own_ports = None
        self.line_stop()
        self.resync()
        ms = on_ports(ALL_BACK, range(16))
        self.k.push([NOW] * len(ms), ms, [0] * len(ms))

    def line_start(self, when, sec, whole_blocks=False):
        """A play begins, song second sec sounding at perf_counter time when. whole_blocks: own notes laid from a block
        edge, as a loaded MIDI's feeder lays its own (same tick = same frame). Realtime simulation counts its frames
        from the song's start, the same till Stop, tempo changes too (else notes and their offs could swap)."""
        f = self._f0 + (when - sec - self._t0) * RATE
        base = round(f / self.k.block) * self.k.block if whole_blocks else round(f)
        self.align = base - f if whole_blocks else 0.0
        if self.hold:
            self.k.set_rts(base)

    def line_stop(self):
        """The play ended: messages sound when due (Stop's note-offs, keys played by hand)."""
        self.align = 0.0
        if self.hold:
            self.k.set_rts(None)

    def own_apart(self, used):
        """Puts own shapes on the ports the loaded MIDI (used) leaves free; none free = shared."""
        spare = [p for p in range(LIVE_PORTS, 16) if p not in used]
        self.own_ports = [p if p not in used or not spare else spare.pop(0) for p in range(LIVE_PORTS)] + \
            list(range(LIVE_PORTS, 16))

    def resync(self):
        """Re-lines frames with the clock: the card's clock drifts from perf_counter."""
        self._t0, self._f0 = self.k.anchor()
        st = self.k.stats()
        self._gaps, self._gap_at = st["silence"], 0.0
        self._pulled, self._pulled_at, self._stall_from = st["handed"] + st["silence"], time.perf_counter(), None

    def waited(self):
        """Seconds to wait: silence handed out, or the device taking nothing. The line waits too, always (user
        2026-10-28)."""
        now = time.perf_counter()
        if now - self._gap_at < GAP_S:
            return 0.0
        self._gap_at = now
        st = self.k.stats()
        got, pulled = st["silence"], st["handed"] + st["silence"]
        d = 0.0
        if got > self._gaps:
            d = (got - self._gaps) / RATE
            self._gaps = got
        if pulled != self._pulled:
            self._pulled, self._pulled_at, self._stall_from = pulled, now, None
        elif now - self._pulled_at > STALL_S:
            # counted from the last frame the device took, so the line stays with the sound
            since = self._pulled_at if self._stall_from is None else self._stall_from
            d += now - since
            self._stall_from = now
        self._t0 += d
        return d

    def stalled_for(self):
        """Seconds the device has taken no sound while playing (0 = it takes it)."""
        st = self.k.stats()
        if st["handed"] + st["silence"] != self._pulled:
            return 0.0
        return max(0.0, time.perf_counter() - self._pulled_at)

    def frame_at(self, when):
        return max(0, int(round(self._f0 + (when - self._t0) * RATE)))

    def send(self, msg):
        self.send_at(msg, time.perf_counter())
        self.flush(everything=True)

    def tune(self, tunings):
        """Tunes 31-EDO channels; waiting messages go out first."""
        self.flush(everything=True)
        return self.k.tune(tunings)

    def send_at(self, msg, when, length=None):
        """msg sounds at perf_counter time when; length = note-on length in seconds (None = unknown)."""
        f = max(0, int(round(self._f0 + (when - self._t0) * RATE + self.align)))
        if self.own_ports is not None:
            msg = msg & 0xF0FFFFFF | self.own_ports[msg >> 24 & 15] << 24
        with self._lock:
            self._frames.append(f)
            self._msgs.append(msg)
            self._lens.append(UNKNOWN_LEN if length is None else min(int(length * RATE), UNKNOWN_LEN - 1))
            if msg & 0xF0 == 0x80 or (msg & 0xF0 == 0x90 and not (msg >> 16) & 0x7F):
                self._offs.append((f, msg))

    def flush(self, everything=False):
        """Pushes sent messages up to the last whole block (everything=True: all of them)."""
        with self._lock:
            if not self._msgs:
                return
            if everything:
                n = len(self._msgs)
            else:
                b = self.k.block
                edge = self.frame_at(time.perf_counter() + self.lead) // b * b
                n = next((i for i, f in enumerate(self._frames) if f >= edge), len(self._frames))
                if not n:
                    return
            fr, ms, ln = self._frames[:n], self._msgs[:n], self._lens[:n]
            del self._frames[:n], self._msgs[:n], self._lens[:n]
            if len(self._offs) > 4096:  # only the ones still ahead are needed
                now = self.k.frame() - self.hold
                self._offs = [o for o in self._offs if o[0] >= now]
            made = self.k.stats()["rendered"]
            self._own = [o for o in self._own if o[0] >= made] + list(zip(fr, ms, ln))
        tracks = [(m & 15) | ((m >> 24) & 15) << 4 for m in ms]
        made = self.k.stats()["rendered"]
        if fr[0] < made:  # a frame already made sounds at the next block's start: a little late
            self.late += sum(f < made for f in fr)
        self.k.push(fr, ms, tracks, ln)

    def retime(self, at, convert):
        """The tempo changed while playing: what was sent from frame at on (already taken back by Kestrel.cut) goes back
        in, moved by convert(frame); a note's off stays after its on."""
        with self._lock:
            got = [o for o in self._own if o[0] >= at]
            self._own = [o for o in self._own if o[0] < at]
            got += list(zip(self._frames, self._msgs, self._lens))
            self._frames, self._msgs, self._lens = [], [], []
            moved = sorted(((max(at, int(convert(f))), m, ln) for f, m, ln in got), key=lambda o: o[0])
            self._offs = [o for o in self._offs if o[0] < at]
            for f, m, ln in moved:
                self._frames.append(f)
                self._msgs.append(m)
                self._lens.append(ln)
                if m & 0xF0 == 0x80 or (m & 0xF0 == 0x90 and not (m >> 16) & 0x7F):
                    self._offs.append((f, m))
        self.flush()

    def cancel(self):
        """Forgets what was sent ahead; its note-offs sound now, so nothing rings."""
        with self._lock:
            # once: a stats call per note-off made Stop slow. Ones held back are forgotten with the rest: sent again.
            # Half a second back too: a Kestrel behind may not have taken Stop's own offs yet.
            now = self.k.frame() - self.hold - RATE // 2
            offs = [m for f, m in self._offs if f >= now]
            offs += [m for m in self._msgs if m & 0xF0 == 0x80 or (m & 0xF0 == 0x90 and not (m >> 16) & 0x7F)]
            self._frames, self._msgs, self._lens, self._offs, self._own = [], [], [], [], []
        self.k.cancel()
        if offs:
            self.k.push([NOW] * len(offs), offs, [(m & 15) | ((m >> 24) & 15) << 4 for m in offs])

    def close(self):
        self.k.close()

    def close_apart(self):
        """Closes on a thread, counted as stuck."""
        self.k.close_apart(dead=True)
