"""Smooth window resizing (user 2026-12-19). Tk on Windows paints every control on screen again at each size step
of its window (~0.6 ms each, moved or not: measured, any theme), so dragging the main window's edge felt stuck.
While the edge is dragged (a mouse button held + the window's size changing), each part made of many controls
(Sizing's parts, each PACKED in its parent) gives its place to ONE picture of itself, taken once the first step is
on screen; the parts come back when the button is let go. WHEN THE MOUSE RESTS (REST_MS, button still held) the real
parts show for a moment and new pictures are taken: what shows at a rest is what a let go there gives (user: the
frozen pictures weren't). Canvases (piano roll, panes, track list) stay real and are drawn at each step while that
is quick (LIVE_S); a slow one is drawn at the rest instead (live(); the piano roll keeps its notes' picture and
draws the rest, pianoroll.resized_held; its whole area as a frozen picture = dropped, user: it "detached" and the
scrollbars stopped following). Windows only (the held check + the picture are Windows calls): elsewhere, or when a
picture can't be taken, nothing changes. Off under WINE too (system.REAL_WINDOWS): there the drawing goes through
the other system, where a size step measured ~10x quicker (Linux, same window), and the calls here are untried."""
import ctypes
import time
import tkinter as tk
from tkinter import ttk

from files import system

LIVE_S = 0.02  # a canvas redraw slower than this stops following the drag: drawn when the mouse rests
REST_MS = 150  # the mouse still for this long in a drag = a rest
SHOW_MS = 60  # the real parts are given this long to be painted before their pictures are taken
SHOW_TRIES = 8  # ...and asked again this many times at most while paints were still waiting
POLL_MS = 40  # how often the let go is looked for
_LIBS = None


class _Head(ctypes.Structure):  # (BITMAPINFOHEADER)
    _fields_ = [("size", ctypes.c_uint32), ("width", ctypes.c_int32), ("height", ctypes.c_int32),
                ("planes", ctypes.c_uint16), ("bits", ctypes.c_uint16), ("compression", ctypes.c_uint32),
                ("image", ctypes.c_uint32), ("xppm", ctypes.c_int32), ("yppm", ctypes.c_int32),
                ("used", ctypes.c_uint32), ("important", ctypes.c_uint32)]


# (EnumChildWindows' callback; WINFUNCTYPE is only there on Windows)
_EACH = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def _libs():
    """user32 + gdi32 of our own (their handle types set here don't touch anyone else's calls)."""
    global _LIBS
    if _LIBS is None:
        u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        P, I, U = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32
        for fn, res, args in ((u.GetDC, P, (P,)), (u.ReleaseDC, I, (P, P)), (u.GetAsyncKeyState, ctypes.c_short, (I,)),
                              (g.CreateCompatibleDC, P, (P,)), (g.CreateCompatibleBitmap, P, (P, I, I)),
                              (g.SelectObject, P, (P, P)), (g.BitBlt, I, (P, I, I, I, I, P, I, I, U)),
                              (g.GetDIBits, I, (P, P, U, U, P, P, U)), (g.DeleteObject, I, (P,)),
                              (g.DeleteDC, I, (P,)), (u.GetUpdateRect, I, (P, P, I)),
                              (u.RedrawWindow, I, (P, P, P, U)), (u.EnumChildWindows, I, (P, _EACH, P))):
            fn.restype, fn.argtypes = res, args
        _LIBS = u, g
    return _LIBS


def held():
    """A mouse button is down right now (anywhere). False when we can't tell (not Windows)."""
    if not system.REAL_WINDOWS:
        return False
    try:
        u = _libs()[0]
        return any(u.GetAsyncKeyState(b) & 0x8000 for b in (0x01, 0x02))
    except (AttributeError, OSError):
        return False


def unpainted(win):
    """Windows still held paints for the window or something in it: handed out now (Tk draws them once idle).
    False = all was painted, or we can't tell."""
    if not system.REAL_WINDOWS:
        return False
    try:
        u = _libs()[0]
        frame = int(win.wm_frame(), 16)
        late = []

        @_EACH
        def each(hwnd, _):
            if u.GetUpdateRect(hwnd, None, 0):
                late.append(hwnd)
            return not late

        u.EnumChildWindows(frame, each, 0)
        if late or u.GetUpdateRect(frame, None, 0):
            u.RedrawWindow(frame, None, None, 0x180)  # RDW_UPDATENOW | RDW_ALLCHILDREN
            return True
    except (AttributeError, OSError, ValueError, tk.TclError):
        pass
    return False


def grab(widget):
    """A picture (tk.PhotoImage) of the widget as it is on screen now; None when it can't be taken."""
    if not system.REAL_WINDOWS:
        return None
    try:
        import numpy as np
        u, g = _libs()
        w, h = widget.winfo_width(), widget.winfo_height()
        if w < 2 or h < 2:
            return None
        hwnd = widget.winfo_id()
        dc = u.GetDC(hwnd)
        mem = g.CreateCompatibleDC(dc)
        bmp = g.CreateCompatibleBitmap(dc, w, h)
        old = g.SelectObject(mem, bmp)
        ok = g.BitBlt(mem, 0, 0, w, h, dc, 0, 0, 0x00CC0020)  # SRCCOPY
        g.SelectObject(mem, old)
        buf = ctypes.create_string_buffer(w * h * 4)
        head = _Head(ctypes.sizeof(_Head), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # (-h: rows from the top)
        got = g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(head), 0)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(hwnd, dc)
        if not ok or got != h:
            return None
        rgb = np.frombuffer(buf, np.uint8).reshape(h, w, 4)[:, :, 2::-1]  # (BGRA -> RGB)
        photo = tk.PhotoImage(master=widget, width=w, height=h)
        photo.tk.call(photo.name, "put", b"P6 %d %d 255\n" % (w, h) + rgb.tobytes(), "-format", "ppm")
        return photo
    except (AttributeError, OSError, ValueError, MemoryError, tk.TclError):
        return None


def live(app, fn, cheap=None):
    """For a canvas's <Configure>: True = a window drag is on and fn (its redraw at the new size) was run now or
    is owed at the mouse's rest (cheap, if given, run in its place); False = no drag, the caller redraws as usual."""
    s = getattr(app, "sizing", None)
    return s is not None and s.live(fn, cheap)


class Sizing:
    """win's edge drags (see the top). parts() = the frames shown as pictures while the mouse moves (unshown ones
    are skipped)."""

    def __init__(self, win, parts):
        self.win, self.parts = win, parts
        self.active = self._starting = False
        self._size = self._rest = self._poll = None
        self.covers = []
        self.slow = set()  # (the redraws too slow to follow this drag)
        self.owed = {}  # (redraws left for the mouse's rest, in the order asked)
        win.bind("<Configure>", self.sized, add="+")

    def sized(self, e):
        if e.widget is not self.win:
            return
        was, self._size = self._size, (e.width, e.height)
        if was is None or was == self._size or self._starting:
            return
        if self.active:  # (still moving: the rest counted from this step)
            if self._rest:
                self.win.after_cancel(self._rest)
            self._rest = self.win.after(REST_MS, self.rested)
        elif held():
            self.start_soon()

    def start_soon(self):
        """The covers go on once the window as it is now (this step, or the real parts just put back) has been laid
        out and painted: a timer (Windows hands out paints before timers), not update(), which would read the
        mouse inside Windows' size drag (see rested)."""
        self._starting = True
        self.win.after(SHOW_MS, self.start)

    def start(self, tries=0):
        """The pictures taken ONLY OF A WINDOW PAINTED TO THE END (user 2026-12-19: caught mid-redraw, half-drawn
        parts stayed on screen until the next rest). Windows is told to hand out the paints it still holds; Tk
        only notes those and draws once idle, so while there were any we come back when Tk is idle (an idle
        call runs after every waiting event) and look again."""
        done = False
        try:
            if not self.win.winfo_exists() or not held():
                done = True
                return
            late = unpainted(self.win)
            self.win.update_idletasks()  # (what's still to be laid out / drawn, without reading the mouse)
            if late and tries < SHOW_TRIES:
                self.win.after_idle(self.start, tries + 1)
                return
            done = True
            if not self.cover(self.parts()):  # (no picture: the drag goes on as it always did)
                return
            self.active = True
            self._poll = self.win.after(POLL_MS, self.poll)
        finally:
            if done:
                self._starting = False
                if not self.active:
                    self.slow.clear()

    def rested(self):
        """The mouse rested with the button still held: everything real for a moment (what shows is what a let go
        here gives), the slow redraws made, then new pictures for the rest of the drag.
        ONLY WITH THE CURSOR OFF THE WINDOW'S INSIDE (user 2026-12-19: the window jumped back to the drag's first
        size and the drag ended; found with a real drag, dev/scratch/real_drag.py): parts put back under the
        cursor give Tk an <Enter> + <ButtonPress> (a held button it never saw pressed), Tk takes the mouse and
        Windows calls its size drag off. A real rest has the cursor on the edge; it is inside when the window is
        at its least size or the edge lags behind. Then only the slow redraws are made (the covers going ON under
        the cursor is fine: tried)."""
        self._rest = None
        if not (self.active and held()):
            return
        try:
            inside = self.win.winfo_containing(*self.win.winfo_pointerxy()) is not None
        except (KeyError, tk.TclError):  # (over something tkinter doesn't know: a menu)
            inside = True
        if inside:
            owed, self.owed = self.owed, {}
            for fn in owed:
                fn()
        else:
            self.finish()
            self.win.update_idletasks()  # (put back now, while the cursor is known to be off them)
            self.start_soon()

    def cover(self, parts):
        """Each of these parts shown now gives its place in the window to a picture of itself (a part only covered
        was still painted at every step, measured: it must be off screen). False = a picture couldn't be taken,
        nothing done."""
        pics = []
        for part in parts:
            if part.winfo_viewable() and part.winfo_manager() == "pack":
                pic = grab(part)
                if pic is None:
                    return False
                pics.append((part, pic))
        bg = ttk.Style(self.win).lookup("TFrame", "background") or "SystemButtonFace"
        for part, pic in pics:
            cover = tk.Label(part.master, image=pic, anchor="nw", bd=0, padx=0, pady=0, highlightthickness=0, bg=bg)
            cover.image = pic
            info = part.pack_info()
            info.pop("in", None)  # (same parent; given after "before", Tk would move it to the parent's end)
            cover.pack(before=part, **info)
            part.pack_forget()
            self.covers.append((cover, part, info))
        return True

    def poll(self):
        self._poll = None
        if not self.win.winfo_exists():
            return
        if held():
            self._poll = self.win.after(POLL_MS, self.poll)
        else:
            self.finish()
            self.slow.clear()

    def finish(self):
        for timer in (self._rest, self._poll):
            if timer:
                self.win.after_cancel(timer)
        self._rest = self._poll = None
        # (user 2026-12-19, a flash at every rest; filmed, dev/scratch/real_drag.py: a part put back showed ~50 ms
        # as an empty frame, its controls not yet on screen. So its old picture stays ON TOP of it until its
        # controls are laid out and shown under it; they then paint over the picture one by one)
        for cover, part, info in self.covers:
            if part.winfo_exists():
                part.pack(before=cover, **info)
                cover.pack_forget()
                cover.place(in_=part, x=0, y=0, relwidth=1, relheight=1)
                cover.lift()
        self.win.update_idletasks()
        for cover, part, info in self.covers:
            cover.destroy()
        owed, self.owed, self.covers = self.owed, {}, []
        self.active = False
        for fn in owed:  # (once the parts put back have their sizes)
            self.win.after_idle(fn)

    def live(self, fn, cheap=None):
        if not self.active:
            return False
        if fn in self.slow:
            self.owed[fn] = True
            if cheap:
                cheap()
        else:
            t = time.perf_counter()
            fn()
            if time.perf_counter() - t > LIVE_S:  # (too slow to follow: made at the mouse's rest from here on)
                self.slow.add(fn)
        return True
