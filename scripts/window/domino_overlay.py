"""Domino companion: a see-through window lying exactly over Domino's note grid (Windows only).

It follows Domino: window moves and sizes, scrolling, both zooms; hides when Domino is minimised, closed or its
piano roll isn't shown, and sits right above Domino in the window stack (so Domino's own dialogs and any window
in front of Domino stay in front of it). Clicks go through to Domino unless drawing is on (set_drawing).
Whatever draws on it gets on_view(view) with files.domino_view.ViewState each time the view changes; .canvas
covers the grid only, so (0, 0) = the grid's top-left corner (to_canvas / from the view's numbers). The mouse
while drawing arrives on .mouse (same size and place; see set_drawing).
"""

import os
import subprocess
import tkinter as tk

from files import domino_view as dv
from files import system

SEE_THROUGH = "#ff00fe"  # colour Windows makes see-through; never drawn with
TICK_MS = 16
SHOW_AFTER_MS = 40  # wait before a shown window is made visible (painted by then)
FIND_MS = 500


def available():
    return system.REAL_WINDOWS  # not under Wine either (user 2026-11-12)


def start_domino(path, *files):
    """Starts the Domino.exe the user chose at path with files; returns the process or None."""
    if not available() or not os.path.isfile(path):
        return None
    try:
        return subprocess.Popen([path, *files], cwd=os.path.dirname(path))
    except OSError:
        return None


def front_domino(pid=None):
    """Front-most Domino we can read (or the one with that pid): (domino, None) or (None, reason)."""
    ds = dv.find_all()
    if pid is not None:
        ds = [d for d in ds if d.pid == pid]
    if not ds:
        return None, "not running"
    known = [d for d in ds if d.build is not None and not d.odd]  # odd = its numbers didn't add up
    if not known:
        return None, "unknown build"
    return known[0], None


def double_click():
    """Double-click time (ms) and max move (x, y px), from Windows."""
    if not system.WINDOWS:
        return 500, (4, 4)
    import ctypes
    u = ctypes.windll.user32
    return u.GetDoubleClickTime(), (max(1, u.GetSystemMetrics(36) // 2), max(1, u.GetSystemMetrics(37) // 2))


def no_keyboard(win):
    """win never takes the keyboard on click (the floating bar; user 2026-11-06); its buttons still work."""
    if not system.WINDOWS:
        return
    import ctypes
    try:
        win.update_idletasks()
        hwnd = DominoOverlay._own_hwnd(win)
    except tk.TclError:
        return
    u = ctypes.windll.user32
    u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x80 | 0x8000000)  # tool window, never activated


class DominoOverlay:
    """DominoOverlay(root, on_view, on_state, ...): follows Domino over its grid; stop() ends it."""

    def __init__(self, root, on_view=None, on_state=None, pid=None, make_canvas=None, on_tick=None):
        self.root = root
        self.on_view = on_view  # ViewState when what Domino shows changes
        self.on_state = on_state  # reason, or None when following starts or stops
        self.on_tick = on_tick  # called each tick while following, after the windows are placed
        self.pid = pid  # None = the front-most Domino
        self.may_switch = None  # (old, new) -> False keeps following old for now (what was drawn on old goes in first)
        self.after_middle = None  # called when a middle drag handed to Domino ends while drawing
        self.above = []  # our windows kept above Domino, top-most first (the floating bar)
        self.domino = None
        self.view = None
        self.state = "starting"
        self.drawing = False
        self.keys_px = 0  # pixels both windows reach over Domino's keyboard (set_keys)
        self._last = None
        self._job = None
        self._found_at = -FIND_MS
        self._clock = 0
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=SEE_THROUGH)
        self.win.attributes("-transparentcolor", SEE_THROUGH)
        # make_canvas(parent): what draws, e.g. roll.overlay_roll; else a plain canvas
        self.canvas = (make_canvas(self.win) if make_canvas else
                       tk.Canvas(self.win, bg=SEE_THROUGH, highlightthickness=0, bd=0))
        self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self._host = None  # the monitor Domino is on
        # see-through pixels pass clicks, so while drawing a nearly invisible catcher (alpha 1/255) takes the mouse
        self.catch = tk.Toplevel(root)
        self.catch.withdraw()
        self.catch.overrideredirect(True)
        self.catch.attributes("-alpha", 1 / 255)
        self.mouse = tk.Canvas(self.catch, bg="#000000", highlightthickness=0, bd=0, cursor="crosshair")
        self.mouse.pack(fill="both", expand=True)
        # shade over the held piano key's row while picking Glissando keys
        # faint window under the overlay, our notes on top (user 2026-11-21)
        from window import look
        self.shade = tk.Toplevel(root)
        self.shade.withdraw()
        self.shade.overrideredirect(True)
        self.shade.configure(bg=look.ROW_HELD_TINT)
        self.shade.attributes("-alpha", look.ROW_HELD_DOMINO)
        self.shade_span = None  # (top, bottom) canvas pixels, or None
        self._shade_at = None  # geometry string last put
        self.win.update_idletasks()
        self.catch.update_idletasks()
        self.shade.update_idletasks()
        self.hwnd = self._own_hwnd(self.win)
        self.catch_hwnd = self._own_hwnd(self.catch)
        self.shade_hwnd = self._own_hwnd(self.shade)
        self._style(self.hwnd, click_through=True)
        self._style(self.catch_hwnd, click_through=False)
        self._style(self.shade_hwnd, click_through=True)
        self.forwarded = None
        self._middle = False  # a middle press handed to Domino: the catcher is click-through until it's up
        self._job = root.after(1, self._tick)  # later, so the caller gets the overlay first

    # --- the mouse while drawing: from the catcher to what draws ---
    FORWARD = ("ButtonPress-1", "ButtonPress-2", "ButtonPress-3", "ButtonRelease-1", "ButtonRelease-2",
               "ButtonRelease-3", "Motion")

    def forward_to(self, widget, wheel=None, pressed=None):
        """Sends the catcher's mouse to widget as if it happened there; wheel(e): the wheel, pressed(): before each
        press. Double clicks are made here, as Tk never sees them (user 2026-11-06)."""
        self.forwarded = widget
        self._click = None
        m = self.mouse

        def copy_cursor():
            cur = widget.cget("cursor")
            if m.cget("cursor") != (cur or "crosshair"):
                m.configure(cursor=cur or "crosshair")

        # the pointer copies widget's at once (else the catcher's shows after a let go); widget's set_cursor calls
        # cursor_out
        widget.cursor_out = copy_cursor

        def send(e, seq):
            if seq == "ButtonPress-2" and system.WINDOWS:  # Domino's middle button: its pan (user 2026-11-18)
                if not self._middle:
                    self.pass_middle()
                return "break"
            if seq == "ButtonRelease-2" and self._middle:
                if self._middle == "letting go":  # our own release: Tk let go, so the press now goes to Domino
                    self._middle = True
                    self._press_middle(True)
                elif self._middle == "tap":  # quick tap's release: Domino gets the whole click
                    self._middle = True
                    self._press_middle(True)
                    self._press_middle(False)
                return "break"
            if pressed and seq.startswith("ButtonPress"):
                pressed()
            try:
                if seq in ("ButtonPress-1", "ButtonPress-3") and self._doubled(e) and \
                        hasattr(widget, "forwarded_double"):
                    widget.forwarded_double(e)
                    return "break"
                widget.event_generate(f"<{seq}>", x=e.x, y=e.y, state=e.state, when="now")
                copy_cursor()
            except tk.TclError:
                pass
            return "break"

        for seq in self.FORWARD:
            m.bind(f"<{seq}>", lambda e, seq=seq: send(e, seq))
        if wheel:
            m.bind("<MouseWheel>", wheel)

    MIDDLE_WAIT_S = 0.5

    def pass_middle(self):
        """Hands a middle press to Domino (user 2026-11-18); a press alone went back to the catcher, so release
        first."""
        import time
        self._middle_at = time.monotonic()
        self._style(self.catch_hwnd, click_through=True)
        if not self._middle_down():  # quick tap: the button was already up, so Domino gets press + release, never a
            # press alone
            self._middle = "tap"
            return
        self._middle = "letting go"
        self._press_middle(False)

    @staticmethod
    def _press_middle(down):
        import ctypes
        ctypes.windll.user32.mouse_event(0x20 if down else 0x40, 0, 0, 0, 0)  # MOUSEEVENTF_MIDDLEDOWN / UP

    @staticmethod
    def _middle_down():
        import ctypes
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x04) & 0x8000)  # VK_MBUTTON

    def middle_done(self):
        """Middle button up: the catcher takes the mouse back while drawing, also when Tk's release never came
        (MIDDLE_WAIT_S)."""
        import time
        if self._middle in ("letting go", "tap") and time.monotonic() - self._middle_at > self.MIDDLE_WAIT_S:
            self._middle = True
        if self._middle is True and not self._middle_down():
            self._middle = False
            if self.drawing:
                self._style(self.catch_hwnd, click_through=False)
                if self.after_middle is not None:
                    self.after_middle()

    def _doubled(self, e):
        """True if this press and the one before are a double click (Windows' time and distance; a 3rd press counts
        again)."""
        ms, near = double_click()
        last, self._click = self._click, (e.num, e.time, e.x_root, e.y_root)
        return bool(last) and last[0] == e.num and 0 <= e.time - last[1] <= ms and \
            abs(e.x_root - last[2]) <= near[0] and abs(e.y_root - last[3]) <= near[1]

    # --- Windows bits ---
    @staticmethod
    def _own_hwnd(win):
        import ctypes
        u = ctypes.windll.user32
        u.GetParent.restype = ctypes.c_void_p
        return u.GetParent(win.winfo_id()) or win.winfo_id()

    @staticmethod
    def _style(hwnd, click_through):
        import ctypes
        u = ctypes.windll.user32
        ex = u.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        ex |= 0x80000 | 0x80 | 0x8000000  # layered, tool window, never activated
        ex = ex | 0x20 if click_through else ex & ~0x20  # WS_EX_TRANSPARENT: clicks go through
        u.SetWindowLongW(hwnd, -20, ex)

    def _keep_above(self):
        """Stacks our windows right above Domino; while drawing, the catcher sits right above the overlay, under the
        floating bar."""
        import ctypes
        from files.system import wintypes as W
        u = ctypes.windll.user32
        u.GetWindow.restype = W.HWND
        u.SetWindowPos.argtypes = [W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.UINT]
        extra = [h for h in (self._own_hwnd(w) for w in self.above if w.winfo_exists() and w.winfo_viewable())]
        mine = (self.shade_hwnd, self.hwnd, self.catch_hwnd, *extra)
        above = u.GetWindow(self.domino.top, 3)  # GW_HWNDPREV
        while above in mine:
            above = u.GetWindow(above, 3)
        want = (([self.shade_hwnd] if self._shade_at else []) + [self.hwnd] + ([self.catch_hwnd] if self.drawing else [])
                + extra[::-1])
        now, h = [], u.GetWindow(self.domino.top, 3)
        while h in mine:
            now.append(h)
            h = u.GetWindow(h, 3)
        if now != want:
            # an owner window put it behind Domino, so the stack is set by hand
            for w in reversed(want):  # top-most first; each goes under the one before
                u.SetWindowPos(w, above or 0, 0, 0, 0, 0, 0x13)  # no move / size / activate
                above = w

    # --- following ---
    def set_drawing(self, on):
        """On = the mouse goes to .mouse (drawing); off = clicks go through to Domino."""
        self.drawing = bool(on)
        if self.drawing and self._last is not None:
            self.catch.deiconify()
            self._style(self.catch_hwnd, click_through=self._middle)  # keeps Domino's middle drag going
        else:
            self.catch.withdraw()
        self._place()

    def keyboard_px(self):
        """Domino's keyboard width in real pixels (left of the grid), or 0 when not known."""
        d, v = self.domino, self.view
        if d is None or v is None or d.build is None:
            return 0
        return round(d.build.keys_w * v.scale)

    def set_keys(self, on):
        """On: both windows reach over Domino's keyboard too (Glissando keys, user 2026-11-06); returns the pixels
        reached."""
        px = self.keyboard_px() if on else 0
        if px != self.keys_px:
            self.keys_px = px
            self._place()
        return px

    def to_canvas(self, x, y):
        """Screen pixels -> canvas pixels."""
        g = self.view.grid
        return x - g[0] + self.keys_px, y - g[1]

    def _set_state(self, reason):
        if reason != self.state:
            self.state = reason
            if self.on_state:
                self.on_state(reason)

    def _hide(self, reason):
        if self._last is not None:
            self.win.withdraw()
            self.catch.withdraw()
            self._last = None
            self._place_shade()
        self._set_state(reason)

    def _place(self):
        """Puts both windows over the grid (the catcher only while drawing), plus the keyboard when keys_px."""
        if self.view is None or self._last is None:
            return
        g = self.view.grid
        x0 = g[0] - self.keys_px
        w, h = max(1, g[2] - x0), max(1, g[3] - g[1])
        spot = f"{w}x{h}+{x0}+{g[1]}"
        # stays put: resized, it shows black until painted (user 2026-11-21); it covers Domino's whole monitor
        # resized only when the monitor changes; only the canvas moves inside. Catcher stays grid-sized: mouse reaches
        # only the grid.
        host = self._screen_of((x0, g[1], x0 + w, g[1] + h))
        # update now: SetWindowPos otherwise makes Tk forget a move
        if host != self._host:
            self._host = host
            self.win.geometry(f"{host[2] - host[0]}x{host[3] - host[1]}+{host[0]}+{host[1]}")
        self.canvas.place(x=x0 - host[0], y=g[1] - host[1], width=w, height=h, relwidth=0, relheight=0)
        self.win.update_idletasks()
        if self.drawing:
            self.catch.geometry(spot)
            self.catch.update_idletasks()
        self._place_shade()

    def shade_row(self, span):
        """span: (top, bottom) canvas pixels of the row to shade; None = none."""
        if span != self.shade_span:
            self.shade_span = span
            self._place_shade()

    def _place_shade(self):
        at = None
        if self.shade_span is not None and self.view is not None and self._last is not None:
            g, (a, b) = self.view.grid, sorted(self.shade_span)
            y0, y1 = max(g[1], g[1] + round(a)), min(g[3], g[1] + round(b))
            if y1 > y0 and g[2] > g[0]:
                at = f"{g[2] - g[0]}x{y1 - y0}+{g[0]}+{y0}"
        if at == self._shade_at:
            return
        try:
            if at is None:
                self.shade.withdraw()
            else:
                self.shade.geometry(at)
                if self._shade_at is None:
                    self.shade.deiconify()
                    self._style(self.shade_hwnd, click_through=True)
                self.shade.update_idletasks()
        except tk.TclError:
            return
        self._shade_at = at  # _keep_above puts it under the overlay on the next tick

    def _painted(self):
        try:
            if self._last is not None:
                self.win.update_idletasks()
                self.win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass

    def _screen_of(self, r):
        """(left, top, right, bottom) of the monitor holding most of rect r, grown to hold all of r."""
        import ctypes
        from files.system import wintypes as W

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD)]

        u = ctypes.windll.user32
        u.MonitorFromRect.restype = W.HANDLE
        u.MonitorFromRect.argtypes = [ctypes.POINTER(W.RECT), W.DWORD]
        u.GetMonitorInfoW.argtypes = [W.HANDLE, ctypes.POINTER(MONITORINFO)]
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        m = u.MonitorFromRect(ctypes.byref(W.RECT(*r)), 2)  # MONITOR_DEFAULTTONEAREST
        if not m or not u.GetMonitorInfoW(m, ctypes.byref(mi)):
            return tuple(r)
        s = mi.rcMonitor
        return min(s.left, r[0]), min(s.top, r[1]), max(s.right, r[2]), max(s.bottom, r[3])

    def _tick(self):
        self._job = self.root.after(TICK_MS, self._tick)
        self._clock += TICK_MS
        try:
            if self._middle:
                self.middle_done()
            self._follow()
        except tk.TclError:
            self.stop()

    def _follow(self):
        if self.domino is None or self._clock - self._found_at >= FIND_MS and self.pid is None:
            self._found_at = self._clock
            d, why = front_domino(self.pid)
            if d is None:
                if self.domino is not None:
                    self.domino.close()
                self.domino = None
                return self._hide(why)
            if self.domino is None or d.pid != self.domino.pid:
                if self.domino is not None and self.may_switch and not self.may_switch(self.domino, d):
                    self._found_at = self._clock - FIND_MS + 100  # look again in 100 ms
                else:
                    self.domino = d
        v, why = dv.view(self.domino)
        if v is None:
            if why == "busy":  # Domino busy: keep what's shown; the next tick reads again
                return
            if why == "closed":
                self.domino.close()
                self.domino = None
            return self._hide(why)
        self._set_state(None)
        if v != self._last:
            first = self._last is None
            self._last = self.view = v
            self._place()
            if first:
                # shown see-through first: Windows shows it black until Tk paints it (user 2026-11-21)
                self.win.attributes("-alpha", 0.0)
                self.win.deiconify()
                self.root.after(SHOW_AFTER_MS, self._painted)
                self._style(self.hwnd, click_through=True)
                if self.drawing:
                    self.catch.deiconify()
                    self._style(self.catch_hwnd, click_through=False)
            if self.on_view:
                self.on_view(v)
        self._keep_above()
        if self.on_tick:
            self.on_tick()

    def stop(self):
        if self._job:
            try:
                self.root.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        if self.domino is not None:
            self.domino.close()
            self.domino = None
        for w in (self.win, self.catch, self.shade):
            try:
                w.destroy()
            except tk.TclError:
                pass
