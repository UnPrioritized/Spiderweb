"""Our own compiled loops (files/native.py's Loops) for the loops past the first three: each takes the same arguments
and gives the same as its fastloops twin. The extension function fills arrays made here (outputs: their room worked
out first when it isn't known) and returns a count; below 0 = it didn't run, that call takes the fastloops loop.
NEEDS: each loop's extension functions (a library without them: fastloops' own loop is kept)."""

import numpy as np

NO_LONG = np.zeros(0, np.int64)  # (order_screen / order_rects without long notes set aside)
NO_ROWS = np.zeros((0, 5), np.int64)  # (rides_walk: counting only)

NEEDS = {
    "paint_order": ("paint_order",), "order_screen": ("screen_count", "order_screen"),
    "order_rects": ("screen_count", "order_rects"), "last_on_pixels": ("last_on_pixels",), "note_top": ("note_top",),
    "liquify_rects": ("liquify_rects",), "vel_bars": ("vel_bars",), "near_grid": ("near_grid",),
    "paint_notes": ("paint_notes",),
    "overlap_order": ("overlap_order",), "overlap_sweep": ("overlap_sweep",), "note_stretches": ("note_stretches",),
    "radix_order": ("radix_order",), "ring_runs": ("ring_runs", "ring_runs_int"), "stop_pieces": ("stop_pieces",),
    "clash_pairs": ("clash_pairs", "take2"), "clash_levels": ("clash_levels",), "any_overlap": ("any_overlap",),
    "turn_sample": ("turn_sample",), "turn_layers": ("turn_layers",),
    "stir_nearest": ("stir_nearest",), "stir_nearest_one": ("stir_nearest",), "stir_wrap": ("stir_wrap",),
    "stir_wrap_one": ("stir_wrap",), "stir_bounce": ("stir_bounce",), "stir_bounce_one": ("stir_bounce",),
    "liquify_sample": ("liquify_sample",), "liquify_sample_one": ("liquify_sample",),
    "dice_mix": ("dice_mix",), "recolour_apart": ("recolour_apart",),
    "warp_newton": ("warp_newton",), "warp_soft": ("warp_soft",), "warp_exact": ("warp_exact",), "warp_bend": ("warp_bend",),
    "warp_soft2": ("warp_soft2",),
    "midi_events": ("midi_events", "take_bytes"), "midi_track": ("midi_track", "take_bytes"), "nearest": ("nearest",),
    "spread_line": ("spread_line",), "area_spots": ("area_spots",),
    "band_rows": ("band_rows",), "short_pieces": ("short_pieces",), "cut_rows": ("cut_rows",), "box_rows": ("box_rows",), "edge_rows": ("edge_rows",), "sliver_hosts": ("sliver_hosts",), "rows_fill": ("rows_fill",), "band_all": ("band_all",), "field_dist": ("field_dist",), "blend_heat": ("blend_heat",),
    "dc_block": ("dc_block",),
    "wave_fill": ("wave_fill",), "bez_solve": ("bez_solve",), "note_ends": ("note_ends",), "hz_expand": ("hz_expand",), "hz_late": ("hz_late",),
    "hz_finish": ("hz_finish", "hz_finish_i"),
    "gap_ticks": ("gap_ticks", "gap_room", "gap_ticks_into"), "gap_plan": ("gap_plan",),
    "midi_walk": ("midi_walk",), "midi_rewrite": ("midi_rewrite",), "midi_note_ticks": ("midi_note_ticks",),
    "midi_busy_hits": ("midi_busy_hits",), "midi_gather": ("midi_gather",),
    "midi_index": ("midi_index",), "midi_close": ("midi_close",), "midi_grid": ("midi_grid",),
    "midi_halve": ("midi_halve",), "midi_cover": ("midi_cover",), "midi_merge_loud": ("midi_merge_loud",),
    "midi_cover_many": ("midi_cover_many",), "loaded_pixels": ("loaded_pixels",), "all_tops": ("all_tops",),
    "play_read": ("play_read",), "play_programs": ("play_programs",), "play_order": ("play_order",),
    "play_order_count": ("play_order_count",), "play_order_place": ("play_order_place",), "play_hist": ("play_hist",),
    "play_stamp": ("play_stamp",), "play_condense": ("play_condense",), "play_stamp_pre": ("play_stamp_pre", "play_stamp_pre16"),
    "play_emit": ("play_emit",),
    "piece_track": ("piece_track",), "piece_held_ons": ("piece_held_ons",), "piece_held_head": ("piece_held_head",),
    "piece_note_ons": ("piece_note_ons",), "piece_runs_sort": ("piece_runs_sort",),
    "piece_runs_merge": ("piece_runs_merge",), "piece_counted_track": ("piece_counted_track",),
    "piece_order_ok": ("piece_order_ok",), "piece_open_at": ("piece_open_at",),
}
NOT_IN_ORDER = -10  # (note_stretches: the notes aren't in key / start order; Numba's -1)
BIG_GAPS = 4096  # (gap_ticks: anchors past this = written into arrays made in Python)
FACES_MANY = 2048  # (face_build: lines from which its slabs are shared out on half the cores)
BLOCK_MANY = 20000  # (block_notes: notes from which they're shared out on half the cores)
ROWS_MANY = 20000  # (row_bounds / key_wrap: notes from which they're shared out on half the cores)
HOME_SLICE = 32768  # (stir_home: points a call, so other loops get the pool's threads in between; past the
# library's 20,000 from which a call is shared out on the cores: smaller slices ran on one core, 7x slower)


def rows_of(out, m):
    """The first m of each row of out as separate arrays: views of out when little room is left unused (copying
    them costs as much as the loop on big pictures), else copies so a big mostly-empty out isn't kept alive."""
    if out.shape[1] - m <= max(out.shape[1] >> 3, 65536):
        return tuple(out[r, :m] for r in range(out.shape[0]))
    o = out[:, :m].copy()
    return tuple(o[r] for r in range(o.shape[0]))


class Wraps:
    """native.Loops' loops (self.x = the extension module, self.base = fastloops, self._again = the second try)."""

    # ---- the piano roll's note pictures (roll_draw)

    def paint_order(self, notes, by_start, rank, nranks, pics, cols, picgroup, ghost):
        n = len(by_start)
        s, e, key, color = np.empty(n, np.int64), np.empty(n, np.int64), np.empty(n, np.int16), np.empty(n, np.int32)
        first = np.empty(nranks + 1, np.int64)
        args = (notes, by_start, rank, nranks, pics, cols, picgroup, ghost, s, e, key, color, first)
        got = self.x.paint_order(*args)
        if got < 0 and (got := self._again("paint_order", got, args)) < 0:
            return self.base.paint_order(notes, by_start, rank, nranks, pics, cols, picgroup, ghost)
        return s, e, key, color, first, got

    def _count(self, s, first, b0, b1, t_lo, t_hi, long, t_short):
        args = (s, first, b0, b1, t_lo, t_hi, long, t_short)
        got = self.x.screen_count(*args)
        return got if got >= 0 else self._again("screen_count", got, args)

    # long, t_short: roll_draw.long_notes' places, and before t_short only those are looked at (the others there
    # end too early to show: the same pictures; left out (recorded calls) = all looked at). The twins look at all.
    def order_screen(self, s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2,
                     long=NO_LONG, t_short=-np.inf):
        cnt = self._count(s, first, b0, b1, t_lo, t_hi, long, t_short)
        if cnt >= 0:
            out = np.empty((4, cnt), np.int64)
            args = (s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2, long, t_short, out)
            m = self.x.order_screen(*args)
            if m >= 0 or (m := self._again("order_screen", m, args)) >= 0:
                return out[0, :m], out[1, :m], out[2, :m], out[3, :m]
        return self.base.order_screen(s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2,
                                      long, t_short)

    def order_rects(self, s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2, left, right,
                    keys, row0, row1, long=NO_LONG, t_short=-np.inf):
        cnt = self._count(s, first, b0, b1, t_lo, t_hi, long, t_short)
        if cnt >= 0:
            out = np.empty((5, cnt), np.int64)
            args = (s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2, long, t_short, left,
                    right, keys, row0, row1, out)
            m = self.x.order_rects(*args)
            if m >= 0 or (m := self._again("order_rects", m, args)) >= 0:
                return rows_of(out, m)
        return self.base.order_rects(s, e, key, color, first, b0, b1, t_lo, t_hi, ax, bx, kb, w, shown, clip, c0, c2,
                                     left, right, keys, row0, row1, long, t_short)

    def last_on_pixels(self, x0, x1, key, color, left, right, keys, row0, row1, out=None):
        kept = out is not None and out.shape[0] == 5 and out.shape[1] >= len(x0)  # (the caller's room, used again)
        if not kept:
            out = np.empty((5, len(x0)), np.int64)
        args = (x0, x1, key, color, left, right, keys, row0, row1, out)
        m = self.x.last_on_pixels(*args)
        if m >= 0 or (m := self._again("last_on_pixels", m, args)) >= 0:
            return tuple(out[r, :m] for r in range(5)) if kept else rows_of(out, m)
        return self.base.last_on_pixels(x0, x1, key, color, left, right, keys, row0, row1)

    def vel_bars(self, s, e, vel, layer, ax, bx, iw, ys, n, half, top, out=None):
        out = np.empty((4, len(s)), np.int64)
        args = (s, e, vel, layer, ax, bx, iw, ys, n, half, top, out)
        m = self.x.vel_bars(*args)
        if m >= 0 or (m := self._again("vel_bars", m, args)) >= 0:
            return rows_of(out, m)
        return self.base.vel_bars(s, e, vel, layer, ax, bx, iw, ys, n, half, top)  # (top's minimums: the same again)

    def near_grid(self, p, ab, ln, key, seg, q, qc, g, w, cell, best_i, best_f):
        args = (p, ab, ln, key, seg, q, qc, g, w, cell, best_i, best_f)
        got = self.x.near_grid(*args)
        if got < 0 and self._again("near_grid", got, args) < 0:
            self.base.near_grid(*args)

    def liquify_rects(self, on, slot, rank, colour, x0, x1, key, vq, out=None):
        n = len(on)  # (out: room (4, at least n) to use again, the caller's; fresh memory faults in page by page)
        if out is None or out.shape[0] != 4 or out.shape[1] < n:
            out = np.empty((4, n), np.int64)
        args = (on, slot, rank, colour, x0, x1, key, vq, out)
        got = self.x.liquify_rects(*args)
        if got >= 0 or (got := self._again("liquify_rects", got, args)) >= 0:
            return out[0, :n], out[1, :n], out[2, :n], out[3, :n]
        return self.base.liquify_rects(on, slot, rank, colour, x0, x1, key, vq)

    def note_top(self, top_px, half, kb, top, w, h, x0, y0, x1, y1, color, shade):
        args = (top_px, half, kb, top, w, h, x0, y0, x1, y1, color, shade)
        got = self.x.note_top(*args)
        if got < 0 and self._again("note_top", got, args) < 0:
            self.base.note_top(*args)

    def paint_notes(self, img, kb, top, w, h, x0, y0, x1, y1, color, rgb, shade):
        args = (img, kb, top, w, h, x0, y0, x1, y1, color, rgb, shade)
        got = self.x.paint_notes(*args)
        if got < 0 and self._again("paint_notes", got, args) < 0:
            self.base.paint_notes(*args)

    # ---- the note engine (engine.py, roll_draw.ring_parts, domino_clip)

    def overlap_order(self, notes):
        n = len(notes)
        group, order = np.empty(n, np.int64), np.empty(n, np.int64)
        args = (notes, group, order)
        got = self.x.overlap_order(*args)
        if got < 0 and (got := self._again("overlap_order", got, args)) < 0:
            return self.base.overlap_order(notes)
        return (group, order) if got else (np.zeros(0, np.int64), np.zeros(0, np.int64))

    def overlap_sweep(self, notes, order, group):
        out = np.empty((len(order), notes.shape[1]), np.int64)
        args = (notes, order, group, out)
        m = self.x.overlap_sweep(*args)
        if m < 0 and (m := self._again("overlap_sweep", m, args)) < 0:
            return self.base.overlap_sweep(notes, order, group)
        return out, m

    def note_stretches(self, notes, by_key, owner, order):
        out = np.empty((len(notes), 4), np.int64)
        args = (notes, by_key, owner, order, out)
        m = self.x.note_stretches(*args)
        if m < 0 and m != NOT_IN_ORDER and (m := self._again("note_stretches", m, args)) < 0 and m != NOT_IN_ORDER:
            return self.base.note_stretches(notes, by_key, owner, order)
        return (out[:0], -1) if m == NOT_IN_ORDER else (out, m)

    def radix_order(self, k, bits):
        n = len(k)
        order, o2 = np.arange(n, dtype=np.int64), np.empty(n, np.int64)
        args = (k, bits, order, o2)
        got = self.x.radix_order(*args)
        if got < 0 and (got := self._again("radix_order", got, args)) < 0:
            return self.base.radix_order(k, bits)
        return o2 if got else order

    def ring_runs(self, s, e, k, order, gap, big):
        out = np.empty((3, len(order)), np.int64)
        name = "ring_runs_int" if isinstance(gap, (int, np.integer)) else "ring_runs"
        args = (s, e, k, order, gap, big, out)
        m = getattr(self.x, name)(*args) if len(order) else -1
        if m < 0 and (not len(order) or (m := self._again(name, m, args)) < 0):
            return self.base.ring_runs(s, e, k, order, gap, big)
        return out[0, :m], out[1, :m], out[2, :m]

    def clash_pairs(self, items, n, most):
        got = self.x.clash_pairs(items, n, most)
        if got < 0 and (got := self._again("clash_pairs", got, (items, n, most))) < 0:
            return self.base.clash_pairs(items, n, most)
        if got == 0:
            e = np.zeros(0, np.int64)
            return e, e, False
        pa, pb = np.empty(got >> 1, np.int64), np.empty(got >> 1, np.int64)
        if self.x.take2(pa, pb) < 0:  # (never handed over: pa / pb would be whatever was in that memory)
            return self.base.clash_pairs(items, n, most)
        return pa, pb, True

    def turn_sample(self, flat, skey, send, g, lo_k, hi_k, n, many):
        args = (flat, skey, send, g, lo_k, hi_k, n, many)
        got = self._tuple("turn_sample", args)
        return got if got is not None else self.base.turn_sample(*args)

    def stop_pieces(self, o, place, a, b, v, e, reach, top, last, hr, hi):
        args = (o, place, a, b, v, e, reach, top, last, hr, hi)
        got = self.x.stop_pieces(*args)
        if got < 0 and (got := self._again("stop_pieces", got, args)) < 0:
            return self.base.stop_pieces(*args)
        return got

    def turn_layers(self, s, e, k, first, over, lay):
        args = (s, e, k, first, over, lay)
        got = self.x.turn_layers(*args)
        if got < 0:
            got = self._again("turn_layers", got, args)
            if got < 0:
                got = self.base.turn_layers(*args)
        return got

    def any_overlap(self, notes, g, ng):
        got = self.x.any_overlap(notes, g, ng)
        if got < 0:
            got = self._again("any_overlap", got, (notes, g, ng))
        return got

    def clash_levels(self, rows, offs, out):
        args = (rows, offs, out)
        got = self.x.clash_levels(*args)
        if got < 0 and self._again("clash_levels", got, args) < 0:
            self.base.clash_levels(*args)

    # ---- Recolour / Stir / Liquify (recolour.py, liquify.py): each spot on its own, the _one ones on one core

    def _run(self, name, args, fallback):  # (fallback: the fastloops name)
        """An in-place loop: the extension's name(*args), else (it didn't run) fallback(*args[:-1])."""
        got = getattr(self.x, name)(*args)
        if got < 0 and self._again(name, got, args) < 0:
            getattr(self.base, fallback)(*args[:-1])

    def stir_nearest(self, keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own, out):
        self._run("stir_nearest", (keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own, out, True),
                  "stir_nearest")

    def stir_nearest_one(self, keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own, out):
        self._run("stir_nearest", (keys, first, last, line, ms, nk, nm, o, base, top, gap, mid, key, own, out, False),
                  "stir_nearest_one")

    def stir_wrap(self, keys, a, b, mid, key, out):
        self._run("stir_wrap", (keys, a, b, mid, key, out, True), "stir_wrap")

    def stir_wrap_one(self, keys, a, b, mid, key, out):
        self._run("stir_wrap", (keys, a, b, mid, key, out, False), "stir_wrap_one")

    def stir_bounce(self, keys, a, b, mid, key, out):
        self._run("stir_bounce", (keys, a, b, mid, key, out, True), "stir_bounce")

    def stir_bounce_one(self, keys, a, b, mid, key, out):
        self._run("stir_bounce", (keys, a, b, mid, key, out, False), "stir_bounce_one")

    def stir_home(self, qx, qy, fp, ip, steps, eps):
        """shape_bend.StirBend's way back for every point (its guess + solve's Newton steps): (x, y, how far each
        still is from home), or None = not run (that NumPy code, the twin). Not in NEEDS."""
        f = getattr(self.x, "stir_home", None)
        if f is None:
            return None
        qx, qy = np.ascontiguousarray(qx, np.float64), np.ascontiguousarray(qy, np.float64)
        n = len(qx)
        ox, oy, err = np.empty(n), np.empty(n), np.empty(n)
        steps, eps = int(steps), float(eps)
        # (in slices: the piano roll's painting shares the pool's threads and gets its turn between them; one call
        # for a strong stir on a big shape held it up for seconds. Each point on its own: the very same numbers)
        a = 0
        while True:
            b = a + HOME_SLICE if n - a >= 2 * HOME_SLICE else n  # (the rest joins the last slice: never a small one)
            if f(qx[a:b], qy[a:b], fp, ip, steps, eps, ox[a:b], oy[a:b], err[a:b], True) < 0:
                return None
            if b >= n:
                return ox, oy, err
            a = b

    def liquify_sample(self, a, x, y, out):
        self._run("liquify_sample", (a, x, y, out, True), "liquify_sample")

    def liquify_sample_one(self, a, x, y, out):
        self._run("liquify_sample", (a, x, y, out, False), "liquify_sample_one")

    def warp_newton(self, P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx, by,
                    best):
        self._run("warp_newton", (P, px, py, smooth, lx, ly, sx, sy, bounds, has_b, steps, give_step, give_far, bx,
                                  by, best, True), "warp_newton")

    def warp_exact(self, P, smooth, lx, ly, a, near, x, y, steps, ox, oy):
        self._run("warp_exact", (P, smooth, lx, ly, a, near, x, y, steps, ox, oy, True), "warp_exact")

    def warp_bend(self, P, smooth, lx, ly, x, y, ox, oy):
        self._run("warp_bend", (P, smooth, lx, ly, x, y, ox, oy, True), "warp_bend")

    def warp_soft(self, at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base,
                  top, gap, now, out):
        self._run("warp_soft", (at, idx, x, y, ox, oy, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o,
                                base, top, gap, now, out, True), "warp_soft")

    def warp_soft2(self, at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base, top,
                   gap, now, P, smooth, lx, ly, near, steps, lazy, out):
        self._run("warp_soft2", (at, idx, x, y, a, c, fp, ring, tstart, ta, tb, keys, first, last, line, ms, o, base,
                                 top, gap, now, P, smooth, lx, ly, near, steps, lazy, out, True), "warp_soft2")

    def dice_mix(self, seed, c0, c1, c2, c3, out):
        args = (seed, c0, c1, c2, c3, out)
        got = self.x.dice_mix(*args)
        if got < 0 and self._again("dice_mix", got, args) < 0:
            self.base.dice_mix(*args)

    def recolour_apart(self, order, ss, e, old, new, pick, bstart, bsize, nc):
        args = (order, ss, e, old, new, pick, bstart, bsize, nc)
        got = self.x.recolour_apart(*args)
        if got < 0 and self._again("recolour_apart", got, args) < 0:
            self.base.recolour_apart(*args)

    # ---- MIDI bytes (midi_out), Image to notes (picture), areas (faces), Nested fill

    def _bytes(self, name, args):
        """A loop whose bytes the library keeps until asked: -> them, or None (it didn't run)."""
        n = getattr(self.x, name)(*args)
        if n < 0 and (n := self._again(name, n, args)) < 0:
            return None
        out = np.empty(n, np.uint8)
        return out if self.x.take_bytes(out) >= 0 else None  # (never handed over: whatever was in that memory)

    def midi_events(self, notes, rows, order, ch, most):
        out = self._bytes("midi_events", (notes, rows, order, ch, most))
        return out if out is not None else self.base.midi_events(notes, rows, order, ch, most)

    def midi_track(self, notes, rows, ch, most, bits):
        out = self._bytes("midi_track", (notes, rows, ch, most, bits))
        return out if out is not None else self.base.midi_track(notes, rows, ch, most, bits)

    def nearest(self, lab, cen):
        out = np.empty(len(lab), np.int64)
        got = self.x.nearest(lab, cen, out)
        if got < 0 and self._again("nearest", got, (lab, cen, out)) < 0:
            return self.base.nearest(lab, cen)
        return out

    def spread_line(self, a0, free, pal, pal_lab, strength, idx, err, line, lab, vals, clipped):
        args = (a0, free, pal, pal_lab, strength, idx, err, line, lab, vals, clipped)
        got = self.x.spread_line(*args)
        if got < 0 and (got := self._again("spread_line", got, args)) < 0:
            return self.base.spread_line(*args)
        return got

    def area_spots(self, x, y, levels, start, off, lab, outside, edge, ex, ey, es, x0, y0, x1, y1, eps):
        out = np.empty(len(x), np.int64)
        args = (x, y, levels, start, off, lab, outside, edge, ex, ey, es, x0, y0, x1, y1, eps, out)
        got = self.x.area_spots(*args)
        if got < 0 and self._again("area_spots", got, args) < 0:
            return self.base.area_spots(*args[:-1])
        return out

    def face_build(self, x0, y0, x1, y1, levels, hy, hx0, hx1, eps):
        """None = not run: faces.py's NumPy build (far quicker than the plain twin; so not in NEEDS, which would put
        the plain twin here when the library hasn't got it)."""
        if not hasattr(self.x, "face_build"):
            return None
        return self._tuple("face_build", (x0, y0, x1, y1, levels, hy, hx0, hx1, eps, len(x0) >= FACES_MANY))

    def clip_walk(self, body):
        """domino_clip.read_notes' walk of one copied track's items: (usual notes as rows (tick, gate, key,
        velocity, place), every other item as rows (tag, place, length)), or None = not run (read_notes' own walk).
        Not in NEEDS (that walk is the twin)."""
        if not hasattr(self.x, "clip_walk"):
            return None
        got = self.x.clip_walk(np.frombuffer(body, np.uint8))
        return None if got.__class__ is int else got

    def rides_walk(self, raw):
        """passengers.rides_of's walk of the packed CCs: rows (tick, track, tag, body start, body length), or None =
        not run / cut off (rides_of's own walk). Not in NEEDS."""
        if not hasattr(self.x, "rides_walk"):
            return None
        b = np.frombuffer(raw, np.uint8)
        n = self.x.rides_walk(b, NO_ROWS)  # (counted first: room for exactly these, hunt 2026-12-18)
        if n < 0:
            return None
        rows = np.empty((n, 5), np.int64)
        return rows if self.x.rides_walk(b, rows) == n else None

    def byte_runs(self, src, start, length, out):
        """domino_clip.with_cc's runs of src into out one after another -> True, or None = not run (with_cc's own
        way). Not in NEEDS."""
        if not hasattr(self.x, "byte_runs"):
            return None
        return True if self.x.byte_runs(src, start, length, out) >= 0 else None

    def row_bounds(self, k, a, b, d):
        """recolour.Rows' (keys, np.minimum.at of a, np.maximum.at of b, np.minimum.at of d per key row), or None =
        not run (Rows' NumPy way, the same numbers). Not in NEEDS (NumPy's way is the twin)."""
        if not hasattr(self.x, "row_bounds"):
            return None
        got = self.x.row_bounds(np.ascontiguousarray(k, np.int64), np.ascontiguousarray(a, np.float64),
                                np.ascontiguousarray(b, np.float64), np.ascontiguousarray(d, np.float64),
                                len(k) >= ROWS_MANY)
        return None if got.__class__ is int else got

    def unique_keep(self, a, kc):
        """engine.unique_index for whole-number note rows (kc = the key column): the rows kept, or None = not run
        (its NumPy way, the same rows)."""
        if not hasattr(self.x, "unique_keep"):
            return None
        a = np.ascontiguousarray(a, np.int64)
        keep = np.empty(len(a), np.uint8)
        got = self.x.unique_keep(a, kc, keep, len(a) >= ROWS_MANY)
        if got < 0:
            return None
        return np.arange(len(a)) if got == len(a) else np.flatnonzero(keep)

    def repeat_rows(self, k, s, e, keys, starts, ends):
        """recolour.repeat_ends' (bw, lo, hi, lo2, hi2) rows as one (5, rows) array, or None = not run (its NumPy
        way, the same numbers)."""
        if not hasattr(self.x, "repeat_rows") or not len(keys):
            return None
        f = np.float64
        out = np.empty((5, len(keys)), f)
        got = self.x.repeat_rows(np.ascontiguousarray(k, np.int64), np.ascontiguousarray(s, f),
                                 np.ascontiguousarray(e, f), np.ascontiguousarray(keys, np.int64),
                                 np.ascontiguousarray(starts, f), np.ascontiguousarray(ends, f), out,
                                 len(k) >= ROWS_MANY)
        return out if got >= 0 else None

    def chop_cut(self, a, origin, k0, reps, ps, pe, vk, vmode, keep, cycle, out):
        """chop._pieces for every note at once into out -> how many pieces, or None = not run (its NumPy way, the
        same notes). Not in NEEDS (NumPy's way is the twin)."""
        if not hasattr(self.x, "chop_cut"):
            return None
        f, i = np.float64, np.int64
        got = self.x.chop_cut(np.ascontiguousarray(a, i), np.ascontiguousarray(origin, f), np.ascontiguousarray(k0, i),
                              np.ascontiguousarray(reps, i), np.ascontiguousarray(ps, f), np.ascontiguousarray(pe, f),
                              np.ascontiguousarray(vk, f), int(vmode), float(keep), float(cycle), out)
        return got if got >= 0 else None

    # ---- Fit bar lines on long songs (bars.rs; tempo_file's own Python is the twin: not in NEEDS)

    def fit_bars(self, ms, dk, kk, tt, bars, lengths, nudge, most, state):
        """tempo_file._fit_bar_lines' walk over one piece of gaps -> each gap's nudge (ticks, in ms' order), or None
        = not run. state = [carry, last bar] (int64 array of 2) from the piece before, handed on in place."""
        if not hasattr(self.x, "fit_bars_from"):
            return None
        i, n = np.int64, len(ms)
        share, up, down, order = np.zeros(n, i), np.empty(n, i), np.empty(n, i), np.empty(n, i)
        got = self.x.fit_bars_from(np.ascontiguousarray(ms, i), np.ascontiguousarray(dk, i),
                                   np.ascontiguousarray(kk, i), np.ascontiguousarray(tt, i),
                                   np.ascontiguousarray(bars, i), np.ascontiguousarray(lengths, i), float(nudge),
                                   int(most), share, up, down, order, state)
        return share if got >= 0 else None

    def written_lines(self, fl, lengths, carry_most):
        """tempo_file._written_lines -> (written lines, moved, unfit) or None = not run."""
        if not hasattr(self.x, "written_lines"):
            return None
        i = np.int64
        fl = np.ascontiguousarray(fl, i)
        w, moved, unfit, counts = fl.copy(), np.empty(len(fl), i), np.empty(len(fl), i), np.zeros(2, i)
        if self.x.written_lines(fl, np.ascontiguousarray(lengths, i), int(carry_most), w, moved, unfit, counts) < 0:
            return None
        return w, moved[:counts[0]].tolist(), unfit[:counts[1]].tolist()

    def bar_sigs(self, lines, bars, stop, own_s, own_top, own_pow, ppq, longest, prev=None):
        """tempo_file._signatures' walk over bars 0..stop, from prev (the signature written before them, None =
        none) -> (rows (n, 3), unfit ticks, (prev top, prev power) or None) or None."""
        f = getattr(self.x, "bar_sigs_from", None)
        if f is None:
            return None
        i = np.int64
        out, unfit, counts = np.empty(6 * (stop + 1), i), np.empty(stop + 1, i), np.zeros(4, i)
        state = np.array([-1, -1] if prev is None else prev, i)
        if f(np.ascontiguousarray(lines, i), np.ascontiguousarray(bars, i), int(stop), np.ascontiguousarray(own_s, i),
             np.ascontiguousarray(own_top, i), np.ascontiguousarray(own_pow, i), int(ppq), int(longest), out, unfit,
             counts, state) < 0:
            return None
        prev = None if counts[2] < 0 else (int(counts[2]), int(counts[3]))
        return out[:3 * counts[0]].reshape(-1, 3).copy(), unfit[:counts[1]].copy(), prev

    def flat_gaps(self, j, last, total, k, least, curved, reach, safe_reach, lens, vals):
        """tempo_file._long_gaps' flat gaps from j (k changed in place) -> (j, last, runs written), or None."""
        f = getattr(self.x, "flat_gaps", None)
        if f is None:
            return None
        res = np.zeros(3, np.int64)
        if f(int(j), int(last), total, k, least, curved, int(reach), int(safe_reach), lens, vals, 0, res) < 0:
            return None
        return int(res[0]), int(res[1]), int(res[2])

    def outline_notes(self, pts, offs, closed, ppq):
        """custom.paths_outline's notes before keep_longest ((n, 3) rows), or None = not run (its NumPy way, the
        same notes). Not in NEEDS (NumPy's way is the twin)."""
        if not hasattr(self.x, "outline_notes"):
            return None
        got = self._tuple("outline_notes", (np.ascontiguousarray(pts, np.float64).reshape(-1),
                                            np.ascontiguousarray(offs, np.int64),
                                            np.ascontiguousarray(closed, bool).view(np.uint8), float(ppq)))
        return None if got is None else got[0].reshape(-1, 3)

    def row_gaps(self, notes, order):
        """sustain.row_order's gaps (+ gateflip's exact copies: 1 = same start, end, key as the note before in
        order), or None = not run (the NumPy way)."""
        if not hasattr(self.x, "row_gaps"):
            return None
        gap, dup = np.empty(len(order), np.int64), np.empty(len(order), np.uint8)
        got = self.x.row_gaps(np.ascontiguousarray(notes, np.int64), np.ascontiguousarray(order, np.int64), gap, dup)
        return (gap, dup.view(bool)) if got >= 0 else None

    def run_mirror(self, notes, order, gap, dup, usual, carry):
        """gateflip.mirrored_runs' notes, or None = not run (its NumPy way, the same notes)."""
        if not hasattr(self.x, "run_mirror"):
            return None
        notes = np.ascontiguousarray(notes, np.int64)
        out = np.empty_like(notes)
        got = self.x.run_mirror(notes, np.ascontiguousarray(order, np.int64), np.ascontiguousarray(gap, np.int64),
                                np.ascontiguousarray(dup).view(np.uint8), int(usual), bool(carry), out)
        return out if got >= 0 else None

    def key_wrap(self, key, base, h):
        """recolour.Rows.key_wrapped's numbers, or None = not run (its NumPy way)."""
        if not hasattr(self.x, "key_wrap"):
            return None
        key = np.ascontiguousarray(key, np.float64)
        out = np.empty(len(key), np.float64)
        return out if self.x.key_wrap(key, float(base), float(h), out, len(key) >= ROWS_MANY) >= 0 else None

    def block_notes(self, rows, g):
        """custom.block_notes' pieces of (start, end, key, velocity, track) rows in the box g -> (pieces, 5) rows, or
        None = not run (odd input, or a library without it): custom.py's NumPy way, the same notes. Not in NEEDS
        (no plain twin: NumPy's way is the twin)."""
        if not hasattr(self.x, "block_fill"):
            return None
        rows = np.ascontiguousarray(rows, np.int64)
        g = np.ascontiguousarray(g, np.float64)
        many = len(rows) >= BLOCK_MANY
        cnt = np.empty(len(rows), np.int64)
        total = self.x.block_count(rows, g, cnt, many)
        if total < 0:
            return None
        offs = np.cumsum(cnt) - cnt
        out = np.empty((total, 5), np.int64)
        return out if self.x.block_fill(rows, g, offs, out, many) >= 0 else None

    def band_all(self, ax, ay, bx, by, length, ys, shift, lkey, in_off, in_lo, in_hi, rs, ppq, per):
        args = (ax, ay, bx, by, length, ys, shift, lkey, in_off, in_lo, in_hi, rs, ppq, per)
        got = self._tuple("band_all", args)
        return got if got is not None else self.base.band_all(*args)

    def rows_fill(self, xa, ya, xb, yb, lp, q0, q1, ppq, wind):
        args = (xa, ya, xb, yb, lp, q0, q1, ppq, wind)
        got = self._tuple("rows_fill", args)
        return got if got is not None else self.base.rows_fill(*args)

    def cut_rows(self, s, e, k, ok, os_, oe, out):
        args = (s, e, k, ok, os_, oe, out)
        got = self.x.cut_rows(*args)
        if got < 0 and (got := self._again("cut_rows", got, args)) < 0:
            return self.base.cut_rows(*args)
        return got

    def box_rows(self, xs, ys, lo, cnt, out):
        args = (xs, ys, lo, cnt, out)
        got = self.x.box_rows(*args)
        if got < 0 and (got := self._again("box_rows", got, args)) < 0:
            return self.base.box_rows(*args)
        return got

    def edge_rows(self, ms, me, mr, run, full, sp_row, sp_a, sp_b, most, least, stretch, n_in, out):
        args = (ms, me, mr, run, full, sp_row, sp_a, sp_b, most, least, stretch, n_in, out)
        got = self.x.edge_rows(*args)
        if got < 0 and (got := self._again("edge_rows", got, args)) < 0:
            return self.base.edge_rows(*args)
        return got

    def sliver_hosts(self, s, e, r, fp, most, g, gf, h, keep):
        args = (s, e, r, fp, most, g, gf, h, keep)
        got = self.x.sliver_hosts(*args)
        if got < 0 and (got := self._again("sliver_hosts", got, args)) < 0:
            return self.base.sliver_hosts(*args)
        return got

    def short_pieces(self, bs, be, bk, rs, re, rk, rd, least):
        args = (bs, be, bk, rs, re, rk, rd, least)
        got = self._tuple("short_pieces", args)
        return got if got is not None else self.base.short_pieces(*args)

    def band_rows(self, ax, ay, bx, by, length, ys, first, n, r, row_out, lo_out, hi_out):
        args = (ax, ay, bx, by, length, ys, first, n, r, row_out, lo_out, hi_out)
        m = self.x.band_rows(*args)
        if m < 0 and (m := self._again("band_rows", m, args)) < 0:
            return self.base.band_rows(*args)
        return m

    def pen_rows(self, edges, clips, ys, first, n):
        """notes/pen.py band_rows' loop: (row, lo, hi) of the joined stretches, or None = not run (pen.py's NumPy
        way, _pen_rows_np: the same numbers). Not in NEEDS (NumPy's way is the twin)."""
        if not hasattr(self.x, "pen_rows"):
            return None
        total = int(n.sum())
        row, lo, hi = np.empty(total, np.int64), np.empty(total), np.empty(total)
        m = self.x.pen_rows(edges, clips, ys, first, n, row, lo, hi)
        return None if m < 0 else (row[:m], lo[:m], hi[:m])

    def field_dist(self, ax, ay, bx, by, xs, ys, reach, block, dist):
        args = (ax, ay, bx, by, xs, ys, reach, block, dist)
        got = self.x.field_dist(*args)
        if got < 0 and self._again("field_dist", got, args) < 0:
            self.base.field_dist(*args)

    def blend_heat(self, *args):
        got = self.x.blend_heat(*args)
        if got < 0 and self._again("blend_heat", got, args) < 0:
            self.base.blend_heat(*args)

    def dc_block(self, x, c, z):
        got = self.x.dc_block(x, c, z)
        if got < 0 and self._again("dc_block", got, (x, c, z)) < 0:
            self.base.dc_block(x, c, z)

    # ---- Hz bass (hzbass, hz_grid.KeyGrid.made_fast)

    def _tuple(self, name, args):
        """A loop handing back new arrays: its tuple, or None (it didn't run)."""
        got = getattr(self.x, name)(*args)
        if got.__class__ is int:
            got = self._again(name, got, args)
            if got.__class__ is int:
                return None
        return got

    def wave_fill(self, starts, a, b, sq0, wo, out):
        args = (starts, a, b, sq0, wo, out)
        got = self.x.wave_fill(*args)
        if got < 0 and self._again("wave_fill", got, args) < 0:
            self.base.wave_fill(*args)

    def bez_solve(self, x, x0, c1x, c2x, x1, v0, c1v, c2v, v1, rounds, out):
        args = (x, x0, c1x, c2x, x1, v0, c1v, c2v, v1, rounds, out)
        got = self.x.bez_solve(*args)
        if got < 0 and self._again("bez_solve", got, args) < 0:
            self.base.bez_solve(*args)

    def note_ends(self, s, e, k, stick, mode, beats, pct, pct_int, wv, wf, big):
        res = np.empty(len(s), np.int64)
        args = (s, e, k, stick, mode, beats, pct, pct_int, wv, wf, big, res)
        got = self.x.note_ends(*args)
        if got < 0 and self._again("note_ends", got, args) < 0:
            return self.base.note_ends(*args[:-1])
        return res

    def hz_expand(self, runs_sel, copy_sel, scale_c, n_run, off_run, prev_run, moves_run, pos_len, x, off_pitch, opf,
                  vf, W, S):
        args = (runs_sel, copy_sel, scale_c, n_run, off_run, prev_run, moves_run, pos_len, x, off_pitch, opf, vf, W, S)
        got = self._tuple("hz_expand", args)
        return got if got is not None else self.base.hz_expand(*args)

    def hz_late(self, part, number, src, w, s, hits, has_trace, x, slant, groups, noisy_f, P):
        args = (part, number, src, w, s, hits, has_trace, x, slant, groups, noisy_f, P)
        got = self._tuple("hz_late", args)
        if got is None:
            return self.base.hz_late(*args)
        return got if len(got) == 10 else (part, number, src, w, s) + got

    def hz_finish(self, part, number, src, w, st0, late, nsrc, noisy_p, place, drawn, until_p, gains_sel, has_loud,
                  has_wah, hv, vol_f, lev, oct_f, own_f, layer_f, lim_f, loud_sw, c1, tf, soft_thr):
        args = (part, number, src, w, st0, late, nsrc, noisy_p, place, drawn, until_p, gains_sel, has_loud, has_wah,
                hv, vol_f, lev, oct_f, own_f, layer_f, lim_f, loud_sw, c1, tf, soft_thr)
        name = "hz_finish_i" if getattr(lim_f, "dtype", None) == np.int64 else "hz_finish"
        got = self._tuple(name, args)
        return got if got is not None else self.base.hz_finish(*args)

    # ---- Keep timing's file tempos (tempo_file)

    def gap_ticks(self, a, e, ts, bs, drawn, was, u, most):
        args = (a, e, ts, bs, drawn, was, u, most)
        if len(ts) + len(bs) > BIG_GAPS and (room := self.x.gap_room(a, e, ts, bs)) > BIG_GAPS:
            # (a big part: written straight into arrays made here, as Numba does; copying them out afterwards cost
            # 1.3x Numba's time)
            n, total, k, dense = (np.empty(room, np.int64), np.empty(room - 1, np.int64),
                                  np.empty(room - 1, np.int64), np.empty(room - 1, np.int64))
            got = self.x.gap_ticks_into(*args, n, total, k, dense)
            if got >= 0:
                c, nd = got & 0xFFFFFFFF, got >> 32
                return n[:c], total[:c - 1], k[:c - 1], dense[:nd]
        got = self._tuple("gap_ticks", args)
        return got if got is not None else self.base.gap_ticks(*args)

    def gap_plan(self, j, last, a, n, total, k, drawn, pref, every, most, safe_reach, pair_reach, lens, vals, pos,
                 got):
        args = (j, last, a, n, total, k, drawn, pref, every, most, safe_reach, pair_reach, lens, vals, pos, got)
        r = self.x.gap_plan(*args)  # (-> (gaps, last, pos), made in Rust: no array a call)
        if r.__class__ is int:
            r = self._again("gap_plan", r, args)
            if r.__class__ is int:
                return self.base.gap_plan(*args)
        return r

    def carry_blocks(self, wl, ll, m, safe_reach):
        """tempo_safe.fit_block_runs' carry loop over the first m blocks -> (values list, their ticks x us), or None
        = not run (that Python loop, the twin: the same values). Not in NEEDS."""
        if not hasattr(self.x, "carry_blocks"):
            return None
        vals, res = np.empty(m, np.int64), np.zeros(2, np.int64)
        got = self.x.carry_blocks(np.ascontiguousarray(wl, np.float64), np.ascontiguousarray(ll, np.int64),
                                  int(safe_reach), vals, res)
        return (vals.tolist(), int(res[1]) << 62 | int(res[0])) if got >= 0 else None

    def nearest_safe(self, x, safe_reach):
        """tempo_safe.nearest_safe of a float64 array (any shape), or None = not run (that NumPy function, the
        twin). Not in NEEDS."""
        f = getattr(self.x, "nearest_safe_arr", None)
        if f is None:
            return None
        flat = np.ascontiguousarray(x, np.float64).ravel()
        out = np.empty(len(flat), np.int64)
        return out.reshape(np.shape(x)) if f(flat, int(safe_reach), out) >= 0 else None

    def pair_runs(self, n, target, reach, safe_reach, out):
        """tempo_safe.flat_pair_runs (n < 2^39, target < 2^53) into out[:3] -> 0 / 1 (None), or negative = not run
        (that Python function, the twin). Not in NEEDS."""
        f = getattr(self.x, "pair_runs", None)
        return -1 if f is None else f(n, target, reach, safe_reach, out)

    # ---- Load MIDI's byte loops (midi_scan): -> where each stopped

    def _at(self, name, args):
        """A loop returning a place: it, or None (it didn't run)."""
        got = getattr(self.x, name)(*args)
        if got < 0 and (got := self._again(name, got, args)) < 0:
            return None
        return got

    def midi_walk(self, b, p, end, final, rest, st, cnt):  # (straight: small calls, the helper cost ~0.1 us)
        got = self.x.midi_walk(b, p, end, final, rest, st, cnt)
        if got < 0 and (got := self._again("midi_walk", got, (b, p, end, final, rest, st, cnt))) < 0:
            return self.base.midi_walk(b, p, end, final, rest, st, cnt)
        return got

    def midi_rewrite(self, b, p, end, final, bp_n, bp_f, use_map, drop, ins_t, ins_at, ins_b, out, o, st, base, skip,
                     chan=-1, keep=0xFFFF, meta=1):
        res = np.empty(2, np.int64)
        args = (b, p, end, final, bp_n, bp_f, use_map, drop, ins_t, ins_at, ins_b, out, o, st, base, skip, chan, keep,
                meta, res)
        if self._at("midi_rewrite", args) is None:
            return self.base.midi_rewrite(*args[:-1])
        return int(res[0]), int(res[1])

    def midi_note_ticks(self, b, p, end, final, mark, base, st):
        got = self.x.midi_note_ticks(b, p, end, final, mark, base, st)
        if got < 0 and (got := self._again("midi_note_ticks", got, (b, p, end, final, mark, base, st))) < 0:
            return self.base.midi_note_ticks(b, p, end, final, mark, base, st)
        return got

    def midi_busy_hits(self, b, p, end, base, skip, t_stop, st, cnt, since, lane_at, own_s, own_e, own_top, hit, bp_n,
                       bp_f, use_map):
        args = (b, p, end, base, skip, t_stop, st, cnt, since, lane_at, own_s, own_e, own_top, hit, bp_n, bp_f,
                use_map)
        got = self._at("midi_busy_hits", args)
        return got if got is not None else self.base.midi_busy_hits(*args)

    def midi_gather(self, b, p, end, base, skip, t0, t1, k0, k1, chans, st, old, newer, head, tail, nxt, o_s, o_e, o_k,
                    o_v, o_on, o_off, o_was):
        args = (b, p, end, base, skip, t0, t1, k0, k1, chans, st, old, newer, head, tail, nxt, o_s, o_e, o_k, o_v,
                o_on, o_off, o_was)
        got = self._at("midi_gather", args)
        return got if got is not None else self.base.midi_gather(*args)

    # ---- Load MIDI's index and pictures (midi_index, roll_loaded, track_list)

    def _do(self, name, args):
        """An in-place loop: True when it ran (else the caller uses fastloops')."""
        got = getattr(self.x, name)(*args)
        return got >= 0 or self._again(name, got, args) >= 0

    def midi_index(self, b, p, end, at, G, ix, q_hd, q_tl, q_rl, q_pos, q_vel, opened, pt, pn, pw, cp_off, cp_tick,
                   cp_run, cp_ent, e_q, e_cnt, e_end, e_vel, e_nx, cov, edg, chn, m_tick, m_type, m_len, m_data,
                   c_tick, c_code, ccn):
        args = (b, p, end, at, G, ix, q_hd, q_tl, q_rl, q_pos, q_vel, opened, pt, pn, pw, cp_off, cp_tick, cp_run,
                cp_ent, e_q, e_cnt, e_end, e_vel, e_nx, cov, edg, chn, m_tick, m_type, m_len, m_data, c_tick, c_code,
                ccn)
        got = self._tuple("midi_index", args)
        return got if got is not None else self.base.midi_index(*args)

    def midi_close(self, ix, G, q_hd, q_rl, opened, pt, pn, pw, e_end, e_nx, cov, edg):
        args = (ix, G, q_hd, q_rl, opened, pt, pn, pw, e_end, e_nx, cov, edg)
        if not self._do("midi_close", args):
            self.base.midi_close(*args)

    def midi_grid(self, cov, edg, glo, ghi, klo, khi, cnt, top, etop, track, pic, pf):
        args = (cov, edg, glo, ghi, klo, khi, cnt, top, etop, track, pic, pf)
        if not self._do("midi_grid", args):
            self.base.midi_grid(*args)

    def midi_halve(self, cnt, top, cnt2, top2):
        got = self.x.midi_halve(cnt, top, cnt2, top2)
        if got < 0 and self._again("midi_halve", got, (cnt, top, cnt2, top2)) < 0:
            self.base.midi_halve(cnt, top, cnt2, top2)

    def midi_cover(self, b, p, end, base, skip, st, cnt_q, first_q, vel_q, t1, close_at, ax, bx, W, k_lo, colour, tab,
                   nx, filled, marks, sq, sa, sb, sv, bd):
        args = (b, p, end, base, skip, st, cnt_q, first_q, vel_q, t1, close_at, ax, bx, W, k_lo, colour, tab, nx,
                filled, marks, sq, sa, sb, sv, bd)
        got = self._at("midi_cover", args)
        return got if got is not None else self.base.midi_cover(*args)

    def midi_merge_loud(self, tab, marks, ttab, tmarks, tnx, tfilled, ghost):
        args = (tab, marks, ttab, tmarks, tnx, tfilled, ghost)
        if not self._do("midi_merge_loud", args):
            self.base.midi_merge_loud(*args)

    def midi_cover_many(self, faint, klo, khi, starts, ends, e0s, e1s, cp_tick, cp_run, limits, lasts, buf, pos, eq,
                        ec, ev, skip, t1, ax, bx, W, k_lo, normal, behind, tab, nx, filled, marks, sq, sa, sb, sv,
                        cnt_q, first_q, vel_q, st, covered, bd):
        args = (faint, klo, khi, starts, ends, e0s, e1s, cp_tick, cp_run, limits, lasts, buf, pos, eq, ec, ev, skip,
                t1, ax, bx, W, k_lo, normal, behind, tab, nx, filled, marks, sq, sa, sb, sv, cnt_q, first_q, vel_q,
                st, covered, bd)
        got = self._at("midi_cover_many", args)
        return got if got is not None else self.base.midi_cover_many(*args)

    def loaded_pixels(self, img, x0, y0, tab, marks, c0, c1, kb, row0, row1, rgb):
        args = (img, x0, y0, tab, marks, c0, c1, kb, row0, row1, rgb)
        if not self._do("loaded_pixels", args):
            self.base.loaded_pixels(*args)

    def all_tops(self, top, data, offs, nrows, nbytes, pklo, glo, pf, cols, used, uoff, ids, x0, tpp, G, edges):
        args = (top, data, offs, nrows, nbytes, pklo, glo, pf, cols, used, uoff, ids, x0, tpp, G, edges)
        if not self._do("all_tops", args):
            self.base.all_tops(*args)

    # ---- playing a loaded MIDI (play_loaded, play_dense): called often, so each one straight (no helper call)

    def play_read(self, b, at, size, t1, tick, run, nxt, used, kn, out_t, out_m, out_k, n, base, sk, sk_i, sk_end,
                  count, opened, slot):
        args = (b, at, size, t1, tick, run, nxt, used, kn, out_t, out_m, out_k, n, base, sk, sk_i, sk_end, count,
                opened, slot)
        got = self.x.play_read(*args)
        if got < 0 and (got := self._again("play_read", got, args)) < 0:
            return self.base.play_read(*args)
        return got

    def play_programs(self, b, p, end, st):
        got = self.x.play_programs(b, p, end, st)
        if got < 0 and (got := self._again("play_programs", got, (b, p, end, st))) < 0:
            return self.base.play_programs(b, p, end, st)
        return got

    def play_order(self, ticks, ms, ks, base, span, out_t, out_m, out_k):
        args = (ticks, ms, ks, base, span, out_t, out_m, out_k)
        got = self.x.play_order(*args)
        if got < 0 and self._again("play_order", got, args) < 0:
            self.base.play_order(*args)

    def play_order_count(self, ticks, base, count):
        got = self.x.play_order_count(ticks, base, count)
        if got < 0 and self._again("play_order_count", got, (ticks, base, count)) < 0:
            self.base.play_order_count(ticks, base, count)

    def play_order_place(self, ticks, ms, ks, base, at, out_t, out_m, out_k):
        args = (ticks, ms, ks, base, at, out_t, out_m, out_k)
        got = self.x.play_order_place(*args)
        if got < 0 and self._again("play_order_place", got, args) < 0:
            self.base.play_order_place(*args)

    def play_hist(self, ms, trk, i0, i1, ticks, t_late, muted, tport, ports, synths, h):
        args = (ms, trk, i0, i1, ticks, t_late, muted, tport, ports, synths, h)
        got = self.x.play_hist(*args)
        if got < 0 and self._again("play_hist", got, args) < 0:
            self.base.play_hist(*args)

    def play_stamp(self, ms, trk, i0, i1, ticks, muted, tport, mt, ms_, mspt, base, rate, least, fr, out, tr, counts,
                   cp, tab_key, tab_gen, tab_at, head, tail, val, nxt, st):
        args = (ms, trk, i0, i1, ticks, muted, tport, mt, ms_, mspt, base, rate, least, fr, out, tr, counts, cp,
                tab_key, tab_gen, tab_at, head, tail, val, nxt, st)
        got = self.x.play_stamp(*args)
        if got < 0 and (got := self._again("play_stamp", got, args)) < 0:
            return self.base.play_stamp(*args)
        return got

    def play_condense(self, ts, ms, ks, tport, n, out_t, out_m, out_tr, out_cp, tab_key, tab_gen, tab_at, counts,
                      last_on):
        args = (ts, ms, ks, tport, n, out_t, out_m, out_tr, out_cp, tab_key, tab_gen, tab_at, counts, last_on)
        got = self.x.play_condense(*args)
        if got < 0 and (got := self._again("play_condense", got, args)) < 0:
            return self.base.play_condense(*args)
        return got

    def play_stamp_pre(self, ts, ms, trs, cps, t0, i0, i1, mt, ms_, mspt, base, rate, least, fr, out, tr, cp, counts,
                       dry, head, tail, val, nxt, st):
        args = (ts, ms, trs, cps, t0, i0, i1, mt, ms_, mspt, base, rate, least, fr, out, tr, cp, counts, dry, head,
                tail, val, nxt, st)
        # (a read-ahead part's copies: 2 bytes when all fit, else 4, play_dense.Part; 2026-11-25)
        name = "play_stamp_pre16" if cps.dtype == np.uint16 else "play_stamp_pre"
        got = getattr(self.x, name)(*args)
        if got < 0 and (got := self._again(name, got, args)) < 0:
            return self.base.play_stamp_pre(*args)
        return got

    def play_emit(self, ms, trk, i0, i1, ticks, t_late, muted, tport, ports, synths, thr, room, out, lens, three,
                  head, tail, val, nxt, st):
        args = (ms, trk, i0, i1, ticks, t_late, muted, tport, ports, synths, thr, room, out, lens, three, head, tail,
                val, nxt, st)
        got = self.x.play_emit(*args)
        if got < 0 and (got := self._again("play_emit", got, args)) < 0:
            return self.base.play_emit(*args)
        return got

    # ---- Rendered ahead's pieces of a loaded MIDI (ahead_loaded): one call a track a piece

    def piece_track(self, b, base, tick, run, t_pre, t_end, sk, cnt, vel, ontk, muted, newch, last, out, t_on, opn,
                    port, base_t, bars, bar_ch, ev_key, ev_sig, nev):
        args = (b, base, tick, run, t_pre, t_end, sk, cnt, vel, ontk, muted, newch, last, out, t_on, opn, port, base_t,
                bars, bar_ch, ev_key, ev_sig, nev)
        got = self.x.piece_track(*args)
        if got.__class__ is int:
            got = self._again("piece_track", got, args)
            if got.__class__ is int:
                return self.base.piece_track(*args)
        return got

    def piece_held_ons(self, b, base, tick, run, t_stop, sk, muted, need, off, tk, vl, pos):
        args = (b, base, tick, run, t_stop, sk, muted, need, off, tk, vl, pos)
        got = self.x.piece_held_ons(*args)
        if got < 0 and (got := self._again("piece_held_ons", got, args)) < 0:
            return self.base.piece_held_ons(*args)
        return got

    def piece_held_head(self, tk, qs, vl, newch, last, out):
        args = (tk, qs, vl, newch, last, out)
        got = self.x.piece_held_head(*args)
        if got.__class__ is int:
            got = self._again("piece_held_head", got, args)
            if got.__class__ is int:
                return self.base.piece_held_head(*args)
        return got

    def piece_note_ons(self, b, base, tick, run, t_stop, sk, muted, want, out_t, out_q, out_v):
        args = (b, base, tick, run, t_stop, sk, muted, want, out_t, out_q, out_v)
        got = self.x.piece_note_ons(*args)
        if got < 0 and (got := self._again("piece_note_ons", got, args)) < 0:
            return self.base.piece_note_ons(*args)
        return got

    def piece_runs_sort(self, key, sig, cnt, n, tk, ts, tc, bits):
        args = (key, sig, cnt, n, tk, ts, tc, bits)
        got = self.x.piece_runs_sort(*args)
        if got < 0 and (got := self._again("piece_runs_sort", got, args)) < 0:
            return self.base.piece_runs_sort(*args)
        return got

    def piece_runs_merge(self, ak, asg, ac, na, bk, bsg, bc, nb, ok, osg, oc):
        args = (ak, asg, ac, na, bk, bsg, bc, nb, ok, osg, oc)
        got = self.x.piece_runs_merge(*args)
        if got < 0 and (got := self._again("piece_runs_merge", got, args)) < 0:
            return self.base.piece_runs_merge(*args)
        return got

    def piece_counted_track(self, key, sig, cnt, n, port, rel, out):
        args = (key, sig, cnt, n, port, rel, out)
        got = self.x.piece_counted_track(*args)
        if got.__class__ is int:
            got = self._again("piece_counted_track", got, args)
            if got.__class__ is int:
                return self.base.piece_counted_track(*args)
        return got

    def piece_order_ok(self, key, sig, cnt, n, bar_ch):
        args = (key, sig, cnt, n, bar_ch)
        got = self.x.piece_order_ok(*args)
        if got < 0 and (got := self._again("piece_order_ok", got, args)) < 0:
            return self.base.piece_order_ok(*args)
        return got == 1

    def piece_open_at(self, key, sig, cnt, n, lim, wlim, take):
        args = (key, sig, cnt, n, lim, wlim, take)
        got = self.x.piece_open_at(*args)
        if got < 0 and (got := self._again("piece_open_at", got, args)) < 0:
            return self.base.piece_open_at(*args)
        return got
