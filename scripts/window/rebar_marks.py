"""The Conductor pane's EDITABLE time signature changes (PLAN.md stage C, user 2026-11-14; the record: rebar_edit.py).

No row of their own (user: "a whole row feels like a waste"): an editable change's time signature mark itself is a
dark purple line over the whole change, |—6/4————|, like the piano roll ruler's BPM-change lines, with a short
upright bar at each end (no arrows; stage D drags them). Pointed at: the line thicker, a tip ("Bar 5: 4/4 → 6/4 ·
tempo × 1.5"), the piano roll tinted over its bars and the ORIGINAL tempo dashed grey inside ("was 120").
Right-click: Edit this change… (the usual box, its numbers filled in; numbers only, user) / Remove this change /
Make permanent (a plain mark again). Double-click = Edit. The piano roll draws its two bar lines faint purple
(roll_draw.grid_cols). Lines / ends close together: the one NEAREST the mouse is the one (user)."""

import bisect
import math

import numpy as np

from files.lang import tr, trn
from notes.meter import at_beat, bar_len, bar_start, parts, sig_text, sigs_of, where
from notes.tempo import bpm_text, drawn_bpm, keep_points, tempo_key
from window import look
from window.conductor_marks import MARK_LEN, ask_rebar

REACH = 5  # px (x scale): mouse reach to an end bar
GRAB_DOWN = 3  # px (x scale): extra hit area under the marks
DRAG_PX = 4  # px (x scale): mouse move before a press becomes a drag
FAR = 10 ** 9  # bar past any song: for a Keep timing part running to the end


class RebarMarks:
    """Mixed into TempoPane (with ConductorMarks)."""

    # ------------------------------------------------------------ where they are

    def rebar_spans(self):
        """[(change, x0, x1)] of the editable changes in bar order; x = pixels of the first and end bar lines."""
        from window import rebar_edit
        roll = self.app.roll
        return [(c, roll.t2x(c["pl"]["a"]), roll.t2x(c["pl"]["new_b"])) for c in rebar_edit.changes(self.app)]

    def rebar_at(self, x, y):
        """(change id, "start" / "end" / "line") under the mouse, or None; the nearest end wins (user)."""
        s = self.scale
        if y < 0 or y > (MARK_LEN + GRAB_DOWN) * s or self.app.roll.sx is None:
            return None
        reach = REACH * s
        best = None
        for c, x0, x1 in self.rebar_spans():
            if x < x0 - reach or x > x1 + reach:
                continue
            for part, ex, inside in (("start", x0, x >= x0), ("end", x1, x <= x1)):
                d = abs(x - ex)
                if d <= reach:
                    key = (d, 0 if inside else 1)
                    if best is None or key < best[0]:
                        best = (key, c["id"], part)
            if best is None and x0 <= x <= x1:
                best = ((reach + 1, 0), c["id"], "line")
        return None if best is None else best[1:]

    # ------------------------------------------------------------ drawn

    def rebar_mark_beats(self):
        """Beats of the editable changes' own signature marks."""
        from window import rebar_edit
        return {round(c["pl"]["a"], 6) for c in rebar_edit.changes(self.app)}

    def draw_rebar_marks(self):
        """Draws each change's mark; the pointed-at one thicker, with its tip and old tempo."""
        roll, s = self.app.roll, self.scale
        kb, w = roll.kb_w, self.winfo_width()
        hot = getattr(self, "_rebar_hot", None)
        font = look.font(7, "bold")
        lw = max(1, round(s))
        self._rebar_tip_at = None
        self._rebar_was_label = None
        self.draw_rebar_ghost(lw)
        for c, x0, x1 in self.rebar_spans():
            if x1 < kb - 1 or x0 > w + 1:
                continue
            on = hot is not None and hot[0] == c["id"]
            width = lw * (3 if on else 2)
            y0, y1, mid = 0, MARK_LEN * s, MARK_LEN * s / 2
            if x0 >= kb - 1:
                self.create_line(x0, y0, x0, y1, fill=look.REBAR_MARK, width=width)
            if x1 <= w + 1:
                self.create_line(x1, y0, x1, y1, fill=look.REBAR_MARK, width=width)
            text = sig_text(c["sig"])
            tx = max(x0, kb) + 3 * s
            tw = self.tk.call("font", "measure", font, text)
            if tx + tw < x1 - 2 * s:
                self.create_text(tx, mid, text=text, anchor="w", fill=look.REBAR_MARK, font=font)
                a = tx + tw + 3 * s
            else:
                a = max(x0, kb)
            if x1 - a > 1:
                self.create_line(a, mid, min(x1, w + 2), mid, fill=look.REBAR_MARK, width=width)
            if on:
                self.draw_rebar_was(c, x0, x1, kb, w, lw)
                self._rebar_tip_at = (c, x0)

    def draw_rebar_tip(self):
        """Draws the tip under the marks, last (over the tempo line)."""
        got = getattr(self, "_rebar_tip_at", None)
        if got is None:
            return
        c, x0 = got
        kb, w = self.app.roll.kb_w, self.winfo_width()
        s = self.scale
        text = self.rebar_tip_text(c)
        font = look.font(8)
        tw = self.tk.call("font", "measure", font, text)
        x = min(max(x0, kb) + 2 * s, w - tw - 10 * s)
        x = max(x, kb + 2 * s)
        y = (MARK_LEN * 2 + 6) * s
        item = self.create_text(x + 5 * s, y + 4 * s, text=text, anchor="nw", fill=look.LABEL, font=font,
                                tags="rebar_tip")
        box = self.bbox(item)
        lab = getattr(self, "_rebar_was_label", None)
        lb = self.bbox(lab) if lab is not None else None
        pad = 6 * s
        if box and lb and box[0] - pad < lb[2] and lb[0] < box[2] + pad and box[1] - pad < lb[3] and lb[1] < box[3] + pad:
            # moves below the "was" label, else right of it, so the label stays visible
            dy = lb[3] + pad - box[1] + 3 * s
            if box[3] + dy + 4 * s < self.winfo_height():
                self.move(item, 0, dy)
            else:
                self.move(item, lb[2] + pad - box[0] + 5 * s, 0)
            box = self.bbox(item)
        if box:
            bg = self.create_rectangle(box[0] - 5 * s, box[1] - 3 * s, box[2] + 5 * s, box[3] + 3 * s,
                                       fill=look.TIP_BG, outline=look.SIG_MARK, tags="rebar_tip")
            self.tag_lower(bg, item)

    def rebar_tip_text(self, c):
        """Tip text, e.g. "Bar 5: 4/4 → 6/4 · tempo × 1.5"; several bars: "Bars 5–6"."""
        from window import rebar_edit
        first, last = rebar_edit.bars_now(self.app, c)
        orig = self.rebar_original(c)
        olds = []
        if orig is not None:
            from notes import rebar as R
            osigs = sigs_of(orig[0])
            for a, _ in R.old_bars(osigs, c["pl"]["a"], c["pl"]["b"]):
                t = sig_text(at_beat(osigs, a))
                if t not in olds:
                    olds.append(t)
        else:  # a newer touching change hid the old line: old bars from each run's factor
            top, bottom = c["sig"]
            for r in c["pl"]["runs"]:
                quarters = top * 4 / bottom / r[4]
                for b in (bottom, 4, 8, 16, 2, 1, 32):
                    n = quarters * b / 4
                    if abs(n - round(n)) < 1e-9 and round(n) >= 1:
                        t = sig_text([0, int(round(n)), b])
                        break
                else:
                    t = None
                if t is None:
                    olds = []
                    break
                if t not in olds:
                    olds.append(t)
        times = []
        for r in c["pl"]["runs"]:
            t = f"{r[4]:.4g}"
            if t not in times:
                times.append(t)
        key = ("conductor.rebar_hover" if olds else "conductor.rebar_hover_now") + ("_one" if first == last else "")
        return tr(key, first=first + 1, last=last + 1, old=", ".join(olds), new=sig_text(c["sig"]),
                  times=", ".join(times))

    def rebar_original(self, c):
        """(tempo line before change c, its plan) or None when a newer touching change hid it. Cached per change, record
        and line."""
        from window import rebar_edit
        # one result per change while record + line stay (cache). Drawing only: taking the change's bars back cuts the
        # line after short.
        key = (id(rebar_edit.of(self.app)), tempo_key(self.app.tempo))
        got = getattr(self, "_rebar_orig", None)
        if got is None or got[0] != key:
            got = self._rebar_orig = (key, {})
        if c["id"] in got[1]:
            return got[1][c["id"]]
        pl = rebar_edit.plan_of(c["pl"])
        try:
            back = rebar_edit.tempo_back(self.app.tempo, c["tempo"], pl, upto=c["pl"]["new_b"])
        except (KeyError, IndexError, TypeError, ValueError):
            back = None
        out = None if back is None else (back, pl)
        got[1][c["id"]] = out
        return out

    def draw_rebar_was(self, c, x0, x1, kb, w, lw):
        """Draws the old tempo inside the change's bars ("was 120"), each pixel's beat taken back through it."""
        from notes import rebar as R
        from window import rebar_edit
        roll = self.app.roll
        xa, xb = max(kb, int(round(x0))), min(w, int(round(x1)))
        if xb - xa < 2:
            return
        xs = np.arange(xa, xb, dtype=float)  # the end bar line belongs to what comes after
        pl = rebar_edit.plan_of(c["pl"])
        # rounding can put the first pixel before the change: clip to the change
        beats = np.clip(np.array([roll.x2t(x) for x in xs]), pl["a"], math.nextafter(pl["new_b"], -math.inf))
        orig = self.rebar_original(c)
        base = self.base()
        olds = np.array([rebar_edit._unmap(pl, float(b)) for b in beats])
        if orig is not None:
            vs = drawn_bpm(orig[0], base, olds)
        else:
            fs = np.array([R.factor_at(pl, float(b)) for b in olds])
            vs = drawn_bpm(self.app.tempo, base, beats) / np.where(fs > 0, fs, 1.0)
        ys = np.asarray(self.b2y(vs), float)
        pts = np.column_stack([xs, ys]).ravel().tolist()
        # dotted purple, like Keep timing's heard line (user 2026-11-15)
        self.create_line(*pts, fill=look.REBAR_WAS, dash=(2, 3), width=lw + 1, tags="rebar_was")
        s, y = self.scale, float(ys[0])
        below = y + 16 * s < self.winfo_height()  # label under the line if it fits, else above
        lo, hi = float(np.min(vs)), float(np.max(vs))
        # original tempo changed inside the bars: first → last value
        text = tr("conductor.rebar_was", bpm=bpm_text(vs[0])) if hi - lo < 0.005 else \
            tr("conductor.rebar_was_range", first=bpm_text(vs[0]), last=bpm_text(vs[-1]))
        self._rebar_was_label = self.create_text(
            xa + 4 * s, y + 3 * s if below else y - 3 * s, anchor="nw" if below else "sw",
            text=text, fill=look.REBAR_WAS, font=look.font(7, "bold"), tags="rebar_was")

    # ------------------------------------------------------------ pointed at

    def rebar_hover(self, e):
        """Mouse move: sets the pointed-at change, redraws only on change; returns rebar_at's answer."""
        got = self.rebar_at(e.x, e.y) if e is not None else None
        hot = getattr(self, "_rebar_hot", None)
        if (got and got[0]) != (hot and hot[0]):
            self._rebar_hot = got
            self.rebar_tint(got[0] if got else None)
            self.request_redraw()
        else:
            self._rebar_hot = got
        return got

    def rebar_recheck(self):
        """After undo / redo / Remove / Edit: redoes the pointed-at change's tint, or drops it if the change is gone."""
        from window import rebar_edit
        hot = getattr(self, "_rebar_hot", None)
        roll = self.app.roll
        if hot is None and getattr(roll, "rebar_span", None) is None:
            return
        d = getattr(self, "drag", None)
        if d and d.get("kind") == "rebar":
            return
        if hot is not None and rebar_edit.change_of(self.app, hot[0]) is None:
            self._rebar_hot = None
            hot = None
        self.rebar_tint(hot[0] if hot else None)
        self.request_redraw()

    def rebar_tint(self, cid):
        """Tints the piano roll over change cid's bars; None clears it."""
        from window import rebar_edit
        roll = self.app.roll
        c = rebar_edit.change_of(self.app, cid) if cid is not None else None
        roll.rebar_span = (c["pl"]["a"], c["pl"]["new_b"]) if c is not None else None
        if hasattr(roll, "draw_rebar_tint"):
            roll.draw_rebar_tint()

    # ------------------------------------------------------------ dragged (stage D, user 2026-11-14)
    # End bar: length changes, stops at the next change or Keep timing part. Line: whole change moves, length kept,
    # jumping past blockers once it fits.

    def rebar_press(self, got, e):
        """Drag state for a press on a change's line or end (rebar_at's answer); bars counted on the line as it is
        now."""
        from window import rebar_edit
        c = rebar_edit.change_of(self.app, got[0])
        if c is None:
            return None
        sigs = sigs_of(self.app.tempo)
        bars = tuple(rebar_edit.bars_now(self.app, c, sigs))
        return {"kind": "rebar", "cid": c["id"], "part": got[1], "x": e.x, "moved": False, "sigs": sigs,
                "bars": bars, "to": bars, "grab": self.rebar_bar(sigs, e.x), "walls": self.rebar_walls(sigs, c)}

    def rebar_bar(self, sigs, x):
        """Bar index (from 0) at pixel x."""
        return where(sigs, self.app.roll.x2t(x))[0]

    def rebar_line_at(self, sigs, x):
        """Bar line nearest pixel x: the number of the bar it starts."""
        bar, into, _, sig = where(sigs, self.app.roll.x2t(x))
        return bar + (1 if into > bar_len(*sig) / 2 else 0)

    def rebar_walls(self, sigs, c):
        """[(first, last bar)] change c can't enter: other changes (user: never two on the same bars), Keep timing
        parts. A part on a bar line also takes the bar before (a change can't end where it starts); one to the song's
        end takes every bar after."""
        from window import rebar_edit
        ps = parts(sigs)  # computed once, not per change
        starts = [p[0] for p in ps]

        def at(beat):  # like where(sigs, beat)[:2] on the parts list
            start, n, first, _ = ps[max(0, bisect.bisect_right(starts, beat + 1e-9) - 1)]
            k = math.floor((beat - start) / n + 1e-9)
            return first + k, beat - (start + k * n)
        out = []
        for x in rebar_edit.changes(self.app):
            if x["id"] != c["id"]:
                first = at(x["pl"]["a"] + rebar_edit.EPS)[0]  # same as rebar_edit.bars_now
                out.append((first, first + x["pl"]["count"] - 1))
        pts = self.app.tempo["points"]
        for i in keep_points(pts):
            lo = pts[i][0]
            bar, into = at(lo)
            first = bar - 1 if into <= 1e-6 else bar
            last = at(pts[i + 1][0] - 1e-6)[0] if i + 1 < len(pts) else FAR
            if last >= first:
                out.append((first, last))
        return out

    def rebar_drag(self, d, e):
        """Mouse moved while a change is held: updates d["to"] and the ghost."""
        if not d["moved"]:
            if abs(e.x - d["x"]) < DRAG_PX * self.scale:
                return
            d["moved"] = True
            self._rebar_hot = None  # no tip while held: the ghost shows the target
        sigs, (f, l), walls = d["sigs"], d["bars"], d["walls"]
        if d["part"] == "start":
            low = max([b for a, b in walls if b < f], default=-1) + 1
            to = (min(max(self.rebar_line_at(sigs, e.x), low, 0), l), l)
        elif d["part"] == "end":
            high = min([a for a, b in walls if a > l], default=FAR) - 1
            to = (f, max(min(self.rebar_line_at(sigs, e.x) - 1, high), f))
        else:
            to = self.rebar_moved_to(d, self.rebar_bar(sigs, e.x) - d["grab"])
        if to != d["to"]:
            d["to"] = to
            self.rebar_ghost_moved(d)

    def rebar_moved_to(self, d, shift):
        """Bars a moved change lands on for a mouse shift: its target when wholly free, else the nearest free place back
        toward where it is (user: it jumps past a blocker once it fits)."""
        (f, l), walls, prev = d["bars"], d["walls"], d["to"][0]
        n = l - f

        def free(x):
            return x >= 0 and not any(a <= x + n and x <= b for a, b in walls)
        x = f + shift
        step = 1 if prev > x else -1
        while x != prev and not free(x):
            x += step
        if not free(x):
            x = prev
        return x, x + n

    def rebar_ghost_moved(self, d):
        """Redraws the ghost and roll tint at d["to"]; the status line says where."""
        sigs, (f, l) = d["sigs"], d["to"]
        roll = self.app.roll
        roll.rebar_span = (bar_start(sigs, f), bar_start(sigs, l + 1))
        if hasattr(roll, "draw_rebar_tint"):
            roll.draw_rebar_tint()
        where_to = tr("conductor.rebar_bars_at_one", first=f + 1) if f == l else \
            tr("conductor.rebar_bars_at", first=f + 1, last=l + 1)
        self.app.status.config(text=tr("conductor.rebar_drag_to", bars=where_to))
        self.request_redraw()

    def draw_rebar_ghost(self, lw):
        """Draws a held change's place: stippled purple over the marks' row."""
        d = getattr(self, "drag", None)
        if not d or d.get("kind") != "rebar" or not d["moved"]:
            return
        roll, s = self.app.roll, self.scale
        sigs, (f, l) = d["sigs"], d["to"]
        x0, x1 = roll.t2x(bar_start(sigs, f)), roll.t2x(bar_start(sigs, l + 1))
        y1 = MARK_LEN * s
        self.create_rectangle(x0, 0, x1, y1, fill=look.REBAR_MARK, stipple="gray25", outline="", tags="rebar_ghost")
        for x in (x0, x1):
            self.create_line(x, 0, x, y1, fill=look.REBAR_MARK, width=lw * 3, tags="rebar_ghost")

    def rebar_let_go(self, d):
        """Mouse released: makes the change again on its new bars (waits for the loaded MIDI's note ticks first)."""
        to = d["to"]
        self.rebar_tint(None)
        if not d["moved"] or to == d["bars"]:
            self.app.status.config(text="")
            self.request_redraw()
            return
        sigs = d["sigs"]
        self.request_redraw()
        if self.loaded_ticks_wait(bar_start(sigs, to[0]), bar_start(sigs, to[1] + 1) - 1e-9,
                                  then=lambda: self.rebar_put(d)):
            return
        self.rebar_put(d)

    def rebar_put(self, d):
        """Makes a dragged change again on d["to"] as one undo step; a refusal shows its reason and changes nothing. No
        question after a drag: Undo is there (MY PICK)."""
        from window import rebar_edit
        cid, (first, last) = d["cid"], d["to"]
        name = tr("conductor.step_rebar_move" if d["part"] == "line" else "conductor.step_rebar_bars")
        where = rebar_edit.bars_text(self.app, {cid})
        got = rebar_edit.move(self.app, cid, first, last, name)
        self.rebar_done()
        if "why" in got:
            self.app.status.config(text=self.rebar_why_any(got))
            return
        c = rebar_edit.change_of(self.app, cid)
        if got.get("removed") or c is None:  # a drag can't remove it: bars that long are refused already
            self.app.status.config(text=tr("conductor.rebar_removed", bars=where))
            return
        text = tr("conductor.rebar_done", bars=self.rebar_where(cid), sig=sig_text(c["sig"]))
        n = sum((got.get("whys") or {}).values())
        if n:
            text += " " + trn("conductor.rebar_plain", n, n=n)
        self.app.status.config(text=text)

    def rebar_escape(self, e=None):
        """Esc while a change is held: dropped where it was."""
        d = getattr(self, "drag", None)
        if not d or d.get("kind") != "rebar":
            return
        self.drag = None
        self.rebar_tint(None)
        self.app.status.config(text="")
        self.request_redraw()
        return "break"

    # ------------------------------------------------------------ the right-click menu and its actions

    def rebar_menu_items(self, menu, got):
        """Edit / Remove / Make permanent items for rebar_at's answer got."""
        cid = got[0]
        menu.add_command(label=tr("conductor.rebar_edit"), command=lambda: self.rebar_edit(cid))
        menu.add_command(label=tr("conductor.rebar_remove"), command=lambda: self.rebar_remove(cid))
        menu.add_separator()
        menu.add_command(label=tr("conductor.rebar_make_permanent"), command=lambda: self.rebar_make_permanent(cid))

    def rebar_where(self, cid):
        from window import rebar_edit
        c = rebar_edit.change_of(self.app, cid)
        if c is None:
            return ""
        first, last = rebar_edit.bars_now(self.app, c)
        return trn("conductor.rebar_bars", last - first + 1, first=first + 1, last=last + 1)

    def rebar_done(self):
        self._rebar_hot = None
        self.rebar_tint(None)
        self.request_redraw()
        self.app.roll.request_redraw()  # the roll's purple bar lines
        self.app.vel.request_redraw()

    def rebar_edit(self, cid):
        """Edit this change in the usual box, numbers only (user: bars are dragged); OK makes it again as one undo
        step."""
        from window import rebar_edit
        app = self.app
        c = rebar_edit.change_of(app, cid)
        if c is None:
            return
        sigs = sigs_of(app.tempo)
        lo, hi = c["pl"]["a"], c["pl"]["new_b"] - 1e-9
        if self.loaded_ticks_wait(lo, hi, then=lambda: self.rebar_edit(cid)):  # reads the loaded MIDI's note ticks
        # first (unread, short notes would squeeze to 0)
            return
        name = tr("conductor.step_rebar_edit")
        where = rebar_edit.bars_text(app, {cid})
        seen, done = {}, {}

        def forecast_of(pl):  # on the bars as they were, so the Short BPM lines and ticks show
            key = tuple(pl["sig"])
            if key not in seen:
                seen[key] = rebar_edit.forecast_back(app, cid, *key)
            return seen[key]

        def ticks(pl):
            return (tuple(pl["sig"]), bool(pl.get("dense", c["dense"])), bool(pl.get("between", c["between"])))

        def test_of(pl):  # the test run is the edit: kept when the box closes, taken back when it stays open
            got = rebar_edit.edit(app, cid, pl["sig"][0], pl["sig"][1], name,
                                  dense=pl.get("dense", c["dense"]), between=pl.get("between", c["between"]))
            if "why" in got:
                return self.rebar_why_any(got)
            done.clear()
            done.update(key=ticks(pl), got=got, step=app.last_step())
            return got.get("whys", {})

        def undo_test():  # box closed another way: the test's edit is taken back, no redo
            if done and app.last_step() is done["step"]:
                rebar_edit.undo_edit(app)
            done.clear()
        from notes.tempo import drawn_bpm as bpm_of
        tempo, base = app.tempo, self.base()

        def test_kept(pl):
            got = test_of(pl)
            if not isinstance(got, str) and done and not done["got"].get("removed"):
                fore = forecast_of(pl)
                ahead = {k: v for k, v in fore.items() if k not in ("dense", "dense_most", "between", "between_most")}
                if sum(got.values()) > sum(ahead.values()):
                    undo_test()  # box stays open: "Change anyway" makes it for real
            return got
        # the box's tempo line: the ORIGINAL bpm with the typed numbers applied to the original bars (user 2026-11-15)
        cpl, lc = rebar_edit.plan_of(c["pl"]), bar_len(*c["sig"])
        back = self.rebar_original(c)
        was_bpm = (round(float(bpm_of(back[0], base, [cpl["a"]])[0]), 3) if back is not None else
                   round(float(bpm_of(tempo, base, [cpl["a"]])[0]) / cpl["runs"][0][4], 3))

        def orig(pl):
            n, fs = bar_len(*pl["sig"]), []
            for r in cpl["runs"]:
                f = n * r[4] / lc
                if not fs or abs(fs[-1] - f) > 1e-12:
                    fs.append(f)
            return was_bpm, fs
        pl = ask_rebar(self, sigs, lo, hi, lambda b: round(float(bpm_of(tempo, base, [b])[0]), 3),
                       lambda pl: None, forecast_of, test_kept, c["dense"], c["between"],
                       was=(c["dense"], c["between"]), orig=orig)
        if pl is None:
            undo_test()
            return
        if done and done["key"] == ticks(pl) and app.last_step() is done["step"]:
            got = done["got"]
        else:
            undo_test()
            got = rebar_edit.edit(app, cid, pl["sig"][0], pl["sig"][1], name, dense=pl.get("dense", c["dense"]),
                                  between=pl.get("between", c["between"]))
        if "why" in got:
            app.status.config(text=self.rebar_why_any(got))
            return
        if got.get("removed"):  # same as the bars' own signature: removed
            self.rebar_done()
            app.status.config(text=tr("conductor.rebar_removed", bars=where))
            return
        text = tr("conductor.rebar_done", bars=self.rebar_where(cid), sig=sig_text(pl["sig"]))
        n = sum((got.get("whys") or {}).values())
        if n:
            text += " " + trn("conductor.rebar_plain", n, n=n)
        self.rebar_done()
        app.status.config(text=text)

    def rebar_why_any(self, got):
        """A refusal's text; without a place, the plain "can't" text."""
        if "at" in got:
            return self.rebar_why(got)
        return tr("conductor.rebar_why_gone")

    def rebar_remove(self, cid):
        """Remove the change; its bars go back as they were (one undo step)."""
        from window import rebar_edit
        c = rebar_edit.change_of(self.app, cid)
        if c is None:
            return
        if rebar_edit.linked(rebar_edit.of(self.app), c) and self.loaded_ticks_wait(
                c["pl"]["a"], c["pl"]["new_b"] - 1e-9, then=lambda: self.rebar_remove(cid)):
            return  # newer touching changes are redone after the note ticks load
        where = rebar_edit.bars_text(self.app, {cid})
        got = rebar_edit.remove(self.app, cid, tr("conductor.step_rebar_remove"))
        if "why" in got:
            self.app.status.config(text=self.rebar_why_any(got))
            return
        self.rebar_done()
        self.app.status.config(text=tr("conductor.rebar_removed", bars=where))

    def rebar_make_permanent(self, cid):
        """Forget the change's record; its bars keep a plain time signature (one undo step)."""
        from window import rebar_edit
        if rebar_edit.change_of(self.app, cid) is None:
            return
        where = rebar_edit.bars_text(self.app, rebar_edit._sharing(rebar_edit.of(self.app), {cid}))
        self.app.push_undo(name=tr("conductor.step_rebar_permanent"))
        ids = rebar_edit.bake(self.app, cid)
        self.app.sync_history()
        self.rebar_done()
        self.app.status.config(text=tr("conductor.rebar_baked" if len(ids) > 1 else "conductor.rebar_baked_one",
                                       bars=where))
