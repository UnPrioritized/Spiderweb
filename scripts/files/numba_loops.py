"""Numba as the second choice for the compiled loops (user 2026-11-09): when our own library can't load (a Mac, an
older Linux, a system it isn't built for) and Numba is installed (from source only: the exe never has it),
files/fastloops.py is loaded once more as its own module, "files.numba_fastloops", with Numba's real marks in
place of loop_marks' do-nothing ones, so its loops compile (as before 2026-11). Plus limit_dsp, the C callback
BASS's sound thread calls for Built-in BASSMIDI's limiter (Numba's cfunc around limit_live). The plain fastloops
module stays plain (the library's last resort). Compiled loops are saved beside fastloops.py (Numba's
__pycache__): only the first start compiles (a minute or so), in the background like the library's load.

    m = load()   # None when Numba isn't there (or can't load / compile here): the NumPy code is used
"""
import importlib.util
import os
import sys
import threading
import types

_STALE_PREFIXES = ("fastloops.", "midi_scan.", "midi_index.", "midi_play.", "midi_piece.", "synth.")


def available():
    """Numba installed here (only looked for, not loaded) and not the exe (SPIDERWEB_NUMBA=off: never, for checks)."""
    from files.about import FROZEN
    if FROZEN or os.environ.get("SPIDERWEB_NUMBA") == "off":
        return False
    return importlib.util.find_spec("numba") is not None


def _folder():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "__pycache__")


def _drop_saved():
    """Deletes the saved compiled loops of fastloops and the files it compiles (made again)."""
    try:
        names = os.listdir(_folder())
    except OSError:
        return
    for name in names:
        if name.startswith(_STALE_PREFIXES) and name.endswith((".nbi", ".nbc")):
            try:
                os.remove(os.path.join(_folder(), name))
            except OSError:
                pass


def _drop_stale():
    """Numba checks only each function's own file, but synth.py's LIM_* numbers are built into the saved loops
    too: when they differ from the ones the saved loops were made with, those are deleted (made again)."""
    from files import safefile, synth
    now = repr(tuple(getattr(synth, n) for n in sorted(dir(synth)) if n.startswith("LIM_")))
    mark = os.path.join(_folder(), "fastloops-synth.txt")
    try:
        with open(mark, encoding="utf-8") as f:
            if f.read() == now:
                return
    except OSError:
        pass
    try:
        os.makedirs(_folder(), exist_ok=True)
        _drop_saved()
        safefile.write_text(mark, now)
    except OSError:
        pass


def _compile(cache, warm=True):
    """fastloops compiled by Numba, as the module files.numba_fastloops. warm: every loop made now (+ limit_dsp,
    Numba's threads); else each loop is made on its first call (a refused call's backup: only that loop)."""
    import numba
    from numba import carray, cfunc
    from numba import types as nt
    from numba.typed import List
    marks = types.ModuleType("files.loop_marks")

    def njit(*args, **kw):
        kw.setdefault("cache", cache)
        if len(args) == 1 and callable(args[0]):
            return numba.njit(**kw)(args[0])
        return numba.njit(*args, **kw)

    def set_threads():
        numba.set_num_threads(max(1, min(numba.config.NUMBA_NUM_THREADS, (os.cpu_count() or 2) // 2)))

    marks.njit, marks.prange, marks.List, marks.set_threads = njit, numba.prange, List, set_threads
    from files import fastloops as plain
    was = sys.modules.get("files.loop_marks")
    sys.modules["files.loop_marks"] = marks
    try:
        spec = importlib.util.spec_from_file_location("files.numba_fastloops", plain.__file__)
        m = importlib.util.module_from_spec(spec)
        sys.modules["files.numba_fastloops"] = m
        spec.loader.exec_module(m)
    finally:
        if was is not None:
            sys.modules["files.loop_marks"] = was
        else:
            sys.modules.pop("files.loop_marks", None)
    if not warm:
        return m
    from files.synth import LIM_ALL, LIM_SIZE, LIM_SLOTS, LIM_TOP
    limit_live = m.limit_live

    # (BASS's DSPPROC: handle, channel = the stream, the piece, its bytes, user = synth._LIM_ALL: the stream's slot
    # found by its handle; none = left as made)
    @cfunc(nt.void(nt.uint32, nt.uint32, nt.CPointer(nt.float32), nt.uint32, nt.CPointer(nt.float64)), cache=cache)
    def limit_dsp(dsp, channel, buf, length, user):
        a = carray(user, (LIM_ALL,))
        for i in range(LIM_SLOTS):
            if a[i] == channel:
                limit_live(a[LIM_TOP + i * LIM_SIZE:LIM_TOP + (i + 1) * LIM_SIZE], carray(buf, (length // 4,)),
                           length // 8, a[LIM_SLOTS:LIM_TOP], i)
                return

    m.limit_dsp = limit_dsp
    m.warm()
    try:  # (Numba's threads started now, not on the first big Stir / Liquify: ~0.3 s once)
        import numpy as np
        m.set_threads()
        m._liquify_sample_cores(np.zeros((2, 2, 2)), np.full(4, 0.5), np.full(4, 0.5), np.zeros((4, 2)))
    except Exception:  # noqa: BLE001 (no threading layer here: on_cores falls back to one core by itself)
        pass
    return m


# ---- FIRST START IN SEVERAL PROCESSES (PLAN stage E, user 2026-11-28): with nothing fresh saved (the first start,
# the first after an update) warm()'s calls are compiled by helper processes side by side into the saved-copy folder
# (half the cores, at most 8: a cold start 74 s -> ~31 s on 8 cores); the usual warm afterwards then only loads them
# (and makes whatever a helper missed: a failed / slow helper never breaks the start).

WARM_FIRST = ("rows_fill", "face_build", "gap_plan", "recolour_apart", "band_all", "overlap_order", "clash_levels",
              "turn_sample", "hz_finish", "short_pieces")  # (slowest to compile, measured 2026-11-28: handed out first)
WARM_MOST_S = 600  # (helpers still busy after this: ended, the usual warm does the rest)
_helpers_running = []


def warm_helpers():
    """How many helper processes a cold start uses: half the cores, at most 8 (fewer than 2 = none)."""
    n = min(8, (os.cpu_count() or 2) // 2)
    return n if n >= 2 else 0


def _warm_mark():
    """What the saved loops were made from: fastloops.py's size + time, Numba's and Python's versions."""
    import numba
    st = os.stat(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fastloops.py"))
    return repr((st.st_size, st.st_mtime_ns, numba.__version__, sys.version))


def _mark_path():
    return os.path.join(_folder(), "fastloops-warm.txt")


def _cold():
    """True when nothing fresh is saved: no mark of a finished warm made from this very fastloops.py."""
    try:
        with open(_mark_path(), encoding="utf-8") as f:
            return f.read() != _warm_mark()
    except OSError:
        return True


def _warm_groups():
    """warm()'s calls as independent groups, each the source of a small function _warm_group(): a statement joins
    the group of any earlier statement whose names it uses and of any other statement calling the same loop (each
    loop compiled by one helper only); plain setup lines (no loop used, nothing a loop line made read) go into
    every group. -> [(order key, source)], heaviest known first. Worked out from warm()'s own code (follows it)."""
    import ast
    import inspect
    import textwrap
    import types as _types
    from files import fastloops, loop_marks
    fn = ast.parse(textwrap.dedent(inspect.getsource(fastloops.warm))).body[0]
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    marks = set(vars(loop_marks))
    # (a loop = any function fastloops holds, its own or brought in (midi_scan.walk...), private ones too; the
    # plain module has plain functions here, Numba's marks do nothing in it)
    loops = {n for n, v in vars(fastloops).items()
             if isinstance(v, _types.FunctionType) and n != "warm" and n not in marks}
    info = []
    for s in body:
        nodes = list(ast.walk(s))
        names = {n.id for n in nodes if isinstance(n, ast.Name)}
        stores = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        info.append((names, stores, names & loops))
    parent = list(range(len(body)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    setup, made_at, loop_at = set(), {}, {}
    for i, (names, stores, used) in enumerate(info):
        reads = [made_at[nm] for nm in names - stores if nm in made_at and made_at[nm] not in setup]
        if not used and not reads and not isinstance(body[i], (ast.For, ast.If, ast.While, ast.With, ast.Try)):
            setup.add(i)
        else:
            for j in [made_at[nm] for nm in names if nm in made_at and made_at[nm] not in setup] + \
                     [loop_at[lp] for lp in used if lp in loop_at]:
                parent[root(i)] = root(j)
            for lp in used:
                loop_at.setdefault(lp, i)
        for nm in stores:
            made_at[nm] = i
    groups = {}
    for i in range(len(body)):
        if i not in setup:
            groups.setdefault(root(i), []).append(i)
    out = []
    for idx in groups.values():
        used = set().union(*(info[i][2] for i in idx))
        first = min((WARM_FIRST.index(n) for n in used if n in WARM_FIRST), default=len(WARM_FIRST))
        keep = sorted(set(idx) | setup)
        src = "def _warm_group():\n" + "\n".join(textwrap.indent(ast.unparse(body[i]), "    ") for i in keep)
        out.append(((first, -len(idx)), src))
    out.sort(key=lambda g: g[0])
    return out


def _end_helpers():
    for p in list(_helpers_running):
        try:
            if p.poll() is None:
                p.kill()
        except OSError:
            pass
    _helpers_running.clear()


def parallel_warm(n):
    """warm()'s groups compiled by n helper processes (each fed one group at a time) into the saved-copy folder.
    Whatever goes wrong: nothing raised, the usual warm afterwards makes what's missing."""
    import atexit
    import queue
    import subprocess
    import time
    try:
        groups = _warm_groups()
    except Exception:  # noqa: BLE001 (no source to read, an odd warm(): the usual one-process warm)
        return
    todo = queue.Queue()
    for k in range(len(groups)):
        todo.put(k)
    deadline = time.monotonic() + WARM_MOST_S
    atexit.register(_end_helpers)
    # (OPENBLAS_NUM_THREADS: NumPy's maths library sets aside memory for every core as it loads, ~1 GB a helper on
    # 16 cores, never used: helpers only compile. 8 helpers asked Windows for ~9 GB at once and some died of it)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", OPENBLAS_NUM_THREADS="1")
    env.pop("SPIDERWEB_NUMBA", None)

    def helper():
        try:
            p = subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), "--warm-helper"], env=env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                 cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        except OSError:
            return
        _helpers_running.append(p)
        try:
            while time.monotonic() < deadline:
                try:
                    k = todo.get_nowait()
                except queue.Empty:
                    break
                p.stdin.write("%d\n" % k)
                p.stdin.flush()
                if not p.stdout.readline():  # (the helper ended: its group is left to the usual warm)
                    return
            p.stdin.write("end\n")
            p.stdin.flush()
            p.wait(timeout=max(1.0, deadline - time.monotonic()))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        finally:
            if p.poll() is None:
                p.kill()

    threads = [threading.Thread(target=helper, daemon=True, name="Numba warm helper") for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(1.0, deadline - time.monotonic() + 5))
    _end_helpers()


def _serve_helper():
    """A helper process (parallel_warm): compiles the groups whose numbers come in on stdin, "ok" after each."""
    m = load(warm=False)
    groups = _warm_groups()
    for line in sys.stdin:
        line = line.strip()
        if line == "end" or m is None:
            break
        ns = dict(vars(m))
        try:
            exec(groups[int(line)][1], ns)  # noqa: S102 (our own warm()'s lines, regrouped)
            ns["_warm_group"]()
            print("ok", flush=True)
        except Exception:  # noqa: BLE001 (that group left to the usual warm)
            print("err", flush=True)


def load(warm=True):
    """The Numba-compiled loops, or None (no Numba, the exe, or it fails here: the NumPy code is used). Saved loops
    that fail (a damaged file, can't be written) are thrown away and the loops made again without saving.
    warm=False: nothing made yet (each loop on its first call). warm with nothing fresh saved: helper processes
    compile side by side first (parallel_warm)."""
    if not available():
        return None
    got = sys.modules.get("files.numba_fastloops")
    if got is not None and (not warm or getattr(got, "limit_dsp", None) is not None):
        return got
    try:
        import numba  # noqa: F401
    except Exception:  # noqa: BLE001 (installed but broken: the NumPy code)
        return None
    _drop_stale()
    if warm and _failed_before():  # (Numba couldn't make these loops last time: the NumPy code at once)
        return None
    if warm and got is None and warm_helpers() and _cold():
        try:
            parallel_warm(warm_helpers())
        except Exception:  # noqa: BLE001 (the usual warm makes everything)
            pass
    try:
        m = _compile(True, warm)
        if warm:
            try:
                from files import safefile
                safefile.write_text(_mark_path(), _warm_mark())
            except OSError:
                pass
        return m
    except Exception:  # noqa: BLE001
        first = sys.exc_info()[1]
    from files import errors
    errors.note("compiled loops", "Numba's saved loops failed, made again: " + repr(first)[:200])
    sys.modules.pop("files.numba_fastloops", None)
    _drop_saved()
    for path in (_mark_path(),):  # (nothing saved now: the next start is a first start again)
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        return _compile(False, warm)
    except Exception:  # noqa: BLE001 (Numba can't make them here: remembered until Numba / fastloops change)
        if warm:
            try:
                from files import safefile
                safefile.write_text(_failed_path(), _warm_mark())
            except OSError:
                pass
        raise


def _failed_path():
    return os.path.join(_folder(), "fastloops-failed.txt")


def _failed_before():
    """True when Numba failed to make these very loops (same fastloops.py, Numba, Python) on an earlier start: no
    helpers and no whole retry each start (hunt 2026-11-28); a Numba or Spiderweb update tries again."""
    try:
        with open(_failed_path(), encoding="utf-8") as f:
            return f.read() == _warm_mark()
    except (OSError, ImportError):
        return False


_backup = {}
_backup_lock = threading.Lock()


def backup():
    """For a call our own library refused (user 2026-11-09: never asked; Numba if installed, else the plain twin):
    the Numba module (loops made on their first call), or None. Looked up once."""
    if "m" not in _backup:
        with _backup_lock:
            if "m" not in _backup:
                try:
                    _backup["m"] = load(warm=False)
                except Exception:  # noqa: BLE001 (Numba failing here: the plain twin)
                    _backup["m"] = None
    return _backup["m"]


if __name__ == "__main__" and sys.argv[1:2] == ["--warm-helper"]:  # (a parallel_warm helper process)
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _here]
    sys.path.insert(0, os.path.dirname(_here))  # (scripts/: "from files import ..." as in the program)
    from files import numba_loops as _self
    _self._serve_helper()
