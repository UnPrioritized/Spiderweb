"""The Windows clipboard through ctypes: raw bytes in any format (domino_clip.py's notes) and plain text
(share.py's shared shapes). Tk's own clipboard is left out there: it only handles text, and only while Tk runs.
Linux (X11, Wayland through XWayland; "quiet" support, user 2026-10-29: WSL-checked only): Tk's clipboard puts
raw bytes under the same format names as Windows (a format = its name; Wine hands registered formats over by name,
so Domino under Wine may see them); another program's copy is read straight from X (_x_read: Tk refuses big ones
sent in one piece). What Spiderweb copied goes when it closes, unless the desktop keeps clipboards. Mac: text only
(RAW False: Tk there can't hold other formats)."""

import ctypes
import re
import threading
import time

from files.lang import tr
from files.system import MAC, WINDOWS, wintypes

TEXT = 13  # Windows' Unicode text format (CF_UNICODETEXT)
X11 = not (WINDOWS or MAC)  # Linux / BSD (Tk on X; untested on a real desktop)
RAW = WINDOWS or X11  # raw bytes in any format: Windows and X11 only
_own = [0]  # X11: Spiderweb's copy count, kept while it holds the clipboard


def _api():
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    return user32, kernel32


def count():
    """Changes each time the clipboard is set: Windows' sequence number; elsewhere a hash of the text (the same text
    copied again gives the same value)."""
    if X11:  # own count while Spiderweb holds it; else a hash of the formats and text
        return ("own", _own[0]) if _x_owned() else hash((tuple(_x_targets()), get_text()))
    if not WINDOWS:
        return hash(get_text())
    return _api()[0].GetClipboardSequenceNumber()


def copy_count():
    """count(), looked up at call time so tests can swap it."""
    return count()


def registered(name):
    """Number of a clipboard format from its name (X11: the name itself)."""
    if X11:
        return name
    return _api()[0].RegisterClipboardFormatW(name)


def has(fmt):
    """True if the clipboard holds format fmt (no bytes read)."""
    if X11:
        return fmt in _x_targets()
    user32 = _api()[0]
    return bool(user32.IsClipboardFormatAvailable(fmt))


def _open(user32, kernel32):
    for _ in range(10):  # another program may hold it briefly
        if user32.OpenClipboard(None):
            return True
        kernel32.Sleep(20)
    return False


def put(fmt, raw):
    """Raw bytes -> clipboard as format fmt; False if busy."""
    return fmt in put_many([(fmt, raw)])


# Calls run on a helper thread: a hung program holding the clipboard would freeze the window. Only one at a time.
GET_LIMIT_S = 0.7  # for the other program to answer; copying what it gave has no limit (it always ends)
PUT_LIMIT_S = 0.7
_job = [None]  # helper thread of the last call; alive = still stuck
_stuck = [False]


def stuck():
    """True when the last read or copy gave up (the clipboard owner isn't answering)."""
    return _stuck[0]


def _helper(fn, limit, answered=None):
    """fn() on a helper thread for up to limit s: (True, result) or (False, None); fn's errors are raised. answered: an
    Event fn sets once nothing can hang any more: waited for to its end."""
    last = _job[0]
    if last is not None and last.is_alive():
        _stuck[0] = True
        return False, None
    box = []

    def run():
        try:
            box.append(fn())
        except BaseException as e:
            box.append(e)

    t = threading.Thread(target=run, daemon=True)
    _job[0] = t
    t.start()
    t.join(limit)
    if answered is not None and answered.is_set():
        t.join()
    if t.is_alive():
        _stuck[0] = True
        return False, None
    _stuck[0] = False
    if isinstance(box[0], BaseException):
        raise box[0]
    return True, box[0]


def put_many(items):
    """[(format, raw bytes)] -> clipboard at once; returns the formats put ([] if busy or not answering; see stuck()).
    MemoryError if one doesn't fit (nothing put)."""
    if X11:
        return _x_put(items)[1]
    if _job[0] is not None and _job[0].is_alive():  # an earlier call still stuck: nothing allocated
        _stuck[0] = True
        return []
    user32, kernel32 = _api()
    held = []
    for fmt, raw in items:
        h = kernel32.GlobalAlloc(0x0002, len(raw))  # GMEM_MOVEABLE
        if not h:
            for _, h in held:
                kernel32.GlobalFree(h)
            raise MemoryError(tr("domino_clip.not_enough_memory_for_the_clipboard"))
        ctypes.memmove(kernel32.GlobalLock(h), raw, len(raw))
        kernel32.GlobalUnlock(h)
        held.append((fmt, h))
    given_up = threading.Event()

    def put_now():  # owns held from here: frees what isn't put
        if not _open(user32, kernel32):
            for _, h in held:
                kernel32.GlobalFree(h)
            return []
        put_on = []
        try:
            user32.EmptyClipboard()
            for fmt, h in held:  # given up while waiting: nothing lands late
                if not given_up.is_set() and user32.SetClipboardData(fmt, h):  # on success the clipboard owns h
                    put_on.append(fmt)
                else:
                    kernel32.GlobalFree(h)
        finally:
            user32.CloseClipboard()
        return put_on

    done, put_on = _helper(put_now, PUT_LIMIT_S)
    if not done:
        given_up.set()
        return []
    return put_on


def get(fmt):
    """Bytes in format fmt (b"" if none); None if busy or not answering (stuck())."""
    if X11:
        return _x_get(fmt)
    if not has(fmt):  # checked without opening: never waits
        return b""
    answered = threading.Event()
    done, got = _helper(lambda: _get_now(fmt, answered), GET_LIMIT_S, answered)
    return got if done else None


def _get_now(fmt, answered):
    user32, kernel32 = _api()
    if not _open(user32, kernel32):
        return None
    try:
        h = user32.GetClipboardData(fmt)
        if not h:
            return b""
        answered.set()
        at = kernel32.GlobalLock(h)
        if not at:
            return b""
        try:
            return ctypes.string_at(at, kernel32.GlobalSize(h))
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def _tk():
    """Tk's default window, whose clipboard is used off Windows (None before it exists)."""
    import tkinter
    return tkinter._default_root


def put_text(text):
    """Text -> clipboard; False if busy."""
    return put_text_and(text)[0]


def put_text_and(text, also=()):
    """Text plus extra [(format, raw bytes)] beside it (Windows; extras dropped if no room). Returns (text put, all
    extras put)."""
    if X11:
        try:
            went, put_on = _x_put(also, text)
        except MemoryError:
            if not also:
                raise
            went, put_on = _x_put((), text)
        return went, went and len(put_on) == len(also)
    if not WINDOWS:
        root = _tk()
        if root is None:
            return False, False
        root.clipboard_clear()
        root.clipboard_append(text)
        return True, not also
    items = [(TEXT, (text + "\0").encode("utf-16-le"))] + list(also)
    try:
        put_on = put_many(items)
    except MemoryError:
        if not also:
            raise
        put_on = put_many(items[:1])
    return TEXT in put_on, len(put_on) == len(items)


def get_text():
    """The clipboard's text ("" if none); None if busy."""
    if not WINDOWS:
        import tkinter
        root = _tk()
        if root is None:
            return None
        if _x_quiet():
            return ""
        t = time.monotonic()
        try:
            return root.clipboard_get()
        except tkinter.TclError:  # clipboard empty or not text
            return ""
        finally:
            _x_timed(t)
    raw = get(TEXT)  # None: busy or not answering (stuck())
    if raw is None:
        return None
    text = raw.decode("utf-16-le", errors="ignore")
    end = text.find("\0")
    return text if end < 0 else text[:end]


# ---------------------------------------------------------------- X11 (Linux; untested on a real desktop)

_x_owner = [None]  # X window holding the clipboard after Spiderweb's last copy (Tk's hidden window)
_x_conn = []  # kept X connection: [display, CLIPBOARD atom], or [None]


def _x_clip_owner():
    """X window holding the clipboard (0 = nobody); None if X can't be asked."""
    if not _x_conn:
        x = _x_lib()
        dpy = x.XOpenDisplay(None) if x else None
        _x_conn.extend([dpy, x.XInternAtom(dpy, b"CLIPBOARD", 0)] if dpy else [None, 0])
    dpy, clip = _x_conn
    return _x_lib().XGetSelectionOwner(dpy, clip) if dpy else None


def _x_owned():
    """True while Spiderweb's own Tk still holds the clipboard. (`selection own` doesn't show it: the holder is a hidden
    window; measured in WSL.)"""
    if _x_owner[0] is None:
        return False
    return _x_clip_owner() == _x_owner[0]


_x_slow_until = [0.0]
X_SLOW_S, X_QUIET_S = 1.0, 10.0  # a Tk question slower than X_SLOW_S pauses asking for X_QUIET_S s


def _x_quiet():
    """True after a slow owner answer: asking again would wait again, so answer "nothing new" meanwhile."""
    return time.monotonic() < _x_slow_until[0]


def _x_timed(started):
    if time.monotonic() - started > X_SLOW_S:
        _x_slow_until[0] = time.monotonic() + X_QUIET_S
    _stuck[0] = _x_quiet()


def _x_targets():
    """Formats the clipboard offers now, by name ([] if none or unknown)."""
    root = _tk()
    if root is None or _x_quiet():
        return []
    t = time.monotonic()
    try:
        got = root.selection_get(selection="CLIPBOARD", type="TARGETS")
    except Exception:
        return []
    finally:
        _x_timed(t)
    try:  # Tcl list: names with spaces come braced, one name each
        return [str(t) for t in root.tk.splitlist(got)]
    except Exception:
        return got.split() if isinstance(got, str) else [str(t) for t in got]


def _x_put(items, text=None):
    """Text (or None) and [(name, raw bytes)] -> clipboard through Tk: (put, names put). Bytes go as Latin-1 strings,
    which Tk hands out unchanged. MemoryError if they don't fit."""
    root = _tk()
    if root is None:
        return False, []
    import tkinter
    try:
        root.clipboard_clear()
        if text is not None:
            root.clipboard_append(text)
        names = []
        for name, raw in items:
            root.clipboard_append(bytes(raw).decode("latin-1"), type=name, format="STRING")
            names.append(name)
    except tkinter.TclError:
        return False, []
    _own[0] += 1
    root.update_idletasks()  # Tk takes the clipboard at once; record who holds it now
    _x_owner[0] = _x_clip_owner() or None
    return True, names


_HEX = re.compile(r"\s*0x[0-9a-fA-F]{1,2}(\s+0x[0-9a-fA-F]{1,2})*\s*")


def _x_get(name):
    """Bytes in format name (b"" if none; None if unreadable)."""
    root = _tk()
    if root is None:
        return None
    import tkinter
    if not _x_owned():  # another program's copy: read from X directly (any size)
        got = _x_read(name)
        if got is not None:
            return got
    try:  # own copy, or X couldn't be asked: read through Tk
        s = root.selection_get(selection="CLIPBOARD", type=name)
    except tkinter.TclError:
        return b""
    if _HEX.fullmatch(s[:4096]) and _HEX.fullmatch(s):  # bytes come as Tk's "0x1 0x2" text: convert back
        return bytes(int(t, 16) for t in s.split())
    try:
        return s.encode("latin-1")
    except UnicodeEncodeError:
        return b""


_xlib = []


def _x_lib():
    """libX11 via ctypes; None if it won't load."""
    if not _xlib:
        try:
            x = ctypes.CDLL("libX11.so.6")
            vp, ul = ctypes.c_void_p, ctypes.c_ulong
            x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [ctypes.c_char_p], vp
            x.XDefaultRootWindow.argtypes, x.XDefaultRootWindow.restype = [vp], ul
            x.XCreateSimpleWindow.argtypes = [vp, ul, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                                              ctypes.c_uint, ul, ul]
            x.XCreateSimpleWindow.restype = ul
            x.XSelectInput.argtypes = [vp, ul, ctypes.c_long]
            x.XInternAtom.argtypes, x.XInternAtom.restype = [vp, ctypes.c_char_p, ctypes.c_int], ul
            x.XConvertSelection.argtypes = [vp, ul, ul, ul, ul, ul]
            x.XFlush.argtypes = x.XPending.argtypes = x.XCloseDisplay.argtypes = [vp]
            x.XNextEvent.argtypes = [vp, vp]
            x.XGetWindowProperty.argtypes = [vp, ul, ul, ctypes.c_long, ctypes.c_long, ctypes.c_int, ul,
                                             ctypes.POINTER(ul), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ul),
                                             ctypes.POINTER(ul), ctypes.POINTER(vp)]
            x.XFree.argtypes = [vp]
            x.XDeleteProperty.argtypes = [vp, ul, ul]
            x.XDestroyWindow.argtypes = [vp, ul]
            x.XGetSelectionOwner.argtypes, x.XGetSelectionOwner.restype = [vp, ul], ul
            x.XConnectionNumber.argtypes, x.XConnectionNumber.restype = [vp], ctypes.c_int
            _xlib.append(x)
        except (OSError, AttributeError):
            _xlib.append(None)
    return _xlib[0]


X_WAIT_S = 5.0  # per piece of a big copy
X_ASK_S, X_ASKS = 1.0, 4  # per answer wait; asked again up to X_ASKS times


def _x_read(name):
    """Another program's copy in format name, read from X (Tk refuses ones over ~400 KB). bytes; b"" = not offered; None
    = X couldn't be asked."""
    import select
    import time
    x = _x_lib()
    dpy = x.XOpenDisplay(None) if x else None
    if not dpy:
        return None
    win = 0
    try:
        win = x.XCreateSimpleWindow(dpy, x.XDefaultRootWindow(dpy), 0, 0, 1, 1, 0, 0, 0)
        x.XSelectInput(dpy, win, 1 << 22)  # PropertyChangeMask
        atom = lambda s: x.XInternAtom(dpy, s.encode(), 0)
        clip, prop, incr = atom("CLIPBOARD"), atom("SPIDERWEB_CLIP"), atom("INCR")
        ev = (ctypes.c_long * 24)()  # XEvent buffer; the fields used sit where a long is, on 32 and 64 bit
        fd = x.XConnectionNumber(dpy)

        def wait(kind, fits, wait_s=X_WAIT_S):  # wakes as soon as X sends something
            end = time.monotonic() + wait_s
            while True:
                while x.XPending(dpy):
                    x.XNextEvent(dpy, ev)
                    # type is read as the low 32 bits of a long
                    if (ev[0] & 0xFFFFFFFF) == kind and fits():
                        return True
                left = end - time.monotonic()
                if left <= 0:
                    return False
                select.select([fd], [], [], left)

        for _ in range(X_ASKS):
            x.XConvertSelection(dpy, clip, atom(name), prop, win, 0)
            x.XFlush(dpy)
            if wait(31, lambda: True, X_ASK_S):  # SelectionNotify
                break
        else:
            return None
        if ev[7] == 0:  # property None: format not offered
            return b""

        def take():  # property -> (type, bytes), deleted; None = not 8-bit
            t, f, n, after, data = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), \
                ctypes.c_void_p()
            if x.XGetWindowProperty(dpy, win, prop, 0, 0x1FFFFFFF, 1, 0, ctypes.byref(t), ctypes.byref(f),
                                    ctypes.byref(n), ctypes.byref(after), ctypes.byref(data)) != 0:
                return None
            try:
                if t.value == incr:
                    return t.value, b""
                if f.value != 8:
                    return None
                return t.value, ctypes.string_at(data, n.value) if data.value else b""
            finally:
                if data.value:
                    x.XFree(data)

        got = take()
        if got is None:
            return None
        if got[0] != incr:
            return got[1]
        parts = []  # INCR: each piece arrives on the property; an empty one ends it
        while True:
            if not wait(28, lambda: ev[5] == prop and (ev[7] & 0xFFFFFFFF) == 0):  # PropertyNotify, NewValue
                return None
            got = take()
            if got is None:
                return None
            if not got[1]:
                return b"".join(parts)
            parts.append(got[1])
    except (OSError, ValueError, MemoryError):
        return None
    finally:
        if win:
            x.XDestroyWindow(dpy, win)
        x.XCloseDisplay(dpy)
