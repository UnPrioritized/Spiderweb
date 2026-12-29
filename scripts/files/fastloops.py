"""The plain-Python twins of our own compiled loops (files/native.py, built from native/loops in Rust): the
slowest note work with lots of notes. They were compiled by Numba until 2026-11 (PLAN.md B); now they're the
last resort when the library refuses a call (files/loop_marks.py: their marks do nothing), and the very source
the library copies. Without the library: when Numba is installed (from source: Mac, an older Linux) this very
file is compiled by it once more as its own module (files/numba_loops.py) and used like the library; else the
NumPy code they replace is used, not these.
Each gives exactly what that NumPy code gives (dev/tests/fast_loops.py compares them):
  paint_order    the notes kept in painting order for the next two (redone when they or the selection change)
  order_screen   roll_draw.note_rects' screen(): the notes on screen, their pixels, colours, in painting order
  order_rects    order_screen + last_on_pixels in one (the notes in between never made)
  last_on_pixels roll_draw.note_rects' end: notes on the very same pixels (only the last shows) left out
  vel_bars       velocity.bar_arrays: the velocity pane's bars of the notes shown (velocity.bars_into after the sums)
  near_grid      cut_share._nearest_grid: Slice / Lasso's nearest stretch of a line, ring by ring round each point
  liquify_rects  roll_liquify.liquify_paint: a shape's notes on screen in painting order (by their slot's rank) + colours
  note_top       roll_draw.note_pixels: which note is on top at every pixel (and whether it's its outline)
  paint_notes    roll_draw.paint_region: the notes' colours straight into the picture (the last painted wins)
  overlap_order  engine.resolve_overlaps' groups and sort (first_seen + overlap_order)
  overlap_sweep  engine.resolve_overlaps after its sort: cut / stretch / merge the notes on one key and slot
  winner_pieces  engine.winner_stretches (Remove overlaps, split around): the winning note at every moment, a heap
  recolour_apart recolour.kept_apart's walk through bursts of 3+ overlapping notes (Recolour)
  dice_mix       recolour.dice: each note's number from its place, colour and the seed (splitmix64)
  stir_spots     recolour.stir_from's middle (Bulge, the more bends, Turn / Twist, edges, Squeeze), note by note
  stir_nearest   recolour.nearest after its sort: each spot's nearest note
  stir_wrap      recolour.Rows.wrapped (Stir's Wrap around)   (all three on half the cores: on_cores)
  stir_bounce    recolour.Rows.wrapped(bounce=True) (Bounce back, on half the cores)
  liquify_sample liquify.sample: Liquify's map at spots of the colour box (on half the cores)
  warp_newton    warp._newton: the Warp's bend turned round, Newton steps each spot (a fold's pieces kept inside)
  warp_exact     warp.exact_offsets: each note's spot fetched exactly (Newton from the map's answer)
  warp_soft      liquify.found's Edges: Smooth (the Warp's): each note's pick, its looks + vote (both on half the cores)
  midi_events    midi_out.track_events: one track's note-ons / offs as MIDI file bytes
  midi_track     midi_out's tracks made side by side: one track's notes sorted (radix_order) + midi_events
  note_stretches engine.stretches (Multi channel): one shape's notes on a key joined into stretches
  clash_levels   engine.clash_levels: Hz bass layers' notes clashing on a key -> their levels
  any_overlap    engine.heard_notes: does a notes shape overlap itself on a track + key (one pass, no sort)
  turn_sample    merge._sampled: a turned / slanted / taller paste's grid of spots, a key row at a time
  turn_layers    merge.overlap_layers' heap loop: each note's layer (the first free one)
  note_ends      hzbass.note_lengths: a Hz bass's notes' ends by its Note length
  wave_fill      hzbass.wave_ticks: each note's wave length, one key at a time
  bez_solve      hz_lines.bez_at: Bézier bend pieces (Sketch handles) read by time, guarded Newton per spot
  hz_expand ... hz_finish  hz_grid.KeyGrid.made for the plain settings (made_fast): a key's repeats
  key_order      np.lexsort by key, then up to 3 more columns (runs already in order merged: quick; key_order_cores =
                 the key groups on half the cores: on_cores)
  radix_order    np.argsort(kind="stable") of whole numbers (Copy / Export to Domino: domino_clip.start_key_order)
  ring_runs      roll_draw.ring_parts' runs: the selection's red outline, each key row's notes joined
  stop_pieces    sustain.cut_at's per-place maxima (Sustain stops): furthest stop, loudest note, longest end
  clash_pairs    engine.clash_arrays (Multi channel): which owners' stretches clash
  nearest        picture._dist2(...).argmin(1) (Image to notes): each colour's nearest palette colour
  spread_line    picture._spread: the error spreading, one slanted line at a time (its OKLab left to NumPy)
  area_spots     faces.Faces.area_at: the area each spot is in (custom shapes' Fill / Spam, area colours)
  face_build     faces.Faces' build: the drawing cut into slabs at every crossing, the areas joined, their depth
  blend_heat     notes/blend_rows.heat_at: Nested Blend's heat at spots (finding each ring edge)
  rows_fill      custom.rows_spans: closed loops' inside on key rows, in ticks (each Nested / Ripples copy)
  cut_rows       custom.cut_out: stretches with what others cover on their key taken out
  box_rows       shape_bend._boxes_rows (Stir Shape tabs on notes): bent note boxes cut by key rows
  edge_rows      shape_bend.edge_from_rows (Cut notes where bent): each row's cut pieces clipped / stretched to the
                 outline's spans
  sliver_hosts   shape_bend._slivers_joined (Cut notes where bent): slivers the cutting made joined into a piece
  warp_bend      warp.bend_at: the Warp's bend forwards at each spot (the Warp set to Shape: note corners)
  stir_home      shape_bend.StirBend.home (a Stir tab set to Shape): each point's first guess + Newton steps back
                 through stir_spots' walk (Numba / library only: the NumPy guess + newton is its twin)
  short_pieces   nested.shortest_pieces (Nested's Shortest piece box): pieces on top, short ones merged, a heap
  band_all       nested.band_steps (Nested Even band): every step at once, key by key, a heap of the edges near
                 what each line still keeps
  band_rows      shrink.near_rows (Even band, Outline gate): each outline edge's band on each line, joined line by line
  field_dist     shrink.field's distances to the outline on a grid (Nested's centre, Blend, the Outline gate preview)
  gap_ticks      tempo_file.keep_gaps' work on one Keep timing part (export, Conductor pane checks)
  gap_plan       tempo_file.file_plan's gaps of one Keep timing part as file tempo runs (with tempo._fit_blocks,
                 _fit_exact, _flat_pair (+ its full search), _near_pair, _nearest1, next_safe as *_n)
  limit_live     synth.live_limit, a frame at a time (the library's limit_dsp is its C callback for BASS)
  midi_walk      midi_scan.walk (Load MIDI: a track's events read + checked), the very same function compiled
  midi_rewrite   midi_scan.rewrite (a track written again with its ticks moved), the very same function compiled
  midi_note_ticks  midi_scan.note_ticks (Keep timing's anchors on a loaded MIDI), the very same function compiled
  midi_busy_hits   midi_scan.busy_hits (own notes on a loaded note's channel + key), the very same function compiled
  midi_gather    midi_scan.gather (Extract: a loaded track's notes in a box), the very same function compiled
  midi_index, midi_close, midi_grid, midi_halve   midi_index's functions (Load MIDI's pass: notes paired, the index
                 to read a track from anywhere, the overview picture), the very same functions compiled
  midi_cover_many  roll_loaded's exact pictures: many small tracks painted in one call (TrackReader.read each)
  play_read, play_order, play_order_count, play_order_place, play_hist, play_emit, play_programs, play_stamp,
  play_condense, play_condense_times, play_stamp_pre   midi_play's functions (playing a loaded MIDI), compiled
  piece_track    midi_piece.piece_track (Rendered ahead: a loaded track's piece copied from its bytes), compiled
  piece_held_ons, piece_held_head, piece_note_ons   midi_piece's (a piece's held copies, each at its own note-on)
  piece_runs_sort, piece_runs_merge, piece_counted_track, piece_order_ok, piece_open_at   midi_piece's (Merlin pieces' counted
                 notes, PLAN D2)
  all_tops       track_list.loaded_tops: a loaded MIDI's tracks in the track list's All tracks row
  dc_block       synth.dc_block (Rendered ahead's DC blocker, ahead of its limiter)
Numba-only (twin = the caller's own NumPy / Python; see NUMBA-ONLY LOOPS near the end):
  unique_keep    engine.unique_index (rows repeating an earlier row left out)
  chop_cut, row_gaps, run_mirror   Chop's pieces, Sustain's gaps, Gate aware flip's mirrored runs (pages.rs)
  carry_blocks, nearest_safe, pair_runs   tempo_safe's carry loop, nearest Domino-safe tempos, flat pairs (tempo.rs)
  fit_bars, written_lines, bar_sigs, flat_gaps   Fit bar lines on long songs + _long_gaps' flat gaps (bars.rs)"""

import math
import threading

import numpy as np

from files import midi_index as _index, midi_piece, midi_play, midi_scan
from files.loop_marks import List, njit, prange, set_threads
from files.synth import dc_block as _dc_block
from files.synth import (LIM_BLOCK, LIM_CEILING, LIM_DELAY, LIM_ENV, LIM_FALL, LIM_G0, LIM_G1, LIM_HEAD, LIM_MIX,
                         LIM_N, LIM_ON, LIM_PEAK, LIM_PREV, LIM_RING, LIM_STEP)


OWN0 = 1 << 32  # (engine.OWN0)


@njit(nogil=True)
def last_on_pixels(x0, x1, key, color, left, right, keys, row0, row1, out=None):
    """The notes' rectangles (x0, y0, x1, y1, colour) with x clamped to left..right; of notes up to 3 pixels long
    on the very same pixels only the last is kept (the others are painted over).
    out: the library's room (unused here)."""
    n = len(x0)
    for i in range(n):
        x0[i] = max(x0[i], left)
        x1[i] = min(x1[i], right)
    last = np.empty((right - left + 1) * keys * 4, np.int64)
    for i in range(n):
        size = x1[i] - x0[i]
        if 0 <= size < 4:
            last[((x0[i] - left) * keys + key[i]) * 4 + size] = i
    ra = np.empty(n, np.int64)
    rb = np.empty(n, np.int64)
    rc = np.empty(n, np.int64)
    rd = np.empty(n, np.int64)
    re = np.empty(n, np.int64)
    m = 0
    for i in range(n):
        size = x1[i] - x0[i]
        if 0 <= size < 4 and last[((x0[i] - left) * keys + key[i]) * 4 + size] != i:
            continue
        ra[m], rb[m], rc[m], rd[m], re[m] = x0[i], row0[key[i]], max(x1[i] - 1, x0[i]), row1[key[i]] - 1, color[i]
        m += 1
    return ra[:m].copy(), rb[:m].copy(), rc[:m].copy(), rd[:m].copy(), re[:m].copy()


@njit(nogil=True)
def vel_bars(s, e, vel, layer, ax, bx, iw, ys, n, half, top, out=None):
    """velocity.bar_arrays' bars of the notes shown, one at a time (velocity.bars_into after the same sums): each
    image column x n layers' highest bar (lowest y) into top -> the gate caps (y, x0, x1 cut to the picture,
    layer + half) of the bars 2+ px long, in order. out: the library's room (unused here)."""
    m = len(s)
    ra = np.empty(m, np.int64)
    rb = np.empty(m, np.int64)
    rc = np.empty(m, np.int64)
    rd = np.empty(m, np.int64)
    k = 0
    for i in range(m):
        x0 = np.int64(np.rint(s[i] * ax + bx))
        x1 = np.int64(np.rint(e[i] * ax + bx))
        if x1 < 0 or x0 >= iw:
            continue
        y = ys[vel[i]]
        lay = layer[i] + half
        if x0 >= 0:
            p = x0 * n + lay
            if y < top[p]:
                top[p] = y
        if x1 - x0 >= 2:
            ra[k], rb[k], rc[k], rd[k] = y, max(x0, 0), min(x1, iw - 1), lay
            k += 1
    return ra[:k].copy(), rb[:k].copy(), rc[:k].copy(), rd[:k].copy()


@njit(nogil=True)
def near_grid(p, ab, ln, key, seg, q, qc, g, w, cell, best_i, best_f):
    """cut_share._nearest_grid's ring by ring search, one point at a time: stretches (start p, step ab, squared
    length ln; flat x, y pairs), the cells' keys sorted (key, then stretch) with their stretch, points q (flat
    pairs) in cells qc -> each point's nearest stretch into best_i, its spot into best_f (ties: the earlier)."""
    nq = len(best_i)
    for k in range(nq):
        qx, qy, cx0, cy0 = q[2 * k], q[2 * k + 1], qc[2 * k], qc[2 * k + 1]
        bd, bi, bf = np.inf, len(ln), 0.0
        r = 0
        while True:
            for dx in range(-r, r + 1):
                cx = cx0 + dx
                if cx < 0 or cx > g + 1:
                    continue
                for dy in range(-r, r + 1):
                    if dx != -r and dx != r and dy != -r and dy != r:
                        continue
                    cy = cy0 + dy
                    if cy < 0 or cy > g + 1:
                        continue
                    want = cx * w + cy
                    j = np.searchsorted(key, want)
                    while j < len(key) and key[j] == want:
                        sg = seg[j]
                        px, py, ax, ay, ll = p[2 * sg], p[2 * sg + 1], ab[2 * sg], ab[2 * sg + 1], ln[sg]
                        f = min(max(((qx - px) * ax + (qy - py) * ay) / ll, 0.0), 1.0) if ll > 0 else 0.0
                        d = math.hypot(px + f * ax - qx, py + f * ay - qy)
                        if d < bd or (d == bd and sg < bi):
                            bd, bi, bf = d, sg, f
                        j += 1
            if bd < r * cell or r > g + 2:
                break
            r += 1
        best_i[k], best_f[k] = bi, bf
    return nq


@njit(nogil=True)
def liquify_rects(on, slot, rank, colour, x0, x1, key, vq, out=None):
    """One shape's notes on screen (rows on, start order) in painting order: by their slot's rank, notes of a rank
    as they come (np.argsort(kind="stable")); no ranks (empty) = as they are. -> (x0, x1, key, colour number).
    out: the library's room to use again (not used here)."""
    n = len(on)
    most = 0
    if len(rank):
        for i in range(n):
            most = max(most, rank[slot[on[i]]])
    at = np.zeros(most + 2, np.int64)
    if len(rank):
        for i in range(n):
            at[rank[slot[on[i]]] + 1] += 1
        for k in range(1, len(at)):
            at[k] += at[k - 1]
    ox0 = np.empty(n, np.int64)
    ox1 = np.empty(n, np.int64)
    okey = np.empty(n, np.int64)
    ocode = np.empty(n, np.int64)
    for i in range(n):
        s = slot[on[i]]
        k = rank[s] if len(rank) else 0
        p = at[k]
        at[k] += 1
        ox0[p], ox1[p], okey[p], ocode[p] = x0[i], x1[i], key[i], colour[s] * 32 + vq[i]
    return ox0, ox1, okey, ocode


@njit(nogil=True)
def paint_order(notes, by_start, rank, nranks, pics, cols, picgroup, ghost):
    """The notes kept in painting order between pictures (redone when the notes or the selection change): by each
    NOTE's rank (roll_draw.stack_keys: track / loudness / shape, the selected ones last), each rank's in by_start's
    order (np.argsort of the starts, stable). cols = roll_shared.slot_colours. ->
    start, end, key, colour (as roll_draw.note_rects' screen() works it out; velocity -1 = ghost, a mask hides it;
    -2 - velocity = a track the track list shows faintly behind the highlighted one),
    first (rank r's notes = first[r] .. first[r + 1]), the longest note."""
    nslots = len(cols)
    n = len(by_start)
    first = np.zeros(nranks + 1, np.int64)
    for i in range(n):
        first[rank[i] + 1] += 1
    for r in range(nranks):
        first[r + 1] += first[r]
    at = first[:-1].copy()
    s = np.empty(n, np.int64)
    e = np.empty(n, np.int64)
    key = np.empty(n, np.int16)
    color = np.empty(n, np.int32)
    longest = 0
    for j in range(n):
        i = by_start[j]
        r = rank[i]
        o = at[r]
        at[r] += 1
        s[o], e[o], key[o] = notes[i, 0], notes[i, 1], notes[i, 2]
        longest = max(longest, notes[i, 1] - notes[i, 0])
        sl = notes[i, 4]
        if sl >= OWN0:  # (a track added by hand: its channel's colour, roll_shared.note_colours)
            ch = sl & 15
            c = ch if ch < 9 else 15 if ch == 9 else ch - 1
        else:
            c = cols[sl % nslots]
        if len(pics) and pics[min(max(notes[i, 5], 0), len(pics) - 1)]:
            c = picgroup + min(notes[i, 4], 15)
        if notes[i, 3] < 0:  # (-1: a mask's ghost, shade 31; -2 - velocity: a track shown behind the highlighted
            v = notes[i, 3]  # one, its velocity's shade 0..30 faded)
            color[o] = (ghost + c) * 32 + (31 if v == -1 else min(30, (-v - 2) // 4))
        else:
            color[o] = c * 32 + min(notes[i, 3], 127) // 4
    return s, e, key, color, first, longest


@njit(nogil=True)
def _block_range(s, lo, hi, t_lo, t_hi):
    """In s[lo:hi] (sorted): the first with s >= t_lo, the first with s > t_hi (np.searchsorted left / right)."""
    a, b = lo, hi
    while a < b:
        m = (a + b) // 2
        if s[m] < t_lo:
            a = m + 1
        else:
            b = m
    c, d = a, hi
    while c < d:
        m = (c + d) // 2
        if s[m] <= t_hi:
            c = m + 1
        else:
            d = m
    return a, c


@njit(nogil=True)
def order_screen(s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2, long=None,
                 t_short=0.0):
    """note_rects' screen() from paint_order's notes (ranks b0 .. b1, starts t_lo .. t_hi): x0, x1, key, colour of the ones
    on screen, already in painting order. long, t_short: roll_draw.long_notes (the compiled loop skips notes that
    end too early to show); every note is looked at here, the same ones show."""
    m = 0
    for r in range(b0, b1):
        lo, hi = _block_range(s, first[r], first[r + 1], t_lo, t_hi)
        m += hi - lo
    x0 = np.empty(m, np.int64)
    x1 = np.empty(m, np.int64)
    k = np.empty(m, np.int64)
    c = np.empty(m, np.int64)
    m = 0
    for r in range(b0, b1):
        lo, hi = _block_range(s, first[r], first[r + 1], t_lo, t_hi)
        for i in range(lo, hi):
            a = np.rint(s[i] * ax + bx)
            b = np.rint(e[i] * ax + bx)
            if b < kb or a > w or not shown[key[i]]:
                continue
            if clip and (b < c0 or a >= c2):
                continue
            x0[m], x1[m], k[m], c[m] = int(a), int(b), key[i], color[i]
            m += 1
    return x0[:m], x1[:m], k[:m], c[:m]


@njit(nogil=True)
def order_rects(s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2, left, right, keys,
                row0, row1, long=None, t_short=0.0):
    """order_screen and last_on_pixels in one: the rectangles, without the notes in between."""
    ranges = np.empty((b1 - b0, 2), np.int64)
    for r in range(b0, b1):
        ranges[r - b0, 0], ranges[r - b0, 1] = _block_range(s, first[r], first[r + 1], t_lo, t_hi)
    last = np.empty((right - left + 1) * keys * 4, np.int64)
    j = 0  # (the j-th note on screen)
    for r in range(b1 - b0):
        for i in range(ranges[r, 0], ranges[r, 1]):
            a = np.rint(s[i] * ax + bx)
            b = np.rint(e[i] * ax + bx)
            if b < kb or a > w or not shown[key[i]]:
                continue
            if clip and (b < c0 or a >= c2):
                continue
            x0, x1 = max(int(a), left), min(int(b), right)
            size = x1 - x0
            if 0 <= size < 4:
                last[((x0 - left) * keys + key[i]) * 4 + size] = j
            j += 1
    ra = np.empty(j, np.int64)
    rb = np.empty(j, np.int64)
    rc = np.empty(j, np.int64)
    rd = np.empty(j, np.int64)
    re = np.empty(j, np.int64)
    j = m = 0
    for r in range(b1 - b0):
        for i in range(ranges[r, 0], ranges[r, 1]):
            a = np.rint(s[i] * ax + bx)
            b = np.rint(e[i] * ax + bx)
            if b < kb or a > w or not shown[key[i]]:
                continue
            if clip and (b < c0 or a >= c2):
                continue
            x0, x1 = max(int(a), left), min(int(b), right)
            size = x1 - x0
            j += 1
            if 0 <= size < 4 and last[((x0 - left) * keys + key[i]) * 4 + size] != j - 1:
                continue
            ra[m], rb[m], rc[m], rd[m], re[m] = x0, row0[key[i]], max(x1 - 1, x0), row1[key[i]] - 1, color[i]
            m += 1
    return ra[:m].copy(), rb[:m].copy(), rc[:m].copy(), rd[:m].copy(), re[:m].copy()


NO_END = 1 << 30  # (a colour number's flag: the note's end was cut short for painting, roll_draw.covered_ends)


@njit(nogil=True)
def note_top(top_px, half, kb, top, w, h, x0, y0, x1, y1, color, shade):
    """top_px (the region's pixels, row by row, -1 filled) = note number * 2 + (1 = outline) of the note painted
    last on each pixel. Same pixels as a canvas rectangle with a 1-pixel outline: x0..x1 and y0..y1 inclusive.
    half = 1 where a note under the top one starts / ends (its fill shaded there), only with shade (the Look
    option "Show hidden note starts / ends", off by default: user 2026-10-31)."""
    iw = w - kb
    for k in range(len(x0)):
        a, b = max(y0[k], top), min(y1[k] + 1, h)
        c, d = max(x0[k], kb), min(x1[k] + 1, w)
        if b <= a or d <= c:
            continue
        solid = x1[k] - x0[k] < 2 or y1[k] - y0[k] < 2  # too small to have a fill: all outline
        left, right = c == x0[k], d == x1[k] + 1  # (its left / right outline on screen?)
        end = right and (color[k] & NO_END) == 0  # (its end column counts as an end)
        fill, edge = 2 * k, 2 * k + 1
        for y in range(a, b):
            row = (y - top) * iw - kb
            v = edge if solid or y == y0[k] or y == y1[k] else fill
            for x in range(c, d):
                p = row + x
                if shade:
                    mine = 1 if (left and x == c) or (end and x == d - 1) else 0
                    half[p] = (2 if half[p] != 0 else 0) | mine  # (1 = its start / end here, 2 = one under it)
                top_px[p] = v
            if v == fill:
                if left:
                    top_px[row + c] = edge
                if right:
                    top_px[row + d - 1] = edge
    for p in range(len(half)):
        half[p] = 1 if half[p] >= 2 else 0


@njit(nogil=True)
def paint_notes(img, kb, top, w, h, x0, y0, x1, y1, color, rgb, shade):
    """Each note's colours painted straight into img (pixels x 3), the last painted winning: the same pixels as
    note_top's notes on top coloured in, without that list. With shade, where a note under it starts / ends, a
    note's fill is shaded halfway to its edge colour."""
    iw = w - kb
    # (a key row's notes all cover the same pixel rows, so its first row stands for it: 1 = the top note's start /
    # end in that column, 2 = one under it)
    flags = np.zeros(max(h - top, 0) * max(iw, 0) if shade else 0, np.uint8)
    under = np.zeros(max(iw, 0), np.int64)
    for k in range(len(x0)):
        a, b = max(y0[k], top), min(y1[k] + 1, h)
        c, d = max(x0[k], kb), min(x1[k] + 1, w)
        if b <= a or d <= c:
            continue
        solid = x1[k] - x0[k] < 2 or y1[k] - y0[k] < 2
        left, right = c == x0[k], d == x1[k] + 1
        end = right and (color[k] & NO_END) == 0
        q = color[k] & (NO_END - 1)
        f0, f1, f2 = rgb[q, 0, 0], rgb[q, 0, 1], rgb[q, 0, 2]
        e0, e1, e2 = rgb[q, 1, 0], rgb[q, 1, 1], rgb[q, 1, 2]
        first = (a - top) * iw - kb
        m = 0  # (columns with a note under it starting / ending: under[:m])
        if shade:
            for x in range(first + c, first + d):
                if flags[x] != 0:
                    under[m] = x - first
                    m += 1
                    flags[x] = 2
            if left:
                flags[first + c] |= 1
            if end:
                flags[first + d - 1] |= 1
        s0 = s1 = s2 = 0
        if m:
            s0, s1, s2 = (np.int64(f0) + e0) // 2, (np.int64(f1) + e1) // 2, (np.int64(f2) + e2) // 2
        for y in range(a, b):
            row = (y - top) * iw - kb
            if solid or y == y0[k] or y == y1[k]:
                for x in range(c, d):
                    img[row + x, 0], img[row + x, 1], img[row + x, 2] = e0, e1, e2
            else:
                for x in range(c, d):
                    img[row + x, 0], img[row + x, 1], img[row + x, 2] = f0, f1, f2
                for i in range(m):
                    x = under[i]
                    img[row + x, 0], img[row + x, 1], img[row + x, 2] = s0, s1, s2
                if left:
                    img[row + c, 0], img[row + c, 1], img[row + c, 2] = e0, e1, e2
                if right:
                    img[row + d - 1, 0], img[row + d - 1, 1], img[row + d - 1, 2] = e0, e1, e2


@njit(nogil=True)
def _merge_runs(notes, order, a, b):
    """order[a:b] sorted by start (notes[:, 0]), stable: its runs already in order merged two by two."""
    n = b - a
    idx = order[a:b].copy()
    s = np.empty(n, np.int64)
    for q in range(n):
        s[q] = notes[idx[q], 0]
    bounds = [0]
    for q in range(1, n):
        if s[q] < s[q - 1]:
            bounds.append(q)
    bounds.append(n)
    idx2, s2 = np.empty(n, np.int64), np.empty(n, np.int64)
    while len(bounds) > 2:
        new = [0]
        for r in range(0, len(bounds) - 1, 2):
            lo = bounds[r]
            if r + 2 >= len(bounds):  # (an odd run out: copied as it is)
                hi = bounds[r + 1]
                idx2[lo:hi], s2[lo:hi] = idx[lo:hi], s[lo:hi]
                new.append(hi)
                continue
            mid, hi = bounds[r + 1], bounds[r + 2]
            i, j, o = lo, mid, lo
            while i < mid and j < hi:
                if s[j] < s[i]:  # (equal: the earlier run's first)
                    idx2[o], s2[o] = idx[j], s[j]
                    j += 1
                else:
                    idx2[o], s2[o] = idx[i], s[i]
                    i += 1
                o += 1
            while i < mid:
                idx2[o], s2[o] = idx[i], s[i]
                i += 1
                o += 1
            while j < hi:
                idx2[o], s2[o] = idx[j], s[j]
                j += 1
                o += 1
            new.append(hi)
        bounds = new
        idx, idx2 = idx2, idx
        s, s2 = s2, s
    order[a:b] = idx


@njit(nogil=True)
def overlap_order(notes):
    """engine.first_seen of slot * 256 + key and engine.overlap_order in one: (group, order), or two empty arrays
    when the ids are too spread out for a table (the NumPy way then)."""
    n = len(notes)
    lo, hi = 0, 0
    for i in range(n):
        g = notes[i, 4] * 256 + notes[i, 2]
        if i == 0 or g < lo:
            lo = g
        if i == 0 or g > hi:
            hi = g
    if n == 0 or lo < 0 or hi + 1 > 4 * n + 65536:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    seen = np.full(hi + 1, -1, np.int64)
    group = np.empty(n, np.int64)
    first = np.zeros(n + 1, np.int64)
    groups = 0
    for i in range(n):  # groups numbered in the order they first show up, counted
        g = notes[i, 4] * 256 + notes[i, 2]
        if seen[g] < 0:
            seen[g] = groups
            groups += 1
        group[i] = seen[g]
        first[seen[g] + 1] += 1
    for g in range(groups):
        first[g + 1] += first[g]
    at = first[:groups].copy()
    order = np.empty(n, np.int64)
    for i in range(n):  # by group, keeping the order inside each
        g = group[i]
        order[at[g]] = i
        at[g] += 1
    for g in range(groups):
        a, b = first[g], first[g + 1]
        for j in range(a + 1, b):  # by start inside each (stable; most come in sorted already)
            if notes[order[j], 0] < notes[order[j - 1], 0]:
                _merge_runs(notes, order, a, b)
                break
        j = a
        while j < b:  # the same start: the quietest first, then the longest first (stable)
            k = j + 1
            while k < b and notes[order[k], 0] == notes[order[j], 0]:
                k += 1
            if k - j > 1:
                _tie_order(notes, order, j, k)
            j = k
    return group, order


TIE_SORT_MOST = 32  # (a same-start run longer than this: merge sorted; insertion went n * n on stacked copies)


@njit(nogil=True)
def _tie_order(notes, order, j, k):
    """order[j:k] (one start) by velocity, quietest first, then the longest first; alike ones kept in their order.
    Short runs: insertion; long ones: a merge sort (the same order: 80,000 copies on one tick took 2.9 s)."""
    if k - j <= TIE_SORT_MOST:
        for p in range(j + 1, k):
            v = order[p]
            q = p - 1
            while q >= j:
                u = order[q]
                if notes[u, 3] > notes[v, 3] or (notes[u, 3] == notes[v, 3] and notes[u, 1] < notes[v, 1]):
                    order[q + 1] = u
                    q -= 1
                else:
                    break
            order[q + 1] = v
        return
    n = k - j
    src = order[j:k].copy()
    dst = np.empty(n, np.int64)
    width = 1
    while width < n:
        for lo in range(0, n, 2 * width):
            mid = min(lo + width, n)
            hi = min(lo + 2 * width, n)
            p, q, o = lo, mid, lo
            while p < mid and q < hi:
                u, v = src[p], src[q]
                # (v first only when strictly before u: quieter, or as loud and longer)
                if notes[v, 3] < notes[u, 3] or (notes[v, 3] == notes[u, 3] and notes[v, 1] > notes[u, 1]):
                    dst[o] = v
                    q += 1
                else:
                    dst[o] = u
                    p += 1
                o += 1
            while p < mid:
                dst[o] = src[p]
                p += 1
                o += 1
            while q < hi:
                dst[o] = src[q]
                q += 1
                o += 1
        src, dst = dst, src
        width *= 2
    order[j:k] = src


@njit(nogil=True)
def overlap_sweep(notes, order, group):
    """resolve_overlaps' work once sorted (order: by group, start, velocity, longest first): a note starting while
    earlier ones of its group still sound is stretched to where they would have ended and the one before it is
    cut there; notes left with no length are dropped (but the last of each group). -> (new rows, how many)."""
    n = len(order)
    out = np.empty((n, notes.shape[1]), np.int64)
    m = 0
    run = 0  # everything before in the group sounds until here
    for idx in range(n):
        i = order[idx]
        g, s, e = group[i], notes[i, 0], notes[i, 1]
        end = e
        if idx > 0 and group[order[idx - 1]] == g:
            if s < run:
                end = max(e, run)
            run = max(run, e)
        else:
            run = e
        last = True
        if idx + 1 < n:
            j = order[idx + 1]
            if group[j] == g:
                last = False
                if notes[j, 0] < run:
                    end = notes[j, 0]
        if last or end > s:
            for c in range(notes.shape[1]):
                out[m, c] = notes[i, c]
            out[m, 1] = end
            m += 1
    return out, m


@njit(nogil=True)
def _heap_push(hr, hi, size, r, i):
    """A note (rank r, place i) into winner_pieces' heap (lowest rank, then place, on top) -> its new size."""
    k = size
    hr[k], hi[k] = r, i
    while k > 0:
        p = (k - 1) // 2
        if hr[p] < hr[k] or (hr[p] == hr[k] and hi[p] <= hi[k]):
            break
        hr[p], hr[k] = hr[k], hr[p]
        hi[p], hi[k] = hi[k], hi[p]
        k = p
    return size + 1


@njit(nogil=True)
def _heap_pop(hr, hi, size):
    """The top of winner_pieces' heap taken off -> its new size."""
    size -= 1
    hr[0], hi[0] = hr[size], hi[size]
    k = 0
    while True:
        a, b, m = 2 * k + 1, 2 * k + 2, k
        if a < size and (hr[a] < hr[m] or (hr[a] == hr[m] and hi[a] < hi[m])):
            m = a
        if b < size and (hr[b] < hr[m] or (hr[b] == hr[m] and hi[b] < hi[m])):
            m = b
        if m == k:
            return size
        hr[m], hr[k] = hr[k], hr[m]
        hi[m], hi[k] = hi[k], hi[m]
        k = m


@njit(nogil=True)
def winner_pieces(group, s, e, rank, order):
    """engine.winner_stretches' pieces (Remove overlaps, split around): in each group, at every moment the sounding
    note with the lowest rank wins; walked once in time (order: by group, then start) with the sounding notes in a
    heap, so piling notes never makes it slower. -> (each piece's note, start, end, how many), by group, then time."""
    n = len(order)
    hr, hi = np.empty(n, np.int64), np.empty(n, np.int64)
    note, ps, pe = np.empty(2 * n, np.int64), np.empty(2 * n, np.int64), np.empty(2 * n, np.int64)
    m, i = 0, 0
    while i < n:
        g = group[order[i]]
        size, cur, since = 0, -1, 0
        t = s[order[i]]
        while True:
            while i < n and group[order[i]] == g and s[order[i]] <= t:  # (every note starting by now)
                size = _heap_push(hr, hi, size, rank[order[i]], order[i])
                i += 1
            while size and e[hi[0]] <= t:  # (ended ones off the top)
                size = _heap_pop(hr, hi, size)
            top = hi[0] if size else -1
            if top != cur:
                if cur >= 0 and t > since:
                    if m == len(note):  # (never: a note's pieces end at a start or an end, 2 per note at most)
                        break
                    note[m], ps[m], pe[m] = cur, since, t
                    m += 1
                cur, since = top, t
            nxt = s[order[i]] if i < n and group[order[i]] == g else -1
            if cur < 0 and nxt < 0:
                break
            if cur < 0:
                t = nxt
            elif nxt >= 0 and nxt < e[cur]:
                t = nxt
            else:
                t = e[cur]
    return note, ps, pe, m


@njit(nogil=True)
def stir_nearest_one(keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own, out):
    """recolour.nearest after its sort (_sorted_notes): for each spot (mid, key) the note nearest it, on the nearest
    key holding notes (lower on a tie), the note there whose middle is nearest (the earlier one on a tie); own: spot
    i is note i's own spot moved, the note itself as near wins. One core."""
    for s in range(len(mid)):
        out[s] = _near_one(s, keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own)


@njit(nogil=True, parallel=True)
def _stir_nearest_cores(keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own, out):
    for s in prange(len(mid)):
        out[s] = _near_one(s, keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own)


def stir_nearest(keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own, out):
    """stir_nearest_one on half the cores (on_cores)."""
    on_cores(_stir_nearest_cores, stir_nearest_one, len(mid), keys, first, last, line, ms, nk, nm, o, base, top,
             gap, mid, key, own, out)


@njit(nogil=True)
def _wrap_one(i, keys, a, b, mid, key):
    """recolour.Rows.wrapped for spot i: past its key row's notes = back in on that row's other side."""
    nkeys = len(keys)
    q = np.rint(key[i])
    lo_, hi_ = 0, nkeys
    while lo_ < hi_:
        h = (lo_ + hi_) >> 1
        if keys[h] < q:
            lo_ = h + 1
        else:
            hi_ = h
    r = min(max(lo_, 0), nkeys - 1)
    j = max(r - 1, 0)
    row = j if abs(keys[j] - q) <= abs(keys[r] - q) else r
    m, s, e = mid[i], a[row], b[row]
    if m < s or m > e:
        return s + np.mod(m - s, max(e - s, 1.0))
    return m


@njit(nogil=True)
def stir_wrap_one(keys, a, b, mid, key, out):
    """recolour.Rows.wrapped (Stir's Wrap around) for every spot. One core."""
    for i in range(len(mid)):
        out[i] = _wrap_one(i, keys, a, b, mid, key)


@njit(nogil=True, parallel=True)
def _stir_wrap_cores(keys, a, b, mid, key, out):
    for i in prange(len(mid)):
        out[i] = _wrap_one(i, keys, a, b, mid, key)


def stir_wrap(keys, a, b, mid, key, out):
    """stir_wrap_one on half the cores (on_cores)."""
    on_cores(_stir_wrap_cores, stir_wrap_one, len(mid), keys, a, b, mid, key, out)


@njit(nogil=True)
def _bounce_one(i, keys, a, b, mid, key):
    """recolour.Rows.wrapped(bounce=True) for spot i: past its key row's notes = bounced back off that end."""
    nkeys = len(keys)
    q = np.rint(key[i])
    lo_, hi_ = 0, nkeys
    while lo_ < hi_:
        h = (lo_ + hi_) >> 1
        if keys[h] < q:
            lo_ = h + 1
        else:
            hi_ = h
    r = min(max(lo_, 0), nkeys - 1)
    j = max(r - 1, 0)
    row = j if abs(keys[j] - q) <= abs(keys[r] - q) else r
    m, s, e = mid[i], a[row], b[row]
    if m < s or m > e:
        w = max(e - s, 1.0)
        u = np.mod(m - s, 2 * w)
        return s + (2 * w - u if u > w else u)
    return m


@njit(nogil=True)
def stir_bounce_one(keys, a, b, mid, key, out):
    """recolour.Rows.wrapped (Bounce back) for every spot. One core."""
    for i in range(len(mid)):
        out[i] = _bounce_one(i, keys, a, b, mid, key)


@njit(nogil=True, parallel=True)
def _stir_bounce_cores(keys, a, b, mid, key, out):
    for i in prange(len(mid)):
        out[i] = _bounce_one(i, keys, a, b, mid, key)


def stir_bounce(keys, a, b, mid, key, out):
    """stir_bounce_one on half the cores (on_cores)."""
    on_cores(_stir_bounce_cores, stir_bounce_one, len(mid), keys, a, b, mid, key, out)


@njit(nogil=True)
def _sample_at(i, a, x, y, out):
    """liquify.sample for spot i: the map a blended between its 4 grid points (the same sums, the same order)."""
    gy, gx = a.shape[0], a.shape[1]
    fx = min(max(x[i], 0.0), 1.0) * (gx - 1)
    fy = min(max(y[i], 0.0), 1.0) * (gy - 1)
    i0 = min(np.int64(fx), gx - 2)
    j0 = min(np.int64(fy), gy - 2)
    tx, ty = fx - i0, fy - j0
    for c in range(2):
        out[i, c] = ((a[j0, i0, c] * (1 - tx) + a[j0, i0 + 1, c] * tx) * (1 - ty)
                     + (a[j0 + 1, i0, c] * (1 - tx) + a[j0 + 1, i0 + 1, c] * tx) * ty)


@njit(nogil=True)
def liquify_sample_one(a, x, y, out):
    """liquify.sample (Liquify's map at spots of the colour box), one core."""
    for i in range(len(x)):
        _sample_at(i, a, x, y, out)


@njit(nogil=True, parallel=True)
def _liquify_sample_cores(a, x, y, out):
    for i in prange(len(x)):
        _sample_at(i, a, x, y, out)


def liquify_sample(a, x, y, out):
    """liquify_sample_one on half the cores (on_cores)."""
    on_cores(_liquify_sample_cores, liquify_sample_one, len(x), a, x, y, out)


@njit(nogil=True)
def _sample2(a, x, y):
    """liquify.sample of the map a (gy, gx, 2) at one spot: (across, up), the same sums in the same order."""
    gy, gx = a.shape[0], a.shape[1]
    fx = min(max(x, 0.0), 1.0) * (gx - 1)
    fy = min(max(y, 0.0), 1.0) * (gy - 1)
    i0 = min(np.int64(fx), gx - 2)
    j0 = min(np.int64(fy), gy - 2)
    tx, ty = fx - i0, fy - j0
    v0 = (a[j0, i0, 0] * (1 - tx) + a[j0, i0 + 1, 0] * tx) * (1 - ty) + (a[j0 + 1, i0, 0] * (1 - tx)
                                                                        + a[j0 + 1, i0 + 1, 0] * tx) * ty
    v1 = (a[j0, i0, 1] * (1 - tx) + a[j0, i0 + 1, 1] * tx) * (1 - ty) + (a[j0 + 1, i0, 1] * (1 - tx)
                                                                        + a[j0 + 1, i0 + 1, 1] * tx) * ty
    return v0, v1


@njit(nogil=True)
def _straight_at(P, x, y):
    """warp._straight at one spot: (value across, up, d/dx across, up, d/dy across, up), the same sums in the same
    order (value = _sample2's)."""
    gy, gx = P.shape[0], P.shape[1]
    fx = min(max(x, 0.0), 1.0) * (gx - 1)
    fy = min(max(y, 0.0), 1.0) * (gy - 1)
    i0 = min(np.int64(fx), gx - 2)
    j0 = min(np.int64(fy), gy - 2)
    tx, ty = fx - i0, fy - j0
    mx = (1.0 if (x >= 0.0 and x <= 1.0) else 0.0) * float(gx - 1)
    my = (1.0 if (y >= 0.0 and y <= 1.0) else 0.0) * float(gy - 1)
    out = np.empty(6)
    for c in range(2):
        a, b, cc, d = P[j0, i0, c], P[j0, i0 + 1, c], P[j0 + 1, i0, c], P[j0 + 1, i0 + 1, c]
        lo, hi = a * (1 - tx) + b * tx, cc * (1 - tx) + d * tx
        out[c] = lo * (1 - ty) + hi * ty
        out[2 + c] = ((b - a) * (1 - ty) + (d - cc) * ty) * mx
        out[4 + c] = (hi - lo) * my
    return out[0], out[1], out[2], out[3], out[4], out[5]


@njit(nogil=True)
def _eased_part(v, g):
    """warp._eased's parts(v, g) with slopes for one number: (cell, eased share, its slope)."""
    f = min(max(v, 0.0), 1.0) * (g - 1)
    i = min(np.int64(f), g - 2)
    t = f - i
    s = t * t * (3.0 - 2.0 * t)
    m = 1.0 if (v >= 0.0 and v <= 1.0) else 0.0
    return i, s, 6.0 * t * (1.0 - t) * m * float(g - 1)


@njit(nogil=True)
def _eased_at(P, x, y):
    """warp._eased(P, x, y, slopes=True) at one spot: (value across, up, d/dx across, up, d/dy across, up)."""
    i, sx, dx = _eased_part(x, P.shape[1])
    j, sy, dy = _eased_part(y, P.shape[0])
    out = np.empty(6)
    for c in range(2):
        a, b, cc, d = P[j, i, c], P[j, i + 1, c], P[j + 1, i, c], P[j + 1, i + 1, c]
        lo, hi = a + (b - a) * sx, cc + (d - cc) * sx
        out[c] = lo + (hi - lo) * sy
        out[2 + c] = ((b - a) + ((d - cc) - (b - a)) * sy) * dx
        out[4 + c] = (hi - lo) * dy
    return out[0], out[1], out[2], out[3], out[4], out[5]


@njit(nogil=True)
def _bern_part(v, n):
    """warp._bern with slopes for one number along n cells: (cell, 4 weights, 4 slopes)."""
    f = min(max(v, 0.0), 1.0) * float(n)
    i = min(np.int64(f), n - 1)
    t = f - i
    u = 1.0 - t
    m = (1.0 if (v >= 0.0 and v <= 1.0) else 0.0) * float(n)
    w = np.empty(4)
    d = np.empty(4)
    w[0], w[1], w[2], w[3] = u * u * u, 3.0 * t * u * u, 3.0 * t * t * u, t * t * t
    d[0], d[1] = -3.0 * u * u * m, 3.0 * u * (u - 2.0 * t) * m
    d[2], d[3] = 3.0 * t * (2.0 * u - t) * m, 3.0 * t * t * m
    return i, w, d


@njit(nogil=True)
def _net_at(C, x, y):
    """warp._net(C, x, y, slopes=True) at one spot: (value across, up, d/dx across, up, d/dy across, up)."""
    i, wx, dx = _bern_part(x, (C.shape[1] - 1) // 3)
    j, wy, dy = _bern_part(y, (C.shape[0] - 1) // 3)
    out = np.zeros(6)
    for b in range(4):
        r = 3 * j + b
        q = 3 * i
        for c in range(2):
            rb = ((C[r, q, c] * wx[0] + C[r, q + 1, c] * wx[1]) + C[r, q + 2, c] * wx[2]) + C[r, q + 3, c] * wx[3]
            sb = ((C[r, q, c] * dx[0] + C[r, q + 1, c] * dx[1]) + C[r, q + 2, c] * dx[2]) + C[r, q + 3, c] * dx[3]
            out[c] = out[c] + rb * wy[b]
            out[2 + c] = out[2 + c] + sb * wy[b]
            out[4 + c] = out[4 + c] + rb * dy[b]
    return out[0], out[1], out[2], out[3], out[4], out[5]


@njit(nogil=True)
def _even_at(v, L):
    """warp._to_even for one number: (its place on the even grid, the stretch du / dv); L empty = even (as it is).
    The same sums: (cell + (v - its line) / its width) / n, 1 / (n * width)."""
    n = len(L) - 1
    if n < 1 or v < 0.0 or v > 1.0:
        return v, 1.0
    lo, hi = 0, n - 1
    while lo < hi:
        m = (lo + hi + 1) >> 1
        if L[m] <= v:
            lo = m
        else:
            hi = m - 1
    w = L[lo + 1] - L[lo]
    return (lo + (v - L[lo]) / w) / n, 1.0 / (n * w)


@njit(nogil=True)
def _newton_one(i, P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx, by, best):
    """warp._newton for spot i (the same steps, sums and order as its arrays). smooth = the kind: 0 Straight
    cells, 1 Smooth, 2 a control net (handles dragged). lx / ly: a split grid's lines (empty = that way even)."""
    x, y = sx[i], sy[i]
    b = np.inf
    ox, oy = x, y
    for step in range(steps):
        ex, fx = _even_at(x, lx)
        ey, fy = _even_at(y, ly)
        if smooth == 2:
            vx, vy, dxx, dxy, dyx, dyy = _net_at(P, ex, ey)
        elif smooth:
            vx, vy, dxx, dxy, dyx, dyy = _eased_at(P, ex, ey)
        else:
            vx, vy, dxx, dxy, dyx, dyy = _straight_at(P, ex, ey)
        if len(lx):
            dxx, dxy = dxx * fx, dxy * fx
        if len(ly):
            dyx, dyy = dyx * fy, dyy * fy
        rx, ry = x + vx - px[i], y + vy - py[i]
        err = math.sqrt(rx * rx + ry * ry)
        if err < b:
            b, ox, oy = err, x, y
        go = err > 1e-9
        if has_b and step == give_step:
            go = go and err < give_far
        if not go:
            break
        a, bb, c, e = 1 + dxx, dyx, dxy, 1 + dyy
        det = a * e - bb * c
        if abs(det) > 1e-6:
            ux, uy = (e * rx - bb * ry) / det, (a * ry - c * rx) / det
        else:
            ux, uy = rx, ry
        st = math.sqrt(ux * ux + uy * uy)
        cut = 0.2 / max(st, 1e-300) if st > 0.2 else 1.0
        nx, ny = x - ux * cut, y - uy * cut
        if has_b:
            nx = min(max(nx, bounds[i, 0]), bounds[i, 1])
            ny = min(max(ny, bounds[i, 2]), bounds[i, 3])
        x, y = nx, ny
    bx[i], by[i], best[i] = ox, oy, b


@njit(nogil=True)
def warp_newton_one(P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx, by, best):
    """warp._newton (Newton steps toward s + bend(s) = p, the Warp's map turned round), each spot on its own: the
    best spot each reached (bx, by) and how far off (best). bounds (n, 4): kept inside them when has_b. One core."""
    for i in range(len(px)):
        _newton_one(i, P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx, by, best)


@njit(nogil=True, parallel=True)
def _warp_newton_cores(P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx, by, best):
    for i in prange(len(px)):
        _newton_one(i, P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx, by, best)


def warp_newton(P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx, by, best):
    """warp_newton_one on half the cores (on_cores)."""
    on_cores(_warp_newton_cores, warp_newton_one, len(px), P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps,
             give_step, give_far, bx, by, best)


@njit(nogil=True)
def _bend_one(i, P, smooth, lx, ly, x, y, ox, oy):
    """warp.bend_at for spot i: how far it moves forward (the same sums in the same order)."""
    ex = _even_at(x[i], lx)[0] if len(lx) else x[i]
    ey = _even_at(y[i], ly)[0] if len(ly) else y[i]
    if smooth == 2:
        v = _net_at(P, ex, ey)
    elif smooth:
        v = _eased_at(P, ex, ey)
    else:
        v = _straight_at(P, ex, ey)
    ox[i], oy[i] = v[0], v[1]


@njit(nogil=True)
def warp_bend_one(P, smooth, lx, ly, x, y, ox, oy):
    """warp.bend_at forwards at every spot (ox, oy: how far each moves); smooth = the kind (0 Straight cells,
    1 Smooth, 2 a control net), lx / ly a split grid's lines (empty = even). One core."""
    for i in range(len(x)):
        _bend_one(i, P, smooth, lx, ly, x, y, ox, oy)


@njit(nogil=True, parallel=True)
def _warp_bend_cores(P, smooth, lx, ly, x, y, ox, oy):
    for i in prange(len(x)):
        _bend_one(i, P, smooth, lx, ly, x, y, ox, oy)


def warp_bend(P, smooth, lx, ly, x, y, ox, oy):
    """warp_bend_one on half the cores (on_cores)."""
    on_cores(_warp_bend_cores, warp_bend_one, len(x), P, smooth, lx, ly, x, y, ox, oy)


@njit(nogil=True)
def _landed(near, gy, gx, x, y):
    """The spot (x, y)'s map cell is one a fold lands on (near: (gy - 1) * (gx - 1), or empty)."""
    if not len(near):
        return False
    ci = min(np.int64(min(max(x, 0.0), 1.0) * (gx - 1)), gx - 2)
    cj = min(np.int64(min(max(y, 0.0), 1.0) * (gy - 1)), gy - 2)
    return near[cj * (gx - 1) + ci] != 0


@njit(nogil=True)
def _exact_one(i, P, smooth, lx, ly, a, near, x, y, steps, ox, oy, best, nob):
    """warp.exact_offsets for spot i: the map a's answer, then Newton's steps from it; (ox, oy) = the offset, or
    NaN when it doesn't settle or its map cell is one a fold lands on (near: (gy - 1) * (gx - 1), or empty; not
    solved at all: its answer would be thrown away)."""
    if _landed(near, a.shape[0], a.shape[1], x[i], y[i]):
        ox[i], oy[i] = np.nan, np.nan
        return
    d0, d1 = _sample2(a, x[i], y[i])
    ox[i], oy[i] = x[i] + d0, y[i] + d1
    _newton_one(i, P, x, y, smooth, lx, ly, ox, oy, nob, False, steps, 0, 0.0, ox, oy, best)
    if not (best[i] < 1e-7):
        ox[i], oy[i] = np.nan, np.nan
    else:
        ox[i], oy[i] = ox[i] - x[i], oy[i] - y[i]


@njit(nogil=True)
def warp_exact_one(P, smooth, lx, ly, a, near, x, y, steps, ox, oy):
    """warp.exact_offsets for every spot: each spot's exact fetch from the map's answer (NaN: the map's stands).
    One core."""
    best, nob = np.empty(len(x)), np.zeros((1, 4))
    for i in range(len(x)):
        _exact_one(i, P, smooth, lx, ly, a, near, x, y, steps, ox, oy, best, nob)


@njit(nogil=True, parallel=True)
def _warp_exact_cores(P, smooth, lx, ly, a, near, x, y, steps, ox, oy):
    best, nob = np.empty(len(x)), np.zeros((1, 4))
    for i in prange(len(x)):
        _exact_one(i, P, smooth, lx, ly, a, near, x, y, steps, ox, oy, best, nob)


def warp_exact(P, smooth, lx, ly, a, near, x, y, steps, ox, oy):
    """warp_exact_one on half the cores (on_cores)."""
    on_cores(_warp_exact_cores, warp_exact_one, len(x), P, smooth, lx, ly, a, near, x, y, steps, ox, oy)


@njit(nogil=True)
def _newton_lazy(P, px, py, smooth, lx, ly, sx, sy, steps, lazy):
    """_newton_one for one spot p from s (no bounds) + the matrix Newton inverts (a, b, c, e) at the best point (the
    bend's slopes there): (x, y, how far off, a, b, c, e). lazy > 0: a step taken from a spot already that close (and
    a matrix that can be turned round) is the answer without looking again, how far off = err * err (Newton's next
    step: within 1e-9 from there). warp._newton_lazy's sums, one spot."""
    x, y = sx, sy
    b = np.inf
    ox, oy = x, y
    ja, jb, jc, je = 1.0, 0.0, 0.0, 1.0
    for step in range(steps):
        ex, fx = _even_at(x, lx)
        ey, fy = _even_at(y, ly)
        if smooth == 2:
            vx, vy, dxx, dxy, dyx, dyy = _net_at(P, ex, ey)
        elif smooth:
            vx, vy, dxx, dxy, dyx, dyy = _eased_at(P, ex, ey)
        else:
            vx, vy, dxx, dxy, dyx, dyy = _straight_at(P, ex, ey)
        if len(lx):
            dxx, dxy = dxx * fx, dxy * fx
        if len(ly):
            dyx, dyy = dyx * fy, dyy * fy
        rx, ry = x + vx - px, y + vy - py
        err = math.sqrt(rx * rx + ry * ry)
        a, bb, c, e = 1 + dxx, dyx, dxy, 1 + dyy
        if err < b:
            b, ox, oy = err, x, y
            ja, jb, jc, je = a, bb, c, e
        if not err > 1e-9:
            break
        det = a * e - bb * c
        if abs(det) > 1e-6:
            ux, uy = (e * rx - bb * ry) / det, (a * ry - c * rx) / det
        else:
            ux, uy = rx, ry
        st = math.sqrt(ux * ux + uy * uy)
        cut = 0.2 / max(st, 1e-300) if st > 0.2 else 1.0
        nx, ny = x - ux * cut, y - uy * cut
        if lazy > 0 and err <= lazy and abs(det) > 1e-6:
            return nx, ny, err * err, ja, jb, jc, je
        x, y = nx, ny
    return ox, oy, b, ja, jb, jc, je


@njit(nogil=True)
def _exact3_one(i, P, smooth, lx, ly, a, near, x0, y0, v0, v1, v2, v3, steps, lazy, ox, oy):
    """warp.exact3_offsets for the spot (x0, y0) and its two arrows' ends (+ (v0, v1), + (v2, v3)): offsets into ox /
    oy at 3 i .. 3 i + 2 (NaN: the map's). The middle: Newton from the map's answer; each end from where the middle's
    answer + the bend's slopes there say it lands (s(p + v) ~ s(p) + J^-1 v), else from the map's answer."""
    gy, gx = a.shape[0], a.shape[1]
    for q in range(3):
        ox[3 * i + q], oy[3 * i + q] = np.nan, np.nan
    sx = sy = det = 0.0
    ja, jb, jc, je = 1.0, 0.0, 0.0, 1.0
    guess = False
    if not _landed(near, gy, gx, x0, y0):
        d0, d1 = _sample2(a, x0, y0)
        bx, by, e, ja_, jb_, jc_, je_ = _newton_lazy(P, x0, y0, smooth, lx, ly, x0 + d0, y0 + d1, steps, lazy)
        if e < 1e-7:
            ox[3 * i], oy[3 * i] = bx - x0, by - y0
            sx, sy, ja, jb, jc, je = bx, by, ja_, jb_, jc_, je_
            det = ja * je - jb * jc
            guess = abs(det) > 1e-6
    for q in range(2):
        vx, vy = (v0, v1) if q == 0 else (v2, v3)
        px, py = x0 + vx, y0 + vy
        if _landed(near, gy, gx, px, py):
            continue
        if guess:
            ux, uy = (je * vx - jb * vy) / det, (ja * vy - jc * vx) / det
            ex, ey, e, _, _, _, _ = _newton_lazy(P, px, py, smooth, lx, ly, sx + ux, sy + uy, steps, lazy)
            if e < 1e-7:
                ox[3 * i + 1 + q], oy[3 * i + 1 + q] = ex - px, ey - py
                continue
        e0, e1 = _sample2(a, px, py)
        ex, ey, e, _, _, _, _ = _newton_lazy(P, px, py, smooth, lx, ly, px + e0, py + e1, steps, lazy)
        if e < 1e-7:
            ox[3 * i + 1 + q], oy[3 * i + 1 + q] = ex - px, ey - py


@njit(nogil=True)
def _unit_back(x, y, fp):
    """liquify._placed + recolour.from_unit for one spot of the colour box (Edges: escape = clipped, else wrapped
    round then clipped; Wrap around: neither, the rows below bring it back): (middle in ticks, key). fp = [edge (0
    escape, 1 tiled, 2 Wrap around), turned, a0, a1 - a0, b0, b1 - b0, b1 > b0, f1, f2, t0, width, k0, height,
    k1 > k0] (+ Wrap around: 1, rows R, the R rows' keys, first starts, repeat ends = recolour.Rows.wrapped after
    it: key_wrapped's, then _wrap_one's sums; + Repeat the colours' key height after them when it has one)."""
    if fp[0] != 2.0:
        if fp[0] != 0.0:
            if x < -1e-9 or x > 1 + 1e-9:
                x = np.mod(x, 1.0)
            if y < -1e-9 or y > 1 + 1e-9:
                y = np.mod(y, 1.0)
        x, y = min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)
    if fp[1] != 0.0:
        x2 = fp[2] + x * fp[3]
        y2 = fp[4] + y * fp[5] if fp[6] != 0.0 else y
        x, y = 0.5 + fp[8] * (y2 - 0.5), 0.5 + fp[7] * (x2 - 0.5)
    m, k = fp[9] + x * fp[10], (fp[11] + y * fp[12] if fp[13] != 0.0 else fp[11])
    if len(fp) > 15 and (fp[14] == 1.0 or fp[14] == 2.0 or fp[14] == 3.0):  # (Wrap around: past its key row's
        # notes = back in on that row's other side; 2.0 / 3.0 = Bounce back / edge twice: bounced off the ends
        # instead, Rows.key_bounced + _bounce_one's sums, the rows' numbers = their bounce lines)
        bounce = fp[14] != 1.0
        nr = np.int64(fp[15])
        if bounce:
            if len(fp) >= 16 + 3 * nr + 2:  # (the lowest / highest key line after the rows' numbers:
                # Rows.bounce_of's, on the colours' runs)
                base = fp[16 + 3 * nr]
                h = fp[16 + 3 * nr + 1] - base
            elif fp[14] == 3.0:
                base = fp[16] - 0.5
                h = (fp[16 + nr - 1] - fp[16]) + 1.0
            else:
                base = fp[16]
                h = fp[16 + nr - 1] - fp[16]
            if k < base or k > base + h:
                if h <= 0.0:
                    k = base
                else:
                    u = np.mod(k - base, 2 * h)
                    k = base + (2 * h - u if u > h else u)
        else:
            base = fp[16] - 0.5
            h = (fp[16 + nr - 1] - fp[16]) + 1.0
            if len(fp) > 16 + 3 * nr:
                h = fp[16 + 3 * nr]
            if k < base or k >= base + h:
                k = base + np.mod(k - base, h)
        q = np.rint(k)
        lo_, hi_ = 0, nr
        while lo_ < hi_:
            h = (lo_ + hi_) >> 1
            if fp[16 + h] < q:
                lo_ = h + 1
            else:
                hi_ = h
        r = min(max(lo_, 0), nr - 1)
        j = max(r - 1, 0)
        row = j if abs(fp[16 + j] - q) <= abs(fp[16 + r] - q) else r
        s, e = fp[16 + nr + row], fp[16 + 2 * nr + row]
        if m < s or m > e:
            w = max(e - s, 1.0)
            if bounce:
                u = np.mod(m - s, 2 * w)
                m = s + (2 * w - u if u > w else u)
            else:
                m = s + np.mod(m - s, w)
    return m, k


@njit(nogil=True)
def _near_at(m, k, keys, first, last, line, ms, o, base, top, gap):
    """recolour.nearest (own=False) for one spot (middle m, key k): _near_one without a note of its own."""
    nkeys = len(keys)
    q = np.rint(k)
    lo_, hi_ = 0, nkeys
    while lo_ < hi_:
        h = (lo_ + hi_) >> 1
        if keys[h] < q:
            lo_ = h + 1
        else:
            hi_ = h
    i = min(max(lo_, 0), nkeys - 1)
    j = max(i - 1, 0)
    row = j if abs(keys[j] - q) <= abs(keys[i] - q) else i
    lo, hi = first[row], last[row]
    c = min(max(m, base), top)
    v = c - base + row * gap
    a, b = lo, hi
    while a < b:
        h = (a + b) >> 1
        if line[h] < v:
            a = h + 1
        else:
            b = h
    p = min(max(a, lo), hi - 1)
    p0 = max(p - 1, lo)
    if abs(ms[p0] - m) <= abs(ms[p] - m):
        p = p0
    return o[p]


ROUND_INNER = 7  # (liquify._RING: look 0 = the middle, 1 .. 6 the inner ring, 7 on the outer ring)
SOFT_TABLE = 4  # (liquify.SOFT_MOST: _cover_at's table holds (nt - 1) * 4 + nk - 1)


@njit(nogil=True)
def _round_at(sx, sy, r, ring, fp, keys, first, last, line, ms, o, base, top, gap, now):
    """liquify._round_vote for one spot fetching from (sx, sy), looks out to r: the middle + the outer ring first;
    all one colour = the middle's note; else the inner ring too and the colour with the most weight wins (a tie: the
    middle's, then the lower colour), its first look's note."""
    L = len(ring)
    got = np.empty(L, np.int64)
    for k in range(L):
        if k == 0 or k >= ROUND_INNER:
            m, kk = _unit_back(sx + ring[k, 0] * r, sy + ring[k, 1] * r, fp)
            got[k] = _near_at(m, kk, keys, first, last, line, ms, o, base, top, gap)
    c0 = now[got[0]]
    mixed = False
    for k in range(ROUND_INNER, L):
        if now[got[k]] != c0:
            mixed = True
    if not mixed:
        return got[0]
    for k in range(1, ROUND_INNER):
        m, kk = _unit_back(sx + ring[k, 0] * r, sy + ring[k, 1] * r, fp)
        got[k] = _near_at(m, kk, keys, first, last, line, ms, o, base, top, gap)
    cols = np.empty(L, np.int64)
    score = np.zeros(L)
    nc = 0
    for k in range(L):  # (each colour's weight summed in look order, as np.bincount does)
        c = now[got[k]]
        q = 0
        while q < nc and cols[q] != c:
            q += 1
        if q == nc:
            cols[q] = c
            nc += 1
        score[q] += ring[k, 2]
    score[0] += 1e-6  # (the middle's colour is the first one met)
    best = 0
    for q in range(1, nc):
        if score[q] > score[best] or (score[q] == score[best] and cols[q] < cols[best]):
            best = q
    for k in range(L):
        if now[got[k]] == cols[best]:
            return got[k]
    return got[0]


@njit(nogil=True)
def _cover_at(mid, key, vt0, vt1, vk0, vk1, nt, nk, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap,
              now):
    """liquify._covered for one note: nt x nk looks over what it covers (tstart / ta / tb: each count's looks,
    nearest the middle first) vote, the most common colour wins (a tie: the one looked at first); its look's note."""
    t = (nt - 1) * SOFT_TABLE + (nk - 1)
    a0, a1 = tstart[t], tstart[t + 1]
    s = a1 - a0
    got = np.empty(s, np.int64)
    for j in range(s):
        pm = mid + ta[a0 + j] * vt0 + tb[a0 + j] * vk0
        pk = key + ta[a0 + j] * vt1 + tb[a0 + j] * vk1
        got[j] = _near_at(pm, pk, keys, first, last, line, ms, o, base, top, gap)
    if s == 1:
        return got[0]
    cols = np.empty(s, np.int64)
    count = np.zeros(s, np.int64)
    firstj = np.zeros(s, np.int64)
    nc = 0
    for j in range(s):
        c = now[got[j]]
        q = 0
        while q < nc and cols[q] != c:
            q += 1
        if q == nc:
            cols[q], firstj[q] = c, j
            nc += 1
        count[q] += 1
    best = 0
    for q in range(1, nc):
        vq, vb = count[q] * (s + 1) - firstj[q], count[best] * (s + 1) - firstj[best]
        if vq > vb or (vq == vb and cols[q] < cols[best]):
            best = q
    return got[firstj[best]]


@njit(nogil=True)
def _soft_fetch(a, x, y, ox, oy, s100):
    """Where the spot (x, y) fetches from: its exact fetch (ox, oy), or the map a's, blended (ox NaN)."""
    if np.isnan(ox):
        d0, d1 = _sample2(a, x, y)
        return x + d0 * s100, y + d1 * s100
    return x + ox, y + oy


@njit(nogil=True)
def _soft_one(i, at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top,
              gap, now, out):
    """liquify.found's Edges: Smooth for note idx[i] at spot (x[i], y[i]) of the box (the same sums, the same
    order as its arrays). c = [tick's step across, up (box units), half a key's across, up, one key's height,
    strength / 100, SOFT_SQUASHED, SOFT_REACH, 1 = Edges: Sharp (the nearest note alone, C7)(, 1 = ox / oy hold
    three a spot)]. ox / oy: each spot's exact fetch (a Warp's, warp.exact_offsets; NaN = the map's), one a spot,
    or three a spot interleaved (c[9] = 1: also the ends of the note's length arrow and key arrow), or both empty."""
    s100 = c[5]
    x0, y0 = x[i], y[i]
    per = 0
    if len(ox):
        per = 3 if len(c) > 9 and c[9] != 0 else 1
    nan = np.nan
    if per == 3:
        o0, o1, o2, o3, o4, o5 = ox[3 * i], oy[3 * i], ox[3 * i + 1], oy[3 * i + 1], ox[3 * i + 2], oy[3 * i + 2]
    elif per == 1:
        o0, o1, o2, o3, o4, o5 = ox[i], oy[i], nan, nan, nan, nan
    else:
        o0 = o1 = o2 = o3 = o4 = o5 = nan
    sx, sy = _soft_fetch(a, x0, y0, o0, o1, s100)
    mid, key = _unit_back(sx, sy, fp)
    if c[8] != 0:  # (Edges: Sharp, the Liquify: the nearest note alone)
        out[i] = _near_at(mid, key, keys, first, last, line, ms, o, base, top, gap)
        return
    j = idx[i]
    s, e = float(at[j, 0]), float(at[j, 1])
    h = max((e - s) / 2, 0.5)
    X, Y = _soft_fetch(a, x0 + c[0] * h, y0 + c[1] * h, o2, o3, s100)
    m1, k1 = _unit_back(X, Y, fp)
    X, Y = _soft_fetch(a, x0 + c[2], y0 + c[3], o4, o5, s100)
    m3, k3 = _unit_back(X, Y, fp)
    vt0, vt1 = (m1 - mid) * 2, (k1 - key) * 2
    vk0, vk1 = (m3 - mid) * 2, (k3 - key) * 2
    ut, uk = vt0 / (2 * h), vt1
    wt, wk = vk0 / (2 * h), vk1
    area = abs(ut * wk - uk * wt)
    if area <= c[6]:
        grow = min(max(1.0 / math.sqrt(max(area, 1e-12)) - 1.0, 0.0), 1.0)
        if grow < 0.05:
            out[i] = _near_at(mid, key, keys, first, last, line, ms, o, base, top, gap)
        else:
            out[i] = _round_at(sx, sy, c[4] * c[7] * grow, ring, fp, keys, first, last, line, ms, o, base, top, gap,
                               now)
        return
    nt = np.int64(min(max(np.ceil(math.sqrt(ut * ut + uk * uk)), 1.0), float(SOFT_TABLE)))
    nk = np.int64(min(max(np.ceil(math.sqrt(wt * wt + wk * wk)), 1.0), float(SOFT_TABLE)))
    out[i] = _cover_at(mid, key, vt0, vt1, vk0, vk1, nt, nk, tstart, ta, tb, keys, first, last, line, ms, o, base,
                       top, gap, now)


@njit(nogil=True)
def warp_soft_one(at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top,
                  gap, now, out):
    """liquify.found's Edges: Smooth (the Warp's) for every note idx: the note each takes its colour from. One
    core."""
    for i in range(len(idx)):
        _soft_one(i, at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top,
                  gap, now, out)


@njit(nogil=True, parallel=True)
def _warp_soft_cores(at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top,
                     gap, now, out):
    for i in prange(len(idx)):
        _soft_one(i, at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top,
                  gap, now, out)


def warp_soft(at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap,
              now, out):
    """warp_soft_one on half the cores (on_cores)."""
    on_cores(_warp_soft_cores, warp_soft_one, len(idx), at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys,
             first, last, line, ms, o, base, top, gap, now, out)


@njit(nogil=True)
def _soft2_one(i, at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap, now,
               P, smooth, lx, ly, near, steps, lazy, ox, oy, out):
    """_soft_one for note idx[i] with its three exact fetches worked out first (_exact3_one: its middle + its two
    arrows' ends, the arrows as _soft_one reads them from c) into ox / oy (3 a note). Edges: Smooth only."""
    j = idx[i]
    s, e = float(at[j, 0]), float(at[j, 1])
    h = max((e - s) / 2, 0.5)
    _exact3_one(i, P, smooth, lx, ly, a, near, x[i], y[i], c[0] * h, c[1] * h, c[2], c[3], steps, lazy, ox, oy)
    _soft_one(i, at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap,
              now, out)


@njit(nogil=True)
def warp_soft2_one(at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap, now,
                   P, smooth, lx, ly, near, steps, lazy, out):
    """liquify.found's Edges: Smooth for a Warp with its exact fetches (warp.exact3_offsets) worked out note by note
    inside: the note each takes its colour from. c as warp_soft's with c[9] = 1. One core."""
    ox, oy = np.empty(3 * len(idx)), np.empty(3 * len(idx))
    for i in range(len(idx)):
        _soft2_one(i, at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap,
                   now, P, smooth, lx, ly, near, steps, lazy, ox, oy, out)


@njit(nogil=True, parallel=True)
def _warp_soft2_cores(at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap,
                      now, P, smooth, lx, ly, near, steps, lazy, out):
    ox, oy = np.empty(3 * len(idx)), np.empty(3 * len(idx))
    for i in prange(len(idx)):
        _soft2_one(i, at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap,
                   now, P, smooth, lx, ly, near, steps, lazy, ox, oy, out)


def warp_soft2(at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top, gap, now, P,
               smooth, lx, ly, near, steps, lazy, out):
    """warp_soft2_one on half the cores (on_cores)."""
    on_cores(_warp_soft2_cores, warp_soft2_one, len(idx), at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first,
             last, line, ms, o, base, top, gap, now, P, smooth, lx, ly, near, steps, lazy, out)


@njit(nogil=True)
def _near_one(s, keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own):
    """stir_nearest's work for spot s."""
    nkeys = len(keys)
    q = np.rint(key[s])
    lo_, hi_ = 0, nkeys  # (np.searchsorted(keys, q): first key >= q)
    while lo_ < hi_:
        h = (lo_ + hi_) >> 1
        if keys[h] < q:
            lo_ = h + 1
        else:
            hi_ = h
    i = min(max(lo_, 0), nkeys - 1)
    j = max(i - 1, 0)
    row = j if abs(keys[j] - q) <= abs(keys[i] - q) else i
    lo, hi = first[row], last[row]
    m = mid[s]
    c = min(max(m, base), top)
    v = c - base + row * gap
    a, b = lo, hi  # (np.searchsorted(line, v) inside the row's own stretch: the rows never mix)
    while a < b:
        h = (a + b) >> 1
        if line[h] < v:
            a = h + 1
        else:
            b = h
    p = min(max(a, lo), hi - 1)
    p0 = max(p - 1, lo)
    if abs(ms[p0] - m) <= abs(ms[p] - m):
        p = p0
    got = o[p]
    if own and nk[s] == keys[row] and abs(nm[s] - m) <= abs(ms[p] - m) + 1e-9:
        got = s
    return got


@njit(nogil=True)
def _stir_q(x, y, fp, ip):
    """recolour.area_spot_q of one spot (a circle / square / diamond area): 0 in its middle, 1 on its outline and
    past it, rounded to 9 places."""
    X = (x - fp[9]) * fp[11] / fp[13]
    Y = (y - fp[10]) * fp[12] / fp[13]
    if ip[3]:
        X, Y = X * fp[14] + Y * fp[15], Y * fp[14] - X * fp[15]
    if ip[4]:
        X = X - fp[16] * Y
    X, Y = X / fp[17], Y / fp[18]
    if ip[2] == 1:
        d = max(abs(X), abs(Y))
    elif ip[2] == 2:
        d = abs(X) + abs(Y)
    else:
        d = np.hypot(X, Y)
    d = np.rint(d * 1e9) / 1e9
    return min(max(d, 0.0), 1.0)


@njit(nogil=True)
def _stir_one(px, py, fp, ip):
    """recolour.stir_from's middle part, note by note: (x, y) in the colour box (unit_xy) -> where the stir looks
    (before from_unit): Bulge, the more bends, Turn / Twist (+ the Area's fade), the edges' clip / tile, Squeeze.
    fp / ip = the stir's numbers in recolour.stir_numbers' order (circle / square / diamond areas only)."""
    cx, cy, rx, ry = fp[0], fp[1], fp[2], fp[3]
    tau = 2 * np.pi
    if ip[9]:  # Bulge
        if ip[0] and ip[8]:
            mx, my = fp[9], fp[10]
            q = _stir_q(px, py, fp, ip)
        else:
            mx, my = cx, cy
            dx, dy = px - mx, py - my
            q = np.hypot(dx / max(1 - mx, 1e-12) if dx > 0 else -dx / max(mx, 1e-12),
                         dy / max(1 - my, 1e-12) if dy > 0 else -dy / max(my, 1e-12))
        g = 1.0
        if q < 1 and q > 1e-12:
            g = 1 / (fp[19] - fp[20] * q)
        px, py = mx + (px - mx) * g, my + (py - my) * g
    w = 1.0
    q = 0.0
    hard = 0.0
    if ip[0]:  # (the Area's fade, measured where the note is seen)
        q = _stir_q(px, py, fp, ip)
        hard = 1.0 if q < 1 else 0.0
        w = hard if ip[1] else 1 - q * q * (3 - 2 * q)
    if ip[10]:  # Kaleidoscope
        inside = ip[0] and ip[14]
        mx, my = (fp[9], fp[10]) if inside else (cx, cy)
        X, Y = (px - mx) * rx, (py - my) * ry
        a = np.mod(math.atan2(Y, X) - fp[21], fp[22])  # (math: the system's atan2, as the own loops; NumPy's
        # own fast one on Linux differs in the last digit, 2026-11-12)
        if a > fp[23]:
            a = fp[22] - a
        a = a + fp[21]
        R = np.hypot(X, Y)
        nx, ny = mx + R * np.cos(a) / rx, my + R * np.sin(a) / ry
        f = ((hard if ip[18] else w) * 1.0) if inside else 1.0
        px, py = px + (nx - px) * f, py + (ny - py) * f
    if ip[11] >= 0:  # Ripple
        inside = ip[0] and ip[15]
        mx, my = (fp[9], fp[10]) if inside else (cx, cy)
        X, Y = (px - mx) * rx, (py - my) * ry
        if ip[11] == 0:
            X = X + fp[24] * np.sin(tau * Y / fp[25])
        elif ip[11] == 1:
            Y = Y + fp[24] * np.sin(tau * X / fp[25])
        else:
            R = np.hypot(X, Y)
            g = (R + fp[24] * np.sin(tau * R / fp[25])) / max(R, 1e-12) if R > 1e-12 else 1.0
            X, Y = X * g, Y * g
        nx, ny = mx + X / rx, my + Y / ry
        f = (w * 1.0) if inside else 1.0
        px, py = px + (nx - px) * f, py + (ny - py) * f
    if ip[12]:  # Twist along a line
        inside = ip[0] and ip[16]
        mx, my = (fp[9], fp[10]) if inside else (cx, cy)
        X, Y = (px - mx) * rx, (py - my) * ry
        u, v = X * fp[26] + Y * fp[27], Y * fp[26] - X * fp[27]
        phi = fp[28] * u / (fp[31] if inside else fp[30])
        u, v = u + v * np.sin(phi), v * np.cos(phi)
        nx, ny = mx + (u * fp[26] - v * fp[27]) / rx, my + (u * fp[27] + v * fp[26]) / ry
        f = (w * 1.0) if inside else 1.0
        px, py = px + (nx - px) * f, py + (ny - py) * f
    if ip[13]:  # Straight to round
        inside = ip[0] and ip[17]
        mx, my = (fp[9], fp[10]) if inside else (cx, cy)
        X, Y = (px - mx) * rx, (py - my) * ry
        across = (math.atan2(Y, X) + np.pi) / tau
        up = _stir_q(px, py, fp, ip) if inside else np.hypot(X, Y) / fp[30]
        f = fp[29] * ((hard if ip[18] else w) if inside else 1.0)
        px, py = px + (across - px) * f, py + (up - py) * f
    dx, dy = px - cx, py - cy
    if ip[20]:  # (a turn of its own for every note)
        turn = fp[4]
        if ip[0]:
            if ip[5]:
                turn = turn * w
            if fp[5] != 0 and ip[6]:
                turn = turn + fp[5] * np.sqrt(q) * w
        if ip[19]:
            turn = turn + fp[5] * np.sqrt(np.hypot(dx * rx, dy * ry) / max(fp[8], 1e-12))
        a = -2 * np.pi * turn
        ca, sa = np.cos(a), np.sin(a)
    else:
        ca, sa = fp[6], fp[7]
    X, Y = dx * rx, dy * ry
    px, py = cx + (X * ca - Y * sa) / rx, cy + (X * sa + Y * ca) / ry
    if ip[21] == 2:  # Wrap around: left as it is (recolour.Rows.wrapped brings it back after)
        pass
    elif ip[21]:  # Escape
        px, py = min(max(px, 0.0), 1.0), min(max(py, 0.0), 1.0)
    else:
        if px < -1e-9 or px > 1 + 1e-9:
            px = np.mod(px, 1.0)
        if py < -1e-9 or py > 1 + 1e-9:
            py = np.mod(py, 1.0)
        px, py = min(max(px, 0.0), 1.0), min(max(py, 0.0), 1.0)
    if ip[22]:  # Squeeze
        sx = 0.5 * px / max(cx, 1e-12) if px < cx else 0.5 + 0.5 * (px - cx) / max(1 - cx, 1e-12)
        sy = 0.5 * py / max(cy, 1e-12) if py < cy else 0.5 + 0.5 * (py - cy) / max(1 - cy, 1e-12)
        if ip[0] and ip[7]:
            sx, sy = px + (sx - px) * w, py + (sy - py) * w
        px, py = sx, sy
    return px, py


@njit(nogil=True)
def stir_spots_one(x, y, fp, ip, ox, oy):
    """recolour.stir_from's middle part for every spot (x, y) in the colour box (unit_xy): ox, oy = where the stir
    looks (before from_unit). One core."""
    for i in range(len(x)):
        ox[i], oy[i] = _stir_one(x[i], y[i], fp, ip)


@njit(nogil=True, parallel=True)
def _stir_spots_cores(x, y, fp, ip, ox, oy):
    for i in prange(len(x)):
        ox[i], oy[i] = _stir_one(x[i], y[i], fp, ip)


# (SEVERAL CORES, user 11-07 "any speed up is beneficial": the Stir's per-note loops shared over half the cores (all
# cores halted the PC, the synths' rule; the library does it with its own threads). ONE THREAD AT A TIME: a thread
# finding it busy takes the one-core loop instead of waiting; any failure = one core from then on. Each note on its
# own: the very same numbers either way.)
_CORES_LOCK = threading.Lock()
_CORES = {"ok": True}
CORES_LEAST = 20000  # (spots: fewer = one core, sharing out costs more than it saves)


def on_cores(many, one, n, *args):
    """many(*args) on half the cores when n is big enough and no other thread is sharing them out, else one(*args)."""
    if n >= CORES_LEAST and _CORES["ok"] and _CORES_LOCK.acquire(blocking=False):
        try:
            set_threads()
            many(*args)
            return
        except Exception:  # noqa: BLE001 (no threading layer here: one core for good)
            _CORES["ok"] = False
        finally:
            _CORES_LOCK.release()
    one(*args)


def stir_spots(x, y, fp, ip, ox, oy):
    """stir_spots_one on half the cores (on_cores)."""
    on_cores(_stir_spots_cores, stir_spots_one, len(x), x, y, fp, ip, ox, oy)


_MIX_ADD, _MIX_A, _MIX_B = np.uint64(0x9E3779B97F4A7C15), np.uint64(0xBF58476D1CE4E5B9), np.uint64(0x94D049BB133111EB)


@njit(nogil=True)
def _mix(x):
    """recolour._mixed (splitmix64) on one uint64."""
    x = x + _MIX_ADD
    x = (x ^ (x >> np.uint64(30))) * _MIX_A
    x = (x ^ (x >> np.uint64(27))) * _MIX_B
    return x ^ (x >> np.uint64(31))


@njit(nogil=True)
def dice_mix(seed, c0, c1, c2, c3, out):
    """recolour.dice's numbers: each note's 4 columns (as uint64) mixed in turn from seed -> out (0 <= u < 1)."""
    for i in range(len(out)):
        x = _mix(seed ^ c0[i])
        x = _mix(x ^ c1[i])
        x = _mix(x ^ c2[i])
        x = _mix(x ^ c3[i])
        out[i] = np.float64(x >> np.uint64(11)) / 9007199254740992.0


@njit(nogil=True)
def recolour_apart(order, ss, e, old, new, pick, bstart, bsize, nc):
    """recolour.kept_apart's walk through its bursts of 3+ notes (old / new: colour numbers 0 .. nc - 1, new changed
    in place): a note keeps no colour that a note sounding with it, of ANOTHER colour before, has now (its own one
    first, else the free one its dice pick, its own one when none is free). The notes still sounding are counted per
    colour now and per (colour before, colour now) and kept in a heap by their ends, so a note looks at the colours,
    never at every note sounding with it (long held notes: 4x the notes took 14x, 2026-11-11).
    Only the colours sounding now (act, now > 0) can be taken: a note whose own colour now isn't taken looks at
    nothing more; the free one is found from the taken ones in order. Up to APART_TABLE_MOST colours x colours the
    pair counts are a full table; past it a small hash of the pairs sounding in the burst (_pslot; 256 tracks = 4096
    colours went note against note: 16 s at 1 M Sustain-held notes, heavy sweep 2026-11-16).
    A note whose colour now AND its own one are taken needs the free colours: those with no note sounding + those
    whose sounding notes all share its colour before (its OWN colours: per colour, how many colours before sound in
    it (nb) and their sum (so: with one, that one)). Counted in blocks of bs colours (ab = sounding colours per
    block, xb = own colours per colour before and block, xc = own colours per colour before), kept up to date as
    notes start and stop: the free one = skip whole blocks, then look inside one (_apart_rth), ~2 sqrt(nc) steps
    (2026-11-28: 1 M held notes in 4096 colours walked every sounding colour + sorted, 19.6 s). xb past
    APART_TABLE_MOST entries = a hash like the pair counts' (xk / xmask; at most `most` keys in a burst: each comes
    from a sounding pair), emptied after each burst (a bigger block instead made 262,144 colours 25x slower).
    A colour before with FEW own colours (xc <= xfew, about 2 bs / log2 nc: cheaper than the blocks) finds them in
    its own list instead (xh / xn / xp, linked), the silent ones counted by fen (a Fenwick tree of the sounding
    colours, _rth_merged); only colours before past xfew keep block counts (prom, _apart_own): every colour before
    different and 1 M notes in 262,144 colours, the blocks alone took 4x the old walk's time. Up to APART_FEW colours every sounding colour is looked at (act) instead. All give the
    same colour."""
    most = max(1, bsize.max() if len(bsize) else 1)
    he = np.empty(most, np.int64)  # (the heap: each sounding note's end + the note)
    hi = np.empty(most, np.int64)
    now = np.zeros(nc, np.int64)  # (sounding notes per colour now)
    many = nc > APART_FEW  # (few colours: walking the sounding ones is cheap, own colours not kept)
    bs = int(1)  # (block size: a power of two, about sqrt(nc); int(): see rows_fill)
    while bs * bs < nc:
        bs *= 2
    nbk = (nc + bs - 1) // bs if many else 0
    nb = np.zeros(nc if many else 0, np.int64)  # (per colour now: how many colours before sound in it)
    so = np.zeros(nc if many else 0, np.int64)  # (per colour now: the sum of those colours before)
    xc = np.zeros(nc if many else 0, np.int64)  # (per colour before: how many own colours)
    ab = np.zeros(nbk, np.int64)  # (per block: how many colours sound)
    if nc * nbk <= APART_TABLE_MOST:  # (own colours per colour before * nbk + block: a full table, or a hash)
        xmask = -1
        xb = np.zeros(nc * nbk, np.int64)
        xk = np.empty(0, np.int64)
    else:
        size = 16
        while size < 2 * most:
            size *= 2
        xmask = size - 1
        xb = np.zeros(size, np.int64)
        xk = np.full(size, -1, np.int64)
    xu = np.empty(most + 1 if xmask >= 0 else 1, np.int64)  # (xu[0] = how many of xb's hash slots this burst filled,
    xu[0] = 0  # then those slots)
    xh = np.full(nc if many else 0, -1, np.int64)  # (per colour before: its own colours, linked by xn / xp)
    xn = np.empty(nc if many else 0, np.int64)
    xp = np.empty(nc if many else 0, np.int64)
    fen = np.zeros(nc + 1 if many else 1, np.int64)  # (colours with now > 0, as a Fenwick tree)
    sl = np.empty(nc if many else 0, np.int64)  # (one colour before's own colours, gathered)
    top = 1
    while top * 2 <= nc:
        top *= 2
    lg = 1
    while (1 << lg) < nc:
        lg += 1
    xfew = max(1, 2 * bs // lg)
    prom = np.zeros(nc if many else 0, np.int64)  # (per colour before: 1 = has block counts (xb))
    if nc * nc <= APART_TABLE_MOST:  # (pair counts: per colour before * nc + colour now)
        mask = -1
        pair = np.zeros(nc * nc, np.int64)
        hk = np.empty(0, np.int64)
    else:  # (a burst holds at most `most` pairs: a hash twice that, cleared after each burst)
        size = 16
        while size < 2 * most:
            size *= 2
        mask = size - 1
        pair = np.zeros(size, np.int64)
        hk = np.full(size, -1, np.int64)
    used = np.empty(most if mask >= 0 else 0, np.int64)  # (hash slots filled in this burst)
    nu = 0
    act = np.empty(nc, np.int64)  # (the colours with now > 0, in no order; apos = each one's place there)
    apos = np.zeros(nc, np.int64)
    tl = np.empty(nc, np.int64)  # (the taken colours of one note)
    na = int(0)
    for w in range(len(bstart)):
        hn = 0
        b0 = bstart[w]
        for j in range(b0, b0 + bsize[w]):
            i = order[j]
            while hn > 0 and he[0] <= ss[j]:  # (ending where this one starts: touching, fine)
                na = _apart_let_go(hi[0], old, new, nc, now, pair, hk, mask, act, apos, na, nb, so, xc, ab, xb, xk,
                                   xmask, xu, xh, xn, xp, prom, xfew, fen, bs, nbk, many)
                hn -= 1
                _heap_down(he, hi, hn)
            oi = old[i]
            base = oi * nc
            ni = new[i]
            if now[ni] - pair[_pslot(hk, base + ni, mask)] > 0:  # (its colour now is taken)
                if now[oi] - pair[_pslot(hk, base + oi, mask)] <= 0:
                    new[i] = oi
                elif many:  # (the free ones: silent + its own colours)
                    free = nc - na + xc[oi]
                    if free == 0:
                        new[i] = oi
                    elif xc[oi] <= xfew:  # (few own colours: from its list + the silent ones)
                        s = 0
                        c = xh[oi]
                        while c >= 0:
                            sl[s] = c
                            s += 1
                            c = xn[c]
                        new[i] = _rth_merged(fen, nc, top, sl, s, min(int(pick[i] * free), free - 1))
                    else:
                        new[i] = _apart_rth(now, nb, so, ab, xb, xk, xmask, bs, nbk, nc, oi,
                                            min(int(pick[i] * free), free - 1))
                else:
                    count = 0
                    for q in range(na):
                        c = act[q]
                        if now[c] - pair[_pslot(hk, base + c, mask)] > 0:
                            tl[count] = c
                            count += 1
                    free = nc - count
                    if free == 0:
                        new[i] = oi
                    else:
                        new[i] = _rth_free(tl, count, min(int(pick[i] * free), free - 1))
            ni = new[i]
            if now[ni] == 0:
                act[na] = ni
                apos[ni] = na
                na += 1
                if many:
                    ab[ni // bs] += 1
                    _fen_add(fen, nc, ni, 1)
            now[ni] += 1
            h = _pslot(hk, base + ni, mask)
            if mask >= 0 and hk[h] < 0:
                hk[h] = base + ni
                used[nu] = h
                nu += 1
            if many and pair[h] == 0:  # (its colour before starts sounding in colour ni)
                nb[ni] += 1
                so[ni] += oi
                if nb[ni] == 1:
                    _apart_own(xc, xb, xk, xmask, xu, xh, xn, xp, prom, xfew, oi, ni, bs, nbk, int(1))
                elif nb[ni] == 2:
                    _apart_own(xc, xb, xk, xmask, xu, xh, xn, xp, prom, xfew, so[ni] - oi, ni, bs, nbk, int(-1))
            pair[h] += 1
            _heap_up(he, hi, hn, e[i], i)
            hn += 1
        while hn > 0:  # (the burst over: its notes let go)
            na = _apart_let_go(hi[0], old, new, nc, now, pair, hk, mask, act, apos, na, nb, so, xc, ab, xb, xk, xmask,
                               xu, xh, xn, xp, prom, xfew, fen, bs, nbk, many)
            hn -= 1
            _heap_down(he, hi, hn)
        for k in range(nu):  # (every count is back at 0: the hash emptied for the next burst)
            hk[used[k]] = -1
        nu = 0
        for k in range(1, xu[0] + 1):
            xk[xu[k]] = -1
        xu[0] = 0


@njit(nogil=True)
def _apart_let_go(x, old, new, nc, now, pair, hk, mask, act, apos, na, nb, so, xc, ab, xb, xk, xmask, xu, xh, xn, xp,
                  prom, xfew, fen, bs, nbk, many):
    """recolour_apart: note x stops sounding: taken out of every count -> na."""
    c = new[x]
    o = old[x]
    now[c] -= 1
    h = _pslot(hk, o * nc + c, mask)
    pair[h] -= 1
    if now[c] == 0:
        na = _act_out(act, apos, na, c)
        if many:
            ab[c // bs] -= 1
            _fen_add(fen, nc, c, -1)
    if many and pair[h] == 0:  # (its colour before no longer sounds in colour c)
        nb[c] -= 1
        so[c] -= o
        if nb[c] == 0:
            _apart_own(xc, xb, xk, xmask, xu, xh, xn, xp, prom, xfew, o, c, bs, nbk, int(-1))
        elif nb[c] == 1:
            _apart_own(xc, xb, xk, xmask, xu, xh, xn, xp, prom, xfew, so[c], c, bs, nbk, int(1))
    return na


@njit(nogil=True)
def _apart_own(xc, xb, xk, xmask, xu, xh, xn, xp, prom, xfew, o, c, bs, nbk, d):
    """recolour_apart: colour c becomes (d = 1) or stops being (d = -1) one of colour before o's own colours: its
    count, its list, and its block counts while it has them (prom: given past xfew own colours, built from the list;
    taken away again at xfew / 2 or fewer, so colours before that only ever use the list never touch the blocks)."""
    xc[o] += d
    if prom[o]:
        _apart_block(xb, xk, xmask, xu, o * nbk + c // bs, d)
    if d > 0:
        xn[c] = xh[o]
        xp[c] = -1
        if xh[o] >= 0:
            xp[xh[o]] = c
        xh[o] = c
    else:
        if xp[c] >= 0:
            xn[xp[c]] = xn[c]
        else:
            xh[o] = xn[c]
        if xn[c] >= 0:
            xp[xn[c]] = xp[c]
    if not prom[o] and xc[o] > xfew:
        prom[o] = 1
        q = xh[o]
        while q >= 0:
            _apart_block(xb, xk, xmask, xu, o * nbk + q // bs, int(1))
            q = xn[q]
    elif prom[o] and 2 * xc[o] <= xfew:
        prom[o] = 0
        q = xh[o]
        while q >= 0:
            _apart_block(xb, xk, xmask, xu, o * nbk + q // bs, int(-1))
            q = xn[q]


@njit(nogil=True)
def _apart_block(xb, xk, xmask, xu, key, d):
    """recolour_apart: d added to xb's count for key (colour before * nbk + block; the hash: a new key's slot noted
    in xu)."""
    h = _pslot(xk, key, xmask)
    if xmask >= 0 and xk[h] < 0:
        xk[h] = key
        xu[0] += 1
        xu[xu[0]] = h
    xb[h] += d


@njit(nogil=True)
def _fen_add(fen, nc, c, d):
    """recolour_apart's running count of the sounding colours: colour c in (d = 1) or out (d = -1)."""
    q = c + 1
    while q <= nc:
        fen[q] += d
        q += q & -q


@njit(nogil=True)
def _fen_below(fen, c):
    """How many sounding colours are below colour c."""
    t = 0
    q = c
    while q > 0:
        t += fen[q]
        q -= q & -q
    return t


@njit(nogil=True)
def _kth_free(fen, nc, top, k):
    """The k-th (from 0) colour, counting up, with no note sounding (k below their number)."""
    pos = 0
    step = top
    while step > 0:
        q = pos + step
        if q <= nc and step - fen[q] <= k:
            pos = q
            k -= step - fen[q]
        step >>= 1
    return pos


@njit(nogil=True)
def _rth_merged(fen, nc, top, sl, s, r):
    """The r-th (from 0) colour, counting up, that is either silent or one of sl[:s] (sounding, free; sorted here)."""
    if s > 1:
        sl[:s] = np.sort(sl[:s])
    for k in range(s):
        at = k + sl[k] - _fen_below(fen, sl[k])  # (its place among the free ones: k listed + the silent below)
        if at == r:
            return sl[k]
        if at > r:
            return _kth_free(fen, nc, top, r - k)
    return _kth_free(fen, nc, top, r - s)


@njit(nogil=True)
def _apart_rth(now, nb, so, ab, xb, xk, xmask, bs, nbk, nc, o, r):
    """recolour_apart: the r-th (from 0) colour, counting up, that is free for colour before o (silent, or only o's
    notes sound in it): whole blocks skipped by their counts, then the colours of one block looked at."""
    k = 0
    while k < nbk - 1:
        lo = k * bs
        got = min(bs, nc - lo) - ab[k] + xb[_pslot(xk, o * nbk + k, xmask)]  # (a key not in the hash: its slot holds 0)
        if r < got:
            break
        r -= got
        k += 1
    c = k * bs
    while True:
        if now[c] == 0 or (nb[c] == 1 and so[c] == o):
            if r == 0:
                return c
            r -= 1
        c += 1


@njit(nogil=True)
def _pslot(hk, key, mask):
    """recolour_apart's pair counts: key's place (mask < 0 = the full table: the key itself; else in the hash hk,
    the slot holding key or the empty one where it goes, -1 = empty, looked up from a multiplicative hash)."""
    if mask < 0:
        return key
    h = ((key * 2654435761) >> 16) & mask
    while hk[h] != key and hk[h] != -1:
        h = (h + 1) & mask
    return h


@njit(nogil=True)
def _act_out(act, apos, na, c):
    """recolour_apart: colour c taken out of the sounding colours (the last one moved into its place) -> na."""
    p = apos[c]
    last = act[na - 1]
    act[p] = last
    apos[last] = p
    return na - 1


@njit(nogil=True)
def _rth_free(tl, count, r):
    """recolour_apart: the r-th (from 0) colour, counting up, that isn't one of tl[:count] (sorted here, distinct)."""
    s = np.sort(tl[:count])
    c = r
    for k in range(count):
        if s[k] <= c:
            c += 1
        else:
            break
    return c


APART_TABLE_MOST = 1 << 22  # (recolour_apart: colours x colours in a full table at most; past it a hash)
APART_FEW = 64  # (recolour_apart: up to this many colours no own colours kept: their upkeep cost 10-20 % there)


@njit(nogil=True)
def _heap_up(he, hi, hn, end, i):
    """recolour_apart's heap: (end, i) put in at place hn (hn = the heap's size before)."""
    p = hn
    while p > 0:
        q = (p - 1) // 2
        if he[q] <= end:
            break
        he[p], hi[p] = he[q], hi[q]
        p = q
    he[p], hi[p] = end, i


@njit(nogil=True)
def _heap_down(he, hi, hn):
    """recolour_apart's heap: its top taken out (hn = the heap's size after), the last one sifted down."""
    if hn == 0:
        return
    end, i = he[hn], hi[hn]
    p = 0
    while True:
        q = 2 * p + 1
        if q >= hn:
            break
        if q + 1 < hn and he[q + 1] < he[q]:
            q += 1
        if he[q] >= end:
            break
        he[p], hi[p] = he[q], hi[q]
        p = q
    he[p], hi[p] = end, i


@njit(nogil=True)
def note_stretches(notes, by_key, owner, order):
    """engine.stretches: (key, start, end, owner) rows, the notes without a length first as they come, then the rest's
    stretches (back-to-back notes on a key joined) by key and start. order: the notes by key, then start, or empty =
    as they come, if they come in that order (else -> (empty, -1): sort them first). -> (rows, how many)."""
    n = len(notes)
    out = np.empty((n, 4), np.int64)
    m = 0
    for i in range(n):
        if notes[i, 1] <= notes[i, 0]:
            out[m, 0] = notes[i, 2] if by_key else 0
            out[m, 1], out[m, 2], out[m, 3] = notes[i, 0], notes[i, 1], owner
            m += 1
    first, pk, ps = m, 0, 0  # (the note before: key, start)
    for j in range(len(order) if len(order) else n):
        i = order[j] if len(order) else j
        s, e = notes[i, 0], notes[i, 1]
        if e <= s:
            continue
        k = notes[i, 2] if by_key else 0
        if m > first and not len(order) and (k < pk or k == pk and s < ps):
            return out[:0], -1
        pk, ps = k, s
        if m > first and k == out[m - 1, 0] and s <= out[m - 1, 2]:  # (starts while the stretch sounds: it goes on)
            if e > out[m - 1, 2]:
                out[m - 1, 2] = e
        else:
            out[m, 0], out[m, 1], out[m, 2], out[m, 3] = k, s, e, owner
            m += 1
    return out, m


@njit(nogil=True)
def _before(i, j, a, b, c):
    """Row i comes before row j: by a, then b, then c."""
    if a[i] != a[j]:
        return a[i] < a[j]
    if b[i] != b[j]:
        return b[i] < b[j]
    return c[i] < c[j]


@njit(nogil=True)
def _runs_sort(idx, a, b, c, tmp, bounds, nb):
    """idx (row numbers) sorted by (a, b, c) in place, rows alike kept in their order (as np.lexsort): the runs
    already in order are merged two by two (notes mostly come in order: a few runs, quick). bounds, nb: work space,
    len(idx) + 2 each (plain arrays: a growing list was ~1.3x slower)."""
    n = len(idx)
    if n < 2:
        return
    nbo = 1
    bounds[0] = 0
    for i in range(1, n):
        if _before(idx[i], idx[i - 1], a, b, c):
            bounds[nbo] = i
            nbo += 1
    bounds[nbo] = n
    nbo += 1
    while nbo > 2:
        nn = 1
        nb[0] = 0
        for r in range(0, nbo - 1, 2):
            lo = bounds[r]
            if r + 2 >= nbo:
                nb[nn] = bounds[r + 1]
                nn += 1
                continue
            mid, hi = bounds[r + 1], bounds[r + 2]
            p, q, m = lo, mid, lo
            while p < mid and q < hi:
                if _before(idx[q], idx[p], a, b, c):
                    tmp[m] = idx[q]
                    q += 1
                else:
                    tmp[m] = idx[p]
                    p += 1
                m += 1
            while p < mid:
                tmp[m] = idx[p]
                p += 1
                m += 1
            while q < hi:
                tmp[m] = idx[q]
                q += 1
                m += 1
            for j in range(lo, hi):
                idx[j] = tmp[j]
            nb[nn] = hi
            nn += 1
        for j in range(nn):
            bounds[j] = nb[j]
        nbo = nn


@njit(nogil=True)
def _key_groups(key):
    """key_order's first part: rows grouped by key, lowest first, in their order -> (order, at: group g = order[at[g]
    .. at[g + 1]])."""
    n = len(key)
    order = np.empty(n, np.int64)
    if n == 0:
        return order, np.zeros(1, np.int64)
    kmin = key.min()
    nk = key.max() - kmin + 1
    at = np.zeros(nk + 1, np.int64)
    for i in range(n):
        at[key[i] - kmin + 1] += 1
    for g in range(nk):
        at[g + 1] += at[g]
    pos = at[:-1].copy()
    for i in range(n):
        g = key[i] - kmin
        order[pos[g]] = i
        pos[g] += 1
    return order, at


@njit(nogil=True)
def _key_runs(order, at, a, b, c):
    """key_order's second part: each key's group sorted by (a, b, c). One core."""
    n = len(order)
    tmp = np.empty(n, np.int64)
    bounds, nb = np.empty(n + 2, np.int64), np.empty(n + 2, np.int64)
    for g in range(len(at) - 1):
        if at[g + 1] - at[g] > 1:
            _runs_sort(order[at[g]:at[g + 1]], a, b, c, tmp[at[g]:at[g + 1]], bounds, nb)


@njit(nogil=True, parallel=True)
def _key_runs_cores(order, at, a, b, c):
    """_key_runs with the key groups shared out (each group on its own: the very same order)."""
    n, nk = len(order), len(at) - 1
    tmp = np.empty(n, np.int64)
    bounds, nb = np.empty(n + 2 * nk, np.int64), np.empty(n + 2 * nk, np.int64)
    for g in prange(nk):
        lo, hi = at[g], at[g + 1]
        if hi - lo > 1:
            _runs_sort(order[lo:hi], a, b, c, tmp[lo:hi], bounds[lo + 2 * g:hi + 2 * g + 2],
                       nb[lo + 2 * g:hi + 2 * g + 2])


@njit(nogil=True)
def key_order(key, a, b, c):
    """np.lexsort((c, b, a, key)): rows by key, then a, b, c, rows alike in their order. One core."""
    order, at = _key_groups(key)
    _key_runs(order, at, a, b, c)
    return order


def key_order_cores(key, a, b, c):
    """key_order with the key groups sorted on half the cores (on_cores; 3 M pasted notes measured ~3x quicker)."""
    order, at = _key_groups(key)
    on_cores(_key_runs_cores, _key_runs, len(order), order, at, a, b, c)
    return order


@njit(nogil=True)
def radix_order(k, bits):
    """np.argsort(k, kind="stable") for whole numbers 0 .. 2 ** bits - 1: 11 bits a pass, the keys carried along
    (a pass where every key has the same digit is skipped). k is used as work space: changed afterwards."""
    n = len(k)
    order, o2 = np.arange(n), np.empty(n, np.int64)
    k1, k2 = k, np.empty(n, np.int64)
    count = np.empty(2049, np.int64)
    shift = 0
    while shift < bits and n > 1:
        count[:] = 0
        for i in range(n):
            count[((k1[i] >> shift) & 2047) + 1] += 1
        if count[((k1[0] >> shift) & 2047) + 1] == n:
            shift += 11
            continue
        for d in range(2048):
            count[d + 1] += count[d]
        for i in range(n):
            d = (k1[i] >> shift) & 2047
            p = count[d]
            o2[p] = order[i]
            k2[p] = k1[i]
            count[d] = p + 1
        order, o2 = o2, order
        k1, k2 = k2, k1
        shift += 11
    return order


@njit(nogil=True)
def ring_runs(s, e, k, order, gap, big):
    """roll_draw.ring_parts' runs: the notes in (key, start) order joined while the next starts within gap ticks of
    the reach so far (key * big added, as there) -> each run's key, start, end."""
    n = len(order)
    rk, ra, rb = np.empty(n, np.int64), np.empty(n, np.int64), np.empty(n, np.int64)
    m = 0
    i = order[0]
    reach = e[i] + k[i] * big
    rk[0], ra[0] = k[i], s[i]
    for j in range(1, n):
        i = order[j]
        at = s[i] + k[i] * big
        if at > reach + gap:
            rb[m] = reach - rk[m] * big
            m += 1
            rk[m], ra[m] = k[i], s[i]
        reach = max(reach, e[i] + k[i] * big)
    rb[m] = reach - rk[m] * big
    return rk[:m + 1], ra[:m + 1], rb[:m + 1]


@njit(nogil=True)
def stop_pieces(o, place, a, b, v, e, reach, top, last, hr, hi):
    """sustain.cut_at's per-place maxima (its _range_max x2 + np.maximum.at): o = the notes reaching a stop, in
    (key, first stop) order, so their places never go down; note i covers places place[i] .. place[i] + b[i] - a[i]
    - 1 (stops a[i] .. b[i] - 1), places laid end to end key row stretch by stretch (sustain._cover). Walked once:
    reach = the furthest stop (b) of the notes covering each place (the running most inside a stretch: the furthest
    reaching note started by then always covers it), top = the loudest (velocity v << 32 | note) from a heap of the
    covering notes (-loud: the lowest on top), last = the longest end of the notes whose last place it is (-1:
    none). hr / hi: heap room, as long as o."""
    n, m = len(reach), len(o)
    for j in range(n):
        last[j] = -1
    k, size, stretch_end, run = 0, 0, 0, -1
    for j in range(n):
        if j >= stretch_end:  # (a new stretch: nothing before it covers it, the heap emptied too)
            run, size = -1, 0
        while k < m and place[o[k]] <= j:
            i = o[k]
            size = _heap_push(hr, hi, size, -(v[i] * 4294967296 + i), k)
            run = max(run, b[i])
            stretch_end = max(stretch_end, place[i] + b[i] - a[i])
            k += 1
        while size:  # (ended ones off the top)
            i = o[hi[0]]
            if place[i] + b[i] - a[i] > j:
                break
            size = _heap_pop(hr, hi, size)
        reach[j] = run
        top[j] = -hr[0] if size else -1
    for k in range(m):
        i = o[k]
        p = place[i] + b[i] - a[i] - 1
        if e[i] > last[p]:
            last[p] = e[i]
    return 0


@njit(nogil=True)
def clash_pairs(items, n, most):
    """engine.clash_arrays: (key, start, end, owner) rows, owners below n -> arrays a, b of the owner pairs a < b
    that clash, sorted by a then b, and True (False + nothing: the table would take more than `most` bytes): in (key, start, end, owner) order, a later one on the same key starting before
    an earlier one ends. Swept key by key: each owner's latest end so far, the owners still sounding at each start;
    pairs listed (repeats too) until the list gets long, then marked in an n x n table of bits (n / 64 words a row:
    the same pair on every key of thousands of stacked shapes)."""
    k = np.ascontiguousarray(items[:, 0])
    s = np.ascontiguousarray(items[:, 1])
    e = np.ascontiguousarray(items[:, 2])
    o = np.ascontiguousarray(items[:, 3])
    order = key_order(k, s, e, o)
    words = (n + 63) >> 6
    listed = np.empty(min(1 << 20, max(16, 4 * len(order))), np.int64)
    nl = 0
    hit = np.zeros((0, words), np.uint64)
    count = -1  # (pairs in the table; -1 = no table yet)
    one = np.uint64(1)
    latest = np.full(n, np.iinfo(np.int64).min, np.int64)
    on = np.zeros(n, np.bool_)
    act = np.empty(n, np.int64)
    na = 0
    m = len(order)
    i = 0
    while i < m:
        key = k[order[i]]
        while i < m and k[order[i]] == key:
            r = order[i]
            t, b = s[r], o[r]
            j = 0
            for x in range(na):  # (owners whose notes end by now: not sounding)
                a = act[x]
                if latest[a] > t:
                    act[j] = a
                    j += 1
                    if a != b:
                        lo, hi = min(a, b), max(a, b)
                        if count < 0 and nl < len(listed):
                            listed[nl] = lo * n + hi
                            nl += 1
                        else:
                            if count < 0:  # (the list is full: the table from here on)
                                if n * words * 8 > most:  # (too big: the caller's NumPy way)
                                    return listed[:0], listed[:0], False
                                hit = np.zeros((n, words), np.uint64)
                                count = 0
                                for x2 in range(nl):
                                    p, q = listed[x2] // n, listed[x2] % n
                                    bit = one << np.uint64(q & 63)
                                    if not hit[p, q >> 6] & bit:
                                        hit[p, q >> 6] |= bit
                                        count += 1
                            bit = one << np.uint64(hi & 63)
                            if not hit[lo, hi >> 6] & bit:
                                hit[lo, hi >> 6] |= bit
                                count += 1
                else:
                    on[a] = False
            na = j
            if e[r] > latest[b]:
                latest[b] = e[r]
            if not on[b] and latest[b] > t:
                on[b] = True
                act[na] = b
                na += 1
            i += 1
        for x in range(na):  # (the next key starts afresh)
            on[act[x]] = False
        for x in range(i - 1, -1, -1):
            r = order[x]
            if k[r] != key:
                break
            latest[o[r]] = np.iinfo(np.int64).min
        na = 0
    if count < 0:
        code = np.sort(listed[:nl])
        c = 0
        for x in range(nl):
            if x == 0 or code[x] != code[x - 1]:
                code[c] = code[x]
                c += 1
        return code[:c] // n, code[:c] % n, True
    pa = np.empty(count, np.int64)
    pb = np.empty(count, np.int64)
    c = 0
    for a in range(n):
        for w in range(words):
            x = hit[a, w]
            bit = 0
            while x:
                if x & one:
                    pa[c] = a
                    pb[c] = (w << 6) + bit
                    c += 1
                x >>= one
                bit += 1
    return pa, pb, True


@njit(nogil=True)
def _first_at(arr, n, x, hint):
    """How many of arr[:n] (sorted) are below x, searched outwards from hint (the answer nearby: a step or two when
    the questions come in order), then halved down as a plain binary search."""
    if hint > n:
        hint = n
    if hint < n and arr[hint] < x:  # (further on)
        lo = hint + 1
        step = 1
        hi = lo
        while hi < n and arr[hi] < x:
            lo = hi + 1
            step *= 2
            hi = lo + step - 1
        if hi > n:
            hi = n
    else:  # (here or before)
        hi = hint
        step = 1
        lo = hi - 1
        while lo > 0 and arr[lo] >= x:
            hi = lo
            step *= 2
            lo = hi - step
        if lo < 0:
            lo = 0
    while lo < hi:
        mid = (lo + hi) >> 1
        if arr[mid] < x:
            lo = mid + 1
        else:
            hi = mid
    return lo


@njit(nogil=True)
def any_overlap(notes, g, ng):
    """engine.heard_notes' check without a sort: notes (start, end, ...) rows, g = each note's group (0 .. ng - 1) ->
    1 = two notes of one group overlap, 0 = none, 2 = a group's starts go back somewhere (the caller sorts), -1 = a
    group out of range. In start order a note overlaps an earlier one exactly when it starts before the latest end
    so far (two notes overlapping = the sorted check's neighbours overlap somewhere between them)."""
    n = notes.shape[0]
    if n < 2 or ng <= 0:
        return 0
    if notes.shape[1] < 2 or g.shape[0] < n:
        return -1
    last = np.full(ng, np.iinfo(np.int64).min, np.int64)
    most = np.full(ng, np.iinfo(np.int64).min, np.int64)
    for i in range(n):
        k = g[i]
        if k < 0 or k >= ng:
            return -1
        s = notes[i, 0]
        if s < last[k]:
            return 2
        last[k] = s
        if s < most[k]:
            return 1
        if notes[i, 1] > most[k]:
            most[k] = notes[i, 1]
    return 0


@njit(nogil=True)
def _upper(flat, x, hint):
    """How many of flat (sorted) are <= x (np.searchsorted side="right"), looked for from hint (the last answer)."""
    n = flat.shape[0]
    h = min(hint, n)
    if h > 0 and flat[h - 1] > x:
        hi = h - 1
        step = 1
        while True:
            if hi < step:
                lo = 0
                break
            c = hi - step
            if flat[c] <= x:
                lo = c + 1
                break
            hi = c
            step *= 2
    else:
        lo = h
        step = 1
        while True:
            c = lo + step - 1
            if c >= n:
                hi = n
                break
            if flat[c] > x:
                hi = c
                break
            lo = c + 1
            step *= 2
    while lo < hi:  # (the first of lo .. hi above x)
        mid = (lo + hi) // 2
        if flat[mid] <= x:
            lo = mid + 1
        else:
            hi = mid
    return lo


@njit(nogil=True)
def turn_sample(flat, skey, send, g, lo_k, hi_k, n, many):
    """merge._sampled's grid, one key row at a time: one layer of notes sorted by key, then start (flat = key x
    (t_all + 1) + start; their keys, ends), g = (b0, p0, ub, up, vb, vp, det, t0, step, t_all, k_all, ppq, e) ->
    (start, end, key row, which note) of every piece, row after row. The same sums in the same order."""
    b0, p0, ub, up, vb, vp, det, t0, step = g[0], g[1], g[2], g[3], g[4], g[5], g[6], g[7], g[8]
    t_all, k_all, ppq, e = g[9], g[10], g[11], g[12]
    m = flat.shape[0]
    room = 1024
    out = np.empty((4, room), np.int64)
    c = 0
    if m == 0 or hi_k < lo_k or n <= 0:
        return out[0, :0].copy(), out[1, :0].copy(), out[2, :0].copy(), out[3, :0].copy()
    kmax = np.int64(k_all) - 1
    t1 = t_all + 1.0
    one_e = 1.0 - e
    uu, vv = step * vp / det, -up * step / det  # (u, v change by these a step: turn_jump)
    jump = (hi_k - lo_k + 1) * n > JUMP_SPARSE * m  # (many more spots than notes: jumping pays; else every spot)
    for row in range(lo_k, hi_k + 1):
        dk = float(row) - p0
        hint = 0
        prev = np.int64(-1)
        frm = 0
        j = 0
        retry = 0
        while j <= n:
            a = np.int64(-1)
            if j < n:
                bb = t0 + (j + 0.5) * step
                db = bb - b0
                u = (db * vp - dk * vb) / det
                v = (dk * ub - up * db) / det
                inside = u >= -e and u < one_e and v >= -e and v < one_e
                key = np.int64(0)
                if inside:
                    key = min(max(np.int64(v * k_all), 0), kmax)
                    tick = u * t_all
                    hint = _upper(flat, key * t1 + tick, hint)
                    if hint >= 1:
                        at = min(hint - 1, m - 1)
                        if skey[at] == key and tick < send[at]:
                            a = at
            if j == 0:
                prev = a
                j += 1
                continue
            if j < n and a == prev:
                # (stayed on one note / gap a few steps: on to just before the next place anything could change;
                # the same pieces, far fewer spots on a big box at a high PPQ, heavy sweep 2026-11-16)
                if jump and j - frm >= JUMP_AFTER and j >= retry:
                    to = turn_jump(flat, skey, send, g, u, v, uu, vv, inside, a, key, hint, j, n)
                    if to > j + 1:
                        j = min(to, n)
                        continue
                    retry = to + 2 * int(JUMP_ROOM) + 1  # (the change is near: no new try until past it)
                j += 1
                continue
            if prev >= 0:
                start = np.int64(np.rint((t0 + frm * step) * ppq))
                end = np.int64(np.rint((t0 + j * step) * ppq))
                if end > start:
                    if c == room:
                        room *= 2
                        bigger = np.empty((4, room), np.int64)
                        bigger[:, :c] = out[:, :c]
                        out = bigger
                    out[0, c] = start
                    out[1, c] = end
                    out[2, c] = row
                    out[3, c] = prev
                    c += 1
            prev = a
            frm = j
            j += 1
    return out[0, :c].copy(), out[1, :c].copy(), out[2, :c].copy(), out[3, :c].copy()


JUMP_AFTER = 8  # (turn_sample: a spot tries a jump once it has found the same for this many steps)
JUMP_SPARSE = 512  # (turn_sample: spots per note above which a call jumps; below, jumping was mixed: up to 1.3x)
JUMP_ROOM = 4.0  # (turn_jump: steps kept short of a worked-out change: rounding in u, v and the keys' numbers)


@njit(nogil=True)
def _cross(level, val, slope, best):
    """turn_jump: steps from val to a level it moves towards (slope a step), or best when that's nearer. A level
    just behind (within JUMP_ROOM: a spot right on a key edge, rounded either way) counts as here = no jump."""
    if slope != 0.0:
        d = (level - val) / slope
        if d >= -JUMP_ROOM:
            d = max(d, 0.0)
            if d < best:
                return d
    return best


@njit(nogil=True)
def _note_ends(flat, send, i, kt, t_all, u, uu, best):
    """turn_jump: note i's start and end (as u; kt = its key x (t_all + 1)) -> best."""
    best = _cross((flat[i] - kt) / t_all, u, uu, best)
    return _cross(send[i] / t_all, u, uu, best)


@njit(nogil=True)
def turn_jump(flat, skey, send, g, u, v, uu, vv, inside, a, key, up, j, n):
    """turn_sample: the next step to look at from step j (its spot u, v found note a or -1 on key, _upper = up):
    every step before it finds the same (JUMP_ROOM steps short of the nearest box edge, key edge or note start /
    end the spot moves towards), n when nothing more changes."""
    e, k_all, t_all = g[12], g[10], g[9]
    one_e = 1.0 - e
    best = np.inf
    best = _cross(-e, u, uu, best)
    best = _cross(one_e, u, uu, best)
    best = _cross(-e, v, vv, best)
    best = _cross(one_e, v, vv, best)
    if inside:
        kv = np.floor(v * k_all)
        best = _cross(kv / k_all, v, vv, best)
        best = _cross((kv + 1.0) / k_all, v, vv, best)
        if t_all > 0.0:
            kt = key * (t_all + 1.0)
            if a >= 0:
                best = _note_ends(flat, send, a, kt, t_all, u, uu, best)
            else:
                last = flat.shape[0] - 1
                if up >= 1 and skey[min(up - 1, last)] == key:
                    best = _note_ends(flat, send, min(up - 1, last), kt, t_all, u, uu, best)
                if up <= last and skey[up] == key:
                    best = _note_ends(flat, send, up, kt, t_all, u, uu, best)
    if best > n:
        return n
    return j + int(np.floor(best) - JUMP_ROOM)  # (j + 1 or less = too near to jump: the caller waits past it)


@njit(nogil=True)
def _pair_push(h, n, x):
    """x into the min-heap h[:n] (rows compared as (first, second)) -> the new size."""
    i = n
    h[i, 0], h[i, 1] = x[0], x[1]
    while i > 0:
        p = (i - 1) // 2
        if h[p, 0] < h[i, 0] or (h[p, 0] == h[i, 0] and h[p, 1] <= h[i, 1]):
            break
        h[p, 0], h[i, 0] = h[i, 0], h[p, 0]
        h[p, 1], h[i, 1] = h[i, 1], h[p, 1]
        i = p
    return n + 1


@njit(nogil=True)
def _pair_pop(h, n):
    """The smallest row of the min-heap h[:n] taken off (read h[n - 1] after) -> the new size."""
    n -= 1
    h[0, 0], h[n, 0] = h[n, 0], h[0, 0]
    h[0, 1], h[n, 1] = h[n, 1], h[0, 1]
    i = 0
    while True:
        a = 2 * i + 1
        if a >= n:
            break
        b = a + 1
        if b < n and (h[b, 0] < h[a, 0] or (h[b, 0] == h[a, 0] and h[b, 1] < h[a, 1])):
            a = b
        if h[i, 0] < h[a, 0] or (h[i, 0] == h[a, 0] and h[i, 1] <= h[a, 1]):
            break
        h[a, 0], h[i, 0] = h[i, 0], h[a, 0]
        h[a, 1], h[i, 1] = h[i, 1], h[a, 1]
        i = a
    return n


@njit(nogil=True)
def turn_layers(s, e, k, first, over, lay):
    """merge.overlap_layers' heap loop: notes sorted by key, then start (s, e, k), first / over = its marks -> each
    note's layer into lay (zeros: notes outside the overlapping stretches stay 0; the first free layer, a new one
    when none) -> 0. One note at a time = the same layers as its blocks of notes starting together."""
    n = s.shape[0]
    ends = np.empty((n + 1, 2), np.int64)  # (end, layer)
    free = np.empty((n + 1, 2), np.int64)  # (layer, 0)
    ne = nf = 0
    key = 0
    used = 0
    started = False
    pair = np.zeros(2, np.int64)
    for i in range(n):
        if not first[i]:
            continue
        if not over[i] or not started or k[i] != key:
            ne = nf = 0
            key = k[i]
            started = True
            pair[0], pair[1] = e[i], 0
            ne = _pair_push(ends, ne, pair)
            used = 1
            lay[i] = 0
            continue
        si = s[i]
        while ne > 0 and ends[0, 0] <= si:
            ne = _pair_pop(ends, ne)
            pair[0], pair[1] = ends[ne, 1], 0
            nf = _pair_push(free, nf, pair)
        if nf > 0:
            nf = _pair_pop(free, nf)
            j = free[nf, 0]
        else:
            j = used
            used += 1
        lay[i] = j
        pair[0], pair[1] = e[i], j
        ne = _pair_push(ends, ne, pair)
    return 0


@njit(nogil=True)
def clash_levels(rows, offs, out):
    """engine.clash_levels: rows = (n, 3) int64 (start, end, key) of all lists one after another; offs: where each
    list starts (+ end). out: the level of each note (filled). A note goes on the lowest level where no note of an EARLIER list on its key
    sounds at the same time; the notes of one list never clash with each other (as in the NumPy twin)."""
    n = rows.shape[0]
    nl = offs.shape[0] - 1
    if n == 0 or nl < 2:
        return
    kmin = rows[0, 2]
    kmax = rows[0, 2]
    for i in range(n):
        if rows[i, 2] < kmin:
            kmin = rows[i, 2]
        if rows[i, 2] > kmax:
            kmax = rows[i, 2]
    nk = kmax - kmin + 1
    at = np.zeros(nk + 1, np.int64)
    for i in range(n):
        at[rows[i, 2] - kmin + 1] += 1
    for g in range(nk):
        at[g + 1] += at[g]
    pos = at[:-1].copy()
    order = np.empty(n, np.int64)  # (by key; on a key the lists' order kept)
    for i in range(n):
        g = rows[i, 2] - kmin
        order[pos[g]] = i
        pos[g] += 1

    # per level: the notes placed there so far, by start, with the latest end so far (cs / ce, count cnt);
    # ss / se are spare buffers the merge writes into, then they swap places with cs / ce
    cs = List()
    ce = List()
    ss = List()
    se = List()
    cs.append(np.empty(0, np.int64))
    ce.append(np.empty(0, np.int64))
    ss.append(np.empty(0, np.int64))
    se.append(np.empty(0, np.int64))
    cnt = np.zeros(16, np.int64)
    used = 0
    for g in range(nk):
        a = at[g]
        b = at[g + 1]
        if b == a:
            continue
        used = 0
        i = a
        while i < b:
            L = 0  # the list of the note at order[i]
            while offs[L + 1] <= order[i]:
                L += 1
            end_list = offs[L + 1]
            c = i
            while c < b and order[c] < end_list:
                c += 1
            bidx = order[i:c].copy()
            m = c - i
            srt = True
            for t in range(1, m):
                if rows[bidx[t], 0] < rows[bidx[t - 1], 0]:
                    srt = False
                    break
            if not srt:  # (sorted by start, for the merge)
                keys_b = np.empty(m, np.int64)
                for t in range(m):
                    keys_b[t] = rows[bidx[t], 0]
                perm = np.argsort(keys_b, kind="mergesort")
                bidx = bidx[perm]
            # the level of each note of this list (all against the earlier lists' notes only)
            top = 0
            hint = np.zeros(len(cnt), np.int64)  # (per level: the last answer, where the next search starts)
            for t in range(m):
                x = bidx[t]
                sx = rows[x, 0]
                ex = rows[x, 1]
                lv = 0
                while lv < used:
                    lo = _first_at(cs[lv], cnt[lv], ex, hint[lv])  # how many starts are before its end
                    hint[lv] = lo
                    if lo > 0 and ce[lv][lo - 1] > sx:
                        lv += 1
                    else:
                        break
                out[x] = lv
                if lv > top:
                    top = lv
            # merge this list's notes into each level they landed on (by start, latest end so far)
            for lv in range(top + 1):
                while len(cs) <= lv:
                    cs.append(np.empty(0, np.int64))
                    ce.append(np.empty(0, np.int64))
                    ss.append(np.empty(0, np.int64))
                    se.append(np.empty(0, np.int64))
                if len(cnt) <= lv:
                    cnt2 = np.zeros(2 * lv + 16, np.int64)
                    cnt2[:len(cnt)] = cnt
                    cnt = cnt2
                add = 0
                for t in range(m):
                    if out[bidx[t]] == lv:
                        add += 1
                q = cnt[lv] if lv < used else 0
                if q == 0 and add == 0:
                    continue
                old_s = cs[lv]
                old_e = ce[lv]
                need = q + add
                ns = ss[lv]
                ne = se[lv]
                if len(ns) < need:
                    size = need + (need >> 1) + 8
                    ns = np.empty(size, np.int64)
                    ne = np.empty(size, np.int64)
                p = 0
                mm = 0
                run = -(1 << 62)  # (below any end)
                for t in range(m):
                    x = bidx[t]
                    if out[x] != lv:
                        continue
                    sx = rows[x, 0]
                    while p < q and old_s[p] <= sx:
                        if old_e[p] > run:
                            run = old_e[p]
                        ns[mm] = old_s[p]
                        ne[mm] = run
                        p += 1
                        mm += 1
                    ex = rows[x, 1]
                    if ex > run:
                        run = ex
                    ns[mm] = sx
                    ne[mm] = run
                    mm += 1
                while p < q:
                    if old_e[p] > run:
                        run = old_e[p]
                    ns[mm] = old_s[p]
                    ne[mm] = run
                    p += 1
                    mm += 1
                cs[lv] = ns
                ce[lv] = ne
                ss[lv] = old_s
                se[lv] = old_e
                cnt[lv] = need
            if top + 1 > used:
                used = top + 1  # (levels past the old count read as empty: see q above)
            i = c


@njit(nogil=True)
def wave_fill(starts, a, b, sq0, wo, out):
    """hzbass.wave_ticks / KeyGrid.wave_at for one key: out[i] = wo[the last repeat (sq0 = its start ticks) starting at or before starts[i], 0 if none] for i in a..b-1
    (np.searchsorted(sq0, starts, "right") - 1, clamped at 0: as KeyGrid.wave_at)."""
    m = len(sq0)
    lo = 0  # (lo: the first repeat starting after x; kept from the last x while the starts go up: a walk, not a search)
    prev = starts[a] if a < b else 0
    for i in range(a, b):
        x = starts[i]
        if x < prev:
            lo = 0
        prev = x
        steps = 0
        while lo < m and sq0[lo] <= x and steps < 8:
            lo += 1
            steps += 1
        if lo < m and sq0[lo] <= x:
            hi = m
            while lo < hi:
                mid = (lo + hi) // 2
                if sq0[mid] <= x:
                    lo = mid + 1
                else:
                    hi = mid
        at = lo - 1
        if at < 0:
            at = 0
        out[i] = wo[at]


@njit(nogil=True)
def bez_solve(x, x0, c1x, c2x, x1, v0, c1v, c2v, v1, rounds, out):
    """hz_lines.bez_at, one spot at a time (the same sums in the same order, so the same bits): each Bézier piece
    (x0, c1x, c2x, x1 in time; v0, c1v, c2v, v1 in keys) solved BY TIME at x[i] (guarded Newton, `rounds` rounds),
    its value into out[i]."""
    for i in range(len(x)):
        a0, a1, a2, a3 = x0[i], c1x[i], c2x[i], x1[i]
        ax = a3 - a0 + 3.0 * (a1 - a2)
        bx = 3.0 * (a0 - 2.0 * a1 + a2)
        cx = 3.0 * (a1 - a0)
        w = a3 - a0 if a3 - a0 > 0 else 1.0
        t = (x[i] - a0) / w
        if t < 0.0:
            t = 0.0
        elif t > 1.0:
            t = 1.0
        lo, hi = 0.0, 1.0
        for _ in range(rounds):
            f = ((ax * t + bx) * t + cx) * t + a0 - x[i]
            if f < 0:
                lo = t
            else:
                hi = t
            d = (3.0 * ax * t + 2.0 * bx) * t + cx
            if d > 1e-300:
                step = t - f / d
                if step >= lo and step <= hi:
                    t = step
                    continue
            t = (lo + hi) / 2.0
        s = 1.0 - t
        out[i] = s * s * s * v0[i] + 3.0 * s * s * t * c1v[i] + 3.0 * s * t * t * c2v[i] + t * t * t * v1[i]


@njit(nogil=True)
def note_ends(s, e, k, stick, mode, beats, pct, pct_int, wv, wf, big):
    """hzbass.note_lengths: the notes' (sorted by key, then start) new ends, the same steps as its NumPy
    code. mode 0 = beats (ticks), 1 = share wf of a wave (wv), 2 = pct (pct_int: a whole number), 3 = as made."""
    n = len(s)
    keyed = np.empty(n, np.int64)
    for i in range(n):
        keyed[i] = k[i] * big + s[i]
    # j: the first note on the same key starting later (np.searchsorted(keyed, keyed, "right") on sorted keys)
    j = np.empty(n, np.int64)
    i = 0
    while i < n:
        r = i + 1
        while r < n and keyed[r] == keyed[i]:
            r += 1
        for t in range(i, r):
            j[t] = r
        i = r
    has = np.zeros(n, np.bool_)
    room = np.empty(n, np.int64)
    now = np.empty(n, np.int64)
    last = np.empty(n, np.bool_)
    for i in range(n):
        now[i] = e[i] - s[i]
        jj = j[i]
        if jj < n and k[jj] == k[i]:
            has[i] = True
            room[i] = s[jj] - s[i]
            last[i] = not (s[jj] <= e[i])
        else:
            room[i] = big
            last[i] = True
    full = np.empty(n, np.int64)
    for i in range(n):
        full[i] = now[i]
        if stick and i > 0 and last[i] and (not last[i - 1]) and k[i - 1] == k[i]:
            full[i] = min(max(now[i], now[i - 1]), room[i])
    # runs: chain[i] = a new run starts at i (no note before it on its key reaching it)
    chain = np.empty(n, np.bool_)
    group = np.empty(n, np.int64)
    if n:
        chain[0] = True
        group[0] = 0
    for i in range(1, n):
        chain[i] = (k[i] != k[i - 1]) or (s[i] > s[i - 1] + full[i - 1])
        group[i] = group[i - 1] + (1 if chain[i] else 0)
    ng = group[n - 1] + 1 if n else 0
    gmax = np.empty(ng, np.int64)  # run_end: the furthest a run's notes reach
    for i in range(n):
        g = group[i]
        v = s[i] + full[i]
        if chain[i] or v > gmax[g]:
            gmax[g] = v
    # want: the note's end as asked (at least 1 tick, never past its run's end)
    want = np.empty(n, np.int64)
    for i in range(n):
        if mode == 0:
            ni = max(np.int64(np.floor(beats)), np.int64(1))
        elif mode == 1:
            w = wv[i]
            if w != w:
                ni = max(full[i], np.int64(1))
            else:
                if math.isinf(w):
                    w = math.copysign(1.7976931348623157e308, w)
                ni = max(np.int64(np.floor(w * wf + 0.5)), np.int64(1))
        elif mode == 2:
            if pct_int:
                ni = max(np.int64(np.floor(np.float64(full[i] * np.int64(pct)) / 100.0 + 0.5)), np.int64(1))
            else:
                ni = max(np.int64(np.floor(np.float64(full[i]) * pct / 100.0 + 0.5)), np.int64(1))
        else:
            ni = max(full[i], np.int64(1))
        want[i] = min(s[i] + ni, gmax[group[i]])
    # reach: the latest wanted end so far in the run; end: at least that (the notes before it on the run)
    end = np.empty(n, np.int64)
    reach = np.empty(n, np.int64)
    for i in range(n):
        if chain[i]:
            reach[i] = want[i]
            end[i] = want[i]
        else:
            reach[i] = max(reach[i - 1], want[i])
            end[i] = max(want[i], reach[i - 1])
    for i in range(n - 1):  # cut where the next note of its run starts
        if not chain[i + 1]:
            end[i] = min(end[i], s[i + 1])
    res = np.empty(n, np.int64)
    for i in range(n):
        res[i] = max(end[i], s[i] + 1)
    return res


@njit(nogil=True)
def hz_expand(runs_sel, copy_sel, scale_c, n_run, off_run, prev_run, moves_run, pos_len, x, off_pitch, opf, vf,
              W, S):
    """hz_grid.KeyGrid.made (the plain settings, made_fast): the parts' repeats as made (pre-expansion), the chain counts, and the expansion to the sorted repeats
    (part, number, src, waves, starts). Returns also each part's run and whether every inc is good."""
    R = len(runs_sel)
    C = len(copy_sel)
    P = R * C
    n_p = np.empty(P, np.int64)
    run_p = np.empty(P, np.int64)
    scale_p = np.empty(P)
    for p in range(P):
        run_p[p] = runs_sel[p // C]
        n_p[p] = n_run[run_p[p]]
        scale_p[p] = scale_c[p % C]
    first = np.empty(P, np.int64)
    acc = 0
    for p in range(P):
        first[p] = acc
        acc += n_p[p]
    M0 = acc
    part = np.empty(M0, np.int64)
    src = np.empty(M0, np.int64)
    for p in range(P):
        for k in range(n_p[p]):
            r = first[p] + k
            part[r] = p
            src[r] = off_run[run_p[p]] + k
    stretch = np.empty(M0)
    inc = np.empty(M0)
    ok = True
    for r in range(M0):
        s = src[r]
        stretch[r] = scale_p[part[r]] * (1.0 + off_pitch * opf[s] * (x - 0.5)) * vf[s]
    moves = np.empty(P, np.bool_)
    for p in range(P):
        scaled = scale_p[p] != 1.0 and n_p[p] > 0
        moves[p] = (moves_run[run_p[p]] or scaled) and n_p[p] > 0
    for r in range(M0):
        if moves[part[r]]:
            inc[r] = 1.0 / stretch[r]
        else:
            inc[r] = 1.0
        if not (inc[r] > 0.0 and inc[r] < np.inf):
            ok = False
    total = np.zeros(P)
    for r in range(M0):
        total[part[r]] += inc[r]
    pos = np.full(pos_len, -1, np.int64)
    for i in range(R):
        pos[runs_sel[i]] = i
    up = np.empty(P, np.int64)
    for p in range(P):
        pr = prev_run[run_p[p]]
        u = pos[pr] if pr >= 0 else -1
        up[p] = u * C + (p % C) if u >= 0 else -1
    head = np.zeros(P)
    for p in range(P):
        head[p] = total[up[p]] if up[p] >= 0 else 0.0
    while True:
        busy = False
        for p in range(P):
            if up[p] >= 0:
                busy = True
                break
        if not busy:
            break
        nh = np.empty(P)
        nu = np.empty(P, np.int64)
        for p in range(P):
            if up[p] >= 0:
                s = up[p]
                nh[p] = head[p] + head[s]
                nu[p] = up[s]
            else:
                nh[p] = head[p] + 0.0
                nu[p] = -1
        head = nh
        up = nu
    counted = np.empty(P, np.bool_)
    j0 = np.empty(P)
    size = np.empty(P, np.int64)
    for p in range(P):
        h = head[p]
        counted[p] = moves[p] or (abs(h - np.rint(h)) > 1e-9)
        j0[p] = np.ceil(h - 1e-9)
        if counted[p]:
            size[p] = int(max(np.ceil(h + total[p] - 1e-9) - j0[p], 0.0))
        else:
            size[p] = n_p[p]
    ends = np.empty(M0)
    acc = 0.0
    for r in range(M0):
        acc += inc[r]
        ends[r] = acc
    excl = np.empty(P)
    acc = 0.0
    for p in range(P):
        excl[p] = acc
        acc += total[p]
    Mo = 0
    for p in range(P):
        Mo += size[p]
    o_part = np.empty(Mo, np.int64)
    o_num = np.empty(Mo, np.int64)
    o_src = np.empty(Mo, np.int64)
    o_w = np.empty(Mo)
    o_s = np.empty(Mo)
    q = 0
    for p in range(P):
        if not counted[p]:
            hr = np.int64(np.rint(head[p]))
            for k in range(n_p[p]):
                s = src[first[p] + k]
                o_part[q] = p
                o_num[q] = hr + k
                o_src[q] = s
                o_w[q] = W[s]
                o_s[q] = S[s]
                q += 1
        else:
            jb = np.int64(j0[p])
            lo_b = first[p]
            hi_b = first[p] + n_p[p] - 1
            for t in range(size[p]):
                jj = jb + t
                here = excl[p] + (float(jj) - head[p])
                lo_i = 0
                hi_i = M0
                while lo_i < hi_i:  # (searchsorted, side right)
                    mid = (lo_i + hi_i) // 2
                    if here < ends[mid]:
                        hi_i = mid
                    else:
                        lo_i = mid + 1
                a = min(max(lo_i, lo_b), hi_b)
                ia = inc[a]
                s = src[a]
                into = (here - (ends[a] - ia)) / ia
                o_part[q] = p
                o_num[q] = jj
                o_src[q] = s
                o_w[q] = W[s] / ia
                o_s[q] = S[s] + into * W[s]
                q += 1
    return o_part, o_num, o_src, o_w, o_s, run_p, ok


@njit(nogil=True)
def hz_late(part, number, src, w, s, hits, has_trace, x, slant, groups, noisy_f, P):
    """Trace hits (each repeat once per hit when there are several), the Slant / Groups lateness, the noisy
    draws' counts (which random numbers each part takes) and their places."""
    M1 = len(part)
    h = len(hits)
    if has_trace and h != 1:
        M2 = M1 * h
        p2 = np.empty(M2, np.int64)
        n2 = np.empty(M2, np.int64)
        s2 = np.empty(M2, np.int64)
        w2 = np.empty(M2)
        st2 = np.empty(M2)
        for i in range(M1):
            for t in range(h):
                q = i * h + t
                p2[q] = part[i]
                n2[q] = number[i]
                s2[q] = src[i]
                w2[q] = w[i]
                st2[q] = s[i]
    else:
        M2 = M1
        p2, n2, s2, w2, st2 = part, number, src, w, s
    late = np.zeros(M2)
    nsrc = np.empty(M2)
    count = np.zeros(P, np.int64)
    noisy_p = np.zeros(P, np.bool_)
    for q in range(M2):
        sq_ = s2[q]
        late[q] = hits[q % h] if has_trace else 0.0
        late[q] = late[q] + slant[sq_] * x + np.floor(x * groups[sq_]) / groups[sq_]
        nsrc[q] = noisy_f[sq_]
        count[p2[q]] += 1
        if noisy_f[sq_] != 0:
            noisy_p[p2[q]] = True
    took = np.zeros(P, np.int64)
    for p in range(P):
        took[p] = count[p] if noisy_p[p] else 0
    base = np.empty(P, np.int64)
    acc = 0
    for p in range(P):
        base[p] = acc
        acc += took[p]
    total_took = acc
    excl_c = np.empty(P, np.int64)
    acc = 0
    for p in range(P):
        excl_c[p] = acc
        acc += count[p]
    place = np.empty(M2, np.int64)
    for q in range(M2):
        place[q] = base[p2[q]] + q - excl_c[p2[q]]
    return p2, n2, s2, w2, st2, late, nsrc, noisy_p, place, total_took


@njit(nogil=True)
def hz_order(wg):
    """np.argsort(wg, kind="stable"): LSD radix sort on 11-bit digits when the ticks' range is small (same order:
    each pass is stable), else the merge sort."""
    K = len(wg)
    mn, mx = wg[0], wg[0]
    for i in range(K):
        if wg[i] < mn:
            mn = wg[i]
        if wg[i] > mx:
            mx = wg[i]
    span = mx - mn
    if span >= 8589934592 or K < 256:  # (2**33: three passes at most)
        return np.argsort(wg, kind="mergesort")
    key = wg - mn
    order = np.arange(K)
    tmp = np.empty(K, np.int64)
    cnt = np.empty(2049, np.int64)
    shift = 0
    while (span >> shift) > 0:
        cnt[:] = 0
        for i in range(K):
            cnt[((key[i] >> shift) & 2047) + 1] += 1
        for d in range(2048):
            cnt[d + 1] += cnt[d]
        for i in range(K):
            d = (key[order[i]] >> shift) & 2047
            tmp[cnt[d]] = order[i]
            cnt[d] += 1
        order, tmp = tmp, order
        shift += 11
    return order


@njit(nogil=True)
def hz_finish(part, number, src, w, st0, late, nsrc, noisy_p, place, drawn, until_p, gains_sel, has_loud, has_wah,
              hv, vol_f, lev, oct_f, own_f, layer_f, lim_f, loud_sw, c1, tf, soft_thr):
    """The noise, the starts, the loudness (wah, tremolo, volume, Octave below), the repeats kept, the velocity parts,
    and the grid of notes (repeat_grid): returns (sq, factor, mine, wv, K) with the repeats heard (K = repeats kept)."""
    M = len(part)
    C = len(gains_sel)
    st = np.empty(M)
    li = np.empty(M)
    wv = np.empty(M)
    fa = np.empty(M)
    pe0 = np.empty(M)
    qu = np.empty(M, np.bool_)
    K = 0
    for q in range(M):
        p = part[q]
        s = src[q]
        l_ = late[q]
        if noisy_p[p]:
            l_ = l_ + nsrc[q] * drawn[place[q]]
        s0 = st0[q] + l_ * w[q]
        if not (s0 < until_p[p] - 1e-6):
            continue
        if has_loud:
            lo = loud_sw[s]
            if has_wah:
                lo = (lo * c1[s]) / 2.0
            lo = lo * tf[s]
            g = gains_sel[p % C]
            vol = (vol_f[s] if hv[s] else 1.0) * (g * lev[s])
            env_ = lo * vol
            quiet_ = vol < soft_thr
            soft_ = (1.0 - oct_f[s]) if number[q] % 2 == 1 else 1.0
        else:
            env_ = 1.0
            quiet_ = False
            soft_ = 1.0
        v0 = own_f[s]
        v1 = layer_f[s]
        f_ = np.sqrt(env_) * soft_ * 1.0
        f_ = f_ * (v0 if v0 > 0 else 1.0) * v1
        st[K] = s0
        li[K] = lim_f[s]
        wv[K] = w[q]
        fa[K] = f_
        pe0[K] = v0
        qu[K] = quiet_ or (v1 <= 0)
        K += 1
    if K == 0:
        return np.zeros((0, 2)), np.zeros(0), np.zeros(0, np.bool_), np.zeros(0), 0
    # (repeat_grid: the repeats on one whole tick are one group: the longest limit of them, ends at the next start)
    wg = np.empty(K, np.int64)
    for i in range(K):
        wg[i] = np.int64(np.floor(st[i] + 0.5))
    order = hz_order(wg)
    gfirst = np.empty(K, np.int64)
    gstart = np.empty(K, np.int64)
    gmax = np.empty(K)
    ng = 0
    k = 0
    while k < K:
        a = k
        i0 = order[a]
        wcur = wg[i0]
        m = li[i0]
        k += 1
        while k < K and wg[order[k]] == wcur:
            v = li[order[k]]
            if v > m:
                m = v
            k += 1
        gfirst[ng] = a
        gstart[ng] = wcur
        gmax[ng] = m
        ng += 1
    out_sq = np.empty((ng, 2))
    which = np.empty(ng, np.int64)
    cnt = 0
    for g in range(ng):
        nxt = np.float64(gstart[g + 1]) if g + 1 < ng else gmax[ng - 1]
        end = min(nxt, gmax[g])
        i = order[gfirst[g]]
        if end > np.float64(gstart[g]) and not qu[i]:
            out_sq[cnt, 0] = np.float64(gstart[g])
            out_sq[cnt, 1] = end
            which[cnt] = i
            cnt += 1
    factor = np.empty(cnt)
    mine = np.empty(cnt, np.bool_)
    wout = np.empty(cnt)
    for j in range(cnt):
        i = which[j]
        factor[j] = fa[i]
        mine[j] = pe0[i] > 0
        wout[j] = wv[i]
    return out_sq[:cnt], factor, mine, wout, K


@njit(nogil=True)
def nearest(lab, cen):
    """picture._dist2(lab, cen).argmin(1): each colour's nearest centre (squared distance summed channel by channel
    in the same order; the first of equal ones, or the first not-a-number, as argmin)."""
    out = np.empty(len(lab), np.int64)
    for i in range(len(lab)):
        best, bd = 0, 0.0
        for j in range(len(cen)):
            d0, d1, d2 = lab[i, 0] - cen[j, 0], lab[i, 1] - cen[j, 1], lab[i, 2] - cen[j, 2]
            d = d0 * d0
            d += d1 * d1
            d += d2 * d2
            if d != d:
                best = j
                break
            if j == 0 or d < bd:
                best, bd = j, d
        out[i] = best
    return out


@njit(nogil=True)
def spread_line(a0, free, pal, pal_lab, strength, idx, err, line, lab, vals, clipped):
    """One step of picture._spread: finishes slanted line `line - 1` (lab = NumPy's OKLab of its colours, vals = the
    colours themselves: nearest palette colour like nearest(), error kept in err), then works out line `line`'s
    colours (each cell the same sums in the same order as the NumPy code: up-left, up, left, up-right) into vals and
    clipped (0..1, for NumPy's OKLab) -> how many cells it has. The OKLab is left to NumPy: its matrix product goes
    to BLAS, whose last bits a loop can't promise to match."""
    rows, cols = idx.shape
    if line > 0:
        y0 = max(0, (line - 1 - cols + 2) // 2)
        for n in range(len(lab)):
            y = y0 + n
            x = line - 1 - 2 * y
            best, bd = 0, 0.0
            for j in range(len(pal_lab)):
                d0, d1, d2 = lab[n, 0] - pal_lab[j, 0], lab[n, 1] - pal_lab[j, 1], lab[n, 2] - pal_lab[j, 2]
                d = d0 * d0
                d += d1 * d1
                d += d2 * d2
                if d != d:
                    best = j
                    break
                if j == 0 or d < bd:
                    best, bd = j, d
            idx[y, x] = best
            fs = strength * free[y, x]
            for c in range(3):
                err[y, x, c] = (vals[n, c] - pal[best, c]) * fs
    y0, y1 = max(0, (line - cols + 2) // 2), min(rows - 1, line // 2)
    for n in range(max(0, y1 - y0 + 1)):
        y = y0 + n
        x = line - 2 * y
        ft = free[y, x]
        for c in range(3):
            t = a0[y, x, c]
            if y > 0 and x > 0:
                t += err[y - 1, x - 1, c] * (1 / 16) * ft
            if y > 0:
                t += err[y - 1, x, c] * (5 / 16) * ft
            if x > 0:
                t += err[y, x - 1, c] * (7 / 16) * ft
            if y > 0 and x + 1 < cols:
                t += err[y - 1, x + 1, c] * (3 / 16) * ft
            vals[n, c] = t
            clipped[n, c] = min(max(t, 0.0), 1.0)
    return max(0, y1 - y0 + 1)


@njit(nogil=True)
def _put_vlq(out, p, d):
    """A MIDI wait (7 bits per byte, every byte but the last with the top bit set) at out[p]; returns the next p."""
    k = 1 + (d >= 1 << 7) + (d >= 1 << 14) + (d >= 1 << 21)
    for b in range(k):
        left = k - 1 - b
        out[p + b] = ((d >> (7 * left)) & 0x7F) | (0x80 if left > 0 else 0)
    return p + k


@njit(nogil=True)
def midi_track(notes, rows, ch, most, bits):
    """midi_events for the notes at rows (in their order), sorted here too: ticks * 2 (+ 1 on a note-on, so offs
    come first) below 2 ** bits. Lets go of the GIL all the way (midi_out: tracks made side by side)."""
    m = len(rows)
    own = np.empty((m, 4), np.int64)  # (taken out once: reading the rows far apart again and again was most of it)
    k = np.empty(2 * m, np.int64)
    for i in range(m):
        r = rows[i]
        for c in range(4):
            own[i, c] = notes[r, c]
        k[2 * i] = own[i, 0] * 2 + 1
        k[2 * i + 1] = own[i, 1] * 2
    return midi_events(own, np.arange(m), radix_order(k, bits), ch, most)


@njit(nogil=True)
def midi_events(notes, rows, order, ch, most):
    """midi_out.track_events' bytes (end-of-track not included): order = event numbers in time order
    (note i's on = 2i, its off = 2i + 1; note i = notes[rows[i]]); a wait over most is split by empty text events
    (FF 01 00)."""
    size, last = 0, 0
    for i in range(len(order)):
        j = order[i]
        d = notes[rows[j >> 1], j & 1] - last
        last += d
        while d > most:
            size += 7  # (most takes 4 bytes)
            d -= most
        size += 4 + (d >= 1 << 7) + (d >= 1 << 14) + (d >= 1 << 21)
    out = np.empty(size, np.uint8)
    p, last = 0, 0
    for i in range(len(order)):
        j = order[i]
        r = rows[j >> 1]
        d = notes[r, j & 1] - last
        last += d
        while d > most:
            p = _put_vlq(out, p, most)
            out[p], out[p + 1], out[p + 2] = 0xFF, 0x01, 0x00
            p += 3
            d -= most
        p = _put_vlq(out, p, d)
        on = (j & 1) == 0
        out[p] = (0x90 if on else 0x80) | ch
        out[p + 1] = notes[r, 2] & 0xFF
        out[p + 2] = notes[r, 3] & 0xFF if on else 0
        p += 3
    return out


@njit(nogil=True)
def limit_live(st, x, frames, loud, slot):
    """synth.live_limit one frame at a time: x = the piece's floats (left, right, left...), changed in place."""
    for f in range(frames):
        n = int(st[LIM_N])
        r = LIM_HEAD + 2 * (n % LIM_RING)
        left, right = float(x[2 * f]), float(x[2 * f + 1])
        st[r], st[r + 1] = left, right
        st[LIM_PEAK] = max(st[LIM_PEAK], abs(left), abs(right))
        d = n - LIM_DELAY
        if st[LIM_ON]:
            if d >= 0:
                st[LIM_MIX] = min(1.0, st[LIM_MIX] + LIM_STEP)
        else:
            st[LIM_MIX] = max(0.0, st[LIM_MIX] - LIM_STEP)
        mix = st[LIM_MIX]
        if d >= 0:
            t = (d % LIM_BLOCK + 1) / LIM_BLOCK
            gain = st[LIM_G0] * (1 - t) + st[LIM_G1] * t
            r = LIM_HEAD + 2 * (d % LIM_RING)
            x[2 * f] = left * (1 - mix) + st[r] * gain * mix
            x[2 * f + 1] = right * (1 - mix) + st[r + 1] * gain * mix
        else:
            x[2 * f] = left * (1 - mix)
            x[2 * f + 1] = right * (1 - mix)
        n += 1
        st[LIM_N] = n
        if n % LIM_BLOCK == 0:
            if n >= 2 * LIM_BLOCK:
                st[LIM_ENV] = max(st[LIM_PREV], st[LIM_PEAK], st[LIM_ENV] * LIM_FALL)
                loud[slot] = st[LIM_ENV]
                st[LIM_G0], st[LIM_G1] = st[LIM_G1], LIM_CEILING / max(loud.sum(), LIM_CEILING)
            st[LIM_PREV], st[LIM_PEAK] = st[LIM_PEAK], 0.0


@njit(nogil=True)
def _band_at(ax, ay, bx, by, length, y, r):
    """shrink.near_rows' sums for one edge on the line at y: its round-ended band's stretch (lo, hi), lo >= hi =
    none. The same sums in the same order."""
    lo, hi = np.inf, -np.inf
    for px, py in ((ax, ay), (bx, by)):  # the round ends
        d = r * r - (y - py) * (y - py)
        if d > 0:
            w = math.sqrt(d)
            if px - w < lo:
                lo = px - w
            if px + w > hi:
                hi = px + w
    dx, dy = bx - ax, by - ay
    if abs(dy) < 1e-12:  # (flat)
        b_lo, b_hi = min(ax, bx), max(ax, bx)
        ok = abs(y - ay) < r
    else:
        c = ax + dx * (y - ay) / dy
        w = r * length / abs(dy)
        b_lo, b_hi = c - w, c + w
        ok = True
    if abs(dx) < 1e-12:  # (upright)
        t = (y - ay) * dy / (length * length if length > 0 else 1.0)
        ok = ok and t >= 0 and t <= 1
    else:
        x0 = ax - (y - ay) * dy / dx
        x1 = x0 + length * length / dx
        b_lo = max(b_lo, min(x0, x1))
        b_hi = min(b_hi, max(x0, x1))
    if ok and b_hi > b_lo and length > 0:
        if b_lo < lo:
            lo = b_lo
        if b_hi > hi:
            hi = b_hi
    return lo, hi


@njit(nogil=True)
def _first_row(v, below):
    """custom.rows_spans' first_row: the first row q with v < q + 0.5 (below) / the last with v > q - 0.5."""
    q = math.floor(v + 0.5)
    if below:
        if v < q - 0.5:
            q -= 1
        return q if v < q + 0.5 else q + 1
    if v > q + 0.5:
        q += 1
    return q if v > q - 0.5 else q - 1


@njit(nogil=True)
def _lower(lv, s, t, v):
    """How many of lv[s:t] (sorted) are below v (np.searchsorted, side left)."""
    a, b = s, t
    while a < b:
        mid = (a + b) // 2
        if lv[mid] < v:
            a = mid + 1
        else:
            b = mid
    return a - s


ROWS_SPLIT_FROM = 64  # (rows_fill: a key row with this many edges or more is split into groups lying side by side)


@njit(nogil=True)
def _x_room(xa, ya, xb, yb, lo, hi):
    """An edge's x room inside a row (lo..hi), widened a hair (shared corners count as touching)."""
    a, b = min(xa, xb), max(xa, xb)
    if ya != yb:
        y0, y1 = max(min(ya, yb), lo), min(max(ya, yb), hi)
        u0 = xa + (xb - xa) * (y0 - ya) / (yb - ya)
        u1 = xa + (xb - xa) * (y1 - ya) / (yb - ya)
        a, b = min(u0, u1), max(u0, u1)
    return a - 1e-9 * max(1.0, abs(a)), b + 1e-9 * max(1.0, abs(b))


@njit(nogil=True)
def _xm(xa, ya, xb, yb, e, y):
    """Edge e's x at height y (the slices' sum)."""
    return xa[e] + (xb[e] - xa[e]) * (y - ya[e]) / (yb[e] - ya[e])


@njit(nogil=True)
def _twin_pair(xa, ya, xb, yb, L, R, ys, y):
    """Edges L and R are the same line from ys to y (custom.TWIN / twin_pieces: two lines lying exactly on each
    other, nothing between them to fill)."""
    return (abs(_xm(xa, ya, xb, yb, R, ys) - _xm(xa, ya, xb, yb, L, ys)) <= 1e-9
            and abs(_xm(xa, ya, xb, yb, R, y) - _xm(xa, ya, xb, yb, L, y)) <= 1e-9)


@njit(nogil=True)
def _ahead(xa, ya, xb, yb, e, f, y):
    """Edge e comes before edge f at height y: left of it, or at the same x with a lower number (the slices' sort)."""
    u, v = _xm(xa, ya, xb, yb, e, y), _xm(xa, ya, xb, yb, f, y)
    return u < v or (u == v and e < f)


@njit(nogil=True)
def _sorted_seg(xa, ya, xb, yb, ordr, a, b, gone, tick, add, na, y, seg):
    """ordr[a..=b] without the edges marked gone (gone[e] == tick) + add[:na], sorted at height y -> how many in seg."""
    k = 0
    for p in range(a, b + 1):
        if gone[ordr[p]] != tick:
            seg[k] = ordr[p]
            k += 1
    for p in range(na):
        seg[k] = add[p]
        k += 1
    if k > 1:
        o = np.argsort(seg[:k], kind="mergesort")
        xs = np.empty(k)
        for p in range(k):
            xs[p] = _xm(xa, ya, xb, yb, seg[o[p]], y)
        o = o[np.argsort(xs, kind="mergesort")]
        seg[:k] = seg[:k][o]
    return k


@njit(nogil=True)
def _run_end(ya, yb, seg, k, r):
    """The nonzero count after seg[:k], starting from r."""
    for p in range(k):
        r += 1 if yb[seg[p]] > ya[seg[p]] else -1
    return r


@njit(nogil=True)
def _sweep_pull(ya, yb, ordr, rb, pos, nxt, g, wq, most, upto):
    """_sweep: what was set aside (nxt[wq:most]) back into ordr up to place upto, counted (rb) and numbered (pos)."""
    while g < upto and wq < most:
        ordr[g] = nxt[wq]
        pos[ordr[g]] = g
        rb[g + 1] = rb[g] + (1 if yb[ordr[g]] > ya[ordr[g]] else -1)
        g += 1
        wq += 1
    return g, wq


@njit(nogil=True)
def _sweep(xa, ya, xb, yb, q0, wind, slot_e, soff, slot_row, ns, loff, lv, lcnt, coff, ce, cf, cy, row_split, whole):
    """rows_fill's pieces, each slot swept from its row's bottom to its top: its edges kept in order left to right
    (an edge joins / leaves at its corners, two swap at their crossing: only those places are sorted again, each
    bunch of neighbouring changes on its own), and every filled stretch's pair of edges (even-odd: 1st + 2nd, 3rd +
    4th...; nonzero: where the count leaves 0 and where it's back) made ONE piece from where the pair starts to where
    it ends: [min of the left edge's x at both heights, max of the right edge's]. The same pieces as slicing the row
    at every corner and crossing and joining a pair's slices (custom._rows_spans), without cutting every edge at
    every crossing (a flower of 200 crossing copies: millions of slices). -> (status, pa, pb, pq, m): pieces a..b on
    row pq; status as the old count check: 1 = a split row's count didn't add up (marked in whole: that row again
    unsplit), 2 = an unsplit row's (nonzero)."""
    ne = len(xa)
    cap = 64
    pa, pb, pq = np.empty(cap), np.empty(cap), np.empty(cap, np.int64)
    m = 0
    status = 0
    most = 1
    for i in range(ns):
        most = max(most, soff[i + 1] - soff[i])
    nlm = 2
    for i in range(ns):
        nlm = max(nlm, lcnt[i])
    pos = np.zeros(ne, np.int64)
    mate = np.full(ne, -1, np.int64)
    pstart = np.zeros(ne)
    ptick = np.zeros(ne, np.int64)  # (the level a pair started at, numbered)
    gone = np.zeros(ne, np.int64)
    born = np.zeros(ne, np.int64)
    inord = np.zeros(ne, np.bool_)
    kept = np.zeros(ne, np.int64)
    tick = 0
    stamp = 0
    ordr = np.empty(most, np.int64)
    rb = np.zeros(most + 1, np.int64)  # (nonzero: the count before each place)
    seg = np.empty(most, np.int64)
    oL, oR = np.empty(most, np.int64), np.empty(most, np.int64)
    nL, nR = np.empty(most, np.int64), np.empty(most, np.int64)
    s_off, e_off = np.zeros(nlm + 1, np.int64), np.zeros(nlm + 1, np.int64)
    s_list, e_list = np.empty(most, np.int64), np.empty(most, np.int64)
    fi, li = np.empty(most, np.int64), np.empty(most, np.int64)
    tlo, thi = np.empty(3 * most + 2, np.int64), np.empty(3 * most + 2, np.int64)
    ca, cb = np.empty(3 * most + 2, np.int64), np.empty(3 * most + 2, np.int64)
    ip = np.empty(most, np.int64)
    addc = np.empty(most, np.int64)
    # (the order right of the bunch being sorted, set aside in nxt[wq:most] while a level's bunches go right to left,
    # put back once at the level's end: moved along per bunch, thousands of bunches grew with their square; audit
    # 2026-12-06)
    nxt = np.empty(most, np.int64)
    for i in range(ns):
        row = slot_row[i]
        lo, hi = (q0 + row) - 0.5, (q0 + row) + 0.5
        s0, nl = loff[i], lcnt[i]
        es0, ms = soff[i], soff[i + 1] - soff[i]
        # each edge's first and last level, bucketed: who joins / leaves at each level
        s_off[:nl + 1] = 0
        e_off[:nl + 1] = 0
        for k in range(ms):
            e = slot_e[es0 + k]
            mn, mx = min(ya[e], yb[e]), max(ya[e], yb[e])
            f = _lower(lv, s0, s0 + nl, max(mn, lo))
            l = _lower(lv, s0, s0 + nl, min(mx, hi))
            fi[k], li[k] = f, l
            if f < l:
                s_off[f + 1] += 1
                e_off[l + 1] += 1
        for j in range(nl):
            s_off[j + 1] += s_off[j]
            e_off[j + 1] += e_off[j]
        sat, eat = s_off[:nl].copy(), e_off[:nl].copy()
        for k in range(ms):
            if fi[k] < li[k]:
                s_list[sat[fi[k]]] = slot_e[es0 + k]
                sat[fi[k]] += 1
                e_list[eat[li[k]]] = slot_e[es0 + k]
                eat[li[k]] += 1
        c0, nc = coff[i], coff[i + 1] - coff[i]
        cl = np.empty(nc, np.int64)  # (each crossing's level, in level order)
        for c in range(nc):
            cl[c] = _lower(lv, s0, s0 + nl, cy[c0 + c])
        corder = np.argsort(cl, kind="mergesort")
        we, wf, wl = np.empty(nc, np.int64), np.empty(nc, np.int64), np.empty(nc, np.int64)
        wpost = np.empty(nc, np.bool_)
        ci = 0
        n = 0
        rb[0] = 0
        bad = False
        # crossings WATCHED from the first slice reaching a billionth under them until the two have swapped (their
        # order above, by x at the top of where both run): sorted again at each level in between, as slicing would
        # (a crossing a hair under the next level only shows swapped in the slice after it; slices a few last digits
        # under it can already)
        nw = 0
        for j in range(nl - 1):
            n_s, n_e = s_off[j + 1] - s_off[j], e_off[j + 1] - e_off[j]
            while ci < nc and cy[c0 + corder[ci]] - 1e-9 * max(1.0, abs(cy[c0 + corder[ci]])) <= lv[s0 + j + 1]:
                c = c0 + corder[ci]
                we[nw], wf[nw], wl[nw] = ce[c], cf[c], cl[corder[ci]]
                b_ = min(min(max(ya[ce[c]], yb[ce[c]]), max(ya[cf[c]], yb[cf[c]])), hi)
                wpost[nw] = _edge_x(xa, ya, xb, yb, ce[c], b_) < _edge_x(xa, ya, xb, yb, cf[c], b_)
                nw += 1
                ci += 1
            if n_s == 0 and n_e == 0 and nw == 0:
                continue
            y = lv[s0 + j]
            mid = (lv[s0 + j] + lv[s0 + j + 1]) / 2
            tick += 1
            add = s_list[s_off[j]:s_off[j + 1]]
            for p in range(n_s):
                born[add[p]] = tick
            # the places touched: edges leaving, watched edges already in, where each new edge goes in
            if n_e + 2 * nw + n_s > len(tlo):
                tlo, thi = np.empty(2 * (n_e + 2 * nw + n_s), np.int64), np.empty(2 * (n_e + 2 * nw + n_s), np.int64)
                ca, cb = np.empty(len(tlo), np.int64), np.empty(len(tlo), np.int64)
            nt = 0
            for p in range(e_off[j], e_off[j + 1]):
                e = e_list[p]
                gone[e] = tick
                tlo[nt], thi[nt] = pos[e], pos[e]
                nt += 1
            for w in range(nw):
                for e in (we[w], wf[w]):
                    if inord[e] and born[e] != tick:  # (watched before both run: only the one already in)
                        tlo[nt], thi[nt] = pos[e], pos[e]
                        nt += 1
            for p in range(n_s):
                e = add[p]
                lo_, hi_ = 0, n
                while lo_ < hi_:
                    h = (lo_ + hi_) // 2
                    if _ahead(xa, ya, xb, yb, ordr[h], e, mid):
                        lo_ = h + 1
                    else:
                        hi_ = h
                ip[p] = lo_
                tlo[nt], thi[nt] = max(lo_ - 1, 0), min(lo_, n - 1)
                nt += 1
            ipo = np.argsort(ip[:n_s], kind="mergesort")  # (new edges by where they go in: each bunch halves to its own)
            # ... in bunches of neighbours, each sorted again on its own, right to left (places on the left stay)
            o = np.argsort(tlo[:nt], kind="mergesort")
            nb = 0
            for t in range(nt):
                a_, b_ = tlo[o[t]], thi[o[t]]
                if nb and a_ <= cb[nb - 1] + 1:
                    cb[nb - 1] = max(cb[nb - 1], b_)
                else:
                    ca[nb], cb[nb] = a_, b_
                    nb += 1
            bi = nb - 1
            g, wq = n, most  # (ordr[:g] + rb[:g + 1] = the order left of what's set aside, as it is now)
            while bi >= 0:
                A, B = ca[bi], cb[bi]
                bi -= 1
                ni = g + most - wq
                while True:
                    g, wq = _sweep_pull(ya, yb, ordr, rb, pos, nxt, g, wq, most, min(B + 2, ni))
                    na = 0
                    lo_, hi_ = 0, n_s
                    while lo_ < hi_:
                        h = (lo_ + hi_) // 2
                        if ip[ipo[h]] < A:
                            lo_ = h + 1
                        else:
                            hi_ = h
                    for t in range(lo_, n_s):
                        p = ipo[t]
                        if ip[p] > B + 1:
                            break
                        if born[add[p]] == tick:
                            addc[na] = p
                            na += 1
                    addc[:na].sort()  # (in the level's order, as before)
                    for t in range(na):
                        addc[t] = add[addc[t]]
                    ng = 0
                    for p in range(A, B + 1):
                        if gone[ordr[p]] == tick:
                            ng += 1
                    d = na - ng
                    k = _sorted_seg(xa, ya, xb, yb, ordr, A, B, gone, tick, addc, na, mid, seg)
                    if k and A > 0 and not _ahead(xa, ya, xb, yb, ordr[A - 1], seg[0], mid):
                        A -= 1
                    elif k and B + 1 < ni and not _ahead(xa, ya, xb, yb, seg[k - 1], ordr[B + 1], mid):
                        B += 1
                    elif not wind and A % 2:
                        A -= 1
                    elif not wind and d % 2 and B < ni - 1:
                        B = ni - 1
                    elif not wind and (B - A) % 2 == 0 and B + 1 < ni:
                        B += 1
                    elif wind and B < ni - 1 and _run_end(ya, yb, seg, k, rb[A]) != rb[B + 1]:
                        B = ni - 1  # (the count after it changes too: a corner's other edge went in elsewhere)
                    elif wind and (A > 0 and rb[A] != 0 or B + 1 < ni and rb[B + 1] != 0):
                        r = rb[A]  # (a stretch's start / end inside, before or after: the whole stretches)
                        edge = r == 0
                        for p in range(A, B + 1):
                            r += 1 if yb[ordr[p]] > ya[ordr[p]] else -1
                            edge = edge or r == 0
                        r = rb[A]
                        for p in range(k):
                            r += 1 if yb[seg[p]] > ya[seg[p]] else -1
                            edge = edge or r == 0
                        if not edge:
                            break
                        A0, B0 = A, B
                        while A > 0 and rb[A] != 0:
                            A -= 1
                        while B + 1 < ni:
                            g, wq = _sweep_pull(ya, yb, ordr, rb, pos, nxt, g, wq, most, min(B + 2, ni))
                            if rb[B + 1] == 0:
                                break
                            B += 1
                        if A == A0 and B == B0:
                            break
                    else:
                        break
                    while bi >= 0 and A <= cb[bi] + 1:  # (grown into the next bunch: one bunch)
                        A = min(A, ca[bi])
                        bi -= 1
                for p in range(na):
                    born[addc[p]] = 0  # (placed)
                # the pairs before
                no = 0
                if not wind:
                    p = A
                    while p + 1 <= B:
                        oL[no], oR[no] = ordr[p], ordr[p + 1]
                        no += 1
                        p += 2
                elif rb[A] == 0:
                    for p in range(A, B + 1):
                        if rb[p] == 0:
                            oL[no] = ordr[p]
                        if rb[p + 1] == 0:
                            oR[no] = ordr[p]
                            no += 1
                # the new order: what's right of the bunch set aside, then the bunch's (its counts here for the pairs
                # after; the counts right of it are made again as it's put back: _sweep_pull). Same length and the same
                # count after it: in place, nothing else moves.
                r = rb[A]
                for p in range(k):
                    r += 1 if yb[seg[p]] > ya[seg[p]] else -1
                in_place = d == 0 and r == rb[B + 1]
                if not in_place:
                    for p in range(g - 1, B, -1):
                        wq -= 1
                        nxt[wq] = ordr[p]
                for p in range(k):
                    ordr[A + p] = seg[p]
                    inord[seg[p]] = True
                r = rb[A]
                for p in range(A, A + k):
                    rb[p] = r
                    r += 1 if yb[ordr[p]] > ya[ordr[p]] else -1
                rb[A + k] = r
                if in_place:
                    for p in range(A, A + k):
                        pos[ordr[p]] = p
                else:
                    for p in range(A + k - 1, A - 1, -1):
                        wq -= 1
                        nxt[wq] = ordr[p]
                    g = A
                # the pairs after
                nn = 0
                if not wind:
                    p = A
                    while p + 1 <= A + k - 1:
                        nL[nn], nR[nn] = ordr[p], ordr[p + 1]
                        nn += 1
                        p += 2
                elif rb[A] == 0:
                    for p in range(A, A + k):
                        if rb[p] == 0:
                            nL[nn] = ordr[p]
                        if rb[p + 1] == 0:
                            nR[nn] = ordr[p]
                            nn += 1
                stamp += 1
                for p in range(nn):  # (a pair going on keeps its start)
                    if mate[nL[p]] == nR[p]:
                        kept[nL[p]] = stamp
                for p in range(no):
                    L, R = oL[p], oR[p]
                    if kept[L] != stamp and mate[L] == R:
                        # (one started by a bunch on the right at this level: no height; the same line twice: nothing)
                        if ptick[L] != tick and not _twin_pair(xa, ya, xb, yb, L, R, pstart[L], y):
                            if m == cap:
                                cap *= 2
                                pa, pb, pq = _grown(pa, cap), _grown(pb, cap), _grown_i(pq, cap)
                            ys = pstart[L]
                            pa[m] = min(_xm(xa, ya, xb, yb, L, ys), _xm(xa, ya, xb, yb, L, y))
                            pb[m] = max(_xm(xa, ya, xb, yb, R, ys), _xm(xa, ya, xb, yb, R, y))
                            pq[m] = q0 + row
                            m += 1
                        mate[L] = -1
                for p in range(nn):
                    if kept[nL[p]] != stamp:
                        mate[nL[p]], pstart[nL[p]], ptick[nL[p]] = nR[p], y, tick
            g, wq = _sweep_pull(ya, yb, ordr, rb, pos, nxt, g, wq, most, most)  # (what was set aside put back)
            n = g
            for p in range(e_off[j], e_off[j + 1]):
                inord[e_list[p]] = False
            w2 = 0  # (watched crossings: done once swapped, or when one of the two ends)
            for w in range(nw):
                e, f = we[w], wf[w]
                if gone[e] == tick or gone[f] == tick or (wl[w] <= j and inord[e] and inord[f]
                                                          and (pos[e] < pos[f]) == wpost[w]):
                    continue
                we[w2], wf[w2], wl[w2], wpost[w2] = e, f, wl[w], wpost[w]
                w2 += 1
            nw = w2
            # (the old count check, per slice)
            if wind:
                if rb[n] != 0:
                    if not row_split[row]:
                        return 2, pa, pb, pq, m
                    bad = True
            elif n % 2 and row_split[row]:
                bad = True
            if bad:
                break
        if bad:
            whole[row] = True
            status = 1
        else:  # (the pairs still going end at the row's top)
            y = lv[s0 + nl - 1]
            for p in range(n):
                L = ordr[p]
                R = mate[L]
                if R >= 0 and not _twin_pair(xa, ya, xb, yb, L, R, pstart[L], y):
                    if m == cap:
                        cap *= 2
                        pa, pb, pq = _grown(pa, cap), _grown(pb, cap), _grown_i(pq, cap)
                    ys = pstart[L]
                    pa[m] = min(_xm(xa, ya, xb, yb, L, ys), _xm(xa, ya, xb, yb, L, y))
                    pb[m] = max(_xm(xa, ya, xb, yb, R, ys), _xm(xa, ya, xb, yb, R, y))
                    pq[m] = q0 + row
                    m += 1
        for k in range(ms):
            mate[slot_e[es0 + k]] = -1
            inord[slot_e[es0 + k]] = False
            born[slot_e[es0 + k]] = 0
    return status, pa, pb, pq, m


@njit(nogil=True)
def _grown(a, cap):
    out = np.empty(cap)
    out[:len(a)] = a
    return out


@njit(nogil=True)
def _grown_i(a, cap):
    out = np.empty(cap, np.int64)
    out[:len(a)] = a
    return out


@njit(nogil=True)
def _edge_x(xa, ya, xb, yb, k, y):
    """Edge k's x at height y: its own corner exactly at a corner's height (the sum can miss it by a last digit),
    else rows_fill's sum."""
    if y == ya[k]:
        return xa[k]
    if y == yb[k]:
        return xb[k]
    return xa[k] + (xb[k] - xa[k]) * (y - ya[k]) / (yb[k] - ya[k])


@njit(nogil=True)
def _pair_cross(xa, ya, xb, yb, e, f, lo, hi):
    """The height strictly inside both edges' common part of the row lo..hi where edges e and f cross (one left of
    the other at its bottom, right at its top), else NaN."""
    a = max(max(min(ya[e], yb[e]), min(ya[f], yb[f])), lo)
    b = min(min(max(ya[e], yb[e]), max(ya[f], yb[f])), hi)
    if not a < b:
        return math.nan
    da = _edge_x(xa, ya, xb, yb, e, a) - _edge_x(xa, ya, xb, yb, f, a)
    db = _edge_x(xa, ya, xb, yb, e, b) - _edge_x(xa, ya, xb, yb, f, b)
    if (da < 0.0 and db > 0.0) or (da > 0.0 and db < 0.0):
        y = a + (b - a) * (da / (da - db))
        if a < y < b:
            return y
    return math.nan


@njit(nogil=True)
def _with_crossings(xa, ya, xb, yb, q0, slot_e, soff, slot_row, ns, loff, lv):
    """Each slot's levels (loff, lv) + every height where two of its edges cross inside its row (Fill's slices then
    never hold a crossing: the inside follows the lines exactly, and a shape's notes don't depend on the shapes
    beside it). Only pairs whose x room in the row touches are asked. -> (loff, lv, coff, ce, cf, cy): + each slot's
    crossings coff[i]..coff[i + 1] (edges ce / cf meet at height cy), for _sweep."""
    most = 0
    for i in range(ns):
        most = max(most, soff[i + 1] - soff[i])
    rlo, rhi = np.empty(most), np.empty(most)
    coff = np.zeros(ns + 1, np.int64)
    cut = np.empty(0)
    ce = np.empty(0, np.int64)
    cf = np.empty(0, np.int64)
    for rnd in range(2):  # (count, then fill)
        c = 0
        for i in range(ns):
            lo, hi = (q0 + slot_row[i]) - 0.5, (q0 + slot_row[i]) + 0.5
            s, m = soff[i], soff[i + 1] - soff[i]
            for k in range(m):
                e = slot_e[s + k]
                rlo[k], rhi[k] = _x_room(xa[e], ya[e], xb[e], yb[e], lo, hi)
            o = np.argsort(rlo[:m], kind="mergesort")
            for j in range(m):
                k = o[j]
                t = j + 1
                while t < m and not rlo[o[t]] > rhi[k]:
                    y = _pair_cross(xa, ya, xb, yb, slot_e[s + k], slot_e[s + o[t]], lo, hi)
                    if y == y:
                        if rnd == 1:
                            cut[c], ce[c], cf[c] = y, slot_e[s + k], slot_e[s + o[t]]
                        c += 1
                    t += 1
            coff[i + 1] = c
        if c == 0:
            return loff, lv, coff, ce, cf, cut
        if rnd == 0:
            cut, ce, cf = np.empty(c), np.empty(c, np.int64), np.empty(c, np.int64)
    loff2 = np.zeros(ns + 1, np.int64)
    lv2 = np.empty(loff[ns] + coff[ns])
    for i in range(ns):
        a, b, c0, d = loff[i], loff[i + 1], coff[i], coff[i + 1]
        w = loff2[i]
        lv2[w:w + b - a] = lv[a:b]
        lv2[w + b - a:w + b - a + d - c0] = cut[c0:d]
        loff2[i + 1] = w + b - a + d - c0
    return loff2, lv2, coff, ce, cf, cut


@njit(nogil=True)
def rows_fill(xa, ya, xb, yb, lp, q0, q1, ppq, wind):
    """custom.rows_spans (the inside of closed loops' edges, none level, on key rows q0..q1 in ticks; wind = nonzero,
    else even-odd; lp = each edge's loop): the same sums in the same order. -> (row, start, end) arrays. A row with
    many edges is first split into groups side by side (whole loops whose x room touches; each cut only at its own
    corners: a row of 2400 bent squares cut every edge at every square's corners, 23 M pieces); a split row whose
    crossings don't add up (loops not closed) -> that row again unsplit; an unsplit one (nonzero) -> the whole call
    the old way."""
    whole = np.zeros(max(q1 - q0 + 1, 0), np.bool_)
    # (bool(...): a written-in True / False made Numba compile _rows_fill_by, _sweep... once per constant, ~17 s of
    # a first start; bool() of it is a plain value = one compile, the same code)
    yes, no = bool(True), bool(False)
    st, oq, os_, ot = _rows_fill_by(xa, ya, xb, yb, lp, q0, q1, ppq, wind, yes, whole)
    if st == 1:
        st, oq, os_, ot = _rows_fill_by(xa, ya, xb, yb, lp, q0, q1, ppq, wind, yes, whole)
    if st == 0:
        return oq, os_, ot
    st, oq, os_, ot = _rows_fill_by(xa, ya, xb, yb, lp, q0, q1, ppq, wind, no, whole)
    if st != 0:  # (nonzero with loops that don't add up: even-odd, as the old "n-th in with n-th out" fell back)
        st, oq, os_, ot = _rows_fill_by(xa, ya, xb, yb, lp, q0, q1, ppq, no, no, whole)
    return oq, os_, ot


@njit(nogil=True)
def _rows_fill_by(xa, ya, xb, yb, lp, q0, q1, ppq, wind, split, whole):
    """rows_fill, rows with many edges split (split; not the rows marked in whole) or not -> (status, ...): status
    as _split_same's (1: whole now marks the rows to keep unsplit)."""
    ne = len(xa)
    nr = q1 - q0 + 1
    z = np.zeros(0, np.int64)
    if nr <= 0 or ne == 0:
        return 0, z, z.copy(), z.copy()
    r0 = np.empty(ne, np.int64)
    r1 = np.empty(ne, np.int64)
    roff = np.zeros(nr + 1, np.int64)
    for e in range(ne):
        mn, mx = min(ya[e], yb[e]), max(ya[e], yb[e])
        a = int(max(_first_row(mn, True), q0))
        b = int(min(_first_row(mx, False), q1))
        r0[e], r1[e] = a, b
        for q in range(a, b + 1):
            roff[q - q0 + 1] += 1
    for i in range(nr):
        roff[i + 1] += roff[i]
    if roff[nr] == 0:
        return 0, z, z.copy(), z.copy()
    at = roff[:nr].copy()
    rows_e = np.empty(roff[nr], np.int64)  # (each row's edges, in the edges' order)
    for e in range(ne):
        for q in range(r0[e], r1[e] + 1):
            rows_e[at[q - q0]] = e
            at[q - q0] += 1
    # SLOTS: each row's edges (in the edges' order) as one slot, or, a row with many edges, groups side by side:
    # a loop's edges in the row always go together (its flat top / bottom, dropped, would leave its sides apart),
    # and loops whose x room in the row touches, chained
    ents = roff[nr]
    slot_e = np.empty(ents, np.int64)
    soff = np.zeros(ents + nr + 1, np.int64)
    slot_row = np.empty(ents + nr, np.int64)
    row_split = np.zeros(nr, np.bool_)
    most = 0
    for i in range(nr):
        most = max(most, roff[i + 1] - roff[i])
    big = most if split and most >= ROWS_SPLIT_FROM else 0
    rlo, rhi, lpk = np.empty(big), np.empty(big), np.empty(big, np.int64)
    grp, cnt = np.empty(big, np.int64), np.empty(big + 1, np.int64)
    lof, llo, lhi, lgrp = np.empty(big, np.int64), np.empty(big), np.empty(big), np.empty(big, np.int64)
    ns = int(0)  # (int(): one compile of _sweep / _with_crossings, see rows_fill)
    w = 0
    for i in range(nr):
        n = roff[i + 1] - roff[i]
        groups = 1
        if split and n >= ROWS_SPLIT_FROM and not whole[i]:
            lo, hi = (q0 + i) - 0.5, (q0 + i) + 0.5
            fine = True
            for k in range(n):
                e = rows_e[roff[i] + k]
                a, b = _x_room(xa[e], ya[e], xb[e], yb[e], lo, hi)
                fine = fine and math.isfinite(a) and math.isfinite(b)
                rlo[k], rhi[k] = a, b
                lpk[k] = lp[e]
            if fine:
                by_loop = np.argsort(lpk[:n], kind="mergesort")
                nl = 0  # (each loop's x room in the row)
                for j in range(n):
                    k = by_loop[j]
                    if j == 0 or lpk[k] != lpk[by_loop[j - 1]]:
                        llo[nl], lhi[nl] = rlo[k], rhi[k]
                        nl += 1
                    else:
                        llo[nl - 1], lhi[nl - 1] = min(llo[nl - 1], rlo[k]), max(lhi[nl - 1], rhi[k])
                    lof[k] = nl - 1
                order = np.argsort(llo[:nl], kind="mergesort")
                reach, g = -math.inf, 0
                for j in order:
                    if llo[j] > reach and reach > -math.inf:
                        g += 1
                    reach = max(reach, lhi[j])
                    lgrp[j] = g
                for k in range(n):
                    grp[k] = lgrp[lof[k]]
                groups = g + 1
        if groups == 1:
            slot_e[w:w + n] = rows_e[roff[i]:roff[i + 1]]
            w += n
            soff[ns + 1] = w
            slot_row[ns] = i
            ns += 1
            continue
        row_split[i] = True
        cnt[:groups + 1] = 0
        for k in range(n):
            cnt[grp[k] + 1] += 1
        for g in range(groups):
            cnt[g + 1] += cnt[g]
        for k in range(n):
            slot_e[w + cnt[grp[k]]] = rows_e[roff[i] + k]
            cnt[grp[k]] += 1
        for g in range(groups):
            soff[ns + 1] = w + cnt[g]
            slot_row[ns] = i
            ns += 1
        w += n
    loff = np.zeros(ns + 1, np.int64)  # (each slot's levels: its row's bottom and top and its corners between)
    for i in range(ns):
        lo, hi = (q0 + slot_row[i]) - 0.5, (q0 + slot_row[i]) + 0.5
        c = 2
        for x in range(soff[i], soff[i + 1]):
            e = slot_e[x]
            c += (1 if lo < ya[e] < hi else 0) + (1 if lo < yb[e] < hi else 0)
        loff[i + 1] = loff[i] + c
    lv = np.empty(loff[ns])
    for i in range(ns):
        lo, hi = (q0 + slot_row[i]) - 0.5, (q0 + slot_row[i]) + 0.5
        at_ = loff[i]
        lv[at_], lv[at_ + 1] = lo, hi
        at_ += 2
        for x in range(soff[i], soff[i + 1]):
            e = slot_e[x]
            if lo < ya[e] < hi:
                lv[at_] = ya[e]
                at_ += 1
            if lo < yb[e] < hi:
                lv[at_] = yb[e]
                at_ += 1
    loff, lv, coff, ce, cf, cy = _with_crossings(xa, ya, xb, yb, q0, slot_e, soff, slot_row, ns, loff, lv)
    lcnt = np.empty(ns, np.int64)
    for i in range(ns):  # (sorted, each value once)
        s, t = loff[i], loff[i + 1]
        lv[s:t] = np.sort(lv[s:t])
        w = s
        for x in range(s, t):
            if x == s or lv[x] != lv[w - 1]:
                lv[w] = lv[x]
                w += 1
        lcnt[i] = w - s
    st, pa, pb, pq, m = _sweep(xa, ya, xb, yb, q0, wind, slot_e, soff, slot_row, ns, loff, lv, lcnt, coff, ce, cf,
                               cy, row_split, whole)
    if st:
        return st, z, z.copy(), z.copy()
    if m == 0:
        return 0, z, z.copy(), z.copy()
    oq = np.empty(m, np.int64)
    os_ = np.empty(m, np.int64)
    ot = np.empty(m, np.int64)
    no = 0
    s = 0
    while s < m:  # (merge_spans row by row)
        t = s
        while t < m and pq[t] == pq[s]:
            t += 1
        o = np.argsort(pb[s:t], kind="mergesort")
        o = o[np.argsort(pa[s:t][o], kind="mergesort")]
        first = no
        some = False
        x = 0
        while x < t - s:
            ca, cb = pa[s + o[x]], pb[s + o[x]]
            x += 1
            while x < t - s and not pa[s + o[x]] > cb:
                cb = max(cb, pb[s + o[x]])
                x += 1
            a = math.floor(ca * ppq + 0.5)
            b = math.floor(cb * ppq + 0.5)
            oq[no], os_[no], ot[no] = pq[s], a, b
            some = some or b > a
            no += 1
        w = first  # (a bit under a tick only if the row has nothing else)
        for x in range(first, no):
            if ot[x] > os_[x] or not some:
                oq[w], os_[w], ot[w] = oq[x], os_[x], max(ot[x], os_[x] + 1)
                w += 1
        no = w
        s = t
    return 0, oq[:no].copy(), os_[:no].copy(), ot[:no].copy()


@njit(nogil=True)
def cut_rows(s, e, k, ok, os_, oe, out):
    """custom.cut_out after its merged_by_key: each (s, e, k) stretch, in order, with the others (ok, os_, oe:
    sorted by key, then start, apart) on its key taken out -> how many pieces in out[0..2] (room: len(s) +
    len(ok))."""
    n, m = len(s), len(ok)
    no = 0
    for i in range(n):
        a, b, key = s[i], e[i], k[i]
        lo, hi = 0, m  # (the others on this key: lo .. f)
        while lo < hi:
            mid = (lo + hi) // 2
            if ok[mid] < key:
                lo = mid + 1
            else:
                hi = mid
        f = lo
        hi = m
        while f < hi:
            mid = (f + hi) // 2
            if ok[mid] <= key:
                f = mid + 1
            else:
                hi = mid
        hi = f  # (the first other on the key ending past a)
        while lo < hi:
            mid = (lo + hi) // 2
            if oe[mid] <= a:
                lo = mid + 1
            else:
                hi = mid
        for j in range(lo, f):
            c, d = os_[j], oe[j]
            if c >= b:
                break
            if d <= a:
                continue
            if c > a:
                out[0, no], out[1, no], out[2, no] = a, c, key
                no += 1
            a = max(a, d)
            if a >= b:
                break
        if a < b:
            out[0, no], out[1, no], out[2, no] = a, b, key
            no += 1
    return no


@njit(nogil=True)
def box_rows(xs, ys, lo, cnt, out):
    """shape_bend._boxes_rows: bent note boxes (corners xs, ys: 4 a box, round it, flat) cut by key rows lo[i] ..
    lo[i] + cnt[i] - 1 (y = r; an edge counts from its low end up to, not at, its high end). Each row's crossings
    sorted (NaN last); pair 0-1 -> out[:, 0..], pair 2-3 -> out[:, half..] (half = out's width // 2): (box, row,
    rint start, rint end) with end - start >= 1, in box / row order. -> first pairs' count << 32 | second's."""
    n = len(lo)
    half = out.shape[1] // 2
    na, nb = 0, half
    v = np.empty(4, np.float64)
    for i in range(n):
        for j in range(max(cnt[i], 0)):
            rr = lo[i] + j
            r = float(rr)
            m = 0
            for a in range(4):
                v[a] = np.nan
            for a in range(4):
                b = (a + 1) % 4
                y0, y1, x0, x1 = ys[4 * i + a], ys[4 * i + b], xs[4 * i + a], xs[4 * i + b]
                if (y0 <= r and r < y1) or (y1 <= r and r < y0):
                    v[m] = x0 + (r - y0) * (x1 - x0) / (y1 - y0)
                    m += 1
            for a in range(1, m):  # (sorted, NaN last, as np.sort)
                b = a
                while b > 0 and (np.isnan(v[b - 1]) or (not np.isnan(v[b]) and v[b] < v[b - 1])):
                    v[b], v[b - 1] = v[b - 1], v[b]
                    b -= 1
            for p in (0, 2):
                xa, xb = v[p], v[p + 1]
                if not (np.isfinite(xa) and np.isfinite(xb)):
                    continue
                t0, t1 = int(np.rint(xa)), int(np.rint(xb))
                if t1 - t0 < 1:
                    continue
                if p == 0:
                    out[0, na], out[1, na], out[2, na], out[3, na] = i, rr, t0, t1
                    na += 1
                else:
                    out[0, nb], out[1, nb], out[2, nb], out[3, nb] = i, rr, t0, t1
                    nb += 1
    return (na << 32) | (nb - half)


@njit(nogil=True)
def _edge_step(ms, me, act, na, ptr, r1, a, b):
    """edge_rows: the next span (a, b) of a row (spans in order, apart): the pieces still touching it kept in act
    (in piece order), the ones starting before b added (ptr = the next piece of the row not looked at yet, r1 = the
    row's end) -> (how many in act, ptr). Each piece goes in once and out once: one pass along the row."""
    w = 0
    for t in range(na):
        p = act[t]
        if me[p] > a:
            act[w] = p
            w += 1
    while ptr < r1 and ms[ptr] < b:
        if me[ptr] > a:
            act[w] = ptr
            w += 1
        ptr += 1
    return w, ptr


@njit(nogil=True)
def edge_rows(ms, me, mr, run, full, sp_row, sp_a, sp_b, most, least, stretch, n_in, out):
    """shape_bend.edge_from_rows' pieces x spans: pieces (ms, me, mr) sorted by row, then start (run: work space, the
    pieces touching the span); spans (sp_row, sp_a, sp_b) by row, then start, apart. Each span's pieces touching it
    (in piece order) clipped; stretch: the first starts at the span's start, the last ends at its end, each reaches
    the next, an end piece under `most` joined into its neighbour; else (clip): kept when at least half its own
    length, a span's first / last one dropped when under `least` (and under full[p], when full is given). n_in =
    each span's pieces before drops. -> how many (piece, start, end) went in out[0..2, :] (2 ** 40 + the count
    needed when out is too small: nothing written)."""
    n = len(ms)
    ns = len(sp_a)
    has_full = len(full) == n and n > 0
    cap = out.shape[1]
    total = 0
    r0, r1, ptr, na = 0, 0, 0, 0
    for k in range(ns):  # (count first)
        row = sp_row[k]
        if k == 0 or row != sp_row[k - 1]:  # (a new row: its pieces found once)
            r0 = r1 if k else 0
            while r0 < n and mr[r0] < row:
                r0 += 1
            r1 = r0
            while r1 < n and mr[r1] == row:
                r1 += 1
            ptr, na = r0, 0
        na, ptr = _edge_step(ms, me, run, na, ptr, r1, sp_a[k], sp_b[k])
        n_in[k] = na
        total += na
    if total > cap:
        return (1 << 40) + total
    no = 0
    r0, r1, ptr, na = 0, 0, 0, 0
    for k in range(ns):
        row = sp_row[k]
        if k == 0 or row != sp_row[k - 1]:
            r0 = r1 if k else 0
            while r0 < n and mr[r0] < row:
                r0 += 1
            r1 = r0
            while r1 < n and mr[r1] == row:
                r1 += 1
            ptr, na = r0, 0
        a, b = sp_a[k], sp_b[k]
        na, ptr = _edge_step(ms, me, run, na, ptr, r1, a, b)
        m = na
        if m == 0:
            continue
        f0 = no
        for t in range(na):
            p = run[t]
            out[0, no] = p
            out[1, no] = max(ms[p], a)
            out[2, no] = min(me[p], b)
            no += 1
        if not stretch:
            w = f0
            for q in range(f0, no):
                p = out[0, q]
                L = out[2, q] - out[1, q]
                keep = 2 * L >= me[p] - ms[p]
                if q == f0 or q == no - 1:
                    short = L < least
                    if has_full:
                        short = short and L < full[p]
                    if short:
                        keep = False
                if keep:
                    out[0, w], out[1, w], out[2, w] = out[0, q], out[1, q], out[2, q]
                    w += 1
            no = w
            continue
        last = no - 1
        out[1, f0] = a
        out[2, last] = b
        for q in range(f0, last):
            out[2, q] = max(out[2, q], out[1, q + 1])
        dropf = m > 1 and out[2, f0] - out[1, f0] < most
        if dropf:
            out[1, f0 + 1] = out[1, f0]
        dropl = last != f0 and (out[2, last] - out[1, last] < most) and (m - (1 if dropf else 0)) > 1
        if dropl:
            out[2, last - 1] = out[2, last]
        w = f0
        for q in range(f0, no):
            if (q == f0 and dropf) or (q == last and dropl):
                continue
            out[0, w], out[1, w], out[2, w] = out[0, q], out[1, q], out[2, q]
            w += 1
        no = w
    return no


@njit(nogil=True)
def sliver_hosts(s, e, r, fp, most, g, gf, h, keep):
    """shape_bend._slivers_joined: pieces (s, e, row r) sorted by row, then start; fp = each piece's note's own
    length. A piece shorter than `most` and than fp (a sliver) joins the last longer piece before it in its touching
    run (the next one after, else the run's first piece; a lone sliver is dropped): s / e of the pieces kept widened
    in place. g, gf, h: work space. -> how many kept (their places in keep); n = none was short (nothing changed)."""
    n = len(s)
    for i in range(n):
        keep[i] = i
    if n < 2:
        return n
    found = False
    for i in range(n):
        L = e[i] - s[i]
        if L < most and L < fp[i]:
            found = True
            break
    if not found:
        return n
    gid = 0
    first = 0
    rowrun = 0
    for i in range(n):  # (touching runs: a piece starting at or before its row's furthest end so far)
        if i > 0 and r[i] == r[i - 1] and s[i] <= rowrun:
            rowrun = max(rowrun, e[i])
        else:
            if i == 0 or r[i] != r[i - 1]:
                rowrun = e[i]
            else:
                rowrun = max(rowrun, e[i])
            gid += 1
            first = i
        g[i] = gid
        gf[i] = first
    last_long = -1
    for i in range(n):
        L = e[i] - s[i]
        if not (L < most and L < fp[i]):
            last_long = i
            h[i] = i
        elif last_long >= 0 and g[last_long] == g[i]:
            h[i] = last_long
        else:
            h[i] = -2
    next_long = n
    glast = n - 1
    for i in range(n - 1, -1, -1):
        if i == n - 1 or g[i + 1] != g[i]:
            glast = i
        if h[i] == i:
            next_long = i
        elif h[i] == -2:
            if next_long < n and g[next_long] == g[i]:
                h[i] = next_long
            elif glast - gf[i] + 1 == 1:
                h[i] = -1
            else:
                h[i] = gf[i]
    for i in range(n):
        k = h[i]
        if k >= 0 and k != i:
            s[k] = min(s[k], s[i])
            e[k] = max(e[k], e[i])
    m = 0
    for i in range(n):
        if h[i] == i:
            keep[m] = i
            m += 1
    return m


@njit(nogil=True)
def _short_emit(out, no, last, a, b, k, t):
    """Row (a, b, k, t) onto out[:, :no] (grown when full), joined to step t's last row when it touches it ->
    (out, the new count)."""
    j = last[t]
    if j >= 0 and out[2, j] == k and out[1, j] == a:
        out[1, j] = b
        return out, no
    if no == out.shape[1]:
        bigger = np.empty((4, 2 * no + 64), np.int64)
        bigger[:, :no] = out[:, :no]
        out = bigger
    out[0, no], out[1, no], out[2, no], out[3, no] = a, b, k, t
    last[t] = no
    return out, no + 1


@njit(nogil=True)
def short_pieces(bs, be, bk, rs, re, rk, rd, least):
    """nested.shortest_pieces (Nested's Shortest piece box): the inside's stretches (bs, be, bk) and the later
    steps' (rs, re, rk, their step rd >= 1), both sorted by key, then start. On each inside stretch: the step on top
    at every moment (the latest step there), runs of one step = pieces; the shortest piece under least (the leftmost
    of equals) takes its neighbours' step when both match, else the longer one's (the left on a tie), the one
    neighbour's at an end; again until none is short or one piece is left. -> (a, b, key, t) rows: for every step
    t >= 1, the runs of pieces of step t or later, each step's rows in key / start order, touching ones joined."""
    m = len(rs)
    top = np.empty(m, np.int64)  # (the furthest end of a key's stretches up to here)
    most = 0
    for j in range(m):
        top[j] = re[j] if j == 0 or rk[j] != rk[j - 1] else max(top[j - 1], re[j])
        most = max(most, rd[j])
    last = np.full(most + 1, -1, np.int64)  # (each step's last row)
    opened = np.zeros(most + 1, np.int64)  # (where each step's run started)
    ca = np.empty(m, np.int64)
    cb = np.empty(m, np.int64)
    cd = np.empty(m, np.int64)
    cuts = np.empty(2 * m + 2, np.int64)
    heap = np.empty((4 * m + 4, 2), np.int64)  # (pieces <= 2m + 1, each pushed again at most once a merge)
    ps = np.empty(2 * m + 1, np.int64)
    pe = np.empty(2 * m + 1, np.int64)
    pd = np.empty(2 * m + 1, np.int64)
    prv = np.empty(2 * m + 1, np.int64)
    nxt = np.empty(2 * m + 1, np.int64)
    alive = np.empty(2 * m + 1, np.int64)
    pair = np.zeros(2, np.int64)
    out = np.empty((4, 64), np.int64)
    no = int(0)
    for i in range(len(bs)):
        s0, e0, k = bs[i], be[i], bk[i]
        lo, hi = 0, m  # (the first stretch at or past (k, e0))
        while lo < hi:
            mid = (lo + hi) // 2
            if rk[mid] < k or (rk[mid] == k and rs[mid] < e0):
                lo = mid + 1
            else:
                hi = mid
        c = 0
        j = lo - 1
        while j >= 0 and rk[j] == k and top[j] > s0:
            if re[j] > s0:
                a, b = max(rs[j], s0), min(re[j], e0)
                if b > a:
                    ca[c], cb[c], cd[c] = a, b, rd[j]
                    c += 1
            j -= 1
        if c == 0:
            continue
        for x in range(c // 2):  # (start order)
            y = c - 1 - x
            ca[x], ca[y] = ca[y], ca[x]
            cb[x], cb[y] = cb[y], cb[x]
            cd[x], cd[y] = cd[y], cd[x]
        cuts[0], cuts[1] = s0, e0
        for x in range(c):
            cuts[2 + 2 * x], cuts[3 + 2 * x] = ca[x], cb[x]
        srt = np.sort(cuts[:2 * c + 2])
        nc = 0
        for x in range(len(srt)):
            if nc == 0 or srt[x] != cuts[nc - 1]:
                cuts[nc] = srt[x]
                nc += 1
        n = 0  # (pieces)
        nh = 0
        q = 0
        for x in range(nc - 1):
            at = cuts[x]
            while q < c and ca[q] <= at:
                pair[0], pair[1] = -cd[q], cb[q]
                nh = _pair_push(heap, nh, pair)
                q += 1
            while nh > 0 and heap[0, 1] <= at:
                nh = _pair_pop(heap, nh)
            d = -heap[0, 0] if nh > 0 else 0
            if n > 0 and pd[n - 1] == d:
                pe[n - 1] = cuts[x + 1]
            else:
                ps[n], pe[n], pd[n] = at, cuts[x + 1], d
                n += 1
        nh = 0
        for x in range(n):
            prv[x], nxt[x], alive[x] = x - 1, x + 1 if x + 1 < n else -1, 1
            if pe[x] - ps[x] < least:
                pair[0], pair[1] = pe[x] - ps[x], x
                nh = _pair_push(heap, nh, pair)
        left_n = n
        while left_n > 1 and nh > 0:
            nh = _pair_pop(heap, nh)
            ln, x = heap[nh, 0], heap[nh, 1]
            if not alive[x] or pe[x] - ps[x] != ln:
                continue
            le, ri = prv[x], nxt[x]
            if le >= 0 and ri >= 0 and pd[le] != pd[ri]:
                take = le if pe[le] - ps[le] >= pe[ri] - ps[ri] else ri
            else:
                take = le if le >= 0 else ri
            pd[x] = pd[take]
            node = x
            if le >= 0 and pd[le] == pd[x]:
                pe[le], nxt[le] = pe[x], nxt[x]
                if nxt[x] >= 0:
                    prv[nxt[x]] = le
                alive[x] = 0
                left_n -= 1
                node = le
            if ri >= 0 and pd[ri] == pd[node]:
                pe[node], nxt[node] = pe[ri], nxt[ri]
                if nxt[ri] >= 0:
                    prv[nxt[ri]] = node
                alive[ri] = 0
                left_n -= 1
            if pe[node] - ps[node] < least:
                pair[0], pair[1] = pe[node] - ps[node], node
                nh = _pair_push(heap, nh, pair)
        was = 0
        x = 0
        while x >= 0:
            d = pd[x]
            for t in range(was + 1, d + 1):
                opened[t] = ps[x]
            for t in range(d + 1, was + 1):
                out, no = _short_emit(out, no, last, opened[t], ps[x], k, t)
            was = d
            x = nxt[x]
        for t in range(1, was + 1):
            out, no = _short_emit(out, no, last, opened[t], e0, k, t)
    return out[0, :no].copy(), out[1, :no].copy(), out[2, :no].copy(), out[3, :no].copy()


@njit(nogil=True)
def _fh_push(hk, hv, n, k, v):
    """(k, v) into the min-heap hk[:n] / hv[:n] (by k, then v) -> the new size."""
    i = n
    hk[i], hv[i] = k, v
    while i > 0:
        p = (i - 1) // 2
        if hk[p] < hk[i] or (hk[p] == hk[i] and hv[p] <= hv[i]):
            break
        hk[p], hk[i] = hk[i], hk[p]
        hv[p], hv[i] = hv[i], hv[p]
        i = p
    return n + 1


@njit(nogil=True)
def _fh_pop(hk, hv, n):
    """The smallest of the min-heap hk[:n] / hv[:n] taken off (read [n - 1] after) -> the new size."""
    n -= 1
    hk[0], hk[n] = hk[n], hk[0]
    hv[0], hv[n] = hv[n], hv[0]
    i = 0
    while True:
        a = 2 * i + 1
        if a >= n:
            break
        b = a + 1
        if b < n and (hk[b] < hk[a] or (hk[b] == hk[a] and hv[b] < hv[a])):
            a = b
        if hk[i] < hk[a] or (hk[i] == hk[a] and hv[i] <= hv[a]):
            break
        hk[a], hk[i] = hk[i], hk[a]
        hv[a], hv[i] = hv[i], hv[a]
        i = a
    return n


@njit(nogil=True)
def _box_gap(x0, x1, y0, y1, y, lo, hi, s, t):
    """A lower bound of how far the box x0..x1, y0..y1 (an edge's) is from the stretches lo[s:t] / hi[s:t] (sorted,
    apart) of the line at y: the gap between their boxes."""
    gy = max(0.0, max(y0 - y, y - y1))
    a, b = s, t  # (the last stretch starting at or before x1)
    while a < b:
        mid = (a + b) // 2
        if lo[mid] <= x1:
            a = mid + 1
        else:
            b = mid
    j = a - 1
    if j >= s and hi[j] > x0:
        gx = 0.0
    else:
        gx = np.inf
        if j >= s:
            gx = x0 - hi[j]
        if j + 1 < t:
            gx = min(gx, lo[j + 1] - x1)
    return math.sqrt(gx * gx + gy * gy)


@njit(nogil=True)
def _band_key(q, per, ax, ay, bx, by, length, ex0, ex1, ey0, ey1, ys, shift, lkey, in_off, in_lo, in_hi, rs, ppq,
              rmax, out, no):
    """band_all for key q (its lines q * per ..): every step's rows into out (grown) -> (out, count)."""
    ne = len(ax)
    m = len(rs)
    cap = ne + 1
    for j in range(per):
        g = q * per + j
        cap = max(cap, in_off[g + 1] - in_off[g] + ne + 1)
    klo = np.empty((per, cap))
    khi = np.empty((per, cap))
    kn = np.zeros(per, np.int64)
    hk = np.empty((per, ne + 1))
    hv = np.empty((per, ne + 1), np.int64)
    hn = np.zeros(per, np.int64)
    act = np.empty(ne + 1, np.int64)
    act_l = np.empty(ne + 1)
    blo = np.empty(ne + 1)
    bhi = np.empty(ne + 1)
    nlo = np.empty(ne + 1)
    nhi = np.empty(ne + 1)
    tlo = np.empty(per * cap)
    thi = np.empty(per * cap)
    wlo = np.empty(cap)
    whi = np.empty(cap)
    for j in range(per):
        g = q * per + j
        s, t = in_off[g], in_off[g + 1]
        for x in range(s, t):
            klo[j, x - s], khi[j, x - s] = in_lo[x], in_hi[x]
        kn[j] = t - s
        if t > s:
            for e in range(ne):
                gap = _box_gap(ex0[e], ex1[e], ey0[e], ey1[e], ys[g], in_lo, in_hi, s, t)
                if gap < rmax:
                    hn[j] = _fh_push(hk[j], hv[j], hn[j], gap, e)
    for i in range(m):
        r = rs[i]
        rm = r * (1 + 1e-9) + 1e-9
        nt = 0
        for j in range(per):
            n = kn[j]
            if n == 0:
                continue
            g = q * per + j
            y = ys[g]
            na = 0
            while hn[j] > 0 and hk[j, 0] < rm:
                hn[j] = _fh_pop(hk[j], hv[j], hn[j])
                e = hv[j, hn[j]]
                gap = _box_gap(ex0[e], ex1[e], ey0[e], ey1[e], y, klo[j], khi[j], 0, n)
                if gap < rm:
                    act[na], act_l[na] = e, gap
                    na += 1
                else:  # (can't reach what's kept yet: looked at again once r gets that far)
                    hn[j] = _fh_push(hk[j], hv[j], hn[j], gap, e)
            nb = 0
            for x in range(na):
                e = act[x]
                lo, hi = _band_at(ax[e], ay[e], bx[e], by[e], length[e], y, r)
                if hi > lo:
                    blo[nb], bhi[nb] = lo, hi
                    nb += 1
                hn[j] = _fh_push(hk[j], hv[j], hn[j], act_l[x], e)
            nn = 0
            if nb:  # (joined like band_rows)
                o = np.argsort(blo[:nb], kind="mergesort")
                reach = -np.inf
                for x in o:
                    a, b = blo[x], bhi[x]
                    if a > reach:
                        nlo[nn], nhi[nn] = a, b
                        nn += 1
                        reach = b
                    elif b > reach:
                        nhi[nn - 1] = b
                        reach = b
            if n + nn > cap:  # (more pieces than room: rare, room doubled)
                cap2 = 2 * (n + nn)
                k2, h2, t2, u2 = np.empty((per, cap2)), np.empty((per, cap2)), np.empty(per * cap2), np.empty(per * cap2)
                k2[:, :cap], h2[:, :cap], t2[:nt], u2[:nt] = klo, khi, tlo[:nt], thi[:nt]
                klo, khi, tlo, thi, wlo, whi, cap = k2, h2, t2, u2, np.empty(cap2), np.empty(cap2), cap2
            w = 0  # (shrink.minus: what's kept with the bands taken out)
            k = 0
            for x in range(n):
                a, b = klo[j, x], khi[j, x]
                while k < nn and nhi[k] <= a:
                    k += 1
                for z in range(k, nn):
                    c, d = nlo[z], nhi[z]
                    if c >= b:
                        break
                    if d <= a:
                        continue
                    if c > a:
                        wlo[w], whi[w] = a, c
                        w += 1
                    a = max(a, d)
                    if a >= b:
                        break
                if a < b:
                    wlo[w], whi[w] = a, b
                    w += 1
            for x in range(w):
                klo[j, x], khi[j, x] = wlo[x], whi[x]
                tlo[nt], thi[nt] = wlo[x] - shift[g], whi[x] - shift[g]
                nt += 1
            kn[j] = w
        made = 0
        if nt:
            o = np.argsort(tlo[:nt], kind="mergesort")
            ca, cb = tlo[o[0]], thi[o[0]]
            for s in range(1, nt + 1):
                if s < nt and tlo[o[s]] <= cb:
                    cb = max(cb, thi[o[s]])
                    continue
                a = math.floor(ca * ppq + 0.5)
                b = math.floor(cb * ppq + 0.5)
                if b > a:
                    if no == out.shape[1]:
                        bigger = np.empty((4, 2 * no + 64), np.int64)
                        bigger[:, :no] = out[:, :no]
                        out = bigger
                    out[0, no], out[1, no], out[2, no], out[3, no] = a, b, lkey[q * per], i
                    no += 1
                    made += 1
                if s < nt:
                    ca, cb = tlo[o[s]], thi[o[s]]
        if made == 0:  # (a key with no notes is left out of the steps after it)
            break
    return out, no


@njit(nogil=True)
def band_all(ax, ay, bx, by, length, ys, shift, lkey, in_off, in_lo, in_hi, rs, ppq, per):
    """nested.band_steps' steps after the first deeper one (shrink.inner_rows with its memo, step after step: the
    same rows): edges (ax, ay, bx, by, length) in the view; lines ys (per lines a key, keys rising: lkey; shift =
    each line's view slant back in beats), each line's inside (in_off / in_lo / in_hi); rs = the steps' depths
    (rising, > 0). A line keeps what's left after each step's bands; an edge's band is only worked out once its box
    comes within r of what the line still keeps (a heap of edges by that gap: bands that can't reach it change
    nothing). A key's lines moved back, merged, rounded to ticks; a key with no notes leaves the steps after.
    -> (start, end, key, step i) rows, key by key."""
    ne = len(ax)
    ex0 = np.empty(ne)
    ex1 = np.empty(ne)
    ey0 = np.empty(ne)
    ey1 = np.empty(ne)
    for e in range(ne):
        ex0[e], ex1[e] = min(ax[e], bx[e]), max(ax[e], bx[e])
        ey0[e], ey1[e] = min(ay[e], by[e]), max(ay[e], by[e])
    out = np.empty((4, 64), np.int64)
    no = int(0)
    if len(rs):
        rmax = rs[len(rs) - 1] * (1 + 1e-9) + 1e-9
        for q in range(len(ys) // per):
            out, no = _band_key(q, per, ax, ay, bx, by, length, ex0, ex1, ey0, ey1, ys, shift, lkey, in_off, in_lo,
                                in_hi, rs, ppq, rmax, out, no)
    return out[0, :no].copy(), out[1, :no].copy(), out[2, :no].copy(), out[3, :no].copy()


@njit(nogil=True)
def band_rows(ax, ay, bx, by, length, ys, first, n, r, row_out, lo_out, hi_out):
    """shrink.near_rows after its line ranges (edge e reaches lines first[e] .. first[e] + n[e] - 1; length =
    np.hypot of its sides): every edge's band across every line it reaches, a line's stretches sorted and joined
    (touching ones too) -> how many, line by line in row_out / lo_out / hi_out (room: n.sum())."""
    nl = len(ys)
    count = np.zeros(nl + 1, np.int64)
    for e in range(len(ax)):
        for row in range(first[e], first[e] + n[e]):
            count[row + 1] += 1
    for i in range(nl):
        count[i + 1] += count[i]
    at = count[:nl].copy()
    blo, bhi = np.empty(count[nl]), np.empty(count[nl])
    for e in range(len(ax)):
        for row in range(first[e], first[e] + n[e]):
            lo, hi = _band_at(ax[e], ay[e], bx[e], by[e], length[e], ys[row], r)
            if hi > lo:
                blo[at[row]], bhi[at[row]] = lo, hi
                at[row] += 1
    m = 0
    for row in range(nl):
        s, t = count[row], at[row]
        if t == s:
            continue
        order = np.argsort(blo[s:t])
        reach = -np.inf
        for j in order:
            a, b = blo[s + j], bhi[s + j]
            if a > reach:
                row_out[m], lo_out[m], hi_out[m] = row, a, b
                m += 1
                reach = b
            elif b > reach:
                hi_out[m - 1] = b
                reach = b
    return m


@njit(nogil=True)
def field_dist(ax, ay, bx, by, xs, ys, reach, block, dist):
    """shrink.field's distances: on the grid xs x ys, a block of block x block spots at a time, the distance to the
    nearest of the edges whose box comes within reach of the block's (none: dist kept), at most 2 x reach. The same
    sums in the same order."""
    ne = len(ax)
    near = np.empty(ne, np.int64)
    for j0 in range(0, len(ys), block):
        j1 = min(j0 + block, len(ys))
        for i0 in range(0, len(xs), block):
            i1 = min(i0 + block, len(xs))
            k = 0
            for e in range(ne):
                if (max(ay[e], by[e]) >= ys[j0] - reach and min(ay[e], by[e]) <= ys[j1 - 1] + reach
                        and max(ax[e], bx[e]) >= xs[i0] - reach and min(ax[e], bx[e]) <= xs[i1 - 1] + reach):
                    near[k] = e
                    k += 1
            if k == 0:
                continue
            for j in range(j0, j1):
                py = ys[j]
                for i in range(i0, i1):
                    px = xs[i]
                    best = np.inf
                    for q in range(k):
                        e = near[q]
                        dx, dy = bx[e] - ax[e], by[e] - ay[e]
                        t = ((px - ax[e]) * dx + (py - ay[e]) * dy) / max(dx * dx + dy * dy, 1e-18)
                        t = min(max(t, 0.0), 1.0)
                        u, v = px - ax[e] - t * dx, py - ay[e] - t * dy
                        d2 = u * u + v * v
                        if d2 < best:
                            best = d2
                    dist[j, i] = min(math.sqrt(best), 2.0 * reach)

@njit(nogil=True)
def blend_heat(nodes, dl, mu, wsc, wec, mode_at, run_m, run_p, width, j, r, xs, j0, q, cx, out):
    """notes/blend_rows.heat_at: Nested Blend's heat at spots. Spot i lies in piece j[i] (between nodes j and j + 1)
    on row r[i], in a run of run_m modes (place run_p, first mode mode_at); its heat = the sum over the run's modes
    of q_k (WS w_s + WE w_e), plus the point source's part in piece j0. mu, wsc, wec, mode_at, run_m, run_p: pieces x
    width, row by row. The same sums in the same order."""
    for i in range(len(xs)):
        jj, rr = j[i], r[i]
        at = jj * width + rr
        m, p, first = run_m[at], run_p[at], mode_at[at]
        t, d = xs[i] - nodes[jj], dl[jj]
        u, src = 0.0, 0.0
        for k in range(m):
            qk = math.sqrt(2.0 / m) * math.sin(math.pi * ((p + 0.5) * (k + 1)) / m)
            if k == m - 1:
                qk *= math.sqrt(0.5)
            c = jj * width + first + k
            mk = mu[c]
            em = -math.expm1(-2.0 * mk * d)
            ws = (math.exp(-mk * t) - math.exp(-mk * (2.0 * d - t))) / em
            we = (math.exp(-mk * (d - t)) - math.exp(-mk * (d + t))) / em
            u += qk * (wsc[c] * ws + wec[c] * we)
            if jj == j0:
                src += qk * (q[first + k] * math.exp(-mk * abs(xs[i] - cx)) / (2.0 * mk))
        out[i] = u + src
    return 0


@njit(nogil=True)
def _domino_safe1(x):
    """tempo.domino_safe of one value (the same float32 rounding)."""
    bpm = np.float64(np.float32(6e7 / max(x, 1)))
    return np.int64(np.trunc(6e7 / bpm)) == x


@njit(nogil=True)
def _safe1n(u):
    """tempo._safe1: Domino-safe and in 1..0xFFFFFF."""
    return 1 <= u <= 0xFFFFFF and _domino_safe1(u)


@njit(nogil=True)
def _nearest1n(x, reach):
    """tempo._nearest1 (x already in 1..0xFFFFFF): u, then u + s k, u - s k for k = 1, 2... (s = x's side)."""
    u = np.int64(np.rint(x))
    if _safe1n(u):
        return u
    s = 1 if x >= u else -1
    for k in range(1, reach):
        if _safe1n(u + s * k):
            return u + s * k
        if _safe1n(u - s * k):
            return u - s * k
    return u


@njit(nogil=True)
def _pw_sum(v, lo, n):
    """NumPy's float64 sum of v[lo:lo + n] (pairwise, blocks of 8: the very same additions as np.sum, which starts
    from 0.0 + this; dev/scratch/pairwise_check.py). Halves added up with a list of its own, not by calling itself
    (kept from its compiled days: a saved compiled copy of a function calling itself crashed on loading)."""
    if n <= 128:
        return _pw_leaf(v, lo, n)
    los = np.empty(64, np.int64)
    ns = np.empty(64, np.int64)
    stage = np.zeros(64, np.int64)
    sums = np.empty(64, np.float64)
    top, ns_top = 0, 0
    los[0], ns[0] = lo, n
    while top >= 0:
        a, m = los[top], ns[top]
        if m <= 128:
            sums[ns_top] = _pw_leaf(v, a, m)
            ns_top += 1
            top -= 1
            continue
        half = m // 2
        half -= half % 8
        if stage[top] == 0:
            stage[top] = 1
            top += 1
            los[top], ns[top], stage[top] = a, half, 0
        elif stage[top] == 1:
            stage[top] = 2
            top += 1
            los[top], ns[top], stage[top] = a + half, m - half, 0
        else:
            ns_top -= 1
            sums[ns_top - 1] = sums[ns_top - 1] + sums[ns_top]
            top -= 1
    return sums[0]


@njit(nogil=True)
def _pw_leaf(v, lo, n):
    """_pw_sum of 128 values or fewer."""
    if n < 8:
        res = 0.0
        for i in range(n):
            res += v[lo + i]
        return res
    r0, r1, r2, r3 = v[lo], v[lo + 1], v[lo + 2], v[lo + 3]
    r4, r5, r6, r7 = v[lo + 4], v[lo + 5], v[lo + 6], v[lo + 7]
    i = 8
    while i < n - (n % 8):
        r0 += v[lo + i]
        r1 += v[lo + i + 1]
        r2 += v[lo + i + 2]
        r3 += v[lo + i + 3]
        r4 += v[lo + i + 4]
        r5 += v[lo + i + 5]
        r6 += v[lo + i + 6]
        r7 += v[lo + i + 7]
        i += 8
    res = ((r0 + r1) + (r2 + r3)) + ((r4 + r5) + (r6 + r7))
    while i < n:
        res += v[lo + i]
        i += 1
    return res


@njit(nogil=True)
def _side_next(u, way):
    """tempo._near_pair's side(): the first safe value from u going way within 64 steps, or -1 (LookupError)."""
    for _ in range(64):
        if _safe1n(u):
            return u
        u += way
    return -1


@njit(nogil=True)
def _near_pair_n(n, target, reach):
    """tempo._near_pair: (0, a, ticks of a, b) found / (1, ...) None / (2, ...) _FAR. Every pair tried once; the
    nearest by (nearness, down place, up place), the same pick in any order."""
    q = target / n
    downs = np.empty(reach, np.int64)
    ups = np.empty(reach, np.int64)
    v = _side_next(np.int64(math.floor(q)), -1)
    if v < 0:
        return 2, 0, 0, 0
    downs[0], nd, cur_d = v, 1, v - 1
    v = _side_next(np.int64(math.ceil(q)), 1)
    if v < 0:
        return 2, 0, 0, 0
    ups[0], nu, cur_u = v, 1, v + 1
    found, b_far, b_ia, b_ib, b_a, b_b, b_k = False, 0.0, 0, 0, 0, 0, 0
    ed, eu = 0, 0  # (pairs ia < ed, ib < eu tried already)
    while True:
        for ia in range(nd):
            for ib in range(nu):
                if ia < ed and ib < eu:
                    continue
                av, bv = downs[ia], ups[ib]
                if bv == av:
                    continue
                gap = bv - av
                num = n * bv - target
                k = num // gap
                if num % gap != 0 or not 0 <= k <= n:
                    continue
                far = (q - np.float64(av)) + (np.float64(bv) - q)
                if (not found or far < b_far or (far == b_far and (ia < b_ia or (ia == b_ia and ib < b_ib)))):
                    found, b_far, b_ia, b_ib, b_a, b_b, b_k = True, far, ia, ib, av, bv, k
        ed, eu = nd, nu
        limit = np.inf if not found else b_far + 1e-6
        grow_d = nd < reach and ups[0] - (downs[nd - 1] - 1) <= limit
        grow_u = nu < reach and (ups[nu - 1] + 1) - downs[0] <= limit
        if not grow_d and not grow_u:
            break
        if grow_d:
            v = _side_next(cur_d, -1)
            if v < 0:
                return 2, 0, 0, 0
            downs[nd], cur_d = v, v - 1
            nd += 1
        if grow_u:
            v = _side_next(cur_u, 1)
            if v < 0:
                return 2, 0, 0, 0
            ups[nu], cur_u = v, v + 1
            nu += 1
    if not found:
        return (1 if nd >= reach and nu >= reach else 2), 0, 0, 0
    return 0, b_a, b_k, b_b


@njit(nogil=True)
def _next1n(u, way, reach):
    """tempo._next1: the first safe value u + way k, k = 1 .. reach - 1 (u when none)."""
    for k in range(1, reach):
        if _safe1n(u + way * k):
            return u + way * k
    return u


@njit(nogil=True)
def _next_small_n(u, way, reach):
    """tempo._next_small / _next_by_bpm: walked by the BPMs a file can store."""
    c = u + way
    while 1 <= c <= 0xFFFFFF and (c - u) * way < reach:
        v = np.int64(np.trunc(6e7 / np.float64(np.float32(6e7 / c))))
        if v == c:
            return c
        c = v if (v - c) * way > 0 else c + way
    return u


@njit(nogil=True)
def _next_safe_n(body, nb, way, reach, out):
    """tempo.next_safe of body[:nb] into out (its three ways by length, as there)."""
    if nb == 1:
        out[0] = _next1n(body[0], way, reach)
        return
    for i in range(nb):
        u = body[i]
        if nb <= 32:
            out[i] = _next_small_n(u, way, reach)
            continue
        got = -1
        for k in range(1, 9):
            c = u + way * k
            if _safe1n(c):
                got = c
                break
        out[i] = got if got != -1 else _next_small_n(u, way, reach)


@njit(nogil=True)
def _safe_side_n(start, way, reach, safe_reach, out):
    """tempo._safe_side: up to reach safe values from start (included) going way into out; how many."""
    c, u = 0, start - way
    while c < reach:
        found = 0
        last = u
        for k in range(1, 513):  # (a window of 512 candidates)
            x = u + way * k
            if 1 <= x <= 0xFFFFFF and _domino_safe1(x):
                found += 1
                if c < reach:
                    out[c] = x
                    c += 1
                    last = x
        if found == 0:
            nxt = _next1n(u, way, safe_reach)
            if nxt == u:
                break
            out[c] = nxt
            c += 1
            u = nxt
            continue
        u = last
    return c


@njit(nogil=True)
def _full_pair_n(n, target, reach, safe_reach):
    """tempo._flat_pair_search's full search (safe values far apart): (0, a, ticks of a, b) / (1, ...) None."""
    q = target / n
    downs = np.empty(reach, np.int64)
    ups = np.empty(reach, np.int64)
    nd = _safe_side_n(np.int64(math.floor(q)), int(-1), reach, safe_reach, downs)
    nu = _safe_side_n(np.int64(math.ceil(q)), int(1), reach, safe_reach, ups)
    if nd == 0 or nu == 0:
        return 1, 0, 0, 0
    for ia in range(nd):  # (a pair of one value adding up exactly: the first, a then b)
        for ib in range(nu):
            if ups[ib] == downs[ia] and downs[ia] * n == target:
                return 0, downs[ia], n, downs[ia]
    found, b_far, b_a, b_b, b_k = False, 0.0, 0, 0, 0
    for ia in range(nd):
        for ib in range(nu):
            av, bv = downs[ia], ups[ib]
            if bv == av:
                continue
            num = n * bv - target
            k = num // (bv - av)
            if num % (bv - av) != 0 or not 0 <= k <= n:
                continue
            far = (q - np.float64(av)) + (np.float64(bv) - q)
            if not found or far < b_far:  # (the first of the nearest)
                found, b_far, b_a, b_b, b_k = True, far, av, bv, k
    if not found:
        return 1, 0, 0, 0
    return 0, b_a, b_k, b_b


@njit(nogil=True)
def _flat_pair_n(n, target, reach, safe_reach):
    """tempo._flat_pair_search: (0, a, ticks of a, b) / (1, ...) None."""
    a0 = target // n
    r = target - a0 * n
    if r == 0 and _safe1n(a0):
        return 0, a0, n, a0
    if r != 0 and _safe1n(a0) and _safe1n(a0 + 1):
        return 0, a0, n * (a0 + 1) - target, a0 + 1
    code, pa, pk, pb = _near_pair_n(n, target, reach)
    if code != 2:
        return code, pa, pk, pb
    return _full_pair_n(n, target, reach, safe_reach)


@njit(nogil=True)
def _put_pair(out, n, a, ka, b):
    for i in range(n):
        out[i] = a if i < ka else b


@njit(nogil=True)
def _fit_exact_n(ideal, n, target, safe_reach, pair_reach, out):
    """tempo._fit_exact of ideal[:n] (left as it is) into out[:n]: 0 = made, 1 = None."""
    top = 0xFFFFFF
    if n == 0 or not n <= target <= n * top:
        return 1
    lo, hi = np.inf, -np.inf
    for i in range(n):
        lo, hi = min(lo, ideal[i]), max(hi, ideal[i])
    if hi - lo < 1:
        code, pa, pk, pb = _flat_pair_n(n, target, pair_reach, safe_reach)
        if code == 0:
            _put_pair(out, n, pa, pk, pb)
            return 0
    scale = target / (0.0 + _pw_sum(ideal, 0, n))
    want = np.empty(n, np.float64)
    for i in range(n):
        want[i] = ideal[i] * scale
        out[i] = _nearest1n(min(max(want[i], 1.0), np.float64(top)), safe_reach)
    nb = max(0, n - 2)  # (the last two are picked as a pair at the end)
    nxt = np.empty(max(nb, 1), np.int64)
    for _ in range(8):
        s = 0
        for i in range(nb):
            s += out[i]
        rest = target - s - np.int64(0.0 + _pw_sum(want, nb, n - nb))
        way = 1 if rest > 0 else -1
        _next_safe_n(out, nb, way, safe_reach, nxt)
        used, took = 0, 0
        for i in range(nb):
            used += abs(nxt[i] - out[i])
            if used > abs(rest):
                break
            took += 1
        if took == 0:
            break
        for i in range(took):
            out[i] = nxt[i]
    s = 0
    for i in range(nb):
        s += out[i]
    rest = target - s
    if n == 1:
        out[0] = rest
        return 0 if 1 <= rest <= top and _domino_safe1(rest) else 1
    a0 = np.int64(np.rint(rest / 2))
    for k in range(safe_reach):
        for a in (a0 - k, a0 + k):
            b = rest - a
            if _safe1n(a) and _safe1n(b):
                out[n - 2], out[n - 1] = a, b
                return 0
    return 1


@njit(nogil=True)
def _fit_blocks_n(drawn, a, n0, n1, kj, target, every, safe_reach, pair_reach, out):
    """tempo._fit_blocks on file_plan's curved gap (ideal = the drawn tempo at kj even steps): 0 = out[:kj] made, 1 =
    None."""
    n = kj
    top = 0xFFFFFF
    ideal = np.empty(n, np.float64)
    lo, hi = np.inf, -np.inf
    for i in range(n):
        x = np.float64(drawn[n0 - a + (i * (n1 - n0)) // kj])
        ideal[i] = x
        lo, hi = min(lo, x), max(hi, x)
    if n <= every and every > 1:
        if n <= target <= n * top:
            code, pa, pk, pb = _flat_pair_n(n, target, pair_reach, safe_reach)
            if code == 0:
                _put_pair(out, n, pa, pk, pb)
                return 0
        return _fit_exact_n(ideal, n, target, safe_reach, pair_reach, out)
    if every <= 1 or hi - lo < 1:
        return _fit_exact_n(ideal, n, target, safe_reach, pair_reach, out)
    if not n <= target <= n * top:
        return 1
    nb = (n + every - 1) // every
    want = np.empty(nb, np.float64)
    for b in range(nb):
        ln = min(every, n - b * every)
        want[b] = ideal[b * every] * ln
    scale = target / (0.0 + _pw_sum(want, 0, nb))
    for b in range(nb):
        want[b] = want[b] * scale
    done, owed = 0, 0.0
    for b in range(nb - 1):
        x = (want[b] + owed) / every
        u = _nearest1n(min(max(x, 1.0), np.float64(top)), safe_reach)
        for i in range(b * every, b * every + every):
            out[i] = u
        owed += want[b] - u * every
        done += u * every
    last = n - (nb - 1) * every
    rest = target - done
    if not last <= rest <= last * top:
        return _fit_exact_n(ideal, n, target, safe_reach, pair_reach, out)
    tail = out[(nb - 1) * every:]
    code, pa, pk, pb = _flat_pair_n(last, rest, pair_reach, safe_reach)
    if code == 0:
        _put_pair(tail, last, pa, pk, pb)
        return 0
    if _fit_exact_n(np.full(last, rest / last), last, rest, safe_reach, pair_reach, tail) == 0:
        return 0
    return _fit_exact_n(ideal, n, target, safe_reach, pair_reach, out)


@njit(nogil=True)
def _least1(t, most):
    """tempo_file._least of one gap."""
    least = max(1, -(-t // most))
    if least == 1 and t >= 2 and not _domino_safe1(min(max(t, 1), most)):
        least = 2
    return least


@njit(nogil=True)
def gap_plan(j, last, a, n, total, k, drawn, pref, every, most, safe_reach, pair_reach, lens, vals, pos, got):
    """tempo_file.file_plan's loop over one Keep timing part's gaps from gap j: each gap's file tempo as runs into
    lens / vals from pos (each gap its own runs), k[j] changed where its pair needs a tick more or less, as that
    loop does. last = the value the gap before ended on (-1 = none). -> (number of gaps, last, pos); a smaller
    gap number = stopped there: lens / vals have no room for its most runs (2 for its pair, else kj + 10; the
    caller keeps the runs, makes room and goes on from there)."""
    g = len(k)
    while j < g:
        n0, n1 = n[j], n[j + 1]
        kj, tj = k[j], total[j]
        curved = kj > every and pref[n1 - a - 1] - pref[n0 - a] > 0
        least = _least1(tj, most)
        kk = max(kj, 1)
        qa = tj // kk
        exact = tj % kk == 0
        qb = qa if exact else qa + 1
        qka = kj if exact else kj * qb - tj
        quick = (not curved and kj >= 1 and qa >= 1 and qb <= most and least <= kj and kj <= tj
                 and _domino_safe1(min(max(qa, 1), most)) and _domino_safe1(min(max(qb, 1), most)))
        if pos + (2 if quick else kj + 10) > len(lens):  # (no room for this gap's most runs: the caller makes room;
            return j, last, pos  # kj for every gap made lists of billions, hunt 2026-11-26)
        if quick:
            if 0 < qka < kj and last != -1 and qa != last and qb == last:
                lens[pos], vals[pos] = kj - qka, qb
                lens[pos + 1], vals[pos + 1] = qka, qa
                pos += 2
                last = qa
            else:
                if qka > 0:
                    lens[pos], vals[pos] = qka, qa
                    pos += 1
                if kj - qka > 0:
                    lens[pos], vals[pos] = kj - qka, qb
                    pos += 1
                last = qb if qka < kj else qa
            j += 1
            continue
        have = False
        if curved:
            code = _fit_blocks_n(drawn, a, n0, n1, kj, tj, every, safe_reach, pair_reach, got)
            if code == 2:
                return j, last, pos
            have = code == 0
        if not have:
            for step in range(17):  # (kj, then kj + 1, kj - 1, kj + 2, kj - 2 ... kj - 8)
                c = kj if step == 0 else kj + ((step + 1) // 2) * (1 if step % 2 else -1)
                if least <= c <= tj:  # (file_plan's _Pairs.get: the pair, else _fit_exact of the flat tempo)
                    code, pa, pk, pb = _flat_pair_n(c, tj, pair_reach, safe_reach)
                    if code == 0:
                        _put_pair(got, c, pa, pk, pb)
                    elif _fit_exact_n(np.full(c, tj / c), c, tj, safe_reach, pair_reach, got) != 0:
                        continue
                    kj = c
                    k[j] = c
                    have = True
                    break
            if not have:  # (nothing near: the nearest values, not Domino-safe)
                q = tj // kj
                extra = tj - q * kj
                for i in range(kj):
                    got[i] = q + 1 if i < extra else q
            if last != -1 and got[0] != last and got[kj - 1] == last:  # (pairs only: a curve's steps never)
                got[:kj] = got[:kj][::-1].copy()
        start = 0
        for i in range(1, kj + 1):
            if i == kj or got[i] != got[i - 1]:
                lens[pos], vals[pos] = i - start, got[start]
                pos += 1
                start = i
        last = got[kj - 1]
        j += 1
    return j, last, pos


@njit(nogil=True)
def gap_ticks(a, e, ts, bs, drawn, was, u, most):
    """tempo_file.keep_gaps' work on one Keep timing part without loose ticks: the anchors n (a, e, the note ticks
    of ts inside, the bar lines of bs inside), each gap's time (d x u, or was's running total when it has one:
    len(was) > 0), its file ticks k (rounded on a running total, clipped like _least) and the anchors where two
    notes are under a tick apart. The same sums in the same order as the NumPy code."""
    i0 = np.searchsorted(ts, a)
    i1 = np.searchsorted(ts, e, side="right")
    b0 = np.searchsorted(bs, a, side="right")
    b1 = np.searchsorted(bs, e)
    # (a, then the note ticks and bar lines strictly inside merged (both sorted already), then e; repeats once)
    n = np.empty(2 + (i1 - i0) + max(0, b1 - b0), np.int64)
    n[0] = a
    c = 1
    i, j = i0, b0
    while i < i1 or j < b1:
        if j >= b1 or (i < i1 and ts[i] <= bs[j]):
            x = ts[i]
            i += 1
        else:
            x = bs[j]
            j += 1
        if a < x < e and x != n[c - 1]:
            n[c] = x
            c += 1
    n[c] = e
    c += 1
    n = n[:c]
    note = np.zeros(c, np.bool_)  # (an anchor that is a note tick: ts[i0:i1] holds them all, sorted)
    j = i0
    for i in range(c):
        while j < i1 and ts[j] < n[i]:
            j += 1
        note[i] = j < i1 and ts[j] == n[i]
    sums = np.empty(e - a + 1, np.float64)
    s = 0.0
    sums[0] = 0.0
    for i in range(e - a):
        s += np.float64(drawn[i])
        sums[i + 1] = s
    g = c - 1
    total = np.empty(g, np.int64)
    k = np.empty(g, np.int64)
    dense = np.empty(g, np.int64)
    nd = 0
    run, before = 0.0, 0.0
    own = len(was) > 0
    for i in range(g):
        x0, x1 = n[i] - a, n[i + 1] - a
        d = n[i + 1] - n[i]
        tot = was[x1] - was[x0] if own else d * u
        exact = tot / ((sums[x1] - sums[x0]) / d)
        if note[i] and note[i + 1] and exact < 1:
            dense[nd] = n[i]
            nd += 1
        run += exact
        r = np.rint(run)
        kk = np.int64(r - before)
        before = r
        least = max(1, -(-tot // most))
        if least == 1 and tot >= 2 and not _domino_safe1(min(max(tot, 1), most)):
            least = 2
        total[i] = tot
        k[i] = min(max(kk, least), tot)
    return n, total, k, dense[:nd]


@njit(nogil=True)
def area_spots(x, y, levels, start, off, lab, outside, edge, ex, ey, es, x0, y0, x1, y1, eps):
    """faces.Faces.area_at for every spot (x, y): the same halving over its slab's lines, and the same recount of
    every line of the slab for a spot right by one (worked out as _x does, so the very same numbers)."""
    out = np.empty(len(x), np.int64)
    nl = len(levels)
    for i in range(len(x)):
        xi, yi = x[i], y[i]
        a, b = 0, nl  # (searchsorted "right": how many levels are at or under y)
        while a < b:
            m = (a + b) >> 1
            if levels[m] <= yi:
                a = m + 1
            else:
                b = m
        s = a - 1
        if s < 0 or s >= nl - 1:
            out[i] = lab[outside]
            continue
        first, end = start[s], start[s + 1]
        lo, hi = first, end
        while lo < hi:
            mid = (lo + hi) >> 1
            if ex[mid] + es[mid] * (yi - ey[mid]) < xi:
                lo = mid + 1
            else:
                hi = mid
        margin = eps * (end - first + 1)
        near = False
        for side in (lo - 1, lo):
            if first <= side < end:
                e = edge[side]
                if abs(x0[e] + (x1[e] - x0[e]) * (yi - y0[e]) / (y1[e] - y0[e]) - xi) <= margin:
                    near = True
        if near:
            lo = first
            for j in range(first, end):
                e = edge[j]
                if x0[e] + (x1[e] - x0[e]) * (yi - y0[e]) / (y1[e] - y0[e]) < xi:
                    lo += 1
        out[i] = lab[off[s] + lo - first]
    return out


@njit(nogil=True)
def _face_x(x0, y0, x1, y1, e, y):
    return x0[e] + (x1[e] - x0[e]) * (y - y0[e]) / (y1[e] - y0[e])


@njit(nogil=True)
def _face_pairs(lv, x0, y0, x1, y1):
    """faces.Faces._pairs: every line with every slab it runs through, slab by slab, left to right (by the middle
    of its piece, then line number) -> line, slab, x at the slab's bottom, x at its top."""
    a, b = np.searchsorted(lv, y0), np.searchsorted(lv, y1)
    n = 0
    for i in range(len(a)):
        n += b[i] - a[i]
    e, sl = np.empty(n, np.int64), np.empty(n, np.int64)
    xb, xt, mid = np.empty(n), np.empty(n), np.empty(n)
    j = 0
    for i in range(len(a)):  # (line by line, as _runs: ties keep line order)
        for s in range(a[i], b[i]):
            e[j], sl[j] = i, s
            xb[j] = _face_x(x0, y0, x1, y1, i, lv[s])
            xt[j] = _face_x(x0, y0, x1, y1, i, lv[s + 1])
            mid[j] = (xb[j] + xt[j]) / 2
            j += 1
    o = np.argsort(mid, kind="mergesort")
    o = o[np.argsort(sl[o], kind="mergesort")]
    return e[o], sl[o], xb[o], xt[o]


@njit(nogil=True)
def _face_root(head, i):
    while head[i] != i:
        head[i] = head[head[i]]
        i = head[i]
    return i


@njit(nogil=True)
def face_build(x0, y0, x1, y1, levels, hy, hx0, hx1, eps):
    """faces.Faces' whole build: sloped lines (0 = the lower end), the first levels (every end's height), level
    lines (height, left, right), eps -> (levels, line + slab of every piece of line slab by slab, each piece's
    area (its group's smallest), each one's depth). The same as the NumPy code: the crossing rounds alike to the
    last digit; the joins don't depend on order (which spots are left of a gap, groups, fewest lines crossed)."""
    lv = levels
    e, sl, xb, xt = _face_pairs(lv, x0, y0, x1, y1)
    ns = len(lv) - 1
    start = np.zeros(ns + 1, np.int64)
    for i in range(len(sl)):
        start[sl[i] + 1] += 1
    for s in range(ns):
        start[s + 1] += start[s]
    for _ in range(500):  # lines crossing inside a slab: a level there too, until none do
        ys = np.empty(len(e), np.float64)
        m = 0
        bad = False
        for i in range(len(e) - 1):
            if sl[i] != sl[i + 1]:
                continue
            db, dt = xb[i] - xb[i + 1], xt[i] - xt[i + 1]
            if db > eps or dt > eps:
                bad = True
                if db - dt != 0.0:  # (parallel: no crossing; NumPy's inf / nan left out the same)
                    t = db / (db - dt)
                    if 0.0 < t < 1.0:
                        s = sl[i]
                        ys[m] = lv[s] + t * (lv[s + 1] - lv[s])
                        m += 1
        if not bad:
            break
        new = np.unique(np.concatenate((lv, ys[:m])))
        if len(new) == len(lv):
            break
        # (faces.Faces._split: only the slabs that got cut worked out anew, each new slab by its pieces' middles,
        # ties by line number; the rest keep their lines)
        a, b = np.searchsorted(new, lv[:-1]), np.searchsorted(new, lv[1:])
        total = 0
        for s in range(ns):
            total += (start[s + 1] - start[s]) * (b[s] - a[s])
        ne, nsl, nb, nt = np.empty(total, np.int64), np.empty(total, np.int64), np.empty(total), np.empty(total)
        j = 0
        for s in range(ns):
            c0, c1 = start[s], start[s + 1]
            if b[s] - a[s] == 1:
                for q in range(c0, c1):
                    ne[j], nsl[j], nb[j], nt[j] = e[q], a[s], xb[q], xt[q]
                    j += 1
                continue
            seg = e[c0:c1].copy()
            seg = seg[np.argsort(seg, kind="mergesort")]
            pb, pt, mid = np.empty(len(seg)), np.empty(len(seg)), np.empty(len(seg))
            for k in range(a[s], b[s]):
                for q in range(len(seg)):
                    pb[q] = _face_x(x0, y0, x1, y1, seg[q], new[k])
                    pt[q] = _face_x(x0, y0, x1, y1, seg[q], new[k + 1])
                    mid[q] = (pb[q] + pt[q]) / 2
                o = np.argsort(mid, kind="mergesort")
                for q in range(len(seg)):
                    ne[j], nsl[j], nb[j], nt[j] = seg[o[q]], k, pb[o[q]], pt[o[q]]
                    j += 1
        lv, e, sl, xb, xt = new, ne, nsl, nb, nt
        ns = len(lv) - 1
        start = np.zeros(ns + 1, np.int64)
        for i in range(len(sl)):
            start[sl[i] + 1] += 1
        for s in range(ns):
            start[s + 1] += start[s]
    nl = len(lv)
    count = np.empty(ns, np.int64)
    off = np.zeros(ns + 1, np.int64)
    for s in range(ns):
        count[s] = start[s + 1] - start[s]
        off[s + 1] = off[s] + count[s] + 1
    out = off[ns]
    n = out + 1
    head = np.arange(n)
    # depth steps: pieces side by side (one line apart) + across a level line (as many lines as cover there)
    da = np.empty(len(e) + 2 * len(e) + len(hy) * 2 + 2 * nl, np.int64)
    db_ = np.empty(len(da), np.int64)
    dw = np.empty(len(da), np.int64)
    nd = 0
    for s in range(ns):  # (each slab's leftmost and rightmost piece: outside)
        for p in (off[s], off[s] + count[s]):
            ra, rb = _face_root(head, p), _face_root(head, out)
            if ra != rb:
                head[max(ra, rb)] = min(ra, rb)
        for r in range(count[s]):
            da[nd], db_[nd], dw[nd] = off[s] + r, off[s] + r + 1, 1
            nd += 1
    # where the slabs meet: each level's spots (tops of the slab below, bottoms of the slab above, level lines' ends)
    hk = np.searchsorted(lv, hy)
    ho = np.argsort(hk, kind="mergesort")
    hfirst = np.searchsorted(hk[ho], np.arange(nl + 1))
    for k in range(nl):
        nb = count[k - 1] if k > 0 else 0
        na = count[k] if k < ns else 0
        nh = hfirst[k + 1] - hfirst[k]
        tot = nb + na + 2 * nh
        if tot < 2:
            continue
        xs = np.empty(tot)
        kind = np.empty(tot, np.int64)
        j = 0
        if k > 0:
            for q in range(start[k - 1], start[k]):
                xs[j], kind[j] = xt[q], 0
                j += 1
        if k < ns:
            for q in range(start[k], start[k + 1]):
                xs[j], kind[j] = xb[q], 1
                j += 1
        for q in range(hfirst[k], hfirst[k + 1]):
            xs[j], kind[j] = hx0[ho[q]], 2
            xs[j + 1], kind[j + 1] = hx1[ho[q]], 3
            j += 2
        o = np.argsort(xs, kind="mergesort")
        below = above = cover = 0
        for i in range(tot - 1):
            c = kind[o[i]]
            if c == 0:
                below += 1
            elif c == 1:
                above += 1
            elif c == 2:
                cover += 1
            else:
                cover -= 1
            if xs[o[i + 1]] - xs[o[i]] > eps:
                pb = off[k - 1] + below if k > 0 else out
                pa = off[k] + above if k < ns else out
                if cover == 0:
                    ra, rb = _face_root(head, pb), _face_root(head, pa)
                    if ra != rb:
                        head[max(ra, rb)] = min(ra, rb)
                elif cover > 0:
                    if nd == len(da):  # (more room)
                        da = np.concatenate((da, np.empty(len(da), np.int64)))
                        db_ = np.concatenate((db_, np.empty(len(db_), np.int64)))
                        dw = np.concatenate((dw, np.empty(len(dw), np.int64)))
                    da[nd], db_[nd], dw[nd] = pb, pa, cover
                    nd += 1
    lab = np.empty(n, np.int64)
    for i in range(n):
        lab[i] = _face_root(head, i)
    # fewest lines to cross from outside: shortest paths over the depth steps (between groups)
    deg = np.zeros(n + 1, np.int64)
    for i in range(nd):
        a, b = lab[da[i]], lab[db_[i]]
        if a != b:
            deg[a + 1] += 1
            deg[b + 1] += 1
    for i in range(n):
        deg[i + 1] += deg[i]
    to, wt, fill = np.empty(deg[n], np.int64), np.empty(deg[n], np.int64), deg[:n].copy()
    for i in range(nd):
        a, b = lab[da[i]], lab[db_[i]]
        if a != b:
            to[fill[a]], wt[fill[a]] = b, dw[i]
            fill[a] += 1
            to[fill[b]], wt[fill[b]] = a, dw[i]
            fill[b] += 1
    depth = np.full(n, 2305843009213693951, np.int64)  # (np.iinfo(np.int64).max // 4, as faces.py)
    depth[lab[out]] = 0
    queue = np.empty(n, np.int64)  # (a ring of groups to look at again: each in it at most once at a time)
    inq = np.zeros(n, np.bool_)
    qh, qn = 0, 1
    queue[0] = lab[out]
    inq[lab[out]] = True
    while qn:
        a = queue[qh]
        qh = qh + 1 if qh + 1 < n else 0
        qn -= 1
        inq[a] = False
        for j in range(deg[a], deg[a + 1]):
            b = to[j]
            if depth[a] + wt[j] < depth[b]:
                depth[b] = depth[a] + wt[j]
                if not inq[b]:
                    queue[(qh + qn) % n] = b
                    qn += 1
                    inq[b] = True
    for i in range(n):
        if depth[i] > n * 4:  # (cut off from everything: shouldn't happen)
            depth[i] = 0
    return lv, e, sl, lab, depth


# (Load MIDI: midi_scan's own functions, under the names the library's loops have)
midi_walk = njit(nogil=True)(midi_scan.walk)
midi_rewrite = njit(nogil=True)(midi_scan.rewrite)
midi_note_ticks = njit(nogil=True)(midi_scan.note_ticks)
midi_busy_hits = njit(nogil=True)(midi_scan.busy_hits)
midi_gather = njit(nogil=True)(midi_scan.gather)
midi_index = njit(nogil=True)(_index.index)
midi_close = njit(nogil=True)(_index.close)
midi_grid = njit(nogil=True)(_index.grid)
midi_halve = njit(nogil=True)(_index.halve)
midi_cover = njit(nogil=True)(_index.cover)
midi_merge_loud = njit(nogil=True)(_index.merge_loud)


@njit(nogil=True)
def midi_cover_many(faint, klo, khi, starts, ends, e0s, e1s, cp_tick, cp_run, limits, lasts, buf, pos, eq, ec, ev,
                    skip, t1, ax, bx, W, k_lo, normal, behind, tab, nx, filled, marks, sq, sa, sb, sv, cnt_q, first_q,
                    vel_q, st, covered, bd):
    """roll_loaded.TrackReader.read for many small tracks in one go (roll_loaded.read_small: everything per track
    worked out before, their bytes end to end in buf from pos), in the same order with the same covered check
    (exact_tab). Returns how many tracks went into covered (read later, read_covered)."""
    nk = tab.shape[0]
    nc = 0
    for i in range(len(starts)):
        a = max(klo[i], k_lo) - k_lo
        b = min(khi[i], k_lo + nk - 1) - k_lo + 1
        full = True
        for r in range(a, b):
            if filled[r] < W:
                full = False
                break
        if full:
            covered[nc] = i
            nc += 1
            continue
        tick0 = cp_tick[i]
        for e in range(e0s[i], e1s[i]):
            q = np.int64(eq[e])
            cnt_q[q] = ec[e]
            first_q[q] = tick0
            vel_q[q] = ev[e]
        size = ends[i] - starts[i]
        b8 = buf[pos[i]:pos[i] + size]
        st[:] = 0
        st[_index.C_TICK] = tick0
        st[_index.C_RUN] = cp_run[i]
        colour = behind if faint[i] else normal
        p = midi_cover(b8, int(0), size, starts[i], skip, st, cnt_q, first_q, vel_q, t1, int(-1), ax, bx, W, k_lo,
                       colour, tab, nx, filled, marks, sq, sa, sb, sv, bd)
        close = t1 + 1 if st[_index.C_STOP] == 1 or ends[i] < limits[i] else max(st[_index.C_TICK], lasts[i])
        midi_cover(b8, p, p, starts[i], skip, st, cnt_q, first_q, vel_q, t1, close, ax, bx, W, k_lo, colour, tab, nx,
                   filled, marks, sq, sa, sb, sv, bd)
    return nc
play_read = njit(nogil=True)(midi_play.read)
play_order = njit(nogil=True)(midi_play.order)
play_order_count = njit(nogil=True)(midi_play.order_count)
play_order_place = njit(nogil=True)(midi_play.order_place)
play_hist = njit(nogil=True)(midi_play.hist)
play_emit = njit(nogil=True)(midi_play.emit)
play_programs = njit(nogil=True)(midi_play.programs)
play_stamp = njit(nogil=True)(midi_play.stamp)
play_condense = njit(nogil=True)(midi_play.condense)
play_condense_times = njit(nogil=True)(midi_play.condense_times)
play_stamp_pre = njit(nogil=True)(midi_play.stamp_pre)
piece_track = njit(nogil=True)(midi_piece.piece_track)
piece_held_ons = njit(nogil=True)(midi_piece.held_ons)
piece_held_head = njit(nogil=True)(midi_piece.held_head)
piece_note_ons = njit(nogil=True)(midi_piece.note_ons)
piece_runs_sort = njit(nogil=True)(midi_piece.runs_sort_fold)
piece_runs_merge = njit(nogil=True)(midi_piece.runs_merge)
piece_counted_track = njit(nogil=True)(midi_piece.counted_track)
piece_order_ok = njit(nogil=True)(midi_piece.order_ok)
piece_open_at = njit(nogil=True)(midi_piece.open_at)
dc_block = njit(nogil=True)(_dc_block)


@njit(nogil=True)
def loaded_pixels(img, x0, y0, tab, marks, c0, c1, kb, row0, row1, rgb):
    """roll_loaded.loaded_pixels (a loaded MIDI's key x pixel table painted like notes), the same pixels."""
    ih, iw = img.shape[0], img.shape[1]
    for kk in range(tab.shape[0]):
        a, b = row0[kk], row1[kk]
        ya, yb = max(a, y0), min(b, y0 + ih)
        if yb <= ya:
            continue
        solid = b - 1 - a < 2
        for c in range(c0, c1):
            code = tab[kk, c]
            if code < 0:
                continue
            x = c + kb - x0
            if x < 0 or x >= iw:
                continue
            m = (marks[kk, c] & 3) != 0
            half = (marks[kk, c] & 4) != 0
            for y in range(ya, yb):
                if solid or y == a or y == b - 1 or m:
                    e = 1
                elif half:  # (a hidden note starts / ends: halfway to the edge colour)
                    for i in range(3):
                        img[y - y0, x, i] = (np.int64(rgb[code, 0, i]) + rgb[code, 1, i]) // 2
                    continue
                else:
                    e = 0
                img[y - y0, x, 0] = rgb[code, e, 0]
                img[y - y0, x, 1] = rgb[code, e, 1]
                img[y - y0, x, 2] = rgb[code, e, 2]


@njit(nogil=True)
def all_tops(top, data, offs, nrows, nbytes, pklo, glo, pf, cols, used, uoff, ids, x0, tpp, G, edges):
    """track_list.loaded_tops' block for the loaded tracks ids in order (a later one over an earlier one): each key x
    pixel of top the track whose loading-pass small picture has a note there, read like track_list.small_mask with
    one pixel more past the block (each pixel's columns run up to the next pixel's first). The same tracks.
    used[uoff[r] + c] = track r's picture column c has a note on any key (pixels without one skipped at once).
    edges (not empty: the loaded MIDI's ticks moved by Change visual time signature): the w + 2 pixel edges as FILE
    ticks (loaded_view.file_edges of the shown ones), pixel x = edges[x] .. edges[x + 1]; empty = (x0 + x) * tpp."""
    span, w = top.shape
    c0 = np.empty(w + 1, np.int64)
    c1 = np.empty(w + 1, np.int64)
    moved = len(edges) > 0
    narrow = tpp
    if moved:
        narrow = edges[1] - edges[0]
        for x in range(1, w + 1):
            narrow = min(narrow, edges[x + 1] - edges[x])
    for q in range(len(ids)):
        r = ids[q]
        n = cols[r]
        if n == 0 or nrows[r] == 0:
            continue
        step = G * pf[r]
        base = glo[r] * G
        e_lo = edges[0] if moved else x0 * tpp
        e_hi = edges[w + 1] if moved else (x0 + w) * tpp + tpp
        if math.floor((e_lo - base) / step) >= n or math.ceil((e_hi - base) / step) <= 0:
            continue  # (its picture ends before the block / starts after it: the columns only grow along x)
        first, last = -1, -1
        for x in range(w + 1):
            ta = edges[x] if moved else (x0 + x) * tpp
            tb = edges[x + 1] if moved else ta + tpp
            a = np.int64(math.floor((ta - base) / step))
            b = max(np.int64(math.ceil((tb - base) / step)), a + 1)
            c0[x], c1[x] = a, b
            if b > 0 and a < n:
                if first < 0:
                    first = x
                last = x
        if first < 0:
            continue
        joined = narrow >= step
        o, nb, k0 = offs[r], nbytes[r], pklo[r]
        for x in range(first, min(last + 1, w)):
            a = min(max(c0[x], 0), n - 1)
            if not joined:
                e = a + 1
            elif x < last:
                e = max(min(max(c0[x + 1], 0), n - 1), a + 1)
            else:
                e = max(min(max(c1[last], 1), n), a + 1)
            u = uoff[r]
            hit = False
            for c in range(a, e):
                if used[u + c]:
                    hit = True
                    break
            if not hit:
                continue
            for row in range(nrows[r]):
                key = k0 + row
                if key >= span:
                    break
                rb = o + row * nb
                for c in range(a, e):
                    if (data[rb + (c >> 3)] >> (7 - (c & 7))) & 1:
                        top[key, x] = r
                        break


# ---- NUMBA-ONLY LOOPS (PLAN 2026-11-28): loops whose twin is the caller's own NumPy / Python code (not in NEEDS),
# here only so a PC without the library but with Numba gets them compiled. Each public function has the name, the
# arguments and the answers of its native_wraps wrapper (callers ask getattr(loops(), name)); the library's Loops
# never copies these names (its wrappers have them), so plain Python never runs them.

UNIQUE_MOST_SPAN = 1 << 20  # (rows.rs MOST_SPAN: keys spread wider = not run, the NumPy way)


@njit(nogil=True)
def _unique_keep_nb(a, kc, keep):
    """rows.rs unique_keep's answer (keep[i] = 0 when row i repeats an EARLIER row in every column) by one hash
    table over whole rows instead of key groups sorted: the same rows, exact compares (collisions never matter)."""
    n, nc = a.shape
    k0 = a[0, kc]
    k1 = k0
    for i in range(n):
        k = a[i, kc]
        if k < k0:
            k0 = k
        if k > k1:
            k1 = k
    span = k1 - k0  # (wraps past int64: refused, as the library ends up)
    if span < 0 or span >= UNIQUE_MOST_SPAN:
        return -1
    size = 4
    while size < 2 * n:
        size *= 2
    mask = size - 1
    table = np.zeros(size, np.int64)  # (row + 1; 0 = free)
    kept = 0
    for i in range(n):
        h = np.int64(-3750763034362895579)
        for c in range(nc):
            h = (h ^ a[i, c]) * np.int64(1099511628211)
            h = h ^ ((h >> 29) & np.int64(0x7FFFFFFFF))
        h = h * np.int64(-7046029254386353131)
        h = (h ^ ((h >> 32) & np.int64(0xFFFFFFFF))) & mask
        dup = False
        while True:
            t = table[h]
            if t == 0:
                table[h] = i + 1
                break
            j = t - 1
            same = True
            for c in range(nc):
                if a[j, c] != a[i, c]:
                    same = False
                    break
            if same:
                dup = True
                break
            h = (h + 1) & mask
        keep[i] = 0 if dup else 1
        kept += 0 if dup else 1
    return kept


@njit(nogil=True)
def _le16(b, i):
    """Bytes i, i + 1 of b (uint8, read as they are) as a little-endian whole number."""
    return np.int64(b[i]) | (np.int64(b[i + 1]) << 8)


@njit(nogil=True)
def _le32(b, i):
    return _le16(b, i) | (_le16(b, i + 2) << 16)


@njit(nogil=True)
def _clip_walk_nb(b, notes, other, fill):
    """clip.rs clip_walk's walk: counts (fill False) or writes (fill True) -> (usual notes, other items). b = the
    bytes as they are (uint8: widened as read, hunt 2026-12-18: an int64 copy took 8x the data's memory)."""
    nn = no = 0
    i = 0
    m = len(b)
    while i + 6 <= m:
        t = _le16(b, i)
        n = _le32(b, i + 2)
        if n > m - i - 6:
            break
        note = t == 2001 and n == 34
        if note:
            for at, want in ((6, 1001), (16, 2001), (23, 2002), (30, 2003)):
                if _le16(b, i + at) != want:
                    note = False
            for at, want in ((8, 4), (18, 1), (25, 1), (32, 4)):
                if _le32(b, i + at) != want:
                    note = False
        if note:
            if fill:
                notes[nn, 0] = _le32(b, i + 12)
                notes[nn, 1] = _le32(b, i + 36)
                notes[nn, 2], notes[nn, 3], notes[nn, 4] = b[i + 22], b[i + 29], i
            nn += 1
        else:
            if fill:
                other[no, 0], other[no, 1], other[no, 2] = t, i, n
            no += 1
        i += 6 + n
    return nn, no


def clip_walk(body):
    """native_wraps.clip_walk: (usual notes as rows (tick, gate, key, velocity, place), other items as rows (tag,
    place, length)) of one copied track's items."""
    b = np.frombuffer(body, np.uint8)
    e = np.zeros((0, 5), np.int64)
    nn, no = _clip_walk_nb(b, e, e, False)
    notes, other = np.empty((nn, 5), np.int64), np.empty((no, 3), np.int64)
    _clip_walk_nb(b, notes, other, True)
    return notes, other


@njit(nogil=True)
def _rides_walk_nb(b, rows):
    """clip.rs rides_walk's walk -> how many (the first len(rows) written), -1 = cut off."""
    m = len(b)
    i = k = 0
    while i < m:
        if m - i < 18:
            return -1
        n = _le32(b, i + 14)
        if n > m - i - 18:
            return -1
        if k < len(rows):
            tick = np.int64(0)
            for j in range(7, -1, -1):
                tick = (tick << 8) | np.int64(b[i + j])
            rows[k, 0] = tick
            rows[k, 1] = _le32(b, i + 8)
            rows[k, 2] = _le16(b, i + 12)
            rows[k, 3], rows[k, 4] = i + 18, n
        k += 1
        i += 18 + n
    return k


@njit(nogil=True)
def _byte_runs_nb(src, start, length, out):
    """clip.rs byte_runs -> bytes written, -1 = a run outside src / out too small."""
    o = 0
    for k in range(len(start)):
        s, n = start[k], length[k]
        if s < 0 or n < 0 or s + n > len(src) or n > len(out) - o:
            return -1
        out[o:o + n] = src[s:s + n]
        o += n
    return o


def byte_runs(src, start, length, out):
    """native_wraps.byte_runs: runs of src into out one after another -> True, or None = not run."""
    if len(length) < len(start):
        return None
    return True if _byte_runs_nb(src, start, length, out) >= 0 else None


def rides_walk(raw):
    """native_wraps.rides_walk: the packed CCs' rows (tick, track, tag, body start, body length), or None = cut off."""
    b = np.frombuffer(raw, np.uint8)
    k = _rides_walk_nb(b, np.zeros((0, 5), np.int64))  # (counted first: room for exactly these)
    if k < 0:
        return None
    rows = np.empty((k, 5), np.int64)
    _rides_walk_nb(b, rows)
    return rows


def unique_keep(a, kc):
    """native_wraps.unique_keep: engine.unique_index's rows kept, or None = not run (its NumPy way)."""
    a = np.ascontiguousarray(a, np.int64)
    if a.ndim != 2 or kc < 0 or kc >= a.shape[1]:
        return None
    n = len(a)
    if n == 0:
        return np.arange(0)
    keep = np.empty(n, np.uint8)
    got = _unique_keep_nb(a, kc, keep)
    if got < 0:
        return None
    return np.arange(n) if got == n else np.flatnonzero(keep)


_I64_TOP = np.int64(9223372036854775807)
_I64_LOW = -_I64_TOP - np.int64(1)


@njit(nogil=True)
def _as_i64_sat(x):
    """Rust's `f64 as i64`: truncated, saturated, NaN = 0 (Numba's own cast is undefined out of range)."""
    if x != x:
        return np.int64(0)
    if x >= 9223372036854775807.0:
        return _I64_TOP
    if x <= -9223372036854775808.0:
        return _I64_LOW
    return np.int64(x)


@njit(nogil=True)
def _chop_cut_nb(a, nc, n, origin, k0, reps, ps, pe, vk, vmode, keep, cycle, out, out_rows):
    """pages.rs chop_cut (chop._pieces for every note at once) -> pieces written, -1 = not run."""
    np_ = ps.shape[0]
    if nc < 2 or (vmode != 0 and nc < 4):
        return -1
    if origin.shape[0] != n or k0.shape[0] < n or reps.shape[0] < n or pe.shape[0] < np_:
        return -1
    if vmode != 0 and vk.shape[0] < np_:
        return -1
    if a.shape[0] < n * nc:
        return -1
    if not (cycle - cycle == 0.0):  # (not finite)
        return -1
    if not (keep >= -1e300 and keep < 1e300):
        return -1
    total = np.int64(0)
    for i in range(n):
        r = reps[i]
        if r < 0 or not (origin[i] - origin[i] == 0.0):
            return -1
        if r > _I64_TOP - total:  # (checked_add)
            return -1
        total += r
    for i in range(np_):
        if not (ps[i] - ps[i] == 0.0):
            return -1
    for i in range(pe.shape[0]):
        if not (pe[i] - pe[i] == 0.0):
            return -1
    if vmode != 0:
        for i in range(np_):
            if not (vk[i] - vk[i] == 0.0):
                return -1
    if np_ != 0 and total > out_rows // np_:  # (total * np_ > out rows, without overflow)
        return -1
    if out.shape[0] < out_rows * nc:
        return -1
    m = 0
    for i in range(n):
        row = i * nc
        s = float(a[row])
        e = float(a[row + 1])
        o = origin[i]
        k0i = k0[i]
        for r in range(reps[i]):
            base = o + float(k0i + r) * cycle
            for w in range(np_):
                x = base + ps[w]
                rlo = x if x >= s else s
                y = base + pe[w]
                rhi = y if y <= e else e
                lo = np.rint(rlo)
                hi = np.rint(rhi)
                if hi <= lo and rhi > rlo and lo < e:
                    hi = lo + 1.0  # (a piece under a tick = a 1-tick note)
                if not (hi > lo):
                    continue
                at = m * nc
                for c in range(nc):
                    out[at + c] = a[row + c]
                out[at] = _as_i64_sat(lo)
                out[at + 1] = _as_i64_sat(hi)
                if vmode != 0:
                    v = float(a[row + 3])
                    xv = np.rint(keep * v + vk[w]) if vmode == 2 else np.rint(v * vk[w])
                    if xv < 1.0:  # (no NaN here: every input checked finite)
                        xv = 1.0
                    if xv > 127.0:
                        xv = 127.0
                    out[at + 3] = _as_i64_sat(xv)
                m += 1
    return m


@njit(nogil=True)
def _row_gaps_nb(nt, nc, rows, order, gap, dup):
    """pages.rs row_gaps (sustain.row_order's gaps + exact copies) -> 0, -1 = not run."""
    n = order.shape[0]
    if nc < 3 or nt.shape[0] < rows * nc or gap.shape[0] < n or dup.shape[0] < n:
        return -1
    for idx in range(n):
        if order[idx] < 0 or order[idx] >= rows:
            return -1
    ps = np.int64(0)
    pe = np.int64(0)
    pp = np.int64(0)
    ran = np.int64(0)
    for idx in range(n):
        i = order[idx] * nc
        s = nt[i]
        e = nt[i + 1]
        p = nt[i + 2]
        if idx == 0 or p != pp:
            gap[idx] = -1
            dup[idx] = 0
            ran = e
        else:
            g = s - ran  # (wraps, as the library's build)
            gap[idx] = g if g > 0 else 0
            dup[idx] = 1 if (s == ps and e == pe) else 0
            if e > ran:
                ran = e
        ps = s
        pe = e
        pp = p
    return 0


@njit(nogil=True)
def _run_mirror_nb(nt, nc, rows, order, gap, dup, usual, carry, out, out_rows, out_nc):
    """pages.rs run_mirror (gateflip.mirrored_runs: each run on a key mirrored inside itself) -> 0, -1 = not run."""
    n = order.shape[0]
    if nc < 3 or n != rows or nt.shape[0] < rows * nc or out_rows != rows or out_nc != nc:
        return -1
    if out.shape[0] < rows * nc or gap.shape[0] < n or dup.shape[0] < n:
        return -1
    for idx in range(n):
        if order[idx] < 0 or order[idx] >= rows:
            return -1
    f = 0
    while f < n:
        i0 = order[f] * nc
        lo = nt[i0]
        hi = nt[i0 + 1]
        l = f + 1
        while l < n:
            g = gap[l]
            if g < 0 or (g > usual and dup[l] == 0):
                break
            i = order[l] * nc
            if nt[i] < lo:
                lo = nt[i]
            if nt[i + 1] > hi:
                hi = nt[i + 1]
            l += 1
        both = lo + hi
        for idx in range(f, l):
            i = order[idx] * nc
            for c in range(nc):
                out[i + c] = nt[i + c]
            out[i] = both - nt[i + 1]
            out[i + 1] = both - nt[i]
            if (not carry) and nc > 3:
                j = order[f + l - 1 - idx] * nc
                out[i + 3] = nt[j + 3]
        f = l
    return 0


def _flat_1d(x, dtype):
    """np.ascontiguousarray(x, dtype), or None when it isn't 1-D."""
    x = np.ascontiguousarray(x, dtype)
    return x if x.ndim == 1 else None


def chop_cut(a, origin, k0, reps, ps, pe, vk, vmode, keep, cycle, out):
    """native_wraps.chop_cut: chop._pieces for every note at once into out -> how many, or None = not run."""
    f, i = np.float64, np.int64
    a = np.ascontiguousarray(a, i)
    if a.ndim != 2 or not isinstance(out, np.ndarray) or out.dtype != i or out.ndim != 2 \
            or not out.flags["C_CONTIGUOUS"] or not out.flags["WRITEABLE"]:
        return None
    arrs = [_flat_1d(origin, f), _flat_1d(k0, i), _flat_1d(reps, i), _flat_1d(ps, f), _flat_1d(pe, f),
            _flat_1d(vk, f)]
    if any(x is None for x in arrs):
        return None
    origin, k0, reps, ps, pe, vk = arrs
    n, nc = a.shape
    if out.shape[1] != nc:
        return None
    got = _chop_cut_nb(a.reshape(-1), nc, n, origin, k0, reps, ps, pe, vk, int(vmode), float(keep), float(cycle),
                       out.reshape(-1), out.shape[0])
    return int(got) if got >= 0 else None


def row_gaps(notes, order):
    """native_wraps.row_gaps: sustain.row_order's gaps (+ exact copies), or None = not run."""
    notes = np.ascontiguousarray(notes, np.int64)
    order = np.ascontiguousarray(order, np.int64)
    if notes.ndim != 2 or order.ndim != 1:
        return None
    gap, dup = np.empty(len(order), np.int64), np.empty(len(order), np.uint8)
    got = _row_gaps_nb(notes.reshape(-1), notes.shape[1], notes.shape[0], order, gap, dup)
    return (gap, dup.view(bool)) if got >= 0 else None


def run_mirror(notes, order, gap, dup, usual, carry):
    """native_wraps.run_mirror: gateflip.mirrored_runs' notes, or None = not run."""
    notes = np.ascontiguousarray(notes, np.int64)
    out = np.empty_like(notes)
    order = np.ascontiguousarray(order, np.int64)
    gap = np.ascontiguousarray(gap)
    dup = np.ascontiguousarray(dup)
    if notes.ndim != 2 or order.ndim != 1 or gap.ndim != 1 or dup.ndim != 1 or gap.dtype != np.int64 \
            or dup.dtype.itemsize != 1:
        return None
    got = _run_mirror_nb(notes.reshape(-1), notes.shape[1], notes.shape[0], order, gap, dup.view(np.uint8),
                         np.int64(usual), bool(carry), out.reshape(-1), out.shape[0], out.shape[1])
    return out if got >= 0 else None


# (tempo.rs carry_blocks / nearest_safe_arr / pair_runs + bars.rs: they reuse gap_plan's helpers above, _safe1n,
# _nearest1n, _next1n, _safe_side_n, _full_pair_n, _least1: the very ones the Rust copies)

_I64_LEAST = np.int64(-9223372036854775807) - np.int64(1)
_PAIR_REACH_MOST = 1 << 22  # (pair search lists bigger than this: not run, the Python way)


@njit(nogil=True)
def _f2i(x):
    """maths.rs f2i: cut toward 0; NaN / out of range = the lowest whole number (on every CPU, not only x86)."""
    if x >= -9223372036854775808.0 and x < 9223372036854775808.0:
        return np.int64(x)
    return _I64_LEAST


@njit(nogil=True)
def _py_max(a, b):
    """Python's max(a, b) (NaN a stays)."""
    return b if b > a else a


@njit(nogil=True)
def _py_min(a, b):
    return b if b < a else a


@njit(nogil=True)
def _carry_blocks_nb(wl, ll, safe_reach, vals, res):
    """tempo.rs carry_blocks (tempo_safe.fit_block_runs' carry loop) -> 0, -1 = not run. The sum of u x ticks (up
    to ~2^87) kept as hi * 2^62 + lo; each product made a float like Rust's i128 -> f64 (nearest, ties to even)."""
    m = vals.shape[0]
    if wl.shape[0] < m or ll.shape[0] < m or res.shape[0] < 2:
        return -1
    top = float(0xFFFFFF)
    d_hi = np.int64(0)
    d_lo = np.int64(0)
    owed = 0.0
    m31 = np.int64((1 << 31) - 1)
    b62 = np.int64(1 << 62)
    for k in range(m):
        w = wl[k]
        l = ll[k]
        if l <= 0:
            return -1
        v = _py_min(_py_max((w + owed) / float(l), 1.0), top)
        if v != v:  # (NaN: the library's sum goes below 0 = refused; the caller's Python loop then)
            return -1
        u = _nearest1n(v, safe_reach)
        vals[k] = u
        t = u * (l >> 31)
        p_hi = t >> 31
        p_lo = ((t & m31) << 31) + u * (l & m31)
        if p_lo >= b62:
            p_lo -= b62
            p_hi += 1
        if p_hi == 0:
            pf = float(p_lo)
        else:  # (the 62 top bits + a sticky bit for the rest, then scaled: one rounding, as i128 -> f64)
            nb = 0
            x = p_hi
            while x > 0:
                nb += 1
                x >>= 1
            c = (p_hi << (62 - nb)) | (p_lo >> nb)
            if (p_lo & ((np.int64(1) << nb) - 1)) != 0:
                c |= 1
            pf = float(c) * float(np.int64(1) << nb)
        owed += w - pf
        d_lo += p_lo
        d_hi += p_hi
        if d_lo >= b62:
            d_lo -= b62
            d_hi += 1
    res[0] = d_lo
    res[1] = d_hi
    return 0


@njit(nogil=True)
def _nearest_safe_arr_nb(x, safe_reach, out):
    """tempo.rs nearest_safe_arr (tempo_safe.nearest_safe; NaN kept = the lowest whole number, as the library)."""
    if out.shape[0] < x.shape[0]:
        return -1
    top = float(0xFFFFFF)
    for i in range(x.shape[0]):
        v = _py_min(_py_max(x[i], 1.0), top)
        out[i] = _I64_LEAST if v != v else _nearest1n(v, safe_reach)
    return 0


@njit(nogil=True)
def _pair_runs_nb(n, target, reach, safe_reach, out):
    """tempo.rs pair_runs (tempo_safe.flat_pair_runs): out = [A, B, ticks of A] -> 0, 1 = None, -1 = not run."""
    if out.shape[0] < 3 or n >= (1 << 39) or target >= (1 << 53) or reach > _PAIR_REACH_MOST:
        return -1
    if n <= 0 or not (n <= target and target <= n * 0xFFFFFF):
        return 1
    a0 = target // n
    r = target - a0 * n
    if r == 0 and _safe1n(a0):
        code, pa, pk, pb = 0, a0, n, a0
    elif r != 0 and _safe1n(a0) and _safe1n(a0 + 1):
        code, pa, pk, pb = 0, a0, n * (a0 + 1) - target, a0 + 1
    elif reach <= 0:  # (no room to search: none, as the library's empty search)
        code, pa, pk, pb = 1, 0, 0, 0
    else:
        code, pa, pk, pb = _full_pair_n(n, target, reach, safe_reach)
    if code != 0:
        return 1
    out[0] = pa
    out[1] = pb
    out[2] = pk
    return 0


def carry_blocks(wl, ll, m, safe_reach):
    """native_wraps.carry_blocks: (values list, their ticks x us) or None = not run."""
    vals, res = np.empty(m, np.int64), np.zeros(2, np.int64)
    got = _carry_blocks_nb(np.ascontiguousarray(wl, np.float64), np.ascontiguousarray(ll, np.int64),
                           int(safe_reach), vals, res)
    return (vals.tolist(), int(res[1]) << 62 | int(res[0])) if got >= 0 else None


def nearest_safe(x, safe_reach):
    """native_wraps.nearest_safe: tempo_safe.nearest_safe of a float64 array (any shape), or None = not run."""
    flat = np.ascontiguousarray(x, np.float64).ravel()
    out = np.empty(len(flat), np.int64)
    return out.reshape(np.shape(x)) if _nearest_safe_arr_nb(flat, int(safe_reach), out) >= 0 else None


def pair_runs(n, target, reach, safe_reach, out):
    """native_wraps.pair_runs: into out[:3] -> 0 / 1 (None), or negative = not run."""
    if n >= 549755813888 or target >= 9007199254740992:  # (2^39, 2^53: never a huge Python int into Numba)
        return -1
    return _pair_runs_nb(n, target, reach, safe_reach, out)


@njit(nogil=True)
def _stir_guess(x, y, fp, ip):
    """shape_bend.StirBend.guess of one point: a first guess of where _stir_one comes back from (x, y), each move
    undone in turn, last one first (Turn / Twist, Straight to round all the way, Ripple, Bulge)."""
    cx, cy, rx, ry = fp[0], fp[1], fp[2], fp[3]
    tau = 2 * np.pi
    dx, dy = x - cx, y - cy
    turn = fp[4]
    if ip[0]:
        q = _stir_q(x, y, fp, ip)
        if ip[1]:
            w = 1.0 if q < 1 else 0.0
        else:
            w = 1 - q * q * (3 - 2 * q)
        if ip[5]:
            turn = turn * w
        if fp[5] != 0 and ip[6]:
            turn = turn + fp[5] * np.sqrt(q) * w
    if ip[19]:
        turn = turn + fp[5] * np.sqrt(np.hypot(dx * rx, dy * ry) / max(fp[8], 1e-12))
    a = tau * turn
    ca, sa = np.cos(a), np.sin(a)
    X, Y = dx * rx, dy * ry
    x, y = cx + (X * ca - Y * sa) / rx, cy + (X * sa + Y * ca) / ry
    if fp[29] >= 1.0 and not (ip[0] and ip[17]):  # (Straight to round, all the way: exact)
        ang = x * 2 * np.pi - np.pi
        R = y * fp[30]
        x, y = cx + R * np.cos(ang) / rx, cy + R * np.sin(ang) / ry
    if ip[11] >= 0 and not (ip[0] and ip[15]):  # Ripple
        X, Y = (x - cx) * rx, (y - cy) * ry
        h, L = fp[24], fp[25]
        if ip[11] == 0:
            X = X - h * np.sin(tau * Y / L)
        elif ip[11] == 1:
            Y = Y - h * np.sin(tau * X / L)
        else:
            R = np.hypot(X, Y)
            g = (R - h * np.sin(tau * R / L)) / max(R, 1e-12) if R > 1e-12 else 1.0
            X, Y = X * g, Y * g
        x, y = cx + X / rx, cy + Y / ry
    if ip[9]:  # (Bulge: the lens backwards)
        if ip[0] and ip[8]:
            mx, my = fp[9], fp[10]
            q = _stir_q(x, y, fp, ip)
        else:
            mx, my = cx, cy
            dx, dy = x - mx, y - my
            q = np.hypot(dx / max(1 - mx, 1e-12) if dx > 0 else -dx / max(mx, 1e-12),
                         dy / max(1 - my, 1e-12) if dy > 0 else -dy / max(my, 1e-12))
        g = 1.0
        if q < 1 and q > 1e-12:
            g = fp[19] / (1 + fp[20] * q)
        x, y = mx + (x - mx) * g, my + (y - my) * g
    return x, y


@njit(nogil=True)
def _stir_home_at(qx, qy, fp, ip, steps, eps):
    """One point (qx, qy): where _stir_one brings it back from. _stir_guess, then shape_bend.solve's Newton steps
    (the slopes measured a hair either way, each step halved while it makes things worse; a step that never helps =
    the best try kept). -> (x, y, how far _stir_one(x, y) still is from the point)."""
    x, y = _stir_guess(qx, qy, fp, ip)
    fx, fy = _stir_one(x, y, fp, ip)
    err = np.hypot(fx - qx, fy - qy)
    for _ in range(steps):
        if not err > eps:
            break
        far = np.hypot(x, y)
        h = 1e-7 * (far if (far > 1.0 or far != far) else 1.0)  # (np.maximum(1.0, far))
        ax, ay = _stir_one(x + h, y, fp, ip)
        bx, by = _stir_one(x, y + h, fp, ip)
        j11, j21, j12, j22 = (ax - fx) / h, (ay - fy) / h, (bx - fx) / h, (by - fy) / h
        det = j11 * j22 - j12 * j21
        if abs(det) < 1e-14:
            det = 1e-14
        rx, ry = fx - qx, fy - qy
        sx, sy = -(j22 * rx - j12 * ry) / det, -(j11 * ry - j21 * rx) / det
        lam = 1.0
        moved = False
        for _ in range(10):
            nx, ny = x + lam * sx, y + lam * sy
            tx, ty = _stir_one(nx, ny, fp, ip)
            e = np.hypot(tx - qx, ty - qy)
            if e < err:
                x, y, fx, fy, err = nx, ny, tx, ty, e
                moved = True
                break
            lam *= 0.5
        if not moved:
            break  # (the same numbers next step: the same ten tries)
    return x, y, err


@njit(nogil=True)
def _stir_home_one(qx, qy, fp, ip, steps, eps, ox, oy, err):
    for i in range(len(qx)):
        ox[i], oy[i], err[i] = _stir_home_at(qx[i], qy[i], fp, ip, steps, eps)


@njit(nogil=True, parallel=True)
def _stir_home_cores(qx, qy, fp, ip, steps, eps, ox, oy, err):
    for i in prange(len(qx)):
        ox[i], oy[i], err[i] = _stir_home_at(qx[i], qy[i], fp, ip, steps, eps)


def stir_home(qx, qy, fp, ip, steps, eps):
    """native_wraps.stir_home: shape_bend.StirBend's way back for every point (its guess + solve's Newton steps)
    -> (x, y, how far each still is from home). On half the cores (on_cores)."""
    qx, qy = np.ascontiguousarray(qx, np.float64), np.ascontiguousarray(qy, np.float64)
    ox, oy, err = np.empty(len(qx)), np.empty(len(qx)), np.empty(len(qx))
    on_cores(_stir_home_cores, _stir_home_one, len(qx), qx, qy, fp, ip, int(steps), float(eps), ox, oy, err)
    return ox, oy, err


_SIG_ORDER = np.array([0, 2, 3, 4, 5, 6, 7, 1, 0], np.int64)  # (signature_n's note values after the preferred one)
_REACH_MOST_BUF = 1 << 26  # (flat_gaps' pair search lists: bigger = not run)


@njit(nogil=True)
def _abs_wrap(x):
    """Rust's release abs: the lowest whole number stays itself."""
    return x if x >= 0 else -x


@njit(nogil=True)
def _ss(a, x, right):
    """tempo.rs ss = np.searchsorted on sorted whole numbers."""
    lo = 0
    hi = a.shape[0]
    while lo < hi:
        m = (lo + hi) // 2
        if (a[m] <= x) if right else (a[m] < x):
            lo = m + 1
        else:
            hi = m
    return lo


@njit(nogil=True)
def _sorted_up(a):
    for i in range(a.shape[0] - 1):
        if not (a[i] < a[i + 1]):
            return False
    return True


@njit(nogil=True)
def _fit_length(d, lengths, err):
    """bars.rs fit_length (tempo_file._fit_length); a longest length of 0 = err[0] = 1 (the library refuses)."""
    n = lengths.shape[0]
    longest = lengths[n - 1]
    base = 0
    if d > longest:
        if longest == 0:
            err[0] = 1
            return 0
        base = ((d - 1) // longest) * longest
        d -= base
    i = _ss(lengths, d, False)
    if i < n and lengths[i] == d:
        return base + d
    best = 0
    have = False
    for jj in range(2):
        j = i - 1 + jj
        if j >= 0 and j < n:
            x = lengths[j]
            ax = _abs_wrap(x - d)
            ab = _abs_wrap(best - d)
            if (not have) or ax < ab or (ax == ab and x < best):
                best = x
                have = True
    return base + best


@njit(nogil=True)
def _bar_nudge(have, lengths, up, down, order, g, share, so, cand):
    """bars.rs bar_nudge: share[so + o] = each gap's ticks -> the ticks moved, or the lowest whole number = None."""
    i = _ss(lengths, have, False)
    lo = i - 3 if i >= 3 else 0
    hi = i + 3
    if hi > lengths.shape[0]:
        hi = lengths.shape[0]
    nc = 0
    for q in range(lo, hi):
        x = lengths[q]
        p = nc
        while p > 0 and _abs_wrap(cand[p - 1] - have) > _abs_wrap(x - have):
            cand[p] = cand[p - 1]
            p -= 1
        cand[p] = x
        nc += 1
    for ci in range(nc):
        want = cand[ci]
        delta = want - have
        if delta == 0:
            return np.int64(0)
        cap = up if delta > 0 else down
        s = 0
        top = _I64_LEAST
        for t in range(g):
            c = cap[order[t]]
            s += c
            if c > top:
                top = c
        left = _abs_wrap(delta)
        if s < left:
            continue
        lo_l = 0
        hi_l = top
        while lo_l < hi_l:
            mid = (lo_l + hi_l + 1) // 2
            s = 0
            for t in range(g):
                c = cap[order[t]]
                s += c if c < mid else mid
            if s <= left:
                lo_l = mid
            else:
                hi_l = mid - 1
        got_sum = 0
        for t in range(g):
            c = cap[order[t]]
            got_sum += c if c < lo_l else lo_l
        rest = left - got_sum
        for t in range(g):
            o = order[t]
            c = cap[o]
            got = c if c < lo_l else lo_l
            if rest > 0 and c > lo_l:
                got += 1
                rest -= 1
            share[so + o] = got if delta > 0 else -got
        return delta
    return _I64_LEAST


@njit(nogil=True)
def _fit_bars_from_nb(ms, dk, kk, tt, bars, lengths, nudge, most, share, up, down, order, state):
    """bars.rs fit_bars_from (tempo_file._fit_bar_lines' walk over one piece of gaps) -> 0, -1 = not run."""
    n = ms.shape[0]
    if (dk.shape[0] != n or kk.shape[0] != n or tt.shape[0] != n or share.shape[0] < n or up.shape[0] < n
            or down.shape[0] < n or order.shape[0] < n or lengths.shape[0] == 0 or not _sorted_up(lengths)
            or most < 1 or not math.isfinite(nudge) or state.shape[0] < 2 or state[1] < -1):
        return -1
    nb = bars.shape[0]
    for i in range(n):
        m = ms[i]
        if m < 0 or m >= nb - 1 or (i > 0 and ms[i - 1] > m) or m < state[1]:
            return -1
    err = np.zeros(1, np.int64)
    cand = np.zeros(6, np.int64)
    carry = state[0]
    last = state[1]
    lo = int(0)  # (int(): one compile of _bar_nudge, not one for a written-in 0 too)
    while lo < n:
        m = ms[lo]
        hi = lo + 1
        while hi < n and ms[hi] == m:
            hi += 1
        if carry != 0 and last >= 0:  # (bars with no gaps to nudge: the carry goes on through them)
            for b in range(last + 1, m):
                need = bars[b + 1] - bars[b] - carry
                carry = _fit_length(need, lengths, err) - need
                if err[0] != 0:
                    return -1
        last = m
        true_len = bars[m + 1] - bars[m]
        for t in range(lo, hi):
            true_len += dk[t]
        g = hi - lo
        for i in range(g):
            ks = kk[lo + i]
            tots = tt[lo + i]
            room = _f2i(np.float64(ks) * nudge)
            if room < 1:
                room = 1
            a = tots - ks
            up[i] = room if a >= room else a
            b2 = ks - _least1(tots, most)
            down[i] = room if b2 >= room else b2
            order[i] = i
        # (longest first, ties in their own order: the key (-ks, place) is unique, so any right sort gives this one)
        if g <= 24:
            for i in range(1, g):
                o = order[i]
                key = -kk[lo + o]
                p = i
                while p > 0 and (-kk[lo + order[p - 1]]) > key:
                    order[p] = order[p - 1]
                    p -= 1
                order[p] = o
        else:
            srt = np.argsort(-kk[lo:hi], kind="mergesort")
            for i in range(g):
                order[i] = srt[i]
        if _bar_nudge(true_len - carry, lengths, up, down, order, g, share, lo, cand) != _I64_LEAST:
            carry = 0
            lo = hi
            continue
        moved_by = _I64_LEAST
        if carry != 0:
            moved_by = _bar_nudge(true_len, lengths, up, down, order, g, share, lo, cand)
        need = true_len + (0 if moved_by == _I64_LEAST else moved_by) - carry
        carry = _fit_length(need, lengths, err) - need
        if err[0] != 0:
            return -1
        lo = hi
    state[0] = carry
    state[1] = last
    return 0


@njit(nogil=True)
def _written_lines_nb(fl, lengths, carry_most, w, moved, unfit, counts):
    """bars.rs written_lines (tempo_file._written_lines, bar carry-over) -> 0, -1 = not run."""
    nf = fl.shape[0]
    if (nf == 0 or w.shape[0] < nf or moved.shape[0] < nf or unfit.shape[0] < nf or counts.shape[0] < 2
            or lengths.shape[0] == 0 or not _sorted_up(lengths) or carry_most < 1 or carry_most > 64):
        return -1
    err = np.zeros(1, np.int64)
    chain = np.zeros(64, np.int64)
    vals = np.zeros(64, np.int64)
    nm = 0
    nu = 0
    last = nf - 1
    m = 0
    while m < last:
        x = fl[m + 1] - w[m]
        fx = _fit_length(x, lengths, err)
        if err[0] != 0:
            return -1
        if fx == x:
            m += 1
            continue
        k = m
        prev = w[m]
        nchain = 0
        landed = False
        while k + 1 < last and nchain < carry_most:
            prev += _fit_length(fl[k + 1] - prev, lengths, err)
            if err[0] != 0:
                return -1
            vals[nchain] = prev
            chain[nchain] = k
            nchain += 1
            k += 1
            x = fl[k + 1] - prev
            fx = _fit_length(x, lengths, err)
            if err[0] != 0:
                return -1
            if fx == x:
                landed = True
                break
        if not landed:
            unfit[nu] = m
            nu += 1
            m += 1
            continue
        for t in range(nchain):
            w[m + 1 + t] = vals[t]
            moved[nm + t] = chain[t]
        nm += nchain
        m = k
    counts[0] = nm
    counts[1] = nu
    return 0


@njit(nogil=True)
def _signature_n(length, ppq, prefer):
    """bars.rs signature_n (tempo_file.signature): (top, bottom power), (-1, -1) = None."""
    start = 0 if prefer >= 0 else 1
    for idx in range(start, 9):
        k = prefer if idx == 0 else _SIG_ORDER[idx]
        d = np.int64(1) << k
        if (4 * ppq) % d != 0:
            continue
        unit = (4 * ppq) // d
        q = length // unit
        if length % unit == 0 and q >= 1 and q <= 255:
            return q, k
    return np.int64(-1), np.int64(-1)


@njit(nogil=True)
def _bar_sigs_from_nb(lines, bars, stop, own_s, own_top, own_pow, ppq, longest, out, unfit, counts, state):
    """bars.rs bar_sigs_from (tempo_file._signatures' walk up to bar stop) -> 0, -1 = not run."""
    if state.shape[0] < 2:
        return -1
    no = own_s.shape[0]
    if stop < 0 or stop > lines.shape[0] - 2 or stop > bars.shape[0] - 2 or no == 0:
        return -1
    if (own_top.shape[0] != no or own_pow.shape[0] != no or ppq < 1 or ppq > (1 << 40) or longest < 1
            or counts.shape[0] < 4 or out.shape[0] < 6 * (stop + 1) or unfit.shape[0] < stop + 1):
        return -1
    for i in range(no):
        if own_pow[i] < 0 or own_pow[i] > 7 or (i > 0 and own_s[i - 1] > own_s[i]):
            return -1
    nr = 0
    nu = 0
    p0 = state[0]
    p1 = state[1]
    l0, l1 = _signature_n(longest, ppq, np.int64(-1))
    for m in range(stop + 1):
        f0 = lines[m]
        f1 = lines[m + 1]
        i = _ss(own_s, bars[m], True)
        o = 0 if i == 0 else i - 1
        m0 = own_top[o]
        m1 = own_pow[o]
        if f1 - f0 == bars[m + 1] - bars[m]:
            s0 = m0
            s1 = m1
        else:
            s0, s1 = _signature_n(f1 - f0, ppq, m1)
        if s0 < 0:  # (too long for one signature: as many of the longest as fit, then the rest)
            at = f0
            rest = f1 - f0
            if rest > longest:
                if l0 != p0 or l1 != p1:
                    out[3 * nr] = at
                    out[3 * nr + 1] = l0
                    out[3 * nr + 2] = l1
                    nr += 1
                    p0 = l0
                    p1 = l1
                skip = ((rest - 1) // longest) * longest
                at += skip
                rest -= skip
            s0, s1 = _signature_n(rest, ppq, np.int64(-1))
            if s0 < 0:
                p0 = np.int64(-1)
                p1 = np.int64(-1)
                unfit[nu] = bars[m]
                nu += 1
                continue
            f0 = at
        if s0 != p0 or s1 != p1:
            out[3 * nr] = f0
            out[3 * nr + 1] = s0
            out[3 * nr + 2] = s1
            nr += 1
            p0 = s0
            p1 = s1
    counts[0] = nr
    counts[1] = nu
    counts[2] = p0
    counts[3] = p1
    return 0


@njit(nogil=True)
def _full_pair_buf(n, target, reach, safe_reach, downs, ups):
    """_full_pair_n with its lists handed in (flat_gaps makes them once, only when a gap needs them)."""
    q = np.float64(target) / np.float64(n)
    nd = _safe_side_n(_f2i(np.floor(q)), int(-1), reach, safe_reach, downs)
    nu = _safe_side_n(_f2i(np.ceil(q)), int(1), reach, safe_reach, ups)
    if nd == 0 or nu == 0:
        return np.int64(1), np.int64(0), np.int64(0), np.int64(0)
    for ia in range(nd):
        for ib in range(nu):
            if ups[ib] == downs[ia] and downs[ia] * n == target:
                return np.int64(0), downs[ia], n, downs[ia]
    found = False
    b_far = 0.0
    b_a = np.int64(0)
    b_b = np.int64(0)
    b_k = np.int64(0)
    for ia in range(nd):
        for ib in range(nu):
            av = downs[ia]
            bv = ups[ib]
            if bv == av:
                continue
            num = n * bv - target
            gap = bv - av
            k = num // gap
            if num % gap != 0 or not (0 <= k and k <= n):
                continue
            far = (q - np.float64(av)) + (np.float64(bv) - q)
            if (not found) or far < b_far:  # (the first of the nearest)
                found = True
                b_far = far
                b_a = av
                b_b = bv
                b_k = k
    if not found:
        return np.int64(1), np.int64(0), np.int64(0), np.int64(0)
    return np.int64(0), b_a, b_k, b_b


@njit(nogil=True)
def _pair_runs_buf(n, target, reach, safe_reach, pr, downs, ups):
    """tempo.rs pair_runs for flat_gaps: pr = [A, B, ticks of A] -> 0, 1 = None, -1 = not run, -2 = lists needed."""
    if n >= (1 << 39) or target >= (1 << 53):
        return np.int64(-1)
    if n <= 0 or not (n <= target and target <= n * 0xFFFFFF):
        return np.int64(1)
    a0 = target // n
    r = target - a0 * n
    if r == 0 and _safe1n(a0):
        c0, pa, pk, pb = np.int64(0), a0, n, a0
    elif r != 0 and _safe1n(a0) and _safe1n(a0 + 1):
        c0, pa, pk, pb = np.int64(0), a0, n * (a0 + 1) - target, a0 + 1
    else:
        if downs.shape[0] < (reach if reach > 0 else 0):
            return np.int64(-2)
        c0, pa, pk, pb = _full_pair_buf(n, target, reach, safe_reach, downs, ups)
    if c0 != 0:
        return np.int64(1)
    pr[0] = pa
    pr[1] = pb
    pr[2] = pk
    return np.int64(0)


@njit(nogil=True)
def _put_run(lens, vals, pos, ln, v):
    if ln > 0:
        lens[pos] = ln
        vals[pos] = v
        return pos + 1
    return pos


@njit(nogil=True)
def _flat_gaps_nb(j0, last0, total, k, least, curved, reach, safe_reach, lens, vals, pos0, res):
    """bars.rs flat_gaps (tempo_file._long_gaps' flat gaps from j0; k may change) -> 0, -1 = not run."""
    g = k.shape[0]
    if (total.shape[0] != g or least.shape[0] != g or curved.shape[0] != g or res.shape[0] < 3 or j0 < 0 or pos0 < 0
            or lens.shape[0] != vals.shape[0] or pos0 > lens.shape[0]):
        return -1
    j = j0
    last = last0
    pos = pos0
    downs = np.zeros(0, np.int64)
    ups = np.zeros(0, np.int64)
    pr = np.zeros(3, np.int64)
    m_c = np.zeros(64, np.int64)  # (pair answers remembered by (ticks, time): only a cache, never other answers)
    m_t = np.zeros(64, np.int64)
    m_code = np.zeros(64, np.int64)
    m_pr = np.zeros((64, 3), np.int64)
    nl = lens.shape[0]
    stopped = False
    while j < g and curved[j] == 0 and pos + 2 <= nl and not stopped:
        kj = k[j]
        tj = total[j]
        pa = np.int64(0)
        pb = np.int64(0)
        pka = np.int64(0)
        found = False
        for step in range(17):  # (kj, then a tick more / fewer, up to 8 either way: the Python's order)
            c = kj if step == 0 else kj + ((step + 1) // 2) * (1 if step % 2 != 0 else -1)
            if least[j] <= c and c <= tj:
                slot = (((c * 2654435769) ^ (tj * 2246822507)) >> 7) & 63
                if c > 0 and m_c[slot] == c and m_t[slot] == tj:
                    code = m_code[slot]
                    pr[0] = m_pr[slot, 0]
                    pr[1] = m_pr[slot, 1]
                    pr[2] = m_pr[slot, 2]
                else:
                    code = _pair_runs_buf(c, tj, reach, safe_reach, pr, downs, ups)
                    if code == -2:
                        if reach > _REACH_MOST_BUF:
                            return -1
                        downs = np.zeros(reach, np.int64)
                        ups = np.zeros(reach, np.int64)
                        code = _pair_runs_buf(c, tj, reach, safe_reach, pr, downs, ups)
                    if c > 0 and code != -1:
                        m_c[slot] = c
                        m_t[slot] = tj
                        m_code[slot] = code
                        m_pr[slot, 0] = pr[0]
                        m_pr[slot, 1] = pr[1]
                        m_pr[slot, 2] = pr[2]
                if code == -1:  # (past the loop's reach: the Python way does this gap)
                    stopped = True
                    break
                if code == 0:
                    pa = pr[0]
                    pb = pr[1]
                    pka = pr[2]
                    kj = c
                    found = True
                    break
        if stopped:
            break
        if found:
            k[j] = kj
        else:
            if kj <= 0:
                break
            q = tj // kj
            pa = q
            pb = q + 1
            pka = kj - (tj % kj)
        if 0 < pka and pka < kj and last != -1 and pa != last and pb == last:
            pos = _put_run(lens, vals, pos, kj - pka, pb)
            pos = _put_run(lens, vals, pos, pka, pa)
            last = pa
        else:
            pos = _put_run(lens, vals, pos, pka, pa)
            pos = _put_run(lens, vals, pos, kj - pka, pb)
            last = pb if pka < kj else pa
        j += 1
    res[0] = j
    res[1] = last
    res[2] = pos
    return 0


def fit_bars(ms, dk, kk, tt, bars, lengths, nudge, most, state):
    """native_wraps.fit_bars: each gap's nudge (ticks, in ms' order), or None = not run; state handed on in place."""
    i, n = np.int64, len(ms)
    if not (isinstance(state, np.ndarray) and state.dtype == i and state.ndim == 1 and state.flags.c_contiguous):
        return None
    share, up, down, order = np.zeros(n, i), np.empty(n, i), np.empty(n, i), np.empty(n, i)
    c = np.ascontiguousarray
    got = _fit_bars_from_nb(c(ms, i), c(dk, i), c(kk, i), c(tt, i), c(bars, i), c(lengths, i), float(nudge),
                            int(most), share, up, down, order, state)
    return share if got >= 0 else None


def written_lines(fl, lengths, carry_most):
    """native_wraps.written_lines: (written lines, moved, unfit) or None = not run."""
    i = np.int64
    fl = np.ascontiguousarray(fl, i)
    w, moved, unfit, counts = fl.copy(), np.empty(len(fl), i), np.empty(len(fl), i), np.zeros(2, i)
    if _written_lines_nb(fl, np.ascontiguousarray(lengths, i), int(carry_most), w, moved, unfit, counts) < 0:
        return None
    return w, moved[:counts[0]].tolist(), unfit[:counts[1]].tolist()


def bar_sigs(lines, bars, stop, own_s, own_top, own_pow, ppq, longest, prev=None):
    """native_wraps.bar_sigs: (rows (n, 3), unfit ticks, (prev top, prev power) or None) or None = not run."""
    i = np.int64
    c = np.ascontiguousarray
    out, unfit, counts = np.empty(6 * (stop + 1), i), np.empty(stop + 1, i), np.zeros(4, i)
    state = np.array([-1, -1] if prev is None else prev, i)
    if _bar_sigs_from_nb(c(lines, i), c(bars, i), int(stop), c(own_s, i), c(own_top, i), c(own_pow, i), int(ppq),
                         int(longest), out, unfit, counts, state) < 0:
        return None
    prev = None if counts[2] < 0 else (int(counts[2]), int(counts[3]))
    return out[:3 * counts[0]].reshape(-1, 3).copy(), unfit[:counts[1]].copy(), prev


def flat_gaps(j, last, total, k, least, curved, reach, safe_reach, lens, vals):
    """native_wraps.flat_gaps: (j, last, runs written), or None = not run (k changed in place)."""
    i = np.int64
    if isinstance(curved, np.ndarray) and curved.dtype == np.bool_:
        curved = curved.view(np.uint8)
    for a in (total, k, least, lens, vals):
        if not (isinstance(a, np.ndarray) and a.dtype == i and a.ndim == 1 and a.flags.c_contiguous):
            return None
    if not (isinstance(curved, np.ndarray) and curved.dtype == np.uint8 and curved.ndim == 1
            and curved.flags.c_contiguous):
        return None
    res = np.zeros(3, i)
    if _flat_gaps_nb(int(j), int(last), total, k, least, curved, int(reach), int(safe_reach), lens, vals, 0, res) < 0:
        return None
    return int(res[0]), int(res[1]), int(res[2])


def warm():
    """Compiles (or loads) every loop with the same kinds of values the program hands them. Only called on the
    Numba copy of this file (files/numba_loops.py: no own library, Numba installed); here it would just run them."""
    i1, f, b = np.zeros(1, np.int64), 0.0, np.zeros(1, bool)
    e0, i0e, u0 = np.zeros(0), np.zeros(0, np.int64), np.zeros(0, np.uint64)  # (no spots: made, nothing read)
    fp, ip = np.zeros(64), np.zeros(64, np.int64)
    for fn in (stir_spots_one, _stir_spots_cores):
        fn(e0, e0, fp, ip, e0.copy(), e0.copy())
    for fn in (stir_wrap_one, _stir_wrap_cores, stir_bounce_one, _stir_bounce_cores):
        fn(i0e, e0, e0, e0, e0, e0.copy())
    for fn in (stir_nearest_one, _stir_nearest_cores):
        fn(i0e, i0e, i0e, e0, e0, i0e, e0, i0e, 0.0, 1.0, 1.0, e0, e0, False, i0e.copy())
    for fn in (liquify_sample_one, _liquify_sample_cores):
        fn(np.zeros((2, 2, 2)), e0, e0, np.zeros((0, 2)))
    dice_mix(np.uint64(1), u0, u0, u0, u0, e0.copy())
    winner_pieces(i1, i1, i1 + 1, i1, i1.copy())
    s, e, key, color, first, _ = paint_order(np.zeros((1, 6), np.int64), np.zeros(1, np.int64), i1, 1,
                                             np.zeros(0, bool), np.arange(15, dtype=np.int64), 16, 0)
    order_screen(s, e, key, color, first, 0, 1, f, f, f, f, f, f, b, False, f, f, i1, f)
    order_rects(s, e, key, color, first, 0, 1, f, f, f, f, f, f, b, False, f, f, 0, 0, 1, i1, i1, i1, f)
    last_on_pixels(i1.copy(), i1.copy(), i1.copy(), i1.copy(), 0, 0, 1, i1, i1)
    vel_bars(i1, i1, i1, i1, 1.0, 0.0, 1, np.zeros(128, np.int64), 1, 0, np.full(1, 1 << 30, np.int64))
    near_grid(np.zeros(2), np.zeros(2), np.zeros(1), i1, i1, np.zeros(2), np.zeros(2, np.int64), 1, 3, 1.0, i1.copy(),
              np.zeros(1))
    note_top(np.full(1, -1, np.int64), np.zeros(1, np.uint8), 0, 0, 1, 1, i1, i1, i1, i1, i1, False)
    paint_notes(np.zeros((1, 3), np.uint8), 0, 0, 1, 1, i1, i1, i1, i1, i1, np.zeros((1, 2, 3), np.uint8), False)
    overlap_sweep(np.zeros((1, 6), np.int64), i1, i1)
    overlap_order(np.zeros((1, 6), np.int64))
    recolour_apart(i1, i1, i1, i1, i1.copy(), np.zeros(1), i1, i1 + 1, 1)
    midi_events(np.zeros((1, 6), np.int64), i1 * 0, np.zeros(2, np.int64), 0, 1)
    midi_track(np.zeros((1, 6), np.int64), i1 * 0, 0, 1, 1)
    note_stretches(np.zeros((1, 4), np.int64), True, 0, np.zeros(0, np.int64))
    clash_levels(np.zeros((1, 3), np.int64), np.array([0, 1, 1], np.int64), i1.copy())
    any_overlap(np.zeros((2, 4), np.int64), np.zeros(2, np.int64), 1)
    turn_sample(np.zeros(1), i1 * 0, i1 * 0, np.ones(13), 0, 0, 1, False)
    turn_layers(i1, i1, i1, np.zeros(1, np.uint8), np.zeros(1, np.uint8), i1.copy())
    key_order(i1, i1, i1, i1)
    k_order, k_at = _key_groups(i1)
    on_cores(_key_runs_cores, _key_runs, CORES_LEAST, k_order, k_at, i1, i1, i1)  # (the shared loop made now, not mid-paste)
    radix_order(i1, 1)
    ring_runs(i1, i1, i1, i1, 0.5, 1)
    stop_pieces(i1 * 0, i1 * 0, i1 * 0, i1, i1, i1, i1.copy(), i1.copy(), i1.copy(), i1.copy(), i1.copy())
    clash_pairs(np.zeros((1, 4), np.int64), 1, 1 << 28)
    wave_fill(i1, 0, 1, i1, np.zeros(1), np.zeros(1))
    z1 = np.zeros(1)
    bez_solve(z1, z1, z1, z1, np.ones(1), z1, z1, z1, z1, 1, np.zeros(1))
    note_ends(i1, i1 + 1, i1, True, 2, 0.0, 50.0, True, np.zeros(1), 0.0, np.int64(1) << 40)
    nearest(np.zeros((1, 3)), np.zeros((1, 3)))
    m = np.zeros((1, 3))
    spread_line(np.zeros((1, 1, 3)), np.zeros((1, 1)), m, m, 1.0, np.zeros((1, 1), np.int64), np.zeros((1, 1, 3)), 0,
                m[:0], m, m.copy())
    f1, i2 = np.zeros(1), np.zeros(2, np.int64)
    p, nm, sr, w, s, rp, _ = hz_expand(i1, i1, np.ones(1), i1 + 1, i1, i1 - 1, b, 1, 0.5, 0.1, f1, np.ones(1),
                                       np.ones(1), f1)
    p, nm, sr, w, s, late, ns, npp, place, took = hz_late(p, nm, sr, w, s, f1, True, 0.5, f1, np.ones(1, np.int64), f1, 1)
    hz_finish(p, nm, sr, w, s, late, ns, npp, place, np.zeros(1), np.full(1, 9.0), np.ones(1), True, True, b, f1,
              np.ones(1), f1, f1, np.ones(1), np.full(1, 9.0), np.ones(1), np.ones(1), np.ones(1), 0.01)
    hz_finish(p, nm, sr, w, s, late, ns, npp, place, np.zeros(1), np.full(1, 9.0), np.ones(1), True, True, b, f1,
              np.ones(1), f1, f1, np.ones(1), np.full(1, 9, np.int64), np.ones(1), np.ones(1), np.ones(1), 0.01)
    hz_order(np.arange(300, dtype=np.int64))
    area_spots(f1, f1, np.zeros(2), i2, i2, i2, 0, i1, f1, f1, f1, f1, f1, f1, f1, f)
    c2, f0e = np.array([0.0, 1.0]), np.zeros(0)
    face_build(c2, np.zeros(2), c2[::-1].copy(), np.ones(2), c2, f0e, f0e, f0e, 1e-9)
    z1 = np.zeros(1, np.int64)
    blend_heat(np.zeros(2), np.ones(1), np.ones(1), np.zeros(1), np.zeros(1), z1, z1 + 1, z1, 1, z1, z1,
               np.zeros(1), 0, np.zeros(1), 0.0, np.zeros(1))
    band_rows(f1, f1, f1 + 1, f1 + 1, f1 + 1, np.full(1, 0.5), i1 * 0, i1, 1.0, i1.copy(), f1.copy(), f1.copy())
    short_pieces(z1, z1 + 9, z1, z1 + 1, z1 + 3, z1, z1 + 1, 5)
    cut_rows(z1, z1 + 9, z1, z1, z1 + 2, z1 + 4, np.zeros((3, 2), np.int64))
    box_rows(np.array([0.0, 9.0, 9.0, 0.0]), np.array([-0.5, -0.5, 0.5, 0.5]), z1, z1 + 1, np.zeros((4, 4), np.int64))
    edge_rows(z1, z1 + 9, z1, z1.copy(), z1[:0], z1, z1 + 2, z1 + 5, 1, 0, True, z1.copy(), np.zeros((3, 2), np.int64))
    z2 = np.zeros(2, np.int64)
    sliver_hosts(z2.copy(), z2 + 1, z2, z2 + 9, 5, z2.copy(), z2.copy(), z2.copy(), z2.copy())
    for kind, g in ((0, 2), (1, 2), (2, 4)):
        warp_bend(np.zeros((g, g, 2)), kind, np.zeros(0), np.zeros(0), np.full(1, 0.5), np.full(1, 0.5), np.zeros(1),
                  np.zeros(1))
    # (the Warp's other loops, and every several-cores version: no spots, the kinds of values the program hands
    # them; they used to be compiled by the first Warp that needed them)
    _warp_bend_cores(np.zeros((2, 2, 2)), 0, e0, e0, e0, e0, e0.copy(), e0.copy())
    wP, wmap, wnear, wat = np.zeros((3, 3, 2)), np.zeros((2, 2, 2)), np.zeros(0, np.uint8), np.zeros((0, 3), np.int64)
    wmap.flags.writeable = False  # (a kept map is read-only: its own kind of value for Numba)
    wc, wfp, wring = np.zeros(10), np.zeros(8), np.zeros((13, 3))
    for fn in (warp_newton_one, _warp_newton_cores):
        fn(wP, e0, e0, 0, e0, e0, e0, e0, np.zeros((1, 4)), False, 25, 6, 0.02, e0.copy(), e0.copy(), e0.copy())
    for fn in (warp_exact_one, _warp_exact_cores):
        fn(wP, 0, e0, e0, wmap, wnear, e0, e0, 25, e0.copy(), e0.copy())
    for fn in (warp_soft_one, _warp_soft_cores):
        fn(wat, i0e, e0, e0, e0, e0, wmap, wc, wfp, wring, i0e, e0, e0, i0e, i0e, i0e, e0, e0, i0e, 0.0, 1.0, 1.0,
           i0e, i0e.copy())
    for fn in (warp_soft2_one, _warp_soft2_cores):
        fn(wat, i0e, e0, e0, wmap, wc, wfp, wring, i0e, e0, e0, i0e, i0e, i0e, e0, e0, i0e, 0.0, 1.0, 1.0, i0e, wP, 0,
           e0, e0, wnear, 25, 1e-6, i0e.copy())
    sq = np.array([0.0, 1.0])
    rows_fill(sq, np.array([0.0, 3.0]), sq, np.array([3.0, 0.0]), np.zeros(2, np.int64), 0, 3, 960, False)
    rows_fill(sq, np.array([0.0, 3.0]), sq, np.array([3.0, 0.0]), np.zeros(2, np.int64), 0, 3, 960, True)
    band_all(f1, f1, f1 + 1, f1 + 1, f1 + 1, np.full(1, 0.5), np.zeros(1), z1, np.array([0, 1], np.int64),
             np.zeros(1), np.ones(1), np.full(1, 0.25), 960, 1)
    field_dist(f1, f1, f1 + 1, f1 + 1, f1, f1, 1.0, 24, np.zeros((1, 1)))
    t3 = np.array([0, 1, 3], np.int64)
    gap_ticks(0, 3, t3, t3[:0], np.full(3, 500000, np.int64), t3[:0], 500000, 0xFFFFFF)
    gap_ticks(0, 3, t3, t3, np.full(3, 500000, np.int64), np.arange(4, dtype=np.int64) * 500000, 0, 0xFFFFFF)
    gap_plan(0, -1, 0, t3, np.array([500000, 1000000], np.int64), np.array([1, 2], np.int64),
             np.full(3, 500000, np.int64), np.zeros(3, np.int64), 24, 0xFFFFFF, 8192, 48, np.zeros(16, np.int64),
             np.zeros(16, np.int64), 0, np.zeros(16, np.int64))
    u8 = np.zeros(1, np.uint8)
    mu = np.zeros(1, np.uint16)  # (LoadedPlayer.muted: each track's channels muted, a bit each)
    midi_walk(u8, 0, 0, True, 0, np.zeros(midi_scan.ST_SIZE, np.int64), np.zeros(midi_scan.C_SIZE, np.int64))
    midi_rewrite(u8, 0, 0, True, i1, i1.copy(), False, np.zeros(128, np.uint8), i1[:0], np.zeros(1, np.int64),
                 u8[:0], u8.copy(), 0, np.zeros(midi_scan.RW_SIZE, np.int64), 0, i1[:0], -1, 0xFFFF, 1)
    midi_note_ticks(u8, 0, 0, True, u8.copy(), 0, np.zeros(midi_scan.NT_SIZE, np.int64))
    midi_busy_hits(u8, 0, 0, 0, i1[:0], 1, np.zeros(midi_scan.BH_SIZE, np.int64), i1.copy(), i1.copy(),
                   np.zeros(2, np.int64), i1.copy(), i1.copy(), i1.copy(), u8.copy(), i1.copy(), i1.copy(), False)
    midi_gather(u8, 0, 0, 0, i1[:0], 0, 1, 0, 127, u8.copy(), np.zeros(midi_scan.GA_SIZE, np.int64), i1.copy(),
                i1.copy(), i1.copy(), i1.copy(), i1.copy(), i1.copy(), i1.copy(), i1.copy(), i1.copy(), i1.copy(),
                i1.copy(), u8.copy())
    q, z = np.zeros(_index.QS, np.int64), np.zeros(4, np.int64)
    ix, cov, i32 = _index.new_state(), np.zeros((128, 8), np.int32), np.zeros((128, 8), np.int32)
    midi_index(u8, 0, 0, 0, 60, ix, q, q.copy(), q.copy(), q.copy(), q.copy(), q.copy(), z, z.copy(), z.copy(),
               z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), cov,
               np.zeros((128, 8), np.uint8), np.zeros(16, np.int64), z.copy(), z.copy(), z.copy(),
               np.zeros((4, _index.META_KEEP), np.uint8), z.copy(), np.zeros(4, np.int32),
               np.zeros(16 * _index.CC_KINDS, np.int64))
    midi_close(ix, 60, q, q.copy(), q.copy(), z, z.copy(), z.copy(), z.copy(), z.copy(), cov,
               np.zeros((128, 8), np.uint8))
    midi_grid(cov, np.zeros((128, 8), np.uint8), 0, 1, 0, 0, i32, i32.copy(), i32.copy(), 0,
              np.zeros((1, 2), np.uint8), 1)
    midi_halve(i32, i32.copy(), np.zeros((128, 4), np.int32), np.zeros((128, 4), np.int32))
    t2, m2 = np.full((1, 2), -1, np.int64), np.zeros((1, 2), np.uint8)
    midi_cover(u8, 0, 0, 0, i1[:0], np.zeros(_index.C_SIZE, np.int64), q, q.copy(), q.copy(), 1, 0, 1.0, 0.0, 2, 0,
               np.zeros((16, 32), np.int64), t2, np.zeros((1, 3), np.int64), np.zeros(1, np.int64), m2, z, z.copy(),
               z.copy(), z.copy(), i1[:0])
    midi_cover_many(np.zeros(1, bool), i1, i1, i1, i1, i1, i1, i1, i1, i1, i1, u8, i1, np.zeros(1, np.int16), i1,
                    u8.copy(), i1[:0], 1, 1.0, 0.0, 2, 0, np.zeros((16, 32), np.int64), np.zeros((16, 32), np.int64),
                    t2, np.zeros((1, 3), np.int64), np.zeros(1, np.int64), m2, z, z.copy(), z.copy(), z.copy(), q,
                    q.copy(), q.copy(), np.zeros(_index.C_SIZE, np.int64), i1.copy(), i1[:0])
    loaded_pixels(np.zeros((1, 1, 3), np.uint8), 0, 0, t2, m2, 0, 1, 0, i1, i1 + 1, np.zeros((1, 2, 3), np.uint8))
    all_tops(np.full((1, 1), -1, np.int32), np.zeros(1, np.uint8), i1, i1 + 1, i1 + 1, i1.copy(), i1.copy(), i1 + 1,
             i1 + 1, np.zeros(1, bool), i1.copy(), i1.copy(), 0, 1.0, 1, np.zeros(0))
    midi_merge_loud(t2, m2, t2.copy(), m2.copy(), np.zeros((1, 3), np.int64), np.zeros(1, np.int64), 1 << 20)
    i32 = np.zeros(1, np.int32)
    play_read(u8, i1, i1.copy(), 1, i1.copy(), i1.copy(), i1.copy(), i1.copy(), i32, i1.copy(), i32.copy(),
              i32.copy(), 0, i1.copy(), i1[:0], i1.copy(), i1.copy(), False, i1.copy(), i1.copy())
    play_order(i1, i32, i32, 0, 1, i1.copy(), i32.copy(), i32.copy())
    play_order_count(i1, 0, i1.copy())
    play_order_place(i1, i32, i32, 0, i1.copy(), i1.copy(), i32.copy(), i32.copy())
    h2 = np.zeros((1, 128), np.int64)
    play_hist(i32, i32, 0, 0, i1, 0, mu, i1, 1, 1, h2)
    line = midi_play.Line(4, midi_play.OPEN * 4)
    play_emit(i32, i32, 0, 0, i1, 0, mu, i1, 1, 1, i1, i1.copy(), np.zeros((1, 3), np.uint8), i1.copy(), False,
              *line.arrays())
    play_programs(u8, 0, 0, np.zeros(midi_play.PS_SIZE, np.int64))
    f1 = np.zeros(1, np.float64)
    line = midi_play.Line(4)
    play_stamp(i32, i32, 0, 0, i1, mu, i1, i1.copy(), f1, f1.copy(), 0.0, 48000.0, 0.0,
               np.zeros(1, np.uint64), np.zeros(1, np.uint32), np.zeros(1, np.uint16), np.zeros(3, np.int64),
               np.zeros(1, np.uint32), np.zeros(1, np.uint32), np.zeros(1, np.int64), np.zeros(1, np.int64),
               *line.arrays())
    play_condense(i1, i32, i32, i1.copy(), 0, i1.copy(), np.zeros(1, np.uint32),
                  np.zeros(1, np.uint16), np.zeros(1, np.uint32), np.zeros(1, np.uint32), np.zeros(1, np.int64),
                  np.zeros(1, np.int64), np.zeros(4, np.int64), np.full(1 << 17, -1, np.int64))
    play_condense_times(i1, i32, i32, i1.copy(), i1.copy(), 0, i1.copy(), np.zeros(1, np.uint32),
                        np.zeros(1, np.uint16), np.zeros(1, np.uint32), np.zeros(1, np.uint32), np.zeros(1, np.int64),
                        np.zeros(1, np.int64), np.zeros(4, np.int64), np.full(1 << 17, -1, np.int64))
    for cps in (np.zeros(1, np.uint32), np.zeros(1, np.uint16)):  # (a read-ahead part's copies: 4 or 2 bytes)
        play_stamp_pre(i32, np.zeros(1, np.uint32), np.zeros(1, np.uint8), cps, 0, 0, 0,
                       i1.copy(), f1, f1.copy(), 0.0, 48000.0, 0.0, np.zeros(1, np.uint64),
                       np.zeros(1, np.uint32), np.zeros(1, np.uint16), np.zeros(1, np.uint32), np.zeros(3, np.int64),
                       False, *line.arrays())
    q = np.zeros(midi_piece.QS, np.int64)
    piece_track(np.array([0, 0x90, 60, 100, 0, 0xFF, 0x2F, 0], np.uint8), 0, 0, 0, 0, 10, i1[:0], q, q.copy(),
                q.copy(), 0, -1, 0, np.zeros(32, np.uint8), 5, q.copy(), 0, 0, np.zeros(1, np.int64),
                np.zeros(256, np.uint8), np.zeros(4, np.int64), np.zeros(4, np.uint8), np.zeros(2, np.int64))
    rk, rs, rc = np.array([3, 1, 3], np.int64), np.array([5, 0, 5], np.uint8), np.ones(3, np.int64)
    m = piece_runs_sort(rk, rs, rc, 3, rk.copy(), rs.copy(), rc.copy(), 2)
    m = piece_runs_merge(rk, rs, rc, m, rk.copy(), rs.copy(), rc.copy(), m, np.zeros(6, np.int64),
                         np.zeros(6, np.uint8), np.zeros(6, np.int64))
    piece_counted_track(rk, rs, rc, 2, 0, 0, np.zeros(96, np.uint8))
    piece_order_ok(rk, rs, rc, 2, np.zeros(256, np.uint8))
    piece_open_at(rk, rs, rc, 2, 1 << 40, 1 << 30, np.zeros(2, np.int64))
    dc_block(np.zeros((4, 2), np.float32), np.ones(5), np.zeros((2, 2)))
    piece_held_ons(np.array([0, 0x90, 60, 100, 0, 0xFF, 0x2F, 0], np.uint8), 0, 0, 0, 10, i1[:0], 0, q, q.copy(),
                   np.zeros(1, np.int64), np.zeros(1, np.int64), q.copy())
    piece_held_head(np.zeros(1, np.int64), np.zeros(1, np.int64), np.ones(1, np.int64), -1, 0, np.zeros(16, np.uint8))
    piece_note_ons(np.array([0, 0x90, 60, 100, 0, 0xFF, 0x2F, 0], np.uint8), 0, 0, 0, 10, i1[:0], 0,
                   np.ones(midi_piece.QS, np.int8), np.zeros(4, np.int64), np.zeros(4, np.int64), np.zeros(4, np.int64))
    unique_keep(np.zeros((2, 3), np.int64), 2)
    stir_home(e0, e0, fp, ip, 40, 1e-10)
    _stir_home_cores(e0, e0, fp, ip, 40, 1e-10, e0.copy(), e0.copy(), e0.copy())
    clip_walk(bytes(46))
    rides_walk(bytes(36))
    byte_runs(np.zeros(4, np.uint8), np.zeros(2, np.int64), np.ones(2, np.int64), np.zeros(2, np.uint8))
    pa =np.array([[0, 10, 60, 100, 0]], np.int64)
    chop_cut(pa, np.zeros(1), i1 * 0, i1, np.zeros(1), np.ones(1), np.ones(1), 1, 0.0, 4.0, np.zeros((1, 5), np.int64))
    gap, dup = row_gaps(pa, i1 * 0)
    run_mirror(pa, i1 * 0, gap, dup, 0, True)
    carry_blocks(np.full(2, 5e5), np.full(2, 24, np.int64), 2, 64)
    nearest_safe(np.full(4, 5e5), 64)
    pair_runs(24, 24 * 500001 + 7, 8, 64, np.zeros(3, np.int64))
    lens = np.array([960, 1440, 1920], np.int64)
    fit_bars(i1 * 0, i1 * 0, i1 + 1920, i1 * 960000000, np.array([0, 1920], np.int64), lens, 0.01, 0xFFFFFF,
             np.array([0, -1], np.int64))
    written_lines(np.array([0, 1920, 3841], np.int64), lens, 64)
    bar_sigs(np.array([0, 1920, 3840], np.int64), np.array([0, 1920, 3840], np.int64), 1, i1 * 0, i1 + 3, i1 + 2,
             480, 1920)
    flat_gaps(0, -1, i1 * 12000000, i1 + 24, i1.copy(), np.zeros(1, np.uint8), 8, 64, np.zeros(8, np.int64),
              np.zeros(8, np.int64))
