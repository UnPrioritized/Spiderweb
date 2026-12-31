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
ALT = 0x20000 if WINDOWS else 0x10 if MAC else 0x8  # Alt bit in a Tk event's state (the bit differs per system)


def _wine_version():
    """Wine's version string (e.g. "9.0"), or None outside Wine."""
    if not WINDOWS:
        return None
    try:
        ask = ctypes.windll.ntdll.wine_get_version
        ask.restype = ctypes.c_char_p
        found = ask()
    except (AttributeError, OSError):  # real Windows has no such function
        return None
    return found.decode("ascii", "replace") if found else "?"


WINE = _wine_version()  # untested under Wine
# Draw on Domino only here: user 2026-11-12, Domino through such a layer broke; hidden elsewhere, not greyed.
REAL_WINDOWS = WINDOWS and not WINE

try:
    from ctypes import wintypes  # import wintypes from here, never from ctypes (older Linux Python can't load it)
except (ImportError, ValueError):
    class _PlainTypes:  # names are plain ints here; Windows calls never run
        def __getattr__(self, name):
            return ctypes.c_int
    wintypes = _PlainTypes()


def ime_composing():
    """Letters typed but not yet finished in the focused window ("" = none); None off Windows (untested there)."""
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
            size = imm.ImmGetCompositionStringW(himc, 0x0008, None, 0)  # GCS_COMPSTR: the unfinished part, in bytes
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
    """Opens the choice list near (x, y), never over box (x0, y0, x1, y1), in widget pixels. Windows only."""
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

        def client(px, py):  # the helper counts from the focused window's corner
            pt = wintypes.POINT(int(round(rx + px)), int(round(ry + py)))
            user32.ScreenToClient(hwnd, ctypes.byref(pt))
            return pt
        himc = imm.ImmGetContext(hwnd)
        if not himc:
            return
        try:
            at, (a, b) = client(x, y), (client(box[0], box[1]), client(box[2], box[3]))
            form = _CandidateForm(0, 0x0080, at, wintypes.RECT(a.x, a.y, b.x, b.y))  # CFS_EXCLUDE: keep off the box
            imm.ImmSetCandidateWindow(himc, ctypes.byref(form))
        finally:
            imm.ImmReleaseContext(hwnd, himc)
    except (AttributeError, OSError, ValueError):
        pass


def ime_cancel():
    """Drops the unfinished letters ime_composing shows, so the helper can't finish them later."""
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
            imm.ImmNotifyIME(himc, 0x0015, 0x0004, 0)  # NI_COMPOSITIONSTR + CPS_CANCEL
            imm.ImmReleaseContext(hwnd, himc)
    except (AttributeError, OSError):
        pass


def double_click_ms():
    """Double-click time in ms (500 when unknown)."""
    if WINDOWS:
        try:
            return int(ctypes.windll.user32.GetDoubleClickTime())
        except (AttributeError, OSError):
            pass
    return 500


def program_in_front():
    """True if our window is in front, False if another program's is, None if it can't tell (Linux / Mac)."""
    if not WINDOWS:
        return None
    try:
        import os
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:  # nothing in front while Windows switches windows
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
    """(left, top, right, bottom) of the usable screen near (x, y): the monitor less the taskbar on Windows."""
    if WINDOWS:
        try:
            user32 = ctypes.windll.user32
            find = ctypes.WINFUNCTYPE(ctypes.c_void_p, wintypes.POINT, wintypes.DWORD)(("MonitorFromPoint", user32))
            monitor = find(wintypes.POINT(int(x), int(y)), 2)  # 2 = nearest monitor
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


def memory_left():
    """Bytes programs may still take before the PC refuses (page file / swap counted), or None."""
    if WINDOWS:
        st = _MemoryStatus()
        st.dwLength = ctypes.sizeof(st)
        try:
            return st.ullAvailPageFile if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) else None
        except (AttributeError, OSError):
            return None
    free = free_memory()
    if free is None or MAC:
        return free
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            return free + sum(int(line.split()[1]) * 1024 for line in f if line.startswith("SwapFree:"))
    except (OSError, ValueError, IndexError):
        return free


def free_memory():
    """Free memory in bytes now, or None."""
    if WINDOWS:
        st = _MemoryStatus()
        st.dwLength = ctypes.sizeof(st)
        try:
            return st.ullAvailPhys if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) else None
        except (AttributeError, OSError):
            return None
    if MAC:  # untested; free + inactive + speculative pages from vm_stat
        try:
            text = _ask(["vm_stat"])
            page = int(text.split("page size of")[1].split()[0])
            pages = {k.strip(): v.strip().rstrip(".") for k, v in
                     (line.split(":", 1) for line in text.splitlines()[1:] if ":" in line)}
            return page * sum(int(pages.get(k, 0)) for k in ("Pages free", "Pages inactive", "Pages speculative"))
        except (OSError, ValueError, IndexError):
            return None
    try:  # Linux: MemAvailable (kB), usable without swapping
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def total_memory():
    """Installed memory in bytes, or None."""
    if WINDOWS:
        st = _MemoryStatus()
        st.dwLength = ctypes.sizeof(st)
        try:
            return st.ullTotalPhys if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) else None
        except (AttributeError, OSError):
            return None
    if MAC:  # untested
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
    """Processor name, or "" if unknown."""
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            return ""
    if MAC:  # untested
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
    """Windows: program file's version as "1.2.3" (4th number dropped when 0); None if unknown."""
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
        ms, ls = ctypes.cast(info, ctypes.POINTER(wintypes.DWORD * 13)).contents[4:6]  # VS_FIXEDFILEINFO layout
        parts = [ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF]
        if parts[3] == 0:
            parts.pop()
        return ".".join(map(str, parts))
    except (OSError, AttributeError, ValueError):
        return None


def _ask(command):
    """Output of a small system command; OSError if it fails."""
    import subprocess
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=5, check=True).stdout
    except (subprocess.SubprocessError, UnicodeDecodeError) as e:
        raise OSError(e) from None


def dark_system():
    """True when system apps are dark; False when light, unknown, or on Linux."""
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except OSError:
            pass
    elif MAC:  # untested; the missing setting means light
        try:
            return _ask(["defaults", "read", "-g", "AppleInterfaceStyle"]).strip() == "Dark"
        except OSError:
            pass
    return False


def open_path(path, text=False):
    """Opens a folder or file in its program (text: Notepad / TextEdit). False if it fails."""
    import os
    import subprocess
    try:
        if WINDOWS:
            if text:
                subprocess.Popen(["notepad.exe", path])
            elif os.path.isdir(path):  # trailing slash: a bare name ran a same-named program
                os.startfile(os.path.join(path, ""))
            else:
                os.startfile(path)
        elif MAC:  # untested; -t = TextEdit
            subprocess.Popen(["open", "-t", path] if text else ["open", path])
        else:  # Linux: the desktop's opener
            subprocess.Popen(["xdg-open", path])
        return True
    except (OSError, AttributeError):
        return False


def downloads_folder():
    """The real Downloads folder (even if moved), else the home folder."""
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
            if sh.SHGetKnownFolderPath(ctypes.byref(gid), 0, None, ctypes.byref(out)) == 0:  # FOLDERID_Downloads
                found = out.value
            ctypes.windll.ole32.CoTaskMemFree(out)
        except (AttributeError, OSError):
            pass
    elif not MAC:
        try:
            found = _ask(["xdg-user-dir", "DOWNLOAD"]).strip()
            if os.path.normpath(found) == os.path.normpath(home):  # none set: it gives the home folder
                found = None
        except OSError:
            pass
    if not found or not os.path.isdir(found):
        found = os.path.join(home, "Downloads")
    return found if os.path.isdir(found) else home


def show_file(path):
    """Opens the folder with the file selected (elsewhere: just the folder). False on failure."""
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
    """True if paths past 260 letters work: not Windows, or LongPathsEnabled set (read once)."""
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
    """Move to the bin failed (in use, no rights): never delete for good then."""


BIN_RETRY_S = 0.3  # to_trash retries a failed move once after this: another program may let go


def owner_hwnd(widget=None):
    """Top-level window handle to own a Windows box (widget's, else ours in front); None if unknown."""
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
    """Moves path to the bin. True = gone; False = no bin here (nothing done); None = the "delete for good?" prompt was
    cancelled. Raises BinError if the move fails. Mac / Linux untested."""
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
                # FO_DELETE: to the bin; silent; asks before deleting for good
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
    if MAC:  # untested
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
    # Linux: freedesktop trash (files/ + info/), home drive only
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
            os.rename(path, os.path.join(trash, "files", name))  # another drive: no trash for it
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
    """Deletes to the bin. user 2026-11-24: everything goes there. No bin: ask_for_good() first. True = gone, False =
    kept. Raises OSError."""
    import os
    got = to_trash(path, owner)
    if got is False and ask_for_good():
        os.remove(path)
        return True
    return bool(got)


_small_icon = []  # title bar icons; kept alive for the run


def small_title_icon(window, path, big_path):
    """Title bar icon from path (.ico), big taskbar one from big_path. Windows only. user 2026-10-29: Tk shrank the big
    one, three rings crowded."""
    if not WINDOWS:
        return
    try:
        _put_icons(ctypes.c_void_p(int(window.wm_frame(), 16)), path, big_path)
    except (AttributeError, OSError, ValueError):
        pass


def _put_icons(hwnd, path, big_path):
    """Sends WM_SETICON small + big to hwnd; icons loaded once."""
    u = ctypes.windll.user32
    if not _small_icon:
        u.LoadImageW.restype = ctypes.c_void_p
        u.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_uint]
        for p, metric in ((path, 49), (big_path, 11)):  # SM_CXSMICON / SM_CXICON sizes (we scale them ourselves)
            size = u.GetSystemMetrics(metric)
            _small_icon.append(u.LoadImageW(None, p, 1, size, size, 0x10))  # IMAGE_ICON, load from file
    u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    for kind, icon in enumerate(_small_icon):  # WM_SETICON: 0 = small, 1 = big
        if icon:
            u.SendMessageW(hwnd, 0x80, kind, icon)


def message_box(text, title, kind):
    """Windows' message box with Spiderweb's icon (user 2026-11-29: a plain one got the system's). Returns MessageBoxW's
    answer; 0 if it couldn't show."""
    import os
    from files.about import ICONS
    u = ctypes.WinDLL("user32")  # own copy: argtypes stay off the shared windll
    hook_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
    u.SetWindowsHookExW.restype = ctypes.c_void_p
    u.SetWindowsHookExW.argtypes = [ctypes.c_int, hook_proc, ctypes.c_void_p, ctypes.c_uint32]
    u.CallNextHookEx.restype = ctypes.c_ssize_t
    u.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
    u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    u.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]

    def opened(code, w, l):
        if code == 5:  # HCBT_ACTIVATE: w is the window being activated
            try:
                _put_icons(ctypes.c_void_p(w), os.path.join(ICONS, "icon-small.ico"), os.path.join(ICONS, "icon.ico"))
            except (AttributeError, OSError, ValueError):
                pass
        return u.CallNextHookEx(None, code, w, l)
    proc = hook_proc(opened)
    hook = None
    try:
        hook = u.SetWindowsHookExW(5, proc, None, ctypes.windll.kernel32.GetCurrentThreadId())  # WH_CBT hook, this
        # thread's windows only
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
    """Seconds since this process started; 0.0 off Windows or when unknown."""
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
        return (now.value - made.value) / 1e7  # 100 ns steps
    except (AttributeError, OSError, ValueError):
        return 0.0


FILE_KIND = "Spiderweb.Project"  # the name Windows files .spwb under


def file_link_command(here):
    """Folder -> (command, icon) Windows runs for a double-clicked file."""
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
    """Ext, folder -> what a double-clicked ext file opens now; None off Windows. here = this Spiderweb; other = another
    program; picked = the user's own "Always use this app" (only they can change it); none = nothing set."""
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
    """Ext, folder, name -> True once Windows is told ext files open this Spiderweb (user's registry only, no
    installer)."""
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
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED: Windows redraws icons
        return True
    except (OSError, AttributeError):
        return False


UNPACKED_OURS = (("lang", "en", "main.json"), ("icons", "grab.cur"))  # files that must all be there to count as ours
UNPACKED_REST_S = 600  # seconds; newer folders may still be unpacking, so left alone


def clean_old_unpacked():
    """Deletes old _MEI unpacked folders of ours in Temp (Wine, exe only; untested on a phone); returns how many."""
    import os
    import shutil
    import tempfile
    import time
    from files.about import FROZEN
    if not WINE or not FROZEN:
        return 0
    own = ""  # this run keeps nothing in Temp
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
    """True when a running program holds a .dll / .pyd in folder (a write open without sharing fails); unsure = True."""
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
            h = k.CreateFileW(os.path.join(folder, n), 0x40000000 | 0x00010000, 0, None, 3, 0, None)  # write + delete
            # access, open existing
            if not h or h == bad:
                return True
            k.CloseHandle(h)
        return False
    except (AttributeError, OSError):
        return True


def error_box(title, msg):
    """An error message without a Spiderweb window; silent if it can't show."""
    if WINDOWS:
        message_box(msg, title, 0x10)
        return
    try:  # non-Windows: a hidden Tk window owns the message
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, msg, parent=root)
        root.destroy()
    except Exception:
        pass
