"""Domino companion: where Domino's piano roll is on the screen and what it shows, read from outside.

Read-only: Spiderweb never writes into Domino. Untested under WINE (system.WINE): an unknown build = no reading. A running Domino is found by its program's path (never by window
title), its program file is checked against BUILDS (an unknown build = no reading, with the reason), then a few
numbers are read out of its memory: how far the piano roll is scrolled, its zoom and row height.

Domino's units (1.43): the horizontal scroll counts 1/24 of a beat (a quarter note); the zoom is pixels per beat;
the vertical scroll counts rows from key 127 down. The note grid sits KEYS_W x RULER_H Domino pixels inside the
grid window (the keyboard on the left, the measure ruler on top). Domino run without "high DPI aware" (Windows'
compatibility setting) is stretched by Windows: its own pixels are then `scale` real pixels.
Windows only: elsewhere every function answers "no Domino".
"""

import ctypes
import struct
import hashlib
import os
import re
import sys
import time
from dataclasses import dataclass

from files import system
from files.system import wintypes as W


@dataclass(frozen=True)
class Build:
    name: str
    p_slot: int  # Domino.exe's fixed address of the piano roll view object P
    p_vtable: int  # check: P's first 4 bytes
    top_row: int  # rows scrolled from the top; key 127 = row 0
    row_px: int  # a row's height (Domino pixels)
    beat_px: int  # zoom: Domino pixels per beat
    h_slot: int  # fixed address of H, the horizontal scroll object
    h_vtable: int
    left: int  # left edge of the grid, in 1/24 beat
    keys_w: int = 101  # keyboard width (Domino pixels)
    ruler_h: int = 17  # ruler height (Domino pixels)
    c_slot: int = 0  # fixed address of C, the song position object; 0 = not known for this build
    c_vtable: int = 0
    cursor: int = 0  # cursor: where it pastes, in ticks
    song: int = 0  # the song object S
    ppq_at: int = 0
    tracks_at: int = 0  # track list: MFC array (+4 = count)
    track_now: int = 0  # current track; 0 = Conductor
    track_ch: int = 0  # channel byte, 0-based
    events_at: int = 0  # events: pointers in tick order; +4 = count
    note_vt: int = 0  # a note event's first 4 bytes (a check)
    undo_at: int = 0  # undo list; +0x10 = step count
    path_at: int = 0  # open song's file path (ANSI text)
    doc_path_at: int = 0  # song's own file path (ANSI); a .mid gives only name.dms
    data_at: int = 0  # global data block the slots sit in (builds found by name)
    data_size: int = 0  # size of that block; slots stay 0 until found
    ptr: int = 4  # pointer size: 4 (32-bit) or 8 (64-bit)
    file_base: int = 0  # load address the vtables and data_at count from; moves each start (64-bit, 1.45 x86)
    # 0 = never moves
    image_size: int = 0  # program's size as loaded
    n_tick: int = 4  # note offsets: tick (u32), selected, key, velocity, gate (u32)
    n_sel: int = 8
    n_key: int = 0xC
    n_vel: int = 0xD
    n_gate: int = 0x10
    undo_n: int = 0x10  # undo list: step count
    path_obj: int = 4  # offset of the path text in that object
    rows_at: int = 0  # rows scrollable; +4 = rows on screen (128 or 256 keys); 0 = 128
    ts_vt: int = 0  # time signature event's vtable; 0 = not known, bars taken as 4/4
    # onion skin object (+ ptr: byte 0 = on, byte 1 = mode; + 3 ptr: picked tracks, u16 each; + 4 ptr: count); 0 = not
    # known
    onion_at: int = 0
    colour_at: int = 0  # onion skin colour: 0-6 Red..Purple, 0xFF Automatic
    custom_q: int = 0  # fixed address of the Custom quantize bytes; 0 = found by its marker


# program sha256 -> Build (checked by hand); other versions are found by name (files/domino_builds.py)
BUILDS = {
    "ba4d007be174626387a59dd0f127d5fd63d0c67cab2219b71aa087ba6725db9d": Build(
        "Domino 1.43 (with dominohook)", p_slot=0x5B49C8, p_vtable=0x55F490, top_row=0xB8, row_px=0x1CC,
        beat_px=0x1D0, h_slot=0x5B4C8C, h_vtable=0x567F4C, left=0x234,
        c_slot=0x5B49F4, c_vtable=0x55D60C, cursor=0x190, song=0x184, ppq_at=0xC,
        tracks_at=0x14, track_now=0x24, track_ch=0x8, events_at=0x18, note_vt=0x55AB28, undo_at=0x188, path_at=0xA8,
        doc_path_at=0x18C, ts_vt=0x55B750, onion_at=0x34, colour_at=0x48, custom_q=0x5B4AB0),
}
KNOWN_VERSIONS = "Domino 1.41b, 1.42, 1.43, 1.44, and the 1.45 test builds, 32-bit and 64-bit (the 256 keys mod too)"
UNITS_PER_BEAT = 24


@dataclass(frozen=True)
class ViewState:
    """What the piano roll shows: beats (quarter notes) and real screen pixels."""
    left_beat: float
    beat_px: float  # real screen pixels per beat
    top_row: int  # rows hidden above the grid; row 0 = key 127
    row_px: float  # real screen pixels
    grid: tuple  # (left, top, right, bottom) on screen
    scale: float = 1.0  # real pixels per Domino pixel
    keys: int = 128  # key rows: 128, or 256 in the 256 keys mod

    def x_of(self, beat):
        return self.grid[0] + (beat - self.left_beat) * self.beat_px

    def beat_of(self, x):
        return self.left_beat + (x - self.grid[0]) / self.beat_px

    def y_of(self, key):
        """Screen y of a key's row top."""
        return self.grid[1] + (self.keys - 1 - key - self.top_row) * self.row_px

    def key_of(self, y):
        """The key at screen y; outside the key range when y is off the grid."""
        return self.keys - 1 - self.top_row - int((y - self.grid[1]) // self.row_px)


def fingerprint(path):
    """sha256 (hex) of a program file; None if unreadable."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


_known = {}  # (path, size, mtime) -> Build or None


def build_of(path):
    """The Build for a Domino.exe, or None when unreadable; slots stay 0 until with_slots."""
    key = _key(path)
    if key is None:
        return None
    if key not in _known:
        b = BUILDS.get(fingerprint(path))
        if b is None:
            from files import domino_builds
            b = domino_builds.from_file(path, Build)
        _known[key] = b
    return _known[key]


def _key(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return os.path.normcase(path), st.st_size, st.st_mtime_ns


_slot_tries = {}  # exe key -> time of the last failed look
SLOT_AGAIN_S = 2.0
# After ODD_AFTER failed looks with the piano roll shown: numbers that don't add up = refused, never a forever "Can't
# read".
# "Try anyway" is the user's choice (2026-11-06), warned in red: the spots found are used without the checks, this run
# only.
ODD_AFTER = 3
_odd = {}  # exe key (+ load address) -> (failed looks, build or None)
_forced = set()  # exe keys the user chose "Try anyway" for, until Spiderweb closes


def with_slots(d):
    """Looks for a found-by-name build's slots in the running Domino (once per load address when it moves); not found
    yet = looked again later."""
    import time
    b = d.build
    if b is None or b.p_slot or not b.data_at:
        return d
    key = _key(d.path)
    ph = d.handle()
    if key is None or not ph:
        return d
    if b.file_base:  # 64-bit, or a moving 32-bit: addresses shift by where Windows loaded it this time
        base = _module_base(ph)
        if not base:  # a 32-bit Python can't read a 64-bit Domino
            from files import domino_builds
            domino_builds.last_found = "where Windows loaded it couldn't be read"
            if sys.maxsize < 2 ** 32 and b.ptr == 8:  # reason shown plainly, not "version not known"
                d.why_unread = "bits"
            _new_run(d, key)
            return _failed(d, key, None) if time.monotonic() - _slot_tries.get(key, -1e9) >= SLOT_AGAIN_S else \
                _mark(d, key)
        key += (base,)
        if key in _known:
            d.build = _known[key]
            return d
        b = moved(b, base - b.file_base)
    _new_run(d, key)
    d.key = key
    got = _odd.get(key, (0, None))[1]
    if key in _forced and got is not None:
        d.build, d.forced = got, True
        return d
    if time.monotonic() - _slot_tries.get(key, -1e9) < SLOT_AGAIN_S:
        return _mark(d, key)
    from files import domino_builds
    read = lambda a, n: _read(ph, a, n)  # noqa: E731
    got = domino_builds.find_slots(b, read, check=False)
    if got is not None and domino_builds.adds_up(got, read):
        _known[key] = d.build = got
        _odd.pop(key, None)
        d.odd = False
        return d
    return _failed(d, key, got)


_odd_pid = {}  # key -> pid whose failed looks are counted


def _new_run(d, key):
    """A restarted Domino starts its failed-look count afresh (Windows often loads it at the same place)."""
    if _odd_pid.get(key) != d.pid:
        _odd_pid[key] = d.pid
        _odd.pop(key, None)
        _slot_tries.pop(key, None)


def _failed(d, key, got):
    """Counts a failed look, only while the piano roll shows."""
    import time
    _slot_tries[key] = time.monotonic()
    d.key = key
    n, old = _odd.get(key, (0, None))
    if system.WINDOWS and grid_window(d.top) is not None:
        _odd[key] = (n + 1, got or old)
        if n + 1 == ODD_AFTER:
            _log_unknown(d, got)
    return _mark(d, key)


def _log_unknown(d, got):
    """Logs a Domino just called unknown (version, sha256, run time, spot search); user 2026-11-20: log enough to find
    why without their Domino."""
    try:
        import time
        from files import domino_builds, errors
        why = domino_builds.why_not if got is not None else "its reading spots weren't found"
        b = d.build
        bits = "" if not b else ", 64-bit" if b.ptr == 8 else ", 32-bit"
        lines = [f"  version: {b.name if b else '?'}",
                 f"  sha256: {fingerprint(d.path) or '?'}",
                 f"  running for: {_run_time(d)}",
                 f"  found: {domino_builds.last_found or '?'}"]
        text = (f"==== {time.strftime('%Y-%m-%d %H:%M:%S')}   Draw on Domino: a Domino was called unknown "
                f"({os.path.basename(d.path)}{bits}): {why}\n" + "\n".join(lines) + "\n\n")
        errors.append(errors.LOG, errors.OLD_LOG, text)
    except Exception:
        pass


def _run_time(d):
    """How long this Domino has run ("4 min 12 s"); "?" when Windows won't say."""
    if not system.WINDOWS:
        return "?"
    try:
        import ctypes
        import time
        from files.system import wintypes
        ph = d.handle()
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        if not ph or not ctypes.windll.kernel32.GetProcessTimes(ph, ctypes.byref(c), ctypes.byref(e),
                                                                  ctypes.byref(k), ctypes.byref(u)):
            return "?"
        start = ((c.dwHighDateTime << 32) | c.dwLowDateTime) / 1e7 - 11644473600  # FILETIME: 100 ns units from 1601
        s = max(0, int(time.time() - start))
        return f"{s // 60} min {s % 60} s"
    except Exception:  # only a log line uses it
        return "?"


def _mark(d, key):
    d.odd = _odd.get(key, (0, None))[0] >= ODD_AFTER
    return d


def can_force(d):
    """Can "Try anyway" read this Domino? (spots found, only the checks failed)"""
    return bool(d.odd and d.key is not None and _odd.get(d.key, (0, None))[1] is not None)


def force(d):
    """Applies "Try anyway": the spots found, read without the checks, this run only."""
    if can_force(d):
        _forced.add(d.key)
        d.build, d.forced, d.odd = _odd[d.key][1], True, False
    return d


def settle(d):
    """At the button: looks again at once, so a bad version is told now; still starting = no answer yet."""
    import time
    for _ in range(ODD_AFTER):
        if d.build is None or d.build.p_slot or d.odd:
            break
        for k in (d.key, _key(d.path)):
            _slot_tries.pop(k, None)
        with_slots(d)
        if not d.odd and not d.build.p_slot:
            time.sleep(0.15)
    return d


def moved(b, delta):
    """The build's addresses moved to where this Domino was loaded."""
    from dataclasses import replace
    return replace(b, p_vtable=b.p_vtable + delta, h_vtable=b.h_vtable + delta, c_vtable=b.c_vtable + delta,
                   note_vt=b.note_vt + delta, data_at=b.data_at + delta, file_base=b.file_base + delta,
                   ts_vt=b.ts_vt + delta if b.ts_vt else 0)


def _module_base(ph):
    """Where Windows loaded a process's program (its first module), or 0."""
    try:
        psapi = ctypes.windll.psapi
        mods = (ctypes.c_void_p * 4)()
        need = W.DWORD()
        psapi.EnumProcessModulesEx.argtypes = [W.HANDLE, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), W.DWORD]
        if psapi.EnumProcessModulesEx(ph, mods, ctypes.sizeof(mods), ctypes.byref(need), 3):  # LIST_MODULES_ALL
            return mods[0] or 0
    except (OSError, AttributeError):
        pass
    return 0


def view_from(numbers, grid_win, scale, keys=128):
    """ViewState from the raw numbers, the grid window's rect (right edge = scroll bar's left) and scale."""
    top_row, row_px, beat_px, left, keys_w, ruler_h = numbers
    x0 = grid_win[0] + keys_w * scale
    y0 = grid_win[1] + ruler_h * scale
    bottom = min(grid_win[3], y0 + (keys - top_row) * row_px * scale)
    return ViewState(left / UNITS_PER_BEAT, beat_px * scale, top_row, row_px * scale,
                     (round(x0), round(y0), grid_win[2], round(bottom)), scale, keys)


ROWS_OFF_MOST = 40  # 40 reads = about 0.6 s
HID_GRACE_S = 0.3  # grid hidden this long = another view (track list); shorter = mid-layout


def rows_fit(nums, grid_h, scale, ruler_h):
    """Do the rows on screen fill the grid (within 2 rows)?"""
    row_px = nums[1]
    return abs(nums[5] - (grid_h / (scale or 1) - ruler_h) / row_px) <= 2


def sane(numbers, keys=128):
    top_row, row_px, beat_px, left = numbers[:4]
    return 0 <= top_row < keys and 1 <= row_px <= 200 and 1 <= beat_px <= 10000 and 0 <= left < 2 ** 31


# --- Windows -------------------------------------------------------------------------------------------------

_PROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM) if system.WINDOWS else None


def _api():
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    if not getattr(_api, "done", False):
        k.OpenProcess.restype = W.HANDLE
        k.ReadProcessMemory.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                        ctypes.POINTER(ctypes.c_size_t)]
        u.GetWindow.restype = W.HWND
        u.GetParent.restype = W.HWND
        u.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
        u.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.MonitorFromWindow.restype = ctypes.c_void_p
        u.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        _api.done = True
    return u, k


def exe_path(pid):
    u, k = _api()
    ph = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not ph:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = W.DWORD(1024)
        return buf.value if k.QueryFullProcessImageNameW(ph, 0, buf, ctypes.byref(n)) else ""
    finally:
        k.CloseHandle(ph)


def _pid(hwnd):
    u, _ = _api()
    pid = W.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _class(hwnd):
    u, _ = _api()
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(hwnd, b, 128)
    return b.value


def _rect(hwnd):
    u, _ = _api()
    r = W.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _children(hwnd):
    u, _ = _api()
    out = []
    c = u.GetWindow(hwnd, 5)  # GW_CHILD
    while c:
        out.append(c)
        c = u.GetWindow(c, 2)  # GW_HWNDNEXT
    return out


@dataclass
class Domino:
    top: int  # main window
    pid: int
    path: str
    build: object
    _handle: int = 0
    grid: object = None  # grid window and its scroll bar, last found
    key: object = None  # exe key (+ load address when 64-bit)
    odd: bool = False  # found by name, numbers don't add up: refused
    forced: bool = False  # read anyway: the user's "Try anyway", no checks
    rows_off: int = 0  # reads in a row where key rows didn't match the grid height
    hid_at: float = 0.0  # when the grid window last stopped showing; 0 = shown
    cq_at: object = None  # None = not looked yet; 0 = not found

    def handle(self):
        if not self._handle:
            _, k = _api()
            self._handle = k.OpenProcess(0x0410, False, self.pid) or 0  # VM_READ | QUERY_INFORMATION
        return self._handle

    def close(self):
        if self._handle:
            _api()[1].CloseHandle(self._handle)
            self._handle = 0


_alive = {}  # pid -> Domino; one process handle per running Domino, closed when it's gone


def is_domino(path, saved=""):
    """Is this a Domino program: a Domino*.exe name, or the one picked in settings; the version check comes later."""
    name = os.path.basename(path).lower()
    if name.startswith("domino") and name.endswith(".exe"):
        return True
    return bool(saved and path) and os.path.normcase(saved) == os.path.normcase(path)


def find_all():
    """Every running Domino with a visible main window, front-most first."""
    if not system.WINDOWS:
        return []
    from files import settings
    saved = settings.get("domino", "exe") or ""
    u, _ = _api()
    tops = []
    u.EnumWindows(_PROC(lambda h, _l: tops.append(h) or True), 0)
    found = []
    for h in tops:
        if not u.IsWindowVisible(h) or u.GetParent(h) or u.GetWindow(h, 4):  # not child or owned windows (GW_OWNER)
            continue
        if u.GetWindowLongW(h, -16) & 0xC00000 != 0xC00000:  # WS_CAPTION: Domino's start-up windows have none
            continue
        pid = _pid(h)
        if any(d.pid == pid for d in found):
            continue
        path = exe_path(pid)
        if not is_domino(path, saved):
            continue
        d = _alive.get(pid)
        if d is None or os.path.normcase(d.path) != os.path.normcase(path):
            if d is not None:
                d.close()
            d = _alive[pid] = Domino(h, pid, path, build_of(path))
        d.top = h
        found.append(with_slots(d))
    for pid in [p for p in _alive if not any(d.pid == p for d in found)]:
        _alive.pop(pid).close()
    return found


_GRID_CLASS = re.compile(r"Afx:[0-9A-Fa-f]+:8:")  # 32-bit: "Afx:400000:8:"; 64-bit: 16-digit address
ZOOM_IDS = (32807, 32808, 32809, 32810)  # zoom buttons: siblings of the grid (the track list has its own)


def _visible(hwnd):
    return bool(_api()[0].IsWindowVisible(hwnd))


def _ctrl_id(hwnd):
    return _api()[0].GetDlgCtrlID(hwnd)


def _parent(hwnd):
    return _api()[0].GetParent(hwnd)


def _in_roll(h):
    """True when h sits in the piano roll's frame: its parent holds the zoom buttons, the track list's own children
    don't (test: domino_grid_views)."""
    p = _parent(h)
    return bool(p) and any(_ctrl_id(c) in ZOOM_IDS and _visible(c) for c in _children(p))


def grid_window(top):
    """The biggest visible note grid window in the piano roll's frame; None when the piano roll isn't shown."""
    best, area = None, 0
    todo = list(_children(top))
    while todo:
        h = todo.pop()
        if not _visible(h):
            continue
        kids = _children(h)
        todo.extend(kids)
        if not _GRID_CLASS.match(_class(h)):
            continue
        r = _rect(h)
        for c in kids:
            cr = _rect(c)
            if _visible(c) and cr[2] >= r[2] - 2 and cr[2] - cr[0] < 60 and cr[3] - cr[1] > (r[3] - r[1]) // 2:
                a = (r[2] - r[0]) * (r[3] - r[1])
                if a > area and _in_roll(h):
                    best, area = (h, c), a
    return best


def scale_of(hwnd):
    """Our pixels per Domino pixel: Windows' stretch of Domino relative to ours; 1.0 if unknown."""
    u, _ = _api()
    try:
        own = u.GetDpiForWindow(hwnd) or 96
        ours = u.GetAwarenessFromDpiAwarenessContext(ctypes.c_void_p(u.GetThreadDpiAwarenessContext()))
        if ours == 0:
            return 96 / own
        if ours == 1:
            return u.GetDpiForSystem() / own
        mon = u.MonitorFromWindow(hwnd, 2)
        x, y = ctypes.c_uint(), ctypes.c_uint()
        if ctypes.windll.shcore.GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(x), ctypes.byref(y)) == 0:
            return x.value / own
    except (OSError, AttributeError):
        pass
    return 1.0


def _i32(ph, addr):
    _, k = _api()
    v = ctypes.c_int32()
    n = ctypes.c_size_t()
    if not k.ReadProcessMemory(ph, ctypes.c_void_p(addr), ctypes.byref(v), 4, ctypes.byref(n)) or n.value != 4:
        return None
    return v.value


def _p(ph, addr, b):
    """Pointer at addr in Domino's memory (build's pointer size), or 0."""
    raw = _read(ph, addr, b.ptr) if addr else b""
    return int.from_bytes(raw, "little") if len(raw) == b.ptr else 0


def _obj(ph, slot, vtable, b):
    """Object in a slot, if its vtable matches, else 0."""
    o = _p(ph, slot, b)
    return o if o and _p(ph, o, b) == vtable else 0


def read_numbers(d):
    """(top row, row px, beat px, left, keys, rows shown) from Domino's memory, or None."""
    b, ph = d.build, d.handle()
    if b is None or not ph:
        return None
    p, h = _obj(ph, b.p_slot, b.p_vtable, b), _obj(ph, b.h_slot, b.h_vtable, b)
    if not p or not h:
        return None
    keys, shown = 128, 0
    if b.rows_at:  # scroll rows + rows shown: 128 or 256, else not this place.
        a, c = _i32(ph, p + b.rows_at), _i32(ph, p + b.rows_at + 4)
        if a is None or c is None or a + c not in (128, 256) or c < 1:
            return None
        keys, shown = a + c, c
    out = (_i32(ph, p + b.top_row), _i32(ph, p + b.row_px), _i32(ph, p + b.beat_px), _i32(ph, h + b.left))
    return out + (keys, shown) if None not in out and sane(out, keys) else None


def song_place(d):
    """(cursor tick, PPQ) where Domino pastes, or None. After a copy: the copied stretch's start."""
    got = _song_obj(d)
    if got is None:
        return None
    ph, c, s = got
    b = d.build
    tick = _i32(ph, c + b.cursor)
    ppq = _i32(ph, s + b.ppq_at)
    if tick is None or ppq is None or not 0 <= tick < 2 ** 31 or not 1 <= ppq <= 65535:
        return None
    return tick, ppq


def _song_obj(d):
    """(process handle, position object, song) or None."""
    b = getattr(d, "build", None)
    if b is None or not b.c_slot:
        return None
    ph = d.handle()
    if not ph:
        return None
    c = _obj(ph, b.c_slot, b.c_vtable, b)
    s = _p(ph, c + b.song, b) if c else 0
    return (ph, c, s) if s else None


def undo_depth(d):
    """Steps in Domino's undo list (changes on edit, undo, redo), or None."""
    got = _song_obj(d)
    if got is None or not d.build.undo_at:
        return None
    ph, c, _ = got
    u = _p(ph, c + d.build.undo_at, d.build)
    return _i32(ph, u + d.build.undo_n) if u else None


def song_mark(d):
    """Changes when any event object or the undo list changes, or None. A paste makes new event objects even for the
    same notes. undo_depth alone stalls once the undo list is full. A few ms at a million notes."""
    import zlib
    b = getattr(d, "build", None)
    got = _track_list(d) if b is not None and b.events_at else None
    if got is None:
        return None
    ph, tracks = got
    out = [undo_depth(d)]
    for t in tracks:
        if not t:
            out.append(None)
            continue
        ev, m = _p(ph, t + b.events_at, b), _i32(ph, t + b.events_at + b.ptr)
        if m is None or not 0 <= m <= 50_000_000:
            return None
        raw = _read(ph, ev, b.ptr * m) if m else b""
        if len(raw) != b.ptr * m:
            return None
        out.append((m, zlib.crc32(raw)))
    return tuple(out)


def track_mark(d, track):
    """Changes when one track's events change (its pointer list only), or None. A selection change doesn't move it."""
    import zlib
    b = getattr(d, "build", None)
    got = _track_list(d) if b is not None and b.events_at else None
    if got is None or not 0 <= track < len(got[1]) or not got[1][track]:
        return None
    ph, tracks = got
    t = tracks[track]
    ev, m = _p(ph, t + b.events_at, b), _i32(ph, t + b.events_at + b.ptr)
    if m is None or not 0 <= m <= 50_000_000:
        return None
    raw = _read(ph, ev, b.ptr * m) if m else b""
    return (t, m, zlib.crc32(raw)) if len(raw) == b.ptr * m else None


def _track_list(d):
    """(process handle, [each track's object]) in track-list order, or None."""
    got = _song_obj(d)
    b = d.build
    if got is None or not b.tracks_at:
        return None
    ph, _, s = got
    arr, n = _p(ph, s + b.tracks_at, b), _i32(ph, s + b.tracks_at + b.ptr)
    if not arr or n is None or not 1 <= n <= 65535:
        return None
    raw = _read(ph, arr, b.ptr * n)
    if len(raw) != b.ptr * n:
        return None
    return ph, list(struct.unpack(f"<{n}{'Q' if b.ptr == 8 else 'I'}", raw))


def track_ids(d):
    """Each track's object in track-list order; stays the same while the track exists in the same Domino run, or
    None."""
    got = _track_list(d)
    return got[1] if got else None


def song_path(d):
    """Full path of the open file, "" if never saved, or None (unknown / unreadable)."""
    got = _song_obj(d)
    b = d.build if got else None
    if got is None or not (b.path_at or b.doc_path_at):
        return None
    ph, c, s = got
    if b.doc_path_at:  # A .dms song's path is only here; a .mid's holds just the name.
        own = _text_at(ph, _p(ph, c + b.doc_path_at, b))
        if own:
            return own
    if not b.path_at:
        return ""
    q = _p(ph, s + b.path_at, b)
    p = _p(ph, q + b.path_obj, b) if q else 0
    if not p:
        return ""
    return _text_at(ph, p) if _read(ph, p, 1)[:1] not in (b"", b"\0") else ""


def _text_at(ph, p):
    """Full file path (ANSI text) at p, or "" if none."""
    if not p:
        return ""
    raw = _read(ph, p, 1040).split(b"\0", 1)[0]
    try:
        text = raw.decode("mbcs")
    except (UnicodeDecodeError, LookupError):
        return ""
    return text if len(text) > 3 and (text[1:3] == ":\\" or text.startswith("\\\\")) else ""


def _read(ph, addr, size):
    _, k = _api()
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t()
    if not k.ReadProcessMemory(ph, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)):
        return b""
    return buf.raw[:got.value]


def track_notes(d, track):
    """Track's notes as an int64 array (tick, gate, key, velocity, selected), read-only, in Domino's order (by tick), or
    None. 100,000 notes take ~0.04 s; only the memory pages the notes sit on are read."""
    out = _track_events(d, track)
    return None if out is None else out[out[:, 0] == d.build.note_vt, 1:]


def track_others(d, track):
    """The ticks of the track's non-note events, or None."""
    out = _track_events(d, track)
    return None if out is None else out[out[:, 0] != d.build.note_vt, 1]


def _track_events(d, track):
    """Every event of a track: (vtable, tick, gate, key, velocity, selected) rows, or None. Only notes' last four mean
    anything."""
    import numpy as np
    b = d.build
    got = _track_list(d) if b is not None and b.events_at else None
    if got is None or not 0 <= track < len(got[1]):
        return None
    ph, tracks = got
    t = tracks[track]
    if not t:
        return None
    ev, m = _p(ph, t + b.events_at, b), _i32(ph, t + b.events_at + b.ptr)
    if m is None or not 0 <= m <= 50_000_000:
        return None
    if m == 0:
        return np.zeros((0, 6), np.int64)
    raw = _read(ph, ev, b.ptr * m)
    if len(raw) != b.ptr * m:
        return None
    ptrs = np.frombuffer(raw, np.uint64 if b.ptr == 8 else np.uint32).astype(np.int64)
    span = max(b.n_gate, b.n_tick) + 4  # bytes a note's fields cover
    pages = np.unique(np.concatenate([ptrs >> 12, (ptrs + span - 1) >> 12]))
    blobs = []
    for run in np.split(pages, np.flatnonzero(np.diff(pages) > 1) + 1):
        lo, size = int(run[0]) << 12, len(run) << 12
        data = _read(ph, lo, size)
        if len(data) == size:
            blobs.append((lo, np.frombuffer(data, np.uint8)))
        else:  # A page that can't be read is read page by page; unreadable ones count as zeros (not notes).
            for pg in run:
                blobs.append((int(pg) << 12, np.frombuffer(_read(ph, int(pg) << 12, 4096).ljust(4096, b"\0"), np.uint8)))
    los = np.array([lo for lo, _ in blobs], np.int64)
    which = np.searchsorted(los, ptrs, side="right") - 1
    out = np.zeros((m, 6), np.int64)
    for j, (lo, data) in enumerate(blobs):
        sel = np.flatnonzero(which == j)
        off = ptrs[sel] - lo
        off = off[off + span <= len(data)]
        sel = sel[:len(off)]
        word = lambda o: data[(off + o)[:, None] + np.arange(4)].copy().view(np.uint32).ravel()  # noqa: E731
        if b.ptr == 8:
            out[sel, 0] = data[off[:, None] + np.arange(8)].copy().view(np.uint64).ravel().astype(np.int64)
        else:
            out[sel, 0] = word(0)
        out[sel, 1] = word(b.n_tick).view(np.int32)
        out[sel, 2] = word(b.n_gate).view(np.int32)
        out[sel, 3] = data[off + b.n_key]
        out[sel, 4] = data[off + b.n_vel]
        out[sel, 5] = data[off + b.n_sel] != 0
    return out


def track_selected(d, track):
    """(selected notes, other selected events) or None. Selection may sit on another track."""
    out = _track_events(d, track)
    if out is None:
        return None
    on = out[:, 5] != 0
    notes = out[:, 0] == d.build.note_vt
    return int((on & notes).sum()), int((on & ~notes).sum())


def song_sigs(d):
    """[(tick, top, bottom)] from the Conductor track (bottom 4 = quarters), or None. The numbers sit in the key and
    velocity fields. None on builds without the class (bars read 4/4)."""
    b = getattr(d, "build", None)
    if b is None or not b.ts_vt:
        return None
    out = _track_events(d, 0)
    if out is None:
        return None
    ts = out[out[:, 0] == b.ts_vt]
    return [(int(r[1]), int(r[3]), int(r[4])) for r in ts if r[3] > 0 and r[4] > 0]


ONION_PREVIOUS, ONION_NEXT, ONION_PICKED, ONION_COLOUR = 0, 1, 2, 3  # Onion skin modes (View > Onion Skin).
AUTOMATIC = 0xFF  # Colour byte meaning Automatic (no colour).


def onion_setting(d):
    """(on, mode, picked track numbers, each track's colour byte) or None. Each track has its own copy; 1.45 dev002
    updates only the current track's, so that one is read."""
    b = getattr(d, "build", None)
    if b is None or not b.onion_at or not b.colour_at:
        return None
    got = song_tracks(d)
    tl = _track_list(d) if got else None
    if tl is None:
        return None
    ph, tracks = tl
    now = got[0]
    o = _p(ph, tracks[now] + b.onion_at, b) if tracks[now] else 0
    flags = _i32(ph, o + b.ptr) if o else None
    if flags is None:
        return None
    on, mode = flags & 0xFF, flags >> 8 & 0xFF
    picked = []
    if mode == ONION_PICKED:
        arr, n = _p(ph, o + 3 * b.ptr, b), _i32(ph, o + 4 * b.ptr)
        if n is None or not 0 <= n <= 65535:
            return None
        raw = _read(ph, arr, 2 * n) if n else b""
        if len(raw) != 2 * n:
            return None
        picked = list(struct.unpack(f"<{n}H", raw))
    colours = []
    for t in tracks:
        one = _read(ph, t + b.colour_at, 1) if t else b""
        if not one:
            return None
        colours.append(one[0])
    if on > 1 or mode > ONION_COLOUR:
        return None  # Unknown values give None, never a guess.
    return bool(on), mode, picked, colours


def onion_tracks(d):
    """Track numbers onion skin shows behind the current track ([] when off), or None. Automatic tracks match none."""
    got = onion_setting(d)
    now = (song_tracks(d) or (None,))[0]
    if got is None or now is None:
        return None
    on, mode, picked, colours = got
    return shown_behind(now, on, mode, picked, colours)


def shown_behind(now, on, mode, picked, colours):
    """onion_tracks' rule on numbers already read."""
    n = len(colours)
    if not on:
        return []
    if mode == ONION_PREVIOUS:
        want = [now - 1]
    elif mode == ONION_NEXT:
        want = [now + 1]
    elif mode == ONION_PICKED:
        want = sorted(set(picked))
    else:
        c = colours[now]
        want = [] if c == AUTOMATIC else [i for i in range(n) if colours[i] == c]
    return [i for i in want if 1 <= i < n and i != now]


QUANTIZE_BOX = 1004  # Toolbar quantize box; its item indexes files/domino_boxes.UNITS.
SELECT_TOOL = 32851  # Select tool's toolbar command.


def _send(h, msg, wp=0, lp=0):
    """SendMessage with a 100 ms limit: the answer, or None if Domino doesn't answer."""
    u, _ = _api()
    out = ctypes.c_size_t()
    u.SendMessageTimeoutW.argtypes = [W.HWND, ctypes.c_uint, W.WPARAM, W.LPARAM, ctypes.c_uint, ctypes.c_uint,
                                      ctypes.POINTER(ctypes.c_size_t)]
    if not u.SendMessageTimeoutW(h, msg, wp, lp, 0x2, 100, ctypes.byref(out)):  # Give up on a hung window.
        return None
    return ctypes.c_ssize_t(out.value).value


def _all_children(top):
    found = []
    u, _ = _api()
    u.EnumChildWindows(top, _PROC(lambda h, _l: found.append(h) or True), 0)
    return found


def quantize_item(d):
    """The quantize box's picked item (domino_boxes.UNITS index), or None."""
    if not system.WINDOWS:
        return None
    u, _ = _api()
    h = getattr(d, "_quantize", None)
    if not h or not u.IsWindow(h):
        h = next((c for c in _all_children(d.top) if _ctrl_id(c) == QUANTIZE_BOX and _class(c) == "ComboBox"), None)
        d._quantize = h
    got = _send(h, 0x147) if h else None  # Combo box message: current selection.
    return got if got is not None and got >= 0 else None


# Custom quantize: kind (0 one, 1 count, 2 dotted, 3 dbl dotted), count, note, divided by. 1.43 32-bit: no marker,
# Build.custom_q.
CUSTOM_MARK = struct.pack("<3I", 1005, 1006, 1007)


def custom_place(d):
    """Address of the Custom quantize bytes in Domino, or 0. Looked up once per Domino."""
    if d.cq_at is None:
        d.cq_at = 0
        b, ph = d.build, d.handle()
        if b is not None and b.custom_q:
            d.cq_at = b.custom_q
        elif ph and system.WINDOWS:
            base = _module_base(ph)
            head = _read(ph, base, 0x400) if base else b""
            pe = struct.unpack_from("<I", head, 0x3C)[0] if len(head) >= 0x40 else 0
            size = struct.unpack_from("<I", head, pe + 0x50)[0] if pe and len(head) >= pe + 0x54 else 0
            raw = b"".join(_read(ph, base + o, min(0x10000, size - o)) or bytes(min(0x10000, size - o))
                           for o in range(0, min(size, 64 << 20), 0x10000))  # unreadable pages count as zeros
            at = raw.find(CUSTOM_MARK)
            if at >= 0 and raw.find(CUSTOM_MARK, at + 1) < 0:  # one match only; several = unknown
                d.cq_at = base + at + len(CUSTOM_MARK)
    return d.cq_at


def custom_quantize(d):
    """Custom quantize step in beats (quarter notes), or None."""
    at = custom_place(d)
    got = _read(d.handle(), at, 4) if at else b""
    if len(got) < 4:
        return None
    kind, count, note, div = got
    many = {0: 1, 1: count, 2: 1.5, 3: 1.75}.get(kind)
    if not many or not note or not div:
        return None
    return 4 * many / note / div


def quantize_unit(d):
    """Quantize step in beats (quarter notes), "bar", or None if unknown."""
    from files.domino_boxes import UNITS
    i = quantize_item(d) if d is not None else None
    if i == len(UNITS) - 1:  # Last item is Custom...
        return custom_quantize(d)
    return UNITS[i] if i is not None and i < len(UNITS) else None


def select_tool(d):
    """Is the Select tool's toolbar button pressed? None if no toolbar shows it."""
    if not system.WINDOWS:
        return None
    u, _ = _api()
    bars = [h for h in getattr(d, "_toolbars", ()) if u.IsWindow(h)]
    if not bars:
        bars = d._toolbars = [c for c in _all_children(d.top) if _class(c) == "ToolbarWindow32"]
    seen = None
    for h in bars:
        st = _send(h, 0x412, SELECT_TOOL)  # -1 = no such button on this toolbar.
        if st is not None and st != -1:
            if st & 1:
                return True
            seen = False
    return seen


def song_tracks(d):
    """(current track, [each track's channel, 0-based]) or None. Track 0 = Conductor."""
    b = getattr(d, "build", None)
    got = _song_obj(d) if b is not None and b.tracks_at else None
    tl = _track_list(d) if got else None
    if tl is None:
        return None
    ph, _, s = got
    now = _i32(ph, s + b.track_now)
    ptrs = tl[1]
    if now is None or not 0 <= now < len(ptrs):
        return None
    chans = []
    for p in ptrs:
        one = _read(ph, p + b.track_ch, 1) if p else b""
        if not one:
            return None
        chans.append(one[0] & 15)
    return now, chans


def view(d, tries=4):
    """(ViewState, None) or (None, reason): unknown build, not readable, closed, hidden (minimised), busy, no roll
    (another view shown)."""
    if not system.WINDOWS:
        return None, "not windows"
    if d.build is None:
        return None, "unknown build"
    u, _ = _api()
    last = None
    for _ in range(tries):  # Domino may be mid-update: read until two reads agree.
        if not u.IsWindow(d.top):
            return None, "closed"
        if u.IsIconic(d.top):
            return None, "hidden"
        g = d.grid
        if g and all(u.IsChild(d.top, h) for h in g) and not all(u.IsWindowVisible(h) for h in g):
            # Domino hides its windows for a moment while it lays out: a short gap = busy (keep the picture), a longer
            # one = gone.
            now_s = time.monotonic()
            if not d.hid_at:
                d.hid_at = now_s
            if now_s - d.hid_at < HID_GRACE_S:
                return None, "busy"
        else:
            d.hid_at = 0.0
        if not g or not all(u.IsChild(d.top, h) and u.IsWindowVisible(h) for h in g):
            g = d.grid = grid_window(d.top)  # Looked up again only when the old one is gone or hidden.
        if g is None:  # another view shown (e.g. the track list after Tab)
            return None, "no roll"
        nums = read_numbers(d)
        if nums is None:
            return None, "not readable"
        win, bar = _rect(g[0]), _rect(g[1])
        now = (nums, (win[0], win[1], bar[0], win[3]), scale_of(d.top))
        if nums[5] and not rows_fit(nums, win[3] - win[1], now[2], d.build.ruler_h):
            # Rows on screen check the key count; a half-done resize may be wrong for a while, so misses count up to
            # ROWS_OFF_MOST.
            d.rows_off += 1
            if d.rows_off > ROWS_OFF_MOST:
                return None, "not readable"
            last = None
            continue
        d.rows_off = 0
        if now == last:
            n, rect, scale = now
            return view_from(n[:4] + (d.build.keys_w, d.build.ruler_h), rect, scale, n[4]), None
        last = now
    return None, "busy"
