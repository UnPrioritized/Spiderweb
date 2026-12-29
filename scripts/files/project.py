"""Project files: saving / opening projects, the autosave, and writing the MIDI file."""

import copy
import errno
import json
import math
import os
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np

from files.lang import tr, trn
from files.mathexpr import calc
from notes.custom import ALIGNS, ENDS, CUSTOM_DEFAULTS, CUSTOM_FLAGS, FILLS, clean_cycle, notes_shape, unpack_notes
from notes.engine import (CHANNEL_MODES, OWN0, SHAPE_DEFAULTS, SPLITS, auto_count, clean_basics, clean_kept_patterns, clean_shape,
                          channels_of, merges_unmade, one_voice, shape_notes_tracks, slot_port, slot_ports,
                          slot_track_channel, track_ids)
from notes.basics import edge_tick
from notes.hzbass import clean_hz
from notes.loaded import (clean_link, conductor_line, extract_groups, extract_ports, file_tempos, own_hits, retime_for,
                          moved_conductor, same_conductor, tempo_new, tempo_tracks)
from notes.merge import has_colours
from notes.hz_cc import slot_events
from notes.hz_fine import fine_owners, finer_notes, swapped
from notes.passengers import STAY, USUAL, midi_messages, pack_cc, placed, strip_parts, unpack_cc
from notes.mask import as_used, picture_like, slot_rule
from notes.mask import MASK_DEFAULTS, THICKNESS, clean_mask
from notes.nested import clean_nested
from notes.tiles import clean_tiles
from notes.ripples import clean_ripples
from notes.funnel import FUNNEL_DEFAULTS, clean_funnel
from notes.paths import KEYS
from notes.picture import paths_for_file
from notes.polygon import POLYGON_DEFAULTS, clean_polygon
from notes.sliced import pack_wholes, unpack_wholes
from notes.smooth import SMOOTH_DEFAULT, clean_level
from notes.pen import clean_pen
from notes.gliss import clean_gliss, for_new
from notes.tempo import clamp_bpm, clean_tempo, empty as empty_tempo, has_tempo, tempo_text
from notes.meter import DEFAULT as DEFAULT_SIG, clean_sigs, sigs_of
from notes.tempo_file import bar_line, bar_ticks, file_plan, finer_parts, rows_where, sorted_union
from notes.text import TEXT_DEFAULTS, clean_text, rejoin_old, tag_texts
from notes import engine  # 31-EDO: overlaps keep their pitch
from notes import loaded_map  # loaded MIDI's ticks as shown
from window import rebar_edit  # editable time signatures
from files import clipboard, new_project, notes_clip
from files.domino_clip import (DOMINO_STARTS, GATE_MAX, LONGEST, MOST_NOTES, clip_data, clip_span, cut_gates, dms_data,
                               conductor_clip, dms_path, get_from_clipboard, put_on_clipboard, read_notes,
                               tempo_items)
from files.own_tracks import ID_MOST, part_key, clean_file_gone, clean_file_order, clean_file_props, clean_file_tracks, clean_own_tracks, new_id
from files.midi_out import (MAX_DELTA, MAX_TRACKS, PPQ_WARN, long_silences, note_inserts, note_tracks, own_events,
                            track_slots, write_midi)
from files.own_tracks import FILE0
from files.playback import OLD_NAMES, keep_saved
from files.about import BUILD, HERE, USER, VERSION
from files.errors import write_log
from files.midi_copy import Added, Retime
from files.midi_read import M_CUT, M_RMID, Cancelled, FileChanged, MidiError
from files.safefile import write_bytes
from files import recent
from files.recent import file_stamp
from files.settings import SPACE_BARS, SPACE_KEYS, old_keep_colours, save_app_settings, with_app_settings
from files.snap import clean_snap
from files.unzip import allowance
from files.update_check import version_tuple
from window.big_ask import ask as ask_big, ask_drums, trouble as big_trouble
from window.tempo_pane import ask_domino
from roll.roll_draw import GHOST_FADE, STACK_MODES

AUTOSAVE = os.path.join(USER, "autosave.json")
# the autosave's new name after a rename by the starter (user 2026-11-27); load_autosave reads it once, then deletes it
SET_ASIDE = os.path.join(USER, "set-aside.txt")
AFTER_STOP_S = 4.0  # quick Stop then Play stays smooth
OUTPUT_DIR = os.path.join(HERE, "output")


def domino_sigs(sigs, first, ppq):
    """Time signatures a Domino conductor copy keeps from tick first on; key signatures dropped (user 2026-11-06: none
    left out unexpectedly). The one in force at first only when first is on a bar line: mid-bar, Domino would shift
    every later bar line."""
    if bar_line(sigs, first, ppq) == first:
        return sigs
    return rows_where(sigs, above=first)  # keeps a big Rows table as one piece


def backup_path(autosave):
    """autosave.json -> autosave-backup.json (a normal project file)."""
    return os.path.splitext(autosave)[0] + "-backup.json"


PROJECT_EXT = ".spwb"  # gzip-packed JSON; old projects and the autosave stay plain .json
PACKED = b"\x1f\x8b"  # a packed file's first bytes (gzip magic), whatever its name
MOST_UNPACKED = 1 << 30  # size cap on unpacked data of files that don't look like ours; our own projects have no cap
PROJECT_MARKS = {"shapes", "version", "app_version"}  # a JSON file with none of these keys is not a project
HEAD = 1 << 16


def is_packed_name(path):
    return os.path.splitext(path)[1].lower() == PROJECT_EXT


def as_packed_name(path):
    """Save as suggestion: an old .json project name becomes .spwb (user 2026-10-29: Ctrl+S keeps the .json)."""
    stem, ext = os.path.splitext(path)
    return stem + PROJECT_EXT if ext.lower() == ".json" else path


def unpack(raw):
    """Packed bytes -> text bytes; ValueError if damaged or too big."""
    import zlib
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        head = d.decompress(raw, HEAD)
        ours = head.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"{") and (b'"app_version"' in head
                                                                         or b'"version"' in head)
        out = head + (d.decompress(d.unconsumed_tail) if ours else d.decompress(d.unconsumed_tail, MOST_UNPACKED + 1))
    except zlib.error:
        raise ValueError(tr("project.packed_damaged")) from None
    if not ours and len(out) > MOST_UNPACKED:
        raise ValueError(tr("project.packed_too_big"))
    if not d.eof:
        raise ValueError(tr("project.packed_damaged"))
    return out


def read_project(path):
    """Project file -> (data, text size); packed or plain, BOM skipped."""
    with open(path, "rb") as f:
        packed = f.read(2) == PACKED
    try:
        if not packed:  # plain files: read as text, no extra copy in memory
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
        else:
            with open(path, "rb") as f:
                raw = unpack(f.read())
            text = raw.decode("utf-8-sig")
            del raw  # free the bytes before parsing JSON: big projects
    except UnicodeDecodeError:
        raise ValueError(tr("project.not_a_spiderweb_project")) from None
    size = len(text)
    try:
        data = json.loads(text)
    except RecursionError:  # nesting past Python's limit: not a project
        raise ValueError(tr("project.not_a_spiderweb_project")) from None
    del text
    if not isinstance(data, dict):
        raise ValueError(tr("project.not_a_spiderweb_project"))
    return data, size


def read_json(path):
    return read_project(path)[0]


def open_types():
    return [(tr("project.spiderweb_project"), "*" + PROJECT_EXT + " *.json"), (tr("project.all_files"), "*.*")]


def save_types():
    return [(tr("project.spiderweb_project"), "*" + PROJECT_EXT), (tr("project.spiderweb_project_plain"), "*.json")]


def keep_aside(path, name, move=False):
    """Copy (or move) of a file as name-date-time.json beside it, never overwriting; returns the new path."""
    stamp, n = time.strftime(f"{name}-%Y%m%d-%H%M%S"), 1
    kept = os.path.join(os.path.dirname(path), stamp + ".json")
    while os.path.exists(kept):
        n += 1
        kept = os.path.join(os.path.dirname(path), f"{stamp}-{n}.json")
    if move:
        os.replace(path, kept)
    else:
        with open(path, "rb") as f:
            write_bytes(kept, f.read())
    return kept


CLOSE_WAIT_S = 10  # seconds closing waits for a file still being written


def couldnt_save(e):
    """Plain reason when common, then Windows' own message."""
    win = getattr(e, "winerror", None)
    if isinstance(e, PermissionError):
        why = "project.save_locked"
    elif win in (123, 161, 267) or e.errno == errno.EINVAL:
        why = "project.save_bad_name"
    elif win in (39, 112) or e.errno == errno.ENOSPC:
        why = "project.save_disk_full"
    elif win in (3, 15, 21) or isinstance(e, FileNotFoundError):
        why = "project.save_no_folder"
    else:
        return tr("project.couldn_t_save", e=e)
    text = tr("project.couldn_t_save_why", why=tr(why), e=e)
    # a failed direct copy leaves the .tmp beside the file: said, so its space isn't lost unseen
    kept = (e.filename or "") + ".tmp" if isinstance(getattr(e, "filename", None), str) else ""
    if kept and os.path.isfile(kept):
        text += tr("project.save_kept_tmp", name=os.path.basename(kept))
    return text


def output_path(typed):
    """Output box text -> full .mid path; empty or a folder gives spiderweb.mid; relative names count from the output
    folder."""
    path = typed.strip() or "spiderweb.mid"
    if not os.path.isabs(path):
        path = os.path.join(OUTPUT_DIR, path)
    if path.endswith(("/", "\\")) or os.path.isdir(path):
        path = os.path.join(path, "spiderweb.mid")
    path = os.path.normpath(path)
    return path if path.lower().endswith((".mid", ".midi")) else path + ".mid"


DEFAULT_OUT_NAMES = ("spiderweb.mid", "spiderweb")


def project_stem(project):
    """Project file name without .spwb / .json, or ''."""
    return os.path.splitext(os.path.basename(project or ""))[0]


def own_out_names(old_project=None):
    """Output names counted as untouched: spiderweb.mid, and the old project's export names (user took A,
    2026-11-30)."""
    names = set(DEFAULT_OUT_NAMES)
    stem = project_stem(old_project).lower()
    if stem:
        names.update((stem + ".mid", stem + MIDI_SAME))
    return names


MIDI_SAME = " (spiderweb).mid"  # suffix for an export named like the loaded MIDI


def named_output(typed, project, old_project=None, loaded=None):
    """Output box text named after the project (user 2026-11-30; only while untouched), or None to leave it. Keeps the
    box's folder and form; never a full path (a shared project would carry this PC's folders). No disk access: a dropped
    network folder would hang the window."""
    stem = project_stem(project)
    if not stem or stem.lower() in DEFAULT_OUT_NAMES:
        return None
    t = typed.strip()
    if not t or t.endswith(("/", "\\")):
        base = t
    else:
        name = os.path.basename(t.replace("\\", "/"))
        if name.lower() not in own_out_names(old_project):
            return None
        base = t[:len(t) - len(name)]
    out = base + stem + ".mid"
    if loaded and same_file(out, loaded):
        out = base + stem + " (Spiderweb).mid"
    return None if out == t else out


def same_file(typed, path):
    """Whether the Output box text names this file path, without touching the disk."""
    full = typed if os.path.isabs(typed) else os.path.join(OUTPUT_DIR, typed)
    return os.path.normcase(os.path.normpath(full)) == os.path.normcase(os.path.normpath(path))


def unnamed_output(typed, project):
    """Output box text back to spiderweb.mid in its folder when named after the project."""
    t = typed.strip()
    name = os.path.basename(t.replace("\\", "/"))
    stem = project_stem(project).lower()
    if stem and name.lower() in (stem + ".mid", stem + MIDI_SAME):
        return t[:len(t) - len(name)] + "spiderweb.mid"
    return typed


def short_num(x):
    """Float -> int when whole, else unchanged (never rounded: rounding changed notes on reopen)."""
    if not isinstance(x, float):
        return x
    return int(x) if x.is_integer() and abs(x) < 2 ** 53 else x


def short_env(env):
    """Envelope list for saving: numbers via short_num; a jump's two points stay apart."""
    out = []
    for u, v in env:
        su = short_num(u)
        if out and su == out[-1][0] and u != prev:
            su = u
        out.append([su, short_num(v)])  # exact: 4 decimals moved a note on reopen
        prev = u
    return out


def short_stroke(st):
    if st["kind"] == "ellipse":
        return dict(st, box=[short_num(a) for a in st["box"]])
    return dict(st, pts=[[short_num(a) for a in p] for p in st["pts"]])  # curves keep their corners / symmetry


def short_tumour(tm):
    return {a: {g: [[short_num(x) for x in p] for p in pts] for g, pts in b.items()} if a == "graphs"
            else short_num(b) for a, b in tm.items()}


def short_shape(sh):
    def short(k, v):
        if k == "vel_env":
            return short_env(v)
        if k in ("cut", "colour_cut"):  # a cut piece's memory, shortened as on load
            return {a: {n: short(n, x) for n, x in b.items()} if a in ("was", "vel", "gate") and b else b
                    for a, b in v.items()}
        if k == "pts":
            return [[short_num(a) for a in p] for p in v]
        if k == "strokes":
            return [short_stroke(st) for st in v]
        if k == "starts":
            return [{"line": st.get("line", 0), "at": short_num(st["at"]),
                     "ends": [c and dict(c, pts=[[short_num(a) for a in uf] for uf in c["pts"]]) for c in st["ends"]]}
                    for st in v]
        if k in ("merge", "unmerge"):
            return unnoted(v)
        if k == "tumour":
            return short_tumour(v)
        if k == "tumours":
            return [short_tumour(t) if t else None for t in v]
        if k in ("pattern", "shape"):
            return {a: {n: short_num(x) for n, x in b.items()} if a == "vars" else short_num(b) for a, b in v.items()}
        if k == "polygon":
            return {a: short("pattern", b) if a == "pattern" else short_num(b) for a, b in v.items()}
        if k == "text":
            return {a: [short_num(x) for x in b] if a == "bbox" else short_num(b) for a, b in v.items()}
        return short_num(v) if k in ("gate", "gate0", "gate1", "k") else v
    def unnoted(m):  # merge parts' notes left out too, made again on load (user 2026-11-18: merging again and again
        # saved every earlier one's notes)
        if not isinstance(m, dict) or not isinstance(m.get("parts"), list):
            return m
        return dict(m, parts=[{k: unnoted(v) if k in ("merge", "unmerge") else v for k, v in p.items()
                               if not (k == "notes" and isinstance(p.get("merge"), dict))} if isinstance(p, dict)
                              else p for p in m["parts"]])
    # a Gate-sensitive merge's notes come back from its recipe on load
    return json.dumps({k: short(k, v) for k, v in sh.items() if not (k == "notes" and "merge" in sh)})


def slot_lanes(notes, use10):
    """Notes' channel x 256 + key, as exported."""
    slots = notes[:, 4]
    if not len(slots):
        return slots.copy()
    us = np.unique(slots)
    chans = np.array([slot_track_channel(int(k), use10)[1] for k in us.tolist()], np.int64)
    return chans[np.searchsorted(us, slots)] * 256 + notes[:, 2]


def same_rows(a, b):
    """Bool per row of a: is it also a row of b (n x 3 integers)."""
    if not len(a) or not len(b):
        return np.zeros(len(a), bool)
    v = lambda x: np.ascontiguousarray(x, np.int64).view(np.dtype((np.void, 24))).ravel()
    return np.isin(v(a), v(b))


LAZY_FROM = 1 << 20  # lazy moves start at this many notes, when the tracks hold enough each
LAZY_PER_TRACK = 32  # average notes per track that lazy moving needs
# below these moving all at once is quicker; at 4 M+ notes always lazy


def _track_count(slots):
    """Distinct track count: automatic slots counted with bincount (np.unique is slow on millions), hand-made ones (OWN0
    and up) with np.unique."""
    slots = np.asarray(slots, np.int64)
    own = slots >= OWN0
    auto = slots[~own]
    n = int(np.count_nonzero(np.bincount(auto))) if len(auto) else 0
    return n + (len(np.unique(slots[own])) if own.any() else 0)


def timed_ticks(plan, notes, cc):
    """Notes and CCs moved to the file's ticks by file_plan's map."""
    moved = notes.copy()
    moved[:, 0], moved[:, 1] = plan["map"](notes[:, 0]), plan["map"](notes[:, 1])
    return moved, {s: [(t, *m[1:]) for t, m in zip(plan["map"]([m[0] for m in ms]).tolist(), ms)]
                   for s, ms in cc.items()}


def project_json(data):
    """Project as JSON: one line per setting and one per shape."""
    lines = []
    for k, v in data.items():
        if k == "shapes":
            v, wholes = pack_wholes(v)  # sliced pieces share one copy of their shape
            body = ",\n  ".join(short_shape(sh) for sh in v)
            lines.append(f'"shapes": [\n  {body}\n ]' if v else '"shapes": []')
            if wholes:
                lines.append('"wholes": [\n  ' + ",\n  ".join(short_shape(w) for w in wholes) + "\n ]")
        elif k == "tempo":  # tempo's text comes in pieces, not one long line
            lines.append(f"{json.dumps(k)}: {tempo_text(v)}")
        else:
            if isinstance(v, dict):
                v = {a: short_num(b) for a, b in v.items()}  # numbers exact, as for shapes
            lines.append(f"{json.dumps(k)}: {json.dumps(v)}")
    return "{\n " + ",\n ".join(lines) + "\n}\n"


class ProjectFiles:
    """Mixed into App."""

    writes_inline = False  # tests set it: writes then happen on the calling thread

    def project_data(self):
        link = self.loaded.link() if self.loaded is not None else self.midi_link
        return {
            # file format 3 with a loaded MIDI's link, else 2; the Spiderweb version that saved it
            "version": 3 if link else 2, "app_version": VERSION, **({"build": BUILD} if BUILD else {}),
            **({"loaded": dict(link)} if link else {}),
            "ppq": self.pvar["ppq"].get(), "bpm": self.pvar["bpm"].get(),
            "output": self.pvar["output"].get(), "channel_mode": self.channel_mode.get(), "channel_split": self.channel_split,
            "use_ch10": bool(self.use_ch10.get()), "ch10_order": bool(self.ch10_order.get()), "new_rounds": bool(self.new_rounds.get()), "keep_colours": bool(self.keep_colours.get()), "pad_rounds": bool(self.pad_rounds.get()),"keys": self.keys, "edo31": bool(self.edo31.get()), "edo31_audio": bool(self.edo31_audio.get()), "edo31_loaded": bool(self.edo31_loaded.get()), "edo31_lanes": bool(self.edo31_lanes.get()),
            # overlap-fixing flags: saved only when on (user 2026-11-06)
            **{k: True for k, v in (("single_split", self.single_split), ("multi_cut", self.multi_cut),
                                    ("multi_later", self.multi_later), ("multi_stretch", self.multi_stretch))
               if v.get()},
            "domino_start": self.domino_start(),
            "snap": self.snap.get(), "defaults": self.defaults,
            "custom_defaults": dict(self.custom_defaults, shape=self.custom_shape),
            "hz_defaults": self.hz_defaults, "hz_snap": self.hz_snap.get(),
            "hz_line": bool(self.hz_line.get()),
            "hz_fx": bool(self.hz_fx.get()), "hz_layers": bool(self.hz_layers.get()),
            "hz_loud": bool(self.hz_loud.get()),
            "funnel_defaults": self.funnel_defaults, "text_defaults": self.text_defaults,
            "polygon_defaults": self.polygon_defaults,
            "free_smooth": self.free_smooth, "free_pen": self.free_pen,  # Thickness is never saved: 1 at every start
            # (user)
            "gliss_defaults": self.gliss_defaults,
            # tempo saved only when not the default
            **({"tempo": self.tempo} if self.tempo != empty_tempo() else {}),
            **({"own_tracks": self.own_tracks} if self.own_tracks else {}),
            **({"own_next": self.own_next} if self.own_next else {}),
            **({"start_track": True} if self.start_track else {}),  # keeps a new project's empty Track 1
            **({"deleted": self.deleted} if self.deleted else {}),  # deleted loaded notes' boxes
            **({"file_order": self.file_order} if self.file_order else {}),  # loaded tracks' order as dragged
            **({"file_gone": self.file_gone} if self.file_gone else {}),  # loaded tracks removed
            **({"file_props": {str(n): v for n, v in self.file_props.items()}} if self.file_props else {}),
            **({"loaded_map": self.loaded_map} if self.loaded_map else {}),  # loaded MIDI's ticks as shown: time
            # signatures
            **({"rebar": rebar_edit.saved(self)} if rebar_edit.saved(self) else {}),  # editable time signatures
            # loaded tracks shapes go on: their name and channel, for opening without the MIDI
            **({"file_tracks": {str(n): self.file_tracks()[n] for n in self.file_into()}} if self.file_into() else {}),
            "shapes": self.shapes, "view": self.roll.view_state(), "playhead": self.playhead,
        }

    def load_file(self, path, quiet=False, text=None, mine=True):
        """Opens a project; a bad file changes nothing; the broken pieces are reported. An error while its notes are
        made puts the old project back (user 2026-10-20: no shape stuck failing at every redraw). text: the project's
        text, not the file; mine=False keeps the user's tool settings."""
        from notes.recolour import forget_kept
        forget_kept()  # quick Stir changes' kept work
        from notes.hzbass import forget_grids
        forget_grids()
        self.load_notes = []
        try:
            data, size = read_project(path) if text is None else (json.loads(text), len(text))
            if not isinstance(data.get("shapes", []), list) or not PROJECT_MARKS & data.keys():  # shape files,
            # palettes...
                raise ValueError(tr("project.not_a_spiderweb_project"))
        except (OSError, ValueError) as e:
            if not quiet:
                messagebox.showerror(tr("project.spiderweb"), tr("project.couldn_t_open_project", e=e))
            return False
        except MemoryError:
            if not quiet:
                messagebox.showerror(tr("project.spiderweb"), tr("big_ask.out_of_memory"))
            return False
        wholes = data["wholes"] if isinstance(data.get("wholes"), list) else []

        cc_lost = [0]  # pasted notes whose CCs couldn't be read: counted and reported

        def read():
            out = []
            cc_lost[0] = 0
            with allowance(size):  # pasted notes that unpack far bigger than the file are left out
                for raw in data.get("shapes", []):
                    try:
                        sh = clean_shape(unpack_wholes(raw, wholes)) if isinstance(raw, dict) else None
                    except Exception:  # damaged or unknown-format shape: left out
                        sh = None
                    if sh:
                        out.append(sh)
                        cc_lost[0] += isinstance(raw.get("cc"), str) and "cc" not in sh
            return out
        try:
            with merges_unmade():  # merged shapes' notes wait until the count is OK'd
                shapes = read()
            if not quiet and not self.fits_memory(shapes, data.get("ppq")):
                return False
            if any("merge" in sh for sh in shapes):
                shapes = read()
        except MemoryError:
            if not quiet:
                messagebox.showerror(tr("project.spiderweb"), tr("big_ask.out_of_memory"))
            return False
        folder = os.path.dirname(os.path.abspath(path)) if path else HERE
        shapes = paths_for_file(shapes, folder, False)  # picture files, from the project's folder
        made = version_tuple(data.get("app_version")) if isinstance(data.get("app_version"), str) else None
        newer = made and made > version_tuple(VERSION) or type(data.get("version")) is int and data["version"] > 3
        if newer:  # what that newer version added is left out
            self.load_notes.append(tr("project.made_by_a_newer_spiderweb", made=data.get("app_version") or "?",
                                      VERSION=VERSION))
        lost = len(data.get("shapes", [])) - len(shapes)
        if lost:
            self.load_notes.append(trn("project.shapes_left_out", lost, n=lost))
        if cc_lost[0]:
            self.load_notes.append(trn("project.cc_lost", cc_lost[0], n=cc_lost[0]))
        self.load_lost = bool(newer or lost or cc_lost[0])  # the autosave is kept aside when something was lost

        def get(fn):  # one setting: None if broken
            try:
                return fn()
            except Exception:
                return None

        def text(key):  # text setting; other types count as missing
            return data[key] if isinstance(data.get(key), str) else None

        def table(key):
            return data[key] if isinstance(data.get(key), dict) else {}

        boxes = {key: str(data[key]) for key in ("ppq",) if isinstance(data.get(key), (int, float, str))
                 and not isinstance(data[key], bool)}
        boxes["bpm"] = "120"  # no BPM box (user 2026-10-23): before the first tempo point it is 120
        old_bpm = get(lambda: calc(str(data["bpm"]))) if isinstance(data.get("bpm"), (int, float, str)) else None
        out = text("output")
        if out is not None and out.strip():
            folder = os.path.dirname(output_path(out))  # folder as Export reads it (not Spiderweb's start folder)
            if not os.path.isdir(folder) and os.path.normcase(folder) != os.path.normcase(os.path.abspath(OUTPUT_DIR)):
                # folder gone (made on another PC): the output folder, same name
                out = os.path.join(OUTPUT_DIR, os.path.basename(out) or "spiderweb.mid")
                self.load_notes.append(tr("project.output_folder_missing", folder=folder, path=out))
        if out is not None:
            boxes["output"] = out
        defaults = clean_basics(table("defaults"))
        cycle = get(lambda: clean_cycle(table("defaults").get("cycle")))
        if cycle:  # Colours for new shapes (custom.py)
            defaults["cycle"] = cycle
        mode = text("channel_mode") or ("auto" if data.get("auto_channels") else "single")
        split = text("channel_split")
        starts = [v for v, _ in DOMINO_STARTS]
        start = text("domino_start")
        keys = table("hz_defaults")
        hz_keys = ({"lo": keys["lo"], "hi": keys["hi"]} if all(type(keys.get(k)) is int for k in ("lo", "hi"))
                   and 0 <= keys["lo"] <= keys["hi"] <= 255 else None)
        custom = get(lambda: self.read_custom_defaults(table("custom_defaults")))
        funnel = get(lambda: {k: v for k, v in clean_funnel(table("funnel_defaults")).items()
                              if k in FUNNEL_DEFAULTS or k in ("range", "range_kept")}
                     if table("funnel_defaults") else None)
        tx = get(lambda: clean_text(dict(table("text_defaults"), bbox=[0, 0, 1, 1])) if table("text_defaults") else None)
        pg = get(lambda: clean_polygon(data.get("polygon_defaults")))
        playhead = get(lambda: float(data.get("playhead", 0)))
        tempo = clean_tempo(data.get("tempo"))
        if not isinstance(table("tempo").get("sigs"), list):  # older files: beats per bar becomes the time signature
            tempo["sigs"] = clean_sigs(None, beats=get(lambda: int(float(data.get("beats", 4)))))
        if (isinstance(old_bpm, (int, float)) and 4 <= old_bpm <= 100000 and old_bpm != 120
                and not (tempo["points"] and tempo["points"][0][0] <= 1e-9)):
            # an old BPM value becomes a tempo point on beat 0 (user 2026-10-23: it plays as it did)
            tempo["points"].insert(0, [0.0, clamp_bpm(float(old_bpm)), "hold", "", "lin", False, [0.5, 0.5]])
        link = clean_link(data.get("loaded"))  # the loaded MIDI's link; find_loaded loads it after this
        own = clean_own_tracks(data.get("own_tracks"))

        was = project_json(self.project_data()), self.undo_stack[:], self.redo_stack[:], self._redo_kept
        was_loaded = self.loaded
        self._opening = True  # box sets would remake the notes: done once, at the end
        try:
            for key, value in boxes.items():
                self.pvar[key].set(value)
        finally:
            self._opening = False
        self.channel_mode.set(mode if mode in CHANNEL_MODES else "single")
        self.use_ch10.set(data.get("use_ch10") is True)
        self.ch10_order.set(data.get("ch10_order") is True)
        self.new_rounds.set(data.get("new_rounds") is True)
        keep = data.get("keep_colours")  # missing (1.8.3 or older): old_keep_colours()
        self.keep_colours.set(keep if isinstance(keep, bool) else old_keep_colours())
        self.pad_rounds.set(data.get("pad_rounds") is not False)
        for k in ("single_split", "multi_cut", "multi_later", "multi_stretch"):
            getattr(self, k).set(data.get(k) is True)
        self.keys_var.set(str(KEYS[1] if data.get("keys") == KEYS[1] else KEYS[0]))
        self.edo31.set(data.get("edo31") is True)
        self.edo31_audio.set(data.get("edo31_audio") is True)
        self.edo31_loaded.set(data.get("edo31_loaded") is True)
        self.edo31_lanes.set(data.get("edo31_lanes") is not False)  # default on when missing
        self.split_box.current(SPLITS.index(split) if split in SPLITS else 0)
        self.sync_channels_fold()
        if start in starts:
            self.domino_box.current(starts.index(start))
        if mine:  # the file's working setup (tools, Snap, Hz view) is applied; Open skips it (user 2026-11-18)
            self.put_working_setup(data, defaults, hz_keys, custom, funnel, tx, pg, get)
        self.roll.cancel_draft()
        self.roll.drop_lasso()  # a waiting lasso would cut the new project
        self.shapes = shapes
        self.stop_loaded()  # a playing MIDI stops; shapes play on
        self.drop_read_ahead()  # stop and release the read-ahead
        self.loaded = None  # attach_midi sets a new one after this
        self.ahead_play.mark_dirty()  # rendered-ahead sound of the old MIDI goes too
        self.midi_link = link
        self.midi_missing = False  # reset: "not found" shows only after a new try fails
        self.drop_finding()
        self.roll.forget_loaded()
        self.tempo = tempo
        self.own_tracks = own
        self.start_track = data.get("start_track") is True  # older projects: tracks as they were
        self.file_saved = clean_file_tracks(data.get("file_tracks"))
        self.deleted = extract_groups(data.get("deleted"))
        self.file_order = clean_file_order(data.get("file_order"))
        self.file_gone = clean_file_gone(data.get("file_gone"))
        self.file_props = clean_file_props(data.get("file_props"))
        self.loaded_map = loaded_map.clean(data.get("loaded_map"))
        self.rebar = rebar_edit.loaded(data.get("rebar"), self.shapes)
        # rebar / loaded map saved only when not empty; empty on read = damaged: reported
        for raw, kept, key in ((data.get("rebar"), self.rebar.changes, "project.rebar_lost"),
                               (data.get("loaded_map"), self.loaded_map, "project.loaded_map_lost")):
            if raw and not kept:
                self.load_notes.append(tr(key))
                self.load_lost = True
        nxt =data.get("own_next")  # ids never reused in a project (new_id)
        self.own_next = new_id(own, nxt if type(nxt) is int and 0 <= nxt < ID_MOST else 0)
        if not quiet:  # new project token: old copies aren't pasted onto these tracks
            self.project_token = os.urandom(8).hex()
        # autosave only: its project file and unsaved flag
        self._file_extra = (data.get("project_file"), data.get("unsaved"))
        if hasattr(self, "tempo_pane"):  # old Select box and picks go
            self.tempo_pane.forget()
        self.tempo_changed()
        self.stop_play()
        self.playhead = max(0.0, playhead) if playhead is not None and math.isfinite(playhead) else 0.0
        self.sel = None
        self.sels = set()
        if getattr(self, "colour_edit", None) is not None:  # a colour step being edited is dropped
            self.colour_edit = None
            self.props_edit_ended()
            self.after_idle(self.sync_edit_lines)
        self.roll.box_kept = None  # also an empty Select box and ruler band
        self.parts = set()
        self.stroke = self.ripple_pick = None
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._redo_kept = None
        self.forget_pool()
        if hasattr(self, "roll"):  # no Warp point stays picked
            self.roll.warp_drop_pick()
        if not quiet and hasattr(self, "track_list"):  # a new song: every track heard and shown
            self.track_list.forget()
        # old texts: Arabic / Hindi letters joined (user 2026-11-12)
        rejoin_old(self.shapes, self.notes_of, self.ppq)
        tag_texts(self.shapes)  # stroke fingerprints: keys fast from the first edit
        try:
            self.on_project_change()
        except Exception as e:  # notes failed: the old project comes back, undo too
            notes = self.load_notes
            self.load_file(path, quiet=True, text=was[0])
            self.undo_stack[:], self.redo_stack[:], self._redo_kept = was[1:]
            self.loaded = was_loaded  # old MIDI back too
            self.load_notes = notes
            self.sync_history()
            if not isinstance(e, MemoryError):
                raise
            if not quiet:
                messagebox.showerror(tr("project.spiderweb"), tr("big_ask.out_of_memory"))
            return False
        self.roll.set_view(data.get("view"))  # after on_project_change: view kept on this project's keys
        self.show_colour_limit()  # updates "Use channel 10" in the drawer and Image window
        if hasattr(self, "free_closed_project"):  # old project's devices and MIDI memory freed
            self.free_closed_project(was_loaded is not None)
        return True

    def put_working_setup(self, data, defaults, hz_keys, custom, funnel, tx, pg, get):
        """data: the saved tool settings (autosave, put_back, Load MIDI only; an opened project file keeps the
        user's)."""
        if "snap" in data:
            self.snap.set(clean_snap(data["snap"]))
        if "hz_snap" in data:
            self.hz_snap.set(clean_snap(data["hz_snap"]))
        self.hz_line.set(data.get("hz_line") is not False)
        self.hz_fx.set(data.get("hz_fx") is True)
        self.hz_layers.set(data.get("hz_layers") is True)
        self.hz_loud.set(data.get("hz_loud") is True)
        self.defaults = defaults
        if hz_keys:
            self.hz_defaults = hz_keys
        if custom:
            self.custom_defaults.clear()
            self.custom_defaults.update(custom[0])
            self.custom_shape = custom[1]
        if funnel:
            self.funnel_defaults = funnel
        if tx:
            self.text_defaults = {k: tx[k] for k in TEXT_DEFAULTS}
        self.free_smooth = get(lambda: clean_level(data.get("free_smooth", SMOOTH_DEFAULT))) or SMOOTH_DEFAULT
        self.free_pen = clean_pen(data.get("free_pen")) or {}
        self.gliss_defaults = for_new(clean_gliss(data.get("gliss_defaults")))
        if pg:
            self.polygon_defaults = {k: pg[k] for k in POLYGON_DEFAULTS}

    def read_custom_defaults(self, custom):
        """custom: saved custom defaults -> (new custom_defaults, shape name); a broken value keeps what is there."""
        out, name = dict(self.custom_defaults), self.custom_shape
        if custom.get("fill") in FILLS:
            out["fill"] = custom["fill"]
        if custom.get("align") in ALIGNS:
            out["align"] = custom["align"]
        if custom.get("ends") in ENDS:
            out["ends"] = custom["ends"]
        for key in CUSTOM_FLAGS:
            out[key] = bool(custom.get(key))
        try:
            gate = float(custom.get("gate", CUSTOM_DEFAULTS["gate"]))
            if math.isfinite(gate):
                out["gate"] = max(1e-6, gate)
        except (TypeError, ValueError):
            pass
        out.pop("edge", None)
        try:  # edge: the smallest outline gate (custom.grow_inward)
            edge = float(custom.get("edge") or 0)
            if math.isfinite(edge) and edge > 0:
                out["edge"] = edge
        except (TypeError, ValueError):
            pass
        out.pop("edge_mode", None)
        if custom.get("edge_mode") == "sideways":
            out["edge_mode"] = "sideways"
        out.pop("nested", None)
        nested = clean_nested(custom.get("nested"))
        if nested and out["fill"] in ("fill", "spam"):
            nested.pop("at", None)
            out["nested"] = nested
        out.pop("tiles", None)
        tiles = clean_tiles(custom.get("tiles"))
        if tiles and not nested and out["fill"] in ("fill", "spam"):
            tiles.pop("at", None)
            out["tiles"] = tiles
        out.pop("ripples", None)
        ripples = clean_ripples(custom.get("ripples"))
        if ripples and not nested and not tiles and out["fill"] in ("fill", "spam"):
            ripples.pop("at", None)
            ripples.pop("turns", None)
            out["ripples"] = ripples
        out.pop("patterns_kept", None)
        kept = clean_kept_patterns(custom.get("patterns_kept"))  # patterns switched off: their settings kept
        kept.get("ripples", {}).pop("turns", None)
        if kept:
            out["patterns_kept"] = kept
        out.pop("hz", None)
        if clean_hz(custom.get("hz")):
            out["hz"] = clean_hz(custom["hz"])
        out.pop("before_hz", None)
        was = custom.get("before_hz")  # older versions gave new spam shapes the Hz bass tool's gate: theirs back
        try:
            gate = float(was["gate"]) if isinstance(was, dict) and out.get("hz") else math.nan
            if math.isfinite(gate):
                out["gate"] = max(1e-6, gate)
        except (KeyError, TypeError, ValueError):
            pass
        if isinstance(custom.get("shape"), str) and custom["shape"]:
            name = custom["shape"]
        return out, name

    def tell_load_notes(self, intro="", outro=""):
        """Warning box with load_file's notes (none when there are none)."""
        if self.load_notes:
            messagebox.showwarning(tr("project.spiderweb"), intro + "\n\n".join(self.load_notes) + outro,
                                   parent=self)

    def write_json(self, path, window=False, midi=None, data=None):
        """data: project_data() taken earlier (Save a Copy for Sharing); else taken now."""
        write_bytes(path, self.make_json(path, window, midi, data))

    def make_json(self, path, window=False, midi=None, data=None):
        """Returns the file's bytes; runs on the window's thread (it reads the window), so the write can go to a
        helper."""
        data = self.project_data() if data is None else data
        if window:  # only the autosave keeps the window state
            data["window"] = {"geometry": self._normal_geometry or self.wm_geometry(),
                              "maximized": self.wm_state() == "zoomed",
                              "velocity": self.show_velocity.get(), "history": self.show_history.get(),
                              "show_lines": self.show_lines.get(), "show_notes": self.show_notes.get(),
                              "channels_folded": self.channels_folded.get(),
                              "stir_open": sorted(self.stir_open),
                              "props_open": sorted(self.props_open),
                              "velocity_height": self.velocity_height() / self.scale,
                              "tempo": self.show_tempo.get(), "tempo_height": self.tempo_height() / self.scale,
                              "tempo_view": list(self.tempo_pane.view) if self.tempo_pane.view else None,
                              "tempo_log": self.tempo_pane.log,
                              "rebar_dense": getattr(self.tempo_pane, "rebar_dense", True),
                              "rebar_between": getattr(self.tempo_pane, "rebar_between", False),
                              "midi_device": self.midi_device.get(), "play_voices": self.play_voices,
                              "play_voice_guard": self.play_guard.get(), "play_limiter_mode": self.play_limiter.get(),
                              "play_ceiling_db": self.play_ceiling_db, "play_omni_linked": self.play_omni_linked.get(),
                              "edo10_piano": self.edo10_piano.get(), "stop_mode": self.stop_mode.get(),
                              "backup_count": self.backup_count.get(), "backup_gb": self.backup_gb.get(),
                              "edo31_pin_a": self.edo_pin_a.get(), "edo31_a_hz": self.edo_a,
                              "loaded_synths": self.loaded_synths,
                              **{"kestrel_" + k: v for k, v in self.kestrel_opts.items()},
                              "kestrel_slow_down": self.slow_kestrel.get(), "play_slow_down": self.slow_builtin.get(),
                              "ahead_engine": self.ahead_engine.get(), "ahead_seconds": self.ahead_seconds,
                              "ahead_slow_down": self.slow_ahead.get(),
                              **{"ahead_" + k: v for k, v in self.ahead_opts.items()},
                              "domino_256": self.domino256.get(), "copy_domino": self.copy_domino.get(),
                              "domino_remember": self.domino_remember.get(),
                              "domino_onion": self.domino_onion.get(),
                              "copy_notes": self.copy_notes.get(), "default_pins": self.default_pins.get(),
                              "stacked_notes": self.stack_order.get(),
                              "loud_on_top": self.stack_order.get() == "loud",
                              "hidden_shade": self.hidden_shade.get(),
                              "space_keys": self.space_keys.get(), "space_bars": self.space_bars.get(),
                              "even_rows": self.even_rows.get(), "even_cols": self.even_cols.get(),
                              "keep_offrange": self.keep_offrange.get(),
                              "offrange_opacity": self.offrange_opacity.get(),
                              "wrap_offrange": self.wrap_offrange.get(),
                              "show_wrapped": self.show_wrapped.get(),
                              "live": (getattr(getattr(self, "stir_window", None), "drawing", None)
                                       or {"live": self.live.get()})["live"],  # the user's own Live tick, not the value
                              # while a Stir area is drawn
                              "mask": self.mask.get(), "mask_defaults": self.mask_defaults,
                              "mask_preview": self.mask_preview.get(), "mask_fade": GHOST_FADE[0],
                              "tracks": self.track_list.state(),
                              "tumour_window": self.tumour_pos, "graph_window": self.graph_pos,
                              "claw_window": self.claw_pos, "strum_window": self.strum_pos, "chop_window": self.chop_pos, "trim_window": self.trim_pos, "path_window": self.path_pos, "hz_window": self.hz_pos, "hz_fx_height": self.hz_fx_h, "hz_loud_height": self.hz_loud_h,"hz_preview": self.hz_preview, "hz_tools": self.hz_window.tools_state() if self.hz_window else self.hz_tools,
                              "hz_view": self.hz_window.view_state() if self.hz_window else self.hz_view,
                              "history_window": self.history_pos, "history_undocked": self.history_undocked,
                              "places": getattr(self, "window_places", {}),
                              **self.tips.state(), **self.updates.state(), **self.tool_picker.state()}
            save_app_settings(data["window"])  # sound, updates and tips go to user/settings.ini instead
            data["project_file"], data["unsaved"] = self.project_file, self.is_dirty()  # project file and unsaved flag:
            # put back at start
        # pictures in the project's folder or below are saved relative, so they move together
        folder = os.path.dirname(os.path.abspath(path))
        data["shapes"] = paths_for_file(data["shapes"], folder, True)
        if midi is not None:  # Save a Copy for Sharing: the MIDI's copy goes beside it
            data["loaded"]["path"] = midi
        if "loaded" in data:  # relative MIDI path, so the MIDI is found if both move
            data["loaded"].pop("rel", None)
            if not window:
                try:
                    rel = os.path.relpath(data["loaded"]["path"], folder)
                    if not rel.startswith(".."):
                        data["loaded"]["rel"] = rel
                except ValueError:  # relpath fails across drives
                    pass
        text = project_json(data)
        if is_packed_name(path):
            import gzip
            return gzip.compress(text.encode("utf-8"), compresslevel=1, mtime=0)
        return text.encode("utf-8")  # as write_text writes them

    def fits_memory(self, shapes, ppq):
        """shapes, ppq -> True to go on. Asks only if the notes won't fit free memory (user 2026-10-20: never just for
        many notes)."""
        try:
            ppq = int(ppq) if 1 <= int(ppq) <= 65535 else None
        except (TypeError, ValueError):
            ppq = None
        return ask_big(self, "open", sum(self.notes_about(sh, ppq) for sh in shapes))

    def tell_set_aside(self):
        """At start: says where the set-aside session is, once; the note goes only after the message closes, so a crash
        repeats it. Real autosave only."""
        if os.path.normcase(os.path.abspath(self.autosave_path)) != os.path.normcase(os.path.abspath(AUTOSAVE)):
            return
        try:
            with open(SET_ASIDE, encoding="utf-8", errors="replace") as f:
                names = [os.path.basename(line.strip()) for line in f.read().splitlines()]
        except OSError:
            return
        names = [n for n in names if n]
        if not names:
            self.forget_set_aside()
            return
        older = tr("project.set_aside_older", file=os.path.join(USER, names[1])) if len(names) > 1 else ""

        def say():
            messagebox.showinfo(tr("project.spiderweb"), tr("project.set_aside_said", file=os.path.join(
                USER, names[0]), older=older), parent=self)
            self.forget_set_aside()
        self.after(300, say)

    @staticmethod
    def forget_set_aside():
        try:
            os.remove(SET_ASIDE)
        except OSError:
            pass

    def load_autosave(self):
        """At start: the autosave, else the backup; a broken one is renamed aside, never overwritten. True = a project
        opened."""
        path, backup = self.autosave_path, backup_path(self.autosave_path)
        self.tell_set_aside()
        def opens(p):
            try:
                return self.load_file(p, quiet=True)
            except Exception:  # any error counts as damaged, so Spiderweb still starts
                return False

        if not os.path.exists(path):
            return False
        if opens(path):
            self.find_loaded_later()
            kept = ""
            try:
                with open(path, "rb") as f:
                    raw = f.read()
                if self.load_lost:  # load left something out: keep the file aside as it was
                    kept = keep_aside(path, "autosave-kept")
                    kept = tr("project.the_autosave_as_it_was_is_kept", kept=kept)
                write_bytes(backup, raw)
            except OSError:
                pass
            if self.load_notes:
                self.after(300, lambda: self.tell_load_notes(tr("project.opening_your_last_session"), kept))
            return True
        kept = ""
        for move in (True, False):  # file held by another program: copy it instead, else the next autosave overwrites
        # it
            try:
                kept = tr("project.it_was_kept_as", broken=keep_aside(path, "autosave-broken", move=move))
                break
            except OSError:
                pass
        opened = os.path.exists(backup) and opens(backup)
        if opened:
            self.find_loaded_later()
            what = (tr("project.opened_the_backup_instead_your_work",
                       strftime=time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(backup)))))
            what += "".join("\n\n" + note for note in self.load_notes)
        else:
            what = tr("project.there_s_no_usable_backup_either")
        self.after(300, lambda: messagebox.showwarning(
            tr("project.spiderweb"), tr("project.the_autosave_your_last_session_couldn", kept=kept, what=what),
            parent=self))
        return opened

    def restore_window(self):
        try:
            try:
                data = read_json(self.autosave_path)
            except (OSError, ValueError):  # damaged: the window comes from the backup that load_autosave opens
                if not os.path.exists(self.autosave_path):  # no autosave at all: fresh window
                    raise
                data = read_json(backup_path(self.autosave_path))
            win = data.get("window") or {}
        except (OSError, ValueError, AttributeError):
            data, win = {}, {}
        win = with_app_settings(win)  # sound, updates and tips from user/settings.ini
        if win and not win.get("seen_version") and isinstance(data.get("app_version"), str):
            win["seen_version"] = data["app_version"]  # settings.ini deleted: take the version from the file, so no
            # What's new
        seen = win.get("seen_version")
        if win and seen and str(seen) != VERSION:  # first start of an update: copy the old settings first
            of, mark, build = str(win.get("seen_build") or "").partition("|")  # seen_build format: version|build, date
            if not mark or of != str(seen):  # build from another version (an older Spiderweb ran in between): no build
                build = ""
            build = build or (data.get("build") if data.get("app_version") == seen else "")
            try:
                from window import settings_backup
                made = settings_backup.make(seen, build or "")
                if made:
                    self.updates.backup = (made, settings_backup.label(seen, build or ""))
            except Exception:  # a safety copy only: failures never stop the start
                write_log(*sys.exc_info(), "(backing up the older version's settings)")

        def kept(group):
            """Runs one part of the restore; a broken one is logged and skipped."""
            try:
                group()
            except (OSError, ValueError, AttributeError, TypeError, tk.TclError):
                write_log(*sys.exc_info(), "(putting the window back as it was)")

        kept(lambda: self.tips.restore(win))
        kept(lambda: self.updates.restore(win))
        kept(lambda: self.tool_picker.restore(win))
        if isinstance(win.get("hz_tools"), dict):  # Hz bass window's tools button (window/hz_draw.py)
            self.hz_tools = win["hz_tools"]
        if isinstance(win.get("hz_view"), dict):  # Hz bass zoom and scroll (checked when the window opens)
            self.hz_view = win["hz_view"]

        def size():
            from window.widgets import fit_screen, placed
            geo = placed(self, win.get("geometry", "") if isinstance(win.get("geometry"), str) else "")
            if geo:
                self.geometry(geo)
            fit_screen(self)  # saved on a bigger screen or other scaling: fit to the screen
            if win.get("maximized"):
                self.update_idletasks()
                self.state("zoomed")
        kept(size)

        def velocity_height():
            if "velocity_height" in win:
                self._vel_height = max(int(50 * self.scale), int(float(win["velocity_height"]) * self.scale))
        kept(velocity_height)

        def tempo_height():
            if "tempo_height" in win:
                self._tempo_height = max(int(60 * self.scale), int(float(win["tempo_height"]) * self.scale))
            pane = self.tempo_pane
            pane.log = win.get("tempo_log") is True  # exponential when picked, else linear
            pane.rebar_dense = win.get("rebar_dense") is not False  # short BPM changes for exact timing; on at first
            pane.rebar_between = win.get("rebar_between") is True  # same for notes between ticks; off at first
            pane.box.graph.current(1 if pane.log else 0)
            view = win.get("tempo_view")
            if (isinstance(view, list) and len(view) == 2 and all(isinstance(v, (int, float)) for v in view)
                    and all(math.isfinite(v) for v in view) and view[0] < view[1]):
                pane.set_view(float(view[0]), float(view[1]))
        kept(tempo_height)

        def ticks():
            if win.get("midi_device") and keep_saved(str(win["midi_device"])):
                self.midi_device.set(OLD_NAMES.get(str(win["midi_device"]), str(win["midi_device"])))
            self.live.set(win.get("live") is True)
            self.mask.set(win.get("mask") is True)
            self.mask_preview.set(win.get("mask_preview") is not False)
            fade = win.get("mask_fade")
            if type(fade) is int and 0 <= fade <= 100:
                GHOST_FADE[0] = fade
                self.mask_fade_var.set(str(fade))
            self.track_list.set_state(win.get("tracks"))
            got = clean_mask(win.get("mask_defaults")) or MASK_DEFAULTS
            self.mask_defaults = dict(MASK_DEFAULTS, **{k: got[k] for k in THICKNESS})
            self.show_lines.set(win.get("show_lines") is not False)
            self.show_notes.set(win.get("show_notes") is not False)
            self.channels_folded.set(win.get("channels_folded") is True)
            got = win.get("stir_open")
            self.stir_open = {p for p in got if p in ("bends", "area", "flips")} if isinstance(got, list) else set()
            got = win.get("props_open")
            self.props_open = ({p for p in got if p in ("shape", "place", "gate", "colours")}
                               if isinstance(got, list) else set())
        kept(ticks)

        def places():
            for key, attr in (("tumour_window", "tumour_pos"), ("graph_window", "graph_pos"),
                              ("claw_window", "claw_pos"), ("strum_window", "strum_pos"), ("chop_window", "chop_pos"),
                              ("trim_window", "trim_pos"),
                              ("path_window", "path_pos")):
                pos = win.get(key)
                if isinstance(pos, str) and re.fullmatch(r"\+-?\d+\+-?\d+", pos):
                    setattr(self, attr, pos)
            from window.widgets import PLACE  # other windows' places: widgets.remember_place
            saved = win.get("places") if isinstance(win.get("places"), dict) else {}
            self.window_places = {k: v for k, v in list(saved.items())[:100] if isinstance(k, str) and len(k) <= 40
                                  and isinstance(v, str) and re.fullmatch(PLACE, v)}
            pos = win.get("hz_window")
            if isinstance(pos, str) and re.fullmatch(r"\d+x\d+\+-?\d+\+-?\d+", pos):
                self.hz_pos = pos
            h = win.get("hz_fx_height")
            if isinstance(h, int) and not isinstance(h, bool) and 0 < h < 10000:
                self.hz_fx_h = h
            h = win.get("hz_loud_height")
            if isinstance(h, int) and not isinstance(h, bool) and 0 < h < 10000:
                self.hz_loud_h = h
        kept(places)

        def sound():
            from window.hz_preview import VOICES, clean_settings
            self.hz_preview = clean_settings(win.get("hz_preview"))
            self.ring_check(quiet=True)  # Auto's CC run-on, remembered per soundfont
            v = win.get("play_voices")
            if isinstance(v, int) and not isinstance(v, bool) and VOICES[0] <= v <= VOICES[1]:
                self.play_voices = v
                self.voices_var.set(str(v))
            self.play_guard.set(win.get("play_voice_guard") is True)
            # Limiter list (user 2026-11-30): old on = OmniMIDI, off = Off, so old files keep their sound.
            from files.kestrel import DECIMALS
            from files.synth import LIMIT_OFF, LIMIT_OMNI, LIMITER_ORDER
            v = win.get("play_limiter_mode")
            if not (isinstance(v, int) and not isinstance(v, bool) and v in LIMITER_ORDER):
                old = win.get("play_limiter")
                v = LIMIT_OFF if old is False else LIMIT_OMNI  # missing: OmniMIDI
            self.play_limiter.set(v)
            v = win.get("play_ceiling_db")
            lo, hi = DECIMALS["ceiling_db"]
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi
            self.play_ceiling_db = round(float(v), 1) + 0.0 if ok else 0.0
            self.play_ceiling.set(f"{self.play_ceiling_db:g}")
            self.play_omni_linked.set(win.get("play_omni_linked") is True)
            self.edo10_piano.set(win.get("edo10_piano") is True)
            self.out.edo_drums = not self.edo10_piano.get()
            from window.app_playback import STOP_MODES
            if win.get("stop_mode") in STOP_MODES:
                self.stop_mode.set(win["stop_mode"])
            lo, hi, _ = recent.BACKUP_COUNT  # Settings, General: backups
            if type(win.get("backup_count")) is int and lo <= win["backup_count"] <= hi:
                self.backup_count.set(win["backup_count"])
            lo, hi, _ = recent.BACKUP_GB
            if type(win.get("backup_gb")) in (int, float) and lo <= win["backup_gb"] <= hi:
                self.backup_gb.set(float(win["backup_gb"]))
            from files.playback import EDO_A_RANGE, set_edo_a
            v = win.get("edo31_a_hz")
            if isinstance(v, (int, float)) and not isinstance(v, bool) and EDO_A_RANGE[0] <= v <= EDO_A_RANGE[1]:
                self.edo_a = round(float(v), 1)
                self.edo_a_var.set(f"{self.edo_a:g}")
            self.edo_pin_a.set(win.get("edo31_pin_a") is True)
            set_edo_a(self.edo_a if self.edo_pin_a.get() else None)
            v = win.get("loaded_synths")
            if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 16:
                self.loaded_synths = v
                self.synths_var.set(str(v))
            self.take_kestrel_opts({k: win.get("kestrel_" + k) for k in self.kestrel_opts})
            self.slow_kestrel.set(win.get("kestrel_slow_down") is True)
            self.slow_builtin.set(win.get("play_slow_down") is True)
            from files.render_ahead import ENGINES, SECONDS
            if win.get("ahead_engine") in ENGINES:  # kept as saved even if it can't play here (engine_used)
                self.ahead_engine.set(win["ahead_engine"])
            v = win.get("ahead_seconds")
            if isinstance(v, int) and not isinstance(v, bool) and SECONDS[0] <= v <= SECONDS[1]:
                self.ahead_seconds = v
                self.ahead_var.set(str(v))
            self.slow_ahead.set(win.get("ahead_slow_down") is True)
            self.take_ahead_opts({k: win.get("ahead_" + k) for k in self.ahead_opts})
            self.domino256.set(win.get("domino_256") is True)
            self.domino_remember.set(win.get("domino_remember") is True)
            self.domino_onion.set(win.get("domino_onion") is True)
            self.copy_domino.set(win.get("copy_domino") is True)
            self.copy_notes.set(win.get("copy_notes") is True)
            self.default_pins.set(win.get("default_pins") is not False)
            stack = win.get("stacked_notes")  # none yet: from the old 'Louder notes on top' tick
            self.stack_order.set(stack if stack in STACK_MODES else "loud" if win.get("loud_on_top") is True
                                 else STACK_MODES[0])
            self.hidden_shade.set(win.get("hidden_shade") is True)
            for key, steps in (("space_keys", SPACE_KEYS), ("space_bars", SPACE_BARS)):
                v = win.get(key)
                getattr(self, key).set(v if v in steps and not isinstance(v, bool) else 0)
            self.keep_offrange.set(win.get("keep_offrange") is True)
            if self.even_rows.get() != (win.get("even_rows") is True):
                self.even_rows.set(win.get("even_rows") is True)
                from roll.roll_shared import own_roll  # own roll only, not Draw on Domino's overlay
                roll = own_roll(self) if getattr(self, "roll", None) is not None else None
                if roll is not None:
                    roll.rows_changed()
            if self.even_cols.get() != (win.get("even_cols") is True):
                self.even_cols.set(win.get("even_cols") is True)
                from roll.roll_shared import own_roll
                roll = own_roll(self) if getattr(self, "roll", None) is not None else None
                if roll is not None:
                    roll.cols_changed()
            self.wrap_offrange.set(win.get("wrap_offrange") is True)
            from files.settings import OFFRANGE_OPACITY, WRAP_SHOWN
            shown = win.get("show_wrapped")
            self.show_wrapped.set(shown if shown in WRAP_SHOWN else WRAP_SHOWN[0])
            from roll.roll_draw import OFF_FADE
            v = win.get("offrange_opacity")
            lo, hi, default = OFFRANGE_OPACITY
            OFF_FADE[0] = v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default
            self.offrange_opacity.set(OFF_FADE[0])
            from notes import engine  # shapes over the top key are made whole only with the room on (engine.SPACE_KEYS)
            if engine.SPACE_KEYS[0] != (self.space_keys.get() > 0):
                engine.SPACE_KEYS[0] = self.space_keys.get() > 0
                self._notes_cache.clear()
            self.sync_builtin()
        kept(sound)

        def history():
            pos = win.get("history_window")
            if isinstance(pos, str) and re.fullmatch(r"(\d+x\d+)?\+-?\d+\+-?\d+", pos):
                self.history_pos = pos
            self.history_undocked = win.get("history_undocked") is True
            if win.get("history") is True:  # off at first; on again if it was on last time
                self.show_history.set(True)
                self.toggle_history(tip=False)
        kept(history)

        def velocity():
            if win.get("velocity") is True:  # off at first; on again if it was on last time
                self.show_velocity.set(True)
                self.toggle_velocity(tip=False)
        kept(velocity)

        def tempo():
            if win.get("tempo") is True:  # after the velocity pane: it goes under it
                self.show_tempo.set(True)
                self.toggle_tempo(tip=False)
        kept(tempo)

    def schedule_autosave(self):
        self.sync_window_title()
        if self._autosave_job:
            self.after_cancel(self._autosave_job)
        self._autosave_job = self.after(1500, self.autosave_timed)

    def autosave_timed(self):
        """Timer autosave: waits while playing or right after Stop (a save there could hitch the sound)."""
        self._autosave_job = None
        wait = self.autosave_wait()
        if wait:
            self._autosave_job = self.after(wait, self.autosave_timed)
            return
        self.autosave(later=True)

    def autosave(self, later=False):
        """later=True: written on a helper thread, so a slow drive never holds the window"""
        self._autosave_job = None
        if getattr(self, "companion", None) is not None:  # drawing on Domino: project PPQ is Domino's for now
            return  # saved once back (window/domino_companion.py)
        if getattr(self, "fold_window", None):  # Fold tracks' preview isn't the project yet: saved when it closes
            # timer's way again: still waits for playback after Fold closes
            self._autosave_job = self.after(1500, self.autosave_timed if later else self.autosave)
            return
        if later and self.writing("autosave"):  # previous write still running: ask again later
            self._autosave_job = self.after(1500, self.autosave_timed)
            return
        if later:
            try:
                data = self.make_json(self.autosave_path, window=True)
            except Exception as e:
                self.autosave_failed(e)
                return
            path = self.autosave_path
            self.bg_write(lambda: write_bytes(path, data), lambda e: self.autosave_done(e), None, "autosave", path)
            return
        try:
            self.write_json(self.autosave_path, window=True)
            self._autosave_failed = False
        except Exception as e:  # any failure, not only a disk one, is reported the same way
            self.autosave_failed(e)

    def autosave_done(self, e):
        if e is None:
            self._autosave_failed = False
        else:
            self.autosave_failed(e, e.__traceback__)

    def autosave_failed(self, e, tb=None):
        if not isinstance(e, OSError):
            write_log(type(e), e, tb or e.__traceback__, "(autosave)")
        if not self._autosave_failed:  # reported once; again only after a working save in between
            self._autosave_failed = True
            self.after_idle(lambda e=e: self.tell_autosave_failed(e))

    # ---- files written by a helper thread (a dropped network drive can hold a write for 20+ seconds) ----
    def bg_write(self, job, done, text=None, kind="save", path=None):
        """job() writes the file on a helper thread; done(error) runs after on the window's thread. text = status line
        while it runs; path = the file written. Only job may touch the file: never the window."""
        rec = {"error": None, "finished": False, "kind": kind, "path": path}
        if getattr(self, "writes_inline", False):  # tests: written at once, no thread
            try:
                job()
                error = None
            except BaseException as e:
                error = e
            done(error)
            return rec
        jobs = self.__dict__.setdefault("_bg_jobs", [])
        jobs.append(rec)
        if text:
            self.status.config(text=text)

        def run():
            try:
                job()
            except BaseException as e:  # done gets it on the window's thread
                rec["error"] = e
            rec["finished"] = True

        def poll():
            if not rec["finished"]:
                rec["n"] = rec.get("n", 0) + 1
                if text and rec["n"] % 50 == 0:  # status fades after 3 s: said again
                    self.status.config(text=text)
                self.after(40, poll)
                return
            jobs.remove(rec)
            if text and not jobs:
                self.update_status()
                self.status.release()
            done(rec["error"])
        threading.Thread(target=run, daemon=True, name="bg-write").start()
        self.after(40, poll)
        return rec

    def writing(self, kind=None):
        """True while a bg_write of that kind (any kind if None) runs."""
        return any(kind is None or r["kind"] == kind for r in getattr(self, "_bg_jobs", ()))

    def wait_writes(self, seconds=10, kind=None):
        """Waits for the writes (window still answering); False = still writing after seconds."""
        until = time.perf_counter() + seconds
        while self.writing(kind) and time.perf_counter() < until:
            self.update()
            time.sleep(0.02)
        return not self.writing(kind)

    def autosave_wait(self):
        """ms to wait before autosaving (0 = now): waits while anything plays, then AFTER_STOP_S after the last Stop.
        Closing never waits."""
        player = getattr(self, "player", None)
        ahead = getattr(self, "ahead_play", None)
        hz = getattr(self, "hz_window", None)
        if (player is not None and (player.running or player.thread is not None)
                or ahead is not None and ahead.playing()
                or hz is not None and hz.preview.playing()):
            return 1500
        left = getattr(self, "stopped_at", -1e9) + AFTER_STOP_S - time.monotonic()
        return max(1, int(left * 1000) + 1) if left > 0 else 0

    def tell_autosave_failed(self, e):
        if self.roll.drag:  # not during a drag
            self.after(500, lambda: self.tell_autosave_failed(e))
            return
        messagebox.showwarning(tr("project.spiderweb"), tr("project.autosave_failed", path=self.autosave_path, e=e),
                               parent=self)

    def close_autosave(self):
        """Saves the autosave as the window closes. False = stay open."""
        if self._autosave_job:
            self.after_cancel(self._autosave_job)
            self._autosave_job = None
        if self.writing():
            self.status.config(text=tr("project.closing_saving"))
        if not self.wait_writes(CLOSE_WAIT_S):  # a slow drive: asked first, never closes blind mid-write
            if not messagebox.askyesno(tr("project.spiderweb"), tr("project.close_still_saving"), icon="warning",
                                       default="no", parent=self):
                return False
            for rec in list(getattr(self, "_bg_jobs", ())):  # closing anyway: removes the half-written temp file
                if rec.get("path") and not rec["finished"]:
                    try:
                        os.remove(rec["path"] + ".tmp")
                    except OSError:
                        pass
            if self.writing("autosave"):  # its temp file is in use: no second write
                return True
        try:
            self.write_json(self.autosave_path, window=True)
            return True
        except Exception as e:
            if not isinstance(e, OSError):
                write_log(*sys.exc_info(), "(autosave on closing)")
            answer = messagebox.askyesnocancel(tr("project.spiderweb"),
                                               tr("project.autosave_failed_closing", path=self.autosave_path, e=e),
                                               icon="warning", default="yes", parent=self)
        return answer is False or answer is True and self.save_project()

    def use_new_defaults(self, ppq=True):
        """Puts Settings → New projects' song settings in (not Load MIDI). Nothing saved = no change. ppq=False: PPQ
        kept."""
        saved = new_project.used()
        if not saved:
            return
        self._opening = True  # each box set would redo the notes: on_project_change does it once
        try:
            if ppq and "ppq" in saved:
                self.pvar["ppq"].set(saved["ppq"])
            if isinstance(saved.get("output"), str):
                self.pvar["output"].set(self.new_output(saved["output"]))
        finally:
            self._opening = False
        if saved.get("channel_mode") in CHANNEL_MODES:
            self.channel_mode.set(saved["channel_mode"])
        if saved.get("channel_split") in SPLITS:
            self.split_box.current(SPLITS.index(saved["channel_split"]))
        for k in ("use_ch10", "ch10_order", "new_rounds", "keep_colours", "pad_rounds", "single_split", "multi_cut",
                  "multi_later", "multi_stretch", "edo31", "edo31_audio", "edo31_lanes"):
            if k in saved:
                getattr(self, k).set(saved[k])
        if saved.get("keys") in KEYS:
            self.keys_var.set(str(saved["keys"]))
        starts = [v for v, _ in DOMINO_STARTS]
        if saved.get("domino_start") in starts:
            self.domino_box.current(starts.index(saved["domino_start"]))
        self.sync_channels_fold()
        self.on_project_change()  # the whole refresh, 31-EDO ticks and tuning too

    def new_output(self, saved):
        """Saved output name for the Output box: empty = spiderweb.mid in the output folder; a missing folder = same
        name there, said."""
        out = output_path(saved)
        folder = os.path.dirname(out)
        if not os.path.isdir(folder) and os.path.normcase(folder) != os.path.normcase(os.path.normpath(OUTPUT_DIR)):
            out = os.path.join(OUTPUT_DIR, os.path.basename(out))
            if hasattr(self, "status"):
                self.status.config(text=tr("project.output_folder_missing", folder=folder, path=out))
        return out

    def new_defaults_into(self, data):
        """Load MIDI's new project: saved song settings in; PPQ and keys left for the MIDI."""
        saved = new_project.used() or {}
        data.update({k: v for k, v in saved.items() if k not in ("ppq", "keys")})
        if saved.get("keys") in KEYS:
            data["keys"] = saved["keys"]
        if isinstance(saved.get("output"), str):
            data["output"] = self.new_output(saved["output"])

    def project_for_new(self):
        """The open project's song settings for Settings → New projects; PPQ as it runs."""
        data = self.project_data()
        data["ppq"] = str(self.ppq)
        # an export named after this project goes back to spiderweb.mid: new projects get their own names
        data["output"] = unnamed_output(data.get("output", ""), self.project_file)
        return data

    def start_new_defaults(self, opened):
        """At start: the open project becomes the New projects settings if none are saved; no autosave = they are
        used."""
        if new_project.read() is None:
            try:
                new_project.save(self.project_for_new())
            except OSError:
                pass
        elif not opened:
            self.use_new_defaults()

    def open_backup(self):
        """File → Open a Backup…: picks from the backups folder; opens with no file of its own (Save asks where)."""
        os.makedirs(recent.BACKUPS, exist_ok=True)
        path = filedialog.askopenfilename(title=tr("project.open_backup"), initialdir=recent.BACKUPS,
                                          filetypes=open_types())
        if path:
            self.open_project(path, backup=True)

    def open_recent(self, kind, path):
        """File → Open recent: a file that's gone is said and taken off the list."""
        if not os.path.isfile(path):
            recent.remove(kind, path)
            messagebox.showerror(tr("project.spiderweb"), tr("project.recent_gone", path=path), parent=self)
            return
        if kind == "midi":
            from window.load_midi import load_midi
            load_midi(self, path)
        else:
            self.open_project(path)

    def open_project(self, path=None, backup=False):
        """path = file dropped or opened (window/open_files.py); None = asks."""
        if path is None:
            path = filedialog.askopenfilename(title=tr("project.open_project"),
                                              initialdir=recent.folder("projects", OUTPUT_DIR),
                                              filetypes=open_types())
        from window.drawer import offer_shape_file
        if path and offer_shape_file(self, path):  # a library shape's file goes to the library instead
            return
        if not path or not self.may_replace(os.path.basename(path)):
            return
        if self.load_file(path, mine=False):
            self._saved_shapes = self.saved_key()
            # something left out: Save asks for a name; Ctrl+S never writes over the file
            lost = self.load_lost and not backup and not self.own_file(path)
            self.project_file = None if self.own_file(path) or backup or lost else os.path.normpath(path)
            stem = recent.backed_up_name(path) if backup else None  # Save then suggests the original name.
            self.save_name = stem + PROJECT_EXT if stem else None  # user 2026-11-23 took the pick made here
            if lost:
                recent.add("projects", path)
                self.save_name = os.path.basename(path)
                self.load_notes.append(tr("project.save_asks_name"))
            self.written_files.clear()  # another project: exporting over a file the last one wrote asks again
            self._project_gen = getattr(self, "_project_gen", 0) + 1  # a save still being written leaves it be
            if self.project_file:
                recent.add("projects", path)
                self.name_output_after(self.project_file)  # an older project: counted as saved, no *
            self.mark_saved()
            if backup:
                self._saved_shapes = None  # no file of its own: Open / New ask to save it first
                self.status.config(text=tr("project.backup_opened", name=os.path.basename(path)))
            self.sync_panel()
            self.tell_load_notes()
            self.find_loaded_later()

    def attach_midi(self, lm):
        """Load MIDI's end: a NEW project (user 2026-10-23: always one) with the file's PPQ and keys, notes under the
        shapes. Not an undo step (may_replace asked first). Keeps the zoom; the view goes to the song's start (user
        2026-10-24: not Fit view)."""
        recent.add("midi", lm.path)  # File → Open recent
        self._project_gen = getattr(self, "_project_gen", 0) + 1  # a save or export still writing isn't this project's
        r = self.roll
        zoom = r.sx, r.sy, r.view_top
        data = self.project_data()
        self.new_defaults_into(data)  # Settings → New projects; the MIDI's PPQ and keys win below.
        data.update(shapes=[], view=None, playhead=0.0, ppq=str(lm.ppq), bpm="120")
        data["tempo"] = conductor_line(lm)  # the file's tempos and signatures
        data.pop("loaded", None)
        data.pop("own_tracks", None)
        data.pop("own_next", None)
        data.pop("start_track", None)  # the file's tracks, not an empty Track 1
        data.pop("file_tracks", None)
        data.pop("deleted", None)
        data.pop("file_order", None)
        data.pop("file_gone", None)
        data.pop("file_props", None)
        data.pop("loaded_map", None)
        data.pop("rebar", None)
        if lm.keys > 128:
            data["keys"] = KEYS[1]
        self.load_file(None, quiet=True, text=json.dumps(data))
        self.project_token = os.urandom(8).hex()  # a new project: copies from before aren't laid on its tracks
        self.loaded, self.midi_link = lm, lm.link()
        self.ahead_play.mark_dirty()  # Rendered ahead: the old MIDI's sound let go, the new one made
        self.roll.forget_loaded()
        self.project_file = None
        self._saved_shapes = None
        self._saved_mark = None
        if hasattr(self, "track_list"):
            self.track_list.forget()
            self.track_list.view_t = 0.0
            self.track_list.request_redraw()
        self.sync_window_title()
        self.sync_panel()
        if zoom[0] is not None:
            r.sx, r.sy, r.view_top = zoom
            r.sx = r.even_sx(r.sx)  # Even tick columns: the kept zoom at the file's PPQ
            r.view_t = 0.0
            r.clamp_view()
        else:
            r.fit_view()
        r.request_redraw()
        self.schedule_autosave()
        self.read_ahead()

    def reattach_midi(self, lm, retempo=False):
        """Reloaded MIDI drawn under its shapes; another PPQ sets the project's PPQ; retempo: its tempos replace the
        Conductor line."""
        self.loaded, self.midi_link = lm, lm.link()
        # Rendered ahead: made before the MIDI came in = without it; built again.
        self.ahead_play.mark_dirty()
        self.kick_ahead()
        self.map_dropped = None
        try:
            old_ppq = int(self.pvar["ppq"].get())
        except (ValueError, TypeError):
            old_ppq = lm.ppq
        if self.loaded_map and lm.ppq != old_ppq:  # a file at another PPQ: the moves follow it when they can
            scaled = loaded_map.scaled(self.loaded_map, old_ppq, lm.ppq)  # moves that land on whole ticks; the rest
            # dropped and said
            if scaled is None:
                self.map_dropped = (old_ppq, lm.ppq)
            self.loaded_map = scaled or []
        # Bars changed: kept on the same bars (user 2026-11-14: the file's tempos outside them, the project's own
        # inside).
        line = (moved_conductor(lm, self.loaded_map, self.tempo, self.tempo_pane.base()) if self.loaded_map
                else conductor_line(lm)) if retempo else None
        if retempo and not same_conductor(self.tempo, line):
            self.tempo = line
            self.tempo_pane.forget()
            self.tempo_changed()
        self.roll.forget_loaded()
        from window.load_extract import sync_channels, sync_extract
        sync_extract(self)  # the project's extracted shapes: their notes hidden again
        sync_channels(self)  # its removed tracks and Track Properties' channels / ports too
        if str(lm.ppq) != self.pvar["ppq"].get():
            self.pvar["ppq"].set(str(lm.ppq))
        if lm.keys > 128 and self.keys == KEYS[0]:
            self.keys_var.set(str(KEYS[1]))
        if hasattr(self, "track_list"):
            self.track_list.request_redraw()
        self.sync_window_title()
        self.sync_panel()
        self.roll.request_redraw()
        self.schedule_autosave()
        self.read_ahead()

    def drop_finding(self):
        """Another project / New: stops a MIDI still being loaded again for the old one."""
        running = getattr(self, "_finding", None)
        if running is not None and running.link is not self.midi_link:
            running.drop()
        from window.load_extract import stop_extract
        stop_extract(self)  # an Extract still reading the MIDI is stopped
        job = getattr(self, "_box_reading", None)
        if job:
            job["cancel"] = True

    def find_loaded_later(self):
        """After a project with a MIDI link opens: the MIDI is loaded again (asks if it's missing)."""
        if self.midi_link is not None and self.loaded is None:
            from window import open_files
            if open_files.hold_reload(self):  # started with a file: the last session's MIDI waits
                return
            from window.load_midi import find_loaded
            self.after(300, lambda: find_loaded(self))

    def own_file(self, path):
        """True for the autosave or its backup: Save asks for a name instead (user)."""
        same = lambda a, b: os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
        return same(path, self.autosave_path) or same(path, backup_path(self.autosave_path))

    def reattach_file(self):
        """At start: the project file the autosave belonged to comes back, unsaved or not (user 2026-10-22)."""
        name, unsaved = getattr(self, "_file_extra", (None, None))
        self.project_file = name if isinstance(name, str) and name and not self.own_file(name) else None
        self._saved_shapes = None if unsaved is not False or not self.project_file else self.saved_key()
        self._saved_mark = None
        self.name_output_after(self.project_file)
        if unsaved is False and self.project_file:
            self.mark_saved()
        self.sync_window_title()

    def file_key(self):
        """Settings that count as changes (the * in the title); zoom, scrolling and the play line don't (user)."""
        return (tuple(v.get() for k, v in sorted(self.pvar.items())), self.keys_var.get(), self.edo31.get(),
                self.channel_mode.get(), str(self.channel_split), self.use_ch10.get(), self.ch10_order.get(),
                self.new_rounds.get(), self.keep_colours.get(), self.pad_rounds.get(), self.single_split.get(),
                self.multi_cut.get(), self.multi_later.get(), self.multi_stretch.get())

    def is_dirty(self):
        """True if changed since the last save / open: a newer undo step or other Project settings."""
        mark = self._saved_mark
        top = self.undo_stack[-1] if getattr(self, "undo_stack", None) else None
        return mark is None or mark[0] is not top or mark[1] != self.file_key()

    def changed_in_step(self):
        """A change in the newest undo step: if that step is the saved one, the project is unsaved now."""
        mark = self._saved_mark
        if mark is not None and self.undo_stack and mark[0] is self.undo_stack[-1]:
            self._saved_mark = None
        rec = self.__dict__.get("_saving")  # a save still writing lacks this change: no saved mark
        if rec is not None and rec["mark"][0] is (self.undo_stack[-1] if self.undo_stack else None):
            rec["spoiled"] = True
        self.sync_window_title()

    def mark_saved(self):
        self.end_joining()
        self._saved_mark = (self.undo_stack[-1] if self.undo_stack else None, self.file_key())
        self.sync_window_title()

    def sync_window_title(self):
        """Window title: "song.json - Spiderweb 1.6.2", * when unsaved, "Unsaved project" with no file; the MIDI in
        brackets (user 2026-10-26), "not found" if missing."""
        if not hasattr(self, "pvar"):
            return
        link = getattr(self, "midi_link", None)
        midi = ""
        if link is not None and link.get("path"):
            name = os.path.basename(link["path"])
            missing = self.loaded is None and getattr(self, "midi_missing", False)
            midi = tr("app.title_midi_missing" if missing else "app.title_midi", name=name)
        if self.project_file:
            title = tr("app.title_file", name=os.path.basename(self.project_file),
                       star=tr("app.title_star") if self.is_dirty() else "", midi=midi, VERSION=VERSION)
        else:
            title = tr("app.title_unsaved", midi=midi, VERSION=VERSION)
        if title != self._title:
            self._title = title
            self.title(title)

    def saved_key(self):
        """What Open project compares with the last save / open: shapes and tempo line."""
        rest = (([self.own_tracks] if self.own_tracks else []) + ([self.deleted] if self.deleted else [])
                + ([{"start_track": True}] if self.start_track else [])
                + ([{"file_order": self.file_order}] if self.file_order else [])
                + ([{"file_gone": self.file_gone}] if self.file_gone else [])
                + ([{"file_props": {str(n): v for n, v in self.file_props.items()}}] if self.file_props else [])
                + ([{"loaded_map": self.loaded_map}] if self.loaded_map else [])
                + ([{"rebar": rebar_edit.saved(self)}] if rebar_edit.saved(self) else []))
        # same as json.dumps of the list; the tempo line built by tempo_text
        return "[" + ", ".join([json.dumps(self.shapes), tempo_text(self.tempo) if self.tempo != empty_tempo()
                                else "null"] + [json.dumps(x) for x in rest]) + "]"

    def may_replace(self, name):
        """Asks to save unsaved shapes, tempo or own tracks before Open replaces them. False = don't open."""
        if (not self.shapes and self.tempo == empty_tempo() and not self.own_tracks
                or self.saved_key() == self._saved_shapes):
            return True
        answer = messagebox.askyesnocancel(tr("project.open_project"), tr("project.save_before_open", name=name),
                                           icon="warning", default="yes", parent=self)
        return answer is False or answer is True and self.save_project()

    def save_project(self, ask=False, later=False):
        """Saves to the last project file; none (or ask: Save as…) = asks where. True if saved."""
        c = getattr(self, "companion", None)
        if c is not None:  # drawing on Domino: the PPQ is Domino's for now, like autosave
            c.say(tr("companion.no_save"), warn=True)
            return False
        self.colour_edit_leave()  # a colour step being edited: its later steps shown again
        path = self.project_file
        if ask or not path:
            os.makedirs(OUTPUT_DIR, exist_ok=True)
            path = filedialog.asksaveasfilename(title=tr("project.save_project"),
                                                initialdir=os.path.dirname(path) if path else
                                                recent.folder("projects", OUTPUT_DIR),
                                                initialfile=os.path.basename(as_packed_name(path)) if path else
                                                getattr(self, "save_name", None) or "",
                                                defaultextension=PROJECT_EXT, filetypes=save_types())
        if not path:
            return False
        if self.writing("save"):
            if later:  # one at a time: this newest one is written right after the running one
                if ask or not getattr(self, "_save_next", None):  # a Ctrl+S after a queued Save as keeps its file
                    self._save_next = path
                self._save_next_gen = getattr(self, "_project_gen", 0)
                return False
            if not self.wait_writes(30, "save"):  # a save from before still going after 30 s: refused
                self.status.config(text=tr("project.still_saving"))
                return False
        if later:
            return self.save_in_background(path)
        backed = None
        if not self.own_file(path):  # the old file kept in the backups folder first
            backed = recent.back_up(path, self.backup_count.get(), self.backup_gb.get())
        renamed = self.name_output_after(path, self.project_file)  # before the bytes: the file holds the new name
        try:
            self.write_json(path)
        except OSError as e:
            self.output_back(renamed)
            messagebox.showerror(tr("project.spiderweb"), couldnt_save(e))
            return False
        self.saved_as(path, self.saved_key(), self.saved_mark_now())
        if backed is False:
            self.status.config(text=tr("project.no_backup", name=os.path.basename(path)))
        return True

    def name_output_after(self, path, old=None):
        """An untouched Output file box takes the project file's name; never for the autosave. old: the file before
        (Save as: its name counts as untouched too). Returns (text before, text now) if changed, else None."""
        if not path or self.own_file(path):
            return None
        lm = getattr(self, "loaded", None)
        before = self.pvar["output"].get()
        new = named_output(before, path, old, getattr(lm, "path", None))
        if new is None:
            return None
        self.pvar["output"].set(new)
        return before, new

    def output_back(self, renamed):
        """After a failed save: puts the Output file box back, unless changed since."""
        if renamed is not None and self.pvar["output"].get() == renamed[1]:
            self.pvar["output"].set(renamed[0])

    def saved_mark_now(self):
        self.end_joining()
        return (self.undo_stack[-1] if self.undo_stack else None, self.file_key())

    def saved_as(self, path, key, mark):
        """The project counts as saved in path, as it was (key, mark) when put together."""
        self._saved_shapes = key
        self.project_file = None if self.own_file(path) else os.path.normpath(path)
        if self.project_file:
            recent.add("projects", path)
        self._saved_mark = mark
        self.sync_window_title()
        self.schedule_autosave()  # remembers the file and that it's saved

    def save_in_background(self, path):
        """Save's background way: builds the file now, writes it on a helper thread. It counts as saved only once
        written. True = started."""
        own, keep, gb = self.own_file(path), self.backup_count.get(), self.backup_gb.get()
        renamed = self.name_output_after(path, self.project_file)  # before the bytes: the file holds the new name
        data = self.make_json(path)
        key, mark, gen = self.saved_key(), self.saved_mark_now(), getattr(self, "_project_gen", 0)
        # while it writes, this path is the project's file; a failed write puts the old one back
        before = self.project_file
        mine = None if own else os.path.normpath(path)
        if mine:
            self.project_file = mine
        rec = self._saving = {"mark": mark, "spoiled": False}  # spoiled: changed meanwhile, never marked saved

        def job():
            if not own:  # the old file kept in the backups folder first
                rec["backed"] = recent.back_up(path, keep, gb)
            write_bytes(path, data)

        def done(e):
            if self.__dict__.get("_saving") is rec:
                self._saving = None
            same = gen == getattr(self, "_project_gen", 0)  # not when another project came in meanwhile
            if e is not None:
                if not isinstance(e, OSError):
                    raise e
                if same and mine and self.project_file == mine:
                    self.project_file = before
                    self.sync_window_title()
                if same:
                    self.output_back(renamed)  # the Output file box as before the failed save
                messagebox.showerror(tr("project.spiderweb"), couldnt_save(e))
            elif same:
                self.saved_as(path, key, None if rec["spoiled"] else rec["mark"])
            if e is None and rec.get("backed") is False:  # saved, but its backup copy failed: said here
                self.status.config(text=tr("project.no_backup", name=os.path.basename(path)))
            nxt, self._save_next = getattr(self, "_save_next", None), None
            if nxt and getattr(self, "_save_next_gen", gen) == getattr(self, "_project_gen", 0):
                c = getattr(self, "companion", None)
                if c is not None:  # the same guards as a Save: no save while drawing on Domino
                    c.say(tr("companion.no_save"), warn=True)
                else:
                    self.colour_edit_leave()
                    self.save_in_background(nxt)
        self.bg_write(job, done, tr("project.saving_file", name=os.path.basename(path)), "save", path)
        return True

    def save_project_later(self):
        """Ctrl+S / File → Save."""
        return self.save_project(later=True)

    def save_project_as_later(self):
        """Ctrl+Shift+S / File → Save as."""
        return self.save_project(ask=True, later=True)

    def save_project_as(self):
        return self.save_project(ask=True)

    def browse_output(self):
        cur = self.pvar["output"].get()
        path = filedialog.asksaveasfilename(title=tr("project.midi_output"), initialdir=os.path.dirname(cur) or HERE,
                                            initialfile=os.path.basename(cur), defaultextension=".mid",
                                            filetypes=[(tr("project.midi_file"), "*.mid *.midi")])
        if path:
            self.pvar["output"].set(os.path.normpath(path))

    def copy_props(self):
        """Props for midi_copy: Track Properties (file_props), each part as its own entry (its channels only)."""
        props, names = {}, self.file_tracks()
        for n, p in self.file_props.items():
            parts = p.get("parts") or ()
            if p.get("name") is None and p.get("ch") is None and p.get("port") is None and not parts:
                continue  # track copied as it is
            props[n] = {"name": p.get("name"), "ch": p.get("ch"), "port": p.get("port")}
            if parts:
                props[n]["keep"] = 0xFFFF & ~sum(1 << c for q in parts for c in q["chs"])
            for q in parts:
                props[part_key(n, q["id"])] = {"name": names.get(n, {}).get("name") or "", "ch": None,
                                               "keep": sum(1 << c for c in q["chs"]), "meta": 0}
        lm = self.loaded
        if lm is not None:  # tracks without a port event are port A, once any track is on another port
            from notes.loaded import PORT, track_port  # some players carry a port over from the track before
            if any(t.get("port") for t in self.own_tracks) or any(p.get("port") for p in props.values()) \
                    or any(track_port(t) for t in lm.tracks):  # midi_out's rule for your own tracks (2026-10-30)
                for n, t in enumerate(lm.tracks):
                    if t.notes and not t.metas(PORT) and props.get(n, {}).get("port") is None:
                        props.setdefault(n, {"name": None, "ch": None, "port": None, "said": True})["port"] = 0
        return props

    def export_loaded(self):
        """Writes the loaded MIDI out with Spiderweb's changes, in the background (its bytes copied, Keep timing moves
        the rest)."""
        lm = self.loaded
        if getattr(self, "_exporting", None):
            return
        if getattr(self, "_box_reading", None):  # extracted notes not hidden yet: they'd be written twice
            self.status.config(text=tr("load.export_reading"))
            return
        try:  # the copy is made from the file, so it must not have changed
            lm.mf.same()
        except MidiError:
            messagebox.showerror(tr("project.spiderweb"), tr("load.export_gone", path=lm.path), parent=self)
            return
        moved = list(self.loaded_map)  # bar moves (Change visual time signature): every event moved like the screen
        retimed = not same_conductor(self.tempo, conductor_line(lm)) or bool(moved)
        if retimed and lm.mf.damaged():  # unreadable tempo events: nothing written
            messagebox.showerror(tr("project.spiderweb"), tr("load.tempo_damaged", tracks=", ".join(
                str(t.number + 1) for t in lm.mf.damaged()[:10])), parent=self)
            return
        out = self.outgoing()  # + wrapped kept notes
        notes, cc, why, own = out[:0], {}, None, []
        written = len(self.file_rows())  # the file's tracks written: a part counts one more, a removed track one fewer
        if written > MAX_TRACKS + 1:
            messagebox.showerror(tr("project.spiderweb"), tr("project.too_many_tracks", tracks=written,
                                                              most=MAX_TRACKS + 1), parent=self)
            return
        if len(out) or self.own_written():  # own tracks without notes are written too
            why = ("load.shapes_damaged" if lm.mf.damaged() or M_CUT in lm.mf.marks else
                   "load.shapes_format" if lm.mf.format > 1 or M_RMID in lm.mf.marks else None)
            tracks = len(track_slots(out, self.pad_tracks())) + len(self.own_written())
            if why is None and written + tracks > MAX_TRACKS + 1:
                messagebox.showerror(tr("project.spiderweb"), tr("project.too_many_tracks", tracks=written + tracks,
                                                                  most=MAX_TRACKS + 1), parent=self)
                return
            if why is not None:
                if not messagebox.askyesno(tr("project.spiderweb"), tr("load.shapes_cant", why=tr(why)),
                                           icon="warning", parent=self):
                    return
            else:
                if not ask_big(self, "midi", len(out)):
                    return
                if long_silences(out) and not messagebox.askokcancel(
                        tr("project.spiderweb"), tr("project.long_silences", ppq=lm.ppq, beats=MAX_DELTA // lm.ppq),
                        icon="warning"):
                    return
                notes, cc = out.copy(), self.cc_messages(lm.ppq, self.read_project()[1])
                own = [dict(t) for t in self.own_written()]
        targets = []
        # signatures alone: tempo kept, no question; moved bars: always written anew
        if retimed and (tempo_new(lm, self.tempo) or moved):
            lists = tempo_tracks(lm)
            targets = lists[:1] or [0]  # no tempo in the file: the first track gets it
            if len(lists) > 1:  # a list copied into several tracks: warn, then pick (user 2026-10-23)
                from window.load_midi import ask_choice
                got = ask_choice(self, tr("project.spiderweb"), tr("load.tempo_lists", n=len(lists), tracks=", ".join(
                    str(n + 1) for n in lists[:10]) + (", …" if len(lists) > 10 else ""), first=lists[0] + 1),
                    [("one", tr("load.tempo_one", first=lists[0] + 1)), ("every", tr("load.tempo_every")), ("cancel", tr("load.cancel"))])
                if got == "cancel":
                    return
                targets = lists if got == "every" else lists[:1]
        path = output_path(self.pvar["output"].get())
        quiet = self.may_overwrite(path)
        if not quiet:
            return
        from files.midi_copy import copy_through
        job = self._exporting = {"done": 0, "total": lm.mf.size, "error": None, "finished": False, "cancel": False,
                                 "plan": None, "step": "load.exporting", "hits": 0, "tracks": 0,
                                 # the track list's order; Remove overlaps' emptied tracks still counted
                                 "filled": self.filled_slots(out), "least": self.least_tracks()}
        use10, pad = self.picture_use10, self.pad_tracks()
        # notes as they are now (a later undo or Extract doesn't change this run); shapes left out hide nothing.
        # An Extract left alone: its notes stay in the file byte for byte (user 2026-10-26)
        from window.load_extract import untouched
        spare, kept = untouched(self.shapes, notes) if why is None and len(notes) else ([], [])
        if kept:
            notes = notes[~np.isin(notes[:, 5], kept)]
        hid = lm.frozen(hide=why is None, spare=spare)
        left = lm.notes - len(hid.h_s)  # the file's notes written: extracted ones left out
        # extracted notes keep their port: only their tracks on another port get one
        took = [i for i, sh in enumerate(self.shapes) if extract_ports([sh])]
        ports = {s for s in np.unique(notes[np.isin(notes[:, 5], took), 4]).tolist()
                 if slot_port(s, use10)} if took else None
        lanes = slot_lanes(notes, use10)
        # own notes exactly where the file had them; an overlap the file already had stays
        # bar moves: the hidden file notes as shown, like the extracted shape's notes
        h_s, h_e = (loaded_map.map_ticks(loaded_map.links(moved), a) if moved else a for a in (hid.h_s, hid.h_e))
        mine = ~same_rows(np.column_stack([notes[:, 0], notes[:, 1], lanes]),
                          np.column_stack([h_s, h_e, hid.h_lane]))
        before = notes
        order = self.file_rows()  # the file's tracks as the track list shows them (dragged ones too)
        props = self.copy_props()  # new names / channels from Track Properties: those tracks written again
        mixed = self.track_list.mixed_note()  # tracks holding several channels by your doing
        tempo, ppq, beats = copy.deepcopy(self.tempo), lm.ppq, self.beats
        # Keep timing: notes keep their file time (user 2026-10-24); as shown when moved
        heard = loaded_map.heard(moved, file_tempos(lm))
        keeps = any(len(p) > 5 and p[5] is True for p in tempo["points"])

        def run():
            nonlocal notes, cc
            try:
                retime = own_bp = None
                if retimed:
                    ticks = loose = np.zeros(0, np.int64)
                    fticks = floose = None  # the file's own ticks, for a map of several moves
                    if keeps or len(moved) > 1:  # Keep timing: every note start and end keeps its time,
                        job["step"] = "load.reading_ticks"  # read once first.
                        fticks, floose = lm.anchors(cancel=lambda: job["cancel"],
                                                    progress=lambda d, n: job.update(done=d, total=n))
                    if keeps:
                        chain = loaded_map.links(moved)
                        # the shapes' notes keep their time too: anchors of their own
                        ticks = np.union1d(loaded_map.map_ticks(chain, fticks),
                                           np.concatenate([notes[:, 0], notes[:, 1]]))
                        loose = np.union1d(loaded_map.map_ticks(chain, floose),
                                           np.array([m[0] for ms in cc.values() for m in ms], np.int64))
                    if moved:  # the overlap count compares own and loaded notes as shown, before Keep timing
                        own_bp = loaded_map.export_bp(moved, None, fticks, floose)
                    job.update(step="project.tempo_working", done=0, total=0)  # no progress inside: a busy bar
                    plan = job["plan"] = file_plan(tempo, 120, ppq, beats, ticks, ticks, None, loose, heard)
                    retime = retime_for(lm, tempo, plan, targets,
                                        loaded_map.export_bp(moved, plan["bp"], fticks, floose))
                    if keeps and len(notes):
                        notes, cc = timed_ticks(plan, notes, cc)
                added = None
                if len(notes) or own:
                    job["step"] = "load.checking_own"
                    # ticks before Keep timing: both move alike, so the same notes overlap
                    if len(notes):
                        job["hits"] = own_hits(hid, before[mine, 0], before[mine, 1], lanes[mine],
                                               cancel=lambda: job["cancel"],
                                               progress=lambda d, n: job.update(done=d, total=n), bp=own_bp)
                    # shapes drawn into the file's own tracks: notes go into those tracks, only those written again
                    tid = track_ids(notes[:, 4])
                    inside = tid < 0
                    if inside.any():
                        part, tid = notes[inside], tid[inside]
                        retime = (retime or Retime(None, (), {}, ())).add(
                            {-1 - k: note_inserts(part[tid == k], *own_events(cc, FILE0 + k))  # + CCs laid there
                             for k in np.unique(tid).tolist()})
                        job["inside"] = len(part)
                        notes = notes[~inside]
                    if len(notes) or own:
                        pieces, job["tracks"], between = note_tracks(notes, use10, pad, cc, ports, own,
                                                                     len(order),  # removed tracks: not written
                                                                     filled=job["filled"], least=job["least"])
                        added = Added(pieces, job["tracks"], 16 * len(notes), between)
                job["step"] = "load.exporting"
                os.makedirs(os.path.dirname(path), exist_ok=True)
                copy_through(lm.mf, path, progress=lambda d, n: job.update(done=d, total=n),
                             cancel=lambda: job["cancel"], retime=retime, added=added,
                             hidden=hid.skip_of, order=order, props=props)  # closing Spiderweb: its temp file goes
            except BaseException as e:
                job["error"] = e
            job["finished"] = True

        def own_note():
            inside = job.get("inside", 0)
            if not len(notes) and not own and not inside:
                return ""
            out = tr("load.own_added", notes=trn("n.notes", len(notes), n=len(notes)),
                     tracks=trn("n.tracks", job["tracks"], n=job["tracks"])) if len(notes) or own else ""
            if inside:
                out += tr("load.own_inside", notes=trn("n.notes", inside, n=inside))
            if job["hits"]:
                out += trn("load.own_hits", job["hits"], n=job["hits"])
            if len(hid.h_s):
                out += trn("load.own_extracted", len(hid.h_s), n=len(hid.h_s))
            return out + self.cc_note(cc, True)

        def poll():
            if not job["finished"]:
                win.refresh()  # its own window, not the status line (user 2026-10-29)
                self.after(win_poll, poll)
                return
            self._exporting = None
            self.after_idle(self.lanes_after_export)  # 31-EDO lanes changed while it ran: taken now
            if win.winfo_exists():
                win.destroy()
            # tracks dragged, renamed, re-channelled, split or removed: not "exactly as loaded" (10-29 measure)
            listed = order != list(range(len(lm.mf.tracks))) or any(not p.get("said") for p in props.values())
            e = job["error"]
            if isinstance(e, Cancelled):
                self.status.config(text=tr("export.cancelled"))
                return
            if isinstance(e, FileChanged):
                messagebox.showerror(tr("project.spiderweb"), tr("load.export_gone", path=lm.path), parent=self)
            elif e is None and job["plan"] is not None:
                self.wrote_file(path)
                extra = self.tempo_notes(job["plan"]) + own_note() + mixed
                self.say_saved(quiet, path, tr(
                    "load.exported_tempo" if targets else "load.exported_sigs", path=path, notes=trn("n.notes", left, n=left),
                    tracks=", ".join(str(n + 1) for n in targets[:10]) + (", …" if len(targets) > 10 else ""),
                    note=extra) + (tr("load.exported_tracks_too") if listed else ""), warn=bool(extra))
            elif e is None:
                self.wrote_file(path)
                extra = own_note() + mixed
                self.say_saved(quiet, path, tr(
                    ("load.exported_own_extracted" if len(hid.h_s) else "load.exported_own") if len(notes) else
                    "load.exported_tracks" if listed else "load.exported", path=path, notes=trn("n.notes", left, n=left))
                               + (tr("load.exported_tracks_too") if listed and len(notes) else "") + extra,
                               warn=bool(extra))
            elif isinstance(e, MidiError):
                messagebox.showerror(tr("project.spiderweb"), tr(e.key, **e.info))
            elif isinstance(e, OSError):
                messagebox.showerror(tr("project.spiderweb"), couldnt_save(e))
            else:
                write_log(type(e), e, e.__traceback__, "(exporting a loaded MIDI)")
                messagebox.showerror(tr("project.spiderweb"), tr("load.export_failed", e=e))
        from window.export_window import POLL_MS as win_poll, ExportWindow
        steps = (["load.reading_ticks"] if retimed and keeps else []) + (["project.tempo_working"] if retimed else []) \
            + (["load.checking_own"] if len(notes) or own else []) + ["load.exporting"]
        win = ExportWindow(self, job, path, steps)  # steps, bar, Cancel (user 2026-10-29)
        threading.Thread(target=run, daemon=True, name="export loaded midi").start()
        poll()

    def save_sharing_copy(self):
        """File → Save a copy for sharing: the project and its MIDI, copied together; the open one keeps its own"""
        lm = self.loaded
        if lm is None or getattr(self, "_exporting", None):
            return
        path = filedialog.asksaveasfilename(title=tr("load.share_title"), defaultextension=PROJECT_EXT,
                                            initialdir=os.path.dirname(self.project_file or "") or OUTPUT_DIR,
                                            initialfile=os.path.basename(as_packed_name(self.project_file or ""))
                                            or "song" + PROJECT_EXT, filetypes=save_types())
        if not path:
            return
        midi = os.path.join(os.path.dirname(os.path.abspath(path)), os.path.basename(lm.path))
        from files.midi_copy import same_file
        if same_file(path, lm.path) or same_file(path, midi):  # the project would be written over the MIDI
            messagebox.showerror(tr("project.spiderweb"), tr("load.share_same", name=os.path.basename(path)),
                                 parent=self)
            return
        there = same_file(lm.path, midi)  # the project sits beside its MIDI already: nothing to copy
        if not there:
            text = tr("load.share_ask", size=f"{lm.mf.size / 1e6:,.1f}", name=os.path.basename(midi),
                      folder=os.path.dirname(midi))
            if os.path.exists(midi):
                text += "\n\n" + tr("load.share_replace", name=os.path.basename(midi))
            if not messagebox.askyesno(tr("project.spiderweb"), text, parent=self):
                return
            try:
                lm.mf.same()
            except MidiError:
                messagebox.showerror(tr("project.spiderweb"), tr("load.export_gone", path=lm.path), parent=self)
                return
        # the project as it is now: New / Open while the copy runs changes nothing shared
        data = json.loads(json.dumps(self.project_data()))
        job = self._exporting = {"done": 0, "total": lm.mf.size, "error": None, "finished": there, "cancel": False}

        def run():
            tmp = midi + ".tmp"
            try:
                with open(lm.path, "rb") as src, open(tmp, "wb") as dst:
                    while True:
                        if job["cancel"]:
                            raise Cancelled()
                        piece = src.read(16 << 20)
                        if not piece:
                            break
                        dst.write(piece)
                        job["done"] += len(piece)
                lm.mf.same()  # changed while it was copied: the copy isn't kept
                if job["done"] != lm.mf.size:
                    raise FileChanged()
                os.replace(tmp, midi)
            except BaseException as e:
                job["error"] = e
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            job["finished"] = True

        def poll():
            if not job["finished"]:
                self.busy(tr("load.sharing", pct=int(100 * job["done"] / max(1, job["total"]))))
                self.after(100, poll)
                return
            self._exporting = None
            self.after_idle(self.lanes_after_export)
            self.busy(None)
            e = job["error"]
            if isinstance(e, Cancelled):
                return
            if e is None:
                try:
                    self.write_json(path, midi=midi, data=data)
                except OSError as e2:
                    e = e2
            if isinstance(e, FileChanged):
                messagebox.showerror(tr("project.spiderweb"), tr("load.export_gone", path=lm.path), parent=self)
            elif isinstance(e, OSError):
                messagebox.showerror(tr("project.spiderweb"), couldnt_save(e))
            elif e is not None:
                write_log(type(e), e, e.__traceback__, "(saving a copy for sharing)")
                messagebox.showerror(tr("project.spiderweb"), tr("load.export_failed", e=e))
            else:
                messagebox.showinfo(tr("project.spiderweb"), tr("load.shared", path=path, name=os.path.basename(midi)),
                                    parent=self)
        if not there:
            threading.Thread(target=run, daemon=True, name="copy loaded midi").start()
        poll()

    def generate(self):
        self.colour_edit_leave()  # a colour step being edited: the whole result is written
        if self.loaded is not None:
            return self.export_loaded()
        if self.midi_link is not None:  # its MIDI isn't loaded: the file holds the notes, nothing to export without it
            if messagebox.askyesno(tr("project.spiderweb"), tr("load.export_missing", path=self.midi_link["path"]),
                                   parent=self):
                from window.load_midi import find_loaded
                find_loaded(self)
            return
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError as e:
            messagebox.showerror(tr("project.spiderweb"), str(e))
            return
        out = self.outgoing()  # + wrapped kept notes
        if not len(out):
            messagebox.showerror(tr("project.spiderweb"),
                                 tr("project.no_notes_yet_draw_something_inside", keys=self.keys - 1))
            return
        tracks = len(track_slots(out, self.pad_tracks(), self.least_tracks())) + len(self.with_file_tracks())
        if tracks > MAX_TRACKS:
            messagebox.showerror(tr("project.spiderweb"), tr("project.too_many_tracks", tracks=tracks, most=MAX_TRACKS))
            return
        if not ask_big(self, "midi", len(out)):
            return
        path = output_path(self.pvar["output"].get())
        quiet = self.may_overwrite(path)  # asked like the Output file dialog does; not for our own last file
        if not quiet:
            return
        cc = self.cc_messages(ppq, bpm)
        try:  # the tempo worked out before writing: its own message, never a crash
            notes, cc, plan = self.tempo_timed(ppq, bpm, beats, cc, lazy=True)
        except MemoryError:
            messagebox.showerror(tr("project.spiderweb"), tr("big_ask.out_of_memory"), parent=self)
            return
        except MidiError as e:
            messagebox.showerror(tr("project.spiderweb"), tr(e.key, **e.info), parent=self)
            return
        # asked on the file's own waits, after Keep timing moved the notes: a part drawn far faster than heard stretches
        # them
        if long_silences(notes, plan["tick_map"]) and not messagebox.askokcancel(
                tr("project.spiderweb"), tr("project.long_silences", ppq=ppq, beats=MAX_DELTA // ppq), icon="warning"):
            return
        # everything read from the window now; a helper thread writes the file
        use10, pad, own = self.picture_use10, self.pad_tracks(), self.with_file_tracks()
        least, filled = self.least_tracks(), self.filled_slots(notes)
        gen = getattr(self, "_project_gen", 0)
        # the message's lines, worked out from what is written now, not later
        channels = tracks  # tracks written in every mode: pastes / your tracks make several in Single too
        note = (tr("project.ppq_many_midi_programs_can_t", ppq=ppq, PPQ_WARN=PPQ_WARN)
                if ppq >= PPQ_WARN else "")
        if (out[:, 2] > 127).any():
            note += tr("project.it_has_keys_above_127_256")
        if slot_ports(auto_count(out[:, 4]), cc, use10):  # as write_midi decides
            note += tr("project.ports_midi_edo" if engine.edo_lanes else "project.ports_midi")
        mixed = self.track_list.mixed_note()  # tracks holding several channels: no longer one each
        note += mixed + self.tempo_notes(plan) + self.cc_note(cc, True)

        def finish():
            if gen == getattr(self, "_project_gen", 0):  # another project came in meanwhile: not remembered
                self.wrote_file(path)
            self.say_saved(quiet, path, tr("project.saved_notes_mixed" if mixed
                                           else "project.saved_notes_on_track_s_one",
                                           notes=trn("n.notes", len(notes), n=len(notes)),
                                           tracks=trn("n.tracks", channels, n=channels), path=path, note=note),
                           warn=bool(note))
        self.write_out_later(path, "project.saving_midi",  # millions of notes take a few seconds
                             lambda: write_midi(path, ppq, bpm, beats, notes, use10, pad, cc, plan["events"],
                                                plan["sigs"], plan["keys"], own=own, least=least, filled=filled,
                                                tick_map=plan["tick_map"]), finish)

    def tempo_notes(self, plan):
        """Warning lines about the Tempo pane for the export message, from file_plan."""
        note = ""
        if plan["bad"]:
            note += tr("project.tempo_catch_failed", where=", ".join(self.bar_text(b) for b in plan["bad"]))
        if plan["jumps"]:
            note += tr("project.tempo_jump_notes", where=", ".join(self.bar_text(b) for b in plan["jumps"][:5]))
        if plan["hz"]:
            note += tr("project.tempo_hz", where=self.bar_text(plan["hz"][0]))
        if plan["dense"]:
            note += tr("project.tempo_dense", where=self.bar_text(plan["dense"][0]))
        if plan.get("unfit"):
            note += tr("project.tempo_unfit", where=self.bar_text(plan["unfit"][0]))
        if plan.get("coarse"):  # a long curved catch-up stepped longer than its Interval (tempo._catch_long)
            note += tr("project.tempo_catch_coarse", where=self.bar_text(plan["coarse"][0]))
        if plan.get("coarse_keep"):  # a long Keep timing part's curve stepped longer (tempo_file._long_gaps)
            note += tr("project.tempo_keep_coarse", where=self.bar_text(plan["coarse_keep"][0]))
        if plan.get("moved"):  # bar carry-over (user 2026-10-24): no surprises in the export
            note += tr("project.tempo_moved", where=self.bar_text(plan["moved"][0]))
        if plan.get("bars_cut") is not None:  # Fit bar lines stops at tempo_file.BARS_MOST bars
            from notes.tempo_file import BARS_MOST
            note += tr("project.tempo_bars_cut", bars=f"{BARS_MOST:,}", where=self.bar_text(plan["bars_cut"]))
        if plan.get("gave"):  # a heads-up only (user 2026-10-23)
            n = plan.get("gave_n") or len(plan["gave"])
            note += trn("project.tempo_cc_gave", n, n=n, where=self.bar_text(plan["gave"][0]))
        return note

    def tempo_timed(self, ppq, bpm, beats, cc, notes=None, upto=None, lazy=False):
        """(notes, cc, plan) for the MIDI file: the notes and CC moved by Keep timing. notes: the ones going out
        (default every note). upto: ticks up to here (Copy to Domino). lazy: notes come back unmoved; plan tick_map
        moves them."""
        notes = self.outgoing() if notes is None else notes  # + wrapped kept notes (App.outgoing)
        # Hz basses with finer gates inside Keep timing parts: made again on the file's ticks, after the other notes
        # (hz_fine.py)
        fine = fine_owners(self.shapes) if len(notes) else []
        parts = finer_parts(self.tempo, bpm, ppq, int(notes[:, 1].max())) if fine else []
        anchors = notes[~swapped(notes, fine, parts)] if parts else notes
        if has_tempo(self.tempo):  # each column sorted on its own: joined, it took 2 x 16 bytes a note
            ticks = sorted_union([sorted_union([anchors[:, 0]]), sorted_union([anchors[:, 1]])])  # np.unique hashes
            # took ~4 s a column at 16 M notes
            loose = np.concatenate([np.zeros(0, np.int64)] + [np.array([m[0] for m in ms], np.int64)
                                                             for ms in cc.values()])  # CC: give way (user)
            if upto is not None:
                ticks, loose = ticks[ticks <= upto], loose[loose <= upto]
        else:  # no tempo line: file_plan reads none of them
            ticks = loose = np.zeros(0, np.int64)
        if has_tempo(self.tempo):  # a long Keep timing part of many notes takes a moment
            self.busy(tr("project.tempo_working"))
        try:
            plan = file_plan(self.tempo, bpm, ppq, beats, ticks, anchors[:, 0], None, loose)
        finally:
            if has_tempo(self.tempo):
                self.busy(None)
        # a Hz bass follows the tempo it was made for (user 2026-10-23): warn when made for another tempo than now, from
        # its first note
        if plan["gave"]:  # counted as messages, not ticks: 15 tracks' CC on one tick are 15
            plan["gave_n"] = int(np.isin(loose, np.rint(np.array(plan["gave"]) * ppq).astype(np.int64)).sum())
        stale = [i for i, sh in enumerate(self.shapes) if sh.get("hz") and self.hz_out_of_tune(sh)]
        on = notes[np.isin(notes[:, 5], stale), 0] if stale else ()
        plan["hz"] = [int(on.min()) / ppq] if len(on) else []
        plan["tick_map"] = None
        if self.tempo.get("points") and any(len(p) > 5 and p[5] is True for p in self.tempo["points"]):
            if lazy and not parts and len(notes) >= LAZY_FROM and (
                    len(notes) >= LAZY_PER_TRACK * (MAX_TRACKS + 1) or  # that many notes always pass
                    len(notes) >= LAZY_PER_TRACK * _track_count(notes[:, 4])):  # the writer moves them a job of tracks
                # at a time
                plan["tick_map"] = plan["map"]
                return notes, timed_ticks(plan, notes[:0], cc)[1], plan
            moved, cc = timed_ticks(plan, notes, cc)
            if parts:
                mode = self.channel_mode.get()

                def made(i, p):  # shape i's notes and tracks as the piano roll makes them, at PPQ p
                    sh = self.shapes[i] if mode == "auto" else one_voice(self.shapes[i])
                    if self.rounds_apart() and has_colours(sh):
                        sh = dict(sh, _rounds=True)
                    return shape_notes_tracks(sh, p, self.keys)
                moved = finer_notes(fine, notes, moved, parts, self.tempo, bpm, ppq, plan["events"], made, mode)
            notes = moved
        return notes, cc, plan

    def cc_messages(self, ppq, bpm, only=None, plain=False):
        """Hz CC lines as MIDI messages on each note's slot: {slot: [(tick, status, data 1, data 2)]}. only: shapes to
        take (None: all); pasted passengers too (Multi channel, or shapes on tracks). 5th part: (tag, body) = Domino's
        event (last message only); False = MIDI-only."""
        # the export's layout (App.outgoing_layout); plain: the piano roll's, as shown
        laid, voice_slots = (self.rendered, self.voice_slots) if plain else self.outgoing_layout()
        out = slot_events(self.shapes, laid, ppq, bpm, only, voice_slots)
        added = set()
        auto = self.channel_mode.get() == "auto"
        groups = {}  # a paste or a lone shape -> (its shapes, latest values)
        for i, sh in enumerate(self.shapes):
            slots = voice_slots.get(i) if "cc" in sh and (only is None or i in only) else None
            if slots is None and auto and "cc" in sh and sh.get("own_slots") and (only is None or i in only):
                # a copy whose tracks are its slots, made with the channel rule of its time: moved like its notes
                ks = sorted({e[1] for e in unpack_cc(sh["cc"])})
                slots = dict(zip(ks, np.asarray(as_used(np.asarray(ks, np.int64), slot_rule(sh),
                                                        self.picture_use10)).tolist()))
            if not slots:
                continue
            paste = sh.get("paste")
            if (paste or ("one", i)) not in groups:  # every piece of one paste counts, CCs or not
                groups[paste or ("one", i)] = ([j for j, s in enumerate(self.shapes) if s.get("paste") == paste]
                                               if paste else [i], {})
            group = groups[paste or ("one", i)]

            def add(slot, t, tag, body):
                msgs = midi_messages(tag, body) or [(None, 0, 0)]
                out.setdefault(int(slot), []).extend(
                    (t, s, a, b, (tag, body) if k == len(msgs) - 1 else False) for k, (s, a, b) in enumerate(msgs))
                added.add(int(slot))
                for s, a, b in msgs:  # each CC's or the bend's latest value on the slot: (tick, value)
                    k = a if s == 0xB0 else "bend" if s == 0xE0 else None
                    if k is not None and t >= group[1].get((int(slot), k), (-1,))[0]:
                        group[1][int(slot), k] = (t, b if s == 0xB0 else a | b << 7)

            events = placed(sh, unpack_notes(sh["notes"]), ppq)
            for t, track, tag, body in events:
                slot = slots.get(track)
                if slot is not None:  # a track without notes here has no channel to go on
                    add(slot, t, tag, body)
            strips = voice_slots.get(("strips", i))
            if strips:  # Channel per strip: each later strip's channel gets its track's values at its start, then its
                # events while it sounds
                by_track = {}  # each track's events in order, in one pass
                for e in events:
                    by_track.setdefault(e[1], []).append(e)
                for track, slot in slots.items():
                    mine = by_track.get(track, [])
                    for s, s0, s1, before, during in strip_parts(mine, (strips.get(int(slot)) or ())[1:]):
                        for e in before:  # the latest of each kind before the strip starts, in their order
                            add(s, s0, e[2], e[3])
                        for e in during:
                            add(s, e[0], e[2], e[3])
        for us, last in groups.values():
            self.cc_put_back(us, last, out, only)
        for slot in added:
            out[slot].sort(key=lambda e: e[0])
        return out

    def shown_cc(self):
        """The CC messages to show on the track list and ruler, cached per notes change; {} when no shape sends any
        (user 2026-10-29: CC events never silent)."""
        key = (id(self.rendered), self.ppq, self.channel_mode.get())
        got = getattr(self, "_shown_cc", None)
        if got is None or got[0] != key:
            from notes.hzbass import has_cc
            sends = any("cc" in sh or sh.get("kind") is not None and has_cc(sh.get("hz") or {}) for sh in self.shapes)
            got = self._shown_cc = (key, self.cc_messages(self.ppq, self.tempo_pane.base()) if sends else {})
        return got[1]

    def cc_put_back(self, us, last, out, only=None):
        """At the end of pasted shapes us (one paste), puts back the CCs they left changed on each slot, when other
        notes use that channel after (user 2026-10-22: alone, a round trip stays exactly as it was). last: {(slot, CC or
        "bend"): (tick, value)}; only: these shapes' numbers, None = all."""
        r = self.rendered
        if only is not None:
            r = r[np.isin(r[:, 5], sorted(set(only) | set(us)))]
        for (slot, k), (_, v) in sorted(last.items(), key=lambda e: str(e[0])):
            on = r[r[:, 4] == slot]
            ours = np.isin(on[:, 5], us)
            if not ours.any():
                continue
            end = int(on[ours, 1].max())
            if not (~ours & (on[:, 0] >= end)).any():
                continue
            if k == "bend":
                if v != 8192:
                    out[slot].append((end, 0xE0, 0, 64))
            elif k not in STAY and k in USUAL and v != USUAL[k]:
                out[slot].append((end, 0xB0, k, USUAL[k]))

    def cc_note(self, cc, midi=False, shapes=None):
        """Export message line on pasted CCs (outside Multi channel only). midi: skip Domino's own events. shapes: those
        going out."""
        mine = [sh for sh in (self.shapes if shapes is None else shapes) if "cc" in sh]
        if not mine:
            return ""
        laid = {id(self.shapes[i]) for i in self.voice_slots if isinstance(i, int) and i < len(self.shapes)}
        if self.channel_mode.get() != "auto" and any(id(sh) not in laid for sh in mine):  # (shapes on tracks: their CCs
        # are written anyway)
            return tr("project.cc_single_channel")
        own = sum(1 for ms in cc.values() for e in ms if e[1] is None) if midi else 0
        return trn("project.cc_left_out_midi", own, n=own) if own else ""

    def may_overwrite(self, path):
        """Export's replace question: True = new or the user said yes (user 2026-11-23); "quiet" = Spiderweb's own file,
        unchanged since it wrote it, no question; False = don't write."""
        if not os.path.exists(path):
            return True
        if self.written_files.get(os.path.normcase(os.path.normpath(path))) == file_stamp(path):
            return "quiet"
        return messagebox.askyesno(tr("project.confirm_save_as"), tr("project.already_exists_do_you_want_to",
                                                                     basename=os.path.basename(path)),
                                   icon="warning", default="no", parent=self)

    def wrote_file(self, path):
        stamp = file_stamp(path)
        if stamp is not None:
            self.written_files[os.path.normcase(os.path.normpath(path))] = stamp

    def say_saved(self, quiet, path, text, warn=False, show=None):
        """Shows the done message; a quiet re-export with no warnings only updates the status line."""
        if quiet == "quiet" and not warn:
            self.status.config(text=tr("project.saved_again", name=os.path.basename(path)))
        else:
            (show or messagebox.showinfo)(tr("project.spiderweb"), text, parent=self)

    def write_out_later(self, path, busy, write, done):
        """Writes path on a helper thread (write() reads no window); done() runs on the window's thread; failures are
        shown plainly."""
        if self.writing("export"):
            self.__dict__.setdefault("_export_queue", []).append((path, busy, write, done))
            self.status.config(text=tr("project.export_queued"))
            return

        def job():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write()

        def finished(e):
            try:
                if e is None:
                    done()
                elif isinstance(e, OSError):
                    messagebox.showerror(tr("project.spiderweb"), couldnt_save(e))
                elif isinstance(e, MemoryError):
                    messagebox.showerror(tr("project.spiderweb"), tr("big_ask.out_of_memory"))
                else:
                    raise e
            finally:
                waiting = self.__dict__.get("_export_queue")
                if waiting:
                    self.write_out_later(*waiting.pop(0))
        self.bg_write(job, finished, tr(busy), "export", path)

    def export_dms(self):
        """Writes a .dms (Domino's song file, PPQ up to 65535) beside the MIDI file; asks before replacing, like Export
        MIDI."""
        self.colour_edit_leave()  # Ends a colour edit in progress: the whole result is written.
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError as e:
            messagebox.showerror(tr("project.spiderweb"), str(e))
            return
        self.catch_up_notes(late=False)
        notes = self.outgoing()  # Includes wrapped kept notes.
        high = int((notes[:, 2] > 127).sum()) if self.keys > 128 else 0  # Notes above key 127 (Domino has 128 keys).
        mod = high and self.domino256.get()  # Kept only when Domino's 256-key mod is on.
        if not len(notes) or high == len(notes) and not mod:
            messagebox.showerror(tr("project.spiderweb"),
                                 tr("project.no_notes_yet_draw_something_inside", keys=min(self.keys, 128) - 1)
                                 + self.loaded_left_out())
            return
        # Worked out with every note, as Export MIDI does (files line up tick for tick); keys Domino lacks are dropped
        # after.
        notes, cc, plan = self.tempo_timed(ppq, bpm, beats, self.cc_messages(ppq, bpm))
        if high and not mod:
            notes = notes[notes[:, 2] <= 127]
        if int(notes[:, 1].max()) > LONGEST:
            messagebox.showerror(tr("project.spiderweb"), tr("project.too_long_for_domino", longest=LONGEST))
            return
        if len(notes) > MOST_NOTES:
            messagebox.showerror(tr("project.spiderweb"), tr("project.too_many_for_dms", notes=len(notes), most=MOST_NOTES))
            return
        if not ask_big(self, "dms", len(notes)):
            return
        notes, long = cut_gates(notes)
        path = dms_path(output_path(self.pvar["output"].get()))
        quiet = self.may_overwrite(path)
        if not quiet:
            return
        # Changes past the song's end make no sound: left out (Domino's ticks stop); signatures too, without a tempo
        # line.
        last = min(max([int(notes[:, 1].max())] + [ms[-1][0] for ms in cc.values() if ms]) + beats * ppq, LONGEST)
        tempo = rows_where(plan["events"], upto=last) if has_tempo(self.tempo) else None
        sigs = rows_where(plan["sigs"], upto=last)  # Rows, not arrays: tempo_items thins arrays.
        keys = [k for k in plan["keys"] if k[0] <= last]
        # Everything is read from the window here; the helper thread only writes.
        use10, pad, own, drums = self.picture_use10, self.pad_tracks(), self.with_file_tracks(), not self.all16()
        least, filled = self.least_tracks(), self.filled_slots(notes)
        gen = getattr(self, "_project_gen", 0)
        # The message is worked out from what is written, not the window at the end.
        tracks = len(track_slots(notes, pad, least)) + len(own)
        ports = slot_ports(auto_count(notes[:, 4]), cc, use10)  # As dms_data decides.
        mixed, left_out = self.track_list.mixed_note(domino=True), self.loaded_left_out()
        text = (tr("project.saved_dms", notes=trn("n.notes", len(notes), n=len(notes)),
                   tracks=trn("n.tracks", tracks, n=tracks), path=path)
                + (tr("project.dms_keys_256") if mod else
                   trn("project.notes_above_key_127_left_out", high, high=high) if high else "")
                + (trn("project.dms_long_gates", long, long=long, most=GATE_MAX) if long else "")
                + (tr("project.ports_dms_edo" if engine.edo_lanes else "project.ports_dms") if ports else "")
                + mixed + left_out)
        _, slow, thin = tempo_items(tempo) if tempo else (b"", 0, False)
        warn = (self.tempo_notes(plan) + (tr("project.dms_tempo_slow") if slow else "")
                + (tr("project.dms_tempo_thinned") if thin else "") + self.cc_note(cc))
        bad = bool(long or ports or warn)
        loaded_now = self.loaded is not None

        def finish():
            if gen == getattr(self, "_project_gen", 0):  # Not remembered if another project came in meanwhile.
                self.wrote_file(path)
            self.say_saved(quiet, path, text + warn, warn=bad or high or mod or loaded_now or bool(mixed),
                           show=messagebox.showwarning if bad else None)
        self.write_out_later(path, "project.saving_dms", lambda: write_bytes(
            path, dms_data(notes, ppq, bpm, beats, use10, drums=drums, pad=pad, cc=cc, tempo=tempo, sigs=sigs,
                           keys=keys, own=own, least=least, typed=plan.get("typed"), filled=filled)), finish)

    def loaded_left_out(self, short=False):
        """The Domino messages' line when a MIDI is loaded: only its shapes go to Domino, never its notes."""
        if self.loaded is None and self.midi_link is None:
            return ""
        return tr("load.domino_short" if short else "load.domino_left_out")

    def list_boxed(self):
        """Which of rendered's notes start inside the track list's kept Select boxes, else None; Copy to Domino copies
        only those (user 2026-10-26: "copy only the selected area")."""
        from window.track_tempo import note_boxes
        if not self.tracks_shown() or not note_boxes(self.track_list.boxes):
            return None
        from window.track_moves import boxed
        return boxed(self, note_boxes(self.track_list.boxes))

    def copied_whole(self):
        """True when a Domino copy takes the tempo along: all shapes picked by Ctrl+A and nothing since (user
        2026-11-01), or a Select box on the Conductor row or a ruler band (user 2026-11-05)."""
        tl = getattr(self, "track_list", None)
        if self.tracks_shown() and tl is not None and tl.boxes:
            from window.track_tempo import tempo_spans
            return bool(tempo_spans(tl.boxes))
        return bool(self.sels) and getattr(self, "picked_all", None) == frozenset(self.sels)

    def tempo_for_domino(self, lo, hi):
        """The Conductor stretch lo..hi (beats) as Domino clipboard bytes, a Conductor track alone (user 2026-11-01) ->
        (raw, status text). Time / key signatures only from a bar line."""
        ppq, bpm, beats = self.read_project()
        top = round(max(hi, lo) * ppq)
        plan = self.tempo_timed(ppq, bpm, beats, {}, upto=top)[2]
        first, end = (int(t) for t in plan["map"](np.array([round(lo * ppq), top], np.int64)).tolist())
        end = max(end, first + 1)
        items, slow, thin = tempo_items(plan["events"], domino_sigs(plan["sigs"], first, ppq), first, end,
                                        plan["keys"], plan.get("typed"))
        return conductor_clip(ppq, items, end - first), slow, thin

    def tempo_to_domino(self, clip, quiet):
        """Puts the Conductor pane's copy (clip) on the clipboard for Domino; quiet: status line only, no message
        boxes."""
        if not clipboard.RAW:
            if not quiet:
                messagebox.showinfo(tr("project.spiderweb"), tr("project.notes_clipboard_windows_only"))
            return
        try:
            raw, slow, thin = self.tempo_for_domino(clip["from"], clip["from"] + clip["length"])
            copied = put_on_clipboard(raw)
        except (ValueError, MemoryError) as e:
            copied, why = False, (str(e) if isinstance(e, ValueError) else tr("big_ask.out_of_memory"))
        else:
            why = tr("project.couldn_t_use_the_clipboard_another")
        if not copied:
            if quiet:
                self.status.config(text=self.status.cget("text") + tr("app.not_copied_for_domino"))
            else:
                messagebox.showerror(tr("project.spiderweb"), why)
            return
        self.remember_clip()  # So the piano roll's Ctrl+V doesn't paste Domino's notes.
        if quiet:
            self.status.config(text=self.status.cget("text") + tr("app.copied_for_domino_too"))
            return
        self.status.config(text=tr("tempo.copied_for_domino"))
        if slow or thin:
            messagebox.showwarning(tr("project.spiderweb"), tr("tempo.copied_for_domino")
                                   + (tr("project.dms_tempo_slow") if slow else "")
                                   + (tr("project.dms_tempo_thinned") if thin else ""))

    def copy_to_domino(self):
        """Copies the selected shapes' notes (all when none; kept Select boxes: their notes) to the clipboard for
        Domino; a Conductor pane clicked last copies only its tempo."""
        if getattr(self, "key_pane", None) is self.tempo_pane:
            self.tempo_pane.copy(domino=True)
            return
        self.colour_edit_leave()  # Ends a colour edit in progress: the whole result is copied.
        tl = self.track_list
        if self.tracks_shown() and tl.boxes:  # A Select box on the Conductor row alone copies only its stretch (user
        # 2026-11-05).
            from window.track_tempo import note_boxes, tempo_spans
            spans = tempo_spans(tl.boxes)
            if spans and not note_boxes(tl.boxes):
                self.tempo_to_domino({"from": spans[0][0], "length": spans[-1][1] - spans[0][0]}, quiet=False)
                return
        got = self.domino_copy()
        if got is None:
            return
        raw, text, warn = got
        try:
            copied = put_on_clipboard(raw)
        except MemoryError:
            messagebox.showerror(tr("project.spiderweb"), tr("big_ask.out_of_memory"))
            return
        if not copied:
            messagebox.showerror(tr("project.spiderweb"), tr("project.couldn_t_use_the_clipboard_another"))
            return
        self.own_domino_copy = clipboard.copy_count()  # Not asked about its tempo when pasted straight back.
        self.status.config(text=text)
        if warn:
            messagebox.showwarning(tr("project.spiderweb"), text + warn)
        self.tips.show("domino", wait=True)

    def copied_music(self, ppq, bpm, beats):
        """As Export MIDI writes it: "notes" rows; "cc" {slot: messages}; "plan" file_plan or None; "sels" shapes copied
        ([] = all); "heard" first, last note (beats); "time" selection or None; "box" earliest box start or None; None:
        no notes in boxes."""
        # A shape dragged in a big project: its notes wait for the mouse to rest; made now.
        self.catch_up_notes(late=False)
        boxed = self.list_boxed()
        if boxed is not None and not boxed.any():
            return None
        # Includes wrapped kept notes; every way out wraps (user 2026-11-08).
        notes = base = self.outgoing()
        if boxed is not None and notes is not self.rendered:
            from window.track_moves import boxed as boxed_in
            from window.track_tempo import note_boxes as boxes_of
            boxed = boxed_in(self, boxes_of(self.track_list.boxes), notes)
            if not boxed.any():
                return None
        sels = sorted({int(i) for i in np.unique(notes[boxed, 5])}) if boxed is not None else sorted(self.sels)
        only = set(sels) if sels else None
        time, by_time = None, boxed is not None or (bool(sels) and self.time_picked())
        if boxed is not None:
            from window.track_tempo import note_boxes
            boxes = note_boxes(self.track_list.boxes)
            time = min(b["t0"] for b in boxes), max(b["t1"] for b in boxes)
        elif by_time and self.roll.box_kept:
            areas = self.roll.box_kept[0]  # Ruler bands: (beat, top, beat, bottom).
            time = min(min(a[0], a[2]) for a in areas), max(max(a[0], a[2]) for a in areas)
        if sels and not by_time:  # Shapes picked by click or Select box leave their pasted CC events behind (user
            # 2026-10-29); Hz bass CC lines go along (user 2026-10-21).
            laid, voice_slots = self.outgoing_layout() if boxed is None else (self.rendered, self.voice_slots)
            cc = slot_events(self.shapes, laid, ppq, bpm, only, voice_slots)
        else:
            cc = self.cc_messages(ppq, bpm, only)  # Export's layout; the notes are outgoing()'s.
        if time is not None:
            time = edge_tick(time[0], ppq), edge_tick(time[1], ppq)
        # Left side of the earliest Select box, ruler band or track list box: Domino's "From the select box" start.
        kept = getattr(self.roll, "kept_box", lambda: None)() if sels and boxed is None else None
        box = (min(b["t0"] for b in boxes) if boxed is not None else
               min(min(a[0], a[2]) for a in kept) if kept else None)
        box = None if box is None else round(max(box, 0) * ppq)
        if boxed is not None:  # CC lines only on the box's rows and time, not other tracks' controllers.
            spans = [(edge_tick(b["t0"], ppq), edge_tick(b["t1"], ppq), b["rows"]) for b in boxes]
            slots = sorted(cc)
            rows = dict(zip(slots, self.track_list.rows_of(slots).tolist())) if slots else {}
            cc = {s: [m for m in ms if any(t0 <= m[0] < t1 and (r is None or r[0] <= rows[s] <= r[1])
                                           for t0, t1, r in spans)] for s, ms in cc.items()}
            cc = {s: ms for s, ms in cc.items() if ms}
        plan = None
        if boxed is not None:
            notes = notes[boxed]
        elif sels:
            notes = notes[np.isin(notes[:, 5], sels)]
        heard = (int(notes[:, 0].min()) / ppq, int(notes[:, 1].max()) / ppq) if len(notes) else (0, 0)
        if (has_tempo(self.tempo) or sigs_of(self.tempo) != [DEFAULT_SIG] or self.tempo.get("keysigs")) \
                and len(notes):
            # Tempo and time signatures come too, worked out up to the copy's last note so they line up with Export
            # MIDI.
            upto = max([int(notes[:, 1].max())] + [ms[-1][0] for ms in cc.values() if ms])
            # Up to the end of that bar: bar fitting spreads ticks over the whole bar.
            lines = bar_ticks(self.tempo, ppq, upto, start=upto)  # Only the bars near it: all bars from 0 would take
            # gigabytes on a huge song.
            upto = int(lines[np.searchsorted(lines, upto)]) if upto < lines[-1] else upto
            timed, _, plan = self.tempo_timed(ppq, bpm, beats, self.cc_messages(ppq, bpm), notes=base, upto=upto)
            cc = timed_ticks(plan, notes[:0], cc)[1]  # Notes as the file has them, finer Hz basses too.
            if boxed is not None and len(timed) == len(boxed):
                notes = timed[boxed]
            else:  # Else whole shapes; their Hz basses are made again with finer gates.
                notes = timed[np.isin(timed[:, 5], sels)] if sels else timed
            if time is not None:
                time = tuple(int(t) for t in plan["map"](np.array(time, np.int64)).tolist())
            if box is not None:
                box = int(plan["map"](np.array([box], np.int64))[0])
        return {"notes": notes, "cc": cc, "plan": plan, "sels": sels, "heard": heard, "time": time, "box": box}

    def domino_copy(self, quiet=False, got=False):
        """Domino clipboard bytes -> (raw, status text, warning text), or None (said why). quiet: no boxes or questions;
        a copy that would ask or fails gives "skipped" ("" = nothing to say). got: copied_music's answer, if worked
        out."""
        if not got:
            self.colour_edit_leave()  # Ends a colour edit in progress: the whole result is copied.

        def fail(text, box=messagebox.showerror):
            if quiet:
                return "skipped"
            box(tr("project.spiderweb"), text)
        if not clipboard.RAW:
            return "" if quiet else fail(tr("project.notes_clipboard_windows_only"), messagebox.showinfo)
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError as e:
            return fail(str(e))
        got = self.copied_music(ppq, bpm, beats) if got is False else got
        if got is None:  # A loaded MIDI's notes in the boxes are never copied (status line says why).
            if quiet:
                return ""
            self.status.config(text=tr("tracks.box_empty") + self.loaded_left_out(short=True))
            return
        notes, cc, plan, sels, heard = got["notes"], got["cc"], got["plan"], got["sels"], got["heard"]
        high = int((notes[:, 2] > 127).sum())  # Notes above key 127 (Domino has 128 keys).
        mod = high and self.domino256.get()  # Kept only when Domino's 256-key mod is on.
        if not mod:
            notes = notes[notes[:, 2] <= 127]
        if not len(notes):
            if quiet:
                return fail(None) if high else ""
            messagebox.showerror(tr("project.spiderweb"), (tr("project.no_notes_to_copy_draw_something")
                                 if not sels or high else tr("project.the_selected_shapes_have_no_notes"))
                                 + self.loaded_left_out())
            return
        span = conductor = None
        thin = False  # Thinned tempo for Domino (domino_clip.domino_thin).
        # CCs before the first note: the copy starts at the earliest, so a lead-in keeps its timing.
        early = min([int(notes[:, 0].min())] + [ms[0][0] for ms in cc.values() if ms])
        start = self.domino_start()
        box = got.get("box") if start == "box" else None
        if start == "box" and box is None:  # No Select box: starts like "First note at tick 0" (user 2026-11-20).
            start = "note"
        if box is not None:  # From the earliest box's left side, or earlier if a note or CC sticks out past it.
            first = min(box, early)
            span = first, max(int(notes[:, 1].max()) - first, 1)
            if plan and self.copied_whole():
                conductor, _, thin = tempo_items(plan["events"], domino_sigs(plan["sigs"], first, ppq), first,
                                                 first + span[1], plan["keys"], plan.get("typed"))
        elif plan:  # Bar lines from the file's time signatures; only a "from the bar line" start uses them.
            bar = start == "bar"
            lo, hi = early, int(notes[:, 1].max())
            first = bar_line(plan["sigs"], lo, ppq) if bar else lo
            span = first, max((bar_line(plan["sigs"], hi, ppq, True) if bar else hi) - first, 1)
            # Tempo goes along only with everything picked by Ctrl+A (user 2026-11-01: a Conductor track would shift
            # notes a track down in Domino).
            if self.copied_whole():
                conductor, _, thin = tempo_items(plan["events"], domino_sigs(plan["sigs"], first, ppq), first,
                                                 first + span[1], plan["keys"], plan.get("typed"))
        elif early < int(notes[:, 0].min()):
            first, length = clip_span(notes, beats * ppq, start)
            lead = early if start == "note" else early // (beats * ppq) * beats * ppq
            span = lead, length + first - lead
        first = span[0] if span else clip_span(notes, beats * ppq, start)[0]
        if int(notes[:, 1].max()) - first > LONGEST:  # Longer than this, Domino would call the paste "damaged".
            return fail(tr("project.too_long_to_copy_for_domino", longest=LONGEST))
        if len(notes) > MOST_NOTES:
            return fail(tr("project.too_many_to_copy_for_domino", notes=len(notes), most=MOST_NOTES))
        tracks = len(np.unique(notes[:, 4]))
        pad_from = None
        auto = notes[:, 4][notes[:, 4] < OWN0]  # Tracks added by hand are never padded.
        if self.rows_apart() and len(auto):  # Shapes on rows apart keep the empty tracks between them.
            step = 16 if self.picture_use10 else 15
            pad_from = int(auto.min()) // step * step
            tracks = int(auto.max()) + 1 - pad_from + tracks - len(np.unique(auto))
        if quiet:  # Quiet copy: a question would be asked, so Copy to Domino handles it (no drums question).
            if big_trouble(self, "domino", len(notes))[0]:
                return fail(None)
        # No channel 10 question when "Use channel 10" is on.
        elif not ask_big(self, "domino", len(notes)) or not (self.all16() or ask_drums(self, tracks)):
            return
        self.busy(tr("project.copying_for_domino"))  # Millions of notes take a few seconds.
        notes, long = cut_gates(notes)
        try:
            raw = clip_data(notes, ppq, beats * ppq, start, pad_from, cc, span, conductor,
                            self.with_file_tracks(), self.filled_slots(notes))
        except MemoryError:
            return fail(tr("big_ask.out_of_memory"))
        finally:
            self.busy(None)
        what =((tr("project.one_note") if len(notes) == 1 else tr("project.n_notes", n=len(notes))) if sels else
                trn("project.all_notes", len(notes), n=len(notes)))
        where = (tr("project.the_conductor_track") if conductor is not None else
                 tr("project.the_track") if tracks == 1 else tr("project.the_first_of_tracks", tracks=tracks))
        how = (tr("project.paste_at_the_cursor") if start != "bar" else
               tr("project.double_click_a_bar_line_to"))
        text = (tr("project.copied_for_domino_ppq_in_domino", what=what, ppq=ppq, where=where, how=how)
                + (tr("project.copied_keys_256") if mod else
                   trn("project.notes_above_key_127_left_out", high, high=high) if high else "")
                + (trn("project.long_gates_cut", long, long=long, most=GATE_MAX) if long else "")
                + (tr("project.cc_not_written") if self.cc_note({}, shapes=[self.shapes[i] for i in sels]
                                                                 if sels else None) else "")
                + self.loaded_left_out(short=True))
        warn = ""
        if plan and conductor is not None:  # Tempo warnings as Export to Domino gives them, only for places inside the
            # copy.
            lo, hi = heard
            inside = {k: [b for b in plan[k] if lo <= b <= hi] for k in ("jumps", "hz", "dense", "gave")}
            warn = self.tempo_notes(dict(plan, **inside))
            if conductor and tempo_items(plan["events"])[1]:
                warn += tr("project.dms_tempo_slow")
            if thin:
                warn += tr("project.dms_tempo_thinned")
        return raw, text, warn

    def notes_copy(self, got=False):
        """(bytes or None, why): "" nothing, "windows", "long" (spread too far), "memory". Tick 0 = time selection start
        or first note; tracks from the top list row, empty rows kept. None mid-drag while notes wait to be made (making
        them froze big projects). Never asks."""
        if not clipboard.RAW:
            return None, "windows"
        if self.roll.drag and (self.notes_late or self._late_notes):
            return None, ""
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError:
            return None, ""
        got = self.copied_music(ppq, bpm, beats) if got is False else got
        if got is None:
            return None, ""
        notes, cc, plan, time = got["notes"], got["cc"], got["plan"], got["time"]
        notes = notes[(notes[:, 1] > notes[:, 0]) & (notes[:, 2] >= 0) & (notes[:, 2] <= 255)]
        if not len(notes):
            return None, ""
        first, end = int(notes[:, 0].min()), int(notes[:, 1].max())
        if time is not None:
            first, end = min(first, time[0]), max(end, time[1])
        try:
            raw = notes_clip.pack(*self._notes_parts(notes, cc, plan, first, end, ppq))
        except MemoryError:
            return None, "memory"
        return raw, "" if raw is not None else "long"

    def copy_music(self):
        """copied_music for put_clipboard; False when the project's numbers can't be read."""
        self.colour_edit_leave()  # Ends a colour edit in progress: the whole result is copied.
        try:
            ppq, bpm, beats = self.read_project()
        except ValueError:
            return False
        return self.copied_music(ppq, bpm, beats)

    def _notes_parts(self, notes, cc, plan, first, end, ppq):
        """Notes, cc, plan, first, end, ppq in; notes_clip.pack() arguments out."""
        use10, tl = self.picture_use10, self.track_list
        ev = [(int(m[0]), int(s), m[1], m[2], m[3]) for s, ms in cc.items() for m in ms if m[1] is not None]
        slots = np.unique(np.concatenate([notes[:, 4], np.array([e[1] for e in ev], np.int64)]))
        rows = tl.rows_of(slots)
        known = rows[rows >= 0]
        top = int(known.min()) if len(known) else 0
        spare = int(known.max()) + 1 if len(known) else 0
        for k in np.flatnonzero(rows < 0).tolist():  # Tracks not listed go after the others, one each.
            rows[k], spare = spare, spare + 1
        # Per slot, then looked up for all notes at once: fast with thousands of tracks.
        slot_track, slot_ch = rows - top, channels_of(slots, use10)
        count = int(rows.max()) - top + 1
        listed, ids, files = tl.row_chans(), tl.tracks(), self.file_tracks()
        first_ch = np.full(count, -1, np.int64)
        lead = np.unique(slot_track, return_index=True)  # Each track's lowest slot and its channel.
        first_ch[lead[0]] = slot_ch[lead[1]]
        chans, names, row_ports = [], {}, [0] * count
        for t in range(count):  # Usual channel: the list's first, else its first note's, else the track's own (an empty
        # row between).
            row = top + t
            shown = listed[row] if row < len(listed) else ()
            s = int(ids[row]) if row < len(ids) else None
            own = tl.own_track(s)
            row_ports[t] = tl.port_of(s) if s is not None else 0  # Port from Track Properties.
            if len(shown) or first_ch[t] >= 0:
                chans.append(int(shown[0]) if len(shown) else int(first_ch[t]))
            else:
                chans.append(own["ch"] if own else (tl.part_channel(s) or 0) if s is not None and s < 0 else
                             int(channels_of([s or 0], use10)[0]))
            n = tl.file_at(row) if s is not None else None
            name = own["name"] if own else files.get(n, {}).get("name") if n is not None else None
            if name:
                names[t] = name
        at = np.searchsorted(slots, notes[:, 4])
        tracks, ch = slot_track[at], slot_ch[at]
        ch = np.where(ch == np.array(chans, np.int64)[tracks], notes_clip.OWN_CHANNEL, ch)
        shapes = np.unique(notes[:, 5])
        rows_out = np.stack([notes[:, 0] - first, notes[:, 1] - notes[:, 0], notes[:, 2],
                             np.clip(notes[:, 3], 1, 127), tracks, np.searchsorted(shapes, notes[:, 5]), ch], 1)
        track_of = dict(zip(slots.tolist(), slot_track.tolist()))
        ch_of = dict(zip(slots.tolist(), slot_ch.tolist()))
        pal, colours = self.slots_pal(), {}
        if pal:  # Image to notes: each picture track's colour.
            pics = [i for i in shapes.tolist() if picture_like(self.shapes[i])]
            for s in np.unique(notes[np.isin(notes[:, 5], pics), 4]).tolist():
                if s < len(pal):
                    colours[track_of[s]] = pal[s]
        from roll.roll_shared import COLOURS_16, SLOT_COLORS
        channel_colours = [SLOT_COLORS[int(COLOURS_16[c])][0] for c in range(16)]
        sigs = plan["sigs"] if plan else [(0, 4, 2)]
        tempo = plan["events"] if plan else [(0, round(60_000_000 / 120))]  # No tempo line: 120 BPM.

        def stretch(rows_in):  # the value in force at the start goes to tick 0, then the changes inside the copy
            table = getattr(rows_in, "arr", None)
            if table is not None:  # Rows table: the same rows picked as arrays, not a tuple per row
                a = table[np.lexsort(table.T[::-1])]
                t = a[:, 0]
                i = int(np.searchsorted(t, first, "right"))
                inside = a[(t > first) & (t < end)]
                return ([(0,) + tuple(r[1:]) for r in a[max(0, i - 1):i].tolist()]
                        + [(r[0] - first,) + tuple(r[1:]) for r in inside.tolist()])
            rows_in = sorted(rows_in)
            now = [r for r in rows_in if r[0] <= first][-1:]
            return [(0,) + tuple(r[1:]) for r in now] + [(r[0] - first,) + tuple(r[1:]) for r in rows_in
                                                         if first < r[0] < end]
        ev.sort(key=lambda e: max(e[0] - first, 0))  # stable sort: each track keeps its own order on a tick
        events = (np.array([max(e[0] - first, 0) for e in ev], np.int64),
                  np.array([track_of[e[1]] for e in ev], np.int64),
                  [bytes([e[2] & 0xF0 | ch_of[e[1]], e[3] & 127]) if e[2] & 0xE0 == 0xC0 else
                   bytes([e[2] & 0xF0 | ch_of[e[1]], e[3] & 127, e[4] & 127]) for e in ev]) if ev else None
        ports = None
        if slot_ports(auto_count(notes[:, 4]), cc, use10):  # ports set like the MIDI export and Copy to Domino (CC
        # lines past one round of channels)
            ports = [0] * count
            for s, t in zip(slots.tolist(), slot_track.tolist()):
                ports[t] = ports[t] or slot_port(s, use10)
        if any(row_ports):
            ports = [p or q for p, q in zip(ports or [0] * count, row_ports)]
        return (rows_out, ppq, chans, first - bar_line(sigs, first, ppq), end - first, names, colours,
                channel_colours, stretch(tempo), [(t, top_, 2 ** p) for t, top_, p in stretch(sigs)],
                stretch(plan["keys"]) if plan else [], events, ports)

    def busy(self, text):
        """Status text and busy pointer until busy(None), which restores both."""
        if text is None:
            self.config(cursor="")
            self.update_status()
            self.status.release()  # the busy text is not a message to keep
            return
        self.status.config(text=text)
        self.config(cursor="watch")
        self.update_idletasks()

    def ramp_wait(self, on, what="ramp"):
        """Busy text and pointer while a tempo ramp or catch-up (what = "catch") is worked out; main thread only."""
        if threading.current_thread() is not threading.main_thread():
            return
        saved = self.__dict__.setdefault("_ramp_saved", [])
        if on:  # saves what shows now; restored on off
            saved.append((self.status.cget("text"), str(self.cget("cursor"))))
            self.busy(tr("app.working_catch" if what == "catch" else "app.working_ramp"))
            return
        text, cursor = saved.pop() if saved else ("", "")
        if cursor == "watch":  # still inside another busy step: only its text comes back
            self.status.config(text=text)
            self.update_idletasks()
        else:
            self.busy(None)

    def domino_start(self):
        """Domino start dropdown (copy and paste): "box", "note" or "bar" (see DOMINO_STARTS)."""
        return DOMINO_STARTS[max(self.domino_box.current(), 0)][0]

    def paste_from_domino(self, at=None):
        """Ctrl+V after a Domino copy: the notes become one shape at the play line or beat `at`; tempo changes join the
        Tempo pane, each held to the next (user 2026-10-22)."""
        if not clipboard.RAW:
            messagebox.showinfo(tr("project.spiderweb"), tr("project.notes_clipboard_windows_only"))
            return
        self.busy(tr("project.pasting_from_domino"))  # big pastes take seconds
        cond, shift, sh, from_bar, rides = {}, 0, None, False, []
        try:
            raw = get_from_clipboard()
            notes, their_ppq = read_notes(raw, 255, cond, rides) if raw else (None, None)
            tempos = [] if clipboard.copy_count() == self.own_domino_copy else cond.get("tempo", [])
            high = 0
            if notes is not None and not (self.domino256.get() and self.keys > 128):  # notes above key 127 only with
            # the 256-key mod
                high = int((notes[:, 2] > 127).sum())
                notes = notes[notes[:, 2] <= 127]
            if notes is not None and (len(notes) or tempos):
                if self.domino_start() == "note":  # note: the first note goes on the play line, without the copy's
                # empty lead
                    shift = int(notes[:, 0].min()) if len(notes) else tempos[0][0]
                    if (tempos and tempos[0][0] < shift  # tempo / CC before the first note: start at the copy's start,
                            or rides and min(r[0] for r in rides) < shift):  # as the bar line does:
                        shift, from_bar = 0, True  # none lost (user 2026-10-22)
                    notes[:, 0] -= shift
            if notes is not None and len(notes):
                made = notes_shape(notes, self.ppq, tr("project.pasted_notes"))
                tracks = np.unique(notes[:, 4])  # its tracks' columns, gaps kept: laid from the highlighted track
                made["cols"] = (tracks - tracks.min()).tolist()
                if rides:  # CCs and other events ride along (passengers.py), ticks from the first note
                    t0 = int(notes[:, 0].min()) + shift
                    made["cc"] = pack_cc([(t - t0, k, tag, body) for t, k, tag, body in rides])
                sh = clean_shape({**SHAPE_DEFAULTS, **self.defaults, **made})
        except ValueError as e:
            messagebox.showerror(tr("project.spiderweb"), tr("project.couldn_t_read_the_notes_on", e=e))
            return
        except MemoryError:
            messagebox.showerror(tr("project.spiderweb"), tr("big_ask.out_of_memory"))
            return
        finally:
            self.busy(None)
        if raw is None:
            messagebox.showerror(tr("project.spiderweb"), tr("project.couldn_t_use_the_clipboard_another"))
            return
        if notes is None or not (len(notes) or tempos):
            messagebox.showerror(tr("project.spiderweb"),
                                 tr("project.no_notes_from_domino_on_the") if notes is None else
                                 tr("project.what_was_copied_in_domino_has"))
            return
        if sh is not None and not self.confirm_big([sh]):
            return
        how = None
        if tempos:  # beats from the paste start; the point in effect there goes to 0
            before = [(t, v) for t, v in tempos if t <= shift][-1:]
            tempos = [(0, v) for _, v in before] + [(t - shift, v) for t, v in tempos if t > shift]
            tempos = [(t / self.ppq, clamp_bpm(float(f"{v:.7g}"))) for k, (t, v) in enumerate(tempos)
                      if k == 0 or v != tempos[k - 1][1]]  # Domino's 32-bit BPM: 133.33, not 133.330002
        own = clipboard.copy_count() == self.own_domino_copy  # own copy: its signatures are ours, none taken
        sigs, keys = ([], []) if own else [  # beats from the paste start; the point in effect there goes to 0
            [(max(0, t - shift) / self.ppq, *rest) for k, (t, *rest) in enumerate(rows)
             if t > shift or k + 1 == len(rows) or rows[k + 1][0] > shift] for rows in (cond.get("sigs", []),
                                                                                       cond.get("keys", []))]
        if tempos or sigs or keys:
            # asked when the pane already has points or signatures
            marks = sigs_of(self.tempo) != [list(DEFAULT_SIG)] or bool(self.tempo.get("keysigs"))
            if self.tempo["points"] or marks:
                how = ask_domino(self, len(tempos), sh is not None, marks=not (tempos and self.tempo["points"]))
            else:
                how = "replace"
            if how is None:
                return
            if how == "notes":
                if sh is None:
                    return
                tempos = []
        ends = [int((notes[:, 0] + notes[:, 1]).max())] if len(notes) else []
        length = max([(cond.get("length", 0) - shift) / self.ppq, 1 / self.ppq] + [e / self.ppq for e in ends]
                     + [b for b, _ in tempos])  # length Replace takes: the copy's, or past its last note / tempo
        if at is None:
            at, sb = self.playhead, self.snap_beats()
            if sb:
                at = round(at / sb) * sb
        self.roll.cancel_draft()
        self.busy(tr("project.pasting_from_domino"))
        try:
            if sh is not None:  # into the highlighted track; several tracks fill down, as in Domino
                self.add_copies([sh], at, tr("project.paste_from_domino"))
            if tempos:  # pane has no points: tempo goes in as Replace
                self.tempo_pane.put_domino(tempos, at, length, how if self.tempo["points"] else "replace", sh is None)
            if how != "notes" and (sigs or keys):  # signatures in the same undo step
                self.tempo_pane.put_domino_sigs(sigs, keys, at, length, how or "replace")
        finally:
            self.busy(None)
        n = len(notes)
        note = (tr("project.they_were_copied_at_ppq_ticks", their_ppq=their_ppq) if their_ppq and their_ppq != self.ppq
                else "") + (trn("project.notes_above_key_127_left_out", high, high=high) if high else "") + (
            tr("project.pasted_from_copy_start") if from_bar else "") + (
            tr("project.cc_not_written") if sh is not None and "cc" in sh and self.cc_note({}, shapes=[sh]) else "")
        if sh is None:
            self.status.config(text=trn("project.pasted_tempo_from_domino", len(tempos), n=len(tempos)) + note)
        else:
            tempo = trn("project.pasted_tempo_too", len(tempos), n=len(tempos)) if tempos else (
                tr("project.pasted_tempo_left_out") if how == "notes" else "")
            self.status.config(text=(tr("project.pasted_one_note_from_domino", note=note) if n == 1 else
                                     tr("project.pasted_note_from_domino_as_one", n=n, note=note)) + tempo)
        self.tips.show("domino", wait=True)
