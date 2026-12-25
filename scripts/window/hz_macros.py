"""The synth window's macros (user 2026-10-08, round 4, as real synths have them): MACROS big knobs in a strip under
the big tabs, shown on the OSC and FX tabs. Dragging a macro's name onto any knob links them: the knob keeps its own
value and the macro adds to it, up to an amount of the knob's turn with the macro all the way (a ring round the knob
shows how far; dragging the ring changes it, down to 0 = unlinked). One macro is picked at a time (its rings shown):
clicking it, or making a link. A macro is one setting for the sound, not changing over time (user: that comes with
the matrix): the knobs' lines get the sum, so it's all in the MIDI. Saved in hz["macro"] (hzbass.clean_macro)."""

import copy
import math
import tkinter as tk
from tkinter import ttk

from files.lang import tr
from files.mathexpr import fmt
from notes.hzbass import MACROS, RACK
from window.hz_knobs import KINDS, KNOBS, PERCENTS, UPDOWN, Dial, knob_of, text_key, value_of
from window.synth_look import ENTRY, HEAD_FONT, MID, PANEL, Box, TEXT, dark_menu
from window.widgets import Scrub, Tooltip, read_number

MACRO_COLOURS = ("#f0b43c", "#4fd1c5", "#c084fc", "#f472b6")
LINK_AMOUNT = 0.5  # share of the knob's turn, with the macro all the way
REST_MS = 500  # ms a dragged name rests on a knob before a let-go links it (user)


def inside(w, x, y):
    """screen point x, y lies on widget w"""
    wx, wy = w.winfo_rootx(), w.winfo_rooty()
    return wx <= x < wx + w.winfo_width() and wy <= y < wy + w.winfo_height()


def knob_span(key):
    """a knob's whole turn in its own values: 200 for up/down knobs, else 100"""
    return 200.0 if KNOBS[key][1] in UPDOWN else 100.0


def knob_raw(kind, v):
    """knob position (0..100) for a value; past 100 when typed past the knob's end"""
    most = KINDS[kind][4]
    return 100 * math.sqrt(max(0.0, v) / most) if most else knob_of(kind, v)


def typed_range(kind, v):
    """value clamped to the box's range; percent boxes' range is divided by 100"""
    lo, hi = KINDS[kind][1:3]
    if kind in PERCENTS:
        lo, hi = lo / 100, hi / 100
    return min(hi, max(lo, v))


def turned(key, base, by):
    """a knob's value with `by` of its turn added, stopping at its ends (or the box's limit for a typed value)"""
    kind = KNOBS[key][1]
    lo = -100.0 if kind in UPDOWN else 0.0
    raw = knob_raw(kind, base)
    top = 100.0 if raw <= 100.0 else knob_raw(kind, KINDS[kind][2])
    return typed_range(kind, value_of(kind, min(top, max(lo, raw + by * knob_span(key)))))


def unturned(key, value, by):
    """own value that, with `by` of its turn added, gives `value` (for a line drawn by hand)"""
    kind = KNOBS[key][1]
    lo = -100.0 if kind in UPDOWN else 0.0
    return typed_range(kind, value_of(kind, max(lo, knob_raw(kind, value) - by * knob_span(key))))


class SynthMacros:
    """Macro strip of SynthWindow; needs SynthKnobs' dials, vals, write, keep_vals, fx, commit_fx, extra, and the tabs'
    canvases."""

    def build_macros(self, parent):
        s = self.s
        self.macro_pick = 0
        self.macro_held = None  # [macro, knob key under the mouse, rested long enough]
        self.macro_dials, self.macro_vars, self.macro_boxes, self.macro_names, self.macro_counts = [], [], [], [], []
        self.macro_text = [None] * MACROS  # text each value box last showed; different = typed there
        box = self.macro_box = Box(parent, s, tr("hz.synth_macros"), TEXT, padding=(10, 2, 10, 6))
        Tooltip(box.lamp, tr("hz.synth_tip_macro_lamp"))
        for i in range(MACROS):
            cell = ttk.Frame(box.body, style="Synth.Box.TFrame")
            cell.grid(row=0, column=i, padx=(4, 18), sticky="w")
            name = tk.Label(cell, text=tr("hz.synth_macro", n=i + 1), background=PANEL, foreground=MACRO_COLOURS[i],
                            font=HEAD_FONT, cursor="fleur", padx=4)
            name.grid(row=0, column=0, columnspan=2, sticky="w")
            name.bind("<ButtonPress-1>", lambda e, i=i: self.macro_press(i))
            name.bind("<B1-Motion>", self.macro_motion)
            name.bind("<ButtonRelease-1>", lambda e: self.macro_release())
            name.bind("<ButtonPress-3>", lambda e, i=i: self.macro_menu(i, e))
            Tooltip(name, tr("hz.synth_tip_macro_name"))
            k = Dial(cell, s, lambda v, done, i=i: self.on_macro(i, v, done), MACRO_COLOURS[i], size=40)
            k.grid(row=1, column=0, rowspan=2, padx=(0, 6))
            k.bind("<ButtonPress-1>", lambda e, i=i: self.pick_macro(i), add="+")
            var = tk.StringVar(value="0")
            e = ttk.Entry(cell, textvariable=var, width=5, justify="center", style=ENTRY)
            e.grid(row=1, column=1, sticky="sw")
            e.bind("<Return>", lambda ev, i=i, e=e: (self.on_macro_box(i), self.keyboard_back(e), "break")[2])
            e.bind("<FocusOut>", lambda ev, i=i: self.on_macro_box(i))
            Scrub(self.app, [(e, var, lambda i=i: self.on_macro_box(i))], (1, 10, 0.1), 0.0, 100.0)
            count = ttk.Label(cell, text="", style="Synth.Box.Dim.TLabel")
            count.grid(row=2, column=1, sticky="nw")
            for w in (k, e):
                Tooltip(w, tr("hz.synth_tip_macro") + "\n" + tr("hz.synth_tip_knob"))
            self.macro_dials.append(k)
            self.macro_vars.append(var)
            self.macro_boxes.append(e)
            self.macro_names.append(name)
            self.macro_counts.append(count)
        self.macro_hint = ttk.Label(box.body, text=tr("hz.synth_macro_hint"), style="Synth.Box.Dim.TLabel",
                                    wraplength=round(260 * s))
        self.macro_hint.grid(row=0, column=MACROS, sticky="w", padx=(6, 0))
        self.macro_under = False  # hint moved under the macros (narrow window)
        box.bind("<Configure>", lambda e: self.fit_macros(e.width), add="+")
        for key, k in self.dials.items():
            k.ring_drag = lambda dy, fine, done, key=key: self.ring_drag(key, dy, fine, done)

    def macro_least(self):
        """least width of the strip: the macro cells, not the hint"""
        cells = [w for w in self.macro_box.body.grid_slaves(row=0) if w is not self.macro_hint]
        return sum(w.winfo_reqwidth() for w in cells) + round(130 * self.s)  # cell and box padding, scaled

    def fit_macros(self, width):
        """moves the hint under the macros when the strip is too narrow for one row"""
        s = self.s
        under = width < self.macro_least() + round(266 * s)  # hint's one-row width, never its wrapped width
        if under != self.macro_under:
            self.macro_under = under
            if under:
                self.macro_hint.grid(row=1, column=0, columnspan=MACROS + 2, sticky="w", padx=(4, 0), pady=(4, 0))
            else:
                self.macro_hint.grid(row=0, column=MACROS, columnspan=1, sticky="w", padx=(6, 0), pady=0)
        wrap = max(round(200 * s), width - round(40 * s)) if under else round(260 * s)
        if int(str(self.macro_hint.cget("wraplength")) or 0) != wrap:
            self.macro_hint.config(wraplength=wrap)

    # ------------------------------------------------------------ what the macros do

    def macro(self):
        """hz["macro"] as a copy; none yet = all macros at 0, no links"""
        m = self.extra.get("macro")
        if not m:
            return {"values": [0.0] * MACROS, "links": [], "base": {}}
        return {"values": list(m["values"]), "links": [list(link) for link in m["links"]], "base": dict(m["base"])}

    def linked(self):
        return {key for _, key, _ in (self.extra.get("macro") or {}).get("links", ()) if key in KNOBS}

    def bases(self):
        """linked knobs' own values (the lines add the macros on top)"""
        m = self.extra.get("macro") or {}
        return {k: v for k, v in m.get("base", {}).items() if k in KNOBS}

    def keep_bases(self):
        """save the linked knobs' own values into hz["macro"], before the lines get the macros added"""
        m = self.extra.get("macro")
        if m:
            self.set_extra("macro", dict(m, base={k: self.vals[k] for _, k, _ in m["links"] if k in KNOBS}))

    def macro_by(self):
        """{linked knob: share of its turn the macros add now}"""
        m = self.extra.get("macro") or {}
        by = {}
        for i, key, amount in m.get("links", ()):
            if key in KNOBS:
                by[key] = by.get(key, 0.0) + m["values"][i] * amount
        return by

    def macro_vals(self, vals=None):
        """the knob values as the lines get them: linked knobs turned by their macros, stopping at their ends"""
        vals = self.vals if vals is None else vals
        by = self.macro_by()
        if not by:
            return vals
        v = dict(vals)
        for key, d in by.items():
            if abs(d) > 1e-12:  # nothing added: keep its own value, no round trip through the knob
                v[key] = self.timed(key, turned(key, v[key], d))
        return v

    def macro_moves(self, i):
        """whether macro i adds to a knob now (at 0 it adds nothing)"""
        m = self.extra.get("macro") or {}
        return bool(m and m["values"][i] and any(j == i and a for j, _, a in m["links"]))

    @property
    def pv(self):
        """knob values as the sound has them (what the pictures draw)"""
        return self.macro_vals()

    def bases_read(self, read):
        """linked knobs' own values; a line drawn by hand (e.g. on the Draw tab) sets its knob's own value instead"""
        out = self.bases()
        if not out:
            return out
        want = self.macro_vals(dict(read, **out))
        by = self.macro_by()
        for key, base in out.items():
            r = read[key]
            if (isinstance(r, (int, float)) and abs(r - base) > 1e-6 and abs(r - want[key]) > 1e-6
                    and KNOBS[key][0] in self.box_says and not self.box_says[KNOBS[key][0]].cget("text")):
                out[key] = self.timed(key, unturned(key, r, by.get(key, 0.0)))
        return out

    def macro_write(self, keys):
        """rewrite these knobs' boxes, then redraw and show all"""
        for box in sorted({KNOBS[k][0] for k in keys if k in KNOBS}):
            self.write(box, show=False)
        self.keep_vals()
        self.redraw()
        self.show_knobs()

    def macro_step(self, change, keys, quiet=False):
        """one macro change: change(m) edits a copy of hz["macro"]; keys = knobs whose lines get rewritten; quiet = no
        undo step"""
        before = self.fx.state()
        m = self.macro()
        change(m)
        self.set_extra("macro", m)
        self.macro_write(keys)
        if self.fx.now() != before:
            self.macro_commit(before, quiet)

    def macro_commit(self, before, quiet):
        """save the change: one undo step, or none when quiet"""
        if quiet:
            self.hz.fx.tidy()
            self.hz.commit(tr("hz.step_fx"), copy.deepcopy(self.hz.tones), before, push=False)
        else:
            self.commit_fx(before)

    # ------------------------------------------------------------ the macro knobs

    def pick_macro(self, i):
        if self.macro_pick != i:
            self.macro_pick = i
            self.show_macros()

    def on_macro(self, i, k, done):
        """a macro knob turned; done = let go or one wheel / arrow step (one undo step); linked knobs follow"""
        if self.turning is None:
            self.turning, self.turn_vals = self.fx.state(), dict(self.vals)
        self.macro_pick = i
        m = self.macro()
        m["values"][i] = max(0.0, min(1.0, k / 100))
        self.set_extra("macro", m)
        keys = {key for j, key, _ in m["links"] if j == i}
        self.macro_write(keys)
        if done:
            before, self.turning = self.turning, None
            if self.fx.now() != before:
                self.macro_commit(before, not keys)  # no undo step when linked to nothing

    def on_macro_box(self, i):
        """a macro's typed value, in %"""
        e, var = self.macro_boxes[i], self.macro_vars[i]
        e.config(style=ENTRY)
        if var.get() == self.macro_text[i]:
            return
        v = read_number(var.get(), 0, 100)
        if v is None:  # reset to the last good value, as the other boxes
            var.set(self.macro_text[i] or "0")
            return
        self.macro_text[i] = var.get()
        self.macro_pick = i
        keys = {key for j, key, _ in self.macro()["links"] if j == i}
        self.macro_step(lambda m: m["values"].__setitem__(i, v / 100), keys, quiet=not keys)

    # ------------------------------------------------------------ linking

    def knob_at(self, x, y):
        """key of the visible knob at screen x, y; never bend_range (a set-up, like a synth's bend range)"""
        for key, k in self.dials.items():
            if key != "bend_range" and k.winfo_viewable() and inside(k, x, y):
                page = self.knobs_canvas if str(k).startswith(str(self.knobs_canvas)) else self.rack_canvas
                if inside(page, x, y):
                    return key
        return None

    def macro_press(self, i):
        self.pick_macro(i)
        self.macro_held = [i, None, False]
        self.macro_wait = None

    def macro_motion(self, e):
        """a dragged name: a knob rested on for REST_MS lights up; only then a let-go links it (passing over knobs
        linked them by mistake, user)"""
        held = self.macro_held
        if not held:
            return
        key = self.knob_at(e.x_root, e.y_root)
        if key != held[1]:
            self.macro_hover(held[1], None)
            held[1], held[2] = key, False
            if self.macro_wait:
                self.after_cancel(self.macro_wait)
            self.macro_wait = self.after(REST_MS, self.macro_arm) if key else None

    def macro_arm(self):
        """rest time passed: a let-go on this knob now links it"""
        self.macro_wait = None
        held = self.macro_held
        if held and held[1]:
            held[2] = True
            self.macro_hover(held[1], MACRO_COLOURS[held[0]])

    def macro_hover(self, key, colour):
        if key and self.dials[key].hover != colour:
            self.dials[key].hover = colour
            self.dials[key].draw()

    def macro_drop(self):
        """drag ended or called off: no knob stays lit"""
        held, self.macro_held = self.macro_held, None
        if getattr(self, "macro_wait", None):
            self.after_cancel(self.macro_wait)
            self.macro_wait = None
        if held:
            self.macro_hover(held[1], None)

    def macro_cancel(self):
        """Ctrl+Z / Esc during a drag: ends it, links nothing, takes no step back"""
        self.macro_drop()
        return True

    def macro_release(self):
        """let-go on a rested knob: links it at LINK_AMOUNT (one undo step); already linked = just picked"""
        held = self.macro_held
        self.macro_drop()
        if not held or not held[1] or not held[2]:
            return
        held = held[:2]
        i, key = held
        if any(j == i and k == key for j, k, _ in self.macro()["links"]):
            return self.show_macros()
        self.macro_step(lambda m: (m["links"].append([i, key, LINK_AMOUNT]),  # at 0 no line is written
                                   m["base"].__setitem__(key, self.vals[key])),  # base = the knob's current value, so a
                                   # hand-drawn line stays
                        {key} if self.extra.get("macro", {}).get("values", [0.0] * MACROS)[i] else set())

    def link_amount(self, i, key):
        return next((a for j, k, a in self.macro()["links"] if j == i and k == key), None)

    def ring_drag(self, key, dy, fine, done):
        """ring dragged: dy = pixels up since the press (None at let-go); the picked macro's link follows; 0 unlinks.
        One undo step."""
        i = self.macro_pick
        if self.turning is None:
            self.turning, self.turn_vals = self.fx.state(), dict(self.vals)
            self.ring_from = self.link_amount(i, key) or 0.0
        m = self.macro()
        link = next((link for link in m["links"] if link[0] == i and link[1] == key), None)
        if link is None:  # unlinked meanwhile, e.g. by Ctrl+Z
            return
        if dy is not None:
            link[2] = max(-1.0, min(1.0, self.ring_from + dy * (0.001 if fine else 0.005)))
            if abs(link[2]) < 0.01:  # a near-zero value snaps to 0
                link[2] = 0.0
        elif link[2] == 0.0:
            m["links"].remove(link)
            if key not in {k for _, k, _ in m["links"]}:
                m["base"].pop(key, None)
        self.set_extra("macro", m)
        self.macro_write({key} if m["values"][i] else set())  # at macro 0, lines stay as they are
        if done:
            before, self.turning = self.turning, None
            if self.fx.now() != before:
                self.commit_fx(before)

    def macro_menu(self, i, e):
        """right-click menu: each link to unlink, and unlink all"""
        self.pick_macro(i)
        menu = tk.Menu(self, tearoff=0)
        dark_menu(menu)
        links = [(k, a) for j, k, a in self.macro()["links"] if j == i]
        for key, a in links:
            menu.add_command(label=tr("hz.synth_macro_unlink", knob=self.knob_label(key), amount=fmt(round(a * 100))),
                             command=lambda key=key: self.unlink(i, {key}))
        if not links:
            menu.add_command(label=tr("hz.synth_macro_none"), state="disabled")
        menu.add_separator()
        menu.add_command(label=tr("hz.synth_macro_unlink_all"), state="normal" if links else "disabled",
                         command=lambda: self.unlink(i, {k for k, _ in links}))
        menu.tk_popup(e.x_root, e.y_root)

    def knob_label(self, key):
        """knob's box and name for menus, e.g. "Tone: End"."""
        box = KNOBS[key][0]
        return tr("hz.synth_macro_knob", box=tr(f"hz.rack_{box}" if box in RACK else f"hz.synth_{box}"),
                  knob=tr(f"hz.synth_{text_key(key)}"))

    def unlink(self, i, keys):
        """macro i stops moving these knobs; they keep their own values. One undo step."""
        def change(m):
            m["links"] = [link for link in m["links"] if not (link[0] == i and link[1] in keys)]
            still = {k for _, k, _ in m["links"]}
            m["base"] = {k: v for k, v in m["base"].items() if k in still}
        self.macro_step(change, keys if self.macro_moves(i) else set())  # at 0 no line is written again

    # ------------------------------------------------------------ showing them

    def show_macros(self):
        if not hasattr(self, "macro_box"):  # before build_macros runs
            return
        m = self.macro()
        for i in range(MACROS):
            k, v = self.macro_dials[i], m["values"][i]
            if not k.drag and abs(k.value - 100 * v) > 0.05:
                k.set(100 * v)
            text = fmt(round(100 * v, 1))
            e, var = self.macro_boxes[i], self.macro_vars[i]
            typing = self.focus_get() is e and var.get() != self.macro_text[i]
            if var.get() != text and not typing:
                var.set(text)
            if not typing:
                self.macro_text[i] = text
            n = sum(1 for j, key, _ in m["links"] if j == i and key in KNOBS)
            says = tr("hz.synth_macro_count_none") if not n else tr("hz.synth_macro_count", n=n)
            if self.macro_counts[i].cget("text") != says:
                self.macro_counts[i].config(text=says)
            back = MID if i == self.macro_pick else PANEL
            if self.macro_names[i].cget("background") != back:
                self.macro_names[i].config(background=back)
        self.macro_box.lamp.light(any(m["values"][i] and a for i, key, a in m["links"] if key in KNOBS))
        now = self.macro_vals()
        held = self.macro_held
        for key, k in self.dials.items():
            if k.hover and not (held and held[1] == key and held[2]):  # clears an outline left from a drag
                k.hover = None
                k.draw()
            mine = [(j, a) for j, kk, a in m["links"] if kk == key]
            ring = None
            if mine:
                kind = KNOBS[key][1]
                a = next((a for j, a in mine if j == self.macro_pick), None)
                reach = None if a is None else knob_of(kind, turned(key, self.vals[key], a))
                colour = MACRO_COLOURS[self.macro_pick if a is not None else mine[0][0]]
                ring = (reach, colour, knob_of(kind, now[key]))
            if ring != k.ring:
                k.ring = ring
                k.draw()
