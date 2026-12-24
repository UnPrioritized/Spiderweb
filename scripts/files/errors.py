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
OLD_LOG = os.path.join(HERE, "spiderweb-error-old.log")  # the log moves here when it gets big
MAX_LOG = 1_000_000  # bytes
CRASH_NOW = os.path.join(USER, "crash-now.log")  # this run's: faulthandler writes here if Spiderweb crashes
CRASH_LOG = os.path.join(HERE, "spiderweb-crash.log")  # every crash so far (crash-now.log moved in on the next start)
OLD_CRASH_LOG = os.path.join(HERE, "spiderweb-crash-old.log")
OLD_NAMES = ((os.path.join(USER, "errors.log"), LOG), (os.path.join(USER, "errors-old.log"), OLD_LOG))

_app = None
_crash_file = None  # (kept open the whole run: faulthandler writes into it)  # the window, once there is one
_told = False
_told_memory = False  # (out of memory said once too, apart from other errors)
_told_loop = False  # (a fast loop failed: said once too, apart from other errors; user 2026-12-24)
_pending = collections.deque()  # (saved, memory) notes from other threads, shown by the window's thread (_poll);
# memory = "loop" for a failed fast loop's note
_polls = []  # (functions the window's thread calls every POLL_MS: every_poll)
POLL_MS = 250
_seen = {}  # error text -> times it happened this session (an error on every mouse move would flood the log)
# What this PC and session use (PC, screen, MIDI out, soundfont, Hz preview...): topic -> text. Each change is a
# line in the crash log at once (a crash can't write anything more), and the error log's next entry gets the lines
# changed since its last one. Lines start with NOTE so the next start can tell them from a crash's own lines.
NOTE = "-- "
CLOSED = "==== closed "  # (written at a normal end: a dump without it = Spiderweb really crashed)
# This start's mark from the folder version's watching starter (native/starter): written into the start line and
# the "ready" note, so the starter knows the lines are this start's (taken out: programs started from here get none).
START_MARK = os.environ.pop("SPIDERWEB_START_MARK", "")
last_crash = None  # (the run before this one crashed: what it had in use, {topic: text}; said by say_crash)
last_crash_text = ""  # (that crash's whole dump: which code it was in, e.g. native.checked_level)
_state = {}
_state_logged = {}  # what the error log was last told
_state_lock = threading.Lock()


def note(topic, text):
    """Remembers what's in use now (e.g. note("soundfont", "Piano.sf2, 340 MB")): the logs show it with a crash /
    an error. File names only, never folders (their names can hold the user's name, and logs get shared)."""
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
    """The state lines the error log hasn't been told yet."""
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
    """(pattern, short name) for the folders hidden in the logs, longest first: Spiderweb's own (data/<version> inside
    it too) -> <Spiderweb>, the user's home folder -> ~."""
    folders = [(HERE, "<Spiderweb>"), (BUNDLE or "", "<Spiderweb>"), (os.path.expanduser("~"), "~")]
    rules = []
    for folder, name in sorted(folders, key=lambda f: -len(f[0])):
        folder = os.path.normpath(folder).rstrip("\\/") if folder else ""
        if len(folder) < 4:  # (not there, a drive's root, or "~" not found)
            continue
        # (an error's message quotes paths with doubled backslashes: 'C:\\Users\\...')
        parts = re.split(r"[\\/]", folder)
        # (faulthandler writes non-ASCII letters as \xNN / \uNNNN / \UNNNNNNNN: that spelling is hidden too)
        for spelling in dict.fromkeys((tuple(parts), tuple(_fh_escape(p) for p in parts))):
            pattern = r"[\\/]+".join(re.escape(part) for part in spelling)
            rules.append((re.compile(pattern + r"(?=[\\/\s\"',;)\]]|$)", re.IGNORECASE if os.name == "nt" else 0),
                          name.replace("\\", "\\\\")))
    return rules


def _fh_escape(text):
    """text as faulthandler writes a string: plain ASCII stays, the rest is \\xNN, \\uNNNN or \\UNNNNNNNN."""
    out = []
    for ch in text:
        c = ord(ch)
        out.append(ch if 32 <= c <= 126 else f"\\x{c:02x}" if c <= 0xff else f"\\u{c:04x}" if c <= 0xffff
                   else f"\\U{c:08x}")
    return "".join(out)


_FOLDERS = _folder_rules()


def system_text():
    """The system in a log's first line; under Wine its version too (a log from a phone reads differently)."""
    return platform.platform() + (f" (Wine {WINE})" if WINE else "")


def hide_folders(text):
    """Logs get shared and folder names can hold the user's name: Spiderweb's folder becomes <Spiderweb>, the home
    folder ~ (file names stay)."""
    for pattern, name in _FOLDERS:
        text = pattern.sub(name, text)
    return text


def write_log(exc_type, exc, tb, where):
    """Adds the error to errors.log. True if it could be written."""
    text = hide_folders("".join(traceback.format_exception(exc_type, exc, tb)))
    head = (f"==== {time.strftime('%Y-%m-%d %H:%M:%S')}   Spiderweb {VERSION}   Python {platform.python_version()}"
            f"   {system_text()}   {where}")
    times = _seen[text] = _seen.get(text, 0) + 1
    if times == 2:  # the full details are already in the log once
        text = (f"The same {exc_type.__name__} as logged earlier this session happened again; "
                "further repeats aren't logged.\n")
    elif times > 2:
        return True
    lines = _state_lines()
    if lines:
        head += "\n" + lines.rstrip("\n")
    if sys.stderr:  # started from a console: show it there too
        print(head, text, sep="\n", file=sys.stderr)
    return append(LOG, OLD_LOG, f"{head}\n{text}\n")


def append(path, old, text):
    """Adds text to a log (moved to old first when it's big; the folder can't be written to: the one in USER).
    True if it could be written."""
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
        if path == LOG:  # (the message names where it went)
            LOG, OLD_LOG = p, o
        elif path == CRASH_LOG:
            CRASH_LOG, OLD_CRASH_LOG = p, o
        return True
    return False


def move_old_logs():
    """errors.log in user/ (older versions) becomes spiderweb-error.log next to Spiderweb, once."""
    for old, new in OLD_NAMES:
        if os.path.exists(old) and not os.path.exists(new):
            try:
                os.replace(old, new)
            except OSError:
                pass


def tell_user(saved, fatal=False, memory=False):
    global _told, _told_memory, _told_loop
    if memory == "loop":  # (a fast loop failed: the work went on the slower way; once a start, user 2026-12-24)
        if _told_loop or _app is None:  # (no window: a script or a check; the log has it)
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
    if memory and not fatal:  # (out of memory: said in plain words, once, apart from other errors)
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
    error_box(tr("errors.spiderweb"), msg)  # (works without a Spiderweb window)


def report(exc_type, exc, tb, where="", fatal=False):
    saved = write_log(exc_type, exc, tb, where)
    memory = isinstance(exc_type, type) and issubclass(exc_type, MemoryError)
    if threading.current_thread() is not threading.main_thread() and _app is not None:
        # Never call Tk from another thread (it waits for Tk's thread, which may be joining this one):
        # the window's own poll shows the note.
        _pending.append((saved, memory))
        return
    tell_user(saved, fatal, memory)


def loop_failed(text, tell=True):
    """A fast compiled loop failed (files/native.py): text (what failed, why, what it was given, who asked) goes to
    the error log under the usual heading; tell = the user is told once a start, from the window's thread."""
    head = (f"==== {time.strftime('%Y-%m-%d %H:%M:%S')}   Spiderweb {VERSION}   Python {platform.python_version()}"
            f"   {system_text()}   a fast loop failed")
    lines = _state_lines()
    if lines:
        head += "\n" + lines.rstrip("\n")
    text = hide_folders(text)
    if sys.stderr:  # started from a console: show it there too
        print(head, text, sep="\n", file=sys.stderr)
    saved = append(LOG, OLD_LOG, f"{head}\n{text}\n")
    if not tell:
        return
    if threading.current_thread() is not threading.main_thread() and _app is not None:
        _pending.append((saved, "loop"))  # (never Tk from another thread: the window's own poll shows it)
        return
    tell_user(saved, memory="loop")


def every_poll(f):
    """f() called by the window's thread every POLL_MS from now on (once per f)."""
    if f not in _polls:
        _polls.append(f)


def drain():
    """(window's thread) Shows the notes other threads left in _pending."""
    while True:
        try:
            saved, memory = _pending.popleft()
        except IndexError:
            return
        tell_user(saved, memory=memory)


def _poll():
    """(window's thread) Looks for notes from other threads every POLL_MS, as long as the window lives."""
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
    """A crash inside a DLL or compiled code (BASS, our own loops, Tk) ends the program before Python can log anything.
    faulthandler then writes what every thread was doing into user/crash-now.log; the next start moves that into
    spiderweb-crash.log. A run that ended normally leaves only its start line and note lines (what was in use), which
    the next start drops."""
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
        return  # (crash-now.log kept for the next start rather than lost)
    # (a dump in a run that closed normally = a DLL caught it: logged, not said; a freeze record alone, even when the
    # frozen Spiderweb was ended by hand: logged, not said either, user 2026-11-29)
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
    except Exception:  # (only a log line: never stops Spiderweb from starting)
        pass
    if WINE and _crash_file is not None:
        catch_tk_panic(_crash_file)


TK_PANIC = "Tcl/Tk stopped: "
_panic_proc = None  # (kept: Tcl holds only its address)


def catch_tk_panic(f):
    """(Wine only for now: Winlator phones crash with 0x80000003 making the first Tk menu, 2026-11-29) That code is
    Tcl / Tk giving up on purpose (Tcl_Panic ends in a breakpoint); its reason went nowhere (Tcl 9 writes it to no
    output we can catch). Our own panic handler writes the reason into the crash log, then Tcl stops as before."""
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
        kind = ctypes.CFUNCTYPE(None, ctypes.c_char_p, P, P, P, P, P)  # (64-bit Windows: extra args read as words)

        def panic(fmt, *args):
            try:
                f.write("\n" + TK_PANIC + _panic_text(fmt or b"", args) + "\n")
                f.flush()
            except Exception:
                pass
        _panic_proc = kind(panic)
        tcl.Tcl_SetPanicProc.argtypes = [kind]
        tcl.Tcl_SetPanicProc(_panic_proc)
    except Exception:  # (only for finding a crash's reason: never stops Spiderweb from starting)
        pass


def _panic_text(fmt, args):
    """Tcl_Panic's printf-style format filled with its first words (%s read as text, numbers as numbers)."""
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
    """(once start-up is over: window made, last session opened, first drawn) The "ready" note: the watching starter
    leaves, and a crash after this is no longer a crash while starting. The freeze recorder starts here (a slow
    start-up isn't a freeze, and the starter has stopped reading the log by then)."""
    note("ready", START_MARK or "yes")
    if WINE:  # (seconds since the double-click: the starter's start, else this process's)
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


_marks = []  # (step, seconds since the process started) for the "start times" note (Wine only: slow phones)


def mark(step):
    """(Wine only) Remembers when a start-up step ended, in seconds since the process (Spiderweb.exe) started."""
    if WINE:
        from files.system import process_age_s
        _marks.append((step, process_age_s()))


# FREEZE RECORDER (user 2026-11-29, PLAN.md stage D): the window's thread ticks a heartbeat; a watch thread finding
# it quiet FREEZE_S writes every thread's place into crash-now.log AT ONCE (a Spiderweb killed while frozen still
# leaves it), the next start moves it into spiderweb-crash.log. Coming back adds "answering again after N s", so a
# slow moment never reads as a crash. Only written in the log, never said (user).
FREEZE_S = 10.0
BEAT_MS = 500
FROZE = "==== Window stopped answering for "  # (heading-only record; builds before the fix wrote it + a dump)
TIMEOUT = "Timeout ("  # (faulthandler's own heading for the dump its timer writes while the window is frozen)
AGAIN = "==== Window answering again after "
FREEZE_DUMPS_MOST = 3  # (full dumps for this many freezes a session; later ones are a heading line: the log is 1 MB)
_beat = [0.0]  # (monotonic time of the last heartbeat)
_beat_wall = [0.0]  # (the same moment on the wall clock: PC sleep shows as wall time passing that monotonic misses)
_freeze_stop = threading.Event()
_freeze_on = [False]
_armed = [False]  # (faulthandler's timer is set by us)
_freezes = [0]  # (freezes that came back this session)
_headed = [0.0]  # (the beat a heading-only record was written for)


def watch_freezes():
    """(window's thread, once) The heartbeat + the watch thread. SPIDERWEB_FREEZE_REC=off (tests) = none.
    Each beat sets faulthandler's timer FREEZE_S ahead: it runs without Python's lock, so it writes every thread's
    place even while one long call holds everything (a late beat never lets it fire)."""
    if _app is None or _crash_file is None or _freeze_on[0] or os.environ.get("SPIDERWEB_FREEZE_REC") == "off":
        return
    _freeze_on[0] = True
    app = _app
    _beat[0], _beat_wall[0] = time.monotonic(), time.time()

    def beat():
        now, wall = time.monotonic(), time.time()
        gap = now - _beat[0]
        slept = (wall - _beat_wall[0]) - gap > 5.0  # (the PC slept: not a freeze)
        came_back = gap >= FREEZE_S and not slept and (_armed[0] or _headed[0] == _beat[0])
        _beat[0], _beat_wall[0] = now, wall
        if _freeze_stop.is_set():
            return
        if came_back:  # (only the window's own beat says it answers again)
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
    """(window's thread) The timer moves FREEZE_S ahead; after FREEZE_DUMPS_MOST freezes it isn't set any more (the
    watch thread writes a heading line instead)."""
    import faulthandler
    try:
        if _armed[0]:
            faulthandler.cancel_dump_traceback_later()
            _armed[0] = False
        if _freezes[0] < FREEZE_DUMPS_MOST:
            faulthandler.dump_traceback_later(FREEZE_S, repeat=False, file=_crash_file, exit=False)
            _armed[0] = True
    except (OSError, ValueError, RuntimeError, AttributeError):  # (log closed / no file number: no dump this time)
        pass


def stop_freeze_watch():
    """(closing) No more freeze records: closing's own waits and Python's end aren't the window freezing."""
    _freeze_stop.set()
    if _armed[0]:  # (only a timer we set ourselves)
        _armed[0] = False
        try:
            import faulthandler
            faulthandler.cancel_dump_traceback_later()
        except (ValueError, RuntimeError):
            pass


def _freeze_line(text):
    """One record in the crash file; a write that fails is skipped, the recorder goes on."""
    try:
        with _state_lock:
            _crash_file.write(text)
            _crash_file.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _freeze_watch():
    """After FREEZE_DUMPS_MOST freezes: a quiet window gets a heading line (no dump). Never writes "again"."""
    last = time.monotonic()
    while not _freeze_stop.wait(1.0):
        now = time.monotonic()
        late = now - last > 5.0  # (this thread didn't run either: slept / held: its look at the beat means nothing)
        last = now
        beat = _beat[0]
        if not late and _freezes[0] >= FREEZE_DUMPS_MOST and _headed[0] != beat and now - beat >= FREEZE_S:
            _headed[0] = beat
            _freeze_line(f"{FROZE}{FREEZE_S:.0f} s ({time.strftime('%H:%M:%S')}): not dumped, "
                         f"{FREEZE_DUMPS_MOST} dumps written already\n")


def _crashed_for_real(text):
    """The run ended in a crash dump that isn't a freeze record. A freeze's block runs from its heading (FROZE, or
    faulthandler's Timeout) to the next heading / note / crash's first line. Only the LAST block counts: a freeze
    after an earlier dump means the program went on (a DLL caught that one)."""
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
    """The closing line now (App.end_hard: ending without Python's own end)."""
    _closed()


def _closed():
    """(at a normal end) The closing line: the next start tells a crash from a dump a DLL caught itself."""
    stop_freeze_watch()
    try:
        _crash_file.write(f"{CLOSED}{time.strftime('%H:%M:%S')}\n")
        _crash_file.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _in_use(text):
    """What the crashed run's note lines say was in use last: {topic: text}."""
    found = {}
    for line in text.splitlines():
        if line.startswith(NOTE):
            topic, _, value = line[len(NOTE) + 9:].partition(": ")  # (after "HH:MM:SS ")
            found[topic] = value
    return found


def say_crash(app):
    """(the start after a crash, user 2026-10-29) Said once per crash: the next start is quiet unless it crashes
    again, whatever is left in the logs. Open the crash log = in a text program; a crash while Kestrel played =
    Use Built-in BASSMIDI offered too."""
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
        ("ok", tr("errors.crash_ok"))]  # (OK last: Esc / X = OK too)
    answer = ask_choice(app, tr("errors.spiderweb"), text, buttons, icon="warning", focus="ok")
    if answer == "log" and not open_path(CRASH_LOG, text=True):
        app.status.config(text=tr("errors.crash_log_not_opened"))
    elif answer == "builtin":
        app.midi_device.set(BUILTIN)


def install(app):
    """Catch errors in the window's callbacks (clicks, keys, timers) and in other threads (playback)."""
    global _app
    _app = app
    try:  # (screen size in pixels, scaling as Windows' "%": 96 dots an inch = 100 %)
        note("screen", f"{app.winfo_screenwidth()}x{app.winfo_screenheight()}, "
                       f"{round(app.winfo_fpixels('1i') / 96 * 100)} %")
    except Exception:
        pass
    app.report_callback_exception = lambda t, e, tb: report(t, e, tb, "(in the window)")
    threading.excepthook = lambda a: report(a.exc_type, a.exc_value, a.exc_traceback,
                                           f"(in thread {a.thread.name if a.thread else '?'})")
    app.after(POLL_MS, _poll)
