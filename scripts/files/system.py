"""What Spiderweb asks the operating system, each in one small function: the Windows way, the Linux way (a Linux
user reports it works), the macOS way (untested) or a harmless answer when none works.

WINE: the Windows exe run on another system through a Windows-compatible layer (phones too). Only this file asks;
others read WINE. Seen working there (one version, a desktop check): the lock, memory / processor, work_area,
clipboard, file pickers, title icon, DPI call. The rest of the Windows-only spots (GDI fonts, key-held check, file
drop, Domino reading, Update and restart) are untested there; each fails quietly or with its usual message."""

import ctypes
import sys

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
ALT = 0x20000 if WINDOWS else 0x10 if MAC else 0x8  # Alt held, in a Tk event's state (Linux: Mod1; Mac: Option)


def _wine_version():
    """The Wine version ("9.0") when this Windows is really Wine (it adds wine_get_version to ntdll), else None.
    Only this file asks: everything else reads WINE."""
    if not WINDOWS:
        return None
    try:
        ask = ctypes.windll.ntdll.wine_get_version
        ask.restype = ctypes.c_char_p
        found = ask()
    except (AttributeError, OSError):  # (real Windows: no such function)
        return None
    return found.decode("ascii", "replace") if found else "?"


WINE = _wine_version()  # (untested under Wine: the program never names it, only the logs do)
# Real Windows, not a Windows-compatible layer: Draw on Domino exists only here (user 2026-11-12: Linux users running
# Domino + Spiderweb through such a layer found it broken; hidden everywhere else, not greyed)
REAL_WINDOWS = WINDOWS and not WINE

try:
    from ctypes import wintypes  # Windows' C types (import it from here, never from ctypes)
except (ImportError, ValueError):  # (Linux on an older Python can't load it: files describing Windows calls still
    class _PlainTypes:             # have to load, so every name is a plain int there; Windows calls never run)
        def __getattr__(self, name):
            return ctypes.c_int
    wintypes = _PlainTypes()


def ime_composing():
    """The letters a typing helper (Korean / Chinese / Japanese input) holds unfinished in the focused window,
    e.g. a half-typed Korean syllable ("" = none). Tk only passes the finished letters on. Windows only (asks the
    input helper itself); elsewhere None = can't tell (untested there, the text tool shows finished letters only)."""
    if not WINDOWS:
        return None
    try:
        user32, imm = ctypes.windll.user32, ctypes.windll.imm32
        user32.GetFocus.restype = wintypes.HWND
        imm.ImmGetContext.restype = wintypes.HANDLE
        imm.ImmGetContext.argtypes = [wintypes.HWND]
        imm.ImmReleaseContext.argtypes = [wintypes.HWND, wintypes.HANDLE]
        imm.ImmGetCompositionStringW.restype = wintypes.LONG
        imm.ImmGetCompositionStringW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        hwnd = user32.GetFocus()
        if not hwnd:
            return ""
        himc = imm.ImmGetContext(hwnd)
        if not himc:
            return ""
        try:
            size = imm.ImmGetCompositionStringW(himc, 0x0008, None, 0)  # (GCS_COMPSTR: bytes of the unfinished part)
            if size <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(size // 2 + 1)
            imm.ImmGetCompositionStringW(himc, 0x0008, buf, size)
            return buf.value[:size // 2]
        finally:
            imm.ImmReleaseContext(hwnd, himc)
    except (AttributeError, OSError):
        return None


class _CandidateForm(ctypes.Structure):
    _fields_ = [("dwIndex", wintypes.DWORD), ("dwStyle", wintypes.DWORD), ("ptCurrentPos", wintypes.POINT),
                ("rcArea", wintypes.RECT)]


def ime_choices_beside(widget, x, y, box):
    """Where a typing helper's list of choices (Japanese kanji, Korean Hanja) opens: near (x, y) but never over
    box (x0, y0, x1, y1), all in widget's pixels (the text being typed: the list covered it). Windows only;
    elsewhere nothing (the helper places it itself)."""
    if not WINDOWS:
        return
    try:
        user32, imm = ctypes.windll.user32, ctypes.windll.imm32
        user32.GetFocus.restype = wintypes.HWND
        imm.ImmGetContext.restype = wintypes.HANDLE
        imm.ImmGetContext.argtypes = [wintypes.HWND]
        imm.ImmReleaseContext.argtypes = [wintypes.HWND, wintypes.HANDLE]
        imm.ImmSetCandidateWindow.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.c_void_p]
        hwnd = user32.GetFocus()
        if not hwnd:
            return
        rx, ry = widget.winfo_rootx(), widget.winfo_rooty()

        def client(px, py):  # (the helper counts from the focused window's corner, not the widget's)
            pt = wintypes.POINT(int(round(rx + px)), int(round(ry + py)))
            user32.ScreenToClient(hwnd, ctypes.byref(pt))
            return pt
        himc = imm.ImmGetContext(hwnd)
        if not himc:
            return
        try:
            at, (a, b) = client(x, y), (client(box[0], box[1]), client(box[2], box[3]))
            form = _CandidateForm(0, 0x0080, at, wintypes.RECT(a.x, a.y, b.x, b.y))  # (CFS_EXCLUDE: not over rcArea)
            imm.ImmSetCandidateWindow(himc, ctypes.byref(form))
        finally:
            imm.ImmReleaseContext(hwnd, himc)
    except (AttributeError, OSError, ValueError):
        pass


def ime_cancel():
    """Throws away what ime_composing shows (the caret left the text: the typing helper must not finish it later)."""
    if not WINDOWS:
        return
    try:
        user32, imm = ctypes.windll.user32, ctypes.windll.imm32
        user32.GetFocus.restype = wintypes.HWND
        imm.ImmGetContext.restype = wintypes.HANDLE
        imm.ImmGetContext.argtypes = [wintypes.HWND]
        imm.ImmReleaseContext.argtypes = [wintypes.HWND, wintypes.HANDLE]
        imm.ImmNotifyIME.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
        hwnd = user32.GetFocus()
        himc = imm.ImmGetContext(hwnd) if hwnd else None
        if himc:
            imm.ImmNotifyIME(himc, 0x0015, 0x0004, 0)  # (NI_COMPOSITIONSTR, CPS_CANCEL)
            imm.ImmReleaseContext(hwnd, himc)
    except (AttributeError, OSError):
        pass


def double_click_ms():
    """How quick a second click has to be to make a double click (the system's setting; 500 ms when unknown)."""
    if WINDOWS:
        try:
            return int(ctypes.windll.user32.GetDoubleClickTime())
        except (AttributeError, OSError):
            pass
    return 500


def program_in_front():
    """True when the window in front (the one taking the keyboard) is one of this program's own, False when another
    program's is (Alt+Tab, a click elsewhere), None when it can't be told (Linux / Mac: their Tk closes open lists
    by itself)."""
    if not WINDOWS:
        return None
    try:
        import os
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:  # (nothing in front, e.g. while Windows switches windows: can't tell yet)
            return None
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()
    except (AttributeError, OSError):
        return None


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def work_area(widget, x, y):
    """(left, top, right, bottom) in screen pixels of the room windows have on the screen nearest the point (x, y):
    Windows = that monitor less its taskbar; elsewhere the whole screen Tk knows."""
    if WINDOWS:
        try:
            user32 = ctypes.windll.user32
            find = ctypes.WINFUNCTYPE(ctypes.c_void_p, wintypes.POINT, wintypes.DWORD)(("MonitorFromPoint", user32))
            monitor = find(wintypes.POINT(int(x), int(y)), 2)  # (2: the nearest monitor)
            info = _MonitorInfo()
            info.cbSize = ctypes.sizeof(info)
            ask = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)(("GetMonitorInfoW", user32))
            if monitor and ask(monitor, ctypes.byref(info)):
                r = info.rcWork
                return r.left, r.top, r.right, r.bottom
        except (OSError, AttributeError):
            pass
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def free_memory():
    """Bytes of memory free on this PC right now, or None if the system won't say."""
    if WINDOWS:
        st = _MemoryStatus()
        st.dwLength = ctypes.sizeof(st)
        try:
            return st.ullAvailPhys if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) else None
        except (AttributeError, OSError):
            return None
    if MAC:  # (untested) vm_stat's free + inactive + speculative pages, the page size on its first line
        try:
            text = _ask(["vm_stat"])
            page = int(text.split("page size of")[1].split()[0])
            pages = {k.strip(): v.strip().rstrip(".") for k, v in
                     (line.split(":", 1) for line in text.splitlines()[1:] if ":" in line)}
            return page * sum(int(pages.get(k, 0)) for k in ("Pages free", "Pages inactive", "Pages speculative"))
        except (OSError, ValueError, IndexError):
            return None
    try:  # Linux: MemAvailable = what can be used without swapping (in kB)
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def total_memory():
    """Bytes of memory this PC has, or None if the system won't say."""
    if WINDOWS:
        st = _MemoryStatus()
        st.dwLength = ctypes.sizeof(st)
        try:
            return st.ullTotalPhys if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) else None
        except (AttributeError, OSError):
            return None
    if MAC:  # (untested)
        try:
            return int(_ask(["sysctl", "-n", "hw.memsize"]))
        except (OSError, ValueError):
            return None
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def cpu_name():
    """The processor's name (e.g. "AMD Ryzen 7 5800X 8-Core Processor"), or "" if the system won't say."""
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            return ""
    if MAC:  # (untested)
        try:
            return _ask(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
        except OSError:
            return ""
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except (OSError, IndexError):
        pass
    return ""


def file_version(path):
    """(Windows) A program file's own version as "1.2.3" (the 4th number left out when 0), or None: not Windows,
    no version in it, can't read."""
    if not WINDOWS:
        return None
    try:
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return None
        info, n = ctypes.c_void_p(), wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(info), ctypes.byref(n)) or n.value < 52:
            return None
        ms, ls = ctypes.cast(info, ctypes.POINTER(wintypes.DWORD * 13)).contents[4:6]  # (VS_FIXEDFILEINFO)
        parts = [ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF]
        if parts[3] == 0:
            parts.pop()
        return ".".join(map(str, parts))
    except (OSError, AttributeError, ValueError):
        return None


def _ask(command):
    """(Mac) What a small system program prints. OSError when it can't run or fails."""
    import subprocess
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=5, check=True).stdout
    except (subprocess.SubprocessError, UnicodeDecodeError) as e:
        raise OSError(e) from None


def dark_system():
    """True when the system's apps are set to dark (Windows: Settings → Colours; Mac: Appearance); False when light
    or unknown (Linux for now)."""
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except OSError:
            pass
    elif MAC:  # (untested: "Dark" only while dark; light = the setting is missing and the program fails)
        try:
            return _ask(["defaults", "read", "-g", "AppleInterfaceStyle"]).strip() == "Dark"
        except OSError:
            pass
    return False


def open_path(path, text=False):
    """Open a folder, or a file in its usual program (text: a plain text file without a known ending, Notepad on
    Windows). False if it couldn't be opened."""
    import os
    import subprocess
    try:
        if WINDOWS:
            if text:
                subprocess.Popen(["notepad.exe", path])
            elif os.path.isdir(path):  # (with "\" at the end: a bare "...\Spiderweb" ran a Spiderweb.exe beside the
                os.startfile(os.path.join(path, ""))  # folder (Windows looks for a program of that name first)
            else:
                os.startfile(path)
        elif MAC:  # (untested; -t = TextEdit)
            subprocess.Popen(["open", "-t", path] if text else ["open", path])
        else:  # (Linux: the desktop's own opener)
            subprocess.Popen(["xdg-open", path])
        return True
    except (OSError, AttributeError):
        return False


def downloads_folder():
    """The user's real Downloads folder (moved / renamed ones too), else the home folder."""
    import os
    home = os.path.expanduser("~")
    found = None
    if WINDOWS:
        try:
            class GUID(ctypes.Structure):
                _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                            ("d", ctypes.c_ubyte * 8)]
            gid = GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            out = ctypes.c_wchar_p()
            sh = ctypes.windll.shell32
            if sh.SHGetKnownFolderPath(ctypes.byref(gid), 0, None, ctypes.byref(out)) == 0:  # (FOLDERID_Downloads)
                found = out.value
            ctypes.windll.ole32.CoTaskMemFree(out)
        except (AttributeError, OSError):
            pass
    elif not MAC:
        try:
            found = _ask(["xdg-user-dir", "DOWNLOAD"]).strip()
            if os.path.normpath(found) == os.path.normpath(home):  # (none set: it answers the home folder)
                found = None
        except OSError:
            pass
    if not found or not os.path.isdir(found):
        found = os.path.join(home, "Downloads")
    return found if os.path.isdir(found) else home


def show_file(path):
    """Open the file's folder with the file picked (Windows; elsewhere just the folder). False if it couldn't."""
    import os
    import subprocess
    if WINDOWS:
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            return True
        except OSError:
            pass
    return open_path(os.path.dirname(path))


_long_paths = []


def long_paths():
    """Paths past 260 letters work here: not Windows, or Windows' LongPathsEnabled is on (read once)."""
    if not WINDOWS:
        return True
    if not _long_paths:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as k:
                _long_paths.append(winreg.QueryValueEx(k, "LongPathsEnabled")[0] == 1)
        except OSError:
            _long_paths.append(False)
    return _long_paths[0]


class BinError(OSError):
    """to_trash: the Recycle Bin is there but the move failed (the file / folder is in use, no rights...): nothing
    may be deleted for good then (hunt 2026-11-24: an in-use file got "no Recycle Bin here, delete for good?")."""


BIN_RETRY_S = 0.3  # (to_trash: a failed move tried once more after this: another program may let go meanwhile)


def owner_hwnd(widget=None):
    """The real top-level window handle of widget (a Tk widget) to own a Windows box; without one, the window in
    front when it is ours. None when unknown (the box then has no owner)."""
    if not WINDOWS:
        return None
    try:
        u = ctypes.windll.user32
        if widget is not None:
            return int(widget.winfo_toplevel().wm_frame(), 16) or None
        fg = u.GetForegroundWindow()
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        import os
        return fg if fg and pid.value == os.getpid() else None
    except Exception:
        return None


def to_trash(path, owner=None):
    """A file / folder moved to the Recycle Bin (Windows; Mac: the Trash; Linux: the desktop's trash folder).
    True = gone; False = no trash for it here (nothing done); None = Windows' own "delete for good?" question (a
    drive without a Recycle Bin) was cancelled. Raises BinError when the move failed (in use...). Mac / Linux
    untested."""
    import os
    import time
    path = os.path.abspath(path)
    if WINDOWS:
        failed = 0
        for attempt in range(2):
            try:
                class OP(ctypes.Structure):
                    _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                                ("pTo", wintypes.LPCWSTR), ("fFlags", wintypes.WORD), ("aborted", wintypes.BOOL),
                                ("maps", ctypes.c_void_p), ("title", wintypes.LPCWSTR)]
                # FO_DELETE; ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI | WANTNUKEWARNING (asks before
                # deleting for good where there is no Recycle Bin)
                op = OP(owner_hwnd(owner), 3, path + "\0", None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000, False, None, None)
                failed = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
            except (AttributeError, OSError):
                return False
            if not os.path.exists(path):
                return True
            if op.aborted:
                return None
            if not attempt:
                time.sleep(BIN_RETRY_S)
        raise BinError(failed, "in use", path)
    import shutil
    if MAC:  # (untested)
        trash = os.path.expanduser("~/.Trash")
        if not os.path.isdir(trash):
            return False
        base, ext = os.path.splitext(os.path.basename(path))
        to, k = os.path.join(trash, base + ext), 2
        while os.path.exists(to):
            to, k = os.path.join(trash, f"{base} {k}{ext}"), k + 1
        try:
            shutil.move(path, to)
        except OSError as e:
            raise BinError(e.errno, "in use", path) from e
        return True
    # Linux: the freedesktop trash (files/ + info/<name>.trashinfo), home drive only
    import time
    from urllib.parse import quote
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    trash = os.path.join(home, "Trash")
    try:
        os.makedirs(os.path.join(trash, "files"), exist_ok=True)
        os.makedirs(os.path.join(trash, "info"), exist_ok=True)
        name, k = os.path.basename(path), 2
        while os.path.exists(os.path.join(trash, "files", name)) or os.path.exists(
                os.path.join(trash, "info", name + ".trashinfo")):
            name, k = f"{os.path.basename(path)} {k}", k + 1
        info = os.path.join(trash, "info", name + ".trashinfo")
        with open(info, "x", encoding="utf-8") as f:
            f.write(f"[Trash Info]\nPath={quote(path)}\nDeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
        try:
            os.rename(path, os.path.join(trash, "files", name))  # (another drive: fails, no trash for it)
        except OSError as e:
            os.remove(info)
            import errno
            if e.errno == errno.EXDEV:
                return False
            raise BinError(e.errno, "in use", path) from e
    except BinError:
        raise
    except OSError:
        return False
    return True


def bin_or_delete(path, ask_for_good, owner=None):
    """The user's own file deleted (user 2026-11-24: everything goes to the Recycle Bin): to_trash; no bin here =
    ask_for_good() (the window asks "delete for good?") and only then removed. True = gone, False = kept (cancelled).
    Raises OSError."""
    import os
    got = to_trash(path, owner)
    if got is False and ask_for_good():
        os.remove(path)
        return True
    return bool(got)


_small_icon = []  # (the title bars' icon, loaded once: kept for as long as the program runs)


def small_title_icon(window, path, big_path):
    """The window's title bar icon from path (.ico) at the size Windows draws it there (Tk would shrink the big
    taskbar one: user 2026-10-29, three rings crowded), and its big one (taskbar, Alt+Tab) from big_path at its own
    size: with only a small one set, Windows stretched it for the taskbar (blurry). Nothing elsewhere."""
    if not WINDOWS:
        return
    try:
        _put_icons(ctypes.c_void_p(int(window.wm_frame(), 16)), path, big_path)
    except (AttributeError, OSError, ValueError):
        pass


def _put_icons(hwnd, path, big_path):
    """WM_SETICON small + big on the window hwnd, loaded once from the two .ico files (small_title_icon)."""
    u = ctypes.windll.user32
    if not _small_icon:
        u.LoadImageW.restype = ctypes.c_void_p
        u.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_uint]
        for p, metric in ((path, 49), (big_path, 11)):  # SM_CXSMICON / SM_CXICON (scaled: we scale ourselves)
            size = u.GetSystemMetrics(metric)
            _small_icon.append(u.LoadImageW(None, p, 1, size, size, 0x10))  # IMAGE_ICON, LR_LOADFROMFILE
    u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    for kind, icon in enumerate(_small_icon):  # (WM_SETICON: 0 = small, 1 = big)
        if icon:
            u.SendMessageW(hwnd, 0x80, kind, icon)


def message_box(text, title, kind):
    """Windows' own message box (MessageBoxW, no parent) with Spiderweb's icon on its title bar / taskbar button
    (a plain one gets the system's: user 2026-11-29): a hook on this thread sets it as the box opens. Returns
    MessageBoxW's answer; 0 when it couldn't show."""
    import os
    from files.about import ICONS
    u = ctypes.WinDLL("user32")  # (own copy: its argtypes leave the shared windll's alone)
    hook_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
    u.SetWindowsHookExW.restype = ctypes.c_void_p
    u.SetWindowsHookExW.argtypes = [ctypes.c_int, hook_proc, ctypes.c_void_p, ctypes.c_uint32]
    u.CallNextHookEx.restype = ctypes.c_ssize_t
    u.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
    u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    u.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]

    def opened(code, w, l):
        if code == 5:  # (HCBT_ACTIVATE: w = the box)
            try:
                _put_icons(ctypes.c_void_p(w), os.path.join(ICONS, "icon-small.ico"), os.path.join(ICONS, "icon.ico"))
            except (AttributeError, OSError, ValueError):
                pass
        return u.CallNextHookEx(None, code, w, l)
    proc = hook_proc(opened)
    hook = None
    try:
        hook = u.SetWindowsHookExW(5, proc, None, ctypes.windll.kernel32.GetCurrentThreadId())  # (WH_CBT)
    except (AttributeError, OSError):
        pass
    try:
        return u.MessageBoxW(None, text, title, kind)
    except (AttributeError, OSError):
        return 0
    finally:
        if hook:
            u.UnhookWindowsHookEx(hook)


def process_age_s():
    """Seconds since this process started (Windows; 0.0 elsewhere or when it can't tell)."""
    if sys.platform != "win32":
        return 0.0
    try:
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_uint64)] * 4
        k.GetSystemTimeAsFileTime.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
        made, a, b, c, now = (ctypes.c_uint64() for _ in range(5))
        if not k.GetProcessTimes(k.GetCurrentProcess(), made, a, b, c):
            return 0.0
        k.GetSystemTimeAsFileTime(now)
        return (now.value - made.value) / 1e7  # (100 ns steps)
    except (AttributeError, OSError, ValueError):
        return 0.0


FILE_KIND = "Spiderweb.Project"  # (the name Windows files .spwb under)


def file_link_command(here):
    """-> (command, icon) Windows runs for a double-clicked file: the exe, or pythonw + spiderweb.py from source."""
    import os
    from files.about import FROZEN
    if FROZEN:
        return f'"{sys.executable}" "%1"', f'"{sys.executable}",0'
    exe = sys.executable
    quiet = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(quiet):
        exe = quiet
    return (f'"{exe}" "{os.path.join(here, "spiderweb.py")}" "%1"',
            os.path.join(here, "scripts", "icons", "icon.ico"))


def file_link(ext, here):
    """What a double-clicked file of ext opens now: "here" (this Spiderweb), "other" (another one / program),
    "picked" (the user's own "Always use this app" in Windows names another program: it wins, and only the user can
    change it), "none", or None where it can't be asked (not Windows)."""
    if not WINDOWS:
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{ext}\UserChoice") as key:
            chosen = winreg.QueryValueEx(key, "ProgId")[0]
        if chosen and chosen != FILE_KIND:
            return "picked"
    except OSError:
        pass
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{ext}") as key:
            kind = winreg.QueryValueEx(key, "")[0]
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{kind}\shell\open\command") as key:
            command = winreg.QueryValueEx(key, "")[0]
    except OSError:
        return "none"
    return "here" if command == file_link_command(here)[0] else "other"


def link_files(ext, here, name):
    """Tells Windows that double-clicking an ext file opens this Spiderweb (the user's own part of the registry, no
    installer; its icon = Spiderweb's). True when done."""
    if not WINDOWS:
        return False
    command, icon = file_link_command(here)
    try:
        import winreg
        root = winreg.HKEY_CURRENT_USER
        with winreg.CreateKey(root, rf"Software\Classes\{ext}") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, FILE_KIND)
        with winreg.CreateKey(root, rf"Software\Classes\{ext}\OpenWithProgids") as key:
            winreg.SetValueEx(key, FILE_KIND, 0, winreg.REG_NONE, b"")
        with winreg.CreateKey(root, rf"Software\Classes\{FILE_KIND}") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, name)
        with winreg.CreateKey(root, rf"Software\Classes\{FILE_KIND}\DefaultIcon") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, icon)
        with winreg.CreateKey(root, rf"Software\Classes\{FILE_KIND}\shell\open\command") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # (SHCNE_ASSOCCHANGED: icons redrawn)
        return True
    except (OSError, AttributeError):
        return False


UNPACKED_OURS = (("lang", "en", "main.json"), ("icons", "grab.cur"))  # (inside our exe's unpacked folder only)
UNPACKED_REST_S = 600  # (a folder newer than this may be another copy still unpacking: left)


def clean_old_unpacked():
    """(Wine-like systems, the exe only; untested on a phone) The old one-file exe (1.7.x) unpacked itself into a
    "_MEI…" folder in Temp at each start and removed it at a normal end; a session ended hard (the whole Wine app
    closed with Spiderweb open) left ~125 MB behind each time. The folder version unpacks nothing; it still clears
    those leftovers: OURS (UNPACKED_OURS inside), older than UNPACKED_REST_S and not in use by a running copy (its
    program files can't be opened for writing). How many."""
    import os
    import shutil
    import tempfile
    import time
    from files.about import FROZEN
    if not WINE or not FROZEN:
        return 0
    own = ""  # (nothing of this run is in Temp)
    temp = tempfile.gettempdir()
    gone = 0
    try:
        names = os.listdir(temp)
    except OSError:
        return 0
    for name in names:
        d = os.path.join(temp, name)
        try:
            if (not name.startswith("_MEI") or os.path.normcase(d) == os.path.normcase(os.path.normpath(own))
                    or not os.path.isdir(d) or not all(os.path.isfile(os.path.join(d, *p)) for p in UNPACKED_OURS)
                    or time.time() - os.path.getmtime(d) < UNPACKED_REST_S or unpacked_in_use(d)):
                continue
            moved = d + "-gone"
            os.rename(d, moved)
        except OSError:
            continue
        shutil.rmtree(moved, ignore_errors=True)
        gone += 1
    return gone


def unpacked_in_use(folder):
    """True when a running program holds a program file (.dll / .pyd) in folder: opening one for writing with no
    sharing fails. Unsure (can't ask) = True."""
    import os
    try:
        k = ctypes.windll.kernel32
        k.CreateFileW.restype = ctypes.c_void_p
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                  ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        bad = ctypes.c_void_p(-1).value
        files = [n for n in os.listdir(folder) if n.lower().endswith((".dll", ".pyd"))]
        if not files:
            return False
        for n in files:
            h = k.CreateFileW(os.path.join(folder, n), 0x40000000 | 0x00010000, 0, None, 3, 0, None)  # (write+delete, open)
            if not h or h == bad:
                return True
            k.CloseHandle(h)
        return False
    except (AttributeError, OSError):
        return True


def error_box(title, msg):
    """An error message that works without a Spiderweb window (e.g. it couldn't start). Nothing if it can't show."""
    if WINDOWS:
        message_box(msg, title, 0x10)
        return
    try:  # elsewhere: a Tk window of its own, hidden behind the message
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, msg, parent=root)
        root.destroy()
    except Exception:
        pass
