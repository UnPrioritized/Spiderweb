"""
Turns drawn shapes into MIDI notes: what a shape is, its notes, and fixing overlaps / picking channels.

The maths for each kind lives in its own file: paths.py (lines, polylines, freehand, curves), custom.py
(custom shapes), funnel.py (funnels), envelope.py (velocities).
"""

import copy
import hashlib
import json
import marshal
import math
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager

import numpy as np

from files.lang import tr
from files.own_tracks import FILE0, FILE_MOST, HAND, ID_MOST, INTO_MOST
from files.speed import key_sort, loops
from notes.custom import (ALIGNS, ENDS,CUSTOM_DEFAULTS, CUSTOM_FLAGS, FILLS, BOX_STROKE, block_notes, check_notes,
                          clean_curve, clean_cycle,
                          clean_strokes, custom_notes_groups, custom_strokes, cycle_turns, cycling)
from notes.between import KINDS as BETWEEN_KINDS, clean_between
from notes.envelope import env_values, velocity_env
from notes.loaded import clean_extract
from notes.joined import clean_joined, is_joined, joined_paths
from notes.hzbass import (HZ_KINDS, clean_hz, heard_layers, layers_of, left_edge, note_lengths, own_channels,
                          velocity_parts, with_layers, without_cc)
from notes.hz_cc import cc_fall, ring_of, voice_hz, voices
from notes.funnel import clean_funnel, clean_starts, funnel_notes, funnel_strokes, old_funnel
from notes.arc import arc_k, arc_points
from notes.gliss import bent, clean_gliss, for_new, gliss_notes
from notes.areas import clean_areas
from notes.nested import clean_nested
from notes.tiles import clean_tiles
from notes.ripples import clean_ripples, free_span, grows_free
from notes.chop import apply_chop
from notes.claw import apply_claw
from notes.copypath import apply_path
from notes.fx import (at_step, clean_fx, flip_shape, glue_from, groups, idle, is_page, mirrored, notes_box, pages, reverse_velocity, swapped, toggled,
                      turn_notes, turn_pts, turn_shape, velocities)
from notes.gaterange import clean_range
from notes.gateflip import is_flipped as is_gate_flipped, is_pasted_flipped, mirrored_runs, unflipped_starts
from notes.merge import (LAP as merge_lap, clean_merge, clean_unmerge, recipe_notes,
                         reshaped_notes as merge_reshaped, turned_notes as merge_turned, with_rounds as merge_rounds)
from notes.glue import apply_glue, clean_glue, glue_box
from notes.strum import apply_strum
from notes.trim import apply_trim
from notes.wrap import apply_wrap
from notes.recolour import (KEEP, PAGE, SPLIT, box_of, can_recolour, clean_recolour, is_recoloured, page_split, recoloured,
                            rule_of, without_recolour)
from notes.subtract import clean_subtract, is_subtracted, side_used, subtracted
from notes.extend import clean_extend, extended, is_extended
from notes.sustain import auto_gap, clean_sustain, cut_by, held, is_sustained, sustain_on
from notes.bezier import anchor_count, sample
from notes.paths import SNAP_ENDS, dedupe, dot_segment_notes, path_notes, rows_up_to, snap_steps
from notes.pattern import FORMULA_KINDS, clean_pattern, clean_shape_formula, formed_paths
from notes.custom import ROUND, block_shift, strokes_json, even_on, frame_upright, notes_resampled, pack_notes, unpack_notes
from notes.picture import clean_picture, turned_notes
from notes.polygon import clean_polygon, polygon_strokes
from notes.mask import clean_mask, is_mask
from notes.passengers import check_cc
from notes.strips import clean_strips
from notes.mould import clip_to, piece_loops
from notes import cut_share
from notes.sliced import (clean_cut, clip_strokes, knife_cut, made_at_cut, moved, moved_by,
                          piece_knives, piece_notes, run_origins, snap_piece, source, steps_kept, whole_made)
from notes.smooth import clean_level, smooth_path
from notes.pen import THICK_MIN, band_reach, clean_pen, clean_thick, clean_ink, pen_k, shape_band, thick_of
from notes.steps import RUNNER, expanded
from notes.text import clean_text, strokes_of, strokes_token
from notes.tumour import LINE_KINDS, clean_tumour, tumour_path
# (moved to engine_slots.py: slots, channels' base lists and overlap fixing; the names used from here)
from notes.engine_slots import (CHANNELS, unique_inverse, assign_slots, stretches, clash_pairs, clash_arrays, shorter,
                              running_max, resolve_overlaps, fixed_already, split_overlaps, across_tracks,
                              CHANNEL_MODES, SPLITS, mapped_slots, unmapped_slot, pushed_solid, in_rounds)  # noqa: E402

KINDS = {"line": tr("engine.line"), "poly": tr("engine.polyline"), "free": tr("engine.freehand"),
         "curve": tr("engine.curve"), "arc": tr("engine.arc"), "custom": tr("engine.custom"),
         "funnel": tr("engine.funnel"), "gliss": tr("engine.glissando")}
POINT_NAMES = {"line": [tr("engine.a"), tr("engine.b")], "gliss": [tr("engine.start"), tr("engine.end")],
               "arc": [tr("engine.start"), tr("engine.through"), tr("engine.end")],
               "funnel": [tr("engine.line_start"), tr("engine.line_end"), tr("engine.wall_1"), tr("engine.wall_2")]}


def point_names(sh):
    """Names for the panel's point boxes, or None if the shape has none."""
    if sh["kind"] == "curve" or bent(sh):  # anchors + handles (bezier.py); a plain curve: Start, Handle 1, Handle 2, End
        pts = sh["pts"]
        if len(pts) == 4:
            return [tr("engine.start"), tr("engine.handle_1"), tr("engine.handle_2"), tr("engine.end")]
        last = anchor_count(pts) - 1
        return [(tr("engine.start") if i == 0 else tr("engine.end") if i // 3 == last else
                 tr("engine.anchor", i=i // 3 + 1)) if i % 3 == 0 else "  " + tr("engine.handle")
                for i in range(len(pts))]
    if sh["kind"] == "funnel":  # extra lines
        return POINT_NAMES["funnel"] + [tr("engine.line_2", k=k, end=end) for k in range(2, len(sh["pts"]) // 2)
                                        for end in ("start", "end")]
    return POINT_NAMES.get(sh["kind"])
SHAPE_DEFAULTS = {"vel0": 127, "vel1": 127, "end_dot": False}

# 31-EDO "Overlaps keep their pitch" (user 2026-11-10; App.sync_edo_lanes sets edo_lanes): Multi channel's slots go
# only on the first channel of each 31-EDO group (1, 4, 7, 11, 14: the others play 2 / 4 octaves up, playback.EDO_LANE),
# then the next port's same five. Only the slot -> channel / port mapping changes; slots, colours, tracks stay.
EDO_SAFE = np.array([0, 3, 6, 10, 13], np.int64)
edo_lanes = False


def channel_round(use10=False):
    """Slots in one round of channels (then the next track / port): 15, 16 with channel 10, 5 with edo_lanes."""
    return len(EDO_SAFE) if edo_lanes else 16 if use10 else len(CHANNELS)
CLASH = 1 << 16  # a track number this or past it: a Hz bass layer's note clashing with another layer's (layered_notes):
#                  its track // CLASH = how many channels past the shape's own (in every Channels mode)
OWN0 = 1 << 32  # a slot this or past it: a track added by hand (files/own_tracks.py), OWN0 + its id * 16 + its
#                 channel (so the channel is slot & 15 everywhere); the automatic slots are all below it


def own_slot(track_id, ch):
    return OWN0 + track_id * 16 + ch


def own_id(slot):
    """The id of the track added by hand that slot (>= OWN0) is."""
    return (slot - OWN0) >> 4


def track_ids(slots):
    """The track list's track ids of notes on these slots: the slot itself; on a track added by hand, HAND + its
    id (files/own_tracks.py); in a loaded MIDI's track n (FILE0 + n), -1 - n."""
    slots = np.asarray(slots, np.int64)
    hand = slots >= OWN0
    if not hand.any():
        return slots
    i = (slots - OWN0) >> 4
    return np.where(hand, np.where(i >= FILE0, FILE0 - 1 - i, HAND + i), slots)


def auto_count(slots):
    """How many automatic slots there are up to the last one used (slots: the notes' slot column): own tracks'
    left out."""
    slots = np.asarray(slots)
    auto = slots[slots < OWN0] if len(slots) and slots.max() >= OWN0 else slots
    return int(auto.max()) + 1 if len(auto) else 0


# ---------------------------------------------------------------- shapes

def make_shape(kind, pts, defaults):
    sh = dict(defaults, kind=kind)
    if kind in ("line", "funnel", "gliss"):
        sh["pts"] = [list(pts[0]), list(pts[-1])]
        if kind == "gliss":  # (its own copy of the settings: the defaults' stay as they are)
            sh["gliss"] = for_new(clean_gliss(defaults.get("gliss")))
        if kind == "funnel":
            sh["starts"] = []  # the line only: the wall is drawn next, then the curves are added
    elif kind == "curve":
        a, b = pts[0], pts[-1]
        mid = (a[0] + b[0]) / 2
        sh["pts"] = [list(a), [mid, a[1]], [mid, b[1]], list(b)]  # gentle S-curve to start with
    else:
        sh["pts"] = [list(p) for p in pts]
    return sh


def clean_basics(sh):
    """vel0 / vel1 / end_dot from a file (a shape, or the defaults for new shapes), made valid: a broken one = its
    default."""
    out = dict(SHAPE_DEFAULTS)
    for k in ("vel0", "vel1"):
        v = sh.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            out[k] = max(1, min(127, v))
    out["end_dot"] = bool(sh.get("end_dot", False))
    return out


FAR = float(1 << 53)  # no number in a shape is ever this big (past any tick a MIDI file holds, still exact as a
# decimal: an Extract's notes keep a huge-tick MIDI's ticks; Infinity / NaN / 1e300 = a changed file)
BEATS_FAR = 1e7  # a shape LONGER than this (months of music) or reaching past this key is a changed file: its notes
KEYS_FAR = 1e4  # alone could take all the memory there is (keys are 0-255; hz_settings.LONGEST for Hz tones)
POS_FAR = float(1 << 46)  # beats: a shape may sit this far out at most (a loaded huge-tick MIDI's end; x PPQ 65535
# still well inside 64 bits)


def sane(x):
    """True if every number in x (a shape or strokes as read from a file: nested dicts and lists) is a real number
    no further than FAR from 0 (a hand-changed Infinity / NaN / 1e300 broke the drawing)."""
    todo = [x]
    while todo:  # (no recursion: a deeply nested file can't run out of stack)
        x = todo.pop()
        if isinstance(x, dict):
            todo.extend(x.values())
        elif isinstance(x, list):
            if len(x) >= SANE_AT_ONCE:  # (a long list of only numbers: looked at in one go)
                ok = numbers_in_reach(x)
                if ok is not None:
                    if not ok:
                        return False
                    continue
            todo.extend(x)
        elif isinstance(x, (int, float)) and not -FAR <= x <= FAR:  # (NaN is never between)
            return False
    return True


SANE_AT_ONCE = 16  # (shorter lists: one by one is quicker)


def numbers_in_reach(x):
    """A list (of lists ...) holding ONLY numbers, all the same length at each level: are they all within FAR of 0?
    None: anything else (text, dicts, ragged rows, a huge whole number): sane looks at it one by one. (A piece of
    a drawing sliced 720 times stores ~720 cuts: one by one, opening took seconds, 2026-11-08.)"""
    try:
        a = np.asarray(x)
    except (ValueError, TypeError, OverflowError):
        return None
    if a.dtype.kind not in "fiub" or a.dtype == object:
        return None
    return bool(((a >= -FAR) & (a <= FAR)).all())


def clean_kept_patterns(kept):
    """A saved shape's "patterns_kept" (custom.shelve_patterns: Nested / Tiles / Ripples settings while another
    Inside fill is picked), each cleaned like the live one, no centre points; {} when nothing usable."""
    if not isinstance(kept, dict):
        return {}
    out = {}
    for key, clean in (("nested", clean_nested), ("tiles", clean_tiles), ("ripples", clean_ripples)):
        c = clean(kept.get(key)) if isinstance(kept.get(key), dict) else None
        if c:
            c.pop("at", None)
            out[key] = c
    return out


_unmade = threading.local()


@contextmanager
def merges_unmade():
    """clean_shape inside (this thread): a merged shape saved without its notes gets a one-note stand-in instead of
    its notes made again (they can be millions: asked about first, counted from its parts, App.note_count). Only
    for counting: the shapes are cleaned again to be used."""
    kept = getattr(_unmade, "on", False)
    _unmade.on = True
    try:
        yield
    finally:
        _unmade.on = kept


BY_SNAP_MOST = 10 ** 4  # the longest "Notes by snap" step, beats
BY_SNAP_LEAST = 1 / 65535  # the shortest, beats (a tick at the highest PPQ; notes use at least a tick anyway)


def snap_name(text):
    """A typed note length like "1/32" or " 3 / 16 " -> "3/16" (whole-note fraction, like the Snap list), else None."""
    m = re.fullmatch(r"\s*(\d{1,3})\s*/\s*(\d{1,3})\s*", text) if isinstance(text, str) else None
    # (only what looks like a note: top 1-100, bottom 1-128 like the Snap list's own; "480/2" = a sum of ticks,
    # hunt 2026-10-28)
    if not m or not 1 <= int(m.group(1)) <= 100 or not 1 <= int(m.group(2)) <= 128:
        return None
    return f"{int(m.group(1))}/{int(m.group(2))}"


def snap_name_beats(name):
    """"3/16" -> its length in beats (quarter notes)."""
    a, b = name.split("/")
    return int(a) * 4 / int(b)


def clean_by_snap(v):
    """A "Notes by snap" step length (beats) from a file, or None (off / unusable)."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return min(max(v, BY_SNAP_LEAST), BY_SNAP_MOST) if math.isfinite(v) and v > 0 else None


def aligned_ch(sh):
    """{"into_ch", "into_home"} kept one per "into" entry (colours laid again change into's length: App.fit_into):
    cut to it, or filled with -1 (= the track's channel); a shape without into_ch: {}. Without into_home: none."""
    chs, into = sh.get("into_ch"), sh.get("into")
    if not isinstance(chs, list) or not isinstance(into, list):
        return {}
    n = len(into)
    out = {"into_ch": (list(chs) + [-1] * n)[:n]}
    home = sh.get("into_home")
    if isinstance(home, list):
        out["into_home"] = (list(home) + [-1] * n)[:n]
    return out


def rest_ch(sh):
    """(channels, homes) of the colours gone for now (sh["into_rest"], App.fit_into), one per entry like aligned_ch
    (-1 = the track's channel): kept so a colour coming back plays on the channel it had in a folder (hunt C
    2026-10-28). Missing / stale ones (into_rest cleared elsewhere) cut or filled to its length."""
    n = len(sh.get("into_rest") or []) if isinstance(sh.get("into_rest"), list) else 0
    chs, home = sh.get("into_rest_ch"), sh.get("into_rest_home")
    chs = [c if type(c) is int and -1 <= c <= 15 else -1 for c in chs] if isinstance(chs, list) else []
    home = [v if type(v) is int else -1 for v in home] if isinstance(home, list) else []
    return (chs + [-1] * n)[:n], (home + [-1] * n)[:n]


OWN_NAME_MOST = 100  # letters in a shape's own name (Shapes list rename)


def clean_own_name(v):
    """A shape's own name made valid: one line, trimmed, at most OWN_NAME_MOST letters; None = no name."""
    if not isinstance(v, str):
        return None
    v = " ".join(v.split())[:OWN_NAME_MOST].strip()
    return v or None


def clean_shape(sh):
    """Shape loaded from a file -> valid shape, or None if it's a kind we no longer support or has a number that
    can't be used."""
    if sh.get("kind") not in KINDS or len(sh.get("pts", [])) < 1 or not sane(sh):
        return None
    out = clean_basics(sh)
    out["kind"] = sh["kind"]
    out["pts"] = [[float(b), float(p)] for b, p in sh["pts"]]
    own = clean_own_name(sh.get("own_name"))
    if own:  # (the user's own name for it, Shapes list rename: QoL 20; changes no note)
        out["own_name"] = own
    env = sh.get("vel_env")
    if env:
        out["vel_env"] = [[float(u), max(1.0, min(127.0, float(v)))] for u, v in env]
    gl = clean_glue(sh.get("glue"))
    if gl:  # touching notes on a key made one (glue.py)
        out["glue"] = gl
    cut = clean_cut(sh["cut"]) if isinstance(sh.get("cut"), dict) else None
    if cut:  # a piece cut from another shape, keeping its notes (sliced.py)
        out["cut"] = cut
        if out.get("vel_env"):  # (older files: every earlier cut's point on the line before its start)
            from notes.joined import thin_lead
            out["vel_env"] = thin_lead(out["vel_env"])
    elif isinstance(sh.get("cut_of"), str):  # (a piece made complete / turned plain: its fellow pieces' key, so they
        out["cut_of"] = sh["cut_of"][:64]   # keep their channels together, sliced.cut_group; dropped on open
    # before 2026-11-26) + a stirred one's cut it still takes its colours from (sliced.completed: a flipped completed
    # piece's colours all changed after Save + open)
    ccut = clean_cut(sh["colour_cut"]) if not cut and isinstance(sh.get("colour_cut"), dict) else None
    if ccut:
        out["colour_cut"] = ccut
    fx = clean_fx(sh, steps=bool(cut) and (whole_made(cut) or bool(sh.get("ripples"))))  # (sliced.steps_kept)
    if fx:  # Chop / Claw machine / Strum pages, flips and velocities after them (fx.py)
        out["fx"] = fx
    cy = clean_cycle(sh.get("cycle"))
    if cy:  # "Colours" (custom.py)
        out["cycle"] = cy
    mk = clean_mask(sh.get("mask"))
    if mk:  # a mask (mask.py)
        out["mask"] = mk
    tm = clean_tumour(sh.get("tumour")) if out["kind"] in LINE_KINDS else None
    if tm:
        out["tumour"] = tm
    st = clean_by_snap(sh.get("by_snap")) if out["kind"] in LINE_KINDS else None
    if st:  # "Notes by snap": every note one step long, in beats (paths.snap_steps)
        out["by_snap"] = st
        name = snap_name(sh.get("by_snap_name"))
        if name and abs(snap_name_beats(name) - st) < 1e-9:  # (typed as a note length: shown so, follows the PPQ)
            out["by_snap_name"] = name
        if sh.get("by_snap_end") in SNAP_ENDS[1:]:  # ("Line's end": missing = the last step cut short)
            out["by_snap_end"] = sh["by_snap_end"]
    # (drawn shapes too since 2026-11-25: their groups came apart on every open, hunt)
    bt = clean_between(sh.get("between")) if out["kind"] in BETWEEN_KINDS + ("custom",) else None
    if bt:  # one of an Add between group (between.py)
        out["between"] = bt
    tm = sh.get("team")
    if (not bt and isinstance(tm, list) and len(tm) in (2, 3) and isinstance(tm[0], str)
            and all(type(t) is int for t in tm[1:])):
        # (its group's colour turn, kept when Turn into plain notes unlinked it, + its repeat: between.turns)
        out["team"] = list(tm)
    clean_tracks(sh, out)
    sh = _clean_shape_lines(sh, out)  # (custom may give back its own copy of sh)
    if sh is None:
        return None
    if not _clean_shape_curves(sh, out):
        return None
    sus = clean_sustain(sh.get("sustain"))
    if sus is not None:  # its notes held on (sustain.py)
        out["sustain"] = sus
    sub = clean_subtract(sh.get("subtract"))
    if sub is not None:  # its gates made shorter (subtract.py)
        out["subtract"] = sub
    ext = clean_extend(sh.get("extend"))
    if ext is not None:  # its gates made longer (extend.py)
        out["extend"] = ext
    rc = clean_recolour(sh.get("recolour"))
    if rc is not None:  # its notes' colours changed (recolour.py)
        out["recolour"] = rc
    from notes.steps import kept_in
    kept_in(out, sh)  # (the order of its steps + the ones switched off: steps.py; saved only when not the default)
    # (again on what was read: a number written as text, "nan" or "1e400", got past sane as text; and where it
    # reaches, its strokes too)
    return out if sane(out) and within_reach(out) else None


def _clean_shape_lines(sh, out):
    """clean_shape's custom / gliss / arc / free / pen parts: fills out; gives back sh (custom: its own copy) or None
    for a bad shape."""
    if out["kind"] == "custom":
        sh = clean_custom(sh, out)
        if sh is None:
            return None
    if out["kind"] == "gliss":  # a Glissando run: its line (straight: 2 points, bent: a curve's) + settings (gliss.py)
        n = len(out["pts"])
        out["pts"] = out["pts"][:n - (n - 1) % 3] if n >= 4 else [out["pts"][0], out["pts"][-1]]
        out["gliss"] = clean_gliss(sh.get("gliss"))
    if out["kind"] == "arc":  # start, a point it passes through, end; k = beats per key on screen (arc.py)
        if len(out["pts"]) != 3:
            return None
        out["k"] = arc_k(sh)
    if out["kind"] == "free" and "smooth" in sh:  # made perfect (smooth.py); k = beats per key on screen, like arcs
        out["smooth"] = clean_level(sh["smooth"])
        out["k"] = arc_k(sh)
    if out["kind"] in LINE_KINDS and "thick" in sh:  # a wide pen (pen.py), round as the roll looked
        thick = clean_thick(sh["thick"])
        if thick > THICK_MIN:
            out["thick"] = thick
            if out["kind"] == "free":  # (freehand: k too, Straighten's)
                out["k"] = arc_k(sh)
            if "pk" in sh:  # (the pen's own zoom, pen.pen_k)
                out["pk"] = pen_k(sh)
    if out["kind"] in LINE_KINDS:  # (the pen's shape: pen.py, kept with or without a width)
        pen = clean_pen(sh.get("pen"))
        if pen:
            out["pen"] = pen
    if out["kind"] == "free":  # (each point's width from the hand's speed)
        ink = clean_ink(sh.get("ink"), len(out["pts"]))
        if ink:
            out["ink"] = ink
    return sh


def _clean_shape_curves(sh, out):
    """clean_shape's curve / formula / funnel parts: fills out; False for a bad shape."""
    if out["kind"] == "curve":  # anchor, handle, handle, anchor, ... (bezier.py)
        n = len(out["pts"])
        if n < 4:
            return False
        c = clean_curve(sh, out["pts"][:n - (n - 1) % 3])
        del c["kind"]
        out.update(c)
        clean_joined(sh, out)  # a joined curve's pieces / tumours (joined.py)
        if is_joined(out):
            out.pop("sym", None)
    if out["kind"] in FORMULA_KINDS:
        pat = clean_pattern(sh.get("pattern"))
        if pat:  # a formula laid along it (pattern.py)
            out["pattern"] = pat
        form = clean_shape_formula(sh.get("shape"))
        if form:  # a formula giving it its shape (pattern.py)
            out["shape"] = form
    if out["kind"] == "funnel":
        try:
            starts = sh.get("starts")
            if len(out["pts"]) == 2 and starts is None:
                out["pts"], starts = old_funnel(dict(sh, pts=out["pts"]))
            if len(out["pts"]) < 4 or len(out["pts"]) % 2:
                return False
            out.update(clean_funnel(sh))
            out["starts"] = clean_starts(starts, len(out["pts"]) // 2 - 1)
        except (TypeError, ValueError, AttributeError):
            return False
        clean_hz_of(sh, out)
    return True


def clean_tracks(sh, out):
    """A shape's tracks and channels from a file into out: the tracks it was laid on, one per colour
    (files/own_tracks.py into_ids: a track added by hand's id, or -1 - an automatic track's slot), the colours'
    columns still to lay (Domino's paste), gap tracks it keeps, the tracks of colours gone for now (App.fit_into: back
    on them when they come back); into / into_rest: a loaded MIDI's track too, FILE0 + its number."""
    for key, low, high in (("into", -ID_MOST, FILE_MOST), ("cols", 0, ID_MOST), ("into_gap", 0, ID_MOST),
                           ("into_rest", -ID_MOST, FILE_MOST)):
        got = sh.get(key)
        got = [got] if type(got) is int else got if isinstance(got, list) else []
        got = [v for v in got[:INTO_MOST] if type(v) is int and low <= v < high]
        if got:
            out[key] = got
    # (each colour's own channel in its track, -1 = the track's: an Extract's in the loaded MIDI's track it came
    # from, a channel dragged into a folder, PLAN #11)
    chs = sh.get("into_ch")
    if "into" in out and isinstance(chs, list) and all(type(c) is int and -1 <= c <= 15 for c in chs):
        out.update(aligned_ch({"into": out["into"], "into_ch": chs, "into_home": sh.get("into_home")}))
        home = out.get("into_home")  # (... and that track: on another one the colour takes its channel)
        if home is not None and not all(type(v) is int and -1 <= v < FILE_MOST for v in home):
            out.pop("into_home")
    if "into_rest" in out:  # (... and the colours gone for now: their channels kept, rest_ch)
        rchs, rhome = rest_ch(dict(sh, into_rest=out["into_rest"]))
        if any(c >= 0 for c in rchs):
            out["into_rest_ch"] = rchs
            out["into_rest_home"] = [v if -1 <= v < FILE_MOST else -1 for v in rhome]
    if "into" not in out:
        return
    if isinstance(sh.get("slots10"), bool):  # (its automatic tracks' channel rule: mask.slot_rule)
        out["slots10"] = sh["slots10"]
    if sh.get("from_paste") is True:  # (plain copy of a laid Domino paste: keeps its tracks in every Channels mode,
        out["from_paste"] = True     # App.pasted_notes; hunt 2026-10-29)
    if sh.get("into_new") is True:  # (just drawn / pasted, colours not laid yet: App.fit_into)
        out["into_new"] = True


def clean_custom(sh, out):
    """A custom shape's own settings from a file into out (its drawing, fill, patterns, Hz bass, what it was made of,
    polygon / text / merge recipe, pasted notes). Returns the shape as read on (a merge's notes made again), or None
    when it can't be used."""
    strokes = clean_strokes(sh.get("strokes"))
    if len(out["pts"]) != 3 or not strokes:
        return None
    out["name"] = str(sh.get("name", ""))
    out["strokes"] = strokes
    areas = clean_areas(sh.get("areas"))
    if areas:  # areas coloured by hand (areas.py)
        out["areas"] = areas
    fit = sh.get("fit")
    try:  # Fit box to drawing: the straight box shown round it, in the frame's u / v (custom.box_pts)
        fit = [[float(u), float(v)] for u, v in fit] if fit else None
    except (TypeError, ValueError):
        fit = None
    if fit and len(fit) == 3 and all(math.isfinite(x) for p in fit for x in p):
        out["fit"] = fit
    out["fill"] = sh.get("fill") if sh.get("fill") in FILLS else "empty"
    out["gate"] = max(1e-6, float(sh.get("gate", CUSTOM_DEFAULTS["gate"])))
    out["align"] = sh.get("align") if sh.get("align") in ALIGNS else "auto"
    out["ends"] = sh.get("ends") if sh.get("ends") in ENDS else "drop"
    out.update({k: True for k in CUSTOM_FLAGS if sh.get(k) is True})
    nested = clean_nested(sh.get("nested")) if out["fill"] in ("fill", "spam") else None
    if nested:  # Inside fill Nested (nested.py)
        out["nested"] = nested
    tiles = clean_tiles(sh.get("tiles")) if out["fill"] in ("fill", "spam") and not nested else None
    if tiles:  # Inside fill Tiles (tiles.py)
        out["tiles"] = tiles
    ripples = (clean_ripples(sh.get("ripples")) if out["fill"] in ("fill", "spam") and not nested and not tiles
               else None)
    if ripples:  # Inside fill Ripples (ripples.py)
        out["ripples"] = ripples
    kept = clean_kept_patterns(sh.get("patterns_kept"))
    if kept:  # (patterns switched off: their settings come back when picked again, custom.shelve_patterns)
        out["patterns_kept"] = kept
    if sh.get("gate_flip") is True:  # its gates laid from the right (gateflip.py)
        out["gate_flip"] = True
    free = sh.get("even_free") if out.get("even") else None
    if isinstance(free, dict):  # (Even steps: the drawing before the tick, given back on untick)
        try:
            fp, at = [[float(a), float(b)] for a, b in free["pts"]], [[float(a), float(b)] for a, b in free["at"]]
            fs = clean_strokes(free["strokes"])
            if (len(fp) == len(at) == 3 and fs and isinstance(free.get("mark"), str)
                    and all(math.isfinite(x) for p in fp + at for x in p)):
                out["even_free"] = {"pts": fp, "strokes": fs, "at": at, "mark": free["mark"]}
        except (TypeError, ValueError, KeyError):
            pass
    try:  # the smallest outline gate in beats (custom.grow_inward)
        edge = float(sh.get("edge") or 0)
    except (TypeError, ValueError):
        edge = 0
    if edge > 0:
        out["edge"] = min(edge, 10 ** 4)
    if sh.get("edge_mode") == "sideways":  # (the first way: each note grown sideways; default = even band)
        out["edge_mode"] = "sideways"
    try:  # the view it was first drawn in (custom.drawn_view): a number, or [m, n]
        rd = sh.get("round") or 0
        rd = [float(x) for x in rd] if isinstance(rd, list) else float(rd)
    except (TypeError, ValueError):
        rd = 0
    if isinstance(rd, list):
        if len(rd) == 2 and all(map(math.isfinite, rd)) and rd[1] > 0:
            out["round"] = rd
    elif math.isfinite(rd) and rd > 0:
        out["round"] = rd
    rg = clean_range(sh.get("range"))
    if rg:  # the spam gate going from one to another across the shape (gaterange.py)
        out["range"] = rg
    rg = clean_range(sh.get("range_kept"))
    if rg:  # (one switched off: the Range window brings it back when it's switched on)
        out["range_kept"] = rg
    clean_hz_of(sh, out)
    fr = sh.get("from")  # the shapes it was made of (convert.py)
    if isinstance(fr, dict) and isinstance(fr.get("shapes"), list) and fr["shapes"]:
        olds = [clean_shape(o) if isinstance(o, dict) else None for o in fr["shapes"]]
        try:
            if all(olds) and len(fr["pts"]) == 3:
                out["from"] = {"shapes": olds, "strokes": clean_strokes(fr["strokes"]),
                               "pts": [[float(b), float(p)] for b, p in fr["pts"]]}
                vel = fr.get("vel")  # (its velocities when made: changed since = Split gives them to the shapes)
                if isinstance(vel, dict):
                    got = {k: v for k, v in clean_basics(vel).items() if k != "end_dot"}
                    if vel.get("vel_env"):
                        got["vel_env"] = [[float(u), max(1.0, min(127.0, float(v)))] for u, v in vel["vel_env"]]
                    out["from"]["vel"] = got
        except (KeyError, TypeError, ValueError):
            pass
    pg = clean_polygon(sh.get("polygon"))
    if pg and "notes" not in sh and not sh.get("text"):  # made by the Polygon tool (polygon.py)
        out["polygon"] = pg
        out["strokes"] = polygon_strokes(pg)
    tx = clean_text(sh["text"]) if isinstance(sh.get("text"), dict) else None
    if tx:  # typed text (text.py): its strokes are the letters, the settings let it be retyped
        out["text"] = tx
    mg = clean_merge(sh["merge"], clean_shape) if isinstance(sh.get("merge"), dict) else None
    if mg:  # Gate sensitive merge (merge.py): two shapes' notes, saved as the recipe
        out["merge"] = mg
        if mg.pop("lift", False):  # (its parts' gate flips moved onto it: notes made again, unflipped parts)
            out["gate_flip"] = True
            sh = {k: v for k, v in sh.items() if k != "notes"}
        if "notes" not in sh:  # (left out of project files: made again)
            sh = dict(sh, notes=pack_notes([[0, 1, 0, 1, 0]]) if getattr(_unmade, "on", False) else
                      recipe_notes(mg))
    if "notes" in sh and not clean_pasted(sh, out):  # pasted notes (custom.py): the strokes are just the box
        return None
    return sh


def clean_pasted(sh, out):
    """A custom shape holding its own notes (a paste, an Extract, Apply mask's, a picture's, plain notes): its
    notes and their settings from a file into out. False when its notes can't be used."""
    if not isinstance(sh["notes"], str) or not check_notes(sh["notes"]):
        return False
    out.update(notes=sh["notes"], strokes=[dict(BOX_STROKE)], fill="empty")
    if sh.get("own_vel"):
        out["own_vel"] = True
    if sh.get("flip_colours") is True:  # (sliced from a gate flipped paste: its colours' order kept, gateflip)
        out["flip_colours"] = True
    if isinstance(sh.get("paste"), str):  # pieces sliced from one paste: its tracks share channels (render)
        out["paste"] = sh["paste"]
    if isinstance(sh.get("cc"), str) and check_cc(sh["cc"]):  # its tracks' CCs etc. (passengers.py)
        out["cc"] = sh["cc"]
    st = clean_strips(sh.get("strips"))
    if st:  # Separate strips (strips.py): each strip of a track its own channels
        out["strips"] = st
    um = clean_unmerge(sh["unmerge"], clean_shape) if isinstance(sh.get("unmerge"), dict) else None
    if um:  # a Gate sensitive merge kept as separate shapes: the shape its notes were, for Split (merge.py)
        out["unmerge"] = um
    # Apply mask's notes (mask.py): track = the channel slot it had (True: from a picture, always kept; [beat,
    # key]: Multi channel, while its first point is there), painted in the picture's colours, overlaps kept
    # (copied from a sustained shape), what it is (its name in any language)
    o = sh.get("own_slots")
    if o is True or (isinstance(o, list) and len(o) == 2 and all(
            isinstance(v, (int, float)) and math.isfinite(v) for v in o)):
        out["own_slots"] = o if o is True else [float(v) for v in o]
    if isinstance(sh.get("slots10"), bool):  # (its slots' channel rule when made: mask.slot_rule)
        out["slots10"] = sh["slots10"]
    pn = sh.get("picture_notes")
    if isinstance(pn, dict):  # (the picture's colours, picture.clean_settings' "pal": a list of #rrggbb)
        pal = pn.get("pal")
        ok = isinstance(pal, list) and all(isinstance(h, str) for h in pal)
        out["picture_notes"] = {"pal": list(pal) if ok else None}
    if sh.get("held") is True:
        out["held"] = True
    if sh.get("paste_laps") is True:  # (made from a Domino paste's notes: keeps their overlaps like it, keeps_laps)
        out["paste_laps"] = True
    ex = clean_extract(sh.get("extract"))
    if ex:  # (Load MIDI's Extract: the loaded notes it took stay hidden while it's there, loaded.py)
        out["extract"] = ex
    if sh.get("made") in ("mask", "leftovers", "path", "plain"):
        out["made"] = sh["made"]
    mb = sh.get("made_by")  # (the one-time command that made it + the shape it came from: Properties)
    if isinstance(mb, list) and len(mb) == 2 and all(isinstance(x, str) for x in mb):
        out["made_by"] = [mb[0][:20], mb[1][:200]]
    if isinstance(sh.get("leftover_of"), str):  # (a two-shapes merge's leftovers: its Split takes them back)
        out["leftover_of"] = sh["leftover_of"][:64]
    if sh.get("lapped") is True:  # (merge leftovers: each note's Colours round on its track, + LAP x round)
        out["lapped"] = True
    pic = clean_picture(sh.get("picture"))
    if pic:  # a picture made into notes (picture.py): the notes are its finished colours, track = slot
        out["picture"] = pic
        for k in ("own_vel", "glue", "fx"):  # (no note tools on a picture, user)
            out.pop(k, None)
    return True


def within_reach(sh):
    """True if a shape from a file stays within BEATS_FAR beats / KEYS_FAR keys (a custom shape's strokes too, as
    placed by its frame)."""
    pts = list(sh["pts"])
    if sh["kind"] == "custom" and len(pts) == 3:
        us = [u for st in sh["strokes"] for u in (st["box"][0::2] if "box" in st else [p[0] for p in st["pts"]])]
        vs = [v for st in sh["strokes"] for v in (st["box"][1::2] if "box" in st else [p[1] for p in st["pts"]])]
        (b0, p0), (b1, p1), (b2, p2) = pts
        pts += [(b0 + u * (b1 - b0) + v * (b2 - b0), p0 + u * (p1 - p0) + v * (p2 - p0))
                for u in (min(us), max(us)) for v in (min(vs), max(vs))]
    # (BEATS_FAR = how LONG a shape may be; it may sit as far out as a loaded MIDI reaches, POS_FAR: an Extract at
    # the end of a huge-tick song, 60 M BPM at PPQ 32767, was dropped by a saved project)
    # A shape holding its OWN notes (an Extract, a paste, plain notes) makes no more notes for being longer: any
    # length (an Extract over 20 s of a 60 M BPM song = 2e7 beats was dropped on reopening, hunt 2026-11-26)
    bs = [b for b, _ in pts]
    return ((max(bs) - min(bs) <= BEATS_FAR or "notes" in sh) and all(abs(b) <= POS_FAR for b in bs)
            and all(abs(p) <= KEYS_FAR for _, p in pts))


def clean_hz_of(sh, out):
    """A custom shape's / funnel's Hz bass from a file into out (the gate is one wave of a tone), with the spam gate
    it had before Hz bass was ticked (back when it's unticked)."""
    hz = clean_hz(sh.get("hz"))
    if not hz:
        return
    out["hz"] = hz
    was = sh.get("before_hz")
    try:
        gate = float(was["gate"])
        if math.isfinite(gate) and gate > 0:
            out["before_hz"] = {"gate": gate, **({"range": True} if was.get("range") else {})}
    except (TypeError, KeyError, ValueError, AttributeError):
        pass


def shape_path(sh):
    """The shape as one polyline of (beat, pitch) points (a custom shape: all its strokes one after another)."""
    if sh["kind"] in ("custom", "funnel"):
        return [p for stroke in shape_strokes(sh) for p in stroke]
    pts = [tuple(p) for p in sh["pts"]]
    if sh["kind"] == "curve" or bent(sh):  # (a bent Glissando run: its line is a curve too, gliss.py)
        pts = sample(pts, 240)
    elif sh["kind"] == "arc":
        pts = arc_points(pts, sh.get("k", 1.0))
    elif sh["kind"] == "free" and sh.get("smooth"):  # straightened / a perfect shape (the drawn points stay)
        pts = smooth_path(pts, sh["smooth"], sh.get("k", 1.0))
    if sh.get("shape") or sh.get("pattern"):  # a shape / pattern formula laid along it (pattern.py)
        pts = formed_paths([pts], sh)[0]
    tm = sh.get("tumour")
    return tumour_path(pts, tm) if tm and tm["on"] else pts


def shape_strokes(sh):
    """The shape as separate polylines (only custom shapes and funnels have more than one)."""
    if sh["kind"] == "custom":
        return custom_strokes(sh)
    if sh["kind"] == "funnel":
        knives = piece_knives(sh)  # (a piece: only its side, sliced.py)
        return clip_strokes(funnel_strokes(sh), knives) if knives else funnel_strokes(sh)
    paths = joined_paths(sh, tumour_path) if is_joined(sh) else [shape_path(sh)]  # (joined: one path per piece)
    got = piece_loops(sh) if sh.get("cut") else None  # (cut with a shape: only its side, mould.py)
    if got:
        return clip_to(paths, *got)
    knives = piece_knives(sh) if sh.get("cut") else None  # (a Notes by snap piece: only its side, sliced.snap_piece)
    return [np.asarray(p, float) for p in clip_strokes(paths, knives)] if knives else paths


_paths = {}
SHAPE_KEYS = ("starts", "tumour", "k", "text", "smooth", "gaps", "splits",
              "tumours", "pattern", "shape")  # what changes how a funnel / tumours / an arc / text /
# a straightened freehand stroke look (besides the points)


_held = threading.local()  # (same_shapes: {id(shape): (shape, its _cached)} while nothing changes the shapes)
PATHS_KEPT = 3000  # _paths holds at least this many shapes' lines
_last_pass = 0  # shapes the last whole same_shapes pass asked for


@contextmanager
def same_shapes():
    """While the shapes can't change (the piano roll's redraw): _cached works each one out once, then knows it by
    the object itself (its key's JSON ~0.06 ms a circle, asked 3 times a shape a redraw: 200 shapes ~36 ms, redraw
    hunt 2026-10-31). On the window's own thread, from one pass to the next too (_reused)."""
    outer = getattr(_held, "seen", None)
    _held.seen = {} if outer is None else outer
    if outer is None:
        _held.reuse = threading.current_thread() is threading.main_thread()
    try:
        yield
    finally:
        global _last_pass
        if outer is None:
            _last_pass = len(_held.seen)
            _held.reuse = False
        _held.seen = outer


# id(shape) -> [shape, its key, its _paths entry, a copy of _fields(shape) or None]: what the last passes found per
# shape, so the next pass needs no key built (4,000 shapes: ~18 ms of every redraw). Main thread only.
_KEPT = {}


def _fields(sh):
    """Everything _keyed's key is made from (and a bit more: the whole cut), as it is."""
    return (sh["kind"], sh["pts"], sh.get("strokes"), [sh.get(k) for k in SHAPE_KEYS], sh.get("cut"), sh.get("fx"),
            sh.get("_m"))


def _copied(fields):
    """A deep copy of plain data (lists, dicts, tuples, numbers, text) made in C (marshal: ~10x deepcopy; all 4,000
    shapes are new objects after an undo); anything else the slow way."""
    try:
        return marshal.loads(marshal.dumps(fields))
    except ValueError:
        return copy.deepcopy(fields)


def _reused(sh):
    """_keyed(sh), or what the last pass found for the same shape object when nothing it's made from changed: its
    fields compared (==, all in C) with a copy taken once its key came out the same twice in a row. Text keeps
    the key way (its strokes go by their own fingerprint)."""
    k = _KEPT.get(id(sh))
    key = None
    if k is not None and k[0] is sh and not sh.get("text"):
        if k[3] is not None:
            try:
                if _fields(sh) == k[3]:
                    return k[2]
            except Exception:  # (a value that can't be compared: the key way)
                pass
        else:
            key = _key_of(sh)
            if key == k[1]:
                k[3] = _copied(_fields(sh))
                return k[2]
    key = _key_of(sh) if key is None else key
    got = _keyed(sh, key)
    if len(_KEPT) > max(PATHS_KEPT, 2 * _last_pass, 2 * len(getattr(_held, "seen", None) or ())):
        _KEPT.clear()  # (shapes gone hold no memory for long)
    _KEPT[id(sh)] = [sh, key, got, None]
    return got


def _cached(sh):
    seen = getattr(_held, "seen", None)
    if seen is not None:
        got = seen.get(id(sh))
        if got is not None and got[0] is sh:
            return got[1]
        seen[id(sh)] = (sh, _reused(sh) if getattr(_held, "reuse", False) else _keyed(sh))
        return seen[id(sh)][1]
    # (outside a redraw too: hover / clicks asked every shape's reach, its key's JSON built each time: ~20 s of
    # the speed groups' 42 min, 2026-12-18). The project's own shapes only (live_shapes): short-lived copies (a turn,
    # a paste, note making's copies) filled _KEPT until it emptied itself, the real shapes lost with it: funnel
    # edits took twice as long
    return _reused(sh) if threading.get_ident() == _MAIN and _LIVE.get(id(sh)) is sh else _keyed(sh)


_MAIN = threading.main_thread().ident


STROKES_MARK = "\0strokes:"  # (a text's strokes in a key: their fingerprint, text.strokes_token)


_shared_strokes = threading.local()  # .map = {id(strokes): (strokes, their JSON)}: remade_copy's copies, which all share
# their shape's strokes (only their frame differs), while one copy is made: written out once, not once per copy


def strokes_text(strokes):
    """A shape's strokes in a key: a text's still-true fingerprint (text.Strokes), else their JSON."""
    known = getattr(_shared_strokes, "map", None)
    if known:
        got = known.get(id(strokes))
        if got is not None and got[0] is strokes:
            return got[1]
    tok = strokes_token(strokes)
    return STROKES_MARK + tok if tok else strokes_json(strokes) if isinstance(strokes, list) else json.dumps(strokes)


def _key_of(sh):
    return (sh["kind"], tuple(map(tuple, sh["pts"])), strokes_text(sh.get("strokes")),
            json.dumps([text_unanchored(sh[k]) if k == "text" and isinstance(sh.get(k), dict) else sh.get(k)
                        for k in SHAPE_KEYS]),
            json.dumps([sh["cut"].get("knife"), sh["cut"]["was"], sh.get("fx"), sh.get("_m"), sh["cut"].get("mould")])
            if sh.get("cut") and (sh["kind"] == "funnel" or sh["cut"].get("mould") or snap_piece(sh)) else None)


def _keyed(sh, key=None):
    key = _key_of(sh) if key is None else key
    got = _paths.get(key)
    if got is None:
        seen = getattr(_held, "seen", None)
        if len(_paths) > max(PATHS_KEPT, 2 * _last_pass, 2 * len(seen or ())):
            _paths.clear()  # (room for twice the shapes a redraw uses: a fixed 3,000 emptied it mid-redraw past
            # ~3,000 shapes, so every kept roll line was made again: 4,000 shapes 0.4 s a drag step, hunt 11-06)
        got = _paths[key] = {"strokes": shape_strokes(sh)}
    return got


def cached_strokes(sh):
    """shape_strokes, remembered (curves are 240 points, circles 360; recomputing them every frame adds up)."""
    return _cached(sh)["strokes"]


def cached_arrays(sh):
    """cached_strokes as NumPy (N, 2) arrays, remembered too (a line with tiny tumours has many points)."""
    got = _cached(sh)
    if "arrays" not in got:
        got["arrays"] = [np.asarray(st, float).reshape(-1, 2) for st in got["strokes"]]
    return got["arrays"]


def cached_reach(sh):
    """(first beat, lowest key, highest key, last beat) of cached_arrays, None when nothing's drawn; remembered with
    them (every redraw asks it of every shape: 4,000 shapes ~70 ms a redraw, speed hunt 2026-10-29)."""
    got = _cached(sh)
    if "reach" not in got:
        arrays = [a for a in cached_arrays(sh) if len(a)]
        if arrays:
            a = np.concatenate(arrays)
            got["reach"] = (a[:, 0].min(), a[:, 1].min(), a[:, 1].max(), a[:, 0].max())
        else:
            got["reach"] = None
    return got["reach"]


def cached_path(sh):
    """The shape as one list of (beat, pitch) points (a custom shape: all its strokes one after another)."""
    strokes = cached_strokes(sh)
    return strokes[0] if len(strokes) == 1 else [p for st in strokes for p in st]


NO_NOTES = np.zeros((0, 6), np.int64)


def note_array(notes, columns):
    """A list of note tuples (or an array) -> NumPy int64 array with that many columns."""
    return np.asarray(notes, np.int64).reshape(-1, columns)


UNIQUE_COMPILED = 2048  # (rows: fewer = the NumPy way, quick enough and no call cost)


def unique_rows(a):
    """a without rows that repeat an earlier row (order kept)."""
    keep = unique_index(a)
    return a if len(keep) == len(a) else a[keep]


def unique_index(a):
    """The rows unique_rows keeps."""
    if len(a) < 2:
        return np.arange(len(a))
    if a.dtype == np.int64 and a.ndim == 2 and a.shape[1] in (3, 4, 5) and len(a) >= UNIQUE_COMPILED:
        fast = getattr(loops(), "unique_keep", None)  # (compiled: grouped by key, on several cores; the same rows)
        got = None if fast is None else fast(a, 2)
        if got is not None:
            return got
    if a.dtype == np.int64 and a.ndim == 2 and a.shape[1] == 5:  # (pasted notes + velocity + track: by key, start,
        # end, track; rows alike in those four (few) sorted again with the velocity. 3 M notes 0.65 s -> ~0.15 s)
        c = a.T
        order = key_sort(c[2], c[0], c[1], c[4])
        same = np.zeros(len(a), bool)
        same[1:] = True
        for col in (2, 0, 1, 4):  # (a column at a time: the whole sorted copy was 2 x all the notes, 381 MB at 5 M)
            x = c[col][order]
            same[1:] &= x[1:] == x[:-1]
            del x
        if not same.any():
            return np.arange(len(a))
        group = same.copy()
        group[:-1] |= same[1:]
        idx = np.sort(order[group])  # (earliest first: the stable sort below keeps it first among repeats)
        sub = a[idx]
        so = np.lexsort(sub.T[::-1])
        sb = sub[so]
        again = np.zeros(len(sb), bool)
        again[1:] = (sb[1:] == sb[:-1]).all(axis=1)
        keep = np.ones(len(a), bool)
        keep[idx[so[again]]] = False
        return np.flatnonzero(keep)
    if a.dtype == np.int64 and a.ndim == 2 and a.shape[1] in (3, 4):  # (notes: by key, then start, end, track;
        c = a.T  # any order bringing repeats together does, and keys sort quickest)
        order = key_sort(c[2], c[0], c[1], c[3] if a.shape[1] == 4 else c[1])
    else:
        order = np.lexsort(a.T[::-1])  # stable: within repeats the earliest comes first
    b = a[order]
    new = np.ones(len(a), bool)
    new[1:] = (b[1:] != b[:-1]).any(axis=1)
    return np.arange(len(a)) if new.all() else np.sort(order[new])


def shape_notes(sh, ppq, keys=128):
    """All notes of one shape as a NumPy array of (start, end, pitch, velocity) rows in ticks, before overlap
    handling. keys: the project's key range (keys 0 .. keys - 1)."""
    return shape_notes_tracks(sh, ppq, keys)[0]


def _maker(ppq, keys_in):
    """get(shape) -> fx_notes of it, each shape made once per job (the steps ask for the same base again and again).
    Keyed by the shape as JSON, but a long text in it (a paste's packed notes, 12 M characters at 1 M notes: ~15 ms
    a key, ~60 ms a Liquify update) by WHICH text it is: held here while the job runs, so no other text can take
    its place; the same notes in another text object = only made again."""
    done, held = {}, []

    def get(s):
        if isinstance(s, dict):
            big = [k for k, v in s.items() if isinstance(v, str) and len(v) >= BIG_TEXT]
            if big:
                held.extend(s[k] for k in big)
                s_key = dict(s, **{k: "\0text:%d" % id(s[k]) for k in big})
            else:
                s_key = s
        else:
            s_key = s
        key = json.dumps(s_key, sort_keys=True)
        if key not in done:
            done[key] = fx_notes(s, ppq, keys_in, get)
        return done[key]
    return get


def shape_notes_tracks(sh, ppq, keys=128):
    """shape_notes, and for pasted notes which track each note came from, for a custom shape made of other shapes
    which of them (one number per row; None for every other shape)."""
    sh = made_from(sh)

    def make(s, keys_in):
        return _maker(ppq, keys_in)(s)
    got = edge_made(sh, ppq, keys, make)  # (reaching past the keys / before beat 0: made whole, cut at the end)
    return got if got is not None else make(sh, keys)


def whole_notes_tracks(sh, ppq, keys=128, over_top=None):
    """shape_notes_tracks WHOLE: a shape past the edges (past_edges) with its notes past the keys / before beat 0
    kept where they are, not cut off ("Keep notes made there": Gate sensitive merge's parts, Slice on pasted notes).
    Inside the edges: shape_notes_tracks. over_top=True: over the top key whole too whatever "Space past the keys"
    says now (a merge made so must come back the same on any PC / setting, hunt 2026-11-08)."""
    out = past_edges(made_from(sh), keys, ppq, over_top)
    if out is None:
        return shape_notes_tracks(sh, ppq, keys)
    lifted, up, room, later = out
    with rows_up_to(room - 1):
        notes, tracks = _maker(ppq, room)(lifted)
    notes = np.array(notes, copy=True)
    if up:
        notes[:, 2] -= up
    if later:
        notes[:, :2] -= round(later * ppq)
    return notes, tracks


SPACE_KEYS = [False]  # Settings → General "Space past the keys" on (App.space_changed): a shape crossing the top key
# is made whole then cut too; off = cut at the top key first, as before this setting (user: off = as before)


def edge_made(sh, ppq, keys, make):
    """sh's (notes, tracks) when it reaches past the edges (past_edges): made lifted (make(shape, keys)), with fills
    making their rows that high (paths.rows_up_to), then put back and cut (cut_back). None: made as always. The one
    way for App.notes_tracks, its background thread and shape_notes_tracks (hunt 2026-11-06: they drifted)."""
    out = past_edges(sh, keys, ppq)
    if out is None:
        return None
    lifted, up, room, later = out
    with rows_up_to(room - 1):
        got = make(lifted, room)
    return cut_back(*got, up, keys, round(later * ppq))


LATER_STEP = 12  # beats: a shape before beat 0 is made this many at a time later (whole bars of 4/4, 3/4, 6/8 and
#                  every usual grid step fit in, so its spam grid / Chop's song grid land the same; past_edges)
LATER_MOST = 10 ** 8  # ticks: a shape's own grids needing a longer shift than this: LATER_STEP alone


def later_unit(sh, ppq):
    """Beats (a Fraction) the time shift of a shape before beat 0 comes in: LATER_STEP and every grid the shape
    counts from the song's start (Spam "Aligned" gate, Colours By time, Chop's song grid), so they land the same
    (hunt 2026-11-06: a 7-tick aligned gate went off the grid)."""
    from fractions import Fraction
    steps = [Fraction(LATER_STEP)]
    try:
        if sh.get("kind") == "custom" and sh.get("align") == "aligned" and isinstance(sh.get("gate"), (int, float)):
            steps.append(Fraction(max(1, round(sh["gate"] * ppq)), ppq))
        c = sh.get("cycle")
        if isinstance(c, dict) and c.get("by") == "time" and isinstance(c.get("every"), (list, tuple)):
            a, b = c["every"][:2]
            steps.append(Fraction(4 * Fraction(a).limit_denominator(1000), Fraction(b).limit_denominator(1000)))
        for page in sh.get("fx") or ():
            cfg = page.get("cfg") or {} if isinstance(page, dict) else {}
            if page.get("tool") == "chop" and cfg.get("abs") and isinstance(cfg.get("len"), (int, float)):
                steps.append(Fraction(cfg["len"]).limit_denominator(ppq))
    except (TypeError, ValueError, ZeroDivisionError, AttributeError):
        return Fraction(LATER_STEP)
    unit = steps[0]
    for s in steps[1:]:
        if s <= 0:
            continue
        num = unit.numerator * s.numerator // math.gcd(unit.numerator, s.numerator)
        unit = Fraction(num, math.gcd(unit.denominator, s.denominator))
        if unit * ppq > LATER_MOST:
            return Fraction(LATER_STEP)
    return unit


def cut_back(notes, tracks, up, keys, later=0):
    """past_edges' notes (made lifted by up keys and later ticks later) put back where the shape is, cut at the keys
    and beat 0: what reaches past them is left out, a note across beat 0 starts on it (keeping its velocity)."""
    notes = np.array(notes, copy=True)
    if up:
        notes[:, 2] -= up
    if later:
        notes[:, :2] -= later
    keep = (notes[:, 2] >= 0) & (notes[:, 2] < keys) & (notes[:, 1] > 0)
    notes = notes[keep]
    notes[:, 0] = np.maximum(notes[:, 0], 0)
    return notes, None if tracks is None else np.asarray(tracks)[keep]


def off_part(notes, tracks, up, keys, later=0):
    """What cut_back leaves out of the same lifted notes, put back where the shape is: notes under key 0, over the
    top key or wholly before beat 0, and the part before beat 0 of a note across it (ending on beat 0). The
    "Keep notes made there" notes (App.offrange_tracks); never part of the shape's real notes."""
    notes = np.array(notes, copy=True)
    if up:
        notes[:, 2] -= up
    if later:
        notes[:, :2] -= later
    out = (notes[:, 2] < 0) | (notes[:, 2] >= keys) | (notes[:, 0] < 0)
    notes = notes[out]
    inside = (notes[:, 2] >= 0) & (notes[:, 2] < keys)  # (in the keys: only its part before beat 0 is off)
    notes[inside, 1] = np.minimum(notes[inside, 1], 0)
    return notes, None if tracks is None else np.asarray(tracks)[out]


def past_edges(sh, keys, ppq=960, over_top=None):
    """A shape whose lines reach before beat 0, under key 0 or over the top key (Space past the edges, Settings →
    General, user 2026-11-06: no notes are made there): (it lifted onto the keys by up whole keys and not cut at the
    edges (_free) and moved later by whole later_units past beat 0 (+ one more: note tools reaching earlier), up,
    the keys to make it on, beats later). Its notes are made WHOLE (velocities by their real starts, note tool pages,
    Sustain, overlaps as if nothing was cut; tools never see a time before 0, where some stop) and only then put back
    and cut where it really is (edge_made / cut_back). A sliced piece by its WHOLE's reach (moved along with it):
    lifted by its points, sliced.made_at_cut then makes it where it was cut (also lifted) and moves it. A Glissando
    goes up by whole octaves, its picked keys along (real piano keys). Over the top key alone only with Space past
    the keys on (SPACE_KEYS; off: as before; over_top True / False overrides it). None: made as always (inside the
    keys, a Hz bass: its tones sit on song beats, Recolour's uncut look)."""
    if over_top is None:
        over_top = SPACE_KEYS[0]
    if sh.get("_free") or sh.get("hz") or "pts" not in sh:
        return None
    try:
        r = cached_reach(sh)
        if sh.get("cut"):  # (a piece: its notes come from the whole's)
            d = moved_by(sh)
            w = cached_reach(moved(sh["cut"]["whole"], d)) if d is not None and sh["cut"].get("whole") else None
            if r is not None and w is not None:
                r = (min(r[0], w[0]), min(r[1], w[1]), max(r[2], w[2]), max(r[3], w[3]))
    except Exception:  # (a shape too broken to measure: made as always)
        return None
    if isinstance(sh.get("recolour"), dict) and _has_shape_tab(sh["recolour"]):  # (bent past an edge: kept too)
        from notes.shape_bend import grown_reach
        r = grown_reach(sh, r)
    if r is not None and sh.get("fx"):  # (copies along a path reaching past the edges: kept too)
        from notes.copypath import pages_reach
        r = pages_reach(sh, r)
    if r is None or r[0] >= 0 and r[1] >= -0.5 and (r[2] <= keys - 0.5 or not over_top):
        return None
    up = max(0, math.ceil(-0.5 - float(r[1]) - 1e-9))
    gliss = sh.get("kind") == "gliss"
    if gliss and up:
        up = -(-up // 12) * 12
    room = max(keys, math.ceil(float(r[2]) + up + 0.5 + 1e-9) + 1)
    if r[0] < 0:
        unit = later_unit(sh, ppq)
        later = float((math.ceil(-float(r[0]) / unit - 1e-9) + 1) * unit)
    else:
        later = 0.0
    lifted = dict(sh, pts=[[b + later, p + up] for b, p in sh["pts"]]) if up or later else dict(sh)
    if gliss and up and isinstance(sh.get("gliss"), dict) and sh["gliss"].get("keys"):
        lifted["gliss"] = dict(sh["gliss"], keys=[k + up for k in sh["gliss"]["keys"]])
    lifted["_free"] = True
    if later:  # (where beat 0 is in it: a note across it reads its velocity there, where it shows: from0_starts)
        lifted["_from0"] = later
    return lifted, up, room, later


def from0_starts(sh, notes, starts, ppq):
    """Where notes (start, end, ... rows) read their velocity: at starts, except a note across beat 0 of a shape made
    later (past_edges "_from0", user 2026-11-08): there, where it shows. Notes wholly before beat 0 keep their own."""
    f = sh.get("_from0")
    if not f or not len(notes):
        return starts
    t0 = round(f * ppq)
    return np.where((starts < t0) & (notes[:, 1] > t0), t0, starts)


def made_from(sh):
    """sh as its notes are made from: a Hz bass without its CC lines (hz_settings.without_cc: they make no notes,
    they're MIDI messages, hz_cc.py). Own channel per note stays only while it has some (own_channels), as
    {"fall": how long its lines go on after a note, "ring": their run-on} (hz_cc.voices: a voice is busy until its
    lines end, so the notes and the CC messages take the same channels). The run-on (hz["ring"]) makes no notes
    either, nor finer gates (hz["fine"]: the export's, hz_fine.py). The same again for what it gives back.
    Liquify's freeze mask makes no notes either (it only guides the brush: liquify.py), so freezing makes nothing
    again."""
    rc = sh.get("recolour")
    if isinstance(rc, dict) and isinstance(rc.get("liquify"), dict) and "frozen" in rc["liquify"]:
        from notes.recolour import clean_recolour, without_recolour
        rc = dict(rc, liquify={k: v for k, v in rc["liquify"].items() if k != "frozen"})
        # (only a mask: no Recolour at all, the very key of the shape without it)
        sh = dict(sh, recolour=rc) if clean_recolour(rc) else without_recolour(sh)
    hz = sh.get("hz")
    if not isinstance(hz, dict):
        return sh
    got = without_cc(hz)
    if "ring" in got or "fine" in got:
        got = {k: v for k, v in got.items() if k not in ("ring", "fine")}
    if hz.get("cc_own") is True:
        got = dict(got, cc_own={"fall": cc_fall(hz), "ring": ring_of(hz)}) if own_channels(hz) else {
            k: v for k, v in got.items() if k != "cc_own"}
    return sh if got is hz else dict(sh, hz=got)


def one_voice(sh):
    """sh with every note on the Hz bass's one channel (Own channel per note left out: outside Multi channel the CC
    goes out as one channel, so the notes are made as for one)."""
    hz = sh.get("hz")
    if not isinstance(hz, dict) or not hz.get("cc_own"):
        return sh
    return dict(sh, hz={k: v for k, v in hz.items() if k != "cc_own"})


BIG_TEXT = 100_000  # characters: a text this long (pasted / image notes, packed) is kept apart by shape_key


_KEY_MEMO = {}  # id(drawn shape) -> (shape, marshal bytes of it, its shape_key): known_key
_LIVE = {}  # id -> the project's own shapes (live_shapes): the only ones remembered


def known_key(sh):
    """True when sh is worth remembering its key by its bytes (known_key): a drawn shape (no text: its strokes have
    their own fingerprint; no pasted notes: big texts stay out of the key's work; no cut piece: its key holds its
    whole's fingerprint, which must be worked out again each time (whole_token: from_key looks it up), and its bytes
    would hold the whole drawing once per piece: hunt 2026-11-25)."""
    # (every kind, not only drawn custom shapes: curves / lines / funnels wrote their JSON at every key too, ~20 s of
    # the speed groups, 2026-12-18; a picture's big texts stay out like pasted notes)
    return (type(sh) is dict and "text" not in sh and "notes" not in sh and "cut" not in sh and "picture" not in sh
            and (sh.get("kind") != "custom" or type(sh.get("strokes")) is list))


def live_shapes(shapes):
    """The project's shapes now (App.shapes_changed): only their keys are remembered (the background job's copies,
    a Recolour's copy outside Multi, page copies... are keyed the JSON way, nothing kept: hunt 2026-11-25, a
    500-step drawn group kept ~0.5 GB of dead copies); the others forgotten."""
    global _KEY_MEMO, _LIVE
    _LIVE = {id(sh): sh for sh in shapes}
    if len(_KEY_MEMO) > len(_LIVE):
        _KEY_MEMO = {k: v for k, v in _KEY_MEMO.items() if _LIVE.get(k) is v[0]}


def shape_key(sh):
    """shape_key_made(sh), remembered for a drawn shape of the project (live_shapes) by its bytes (marshal: exact,
    ~20x quicker than its JSON: a 500-step Add between group of 8 circles wrote ~2.4 M points out at every edit,
    ~4 s; planned-features "ONLY CHANGED SHAPES"). Any change at all, in place too, gives other bytes = the key made
    again."""
    if not known_key(sh) or _LIVE.get(id(sh)) is not sh:
        return shape_key_made(sh)
    try:
        now = marshal.dumps(sh)
    except ValueError:  # (something marshal can't write: the JSON way)
        return shape_key_made(sh)
    got = _KEY_MEMO.get(id(sh))
    if got is not None and got[0] is sh and got[1] == now:
        return got[2]
    key = shape_key_made(sh)
    _KEY_MEMO[id(sh)] = (sh, now, key)
    return key


def shape_key_made(sh):
    """A shape as a key of the notes it makes (equal for exactly the same shape): its JSON text, with big texts
    (pasted / image notes, many MB) kept as the strings themselves, so they're never written out again: comparing
    the same string is instant (App.notes_key is asked at every rest of a drag). A Hz bass with another layer
    picked is the same shape (the same notes: picking a layer makes nothing again), and so is one with other CC
    lines (made_from), and one with another Channel per strip (strips.py: only channels change, App.notes_key keeps
    it; hunt 2026-10-23: each gap tried kept another copy of a 2 M-note paste)."""
    sh = made_from(sh)
    if "strips" in sh or "own_name" in sh:  # (own name: the same notes, nothing made again on a rename)
        sh = {k: v for k, v in sh.items() if k not in ("strips", "own_name")}
    if (sh.get("hz") or {}).get("layer"):
        sh = dict(sh, hz=with_layers(sh["hz"], layers_of(sh["hz"]), 0))
    if isinstance(sh.get("text"), dict) and "anchor" in sh["text"]:
        sh = dict(sh, text=text_unanchored(sh["text"]))
    texts = []
    out = without_big(sh, texts)
    tok = strokes_token(out.get("strokes"))
    if tok:  # (a text's strokes as their fingerprint: ~38,000 points not written out at every key)
        out["strokes"] = STROKES_MARK + tok
    cut = out.get("cut")
    if isinstance(cut, dict) and isinstance(cut.get("whole"), dict):  # (a piece's whole as its fingerprint: shared by
        out = dict(out, cut=dict(cut, whole=WHOLE_MARK + whole_token(cut["whole"])))  # its pieces, never changed;
        # every piece wrote its whole out at every key, a slice at 120 pieces took over a second: hunt 2026-11-19)
    return json.dumps(out, sort_keys=True) if not texts else (json.dumps(out, sort_keys=True), tuple(texts))


WHOLE_MARK = "\0whole:"  # (a piece's whole in a key: its fingerprint, whole_token)
_WHOLE_TOKENS = {}  # id(whole) -> (whole, fingerprint)
_TOKEN_WHOLES = {}  # fingerprint -> whole (from_key)
WHOLE_TOKENS_MOST = 512
_WHOLES_MOST = [WHOLE_TOKENS_MOST]  # (twice the project's wholes at the last keep_wholes, 512 at least)


def whole_token(whole):
    """A cut shape's whole's fingerprint, worked out once per whole dict (pieces share one; it's never changed in
    place: sliced / history)."""
    got = _WHOLE_TOKENS.get(id(whole))
    if got is None or got[0] is not whole:
        if len(_WHOLE_TOKENS) >= _WHOLES_MOST[0]:
            _WHOLE_TOKENS.clear()
            _TOKEN_WHOLES.clear()
        fp = hashlib.sha1(json.dumps(whole, sort_keys=True).encode()).hexdigest()
        got = _WHOLE_TOKENS[id(whole)] = (whole, fp)
        _TOKEN_WHOLES[fp] = whole
    return got[1]


def keep_wholes(wholes):
    """Forget every whole but these (the project's cut pieces'), then know each (from_key finds them all; the list
    may hold twice as many before it empties itself: 600 wholes emptied it halfway through, an error at every edit)."""
    kept = {}
    for w in wholes:
        got = _WHOLE_TOKENS.get(id(w))
        if got is not None and got[0] is w:
            kept[id(w)] = got
    _WHOLE_TOKENS.clear()
    _TOKEN_WHOLES.clear()
    _WHOLE_TOKENS.update(kept)
    _TOKEN_WHOLES.update((fp, w) for w, fp in kept.values())
    _WHOLES_MOST[0] = max(WHOLE_TOKENS_MOST, 2 * len(wholes))
    for w in wholes:
        whole_token(w)


def text_unanchored(tx):
    """A text's settings without its anchor (text.keep_anchor): where the text is kept when it's laid out again,
    never read by the notes. Out of the notes' keys, so moving the anchor (every rebuild on it) makes nothing again
    (it made a long text's notes twice per key typed / box changed)."""
    return {k: v for k, v in tx.items() if k not in ("anchor", "anchor_way")}


BIG_MARK = "\0big:"  # (a big text's place in shape_key's JSON: no saved text holds this character)


def without_big(sh, texts):
    """sh with every big text (BIG_TEXT; also inside a Gate sensitive merge's shapes, merges of merges too: a big
    paste merged was copied out again at every change) swapped for a mark, the texts added to texts in order."""
    out = {}
    for k, v in sh.items():
        if isinstance(v, str) and len(v) > BIG_TEXT:
            out[k] = BIG_MARK + str(len(texts))
            texts.append(v)
        elif k in ("merge", "unmerge") and isinstance(v, dict) and isinstance(v.get("parts"), list):
            out[k] = dict(v, parts=[without_big(p, texts) if isinstance(p, dict) else p for p in v["parts"]])
        else:
            out[k] = v
    return out


def with_big(sh, texts):
    """without_big's sh with the very texts put back (changes sh)."""
    for k, v in sh.items():
        if isinstance(v, str) and v.startswith(BIG_MARK):
            sh[k] = texts[int(v[len(BIG_MARK):])]
        elif k == "cut" and isinstance(v, dict) and isinstance(v.get("whole"), str) \
                and v["whole"].startswith(BIG_MARK):  # (a piece's whole, kept once by an undo step: history)
            v["whole"] = texts[int(v["whole"][len(BIG_MARK):])]
        elif k in ("merge", "unmerge") and isinstance(v, dict) and isinstance(v.get("parts"), list):
            for p in v["parts"]:
                if isinstance(p, dict):
                    with_big(p, texts)
    return sh


def from_key(key):
    """A copy of the shape shape_key was made from (big texts shared: a string never changes; a text's strokes
    shared too: never changed in place, text.Strokes)."""
    sh = json.loads(key) if isinstance(key, str) else with_big(json.loads(key[0]), key[1])
    st = sh.get("strokes")
    if isinstance(st, str) and st.startswith(STROKES_MARK):
        got = strokes_of(st[len(STROKES_MARK):])
        if got is None:  # (can't happen: asked right after shape_key, while the shape holds them)
            raise LookupError("a text's strokes are gone")
        sh["strokes"] = got
    cut = sh.get("cut")
    if isinstance(cut, dict) and isinstance(cut.get("whole"), str) and cut["whole"].startswith(WHOLE_MARK):
        whole = _TOKEN_WHOLES.get(cut["whole"][len(WHOLE_MARK):])
        if whole is None:  # (can't happen: asked right after shape_key, while the piece holds it)
            raise LookupError("a piece's whole is gone")
        sh["cut"] = dict(cut, whole=whole)
    return sh


def pasted_notes(sh):
    """Notes pasted from Domino (or pieces of them), or a plain copy made from one laid on tracks (Fill gaps, Remove
    Track: sh["from_paste"], hunt 2026-10-29): not made by Spiderweb (Turn into plain notes, Apply mask, merges,
    pictures...)."""
    if sh.get("from_paste") is True:
        return True
    return "notes" in sh and not sh.get("made") and "merge" not in sh and "picture" not in sh and \
        "picture_notes" not in sh


def heard_way(sh, mode, rule=None):
    """How the Channels mode fixes a notes shape's OWN overlaps on each of its tracks ("stretch" / "split"), or None
    when it keeps them: Single channel; Multi for notes Spiderweb made, or any with Remove overlaps; never As drawn,
    Sustain, held notes, pictures, masks. The notes are made so (sh["_heard"], heard_notes) before every tool works
    on them (user 2026-11-08: Glue, note tool pages, Recolour, flips work on the notes AS SHOWN; a long quiet note
    under a loud one shows loud to the long note's end in Single channel)."""
    if (mode == "raw" or "notes" not in sh or "picture" in sh or "picture_notes" in sh or is_mask(sh)
            or sh.get("held") is True or sustain_on(sh) or sh.get("_sus") is True):
        return None
    rule = rule or {}
    if mode == "auto" and keeps_laps(sh) and not rule.get("across"):
        return None
    return rule.get("way") or "stretch"


def keeps_laps(sh):
    """Notes keeping their own overlaps in Multi channel (without Remove overlaps): a Domino paste (pasted_notes), or
    notes made from one by Apply mask / Gate sensitive merge / Fill gaps (sh["paste_laps"]; overlap hunt 2026-11-08,
    user took A: Multi cut the paste's overlaps once copied, so Apply mask didn't sound like its preview)."""
    return pasted_notes(sh) or sh.get("paste_laps") is True


_FREE = {}  # id(a big stored notes text) -> (it, True): its notes have no overlaps of their own (heard_notes)
OVERLAP_GROUPS_MOST = 1 << 24  # (any_overlap's tables: tracks x keys; more = the sort below)


def self_overlaps(n, who):
    """Do two of these notes (start, end, key... rows) on the same track (who: 0, 1, 2...) and key overlap?
    The compiled loop does it in one pass when each track + key's notes come in start order (a paste mostly
    does; 5 M notes 290 -> ~30 ms); else a sort and each column gathered once (six gathers took 219 of 728 ms)."""
    fast = loops()
    if fast and len(n) > 1:
        k = n[:, 2]
        lo, hi = int(k.min()), int(k.max())
        nk = hi - lo + 1
        groups = (int(who.max()) + 1) * nk
        rows = n
        b = n.base
        if not n.flags.c_contiguous and isinstance(b, np.ndarray) and b.flags.c_contiguous and b.ndim == 2 and \
                b.dtype == np.int64 and len(b) == len(n) and b.ctypes.data == n.ctypes.data and \
                n.strides == b.strides:
            rows = b  # (a paste's notes come as the first columns of a wider array: start / end at the same places)
        if groups <= OVERLAP_GROUPS_MOST and rows.flags.c_contiguous:
            got = fast.any_overlap(rows, who * nk + (k - lo), groups)
            if got in (0, 1):
                return bool(got)
    k = n[:, 2]
    lo = int(k.min()) if len(k) else 0
    o = key_sort(who * (int(k.max()) - lo + 1 if len(k) else 1) + (k - lo), n[:, 0])  # (keys past 255 / below 0
    # too: * 256 mixed two tracks' notes, an overlap between them missed)
    x = who[o]
    over = x[1:] == x[:-1]
    x = n[o, 2]
    over &= x[1:] == x[:-1]
    del x
    s = n[o, 0]
    over &= s[1:] < n[o[:-1], 1]
    return bool(over.any())


def heard_notes(sh, notes, tracks, ppq=None):
    """A notes shape's notes with its own overlaps on each track fixed as sh["_heard"] says (heard_way; Single's
    rule: the later start wins, cut + stretch or split around). None / no overlaps: as they are. A big pasted text
    found without overlaps is remembered (moved / stretched / cut copies of it never get any)."""
    way = sh.get("_heard")
    if not way or len(notes) < 2 or np.ndim(notes) != 2 or np.shape(notes)[1] != 4:
        return notes, tracks
    text = sh.get("notes")
    big = isinstance(text, str) and len(text) > 10_000
    if big:
        got = _FREE.get(id(text))
        if got is not None and got[0] is text:
            return notes, tracks
    n = np.asarray(notes, np.int64)
    ids, who = (None, np.zeros(len(n), np.int64)) if tracks is None else \
        unique_inverse(np.asarray(tracks, np.int64).ravel())
    if not self_overlaps(n, who):
        if big:
            if len(_FREE) > 64:
                _FREE.clear()
            _FREE[id(text)] = (text, True)
        return notes, tracks
    rows = np.zeros((len(n), 6), np.int64)
    rows[:, :4], rows[:, 4] = n[:, :4], who
    rows[:, 5] = np.arange(len(n))  # (each note's row, ridden along: _read_at_shown)
    del who  # (in rows now: 40 MB less at 5 M notes while they're fixed)
    pts = sh.get("pts")
    back = bool(pts) and pts[1][0] < pts[0][0]
    if back:  # (flipped sideways: fixed as the unflipped notes are, then mirrored back = the exact mirror of what showed
        hi = int(n[:, 1].max())  # unflipped; user took B 2026-11-08, the overlaps stay stored; mirrored within 0..hi:
        rows[:, 0], rows[:, 1] = hi - n[:, 1], hi - n[:, 0]  # the compiled loops want no ticks below 0)
    low = min(0, int(rows[:, 0].min()))  # (notes before beat 0: moved up meanwhile, for the same reason)
    if low:
        rows[:, :2] -= low
    rows = split_overlaps(rows) if way == "split" else resolve_overlaps(rows)
    if low:
        rows[:, :2] += low
    if back:
        rows[:, 0], rows[:, 1] = hi - rows[:, 1], hi - rows[:, 0]
        # (READ WHERE THE NOTE SHOWS, user 2026-11-12: mirrored back, a note's start moves (stretched to an earlier
        # note's end, or cut); a shape reading its own line reads it at that shown start, as with Gate subtract;
        # case 392786383)
        if ppq:
            rows = _read_at_shown(sh, rows, n, ppq)
    out = np.ascontiguousarray(rows[:, :4])
    if tracks is None:
        return out, None
    return out, ids[rows[:, 4]]


def _read_at_shown(sh, rows, n, ppq):
    """heard_notes' fixed rows (column 5 = each one's row in n) of a sideways-flipped shape reading its own velocity
    line: a note whose start moved reads the line at its shown start. Only when the line read at the unmoved starts
    gives exactly their velocities (the reading the notes were made with); else as they are."""
    if not reads_line(_unglued_view(sh)):  # (glue runs after: its notes read the line as these do)
        return rows
    env = velocity_env(sh)
    if len({v for _, v in env}) == 1:
        return rows
    path = dedupe(np.concatenate(cached_arrays(sh)))[:, 0] * ppq
    t_lo, t_hi = float(path.min()), float(path.max())
    moved = rows[:, 0] != np.asarray(n)[rows[:, 5], 0]
    if not moved.any():
        return rows
    got = env_velocities(env, from0_starts(sh, rows, rows[:, 0], ppq), t_lo, t_hi)
    same = ~moved & (rows[:, 3] == np.asarray(n)[rows[:, 5], 3])  # (not merged with a louder one)
    if not (got[same] == rows[same, 3]).all():
        return rows
    rows = rows.copy()
    rows[moved, 3] = got[moved]
    return rows


PASTE_KEPT_MOST = 4  # (pasted texts whose repeat check / own-overlap fix are kept: _PASTE_KEPT)
PASTE_KEPT_LEAST = 100_000  # (fewer notes: done each time, it's quick)
_PASTE_KEPT = {}  # packed notes text -> {"stats", "keep", way: the fixed notes as pasted (unmoved) or True: none}


def paste_moved(sh, ppq, keys):
    """A plain pasted-notes shape only MOVED since pasted, none of its notes past the piano roll's edges:
    (text, rows, ticks, keys shifted, its kept work), else None. Its notes = its packed rows shifted, every row
    by the same amount (custom.block_shift): repeats and its own overlaps are the very same as unmoved, moved."""
    text = sh.get("notes")
    if (sh["kind"] != "custom" or not isinstance(text, str) or len(text) < 10_000 or not sh.get("own_vel")
            or sh.get("cut") or "merge" in sh or "picture" in sh or sh.get("lapped") or sh.get("_free")
            or sh.get("hz") or sh.get("cycle")):
        return None
    rows = unpack_notes(text)
    if len(rows) < PASTE_KEPT_LEAST:
        return None
    got = block_shift(sh, ppq, rows)
    if got is None:
        return None
    T0, K0 = got
    kept = _PASTE_KEPT.get(text)
    if kept is None:
        if len(_PASTE_KEPT) >= PASTE_KEPT_MOST:
            _PASTE_KEPT.clear()
        kept = _PASTE_KEPT[text] = {"stats": (int(rows[:, 0].min()), int(rows[:, 1].min()), int(rows[:, 2].min()),
                                              int(rows[:, 2].max()))}
    s0, e0, k0, k1 = kept["stats"]
    if s0 + T0 < 0 or e0 + T0 <= 0 or k0 + K0 < 0 or k1 + K0 >= keys:  # (cut / clipped at an edge: the long way)
        return None
    return text, rows, T0, K0, kept


def moved_rows(rows, keep, T0, K0, cols=5):
    """rows (start, end, key, velocity[, track]) at keep (None: all) shifted by T0 ticks, K0 keys -> a new int64
    array, made column by column (no whole-array copies on the way)."""
    n = len(rows) if keep is None else len(keep)
    out = np.empty((n, cols), np.int64)
    for c, d in zip(range(cols), (T0, T0, K0, 0, 0)):
        col = rows[:, c] if keep is None else rows[keep, c]
        if d:
            np.add(col, d, out=out[:, c], dtype=np.int64)  # (worked out in 64 bits: kept rows may be 32-bit)
        else:
            out[:, c] = col
    return out


def paste_keep(sh, rows, kept):
    """The rows a pasted shape keeps (unique_rows; an Extract keeps its doubles): None = all."""
    if sh.get("extract"):
        return None
    if "keep" not in kept:
        keep = unique_index(rows)
        kept["keep"] = None if len(keep) == len(rows) else keep
    return kept["keep"]


def moved_paste(sh, ppq, keys):
    """kind_notes_tracks of a pasted shape only moved (paste_moved), or None: exactly what the long way gives
    (block_notes, the edge cut, unique_rows), without its copies (a 5 M-note move: 0.46 s, +577 MB before)."""
    got = paste_moved(sh, ppq, keys)
    if got is None:
        return None
    text, rows, T0, K0, kept = got
    out = moved_rows(rows, paste_keep(sh, rows, kept), T0, K0)
    return out[:, :4], out[:, 4]


def heard_kind(sh, ppq, keys):
    """heard_notes(sh, *kind_notes_tracks(...)). A pasted shape only moved: its own overlaps fixed ONCE where it was
    pasted and kept, then shifted (fixing commutes with moving every note by the same ticks and keys: the same
    notes, test overlap_lean)."""
    bent = _BENT.get(sh.get("_bent")) if sh.get("_bent") else None
    if bent is not None:  # (notes a Shape tab made: shape_tabs_done)
        _BENT.move_to_end(sh["_bent"])
        return bent[0].copy(), (bent[1].copy() if bent[1] is not None else None)
    way = sh.get("_heard")
    got = paste_moved(sh, ppq, keys) if way else None
    if got is None:
        return heard_notes(sh, *kind_notes_tracks(sh, ppq, keys), ppq)
    text, rows, T0, K0, kept = got
    keep = paste_keep(sh, rows, kept)
    fixed = kept.get(("heard", way, keep is None))
    if fixed is None:
        base = moved_rows(rows, keep, 0, 0)
        n, tr = heard_notes(sh, base[:, :4], base[:, 4])
        if n.base is base or n is base:  # (no overlaps of its own: nothing to fix)
            fixed = True
        else:
            small = n.min() >= -(1 << 31) and n.max() < 1 << 31
            fixed = (n.astype(np.int32) if small else n, np.asarray(tr).astype(np.int32))
        kept[("heard", way, keep is None)] = fixed
    if fixed is True:
        out = moved_rows(rows, keep, T0, K0)
        return out[:, :4], out[:, 4]
    n, tr = fixed
    return moved_rows(n, None, T0, K0, 4), tr.astype(np.int64)


def colours_first(sh):
    """A sliced piece whose WHOLE (its pages / Glue now in the piece's cut) ran its colour steps before its pages
    (Recolour order names "page" after a colour step): the whole's pages see the colours, so a Glue only joins notes of
    one colour (engine.fx_notes, sliced.source; sweep 219222248)."""
    r = sh.get("recolour")
    o = r.get("order") if isinstance(r, dict) else None
    if not isinstance(o, list) or PAGE not in o or o.index(PAGE) == 0 or sh.get("fx"):
        return False
    whole = (sh.get("cut") or {}).get("whole") or {}
    return bool(whole.get("glue") or whole.get("fx"))


def colour_split(sh):
    """recolour.page_split for shape sh (a Recolour on): its colour steps that run before one of its note tool pages,
    or None (all after them: no "page" in its saved order, or every page entry first)."""
    r = sh["recolour"]
    o = r.get("order") if isinstance(r, dict) else None
    if not isinstance(o, list) or PAGE not in o:
        return None
    n = len(pages(sh.get("fx")))
    rc = clean_recolour(r) if n else None
    if rc is None:
        return None
    return page_split(dict(rc, **{k: r[k] for k in ("_upto", "most") if k in r}), n)


def pages_coloured(sh, inner, keep):
    """sh (without its Recolour) with a {"tool": "colours", "rc": ...} step in front of each page j of inner (the
    colour steps running right before it: fx_notes / colour_step) and only its first keep pages (the ones after the
    colour step being edited skipped, with the steps after them)."""
    out, j = [], 0
    for st in sh.get("fx") or ():
        if is_page(st):
            if j >= keep:
                break
            if j in inner:
                out.append({"tool": "colours", "rc": inner[j]})
            j += 1
        out.append(st)
    sh = {k: v for k, v in sh.items() if k != "fx"}
    if out:
        sh["fx"] = out
    return sh


def colours_before_flips(rc, axes):
    """A colour step's Recolour for notes that a later flip step (axes: sh["_m"], the flips still to come) has not
    mirrored yet: its frame (the shape as shown, recolour.py FRAME) counts those flips undone, so the colours are
    worked out where the notes really are and the flip then carries them (flips / turns carry the pattern,
    recolour-1.md; with a Glue between the colours and the flip the frame stayed as shown and a Stir looked up the
    mirrored spots)."""
    if not axes or not isinstance(rc, dict):
        return rc
    from notes.recolour import SIDEWAYS, UPSIDE, moved
    tmp = {"recolour": rc}
    for axis in axes:
        moved(tmp, SIDEWAYS if axis == "time" else UPSIDE)
    return tmp["recolour"]


def colour_step(notes, tracks, rc, ppq):
    """The notes after a "colours" step (pages_coloured): their colours only, as Recolour rc makes them (the notes as
    they are then, never settled: the page after it gets the very same notes, only coloured)."""
    rule = rule_of(rc)
    if rule is None or not len(notes):
        return notes, tracks
    if rule.get("stir"):
        rule["ppq"] = ppq
    return recoloured(notes, tracks, rule, True, False, None)


def _has_shape_tab(r):
    """A Shape step in Recolour r: a Stir tab, the Warp or the Liquify set to Shape (notes/shape_bend.has_shape)."""
    s = r.get("stir")
    return (any(isinstance(x, dict) and x.get("moves") == "shape" for x in (s if isinstance(s, list) else [s]))
            or any(isinstance(r.get(k), dict) and r[k].get("moves") == "shape" for k in ("warp", "liquify")))


def shape_tabs_done(sh, ppq, keys, get):
    """sh with its Stir tabs set to Shape done (PLAN.md "Deform shapes", notes/shape_bend.py): its lines bent, those
    tabs taken out of its Recolour (the colour steps stay). The box the tabs measure in = its notes' before the bend
    (the box stays put, user). A shape that can't be bent this way keeps its lines. A bend folding the shape over
    itself (shape_bend.PULL): (notes, tracks) made here, its notes pulled into place, then its colour steps."""
    from notes.shape_bend import (PULL, benders_of, bent_shape, colour_part, is_shape_liquify, is_shape_warp,
                                  liquify_shape, off_without, pulled, shape_places, shape_tabs, warp_shape)
    r = sh["recolour"]
    from notes.shape_bend import shape_step_tags
    upto = sh.get("_upto")
    if isinstance(upto, (list, tuple)) and len(upto) == 2 and tuple(upto) in shape_step_tags(r):
        # (a Shape step being edited by the step runner (pages / Sustain after it): it and the Shape steps before it
        # run, EVERY other step after it skipped (they all come after the Shape steps; hunt 2026-11-17)
        from notes.recolour import clean_recolour, step_place
        j = step_place(clean_recolour(r) or {}, upto[0], upto[1])
        if j is not None:
            r = dict(r, _upto=j)
            sh = dict(_steps_off(sh), recolour=r, **({"off": sh["off"]} if sh.get("off") else {}))
    tabs = shape_tabs(r, sh.get("off"))  # (a tab switched off in Properties bends nothing)
    wp = warp_shape(r, sh.get("off"))  # (the Warp set to Shape, stage F: after the Stir tabs)
    lq = liquify_shape(r, sh.get("off"))  # (the Liquify set to Shape, stage G: last)
    rest = colour_part(r)
    out = dict(sh, recolour=rest) if rest else without_recolour(sh)
    if sh.get("off"):  # (the colour steps' numbers once the Shape tabs are out)
        off = off_without(sh["off"], shape_places(r))
        gone = [[k, 0] for k, yes in (("warp", is_shape_warp(r)), ("liquify", is_shape_liquify(r))) if yes]
        off = [e for e in off if list(e) not in gone]
        if off:
            out["off"] = off
        else:
            out.pop("off", None)
    if (not tabs and wp is None and lq is None) or not can_recolour(sh) or even_on(sh):
        return out  # (Even steps: its Shape steps bend nothing while ticked, they'd break the even steps)
    if sh.get("cut") and not sh["cut"].get("mould"):
        # (A SLICED PIECE of a bent shape, hunt 2026-11-17, user took A: the WHOLE bent, then cut by the knife where it
        # was drawn over the bent notes; the piece keeps its Shape tab, its pages / colour steps run on its part)
        from notes.sliced import moved_by, source
        got = source(sh)
        halves = (got[1] if sh["kind"] == "custom" else sh["cut"].get("knife")) if got else None
        if got is not None and halves:
            src = dict(got[0])
            if isinstance(src.get("recolour"), dict):  # (the whole measures in its own box: the piece's colour
                # bookkeeping (its box inside the whole's, the flip at the cut) is the piece's, not the whole's)
                src["recolour"] = {k: v for k, v in src["recolour"].items() if k not in ("whole", "cut_frame")}
            whole = shape_tabs_done(src, ppq, keys, get)
            made, tracks = get(_steps_off(without_recolour(whole)))
            made = np.asarray(made, np.int64)
            if len(made):
                made, tracks = knife_cut(made[:, :4], None if tracks is None else np.asarray(tracks, np.int64),
                                         halves, moved_by(sh), ppq)
            return dict(out, _bent=bent_token(made, tracks))
    # (SHAPE TABS RUN FIRST, hunt 2026-11-17: the notes the bend sees are the plain ones, before Glue, pages,
    # Sustain, Gate extend / subtract, Gate aware flip; those then run on the bent notes as usual)
    base = _steps_off(without_recolour(sh))
    notes, before = get(base)
    if not len(notes):
        return out
    rule = rule_of(r) or {}
    rule["ppq"] = ppq
    from notes.recolour import colour_box
    box, own = colour_box(notes, rule, free_box(base, notes, get, keys))
    benders = benders_of(tabs, wp, rule, box, own, ppq, lq)
    # (AT THE EDGES on Shape tabs, PLAN.md "Never escape": Fit inside / Cut off set on each tab's bender; the last
    # step's Cut / Fit trims the finished notes to the box (fin); a Cut with steps after it = the pulled way)
    from notes.shape_bend import FOLDS, clip_box, edge_rect, edge_samples, fold_notes, last_edge, mid_fold, set_edges
    last, mid_cut = last_edge(tabs, wp, lq)
    folds_mid = mid_fold(tabs, wp, lq)  # (a Bounce / Wrap with steps after it: notes bent + folded as they go)
    edges = None
    if any(st.get("shape_edge", "escape") != "escape" for st in tabs):
        # (measured on whole-key note boxes (a row's notes / a Fill row's outline reach half a key up and down) and
        # finely enough for the shortest ripple; Fit sizes them into the box's rows grown half a key, so no box
        # corner reaches a row past it: hunt 2026-11-24)
        from notes.shape_bend import cell_samples
        waves = [st["ripple_len"] / 100 for st in tabs if st.get("ripple")]
        r0 = edge_rect(tabs[0], rule, box, own, ppq)
        wave = min(waves) if waves else None
        rows = edge_samples(notes, ppq, wave)
        cells = (cell_samples(rows, wave * (r0[3] - r0[2] + 1) if wave else None), r0,
                 (r0[0], r0[1], r0[2] - 0.5 + 1e-3, r0[3] + 0.5 - 1e-3))  # (cut notes: whole-key boxes)
        # (the outline way lays rows at their middles; a short ripple swings within one row's height, so then the
        # whole key counts there too)
        edges = cells if wave else (rows, r0)
        set_edges(benders, tabs, *edges)

    def fin(made, tracks):
        if edges is None:
            return made, tracks
        if last in ("cut", "fit"):
            return clip_box(made, tracks, edges[1])
        if last in FOLDS:  # (the last step's Bounce / Wrap: the finished notes folded in exactly)
            return fold_notes(made, tracks, last, edges[1])
        return made, tracks

    def look(t, k):  # (the last tab first: tab 2 bent what tab 1 left; the Warp last)
        for b in reversed(benders):
            t, k = b.look_tk(t, k)
        return t, k

    def within(t, k):
        ok = benders[0].within(t, k)
        for b in benders[1:]:
            ok = ok | b.within(t, k)
        return ok
    from notes.shape_bend import AS_NOTES, Folded, note_boxes_bent
    from notes.shape_bend import always_cut
    # (pasted notes and kinds whose lines can't be bent (funnel, Glissando, joined curves, per-dot polylines): always
    # bent note by note, measured the cut way, whatever the tick says: hunt 2026-11-17 #5)
    as_notes = always_cut(base)
    # (CUT NOTES WHERE BENT, user 2026-11-17, a tick per Shape step, on by default: a drawn shape's notes made unbent,
    # then bent + cut like pasted notes. Steps before the first ticked one bend the outline (notes laid in it), the
    # ticked one and every later one bend + cut those notes)
    chops = [st.get("chop", True) for st in tabs] + [x.get("chop", True) for x in (wp, lq) if x is not None]
    first = next((i for i, c in enumerate(chops) if c), None)
    # (notes cut where bent are boxes half a key past their row each way: the Stir tabs measure in that box, so a
    # Turn of 90 maps the notes onto themselves exactly (user 2026-11-17: the turned square stuck out half a key's
    # worth of ticks and lost its top row). The Warp grid / Liquify brush stay on the box as drawn)
    cell = (box[0], box[1], box[2] - 0.5, box[3] + 0.5), (own[0], own[1], own[2] - 0.5, own[3] + 0.5)
    note_benders = [_cell_stir(st, rule, box, own, cell, ppq) for st in tabs] + benders[len(tabs):]
    if edges is not None:
        set_edges(note_benders, tabs, *cells)
    if as_notes or first == 0 or mid_cut or folds_mid:  # (a Cut off with steps after it: pulled, exact to the tick)
        got = AS_NOTES
        benders = note_benders  # (look / within / bend_tk below read it)
    elif first is None:
        got = bent_shape(out, tabs, rule, box, own, ppq, wp, lq, edges)
    else:
        lead_tabs = tabs[:first]
        lead_wp = wp if first > len(tabs) else None  # (the Liquify runs last: never before a ticked step)
        lead_lq = None
        got = bent_shape(out, lead_tabs, rule, box, own, ppq, lead_wp, lead_lq, edges)
        if got is None or got == PULL:  # (the outline can't take the steps before: every step cuts)
            got = AS_NOTES
            benders = note_benders
        else:
            return _chopped_after(got, base, notes, before, benders[:first], note_benders[first:], box, ppq, keys, get,
                                  any(st["bend_colours"] for st in lead_tabs)
                                  or (lead_wp is not None and lead_wp.get("bend_colours", True))
                                  or (lead_lq is not None and lead_lq.get("bend_colours", True)), out, sh, fin)
    if got is None:
        return out
    # (COLOURS BEND TOO, user 2026-11-17, a tick per tab, on by default: each note of the bent shape takes the
    # colour of the note found where the bend brings it from in the shape before, so a Colours cycle / drawn areas
    # keep their look instead of being laid again on the new outline. Off = made on the bent shape)
    bend = (any(st["bend_colours"] for st in tabs) or (wp is not None and wp.get("bend_colours", True))
            or (lq is not None and lq.get("bend_colours", True)))
    if got in (AS_NOTES, PULL):
        # (pasted / plain notes, stage D, and kinds whose lines can't be bent (funnel, Glissando, joined curves, a
        # polyline with Last note per dot): each note a tiny box bent forwards, chopped where the bend curves it.
        # Folding bends: pulled (a drawn shape's touching pieces joined, notes' pieces kept apart))
        made, tracks = get(dict(base, _free=True) if "pts" in base else base)  # (past the edges too: cut after)
        # (a Liquify set to Shape alone: its pieces kept between brush updates, only notes under changed cells bent)
        lone_lq = benders[0] if len(benders) == 1 and lq is not None else None

        def bend_tk(t, k):
            p = np.column_stack((t, k))
            for b in benders:
                p = b.bend2(p)
            return p[:, 0], p[:, 1]
        try:
            if got == PULL or mid_cut or any(st["polar"] or st["kaleido"] >= 2 for st in tabs):
                raise Folded
            if folds_mid:  # (a Bounce / Wrap with steps after it, hunt 2026-11-24: bent up to it, folded exactly
                # like the last step's, then the later steps bend those notes; bending one piece across a Wrap
                # seam stretched it over the whole box)
                made, tracks = _folded_parts(made, tracks, benders, ppq, edges[1], look)
                return dict(out, _bent=bent_token(*fin(*_on_keys(made, tracks, keys))))
            if not as_notes and first is not None:  # (a drawn shape cut where bent: its edge from the bent outline)
                made, tracks, full = note_boxes_bent(made, tracks, bend_tk, ppq, look, lengths=True, raw=True,
                                                     kept=lone_lq)
                made, tracks = _outline_edge(sh, ppq, keys, get, made, tracks, full)
            else:
                made, tracks = note_boxes_bent(made, tracks, bend_tk, ppq, look, kept=lone_lq)
        except Folded:
            laid = None
            if got == PULL and not bend and tracks is not None and len(made) and base.get("cycle"):
                from notes.custom import cycle_turns
                if np.array_equal(np.asarray(tracks), cycle_turns(base, made[:, :3], ppq)):
                    laid = cycle_turns  # (its colours are its Colours cycle alone: laid again on the result)
            if laid is not None:
                # (hunt 2026-11-17: a drawn shape that folds with Colours bend too OFF: a row's touching pieces
                # joined whatever their colour, then its Colours cycle laid on them as if drawn that way, not
                # stairs of the rows they came from; the nearest drawn note's colour ran out past the box: user)
                made, _ = pulled(made, None, look, box, ppq, joined=True, within=within)
                tracks = laid(base, made[:, :3], ppq) if len(made) else np.zeros(0, np.int64)
            else:
                made, tracks = pulled(made, tracks, look, box, ppq, joined=got == PULL, within=within)
        return dict(out, _bent=bent_token(*fin(*_on_keys(made, tracks, keys))))
    # (LINES WAY, colours drawn only (user 2026-11-25 took A): a drawn shape whose colours are its areas / stroke
    # colours alone keeps the bent shape's own: those are bent along with the lines, exact to each bent border. The
    # nearest-note look-up gave ~9 % of sample15's notes a neighbour's colour near borders (stray one-row slivers))
    carried = bend and before is not None and len(before) and not _drawn_colours_only(base)
    if not carried and (edges is None or last == "escape"):
        return got
    from notes.recolour import nearest
    made, tracks = get(_steps_off(without_recolour(got)))
    made = np.asarray(made, np.int64)
    if carried:
        tracks = None
        if len(made):
            t, k = look((made[:, 0] + made[:, 1]) / 2, made[:, 2].astype(np.float64))
            tracks = np.asarray(before)[nearest(notes, t, k, own=False)]
    return dict(got, _bent=bent_token(*fin(made, tracks)))


def _drawn_colours_only(sh):
    """A drawn custom shape whose notes' colours come only from its drawing (areas, stroke outline colours): no
    Colours cycle, no Nested / Tiles / Ripples fill, not text or notes. Bent the lines way, its areas and strokes
    go along, so the bent shape's own colours are already the bent colours (shape_tabs_done)."""
    from notes.custom import cycling, has_pattern
    return (sh.get("kind") == "custom" and not sh.get("text") and "notes" not in sh and not sh.get("merge")
            and not cycling(sh) and not has_pattern(sh))


def _folded_parts(made, tracks, benders, ppq, rect, look):
    """Notes bent through benders in parts, split at each Bounce / Wrap (a bender's .fold): each part bent like pasted
    notes, then folded into rect exactly (shape_bend.fold_notes: pieces cut at the box's sides)."""
    from notes.shape_bend import fold_notes, note_boxes_bent
    made = np.asarray(made, np.int64)
    part = []
    for b in list(benders) + [None]:
        if b is not None:
            part.append(b)
            if b.fold is None:
                continue
        if part and len(made):
            kind = part[-1].fold[0] if part[-1].fold is not None else None
            saved = [x.fold for x in part]
            for x in part:  # (the fold done on the notes below, not on the bent points)
                x.fold = None
            try:
                def bend_tk(t, k, part=part):
                    p = np.column_stack((t, k))
                    for x in part:
                        p = x.bend2(p)
                    return p[:, 0], p[:, 1]

                def back(t, k, part=part):
                    for x in reversed(part):
                        t, k = x.look_tk(t, k)
                    return t, k
                made, tracks = note_boxes_bent(made, tracks, bend_tk, ppq, back)
            finally:
                for x, f in zip(part, saved):
                    x.fold = f
            if kind is not None:
                made, tracks = fold_notes(made, tracks, kind, rect)
        part = []
    return made, tracks


def _cell_stir(st, rule, box, own, cell, ppq):
    """A Stir tab's bender for cut notes: measured in the box grown half a key each way (cell), with its Centre point
    and Area spot kept on the very spot they mark on the drawn box (hunt 2026-11-17: a corner Centre point moved half
    a key, a Turn 180 there lost a row)."""
    from notes.shape_bend import StirBend
    plain, grown = StirBend(st, rule, box, own, ppq), StirBend(st, rule, cell[0], cell[1], ppq)
    moved = {}
    for key in ("centre", "spot"):
        v = st.get(key)
        if isinstance(v, (list, tuple)) and len(v) == 2:
            t, k = plain.from_unit(np.float64(v[0] / 100), np.float64(v[1] / 100))
            x, y = grown.to_unit(t, k)
            moved[key] = [float(x) * 100, float(y) * 100]
    return StirBend(dict(st, **moved), rule, cell[0], cell[1], ppq) if moved else grown


def _chopped_after(got, base, notes, before, lead, rest, box, ppq, keys, get, bend, out, sh, fin=None):
    """shape_tabs_done when a later Shape step cuts notes and the ones before it don't: got = the shape with its
    outline bent by the steps before (benders lead), its notes made (colours carried back through lead when bend),
    then bent + cut by the rest (benders rest) like pasted notes. Returns out with its "_bent" notes."""
    from notes.shape_bend import Folded, StirBend, note_boxes_bent, pulled
    plain = _steps_off(without_recolour(got))
    made, tracks = get(dict(plain, _free=True) if "pts" in plain else plain)
    made = np.asarray(made, np.int64)
    if bend and before is not None and len(before) and len(made) and not _drawn_colours_only(base):
        # (colours drawn only: its areas were bent along with the lead's lines, exact; user 2026-11-25 took A)
        from notes.recolour import nearest
        t, k = (made[:, 0] + made[:, 1]) / 2, made[:, 2].astype(np.float64)
        for b in reversed(lead):
            t, k = b.look_tk(t, k)
        tracks = np.asarray(before)[nearest(notes, t, k, own=False)]

    def look(t, k):
        for b in reversed(rest):
            t, k = b.look_tk(t, k)
        return t, k

    def within(t, k):
        ok = rest[0].within(t, k)
        for b in rest[1:]:
            ok = ok | b.within(t, k)
        return ok

    def bend_tk(t, k):
        p = np.column_stack((t, k))
        for b in rest:
            p = b.bend2(p)
        return p[:, 0], p[:, 1]
    try:
        # (Warp / Liquify benders are StirBends too, with only a ripple: .get, user's crash 2026-11-17 (a Stir tab
        # unticked + a Warp ticked))
        if any(isinstance(b, StirBend) and (b.st.get("polar") or b.st.get("kaleido", 0) >= 2) for b in rest):
            raise Folded
        made, tracks, full = note_boxes_bent(made, tracks, bend_tk, ppq, look, lengths=True, raw=True)
        made, tracks = _outline_edge(sh, ppq, keys, get, made, tracks, full)
    except Folded:
        made, tracks = pulled(made, tracks, look, box, ppq, joined=False, within=within)
    made, tracks = _on_keys(made, tracks, keys)
    return dict(out, _bent=bent_token(*(fin(made, tracks) if fin else (made, tracks))))


NESTED_SOLID = True  # (_outline_edge's solid rows skip a Nested fill with no empty step: same rows)


def _outline_edge(sh, ppq, keys, get, made, tracks, full=None):
    """A drawn shape's cut notes (made, tracks) with each key row's EDGE taken from its bent outline (user 2026-11-17,
    test28: the cut rows' starts wobbled round a smooth curve; picked "edge from the outline"): the shape made the
    outline way (every Shape step's Cut notes where bent off) gives each row's spans; pieces are clipped to them, the
    first / last piece of a span reaches its ends: a plain Fill. Other fills (Spam, outlines, patterns: their row ends
    are real notes) are only CLIPPED to the solid outline: pieces past it gone, nothing stretched (user 2026-11-17,
    test29's previews). Shapes without a fill (lines): left as cut. made: as note_boxes_bent(raw=True) left them
    (not sorted yet)."""
    if not sh.get("fill") or not len(made):
        from notes.shape_bend import _by_start
        return _by_start(made, tracks) if len(made) else (made, tracks)
    stretch = sh.get("fill") == "fill"
    import copy as _copy
    r = _copy.deepcopy(sh["recolour"])
    st = r.get("stir")
    for x in (st if isinstance(st, list) else [st] if isinstance(st, dict) else []):
        if isinstance(x, dict):
            x["chop"] = False
    for k in ("warp", "liquify"):
        if isinstance(r.get(k), dict):
            r[k]["chop"] = False
    solid = dict(sh, recolour=r, fill="fill")
    if NESTED_SOLID:
        from notes.custom import has_areas, has_nested
        if has_nested(solid) and not sh["nested"].get("skip"):
            # (no step left empty: the steps fill exactly the plain shape; heavy sweep 2026-11-17, 480 steps were
            # worked out again on the bent outline only to be merged back: 5 s. Tiles / Ripples / areas the
            # Nested fill was hiding go too: dropping it alone switched them on)
            for k in ("nested", "tiles", "ripples", "areas"):
                solid.pop(k, None)
        elif has_areas(solid) and all(len(a) > 2 and a[2] for a in sh["areas"]):
            solid.pop("areas")  # (coloured areas, none emptied: they only colour the plain fill's rows; 1.6 s)
    res = shape_tabs_done(solid, ppq, keys, get)  # (the outline's solid rows)
    line, _ = get(_steps_off(without_recolour(res)))
    from notes.shape_bend import CHOP_PART, edge_from_rows
    return edge_from_rows(np.asarray(made, np.int64), tracks, np.asarray(line, np.int64),
                          max(int(ppq) // CHOP_PART, 1), stretch, full)


STEP_KEYS = ("fx", "_m", "glue", "sustain", "extend", "subtract", "gate_flip", "order", "off", "_upto")


def _steps_off(sh):
    """sh's notes as made before any of its steps (no pages, Glue, Sustain, Gate extend / subtract / aware flip)."""
    return {k: v for k, v in sh.items() if k not in STEP_KEYS}


_BENT = OrderedDict()  # (bent_token -> (notes, tracks): notes a Shape tab made, handed to heard_kind by sh "_bent")
BENT_KEPT = 6


HASH_SPLIT = 1 << 23  # (bytes: more = hashed in pieces on several cores)
_HASH_POOL = []
_HASH_LOCK = threading.Lock()


def _content_hash(parts):
    """A name for the bytes of parts (contiguous arrays / bytes), read in place (no copy). Big ones in pieces on half
    the cores (hashlib lets go of the GIL), then the pieces' digests hashed (Cut notes where bent: 2.9 M notes =
    160 MB, 113 ms on one core with a copy, 2026-11-17). Each part's length counts too."""
    import hashlib
    views = [memoryview(p).cast("B") for p in parts]
    total = sum(len(v) for v in views)
    if total < HASH_SPLIT:
        h = hashlib.blake2b(digest_size=12)
        for v in views:
            h.update(v)
        return h.hexdigest()
    with _HASH_LOCK:  # (notes are made on more than one thread)
        if not _HASH_POOL:
            from concurrent.futures import ThreadPoolExecutor
            import os
            workers = max(1, (os.cpu_count() or 2) // 2)
            _HASH_POOL.extend((ThreadPoolExecutor(workers, thread_name_prefix="hash"), workers))
        pool, workers = _HASH_POOL
    size = max(HASH_SPLIT // 4, -(-total // (workers * 2)))
    pieces = [v[i:i + size] for v in views for i in range(0, len(v), size)] or [b""]
    h = hashlib.blake2b(digest_size=12)
    h.update(repr([len(v) for v in views]).encode())
    for d in pool.map(lambda b: hashlib.blake2b(b, digest_size=16).digest(), pieces):
        h.update(d)
    return h.hexdigest()


def bent_token(notes, tracks):
    """A name for notes (and tracks) a Shape tab made, kept a while: sh["_bent"] = it makes heard_kind give them as
    the shape's own notes (every step after runs on them). Named by their content (the notes caches see it)."""
    notes = np.ascontiguousarray(notes, np.int64)
    tr = None if tracks is None else np.ascontiguousarray(tracks, np.int64)
    token = _content_hash([notes, b"|" if tr is None else tr])
    _BENT[token] = (notes, None if tracks is None else np.asarray(tracks, np.int64))
    _BENT.move_to_end(token)
    while len(_BENT) > BENT_KEPT:
        _BENT.popitem(last=False)
    return token


def _on_keys(notes, tracks, keys):
    """Bent notes cut to the piano roll: keys 0 .. keys - 1, from tick 0 (past it: kept / wrapped by the caller)."""
    if len(notes):
        keep = (notes[:, 2] >= 0) & (notes[:, 2] < keys) & (notes[:, 1] > 0)
        notes = notes[keep]
        notes[:, 0] = np.maximum(notes[:, 0], 0)
        tracks = tracks[keep] if tracks is not None else None
    return notes, tracks




DEEP = 50  # steps: more, and fx_notes makes the notes before each one first (see there)
_warming = threading.local()


def fx_notes(sh, ppq, keys, get):
    """shape_notes_tracks' work: the notes, then its glue, then its note tool pages one after another (fx.py).
    get(shape) = another shape's notes and tracks (remembered by the caller: the steps before the last one, the
    notes flipped back). A hidden "_m" = the notes made flipped along those axes (the steps before a flip)."""
    sh = made_from(sh)  # (a Hz bass's CC lines make no notes: never from them, whoever asks)
    if "_share_of" in sh and not sh.get("fx"):  # (a piece's own glue / pages run on its share: cut_share.on_share's
        # stand-in, asked for without its pages; its glue before them here, as with_glue below does on a shape's)
        got = cut_share.piece_notes(sh["_share_of"], ppq, keys)
        return got if not sh.get("glue") or sh.get("_noglue0") else with_glue(*got, sh, ppq)
    if sh.get("cut") and cut_share.shares(sh):  # (a line piece only moved since the cut: its share of the whole's)
        if sh.get("fx") or sh.get("glue"):
            return get(cut_share.on_share(sh))
        return cut_share.piece_notes(sh, ppq, keys)
    if isinstance(sh.get("recolour"), dict) and _has_shape_tab(sh["recolour"]):
        got = shape_tabs_done(sh, ppq, keys, get)  # (Stir tabs bending the shape: before every other step)
        return got if isinstance(got, tuple) else get(got)
    run = expanded(sh)  # (an order of its own / steps switched off: every step one entry, in that order: steps.py)
    if run is not None:
        return get(run)
    if "recolour" in sh:  # (colours only, on the notes as they come out at the very end: recolour.py)
        if not is_recoloured(sh):
            return get(without_recolour(sh))
        # (held: overlaps kept, not settled; a Domino paste keeps its own overlaps too, as with Recolour off
        # (Multi channel, user 2026-10-30; Single channel cuts them on its track afterwards anyway)
        held_ = sustain_on(sh) or sh.get("held") is True or keeps_laps(sh) or sh.get("_sus") is True
        gate = is_pasted_flipped(sh) or is_gate_flipped(sh) or sh.get("_gate") is True
        rule = rule_of(sh["recolour"])
        if rule.get("stir"):  # (a stir round as seen counts beats: recolour.area_scales)
            rule["ppq"] = ppq
        split = colour_split(sh)  # (colour steps before a note tool page, PLAN.md stage F; None = all after them)
        # (Stir, and Per chord / run (a run cut in two got a new first note, hunt 11-07): a piece looks its colours up
        # in the whole)
        if ((rule.get("stir") or rule.get("liquify") or rule.get("warp") or rule.get("by") and rule["mode"] != KEEP)
                and (sh.get("cut") or sh.get("colour_cut"))
                and not (rule.get("frame") or (1, 0))[1]):  # (turned: notes made anew)
            base = without_recolour(sh)
            if sh.get("cut") and (sh.get("_order_was") or colours_first(sh)):  # (the whole ran its colour steps
                base["_whole_colours"] = sh["recolour"]  # between its pages: its pages after them see the colours;
                # sliced.source)
            notes, tracks = get(base)
            got = stirred_piece(sh, notes, tracks, held_, get, gate, rule)
            if got is not None:
                return got
        if split is None:
            notes, tracks = get(without_recolour(sh))
        else:  # (each part of the colour steps in front of its page; the rest at the end as always)
            inner, final, keep = split
            notes, tracks = get(pages_coloured(without_recolour(sh), inner, keep))
            if final is None:
                return notes, tracks
            rule = rule_of(final)
            if rule.get("stir"):
                rule["ppq"] = ppq
        return recoloured(notes, tracks, rule, held_, gate, free_box(sh, notes, get, keys))
    if "subtract" in sh:  # (gates made shorter at the very end, after Sustain too: subtract.py)
        notes, tracks = get({k: v for k, v in sh.items() if k != "subtract"})
        if not is_subtracted(sh):
            return notes, tracks
        return stepped_piece(sh, "subtract", notes, tracks, ppq, get) or (
            shown_subtracted(notes, sh["subtract"], sh, ppq), tracks)
    if "extend" in sh:  # (gates made longer after Sustain, before Gate subtract: extend.py)
        notes, tracks = get({k: v for k, v in sh.items() if k != "extend"})
        if not is_extended(sh):
            return notes, tracks
        return stepped_piece(sh, "extend", notes, tracks, ppq, get) or (extended(notes, sh["extend"], ppq), tracks)
    if "sustain" in sh:  # (held on last, after everything else: sustain.py)
        bare = {k: v for k, v in sh.items() if k != "sustain"}
        if not is_sustained(sh):
            return get(bare)
        # (its own overlaps kept under the hold, as heard_way says: "_sus" keeps the notes below from being fixed as
        # heard; sweep 55660070, a sustained paste in Single had them fixed first, and a velocity line missed)
        notes, tracks = get(dict(bare, _sus=True))
        got = held_knife_piece(sh, notes, tracks, ppq, get)  # (a custom piece; a line piece shares: cut_share)
        return got if got is not None else held(notes, tracks, auto_sustain(sh, get), ppq)
    fx = sh.get("fx")
    if "picture" in sh and not (fx and fx[-1]["tool"] in RUNNER):
        return kind_notes_tracks(sh, ppq, keys)  # (no glue / chop / claw / strum on a picture: its notes are its picture, user)
    if fx and (is_pasted_flipped(sh) or is_gate_flipped(sh)):
        # (note tool pages first, then each key row reversed: a Claw's spacing turns round too, user 2026-11-05)
        # (velocity lines drawn after the last page come AFTER the flip: they were drawn on the notes as shown, so
        # they change only the notes under them there; before it, the flip carried them onto other notes, partial
        # sweep 11-05)
        # (glue places after the last page too: a box is drawn on the notes as shown, so it glues them after the flip,
        # like a shape with no page; before it, it glued other notes and moved other rows' runs, hunt 2026-11-07)
        k = len(fx)
        while k and fx[k - 1]["tool"] in ("vel", "glue"):
            k -= 1
        base = {key: v for key, v in sh.items() if key not in ("gate_flip", "fx", "glue")}
        if k:
            base["fx"] = fx[:k]
        first = glue_from(sh.get("glue"), fx, k) if sh.get("glue") else None  # (boxes glued before the held places)
        if first and pages(fx[:k]):
            base["glue"] = first
            first = None
        notes, tracks = get(base)
        notes, tracks = mirrored_runs(notes, tracks, bool(sh.get("own_vel")))
        if first:  # (no page before: glued after the flip, as with no step at all)
            notes, tracks = with_glue(notes, tracks, dict(sh, glue=first), ppq)
        for j in range(k, len(fx)):
            step = fx[j]
            if step["tool"] == "glue":
                g = glue_level(sh, j + 1)
                notes, tracks = with_glue(notes, tracks, dict(g, glue=at_step(g.get("glue"), step)), ppq)
            else:
                notes, tracks = fx_step(notes, tracks, step, sh, ppq, keys)
        return notes, tracks
    if fx:
        if len(fx) > DEEP and not getattr(_warming, "on", False):
            # (a long list: the notes before each step made first, from the first step up, so making them never goes
            # a step deeper than one: hundreds of steps went past Python's limit)
            chain, s = [], sh
            while s.get("fx"):
                s = before_step(s)[0]
                chain.append(s)
            _warming.on = True
            try:
                for s in reversed(chain):
                    get(s)
            finally:
                _warming.on = False
        rest, last = before_step(sh)
        notes, tracks = get(rest)
        if last is None:
            return notes, tracks
        if last["tool"] == "flip":  # (flipped within their own box: they stay where they were)
            return mirrored(notes, [last["axis"]], notes_box(notes)), tracks
        if last["tool"] == "turn":  # (the steps before it: on the drawing turned back; turned within their own box)
            same = groups(np.column_stack([notes[:, 3:], tracks if tracks is not None else np.zeros(len(notes))]))
            notes, idx = turn_notes(notes, last["deg"], last["r"] * ppq, keys, same)
            return notes, None if tracks is None else np.asarray(tracks)[idx]
        if last["tool"] == "glue":
            g = glue_level(sh)
            return with_glue(notes, tracks, dict(g, glue=at_step(g.get("glue"), last)), ppq)
        if last["tool"] == "colours":  # (colour steps in front of a page: pages_coloured; or anywhere: steps.expanded)
            last = dict(last, rc=colours_before_flips(last["rc"], sh.get("_m")))
            if last.get("full"):  # (no page after them: coloured as the Recolour at the end colours)
                rule = rule_of(last["rc"])
                if rule.get("stir"):
                    rule["ppq"] = ppq
                held_ = sh.get("_sus") is True or sh.get("held") is True or keeps_laps(sh)
                # (a sliced piece's Stir / Liquify / Warp / Per chord colours, a velocity line drawn after it: the
                # piece looks its colours up in the whole, as the Recolour at the end does above; sweep 419171596)
                if ((rule.get("stir") or rule.get("liquify") or rule.get("warp") or rule.get("by")
                     and rule["mode"] != KEEP) and (sh.get("cut") or sh.get("colour_cut"))
                        and not (rule.get("frame") or (1, 0))[1]):
                    # (the piece as it was before the step: its Sustain / Gate extend / subtract steps back as keys,
                    # so its whole is made with them too, as it is for the Recolour at the end)
                    piece = dict(rest, recolour=last["rc"])
                    piece.pop("_run", None)
                    piece.pop("_noglue0", None)
                    steps = piece.pop("fx", None) or []
                    if all(st["tool"] in ("sustain", "extend", "subtract") for st in steps):
                        piece.update({st["tool"]: st["cfg"] for st in steps})
                        got = stirred_piece(piece, notes, tracks, held_, get, bool(last.get("gate")), rule)
                        if got is not None:
                            return got
                return recoloured(notes, tracks, rule, held_, bool(last.get("gate")), free_box(rest, notes, get, keys))
            return colour_step(notes, tracks, last["rc"], ppq)
        if last["tool"] in RUNNER:
            return run_step(notes, tracks, last, rest, ppq, get)
        if last["tool"] == "path":  # (copies at another size made again from the drawing: sharp, not stretched)
            return fx_step(notes, tracks, last, sh, ppq, keys, remade_copy(rest, ppq, get, keys))
        return fx_step(notes, tracks, last, sh, ppq, keys)
    if sh.get("_m"):
        if sh.get("cut"):  # (a sliced piece: its notes as it was, before the flips; sliced.steps_kept)
            return get(unflipped(sh))
        notes, tracks = get(bare_of(sh))
        return mirrored(notes, sh["_m"], notes_box(notes)), tracks
    if is_pasted_flipped(sh) or is_gate_flipped(sh):  # (each run on a key mirrored inside itself, gateflip.py)
        notes, tracks = get({k: v for k, v in sh.items() if k not in ("gate_flip", "glue")})
        got = stepped_piece(sh, "gate_flip", notes, tracks, ppq, get) if is_gate_flipped(sh) else None
        if got is None:
            got = mirrored_runs(notes, tracks, bool(sh.get("own_vel")))
            if not sh.get("own_vel"):  # (READ WHERE THE NOTE SHOWS, user 2026-11-12, A: a shape reading its own line
                # reads it at each note's start after the flip; with the partner's velocity (uneven notes don't land
                # where their partner started) a line set notes outside it, sweep 392761239)
                got = (line_at_shown({k: v for k, v in sh.items() if k != "gate_flip"}, got[0], ppq), got[1])
        return with_glue(*got, sh, ppq)
    # (a notes shape's own overlaps fixed as the Channels mode shows them, before glue and every tool: heard_way)
    if sh.get("_noglue0"):  # (its glue before the pages runs later, or is switched off: steps.expanded)
        return heard_kind(sh, ppq, keys)
    return with_glue(*heard_kind(sh, ppq, keys), sh, ppq)


def shown_subtracted(notes, sub, sh, ppq):
    """subtracted(), and a shape whose notes read its own velocity line: a note Gate subtract's start side moved reads
    it where it shows now (user 2026-11-12: a line drawn over a note's shown start sets it; old projects may change a
    few velocities). Pages, glue, own velocities, pieces, Hz bass: as before (velocities made there); Gate aware flip
    reads where shown too (user 2026-11-12, A)."""
    out = subtracted(notes, sub, ppq)
    if not len(out) or not side_used(sub.get("start")) or not reads_line(sh):
        return out
    moved = out[:, 0] != np.asarray(notes)[:, 0]
    if not moved.any():
        return out
    env = velocity_env(sh)
    if len({v for _, v in env}) == 1:
        return out
    path = dedupe(np.concatenate(cached_arrays(sh)))[:, 0] * ppq
    t_lo, t_hi = line_span(sh, ppq, float(path.min()), float(path.max()))
    out = out.copy()
    out[moved, 3] = env_velocities(env, from0_starts(sh, out[moved], out[moved, 0], ppq), t_lo, t_hi)
    return out


def line_span(sh, ppq, t_lo, t_hi):
    """(first, last) tick sh's velocity line runs over, from its drawing's (t_lo, t_hi): Ripples rings growing past
    the drawing (free_span) or a wide pen's band past the line's ends (pen.band_reach) stretch it, the same as
    velocity.time_span shows it. EVERY place reading a shape's line uses this (sweep 2026-11-19: the note page
    "vel" step and the shown-start reads kept the drawing's span, so a line over a thick line's ends missed notes)."""
    if grows_free(sh):
        return free_span(sh, ppq) or (t_lo, t_hi)
    if thick_of(sh):
        return band_reach(sh, ppq) or (t_lo, t_hi)
    return t_lo, t_hi


def reads_line(sh):
    """Do sh's notes take their velocities straight off its velocity line, read at each note's start (shown_subtracted)?"""
    # (glue before Gate subtract too (user 2026-11-13: read where shown, like a shape without glue; a line ending just
    # before a note whose start Subtract moved changed it, case 219230096); glue after it glues the notes as read here)
    if (sh.get("own_vel") or sh.get("merge") or sh.get("cut") or sh.get("hz")
            or "picture" in sh or sh["kind"] in HZ_KINDS and (sh.get("hz") or {}).get("tones")):
        return False
    # (the Gate aware flip as a step of the order (a glue box makes the order explicit): it reads the line where the
    # notes show too, line_at_shown; so it does not stop the reading after it, cases 119199414 ...)
    return all(s.get("tool") in ("gate_flip", "sustain", "extend", "subtract", "colours") for s in sh.get("fx") or ())


def _unglued_view(sh):
    """sh without its glue (for reads_line: glue that runs AFTER a step doesn't change where that step's notes read
    their line; a glue added made them read it the old way again, sweep 106580335)."""
    if not sh.get("glue") and not any(s.get("tool") in ("glue", "glue0") for s in sh.get("fx") or ()):
        return sh
    out = {k: v for k, v in sh.items() if k not in ("glue", "_noglue0")}
    fx = [s for s in sh.get("fx") or () if s.get("tool") not in ("glue", "glue0")]
    out.pop("fx", None)
    if fx:
        out["fx"] = fx
    return out


def line_at_shown(sh, out, ppq):
    """Gate aware flip's mirrored notes out of a shape reading its own velocity line (reads_line; sh without the
    flip): each note's velocity read off the line where it shows now (READ WHERE THE NOTE SHOWS, user 2026-11-12).
    Anything else: out as it is."""
    if not len(out) or not reads_line(_unglued_view(sh)):  # (glue runs after the flip)
        return out
    env = velocity_env(sh)
    if len({v for _, v in env}) == 1:
        return out
    path = dedupe(np.concatenate(cached_arrays(sh)))[:, 0] * ppq
    t_lo, t_hi = line_span(sh, ppq, float(path.min()), float(path.max()))
    out = out.copy()
    out[:, 3] = env_velocities(env, from0_starts(sh, out, out[:, 0], ppq), t_lo, t_hi)
    return out


def run_step(notes, tracks, step, sh, ppq, get):
    """The notes after one of the runner's own steps (steps.RUNNER; sh: the shape as it is before it, its notes
    notes / tracks): glue before the pages, Gate aware flip, Sustain, Gate extend, Gate subtract."""
    tool = step["tool"]
    if tool == "glue0":  # (the boxes glued before the pages, on the drawing as it is here: glue_level's way)
        boxes = glue_from(sh.get("glue"), sh.get("fx"))
        if not boxes:
            return notes, tracks
        g = unflipped(sh) if sh.get("_m") else sh
        return with_glue(notes, tracks, dict(g, glue=boxes), ppq)
    if tool == "gate_flip":
        out, tr_ = mirrored_runs(notes, tracks, bool(sh.get("own_vel")))
        # (READ WHERE THE NOTE SHOWS, user 2026-11-12, A: a shape reading its own line reads it at each note's start
        # after the flip; sweep 492773031: Gate extend first, the partner's velocity set a note outside a line)
        if not sh.get("own_vel"):
            out = line_at_shown(sh, out, ppq)
        return out, tr_
    if tool in ("extend", "subtract"):  # (a sliced piece: on its whole's notes, cut where it was: stepped_piece)
        got = stepped_piece(sh, tool, notes, tracks, ppq, get, step["cfg"]) if sh.get("cut") else None
        if got is not None:
            return got
        if tool == "subtract":
            return shown_subtracted(notes, step["cfg"], sh, ppq), tracks
        return extended(notes, step["cfg"], ppq), tracks
    sus = step["cfg"]  # (Sustain)
    got = held_knife_piece(dict(sh, sustain=sus), notes, tracks, ppq, get)
    if got is not None:
        return got
    if "gap" not in sus and sh.get("glue"):  # (Auto: worked out without glue, as auto_sustain does)
        bare = {k: v for k, v in sh.items() if k not in ("glue", "_noglue0")}
        fx = [st for st in sh.get("fx") or () if st["tool"] not in ("glue", "glue0")]
        bare.pop("fx", None)
        if fx:
            bare["fx"] = fx
        sus = dict(sus, _auto=auto_gap(get(dict(bare, _sus=True))[0]))
    return held(notes, tracks, sus, ppq)




def unglued(sh):
    """sh without its glue and glue places (None: it has no glue)."""
    if not sh.get("glue"):
        return None
    out = {k: v for k, v in sh.items() if k != "glue"}
    fx = [st for st in sh.get("fx") or () if st["tool"] != "glue"]
    if fx:
        out["fx"] = fx
    else:
        out.pop("fx", None)
    return out


def auto_sustain(sh, get):
    """sh's Sustain as held: an Auto hold gap worked out from the notes WITHOUT glue (sus "_auto" ticks; hunt
    2026-11-07: gluing touching notes in a box changed the shape's most common gap, so rows outside the box were held
    differently). Typed gap / no glue: as it is."""
    sus = sh["sustain"]
    bare = unglued({k: v for k, v in sh.items() if k != "sustain"}) if "gap" not in sus else None
    if bare is None:
        return sus
    notes = get(dict(bare, _sus=True))[0]  # (its own overlaps kept, as fx_notes holds them)
    return dict(sus, _auto=auto_gap(notes))


def piece_ticks(src, part, ppq):
    """A line piece's own stretch: (its first tick or None at the line's start, lo, hi), the ticks its cuts sit on
    (no cut at an end = no limit there). src / part: sliced.source's."""
    from notes.sliced import BIG, beat_on, paths_of, wraps
    if wraps(part):  # (across a closed line's start: its stretch of time is no one span, so no limits)
        return None, -1 << 62, 1 << 62
    paths = paths_of(src)

    def tick(c):
        k = int(c // BIG)
        if k >= len(paths) or len(paths[k]) < 1:
            return None
        return int(round(float(beat_on(paths[k], c - k * BIG)) * ppq))
    tl = tick(part[0]) if part[0] else None
    tr = tick(part[1]) if part[1] is not None else None
    return tl, (-1 << 62) if tl is None else tl, (1 << 62) if tr is None else tr


def _clipped(notes, lo, hi):
    out = notes[:, :4].copy()
    out[:, 0] = np.maximum(out[:, 0], lo)
    out[:, 1] = np.minimum(out[:, 1], hi)
    return out


def _without_marks(side):
    return {k: v for k, v in side.items() if k != "cuts"} if isinstance(side, dict) else side


def stepped_piece(sh, step, notes, tracks, ppq, get, cfg=None):
    """A sliced piece of a line (Split here / Slice / Lasso) with Gate aware flip, Gate extend or Gate subtract (step):
    that step done on the WHOLE shape's notes, then cut at the piece's own ends, a knife through the finished notes
    (partial sweep 50337141 / 53101013 / 53101035: done on the piece alone, a note cut in two had its cut end
    shortened / lengthened and its runs mirrored inside the piece moved the cut). notes / tracks: the piece's own
    before the step. A graph across the shape or Gate extend's "Same amount" stay worked out on the piece (its own
    cut graph / average, as it was cut). None: not such a piece, or its notes aren't the whole's cut at its ends
    (made alone, as before). Gate extend / subtract also on a piece cut through its whole's notes (pages / glue, a
    custom shape: partial sweep 68824084 / 69006198): each note found in the whole's (the one it is, or a part of).
    cfg: the step's settings when made by the runner (steps.expanded; sh = the shape before the step there: the
    colour steps before it don't count, the notes' times do)."""
    runner = cfg is not None
    if not sh.get("cut") or not len(notes) or not runner and (sh.get("order") is not None or sh.get("_run")):
        return None
    gate = step == "gate_flip"
    if gate and (runner or sh["kind"] not in LINE_KINDS):
        return None
    if not gate:
        cfg = cfg if runner else sh.get(step)
        if not isinstance(cfg, dict) or cfg.get("vary") or cfg.get("same") or (cfg.get("start") or {}).get("vary"):
            return None
        cfg = dict(_without_marks(cfg), **({"start": _without_marks(cfg["start"])} if cfg.get("start") else {}))
    got = source(sh)
    if got is None:
        return None
    src, part, same_vel = got
    if runner and step in ("extend", "subtract"):
        # (run as steps (the piece has its own glue / pages): the Sustain / Gate extend run before this step are fx
        # entries, not keys of sh, so the whole was made without them: none of its notes matched, the piece's notes
        # were made alone and Gate subtract shortened the cut end again; a glue box elsewhere changed notes outside
        # it, case 611188159. The whole is held / extended first, as for a piece without steps)
        fx = list(sh.get("fx") or ())
        at = next((n for n, st in enumerate(fx) if st.get("tool") == step), len(fx))
        earlier = {st["tool"]: st["cfg"] for st in fx[:at] if st.get("tool") in ("sustain", "extend")
                   and isinstance(st.get("cfg"), dict) and st["tool"] not in src}
        if earlier:
            src = dict(src, **earlier)
    timed = (sh["kind"] in LINE_KINDS and isinstance(part[0], (int, float)) and not src.get("glue")
             and not src.get("fx"))  # (cut where the line's time reaches the cut: the piece = a stretch of time)
    if gate and not timed:
        return None
    from notes.steps import before_view, order_of
    if runner and (step, 0) in order_of(src):  # (its own order: the whole up to just before this step, not with
        w0, wt0 = get(before_view(src, (step, 0)))  # the steps after it too; sweep 277542201: Sustain after a
    else:                                          # first Gate subtract was held before being shortened)
        w0, wt0 = get({k: v for k, v in src.items() if k != step})
    if not len(w0):
        return None
    if not runner and (tracks is None) != (wt0 is None):
        return None
    made = w0  # (the whole's notes as remembered: the same array for every piece)
    w0 = np.asarray(w0, np.int64)[:, :4]
    mine = np.asarray(notes, np.int64)[:, :4]
    pt = np.zeros(len(mine), np.int64) if tracks is None else np.asarray(tracks, np.int64)
    if runner:  # (matched by the notes alone, each keeps its own colour)
        wt, pick = np.zeros(len(w0), np.int64), np.zeros(len(mine), np.int64)
    else:
        wt, pick = (np.zeros(len(w0), np.int64) if wt0 is None else np.asarray(wt0, np.int64)), pt
    # (where to look: the piece's stretch of time, or its notes' own)
    lo, hi = piece_ticks(src, part, ppq)[1:] if timed else (int(mine[:, 0].min()), int(mine[:, 1].max()))
    # (a note not found in the whole (glued on the piece since, say): that note alone made as on the piece by itself,
    # every other one as the whole's; all of them fell back to the piece alone and a note cut at the piece's end
    # grew past it, sweep 392782245)
    # (a line turning back in time, or a note before beat 0 the piece keeps, shown at beat 0: notes of the piece
    # outside its stretch of time are still the whole's notes there: looked for too, else they weren't found, were
    # made alone and lost the step's stops (an extended note ran on); sweep 2026-11-19 cut families)
    rows = _owned_rows(w0, wt, mine, pick, min(lo, int(mine[:, 0].min())), max(hi, int(mine[:, 1].max())),
                       partial=not gate)
    if rows is None or (rows < 0).all():
        return None
    lost = rows < 0
    # (Gate subtract on a whole reading its own line: notes whose start moved read it where they show now, as the
    # uncut shape does (shown_subtracted); a piece with the whole's velocities does the same; sweep 388596266)
    shown = src if step == "subtract" and same_vel else None
    w1 = _stepped_whole(made, w0, step, cfg, ppq, bool(sh.get("own_vel")), shown)
    if step == "gate_flip":  # (runs mirrored across the cut: the knife cuts the notes where they are now)
        keep = (w1[:, 0] < hi) & (w1[:, 1] > lo)
        return _clipped(w1[keep], lo, hi), None if tracks is None else wt[keep]
    # (a held tail starting at the cut: stacked tails are ONE note on the piece. If the step moves the start of the
    # whole note it stands for past the cut, it is that note's now, and the other stacked notes still holding over
    # the cut keep ONE tail of their own there: added, sweep 219207416)
    extra = []
    for j in np.flatnonzero((rows >= 0) & (mine[:, 0] > w0[np.maximum(rows, 0), 0])).tolist():
        s, e, k = mine[j, :3].tolist()
        if w1[rows[j], 0] <= s:
            continue
        taken = set(rows.tolist())
        alt = np.flatnonzero((w0[:, 2] == k) & (w0[:, 0] < s) & (w0[:, 1] >= e) & (w1[:, 0] <= s) & (w1[:, 1] > s)
                             & (wt == pt[j]))
        alt = [i for i in alt.tolist() if i not in taken]
        if alt and not any(r[:3] == [s, int(w1[alt[0], 1]), k] for r in extra):
            extra.append([s, int(w1[alt[0], 1]), k, int(w1[alt[0], 3]), j])
    w1 = w1[np.maximum(rows, 0)]
    w = w0[np.maximum(rows, 0)]
    out = w1.copy()  # (each of its notes as the whole's finished note, still cut where it was cut)
    out[:, 0] = np.where(mine[:, 0] > w[:, 0], np.maximum(w1[:, 0], mine[:, 0]), w1[:, 0])
    out[:, 1] = np.where(mine[:, 1] < w[:, 1], np.minimum(w1[:, 1], mine[:, 1]), w1[:, 1])
    # (its own velocity: a velocity line on the piece keeps it; one the whole's step read again where the note shows
    # now: that one; a cut half too, it keeps the velocity the whole note ends with (not a changed line's)
    out[:, 3] = mine[:, 3] if shown is None else np.where(
        (w1[:, 3] != w[:, 3]) & (mine[:, 3] == w[:, 3]), w1[:, 3], mine[:, 3])
    if (shown is None and step == "subtract" and not runner and not same_vel and side_used(cfg.get("start"))
            and not (sh.get("own_vel") or sh.get("fx") or sh.get("glue") or sh.get("hz") or sh.get("merge")
                     or "picture" in sh)):
        # (a piece with a velocity line of its own, drawn since the cut: a note Gate subtract's start side moved reads
        # that line where it shows now, as before the line was drawn (the whole's velocities did, above) and as the
        # uncut shape does (shown_subtracted); else drawing a line moved velocities far from it, sweep 119138096)
        env = velocity_env(sh)
        path = dedupe(np.concatenate(cached_arrays(sh)))[:, 0] * ppq
        t_lo, t_hi = float(path.min()), float(path.max())
        if len({v for _, v in env}) > 1 and t_hi > t_lo:
            moved = (w1[:, 0] != w[:, 0]) & (mine[:, 0] == w[:, 0])
            if moved.any():
                out[moved, 3] = env_velocities(env, from0_starts(sh, out[moved], out[moved, 0], ppq), t_lo, t_hi)
    if lost.any():  # (as the piece alone would make them: extended / subtracted keep the rows in order)
        alone = extended(mine, cfg, ppq) if step == "extend" else subtracted(mine, cfg, ppq)
        out[lost] = np.asarray(alone, np.int64)[lost]
    keep = out[:, 1] > out[:, 0]
    if extra:
        add = np.asarray(extra, np.int64)
        return (np.concatenate([out[keep], add[:, :4]]),
                None if tracks is None else np.concatenate([pt[keep], pt[add[:, 4]]]))
    return out[keep], None if tracks is None else pt[keep]


_stepped_wholes = {}  # (id(whole's notes), step, settings, ppq, own_vel) -> (them, the step done): stepped_piece's


def _stepped_whole(made, w0, step, cfg, ppq, own_vel, shown=None):
    """The whole's notes w0 (made: the array they came from, remembered by the caller) after step, worked out once
    for all its pieces (a line cut into 180 pieces did it 180 times). shown: the whole shape, Gate subtract's moved
    starts reading its line where they show (shown_subtracted)."""
    key = (id(made), step, json.dumps(cfg, sort_keys=True), ppq, own_vel, shown is not None)
    was = _stepped_wholes.get(key)
    if was is not None and was[0] is made:
        return was[1]
    if len(_stepped_wholes) > 16:
        _stepped_wholes.clear()
    if step == "gate_flip":
        w1 = mirrored_runs(w0, None, own_vel)[0]
    elif step == "extend":
        w1 = extended(w0, cfg, ppq)
    else:
        w1 = subtracted(w0, cfg, ppq) if shown is None else shown_subtracted(w0, cfg, shown, ppq)
    w1 = np.asarray(w1, np.int64)
    _stepped_wholes[key] = (made, w1)
    return w1


def _owned_rows(w0, wt, mine, pt, lo, hi, partial=False):
    """Which of the whole's notes w0 (colours wt) each of a piece's notes mine (colours pt) is, or a part of (same
    key, velocity and colour, inside it), each whole note taken once; None: one of them isn't any (not simply cut
    out of the whole: stepped_piece makes it alone). partial: those get -1 instead."""
    near = np.flatnonzero((w0[:, 0] <= hi) & (w0[:, 1] >= lo))
    exact = {}
    for i, row, t in zip(near.tolist(), w0[near].tolist(), wt[near].tolist()):
        exact.setdefault((*row, t), []).append(i)
    rows = np.full(len(mine), -1, np.int64)
    left = []
    for j, (row, t) in enumerate(zip(mine.tolist(), pt.tolist())):
        got = exact.get((*row, t))
        if got:
            rows[j] = got.pop()
        else:
            left.append(j)
    if left:
        used = set(rows[rows >= 0].tolist())
        wn = w0[near]
        for j in left:
            s, e, k, v = mine[j].tolist()
            hit = near[(wn[:, 2] == k) & (wn[:, 0] <= s) & (wn[:, 1] >= e) & (wt[near] == pt[j])]
            # (its own velocity first; a velocity line on the piece since: by place alone, sweep 73407007, the piece
            # was made alone and Gate subtract shortened its cut end again)
            free = sorted((i for i in hit.tolist() if i not in used), key=lambda i: int(w0[i, 3]) != v)
            if not free:
                if partial:
                    continue
                return None
            rows[j] = free[0]
            used.add(free[0])
    return rows


def held_knife_piece(sh, notes, tracks, ppq, get):
    """A piece cut through its notes (a custom piece, or a line piece with glue / pages: its knife cuts) of a sustained
    shape (notes, tracks: its own, before Sustain): held as the WHOLE shape holds them, then cut by the piece's knives,
    so a note held across the cut ends there in the piece before and goes on in the piece after (the pieces keep the
    notes the whole sounds; held on the piece alone its last notes ended early and the tails vanished: sweep family
    cut lost a note, 219229782). The piece's own notes keep their velocity and colour; only their ends change, and
    tails / stop notes the piece lacks are added. None: not such a piece."""
    got = source(sh) if sh.get("cut") and (sh["kind"] == "custom" or sh["kind"] in LINE_KINDS) else None
    if got is None or not len(notes):
        return None
    src, part, same_vel = got
    halves = part if sh["kind"] == "custom" else sh["cut"].get("knife")
    runner = bool(sh.get("_run"))  # (run_step's Sustain step: only on a drawn (custom) piece)
    if runner and not (sh["kind"] == "custom" and all(st.get("tool") in RUNNER for st in sh.get("fx") or ())):
        return None
    if not halves or sh["cut"].get("mould") or sh.get("_whole"):
        return None
    if sh["kind"] != "custom" and not (src.get("fx") or src.get("glue")):
        return None  # (a plain line piece: it shares its whole's, cut_share)
    whole = {k: v for k, v in src.items() if k != "sustain"}
    if runner and sh.get("fx"):
        # (made by the runner: the whole gets the steps that ran before this Sustain too, as held_piece does)
        whole["fx"], whole["_run"] = json.loads(json.dumps(list(src.get("fx") or []) + list(sh["fx"]))), True
    w0, wt0 = get(whole)
    if not len(w0):
        return None
    w1, wt1 = held(w0, wt0, sh["sustain"], ppq)
    w1 = np.asarray(w1, np.int64)
    cn, ct = knife_cut(w1[:, :4], None if wt1 is None else np.asarray(wt1, np.int64), halves, moved_by(sh), ppq)
    ends = {}
    for s, e, k in cn[:, :3].tolist():
        ends[s, k] = max(e, ends.get((s, k), e))
    notes = np.asarray(notes, np.int64).copy()
    have = set()
    for i, (s, e, k) in enumerate(notes[:, :3].tolist()):
        have.add((s, k))
        if (s, k) in ends and ends[s, k] > s:
            notes[i, 1] = ends[s, k]
    miss = np.array([(s, k) not in have for s, k in cn[:, [0, 2]].tolist()], bool)
    if miss.any():  # (held tails starting at the cut, notes on a Sustain stop)
        add = cn[miss]
        tracks = np.concatenate([np.zeros(len(notes), np.int64) if tracks is None else np.asarray(tracks, np.int64),
                                 np.zeros(len(add), np.int64) if ct is None else np.asarray(ct, np.int64)[miss]])
        notes = np.concatenate([notes[:, :4], add[:, :4]])
        got = unique_rows(np.column_stack([notes, tracks]))
        return got[:, :4], got[:, 4]
    return notes, tracks


def stirred_piece(sh, notes, tracks, held_, get, gate, rule):
    """A sliced piece of a stirred shape (recolour.py Stir): its notes take the colours the WHOLE shape shows (its
    stir looks across the cut, into the other pieces' notes), each from the whole's note at its spot (from_whole;
    a gate flipped / flipped piece: the spot its note had before, recolour.places_of, so the colours flip with it).
    None: not a piece any more (made as a shape of its own)."""
    from notes.recolour import from_whole, places_of
    from notes.sliced import flipped_back, source
    own = sh["recolour"]
    then = own.get("cut_frame")
    piece = sh
    if not sh.get("cut"):  # (flipped since the cut, a shape of its own: looked up as the piece unflipped, hunt 11-07)
        now = own.get("frame") or (1, 0, 0, 1)
        was = then or (1, 0, 0, 1)
        if now[1] or was[1]:
            return None
        piece = flipped_back(sh, now[0] * was[0] < 0, now[3] * was[3] < 0)
        if piece is None:
            return None
        then = was
    got = source(without_recolour(piece))
    if got is None:
        return None
    if tracks is None:  # (one colour before it, a line: the whole's colours all the same; partial sweep 56456115, a
        # Scattered line's pieces were coloured anew, the note cut in two changed colour)
        tracks = np.zeros(len(notes), np.int64)
        # (a mode that doesn't split one colour leaves a shape without colours as it is (recolour._recoloured: its
        # overlaps aren't cut): the piece's notes too, or a note the whole keeps whole was cut where another one
        # starts and its tail took that one's velocity; partial sweep 170420406)
        if rule.get("mode") not in SPLIT:
            held_ = True
    # (the whole as it was cut: its own box, flipped as it was then (rc "cut_frame", recolour.carried; old pieces
    # without it: never flipped); the piece's notes mirrored back only by the flips made since)
    rc = {k: v for k, v in own.items() if k not in ("whole", "frame", "cut_frame")}
    if then and tuple(then) != (1, 0, 0, 1):
        rc["frame"] = then
    if then and not then[1]:
        now = own.get("frame") or (1, 0, 0, 1)
        if not now[1]:
            rule = dict(rule, frame=[now[0] * then[0], 0, 0, now[3] * then[3]])
    whole = {k: v for k, v in without_recolour(got[0]).items() if k != "gate_flip"}
    rounds = bool(sh.get("_rounds"))  # (the whole's rounds too: a piece's notes take the round with the colour)
    if rounds:
        whole["_rounds"] = True
    was = sh.get("_order_was")  # (the order the whole ran its steps in: steps.expanded; case 277319369)
    if was:
        whole["order"] = was[0]
        if was[1] is not None:
            rc["order"] = was[1]
    wn, wt = get(dict(whole, recolour=rc))
    if sh.get("cut") and sh.get("gate_flip") is True and not gate and len(wn) > 1 and sh.get("_run"):
        # (the step runner: its Gate aware flip ran BEFORE this colour step, so the notes here are already flipped;
        # a plain piece is flipped after its colours and keeps the old lookup, test recolour_stir_hunt)
        # (a gate flipped piece (gate is False for pieces: is_flipped leaves them out): its notes are the WHOLE's
        # flipped notes, cut. They were looked up in the unflipped whole by where they show now, so each took the
        # colour of another note and with keep colours two channels swapped. The whole is flipped here too (every
        # note keeps its colour: same row in wn / wt) and each piece note looks up its colour in that, as shown;
        # slice-1.md GATE AWARE FLIP + a cut: the flip is done on the whole; partial sweep 219206175)
        wn = mirrored_runs(places_of(wn, rule, False, box_of(wn)), None, True)[0]
        return from_whole(notes, tracks, wn, wt, held_, None, rounds)
    return from_whole(notes, tracks, wn, wt, held_, lambda n: places_of(n, rule, gate, box_of(n)), rounds)


def free_box(sh, notes, get, keys):
    """The box (recolour.box_of) of sh's notes (without Recolour: notes) as they'd be without the piano roll's
    edges cutting them, so a shape pushed partly past the song's start / the keys keeps its colours (Recolour counts
    from it); None when they reach no edge (the notes' own box)."""
    if not len(notes):
        return None
    b = box_of(notes)  # (remembered for big notes: asked at every mouse move with the Stir window open)
    if b[0] > 0 and b[2] > 0 and b[3] < keys - 1:
        return None
    if (not sh.get("fx") and sh.get("kind") != "gliss" and not grows_free(sh)
            and past_edges(sh, keys, 960, True) is None):
        # (its drawing stays inside the edges: made again it gives these very notes, the same box. Not with note
        # tool pages / Ripples rings, which reach past the drawing, nor a Glissando's picked keys)
        return None
    plain = dict(without_recolour(sh), _free=True)
    up = 0
    if notes[:, 2].min() == 0 and "pts" in sh:  # (rows below the lowest key aren't made at all: lifted, counted back)
        up = max(0, math.ceil(-min(p for _, p in cached_path(sh)) + 1))
    free, _ = get(moved(plain, (0, up)) if up else plain)
    if not len(free):
        return None
    b = box_of(free)
    return b[0], b[1], b[2] - up, b[3] - up


def tagged_notes(sh, k, ppq, keys):
    """sh's notes and tracks as shown, with one more last column of the notes: which copy of its path page k each
    note is (0 = the shape itself; copypath.apply_path's tag), carried through every step after the page (flips,
    turns, Claw, Strum, Chop, Sustain...). Not remembered (made once, for Turn into plain shapes)."""
    fx = list(sh["fx"])
    fx[k] = dict(fx[k], tag=True)

    def get(s):
        return fx_notes(s, ppq, keys, get)
    return get(dict(sh, fx=fx))


def unflipped(sh):
    """sh (without its pages) with its drawing flipped back along its hidden "_m" axes, each within its own box."""
    out = json.loads(json.dumps(bare_of(sh)))
    for axis in sh["_m"]:
        k = 0 if axis == "time" else 1
        vals = [pt[k] for pt in cached_path(out)]
        flip_shape(out, axis == "time", min(vals) + max(vals))
    return out


def before_step(sh):
    """(sh without its last step, as the notes that step works on are made: flipped / turned back before a flip /
    turn step; that step, or None when it does nothing: a flip / turn with no page switched on before it leaves the
    drawing's own notes, user 2026-10-07, they came out jagged. Not on a piece whose notes come from its whole's
    pages: sliced.steps_kept)."""
    fx, last = sh["fx"], sh["fx"][-1]
    rest = dict(sh, fx=fx[:-1]) if len(fx) > 1 else {k: v for k, v in sh.items() if k != "fx"}
    if last["tool"] in ("flip", "turn") and idle(fx[:-1]) and not steps_kept(sh):
        return rest, None
    if last["tool"] == "glue":  # (this place's boxes are glued here, not before: glue_level / fx.at_step)
        k = last.get("from", 0)
        if k and isinstance(rest.get("glue"), list):
            rest["glue"] = rest["glue"][:k]
        else:
            rest.pop("glue", None)
    elif last["tool"] == "flip":
        rest["_m"] = toggled(sh.get("_m"), last["axis"])
        if not rest["_m"]:
            del rest["_m"]
    elif last["tool"] == "turn":
        rest = turned_back(rest, last)
    return rest, last


def as_made(sh):
    """sh's drawing as its notes are made from it: before its flip / turn steps (a sliced piece flipped or turned
    as a shape with pages is still that piece: sliced.moved_by(as_made(sh)))."""
    while sh.get("fx"):
        sh = before_step(sh)[0]
    return unflipped(sh) if sh.get("_m") else bare_of(sh)


def turned_back(sh, step):
    """sh's drawing turned back from a turn step (around its own middle: a custom shape's box's, as its corner turns
    it), its flips seen the other way round."""
    back = json.loads(json.dumps(sh))
    if sh["kind"] == "custom":
        (b1, p1), (b2, p2) = sh["pts"][1:]
        cb, cp = (b1 + b2) / 2, (p1 + p2) / 2
    else:
        a = np.concatenate(cached_arrays(sh))
        cb, cp = (a[:, 0].min() + a[:, 0].max()) / 2, (a[:, 1].min() + a[:, 1].max()) / 2
    deg, r = step["deg"], step["r"]
    q = round(deg / 90)
    if abs(deg - q * 90) < 1e-9:  # (quarter turns: everything turns back, as Turn 90 turned it)
        for _ in range(abs(q)):
            turn_shape(back, q < 0, r, cb, cp)
        if back.get("_m") and q % 2:
            if len(back["_m"]) == 1:  # (a sideways flip now undone as an upside-down one: its velocity put back)
                reverse_velocity(back)
            back["_m"] = swapped(back["_m"])
        return back
    if back.get("_m"):  # (flipped after a slanted turn: the drawing flipped back first, velocity / glue / Range too)
        for axis in back.pop("_m"):
            flip_shape(back, axis == "time", 2 * (cb if axis == "time" else cp))
    back["pts"] = turn_pts(back["pts"], -deg, r, cb, cp)
    return back


def bare_of(sh):
    """sh without its note tool pages (its notes and glue only)."""
    return {k: v for k, v in sh.items() if k not in ("fx", "_m")}


def remade_copy(rest, ppq, get, keys=128):
    """For a Copy along a path page on top of rest (the shape as the page's notes are made): fn(s, at, key, dt, dk)
    -> (notes, tracks) of rest's drawing made s times as big round (tick at, key) and moved dt ticks, dk keys, with
    every step before the page run on it again (user 2026-11-24: copies stay sharp, the earlier tools work on each
    at its own size); None when the drawing can't be made again so (pasted notes, text, merged...: stretched).
    turn (copypath.apply_path): {"deg" (plus = clockwise on screen), "k" (beats per key on screen), "middle" (the
    group's box's middle, beats / keys), "box" (its ticks / rows), "ppq", "flip" (a way, or None)}: the drawing
    flipped within the group's box first, then grown, then turned round the grown box's middle."""
    def fn(s, at, key, dt, dk, fk=0.5, rows=None, turn=None):
        # (rest's strokes keyed once for every copy: remade_shape's reach look-up keyed rest by its whole drawing as
        # text each copy too. Only shapes holding those very strokes find it)
        strokes = rest.get("strokes")
        was = getattr(_shared_strokes, "map", None)
        if isinstance(strokes, list):
            if not shared:
                shared.append((strokes, strokes_text(strokes)))
            _shared_strokes.map = {id(strokes): shared[0]}
        try:
            q = remade_shape(rest, ppq, s, at, key, dt, dk, fk, rows, turn)
            # (made straight away, not through get: each copy is a shape of its own, so keying it (its whole
            # drawing as text) only cost time; the steps inside still go through get)
            return None if q is None else fx_notes(q, ppq, keys, get)
        finally:
            _shared_strokes.map = was
    shared = []  # (rest's strokes and their JSON, once)
    return fn


def remade_shape(rest, ppq, s, at, key, dt, dk, fk=0.5, rows=None, turn=None):
    """remade_copy's drawing: rest grown / turned / moved as that copy (the same arguments), or None when it can't
    be made again so. Also Turn into plain shapes' first copy (path_window: the shape itself, turned / sized)."""
    from notes.merge import mapped_part
    b0 = at / ppq
    flip = turn and turn.get("flip")
    r = cached_reach(rest) if rows else None
    if r is not None and abs(r[1] - rows[0]) <= 0.5 + 1e-6 and abs(r[2] - rows[1]) <= 0.5 + 1e-6:
        # (round the drawing's own bottom / top at that corner, not its row's middle: the top copy's top row stays
        # on B's key; user 2026-11-24, "one or two key rows too high". Notes made by earlier pages reaching other
        # rows: the row's middle)
        lo, hi = float(r[1]) - rows[0], float(r[2]) - rows[1]
        if flip in ("keys", "both"):  # (upside down: its top is the bottom now)
            lo, hi = -hi, -lo
        key += (1 - fk) * lo + fk * hi
        edge = math.floor(key) + 0.5
        if abs(key - edge) < 1e-3:  # (a drawing ON a row edge reads a hair inside it (the reach): round the
            key = edge  # edge itself, so the grown copy's edge lands on it again, not a hair past it)
    F = np.eye(2)
    if turn:
        box = turn["box"]
        span_t, span_k = (box[0] + box[1]) / ppq, box[2] + box[3]  # (mirrored within the group's box)
        if flip in ("time", "both"):
            F[0, 0] = -1.0
        if flip in ("keys", "both"):
            F[1, 1] = -1.0
        th = math.radians(turn["deg"])
        c, si, rk = math.cos(-th), math.sin(-th), turn["k"]  # (as fx.turn_pts: on screen, rk beats a key)
        R = np.array([[c, -si * rk], [si / rk, c]])
        mb, mk = turn["middle"]
        mb, mk = b0 + (mb - b0) * s, key + (mk - key) * s  # (the grown box's middle)

        def f(b, k):
            if F[0, 0] < 0:
                b = span_t - b
            if F[1, 1] < 0:
                k = span_k - k
            b, k = b0 + (b - b0) * s - mb, key + (k - key) * s - mk
            return [mb + R[0, 0] * b + R[0, 1] * k + dt / ppq, mk + R[1, 0] * b + R[1, 1] * k + dk]
        # (the settings a turn changes (gate Range, Recolour's frame...) follow only whole quarter / half turns,
        # like Turn by and the corner drag: a slanted copy keeps them as they are (hunt 2026-11-24: any turn
        # past ~14° counted as a quarter turn, the Range jumped round); flips always)
        quarter = round(turn["deg"] / 90)
        if abs(turn["deg"] - quarter * 90) < 1e-9:
            cq, sq = round(math.cos(-quarter * math.pi / 2)), round(math.sin(-quarter * math.pi / 2))
            L = np.array([[cq, -sq * rk], [sq / rk, cq]]) @ F * s
        else:
            L = F * s
    else:
        def f(b, k):
            return [b0 + (b - b0) * s + dt / ppq, key + (k - key) * s + dk]
        L = np.eye(2) * s
    try:
        kind = rest.get("kind")
        q = mapped_funnel(rest, f, L) if kind == "funnel" else mapped_custom(rest, f, L) if kind == "custom" \
            else mapped_part(rest, f, L)
    except (KeyError, TypeError, ValueError):
        return None
    if q is not None and flip in ("keys", "both") and (q.get("cycle") or {}).get("shift"):  # (Colours' Diagonal
        # slants the other way upside down, as fx.flip_shape does; hunt 2026-11-24: a turned Flip each copy kept it)
        q["cycle"] = dict(q["cycle"], shift=[-q["cycle"]["shift"][0], q["cycle"]["shift"][1]])
    if q is not None and abs(s - 1) > 1e-9:  # (a wide pen's width grows / shrinks with the copy, as a stretched copy's
        # band did: hunt 2026-11-24, user picked it; a 25 % copy of a thick line was a blob)
        if q.get("thick"):
            q["thick"] = q["thick"] * s
        if any(isinstance(st, dict) and st.get("thick") for st in q.get("strokes") or ()):
            q["strokes"] = [dict(st, thick=st["thick"] * s) if isinstance(st, dict) and st.get("thick") else st
                            for st in q["strokes"]]
    return q


def mapped_custom(sh, f, L):
    """merge.mapped_part for a custom shape, quicker: only its 3 frame points change, so its strokes (thousands of
    points on a big drawing; copying them was most of a remade copy's time) are shared, not copied. None as
    mapped_part (pasted notes, text, Hz bass, merged, a sliced piece, glue boxes fixed in the song)."""
    from notes.merge import flipped_settings
    if sh.get("cut") or isinstance(sh.get("glue"), list) or "notes" in sh or sh.get("text") or sh.get("hz") \
            or sh.get("merge"):
        return None
    q = {k: v if k == "strokes" else copy.deepcopy(v) for k, v in sh.items()}
    q["pts"] = [f(b, k) for b, k in sh["pts"]]
    return flipped_settings(q, L)


def mapped_funnel(sh, f, L):
    """A funnel with its four points (line ends, walls) through f (merge.mapped_part's way for line kinds), or None
    (notes from a whole it was cut from, glue boxes fixed in the song)."""
    from notes.merge import flipped_settings
    if sh.get("cut") or isinstance(sh.get("glue"), list) or "notes" in sh:
        return None
    q = json.loads(json.dumps(sh))
    q["pts"] = [f(b, k) for b, k in sh["pts"]]
    q = flipped_settings(q, L)
    for k in ("range", "range_kept"):  # (a funnel's Range always runs line start -> wall: flips / turns leave it,
        if k in sh:  # as fx.flip_shape / turn_shape do; hunt 2026-11-24: turned copies' Range ran backwards)
            q[k] = copy.deepcopy(sh[k])
    return q


def fx_step(notes, tracks, step, sh, ppq, keys=256, remake=None):
    """The notes after one step of sh["fx"] (fx.py). remake: remade_copy's fn for a Copy along a path page."""
    if step.get("off"):
        return notes, tracks
    tool = step["tool"]
    if tool == "path":  # (copies past the highest key are cut off: copypath.py)
        if tracks is None and step["cfg"] and step["cfg"]["colours"] != "keep":  # (one colour: group 0, so it turns)
            tracks = np.zeros(len(notes), np.int64)
        if sh.get("_rounds") and step["cfg"]:  # ("New channels each Colours round": copies' rounds too)
            step = dict(step, cfg=dict(step["cfg"], rounds=True))
        whole = step.get("tag") or tracks is not None  # (a column of tracks rides along: zeros when made without)

        def again(*args):  # (a remade copy with the same columns as the notes given to apply_path)
            got = remake(*args)
            if got is None:
                return None
            n, t = got
            n = np.asarray(n, np.int64)
            if not whole:
                return n
            if t is None:  # (one colour: group 0, as above for the shape's own notes; Colours other than Keep added
                # that column, and a remade copy without it went back to stretched, unturned: user 2026-11-24)
                t = np.zeros(len(n), np.int64)
            return np.column_stack([n, t]).astype(np.int64)
        rm = again if remake is not None else None
        if step.get("tag") and step["cfg"]:  # (Turn into plain shapes: each note's copy rides along as one more
            # column of the notes, through the steps after it: tagged_notes)
            who = tracks if tracks is not None else np.zeros(len(notes), np.int64)
            got = apply_path(np.column_stack([notes, who]).astype(np.int64), step["cfg"], ppq, keys, tag=True,
                             remake=rm)
            return np.column_stack([got[:, :-2], got[:, -1]]), None if tracks is None else got[:, -2]
        return _after(lambda a, cfg, q: apply_path(a, cfg, q, keys, remake=rm), notes, tracks, step["cfg"], ppq)
    if tool == "chop":
        return with_chop(notes, tracks, dict(sh, chop=step["cfg"]), ppq)
    if tool == "claw":
        return with_claw(notes, tracks, step["cfg"], ppq)
    if tool == "strum":
        cfg = step["cfg"]
        if cfg and sh.get("_rounds") and tracks is not None and cfg.get("edges") == "wrap":  # ("Repeated colours
            cfg = dict(cfg, rounds=True)  # get new channels": each trip round the block = later rounds, strum.wrapped)
        return with_strum(notes, tracks, cfg, ppq)
    if tool == "trim":
        if step["cfg"] and step["cfg"].get("mode") == "wrap":  # (Wrapped slices colour: one colour = group 0)
            if tracks is None:
                tracks = np.zeros(len(notes), np.int64)
            if sh.get("_rounds"):  # ("Repeated colours get new channels": each round of the slices its own)
                step = dict(step, cfg=dict(step["cfg"], rounds=True))
            loops = wrap_outline(sh, step, ppq)
            if step.get("tag"):  # ("Each slice becomes its own shape": each note's slice rides along as one more
                # column of the notes, through the steps after it: tagged_notes)
                got = apply_wrap(np.column_stack([notes, tracks]).astype(np.int64), step["cfg"], ppq, tag=True,
                                 outline=loops)
                return np.column_stack([got[:, :-2], got[:, -1]]), got[:, -2]
            return _after(lambda a, cfg, q: apply_wrap(a, cfg, q, outline=loops), notes, tracks, step["cfg"], ppq)
        return _after(apply_trim, notes, tracks, step["cfg"], ppq)
    if tool == "vel":  # (over the shape's time, like its velocity line)
        t = np.concatenate(cached_arrays(sh))[:, 0] * ppq
        return velocities(notes, step["pts"], *line_span(sh, ppq, float(t.min()), float(t.max())),
                          from0_starts(sh, notes, notes[:, 0], ppq)), tracks
    return notes, tracks


def wrap_outline(sh, step, ppq):
    """The drawn outline for a Wrapped slices page (wrap.py), as loops of (tick, key) points, or None (then the slices
    follow the notes' own outline). Only for a drawn custom shape whose notes are still where the drawing puts them:
    no step before it that moves or cuts notes (another Wrapped slices page only cuts and colours; flips / turns
    AFTER it are already undone here, a flip as sh["_m"]: the drawing is flipped back the same way, hunt 2026-11-23),
    not pasted / merged / a sliced piece / text (user 2026-11-23: a circle's borders must be truly straight and truly
    mirrored; the notes' stepped outline bent them). "Each piece" on a shape with no fill: the drawing doesn't show
    the gaps between its outline's notes, so the notes' outline (hunt)."""
    if sh.get("kind") != "custom" or "notes" in sh or sh.get("cut") or sh.get("cut_of") or sh.get("merge") \
            or sh.get("text"):
        return None
    if (step.get("cfg") or {}).get("gaps") == "each" and sh.get("fill") not in ("fill", "spam"):
        return None
    fx = sh.get("fx") or []
    same = lambda st: st.get("tool") == "trim" and not st.get("off") and \
        {k: v for k, v in (st.get("cfg") or {}).items() if k != "rounds"} == \
        {k: v for k, v in (step.get("cfg") or {}).items() if k != "rounds"}
    at = max((j for j, st in enumerate(fx) if same(st)), default=len(fx))  # (this page: the last like it, so every
    for st in fx[:at]:  # step before it is looked at, not only those before the first page like it: hunt)
        if st["tool"] in ("glue", "vel", "colours") or st.get("off") or (
                st["tool"] == "trim" and (st.get("cfg") or {}).get("mode") == "wrap"):
            continue
        return None
    drawn = unflipped(sh) if sh.get("_m") else sh  # (the notes are made from the drawing flipped back)
    loops = [np.column_stack([arr[:, 0] * ppq, arr[:, 1]]) for arr in cached_arrays(drawn) if len(arr) >= 3]
    return loops or None


def glue_level(sh, n=None):
    """sh as its (last, or n steps long: the one at n - 1) glue step sees it (fx.GLUE): its drawing and glue boxes as
    they were before the flips / turns after that step (its boxes are shares of the drawing's box, flipped / turned
    with it), the later glue places' boxes gone."""
    while sh.get("fx") and (len(sh["fx"]) > n if n is not None else sh["fx"][-1]["tool"] != "glue"):
        sh = before_step(sh)[0]
    return unflipped(sh) if sh.get("_m") else sh


def with_glue(notes, tracks, sh, ppq):
    """shape_notes_tracks' notes and tracks after the shape's glue (glue.py; before any page, unless it has a place
    among them: glue_level)."""
    glue = sh.get("glue")
    if not glue or not len(notes):
        return notes, tracks
    box = glue_box(np.concatenate(cached_arrays(sh)))
    if tracks is None:
        return apply_glue(notes, glue, box, ppq, False), None
    got = apply_glue(np.column_stack([notes, tracks]), glue, box, ppq, True)
    return got[:, :-1], got[:, -1]


def with_chop(notes, tracks, sh, ppq):
    """The same after a Chop page (chop.py; sh["chop"] = its settings). A Fill shape's touching notes on
    a key (its outline notes, colour borders) follow one rhythm; spam notes and others each start their own."""
    chop = sh.get("chop")
    if chop and sh["kind"] == "custom" and sh.get("fill") == "fill" and "notes" not in sh:
        chop = dict(chop, runs=True)
        if sh.get("cut") and len(notes) and not chop.get("abs"):  # (a sliced piece: the rhythm goes on across the cut)
            chop["origins"] = run_origins(sh, notes, ppq)
    return _after(apply_chop, notes, tracks, chop, ppq)


def with_claw(notes, tracks, claw, ppq):
    """shape_notes_tracks' notes and tracks after a Claw page (claw.py; None = none)."""
    return _after(apply_claw, notes, tracks, claw, ppq)


def with_strum(notes, tracks, strum, ppq):
    """The same after a Strum page (strum.py)."""
    return _after(apply_strum, notes, tracks, strum, ppq)


def _after(fn, notes, tracks, settings, ppq):
    if not settings:
        return notes, tracks
    if tracks is None:
        return fn(notes, settings, ppq), None
    got = fn(np.column_stack([notes, tracks]), settings, ppq)
    return got[:, :-1], got[:, -1]


def env_velocities(env, starts, t_lo, t_hi, lo=0.0, hi=1.0):
    """Velocities of notes starting at starts (ticks) from a velocity line env over t_lo .. t_hi (lo / hi: read that
    far before its start / past its end, as a share of its time; else at its start / end)."""
    if len({v for _, v in env}) == 1:  # the same velocity everywhere
        return np.full(len(starts), max(1, min(127, round(env[0][1]))), np.int64)
    frac = np.clip((starts - t_lo) / (t_hi - t_lo), lo, hi) if t_hi > t_lo else np.zeros(len(starts))
    # (rounds halves to even, like round; float noise taken off first: a point added to the line elsewhere moved a
    # value sitting on a half a hair either way, 83.5 -> 84 or 83)
    return np.clip(np.round(np.round(env_values(env, frac), 6)), 1, 127).astype(np.int64)



def run_steps(a, fx, sh, ppq, m=(), pre=()):
    """Notes a (start, end, key, velocity, then columns riding along) after the steps fx of sh (as fx_notes does them;
    first a's put back by each of pre in order (("m", flip axes) / ("t", degrees, ticks per key): turned), then
    flipped along the axes m). A turn step turns the notes back, not the drawing (close, not exact). A flip / turn with
    no page switched on before it does nothing (before_step)."""
    up = []  # (the steps, last first: from the end down to the notes, then back up; no recursion: lists can be long)
    put_in = ("glue0", "sustain", "extend", "subtract")  # (put in by steps.expanded: not sh's own fx entries)
    extra = sum(1 for st in fx if st["tool"] in put_in)
    while fx:
        last, fx = fx[-1], fx[:-1]
        if last["tool"] in put_in:
            extra -= 1
        if last["tool"] in ("flip", "turn") and idle(fx):
            continue
        # (a glue's place: which boxes, on the drawing as it is after that many of sh's own steps)
        up.append(dict(last, _at=len(fx) - extra) if last["tool"] in ("glue", "glue0") else
                  dict(last, _pre=fx) if last["tool"] == "subtract" else last)  # (_pre: the steps before it)
        if last["tool"] == "flip":
            m = toggled(m, last["axis"])
        elif last["tool"] == "turn":
            pre = tuple(pre) + ((("m", m),) if m else ()) + (("t", -last["deg"], last["r"] * ppq),)
            m = ()
    for op in pre:
        a = mirrored(a, op[1], notes_box(a)) if op[0] == "m" else turn_notes(a, op[1], op[2], 256, groups(a[:, 3::2]))[0]
    if m:
        a = mirrored(a, m, notes_box(a))
    for last in reversed(up):
        if last["tool"] == "flip":
            a = mirrored(a, [last["axis"]], notes_box(a))
        elif last["tool"] == "turn":  # (velocity, track: not spot)
            a = turn_notes(a, last["deg"], last["r"] * ppq, 256, groups(a[:, 3::2]))[0]
        elif last["tool"] == "glue":  # (the last column = the tracks: never glued together)
            g = glue_level(sh, last["_at"] + 1)
            boxes = at_step(g.get("glue"), last)
            if boxes and len(a):
                a = apply_glue(a, boxes, glue_box(np.concatenate(cached_arrays(g))), ppq, True)
        elif last["tool"] == "glue0":  # (the boxes before the pages, glued where the order puts them)
            g = glue_level(sh, last["_at"])
            boxes = glue_from(sh.get("glue"), sh.get("fx"))
            if boxes and len(a):
                a = apply_glue(a, boxes, glue_box(np.concatenate(cached_arrays(g))), ppq, True)
        elif last["tool"] == "extend":  # (ordered before a page: on the whole's notes there, steps.in_whole)
            a = extended(a, last["cfg"], ppq)
        elif last["tool"] == "subtract":
            # (a Gate subtract of a shape reading its own line, with no page before it: a note whose start moved
            # reads the line where it shows now, as the uncut shape does (shown_subtracted: user 2026-11-12); the
            # piece took the velocity from the old start, sweep 419139207)
            view = {k: v for k, v in sh.items() if k != "fx"}
            if last["_pre"]:
                view["fx"] = list(last["_pre"])
            a = shown_subtracted(a, last["cfg"], view, ppq)
        elif last["tool"] == "sustain":  # (the pieces made by a cut keep the note's spot and track columns)
            if len(a):
                a = held(a, None, last["cfg"], ppq)[0]
        elif last["tool"] in ("path", "strum"):  # (the last column = the tracks: the copies' colours go on them,
            # hunt; a Strum wrap's later rounds too, so sliced line pieces keep them)
            notes, tr = fx_step(a[:, :-1], a[:, -1], last, sh, ppq)
            a = np.column_stack([notes, tr])
        else:
            a = fx_step(a, None, last, sh, ppq)[0]
    return a


class LayerPool:
    """A few threads making Hz layers side by side. Daemon threads (closing Spiderweb never waits for a layer still
    being made, as with the background notes thread), unlike ThreadPoolExecutor's."""

    def __init__(self, n):
        import queue
        self.jobs = queue.SimpleQueue()
        for i in range(n):
            threading.Thread(target=self.work, name=f"hz-layer-{i}", daemon=True).start()

    def work(self):
        while True:
            fut, f, x = self.jobs.get()
            try:
                fut.set_result(f(x))
            except BaseException as e:  # (raised again in the caller, as it was)
                fut.set_exception(e)

    def map(self, f, xs):
        """[f(x) for x in xs], made side by side; an error in one is raised here."""
        from concurrent.futures import Future
        futs = [Future() for _ in xs]
        for fut, x in zip(futs, xs):
            self.jobs.put((fut, f, x))
        return [fut.result() for fut in futs]


_layer_pool = []  # (made the first time a Hz bass has 2+ layers; only one, even when two threads ask at once)
_pool_lock = threading.Lock()


def layer_pool():
    with _pool_lock:
        if not _layer_pool:
            import os
            _layer_pool.append(LayerPool(min(8, os.cpu_count() or 1)))
        return _layer_pool[0]


def layered_notes(sh, ppq, keys):
    """kind_notes_tracks of a Hz bass with layers: each layer heard makes its notes as a Hz bass of its own, in order.
    A note on a key an earlier layer sounds at the same time goes on another channel (user): its track + CLASH x its
    clash_levels level. The layers are made side by side in threads (a 5-layer 128-key one: 1.5 s -> 1.2 s; caches
    they share are read once, then filled)."""
    layers = heard_layers(sh["hz"])
    if len(layers) > 1:
        got = layer_pool().map(lambda hz: kind_notes_tracks(dict(sh, hz=hz), ppq, keys), layers)
    else:
        got = [kind_notes_tracks(dict(sh, hz=hz), ppq, keys) for hz in layers]
    if not got:
        return np.zeros((0, 4), np.int64), None
    notes = np.concatenate([n for n, _ in got])
    levels = np.concatenate(clash_levels([n for n, _ in got]))
    if all(t is None for _, t in got) and not levels.any():
        return notes, None
    tracks = np.concatenate([np.zeros(len(n), np.int64) if t is None else np.asarray(t, np.int64) for n, t in got])
    return notes, tracks + levels * CLASH


def voiced_notes(sh, ppq, keys):
    """kind_notes_tracks of a Hz bass with its own channel per note (hz_cc.voices): each voice's notes made as a Hz
    bass of their own (so chord lines don't merge), track = the voice."""
    played, got = voices(sh["hz"], left_edge(sh))
    mine = {}
    for li, v, tones in got:
        mine.setdefault((v, li), []).extend(tones)
    notes, tracks = [np.zeros((0, 4), np.int64)], [np.zeros(0, np.int64)]
    for (v, li), tones in sorted(mine.items(), key=lambda e: e[0]):
        n, _ = kind_notes_tracks(dict(sh, hz=voice_hz(played, li, tones)), ppq, keys)
        notes.append(np.asarray(n, np.int64).reshape(-1, 4))
        tracks.append(np.full(len(notes[-1]), v, np.int64))
    return np.concatenate(notes), np.concatenate(tracks)


def clash_levels(lists):
    """Note lists ((start, end, key, ...) rows), in order -> per list, each note's level: 0 = no note of an earlier
    list on its key at the same time, else the lowest level where none is (notes touching end to start don't clash)."""
    out = [np.zeros(len(n), np.int64) for n in lists]
    if len(lists) < 2:
        return out
    fast = loops()
    lens = [len(n) for n in lists]
    if fast and sum(lens):  # (the compiled loop: the same levels)
        rows = np.concatenate([n[:, :3] for n in lists]).astype(np.int64, copy=False)
        if int(rows[:, 2].max()) - int(rows[:, 2].min()) <= 4 * len(rows) + 1024:  # (else: too spread for a table)
            offs = np.concatenate([[0], np.cumsum(lens)]).astype(np.int64)
            lv = np.zeros(len(rows), np.int64)
            fast.clash_levels(rows, offs, lv)
            return np.split(lv, offs[1:-1])
    span = max([int(n[:, 1].max()) for n in lists if len(n)] or [0]) + 1
    placed = []  # per level: its notes' key * span + start (sorted), and the latest end so far on that key
    for notes, lv in zip(lists, out):
        left = np.arange(len(notes))
        level = 0
        while len(left):
            q = notes[left]
            if level < len(placed):
                at, ends, keys = placed[level]
                i = np.searchsorted(at, q[:, 2] * span + q[:, 1], "left") - 1
                j = np.maximum(i, 0)
                hit = (i >= 0) & (keys[j] == q[:, 2]) & (ends[j] > q[:, 0])
            else:
                hit = np.zeros(len(q), bool)
            free = left[~hit]
            lv[free] = level
            if len(free):
                a = notes[free][:, :3]
                if level < len(placed):  # (its notes back with their latest ends: the running max stays the same)
                    at, ends, keys = placed[level]
                    a = np.concatenate([np.column_stack([at % span, ends, keys]), a])
                a = a[np.lexsort((a[:, 0], a[:, 2]))]
                placed[level:level + 1] = [(a[:, 2] * span + a[:, 0], running_max(a[:, 1], a[:, 2]), a[:, 2])]
            left = left[hit]
            level += 1
    return out


def kind_notes_tracks(sh, ppq, keys):
    if sh.get("cut") and cut_share.shares(sh):  # (a line piece: its share of the whole's notes)
        return cut_share.piece_notes(sh, ppq, keys)
    got = made_at_cut(sh, ppq, keys, _kind_notes_tracks) if sh.get("cut") else None  # (a moved sliced piece)
    return got if got is not None else _kind_notes_tracks(sh, ppq, keys)


def _kind_notes_tracks(sh, ppq, keys):
    # cut by the Slice tool: the whole's notes on its side (sliced.py; a line too when cut from a piece as it was)
    if sh.get("cut") and (sh["kind"] in ("custom", "funnel") or (sh["cut"].get("whole") or {}).get("cut")):
        got = piece_notes(sh, ppq, keys, shape_notes_tracks)  # (the whole's glue / pages done first)
        if got is not None:
            return got
    if sh["kind"] in HZ_KINDS and isinstance((sh.get("hz") or {}).get("cc_own"), dict):  # (made_from's, with CC)
        return voiced_notes(sh, ppq, keys)
    if sh["kind"] in HZ_KINDS and (sh.get("hz") or {}).get("layers"):
        return layered_notes(sh, ppq, keys)
    got = moved_paste(sh, ppq, keys)  # (a big paste only moved: its notes shifted, without the copies below)
    if got is not None:
        return got
    thick = thick_of(sh)  # (a wide pen: its band's notes, pen.py; Notes by snap / Last note don't apply)
    by_snap = sh.get("by_snap") if sh["kind"] in LINE_KINDS and not thick else None  # ("Notes by snap": one step
    end_dot = sh.get("end_dot", False) and not by_snap and not thick  # each, paths.py)
    vel_sh = sh  # (whose velocities, over whose time; a line piece shares its whole's: cut_share)
    arrays = cached_arrays(vel_sh)
    if not arrays:  # (nothing drawn: a text shrunk away by its Grow)
        return np.zeros((0, 4), np.int64), None
    path = dedupe(np.concatenate(arrays))  # (drawing the line uses the same points)
    if path[-1, 0] < path[0, 0]:
        path = path[::-1]  # drawn right to left: the "last point" is the later end in time, same as left to right
    path = path * [ppq, 1]  # beats -> ticks
    own = None  # pasted notes' own velocities and tracks
    groups = None  # a custom shape made of other shapes (convert.py): which of them each note came from
    if sh["kind"] == "custom" and "notes" in sh:
        # (a merged shape turned / slanted / stretched: its parts the same way, merged again; else a turned / skewed
        # picture or merged shape: each key row sampled across it, not its notes tilted)
        # ("New channels each Colours round": its parts' rounds, ridden along on the tracks: merge.with_rounds)
        # (a merge's "Merge leftovers" made with rounds ("lapped"): its tracks carry them already, + LAP x round)
        laps = sh.get("_rounds") and ("merge" in sh or sh.get("lapped")) and not cycling(sh)
        raw = merge_reshaped(sh, ppq, keys, bool(laps)) if "merge" in sh else None
        if raw is not None:
            if laps:
                raw = np.column_stack([raw[:, :4], raw[:, 4] + raw[:, 5] * merge_lap])
        else:
            if laps and "merge" in sh:
                got = merge_rounds(sh)
                sh, laps = (sh, False) if got is None else (got, True)
            if not frame_upright(sh["pts"]) and ("picture" in sh or "merge" in sh):
                raw = turned_notes(sh, ppq) if "picture" in sh else merge_turned(sh, ppq)
            elif "picture" not in sh and notes_resampled(sh):  # (plain notes turned / taller: like a turned image too)
                raw = merge_turned(sh, ppq)
            else:
                raw = block_notes(sh, ppq)
        raw, own = raw[:, :3], raw[:, 3:5]
        if laps:
            own = np.column_stack([own[:, 0], own[:, 1] % merge_lap + own[:, 1] // merge_lap * ROUND])
        elif sh.get("lapped"):  # (rounds off: its colours only)
            own = np.column_stack([own[:, 0], own[:, 1] % merge_lap])
    elif sh["kind"] == "custom":
        raw, groups = custom_notes_groups(sh, ppq)
    elif sh["kind"] == "funnel":
        raw = funnel_notes(sh, ppq)
    elif sh["kind"] == "gliss":  # a Glissando run: one note per picked key, a grid step each (gliss.py)
        raw = gliss_notes(sh, ppq)
    elif thick:  # (in DRAWING order, never turned round: its width from speed goes along it; user 2026-11-19, a
        raw = shape_band(sh, ppq)  # stroke ending earlier in time shifted it all. Joined pieces: a band each)
    elif sh["kind"] in LINE_KINDS and len(cached_arrays(sh)) > 1:  # a joined curve's pieces: each like a line
        pieces = []
        for a in cached_arrays(sh):
            a = dedupe(a)
            if len(a) and a[-1, 0] < a[0, 0]:
                a = a[::-1]
            pieces.append(note_array(path_notes(a * [ppq, 1], end_dot), 3))
        raw = np.concatenate(pieces)
    elif end_dot and sh["kind"] == "poly" and len(path) > 2 and not (sh.get("shape") or sh.get("pattern")):
        # (with a formula its points are the formula's, like a curve's)
        raw = dot_segment_notes(path)
    else:
        raw = path_notes(path, end_dot)
    if by_snap:
        raw = snap_steps(note_array(raw, 3), by_snap * ppq, int(np.floor(float(path[:, 0].min()) + 0.5)),
                         int(np.floor(float(path[:, 0].max()) + 0.5)), sh.get("by_snap_end", "cut"))[0]
    t_lo, t_hi = line_span(vel_sh, ppq, float(path[:, 0].min()), float(path[:, 0].max()))
    env = velocity_env(vel_sh)
    raw = note_array(raw, 3)
    if sh["kind"] in HZ_KINDS and sh.get("hz") and "notes" not in sh:  # (a Hz bass's Note length)
        raw = note_lengths(sh["hz"], raw, ppq, sh["kind"] != "funnel", sh)
    if sh.get("_free"):  # (not cut at the piano roll's edges: only Recolour's box asks, free_box)
        keep = np.ones(len(raw), bool)
    else:
        keep = (raw[:, 2] >= 0) & (raw[:, 2] < keys) & (raw[:, 1] > 0)
        raw = raw[keep]
        raw[:, 0] = np.maximum(raw[:, 0], 0)
    tracks = None
    if own is not None:
        own = own[keep]
        if cycling(sh):  # (a merged shape with Colours: turns across it all, not its shapes' own colours)
            own[:, 1] = 0
        if sh.get("own_vel"):  # (the same note in two tracks stays twice: they can go to different channels)
            got = np.column_stack([raw, own])
            if not sh.get("extract"):  # (Extract's notes as loaded: doubles kept, plan step 11)
                got = unique_rows(got)
            if cycling(sh) and len(got):
                return got[:, :4], cycle_turns(sh, got[:, :3], ppq)
            return got[:, :4], got[:, 4]
        got = unique_rows(np.column_stack([raw, own[:, 1]]))
        raw, tracks = got[:, :3], got[:, 3]
        if cycling(sh) and len(raw):
            tracks = cycle_turns(sh, raw, ppq)
    elif groups is not None:  # (the same note from two of them stays twice, like two shapes)
        got = unique_rows(np.column_stack([raw, np.asarray(groups, np.int64)[keep]]))
        raw, tracks = got[:, :3], got[:, 3]
    else:
        raw = unique_rows(raw)
        if cycling(sh) and len(raw):  # "Colours" on a line / funnel
            tracks = cycle_turns(sh, raw, ppq, float(path[:, 1].min()))
    vel = env_velocities(env, from0_starts(sh, raw, raw[:, 0], ppq), t_lo, t_hi)
    if sh["kind"] in HZ_KINDS and own is None and (sh.get("hz") or {}).get("tones"):  # Hz bass velocity effects
        got = velocity_parts(sh, ppq, raw[:, 0], raw[:, 2])
        if got is not None:  # (a note with a loudness line drawn: its own velocity instead of the shape's)
            factor, mine = got
            vel = np.clip(np.floor(np.where(mine, 127, vel) * factor + 0.5), 1, 127).astype(np.int64)
    return np.column_stack([raw, vel]), tracks


# ---------------------------------------------------------------- overlaps and channels


def render(note_lists, mode, split="key", tracks=None, apart=None, fixed=None, use10=False, teams=None, pastes=None,
           held=None, back=None, ordered=None, rounds=None, keep=False, stay=None, voice_slots=None, busy=None,
           together=None, note_slots=None, kept=None, groups=None, overlaps=None, slots_only=False):
    """
    note_lists: shape_notes() of every shape -> (final notes, number of slots used). The notes are an array of
    (start, end, pitch, velocity, slot, owner) rows, owner = the shape's number.
    mode: "raw" = one channel, notes kept as they are (overlaps allowed), "single" = one channel with overlaps
    fixed, "auto" = overlapping shapes get their own channels (split: see assign_slots).
    tracks: per shape None, or the track of each of its notes (pasted notes, shape_notes_tracks): with "auto" each
    track of the shape gets channels as if it were a shape of its own.
    apart: per shape True if its tracks must get different channels (pasted notes, Fill / Spam "Outline").
    fixed: per shape True if its tracks ARE its slots, whatever the mode (a picture's colours: slot k = the k-th
    colour of the project's picture colours, so its channel never changes). "solid": the same, and with "auto" the
    other shapes clashing with its notes take other slots (Turn into plain notes: it stands for the shape it was).
    use10: the pictures use channel 10 too (slot k = channel k, slot_track_channel): the other shapes' slots skip
    every slot that would be channel 10 (shapes never use it, user). "all" = the project's "Use channel 10": slots
    are channels too, but the shapes take channel 10 only as the 16th (LAST10), so ticking it changes no colour.
    "order" = the same with "Channels 1-16 in order": the shapes take channel 10 as their 10th.
    teams: per shape None, or (group, turn) for an Add between group giving each shape its own colour (between.py):
    with "auto" the group's shapes of one turn share a channel, and every turn of a group gets a different one (its
    shapes' own tracks are left out).
    pastes: per shape None, or the id of the paste it was sliced from (pasted notes, slice.slice_notes): with "auto"
    one track of all the pieces of a paste is ONE unit, so it keeps one channel across them.
    held: per shape True if it's sustained (sustain.py): its notes keep their overlaps in every mode, and other
    shapes' notes end where one of its notes on their key and slot starts.
    back: per shape True if it's gate flipped (gateflip.py colours_back): with "auto" its tracks get channels as if
    they started where they do unflipped (gateflip.unflipped_starts), so each colour keeps its unflipped channel. A
    paste's pieces: the whole paste's tracks counted that way, flipped pieces unflipped.
    ordered: per shape True if its tracks take channels in track order, all counted as starting at its first note (a
    Gate sensitive merge: track k = the slot its colour had before, merge.part_rows).
    rounds: per shape None, or each note's Colours round (custom.ROUND): with "auto" every round goes on channels of
    its own, the same colours (in_rounds). stay: per shape True if its first round keeps its slots (in_rounds). together: per shape None or a key: shapes
    with one key take their rounds together, like one shape (Channel per strip on pieces of one paste, in_rounds).
    keep: with "auto" a shape clashing with an earlier one moves whole to the next row of channels, its colours kept
    (assign_slots shape_of; an Add between group and a paste's pieces move as one shape).
    voice_slots: {shape's number: None} to be told, with "auto", which slot each of its tracks got: filled in as
    {track: slot} (a Hz bass with its own channel per note: each voice's CC lines go on its slot, hz_cc; pasted
    notes with passengers: each track's events on its slot, passengers.py).
    busy: per shape None, or {track (None: every track): (start, end) ticks}: with "auto" its tracks also count as
    sounding then on every key (a Hz bass's CC lines: their whole time, run-on too, hz_cc.cc_spans).
    note_slots: {shape's number: None} filled with each of its notes' slot (with "auto").
    kept: per shape True if its tracks keep a slot each outside "auto" too (a Domino paste: what you copied; "single"
    then fixes overlaps per slot).
    groups: per shape None or a key: with keep, shapes with one key move as one shape (the pieces of one cut shape).
    overlaps: how overlaps are fixed (overlap_fix; None = cut + stretch per slot, as always).
    slots_only: only the slots are wanted (note_slots / voice_slots): (None, number of slots), no notes made.
    """
    pastes = pastes or [None] * len(note_lists)
    tracks = tracks or [None] * len(note_lists)
    apart = apart or [False] * len(note_lists)
    fixed = fixed or [False] * len(note_lists)
    teams = teams or [None] * len(note_lists)
    back = back or [False] * len(note_lists)
    ordered = ordered or [False] * len(note_lists)
    firsts, paste_back, paste_first, paste_ordered = {}, set(), {}, set()  # (unit -> the tick it counts as starting at: assign_slots first)
    made = {}
    by_paste = {}  # (paste -> its pieces' numbers, found once: each paste looking through every shape was slow
    for j, pid in enumerate(pastes):  # with thousands of sliced pieces, audit 2026-12-06)
        if pid is not None:
            by_paste.setdefault(pid, []).append(j)

    def whole_starts(i):
        """Unflipped starts of piece i of a gate flipped paste, its runs counted across all such pieces of the
        paste (sliced after the flip: a run went across the cut)."""
        if i not in made:
            mine = [j for j in by_paste[pastes[i]] if isinstance(back[j], str) and back[j] == "whole"]
            got = unflipped_starts(np.concatenate([note_lists[j] for j in mine]))
            at = np.cumsum([0] + [len(note_lists[j]) for j in mine])
            made.update({j: got[at[n]:at[n + 1]] for n, j in enumerate(mine)})
        return made[i]

    pinned = [np.asarray(tr, np.int64) if fx and tr is not None else None for tr, fx in zip(tracks, fixed)]
    if mode == "auto":
        pinned = pushed_solid(note_lists, pinned, fixed, split, (16 if use10 else 15) if keep else 1, use10,
                              pastes)
    top = max([int(p.max()) + 1 for p in pinned if p is not None and len(p)] or [0])
    if mode == "auto":
        units, unit_of, forced = [], [], []  # the shapes, pasted notes split up by track; unit_of = each note's unit
        team_unit, team_units = {}, {}  # (group, turn) -> its unit; group -> its units
        paste_unit, paste_units = {}, {}  # (paste, track) -> its unit; paste -> its units
        taken = {}  # (unit -> its slot before channel 10 is skipped: a "solid" pinned shape's tracks)
        solid_teams = []  # (unit, (group, turn)) of those tracks
        solid_cuts = []  # (unit, cut group) of those tracks: its fellow pieces keep its row (keep colours)
        told = {}  # (shape's number -> its track numbers, its first unit: voice_slots)
        extra = {}  # (unit -> the extra time it sounds: busy)
        for lst, tr, sep, pin, team, pid in zip(note_lists, tracks, apart, pinned, teams, pastes):
            spans = busy[len(unit_of)] if busy else None
            if pin is not None:
                if fixed[len(unit_of)] == "solid" and len(lst):
                    ids, which = unique_inverse(pin)
                    o = np.argsort(which, kind="stable")  # (each track's notes in their order: one sort, no masks)
                    cut, every = np.searchsorted(which[o], np.arange(len(ids) + 1)), lst[o]
                    for k, s in enumerate(ids.tolist()):
                        u = unmapped_slot(s, use10)
                        if u is not None:  # (on channel 10 while shapes skip it: no other shape takes it anyway)
                            taken[len(units)] = u
                            if team is not None:  # (a step turned into plain notes: the other turns step round it)
                                solid_teams.append((len(units), team))
                            elif groups and groups[len(unit_of)] is not None:  # (a sliced piece turned plain)
                                solid_cuts.append((len(units), groups[len(unit_of)]))
                            units.append(every[cut[k]:cut[k + 1]])
                unit_of.append(None)
                continue
            if team is not None:
                u = team_unit.get(team)
                if u is None:
                    u = team_unit[team] = len(units)
                    units.append(lst)
                    team_units.setdefault(team[0], []).append(u)
                else:
                    units[u] = np.concatenate([units[u], lst])
                unit_of.append(u)
                continue
            if tr is None or not len(lst):
                if spans and spans.get(None) and len(lst):
                    extra[len(units)] = spans[None]
                unit_of.append(len(units))
                units.append(lst)
                continue
            ids, which = unique_inverse(np.asarray(tr))
            if pid is not None:  # (a piece of a paste: each track joins that track's unit in the other pieces)
                if pid not in paste_units:  # (all its tracks' units at once, in track order: channels as before the cut)
                    every = np.unique(np.concatenate([np.asarray(tracks[j]) for j in by_paste[pid]
                                                      if tracks[j] is not None]))
                    paste_units[pid] = list(range(len(units), len(units) + len(every)))
                    for t2 in every.tolist():
                        paste_unit[pid, t2] = len(units)
                        units.append(lst[:0])
                us = [paste_unit[pid, t] for t in ids.tolist()]
                b = back[len(unit_of)]
                if isinstance(b, np.ndarray):  # (recoloured: each note counted from its colour's first start, an array)
                    starts = b
                else:
                    starts = whole_starts(len(unit_of)) if b == "whole" else unflipped_starts(lst) if b else lst[:, 0]
                o = np.argsort(which, kind="stable")  # (each track's notes in their order: one sort, no masks)
                cut, every = np.searchsorted(which[o], np.arange(len(ids) + 1)), lst[o]
                first = np.minimum.reduceat(np.asarray(starts)[o], cut[:-1])
                for k, u in enumerate(us):
                    units[u] = np.concatenate([units[u], every[cut[k]:cut[k + 1]]])
                    s0 = int(first[k])
                    paste_first[u] = min(paste_first.get(u, s0), s0)
                if ordered[len(unit_of)]:  # (pasted notes: the whole paste's tracks in track order, below)
                    paste_ordered.add(pid)
                if voice_slots is not None and len(unit_of) in voice_slots:  # (its passengers' tracks)
                    told[len(unit_of)] = (ids, us)
                for k, t in enumerate(ids.tolist() if spans else ()):  # (its CCs' time: the whole paste's track)
                    span = spans.get(t)
                    if span:
                        had = extra.get(us[k], span)
                        extra[us[k]] = (min(had[0], span[0]), max(had[1], span[1]))
                unit_of.append(np.asarray(us, np.int64)[which])
                if b is not None and b is not False:  # (gate flipped / recoloured piece: the whole paste's tracks by
                    # where they start unflipped / as counted, below)
                    paste_back.add(pid)
                continue
            if voice_slots is not None and len(unit_of) in voice_slots:
                told[len(unit_of)] = (ids, list(range(len(units), len(units) + len(ids))))
            if spans:
                for k, t in enumerate(ids.tolist()):
                    span = spans.get(t, spans.get(None))
                    if span:
                        extra[len(units) + k] = span
            unit_of.append(len(units) + which)
            if sep:
                forced.append(range(len(units), len(units) + len(ids)))
            if len(ids) > 1:  # (each track's notes in their order: one sort by track, not a pass per track)
                o = key_sort(which.astype(np.int64), np.arange(len(which)))
                cut = np.searchsorted(which[o], np.arange(len(ids) + 1))
                every = lst[o]
                mine = [every[a:b] for a, b in zip(cut[:-1].tolist(), cut[1:].tolist())]
            else:
                mine = [lst]
            b = back[len(unit_of) - 1]
            if b is not None and b is not False:  # (each colour's channel as unflipped: counted from where it
                starts = np.full(len(ids), np.iinfo(np.int64).max)  # starts then; recoloured: as before, an array)
                np.minimum.at(starts, which, b if isinstance(b, np.ndarray) else unflipped_starts(lst))
                for k in range(len(ids)):
                    firsts[len(units) + k] = int(starts[k])
            if ordered[len(unit_of) - 1]:  # (one start for all: ties go by unit, so by track)
                s0 = int(lst[:, 0].min())
                for k in range(len(ids)):
                    firsts[len(units) + k] = s0
            units += mine
        for pid in paste_back:
            for u in paste_units[pid]:
                if u in paste_first:
                    firsts[u] = paste_first[u]
        for pid in paste_ordered:  # (one start for all: ties go by unit, made in track order)
            us = [u for u in paste_units[pid] if u in paste_first]
            s0 = min((paste_first[u] for u in us), default=0)
            for u in us:
                firsts[u] = s0
        forced += [us for us in team_units.values() if len(us) > 1]
        forced += [(p, u) for p, team in solid_teams for t, u in team_unit.items() if t[0] == team[0] and t != team]
        for p, team in solid_teams:  # (its own turn's shapes: its channel, as when it was one of them)
            if team in team_unit:
                taken.setdefault(team_unit[team], taken[p])
        forced += [us for us in paste_units.values() if len(us) > 1]  # (pasted tracks: always apart, tracks_apart)
        shape_of, loose = None, set()
        if keep:  # (each unit's shape: an Add between group / a paste = one shape)
            shape_of = list(range(len(units)))
            for i, u in enumerate(unit_of):
                if u is None:
                    continue
                key = ("team", teams[i][0]) if teams[i] is not None else ("paste", pastes[i]) if (
                    pastes[i] is not None and tracks[i] is not None) else ("cut", groups[i]) if (
                    groups and groups[i] is not None) else ("shape", i)
                for v in np.unique(np.asarray(u)).tolist():
                    shape_of[v] = key
            for p, team in solid_teams:  # (a step turned into plain notes still belongs to its group)
                shape_of[p] = ("team", team[0])
            for p, key in solid_cuts:  # (a sliced piece turned into plain notes still belongs to its whole: the
                shape_of[p] = ("paste", ("cut", key))  # pieces' own key, App's pastes ("cut", group))
            # (a shape whose first round keeps its slots (stay: Channel per strip, colours given by hand) isn't loose:
            # the others step round those, hunt 2026-10-23: a line over a strips song shared its channel)
            loose = {shape_of[v] for i, u in enumerate(unit_of) if u is not None and rounds and rounds[i] is not None
                     and not (stay and stay[i]) for v in np.unique(np.asarray(u)).tolist()}
        unit_slots = mapped_slots(np.array(assign_slots(units, split, forced, [firsts.get(u) for u in
                                                                              range(len(units))], taken, shape_of,
                                                        16 if use10 in ("all", "order") else 15, loose, extra),
                                           np.int64),
                                  use10)
        slot_of = [pin if u is None else unit_slots[u] for u, pin in zip(unit_of, pinned)]
        for i, (ids, us) in told.items():
            voice_slots[i] = dict(zip(ids.tolist(), unit_slots[us].tolist()))
        count = int(unit_slots.max()) + 1 if len(units) else 0
        if rounds and any(r is not None for r in rounds):
            slot_of, count = in_rounds(note_lists, slot_of, rounds, 16 if use10 else 15, teams, stay, together)
        for i in note_slots or ():  # (each note's slot, rounds done: Channel per strip's CCs, App.cc_messages)
            note_slots[i] = np.broadcast_to(np.asarray(slot_of[i], np.int64), len(note_lists[i]))
    else:  # (a Hz bass layer's clashing notes too: one channel, user)
        slot_of = [0 if pin is None else pin for pin in pinned]
        count = 1 if any(p is None for p in pinned) else 0
        # (a Domino paste's tracks take their slots as with "auto", among the other pastes and the pinned shapes,
        # so each keeps a channel and two pastes never share one: user 2026-11-01, "a paste acts like Multi
        # channel"; hunt 2026-11-01: two pastes merged; the other shapes stay on slot 0)
        sub = [i for i, (k, tr) in enumerate(zip(kept or (), tracks))
               if k and tr is not None and pinned[i] is None and len(tr)]
        if sub:
            pick = sorted(sub + [i for i, p in enumerate(pinned) if p is not None])
            got = {k: None for k, i in enumerate(pick) if i in set(sub)}
            told = {k: None for k, i in enumerate(pick) if voice_slots is not None and i in voice_slots}
            render([note_lists[i] for i in pick], "auto", split, [tracks[i] for i in pick],
                   [apart[i] for i in pick], [fixed[i] for i in pick], use10, None, [pastes[i] for i in pick],
                   None, [back[i] for i in pick], [ordered[i] for i in pick], keep=keep, voice_slots=told,
                   busy=[busy[i] for i in pick] if busy else None, note_slots=got, slots_only=True)
            for k, v in told.items():  # (its CC events' tracks: passengers.py)
                voice_slots[pick[k]] = v
            for k, s in got.items():
                if s is not None and len(s):
                    slot_of[pick[k]] = np.asarray(s, np.int64)
                    count = max(count, int(np.max(s)) + 1)
    count = max(count, top)
    if slots_only:  # (the notes themselves aren't wanted: their overlap fixing took 0.3 s on 3 M pasted notes)
        return None, count
    notes = np.empty((sum(len(lst) for lst in note_lists), 6), np.int64)
    at = 0
    for o, lst in enumerate(note_lists):
        part = notes[at:at + len(lst)]
        part[:, :4], part[:, 4], part[:, 5] = lst, slot_of[o], o
        at += len(lst)
    if mode != "raw":
        fix = overlap_fix(mode, overlaps)
        if held and any(held):  # (sustained shapes keep their overlaps; the others are cut where theirs start)
            mine = np.asarray(held, bool)[notes[:, 5]]
            kept = notes[mine]
            notes = np.concatenate([cut_by(fix(notes[~mine]), kept), kept])
        elif not (fix is resolve_overlaps and fixed_already(notes)):  # (nothing to fix: the same rows, no copy)
            notes = fix(notes)
    return notes, count


def remove_across(notes, held, overlaps, ranks):
    """Multi channel's Remove overlaps on the finished notes (App's all_notes, after the shapes laid on your tracks
    are in): every track's own overlaps fixed first (user 2026-11-06), then the track order decides between tracks.
    held: per note True if it keeps its overlaps (Sustain, Fill gaps' Keep both: left as they are, as in render).
    ranks: notes -> each note's place in the track list (earlier = lower). overlaps: overlap_fix's."""
    stretch = overlaps.get("way", "stretch") == "stretch"
    rest = notes[~held] if held.any() else notes
    rest = resolve_overlaps(rest) if stretch else split_overlaps(rest)
    if len(rest):
        rest = np.asarray(rest, np.int64)

        def ranked(w):
            """The ranks of rest's notes w (only those that overlap: their order is all that counts)."""
            # (places worked out from ALL the notes, held ones too: a track holding only Sustain notes still counts,
            # so your tracks after it keep their place, hunt 2026-11-07; then looked up by each note's slot)
            every = np.asarray(ranks(notes), np.int64)
            slots, at = np.unique(notes[:, 4], return_index=True)
            mine = rest[w]
            rank = every[at][np.searchsorted(slots, mine[:, 4])]
            rank = -rank if overlaps.get("later") else rank
            # (one track's channels share a place: between them the later start wins, Single channel's rule inside
            # one track (user 2026-11-06, hunt: the winner was left to chance and differed without the compiled
            # loops); then the lower slot: every note its own rank, so no tie is ever left)
            order = np.lexsort((mine[:, 4], -mine[:, 0], rank))
            rank = np.empty(len(mine), np.int64)
            rank[order] = np.arange(len(mine))
            return rank
        rest = across_tracks(rest, ranked, stretch)
    return np.concatenate([rest, notes[held]]) if held.any() else rest


def overlap_fix(mode, overlaps):
    """render's overlap fixing: overlaps = None (today's way) or {"way": OVERLAP_WAYS, "across": True for Multi
    channel's Remove overlaps, "rank": None or an array slot -> its place in the track order (default: the slot
    number), "later": True when later tracks win}. -> a function notes -> fixed notes."""
    o = overlaps or {}
    stretch = o.get("way", "stretch") == "stretch"
    if not (mode == "auto" and o.get("across")):
        return resolve_overlaps if stretch else split_overlaps

    def fix(notes):
        if not stretch:  # (each track's own first, user)
            notes = split_overlaps(notes)
        elif not fixed_already(notes):
            notes = resolve_overlaps(notes)
        if not len(notes):
            return notes
        table = o.get("rank")
        rank = notes[:, 4] if table is None else np.asarray(table, np.int64)[notes[:, 4]]
        return across_tracks(notes, -rank if o.get("later") else rank, stretch)
    return fix


def slot_track_channel(slot, use10=False):
    """Slot number -> (track index, MIDI channel 0-15), one channel per track, skipping the drum channel (use10:
    not skipping it: slot k = channel k; render keeps the other shapes off those slots). A track added by hand
    (OWN0): its own channel."""
    if slot >= OWN0:
        return slot, slot & 15
    if edo_lanes:
        return slot, int(EDO_SAFE[slot % len(EDO_SAFE)])
    return slot, slot % 16 if use10 else CHANNELS[slot % len(CHANNELS)]


def channels_of(slots, use10=False):
    """slot_track_channel's channels of many slots at once."""
    slots = np.asarray(slots, np.int64)
    if edo_lanes:
        ch = EDO_SAFE[slots % len(EDO_SAFE)]
    else:
        ch = slots % 16 if use10 else np.asarray(CHANNELS, np.int64)[slots % len(CHANNELS)]
    hand = slots >= OWN0
    return np.where(hand, slots & 15, ch) if hand.any() else ch


def ports_of(slots, use10, ports):
    """slot_port's ports of many slots at once, going round ports (a player's)."""
    slots = np.asarray(slots, np.int64)
    return np.where(slots >= OWN0, 0, slots // channel_round(use10) % ports)


PORTS = 16  # MIDI ports players tell apart (measured: port 16 = port 0)


def slot_port(slot, use10=False):
    """The port of a slot's track when ports are written (slot_ports): each round of the channels its own, so slots
    on one channel number never share a channel (16 rounds; a 17th is the 1st again). A track added by hand: port A
    (user 2026-10-26)."""
    if slot >= OWN0:
        return 0
    return slot // channel_round(use10) % PORTS


def slot_ports(slots, cc, use10=False):
    """True when the tracks get ports (MIDI export, .dms): only with CC lines going out (a Hz bass's: hz_cc) and
    more slots than one round of channels, so a CC can't reach another slot's notes on the same channel number (user
    2026-10-21, picked over sharing channels); without CC lines files stay as they always were. edo_lanes: whenever
    there are more than 5 slots (overlapping notes on one key and channel would cut each other)."""
    if edo_lanes:
        return slots > len(EDO_SAFE)
    return bool(cc) and slots > (16 if use10 else len(CHANNELS))
