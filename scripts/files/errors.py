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
_pending = collections.deque()  # (saved, memory) notes from other threads, shown by the window's thread (_poll)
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
        pattern = r"[\\/]+".join(re.escape(part) for part in re.split(r"[\\/]", folder))
        rules.append((re.compile(pattern + r"(?=[\\/\s\"',;)\]]|$)", re.IGNORECASE if os.name == "nt" else 0),
                      name.replace("\\", "\\\\")))
    return rules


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
    global _told, _told_memory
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


def ready():
    """(once start-up is over: window made, last session opened, first drawn) The "ready" note: the watching starter
    leaves, and a crash after this is no longer a crash while starting. The freeze recorder starts here (a slow
    start-up isn't a freeze, and the starter has stopped reading the log by then)."""
    note("ready", START_MARK or "yes")
    watch_freezes()


# FREEZE RECORDER (user 2026-11-29, PLAN.md stage D): the window's thread ticks a heartbeat; a watch thread finding
# it quiet FREEZE_S writes every thread's place into crash-now.log AT ONCE (a Spiderweb killed while frozen still
# leaves it), the next start moves it into spiderweb-crash.log. Coming back adds "answering again after N s", so a
# slow moment never reads as a crash. Only written in the log, never said (user).
FREEZE_S = 10.0
BEAT_MS = 500
FROZE = "==== Window stopped answering for "  # (its block's own heading: say_crash never counts it as a crash)
AGAIN = "==== Window answering again after "
_beat = [0.0]
_freeze_stop = threading.Event()
_freeze_on = [False]


def watch_freezes():
    """(window's thread, once) The heartbeat + the watch thread. SPIDERWEB_FREEZE_REC=off (tests) = none."""
    if _app is None or _crash_file is None or _freeze_on[0] or os.environ.get("SPIDERWEB_FREEZE_REC") == "off":
        return
    _freeze_on[0] = True
    app = _app

    def beat():
        _beat[0] = time.monotonic()
        if not _freeze_stop.is_set():
            try:
                app.after(BEAT_MS, beat)
            except Exception:  # noqa: BLE001 (window gone)
                pass
    beat()
    threading.Thread(target=_freeze_watch, daemon=True, name="freeze watch").start()


def stop_freeze_watch():
    """(closing) No more freeze records: closing's own waits and Python's end aren't the window freezing."""
    _freeze_stop.set()


def _freeze_line(text):
    with _state_lock:
        _crash_file.write(text)
        _crash_file.flush()


def _freeze_watch():
    import faulthandler
    last, since = time.monotonic(), None
    while not _freeze_stop.wait(1.0):
        now = time.monotonic()
        if now - last > 5.0:  # (this thread didn't run either: the PC slept, not the window's fault)
            _beat[0] = last = now
            continue
        last = now
        try:
            if since is None and now - _beat[0] >= FREEZE_S:
                since = _beat[0]
                with _state_lock:  # (note() writes the same file: whole blocks, never mixed)
                    _crash_file.write(f"{FROZE}{FREEZE_S:.0f} s ({time.strftime('%H:%M:%S')}): where every thread "
                                      f"was\n")
                    _crash_file.flush()
                    faulthandler.dump_traceback(_crash_file, all_threads=True)
            elif since is not None and _beat[0] > since:
                _freeze_line(f"{AGAIN}{_beat[0] - since:.0f} s ({time.strftime('%H:%M:%S')})\n")
                since = None
        except (OSError, ValueError, AttributeError):  # (log not writable / closed: nothing to record into)
            return


def _crashed_for_real(text):
    """A crash dump in text that isn't only a freeze record (a freeze's block runs from its FROZE heading to the next
    heading / note, or to a real crash's own first line)."""
    inside = False
    for line in text.splitlines():
        if line.startswith(FROZE):
            inside = True
        elif line.startswith(("==== ", NOTE)):
            inside = False
        elif line.startswith(("Windows fatal exception", "Fatal Python error")):
            return True
        elif line.strip() and not inside:
            return True
    return False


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
