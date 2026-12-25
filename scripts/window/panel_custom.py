"""The side panel's custom shape settings (which shape, how it's filled) and the drawer window."""

import copy
import math
import time
import tkinter as tk

import numpy as np
from tkinter import ttk, messagebox, simpledialog

from files.lang import tr, trn
from notes.areas import most_colours
from notes.custom import (CUSTOM_FLAGS, ENDS, HZ_DEFAULTS, SPAM_FILLS, box_frame, custom_settings, drawing_in_box,
                          edge_gate, even_can, even_kind, even_on, fit_upright, gap_lines, gate_ticks, join_strokes, map_stroke, normalize_areas,
                          normalize_strokes, open_paths, shelve_patterns)
from notes.even_steps import (drawing_mark, gate_stretched, range_restored, remarked, same_drawing, snapped_shape,
                              ticked, unticked)
from window import look
from window.drawer import Drawer, clean_name, library_names, load_drawing, save_shape, shape_stamp
from window.drawer_library import library_choices
from window.panel_funnel import GATE_STEPS
from files.mathexpr import calc, fmt
from roll.roll_live import BOX_TOOLS, STROKE_TOOLS
from notes.hzbass import (AUTO, all_tones, auto_picks, clean_tempo_steps, each_layer, hz_gate, layers_of, left_edge,
                          right_edge, shortest_gate, sound_span)
from notes.hz_settings import tempo_at
from notes.tempo import tempo_key
from notes.tempo_file import heard_tempo
from window.hz_window import open_hz
from window.panel_nested import nested_on
from window.panel_ripples import ripples_on
from window.panel_tiles import tiles_on
from window.range_window import open_range_graph
from window.widgets import (Scrub, Tooltip, bad, good, leave_box, line_up, name_index, name_list, pack_shown, set_names,
                            unchanged, unit_word)
from window.widgets_tips import greyed_why
from window.shape_picture import peek_dropdown

GAP_COLOR = look.WARN  # orange: outline gaps that Fill / Spam close
MISSING_MARK = "✕ "  # prefix in the Shape box: library shape renamed or deleted (user 2026-10-05)
MISSING_COLOR = look.MISSING_SHAPE
COUNT_HELD_S = 0.03  # seconds: a held number box waits for the let go when a count is slower
FILL_CHOICES = [
    ("empty", tr("panel_custom.empty"), tr("panel_custom.just_the_outline_like_lines")),
    ("fill", tr("panel_custom.fill"), tr("panel_custom.one_long_note_per_key_inside")),
    ("spam", tr("panel_custom.spam"), tr("panel_custom.the_inside_filled_with_back_to")),
    ("outline_spam", tr("panel_custom.outline_spam"), tr("panel_custom.just_the_outline_chopped_into_notes")),
    ("nested", tr("panel_custom.nested"), tr("panel_custom.nested_tip")),
    ("tiles", tr("panel_custom.tiles"), tr("panel_custom.tiles_tip")),
    ("ripples", tr("panel_custom.ripples"), tr("panel_custom.ripples_tip")),
]
APART_FILLS = ("fill", "spam", "nested", "tiles", "ripples")  # fills that get the Normal / Outline dropdown
PATTERN_FILLS = ("nested", "tiles", "ripples")  # shown as fills, stored as sh[name] flags
CUSTOM_NAMES = {"fill": tr("panel_custom.inside_fill"), "gate": tr("panel_custom.spam_gate"),
                "align": tr("panel_custom.spam_start"), "ends": tr("panel_custom.spam_ends"),
                "union": tr("panel_custom.overlaps_cancel_out"),
                "apart": tr("panel_custom.normal_outline"), "edge": tr("panel_custom.edge_undo"),
                "borders": tr("panel_custom.borders"), "even": tr("panel_custom.even"),
                "edge_mode": tr("panel_custom.edge_undo")}  # undo step names
APART_CHOICES = [tr("panel_custom.normal"), tr("panel_custom.outline")]
APART_TIP = tr("panel_custom.normal_all_its_notes_together_outline")
APART_NEEDS = tr("panel_custom.channels_isn_t_multi_channel_now")
CANCEL_TIP = tr("panel_custom.fill_and_spam_where_outlines_overlap")
ALIGN_CHOICES = [
    ("auto", tr("panel_custom.auto"), tr("panel_custom.each_key_s_notes_start_at")),
    ("aligned", tr("panel_custom.aligned"), tr("panel_custom.every_note_sits_on_the_gate")),
    ("centred", tr("panel_custom.centred"), tr("panel_custom.centred_tip")),
]
END_CHOICES = [(value, tr("panel_custom.ends_" + value)) for value in ENDS]
EDGE_CHOICES = [(None, tr("panel_custom.edge_band")), ("sideways", tr("panel_custom.edge_sideways"))]
HZ_TUNED_CENTS = 1.0  # cents off the tempo a Hz bass was made for: more = Tempo changed
HZ_SHORT = 40  # ticks: shorter Hz gates wobble (orange: a higher PPQ fixes it)
HZ_WRAP = 222  # wrap width at 100 % scale: Hz bass rows start further right


def hz_tool(sh):
    """True for a Hz bass made with the Hz bass tool: a musical tool, not a shape (user)."""
    return bool((sh.get("hz") or {}).get("own"))


def layer_picks(hz, ppq):
    """auto picks of each layer, or None unless every gate is Auto."""
    got = tuple(auto_picks(l, ppq) for l in layers_of(hz))
    return None if None in got else got


class CustomPanel:
    """Mixed into App: the custom shape settings panel."""

    def _build_custom(self):
        """Builds the custom shape settings rows."""
        self._templates = {}  # lower-case name: (shape_stamp, template)
        box = self.custom_box = ttk.Frame(self.settings)
        row = self.custom_shape_row = ttk.Frame(box)
        row.pack(fill="x")
        self.shape_word = ttk.Label(row, text=tr("panel_custom.shape"))
        self.shape_word.pack(side="left")
        self.custom_combo = name_list(ttk.Combobox(row, textvariable=self.custom_pick, state="readonly", width=18,
                                                    postcommand=self.refresh_custom_names))
        # long names: the box widens with the panel (user 2026-11-10)
        self.custom_combo.pack(side="left", padx=(5, 0), fill="x", expand=True)
        self.custom_combo.bind("<<ComboboxSelected>>", lambda e: self.on_custom_pick())
        self.custom_peek = peek_dropdown(self.custom_combo, self.scale)  # picture of the highlighted shape
        b = ttk.Button(row, text=tr("panel_custom.drawer"), command=self.open_drawer)
        b.pack(side="left", padx=(4, 0))
        Tooltip(b, tr("panel_custom.drawer_tip"))
        for w in (self.shape_word, self.custom_combo):
            Tooltip(w, tr("panel_custom.shape_tip"))
        self.missing_note = ttk.Label(box, text=tr("panel_custom.not_in_library"), foreground=GAP_COLOR,
                                      font=look.font(8), wraplength=int(300 * self.scale), justify="left")
        row = self.custom_fill_row = ttk.Frame(box)
        row.pack(fill="x", pady=(4, 0))
        self.inside_word = ttk.Label(row, text=tr("panel_custom.inside"))
        self.inside_word.pack(side="left", anchor="n", pady=(2, 0))
        opts = ttk.Frame(row)
        opts.pack(side="left", padx=(5, 0))
        ttk.Style(self).configure("Gap.TCombobox", foreground=GAP_COLOR)
        ttk.Style(self).configure("Missing.TCombobox", foreground=MISSING_COLOR)
        pick = ttk.Frame(opts)
        pick.pack(anchor="w")
        # one dropdown (user 2026-10-18: radio buttons grew too tall); orange = outline gaps that Fill / Spam close
        self.fill_box = name_list(ttk.Combobox(pick, state="readonly", width=12))
        self.fill_box.keep_width = False  # texts, not names: the width follows translations
        self.fill_box.pack(side="left")
        self.fill_box.bind("<<ComboboxSelected>>", lambda e: self.on_fill_pick())
        self.fill_tip = Tooltip(self.fill_box, "")
        self.fill_offered = []  # values now in the dropdown, in order (Hz bass / text leave some out)
        self.apart_var = tk.StringVar(value=APART_CHOICES[0])
        # Normal, or Outline on a channel of its own
        self.apart_box = ttk.Combobox(pick, textvariable=self.apart_var, values=APART_CHOICES, state="readonly",
                                      width=8)
        self.apart_box.bind("<<ComboboxSelected>>", lambda e: (
            self.set_custom("apart", e.widget.current() == 1), self.roll.focus_set()))
        self.apart_tip = Tooltip(self.apart_box, APART_TIP)
        # rows under the choices: only those the chosen Inside uses are shown (user)
        self.custom_rows, self._custom_shown = [], None
        self._build_nested(opts)
        self._build_tiles(opts)
        self._build_ripples(opts)
        # with Outline: where two drawer colours meet is outline too
        self.borders_var = tk.BooleanVar(value=False)
        self.borders_box = ttk.Checkbutton(opts, text=tr("panel_custom.borders"), variable=self.borders_var,
                                           command=lambda: self.set_custom("borders", self.borders_var.get()))
        self.custom_rows.append((self.borders_box, dict(anchor="w", pady=(1, 0))))
        Tooltip(self.borders_box, tr("panel_custom.borders_tip"))
        # more colours than a shape can hold: extras merge into the last
        self.colours_warn = ttk.Label(opts, text="", foreground=GAP_COLOR, font=look.font(8),
                                      wraplength=int(HZ_WRAP * self.scale), justify="left")
        self.custom_rows.append((self.colours_warn, dict(anchor="w")))
        g = self.gate_row = ttk.Frame(opts)
        self.custom_rows.append((g, dict(anchor="w")))
        lb = ttk.Label(g, text=tr("panel_custom.gate"))
        lb.grid(row=0, column=0, sticky="w")  # lines up with the Nested / Tiles columns (line_up)
        self.gate_entry = ttk.Entry(g, textvariable=self.gate_var, width=7)
        self.gate_entry.grid(row=0, column=1, sticky="w", padx=4)
        unit_word(ttk.Label(g, foreground=look.HINT), self.gate_var, "unit.ticks", "unit.tick").grid(row=0, column=2,
                                                                                                   sticky="w")
        self.gate_entry.bind("<Return>", lambda e: self.on_gate())
        leave_box(self, self.gate_entry, self.gate_var, self.on_gate)
        self._hz_ok = None  # shapes skip_hz was OK'd for; not asked again while selected
        Scrub(self, [(self.gate_entry, self.gate_var, self.on_gate)], GATE_STEPS, 1, 10 ** 7, label=lb)
        # orange with a Range: a new number typed here removes the Range
        ttk.Style(self).configure("Gap.TEntry", foreground=GAP_COLOR)
        self.gate_tip = Tooltip(self.gate_entry, "")
        # Range: gate runs from this one to a second across the shape (gaterange.py); own window (user: more room there)
        self.range_btn = ttk.Button(g, text=tr("panel_custom.range"), command=lambda: open_range_graph(self))
        self.range_btn.grid(row=0, column=3, columnspan=3, sticky="w", padx=(8, 0))
        Tooltip(self.range_btn, tr("panel_custom.range_tip"))
        # gate = one wave of a tone (custom.py); the panel keeps only the switch, Notes and warnings (user)
        h = self.hz_row = ttk.Frame(opts)
        self.custom_rows.append((h, dict(anchor="w", pady=(1, 0))))
        self.hz_var = tk.BooleanVar()
        self.hz_check = ttk.Checkbutton(h, text=tr("panel_custom.hz_bass"), variable=self.hz_var, command=self.on_hz)
        self.hz_check.grid(row=0, column=0, sticky="w")
        self.hz_check_tip = Tooltip(self.hz_check, tr("panel_custom.hz_tip"))
        self.hz_notes_btn = ttk.Button(h, text=tr("panel_custom.hz_notes"), command=lambda: open_hz(self))
        self.hz_notes_btn.grid(row=0, column=1, sticky="w", padx=4)
        Tooltip(self.hz_notes_btn, tr("panel_custom.hz_notes_tip"))
        self.hz_info = ttk.Label(opts, text="", foreground=GAP_COLOR, font=look.font(8),  # short-gate warnings
                                 wraplength=int(HZ_WRAP * self.scale), justify="left")
        self.hz_stale = ttk.Frame(opts)  # shown after the BPM changed: the tone is off until updated
        ttk.Label(self.hz_stale, text=tr("panel_custom.hz_stale"), foreground=GAP_COLOR, font=look.font(8),
                  wraplength=int(HZ_WRAP * self.scale), justify="left").pack(anchor="w")
        b = ttk.Button(self.hz_stale, text=tr("panel_custom.hz_update"), command=self.update_hz)
        b.pack(anchor="w", pady=(1, 2))
        Tooltip(b, tr("panel_custom.hz_update_tip"))
        for w in (self.hz_info, self.hz_stale):
            self.custom_rows.append((w, dict(anchor="w")))
        e = self.ends_row = ttk.Frame(opts)
        self.custom_rows.append((e, dict(anchor="w", pady=(1, 0))))
        ttk.Label(e, text=tr("panel_custom.ends")).grid(row=0, column=0, sticky="w")
        self.ends_var = tk.StringVar(value=END_CHOICES[0][1])
        self.ends_box = ttk.Combobox(e, textvariable=self.ends_var, values=[t for _, t in END_CHOICES],
                                     state="readonly", width=15)
        self.ends_box.grid(row=0, column=1, columnspan=5, sticky="w", padx=4)
        self.ends_box.bind("<<ComboboxSelected>>", lambda ev: (
            self.set_custom("ends", ENDS[self.ends_box.current()]), self.roll.focus_set()))
        Tooltip(self.ends_box, tr("panel_custom.ends_tip"))
        a = self.start_row = ttk.Frame(opts)
        self.custom_rows.append((a, dict(anchor="w", pady=(1, 0))))
        ttk.Label(a, text=tr("panel_custom.start")).grid(row=0, column=0, sticky="w")
        choices = ttk.Frame(a)
        choices.grid(row=0, column=1, columnspan=5, sticky="w")
        self.align_buttons = []
        for value, text, tip in ALIGN_CHOICES:
            b = ttk.Radiobutton(choices, text=text, value=value, variable=self.align_var,
                                command=lambda: self.set_custom("align", self.align_var.get()))
            b.pack(side="left", padx=(0 if self.align_buttons else 4, 0))  # tight spacing: room for the dark look
            Tooltip(b, tip)
            self.align_buttons.append(b)
        # outline gate: thin outline notes grow inward (custom.grow_inward)
        o = self.edge_row = ttk.Frame(opts)
        self.custom_rows.append((o, dict(anchor="w", pady=(1, 0))))
        lb = ttk.Label(o, text=tr("panel_custom.edge"))
        lb.grid(row=0, column=0, sticky="w")
        self.edge_var = tk.StringVar()
        self.edge_entry = ttk.Entry(o, textvariable=self.edge_var, width=7)
        self.edge_entry.grid(row=0, column=1, sticky="w", padx=4)
        unit_word(ttk.Label(o, foreground=look.HINT), self.edge_var, "panel_custom.edge_unit",
                  "panel_custom.edge_unit_one").grid(row=0, column=2, sticky="w")
        for w in (lb, self.edge_entry):
            Tooltip(w, tr("panel_custom.edge_tip"))
        m = self.edge_mode_row = ttk.Frame(opts)
        self.custom_rows.append((m, dict(anchor="w", pady=(1, 0))))
        self.edge_mode_box = ttk.Combobox(m, values=[t for _, t in EDGE_CHOICES], state="readonly", width=15)
        self.edge_mode_box.grid(row=0, column=1, sticky="w", padx=4)
        # one column shared by these rows; later columns come from each pattern's own rows (all three widest together
        # cut Tiles off)
        for table in (self.nested_table, self.tiles_table, self.ripples_table):
            line_up(table)
        line_up([], labels=[g, h, e, a, o, m] + self.nested_table + self.tiles_table + self.ripples_table)
        self.edge_mode_box.bind("<<ComboboxSelected>>", lambda e: (self.set_custom(
            "edge_mode", EDGE_CHOICES[self.edge_mode_box.current()][0]), self.roll.focus_set()))
        Tooltip(self.edge_mode_box, tr("panel_custom.edge_mode_tip"))
        self.edge_entry.bind("<Return>", lambda e: self.on_edge())
        leave_box(self, self.edge_entry, self.edge_var, self.on_edge)
        Scrub(self, [(self.edge_entry, self.edge_var, self.on_edge)], GATE_STEPS, 0, 10 ** 7, label=lb)
        # faint preview line on the piano roll while the edge box is in use (roll_draw.draw_edge_preview; user)
        self._edge_use = set()
        for w, on, off in ((lb, "<Enter>", "<Leave>"), (self.edge_entry, "<Enter>", "<Leave>"),
                           (self.edge_entry, "<FocusIn>", "<FocusOut>"), (lb, "<ButtonPress-1>", "<ButtonRelease-1>")):
            why = (str(w), on)
            w.bind(on, lambda e, why=why: self.edge_using(why, True), add="+")
            w.bind(off, lambda e, why=why: self.edge_using(why, False), add="+")
        self.edge_var.trace_add("write", lambda *_: self.edge_using(None, None))
        self.cancel_var = tk.BooleanVar(value=True)
        self.cancel_box = ttk.Checkbutton(opts, text=tr("panel_custom.overlaps_cancel_out"), variable=self.cancel_var,
                                          command=lambda: self.set_custom("union", not self.cancel_var.get()))
        self.custom_rows.append((self.cancel_box, dict(anchor="w", pady=(2, 0))))
        Tooltip(self.cancel_box, CANCEL_TIP)
        self.custom_info = ttk.Label(box, text="", foreground=look.HINT, font=look.font(8),
                                     wraplength=int(300 * self.scale), justify="left")
        self.custom_info.pack(fill="x", pady=(2, 0))

    def refresh_custom_names(self):
        set_names(self.custom_combo, *library_choices())  # folders show as grey headings

    def custom_template(self, name):
        """Library shape as (strokes in the 0..1 box, drawn width and height, areas), or None."""
        if not name:
            return None
        now = shape_stamp(name)  # cached until the file changes: reading a big shape took 0.7 s on every click
        kept = self._templates.get(name.lower())
        if kept and kept[0] == now:
            return kept[1]
        strokes, areas = load_drawing(name)
        tpl = normalize_strokes(strokes) + (normalize_areas(strokes, areas),) if strokes else None
        if len(self._templates) >= 8:
            self._templates.clear()
        self._templates[name.lower()] = (now, tpl)
        return tpl

    def not_in_library(self, sh):
        """True when a placed shape's library shape was renamed or deleted (it keeps its own drawing)."""
        name = sh.get("name", "")
        made = {t.title() for t in STROKE_TOOLS} | {tr("custom.live_drawing"), tr("hz.name")}
        if sh.get("polygon") or sh.get("text") or "notes" in sh or name in made:
            return False
        return name.lower() not in {n.lower() for n in library_names()}

    def new_custom(self, strokes, b0, p0, b1, p1, areas=(), drawn=None):
        """Places a library shape in a box; drawn = its width and height as drawn, kept as its proportions."""
        sh = dict(self.defaults, kind="custom", name=self.custom_shape, strokes=copy.deepcopy(strokes),
                  **custom_settings(self.custom_defaults), pts=box_frame(b0, p0, b1, p1))
        if drawn:
            sh["round"] = 1 / drawn
        if areas:
            sh["areas"] = copy.deepcopy(list(areas))
        return sh

    def custom_targets(self):
        """Shapes the custom panel changes: the selected ones, or the new-shape settings when none."""
        customs = []
        for i in sorted(self.sels):
            sh = self.shapes[i]
            if sh.get("merge"):  # merged shape: its parts, via merge.refit
                customs += [p for p in sh["merge"]["parts"]
                            if p["kind"] == "custom" and "notes" not in p and not p.get("text")]
            elif sh["kind"] == "custom":
                customs.append(sh)
        return customs or ([] if self.sels else [self.custom_defaults])

    def hz_targets(self):
        """Shapes the Hz bass settings change: custom targets plus selected funnels."""
        return self.custom_targets() + [self.shapes[i] for i in sorted(self.sels) if self.shapes[i]["kind"] == "funnel"]

    def sync_hz_panels(self):
        """Refreshes both panels after a Hz bass change."""
        self.sync_custom()
        self.sync_funnel()

    def merge_part(self, t, parts=None):
        """True when t is a part of a merged shape (its outline never changes, user). parts: merge_part_ids() result,
        passed in when checking many shapes (slow per shape)."""
        return id(t) in (self.merge_part_ids() if parts is None else parts)

    def merge_part_ids(self):
        return {id(p) for sh in self.shapes if sh.get("merge") for p in sh["merge"]["parts"]}

    def even_targets(self):
        """Custom targets for the Even tick, minus merged parts (their outline never changes, user) and shapes Even
        can't use."""
        parts = self.merge_part_ids()
        return [t for t in self.custom_targets() if id(t) not in parts and even_can(t)]

    def sync_even(self):
        """Shows or greys the Even tick; greyed until every target has an Inside fill with a gate (user 2026-11-17)."""
        tgts = self.custom_targets() if self._rows["custom"] else []
        if tgts and tgts[0] is self.custom_defaults and self.tool.get() in ("text", "hz"):
            tgts = []  # no Even tick for new text or Hz bass settings
        parts = self.merge_part_ids() if tgts else ()
        shown = bool(tgts) and all(id(t) not in parts and even_kind(t) for t in tgts)
        usable = shown and all(even_can(t) for t in tgts)
        ons = {bool(t.get("even")) for t in tgts}
        self._loading = True
        self.even_var.set(ons == {True})
        self._loading = False
        self.even_tick.state(["alternate" if len(ons) > 1 else "!alternate", "!disabled" if usable else "disabled"])
        self.even_tip.text = tr("panel_custom.even_tip") + ("" if usable else tr("panel_custom.even_needs"))
        self.even_tip.why = tr("panel_custom.even_needs").strip()
        pack_shown(self.even_tick, shown, anchor="w", before=self.vel_row, pady=(0, 3))
        # no Deform row for a selected Even shape: its bends would break the steps (user)
        pack_shown(self.deform_box, not any(even_on(self.shapes[i]) for i in self.sels), fill="x", pady=(4, 0),
                   after=self.recolour_box)
        return usable and True in ons  # True when Even steps are usable and on: the rows it replaces are hidden.

    def on_even(self):
        """Even tick changed: one undo step for all shapes it changes."""
        if self._loading:
            return
        self.even_tick.state(["!alternate"])
        value = self.even_var.get()
        tgts = [t for t in self.even_targets() if bool(t.get("even")) != value]
        if not tgts:
            return self.sync_custom()
        if any(t is not self.custom_defaults for t in tgts):
            self.push_undo(name=CUSTOM_NAMES["even"])
        for t in tgts:
            if value:
                t["even"] = True
                if t is not self.custom_defaults:  # ticking snaps corners, each moving least (user)
                    t.update(ticked(t, self.ppq))  # keeps the drawing for unticking
            elif t is self.custom_defaults:
                t["even"] = False
            else:
                t.pop("even", None)  # only set while on
                back = unticked(t)  # drawing from before the tick (user)
                if back:
                    t["pts"], t["strokes"] = back
                t.pop("even_free", None)
        self.shapes_changed()
        self.sync_custom()
        self.roll.focus_set()
        if value:
            self.tips.show("even_steps", wait=True)  # first tick: explains how it's edited

    def even_settle(self, remake=True):
        """Snaps selected Even shapes' corners on a let go, turn or Inside change (user), in that action's undo step.
        Only box changes keep unticking able to restore the drawing; remake=False: the caller remakes the notes."""
        changed = False
        for i in sorted(self.sels):
            sh = self.shapes[i] if i < len(self.shapes) else None
            if not sh or sh.get("kind") != "custom" or not even_on(sh):
                continue
            pts, strokes = snapped_shape(sh, self.ppq)
            if same_drawing(pts, strokes, sh["pts"], sh["strokes"]):
                continue
            mine = (sh.get("even_free") or {}).get("mark") == drawing_mark(sh["strokes"])
            sh["pts"], sh["strokes"] = pts, strokes
            if mine:
                sh["even_free"] = remarked(sh, strokes)
            changed = True
        if changed and remake:
            self.shapes_changed()

    def sync_custom(self):
        tgts, placed, tool, live, even = self._sync_custom_rows()
        if not self._rows["custom"]:
            return
        self.sync_polygon()
        parts, text, pasted = self._sync_custom_layout(tgts, placed, tool)
        if pasted:
            self._sync_custom_pasted(tgts)
            return
        name, gaps, fill, shown, ends, rg = self._sync_custom_fill(tgts, placed, tool, live, text, even)
        spam, hz, ranged = self._sync_custom_fill_box(tgts, placed, text, even, gaps, fill, shown, ends, rg)
        apart, outline = self._sync_custom_apart(tgts, text, fill, shown, spam, hz)
        self._sync_custom_shown_rows(tgts, placed, text, even, name, fill, shown, ends, spam, hz, ranged, apart,
                                     outline)
        self._sync_custom_info(tgts, placed, tool, live, parts, name, gaps, fill, shown)

    def _sync_custom_rows(self):
        tgts = self.custom_targets()
        placed = bool(tgts) and tgts[0] is not self.custom_defaults
        tool = self.tool.get()
        # tools that make custom shapes (with Live shape, the drawing tools too)
        live = self.live.get() and tool in STROKE_TOOLS
        makes_custom = tool in ("custom", "text", "hz") or tool in BOX_TOOLS or live
        # no Last note row for custom shapes and funnels
        kinds = {self.shapes[i]["kind"] for i in self.sels} or {"custom" if makes_custom else tool}
        self._rows["last"] = not kinds <= {"custom", "funnel"}
        runs = kinds <= {"gliss"}  # Glissando runs: Last note on, Notes by snap off (user 2026-11-02)
        if runs == bool(self.by_snap_rows[0].winfo_manager()):
            for row in self.by_snap_rows:
                if runs:
                    row.pack_forget()
                else:
                    row.pack(fill="x", pady=(2, 0))
        self._rows["custom"] = placed or bool(tgts and makes_custom)
        self.layout_rows()
        even = self.sync_even()  # Even on hides Ends, Centred, Copy angle and Turn (free turn and skew on the roll too)
        return tgts, placed, tool, live, even

    def _sync_custom_layout(self, tgts, placed, tool):
        # text and Hz bass tool shapes: no library shape to pick (user: its box is only its notes)
        parts = self.merge_part_ids()
        text = (all(t.get("text") or "notes" in t or hz_tool(t) or self.merge_part(t, parts) for t in tgts) if placed
                else tool in ("text", "hz"))
        # pasted notes: no fill (the notes are the shape)
        pasted = placed and all("notes" in t for t in tgts)
        if not self.custom_fill_row.winfo_manager():
            self.custom_fill_row.pack(fill="x", before=self.custom_info)
        if text and self.custom_shape_row.winfo_manager():
            self.custom_shape_row.pack_forget()
            self.custom_fill_row.pack_configure(pady=0)
        elif not text and not self.custom_shape_row.winfo_manager():
            self.custom_shape_row.pack(fill="x", before=self.custom_fill_row)
            self.custom_fill_row.pack_configure(pady=(4, 0))
        return parts, text, pasted

    def _sync_custom_pasted(self, tgts):
        self.missing_note.pack_forget()
        self.custom_fill_row.pack_forget()
        own = all(t.get("own_vel") for t in tgts)
        if all("picture" in t for t in tgts):
            n = sum(self.note_count(t) for t in tgts)
            self.custom_info.config(text=trn("image.panel", n, value=n))
            return
        self.custom_info.config(text=(
            trn("panel_custom.pasted_notes", sum(self.note_count(t) for t in tgts),
                value=sum(self.note_count(t) for t in tgts))
            + (tr("panel_custom.they_keep_their_own_velocities_until")
               if own else "")
            + tr("panel_custom.drag_a_corner_or_side_to")))
        return

    def _sync_custom_fill(self, tgts, placed, tool, live, text, even):
        # gaps: Fill / Spam close them with straight lines (custom.fill_plan)
        if placed:
            name, gaps = tgts[0]["name"], max(len(gap_lines(t)) for t in tgts)
        elif tool != "custom":  # drawn on the roll: fill settings apply to what gets drawn
            name, gaps = tr("custom.live_drawing") if live else tool.title(), 0
        else:
            name, tpl = self.custom_shape, self.custom_template(self.custom_shape)
            gaps = len(open_paths(tpl[0])) if tpl else 0
        fill, gate = tgts[0]["fill"], tgts[0]["gate"]
        # Nested / Tiles / Ripples are Fill / Spam with steps, tiles or rings
        # not for text or the Hz bass tool, even if new shapes have one
        shown = (fill if text else "nested" if nested_on(tgts[0]) else "tiles" if tiles_on(tgts[0])
                 else "ripples" if ripples_on(tgts[0]) else fill)
        missing = placed and not text and self.not_in_library(tgts[0])
        self.custom_combo.config(style="Missing.TCombobox" if missing else "TCombobox")
        pack_shown(self.missing_note, missing, fill="x", pady=(2, 0), after=self.custom_shape_row)
        self._loading = True
        self.custom_pick.set(MISSING_MARK + name if missing else name)
        self.fill_var.set(shown)
        self.gate_var.set(fmt(gate_ticks(gate, self.ppq)))  # whole ticks only, as the notes use
        self.edge_var.set(fmt(edge_gate(tgts[0], self.ppq)))
        self.edge_entry.config(style="TEntry")
        align = tgts[0].get("align", "auto")
        self.align_var.set("auto" if even and align == "centred" else align)  # Centred is Auto when Even steps are on
        ends = tgts[0].get("ends", "drop")
        self.ends_box.current(ENDS.index(ends) if ends in ENDS else 0)
        rg = tgts[0].get("range")
        self.gate_entry.config(style="Gap.TEntry" if rg else "TEntry")
        self.gate_tip.text = tr("panel_custom.gate_ranged_tip", a=gate_ticks(gate, self.ppq),
                                b=gate_ticks(rg["to"], self.ppq)) if rg else ""
        self._loading = False
        return name, gaps, fill, shown, ends, rg

    def _sync_custom_fill_box(self, tgts, placed, text, even, gaps, fill, shown, ends, rg):
        gap = (tr("panel_custom.the_outline_has_a_gap_it") if gaps == 1 else
               tr("panel_custom.the_outline_has_gaps_each_is", gaps=gaps) if gaps else "")
        if gap:
            gap += tr("panel_custom.ends_that_nearly_touch_1_64")
        texts = {value: (text, tip) for value, text, tip in FILL_CHOICES}
        self.fill_box.config(style="Gap.TCombobox" if gaps and shown in APART_FILLS else "TCombobox")
        self.fill_tip.text = texts[shown][1] + ("\n\n" + gap if gap and shown in APART_FILLS else "")
        spam = fill in SPAM_FILLS
        hz = self.sync_hz(tgts, spam, placed)  # Hz bass has its own gate and grid: gate, ends and start off
        self.gate_entry.config(state="normal" if spam and not hz else "disabled")
        self.ends_box.config(state="readonly" if spam and not hz else "disabled")
        self.range_btn.config(state="normal" if spam and not hz else "disabled")
        # Hz bass needs a spam fill: Empty / Fill / patterns left out until unticked (user); text: no patterns
        self.fill_offered = [v for v, _, _ in FILL_CHOICES
                             if v in SPAM_FILLS or not hz and not (v in PATTERN_FILLS and text)]
        set_names(self.fill_box, [texts[v][0] for v in self.fill_offered if v not in PATTERN_FILLS],
                  [texts[v][0] for v in self.fill_offered if v in PATTERN_FILLS])
        self.fill_box.set(texts[shown][0])
        # orange in the open list too, like the box
        listed = list(self.fill_box.cget("values"))
        self.fill_box.row_colours = {listed.index(texts[v][0]): GAP_COLOR for v in self.fill_offered
                                     if gaps and v in APART_FILLS}
        self.sync_nested(tgts[0])
        self.sync_tiles(tgts[0])
        self.sync_ripples(tgts[0])
        ranged = spam and not hz and bool(rg)  # Range: its own grid from the left edge, so no ends or start
        for b in self.align_buttons:  # stretched gates fill each key, so the start doesn't matter
            b.config(state="normal" if spam and not hz and (ends != "stretch" or even) else "disabled")
        pack_shown(self.align_buttons[2], not even, side="left", padx=(4, 0))
        return spam, hz, ranged

    def _sync_custom_apart(self, tgts, text, fill, shown, spam, hz):
        self._loading = True
        self.cancel_var.set(not tgts[0].get("union"))
        apart = bool(tgts[0].get("apart"))
        self.apart_var.set(APART_CHOICES[apart])
        self.borders_var.set(bool(tgts[0].get("borders")))
        self._loading = False
        lonely = apart and self.channel_mode.get() != "auto"  # Outline without Multi channel: all notes on one channel
        self.apart_box.config(style="Gap.TCombobox" if lonely else "TCombobox")
        self.apart_tip.text = APART_TIP + (APART_NEEDS if lonely else "")
        pack_shown(self.apart_box, shown in APART_FILLS, side="left", padx=(8, 0))
        outline = fill in ("empty", "outline_spam") or apart  # Fill / Spam: only with Outline
        self.edge_entry.config(state="normal" if outline else "disabled")
        self._loading = True
        self.edge_mode_box.current(1 if tgts[0].get("edge_mode") == "sideways" else 0)
        self._loading = False
        self.edge_mode_box.config(state="readonly" if outline and tgts[0].get("edge") else "disabled")
        self.cancel_box.config(state="normal" if fill in ("fill", "spam") and not text else "disabled")
        spam_why = tr("panel_custom.why_hz") if hz else tr("panel_custom.why_spam")
        for w in (self.gate_entry, self.ends_box, self.range_btn):
            greyed_why(w, spam_why)
        for b in self.align_buttons:
            greyed_why(b, spam_why if not spam or hz else tr("panel_custom.why_stretch"))
        greyed_why(self.edge_entry, tr("panel_custom.why_outline"))
        greyed_why(self.edge_mode_box, tr("panel_custom.why_outline") if not outline else tr("panel_custom.why_edge"))
        greyed_why(self.cancel_box, tr("panel_custom.why_text") if text else tr("panel_custom.why_cancel"))
        return apart, outline

    def _sync_custom_shown_rows(self, tgts, placed, text, even, name, fill, shown, ends, spam, hz, ranged, apart,
                                outline):
        ids = {id(t) for t in tgts}
        self.stale_ok += 1  # background notes: last count used, never waited for
        try:
            had = self.colours_wanted
        finally:
            self.stale_ok -= 1
        wanted = max([had[i] for i, s in enumerate(self.shapes) if id(s) in ids and i < len(had)] or [0])
        most = most_colours(self.all16())
        if wanted > most:
            self.colours_warn.config(text=tr("panel_custom.too_many_colours", n=wanted, most=most))
        rows = {self.colours_warn: wanted > most, self.gate_row: spam and not hz,
                self.hz_row: spam and shown not in PATTERN_FILLS, self.hz_info: self.hz_short_on,
                self.hz_stale: self.hz_stale_on, self.ends_row: spam and not hz and not ranged,
                self.start_row: spam and not hz and ends != "stretch" and not ranged,
                self.edge_row: outline,
                self.edge_mode_row: outline and bool(tgts[0].get("edge")),
                self.cancel_box: fill in ("fill", "spam") and not text,
                self.borders_box: fill in ("fill", "spam") and apart and shown not in PATTERN_FILLS
                and self.coloured_areas(tgts, placed, name)}
        if even:  # Even steps: no leftover to end, no free turn of the copies
            rows[self.ends_row] = False
        rows.update(self.nested_row_states(tgts[0], shown == "nested", even))
        rows.update(self.tiles_row_states(tgts[0], shown == "tiles"))
        rows.update(self.ripples_row_states(tgts[0], shown == "ripples"))
        self.show_custom_rows({w for w, on in rows.items() if on})

    def _sync_custom_info(self, tgts, placed, tool, live, parts, name, gaps, fill, shown):
        if not placed and live:
            info = tr("panel_custom.live_shape_what_you_draw_goes")
        elif not placed and tool == "text":
            info = tr("panel_custom.inside_fill_for_new_text")
        elif not placed and tool == "hz":
            info = tr("panel_custom.hz_tool_info")
        elif not placed and tool in BOX_TOOLS:
            info = tr("panel_custom.drag_a_box_on_the_piano", tool=tool)
        elif not placed and not self.custom_template(name):
            info = tr("panel_custom.pick_a_shape_or_make_one")
        elif placed:
            # merged shape: counted as it is now, not as its two parts were
            counted = ([self.shapes[i] for i in sorted(self.sels) if self.shapes[i]["kind"] == "custom"]
                       if any(self.merge_part(t, parts) for t in tgts) else tgts)
            # a drag's slow count waits for the let go; background notes come first (user 2026-11-16: every drag step
            # waited for a slow count)
            if self._bg_notes or self.scrubbing is True and self._count_time > COUNT_HELD_S:
                info = tr("panel_custom.counting")
                self.count_owed = True  # shapes_changed syncs again when they're in
            else:
                started = time.perf_counter()
                total = sum(self.note_count(t) for t in counted)
                self._count_time = time.perf_counter() - started
                info = trn("panel_custom.n_notes", total, n=total)
            if gaps and fill in ("fill", "spam"):
                info += (tr("panel_custom.one_gap_in_the_outline_filled") if gaps == 1 else
                         tr("panel_custom.gaps_in_the_outline_filled_as", gaps=gaps))
            if any(t.get("areas") for t in tgts):  # areas coloured in the drawer (areas.py)
                if fill not in ("fill", "spam"):
                    info += tr("panel_custom.areas_need_fill")
                elif self.channel_mode.get() != "auto" and any(a[2] for t in tgts for a in t.get("areas", ())):
                    info += tr("panel_custom.areas_need_multi")
            if shown in PATTERN_FILLS and self.channel_mode.get() != "auto":
                info += tr("panel_custom." + shown + "_needs_multi")
        else:
            info = tr("panel_custom.drag_a_box_on_the_piano_2")
        if placed and tool != "text":
            info += tr("panel_custom.drag_a_corner_or_side_to_2")
            if live and len(tgts) == 1:
                info += tr("panel_custom.live_shape_what_you_draw_now")
            if self.stroke is not None and len(tgts) == 1:
                info += (tr("panel_custom.picked_stroke_of_del_delete_it", stroke=self.stroke + 1,
                            n=len(tgts[0]['strokes'])))
        self.custom_info.config(text=info)

    def on_custom_pick(self):
        """A shape picked in the box: used for new custom shapes and swapped into the selected ones."""
        name = self.custom_pick.get()
        tpl = self.custom_template(name)
        if not tpl:
            messagebox.showerror(tr("panel_custom.spiderweb"), tr("panel_custom.couldn_t_read_the_shape", name=name))
            return self.sync_custom()
        self.custom_shape = name
        parts = self.merge_part_ids()
        tgts = [t for t in self.custom_targets()
                if t is not self.custom_defaults and not t.get("text") and "notes" not in t and not hz_tool(t)
                and not self.merge_part(t, parts)]  # a merged shape's outline is never changed (user)
        if tgts:
            self.push_undo(name=tr("panel_custom.custom_shape"))
            for t in tgts:
                t["name"], t["strokes"] = name, copy.deepcopy(tpl[0])
                t.pop("areas", None)
                if tpl[2]:
                    t["areas"] = copy.deepcopy(tpl[2])
                t.pop("round", None)  # the drawn proportions come along, like new_custom (used by the outline gate)
                if tpl[1]:
                    t["round"] = 1 / tpl[1]
                t.pop("polygon", None)
                if t.get("fit"):
                    fit_upright(t)
            self.shapes_changed()
        if self.tool.get() in BOX_TOOLS:  # Circle / Polygon: a picked library shape switches back to Custom shape
            self.tool.set("custom")
        self.sync_custom()
        self.schedule_autosave()

    def on_fill_pick(self):
        """An Inside fill picked in its dropdown; the grey line between plain fills and patterns picks nothing."""
        k = name_index(self.fill_box)
        if 0 <= k < len(self.fill_offered):
            self.set_custom("fill", self.fill_offered[k])
        self.roll.focus_set()

    def coloured_areas(self, tgts, placed, name):
        """True if an area of these shapes, or of the library shape new ones use, has a colour (areas.py)."""
        if placed:
            return any(a[2] for t in tgts for a in t.get("areas", ()))
        tpl = self.custom_template(name) if self.tool.get() == "custom" else None
        return bool(tpl and any(a[2] for a in tpl[2]))

    def set_custom(self, key, value):
        """A custom shape setting changed in the panel (fill, gate, align or a CUSTOM_FLAGS switch)."""
        if self._loading:
            return
        if key == "fill" and value == "tiles":  # Tiles fill: panel_tiles.py
            return self.pick_tiles()
        if key == "fill" and value == "nested":  # Nested fill: panel_nested.py
            return self.pick_nested()
        if key == "fill" and value == "ripples":  # Ripples fill: panel_ripples.py
            return self.pick_ripples()
        tgts = self.custom_targets()

        def same(ts):
            return all(abs(t[key] - value) < 1e-12 if key == "gate" else abs(t.get(key, 0) - value) < 1e-12
                       if key == "edge" else bool(t.get(key)) == value if key in CUSTOM_FLAGS
                       else t.get(key) == value and not (key == "fill" and (nested_on(t) or tiles_on(t) or ripples_on(t)))
                       for t in ts)

        if same(tgts):  # nothing to change: no Hz bass warning either
            return self.sync_custom()
        if key == "gate" or key == "fill" and value not in SPAM_FILLS:  # a Hz bass's gate is its tone's
            tgts = self.skip_hz(tgts)
            if not tgts or same(tgts):
                return self.sync_custom()
        placed = [t for t in tgts if t is not self.custom_defaults]
        if not self.confirm_big([dict(t, **{key: value}) for t in placed]):
            return self.sync_custom()
        if placed:
            self.push_undo(name=CUSTOM_NAMES.get(key, key))
        for t in tgts:
            was = dict(t)  # as it was: a Range's bent outline is read with its own gate
            if key == "gate" and t is not self.custom_defaults and even_on(t) and not t.get("range"):
                t["pts"], t["strokes"] = gate_stretched(t, value, self.ppq)  # Even steps: the shape stretches, every
                # step the same number of gates (user)
                if t.get("even_free"):  # unticking gives the drawing back, stretched too
                    t["even_free"] = remarked(t, t["strokes"])
            t[key] = value
            if key == "fill":  # another fill: Nested steps, tiles and rings are shelved for later
                shelve_patterns(t)
            if key == "gate" and t.get("range"):  # a new gate typed in the panel = one flat gate again (user)
                t["range_kept"] = t.pop("range")  # kept for the Range window to bring back
                if t is not self.custom_defaults and even_on(t):  # Even steps: a bent outline goes straight
                    t["pts"], t["strokes"], free = range_restored(was, t, self.ppq)
                    if free:
                        t["even_free"] = free
            if not value and (key in ("edge", "edge_mode") or key in CUSTOM_FLAGS and t is not self.custom_defaults):
                t.pop(key, None)  # shapes only keep these keys when on
        if key == "fill":  # Spam again with Even steps ticked: snapped in this step
            self.even_settle(remake=False)
        self.shapes_changed()
        self.sync_custom()
        if key == "fill":  # Colours' "Each key row" is greyed or not by the fill
            self.sync_colours()
        if key == "fill" and value != "empty":
            self.tips.show("fill", wait=True)

    def skip_hz(self, tgts):
        """Returns the shapes a gate / Range / fill change goes to. Hz bass is left out after an OK / Cancel warning ([]
        on Cancel, which holds for the rest of the drag); asked once per selection, not at every drag step (user: they
        don't mix)."""
        rest = [t for t in tgts if not t.get("hz")]
        if len(rest) == len(tgts) or not rest:
            return rest
        picked = {id(t) for t in tgts}
        if self._hz_ok == picked:
            return rest
        sc = self._scrub
        if sc and sc.get("hz_no"):
            return []
        ok = messagebox.askokcancel(tr("panel_custom.spiderweb"), tr("panel_custom.hz_skipped"), icon="warning",
                                    parent=self)
        self._hz_ok = picked if ok else None
        if sc and not ok:
            sc["hz_no"] = True
        return rest if ok else []

    def on_gate(self, left=False):
        """The Gate box entered, in whole ticks (a fraction is rounded, user). left: the box was only left, so applied
        only if the number changed (else every shape gets the first one's gate)."""
        if (self._loading or str(self.gate_entry.cget("state")) == "disabled"
                or left and unchanged(self.gate_entry)):
            return
        try:
            ticks = calc(self.gate_var.get())
            if not 0.5 <= ticks <= 10 ** 7:
                raise ValueError
        except (ValueError, ZeroDivisionError):
            bad(self.gate_entry)
            return
        self.set_custom("gate", math.floor(ticks + 0.5) / self.ppq)
        good(self.gate_entry)  # the box then shows the whole ticks

    def commit_typing(self):
        """A number typed but not entered goes to its shapes before the selection changes (user: a click on the piano
        roll lost it, or gave it to new shapes)."""
        try:
            w = self.focus_get()
        except KeyError:  # a dropdown's list has the keyboard
            return
        if w in self.leave_boxes:
            self.leave_boxes[w]()

    def edge_using(self, why, on):
        """The outline gate box started or stopped being used (why = which way; None = its number changed): the piano
        roll's preview line follows the box while it's valid."""
        if why is not None:
            (self._edge_use.add if on else self._edge_use.discard)(why)
        g = None
        if self._edge_use and str(self.edge_entry.cget("state")) != "disabled":
            try:
                ticks = calc(self.edge_var.get())
                if 0.5 <= ticks <= 10 ** 7:
                    g = math.floor(ticks + 0.5) / self.ppq
            except (ValueError, ZeroDivisionError):
                pass
        if g != getattr(self, "edge_preview", None):
            self.edge_preview = g
            self.roll.request_redraw()

    def on_edge(self, left=False):
        """The smallest outline gate box in whole ticks (0 = off). left: as on_gate's."""
        if (self._loading or str(self.edge_entry.cget("state")) == "disabled"
                or left and unchanged(self.edge_entry)):
            return
        try:
            ticks = calc(self.edge_var.get() or "0")
            if not 0 <= ticks <= 10 ** 7:
                raise ValueError
        except (ValueError, ZeroDivisionError):
            bad(self.edge_entry)
            return
        self.set_custom("edge", math.floor(ticks + 0.5) / self.ppq)
        good(self.edge_entry)

    # ---- Hz bass (custom.py): spam whose gate is one wave of a tone

    def current_bpm(self):
        """The project's BPM, or None while its box holds something else."""
        try:
            bpm = calc(self.pvar["bpm"].get())
        except ValueError:
            return None
        return bpm if 4 <= bpm <= 100000 else None

    def hz_span(self, sh, hz):
        """(left edge, end) in beats where a Hz bass shape sounds: its box and its notes' falls."""
        left = left_edge(sh)
        return left, max([right_edge(sh)] + [left + sound_span(l) for l in layers_of(hz) if l.get("tones")])

    def hz_tempo_now(self, sh, hz=None, ppq=None):
        """(BPM at its left edge, tempo line or None) heard under the shape now (user 2026-10-23: it follows the
        Conductor pane's tempo). None while the BPM box holds no number; ppq: the project's by default, another PPQ
        moves a glide's steps."""
        base = self.current_bpm()
        if base is None or sh is self.custom_defaults or not sh.get("pts") and sh.get("kind") != "funnel":
            return None if base is None else (base, None)
        left, end = self.hz_span(sh, hz or sh.get("hz") or {})
        ppq = ppq or self.ppq
        key = (tempo_key(self.tempo), base, ppq, left, end)
        memo = self.__dict__.setdefault("_hz_now", {})  # redraws ask for thousands of steps: cached
        if key not in memo:  # worked out once, not per step
            if len(memo) > 32:
                memo.clear()
            memo[key] = self._hz_tempo_now(base, left, end, ppq)
        return memo[key]

    def _hz_tempo_now(self, base, left, end, ppq):
        runs = heard_tempo(self.tempo, base, ppq, int(end * ppq) + 2)
        if not runs:
            return base, None
        own = round(60_000_000 / base)

        def bpm_of(us):  # the BPM box's number where it's that tempo (an old Hz bass made at it matches exactly)
            return base if us == own else 60_000_000 / us
        a, e = left * ppq, end * ppq
        first = [us for t, us in runs if t <= a + 1e-9][-1:] or [runs[0][1]]
        steps = clean_tempo_steps([[0.0, bpm_of(first[0])]] + [[round(t / ppq - left, 9), bpm_of(us)]
                                                              for t, us in runs if a + 1e-9 < t < e - 1e-9])
        return (steps[0][1], steps) if steps else (bpm_of(first[0]), None)

    def hz_retimed(self, sh, hz):
        """hz made for the tempo heard under sh now ("bpm", plus "tempo" when it moves)."""
        now = self.hz_tempo_now(sh, hz)
        if now is None:
            return hz
        out = {k: v for k, v in hz.items() if k not in ("tempo", "tempo_ppq")}
        out["bpm"] = float(now[0])
        if now[1]:
            out["tempo"], out["tempo_ppq"] = [list(p) for p in now[1]], self.ppq  # copy: now is cached
        return out

    def hz_reached(self, old, new):
        """new's Hz settings after a Hz window edit of old: past where old sounded, made for the tempo heard there;
        where old sounded, the tempo it was made for (so a later tempo edit still warns)."""
        hz = new["hz"]
        ppq = hz.get("tempo_ppq") or self.ppq  # read at the PPQ its line was made at
        now = self.hz_tempo_now(new, hz, ppq)
        if now is None or not old.get("hz"):
            return hz
        ol, oe = self.hz_span(old, old["hz"])
        nl, ne = self.hz_span(new, hz)
        if nl >= ol - 1e-9 and ne <= oe + 1e-9:
            return hz
        a, e = ol - nl, oe - nl  # where old sounded, from new's left edge
        heard = {"tempo": now[1], "bpm": now[0]}
        at = sorted({0.0, max(a, 0.0), e, *(b for b, _ in hz.get("tempo") or () if a < b < e),
                     *(b for b, _ in now[1] or () if not a <= b < e)})
        steps = [[round(b, 9), float(tempo_at(hz if a - 1e-9 <= b < e - 1e-9 else heard, b))] for b in at if b >= 0]
        out = {k: v for k, v in hz.items() if k not in ("tempo", "tempo_ppq")}
        line = clean_tempo_steps(steps)
        out["bpm"] = line[0][1] if line else steps[0][1]
        if line:
            out["tempo"], out["tempo_ppq"] = line, ppq
        return out

    def hz_out_of_tune(self, sh):
        """True when the tempo under a Hz bass shape isn't the one it was made for; stays out of tune until updated (not
        remade by itself, user)."""
        hz = sh.get("hz")
        # read at the PPQ its line was made at: another PPQ moves a glide's steps, which is no tempo change
        now = self.hz_tempo_now(sh, hz, hz.get("tempo_ppq")) if hz else None
        if now is None:
            return False
        # compared by sound where it plays now: steps past its notes don't count, nor a step ending a hair off after a
        # move.
        left, end = self.hz_span(sh, hz)
        line = now[1] or [[0.0, now[0]]]
        cuts = sorted({0.0, *(b for b, _ in hz.get("tempo") or () if 0 < b < end - left),
                       *(b for b, _ in line if 0 < b < end - left)})
        at = np.array(cuts)
        size = np.diff(np.append(at, max(end - left, at[-1])))
        off = np.abs(np.log2(tempo_at(hz, at) / tempo_at({"tempo": line, "bpm": now[0]}, at))) * 1200
        return bool(np.any((off > HZ_TUNED_CENTS) & (size > 1e-6)))

    def hz_slowest(self, sh):
        """The slowest tempo under a Hz bass shape now (its shortest gates are there), or None."""
        now = self.hz_tempo_now(sh) if sh.get("hz") else None
        return None if now is None else min([now[0]] + [v for _, v in now[1] or ()])

    def sync_hz(self, tgts, spam, placed):
        """The Hz bass row shows tgts' settings and warnings (short gates, BPM changed). Returns True if Hz bass is on
        (and the fill is a spam one)."""
        # new shapes start with Hz bass off, except with the Hz bass tool
        new_off = not placed and self.tool.get() != "hz"
        hz = None if new_off else tgts[0].get("hz")
        self._loading = True
        self.hz_var.set(bool(hz))
        self._loading = False
        on = bool(hz) and spam
        # a Hz bass tool shape is only its notes: it can't be switched off, so it's deleted instead
        tool_made = placed and any(hz_tool(t) for t in tgts)
        parts = self.merge_part_ids()  # the Notes window can't reach the shapes in a merged one
        merged = placed and any(self.merge_part(t, parts) for t in tgts)
        self.hz_check.config(state="normal" if spam and not new_off and not tool_made and not merged else "disabled")
        self.hz_check_tip.text = tr("panel_custom.hz_tip") + (tr("panel_custom.hz_not_merged") if merged else "")
        self.hz_check_tip.why = (tr("panel_custom.hz_not_merged").strip() if merged else tr("panel_custom.why_hz_tool")
                                 if tool_made else tr("panel_custom.why_spam"))
        self.hz_stale_on = on and any(t.get("hz") and self.hz_out_of_tune(t) for t in tgts if t is not self.custom_defaults)
        slow = self.hz_slowest(tgts[0]) if on else None
        self.hz_short_on = on and shortest_gate(dict(hz, bpm=slow or hz["bpm"]), self.ppq) < HZ_SHORT
        if self.hz_short_on:
            text = tr("panel_custom.hz_short_fixed" if hz.get("fixed") else "panel_custom.hz_short").strip()
            self.hz_info.config(text=text)
        return on

    def show_custom_rows(self, want):
        """Shows only the rows under the Inside choices that are in want, in their own order."""
        shown = [w for w, _ in self.custom_rows if w in want]
        if shown == self._custom_shown:
            return
        self._custom_shown = shown
        for w, _ in self.custom_rows:
            w.pack_forget()
        for w, opts in self.custom_rows:
            if w in want:
                w.pack(**opts)

    def on_hz(self):
        """The Hz bass box ticked or cleared."""
        if self._loading:
            return
        self.set_hz({k: HZ_DEFAULTS[k] for k in ("key", "cents")} if self.hz_var.get() else None)

    def set_hz_cents(self, cents):
        """The Hz bass window's Pitch box: every target's tone moved by its own cents (one undo step)."""
        tgts = [t for t in self.hz_targets() if t.get("hz") and t["hz"]["cents"] != cents]
        if self._loading or not tgts:
            return
        placed = [t for t in tgts if t is not self.custom_defaults]
        new = [dict(t["hz"], cents=float(cents)) for t in tgts]
        if not self.confirm_big([dict(t, hz=h, gate=hz_gate(h, h["bpm"])) for t, h in zip(tgts, new)
                                 if t is not self.custom_defaults]):
            return
        if placed:
            self.push_undo(name=tr("panel_custom.hz_bass"))
        for t, h in zip(tgts, new):
            t["hz"] = h
            if t is not self.custom_defaults:  # new spam shapes keep their own gate
                t["gate"] = hz_gate(h, h["bpm"])
        self.shapes_changed()
        self.sync_hz_panels()
        if self.hz_window:
            self.hz_window.sync()
        self.schedule_autosave()

    def set_hz(self, hz, tgts=None):
        """Hz bass on (hz = {"key", "cents"}; gate from the BPM now) or off (None) for tgts (default: the custom panel's
        targets). Placed tones, fixed gates and grow stay."""
        tgts, bpm = tgts or self.custom_targets(), self.current_bpm()
        if hz and bpm is None:
            return self.sync_hz_panels()

        def changed(t):
            # Nested / Tiles / Ripples don't mix with Hz bass: taken off when it's on, settings kept
            no_pattern = PATTERN_FILLS if hz else ()
            new_ones = t is self.custom_defaults
            if hz:
                t = dict(t)
                shelve_patterns(t)
            if new_ones:  # shared with the Hz bass tool: new spam shapes keep their gate
                rest = {k: v for k, v in t.items() if k not in ("hz", "before_hz") + no_pattern}  # and Range too (user)
                return dict(rest, hz=dict(t.get("hz") or {"auto": AUTO}, bpm=float(bpm), **hz)) if hz else rest
            if not hz:  # off: the spam gate and Range it had come back (user)
                rest = {k: v for k, v in t.items() if k not in ("hz", "before_hz")}
                was = t.get("before_hz") if t.get("hz") else None
                if was:
                    rest["gate"] = was["gate"]
                    if was.get("range") and rest.get("range_kept"):
                        rest["range"] = rest.pop("range_kept")
                return rest
            rest = {k: v for k, v in t.items() if k not in ("hz",) + no_pattern}
            # a new one: Auto gates (user); made for the tempo heard under it now
            made = self.hz_retimed(t, dict(t.get("hz") or {"auto": AUTO}, bpm=float(bpm), **hz))
            new = dict(rest, hz=made, gate=hz_gate(made, made["bpm"]))
            if not t.get("hz"):  # switched on: its gate is kept; Range doesn't work with Hz bass (user)
                new["before_hz"] = {"gate": t["gate"]}
                new.pop("gate_flip", None)  # no gate-aware flip on a Hz bass: once hidden it couldn't be switched off
                if new.get("range"):
                    new["range_kept"] = new.pop("range")
                    new["before_hz"]["range"] = True
            return new

        placed = [t for t in tgts if t is not self.custom_defaults]
        if all(changed(t).get("hz") == t.get("hz") for t in tgts):
            return self.sync_hz_panels()
        if hz and any(t.get("range") and not t.get("hz") for t in placed) and not messagebox.askokcancel(
                tr("panel_custom.spiderweb"), tr("panel_custom.hz_range_off"), icon="warning", parent=self):
            return self.sync_hz_panels()
        if not self.confirm_big([changed(t) for t in placed]):
            return self.sync_hz_panels()
        if placed:
            self.push_undo(name=tr("panel_custom.hz_bass"))
        for t in tgts:
            new = copy.deepcopy(changed(t))
            t.clear()
            t.update(new)
        self.shapes_changed()
        self.sync_hz_panels()
        if self.hz_window:
            self.hz_window.sync()
        self.schedule_autosave()

    def set_hz_gates(self, mode, limit=None, every=False):
        """The gates dropdown: "mixed" (exact tone), "fixed" (whole ticks) or "auto" (fixed for a tone held still within
        limit cents, else mixed; None = the box's, or AUTO). every: notes' own gates go too (the Hz bass window's
        dropdown, user)."""
        if mode == "auto" and limit is None:
            limit = AUTO
        want = {"fixed": True} if mode == "fixed" else {"auto": float(limit)} if mode == "auto" else {}

        def gates(hz):
            return {k: hz[k] for k in ("fixed", "auto") if k in hz}

        def own(hz):
            return every and any("gate" in n for n in all_tones(hz))

        tgts = [t for t in self.hz_targets() if t.get("hz") and (gates(t["hz"]) != want or own(t["hz"]))]
        if self._loading or not tgts:
            return
        if any(t is not self.custom_defaults for t in tgts):
            self.push_undo(name=tr("panel_custom.hz_gates_step"))
        before = [layer_picks(t["hz"], self.ppq) for t in tgts]
        for t in tgts:
            t["hz"] = dict({k: v for k, v in t["hz"].items() if k not in ("fixed", "auto")}, **want)
            if own(t["hz"]):
                t["hz"] = each_layer(t["hz"], lambda l: dict(l, tones=[{k: v for k, v in n.items() if k != "gate"}
                                                                       for n in l["tones"]]) if l.get("tones") else l)
        # a threshold that gives the same gates leaves the notes and their preview as they are
        if None in before or before != [layer_picks(t["hz"], self.ppq) for t in tgts]:
            self.shapes_changed()
        self.sync_hz_panels()
        if self.hz_window:
            self.hz_window.sync()
        self.schedule_autosave()

    def update_hz(self):
        """The "Update Hz bass" button: every target made again for the tempo heard under it now."""
        tgts = [t for t in self.hz_targets() if t.get("hz")]
        if self.current_bpm() is None or not tgts:
            return
        if any(t is not self.custom_defaults for t in tgts):
            self.push_undo(name=tr("panel_custom.hz_update"))
        for t in tgts:
            t["hz"] = self.hz_retimed(t, t["hz"])
            if t is not self.custom_defaults:
                t["gate"] = hz_gate(t["hz"], t["hz"]["bpm"])
        self.shapes_changed()
        self.sync_hz_panels()
        if self.hz_window:
            self.hz_window.sync()
        self.schedule_autosave()

    def open_drawer(self):
        if self.drawer:
            self.drawer.deiconify()
            self.drawer.lift()
            return
        self.drawer = Drawer(self)
        name = self.custom_pick.get().removeprefix(MISSING_MARK) or self.custom_shape
        strokes, areas = load_drawing(name, layers=True) if name else (None, [])
        if strokes:
            self.drawer.open_shape(name, strokes, areas)

    def save_to_library(self, sh):
        """Saves a custom shape's drawing to the shape library under a name asked for, keeping its on-screen
        proportions."""
        live = sh["name"] == tr("custom.live_drawing")
        name = clean_name(simpledialog.askstring(tr("panel_custom.spiderweb"),
                                                 tr("panel_custom.save_the_drawing_to_the_shape"),
                                                 initialvalue="" if live else sh["name"], parent=self) or "")
        if not name:
            return
        if name.lower() in (n.lower() for n in library_names()) and not messagebox.askyesno(
                tr("panel_custom.spiderweb"), tr("panel_custom.is_already_in_the_library_replace",
                                                 name=name), parent=self):
            return
        held, held_areas, ((b0, p0), (b1, p1), (b2, p2)) = drawing_in_box(sh)  # a fitted box: drawing as shown in it
        w = math.hypot((b1 - b0) * self.roll.sx, (p1 - p0) * self.roll.sy)  # box size on screen
        h = math.hypot((b2 - b0) * self.roll.sx, (p2 - p0) * self.roll.sy)
        if w > 1e-9 and h > 1e-9:
            su, sv = (1.0, h / w) if w >= h else (w / h, 1.0)
            strokes = [map_stroke(st, lambda u, v: (u * su, v * sv), su, sv) for st in held]
            areas = [[u * su, v * sv, c] for u, v, c in held_areas]
        else:
            strokes, areas = copy.deepcopy(held), copy.deepcopy(held_areas)
        try:
            save_shape(name, join_strokes(strokes), areas)
        except OSError as e:
            messagebox.showerror(tr("panel_custom.spiderweb"), tr("panel_custom.couldn_t_save", e=e), parent=self)
            return
        sh["name"] = name
        self.refresh_custom_names()
        if self.drawer:
            self.drawer.refresh_list()
        self.shapes_changed()
        self.sync_custom()
        self.status.config(text=tr("panel_custom.saved_to_the_shape_library", name=name))

    def use_custom(self, name):
        """Drawer's "Use on the piano roll": the shape new custom shapes are made of."""
        self.custom_shape = name
        self.refresh_custom_names()
        self.select(None)
        self.tool.set("custom")
        self.sync_custom()
        self.lift()
        self.roll.focus_set()
        self.schedule_autosave()
