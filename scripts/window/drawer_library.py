"""The drawer's shape library (moved out of drawer.py): built-in shapes plus the user's own in user/shapes/**.json
(sub folders, any depth): names, files, folders, load / save / rename / move, shape files dropped from elsewhere."""

import json
import os
import re
from tkinter import messagebox

from files.lang import tr
from notes.areas import clean_areas
from notes.custom import clean_strokes, join_strokes
from notes.engine import sane
from files.about import USER
from files.safefile import UNREADABLE, write_text

LIBRARY = os.path.join(USER, "shapes")
# a saved shape with the same name replaces one here; deleting that brings these back
BUILT_IN = {
    "Circle": [{"kind": "ellipse", "box": [0, 0, 1, 1]}],
    "Square": [{"kind": "poly", "pts": [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]}],
    "Triangle": [{"kind": "poly", "pts": [[0, 0], [1, 0], [0.5, 1], [0, 0]]}],
}


BAD_CHARS = '<>:"/\\|?*'
NAME_MAX = 100  # keeps the file path under Windows' length limit
DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"{d}{n}" for d in ("COM", "LPT") for n in list(range(1, 10)) + ["¹", "²", "³"])}
# superscript device names too


# ---------------------------------------------------------------- library
# name inside the file; file name swaps refused characters for "_" (user: any character in names); no name inside: file
# name

_names = {}  # file path -> (stamp, name)
# folders are real folders on disk, any depth; a name counts once over the whole library: first file wins (top files,
# then folders A-Z); others are listed as "same" (user 2026-11-24)
FOLDER_DEPTH = 32  # deeper folders are skipped: a loop of links can't hang the scan


def stamp(path):
    """(modified time, size) of a file, or None if it's gone"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _name_in(path, stem):
    """the name a shape file holds (first line; hand-made files read whole), else the file name"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            line = f.readline().strip()
            if line.startswith('{"name": ') and line.endswith(","):
                got = json.loads(line[:-1] + "}")
            elif line.startswith('{"strokes"'):  # older files have no name inside
                return stem
            else:
                f.seek(0)
                got = json.load(f)
        name = clean_name(got["name"]) if isinstance(got, dict) and isinstance(got.get("name"), str) else ""
    except UNREADABLE:
        return stem
    return name or stem


def folder_path(folder):
    """folder path on disk; "" = the library"""
    return os.path.join(LIBRARY, *folder.split("/")) if folder else LIBRARY


def folder_of(path):
    """the library folder a path sits in ("" = top)"""
    rel = os.path.relpath(os.path.dirname(path), LIBRARY)
    return "" if rel in (".", "") else "/".join(rel.split(os.sep))


def _scan():
    """(shapes as [(name, path, folder, stamp)], folders), in scan order"""
    files, folders, seen = [], [], set()
    been = {os.path.normcase(os.path.realpath(LIBRARY))}  # each real folder read once: links back would repeat the work

    def visit(full, rel, depth):
        try:
            with os.scandir(full) as it:
                found = sorted(it, key=lambda e: (e.name.lower(), e.name))
        except OSError:
            return
        subs = []
        for e in found:
            try:
                if e.is_dir():
                    subs.append(e)
                elif e.name.lower().endswith(".json") and e.is_file():
                    st = e.stat()  # from the listing itself: no extra disk read on Windows
                    now = (st.st_mtime_ns, st.st_size)
                    known = _names.get(e.path)
                    if not known or known[0] != now:
                        known = _names[e.path] = (now, _name_in(e.path, e.name[:-5]))
                    seen.add(e.path)
                    files.append((known[1], e.path, rel, now))
            except OSError:
                pass
        for e in subs:
            real = os.path.normcase(os.path.realpath(e.path))
            if real in been:  # links back to a folder already read are skipped
                continue
            been.add(real)
            sub = f"{rel}/{e.name}" if rel else e.name
            folders.append(sub)
            if depth < FOLDER_DEPTH:
                visit(e.path, sub, depth + 1)

    visit(LIBRARY, "", 1)
    if len(_names) > len(seen):
        for gone in [p for p in _names if p not in seen]:
            del _names[gone]
    return files, folders


def _saved():
    """{lower-case name: (name, path)}; first file holding a name wins"""
    out = {}
    for name, path, _, _ in _scan()[0]:
        out.setdefault(name.lower(), (name, path))
    return out


def library_entries():
    """one dict per file: name, path, folder, stamp, same (folder of the file that already holds the name, else None)"""
    first, out = {}, []
    for name, path, folder, now in _scan()[0]:
        key = name.lower()
        same = first[key] if key in first else None
        first.setdefault(key, folder)
        out.append({"name": name, "path": path, "folder": folder, "stamp": now, "same": same})
    return out


def library_folders():
    """every library folder, parents before sub folders, A-Z"""
    return _scan()[1]


def shape_folder(name):
    """folder of the saved shape `name` ("" = top), or None"""
    path = shape_path(name)
    return folder_of(path) if path else None


def saved_names():
    return [n for n, _ in _saved().values()]


def shape_path(name):
    """file of the saved shape `name` (case ignored), or None"""
    got = _saved().get(name.lower())
    return got[1] if got else None


def shape_stamp(name):
    """(file, stamp) of a library shape or ("built-in", name); equal stamps = same drawing"""
    path = shape_path(name)
    return (path, stamp(path)) if path else ("built-in", built_in_name(name))


def built_in_name(name):
    """built-in name for `name` (case ignored), else None"""
    return next((b for b in BUILT_IN if b.lower() == name.lower()), None)


def library_names():
    """built-ins first (user: always on top; a saved shape with that name takes its place), then saved shapes A-Z"""
    names = saved_names()
    by_lower = {n.lower(): n for n in names}
    top = [by_lower.get(b.lower(), b) for b in BUILT_IN]
    return top + sorted((n for n in names if not built_in_name(n)), key=str.lower)


def library_choices():
    """shape dropdowns with folders (user 2026-11-24): (built-ins, loose shapes newest first, [(heading, depth, names)]
    per folder); a second file with a used name is left out"""
    entries = [e for e in library_entries() if e["same"] is None]
    every = library_folders()  # read once: each call scans the disk
    by_lower = {e["name"].lower(): e["name"] for e in entries}
    top = [by_lower.get(b.lower(), b) for b in BUILT_IN]
    newest = lambda es: [e["name"] for e in sorted(es, key=lambda e: (-e["stamp"][0], e["name"].lower()))]
    shapes_in = {}
    for e in entries:
        if not built_in_name(e["name"]):
            shapes_in.setdefault(e["folder"], []).append(e)
    full = {f for f in shapes_in if f}
    for f in list(full):
        while "/" in f:
            f = f.rpartition("/")[0]
            full.add(f)
    groups = []

    def fill(parent, depth):
        subs = [f for f in every if f.rpartition("/")[0] == parent and f in full]
        for f in sorted(subs, key=lambda f: (f.lower(), f)):
            groups.append((f.rpartition("/")[2], depth, newest(shapes_in.get(f, ()))))
            fill(f, depth + 1)
    fill("", 0)
    return top, newest(shapes_in.get("", ())), groups


def placed_strokes(strokes):
    """strokes as placed: hidden layers left out, touching lines joined, no layer data; None if none left"""
    out = [{k: v for k, v in st.items() if k != "layer"} for st in strokes or []
           if not (st.get("layer") or {}).get("hidden")]
    return join_strokes(out) if out else None


def load_drawing(name, layers=False):
    """(strokes, areas) of a library shape; layers=True keeps hidden strokes and layer data (drawer), else
    placed_strokes"""
    strokes, areas = load_layers(name)
    return (strokes if layers else placed_strokes(strokes)), areas


def load_layers(name, path=None):
    """load_drawing as drawn; path: that exact file instead of the one the name finds"""
    path, b = path or shape_path(name), built_in_name(name)
    strokes, areas = None, []
    if path:
        try:
            with open(path, encoding="utf-8-sig") as f:  # read whole, then closed (an open big file blocked moving it)
                text = f.read()
            got = json.loads(text)
            if sane(got):  # Infinity / NaN / huge numbers broke note making (same check as shared drawings)
                strokes, areas = clean_strokes(got.get("strokes")) or None, clean_areas(got.get("areas"))
        except UNREADABLE:
            strokes, areas = None, []
    if strokes is None and b:
        return clean_strokes(BUILT_IN[b]), []
    return strokes, (areas if strokes else [])


def file_stem(name, what="shape"):
    """a name as a file name Windows accepts: refused characters -> "_", no dot or space at the end, device names get a
    suffix"""
    stem = "".join("_" if c in BAD_CHARS or c < " " else c for c in name).strip().rstrip(". ")
    base, dot, rest = stem.partition(".")
    if base.strip().upper() in DEVICES:
        stem = f"{base} ({what}){dot}{rest}"
    return stem or what


def _free_file(where, stem, keep=None):
    """where/stem.json, or "stem (2).json" if taken; keep: this shape's own file, which may stay"""
    path, k = os.path.join(where, stem + ".json"), 2
    while os.path.exists(path) and os.path.normcase(path) != os.path.normcase(keep or ""):
        path, k = os.path.join(where, f"{stem} ({k}).json"), k + 1
    return path


def free_path(name, keep=None, folder=""):
    """a free file for `name` in that folder; keep as in _free_file"""
    return _free_file(folder_path(folder), file_stem(name), keep)


def shape_text(name, strokes, areas=()):
    text = '{"name": ' + json.dumps(name) + ',\n "strokes": [\n  ' + ",\n  ".join(json.dumps(st) for st in strokes)
    text += "\n]"
    if areas:
        text += ',\n "areas": ' + json.dumps([[round(u, 6), round(v, 6), c] for u, v, c in areas])
    return text + "}\n"


def save_shape(name, strokes, areas=(), folder=""):
    """saves over the shape with that name (in its folder), else a new file in `folder`; returns the file"""
    path = shape_path(name)
    if not path:
        path = free_path(name, folder=folder)
        long_check(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_text(path, shape_text(name, strokes, areas))
    return path


def rename_shape(old, new, path=None):
    """renames a saved shape and its file, staying in its folder; path: that exact file. Raises ValueError if
    unreadable, OSError"""
    path = path or shape_path(old)
    strokes, areas = load_layers(old, path)
    if not path or strokes is None:
        raise ValueError(old)
    to = _free_file(os.path.dirname(path), file_stem(new), keep=path)
    long_check(to)
    write_text(to, shape_text(new, strokes, areas))
    if os.path.normcase(to) != os.path.normcase(path):
        os.remove(path)


def move_shape(path, folder):
    """moves a shape file into a library folder; returns its new path. Raises OSError (FileNotFoundError: folder
    gone)"""
    where = folder_path(folder)
    if os.path.normcase(os.path.dirname(path)) == os.path.normcase(where):
        return path
    if not os.path.isdir(where):
        raise FileNotFoundError(where)
    to = _free_file(where, os.path.basename(path)[:-5])
    long_check(to)
    _retried(os.rename, path, to)  # never over an existing file
    return to


IN_USE_RETRY_S = 0.3  # seconds to wait when another program holds the file


def _retried(fn, *args):
    """fn(*args), retried once after IN_USE_RETRY_S when the file is in use"""
    try:
        return fn(*args)
    except PermissionError:
        import time
        time.sleep(IN_USE_RETRY_S)
        return fn(*args)


PATH_MOST = 259  # Windows' path limit (260 with the ending) without long paths on


class PathTooLong(OSError):
    """a new, renamed or moved path would pass Windows' path limit"""

    def __str__(self):
        return tr("drawer.path_too_long")


def long_check(path, inside=0):
    """raises PathTooLong if `path` (+ `inside`, the longest path under it) passes Windows' limit with long paths off"""
    from files import system
    if len(os.path.abspath(path)) + inside > PATH_MOST and not system.long_paths():
        raise PathTooLong(path)


def _inside_most(path):
    """longest path under a folder, relative to the folder (0 if empty or missing)"""
    most = 0
    for root, dirs, files in os.walk(path):
        for f in files + dirs:
            most = max(most, len(os.path.join(root, f)) - len(path))
    return most


# ---------------------------------------------------------------- folders
# folder names are the names on disk: refused characters are refused, not swapped (user 2026-11-24)

def folder_problem(name):
    """None if valid, else the problem: empty / chars (refused or hidden character) / end (dot or space) / device /
    long"""
    if not name.strip():
        return "empty"
    if any(c in BAD_CHARS or c < " " for c in name):
        return "chars"
    if name.rstrip(". ") != name:
        return "end"
    if name.split(".")[0].strip().upper() in DEVICES:
        return "device"
    if len(name) > NAME_MAX:
        return "long"
    return None


def _check_name(name):
    name = name.strip()
    problem = folder_problem(name)
    if problem:
        raise ValueError(problem)
    return name


def make_folder(name, parent=""):
    """creates folder `name` in `parent` ("" = top); returns its folder path. Raises ValueError (problem word),
    FileExistsError, OSError"""
    name = _check_name(name)
    rel = f"{parent}/{name}" if parent else name
    long_check(folder_path(rel))
    os.makedirs(folder_path(parent), exist_ok=True)
    os.mkdir(folder_path(rel))
    return rel


def rename_folder(folder, name):
    """renames a folder in place; returns the new folder. Raises like make_folder"""
    name = _check_name(name)
    parent = folder.rpartition("/")[0]
    rel = f"{parent}/{name}" if parent else name
    src, dst = folder_path(folder), folder_path(rel)
    if os.path.exists(dst) and os.path.normcase(dst) != os.path.normcase(src):
        raise FileExistsError(dst)
    long_check(dst, _inside_most(src))
    _retried(os.rename, src, dst)
    return rel


def move_folder(folder, into):
    """moves a folder and its contents into `into` ("" = top); returns the new folder. Raises ValueError("inside") if
    `into` is inside it"""
    if into == folder or into.startswith(folder + "/"):
        raise ValueError("inside")
    name = folder.rpartition("/")[2]
    if folder.rpartition("/")[0] == into:
        return folder
    rel = f"{into}/{name}" if into else name
    if os.path.exists(folder_path(rel)):
        raise FileExistsError(folder_path(rel))
    long_check(folder_path(rel), _inside_most(folder_path(folder)))
    _retried(os.rename, folder_path(folder), folder_path(rel))
    return rel


def folder_count(folder):
    """(shapes, sub folders) inside a folder, all levels down"""
    files, folders = _scan()
    inside = folder + "/"
    shapes = sum(1 for _, _, f, _ in files if f == folder or f.startswith(inside))
    return shapes, sum(1 for f in folders if f.startswith(inside))


def delete_folder(folder, for_good=False):
    """deletes a folder: to the Recycle Bin (user 2026-11-24), or for_good outright (only after the no-trash warning).
    Returns True = gone; False = no trash here, nothing done; None = cancelled. Raises OSError"""
    from files import system
    path = folder_path(folder)
    if for_good:
        import shutil
        shutil.rmtree(path)
        return True
    return system.to_trash(path)


def free_name(name):
    """`name`, or "name (2)", "name (3)"... if the library (built-ins too) has it"""
    taken = {n.lower() for n in library_names()}
    out, k = name, 2
    while out.lower() in taken:
        out, k = f"{name} ({k})", k + 1
    return out


SHAPE_FILE_MOST = 256 * 2 ** 20  # bytes; bigger files are never read as shapes


def shape_file(path):
    """a shape file from elsewhere: (name, strokes, areas); False = unreadable drawing; None = not a shape file"""
    from files.project import PROJECT_MARKS
    try:
        if os.path.getsize(path) > SHAPE_FILE_MOST:
            return None
        with open(path, "rb") as f:
            # shape files open with "name" or "strokes": checked before the full read
            if not re.match(rb'(\xef\xbb\xbf)?\s*\{\s*"(name|strokes)"', f.read(4096)):
                return None
            f.seek(0)
            raw = f.read()
        got = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(got, dict) or "strokes" not in got or PROJECT_MARKS & got.keys():
        return None
    try:
        strokes = clean_strokes(got["strokes"]) if isinstance(got["strokes"], list) and sane(got) else None
        areas = clean_areas(got.get("areas"))
    except UNREADABLE:
        strokes, areas = None, []
    if not strokes:
        return False
    stem = os.path.splitext(os.path.basename(path))[0]
    name = clean_name(got["name"]) if isinstance(got.get("name"), str) else ""
    return name or clean_name(stem) or tr("drawer.imported_shape"), strokes, areas


def offer_shape_file(app, path):
    """offers a dropped / opened shape file to the library (a taken name gets " (2)"); True = it was one, handled
    here"""
    got = shape_file(path)
    if got is None:
        return False
    if got is False:
        messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.shape_file_broken", file=os.path.basename(path)),
                             parent=app)
        return True
    old, strokes, areas = got
    if not messagebox.askyesno(tr("drawer.spiderweb"), tr("drawer.shape_file_offer", name=old), parent=app):
        return True
    name = free_name(old)
    try:
        save_shape(name, strokes, areas)
    except OSError as e:
        messagebox.showerror(tr("drawer.spiderweb"), tr("drawer.couldn_t_save", e=e), parent=app)
        return True
    if app.drawer is not None:
        app.drawer.refresh_list(select=name)
    else:
        app.refresh_custom_names()
    app.status.config(text=tr("drawer.shape_file_added", name=name) if name == old else
                      tr("drawer.shape_file_added_as", name=name, old=old))
    return True


def clean_name(name):
    """shape name without hidden characters or outer spaces, at most NAME_MAX long; any other character is fine
    (file_stem makes the file name safe)"""
    return "".join(c for c in name if c >= " ").strip()[:NAME_MAX].strip()
