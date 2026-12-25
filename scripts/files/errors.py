"""Errors: the details go to spiderweb-error.log and the user is told once per session; a crash that ends the program
goes to spiderweb-crash.log. Both sit right next to spiderweb.py / Spiderweb.exe (not in user/: the user should find
them easily), or in user/ when that folder can't be written to. The .exe and pythonw have no console, so without
this an error would just be invisible."""

import collections
import os
import platform
import re
import sys
import threading
import time
import traceback

from files.lang import tr
from files.about import BUNDLE, FROZEN, FULL_VERSION as VERSION, HERE, USER
from files.system import WINE, error_box

LOG = os.path.join(HERE, "spiderweb-error.log")
OLD_LOG = os.path.join(HERE, "spiderweb-error-old.log")
MAX_LOG = 1_000_000  # bytes
CRASH_NOW = os.path.join(USER, "crash-now.log")  # this run's crash dump (faulthandler writes here)
CRASH_LOG = os.path.join(HERE, "spiderweb-crash.log")  # every crash so far; crash-now.log moves in on the next start
OLD_CRASH_LOG = os.path.join(HERE, "spiderweb-crash-old.log")
OLD_NAMES = ((os.path.join(USER, "errors.log"), LOG), (os.path.join(USER, "errors-old.log"), OLD_LOG))

_app = None
_crash_file = None  # kept open all run: faulthandler writes into it
_told = False
_told_memory = False  # out of memory: said once, apart from other errors
_told_loop = False  # a fast loop failed: said once, apart from other errors (user 2026-12-24)
_pending = collections.deque()  # notes from other threads as (saved, memory); the window's thread shows them
# memory "loop" = a failed fast loop's note
_polls = []
POLL_MS = 250
_seen = {}  # error text -> count this session; repeats would flood the log
# What this PC and session use: topic -> text. Changes go to the crash log at once; lines start with NOTE.
NOTE = "-- "
CLOSED = "==== closed "  # written at a normal end; a dump without it = a real crash
# this start's mark from the watching starter (native/starter); goes in the start and ready lines
START_MARK = os.environ.pop("SPIDERWEB_START_MARK", "")
last_crash = None  # the crashed run's in-use notes {topic: text}; said by say_crash
last_crash_text = ""  # that crash's whole dump; shows the code it was in
_state = {}
_state_logged = {}  # what the error log was last told
_state_lock = threading.Lock()


def note(topic, text):
    """Remembers a topic's value for the logs; file names only, never folders: they can hold the user's name, and logs
    get shared."""
    with _state_lock:
        if _state.get(topic) == text:
            return
        _state[topic] = text
        if _crash_file is not None:
            try:
                _crash_file.write(f"{NOTE}{time.strftime('%H:%M:%S')} {topic}: {text}\n")
                _crash_file.flush()
            except (OSError, ValueError):
                pass


def _state_lines():
    """the note lines the error log hasn't been told yet; marks them as told"""
    with _state_lock:
        changed = {k: v for k, v in _state.items() if _state_logged.get(k) != v}
        _state_logged.update(changed)
    return "".join(f"{NOTE}{k}: {v}\n" for k, v in changed.items())


def pc_text():
    """The PC in one line: processor, cores, memory, exe or source."""
    from files.system import cpu_name, free_memory, total_memory
    gb = lambda n: "?" if n is None else f"{n / 2 ** 30:.1f} GB"
    return (f"{cpu_name() or 'processor ?'}, {os.cpu_count() or '?'} cores, {gb(total_memory())} memory "
            f"({gb(free_memory())} free), {'exe' if FROZEN else 'source'}")


def _folder_rules():
    """(pattern, short name) for each folder hidden in the logs, longest first."""
    folders = [(HERE, "<Spiderweb>"), (BUNDLE or "", "<Spiderweb>"), (os.path.expanduser("~"), "~")]
    rules = []
    for folder, name in sorted(folders, key=lambda f: -len(f[0])):
        folder = os.path.normpath(folder).rstrip("\\/") if folder else ""
        if len(folder) < 4:  # skips a missing folder or a drive's root
            continue
        # error text doubles backslashes in paths
        parts = re.split(r"[\\/]", folder)
        # faulthandler's escaped spelling of the name is hidden too
        for spelling in dict.fromkeys((tuple(parts), tuple(_fh_escape(p) for p in parts))):
            pattern = r"[\\/]+".join(re.escape(part) for part in spelling)
            rules.append((re.compile(pattern + r"(?=[\\/\s\"',;)\]]|$)", re.IGNORECASE if os.name == "nt" else 0),
                          name.replace("\\", "\\\\")))
    return rules


def _fh_escape(text):
    """text as faulthandler writes it: non-ASCII letters become hex escapes"""
    out = []
    for ch in text:
        c = ord(ch)
        out.append(ch if 32 <= c <= 126 else f"\\x{c:02x}" if c <= 0xff else f"\\u{c:04x}" if c <= 0xffff
                   else f"\\U{c:08x}")
    return "".join(out)


_FOLDERS = _folder_rules()


def system_text():
    """The system for a log's first line; under Wine, its version too."""
    return platform.platform() + (f" (Wine {WINE})" if WINE else "")


def hide_folders(text):
    """Replaces Spiderweb's folder with <Spiderweb> and the home folder with ~ (logs get shared, folder names can hold
    the user's name); file names stay."""
    for pattern, name in _FOLDERS:
        text = pattern.sub(name, text)
    return text


def write_log(exc_type, exc, tb, where):
    """Adds the error to the error log; True if it could be written."""
    text = hide_folders("".join(traceback.format_exception(exc_type, exc, tb)))
    head = (f"==== {time.strftime('%Y-%m-%d %H:%M:%S')}   Spiderweb {VERSION}   Python {platform.python_version()}"
            f"   {system_text()}   {where}")
    times = _seen[text] = _seen.get(text, 0) + 1
    if times == 2:  # details already logged once; repeats get one line
        text = (f"The same {exc_type.__name__} as logged earlier this session happened again; "
                "further repeats aren't logged.\n")
    elif times > 2:
        return True
    lines = _state_lines()
    if lines:
        head += "\n" + lines.rstrip("\n")
    if sys.stderr:  # also print to the console when started from one
        print(head, text, sep="\n", file=sys.stderr)
    return append(LOG, OLD_LOG, f"{head}\n{text}\n")


def append(path, old, text):
    """Appends text to a log (the old one moves aside when big; falls back to user/ if the folder is read-only). True if
    written."""
    global LOG, OLD_LOG, CRASH_LOG, OLD_CRASH_LOG
    for p, o in ((path, old), (os.path.join(USER, os.path.basename(path)), os.path.join(USER, os.path.basename(old)))):
        try:
            if os.path.getsize(p) > MAX_LOG:
                os.replace(p, o)
        except OSError:
            pass
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            continue
        if path == LOG:  # so the message names the file used
            LOG, OLD_LOG = p, o
        elif path == CRASH_LOG:
            CRASH_LOG, OLD_CRASH_LOG = p, o
        return True
    return False


def move_old_logs():
    """Moves the older user/errors.log files next to Spiderweb, once."""
    for old, new in OLD_NAMES:
        if os.path.exists(old) and not os.path.exists(new):
            try:
                os.replace(old, new)
            except OSError:
                pass


def tell_user(saved, fatal=False, memory=False):
    global _told, _told_memory, _told_loop
    if memory == "loop":  # a fast loop failed; the slower way runs on; once a start (user 2026-12-24)
        if _told_loop or _app is None:  # no window (a script or check): the log has it
            return
        _told_loop = True
        where = (tr("errors.the_details_were_saved_to", LOG=LOG) if saved else
                 tr("errors.the_details_couldn_t_be_saved", LOG=LOG))
        from tkinter import messagebox
        try:
            messagebox.showwarning(tr("errors.spiderweb"), tr("errors.a_fast_part_failed", where=where), parent=_app)
        except Exception:  # noqa: BLE001 (the window is closing)
            pass
        return
    if memory and not fatal:  # out of memory: said once, apart from other errors
        if _told_memory:
            return
        _told_memory = True
    elif _told:
        return
    else:
        _told = True
    where = (tr("errors.the_details_were_saved_to", LOG=LOG) if saved else
             tr("errors.the_details_couldn_t_be_saved", LOG=LOG))
    if memory and not fatal:
        msg = tr("big_ask.out_of_memory_somewhere")
    elif fatal:
        msg = tr("errors.spiderweb_couldn_t_start_because_of", where=where)
    else:
        msg = (tr("errors.something_went_wrong_in_spiderweb_you", where=where))
    if _app is not None and not fatal:
        from tkinter import messagebox
        try:
            messagebox.showerror(tr("errors.spiderweb"), msg, parent=_app)
            return
        except Exception:
            pass
    error_box(tr("errors.spiderweb"), msg)  # works without a window


def report(exc_type, exc, tb, where="", fatal=False):
    saved = write_log(exc_type, exc, tb, where)
    memory = isinstance(exc_type, type) and issubclass(exc_type, MemoryError)
    if threading.current_thread() is not threading.main_thread() and _app is not None:
        # Tk only from the window's thread: another thread's call can deadlock; the poll shows the note.
        _pending.append((saved, memory))
        return
    tell_user(saved, fatal, memory)


def loop_failed(text, tell=True):
    """A fast compiled loop failed: text goes to the error log; tell = say it to the user once a start."""
    head = (f"==== {time.strftime('%Y-%m-%d %H:%M:%S')}   Spiderweb {VERSION}   Python {platform.python_version()}"
            f"   {system_text()}   a fast loop failed")
    lines = _state_lines()
    if lines:
        head += "\n" + lines.rstrip("\n")
    text = hide_folders(text)
    if sys.stderr:  # also print to the console when started from one
        print(head, text, sep="\n", file=sys.stderr)
    saved = append(LOG, OLD_LOG, f"{head}\n{text}\n")
    if not tell:
        return
    if threading.current_thread() is not threading.main_thread() and _app is not None:
        _pending.append((saved, "loop"))  # Tk only from the window's thread; the poll shows it
        return
    tell_user(saved, memory="loop")


def every_poll(f):
    """Adds f to the calls the window's thread makes every POLL_MS; once per f."""
    if f not in _polls:
        _polls.append(f)


def drain():
    """Window's thread: shows queued notes from other threads."""
    while True:
        try:
            saved, memory = _pending.popleft()
        except IndexError:
            return
        tell_user(saved, memory=memory)


def _poll():
    """Window's thread: runs the watchers and drains the notes every POLL_MS."""
    try:
        for f in list(_polls):
            try:
                f()
            except Exception:  # noqa: BLE001 (a watcher must never stop the notes)
                pass
        drain()
        _app.after(POLL_MS, _poll)
    except Exception:  # noqa: BLE001 (window closed)
        pass


def watch_crashes():
    """Starts faulthandler's crash dump into user/crash-now.log; the next start moves it to the crash log."""
    global _crash_file, last_crash, last_crash_text
    import atexit
    import faulthandler
    try:
        with open(CRASH_NOW, encoding="utf-8", errors="replace") as f:
            last = f.read().strip()
    except OSError:
        last = ""
    crashed = any(line.strip() and not line.startswith(("==== ", NOTE)) for line in last.splitlines())
    if crashed and not append(CRASH_LOG, OLD_CRASH_LOG, hide_folders(last) + "\n\n"):
        return  # kept for the next start, not lost
    # a dump in a normally closed run = a DLL caught it: logged, not said. A freeze record alone is logged, not said
    # (user 2026-11-29).
    if crashed and CLOSED not in last and _crashed_for_real(last):
        last_crash = _in_use(last)
        last_crash_text = last
    try:
        _crash_file = open(CRASH_NOW, "w", encoding="utf-8")
        _crash_file.write(f"==== started {time.strftime('%Y-%m-%d %H:%M:%S')}   Spiderweb {VERSION}   Python "
                          f"{platform.python_version()} {platform.architecture()[0]}   {system_text()}"
                          f"{'   start ' + START_MARK if START_MARK else ''}\n")
        _crash_file.flush()
        faulthandler.enable(_crash_file, all_threads=True)
        atexit.register(_closed)
    except (OSError, ValueError, RuntimeError):
        pass
    try:
        note("PC", pc_text())
    except Exception:  # a log line only; never stops the start
        pass
    if WINE and _crash_file is not None:
        catch_tk_panic(_crash_file)


TK_PANIC = "Tcl/Tk stopped: "
_panic_proc = None  # kept: Tcl keeps only its address


def catch_tk_panic(f):
    """Wine only for now (Winlator phones crash with 0x80000003 on the first Tk menu, 2026-11-29): records Tcl's panic
    reason in the crash log; Tcl then stops as before, on purpose."""
    global _panic_proc
    if sys.platform != "win32":
        return
    try:
        import ctypes
        import _tkinter  # noqa: F401  (loads the Tcl DLL)
        tcl = None
        for name in ("tcl90.dll", "tcl86t.dll", "tcl86.dll"):
            if ctypes.windll.kernel32.GetModuleHandleW(name):
                tcl = ctypes.CDLL(name)
                break
        if tcl is None:
            return
        P = ctypes.c_void_p
        kind = ctypes.CFUNCTYPE(None, ctypes.c_char_p, P, P, P, P, P)  # 64-bit Windows: extra args read as words

        def panic(fmt, *args):
            try:
                f.write("\n" + TK_PANIC + _panic_text(fmt or b"", args) + "\n")
                f.flush()
            except Exception:
                pass
        _panic_proc = kind(panic)
        tcl.Tcl_SetPanicProc.argtypes = [kind]
        tcl.Tcl_SetPanicProc(_panic_proc)
    except Exception:  # only for the crash reason; never stops the start
        pass


def _panic_text(fmt, args):
    """Fills Tcl_Panic's printf-style format from its first words."""
    import ctypes
    out, args, i, fmt = [], list(args), 0, fmt.decode("utf-8", "replace")
    while i < len(fmt):
        c = fmt[i]
        if c != "%" or i + 1 >= len(fmt):
            out.append(c)
            i += 1
            continue
        j = i + 1
        while j < len(fmt) and fmt[j] in "-+ #0123456789.lhzjtI":
            j += 1
        conv = fmt[j] if j < len(fmt) else ""
        i = j + 1
        if conv == "%":
            out.append("%")
            continue
        word = (args.pop(0) if args else None) or 0
        if conv == "s":
            out.append(ctypes.string_at(word, 300).split(b"\0")[0].decode("utf-8", "replace") if word else "(null)")
        elif conv in "dic":
            v = word & 0xFFFFFFFF
            out.append(chr(v & 0xFF) if conv == "c" else str(v - (1 << 32) if v >= 1 << 31 else v))
        else:
            out.append(hex(word) if conv in "xXp" else str(word))
    return "".join(out)


def ready():
    """Start-up is over: writes the ready note (the starter stops watching) and starts the freeze recorder."""
    note("ready", START_MARK or "yes")
    if WINE:  # seconds since the double-click (the starter's start, else this process's)
        mark("ready")
        lead = 0.0
        try:
            from files.system import process_age_s
            lead = max(0.0, time.time() - float(os.environ["SPIDERWEB_STARTER_T"]) - process_age_s())
        except (KeyError, ValueError):
            pass
        steps = ([("this copy started", lead)] if lead else []) + [(k, v + lead) for k, v in _marks]
        note("start times", " | ".join(f"{k} {v:.1f} s" for k, v in steps))
    watch_freezes()


_marks = []  # (step, seconds since process start) for the start-times note; Wine only


def mark(step):
    """Wine only: records when a start-up step ended, in seconds since process start."""
    if WINE:
        from files.system import process_age_s
        _marks.append((step, process_age_s()))


# Freeze recorder: the window's thread beats; a quiet FREEZE_S writes every thread's place to crash-now.log at once.
# Logged, never said (user 2026-11-29).
FREEZE_S = 10.0
BEAT_MS = 500
FROZE = "==== Window stopped answering for "  # heading only; old builds also wrote a dump
TIMEOUT = "Timeout ("  # faulthandler's heading for its timer dump
AGAIN = "==== Window answering again after "
FREEZE_DUMPS_MOST = 3  # full dumps per session; later freezes get a heading line only (log size)
_beat = [0.0]  # last heartbeat, monotonic time
_beat_wall = [0.0]  # same moment on the wall clock: PC sleep shows here, not in the monotonic time
_freeze_stop = threading.Event()
_freeze_on = [False]
_armed = [False]  # whether we set faulthandler's timer
_freezes = [0]  # freezes that came back this session
_headed = [0.0]  # the beat a heading-only record was written for


def watch_freezes():
    """Window's thread, once: starts the heartbeat and watch thread (SPIDERWEB_FREEZE_REC=off = none). Each beat re-arms
    faulthandler's timer: it runs without Python's lock, so it dumps even while one long call holds everything."""
    if _app is None or _crash_file is None or _freeze_on[0] or os.environ.get("SPIDERWEB_FREEZE_REC") == "off":
        return
    _freeze_on[0] = True
    app = _app
    _beat[0], _beat_wall[0] = time.monotonic(), time.time()

    def beat():
        now, wall = time.monotonic(), time.time()
        gap = now - _beat[0]
        slept = (wall - _beat_wall[0]) - gap > 5.0  # PC slept: not a freeze
        came_back = gap >= FREEZE_S and not slept and (_armed[0] or _headed[0] == _beat[0])
        _beat[0], _beat_wall[0] = now, wall
        if _freeze_stop.is_set():
            return
        if came_back:  # only the window's own beat says it answers again
            _freezes[0] += 1
            _freeze_line(f"{AGAIN}{gap:.0f} s ({time.strftime('%H:%M:%S')})\n")
        _arm_dump()
        try:
            app.after(BEAT_MS, beat)
        except Exception:  # noqa: BLE001 (window gone)
            pass
    beat()
    threading.Thread(target=_freeze_watch, daemon=True, name="freeze watch").start()


def _arm_dump():
    """Window's thread: moves faulthandler's timer FREEZE_S ahead; none after FREEZE_DUMPS_MOST freezes."""
    import faulthandler
    try:
        if _armed[0]:
            faulthandler.cancel_dump_traceback_later()
            _armed[0] = False
        if _freezes[0] < FREEZE_DUMPS_MOST:
            faulthandler.dump_traceback_later(FREEZE_S, repeat=False, file=_crash_file, exit=False)
            _armed[0] = True
    except (OSError, ValueError, RuntimeError, AttributeError):  # log closed or no file number: no dump this time
        pass


def stop_freeze_watch():
    """On closing: no more freeze records (closing waits are not freezes)."""
    _freeze_stop.set()
    if _armed[0]:  # only a timer we set
        _armed[0] = False
        try:
            import faulthandler
            faulthandler.cancel_dump_traceback_later()
        except (ValueError, RuntimeError):
            pass


def _freeze_line(text):
    """Writes one record to the crash file; a failed write is skipped."""
    try:
        with _state_lock:
            _crash_file.write(text)
            _crash_file.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _freeze_watch():
    """After FREEZE_DUMPS_MOST freezes: a quiet window gets a heading line, no dump."""
    last = time.monotonic()
    while not _freeze_stop.wait(1.0):
        now = time.monotonic()
        late = now - last > 5.0  # this thread was late too (PC slept or held): the beat check means nothing
        last = now
        beat = _beat[0]
        if not late and _freezes[0] >= FREEZE_DUMPS_MOST and _headed[0] != beat and now - beat >= FREEZE_S:
            _headed[0] = beat
            _freeze_line(f"{FROZE}{FREEZE_S:.0f} s ({time.strftime('%H:%M:%S')}): not dumped, "
                         f"{FREEZE_DUMPS_MOST} dumps written already\n")


def _crashed_for_real(text):
    """True if the run ended in a crash dump, not a freeze record; only the last block counts."""
    inside = False
    crashed = False
    for line in text.splitlines():
        if line.startswith((FROZE, TIMEOUT)):
            inside = True
            crashed = False
        elif line.startswith(("==== ", NOTE)):
            inside = False
        elif line.startswith(("Windows fatal exception", "Fatal Python error")):
            inside = False
            crashed = True
        elif line.strip() and not inside:
            crashed = True
    return crashed


def closing_line():
    """Writes the closing line now (for App.end_hard)."""
    _closed()


def _closed():
    """Writes the closing line at a normal end; the next start tells a crash from a DLL-caught dump."""
    stop_freeze_watch()
    try:
        _crash_file.write(f"{CLOSED}{time.strftime('%H:%M:%S')}\n")
        _crash_file.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _in_use(text):
    """The crashed run's last note per topic: {topic: text}."""
    found = {}
    for line in text.splitlines():
        if line.startswith(NOTE):
            topic, _, value = line[len(NOTE) + 9:].partition(": ")  # skips the time stamp
            found[topic] = value
    return found


def say_crash(app):
    """Says a crash once (user 2026-10-29); a crash while Kestrel played also offers Built-in BASSMIDI."""
    global last_crash
    used, last_crash = last_crash, None
    if used is None:
        return
    from files.playback import BUILTIN, KESTREL
    from files.system import open_path
    from window.load_midi import ask_choice
    kestrel = used.get("MIDI out") == KESTREL and used.get("playing") == "yes"
    text = tr("errors.crashed_kestrel" if kestrel else "errors.crashed", log=CRASH_LOG)
    buttons = [("log", tr("errors.crash_open_log"))] + [("builtin", tr("ks.use_builtin"))] * kestrel + [
        ("ok", tr("errors.crash_ok"))]  # OK last; Esc and the X also mean OK
    answer = ask_choice(app, tr("errors.spiderweb"), text, buttons, icon="warning", focus="ok")
    if answer == "log" and not open_path(CRASH_LOG, text=True):
        app.status.config(text=tr("errors.crash_log_not_opened"))
    elif answer == "builtin":
        app.midi_device.set(BUILTIN)


def install(app):
    """Send errors from window callbacks and other threads to the error report."""
    global _app
    _app = app
    try:  # screen size in px; scale in % (96 dots an inch = 100 %)
        note("screen", f"{app.winfo_screenwidth()}x{app.winfo_screenheight()}, "
                       f"{round(app.winfo_fpixels('1i') / 96 * 100)} %")
    except Exception:
        pass
    app.report_callback_exception = lambda t, e, tb: report(t, e, tb, "(in the window)")
    threading.excepthook = lambda a: report(a.exc_type, a.exc_value, a.exc_traceback,
                                           f"(in thread {a.thread.name if a.thread else '?'})")
    app.after(POLL_MS, _poll)
