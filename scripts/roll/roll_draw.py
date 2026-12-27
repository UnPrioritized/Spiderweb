"""Piano roll: painting the grid, notes, shapes, handles, keyboard and ruler."""

import bisect
import itertools
import json
import math
import time
import weakref
import tkinter as tk
import tkinter.font as tkfont

import numpy as np

from notes.custom import custom_note_count, edge_inner, even_on, gap_lines, role_of
from notes.even_steps import even_version, same_drawing, shown_strokes, stores_snap
from files import colours
from files.lang import tr, trn
from files.midi_index import CC_MOST
from files.speed import key_sort, loops
from notes.engine import cached_arrays, channels_of, same_shapes, shape_key, shape_notes_tracks, track_ids
from notes.joined import all_tumours
from notes.gliss import pen_shape
from notes.mask import mask_joined, mask_units, unit_of
from notes.merge import preview_parts, slid_preview
from notes.funnel import funnel_curves, funnel_handle_lines, funnel_lines, funnel_note_count, funnel_origins
from notes.loaded_shown import chain_of, map_key, shown
from notes.paths import KEYS
from notes.sliced import clip_strokes, moved_by, moved_mark, on_side, piece_knives
from notes.sustain import sustain_on
from notes.meter import bar_lines, beat_lines, key_name, sig_text, sigs_of
from notes.tempo import bpm_text, heard_marks, kept_bpms, ruler_cols, ruler_marks, short_bpm, tempo_key
from roll.roll_shared import (BLACK, DRAFT_COLOR, EDO, EDO_BLACK, EDO_PIANO, EDO_WHITE, PIANO_88, PREVIEW_LIMIT,
                              PlayFollow, SELECTED_COLOR, SLOT_COLORS, black_bands, draw_boxes, fade, note_colours,
                              key_name_y, note_name, recheck_pointer, slot_colours, velocity_shades)
from roll.roll_gliss import on_canvas
from roll.tiles import Tiles, see_through_strips
from window import look
from window.notes_wait import stale_ok

CARRY_REST_S = 0.15  # background notes' carried picture waits this long after a zoom
MAKING_SHOW_S = 0.15  # when the "Making notes…" box appears (draw_making_label)
MAKING_LOOK_MOST = 200  # nothing selected: at most this many shapes are looked at for the ones being made
# (making_shapes)
ROUGH_STRENGTH = 0.5  # colour strength of the old notes stretched into a resized shape (stretched_pic)
THICK_MOST = 200  # points from which a thick line is drawn as thin lines side by side (draw_path)


def pts_box(sh):
    """Shape dict -> (beat min, beat max, key min, key max) of its points."""
    pts = sh.get("pts") or [[0.0, 0.0]]
    bs, ps = [p[0] for p in pts], [p[1] for p in pts]
    return min(bs), max(bs), min(ps), max(ps)
TIP_MARKS = 10  # changes listed in a ruler tempo mark's tip before "+N more"
CC_CROWD = 2000  # past this many CC events only those on screen are laid out
# past this many on-screen events: one mark per pixel, then a count per stretch (user 2026-10-29)
# up to this many on-screen events they're counted merged (same_merged) before deciding; more = counts at once
CC_MERGE_MOST = 20000
TICK_FROM, TICK_FULL = 8, 16  # px per tick where a tick's line shows faintly / in full colour
HANDLE_COLOR = look.HANDLE
STROKE_POINT_COLOR = look.STROKE_POINT
PART_COLOR = look.PART
TWIN_COLOR = look.TWIN
# colour number = colour * 32 + velocity // 4; the selected colour is unused: selected notes keep theirs (user),
# draw_ring puts a red line round them. Ghosts of masked notes: ghost_code
SELECTED, DRAFT = len(SLOT_COLORS), len(SLOT_COLORS) + 1
NOTE_COLORS = [(shade, b) for f, b in SLOT_COLORS + [SELECTED_COLOR, DRAFT_COLOR] for shade in velocity_shades(f)]
RING_COLOR = look.RING
RING_RGB = np.frombuffer(bytes.fromhex(RING_COLOR[1:]), np.uint8)
PREVIEW_COLOR, PREVIEW_HALO = look.PREVIEW_LINE, look.PREVIEW_HALO
RING_GAP = 4  # px: notes in a row closer than this touch for the ring
RING_MAX = 20000  # more ring pieces than this: none drawn (canvas items are slow)
LINE_TAGS = itertools.count()  # new canvas tag per shape's kept lines (keep_lines)


NO_CC = ()  # same empty value every time, so results worked out from it can be kept


def sorted_cc(ts, ks, vs, ss):
    """Joins CC event parts (ticks, kinds, values, sources) into one tick order; same-tick events keep their order."""
    if not ts:
        return [np.zeros(0, np.int64), np.zeros(0, np.uint8), np.zeros(0, np.int32), np.zeros(0, np.int32)]
    arrays = [np.concatenate(a) for a in (ts, ks, vs, ss)]
    if len(ts) > 1:
        order = np.argsort(arrays[0], kind="stable")
        arrays = [a[order] for a in arrays]
    return arrays


def file_kinds(codes):
    """CC codes (files/midi_index packing) -> kind numbers: controller, or 128 instrument, 129 bend, 130 pressure, 131
    key pressure."""
    hi = codes & 0xF0
    return np.where(hi == 0xB0, codes >> 8 & 127, np.select([hi == 0xC0, hi == 0xE0, hi == 0xD0], [128, 129, 130], 131))


def kind_number(kind):
    """cc_names kind -> file_kinds' number."""
    return kind[1] if isinstance(kind, tuple) else 128 + ("program", "bend", "pressure", "poly").index(kind)


def same_merged(items):
    """One tick's CC marks [(text, tip, end, (track, channel))] -> [(text, tip, end)]: the same text and end on several
    tracks or channels show once, with a count (user 2026-10-29)."""
    groups = {}
    for text, tip, end, where in items:
        groups.setdefault((text, end), {}).setdefault(where, tip)
    out = []
    for (text, end), got in groups.items():
        tracks = len({t for t, _ in got})
        if tracks > 1:
            n = f"{tracks:,}"
            out.append((tr("cc.on_tracks", text=text, n=n), tr("cc.tip_tracks", text=text, n=n), end))
        elif len(got) > 1:
            n = f"{len(got):,}"
            out.append((tr("cc.on_channels", text=text, n=n), tr("cc.tip_channels", text=text, n=n), end))
        else:
            out.append((text, next(iter(got.values())), end))
    return out
CUT_MARK = 12  # px each side of a sliced piece's cut end (draw_cut_marks)
FAINT_CUT = look.FAINT_CUT
MASK_DASH = (8, 4)  # dash pattern of a mask's line


def piece_runs(x0, y0, x1, y1):
    """Straight pieces (x0, y0, x1, y1 lists) -> runs of (piece, forward) joined end to end; each run is one line."""
    def spot(x, y):
        return round(x, 3), round(y, 3)
    at = {}
    for i in range(len(x0)):
        at.setdefault(spot(x0[i], y0[i]), []).append(i)
        at.setdefault(spot(x1[i], y1[i]), []).append(i)
    used = [False] * len(x0)

    def follow(i, fwd):
        """Chain pieces on from i's far end (fwd: walking from start to end)."""
        out = []
        while True:
            end = spot(x1[i], y1[i]) if fwd else spot(x0[i], y0[i])
            nxt = next((j for j in at[end] if not used[j]), None)
            if nxt is None:
                return out
            used[nxt] = True
            fwd = spot(x0[nxt], y0[nxt]) == end
            out.append((nxt, fwd))
            i = nxt
    runs = []
    for i in range(len(x0)):
        if not used[i]:
            used[i] = True
            ahead = follow(i, True)
            back = follow(i, False)
            runs.append([(j, not f) for j, f in reversed(back)] + [(i, True)] + ahead)
    return runs


def ring_parts(notes, gap, cols=None):
    """Outline round notes (start, end, key), gaps < gap ticks closed -> (sides, tops). sides = (tick, key0, key1,
    right); tops = (t0, t1, key, up 1 / bottom 0). cols: (starts, ends, keys) instead of notes."""
    s, e, k = ((np.asarray(c, np.int64) for c in cols) if cols is not None else
               (notes[:, i].astype(np.int64) for i in (0, 1, 2)))
    big = int(e.max()) + int(gap) + 2
    fast = loops()
    if fast:  # compiled loop: same runs, far faster on huge shapes
        s, e, k = (np.ascontiguousarray(v) for v in (s, e, k))
        rk, ra, rb = fast.ring_runs(s, e, k, key_sort(k, s), float(gap), big)
    else:
        order = np.lexsort((s, k))
        s, e = s[order] + k[order] * big, e[order] + k[order] * big
        reach = np.maximum.accumulate(e)
        new = np.ones(len(s), bool)
        new[1:] = s[1:] > reach[:-1] + gap
        first = np.flatnonzero(new)
        last = np.append(first[1:], len(s)) - 1
        rk = s[first] // big
        ra, rb = s[first] - rk * big, reach[last] - rk * big  # run key, start, end
    # one side per run end, joined over neighbouring keys at the same tick
    sides = []
    for t, right in ((ra, 0), (rb, 1)):
        o = np.lexsort((rk, t))
        tt, kk = t[o], rk[o]
        start = np.ones(len(tt), bool)
        start[1:] = (tt[1:] != tt[:-1]) | (kk[1:] != kk[:-1] + 1)
        f = np.flatnonzero(start)
        l = np.append(f[1:], len(tt)) - 1
        sides.append(np.column_stack([tt[f], kk[f], kk[l], np.full(len(f), right)]))
    # a row's runs minus the next row's, by sweep events (+1/-1 this row, +2/-2 the other)
    tops = []
    for up, dk in ((1, 1), (0, -1)):
        kk = np.concatenate([rk, rk, rk - dk, rk - dk])
        t = np.concatenate([ra, rb, ra, rb])
        v = np.concatenate([np.ones_like(ra), -np.ones_like(ra), np.full_like(ra, 2), np.full_like(ra, -2)])
        o = np.lexsort((t, kk))
        kk, t, v = kk[o], t[o], np.cumsum(v[o])
        on = np.flatnonzero((v[:-1] == 1) & (t[1:] > t[:-1]) & (kk[1:] == kk[:-1]))
        tops.append(np.column_stack([t[on], t[on + 1], kk[on], np.full(len(on), up)]))
    return np.concatenate(sides), np.concatenate(tops)


def ring_from(cols, gap):
    """ring_parts for notes that may reach below key 0 or before tick 0: shifted to start at 0, then shifted back."""
    s, e, k = (np.asarray(c, np.int64) for c in cols)
    ds, dk = min(0, int(s.min())), min(0, int(k.min()))
    if not ds and not dk:
        return ring_parts(None, gap, (s, e, k))
    sides, tops = ring_parts(None, gap, (s - ds, e - ds, k - dk))
    sides, tops = sides.copy(), tops.copy()
    sides[:, 0] += ds
    sides[:, 1:3] += dk
    tops[:, 0:2] += ds
    tops[:, 2] += dk
    return sides, tops


def ring_chains(xa, ya, xb, yb, up, extra):
    """Upright (up) / flat pieces (xa, ya)-(xb, yb) -> create_line coordinate lists, joined at shared or
    diagonal-neighbour ends; extra pushes each line's last point past its end."""
    ends = {}
    for i, (p, q) in enumerate(zip(zip(xa, ya), zip(xb, yb))):
        ends.setdefault(p, []).append(i)
        ends.setdefault(q, []).append(i)
    used = [False] * len(xa)

    def onward(at):  # unused piece ending here, or at a diagonal neighbour: (piece, its end)
        for dx, dy in ((0, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            p = (at[0] + dx, at[1] + dy)
            for j in ends.get(p, ()):
                if not used[j]:
                    return j, p
        return None, None

    def walk(i, at):  # [(piece, from, to)] along pieces from point at, while the next one continues on
        out = []
        while True:
            used[i] = True
            p, q = (xa[i], ya[i]), (xb[i], yb[i])
            nxt = q if at == p else p
            out.append((i, at, nxt))
            i, at = onward(nxt)
            if i is None:
                return out

    lines = []
    for i in range(len(xa)):
        if used[i]:
            continue
        p = (xa[i], ya[i])
        ahead = walk(i, p)
        j, at = onward(p)
        back = walk(j, at) if j is not None else []
        pts = []
        for _, a, b in reversed(back):
            pts += (b, a)
        for _, a, b in ahead:
            pts += (a, b)
        last, a, (lx, ly) = ahead[-1]
        # last piece's direction; a one-pixel piece takes its kind's direction
        dx, dy = (lx > a[0]) - (lx < a[0]), (ly > a[1]) - (ly < a[1])
        if (dx, dy) == (0, 0):
            dx, dy = (0, 1) if up[last] else (1, 0)
        pts[-1] = (lx + dx * extra, ly + dy * extra)
        pts = [pt for n, pt in enumerate(pts) if not n or pt != pts[n - 1]]
        lines.append([v for pt in pts for v in pt])
    return lines


NOTE_RGB = np.array([[colours.rgb(c) for c in pair] for pair in NOTE_COLORS], np.uint8)
# 16 colour groups for placed pictures' own colours (outline a darker shade); note_tables adds them
PICTURE_GROUP = len(NOTE_COLORS) // 32
# ghosts (notes a mask hides): one group per group above, faded to GHOST_FADE[0] % (0 = not drawn: mask_view)
GHOST_BASE = PICTURE_GROUP + 16
GHOST_FADE = [20]
# tracks behind the highlighted one: shades 0..30 per ghost group, faded to TRACK_FADE[0] % (track list's Faint box;
# user 2026-10-23)
TRACK_FADE = [25]
# notes kept past the keys / before beat 0 (App.off_drawn): groups mixed with the background, showing OFF_FADE[0] % of
# themselves (user 2026-11-08)
OFF_BASE = 2 * GHOST_BASE
OFF_FADE = [50]
# where wrapped notes land (App.wrapped_rows): faint copies at WRAP_SHARE of OFF_FADE, painted under the real notes
# (user 2026-11-08)
WRAP_BASE = 3 * GHOST_BASE
WRAP_SHARE = 0.6
# a landing note on a real note: red, drawn on top
CLASH_GROUP = 4 * GHOST_BASE
_tables = {}


def off_code(group, vel):
    """Colour number for a kept note past the edges: its group's see-through shade."""
    return (OFF_BASE + group) * 32 + np.clip(vel, 0, 127) // 4


def wrap_code(group, vel):
    """Colour number for a wrapped note's landing spot: its group's faint copy shade."""
    return (WRAP_BASE + group) * 32 + np.clip(vel, 0, 127) // 4


def wrap_fade():
    """How much of itself a landing note shows (0..1): WRAP_SHARE of the kept notes' opacity."""
    return max(0.01, OFF_FADE[0] / 100 * WRAP_SHARE)


def ghost_code(group, vel=-1):
    """Colour number of a ghost in this colour group (vel: -1 for a mask ghost, -2 - velocity for a track behind)."""
    shade = np.where(vel == -1, 31, np.minimum(30, (-np.asarray(vel) - 2) // 4))
    return (GHOST_BASE + group) * 32 + shade


def note_tables(pal):
    """pal ("RRGGBB" list or None) -> (colors, rgb) tables with the picture groups and all ghost groups added."""
    key = tuple(pal or ()), GHOST_FADE[0], TRACK_FADE[0], OFF_FADE[0], look.ROLL_BG
    got = _tables.get(key)
    if got is None:
        extra = []
        for k in range(16):
            h = pal[k] if pal and k < len(pal) else "C0C0C0"
            dark = colours.hex_of(int(c * 0.6) for c in colours.rgb_loose(h))
            extra += [("#" + h.lower(), dark)] * 32
        away, behind = 1 - GHOST_FADE[0] / 100, 1 - TRACK_FADE[0] / 100
        groups = NOTE_COLORS + extra
        extra += [(fade(f, a), fade(b, a)) for g in range(0, len(groups), 32)
                  for (f, b), a in zip(groups[g:g + 31] + [groups[g + 31]], [behind] * 31 + [away])]
        space, off = look.space_shade(look.ROLL_BG), 1 - OFF_FADE[0] / 100
        extra += [(colours.mix(f, space, off), colours.mix(b, space, off)) for f, b in groups]
        away = 1 - wrap_fade()
        extra += [(colours.mix(f, look.ROLL_BG, away), colours.mix(b, look.ROLL_BG, away)) for f, b in groups]
        extra += [(look.WRAP_CLASH_FILL, look.WRAP_CLASH)] * 32
        colors = NOTE_COLORS + extra
        rgb = np.concatenate([NOTE_RGB, np.array([[colours.rgb(c) for c in pair] for pair in extra], np.uint8)])
        got = _tables[key] = (colors, rgb)
        if len(_tables) > 20:
            _tables.pop(next(iter(_tables)))
    return got


SHORT_PATH = 32  # paths up to this many points go through short_screen_lines (plain Python: faster than NumPy for small
# ones)


def _pixel(v):
    """np.round(v) as a float, halves to even, -0.0 kept (as screen_lines does)"""
    r = float(round(v))
    return -0.0 if r == 0 and math.copysign(1.0, v) < 0 else r


def short_screen_lines(pts, ax, bx, ay, by, view):
    """screen_lines for a short [[beat, pitch]] list, one point at a time; same output."""
    x0, y0, x1, y1 = view
    xs, ys = [b * ax + bx for b, _ in pts], [p * ay + by for _, p in pts]
    out, n, k = [], len(pts), 0
    while k < n - 1:
        xa, xb, ya, yb = xs[k], xs[k + 1], ys[k], ys[k + 1]
        if (xa < x0 and xb < x0) or (xa > x1 and xb > x1) or (ya < y0 and yb < y0) or (ya > y1 and yb > y1):
            k += 1
            continue
        first = k  # a piece: segments first..k on screen, points first..k+1
        while k + 1 < n - 1:
            xa, xb, ya, yb = xs[k + 1], xs[k + 2], ys[k + 1], ys[k + 2]
            if (xa < x0 and xb < x0) or (xa > x1 and xb > x1) or (ya < y0 and yb < y0) or (ya > y1 and yb > y1):
                break
            k += 1
        idx = range(first, k + 2)
        k += 1
        keep, run = [], []
        for i in idx:  # each pixel column's run: first, lowest, highest and last point
            if run and math.trunc(xs[i]) != math.trunc(xs[run[0]]):
                keep.append(run)
                run = []
            run.append(i)
        keep.append(run)
        kept = []
        for run in keep:
            lo = min(run, key=lambda i: (ys[i], i))
            hi = min(run, key=lambda i: (-ys[i], i))
            kept += sorted({run[0], lo, hi, run[-1]})
        far = any(xs[i] < -999 or xs[i] > 30999 or ys[i] < -999 or ys[i] > 30999 for i in kept)
        coords, last = [], None
        for m, i in enumerate(kept):
            rx, ry = ((v if far or abs(abs(v - math.trunc(v)) - 0.5) < 1e-6 else _pixel(v)) for v in (xs[i], ys[i]))
            if last == (rx, ry) and m < len(kept) - 1:
                continue
            coords += (rx, ry)
            last = (rx, ry)
        if len(kept) >= 2:
            out.append((coords, len(kept)))
    return out


def screen_lines(path, ax, bx, ay, by, view):
    """(beat, pitch) path -> screen coordinate lists for create_line (x = beat * ax + bx, y = pitch * ay + by),
    off-screen parts cut out, repeated pixels dropped. Half-pixel points, and whole pieces reaching outside -1000..31000
    px, stay exact: the canvas rounds those itself. Returns [(coords, points before repeats dropped)]."""
    x0, y0, x1, y1 = view
    pts = np.asarray(path, float).reshape(-1, 2)
    if len(pts) <= SHORT_PATH:
        return short_screen_lines(pts.tolist(), ax, bx, ay, by, view)
    x, y = pts[:, 0] * ax + bx, pts[:, 1] * ay + by
    xa, xb, ya, yb = x[:-1], x[1:], y[:-1], y[1:]
    on = ~(((xa < x0) & (xb < x0)) | ((xa > x1) & (xb > x1)) | ((ya < y0) & (yb < y0)) | ((ya > y1) & (yb > y1)))
    # pieces: runs of on-screen segments (segment k: points k to k + 1)
    edge = np.diff(np.concatenate([[False], on, [False]]).astype(np.int8))
    first, last = np.nonzero(edge == 1)[0], np.nonzero(edge == -1)[0]
    if not len(first):
        return []
    size = last - first + 1
    idx = np.repeat(first, size) + np.arange(int(size.sum())) - np.repeat(np.cumsum(size) - size, size)
    piece = np.repeat(np.arange(len(first)), size)
    x, y = x[idx], y[idx]
    col = np.trunc(x)
    new = np.ones(len(idx), bool)
    new[1:] = (piece[1:] != piece[:-1]) | (col[1:] != col[:-1])
    at = np.nonzero(new)[0]  # each pixel column's run of points
    group = np.cumsum(new) - 1
    n = np.arange(len(idx))
    keep = np.zeros(len(idx), bool)
    keep[at] = True
    keep[np.append(at[1:], len(idx)) - 1] = True
    for pick in (np.minimum, np.maximum):  # first lowest and first highest point of each run
        best = pick.reduceat(y, at)
        keep[np.minimum.reduceat(np.where(y == best[group], n, len(idx)), at)] = True
    x, y, piece = x[keep], y[keep], piece[keep]
    sizes = np.bincount(piece, minlength=len(first))
    far = np.bincount(piece, (x < -999) | (x > 30999) | (y < -999) | (y > 30999), len(first))[piece] > 0
    rx, ry = (np.where(far | (np.abs(np.abs(v - np.trunc(v)) - 0.5) < 1e-6), v, np.round(v)) for v in (x, y))
    same = np.zeros(len(rx), bool)
    same[1:] = (rx[1:] == rx[:-1]) & (ry[1:] == ry[:-1]) & (piece[1:] == piece[:-1])
    same[np.cumsum(sizes) - 1] = False  # a piece's last point stays: at least 2 points per piece
    counts = np.bincount(piece[~same], minlength=len(first)) * 2
    coords = np.column_stack([rx, ry])[~same].ravel().tolist()
    out, k = [], 0
    for c, size in zip(counts.tolist(), sizes.tolist()):
        if size >= 2:
            out.append((coords[k:k + c], size))
        k += c
    return out


def cover_next(s, e, key, group):
    """Each note's next painted note on its key in its group -> (start, end); -1 end = none."""
    n = len(s)
    nxt_s, nxt_e = np.zeros(n, np.int64), np.full(n, -1, np.int64)
    if n > 1:
        order = np.lexsort((np.arange(n), key, group))
        same = (group[order][1:] == group[order][:-1]) & (key[order][1:] == key[order][:-1])
        a, b = order[:-1][same], order[1:][same]
        nxt_s[a], nxt_e[a] = s[b], e[b]
    return nxt_s, nxt_e


NO_END = 1 << 30  # added to a note's colour number when covered_ends cut its end short (not a real end)


def row_overlap(rects):
    """True if two notes on one key row overlap on screen (their ends then need the picture to be shaded; user
    2026-10-25)."""
    x0, y0, x1 = rects[0], rects[1], rects[2]
    if len(x0) < 2:
        return False
    o = np.lexsort((x0, y0))
    return bool(((y0[o][1:] == y0[o][:-1]) & (x0[o][1:] <= x1[o][:-1])).any())


def covered_ends(e, nxt, room):
    """Ends to paint: a note covered to its end by the next on its key is painted only room ticks past that next start
    (same pixels, less work)."""
    nxt_s, nxt_e = nxt
    return np.where(nxt_e >= e, np.minimum(e, nxt_s + room), e)


STACK_MODES = ("track", "loud", "shape")  # Settings -> Look "Stacked notes" choices; first = default (user 2026-10-31).


def stack_rule(app):
    """Stacked notes rule -> (mode, list_order's parts). Mode: track (later track on top), loud (louder on top), shape
    (later shape on top). Selected shapes always on top; faint tracks under all."""
    var = getattr(app, "stack_order", None)
    mode = var.get() if var is not None else STACK_MODES[0]
    return (mode if mode in STACK_MODES else STACK_MODES[0],) + list_order(app)


def list_order(app):
    """App's track list order -> (own, files, emptied), as track_ranks takes it."""
    own = tuple((t["id"], t["after"], t.get("file")) for t in getattr(app, "own_tracks", None) or ())
    rows = getattr(app, "file_rows", None)
    return own, tuple(rows()) if rows else (), tuple(sorted(getattr(app, "cut_emptied", ()) or ()))


def track_ranks(slots, own, files=(), emptied=()):
    """Each note's track place and the place count, from slots. own: your tracks' (id, after[, file]); files: a loaded
    MIDI's track numbers; emptied: automatic tracks counted as having notes."""
    from files.own_tracks import FILE0, full_plan, key_track
    from notes.engine import OWN0
    slots = np.asarray(slots, np.int64)
    auto = slots < OWN0
    autos = int(slots[auto].max()) + 1 if auto.any() else 0
    autos = max([autos] + [int(s) + 1 for s in emptied])
    filled = np.flatnonzero(np.bincount(slots[auto], minlength=autos)) if autos else np.zeros(0, np.int64)
    if len(emptied):
        filled = np.union1d(filled, np.asarray(sorted(emptied), np.int64))
    ids = np.unique((slots[~auto] - OWN0) >> 4) if not auto.all() else np.zeros(0, np.int64)
    mine = [dict({"id": t[0], "after": t[1]}, **({"file": t[2]} if len(t) > 2 and t[2] is not None else {}))
            for t in own]
    rows = full_plan(list(files), range(autos), mine, filled)
    at_auto, at_own = np.zeros(autos, np.int64), {}
    for k, r in enumerate(rows):
        if isinstance(r, dict):
            at_own.setdefault(r["id"], k)
        elif r < 0:  # a loaded MIDI's track: shapes drawn into it get id FILE0 + its number
            at_own.setdefault(FILE0 + key_track(-1 - r), k)
        else:
            at_auto[r] = k
    out = np.empty(len(slots), np.int64)
    out[auto] = at_auto[slots[auto]]
    if len(ids):
        place = np.array([at_own.get(int(i), len(rows) + j) for j, i in enumerate(ids)], np.int64)
        out[~auto] = place[np.searchsorted(ids, (slots[~auto] - OWN0) >> 4)]
    return out, len(rows) + len(ids)


def stack_keys(notes, sels, back, rule, also=None):
    """Each note's painting key from stack_rule (bigger = painted later) -> (keys, first selected key). also: slots of
    off-screen notes, counted for track places too (the compiled painter counts every note, or places shift while
    scrolling)."""
    owner = notes[:, 5]
    group = np.ones(len(notes), np.int64)  # 0 = faint tracks behind, 1 = the rest, 2 = selected
    if sels:
        group[np.isin(owner, list(sels))] = 2
    if back is not None:
        group[(owner == back) & (group == 1)] = 0
    mode = rule[0]
    if mode == "shape":
        span = int(owner.max()) + 1 if len(owner) else 1
        return group * span + owner, 2 * span
    if also is not None and len(notes):
        slots = np.union1d(np.unique(notes[:, 4]), also)
        at, span = track_ranks(slots, *rule[1:])
        place = at[np.searchsorted(slots, notes[:, 4])]
    else:
        place, span = track_ranks(notes[:, 4], *rule[1:])
    if mode == "loud":  # -1 = mask ghost (quietest); -2 - velocity = faint track note
        v = notes[:, 3]
        v = np.where(v <= -2, -2 - v, np.clip(v, 0, 127))
        place = v * span + place
        span *= 128
    return group * span + place, 2 * span


def painting_order(fast, rendered, start, sels, pics, keys, use10, back=None, rule=(STACK_MODES[0], ())):
    """Paint order of the notes as (order, count of paint ranks below the selected shapes'), or None when a note is out
    of range. Touches no Tk: also runs in a background thread."""
    if not (len(rendered) and rendered[:, 2].min() >= 0 and rendered[:, 2].max() < keys and rendered[:, 5].min() >= 0):
        return None
    key, sel_from = stack_keys(rendered, sels, back, rule)
    used = np.zeros(int(key.max()) + 1, bool)  # keys become ranks 0, 1, 2 ... in order
    used[key] = True
    rank = np.cumsum(used) - 1
    others = int(used[:sel_from].sum())
    made = fast.paint_order(np.ascontiguousarray(rendered, np.int64), start, rank[key], int(used.sum()),
                            pics if pics.any() else np.zeros(0, bool), slot_colours(use10), PICTURE_GROUP, GHOST_BASE)
    return made, others


LONG_SAMPLE = 65536
LONG_SHARE = 1024  # 1 in this many notes counts as long
LONG_MOST = 256  # more long notes than 1 in this many: skip, none kept
LONG_PART = 1 << 22


def long_notes(s, e):
    """(places of the much longer notes, the length the other notes stay within) or (none, 0) when not worth it."""
    n = len(s)
    none = (np.zeros(0, np.int64), 0)
    if n < LONG_SHARE:
        return none
    step = max(1, n // LONG_SAMPLE)
    sample = e[::step] - s[::step]
    at = len(sample) - 1 - len(sample) // LONG_SHARE
    limit = int(np.partition(sample, at)[at])
    places = []
    for a in range(0, n, LONG_PART):
        got = np.flatnonzero(e[a:a + LONG_PART] - s[a:a + LONG_PART] > limit)
        places.append(got + a)
        if sum(map(len, places)) > n // LONG_MOST:
            return none
    places = np.concatenate(places).astype(np.int64)
    return (places, limit) if len(places) else none


def tempo_tip(t):
    """One tip line for a ruler tempo mark, made only for the marks drawn."""
    kind = t[0]
    if kind == "step":
        return f"{bpm_text(t[1])} → {bpm_text(t[2])} BPM"
    if kind == "catch":
        return tr("tempo.mark_catch", bpm=bpm_text(t[1])) if t[1] is not None else tr("tempo.not_possible")
    if kind == "kept":
        return tr("tempo.mark_kept", bpm=bpm_text(t[1]))
    heard = tr("tempo.mark_heard") + " " if t[1] else ""
    if kind == "stairs":
        _, _, n, before, way, then = t
        return heard + trn("tempo.mark_steps", n, bpm=f"{bpm_text(before)} {way} {bpm_text(then)}", n=f"{n:,}")
    _, _, before, at, then = t
    full = [f"{bpm_text(before)} → {bpm_text(at)}"] if before is not None else []
    if then is not None:
        way = "↗" if then > at else "↘"
        full.append(f"{bpm_text(at)} {way} {bpm_text(then)}" if not full else f"{way} {bpm_text(then)}")
    return heard + (" ".join(full) or bpm_text(at)) + " BPM"


def _first_of(m):
    return m[0]


class TipRange:
    """Tip lines of marks lo..hi-1 of a big plain ruler line, made only when read."""

    def __init__(self, cols, lo, hi):
        self.cols, self.lo, self.hi = cols, lo, hi

    def __len__(self):
        return self.hi - self.lo

    def __getitem__(self, i):
        if isinstance(i, slice):
            a, b, st = i.indices(self.hi - self.lo)
            return [self[k] for k in range(a, b, st)]
        k = self.lo + (i if i >= 0 else i + self.hi - self.lo)
        return ("point", False, self.cols["bm_l"][k], self.cols["at_l"][k], None)

    def __iter__(self):
        return (self[k] for k in range(len(self)))


def shown_from_cols(cols, sx, s, measure):
    """tempo_shown for a big plain ruler line: the entries [x, text, tips, colour, right, ux, tail], visiting only the
    marks shown."""
    x = cols["beat"] * sx
    if "moved" not in cols:  # cached once per line
        before, at = cols["before"], cols["at"]
        with np.errstate(invalid="ignore"):
            cols["moved"] = ~np.isnan(before) & (np.abs(before - at) > 1e-6 * at)
        cols["moved_l"] = cols["moved"].tolist()
        cols["bm_l"] = [v if m else None for v, m in zip(before.tolist(), cols["moved_l"])]
        cols["at_l"] = at.tolist()
    moved_l, x_l = cols["moved_l"], x.tolist()
    rt, n = look.RULER_TEMPO, len(x_l)
    shown, end, i = [], -math.inf, 0
    while i < n:
        xi, lo = x_l[i], i
        if shown and xi < end:
            if shown[-1][1]:  # inside the text before's room: joins its tip, all of them at once
                j = max(int(np.searchsorted(x, end, "left")), i + 1)
                shown[-1][2].hi = j
                i = j
                continue
            lo = shown.pop()[2].lo  # last one has no text: this mark, saying more, takes its place
        text = mark_text(("P", cols["bm_l"][i], cols["at_l"][i], None, None))[0] if moved_l[i] else ""
        right = xi + 3 * s + measure(text) if text else xi
        shown.append([xi, text, TipRange(cols, lo, i + 1), rt, right, None, None])
        end = right + 4 * s if text else xi + 2 * s
        i += 1
    return shown


def _written(m):
    """Lazy tempo_layout mark -> the same mark with text and tips written out."""
    x, text, tips, colour, ux, _ = m
    text, tail = mark_text(text) if isinstance(text, tuple) else (text, None)
    return x, text, [tempo_tip(t) for t in tips], colour, ux, tail


def mark_text(mk):
    """Lazy tempo mark -> (text, where its purple part starts, or None). Forms: ("S", before, way, then, heard) or ("P",
    before or None, at, then or None, heard); heard: BPM in purple brackets, or None."""
    kind, before, b, c, h = mk
    if kind == "S":
        text = f"{short_bpm(before)} {b} {short_bpm(c)}"
    else:
        short = []
        if before is not None:
            short.append(f"{short_bpm(before)} → {short_bpm(b)}")
        if c is not None:
            way = "↗" if c > b else "↘"
            short.append(f"{short_bpm(b)} {way} {short_bpm(c)}" if not short else f"{way} {short_bpm(c)}")
        text = " ".join(short)
    if h is None:
        return text, None
    return (f"{text} ({short_bpm(h)})", len(text) + 1) if text else (f"({short_bpm(h)})", 0)


class RollDrawing:
    """Mixed into PianoRoll."""

    def request_redraw(self, delay=None):
        """Redraw when idle, or not before delay ms (drawing freehand: the mouse keeps being read)."""
        if delay:
            if not self._redraw_pending and not self._late_redraw:
                self._late_redraw = self.after(delay, self._redraw_late)
            return
        if self._late_redraw:
            self.after_cancel(self._late_redraw)
            self._late_redraw = None
        if not self._redraw_pending:
            self._redraw_pending = True
            self.after_idle(self.redraw)
        for name in ("vel", "tempo_pane"):
            pane = getattr(self.app, name, None)
            if pane:
                pane.request_redraw()

    def _redraw_late(self):
        self._late_redraw = None
        self.request_redraw()

    def draft_moved(self):
        """The shape being drawn moved: redraw; when its notes are slow, only its lines follow the mouse until it
        rests."""
        if self._draft_rest:
            self.after_cancel(self._draft_rest)
            self._draft_rest = None
        self.draft_moving = self._draft_time + self.paint_time > 0.15  # same rule as other drags
        if self.draft_moving:
            self._draft_rest = self.after(250, self._draft_rested)
        self.request_redraw()

    def _draft_rested(self):
        self._draft_rest = None
        self.draft_moving = False
        self.request_redraw()
        if self.draft and self.draft["kind"] == "custom":
            self.after_idle(self.show_draft)  # shows its note count

    def draft_notes(self):
        """Notes of the shape being drawn (made once per spot), or None when too many to preview or still moving."""
        d, app = self.draft, self.app
        if not d or self.draft_moving:
            return None
        key = (shape_key(d), app.ppq, app.keys)  # same key as app.notes_tracks
        if not self._draft_made or self._draft_made[0] != key:
            # timed too: for a filled shape the count does most of the work
            started = time.perf_counter()
            n = (custom_note_count(d, app.ppq) if d["kind"] == "custom" else
                 funnel_note_count(d, app.ppq) if d["kind"] == "funnel" else None)
            made = None if (n or 0) > PREVIEW_LIMIT else shape_notes_tracks(d, app.ppq, app.keys)
            self._draft_made = (key, made, n)
            self._draft_time = time.perf_counter() - started
        made = self._draft_made[1]
        return None if made is None else made[0]

    def draft_count(self):
        """Notes the shape being drawn makes, or None while still unknown or moving."""
        if self.draft_moving:
            return None
        notes = self.draft_notes()
        if not self._draft_made:
            return None
        n = self._draft_made[2]
        return len(notes) if n is None and notes is not None else n

    def show_draft(self, text=None):
        """Status line while placing: the text (None: last text) and the note count once known."""
        text = self._draft_text = self._draft_text if text is None else text
        n = self.draft_count() if self.draft else None
        self.app.show_position(text if n is None else tr("pianoroll.new_shape_notes", text=text,
                                                                   notes=trn("n.notes", n, n=n)))

    def keep_draft(self):
        """Drawn shape is added: hand its made notes to the app's cache."""
        app = self.app
        if (self.draft and self._draft_made and self._draft_made[1] is not None
                and self._draft_made[0] == (shape_key(self.draft), app.ppq, app.keys)):
            app._notes_cache[self._draft_made[0]] = self._draft_made[1]
            app._key_took[self._draft_made[0]] = self._draft_time
        self._draft_made = None

    @stale_ok  # stale_ok: redraw on the notes on screen while others are made in the background (notes_wait.py).
    def redraw(self):
        with same_shapes():  # each shape's lines looked up once per redraw
            self._raise_later = True  # raise_on_top runs once, at the end
            self._redrawing = True  # liquify_under_frame: the redraw's own lowering does it
            try:
                self.redraw_all()
            finally:
                self._raise_later = self._redrawing = False
        recheck_pointer(self, self.recheck_pointer)  # what's under a resting mouse may have changed

    def redraw_all(self):
        self._redraw_pending = False
        for bar in self.bars:
            bar.refresh()
        # Grid, keyboard, ruler, play line, shape lines (keep_lines) and the notes' picture stay when nothing they show
        # changed: remaking them makes Tk repaint the whole piano roll.
        self.delete("!(grid||frame||playhead||kept||notespic)")
        self._pic_placed = False
        w, h = self.winfo_width(), self.winfo_height()
        if self.sx is None or w < 50:
            self.delete("all")
            self._grid_key = self._frame_key = self._kb_key = None
            self._lines = {}
            self._pic_items = None
            return
        # keyboard and ruler kept apart: a sideways scroll redraws only the ruler
        picks = self.app.gliss_picks()
        kb_key = (h, self.kb_w, self.ruler_h, self.sy, self.view_top, self.scale, self.app.keys, self.app.edo(),
                  getattr(self, "room_keys", lambda: 0)(), None if picks is None else frozenset(picks), self.held_key)
        frame_key = (w, self.kb_w, self.ruler_h, self.sx, self.view_t, self.scale, json.dumps(sigs_of(self.app.tempo)),
                     json.dumps(self.app.tempo.get("keysigs")), self.track_mark())
        if kb_key != self._kb_key:
            self.delete("kbd", "playhead")
            self._kb_key = None
        if frame_key != self._frame_key:
            self.delete("ruler", "playhead")
            self._frame_key = None
        app = self.app
        rows, cols = self.grid_parts(w, h)
        # Nothing here changed: the picture is shown again as it is, not painted again.
        # The loaded notes a kept box outlines come in later on a thread; the box is part of the picture key (user
        # 2026-10-26).
        from window.load_extract import box_notes  # late import: that module imports this file
        ring = box_notes(app)
        boxed = getattr(app, "_box_notes", None) if ring is not None else None
        carried = self.carried()
        if carried is not None and carried[:2] == (0, 0) and carried[2] is False and not (
                self.drag and self.drag[0] == "move"):
            carried = None  # Made in the background and nothing moved: keep the picture on screen, ring and all (user
            # 2026-11-18: 60-110 ms a rebuild on huge shapes).
        # The notes made in the background after an edit: selected shapes' notes left out and carried on top as a
        # see-through picture.
        self._hide_sels = carried is not None and not (self.drag and self.drag[0] == "move")
        if hasattr(app, "wrapped_rows"):
            app.wrapped_rows()  # worked out first: wrap_version is in the key below
        fixed = (frozenset(app.sels), self.sx, self.sy, self.kb_w, self.ruler_h, w, h,
                 self.loaded_mark(), boxed and (boxed["key"], id(boxed["cols"])),
                 getattr(app, "off_version", 0), OFF_FADE[0],  # notes kept past the edges
                 getattr(app, "wrap_version", 0),  # where wrapped notes land (Show wrapped notes)
                 getattr(app, "export_held", False),  # W held: what the export gets
                 stack_rule(app)[0],  # Stacked notes changed in Settings: painted again at once.
                 self._hide_sels)
        pic = (app.drawn, (fixed, self.view_t, self.view_top, tuple(rows), tuple(cols), self.hidden_shade()))
        # a shape being drawn: its notes are in the picture unless only its lines show
        drafted = self.draft_notes() is not None
        if not drafted:
            self._draft_base = None
        old =None if drafted or not app.show_notes.get() or self._tiles is None else self._note_pic
        if self._exact:
            self.after_cancel(self._exact)
            self._exact = None
        moved = self.pan_pixels(old, pic, w, h)
        last, self._last_pic = self._last_pic, pic  # only the view moved: scrolling
        scrolled = last is not None and last[0] is pic[0] and last[1][0] == pic[1][0] and last[1][1:3] != pic[1][1:3]
        if carried is None:
            self._carry = self._carry_view = self._rough = None
            if not (self.drag and self.drag[0] == "move"):  # after a rest the same picture goes on
                self._carry_pic = None
        # drag called off: notes catch up; a held knob isn't a drag
        if (app.notes_late and not (self.drag or app.scrubbing) and not app._late_notes and not app._bg_notes
                and not getattr(self, "grid_job", None)):  # not while a resize snap is worked out (grid_soon)
            app.notes_rested()
        if carried is not None and not self._hide_sels and w > self.kb_w and h > self.ruler_h:
            self.paint_carried(w, h, rows, cols, fixed, *carried)
            self._note_pic = None
        elif old is not None and getattr(self, "_size_hold", False):
            # Edge dragged while notes are slow: the picture stays; bigger = only the new strips painted (user
            # 2026-12-19: blank white until then). Key not updated, so the rest redraw paints it.
            grown = self.grow_image(w, h, rows, cols, old, pic)
            if grown:
                self._note_pic = grown
                self._exact = self.after(300, self.paint_exact)  # whole picture once it rests, as after panning
            else:
                self.place_tiles(int(self.kb_w), int(self.ruler_h))
        elif old is not None and old[0] is pic[0] and old[1] == pic[1]:
            self.place_tiles(int(self.kb_w), int(self.ruler_h))
        elif (old is not None and old[0] is pic[0] and old[1][:3] == pic[1][:3] and old[1][4:] == pic[1][4:]
              and self.repaint_rows(w, h, rows, cols, old[1][3])):
            self._note_pic = pic
        elif moved:
            # view moved by whole pixels: move the picture, paint only the new edge.
            # pixels can round the other way: paint it whole once the view rests.
            self.shift_image(w, h, rows, cols, *moved)
            self._note_pic = pic
            self._exact = self.after(300, self.paint_exact)
        else:
            started = time.perf_counter()
            if drafted and app.show_notes.get() and self.paint_drafted(w, h, rows, cols):
                self._note_pic = None
            else:
                rects = self.note_rects(w, h) if app.show_notes.get() else None
                if rects is not None and (len(rects[0]) > w * h // 2000 or self._panning or scrolled
                                          or app.loaded is not None
                                          or ((rects[0] == rects[2]) | (rects[1] == rects[3])).any()
                                          or (self.hidden_shade() and row_overlap(rects))):
                    # Many notes: one picture (canvas items are slow): always when panning or scrolling, for 1 px notes
                    # (user), and for notes overlapping on a row (shades).
                    self.paint_image(w, h, rows, cols, rects)
                    self._note_pic = None if drafted else pic
                else:
                    self._tiles = self._note_pic = self._img = None
                    self.keep_grid(w, h, rows, cols)
                    colors = note_tables(app.picture_pal)[0]
                    for x0, y0, x1, y1, color in zip(*(v.tolist() for v in rects or ())):
                        fill, edge = colors[color & (NO_END - 1)]
                        self.create_rectangle(x0, y0, x1, y1, fill=fill, outline=edge)
            self.paint_time = time.perf_counter() - started
        if self._hide_sels and not carried[2] and w > self.kb_w and h > self.ruler_h:
            self.carried_pic(w, h, fixed, carried[0], carried[1])
        elif self._hide_sels and carried[2] == "stretch" and w > self.kb_w and h > self.ruler_h:
            self.stretched_pic(w, h)
        if not self._pic_placed and self.__dict__.get("_pic_items") is not None:
            self.delete("notespic")
            self._pic_items = None
        if self._tiles is not None and self._grid_key:  # the grid is in the notes' picture
            self.delete("grid")
            self._grid_key = None
        if carried is None:  # no ring while shapes are dragged
            self.draw_ring(w, h)
            self.draw_edge_preview(w, h)
        # Shape lines stay while they'd be drawn the same (keep_lines): remaking all of them cost ~77 ms a drag step at
        # 200 shapes.
        # the notes' picture stays at the bottom and never moves: Tk paints a moved item again
        self.addtag_withtag("under", "!(grid||frame||playhead||kept||notespic)")
        lines = self.__dict__.get("_lines")
        if lines is None:  # none known: delete any left from before
            self.delete("kept")
            lines = {}
        self._lines, order = {}, []
        if not (getattr(self, "_size_hold", False) and self.__dict__.get("_lines_wh")):
            self._lines_wh = (w, h)  # lines keep the size before while resized_held, like the notes
        at = (self.sx, self.sy, self.view_t, self.view_top, self.kb_w, self.ruler_h, *self._lines_wh)

        def keep(key, sh, draw):
            order.append(self.keep_lines(lines, (key, at, "notes" in sh, sh.get("fill"), bool(sh.get("text"))),
                                         cached_arrays(sh), draw))

        def path(sh, *how, dash=None):
            keep(("path", i) + how + (dash,), sh, lambda tags: self.draw_path(sh, *how, dash=dash, tags=tags))

        # a shape with tumours or a pattern: its original path, faint and dashed under it
        hidden = app.hidden_shapes - app.sels  # Hidden tracks show no lines either (user 2026-10-23).
        for i, sh in enumerate(app.shapes):
            if i in hidden:
                continue
            if ((sh.get("pattern") or sh.get("shape") or any(tm["on"] for tm in all_tumours(sh)))
                    and (i in app.sels or app.show_lines.get())):
                path(dict(sh, tumour=None, tumours=None, pattern=None, shape=None),
                     look.ORIGIN_PICKED if i in app.sels else look.ORIGIN, 1, dash=(6, 4))
            if sh["kind"] in ("funnel", "custom") and (i in app.sels or app.show_lines.get()):  # origin paths of its
            # curves and strokes
                keep(("origins", i, look.ORIGIN_PICKED if i in app.sels else look.ORIGIN), sh,
                     lambda tags, i=i, sh=sh: self.draw_origins(sh, i in app.sels, tags))
        covered = app.mask_covered
        units = mask_units(app.shapes)

        def mask_colour(i, picked):  # A group's own colour (user); ungrouped: the plain mask colour.
            u = unit_of(units, i)
            if len(u) > 1:
                return look.MASK_GROUPS[app.shapes[i]["mask"].get("colour", 0) % len(look.MASK_GROUPS)][picked]
            return look.MASK_LINE_PICKED if picked else look.MASK_LINE

        # Holes worked out with a selected mask (mask.worked_units): picked colour (user 2026-10-16).
        partners = {i for u in (mask_joined() if app.mask_preview.get() else ()) if set(u) & set(app.sels)
                    for i in u if i < len(app.shapes) and app.shapes[i].get("mask")}
        for i, sh in enumerate(app.shapes):  # Thickness from Settings > Look; a selected shape one pixel more.
            if i in app.sels or i in hidden:
                continue
            if sh.get("mask"):  # Masks are always shown, dashed, so they aren't forgotten (mask.py).
                path(sh, mask_colour(i, i in partners), look.LINES + (i in partners), dash=MASK_DASH)
            elif app.show_lines.get():
                path(sh, look.MASKED_LINE if i in covered else look.SHAPE_LINE, look.LINES)
        for i in app.sels:
            sh = app.shapes[i]
            if sh.get("mask"):  # Selected mask: two pixels more (user).
                path(sh, mask_colour(i, True), look.LINES + 2, dash=MASK_DASH)
            else:
                path(sh, look.SHAPE_LINE_PICKED, look.LINES + 1)
        gone = [item for _, _, items in lines.values() for item in items]  # Lines no longer drawn: delete.
        if gone:  # By item number: a tag search looks through every item.
            self.delete(*gone)
        self.stack_lines(order)
        self.draw_even_landing()
        for i in app.sels:
            if i < len(app.shapes) and "picture" in app.shapes[i]:
                self.draw_picture_label(app.shapes[i])
        self.draw_making_label(w, h)
        self.draw_cut_marks()
        sel = self.point_shape()
        if sel and app.parts:
            self.draw_parts()
        if sel and sel["kind"] == "custom":
            self.draw_picked_stroke(sel)
        if sel:
            if sel["kind"] == "custom" and app.tool.get() != "text":
                self.draw_custom_box(sel)
            self.draw_handles(sel)  # on top: a stroke's point beats the box's squares
            if sel["kind"] == "gliss":
                self.draw_gliss(sel)  # thickness handle and outermost copy (roll_gliss)
        if self.draft:
            self.draw_path(self.draft, look.DRAFT_LINE, look.LINES + 1)
            self.draw_draft_points()
        self.draw_hz_start()
        self.draw_wrap_boxes(w, h)
        self.draw_above_marks()
        self.draw_select_box()
        self.draw_slice()
        self.draw_lasso()
        self.draw_copy_path()
        self.draw_centre_dots()
        self.draw_liquify_mask()
        self.draw_warp_grid(in_redraw=True)
        self.draw_liquify_brush()
        self.draw_pen_circle()
        self.draw_melody_lit()
        self.draw_sustain_stops()
        if self._kb_key is None or self._frame_key is None:
            if self._kb_key is None:
                self.draw_keyboard(h)
                self._kb_key = kb_key
            if self._frame_key is None:
                self.draw_ruler(w)
                self._frame_key = frame_key
            elif self.find_withtag("ruler"):  # keys redrawn alone: under the kept ruler
                self.tag_lower("kbd", "ruler")
            self.addtag_withtag("made", "!(grid||frame||playhead||kept||notespic)")
            self.tag_lower("made", "frame")
            self.dtag("made")
            self.draw_playhead()
        else:  # made now goes under the kept keyboard and ruler
            self.addtag_withtag("made", "!(grid||frame||playhead||kept||notespic)")
            self.tag_lower("made", "frame")
            self.dtag("made")
            self.draw_playhead(keep=True)
        if self._line_order:  # notes' picture and ring: under the kept shape lines
            self.tag_lower("under", "kept")
        self.dtag("under")
        # rulerpick and ccmark over the ruler; trackmark over the corner's patch.
        self._raise_later = False
        self.raise_on_top("rulerpick", "tempomark", "ccmark", "trackmark", "playhead")
        if self.typing:
            self.show_caret()

    def keep_grid(self, w, h, rows, cols):
        """Grid as canvas items, kept while the grid is the same."""
        grid_key = (w, h, self.kb_w, self.ruler_h, tuple(rows), tuple(cols), getattr(self, "dark_x", None))
        if grid_key != self._grid_key:
            self.delete("grid")
            self.draw_grid(w, h, rows, cols)
            self.tag_lower("grid")  # under the kept keyboard and ruler
            self._grid_key = grid_key

    def draw_picture_label(self, sh):
        """Name, keys and colours above a selected picture's top left corner (only while selected, user)."""
        (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
        xs = [self.t2x(b) for b in (b0, b1, b2, b1 + b2 - b0)]
        ys = [self.p2y(p) for p in (p0, p1, p2, p1 + p2 - p0)]
        p = sh["picture"]
        keys, colours = p["grid"][1], len(p["set"].get("pal", ()))
        text = tr("image.label", name=sh.get("name") or "?", keys=trn("n.keys", keys, n=keys),
                  colours=trn("n.colours", colours, n=colours))
        x, y = min(xs), min(ys) - 4
        t = self.create_text(x + 5, y - 9, text=text, anchor="w", font=look.font(9, family=look.TK))
        bx = self.bbox(t)
        if bx:
            # Kept inside the piano roll, not under the ruler or keyboard (user).
            dx = max(0, self.kb_w + 8 - bx[0])
            dy = max(0, self.ruler_h + 4 - bx[1])
            if dx or dy:
                self.move(t, dx, dy)
                bx = (bx[0] + dx, bx[1] + dy, bx[2] + dx, bx[3] + dy)
            r = self.create_rectangle(bx[0] - 4, bx[1] - 2, bx[2] + 4, bx[3] + 2, fill=look.LABEL_BG, outline=look.LABEL_EDGE)
            self.tag_lower(r, t)

    def draw_making_label(self, w, h):
        """Small "Making notes" box above the shapes being made, after MAKING_SHOW_S; none found: top left corner (user
        2026-11-17)."""
        app = self.app
        since = getattr(app, "_bg_since", None)
        if not app._bg_notes or since is None or time.perf_counter() - since < MAKING_SHOW_S:
            return
        left, top = self.kb_w + 8, self.ruler_h + 4
        t = self.create_text(0, 0, text=tr("app.making_notes"), anchor="nw", font=look.font(9, family=look.TK))
        bx = self.bbox(t)
        if not bx:
            return
        tw, th = bx[2] - bx[0], bx[3] - bx[1]
        making = self.making_shapes()
        if making:
            boxes = [pts_box(sh) for sh in making]
            x0, y0 = self.t2x(min(b[0] for b in boxes)), self.p2y(max(b[3] for b in boxes) + 0.5)
            y1 = self.p2y(min(b[2] for b in boxes) - 0.5)
            x, y = x0 + 5, y0 - 6 - th
            chosen = {id(app.shapes[i]) for i in app.sels if i < len(app.shapes)}  # (once: was making x sels)
            if any(sh.get("picture") for sh in making if id(sh) in chosen):
                y = y1 + 6  # (the picture's own label is above it)
        else:
            x, y = left, top
        x = min(max(x, left), max(left, w - tw - 12))
        y = min(max(y, top), max(top, h - th - 6))
        self.move(t, x, y)
        r = self.create_rectangle(x - 4, y - 2, x + tw + 4, y + th + 2, fill=look.LABEL_BG, outline=look.LABEL_EDGE)
        self.tag_lower(r, t)

    def making_shapes(self):
        """The shapes whose notes are still being made: the selected ones that need them, else any that do."""
        app = self.app
        mark = (app._bg_since, app.shapes_gen, len(app.shapes), tuple(app.sels))
        got = getattr(self, "_making", None)
        if got is not None and got[0] == mark:
            return got[1]
        cache, shapes = app._notes_cache, app.shapes

        def owed(sh):
            try:
                return app.notes_cache_key(sh)[2] not in cache
            except Exception:
                return False
        sel = [shapes[i] for i in app.sels if i < len(shapes)]
        found = [sh for sh in sel if owed(sh)]
        if not found and len(shapes) <= MAKING_LOOK_MOST:
            found = [sh for sh in shapes if owed(sh)]
        found = found or sel
        self._making = (mark, found)
        return found

    def off_selected(self, off):
        """The selected shapes' rows of off (kept notes past the edges), or None; cached per array + selection."""
        sels = self.app.sels
        if not sels or off is None or not len(off):
            return None
        key = frozenset(sels)
        got = getattr(self, "_off_sel", None)
        if got is None or got[0]() is not off or got[1] != key:
            pick = off[np.isin(off[:, 5], list(key))]
            got = self._off_sel = (weakref.ref(off), key, pick if len(pick) else None)
        return got[2]

    def ring_now(self):
        """Ring pieces round the selected shapes' notes near the view, or None; cached per selection, notes and zoom
        (user: notes keep their colours, even with short gates)."""
        app = self.app
        from window.load_extract import box_notes  # imported here: load_extract imports this file
        boxed = box_notes(app)  # the notes of a kept box over a loaded MIDI (what Delete takes)
        off = None if getattr(app, "export_held", False) else getattr(app, "off_drawn", None)  # none while W is held
        offsel = self.off_selected(off)  # their notes kept past the keys are ringed too
        if not (app.sels and len(app.drawn) or boxed is not None or offsel is not None) or not app.show_notes.get():
            return None
        if app._bg_notes and getattr(self, "_hide_sels", False):  # none while their notes are carried along in a
        # background make
            return None
        copies = bool(getattr(self, "copy_src", None))  # Ctrl+drag copies have no notes yet: no ring
        if copies and boxed is None:
            return None
        ppq, ax = app.ppq, self.sx / app.ppq
        key = (frozenset(app.sels), self.sx, ppq, id(boxed), getattr(app, "off_version", 0),
               getattr(app, "export_held", False))
        span = max(1.0, self.winfo_width() - self.kb_w) / ax  # view width in ticks
        va = self.view_t * ppq
        pad = 16 / ax  # the ring reaches a little past the notes' ends
        got = self._ring
        if (got is None or got[0]() is not app.drawn or got[1] != key or va - pad < got[3][0]
                or va + span + pad > got[3][1]):
            fast = loops()
            kept = self.paint_order(fast) if fast and app.sels and not copies else None
            if kept is not None:  # selected notes already last in paint_order
                (s, e, k, _, first, _), others = kept
                s, e, k = s[first[others]:], e[first[others]:], k[first[others]:]
            else:
                notes = (app.drawn[np.isin(app.drawn[:, 5], list(app.sels))] if app.sels and not copies
                         else app.drawn[:0])
                s, e, k = notes[:, 0], notes[:, 1], notes[:, 2]
            if boxed is not None:
                s, e, k = (np.concatenate([a, b]) for a, b in zip((s, e, k), boxed))
            if offsel is not None:
                s, e, k = (np.concatenate([np.asarray(a, np.int64), offsel[:, c].astype(np.int64)])
                           for a, c in zip((s, e, k), (0, 1, 2)))
            wa, wb = math.floor(va - span), math.ceil(va + 2 * span)
            near = (e > wa) & (s < wb)
            if near.all():  # no cut: good wherever the view goes
                cols, wa, wb = (s, e, k), -math.inf, math.inf
            else:  # cut to the stretch's ends: the rest is a screen away
                cols = (np.maximum(s[near], wa), np.minimum(e[near], wb), k[near])
            parts = ring_from(cols, RING_GAP / ax) if len(cols[0]) else None
            # weak link: a kept ring must not keep old notes alive (230 MB at 5 M notes)
            got = self._ring = (weakref.ref(app.drawn), key, parts, (wa, wb))
        return got[2]

    def draw_ring(self, w, h):
        """Ring as canvas lines; none while the notes are a picture (ring_pixels does it there)."""
        parts = self.ring_now()
        if parts is None or self._tiles is not None:
            return
        # edge pixels, growing inward (user); wider = 1 px lines side by side (joined wide lines are not whole pixels)
        for d in range(max(1, round(self.scale))):  # 2 px was too thick (user)
            self.draw_ring_lines(parts, (self.kb_w, self.ruler_h, w, h), -d, 1, fill=RING_COLOR, width=1)

    def ring_pixels(self, region):
        """Ring pixel indexes (row * width + column) inside region (x0, y0, x1, y1), or None without a ring."""
        parts = self.ring_now()
        if parts is None:
            return None
        kb, top, w, h = region
        iw = w - kb
        at = []
        for d in range(max(1, round(self.scale))):
            sx, sy0, sy1, tx0, tx1, ty = self.ring_screen(parts, -d, 0)  # ends included
            for x0, x1, y0, y1 in ((sx, sx, np.maximum(sy0, top), np.minimum(sy1, h - 1)),
                                   (np.maximum(tx0, kb), np.minimum(tx1, w - 1), ty, ty)):
                on = (x1 >= x0) & (y1 >= y0) & (x0 >= kb) & (x1 < w) & (y0 >= top) & (y1 < h)
                x0, x1, y0, y1 = (v[on].astype(np.int64) for v in (x0, x1, y0, y1))
                n = (x1 - x0) + (y1 - y0) + 1  # a piece is flat (x runs) or upright (y runs)
                step = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
                flat = np.repeat(x1 > x0, n)
                x, y = np.repeat(x0, n) + step * flat, np.repeat(y0, n) + step * ~flat
                at.append((y - top) * iw + (x - kb))
        return np.concatenate(at)

    def ring_screen(self, parts, d, extra):
        """ring_parts on screen, d px outside the notes: (sx, sy0, sy1, tx0, tx1, ty); extra = px past each corner."""
        sides, tops = parts
        ax = self.sx / self.app.ppq
        bx = self.kb_w - self.view_t * self.sx + self.note_x_shift
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy

        def row(k, lower):  # key row's top / bottom pixel, same as note_rects
            y0 = np.round((k + 0.5) * ay + by)
            return np.maximum(np.round((k - 0.5) * ay + by), y0 + 1) - 1 if lower else y0

        sx = np.round(sides[:, 0] * ax + bx) + np.where(sides[:, 3] == 1, d - 1, -d)  # last pixel is end - 1
        sy0, sy1 = row(sides[:, 2], False) - d, row(sides[:, 1], True) + d + extra
        tx0, tx1 = np.round(tops[:, 0] * ax + bx) - d, np.round(tops[:, 1] * ax + bx) - 1 + d + extra
        ty = np.where(tops[:, 3] == 1, row(tops[:, 2], False) - d, row(tops[:, 2], True) + d)
        return sx, sy0, sy1, tx0, tx1, ty

    def draw_edge_preview(self, w, h):
        """Red preview line where the selected custom shapes' outline would reach inside the edge gate
        (app.edge_preview, in beats)."""
        app = self.app
        g = getattr(app, "edge_preview", None)
        if not g:
            return
        bx = self.kb_w - self.view_t * self.sx  # x = beat * sx + bx, y = key * ay + by
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy
        todo = []
        for i in app.sels:
            sh = app.shapes[i] if i < len(app.shapes) else None
            if sh and sh.get("merge"):  # gate-sensitive merge: its shapes where the notes are (merge.py)
                todo += preview_parts(sh, app.ppq, app.keys)
            elif sh and sh["kind"] == "custom" and "notes" not in sh:
                todo.append((sh, None))
        for sh, slid in todo:
            if sh["kind"] == "custom" and "notes" not in sh:
                got = edge_inner(dict(sh, edge=g), app.ppq)
                if got is None or not len(got[1]):
                    continue
                if slid:  # each key row of a sliding shape, as far as it slid
                    got = slid_preview(got, slid, app.ppq)
                # red like a shape's line, not 2 px wide (user): a red pixel with a light red halo beside it
                if got[0] == "rows":
                    parts, view = ring_parts(got[1], 0), (self.kb_w, self.ruler_h, w, h)
                    self.draw_ring_lines(parts, view, -1, 1, fill=PREVIEW_HALO, width=1)
                    self.draw_ring_lines(parts, view, 0, 1, fill=PREVIEW_COLOR, width=1)
                    continue
                segs = got[1]
                x0, y0 = segs[:, 0] * self.sx + bx, segs[:, 1] * ay + by
                x1, y1 = segs[:, 2] * self.sx + bx, segs[:, 3] * ay + by
                on = ~((np.maximum(x0, x1) < self.kb_w) | (np.minimum(x0, x1) > w) |
                       (np.maximum(y0, y1) < self.ruler_h) | (np.minimum(y0, y1) > h))
                ln = np.maximum(np.hypot(x1 - x0, y1 - y0), 1e-9)
                nx, ny = -(y1 - y0) / ln, (x1 - x0) / ln  # halo one px to the inner side
                xi, yi = segs[:, 4] * self.sx + bx, segs[:, 5] * ay + by
                flip = np.where(nx * (xi - (x0 + x1) / 2) + ny * (yi - (y0 + y1) / 2) < 0, -1, 1)
                nx, ny = nx * flip, ny * flip
                # pieces joined end to end: one canvas item per piece was slow
                x0, y0, x1, y1, nx, ny = (v[on].tolist() for v in (x0, y0, x1, y1, nx, ny))
                for run in piece_runs(x0, y0, x1, y1):
                    line, halo = [], []
                    for n, (i, fwd) in enumerate(run):
                        pts = [(x0[i], y0[i]), (x1[i], y1[i])][::1 if fwd else -1]
                        if not n:
                            line += pts[0]
                            halo += (pts[0][0] + nx[i], pts[0][1] + ny[i])
                        # halo corner: the two pieces' sides averaged
                        j = run[n + 1][0] if n + 1 < len(run) else i
                        hx, hy = nx[i] + nx[j], ny[i] + ny[j]
                        d = math.hypot(hx, hy)
                        hx, hy = (hx / d, hy / d) if d > 1e-6 else (nx[i], ny[i])
                        line += pts[1]
                        halo += (pts[1][0] + hx, pts[1][1] + hy)
                    self.create_line(*halo, fill=PREVIEW_HALO, width=1)
                    self.create_line(*line, fill=PREVIEW_COLOR, width=1, capstyle="round")

    def draw_ring_lines(self, parts, view, d, extra, **kw):
        """Ring parts as canvas lines, d px outside the notes (extra: px past each corner); view = (x0, y0, x1, y1)."""
        kb, top, w, h = view
        sx, sy0, sy1, tx0, tx1, ty = self.ring_screen(parts, d, extra)
        on_s = ~((sx < kb) | (sx > w) | (sy1 < top) | (sy0 > h))
        on_t = ~((tx1 < kb) | (tx0 > w) | (ty < top) | (ty > h))
        if on_s.sum() + on_t.sum() > RING_MAX:
            return
        # pieces meeting at a corner joined: one item per piece made panning slow
        on_t &= tx1 > tx0  # a note under a pixel wide: no line
        xa = np.concatenate([sx[on_s], tx0[on_t]])
        ya = np.concatenate([sy0[on_s], ty[on_t]])
        up = np.arange(len(xa)) < on_s.sum()
        xb = np.where(up, xa, np.concatenate([sx[on_s], tx1[on_t]]) - extra)
        yb = np.where(up, np.concatenate([sy1[on_s], ty[on_t]]) - extra, ya)
        for line in ring_chains(xa.tolist(), ya.tolist(), xb.tolist(), yb.tolist(), up.tolist(), extra):
            self.create_line(*line, **kw)

    def draw_wrap_boxes(self, w, h):
        """user 2026-11-08: dashed box round each selected shape's wrapped landing area (App.wrapped_rows boxes)."""
        get = getattr(self.app, "wrapped_rows", None)
        boxes = get()[1] if get is not None and self.app.show_notes.get() and not getattr(
            self.app, "export_held", False) else ()  # none while W is held: the export's notes show there instead
        if not boxes:
            return
        ppq, s = self.app.ppq, self.scale
        ax, bx = self.sx / ppq, self.kb_w - self.view_t * self.sx + self.note_x_shift
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy
        pad = 2 * s
        # far-off sides pulled in just past the edge: long dashed lines freeze Tk
        lo_x, lo_y, hi_x, hi_y = self.kb_w - 20, self.ruler_h - 20, w + 20, h + 20
        for _, t0, t1, k0, k1 in boxes:
            x0, x1 = round(t0 * ax + bx) - pad, round(t1 * ax + bx) + pad
            y0, y1 = round((k1 + 0.5) * ay + by) - pad, round((k0 - 0.5) * ay + by) + pad
            if x1 < self.kb_w or x0 > w or y1 < self.ruler_h or y0 > h:
                continue
            self.create_rectangle(max(x0, lo_x), max(y0, lo_y), min(x1, hi_x), min(y1, hi_y), outline=look.WRAP_BOX,
                                  width=max(1, round(s)), dash=(4, 3))

    def draw_above_marks(self):
        """Arrow at the roll's edge for each shape past the top, bottom or left edge (edge_marks); user: one, in the
        middle of the shape."""
        s = self.scale
        for i, x, y, way in self.edge_marks():
            pts = {"up": (x, y, x + 6 * s, y + 9 * s, x - 6 * s, y + 9 * s),
                   "down": (x, y, x + 6 * s, y - 9 * s, x - 6 * s, y - 9 * s),
                   "left": (x, y, x + 9 * s, y - 6 * s, x + 9 * s, y + 6 * s)}[way]
            self.create_polygon(*pts, outline=look.ABOVE_EDGE,
                                fill=look.SHAPE_LINE_PICKED if i in self.app.sels else look.SHAPE_LINE)

    def draw_cut_marks(self):
        """Cut marks of the selected pieces (user 2026-10-06): dashed Slice cuts, scissors for Split cuts, faint lines
        to the other ends."""
        app = self.app
        if not app.sels:
            return
        spots = {}  # mark id -> [(shape, mark, x, y)]
        for i, sh in enumerate(app.shapes):
            d = moved_by(sh) if sh.get("cut") else None
            if d is None:
                continue
            for m in sh["cut"]["marks"]:
                m = moved_mark(m, d)
                spots.setdefault(m["id"], []).append((i, m, self.t2x(m["at"][0]), self.p2y(m["at"][1])))
        s = self.scale
        for pair in spots.values():
            for i, m, x, y in pair:
                if i not in app.sels:
                    continue
                for j, _, x2, y2 in pair:
                    if j != i and math.hypot(x2 - x, y2 - y) > 3 * s:
                        self.create_line(x, y, x2, y2, fill=FAINT_CUT, width=1, dash=(2, 4))
                if m.get("segs") and not m.get("hits"):  # custom shape: along its cut edge
                    for (b0, k0), (b1, k1) in m["segs"]:
                        xy = self.t2x(b0), self.p2y(k0), self.t2x(b1), self.p2y(k1)
                        self.create_line(*xy, fill=look.CUT_UNDER, width=max(1, round(2 * s)) + 1)
                        self.create_line(*xy, fill=look.CUT, width=max(1, round(2 * s)), dash=(6, 3))
                elif m["kind"] == "slice":  # a line's cut: one mark where it crosses each run (user)
                    dx, dy = m.get("dir", (0, 1))
                    dx, dy = dx * self.sx, -dy * self.sy
                    ln = math.hypot(dx, dy) or 1
                    dx, dy = dx / ln * CUT_MARK * s, dy / ln * CUT_MARK * s
                    for hx, hy in ([(self.t2x(b), self.p2y(k)) for b, k in m["hits"]] if m.get("hits") else
                                   [(x, y)]):
                        self.create_line(hx - dx, hy - dy, hx + dx, hy + dy, fill=look.CUT,
                                         width=max(1, round(2 * s)), dash=(6, 3))
                else:
                    self.draw_scissors(x + 9 * s, y - 9 * s, s)

    def draw_scissors(self, x, y, s):
        """Small scissors centred on x, y, drawn with lines (no sign font)."""
        r, w = 2.5 * s, max(1, round(1.5 * s))
        for side in (-1, 1):
            cx, cy = x + side * 3 * s, y + 4.5 * s
            self.create_oval(cx - r, cy - r, cx + r, cy + r, outline=look.CUT, width=w)
            self.create_line(cx - side * 1 * s, cy - r, x - side * 3 * s, y - 6 * s, fill=look.CUT, width=w)

    @stale_ok
    def draw_select_box(self):
        """Outline of the select boxes being dragged or kept (kept_box), touching ones joined."""
        self.delete("selbox")
        if self.drag and self.drag[0] == "box":
            boxes = self.box_more + [b for b in (self.box_area(),) if b]
        else:
            boxes = self.kept_box() or []
        whole = self.ruler_boxes(boxes)  # over every key: only the ruler's band shows them
        draw_boxes(self, [self.box_rect(b) for b in boxes if b not in whole], self.kb_w, self.ruler_h, self.scale,
                   tags="selbox")
        self.draw_ruler_pick(boxes)
        vel = getattr(self.app, "vel", None)
        if vel and (whole or vel.find_withtag("band")):  # the velocity pane shows the bands too
            vel.request_redraw()

    def draw_slice(self):
        """Slice tool's line while dragged: dashed, dots at the ends."""
        self.delete("slice")
        if not (self.drag and self.drag[0] == "slice"):
            return
        (xa, ya), (xb, yb) = (self.to_xy(p) for p in self.drag[1:3])
        s = self.scale
        for piece in on_canvas(self, [xa, ya, xb, yb]):  # only the part on the view (a far-off thick dashed line froze)
            self.create_line(piece, fill=look.CUT, width=max(1, round(2 * s)), dash=(6, 3), tags="slice")
        r = 3 * s
        for x, y in ((xa, ya), (xb, yb)):
            self.create_oval(x - r, y - r, x + r, y + r, fill=look.CUT, outline="", tags="slice")

    def play_x(self):
        """Play line's whole-pixel x, kept at or past kb_w so the keyboard never hides it."""
        x = self.t2x(self.app.playhead)
        return max(round(x), math.ceil(self.kb_w)) if x >= self.kb_w - 1 else round(x)

    def draw_playhead(self, keep=False):
        """keep: leave the line alone when it is already at the right x"""
        self.draw_ahead_grey()
        self.draw_rebar_tint()
        x = self.play_x()
        if keep and self._playhead_x == x and self.find_withtag("playhead&&!ahead&&!rebartint"):
            return
        self.delete("playhead&&!ahead&&!rebartint")
        self._playhead_x = x
        w, h = self.winfo_width(), self.winfo_height()
        if self.kb_w <= x <= w:
            s, top = self.scale, self.ruler_h
            self.create_line(x, top, x, h, fill=look.PLAY_LINE, width=max(1, round(s)), tags="playhead")
            self.create_polygon(x - 5 * s, top - 8 * s, x + 5 * s, top - 8 * s, x, top, fill=look.PLAY_LINE,
                                tags="playhead")
        x = None if self.scrub_t is None else round(self.t2x(self.scrub_t))
        if x is not None and self.kb_w <= x <= w:  # right-drag listening: its own line, no arrow
            self.create_line(x, self.ruler_h, x, h, fill=look.PLAY_LINE,  # the line stays put while listening (user)
                             width=max(1, round(self.scale)), tags="playhead")

    def draw_rebar_tint(self):
        """Faint purple dots over the bars of the time signature change pointed at in the Conductor pane."""
        span = getattr(self, "rebar_span", None)
        w, h = self.winfo_width(), self.winfo_height()
        box = None
        if span is not None and self.sx is not None and w > self.kb_w:
            a, b = max(round(self.t2x(span[0])), int(self.kb_w)), min(round(self.t2x(span[1])), w)
            box = (a, b) if b > a else None
        key = (box, self.ruler_h, h)
        if key == getattr(self, "_rebar_tint_key", None) and (bool(self.find_withtag("rebartint")) or box is None):
            return
        self._rebar_tint_key = key
        self.delete("rebartint")
        if box is not None:
            self.create_rectangle(box[0], self.ruler_h, box[1], h, fill=look.REBAR_TINT, outline="",
                                  stipple="gray12", tags=("playhead", "rebartint"))
            if self.find_withtag("playhead&&!ahead&&!rebartint"):
                self.tag_lower("rebartint", "playhead&&!ahead&&!rebartint")

    def draw_ahead_grey(self):
        """Faint grey over the part of the song not made yet, while playing (Rendered ahead); user: must not disturb the
        piano roll, fainter than the Hz preview's."""
        ahead = getattr(self.app, "ahead_play", None)
        w, h = self.winfo_width(), self.winfo_height()
        spans = ()
        if ahead is not None and self.sx is not None and w > self.kb_w:
            spans = tuple((max(a, self.kb_w), min(b, w)) for a, b in
                          ((round(self.t2x(a)), round(self.t2x(b)))
                           for a, b in ahead.grey_beats(self.x2t(self.kb_w), self.x2t(w))) if b > a)
            spans = tuple((a, b) for a, b in spans if b > a)
        key = (spans, self.ruler_h, h)
        had = self.find_withtag("ahead")
        if key == getattr(self, "_ahead_key", None) and (bool(had) or not spans):
            return
        self._ahead_key = key
        self.delete("ahead")
        for a, b in spans:
            self.create_rectangle(a, self.ruler_h, b, h, fill=look.AHEAD_UNMADE, outline="", stipple="gray12",
                                  tags=("playhead", "ahead"))
        if spans and self.find_withtag("playhead&&!ahead"):
            self.tag_lower("ahead", "playhead&&!ahead")

    def show_playhead(self, start=False):
        """Moves the play line; turns the page while playing unless something is held or the view was just scrolled
        (user: held things jumped a page)."""
        tracks = getattr(self.app, "track_list", None)
        if tracks is not None:  # track list has its own line and pages
            tracks.show_playhead(start)
        if self.sx is None:
            return
        x, w = self.t2x(self.app.playhead), self.winfo_width()
        busy = (self.drag or self.draft or self.follow or self.app.vel.edit or self.scrub_t is not None
                or self.lasso and not self.lasso["closed"])  # lasso being clicked: busy like a polyline; right-drag
        # listening: notes stay under the mouse
        if self.play_follow is None:
            self.play_follow = PlayFollow(self.app)
        free = self.play_follow.free((self.view_t, self.sx), start)
        if self.app.player.running and not busy and free and (x > w - 6 * self.scale or x < self.kb_w):
            # whole pixels only (user 2026-10-25): pictures made ahead fit only then, else the notes shift when the
            # exact one comes
            self.view_t += math.floor((self.app.playhead - self.view_t) * self.sx) / self.sx
            self.clamp_view()
            self.play_follow.turned((self.view_t, self.sx))
            self.request_redraw()  # the full redraw also puts the line back
            return
        self.draw_playhead()
        for name in ("vel", "tempo_pane"):
            pane = getattr(self.app, name, None)
            if pane:
                pane.draw_playhead()

    def visible_pitches(self, h):
        return max(0, math.ceil(self.y2p(h) - 0.5)), min(self.app.keys - 1, math.floor(self.y2p(self.ruler_h) + 0.5))

    def grid_parts(self, w, h):
        """Grid as rows [(y0, y1, color)] (y1 None = 1 px line) and cols [(x, color)], in whole pixels."""
        top = self.ruler_h
        rows = [(top, h, look.ROLL_BG)]
        keys = self.app.keys
        # room past the keys (Settings, General): key rows go on, darker; beyond that OUTSIDE_KEYS
        room = int(getattr(self, "room_keys", lambda: 0)())
        lo_key, hi_key = -room, keys - 1 + room
        # one extra key each side: an edge key's line can round onto the picture
        p_lo = max(lo_key, math.ceil(self.y2p(h) - 0.5) - 1)
        p_hi = min(hi_key, math.floor(self.y2p(self.ruler_h) + 0.5) + 1)
        edo = self.app.edo()
        size, black = (EDO, EDO_BLACK) if edo else (12, BLACK)

        def shade(p, colour):
            return colour if 0 <= p < keys else look.space_shade(colour)
        if room:
            if p_lo < 0:
                rows.append((self.row_y(-1)[0], self.row_y(p_lo)[1], look.space_shade(look.ROLL_BG)))
            if p_hi >= keys:
                rows.append((self.row_y(p_hi)[0], self.row_y(keys)[1], look.space_shade(look.ROLL_BG)))
        held = getattr(self, "held_key", None)  # row of the held key (Glissando pick) is lit (user 2026-11-21)
        for p in range(p_lo, p_hi + 1):
            y0, y1 = self.row_y(p)
            lit = look.held_row if p == held else (lambda c: c)
            if p % size in black:
                rows.append((y0, y1, lit(shade(p, look.ROW_BLACK_EDO if edo else look.ROW_BLACK))))
            elif edo and p % size not in EDO_WHITE:
                rows.append((y0, y1, lit(shade(p, look.ROW_HALF))))
            else:
                if p == held:
                    rows.append((y0, y1, lit(shade(p, look.ROLL_BG))))
                if self.sy >= 4:
                    rows.append((y1, None, shade(p, look.ROW_LINE)))
        for p in range(p_lo, p_hi + 1):
            if p % size == 0:
                rows.append((self.row_y(p)[1], None, shade(p, look.OCTAVE_LINE)))
        if self.p2y(lo_key - 0.5) < h:
            rows.append((self.row_y(lo_key)[1], h, look.OUTSIDE_KEYS))
        if self.p2y(hi_key + 0.5) > top:
            rows.append((top, self.row_y(hi_key)[0], look.OUTSIDE_KEYS))
        # dark_x: left of beat 0 is darker (read by draw_grid / paint_region)
        x0 = round(self.t2x(0.0))
        self.dark_x = x0 if x0 > self.kb_w else None
        top = int(top)  # first pixel row of the picture, under the ruler
        rows = [r for r in rows if (top <= r[0] < h if r[1] is None else r[1] > top and r[0] < h)]
        return rows, self.grid_cols(w)

    def row_y(self, p):
        """Top and bottom pixel of key p's row (rounded like the notes)."""
        return round(self.p2y(p + 0.5)), round(self.p2y(p - 0.5))

    def grid_cols(self, w):
        """Vertical grid lines [(x, color)]: snap, beat and bar lines; the velocity pane uses them too."""
        cols = []
        # one pixel extra each side, as in grid_parts
        b_lo, b_hi = self.x2t(self.kb_w - 1), self.x2t(w + 1)
        sigs = sigs_of(self.app.tempo)  # beats and bars from the time signatures: 6/8 gets a line per eighth
        cols += [(round(self.t2x(b)), look.GRID_BEAT) for b in beat_lines(sigs, max(0.0, b_lo), b_hi, 5 / self.sx)]
        cols += [(round(self.t2x(b)), look.GRID_BAR) for b, _ in bar_lines(sigs, max(0.0, b_lo), b_hi, 6 / self.sx)]
        from window.rebar_edit import changes as rebar_changes  # the two bar lines of each editable time signature
        # change
        for c in rebar_changes(self.app):  # faint purple, over the bar line
            for b in (c["pl"]["a"], c["pl"]["new_b"]):
                if b_lo <= b <= b_hi:
                    cols.append((round(self.t2x(b)), look.REBAR_EDGE))
        if b_lo < 0:  # before beat 0: beats and bars go on backwards
            first = sigs[0] if sigs else (0, 4, 4)
            beat, bar = 4 / first[2], first[1] * 4 / first[2]
            k = 1
            while -k * beat >= b_lo and (beat * self.sx >= 5 or bar * self.sx >= 6):
                b = -k * beat
                on_bar = abs(b / bar - round(b / bar)) < 1e-9
                if on_bar and bar * self.sx >= 6:
                    cols.append((round(self.t2x(b)), look.GRID_BAR))
                elif beat * self.sx >= 5 and b <= b_hi:
                    cols.append((round(self.t2x(b)), look.GRID_BEAT))
                k += 1
        sb = self.app.snap_beats()
        if sb and sb * self.sx >= 8:  # snap lines only where no beat or bar line is
            taken, i = {x for x, _ in cols}, math.ceil(b_lo / sb)
            while i * sb <= b_hi:
                x = round(self.t2x(i * sb))
                if x not in taken:
                    cols.append((x, look.GRID_SNAP))
                i += 1
        ppq = self.app.ppq
        by = self.tick_by()
        if by is not None:  # tick lines, faded in when zoomed far in; beat, bar and snap lines win
            color, taken = fade(look.GRID_TICK, 1 - by), {x for x, _ in cols}
            ticks = (round(self.t2x(i / ppq)) for i in range(max(0, math.ceil(b_lo * ppq)), math.floor(b_hi * ppq) + 1))
            cols = [(x, color) for x in ticks if x not in taken] + cols
        return [c for c in cols if int(self.kb_w) <= c[0] < w]

    def tick_by(self):
        """Tick line strength (0.4 .. 1), or None while zoomed out too far for ticks."""
        tick_px = self.sx / self.app.ppq
        if tick_px < TICK_FROM:
            return None
        return 0.4 + 0.6 * min(1.0, (tick_px - TICK_FROM) / (TICK_FULL - TICK_FROM))

    def draw_grid(self, w, h, rows, cols):
        x0, top = self.kb_w, self.ruler_h
        dark = getattr(self, "dark_x", None)  # left of dark_x every colour is darker
        parts = ((x0, dark, look.space_shade), (dark, w, None)) if dark is not None else ((x0, w, None),)
        for a, b, shade in parts:
            for y0, y1, color in rows:
                color = shade(color) if shade else color
                if y1 is None:
                    self.create_line(a, y0, b, y0, fill=color, tags="grid")
                else:
                    self.create_rectangle(a, y0, b, y1, fill=color, outline="", tags="grid")
        for x, color in cols:
            self.create_line(x, top, x, h, fill=look.space_shade(color) if dark is not None and x < dark else color,
                             tags="grid")

    def start_order(self):
        """The rendered notes' row numbers by start, kept until the notes change."""
        rendered = self.app.drawn
        if self._start_order is None or self._start_order[0] is not rendered:
            self._start_order = (rendered, np.argsort(np.ascontiguousarray(rendered[:, 0]), kind="stable"))
        return self._start_order[1]

    def sorted_notes(self):
        """Rendered notes sorted by start; kept until the notes change."""
        rendered = self.app.drawn
        if self._note_index is None or self._note_index[0] is not rendered:
            order = np.take(rendered, self.start_order(), axis=0)
            self._note_index = (rendered, order, int((order[:, 1] - order[:, 0]).max()) if len(order) else 0,
                                np.ascontiguousarray(order[:, 0]))
        return self._note_index[1]

    def every_slot(self):
        """Track slots of every shown note, on screen or not; kept until the notes change."""
        rendered = self.app.drawn
        kept = getattr(self, "_every_slot", None)
        if kept is None or kept[0]() is not rendered:
            # weak link: the old notes can be freed
            kept = self._every_slot = (weakref.ref(rendered), np.unique(np.asarray(rendered)[:, 4]) if len(rendered)
                                       else np.zeros(0, np.int64))
        return kept[1]

    def visible_range(self, t_lo, t_hi):
        """Rows of sorted_notes() that can overlap ticks t_lo..t_hi, as (first, end)."""
        self.sorted_notes()
        longest, starts = self._note_index[2:]
        # whole ticks: a fraction would make NumPy convert every start
        lo, hi = (min(max(v, -1 << 62), 1 << 62) for v in (math.ceil(t_lo - longest), math.floor(t_hi)))
        return int(np.searchsorted(starts, lo, "left")), int(np.searchsorted(starts, hi, "right"))

    def starting_in(self, t_lo, t_hi):
        """Rows of sorted_notes() starting inside ticks t_lo..t_hi (an array view)."""
        notes = self.sorted_notes()
        starts = self._note_index[3]
        lo, hi = (min(max(v, -1 << 62), 1 << 62) for v in (math.ceil(t_lo), math.floor(t_hi)))
        return notes[int(np.searchsorted(starts, lo, "left")):int(np.searchsorted(starts, hi, "right"))]

    def paint_order(self, fast):
        """Painting order for the compiled loops (s, e, key, colour, first, longest) + unselected owner count; None =
        use the plain way."""
        app = self.app
        rendered = app.drawn
        pics = np.asarray(getattr(app, "picture_owners", ()), bool)
        back = getattr(app, "behind_owner", None)
        rule = stack_rule(app)
        top = self.on_top()
        key = (frozenset(top), pics.tobytes(), len(pics), bool(app.picture_use10), back, rule)
        got = self._paint_order
        if got is not None and got[0] is rendered and got[1] == key:
            return got[2]
        made = painting_order(fast, rendered, self.start_order(), top, pics, app.keys, app.picture_use10, back,
                              rule)
        self._paint_order = (rendered, key, made)
        return made

    def long_of(self, s, e):
        """long_notes(s, e), kept while s and e are the same arrays."""
        got = self._long
        if got is None or got[0] is not s or got[1] is not e:
            got = self._long = (s, e, long_notes(s, e))
        return got[2]

    def on_top(self):
        """Shapes whose notes are painted on top: the selection, or copies' originals."""
        src = getattr(self, "copy_src", None)
        return set(src.values()) if src else self.app.sels

    def carry_ref(self, j):
        """Shape whose notes stand in for shape j while carried: a copy's original."""
        src = getattr(self, "copy_src", None)
        return src.get(j, j) if src else j

    def ready_order(self, rendered, start, order):
        """Keep the start and painting orders background notes (App.notes_made) came with, made for the selection and
        pictures then."""
        self._start_order = (rendered, start)
        if order is not None:
            self._paint_order = (rendered,) + order

    def paint_ends(self, which, made, s, e, key, group, tag=None):
        """Covered note ends at this zoom (None: no sustained shape), kept per notes. which: fast / plain; made: its
        source array; tag: what else group() depends on; group(): each note's painting group."""
        if not any("sustain" in sh and sustain_on(sh) for sh in self.app.shapes):  # checked first: this runs at every
        # paint
            return None
        room = math.ceil(3 * self.app.ppq / self.sx) + 1  # 3 px: well inside the note over it
        got = self._cover.get(which)
        if got is None or got[0] is not made or got[3] != tag:
            got = self._cover[which] = [made, cover_next(s, e, key, group()), None, tag]
        if got[2] is None or got[2][0] != room:
            ends = covered_ends(e, got[1], room)
            got[2] = (room, ends, int((ends - s).max()) if len(s) else 0, ends < e)
        return got[2][1:]

    def cut_colours(self, c, cut):
        """Colour numbers with NO_END where covered_ends cut a note short; kept while the same."""
        got = getattr(self, "_cut_colours", None)
        if got is None or got[0] is not c or got[1] is not cut:
            got = self._cut_colours = (c, cut, np.where(cut, c | c.dtype.type(NO_END), c))
        return got[2]

    def visible_notes(self, t_lo, t_hi):
        """Rendered notes (array rows) that can overlap ticks t_lo..t_hi."""
        lo, hi = self.visible_range(t_lo, t_hi)
        return self.sorted_notes()[lo:hi]

    def note_rects(self, w, h, clip=None, area=None, only=None, draft="with"):
        """main_rects plus off_rects (never share a pixel with real notes) and wrapped notes (copies under, clashes on
        top)."""
        rects = self.main_rects(w, h, clip, area, only, draft)
        if getattr(self.app, "export_held", False):  # W held: same as the export, no extras
            return rects
        off = self.off_rects(w, h, clip, area, only, draft)
        under, over = self.wrap_rects(w, h, clip, area, only, draft)
        if off is None and under is None and over is None:
            return rects
        # wrapped notes: faint copies under, clashes red on top
        parts = [p for p in (under, rects, off, over) if p is not None]
        return tuple(np.concatenate([np.asarray(p[n], np.int64) for p in parts]) for n in range(5))

    def wrap_rects(self, w, h, clip=None, area=None, only=None, draft="with"):
        """(under, over): wrapped notes' faint landing spots and red clash stretches; None where there are none."""
        app = self.app
        get = getattr(app, "wrapped_rows", None)
        if get is None or draft == "alone":
            return None, None
        rows, _, clash = get()
        if not len(rows) and not len(clash):
            return None, None
        lifted = self.on_top()
        if only is not None and lifted and len(rows):
            rows = rows[np.isin(rows[:, 5], list(lifted)) == only]
        under = over = None
        if len(rows):
            got = self.row_rects(rows, w, h, clip, area)
            if got is not None:
                on, x0, y0, x1, y1 = got
                slot = rows[on, 4]
                group = note_colours(slot, slot_colours(getattr(app, "picture_use10", False)))
                pics = getattr(app, "picture_owners", ())
                if len(pics) and pics.any():
                    group = np.where(pics[np.clip(rows[on, 5], 0, len(pics) - 1)], PICTURE_GROUP + np.minimum(slot, 15),
                                     group)
                under = x0, y0, x1, y1, wrap_code(group, rows[on, 3])
        if len(clash) and only is not True:  # left out of a picture of only the selected shapes
            got = self.row_rects(clash, w, h, clip, area)
            if got is not None:
                on, x0, y0, x1, y1 = got
                over = x0, y0, x1, y1, np.full(len(on), CLASH_GROUP * 32, np.int64)
        return under, over

    def row_rects(self, rows, w, h, clip=None, area=None):
        """Rows on screen as whole-pixel rectangles: (which rows, x0, y0, x1, y1), or None."""
        ppq = self.app.ppq
        ax, bx = self.sx / ppq, self.kb_w - self.view_t * self.sx + self.note_x_shift
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy
        kb, top, w, h = area or (self.kb_w, self.ruler_h, w, h)
        x0, x1 = np.round(rows[:, 0] * ax + bx), np.round(rows[:, 1] * ax + bx)
        y0 = np.round((rows[:, 2] + 0.5) * ay + by)
        y1 = np.maximum(np.round((rows[:, 2] - 0.5) * ay + by), y0 + 1)
        on = ~((x1 < kb) | (x0 > w) | (y1 < top) | (y0 > h))
        if clip:
            on &= ~((x1 < clip[0]) | (x0 >= clip[2]) | (y1 < clip[1]) | (y0 >= clip[3]))
        on = np.flatnonzero(on)
        if not len(on):
            return None
        left, right = int(kb) - 2, int(w) + 2
        x0, x1 = np.maximum(x0[on], left).astype(np.int64), np.minimum(x1[on], right).astype(np.int64)
        return on, x0, y0[on].astype(np.int64), np.maximum(x1 - 1, x0), y1[on].astype(np.int64) - 1

    def off_prep(self, off, pics, use10):
        """off_rects' data for one kept notes array, made once per array: start and key orders, float columns, owners,
        colour numbers."""
        got = getattr(self, "_off_prep", None)
        if got is None or got[0]() is not off:
            order = np.argsort(off[:, 0], kind="stable")
            korder = np.argsort(off[:, 2], kind="stable")  # by key too: a pan strip covers few keys
            p = {"order": order, "starts": np.ascontiguousarray(off[order, 0]),
                 "korder": korder, "keys": np.ascontiguousarray(off[korder, 2]),
                 "longest": int((off[:, 1] - off[:, 0]).max()) if len(off) else 0,
                 "s": off[:, 0].astype(np.float64), "e": off[:, 1].astype(np.float64),
                 "k": off[:, 2].astype(np.float64), "owner": np.ascontiguousarray(off[:, 5]), "code": None}
            got = self._off_prep = (weakref.ref(off), p)
        p = got[1]
        if p["code"] is None or p["code"][0] is not pics or p["code"][1] != use10:
            slot = off[:, 4]
            group = note_colours(slot, slot_colours(use10))
            if len(pics) and pics.any():  # placed picture's notes: their own colours
                group = np.where(pics[np.clip(off[:, 5], 0, len(pics) - 1)], PICTURE_GROUP + np.minimum(slot, 15),
                                 group)
            vel = off[:, 3]  # velocity -1 = mask ghost: faint
            code = off_code(group, vel) if not (vel < 0).any() else np.where(vel < 0, ghost_code(group, vel),
                                                                             off_code(group, vel))
            p["code"] = (pics, use10, np.asarray(code, np.int64))
        return p

    def off_near(self, p, t_lo, t_hi, k_lo=None, k_hi=None):
        """Rows of off_prep p that can reach ticks t_lo..t_hi (and keys when given), in their own order; None = all."""
        starts, order = p["starts"], p["order"]
        lo = np.searchsorted(starts, math.floor(t_lo) - p["longest"] - 1)
        hi = np.searchsorted(starts, math.ceil(t_hi) + 1, "right")
        if k_lo is not None:  # pan strips: only a few keys' rows (user 2026-11-14: panning stuttered with 1 M kept
        # notes)
            keys = p["keys"]
            a = np.searchsorted(keys, math.floor(k_lo) - 1)
            b = np.searchsorted(keys, math.ceil(k_hi) + 1, "right")
            if b - a < hi - lo:
                lo, hi, order = a, b, p["korder"]
        if lo == 0 and hi == len(starts):
            return None
        if (hi - lo) * 8 < len(starts):  # few rows: sorted back; many: picked by a mask, no sort
            return np.sort(order[lo:hi])
        pick = np.zeros(len(starts), bool)
        pick[order[lo:hi]] = True
        return np.flatnonzero(pick)

    def off_rects(self, w, h, clip=None, area=None, only=None, draft="with"):
        """Off-screen notes on screen as rectangles in see-through colours; None when none."""
        app = self.app
        off = getattr(app, "off_paint", None)  # under a mask's preview: off_paint instead
        if off is None:
            off = getattr(app, "off_drawn", None)
        if off is None or not len(off) or draft == "alone":
            return None
        if only is None and app._bg_notes and getattr(self, "_hide_sels", False):
            only = False
        lifted = self.on_top()
        pics = getattr(app, "picture_owners", ())
        use10 = getattr(app, "picture_use10", False)
        # memo: same view asked again (redraws, drag pictures)
        key = (w, h, clip, area, only, frozenset(lifted) if only is not None and lifted else None, use10, app.ppq,
               self.sx, self.sy, self.view_t, self.view_top, self.kb_w, self.ruler_h, self.note_x_shift)
        memo = getattr(self, "_off_memo", None)
        if memo is None or memo[0]() is not off or memo[1] is not pics:
            memo = self._off_memo = (weakref.ref(off), pics, {})
        if key in memo[2]:
            return memo[2][key]
        if len(memo[2]) > 8:
            memo[2].clear()
        got = memo[2][key] = self._off_rects(off, w, h, clip, area, only, lifted, pics, use10)
        return got

    def _off_rects(self, off, w, h, clip, area, only, lifted, pics, use10):
        """The work behind off_rects, not memoized."""
        ppq = self.app.ppq
        ax, bx = self.sx / ppq, self.kb_w - self.view_t * self.sx + self.note_x_shift
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy
        kb, top, w, h = area or (self.kb_w, self.ruler_h, w, h)
        p = self.off_prep(off, pics, use10)
        # only rows that can be on screen, in the clip
        xa, xb, ya, yb = kb - 2, w + 2, top - 2, h + 2
        if clip:
            xa, xb, ya, yb = max(xa, clip[0] - 2), min(xb, clip[2] + 2), max(ya, clip[1] - 2), min(yb, clip[3] + 2)
        k_lo, k_hi = sorted(((ya - by) / ay, (yb - by) / ay))
        idx = self.off_near(p, (xa - bx) / ax, (xb - bx) / ax, k_lo - 1, k_hi + 1)
        if only is not None and lifted:
            mine = np.isin(p["owner"] if idx is None else p["owner"][idx], list(lifted)) == only
            idx = np.flatnonzero(mine) if idx is None else idx[mine]
        s, e, k = (p[c] for c in "sek") if idx is None else (p[c][idx] for c in "sek")
        x0, x1 = np.round(s * ax + bx), np.round(e * ax + bx)
        y0 = np.round((k + 0.5) * ay + by)
        y1 = np.maximum(np.round((k - 0.5) * ay + by), y0 + 1)
        on = ~((x1 < kb) | (x0 > w) | (y1 < top) | (y0 > h))
        if clip:
            on &= ~((x1 < clip[0]) | (x0 >= clip[2]) | (y1 < clip[1]) | (y0 >= clip[3]))
        on = np.flatnonzero(on)
        if not len(on):
            return None
        code = p["code"][2][on if idx is None else idx[on]]
        left, right = int(kb) - 2, int(w) + 2
        x0, x1 = np.maximum(x0[on], left).astype(np.int64), np.minimum(x1[on], right).astype(np.int64)
        return x0, y0[on].astype(np.int64), np.maximum(x1 - 1, x0), y1[on].astype(np.int64) - 1, code

    def main_rects(self, w, h, clip=None, area=None, only=None, draft="with"):
        """On-screen notes as (x0, y0, x1, y1, colour) rectangles, exact repeats skipped. clip: only notes touching this
        part of the screen. area: as if the note area were there. only: True = selected only, False = rest. draft: with
        / without / alone."""
        app, ppq = self.app, self.app.ppq
        if only is None and app._bg_notes and getattr(self, "_hide_sels", False):
            only = False  # background notes: the selected shapes' old ones come along
        if only is False and getattr(self, "copy_src", None):  # Ctrl+drag copies: their originals' notes come along
            only, draft = None, "without"
        lifted = self.on_top()
        ax, bx = self.sx / ppq, self.kb_w - self.view_t * self.sx + self.note_x_shift
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy
        kb, top, w, h = area or (self.kb_w, self.ruler_h, w, h)
        keys = np.arange(app.keys)
        row0, row1 = np.round((keys + 0.5) * ay + by).astype(np.int64), np.round((keys - 0.5) * ay + by).astype(np.int64)
        shown = ~((row1 < top) | (row0 > h))
        row1 = np.maximum(row1, row0 + 1)
        if clip:
            shown &= ~((row1 < clip[1]) | (row0 >= clip[3]))
        t_lo, t_hi = (self.x2t(clip[0] - 2) * ppq, self.x2t(clip[2] + 2) * ppq) if clip else (self.x2t(kb) * ppq,
                                                                                               self.x2t(w) * ppq)
        fast = loops()
        drafted = self.draft_notes() if only is None and draft != "without" else None
        kept = self.paint_order(fast) if fast and draft != "alone" else None
        main = None
        if draft == "alone":
            if drafted is None:
                return tuple(np.zeros(0, np.int64) for _ in range(5))
            main = tuple(np.zeros(0, np.int64) for _ in range(4))
        if kept is not None:  # compiled loops: notes in painting order
            (s, e, k, c, first, longest), others = kept
            held = self.paint_ends("fast", s, s, e, k, lambda: np.repeat(np.arange(len(first) - 1), np.diff(first)))
            if held is not None:  # Sustain: held notes painted only where shown
                e, longest, cut = held
                c = self.cut_colours(c, cut)
            b0, b1 = 0, len(first) - 1
            if only is not None and lifted:
                b0, b1 = (others, b1) if only else (0, others)
            # Same notes as visible_notes(); before `short` only long notes can reach the view.
            long, most = self.long_of(s, e)
            short = t_lo - most - 1 / ax - 1 if ax > 0 and len(long) else -math.inf
            args = (s, e, k, c, first, b0, b1, t_lo - longest, float(t_hi), float(ax), float(bx), float(kb), float(w),
                    np.ascontiguousarray(shown, bool), bool(clip), float(clip[0]) if clip else 0.0,
                    float(clip[2]) if clip else 0.0, long, float(short))
            if drafted is None:
                left, right = int(kb) - 2, int(w) + 2
                return fast.order_rects(*args[:-2], left, right, app.keys, row0, row1, *args[-2:])
            main = fast.order_screen(*args)
        sels = list(lifted)

        def screen(notes, color, order, cut=None):
            """On-screen notes as x0, x1, key, colour. order: painting order (clicks pick the same top note); cut: notes
            whose ends get NO_END."""
            key = notes[:, 2]
            # same sums as per note: same pixels
            x0, x1 = np.round(notes[:, 0] * ax + bx), np.round(notes[:, 1] * ax + bx)
            on = ~((x1 < kb) | (x0 > w)) & shown[key]
            if clip:
                on &= ~((x1 < clip[0]) | (x0 >= clip[2]))
            on = np.flatnonzero(on)
            if order and len(on):
                # stacked notes: stack_rule order, same as painting_order
                key_of = stack_keys(notes[on], sels, getattr(app, "behind_owner", None), stack_rule(app),
                                    self.every_slot())[0]
                on = on[np.argsort(key_of, kind="stable")]
                owner = notes[on, 5]
                cols = slot_colours(getattr(app, "picture_use10", False))
                color = note_colours(notes[on, 4], cols)
                pics = getattr(app, "picture_owners", ())
                if len(pics) and pics.any():  # placed picture's notes: their own colours
                    mine = pics[np.clip(owner, 0, len(pics) - 1)]
                    color = np.where(mine, PICTURE_GROUP + np.minimum(notes[on, 4], 15), color)
            elif order:
                color = np.zeros(0, np.int64)
            # low velocity = paler fill; velocity -1 = mask ghost
            vel = notes[on, 3]
            code = color * 32 + np.clip(vel, 0, 127) // 4
            if len(vel) and vel.min() < 0:
                code = np.where(vel < 0, ghost_code(color, vel), code)
            if cut is not None:
                code = np.where(cut[on], code | NO_END, code)
            return x0[on].astype(np.int64), x1[on].astype(np.int64), key[on], code

        if main is None:
            lo, hi = self.visible_range(t_lo, t_hi)
            notes = self.sorted_notes()[lo:hi]
            every = self.sorted_notes()
            back, rule = getattr(app, "behind_owner", None), stack_rule(app)
            held = self.paint_ends("plain", every, every[:, 0], every[:, 1], every[:, 2],
                                   lambda: stack_keys(every, sels, back, rule)[0], (frozenset(sels), back, rule))
            cut = None
            if held is not None:  # Sustain: held notes painted only where shown
                notes = notes.copy()
                notes[:, 1] = held[0][lo:hi]
                cut = held[2][lo:hi]
            if clip:
                keep = shown[np.clip(notes[:, 2], 0, app.keys - 1)]
                notes, cut = notes[keep], None if cut is None else cut[keep]
            if only is not None and lifted:
                keep = np.isin(notes[:, 5], sels) == only
                notes, cut = notes[keep], None if cut is None else cut[keep]
            main = screen(notes, None, True, cut)
        parts = [main]
        if drafted is not None:
            parts.append(screen(drafted, DRAFT, False))
        x0, x1, key, color = (np.concatenate(v) if len(v) > 1 else v[0] for v in zip(*parts))
        left, right = int(kb) - 2, int(w) + 2
        if fast and (not len(key) or (key.min() >= 0 and key.max() < app.keys)):
            return fast.last_on_pixels(*(np.ascontiguousarray(v, np.int64) for v in (x0, x1, key, color)),
                                       left, right, app.keys, row0, row1)
        x0, x1 = np.maximum(x0, left), np.minimum(x1, right)
        # Zoomed out: only the last note on each pixel is kept (notes up to 3 px).
        n = len(x0)
        if n > 1:
            size = x1 - x0
            small = np.flatnonzero((size < 4) & (size >= 0))
            spot = ((x0[small] - left) * app.keys + key[small]) * 4 + size[small]
            last = np.empty((right - left + 1) * app.keys * 4, np.int64)
            last[spot] = small  # repeated index: last write wins
            keep = np.ones(n, bool)
            keep[small] = last[spot] == small
            if not keep.all():
                x0, x1, key, color = x0[keep], x1[keep], key[keep], color[keep]
        # outline inside the note (user decided): last pixel before the end / next row
        return x0, row0[key], np.maximum(x1 - 1, x0), row1[key] - 1, color

    def paint_image(self, w, h, rows, cols, rects):
        """Grid and notes as one picture over the note area."""
        kb, top = int(self.kb_w), int(self.ruler_h)
        if w - kb < 1 or h - top < 1:
            return
        self._img = self.paint_region(rows, cols, rects, (kb, top, w, h))
        self.show_image()

    def show_image(self, moved=None, strips=()):
        """Put the picture on screen; with moved (dx, dy) and strips, only those strips are sent."""
        img = self._img
        ih, iw = img.shape[:2]
        if self._tiles is None or self._tiles.size != (iw, ih):
            self._tiles = Tiles(self, iw, ih)
            moved = self._shown = None
        if moved:
            self._tiles.move(*moved)
        elif self._shown is not None and self._shown.shape == img.shape:
            # send only the part that differs (sending pixels is slow)
            was = self._shown.reshape(ih, -1)
            rows = np.flatnonzero((was != img.reshape(ih, -1)).any(axis=1))
            strips = []
            if len(rows):
                y0, y1 = int(rows[0]), int(rows[-1]) + 1
                cols = np.flatnonzero((was[y0:y1] != img.reshape(ih, -1)[y0:y1]).any(axis=0)) // 3
                strips = [(int(cols[0]), y0, int(cols[-1]) + 1, y1)]
        else:
            strips = [(0, 0, iw, ih)]
        for x0, y0, x1, y1 in strips:
            self._tiles.put(img, x0, y0, x1, y1)
        self._shown = img
        self.place_tiles(int(self.kb_w), int(self.ruler_h))

    def place_tiles(self, x, y):
        """Puts the notes' tiles on the canvas at (x, y), at the bottom. Items already right stay: made again, Tk
        repaints every shape's line."""
        want = [(photo.photo, x + a, y + b) for photo, a, b in self._tiles.on_screen()]
        self._pic_placed = True
        have = self.__dict__.get("_pic_items")
        if (have is not None and len(have) == len(want)
                and all(p is q and (a, b) == (c, d) for (p, a, b), (q, c, d) in zip(have, want))
                and len(self.find_withtag("notespic")) == len(want)):
            return
        self.delete("notespic")
        for photo, a, b in want:
            self.create_image(a, b, image=photo, anchor="nw", tags="notespic")
        self.tag_lower("notespic")
        self._pic_items = want

    def pan_pixels(self, old, pic, w, h):
        """(dx, dy) the painted picture moves to show pic; None if not a whole-pixel pan under half the picture."""
        if old is None or self._img is None or old[0] is not pic[0] or old[1][0] != pic[1][0]:
            return None
        dx, dy = (old[1][1] - pic[1][1]) * self.sx, (pic[1][2] - old[1][2]) * self.sy
        if abs(dx - round(dx)) > 1e-6 or abs(dy - round(dy)) > 1e-6:
            return None
        dx, dy = round(dx), round(dy)
        ih, iw = self._img.shape[:2]
        if (dx, dy) == (0, 0) or abs(dx) > iw // 2 or abs(dy) > ih // 2:
            return None
        return dx, dy

    def repaint_rows(self, w, h, rows, cols, was):
        """Repaint only the changed grid rows; False when too many (then the whole picture is painted)."""
        kb, top = int(self.kb_w), int(self.ruler_h)
        if self._img is None or self._img.shape[:2] != (h - top, w - kb):
            return False
        spans = sorted((int(y0), int(y0) + 1 if y1 is None else int(y1)) for y0, y1, _ in set(was) ^ set(rows))
        strips = []
        for a, b in spans:
            a, b = max(a, top), min(b, h)
            if a >= b:
                continue
            if strips and a <= strips[-1][1]:
                strips[-1][1] = max(strips[-1][1], b)
            else:
                strips.append([a, b])
        if sum(b - a for a, b in strips) > (h - top) // 4:
            return False
        img = self._img.copy()  # a copy, not in place: show_image diffs against the shown one
        for a, b in strips:
            rects = self.note_rects(w, h, clip=(kb, a, w, b))
            img[a - top:b - top] = self.paint_region(rows, cols, rects, (kb, a, w, b))
        self._img = img
        self.show_image()
        return True

    def shift_image(self, w, h, rows, cols, dx, dy):
        """Picture moved by (dx, dy) pixels; paint the strips that come into view."""
        kb, top = int(self.kb_w), int(self.ruler_h)
        old = self._img
        ih, iw = old.shape[:2]
        img = np.empty_like(old)
        img[max(dy, 0):ih + min(dy, 0), max(dx, 0):iw + min(dx, 0)] = (
            old[max(-dy, 0):ih + min(-dy, 0), max(-dx, 0):iw + min(-dx, 0)])
        strips = []
        # one extra pixel row/column: the old edge sat under the keyboard or ruler
        if dx:
            strips.append((kb, top, kb + dx + 1, h) if dx > 0 else (w + dx, top, w, h))
        if dy:
            strips.append((kb, top, w, top + dy + 1) if dy > 0 else (kb, h + dy, w, h))
        for x0, y0, x1, y1 in strips:
            rects = self.note_rects(w, h, clip=(x0, y0, x1, y1))
            img[y0 - top:y1 - top, x0 - kb:x1 - kb] = self.paint_region(rows, cols, rects, (x0, y0, x1, y1))
        self._img = img
        self.show_image((dx, dy), [(x0 - kb, y0 - top, x1 - kb, y1 - top) for x0, y0, x1, y1 in strips])

    def grow_image(self, w, h, rows, cols, old, pic):
        """Slides the kept picture after a size change and paints only the new parts. Returns its new key, False = not
        that case, or nothing to do."""
        img = self._img
        if img is None or old[0] is not pic[0]:
            return False
        was, now = old[1], pic[1]
        if was[0][:5] != now[0][:5] or was[0][7:] != now[0][7:] or was[5] != now[5]:  # all but size and view must match
            return False
        # fractional slides snap to whole pixels; the real view is remembered so half-pixels don't add up
        at = self.__dict__.get("_grow_at")
        t0, top0 = at[1:] if at and at[0] is old else was[1:3]
        dx, dy = round((t0 - now[1]) * self.sx), round((now[2] - top0) * self.sy)
        kb, top = int(self.kb_w), int(self.ruler_h)
        oh, ow = img.shape[:2]
        nh, nw = h - top, w - kb
        if nw < 1 or nh < 1 or (nw <= ow and nh <= oh and not dx and not dy):
            return False
        # the part of the new picture the old one covers; skip the first row/column moved in (see shift_image)
        x0, y0 = max(dx + (dx > 0), 0), max(dy + (dy > 0), 0)
        x1, y1 = min(dx + ow, nw), min(dy + oh, nh)
        if x1 - x0 < nw // 2 or y1 - y0 < nh // 2:  # too little kept: paint whole
            return False
        new = np.empty((nh, nw) + img.shape[2:], img.dtype)
        new[y0:y1, x0:x1] = img[y0 - dy:y1 - dy, x0 - dx:x1 - dx]
        for a, b, c, d in ((0, 0, x0, nh), (x1, 0, nw, nh), (x0, 0, x1, y0), (x0, y1, x1, nh)):
            if c > a and d > b:
                region = (kb + a, top + b, kb + c, top + d)
                new[b:d, a:c] = self.paint_region(rows, cols, self.note_rects(w, h, clip=region), region)
        self._img = new
        t1, top1 = t0 - dx / self.sx, top0 + dy / self.sy  # the view the kept pixels really show
        if abs(t1 - now[1]) * self.sx > 1e-6 or abs(top1 - now[2]) * self.sy > 1e-6:
            pic = (pic[0], pic[1] + ("rough",))  # rough: repainted whole by the next redraw that isn't a held step
        self._grow_at = (pic, t1, top1)
        self.show_image()
        return pic

    def carried(self):
        """Offset (dx, dy, apart) of the carried notes on screen, in pixels; apart: not all went as far. None when
        nothing is carried."""
        app = self.app
        if self.draft or not (app.notes_late and app.show_notes.get()):
            return None
        if not (self.drag and self.drag[0] == "move") and not (app._bg_notes and app.sels):
            return None  # after an edit: the background notes of the selected shapes go along too
        got = set()
        for j in self.carry_from():
            r = self.carry_ref(j)
            if j >= len(app.shapes) or r >= len(app.rendered_pts):
                return None
            (b, p), (b0, p0) = app.shapes[j]["pts"][0], app.rendered_pts[r]
            got.add((round((b - b0) * self.sx), round((p0 - p) * self.sy)))
        if not got:
            return None
        if not (self.drag and self.drag[0] == "move") and self.turned_since():
            return 0, 0, "hide"  # turned or skewed: old notes can't slide or stretch to fit, so none show until the new
            # ones come (user 2026-11-25)
        if not (self.drag and self.drag[0] == "move") and (len(got) > 1 or self.stretched()):
            return 0, 0, "stretch"  # background notes, resized or moved apart: stretched rough picture
        return (*min(got), len(got) > 1)

    def turned_since(self):
        """True when a carried shape was turned or skewed since its notes were made."""
        app = self.app
        key = (app.shapes_gen, id(getattr(app, "rendered_frames", None)), frozenset(app.sels))
        got = getattr(self, "_turned_memo", None)
        if got is None or got[0] != key:  # asked at every redraw: worked out once per change
            got = self._turned_memo = (key, self._turned_since())
        return got[1]

    def _turned_since(self):
        app = self.app
        frames = getattr(app, "rendered_frames", None) or []
        for j in self.carry_from():
            r = self.carry_ref(j)
            if j >= len(app.shapes) or r >= len(frames):
                return False
            old, new = frames[r], app.shapes[j].get("pts") or ()
            if len(old) != len(new):
                return True
            if len(old) < 2:
                continue
            o, n = np.asarray(old, np.float64), np.asarray(new, np.float64)
            for axis in (0, 1):
                a, b = o[:, axis], n[:, axis]
                if np.ptp(a) < 1e-12:  # all on one line: still a line after a move or resize
                    if np.ptp(b) > 1e-9:
                        return True
                    continue
                k = np.ptp(b) / np.ptp(a) * (1 if (b[np.argmax(a)] - b[np.argmin(a)]) >= 0 else -1)
                if np.abs(b - (b[0] + (a - a[0]) * k)).max() > 1e-6 * max(1.0, np.ptp(b)):
                    return True
        return False

    def stretched(self):
        """True when a carried shape was resized since its notes were made."""
        app = self.app
        boxes = getattr(app, "rendered_boxes", None) or []
        for j in self.carry_from():
            r = self.carry_ref(j)
            if j >= len(app.shapes) or r >= len(boxes):
                return False
            (a0, a1, c0, c1), (b0, b1, d0, d1) = boxes[r], pts_box(app.shapes[j])
            if abs((a1 - a0) - (b1 - b0)) > 1e-9 or abs((c1 - c0) - (d1 - d0)) > 1e-9:
                return True
        return False

    def stretched_pic(self, w, h):
        """Paints the carried notes stretched into the shapes' new boxes, as one faint picture (user 2026-11-17: rough
        notes while it's still worked on). Cached until the view or the shapes change."""
        app = self.app
        orig = self.carry_from()
        boxes = app.rendered_boxes
        maps = {j: (boxes[self.carry_ref(j)], pts_box(app.shapes[j])) for j in orig
                if j < len(app.shapes) and self.carry_ref(j) < len(boxes)}
        key = (id(app.drawn), tuple(sorted(maps.items())), self.sx, self.sy, self.view_t, self.view_top, w, h)
        got = getattr(self, "_rough", None)
        if got is None or got[0] != key:
            got = self._rough = (key, self.rough_photos(w, h, maps))
        for photo, x0, y0 in got[1]:
            self.create_image(x0, y0, image=photo, anchor="nw")

    def rough_photos(self, w, h, maps):
        app = self.app
        kb, top = int(self.kb_w), int(self.ruler_h)
        d = app.drawn
        if not maps or not len(d):
            return []
        n = int(max(maps)) + 1
        mine = np.zeros(n, bool)
        st, ot, nt, sk, ok, nk = (np.ones(n) if i in (0, 3) else np.zeros(n) for i in range(6))
        for j, ((a0, a1, c0, c1), (b0, b1, e0, e1)) in maps.items():
            mine[j] = True
            st[j] = (b1 - b0) / (a1 - a0) if a1 - a0 > 1e-9 else 1.0
            sk[j] = (e1 - e0) / (c1 - c0) if c1 - c0 > 1e-9 else 1.0
            ot[j], nt[j], ok[j], nk[j] = a0 * app.ppq, b0 * app.ppq, c0, e0
        owner = d[:, 5]
        sel = (owner >= 0) & (owner < n)
        sel[sel] = mine[owner[sel]]
        rows = d[sel]
        if not len(rows):
            return []
        o = rows[:, 5]
        start = nt[o] + (rows[:, 0] - ot[o]) * st[o]
        out = rows.copy()
        out[:, 0] = np.round(start)
        out[:, 1] = out[:, 0] + np.maximum(np.round((rows[:, 1] - rows[:, 0]) * st[o]), 1)
        out[:, 2] = np.clip(np.round(nk[o] + (rows[:, 2] - ok[o]) * sk[o]), 0, app.keys - 1)
        got = self.row_rects(out, w, h)
        if got is None:
            return []
        on, x0, y0, x1, y1 = got
        slot = out[on, 4]
        color = note_colours(slot, slot_colours(getattr(app, "picture_use10", False)))
        pics = getattr(app, "picture_owners", ())
        if len(pics) and pics.any():
            color = np.where(pics[np.clip(out[on, 5], 0, len(pics) - 1)], PICTURE_GROUP + np.minimum(slot, 15), color)
        code = color * 32 + np.clip(out[on, 3], 0, 127) // 4
        rects = (x0, y0, x1, y1, code)
        rx0, ry0 = max(int(x0.min()), kb), max(int(y0.min()), top)
        rx1, ry1 = min(int(x1.max()) + 1, w), min(int(y1.max()) + 1, h)
        if rx1 <= rx0 or ry1 <= ry0:
            return []
        at, rgb = self.note_pixels(rects, (rx0, ry0, rx1, ry1))
        bg = np.array([int(look.ROLL_BG[i:i + 2], 16) for i in (1, 3, 5)], np.float64)  # faded toward the background
        px = np.zeros(((ry1 - ry0) * (rx1 - rx0), 4), np.uint8)
        px[at, :3] = np.round(np.asarray(rgb, np.float64) * ROUGH_STRENGTH + bg * (1 - ROUGH_STRENGTH))
        px[at, 3] = 255
        return [(photo, rx0 + x, ry0 + y) for photo, x, y
                in see_through_strips(self, px.reshape(ry1 - ry0, rx1 - rx0, 4))]

    def carry_from(self):
        """The shapes whose old notes are carried: the dragged ones, else the selected ones after an edit."""
        if self.drag and self.drag[0] == "move":
            return self.drag[2]
        app = self.app
        if app._bg_carry is None or app._bg_carry[0] != app.sels:
            d = self._carry_pic  # just let go of a drag: keep its picture
            same = d is not None and set(d["orig"]) == set(app.sels)
            app._bg_carry = (frozenset(app.sels), d["orig"] if same else sorted(app.sels))
        return app._bg_carry[1]

    def paint_carried(self, w, h, rows, cols, fixed, dx, dy, apart=False):
        """Paints the view during a drag: other notes once, the dragged shapes' old notes as one picture slid (dx, dy)
        each move. apart: only their lines, until the notes catch up (user: one slid picture put some notes in the wrong
        place)."""
        app = self.app
        kb, top = int(self.kb_w), int(self.ruler_h)
        key = (fixed, self.view_t, self.view_top, tuple(rows), tuple(cols))
        c = self._carry
        if c is None or c["rendered"] is not app.drawn or c["key"] != key:
            c = self._carry = {"rendered": app.drawn, "key": key, "area": None, "base": None}
            rects = self.note_rects(w, h, only=False)
            if (len(app.drawn) > w * h // 2000 or app.loaded is not None
                    or (self.hidden_shade() and row_overlap(rects))):  # as redraw paints them: a loaded MIDI's notes
                # live only in the picture, else they vanish every other frame
                c["base"] = self.paint_region(rows, cols, rects, (kb, top, w, h), ring=False)
        if c["base"] is not None:
            if self._shown is c["base"] and self._tiles is not None:
                self.place_tiles(kb, top)  # nothing new to send
            else:
                self._img = c["base"]
                self.show_image()
        else:
            self._tiles = self._img = None
            self.keep_grid(w, h, rows, cols)
            colors = note_tables(app.picture_pal)[0]
            for x0, y0, x1, y1, color in zip(*(v.tolist() for v in self.note_rects(w, h, only=False))):
                fill, edge = colors[color & (NO_END - 1)]
                self.create_rectangle(x0, y0, x1, y1, fill=fill, outline=edge)
        if not apart:
            self.carried_pic(w, h, fixed, dx, dy)

    def _carry_rested(self):
        self._carry_job = None
        if self.app._bg_notes:
            self.request_redraw()

    def carried_pic(self, w, h, fixed, dx, dy):
        """The carried shapes' old notes as a see-through picture, slid (dx, dy) px."""
        app = self.app
        kb, top = int(self.kb_w), int(self.ruler_h)
        iw, ih = w - kb, h - top
        # The picture holds the notes' part of the screen and around it, kept for the whole drag at this view: slid from
        # ref (remaking took ~0.2 s a move, zoomed-in spam shape); whole-pixel scrolls slide it too (shift_image).
        orig = self.carry_from()
        view = fixed[:7]
        d = self._carry_pic
        if d is not None and (d["orig"] is not orig or d["view"] != view):
            d = None
        if d is not None:
            got = {(round((app.shapes[j]["pts"][0][0] - b0) * self.sx), round((p0 - app.shapes[j]["pts"][0][1]) * self.sy))
                   for j, (b0, p0) in d["ref"].items()}
            vx, vy = (d["at"][0] - self.view_t) * self.sx, (self.view_top - d["at"][1]) * self.sy
            dx, dy = min(got)
            dx, dy = dx + round(vx), dy + round(vy)
            a = d["area"]
            if (len(got) > 1 or abs(vx - round(vx)) > 1e-6 or abs(vy - round(vy)) > 1e-6
                    or a[0] > kb - dx or a[1] > top - dy or a[2] < w - dx or a[3] < h - dy):
                d = None
        now = time.perf_counter()
        was = getattr(self, "_carry_view", None)
        if was != view:
            self._carry_view, self._zoomed_at = view, now if was is not None else 0.0
        if d is None and self._hide_sels and now - self._zoomed_at < CARRY_REST_S:
            # zoomed: made once the zoom rests, so each step stays quick
            if not getattr(self, "_carry_job", None):
                self._carry_job = self.after(int(CARRY_REST_S * 1000) + 10, self._carry_rested)
            self._carry_pic = None
            return
        if d is None:
            if self.drag and self.drag[0] == "move":  # a drag: half a screen around it, slid without remaking
                a = (kb - dx - iw // 2, top - dy - ih // 2, w - dx + iw // 2, h - dy + ih // 2)
            else:  # after an edit: only what's on screen (a quarter of the work)
                a = (kb - dx, top - dy, w - dx, h - dy)  # a drag starting meanwhile remakes it, as above
            d = self._carry_pic = {"orig": orig, "view": view, "area": a, "photo": [], "at": (self.view_t, self.view_top),
                                   "ref": {j: app.rendered_pts[self.carry_ref(j)] for j in orig}}
            rects = self.note_rects(w, h, area=a, only=True)
            if len(rects[0]):
                x0, y0 = max(int(rects[0].min()), a[0]), max(int(rects[1].min()), a[1])
                x1, y1 = min(int(rects[2].max()) + 1, a[2]), min(int(rects[3].max()) + 1, a[3])
                if x1 > x0 and y1 > y0:
                    at, rgb = self.note_pixels(rects, (x0, y0, x1, y1))
                    px = np.zeros(((y1 - y0) * (x1 - x0), 4), np.uint8)
                    px[at, :3] = rgb
                    px[at, 3] = 255
                    d["photo"] = [(photo, x0 + x, y0 + y) for photo, x, y
                                  in see_through_strips(self, px.reshape(y1 - y0, x1 - x0, 4))]
        for photo, x0, y0 in d["photo"]:
            self.create_image(x0 + dx, y0 + dy, image=photo, anchor="nw")

    def paint_drafted(self, w, h, rows, cols):
        """Picture while a shape is drawn over many notes: others painted once, the shape each move; False: few
        notes."""
        app = self.app
        kb, top = int(self.kb_w), int(self.ruler_h)
        if w - kb < 1 or h - top < 1:
            return False
        region = (kb, top, w, h)
        key = (frozenset(app.sels), self.sx, self.sy, kb, top, w, h, self.view_t, self.view_top, tuple(rows),
               tuple(cols), app.keys, app.ppq)
        c = self._draft_base
        if c is None or c[0] is not app.drawn or c[1] != key:
            rects = self.note_rects(w, h, draft="without")
            # above this, a picture either way (see redraw)
            base = (self.paint_region(rows, cols, rects, region, ring=False)
                    if len(rects[0]) > w * h // 2000 or app.loaded is not None else None)
            c = self._draft_base = (app.drawn, key, base)
        if c[2] is None:
            return False
        img = c[2].copy()
        self.paint_rects(img, self.note_rects(w, h, draft="alone"), region)
        self._img = img
        self.show_image()
        return True

    @stale_ok
    def paint_exact(self):
        """Repaints the whole picture (after it was slid with the view)."""
        if self._exact:
            self.after_cancel(self._exact)
        self._exact = None
        self._note_pic = None
        self.request_redraw()

    def paint_region(self, rows, cols, rects, region, ring=True):
        """Grid and notes of region (x0, y0, x1, y1) as a pixel array (rows, columns, RGB); ring: the selected notes'
        red line over them."""
        kb, top, w, h = region
        iw, ih = w - kb, h - top
        rgb = {}

        def px(color):
            if color not in rgb:
                rgb[color] = bytes.fromhex(color[1:])
            return rgb[color]

        # each pixel row: its colour, the column lines on top
        row_color = [look.ROLL_BG] * ih
        for y0, y1, color in rows:
            a = int(y0) - top
            b = a + 1 if y1 is None else int(y1) - top
            for y in range(max(a, 0), min(b, ih)):
                row_color[y] = color
        patterns = {}
        dark = getattr(self, "dark_x", None)  # pixels left of the start (Space) are darker
        dark = None if dark is None else min(iw, max(0, int(dark) - kb))
        for color in set(row_color):
            line = bytearray(px(color) * iw)
            for x, c in cols:
                x = int(x) - kb
                if 0 <= x < iw:
                    line[x * 3:x * 3 + 3] = px(c)
            if dark:
                shaded = bytearray(px(look.space_shade(color)) * dark)
                for x, c in cols:
                    x = int(x) - kb
                    if 0 <= x < dark:
                        shaded[x * 3:x * 3 + 3] = px(look.space_shade(c))
                line[:dark * 3] = shaded
            patterns[color] = bytes(line)
        img = np.frombuffer(b"".join(patterns[c] for c in row_color), np.uint8).reshape(ih, iw, 3).copy()
        loaded = getattr(self.app, "loaded", None) is not None and self.app.show_notes.get()
        tl = getattr(self.app, "track_list", None)
        if loaded and tl is not None and tl.current is not None and tl.current < 0:
            # a loaded track highlighted: Spiderweb's faint notes go under it, the loaded ones over; the red line over
            # both.
            self.paint_rects(img, rects, region, False)
            self.paint_loaded(img, region)
            at = self.ring_pixels(region) if ring else None
            if at is not None:
                img.reshape(-1, 3)[at] = RING_RGB
            return img
        if loaded:
            self.paint_loaded(img, region)  # a loaded MIDI's notes: under Spiderweb's own
        self.paint_rects(img, rects, region, ring)
        return img

    def paint_rects(self, img, rects, region, ring=True):
        """Paints note_rects' notes over img inside region, then the ring."""
        fast = loops()
        if fast:  # compiled loops: colours go straight in, no pixel list between
            pal = getattr(getattr(self, "app", None), "picture_pal", None)
            fast.paint_notes(img.reshape(-1, 3), *(int(v) for v in region),
                             *(np.ascontiguousarray(v, np.int64) for v in rects), note_tables(pal)[1],
                             self.hidden_shade())
        else:
            at, colors = self.note_pixels(rects, region)
            img.reshape(-1, 3)[at] = colors
        at = self.ring_pixels(region) if ring else None
        if at is not None:
            img.reshape(-1, 3)[at] = RING_RGB

    def hidden_shade(self):
        """The Look option "Show hidden note starts / ends" (off by default, user 2026-10-31); off in the Hz window."""
        var = getattr(getattr(self, "app", None), "hidden_shade", None)
        return bool(var.get()) if var is not None else False

    def note_pixels(self, rects, region):
        """Pixels of note_rects' notes inside region: (where, colours); where = row * width + column."""
        kb, top, w, h = region
        fast, shade = loops(), self.hidden_shade()
        if fast:
            (top_px, half), idx = self.top_pixels(fast, rects, region, shade), np.arange(len(rects[0]))
        else:
            (top_px, half), idx = self.top_pixels_numpy(rects, region, shade)
        at = np.flatnonzero(top_px >= 0)
        k = top_px[at]
        pal = getattr(getattr(self, "app", None), "picture_pal", None)  # the Hz window shares this, no pictures
        rgb = note_tables(pal)[1]
        code = rects[4][idx][k >> 1] & (NO_END - 1)
        colors = rgb[code, k & 1]
        shade = np.flatnonzero(half[at] & ~k & 1)  # a fill pixel where a note under it starts or ends
        if len(shade):
            colors[shade] = (rgb[code[shade], 0].astype(np.int64) + rgb[code[shade], 1]) // 2
        return at, colors

    @staticmethod
    def top_pixels(fast, rects, region, shade=False):
        """note_pixels' (top_px, half) from the compiled loop."""
        kb, top, w, h = (int(v) for v in region)
        top_px = np.full((h - top) * (w - kb), -1, np.int64)
        half = np.zeros(len(top_px), np.uint8)
        fast.note_top(top_px, half, kb, top, w, h, *(np.ascontiguousarray(v, np.int64) for v in rects), bool(shade))
        return top_px, half

    def top_pixels_numpy(self, rects, region, shade=False):
        """Per pixel: the top note's number in idx * 2 (+1 on its outline), -1 for none; half: a note under it has a
        start / end column there (real ends only)."""
        kb, top, w, h = region
        iw, ih = w - kb, h - top
        # Same pixels as a canvas rectangle with a 1 px outline (x0..x1, y0..y1 inclusive).
        x0, y0, x1, y1, color = rects
        cx0, cx1 = np.maximum(x0, kb), np.minimum(x1 + 1, w)
        cy0, cy1 = np.maximum(y0, top), np.minimum(y1 + 1, h)
        n, rh = cx1 - cx0, cy1 - cy0
        seen = (n > 0) & (rh > 0)
        idx = np.nonzero(seen)[0]
        x0, y0, x1, y1, cx0, cx1, cy0, cy1, n, rh = (v[seen] for v in (x0, y0, x1, y1, cx0, cx1, cy0, cy1, n, rh))
        real_end = (color[seen] & NO_END) == 0
        solid = (x1 - x0 < 2) | (y1 - y0 < 2)  # too small for a fill: all outline
        top_px = np.full(ih * iw, -1, np.int64)  # note number * 2 + outline flag; highest wins
        ends = np.full(ih * iw, -1, np.int64)  # highest note number with a start / end column here
        small = n * rh < 256
        i = np.nonzero(small)[0]
        if len(i):
            r = np.repeat(i, rh[i])  # one entry per pixel row of each note
            ry = cy0[r] + np.arange(len(r)) - np.repeat(np.cumsum(rh[i]) - rh[i], rh[i])
            p = np.repeat(np.arange(len(r)), n[r])
            ri = r[p]
            x = cx0[ri] + np.arange(len(p)) - np.repeat(np.cumsum(n[r]) - n[r], n[r])
            y = ry[p]
            outline = (solid[ri] | (y == y0[ri]) | (y == y1[ri]) | ((x == x0[ri]) & (cx0[ri] == x0[ri]))
                       | ((x == x1[ri]) & (cx1[ri] == x1[ri] + 1)))
            at = (y - top) * iw + (x - kb)
            np.maximum.at(top_px, at, ri * 2 + outline)
            if shade:
                col = (((x == x0[ri]) & (cx0[ri] == x0[ri])) | ((x == x1[ri]) & (cx1[ri] == x1[ri] + 1)
                                                                & real_end[ri]))
                np.maximum.at(ends, at[col], ri[col])
        # big notes: as blocks, fill first, outline over it
        grid, egrid = top_px.reshape(ih, iw), ends.reshape(ih, iw)
        big = np.nonzero(~small)[0]
        for k, a, b, c, d, ya, yb, xa, xb, full, real in zip(big.tolist(), *(v[big].tolist() for v in (
                cy0 - top, cy1 - top, cx0 - kb, cx1 - kb, y0 - top, y1 - top, x0 - kb, x1 - kb, solid, real_end))):
            np.maximum(grid[a:b, c:d], k * 2 + full, out=grid[a:b, c:d])
            if shade and c == xa:
                np.maximum(egrid[a:b, c], k, out=egrid[a:b, c])
            if shade and d == xb + 1 and real:
                np.maximum(egrid[a:b, d - 1], k, out=egrid[a:b, d - 1])
            if not full:
                edge = k * 2 + 1
                for yy in (ya, yb):
                    if a <= yy < b:
                        np.maximum(grid[yy, c:d], edge, out=grid[yy, c:d])
                if c == xa:
                    np.maximum(grid[a:b, c], edge, out=grid[a:b, c])
                if d == xb + 1:
                    np.maximum(grid[a:b, d - 1], edge, out=grid[a:b, d - 1])
        # a fill pixel with a start / end column from a note under the top one
        half = ((top_px >= 0) & ((top_px & 1) == 0) & (ends >= 0)).astype(np.uint8)
        return (top_px, half), idx

    def _create(self, *args):
        """Records each canvas item made while keep_lines draws."""
        item = super()._create(*args)
        got = self.__dict__.get("_collect")
        if got is not None:
            got.append(item)
        return item

    def keep_lines(self, old, key, arrays, draw):
        """Keeps the lines draw(tags) makes on the canvas; old: last redraw's {key: (arrays, tag, items)}; arrays held
        so their id isn't reused. Returns (tag, made now) or None. Item numbers kept: Tk's tag lookup costs ~0.7 s at
        4,000 shapes."""
        key = (key, id(arrays))
        got = old.pop(key, None)
        if key in self._lines:  # twice the same key: drawn, not kept
            draw(())
            return None
        made = got is None or got[0] is not arrays
        if made:
            if got and got[2]:
                self.delete(*got[2])
            tag = "lines%d" % next(LINE_TAGS)
            self._collect = []
            try:
                draw(("kept", tag))
                items = tuple(self._collect)
            finally:
                self._collect = None
            got = (arrays, tag, items)
        self._lines[key] = got
        return (got[1], made) if got[2] else None

    def raise_on_top(self, *tags):
        """tag_raise each tag in turn, skipped when the canvas top is already in that order (Tk repaints raised items
        even when they don't move: ~55 ms a step at 4,000 shapes). Nothing inside a redraw."""
        if self.__dict__.get("_raise_later"):
            return
        want = []
        for tag in tags:
            got = self.find_withtag(tag)
            if got:
                drop = set(got)
                want = [i for i in want if i not in drop] + list(got)
        if not want:
            return
        if len(want) <= 64 and not self.find_above(want[-1]) and all(
                self.find_above(a) == (b,) for a, b in zip(want, want[1:])):
            return
        for tag in tags:
            self.tag_raise(tag)

    def stack_lines(self, order):
        """Puts the new lines among the kept ones (order: bottom to top), each above the one before. Kept ones in order
        aren't moved."""
        order = [o for o in order if o]
        old, self._line_order = self.__dict__.get("_line_order", []), [tag for tag, _ in order]
        kept = [tag for tag, made in order if not made]
        if not kept:
            if order and self.find_withtag("frame"):  # all new: under the keyboard and ruler
                self.tag_lower("kept", "frame")
            return
        was = set(kept)
        same = kept == [tag for tag in old if tag in was]
        for k, (tag, made) in enumerate(order):
            if k and (made or not same):
                self.tag_raise(tag, order[k - 1][0])
            elif made:
                self.tag_lower(tag, kept[0])

    def draw_origins(self, sh, picked, tags=()):
        """Draws the formula curves of a funnel or custom shape, faint and dashed, as drawn."""
        knives = piece_knives(sh) if sh["kind"] == "funnel" else None  # a funnel piece: its side only
        for path in ((clip_strokes(funnel_origins(sh), knives) if knives else funnel_origins(sh))
                     if sh["kind"] == "funnel" else (p for _, p in self.origin_strokes(sh))):
            self.create_line(*[v for b, p in path for v in (self.t2x(b), self.p2y(p))], width=1,
                             fill=look.ORIGIN_PICKED if picked else look.ORIGIN, dash=(6, 4), tags=tags)

    def draw_even_landing(self):
        """Even steps (user asked): a selected shape being dragged freely gets a thin faded line where its corners land
        on let go."""
        self.delete("even_landing")
        app = self.app
        memo = self.__dict__.setdefault("_landing_memo", {})  # worked out once per drawing (a pan step redrew it: 22 ms
        # for a 2000-point outline)
        for i in app.sels:
            sh = app.shapes[i] if i < len(app.shapes) else None
            if not sh or sh.get("kind") != "custom" or not even_on(sh) or not stores_snap(sh):
                continue  # a sliced piece or polygon keeps its own lines: no landing line
            key = json.dumps([sh["strokes"], sh["pts"], sh["gate"], sh.get("align"), sh.get("range"), sh.get("fill"),
                              app.ppq], sort_keys=True)
            if key not in memo:
                if len(memo) > 16:
                    memo.clear()
                strokes = shown_strokes(sh, app.ppq) if "_even" in even_version(sh, app.ppq) else None
                memo[key] = (None if strokes is None or same_drawing(sh["pts"], strokes, sh["pts"], sh["strokes"])
                             else strokes)  # a Range by keys: the bent sides
            if memo[key] is not None:
                self.draw_path(dict(sh, strokes=memo[key]), look.EVEN_LANDING, 1, tags="even_landing")

    def draw_path(self, sh, color, width, dash=None, tags=()):
        if "notes" in sh:  # pasted notes: their box, thin and dashed
            width, dash = 1, (4, 3)
        ax, bx = self.sx, self.kb_w - self.view_t * self.sx
        ay, by = -self.sy, self.ruler_h + self.view_top * self.sy
        view = (self.kb_w - 20, self.ruler_h - 20, self.winfo_width() + 20, self.winfo_height() + 20)
        cuts = ([role_of(st) == "cut" for st in sh["strokes"]] if sh["kind"] == "custom" and not sh.get("text")
                else ())
        for k, path in enumerate(cached_arrays(sh)):
            if k < len(cuts) and cuts[k]:  # a fill line (no notes of its own): thin, dashed
                for coords, _ in screen_lines(path, ax, bx, ay, by, view):
                    self.create_line(*coords, fill=color, width=1, dash=(2, 3), tags=tags)
                continue
            for coords, size in screen_lines(path, ax, bx, ay, by, view):
                # dashed: never one thick line; a long one reaching off screen froze Windows.
                if width == 1 or size < THICK_MOST and not dash:
                    self.create_line(*coords, fill=color, width=width, dash=dash, tags=tags)
                    continue
                # long thick line: Windows is very slow with thick lines of thousands of points: draw thin ones a pixel
                # apart.
                self.create_line(*coords, fill=color, width=1, dash=dash, tags=tags)
                # centred like a real thick line: 4 px = -1 .. +2
                shifts = [k for k in range(-((width - 1) // 2), width // 2 + 1) if k]
                for dx, dy in [(k, 0) for k in shifts] + [(0, k) for k in shifts]:
                    self.create_line(*[v + (dx if n % 2 == 0 else dy) for n, v in enumerate(coords)], fill=color,
                                     width=1, dash=dash, tags=tags)
        if sh["kind"] == "custom" and sh.get("fill") in ("fill", "spam"):
            for (b0, p0), (b1, p1) in gap_lines(sh):  # straight lines closing gaps in its outline, dashed
                self.create_line(b0 * ax + bx, p0 * ay + by, b1 * ax + bx, p1 * ay + by, fill=color, width=1,
                                 dash=(4, 3), tags=tags)

    def part_colors(self):
        """Colour of each highlighted curve: the clicked one purple, its linked ones teal."""
        got = self.funnel_parts()
        if not got:
            return {}
        main = self.app.part_main
        main = main[1:] if main and main[0] == "curve" and main[1:] in got[2] else None
        return {c: PART_COLOR if main in (None, c) else TWIN_COLOR for c in got[2]}

    def draw_parts(self):
        """Draws the selected funnel's highlighted lines and curves, under the handles."""
        got = self.funnel_parts()
        if not got:
            return
        sh, lines, _ = got
        colors = self.part_colors()
        paths = [(funnel_lines(sh)[n], PART_COLOR) for n in lines]
        paths += [(c, colors[k, end]) for k, end, c, _ in funnel_curves(sh) if (k, end) in colors]
        for path, color in paths:
            self.create_line(*[v for b, p in path for v in (self.t2x(b), self.p2y(p))], fill=color,
                             width=max(4, round(4 * self.scale)), capstyle="round", joinstyle="round")

    def centre_mark(self, line=None):
        """Ring-and-cross centre picture as a PhotoImage, drawn pixel by pixel (Tk's lines and ovals land a pixel off),
        cached per scale and colours; line = its colour."""
        s, fill, line = self.scale, look.HANDLE_FILL, line or look.HANDLE
        marks = self.__dict__.setdefault("_centre_marks", {})
        if (s, fill, line) in marks:
            return marks[s, fill, line]
        q, c = 6 * s, round(10 * s)  # ring radius; arm length
        half = (max(1, round(1.5 * s)) - 1) // 2  # arms: 2 * half + 1 px wide, odd so they stay centred
        ring = half + 0.65
        e = max(1, round(s))  # white edge width
        m = c + e
        n = 2 * m + 1
        on = {(px, py) for py in range(n) for px in range(n)
              if (abs(py - m) <= half or abs(px - m) <= half) and max(abs(px - m), abs(py - m)) <= c
              or abs(math.hypot(px - m, py - m) - q) < ring}
        img = tk.PhotoImage(master=self, width=n, height=n)  # unset pixels stay see-through
        for py in range(n):
            for px in range(n):
                if (px, py) in on:
                    img.put(line, (px, py))
                elif any((px + a, py + b) in on for a in range(-e, e + 1) for b in range(-e, e + 1)):
                    img.put(fill, (px, py))
        marks[s, fill, line] = img
        return img

    def draw_handles(self, sh):
        s = self.scale
        # Handle lines: blue; a highlighted funnel curve's take its colour.
        colors = self.part_colors() if sh["kind"] == "funnel" else {}
        knives = (piece_knives(sh) if sh["kind"] == "funnel" else None) or []
        lines = ([(a, h, HANDLE_COLOR) for a, h in self.curve_handle_lines(sh)] if pen_shape(sh) else
                 [(a, h, colors.get(c, HANDLE_COLOR)) for a, h, c in funnel_handle_lines(sh)
                  if on_side(knives, *a)]  # funnel piece: its side only
                 if sh["kind"] == "funnel" else
                 [(a, h, HANDLE_COLOR) for a, h in self.stroke_handle_lines(sh)] if sh["kind"] == "custom" else [])
        lines.sort(key=lambda line: line[2] != HANDLE_COLOR)  # coloured ones drawn last, on top
        # skip handles off screen: patterned curves have tens of thousands
        x0, y0 = self.kb_w - 20 * s, self.ruler_h - 20 * s
        x1, y1 = self.winfo_width() + 20 * s, self.winfo_height() + 20 * s
        shown = []
        for a, h, color in lines:
            ax, ay, hx, hy = self.t2x(a[0]), self.p2y(a[1]), self.t2x(h[0]), self.p2y(h[1])
            if not (ax < x0 and hx < x0 or ax > x1 and hx > x1 or ay < y0 and hy < y0 or ay > y1 and hy > y1):
                shown.append((ax, ay, hx, hy, color))
        for width, edge in ((max(3, round(3.5 * s)), True), (max(1, round(1.5 * s)), False)):
            for ax, ay, hx, hy, color in shown:
                self.create_line(ax, ay, hx, hy, fill=look.HANDLE_FILL if edge else color, width=width)
        r = 4 * s
        handles = [hd for hd in self.handles(sh) if x0 <= self.t2x(hd[0]) <= x1 and y0 <= self.p2y(hd[1]) <= y1]
        if colors:
            handles.sort(key=lambda hd: isinstance(hd[2], tuple) and hd[2][0] != "start" and hd[2][1:3] in colors)
        for b, p, i, free in handles:
            x, y = self.t2x(b), self.p2y(p)
            color = HANDLE_COLOR
            if isinstance(i, tuple):
                kind = i[0]
                if kind == "pt":  # stroke point: small square
                    q = r - s
                    self.create_rectangle(x - q, y - q, x + q, y + q, fill=look.HANDLE_FILL, outline=STROKE_POINT_COLOR,
                                          width=2)
                    continue
                if kind == "centre":  # Nested centre point
                    self.create_image(round(x), round(y), image=self.centre_mark())
                    continue
                if kind == "ripple":  # Ripples source centre point; the picked one coloured
                    picked = i[1] == self.app.ripple_pick
                    self.create_image(round(x), round(y), image=self.centre_mark(PART_COLOR if picked else None))
                    continue
                if kind != "start":
                    color = colors.get(i[1:3], HANDLE_COLOR)
            elif pen_shape(sh):  # curve ends: squares, like a line's
                kind = "ctrl" if i % 3 else "anchor" if free else None
            elif sh["kind"] == "arc":  # arc's middle point: round, like an anchor
                kind = "anchor" if free else None
            else:
                kind = None
            if kind == "anchor":
                q = r + 1.5 * s
                self.create_oval(x - q, y - q, x + q, y + q, fill=look.HANDLE_FILL, outline=color,
                                 width=max(2, round(2 * s)))
                continue
            if kind == "ctrl":  # handle end: solid dot, white edge
                q = r + 0.5 * s
                self.create_oval(x - q, y - q, x + q, y + q, fill=color, outline=look.HANDLE_FILL,
                                 width=max(1, round(s)))
                continue
            if isinstance(i, tuple):  # curve start: diamond
                d = r + 2
                self.create_polygon(x, y - d, x + d, y, x, y + d, x - d, y, fill=look.HANDLE_FILL, outline=look.HANDLE,
                                    width=2)
                continue
            self.create_rectangle(x - r, y - r, x + r, y + r, fill=look.HANDLE_FILL,
                                  outline=look.HANDLE if free else look.HANDLE_FIXED, width=2)

    def draw_draft_points(self):
        """Draws the draft shape's points; a curve shows only its ends."""
        d = self.draft
        kind = d.get("draw") or d["kind"]
        if kind == "free":
            return
        pts = d["pts"]
        if kind == "curve":
            pts = [pts[0], pts[-1]]
        elif d["kind"] == "custom":  # custom shapes: the box's four corners
            (b0, p0), (b1, p1), (b2, p2) = pts
            pts = [pts[0], pts[1], [b1 + b2 - b0, p1 + p2 - p0], pts[2]]
        s = self.scale
        r = 4 * s
        for i, (b, p) in enumerate(pts):
            x, y = self.t2x(b), self.p2y(p)
            if kind == "arc" and i == 1 and len(pts) == 3:
                q = r + 1.5 * s
                self.create_oval(x - q, y - q, x + q, y + q, fill=look.HANDLE_FILL, outline=HANDLE_COLOR,
                                 width=max(2, round(2 * s)))
            else:
                self.create_rectangle(x - r, y - r, x + r, y + r, fill=look.HANDLE_FILL, outline=look.HANDLE_FIXED, width=2)

    def draw_keyboard(self, h):
        """Draws the piano keys for the visible rows."""
        kb, top = self.kb_w, self.ruler_h
        self.create_rectangle(0, top, kb, h, fill=look.KEY_WHITE, outline="", tags=("frame", "kbd"))
        if getattr(self, "room_keys", lambda: 0)():  # space past the keys: plain
            y_lo, y_hi = round(self.p2y(-0.5)), round(self.p2y(self.app.keys - 0.5))
            if y_lo < h:
                self.create_rectangle(0, y_lo, kb, h, fill=look.OUTSIDE_KEYS, outline="", tags=("frame", "kbd"))
            if y_hi > top:
                self.create_rectangle(0, top, kb, y_hi, fill=look.OUTSIDE_KEYS, outline="", tags=("frame", "kbd"))
        p_lo, p_hi = self.visible_pitches(h)
        font_size = max(7, min(11, int(self.sy * 0.6 / self.scale)))
        # keys outside the usual range are greyed (31-EDO: A0 to C8)
        edo = self.app.edo()
        usual = EDO_PIANO if edo else PIANO_88 if self.app.keys == KEYS[0] else range(KEYS[0])
        size, black, f = (EDO, EDO_BLACK, 13) if edo else (12, BLACK, 5)
        # 31-EDO: narrower keys for the names
        black_w, half_w = (0.45, 0.35) if edo else (0.6, 0)
        lit = self.app.gliss_picks() or ()  # Glissando's picked keys, lit
        held = self.held_key  # key held while picking: its own colour
        for p in range(p_lo, p_hi + 1):
            y0, y1 = self.row_y(p)
            n = p % size
            half = edo and n not in EDO_WHITE and n not in black  # 31-EDO half sharps / flats: narrower
            if p == held:
                self.create_rectangle(0, y0, kb, y1, fill=look.KEY_HELD, outline="", tags=("frame", "kbd"))
            elif p in lit and n not in black:
                self.create_rectangle(0, y0, kb, y1, fill=look.KEY_PICKED, outline="", tags=("frame", "kbd"))
            elif p not in usual:
                self.create_rectangle(0, y0, kb, y1, fill=look.KEY_OUTSIDE, outline="", tags=("frame", "kbd"))
            if n in black:
                self.create_rectangle(0, y0, kb * black_w, y1, fill=look.KEY_PICKED_BLACK if p in lit else
                                      look.KEY_BLACK if p in usual else look.KEY_BLACK_OUTSIDE, outline="", tags=("frame", "kbd"))
            elif half:
                self.create_rectangle(0, y0, kb * half_w, y1, fill=look.KEY_HALF if p in usual else look.KEY_HALF_OUTSIDE,
                                      outline="", tags=("frame", "kbd"))
            if n in (0, f):  # white border under C and F
                self.create_line(0, y1, kb, y1, fill=look.KEY_EDGE_C if n == 0 else look.KEY_EDGE_F, tags=("frame", "kbd"))
            white = n not in black and not half  # name only where there's room (31-EDO: every row)
            label = note_name(p, edo) if n == 0 and self.sy >= 6 else (
                note_name(p, edo) if (white or edo) and self.sy >= 16 else None)
            if label:
                font = look.font(font_size if white else min(font_size, 8), "bold" if n == 0 else "normal", fit=True)
                y = key_name_y(font, y0, y1, self.sy)
                if y is not None:  # too short for a name: none
                    self.create_text(kb - 3, y, text=label, anchor="se", fill=look.KEY_TEXT, font=font,
                                     tags=("frame", "kbd"))
        self.create_line(kb, top, kb, h, fill=look.ROLL_EDGE, tags=("frame", "kbd"))

    def draw_ruler(self, w):
        kb, top = self.kb_w, self.ruler_h
        self.create_rectangle(0, 0, w, top, fill=look.RULER_BG, outline="", tags=("frame", "ruler"))
        self.create_line(0, top, w, top, fill=look.ROLL_EDGE, tags=("frame", "ruler"))
        for x, label in self.ruler_marks(w):
            self.create_line(x, top - 6, x, top, fill=look.RULER_TICK, tags=("frame", "ruler"))
            self.create_text(x + 3, self.bar_y(), text=label, anchor="w", fill=look.RULER_TEXT,
                             font=look.font(8, fit=True), tags=("frame", "ruler"))
        self.create_rectangle(0, 0, kb, top, fill=look.RULER_BG, outline="", tags=("frame", "ruler"))
        mark = self.track_mark()
        self.mark_full = ""
        if mark:  # one track shown: name in the corner, so hidden notes are not lost
            font = look.font(8, "bold", fit=True)
            measure, room = tkfont.Font(font=font).measure, kb - 6 * self.scale
            shown = mark
            if measure(mark) > room:  # long name cut with …; full name in mark_full
                while len(shown) > 1 and measure(shown + "…") > room:
                    shown = shown[:-1]
                shown += "…"
                self.mark_full = mark
            self.create_text(kb / 2, top / 2, text=shown, fill=look.TRACK_PICK, font=font,
                             tags=("frame", "ruler", "trackmark"))

    def track_mark(self):
        """Corner text: the highlighted track's name, else "All tracks" (user 2026-10-26: say where new shapes go)."""
        tl = getattr(self.app, "track_list", None)
        if tl is None or tl.current is None:
            return tr("tracks.all")
        row = tl.row_of_id(tl.current)
        if row is None:
            return ""
        ch = tl.shown_ch()  # one channel: a folder's sub-row clicked
        if ch is None:
            return tl.name_of(row)
        pairs = tl.shown_pairs() or set()  # several Ch rows picked: this track's channels, + others
        mine = sorted(c for s, c in pairs if s == tl.current) or [ch]
        mark = tr("tracks.mark_ch", name=tl.name_of(row), ch=", ".join(str(c + 1) for c in mine))
        others = len({s for s, _ in pairs} - {tl.current})
        return trn("tracks.mark_more", others, mark=mark, n=others) if others else mark

    def bar_y(self):
        """Height of the bar numbers' line: the ruler's bottom half."""
        return self.ruler_h - 9 * self.scale

    def tempo_layout(self, lazy=False):
        """Tempo marks on the ruler as [(x, text, tips, colour, faint end, purple start)]; lazy: text and tips made on
        demand (user 2026-10-22); heard BPMs in purple brackets (user 2026-10-29)."""
        pane = getattr(self.app, "tempo_pane", None)
        if pane is None:
            return []
        out = []
        args = (self.app.tempo, pane.base(), self.app.ppq, self.app.beats)
        marks = ruler_marks(*args)
        beats = [m[0] for m in marks if m[1] == "point"]
        ks = kept_bpms(*args[:3], beats)
        kept = dict(zip(beats, ks)) if any(k is not None for k in ks) else {}  # no Keep timing part: empty
        allm = marks + heard_marks(*args)  # heard tempo points, in purple, too (user 2026-10-24)
        sx, rt = self.sx, look.RULER_TEMPO

        def one(m):
            b, kind, v, until, *steps = m
            x = b * sx  # from the song's start; scrolling only slides them
            ux = None if until is None else until * sx
            if kind == "catch":
                return (x, tr("tempo.catch"), [("catch", v)], look.TEMPO_CATCH if v is not None else look.ERROR,
                        ux, None)
            colour, heard = (look.TEMPO_KEEP, True) if kind == "heard" else (rt, False)
            before, at, then = v
            if steps:  # stairs: start, then the climb; tip = whole, then each step
                steps, way = steps[0], "↗" if then > before else "↘"
                text = ("S", before, way, then, None)
                tips = [("stairs", heard, len(steps), before, way, then)] + [("step", a, c) for _, a, c in steps]
            else:
                moved = before is not None and abs(before - at) > 1e-6 * at
                text = ("P", before if moved else None, at, then, None) if moved or then is not None else ""
                tips = [("point", heard, before if moved else None, at, then)]
            h = kept.get(b) if kind == "point" else None
            if h is not None and not (abs(h - at) <= 1e-4 * at and (then is None or abs(h - then) <= 1e-4 * then)):
                text = (text or ("P", None, at, None, None))[:4] + (h,)  # heard BPM, in purple brackets
                tips.append(("kept", h))
            return (x, text, tips, colour, ux, None)
        if kept:
            out = [one(m) for m in allm]
        else:  # held points made here (keep equal to one()): there can be 100,000s
            out = [(m[0] * sx, ("P", bm, m[2][1], m[2][2], None) if bm is not None or m[2][2] is not None else "",
                    [("point", False, bm, m[2][1], m[2][2])], rt, None if m[3] is None else m[3] * sx, None)
                   if len(m) == 4 and m[1] == "point" and (  # bm: BPM before, if it moved
                       bm := (m[2][0] if m[2][0] is not None and abs(m[2][0] - m[2][1]) > 1e-6 * m[2][1] else None),)
                   else one(m) for m in allm]
        if not lazy:  # write texts and tips out
            out = [_written(m) for m in out]
        return sorted(out, key=_first_of)

    def tempo_shown(self, key, measure):
        """Laid-out ruler tempo marks, [x, text, tips, colour, text end, faint end, purple start]; kept while only the
        view scrolls."""
        if getattr(self, "_tempo_laid", (None,))[0] == key:
            return self._tempo_laid[1]
        s = self.scale
        pane = getattr(self.app, "tempo_pane", None)
        if pane is not None:  # big plain tempo line: as arrays, crowded ones skipped
            cols = ruler_cols(self.app.tempo, pane.base(), self.app.ppq, self.app.beats)
            if cols is not None:
                self._tempo_laid = (key, got) if (got := shown_from_cols(cols, self.sx, s, measure)) else (key, [])
                return self._tempo_laid[1]
        later = lambda a, b: b if a is None else a if b is None else max(a, b)  # noqa: E731
        shown, end = [], -math.inf
        for x, text, tip, colour, ux, tail in self.tempo_layout(lazy=True):
            if shown and x < end:
                if shown[-1][1]:  # text before: joins its tip
                    shown[-1][2].extend(tip)
                    shown[-1][5] = later(shown[-1][5], ux)
                    continue
                gone = shown.pop()  # mark with no text: this one takes its place
                tips, ux = gone[2] + tip, later(gone[5], ux)
            else:
                tips = list(tip)
            if isinstance(text, tuple):  # text made now: most marks join the one before
                text, tail = mark_text(text)
            right = x + 3 * s + measure(text) if text else x
            shown.append([x, text, tips, colour, right, ux, tail])
            end = right + 4 * s if text else x + 2 * s
        self._tempo_laid = (key, shown)
        return shown

    def draw_tempo_marks(self, boxes):
        """Draws the ruler's tempo marks above the bar numbers; no line after a jump (user 2026-10-22)."""
        if self.sx is None:
            return
        w, top, s, kb = self.winfo_width(), self.ruler_h, self.scale, self.kb_w
        bands = tuple(sorted(sorted((self.t2x(a[0]), self.t2x(a[2]))) for a in black_bands(boxes)))
        pane = getattr(self.app, "tempo_pane", None)
        key = (tempo_key(self.app.tempo), pane and pane.base(), self.app.ppq, w, top, kb, self.sx,
               self.view_t, s, bands)
        if key == self._tempo_key and self.find_withtag("tempomark"):
            return
        if pane is not None and pane.drag and getattr(self, "_tempo_slow", False) and self.find_withtag("tempomark") \
                and self._tempo_key and key[1:] == self._tempo_key[1:]:
            return  # during a Conductor drag on a big map: marks drawn on release
        self.delete("tempomark")
        self._tempo_key, self.tempo_tips = key, []
        font = look.font(7, fit=True)
        measure = self.cc_measure(font)
        t0 = time.perf_counter()
        shown = self.tempo_shown(key[:3] + (self.sx, s, font), measure)
        if self._tempo_laid[0] != getattr(self, "_tempo_timed", None):  # timed when laid out fresh
            self._tempo_timed, self._tempo_slow = self._tempo_laid[0], time.perf_counter() - t0 > 0.05
        at = self.t2x(0)  # x of the song's start: the layout slides with it
        y, tags = 8 * s, ("frame", "tempomark")
        first = max(0, bisect.bisect_left([m[4] for m in shown], kb - at) - 1)  # skip marks far left
        for i in range(first, len(shown)):
            u, text, tips, colour, right, ux, tail = shown[i]
            tint = lambda k: colour if tail is None or k < tail else look.TEMPO_KEEP  # noqa: E731 (purple brackets)
            x, right = u + at, right + at
            if x > w:
                break
            nxt = shown[i + 1][0] + at if i + 1 < len(shown) else None
            if right < kb and (nxt is None or nxt < kb):
                continue
            pick = lambda px: any(x0 <= px < x1 for x0, x1 in bands)  # noqa: E731
            if x >= kb - 1:  # on the exact tick, down to the bar line
                self.create_line(x, 0, x, top, fill=look.RULER_PICK_TEXT if pick(x) else colour, tags=tags)
            if text and any(x0 < right and x1 > x for x0, x1 in bands):
                # text under a ruler band: letter by letter, white where the band is (Tk can't clip text)
                left = x + 3 * s
                for k, ch in enumerate(text):
                    cx = left + measure(text[:k])
                    mid = cx + measure(ch) / 2
                    self.create_text(cx, y, text=ch, anchor="w", font=font, tags=tags,
                                     fill=look.RULER_PICK_TEXT if pick(mid) else tint(k))
            elif text:
                head = text if tail is None else text[:tail]
                if head.strip():
                    self.create_text(x + 3 * s, y, text=head, anchor="w", fill=colour, font=font, tags=tags)
                if tail is not None:
                    self.create_text(x + 3 * s + measure(head), y, text=text[tail:], anchor="w",
                                     fill=look.TEMPO_KEEP, font=font, tags=tags)
            tip = "\n".join(tempo_tip(t) for t in tips[:TIP_MARKS])
            if len(tips) > TIP_MARKS:  # zoomed far out: cut the tip short
                tip += "\n" + trn("tempo.more_changes", len(tips) - TIP_MARKS, n=f"{len(tips) - TIP_MARKS:,}")
            self.tempo_tips.append((max(kb, x - 4 * s), max(right, x + 4 * s), tip))
            if ux is not None:  # how long the tempo moves: faint line
                x1 = min(w, ux + at if nxt is None or ux + at < nxt else nxt - 3 * s)
                x0 = max(kb - 2, (right + 3 * s) if text else x + 1)
                if x1 > x0:
                    self.create_line(x0, round(y), x1, round(y), fill=look.RULER_TEMPO_LINE, tags=tags)
        if shown:  # corner covers marks slid past the keys
            self.create_rectangle(0, 0, kb, top, fill=look.RULER_BG, outline="", tags=tags)
        # raise only when needed (runs on every redraw)
        self.raise_on_top(*(("trackmark",) if shown else ()), "playhead")

    def ruler_marks(self, w):
        """(x, label) of each bar number with its time / key signature (user 2026-10-22); skips numbers that would
        overlap."""
        tempo = self.app.tempo
        sigs, keys = sigs_of(tempo), tempo.get("keysigs") or []
        edge = self.kb_w - 1  # bar 1 counts even 1 px past beat 0
        lines = bar_lines(sigs, max(0.0, self.x2t(edge)), self.x2t(w), 40 / self.sx)
        times = {round(s[0], 6): sig_text(s) for s in sigs}
        names = {round(k[0], 6): key_name(k[1], k[2]) for k in keys}
        measure = tkfont.Font(font=look.font(8, fit=True)).measure
        out, end = [], -math.inf
        for b, n in lines:
            x = self.t2x(b)
            extra = [t for t in (times.get(round(b, 6)), names.get(round(b, 6))) if t]
            label = f"{n + 1} ({', '.join(extra)})" if extra else str(n + 1)
            if x < edge or x < end:
                continue
            out.append((x, label))
            end = x + 3 + measure(label) + 4
        return out

    def draw_ruler_pick(self, boxes):
        """Blacks the ruler under the Select boxes, numbers white there (user 2026-10-22)."""
        w, top, tags = self.winfo_width(), self.ruler_h, ("selbox", "rulerpick")
        bands = []
        for x0, x1 in sorted(sorted((self.t2x(a[0]), self.t2x(a[2]))) for a in black_bands(boxes)):
            x0, x1 = max(x0, self.kb_w), min(x1, w)
            if x0 < x1:
                bands.append((x0, x1))
                self.create_rectangle(x0, 0, x1, top, fill=look.RULER_PICK, outline="", tags=tags)
        if bands:
            font = look.font(8, fit=True)
            measure = tkfont.Font(font=font).measure
            pick = lambda px: any(x0 <= px < x1 for x0, x1 in bands)  # noqa: E731
            for x, label in self.ruler_marks(w):
                left, right = x + 3, x + 3 + measure(label)
                if not any(x0 < right and x1 > x for x0, x1 in bands):
                    continue
                if pick(x):
                    self.create_line(x, top - 6, x, top, fill=look.RULER_PICK_TEXT, tags=tags)
                for k, ch in enumerate(label):
                    cx = left + measure(label[:k])
                    if any(x0 < cx + measure(ch) and x1 > cx for x0, x1 in bands):
                        self.create_text(cx, self.bar_y(), text=ch, anchor="w", font=font, tags=tags,
                                         fill=look.RULER_PICK_TEXT if pick(cx + measure(ch) / 2) else look.RULER_TEXT)
        if not self.__dict__.get("_raise_later"):
            self.under_top_marks("selbox")
        self.draw_tempo_marks(boxes)
        self.draw_cc_marks(boxes)
        # track name stays on top of the Select box (user 2026-10-26)
        self.raise_on_top("tempomark", "ccmark", "trackmark", "playhead")

    def under_top_marks(self, tag):
        """Puts the tag's new items under the ruler marks; raising them made Select box drags lag (user 2026-11-20)."""
        marks = self.find_withtag("tempomark||ccmark||trackmark||playhead")
        mine = self.find_withtag(tag)
        if not marks or not mine:
            return
        allowed, i = set(marks) | set(mine), marks[0]
        for _ in range(len(allowed)):
            above = self.find_above(i)
            if not above:
                break
            i = above[0]
            if i not in allowed:
                return
        self.tag_lower(tag, marks[0])

    def cc_y(self):
        """Height of the CC row's middle, between tempo and bar numbers (user 2026-10-29)."""
        return 18 * self.scale

    def cc_events(self):
        """CC events of the CC row as ({slot: {kind: [(tick, value)]}}, {slot: channel}); memo per notes change."""
        got = self.app.shown_cc()
        memo = getattr(self, "_cc_events", None)
        if memo is not None and memo[0] is got:
            return memo[1], memo[2]
        from notes.cc_names import kind_of, value_of
        by, slots = {}, [s for s, ms in got.items() if ms]
        for s in slots:
            runs = by[s] = {}
            for m in got[s]:
                k = kind_of(m[1], m[2]) if m[1] is not None else None
                if k is not None:
                    runs.setdefault(k, []).append((m[0], value_of(m[1], m[2], m[3])))
        chans = dict(zip(slots, channels_of(slots, self.app.picture_use10).tolist())) if slots else {}
        self._cc_events = (got, by, chans)
        return by, chans

    def cc_shown_slots(self, slots):
        """Slots whose CC the row shows: all for All tracks, else the highlighted track's (and channel) (user
        2026-10-29)."""
        tl = getattr(self.app, "track_list", None)
        if tl is None or tl.current is None or not slots:
            return list(slots)
        ids = track_ids(slots).tolist()
        ch = tl.shown_ch()
        chans = channels_of(slots, self.app.picture_use10).tolist()
        return [s for s, i, c in zip(slots, ids, chans) if i == tl.current and (ch is None or c == ch)]

    def loaded_cc(self):
        """Loaded MIDI's CC events the row shows as [(track no., ticks, codes, channel or None)] (user 2026-10-29)."""
        lm, tl = self.app.loaded, getattr(self.app, "track_list", None)
        if lm is None or tl is None:
            self._loaded_cc = None  # no MIDI loaded: none to show; clears the memo so a let-go MIDI is not held
            return NO_CC
        rows = tl.tracks()
        key = (lm, rows, tl.current, tl.shown_ch(), lm.hide_ver, id(lm.rechannel), map_key(self.app.loaded_map))
        memo = getattr(self, "_loaded_cc", None)
        if memo is not None and memo[0][0] is lm and memo[0][1] is rows and memo[0][2:] == key[2:]:
            return memo[1]
        ids = [tl.current] if tl.current is not None else [s for s in rows.tolist() if s < 0]
        ch = tl.shown_ch() if tl.current is not None else None
        moved, out = lm.rechannel, []
        chain = chain_of(self.app)  # ticks as shown (after visual time signature changes)
        for s in ids:
            if s >= 0:
                continue
            k, only = tl.file_part(int(s))
            if k >= len(lm.tracks) or not len(lm.tracks[k].c_tick):
                continue
            to = int(moved[k]) if moved is not None and k < len(moved) and moved[k] >= 0 else None
            ticks, codes = lm.tracks[k].c_tick, lm.tracks[k].c_code
            keep = np.isin(codes & 15, list(only)) if only is not None else None
            if ch is not None:
                on = np.full(len(codes), ch == to) if to is not None else (codes & 15) == ch
                keep = on if keep is None else keep & on
            if keep is not None:
                ticks, codes = ticks[keep], codes[keep]
            if len(ticks):
                out.append((k, shown(chain, ticks), codes, to))
        self._loaded_cc = (key, out)
        return out

    def loaded_cc_over(self):
        """True when the loaded MIDI has more CC events than are kept and the row would show them."""
        lm, tl = self.app.loaded, getattr(self.app, "track_list", None)
        return bool(lm is not None and lm.cc_over and (tl is None or tl.current is None or tl.current < 0))

    def cc_data(self):
        """Every CC event the row shows, sorted by tick: (ticks, kinds, values, sources, [(track, channel)]); kept until
        one changes."""
        got, loaded = self.app.shown_cc(), self.loaded_cc()
        tl = getattr(self.app, "track_list", None)
        lit = (tl.current, tl.shown_ch()) if tl is not None else None
        memo = getattr(self, "_cc_data", None)
        if memo is not None and memo[0] is got and memo[1] is loaded and memo[2] == lit:
            return memo[3]
        by, chans = self.cc_events()
        srcs, ts, ks, vs, ss = [], [], [], [], []
        slots = self.cc_shown_slots(list(by))
        for sl, tid in zip(slots, track_ids(slots).tolist() if slots else []):
            srcs.append((tid, chans[sl]))
            for k, evs in by[sl].items():
                ts.append(np.array([t for t, _ in evs], np.int64))
                vs.append(np.array([v for _, v in evs], np.int32))
                ks.append(np.full(len(evs), kind_number(k), np.uint8))
                ss.append(np.full(len(evs), len(srcs) - 1, np.int32))
        own = sorted_cc(ts, ks, vs, ss)
        lt, lk, lv, ls, lsrcs = self.loaded_cc_data(loaded)  # loaded MIDI's events kept apart: edits don't re-sort them
        if not len(lt):
            arrays = own
        elif not len(own[0]):
            arrays = [lt, lk, lv, ls + len(srcs)]
        else:  # one tick order; own events first on a tick
            at = np.searchsorted(lt, own[0], side="left") + np.arange(len(own[0]))
            mine = np.zeros(len(lt) + len(own[0]), bool)
            mine[at] = True
            arrays = []
            for o, l in zip(own, (lt, lk, lv, ls + len(srcs))):
                a = np.empty(len(mine), o.dtype)
                a[mine], a[~mine] = o, l
                arrays.append(a)
        data = (*arrays, srcs + lsrcs)
        self._cc_data = (got, loaded, lit, data)
        return data

    def loaded_cc_data(self, loaded):
        """loaded MIDI events in; sorted cc_data arrays + source list out; memo kept per loaded list."""
        memo = getattr(self, "_loaded_cc_data", None)
        if memo is not None and memo[0] is loaded:
            return memo[1]
        srcs, ts, ks, vs, ss = [], [], [], [], []
        for n, ticks, codes, to in loaded:
            c = codes.astype(np.int64)
            d1, d2, hi = c >> 8 & 127, c >> 16 & 127, c & 0xF0
            ts.append(ticks)
            vs.append(np.select([hi == 0xE0, hi == 0xC0, hi == 0xD0], [(d1 | d2 << 7) - 8192, d1 + 1, d1], d2)
                      .astype(np.int32))
            ks.append(file_kinds(c).astype(np.uint8))
            ss.append((len(srcs) + (c & 15)).astype(np.int32))
            srcs += [(-1 - n, ch if to is None else to) for ch in range(16)]
        got = (*sorted_cc(ts, ks, vs, ss), srcs)
        self._loaded_cc_data = (loaded, got)
        return got

    def cc_span(self, lo, hi):
        """(lo, hi) ticks in; (first, end) indexes into cc_data out. Keep bounds whole: a decimal makes numpy copy the
        whole list as decimals."""
        t = self.cc_data()[0]
        return (int(np.searchsorted(t, np.int64(math.ceil(lo)), "left")),
                int(np.searchsorted(t, np.int64(math.floor(hi)), "right")))

    def cc_entries(self, span):
        """span in; distinct (tick, kind, value) events in it out, so one setup on many tracks counts once."""
        t, k, v, _, _ = self.cc_data()
        memo = getattr(self, "_cc_entries", None)
        if memo is not None and memo[0] is t and memo[1] == span:
            return memo[2]
        a, b = span
        n = len(np.unique(t[a:b] << 22 | k[a:b].astype(np.int64) << 14 | (v[a:b].astype(np.int64) + 8192)))
        self._cc_entries = (t, span, n)
        return n

    def cc_sources(self, lo=None, hi=None):
        """lo, hi ticks in (all when None); [(track, channel, kind, [(tick, value)])] out."""
        from notes.cc_names import file_kind
        t, k, v, s, srcs = self.cc_data()
        a, b = (0, len(t)) if lo is None else self.cc_span(lo, hi)
        runs = {}
        for tt, kk, vv, ss in zip(t[a:b].tolist(), k[a:b].tolist(), v[a:b].tolist(), s[a:b].tolist()):
            runs.setdefault((ss, kk), []).append((tt, vv))
        return [(srcs[ss][0], srcs[ss][1], file_kind(kk), evs) for (ss, kk), evs in runs.items()]

    def cc_layout(self, lo=None, hi=None):
        """lo, hi ticks in; [(x, text, tip lines, line end x or None)] out; runs and same events on many tracks merged;
        CC events never silent (user 2026-10-29)."""
        from notes.cc_names import kind_name
        ppq = self.app.ppq
        at = {}  # tick -> [(text, tip, run end tick or None, (track, channel))]
        for tid, ch, k, evs in self.cc_sources(lo, hi):
            name, ch = kind_name(k), ch + 1
            i = 0
            while i < len(evs):
                j = i + 1  # run: one direction, steps within a beat
                while (j < len(evs) and evs[j][0] - evs[j - 1][0] <= ppq and evs[j][1] != evs[j - 1][1]
                       and (j == i + 1 or (evs[j][1] > evs[j - 1][1]) == (evs[i + 1][1] > evs[i][1]))):
                    j += 1
                if j - i >= 3:
                    a, b = evs[i][1], evs[j - 1][1]
                    way = "↗" if b > a else "↘"
                    at.setdefault(evs[i][0], []).append(
                        (f"{name} {a} {way} {b}", tr("cc.tip_run", ch=ch, name=name, a=a, way=way, b=b, n=j - i),
                         evs[j - 1][0], (tid, ch)))
                    i = j
                    continue
                t, v = evs[i]
                at.setdefault(t, []).append((f"{name} {v}", tr("cc.tip_one", ch=ch, name=name, v=v), None, (tid, ch)))
                i += 1
        out = []
        for t in sorted(at):
            items = same_merged(at[t])
            ends = [e for _, _, e in items if e is not None]
            out.append((t / ppq * self.sx, ", ".join(x for x, _, _ in items), [tip for _, tip, _ in items],
                        max(ends) / ppq * self.sx if ends else None))
        return out

    def cc_pixels(self):
        """cc_data ticks in; pixel from the song's start per event out; cached per zoom."""
        t = self.cc_data()[0]
        memo = getattr(self, "_cc_px", None)
        if memo is not None and memo[0] is t and memo[1] == (self.sx, self.app.ppq):
            return memo[2]
        u = np.floor(t * (self.sx / self.app.ppq)).astype(np.int64)
        self._cc_px = (t, (self.sx, self.app.ppq), u)
        return u

    def cc_measure(self, font):
        """font in; width function out that caches each text's width."""
        fonts = self.__dict__.setdefault("_measures", {})
        got = fonts.get(font)
        if got is None:
            measured, widths = tkfont.Font(font=font).measure, {}

            def measure(text):
                got = widths.get(text)
                if got is None:
                    if len(widths) > 20000:
                        widths.clear()
                    got = widths[text] = measured(text)
                return got
            got = fonts[font] = measure
        return got

    def draw_cc_crowd(self, y, half, tags, font, measure, bands):
        """Too many CC events to write: marks per pixel stretch, and per stretch a count with its kinds in a tip (user
        2026-10-29)."""
        from notes.cc_names import file_kind, kinds_text
        from files.midi_index import CC_KINDS
        w, s, kb = self.winfo_width(), self.scale, self.kb_w
        u, kinds = self.cc_pixels(), self.cc_data()[1]
        off = int(round(kb - self.view_t * self.sx))  # screen x = u + off
        # from one pixel left of the keyboard edge, so the first tick isn't dropped
        a = int(np.searchsorted(u, math.floor(kb) - 1 - off, "left"))
        b = int(np.searchsorted(u, w - off, "right"))
        us = u[a:b]
        if not len(us):
            return
        pick = lambda px: any(x0 <= px < x1 for x0, x1 in bands)  # noqa: E731
        edges = sorted({math.ceil(e) for band in bands for e in band})
        cut = np.flatnonzero(np.diff(us) > 1) + 1
        for x0, x1 in zip((us[np.r_[0, cut]] + off).tolist(), (us[np.r_[cut - 1, len(us) - 1]] + off + 1).tolist()):
            stops = [x0] + [e for e in edges if x0 < e < x1] + [x1]
            for p0, p1 in zip(stops, stops[1:]):
                self.create_rectangle(p0, y - half, p1, y + half, outline="", tags=tags,
                                      fill=look.RULER_PICK_TEXT if pick(p0) else look.CC_MARK)
        width = max(1, int(measure(trn("cc.packed", 88888, n="88,888")) + 8 * s))
        shown, end = [], -math.inf  # [[x, count, {kind: n}]]
        for c in range(int(us[0]) // width, int(us[-1]) // width + 1):
            ca, cb = (int(i) for i in np.searchsorted(us, [c * width, (c + 1) * width], "left"))
            if cb <= ca:
                continue
            x0 = int(us[ca]) + off
            row = np.bincount(kinds[a + ca:a + cb], minlength=CC_KINDS)
            counts = {file_kind(k): int(row[k]) for k in np.flatnonzero(row).tolist()}
            n = cb - ca
            if shown and x0 < end:  # lands on the text before: counted there
                shown[-1][1] += n
                for k, m in counts.items():
                    shown[-1][2][k] = shown[-1][2].get(k, 0) + m
                continue
            shown.append([x0, n, counts])
            end = x0 + 3 * s + measure(trn("cc.packed", n, n=f"{n:,}")) + 4 * s
        for i, (x0, n, counts) in enumerate(shown):
            text = trn("cc.packed", n, n=f"{n:,}")
            inside = pick(x0 + 3 * s)
            # ruler colour, or the band's, so it joins the marks under it into one bar
            self.create_rectangle(x0 + 2 * s, y - half, x0 + 4 * s + measure(text), y + half, outline="", tags=tags,
                                  fill=look.RULER_PICK if inside else look.RULER_BG)
            self.create_text(x0 + 3 * s, y, text=text, anchor="w", font=font, tags=tags,
                             fill=look.RULER_PICK_TEXT if inside else look.CC_MARK)
            x1 = shown[i + 1][0] if i + 1 < len(shown) else w
            self.cc_tips.append((max(kb, x0 - 4 * s), max(x1, x0 + 4 * s),
                                 trn("cc.crowded", n, n=f"{n:,}") + "\n" + kinds_text(counts)))

    def draw_cc_marks(self, boxes):
        """Draws the CC row on the ruler; skips a mark landing on the text before; kept while nothing shown changes."""
        if self.sx is None:
            return
        w, top, s, kb = self.winfo_width(), self.ruler_h, self.scale, self.kb_w
        bands = tuple(sorted(sorted((self.t2x(a[0]), self.t2x(a[2]))) for a in black_bands(boxes)))
        got = self.app.shown_cc()
        tl = getattr(self.app, "track_list", None)
        lit = (tl.current, tl.shown_ch()) if tl is not None else None
        loaded, over = self.loaded_cc(), self.loaded_cc_over()
        key = (id(got), id(loaded), over, self.app.ppq, w, top, kb, self.sx, self.view_t, s, bands, lit)
        if key == getattr(self, "_cc_key", None) and (not (got or loaded or over) or self.find_withtag("ccmark")):
            return  # frame redraw deletes these marks, so they're drawn again then
        self.delete("ccmark")
        self._cc_key, self.cc_tips = key, []
        if not (got or loaded or over):
            return
        y, half, tags = self.cc_y(), 5 * s, ("frame", "ccmark")
        font = look.font(7, fit=True)
        measure = self.cc_measure(font)
        if over:  # more events than kept: says so (user 2026-10-29); the track list still counts them
            text = tr("cc.too_many")
            self.create_text(kb + 3 * s, y, text=text, anchor="w", fill=look.CC_MARK, font=font, tags=tags)
            self.cc_tips.append((kb, kb + 3 * s + measure(text), tr("cc.too_many_tip", n=f"{CC_MOST:,}")))
        ppq = self.app.ppq
        lo, hi = self.x2t(kb) * ppq, self.x2t(w) * ppq
        total = len(self.cc_data()[0])
        # past CC_CROWD on screen: plain marks + counts; only on-screen events are laid out
        near = span = None
        if total > CC_CROWD:
            span = self.cc_span(lo, hi)
            near = span[1] - span[0]
            if CC_CROWD < near <= CC_MERGE_MOST:  # same events on many tracks count once
                near = self.cc_entries(span)
        if near is not None and near > CC_CROWD:
            self.draw_cc_crowd(y, half, tags, font, measure, bands)
            self.create_rectangle(0, y - half - 1, kb, y + half + 1, fill=look.RULER_BG, outline="", tags=tags)
            self.tag_raise("trackmark")
            return
        laid = getattr(self, "_cc_laid", (None,))
        # laid out from the song's start; rebuilt only when lay_key changes
        lay_key = key[:4] + (self.sx, s, lit, id(self.cc_data()[0])) + ((span,) if near is not None else ())
        if laid[0] != lay_key:
            shown, end = [], -math.inf
            for x, text, tips, ux in (self.cc_layout() if near is None else self.cc_layout(lo, hi)):
                if shown and x < end:  # lands on the text before: joins its tip, line runs on
                    shown[-1][2].extend(tips)
                    if ux is not None:
                        shown[-1][4] = ux if shown[-1][4] is None else max(shown[-1][4], ux)
                    continue
                right = x + 3 * s + measure(text)
                shown.append([x, text, list(tips), right, ux])
                end = right + 4 * s
            laid = self._cc_laid = (lay_key, shown)
        shown, at = laid[1], self.t2x(0)
        pick = lambda px: any(x0 <= px < x1 for x0, x1 in bands)  # noqa: E731
        first = max(0, bisect.bisect_left([m[3] for m in shown], kb - at) - 1)
        for i in range(first, len(shown)):
            u, text, tips, right, ux = shown[i]
            x, right = u + at, right + at
            if x > w:
                break
            if x >= kb - 1:
                self.create_line(x, y - half, x, y + half, fill=look.RULER_PICK_TEXT if pick(x) else look.CC_MARK,
                                 tags=tags)
            if any(x0 < right and x1 > x for x0, x1 in bands):
                # under a ruler band: each letter drawn in its own colour
                left = x + 3 * s
                for k, ch in enumerate(text):
                    cx = left + measure(text[:k])
                    self.create_text(cx, y, text=ch, anchor="w", font=font, tags=tags,
                                     fill=look.RULER_PICK_TEXT if pick(cx + measure(ch) / 2) else look.CC_MARK)
            else:
                self.create_text(x + 3 * s, y, text=text, anchor="w", fill=look.CC_MARK, font=font, tags=tags)
            counted = {}  # same tip line once, with its count
            for line in tips:
                counted[line] = counted.get(line, 0) + 1
            lines = [line if n == 1 else tr("cc.times", text=line, n=f"{n:,}") for line, n in counted.items()]
            tip = "\n".join(lines[:TIP_MARKS])
            more = sum(list(counted.values())[TIP_MARKS:])
            if more:
                tip += "\n" + trn("cc.more", more, n=f"{more:,}")
            self.cc_tips.append((max(kb, x - 4 * s), max(right, x + 4 * s), tip))
            if ux is not None:
                nxt = shown[i + 1][0] + at if i + 1 < len(shown) else None
                x1 = min(w, ux + at if nxt is None or ux + at < nxt else nxt - 3 * s)
                if x1 > right + 3 * s:
                    self.create_line(right + 3 * s, round(y), x1, round(y), fill=look.RULER_TEMPO_LINE, tags=tags)
        self.create_rectangle(0, y - half - 1, kb, y + half + 1, fill=look.RULER_BG, outline="", tags=tags)
        self.tag_raise("trackmark")
