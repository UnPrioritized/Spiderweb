"""Main window: toolbar, side panel, shapes.
Its other parts: panel_custom.py / panel_funnel.py / panel_tumour.py (+ tumour_window.py) / panel_text.py /
panel_pattern.py (those panel sections), app_playback.py (playing, MIDI out), app_pictures.py (placed pictures),
history.py (undo and the History panel),
project.py (files, autosave, MIDI export), widgets.py (tooltips), font_dialog.py (picking a font)."""

import collections
import copy
import itertools
import json
import math
import os
import sys
import threading
import time
import weakref
import tkinter as tk
from tkinter import ttk, messagebox

import numpy as np

from files.lang import size as lang_size, tr, trn
from notes.areas import most_colours
from notes.even_steps import snapped_shape
from notes.custom import CENTRE_KEYS, CUSTOM_DEFAULTS, even_on, custom_note_count, set_key_top
from window.widgets import bind_double
from window import big_ask, look, notes_wait
from window.help import Tips, open_help
from window.updates import Updates
from window.help_texts import BY_ID, TOOL_TOPICS
from window.track_channels import tidy_tracks
from notes.steps import after_change as steps_after_change, signature as steps_signature
from notes.engine import (BEATS_FAR, aligned_ch, rest_ch, KINDS, NO_NOTES, SHAPE_DEFAULTS, as_made, cached_arrays,
                          from_key, live_shapes, keep_wholes, fx_notes, point_names, one_voice, shape_key,
                          slot_track_channel, heard_way, track_ids, PORTS, edge_made, past_edges)
from notes.paths import MakingStopped, stoppable
from files.own_tracks import FILE0, HAND, file_order, key_track, free_channel, full_plan, into_ids, new_id, with_port
from notes.loaded import port_numbers
from notes.funnel import FUNNEL_DEFAULTS, funnel_note_count, funnel_strokes
from notes.fx import glue_after, tidy_glue, typed_velocity
from notes.gateflip import all_flipped, offered as gate_offered, turn_velocities, why_not as gate_why_not
from notes.glue import added as glue_added, glue_box, to_shares as glue_shares
from notes.app_layout import (Stopped, can_go_in, recolour_alone, colours_apart, placed_on, Known, entry_slot,
                              laid_slots_of, own_chs, put_rest_ch, keep_home, Channels, landing_clashes,
                              wrapped_in, all_notes, lay_again, as_heard, fix_rows, cc_busy, cc_texts)
from notes import engine, tempo_ramp
from notes.hzbass import fit_length, own_channels
from notes.mask import (MASK_DEFAULTS, can_mask, is_mask, mask_view, picture_like, silent, slot_pal, slot_rule,
                        tidy_groups)
from notes.merge import merge_parts
from notes.recolour import with_most
from notes.strips import has_strips, strip_colours
from notes.paths import KEYS
from notes.tumour import LINE_KINDS
from notes.polygon import POLYGON_DEFAULTS
from notes.sliced import completed, fresh_marks, moved_by, sync_cuts
from notes.smooth import SMOOTH_DEFAULT
from notes.text import TEXT_DEFAULTS
from files.mathexpr import calc, calc_int, fmt
from window.panel_colours import ColoursPanel
from window.panel_recolour import RecolourPanel
from window.panel_snap import SnapPanel
from window.panel_mask import MaskPanel
from window.panel_custom import CustomPanel
from window.panel_nested import NestedPanel
from window.panel_tiles import TilesPanel
from window.panel_ripples import RipplesPanel
from window.panel_freehand import FreehandPanel
from window.panel_gliss import GlissPanel
from notes.gliss import DEFAULTS as GLISS_DEFAULTS, fit_pts as fit_gliss
from window.panel_lasso import LassoPanel
from window.panel_funnel import FunnelPanel
from window.panel_pattern import PatternPanel
from window.panel_polygon import PolygonPanel
from window.panel_text import TextPanel
from window.claw_window import open_claw
from window.strum_window import open_strum
from window.chop_window import open_chop, quick_chop
from window.hz_preview import clean_settings as clean_preview
from window.builtin_settings import Overload
from files.kestrel import BLOCKS as KESTREL_BLOCKS, KESTREL_DEFAULTS, RANGES as KESTREL_RANGES
from window.panel_tumour import TumourPanel
from notes.joined import is_joined
from window.join_split import JoinSplit
from window.join_merge import JoinMerge
from window.join_lines import JoinLines
from window.between_window import BetweenGroups
from window.shape_names import with_own_name, ShapeListNames
from notes.between import copied as between_copied, sync_groups
from window.app_pictures import Pictures
from window.app_playback import GROUP_DEFAULT, Playback
from window.app_kestrel import KestrelSetup
from window.app_clip import AppClip
from window.app_transform import AppTransform
from window.app_offrange import AppOffrange, colour_slots_of
from window.app_keys import AppKeys
from window.history import CH10_OFF, HistoryPanel
from window.menubar import build_menu
from roll.pianoroll import PianoRoll
from roll.roll_draw import GHOST_FADE, MAKING_SHOW_S, pts_box, STACK_MODES, list_order, painting_order, stack_rule
from files import clipboard, errors, speed, system
from files import new_project as new_project_settings  # the action itself: App.new_project
from files.about import ICONS, VERSION
from files.playback import AHEAD, BUILTIN, DEFAULT_DEVICE, EDO_A_DEFAULT, KESTREL, MidiOut, Player
from files.slow_down import SlowDown
from files.midi_out import PPQ_WARN, track_slots
from files.domino_clip import DOMINO_STARTS
from files.clipboard import RAW, get_text
from files.share import shapes_line
from files.project import AUTOSAVE, OUTPUT_DIR, ProjectFiles
from files.settings import old_keep_colours
from files.snap import DEFAULT_SNAP, snap_beats
from notes.tempo import changed as tempo_edited, drop_loose, empty as empty_tempo, watch as watch_tempo
from notes.meter import DEFAULT as DEFAULT_SIG, first_bar_beats, sigs_of, where
from roll.roll_shared import box_kind, cached_path
from roll.zoombar import add_zoom_bars
from window.snap_picker import SnapPicker
from window import palettes
from window.settings_window import open_settings
from window.tool_picker import ToolPicker
from window.tempo_pane import TempoBox
from window.track_list import TrackList
from window.track_pictures import build_onion, build_strip, sync_onion
from window.load_extract import sync_channels, sync_extract
from window.velocity import VelocityPane
from window.velocity_formula import VelocityFormulaBar
from window.side_panel import GRIP, PaneGrips, ScrollingSide
from window.widgets import (REDO_KEYS, UNDO_KEYS, ListTip, Scrub, StatusLine, Tooltip, bad, click_first,
                            fit_dropdowns, faster_text_drag, lists_close_away, good, grid_shown, mac_buttons, no_focus, pack_shown, set_glide, label_column,
                            read_number,
                            remember_good, watch_bad, ShortLabel, WrapRow)


VEL_KEYS = ("vel0", "vel1")
# stand-in for a project shape hidden while drawing on Domino: makes no notes
HIDDEN_STANDIN = dict(kind="custom", name="", strokes=[], fill="empty", pts=[[0, 0], [1, 0], [0, 1]])
WARM_MOST = 5_000_000  # bigger pastes are asked on the right-click, not warmed ahead (memory)
# Above 32767 the MIDI header means SMPTE timing.
PPQS = [2, 4, 8, 16, 24, 48, 96, 120, 144, 192, 240, 384, 480, 768, 960, 1024, 1440, 1920, 2048, 2880,
        3840, 4096, 5760, 7680, 8192, 11520, 12288, 15360, 16384, 23040, 24576, 30720, 32768, 36864,
        46080, 49152, 65535]
TOOLS = [("select", tr("app.select"), "v"), ("slice", tr("app.slice"), "k"), ("lasso", tr("app.lasso"), "j")]
SLICE_MODES = [("line", tr("app.slice_line")), ("shape", tr("app.slice_shape"))]
LASSO_MODES = [("free", tr("app.lasso_free")), ("poly", tr("app.lasso_poly")),
               ("magnet", tr("app.lasso_magnet"))]
# order of the tool picker's list
DRAW_TOOLS = [("line", tr("app.line"), "l"), ("poly", tr("app.polyline"), "p"), ("free", tr("app.freehand"), "f"),
              ("curve", tr("app.curve"), "c"), ("arc", tr("app.arc"), "a"), ("gliss", tr("app.gliss"), "r"),
              ("custom", tr("app.custom_shape"), "s"),
              ("circle", tr("app.circle"), "o"), ("polygon", tr("app.polygon"), "q"), ("funnel", tr("app.funnel"), "n"),
              ("text", tr("app.text"), "x"), ("hz", tr("app.hz_bass"), "h"), ("picture", tr("app.picture"), "i")]
LATE_S = 0.15  # seconds: slower notes are made in the background after an edit
BEND_GUESS_NOTES = 100_000  # a first bend of a shape this big is made in the background
COMBINE_BIG = 1_000_000  # remembered notes above this: combining shapes is slow, so it's done in the background
COMBINE_SHAPES = 300  # shapes beyond this aren't counted for combine_big
OLD_NOTES_SHARE = 8  # notes cache (undo targets) may take 1/8 of memory
OLD_NOTES_MOST = 2 ** 30  # bytes; at most 1 GB (user 2026-11-10: past it, undo makes notes again)
WINE_NOTES_SHARE = 16  # Wine-like systems (phones): 1/16 instead
OLD_NOTES_LEAST = 256 * 2 ** 20  # bytes; the cache keeps at least this much (forget_old_notes)
_old_notes_most = []


def note_pairs(r):
    """(shape, slot) pairs the notes hold, sorted: (owners, slots) arrays"""
    if not len(r):
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    s, o = r[:, 4].astype(np.int64, copy=False), r[:, 5].astype(np.int64, copy=False)
    lo = int(s.min())
    span = int(s.max()) - lo + 1
    if span > 1 << 31:  # never with real slots: plain unique
        got = np.unique(np.stack([o, s], 1), axis=0)
        return got[:, 0].copy(), got[:, 1].copy()
    key = np.unique(o * span + (s - lo))
    return key // span, key % span + lo


def old_notes_most():
    """Bytes the old-version notes cache may hold before the oldest go (a share of the PC's memory, smaller on Wine).
    Undoing a forgotten version makes its notes again (user OK)."""
    if not _old_notes_most:
        total = system.total_memory()
        most = min(OLD_NOTES_MOST, total // OLD_NOTES_SHARE) if total else OLD_NOTES_MOST
        if system.WINE:
            most = min(most, max(OLD_NOTES_LEAST, (total or 16 * 2 ** 30) // WINE_NOTES_SHARE))
        _old_notes_most.append(max(OLD_NOTES_LEAST, most))
    return _old_notes_most[0]


SHARE_LEAST = 100_000  # arrays at least this long are shared (shared_arrays)
_SAMPLE = 64  # rows compared first, before whole arrays


def shared_arrays(got, pool):
    """Returns got with its big arrays stored once, shared with an equal array in the pool. Never change a shared array
    in place."""
    if not isinstance(got, tuple):
        return got
    out = list(got)
    for i, a in enumerate(got):
        if not isinstance(a, np.ndarray) or len(a) < SHARE_LEAST:
            continue
        b = a.base
        if isinstance(b, np.ndarray) and b.nbytes >= 2 * a.nbytes and sys.getrefcount(b) <= 3:
            a = out[i] = a.copy()  # 3 refs = a.base, b, the call
        del b
        rows = np.linspace(0, len(a) - 1, _SAMPLE).astype(np.int64)
        look = a[rows]
        for v in pool.values():
            c = v[i] if isinstance(v, tuple) and len(v) > i else None
            if (c is a or not isinstance(c, np.ndarray) or c.shape != a.shape or c.dtype != a.dtype
                    or not np.array_equal(c[rows], look) or not np.array_equal(c, a)):
                continue
            out[i] = c
            break
    return tuple(out)


MAX_POINT_BOXES = 40  # curves with more points than this list no point boxes in the panel
CHANNEL_CHOICES = [
    ("raw", tr("app.as_drawn"),
     tr("app.keeps_overlaps_every_note_exactly_as")),
    ("single", tr("app.single_channel"),
     tr("app.removes_overlaps_all_on_one_channel")),
    ("auto", tr("app.multi_channel"),
     tr("app.a_channel_per_overlap_shapes_whose")),
]
SPLIT_CHOICES = [
    ("key", tr("app.split_same_key_at_the_same")),
    ("time", tr("app.split_any_notes_at_the_same")),
]
SPLIT_TIP = (
    tr("app.same_key_shapes_only_get_split")
)


class App(ProjectFiles, CustomPanel, NestedPanel, TilesPanel, RipplesPanel, ColoursPanel, RecolourPanel, SnapPanel, MaskPanel, PolygonPanel, FreehandPanel, GlissPanel, LassoPanel, FunnelPanel, TumourPanel, PatternPanel, TextPanel, JoinSplit, JoinMerge, JoinLines, BetweenGroups,
          Playback, KestrelSetup, Pictures, AppClip, AppTransform, AppOffrange, AppKeys, HistoryPanel, ScrollingSide, tk.Tk):
    _bg_notes = False  # notes being made in the background after an edit (notes_wait.py)
    count_owed = False  # side panel's note count waits for those notes
    _count_time = 0.0  # seconds the side panel's last note count took (a slow count holds a held number box)
    _recolour_owed = False  # Recolour row waits for those notes
    _bg_serial = None  # the event that started it: its other bindings don't wait for it
    _bg_since = None  # perf_counter when this background run began (for the Making notes box)
    _counting = None  # a lots-of-notes count being made in the background
    _grid_finish = None  # resize snap being worked out in the background (roll.grid_soon waits)
    _bg_carry = None  # selected shapes' old notes shown meanwhile (roll_draw.carry_from)
    _job_stash = None  # notes made in the background, kept for lay_again
    stale_ok = 0  # > 0 while the view is drawn: use the notes on screen, don't wait

    def __init__(self, autosave=AUTOSAVE):
        mac_buttons()  # Mac's Tk 8.6 swaps right / middle: fixed before any binding
        super().__init__()
        errors.install(self)
        notes_wait.install(self)
        look.apply(self)  # dark look: applied before any widget is made
        palettes.start()
        s = self._init_window(autosave)
        self._init_play_basics()
        self._init_settings_vars()
        self._init_sound_options()
        self._init_defaults_windows()
        self._init_render_state()
        self._init_tools()
        self._init_project_state(s)
        self._init_start()
        self._init_traces()
        self._init_keys()
        self._init_keys_more()

    def _init_window(self, autosave):
        self.title(tr("app.spiderweb", VERSION=VERSION))
        try:  # title bar + taskbar icon; other windows get it too
            self.icons = [tk.PhotoImage(file=os.path.join(ICONS, f"icon-{n}.png")) for n in (16, 24, 32, 48, 64, 256)]
            self.iconphoto(True, *self.icons)
            from files.system import small_title_icon  # small two-ring icon on every window once shown
            small, big = os.path.join(ICONS, "icon-small.ico"), os.path.join(ICONS, "icon.ico")
            self.bind_class("Toplevel", "<Map>", lambda e: e.widget is e.widget.winfo_toplevel()
                            and small_title_icon(e.widget, small, big), add="+")
            self.bind("<Map>", lambda e: e.widget is self and small_title_icon(self, small, big), add="+")
        except tk.TclError:
            pass
        s = self.scale = self.winfo_fpixels("1i") / 96  # matches Windows display scaling
        self.geometry(f"{int(1400 * s)}x{int(820 * s)}")
        # minimum size: never more than the screen
        self.minsize(min(int(1000 * s), int(self.winfo_screenwidth() * 0.9)),
                     min(int(600 * s), int(self.winfo_screenheight() * 0.85)))
        self.autosave_path = autosave
        return s

    def _init_play_basics(self):
        self.shapes = []
        self.sel = None  # shape the panel shows (the last one clicked)
        self.sels = set()
        self.hidden_shapes = set()  # shapes on tracks the track list hides: not drawn, not picked
        self.parts = set()  # highlighted lines / curves of the selected funnel
        self.stroke = None  # picked stroke of the selected custom shape
        self.part_main = None  # the clicked highlighted part; the others are its linked curves
        self.clipboard = None
        self.tempo_clip = None  # Tempo pane's copy; never the Windows clipboard
        self.seen_clip = None  # Windows clipboard copy count at our last copy (shared_clip)
        self.own_domino_copy = None  # same count at the last Copy to Domino (paste_from_domino)
        self.companion = None  # drawing on Domino's piano roll (domino_companion.py)
        self.companion_tops = ()  # its windows: shortcuts work there too
        self.stroke_clip, self.clip_kind, self.stroke_pastes = None, None, 0  # a copied stroke (roll_live.py)
        self.playhead = 0.0
        self.out = MidiOut(self.make_live, self.make_kestrel)
        self.out.take_maestro = self.take_maestro  # a Maestro opened apart (App.maestro_first)
        self.out.maestro_opening = lambda: self._maestro_job is not None  # no second Maestro while one is opening
        self.font_failed = None  # the soundfont that couldn't be read (make_live)
        self.player = Player(self.out)
        from files.ahead_play import AheadPlay
        self.ahead_play = AheadPlay(self)
        self.play_voices = 1000  # Built-in BASSMIDI's voice limit (user's choice; the window changes it)
        self.play_guard = tk.BooleanVar(self, value=False)  # lowered by itself while overloaded; off at start (user)
        # Kestrel's Limiter list + Ceiling; OmniMIDI to start (user 2026-11-30, changed from Balanced)
        from files.synth import LIMIT_OMNI
        self.play_limiter = tk.IntVar(self, value=LIMIT_OMNI)
        self.play_ceiling_db = 0.0
        self.play_ceiling = tk.StringVar(self, value="0")
        self.play_omni_linked = tk.BooleanVar(self, value=False)  # OmniMIDI's two sides linked: off = as the original
        # 31-EDO: channel 10 as tuned rows in a piano sound (user 2026-11-10); off = drums
        self.edo10_piano = tk.BooleanVar(self, value=False)
        self.stop_mode = tk.StringVar(self, value="stay")  # Settings → Sound "When playback stops"
        self.play_from = 0.0  # where the play line was set last; "back" stop modes return there
        from files.recent import BACKUP_COUNT, BACKUP_GB  # Settings → General backups
        self.backup_count = tk.IntVar(self, value=BACKUP_COUNT[2])
        self.backup_gb = tk.DoubleVar(self, value=BACKUP_GB[2])
        self.written_files = {}  # exports written this session: path -> (size, time)
        # 31-EDO tuning (user 2026-11-12): C pinned (default) or A = edo_a Hz
        self.edo_pin_a = tk.BooleanVar(self, value=False)
        self.edo_a = EDO_A_DEFAULT  # Hz kept for "A =" while C is pinned
        self.edo_a_var = tk.StringVar(self, value=f"{EDO_A_DEFAULT:g}")

    def _init_settings_vars(self):
        # synths side by side for a loaded MIDI (user 2026-10-24: all cores would halt the PC; half at start)
        self.loaded_synths = GROUP_DEFAULT
        self.synths_var = tk.StringVar(self, value=str(GROUP_DEFAULT))
        self.synths_entry = None
        self.domino256 = tk.BooleanVar(self, value=False)  # Settings → General: keys above 127 to / from Domino
        # Settings → General, Draw on Domino (user 2026-11-20, both off): shapes remembered in Domino
        # remembered shapes go in Domino's records + a .spiderweb file beside the song; onion: Take takes those tracks'
        # notes too
        self.domino_remember = tk.BooleanVar(self, value=False)
        self.domino_onion = tk.BooleanVar(self, value=False)
        self.copy_domino = tk.BooleanVar(self, value=False)  # Settings → General: Ctrl+C also copies for Domino
        self.copy_notes = tk.BooleanVar(self, value=False)  # and as Spiderweb Notes
        self.default_pins = tk.BooleanVar(self, value=True)  # Settings → User set defaults: show the pins
        # Settings → Look "Stacked notes": which stacked note shows (roll_draw.stack_rule)
        self.stack_order = tk.StringVar(self, value=STACK_MODES[0])
        # Settings → Note colours "Show hidden note starts / ends" (off, user 2026-10-31): shades own notes where a note
        # under them starts or ends
        self.hidden_shade = tk.BooleanVar(self, value=False)
        # Settings → General: space past the keys and before the start; the main piano roll may scroll there (user
        # 2026-11-06)
        self.space_keys = tk.IntVar(self, value=0)
        self.space_bars = tk.IntVar(self, value=0)
        # Settings → Piano roll "Even key rows" (off; user 2026-11-25): key rows a whole number of pixels tall
        self.even_rows = tk.BooleanVar(self, value=False)
        # "Even tick columns" (off; user 2026-11-28): time zoom only where each pixel column is whole ticks
        # roll_shared.whole_ticks / col_phase
        self.even_cols = tk.BooleanVar(self, value=False)
        # "Keep notes made there" (off; user 2026-11-08): shapes keep notes made outside the range, apart from the real
        # notes (App.offrange_tracks); nothing that leaves Spiderweb gets them
        self.keep_offrange = tk.BooleanVar(self, value=False)
        self.offrange_opacity = tk.IntVar(self, value=50)  # how see-through they're drawn, %
        self.wrap_offrange = tk.BooleanVar(self, value=False)  # "Wrap them around" (App.outgoing)
        # "Show wrapped notes": selected / always / off (App.wrapped_rows)
        self.show_wrapped = tk.StringVar(self, value="selected")
        self._wrapped = None  # wrapped_rows' last answer, with its key
        self.wrap_version = 0  # +1 when wrapped_rows' answer changes: the roll's picture key
        self._outgoing = None  # App.outgoing's last (key, notes)
        self.off_all = self.off_drawn = NO_NOTES  # off_drawn: the ones the piano roll shows
        # off_all as the masks' preview shows it (None: no mask); off_paint: that, filtered like off_drawn
        self.off_masked = self.off_paint = None
        self.export_held = False  # W held: the piano roll shows what export gets
        self.off_version = 0  # +1 each time off_drawn is set: the roll's picture key
        # +1 each time rendered / off_all are made again (cache keys; an array's id can be reused)
        self.made_version = 0

    def _init_sound_options(self):
        # Kestrel (GPU) settings (Settings → Sound); all but "lower" apply at open: a change reopens it at the next Play
        self.kestrel_opts = dict(KESTREL_DEFAULTS)
        self.kestrel_vars = {"voices": tk.StringVar(self, value=f"{KESTREL_DEFAULTS['voices']}"),
                             **{k: tk.BooleanVar(self, value=KESTREL_DEFAULTS[k]) for k in ("lower", "dc_blocker",
                                                                                           "omni_linked", "rts")},
                             # limiter list by connector number + dB box (user 2026-11-02)
                             "limiter": tk.IntVar(self, value=KESTREL_DEFAULTS["limiter"]),
                             "ceiling_db": tk.StringVar(self, value=f"{KESTREL_DEFAULTS['ceiling_db']:g}"),
                             "block": tk.IntVar(self, value=KESTREL_BLOCKS.index(KESTREL_DEFAULTS["block"])),
                             # a list by place; number boxes as text; card as cards()' "backend:name"
                             "interpolation": tk.IntVar(self, value=KESTREL_DEFAULTS["interpolation"]),
                             **{k: tk.StringVar(self, value=str(KESTREL_DEFAULTS[k])) for k in KESTREL_RANGES},
                             "card": tk.StringVar(self, value="")}
        self.overload, self.overload_text = Overload(), ""  # red on the status line while it can't keep up
        # slow down to keep the sound going, a tick each (user 2026-10-29: off at first)
        self.slow_kestrel = tk.BooleanVar(self, value=False)
        self.slow_builtin = tk.BooleanVar(self, value=False)
        self.slow_down, self.slowed_text = SlowDown(), ""
        # Rendered ahead's settings: engine, seconds ahead, Slow down (user 2026-11-02: off = late parts skipped, on =
        # play waits)
        from files import render_ahead
        self.ahead_engine = tk.StringVar(self, value=render_ahead.engines()[0])
        self.ahead_seconds = render_ahead.DEFAULT_SECONDS
        self.ahead_var = tk.StringVar(self, value=str(render_ahead.DEFAULT_SECONDS))
        self.slow_ahead = tk.BooleanVar(self, value=False)
        # each engine's own settings (render_ahead.DEFAULTS)
        self.ahead_opts = dict(render_ahead.DEFAULTS)
        self.ahead_vars = {k: tk.IntVar(self) if k in ("block", "interpolation", "limiter") else
                           tk.BooleanVar(self) if k in render_ahead.BOOLS else tk.StringVar(self)
                           for k in render_ahead.DEFAULTS}
        self.ahead_entries = {}
        self.show_ahead_opts()
        self.builtin_window = self.voices_entry = None
        self._play_job = None
        self._scrub_held = {}

    def _init_defaults_windows(self):
        self.defaults = dict(SHAPE_DEFAULTS)
        self.custom_defaults = dict(CUSTOM_DEFAULTS)  # inside fill and spam gate of new custom shapes
        self.custom_shape = "Circle"  # library shape new custom shapes start from
        self.funnel_defaults = dict(FUNNEL_DEFAULTS)
        self.free_smooth = SMOOTH_DEFAULT  # how much new freehand strokes are smoothed
        self.free_thick = 1.0  # pen width of new lines, for every line tool (1 = plain line)
        self.free_pen = {}  # pen shape of new lines: only what differs from pen.PEN_DEFAULT
        self.text_defaults = dict(TEXT_DEFAULTS)  # new text's settings: the last ones used
        self.polygon_defaults = dict(POLYGON_DEFAULTS)
        self.gliss_defaults = dict(GLISS_DEFAULTS)  # grids new Glissando runs pick their step from
        self._rows = {"last": True, "line_fill": False, "free": False, "pen": False, "gliss": False, "tumour": False,
                      "pattern": False, "text": False, "custom": False, "funnel": False}  # which optional panel parts
                      # are shown
        self.drawer = None
        self.claw_window = None
        self.claw_pos = ""  # window's last place (+x+y), saved in the autosave
        self.strum_window = None
        self.strum_pos = ""
        self.trim_window = None
        self.trim_pos = ""
        self.chop_window = None
        self.chop_pos = ""
        self.path_window = None
        self.sustain_window = None
        self.subtract_window = None
        self.extend_window = None
        self.merge_window = None
        self.shares_window = None
        self.stir_window = None
        self.liquify_window = None
        self.warp_window = None
        self.properties_window = None
        # big shapes' quick Stir / Warp / Liquify work is kept only while their window is open (user 2026-11-10)
        from notes.recolour import keep_while
        keep_while(self.colour_window_open)
        self.stir_open = set()  # Stir window's unfolded parts ("area", "flips"; autosave)
        self.props_open = set()  # Properties window's unfolded groups ("shape", "place"...; autosave)
        self.fill_window = None
        self.lines_window = None
        self.melody_window = None
        self.strips_window = None
        self.path_pos = ""
        self.hz_window = None
        self.image_window = None  # opened by the Picture tool
        self.image_pos = ""
        self.image_last = None  # last picture file and settings: it opens with them again
        self.image_rate = 4e-6  # seconds per grid cell to make (measured on each big one)
        self._pictures = {}  # placed pictures read: (path, mtime, size) -> Picture
        self.picture_owners, self.picture_pal = np.zeros(0, bool), None  # for the piano roll (shapes_changed)
        self.picture_use10 = False  # pictures use channel 10 too
        self.hz_clip = None  # notes copied in the Hz window
        self.hz_bend_clip = None  # a note's copied bend line
        self.hz_ramp_last = None  # last bend shape picked; R puts it on again
        self.hz_copied = None  # Windows clipboard copy count at the last copy (a later Domino copy wins Ctrl+V)
        self.hz_pos = ""  # size and place (WxH+x+y), saved in the autosave
        self.hz_view = None  # zoom + scroll when last closed (HzView.view_state)
        self.hz_fx_h = 0  # effects pane's height in pixels (0 = as it starts)
        self.hz_loud_h = 0  # loudness pane's height, same
        self.hz_start = None  # beat picked for a new Hz bass (roll_hz.py)
        self.hz_defaults = {"lo": 48, "hi": 58}  # keys a new Hz bass repeats
        self.hz_preview = clean_preview({})  # Hz bass preview's settings
        self.synth = None  # built-in synth, started at first use (preview or Built-in BASSMIDI)

    def _init_render_state(self):
        self.rendered, self.slot_count, self.voice_slots = NO_NOTES, 0, {}  # rows: (start, end, pitch, velocity, slot,
        # owner)
        self.drawn, self.mask_covered = NO_NOTES, set()  # notes as painted with the masks (mask.mask_view)
        self.drawn_slots = NO_NOTES[:, 4]  # each drawn note's real track (drawn's own can be strip colours)
        self.pattern = NO_NOTES  # rendered without the masks' own notes: what masks show
        self.pattern_off = None  # its kept notes when it's a pass of its own (App.kept_mask_world)
        self.note_counts = []
        self.notes_late = False  # notes are behind the shapes while a drag goes on
        self.scrubbing = False  # number box label being dragged (widgets.Scrub): slow notes wait too
        self._merge_time, self._merges_owed = 0.0, False  # remake_merges' last time; put off while scrubbing
        self.held_scrub = None  # the Scrub held: shortcuts / Delete wait; Ctrl+Z cancels it
        self._trimmed = None  # oldest undo steps the 300 limit dropped for the last step
        self.rendered_pts = []  # each shape's first point when rendered
        self.rendered_boxes = []  # each shape's points' box (b0, b1, p0, p1) when rendered
        self.rendered_frames = []  # each shape's points when rendered, copied (roll_draw.turned_since)
        self.ppq = 960
        self.undo_stack, self.redo_stack = [], []
        self._redo_kept = None
        self._edit_key = None
        self._scrub = None  # number box being stepped (scrub_step)
        self._loading = False
        self._opening = False  # load_file filling in the project boxes
        self._autosave_job = None
        self._autosave_failed = False  # told once until autosave works again
        self._saved_shapes = None  # shapes as last saved or opened (json)
        self.project_file = None  # file Save writes to (None: asks)
        self.save_name = None  # name Save suggests with no project file
        self._saved_mark = None  # newest undo step (file_key()) when last saved or opened; None = unsaved
        self._title = None
        self.big_skip = set()  # big_ask actions ticked "Don't ask again" (until Spiderweb closes)
        self._notes_cache = {}
        self._notes_used = {}  # cache key -> shapes_gen when last used
        self._notes_top = set()  # cache keys asked for by something other than another key's making (kept)
        self._notes_depth = 0  # notes_tracks calls inside another's making now
        self._notes_deps = {}  # cache key -> keys asked for while making it (kept with it)
        self._notes_asked = []  # one set per making going on: the keys it asked for
        self.colours_wanted = []  # per shape, how many colours its notes ask for
        self.leave_boxes = {}  # side panel box -> what takes its number when left
        self._notes_worked = 0  # shapes whose notes were worked out, not remembered
        self._merge_keys = {}  # merged shapes' part settings when last seen
        self._notes_time = 0.0  # seconds the last notes making took
        self._shape_took = {}  # id(shape) -> seconds its notes took last time (late_ok)
        self._bent_timed = set()  # shapes whose _shape_took time is from a bent making
        self._key_took = {}  # cache key -> the same time, so a new object of the same shape knows it
        self._make_time = 0.0  # seconds the last making of every note took, remembered or not
        self._mask_time = 0.0  # same, for the masks' preview
        self._late_notes = None  # while dragging: notes left until the mouse rests
        self.shapes_gen = 0  # +1 at every shapes_changed: windows check it's still the same
        self._coming = None  # notes being made in the background while a drag rests
        self._pairs = None  # slot_pairs' last answer, with a weak link to the notes
        self._after_notes = []  # work waiting for background notes (after_notes)
        self._soon_jobs = {}  # slot -> a window's background notes (notes_soon)
        self._made_shapes = []  # app.shapes when the notes were last made
        self._position = None
        self._normal_geometry = None

    def _init_tools(self):
        self.tool = tk.StringVar(value="select")  # each tool's tip shows when it's picked (help.py)
        self.slice_mode = tk.StringVar(value="line")  # Slice's dropdown: "line" drags a line; "shape" cuts with a
        # clicked shape
        self.lasso_mode = tk.StringVar(value="free")  # Lasso's dropdown: "free" drags, "poly" clicks points
        # "magnet" clings to the notes
        self.lasso_mode.trace_add("write", lambda *_: hasattr(self, "roll") and self.roll.drop_lasso(unfinished=True))
        self.lasso_mode.trace_add("write", lambda *_: hasattr(self, "lasso_box") and self.sync_lasso())
        self.lasso_width = tk.StringVar(value="10")  # Magnetic: how far from the mouse it looks for a note corner
        # px; read by lasso_px
        # another mode picked: an unclosed loop is dropped
        self.tips = Tips(self)
        self.updates = Updates(self)
        self.help_window = None
        self.live = tk.BooleanVar(value=False)  # drawing tools draw into one custom shape (roll_live.py)
        self.mask = tk.BooleanVar(value=False)  # what's drawn becomes a mask
        self.mask_preview = tk.BooleanVar(value=True)  # masks hide what's outside them (off = pattern drawn whole)
        self.onion = tk.BooleanVar(value=False)  # picked tracks shown behind the highlighted one
        self.mask_fade_var = tk.StringVar(value="20")  # how much the onion tracks still show, % (roll_draw.GHOST_FADE)
        self.mask_defaults = dict(MASK_DEFAULTS)  # a new mask's settings: the last ones set in the panel
        self.draw_tool = "line"  # the drawing tool a double right-click returns to
        self.snap = tk.StringVar(value=DEFAULT_SNAP)
        self.hz_snap = tk.StringVar(value=DEFAULT_SNAP)
        self.hz_line = tk.BooleanVar(value=True)  # Hz bass window shows its red line
        self.hz_fx = tk.BooleanVar(value=False)  # Hz bass window shows its effects pane
        self.hz_layers = tk.BooleanVar(value=False)  # its layers strip; off at start (plain Hz bass users, user)
        self.hz_tools = {}  # tools button: {"shown": drawing tool on it, "pins": [...], "tool": in use}
        self.hz_loud = tk.BooleanVar(value=False)  # loudness pane; off at start (user)
        self.show_lines = tk.BooleanVar(value=True)
        self.show_notes = tk.BooleanVar(value=True)
        self.channel_mode = tk.StringVar(value="single")
        self.channel_split = "key"  # what counts as an overlap for Multi channel (engine.SPLITS)
        self.use_ch10 = tk.BooleanVar(value=False)  # Multi channel uses channel 10 too (16 colours)
        self.ch10_order = tk.BooleanVar(value=False)  # with channel 10: channels 1-16 in order
        self.new_rounds = tk.BooleanVar(value=False)  # each Colours round on channels of its own
        self.keep_colours = tk.BooleanVar(value=old_keep_colours())  # overlapping shapes move whole to the next row of
        # channels (render keep)
        self.pad_rounds = tk.BooleanVar(value=True)  # with it: empty tracks for a round's unused channels (pad_tracks)
        # overlap fixing (user 2026-11-06, overlap_rule); saved with the project, no undo step
        self.single_split = tk.BooleanVar(value=False)  # Single channel: split around instead of cut + stretch
        self.multi_cut = tk.BooleanVar(value=False)  # Multi channel: remove overlaps between tracks too
        self.multi_later = tk.BooleanVar(value=False)  # later tracks win (off: earlier tracks win)
        self.multi_stretch = tk.BooleanVar(value=False)  # cut + stretch like Single channel (off: split around)
        self.cut_emptied = frozenset()  # automatic tracks Remove overlaps emptied (still counted: filled_slots)
        self.channels_folded = tk.BooleanVar(value=False)  # Channels rows folded to one grey line (autosave)
        self._used_tracks = (None, 0)  # (rendered, slots with notes) for update_status
        self.keys = 128  # project's key range: 0 .. keys - 1
        self.loaded = None  # loaded MIDI file (notes.loaded.LoadedMidi), drawn under the shapes
        self.midi_link = None  # project's MIDI file, kept while it isn't loaded
        self.loaded_play = None
        self.loaded_group = None  # its synths on Built-in BASSMIDI
        self.route_group = None  # group our shapes play in meanwhile (App.route_to)
        self._ringing = []  # stopped notes still playing their releases
        self._instruments_job = None  # instruments loading before the play (start_loaded)
        self._kestrel_job = None  # Kestrel starting on a thread for a play (kestrel_first)
        self._kestrel_made = None  # started, waiting for MidiOut.open: (out, error, soundfonts)
        self._live_job = None  # Built-in BASSMIDI opening on a thread (live_apart)
        self._maestro_job = None  # Maestro opening on a thread (maestro_first)
        self._maestro_made = None  # opened, waiting for MidiOut.open: a MaestroOut or its error
        self._live_made = None  # Built-in's synth opened apart, waiting for MidiOut.open: (Live, soundfonts)
        self._thin_seen = (0, 0.0)  # (thinned count, when it last grew) for "Overloaded"
        self._thin_hist = collections.deque()  # a loaded MIDI's (time, notes left out, sent) for notes_left_text
        set_key_top(self.keys)
        self.keys_var = tk.StringVar(value=str(KEYS[0]))
        self.edo31 = tk.BooleanVar(value=False)  # 256 keys shown as 31-EDO (look only)
        self.edo31_audio = tk.BooleanVar(value=False)  # played that way too (Built-in BASSMIDI)
        self.edo31_loaded = tk.BooleanVar(value=False)  # a loaded MIDI too, forced (App.edo_loaded)
        self.edo31_lanes = tk.BooleanVar(value=True)  # Multi channel only on each group's first channel
        # (sync_edo_lanes)
        self.show_history = tk.BooleanVar(value=False)  # History panel; off on a fresh start
        self.show_velocity = tk.BooleanVar(value=False)  # velocity pane; off on a fresh start (turning it on shows its
        # tip)
        self.vel_tool = tk.StringVar(value="line")
        self.midi_device = tk.StringVar(value=DEFAULT_DEVICE)

    def _init_project_state(self, s):
        self._vel_height = int(170 * s)
        self.tempo = empty_tempo()  # the Tempo pane's line; saved and undone with the project
        self.own_tracks = []  # tracks added by hand; saved and undone like the tempo line
        # replaced on every change, never edited in place: the track list compares by identity
        self.own_next = 0  # the next own track's id; never reused in a project; saved
        # a new project's empty Track 1, listed and written while empty, until Remove Track (user 2026-10-26)
        self.start_track = True
        # track name and channel per number of the loaded MIDI; saved with the project
        self.file_saved = {}
        # [{"boxes", "tracks"}] of hidden loaded notes; saved and undone; replaced, never edited in place
        self.deleted = []
        # the loaded MIDI's track order as dragged (None = the file's own); saved and undone
        self.file_order = None
        self.file_gone = []  # its tracks removed in the track list: not listed or written; saved and undone
        self.file_props = {}  # its tracks' new names and channels: {number: {"name", "ch"}}; saved and undone
        # where loaded ticks show after Change visual time signature ([] = as in the file); saved and undone
        self.loaded_map = []
        from window.rebar_edit import EMPTY as NO_REBAR
        self.rebar = NO_REBAR
        self._rebar_job = None  # rebar_watch: checks after an edit, once idle or the mouse is let go
        self._rebar_seen = None  # the undo step last checked, so each is checked once
        self.rebar_bake_skip = False  # the heads-up ticked off for this session only (user 2026-11-14)
        # this project's mark: copies keep their tracks only when pasted back into the same project
        self.project_token = os.urandom(8).hex()
        self.show_tempo = tk.BooleanVar(value=False)
        self._tempo_height = int(150 * s)
        self.pvar = {
            "ppq": tk.StringVar(value="960"),
            "bpm": tk.StringVar(value="120"),
            "output": tk.StringVar(value=os.path.join(OUTPUT_DIR, "spiderweb.mid")),
        }
        self.fvars = {k: tk.StringVar() for k in VEL_KEYS}
        self.end_dot = tk.BooleanVar(value=False)
        self.custom_pick = tk.StringVar()
        self.fill_var = tk.StringVar(value="empty")
        self.align_var = tk.StringVar(value="auto")
        self.gate_var = tk.StringVar()
        self.fentries = {}
        self.project_entries = {}
        self.point_rows = []

    def _init_start(self):
        ttk.Style(self).configure("Bad.TEntry", foreground=look.ERROR)
        ttk.Style(self).configure("Bad.TCombobox", foreground=look.ERROR)
        remember_good(self)  # a wrong typed number goes back to its last good value
        self._build()
        self.restore_window()
        speed.start()  # the own compiled loops for many notes, loaded in the background
        speed.wait_own()  # the autosave's notes need the loops: without them a Warp takes ~7 s
        opened = self.load_autosave()
        self.start_new_defaults(opened)  # Settings > New projects: used when no project opened
        self.reattach_file()  # the project file the work belonged to; sets the title
        self.sync_panel()
        self.after(800, lambda: self.tips.show("welcome"))  # the first start only
        self.updates.start()  # What's new after an update; update checks
        from window import app_playback
        if app_playback.READY_AFTER_MS is not None:  # Built-in BASSMIDI is ready after this delay
            self.after(app_playback.READY_AFTER_MS, self.ready_builtin)
            self.after(app_playback.READY_AFTER_MS, self.kick_ahead)  # Rendered ahead: made while stopped

    def _init_traces(self):
        for k, v in self.pvar.items():  # the output file name changes no notes, so typing it only autosaves
            v.trace_add("write", lambda *_, k=k: self.schedule_autosave() if k == "output" else self.on_project_change(True))
        for k, v in self.fvars.items():
            v.trace_add("write", lambda *_, k=k: self.on_field(k))
        self.end_dot.trace_add("write", lambda *_: self.on_end_dot())
        self.tool.trace_add("write", lambda *_: self.on_tool_change())
        if self.tool.get() != "select":  # the tool from last time (restore_window)
            self.on_tool_change()
        # Live shape also shows the selected custom shape's stroke points
        self.live.trace_add("write", lambda *_: (self.sync_custom(), self.schedule_autosave(), self.sync_live_tick(),
                                                  self.roll.request_redraw(),
                                                  self.live.get() and self.tips.show("live")))
        self.mask.trace_add("write", lambda *_: (self.schedule_autosave(), self.roll.request_redraw(), self.sync_live_tick(),
                                                 self.sync_toolbar_parts()))
        self.sync_toolbar_parts()
        self.sync_live_tick()  # ticks were restored before these traces, so sync them by hand
        self.mask_preview.trace_add("write", lambda *_: (self.schedule_autosave(), self.sync_mask_fade(),
                                                         any(map(is_mask, self.shapes)) and self.shapes_changed()))
        self.snap.trace_add("write", lambda *_: self.roll.request_redraw())
        self.hz_snap.trace_add("write", lambda *_: (self.hz_window and self.hz_window.redraw(),
                                                    self.schedule_autosave()))

    def _init_keys(self):
        # Tk gives Alt and F10 to the Windows menu, which eats the next key; only Alt+F4 and Alt+Space stay with it
        for seq in ("<Key-Alt_L>", "<KeyRelease-Alt_L>", "<Key-Alt_R>", "<KeyRelease-Alt_R>",
                    "<Key-F10>", "<KeyRelease-F10>"):
            self.tk.call("bind", "all", seq, "")
        for seq in ("<Alt-Key>", "<Alt-KeyRelease>"):
            self.tk.call("bind", "all", seq, 'if {"%K" in {F4 space}} {tk::WinMenuKey %W %N}')
        self.bind_all("<F1>",lambda e: None if self.in_drawer(e) else self.open_help())
        # a held left or middle button on the roll, its panes, the track list or their scrollbars: playing doesn't turn
        # their pages (user 2026-10-23)
        self.view_held = False
        self.bind_all("<ButtonPress>", self.press_anywhere, add="+")
        self.bind_all("<ButtonRelease>", lambda e: setattr(self, "view_held", False), add="+")
        for keys, fn in ((UNDO_KEYS, lambda e: self.key_undo(e)), (REDO_KEYS, lambda e: self.key_undo(e, True)),
                         (("<Control-s>",), lambda e: self.save_project_later()),
                         (("<Control-Shift-s>", "<Control-Shift-S>"), lambda e: self.save_project_as_later())):
            for key in keys:
                self.bind_all(key, lambda e, fn=fn: None if self.in_drawer(e) else fn(e))
        self.bind_all("<space>", self.hotkey(self.toggle_play, main_only=True, while_held=True))  # pop-ups don't start
        # the main playback
        # Tab: piano roll <-> track list; main window only (typing boxes keep Tab)
        self.bind("<Tab>", self.hotkey(self.toggle_tracks, main_only=True))
        for k in ("<Control-x>", "<Control-X>"):  # main window only: Ctrl+X in Help or pop-ups doesn't cut the shapes
        # behind
            self.bind_all(k, self.hotkey(self.cut_selected, main_only=True))
        # Delete goes to the piano roll's own handler, even while a toolbar or panel button has focus
        def delete_key(e):
            if e.widget is self.roll:
                return None
            fn = lambda: self.roll.on_key(e)
            fn.in_list = self.track_list.key_delete  # with the track list showing, Delete acts on its Select box's
            # notes
            return self.hotkey(fn, main_only=True, while_held=True)(e)
        self.bind_all("<Delete>", delete_key)

    def _init_keys_more(self):
        for keys, fn in (("Control-n Control-N", self.new_project), ("Control-o Control-O", self.open_project),
                         ("Control-e Control-E", self.generate),  # the File menu's keys (user 2026-10-22)
                         ("Control-c Control-C", self.copy_selected),
                         ("Control-Shift-c Control-Shift-C", self.copy_to_domino),
                         ("Control-g Control-G", self.join_selected),
                         ("Control-Shift-g Control-Shift-G", self.split_selected),
                         ("Control-r Control-R", self.turn_into_live),
                         ("Alt-w Alt-W", lambda: open_claw(self)), ("Alt-s Alt-S", lambda: open_strum(self)),
                         ("Alt-u Alt-U", lambda: open_chop(self)), ("Control-u Control-U", lambda: quick_chop(self)),
                         ("Control-v Control-V", self.paste), ("Control-h Control-H", lambda: self.flip(True)),
                         ("Control-j Control-J", lambda: self.flip(False)), ("Control-a Control-A", self.select_all),
                         ("Control-Left", lambda: self.rotate(False)), ("Control-Right", lambda: self.rotate(True)),
                         ("Alt-Return Alt-KP_Enter", self.open_properties),
                         ("Control-comma", lambda: open_settings(self))):  # File menu's Settings… (user 2026-11-12)
            for k in keys.split():
                self.bind_all(f"<{k}>", self.hotkey(fn))
        for key, bigger in (("<bracketleft>", False), ("<bracketright>", True)):
            self.bind_all(key, lambda e, b=bigger: self.liquify_size_key(e, b))
        for key, end in (("<Home>", False), ("<End>", True)):  # the piano roll handles Home and End first
            self.bind_all(key, lambda e, end=end: self.home_end_key(e, end))
        self._device_was = self.midi_device.get()
        self.midi_device.trace_add("write", lambda *_: self.midi_device_picked())
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind("<Configure>", self.remember_geometry, add="+")
        # a click outside the velocity pane ends its line or curve
        # the Formula tool's settings change the line just drawn, so clicking them keeps it
        self.bind("<ButtonPress>", lambda e: e.widget is self.vel or str(e.widget).startswith(str(self.vel_formula_bar))
                  or self.vel.confirm(), add="+")
        # the same for the Tempo pane's line (user 2026-10-22); a press in the pane decides itself
        self.bind("<ButtonPress>", lambda e: e.widget is self.tempo_pane or self.tempo_pane.confirm(), add="+")

    # ------------------------------------------------------------ layout

    def _build(self):
        # tools, then view settings and buttons on the right; a second row when the window is narrow (fit_toolbar)
        build_menu(self)
        top = self.toolbar = ttk.Frame(self, padding=(6, 4))
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)
        bar = self.tool_bar = ttk.Frame(top)
        for key, label, hot in TOOLS:
            b = ttk.Radiobutton(bar, text=f"{label} ({hot.upper()})", value=key, variable=self.tool,
                                style="Toolbutton")
            b.pack(side="left", padx=1)
            tip = Tooltip(b, BY_ID[TOOL_TOPICS[key]]["tip"] if key in TOOL_TOPICS else tr("app.lasso_tip"))
            if key in ("slice", "lasso"):  # the Slice and Lasso buttons name the ▾ mode picked, and the tip too (user
            # 2026-11-23)
                var = self.slice_mode if key == "slice" else self.lasso_mode
                base = tip.text

                def named(*_, b=b, tip=tip, key=key, var=var, hot=hot, base=base):
                    name = tr(f"app.{key}_now_{var.get()}")
                    b.config(text=f"{name} ({hot.upper()})")
                    tip.set_text(tr("app.mode_now", name=name) + "\n" + base)
                var.trace_add("write", named)
                named()
            if key in ("slice", "lasso"):  # the ▾ menu: Slice / Slice with shape, Lasso / Polygonal...; picking one
            # picks the tool too
                from window.tool_picker import arrow_picture
                if not hasattr(self, "_tool_arrow"):
                    self._tool_arrow = arrow_picture(self.scale)
                mb = ttk.Menubutton(bar, image=self._tool_arrow, style="Toolbutton", takefocus=False)
                menu = tk.Menu(mb, tearoff=False)
                modes, var = (SLICE_MODES, self.slice_mode) if key == "slice" else (LASSO_MODES, self.lasso_mode)
                for mode, name in modes:
                    menu.add_radiobutton(label=name, value=mode, variable=var,
                                         command=lambda key=key: self.tool.set(key))
                mb["menu"] = menu
                mb.pack(side="left", padx=(0, 1))
                Tooltip(mb, tr("app.slice_modes_tip") if key == "slice" else tr("app.lasso_tip"))
        line = ttk.Separator(bar, orient="vertical")
        line.pack(side="left", fill="y", padx=(3, 3), pady=2)
        # the last drawing tool picked, and the list; pinned tools' buttons go in the bar too (fit_toolbar)
        self.tool_picker = ToolPicker(self, bar, DRAW_TOOLS, inline=True)
        self.tool_picker.frame.pack(side="left", padx=1)
        self._tools_together = ((line, self.tool_picker.frame),)  # wrapped: the line stays before the tools
        self._tools_line = line
        live = self.live_tick = ttk.Checkbutton(bar, text=tr("app.live_shape_g"), variable=self.live)
        live.pack(side="left", padx=(12, 0))
        ttk.Style().configure("Live.TCheckbutton", foreground=look.LIVE_ON)
        ttk.Style().configure("Mask.TCheckbutton", foreground=look.MASK_ON)
        Tooltip(live, BY_ID["live"]["tip"])
        b = self.mask_draw_tick = ttk.Checkbutton(bar, text=tr("mask.tick"), variable=self.mask,
                                             command=lambda: self.mask.get() and self.tips.show("masks"))
        b.pack(side="left", padx=(8, 0))
        self.sync_live_tick()
        Tooltip(b, tr("mask.tick_tip"))
        b = ttk.Checkbutton(bar, text=tr("mask.preview"), variable=self.mask_preview)
        b.pack(side="left", padx=(4, 0))
        Tooltip(b, tr("mask.preview_tip"))
        fade = self.build_mask_fade(bar)
        fade.pack(side="left", padx=(2, 0))
        self._tools_together += ((b, fade),)  # wrapped: the % box stays by its tick
        # shown only while Mask is ticked or masks exist (user 2026-10-23; sync_toolbar_parts)
        self._mask_preview_parts, self._hidden_parts = (b, fade), set()
        onion = self.onion_parts = build_onion(self, bar)
        for w in onion:
            w.pack(side="left", padx=(12 if w is onion[0] else 0, 0))
        self._tools_together += (onion,)
        bar = self.option_bar = ttk.Frame(top)
        self._toolbar_rows = self._toolbar_wrap = None
        top.bind("<Configure>", lambda e: self.fit_toolbar())
        snap = ttk.Label(bar, text=tr("app.snap"))
        snap.pack(side="left", padx=(0, 4))
        self.snap_picker = SnapPicker(self, bar, self.snap)  # the track list's snap while it shows (toggle_tracks)
        snap_box = self.snap_picker.button
        snap_box.pack(side="left")
        self._toolbar_together = ((snap, snap_box),)  # wrapped onto more lines: kept side by side
        redraw = lambda: (self.roll.request_redraw(), self.schedule_autosave())
        ttk.Checkbutton(bar, text=tr("app.show_lines"), variable=self.show_lines,
                        command=redraw).pack(side="left", padx=(12, 0))
        ttk.Checkbutton(bar, text=tr("app.show_notes"), variable=self.show_notes,
                        command=redraw).pack(side="left", padx=(8, 0))
        ttk.Checkbutton(bar, text=tr("app.velocity_pane"), variable=self.show_velocity,
                        command=self.toggle_velocity).pack(side="left", padx=(8, 0))
        b = ttk.Checkbutton(bar, text=tr("app.tempo_pane"), variable=self.show_tempo, command=self.toggle_tempo)
        b.pack(side="left", padx=(8, 0))
        Tooltip(b, tr("app.tempo_pane_tip"))
        b = ttk.Checkbutton(bar, text=tr("app.history"), variable=self.show_history, command=self.toggle_history)
        b.pack(side="left", padx=(8, 0))
        Tooltip(b, tr("app.history_tip"))
        ttk.Button(bar, text=tr("app.fit_view"), command=lambda: self.roll.fit_view()).pack(side="left", padx=(12, 0))
        ttk.Button(bar, text=tr("app.undo"), command=self.undo_roll).pack(side="left", padx=(12, 0))
        ttk.Button(bar, text=tr("app.redo"), command=lambda: self.undo_roll(True)).pack(side="left", padx=(4, 0))
        self.play_btn = ttk.Button(bar, text=tr("app.play_space"), width=14, command=self.toggle_play, takefocus=False)
        self.play_btn.pack(side="left", padx=(12, 0))
        self.voices_var = tk.StringVar(value=str(self.play_voices))
        # Help + Settings: always top right, whatever row the buttons are on (user)
        corner = self.corner = ttk.Frame(top)
        corner.grid(row=0, column=2, sticky="ne", padx=(8, 0))  # at the top: the tools may wrap onto more lines
        # Help and Settings buttons are off: the menu bar has them (user 2026-10-22); the empty corner stays in case
        # they come back (fit_toolbar uses the corner)
        no_focus(top)

        self.status =StatusLine(self, text="", padding=(6, 2), font=look.font(9))
        self.status.pack(side="bottom", fill="x")
        tempo_ramp.slow_hook = self.ramp_wait  # a giant tempo ramp on this thread: the status says so
        # BASSMIDI's red "Overloaded" while it can't keep up; placed only then, so nothing moves (user 2026-10-18)
        self.overload_label = ttk.Label(self.status, text="", foreground=look.ERROR, font=look.font(9))
        # orange "Slowed to 62 %" while the song plays slower to keep up
        self.slowed_label = ttk.Label(self.status, text="", foreground=look.WARN, font=look.font(9))
        # grey audio buffer readout, right end, while playing or making stopped
        self.buffer_label = ttk.Label(self.status, text="", foreground=look.HINT, font=look.font(9))
        self.buffer_text = ""
        # red off-range count after the note count, moving with the mouse (user 2026-11-08)
        self.offrange_label = ttk.Label(self.status, text="", foreground=look.ERROR, font=look.font(9), padding=0)
        self.offrange_tip = Tooltip(self.offrange_label, tr("app.offrange_tip"))
        self.offrange_text = ""

        side = self._build_side()
        self._build_project(side)
        self._build_history(side)
        self._build_shape_list(side)
        self._build_lasso(side)
        self._build_shape_settings(side)
        self.settings.bind("<Configure>", lambda e: self.after_idle(self.fit_side), add="+")

        s = self.scale
        self.panes = tk.PanedWindow(self, orient="vertical", sashwidth=max(4, round(GRIP * s)), sashrelief="flat",
                                    bd=0, bg=self.side_grip.cget("bg"))
        self.panes.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=(0, 6))
        roll_box = tk.Frame(self.panes)
        self.roll = PianoRoll(roll_box, self, s)
        add_zoom_bars(roll_box, self.roll)
        self.panes.add(roll_box, stretch="always", minsize=int(120 * s))
        self.vel_box = ttk.Frame(self.panes)
        vbar = self.vel_bar = ttk.Frame(self.vel_box, padding=(2, 2))
        vbar.pack(fill="x")
        ttk.Label(vbar, text=tr("app.velocity")).pack(side="left", padx=(2, 8))
        b = ttk.Radiobutton(vbar, text=tr("app.select"), value="select", variable=self.vel_tool, style="Toolbutton")
        b.pack(side="left", padx=1)
        Tooltip(b, tr("velocity.select_tip"))
        ttk.Separator(vbar, orient="vertical").pack(side="left", fill="y", padx=5)
        for key, label in (("line", tr("app.linear")), ("curve", tr("app.curve")), ("pencil", tr("app.pencil")),
                           ("formula", tr("app.formula"))):
            b = ttk.Radiobutton(vbar, text=label, value=key, variable=self.vel_tool, style="Toolbutton")
            b.pack(side="left", padx=1)
            if key == "formula":
                Tooltip(b, tr("app.formula_tip"))
        ttk.Separator(vbar, orient="vertical").pack(side="left", fill="y", padx=5)
        from window.velocity_step import VelocitySteps  # − / +: the selection one step quieter or louder
        self.vel_steps = VelocitySteps(self, vbar)
        self.vel_formula_bar = VelocityFormulaBar(vbar, self)  # shown while Formula is the tool
        # one line, cut with … beside the Formula boxes; the full hint is in a tip
        self.vel_hint = ShortLabel(vbar, least=8, text=tr("app.ctrl_flat_shift_snap_enter_done"),
                                   foreground=look.HINT, font=look.font(8))
        self.vel_hint.pack(side="left", fill="x", expand=True, padx=(10, 0))
        self.vel_tool.trace_add("write", lambda *_: self.show_vel_formula())
        self.vel = VelocityPane(self.vel_box, self, s)
        self.vel.pack(fill="both", expand=True)  # the pane is added when turned on (off at first)
        self.tempo_box = TempoBox(self.panes, self, s)  # under the velocity pane when both are on
        self.tempo_pane = self.tempo_box.pane
        self.pane_grips = PaneGrips(self.panes, s, (roll_box, self.vel_box, self.tempo_box))
        no_focus(self.vel_box)  # Space plays here too, but never ticks
        no_focus(self.tempo_box)
        # Tab swaps it with the piano roll and its panes, in the same place
        self.track_box = tk.Frame(self)
        inner = tk.Frame(self.track_box)
        self.track_list = TrackList(inner, self, s)
        self.track_strip = build_strip(self, self.track_box, self.track_list)
        self.track_strip.pack(fill="x")
        inner.pack(fill="both", expand=True)
        add_zoom_bars(inner, self.track_list, up="tracks")
        # while the window's edge is dragged, these parts show as one picture each
        from window.sizing import Sizing
        # not the toolbar: it stays live so its buttons wrap while dragging (user 2026-12-19)
        self.sizing = Sizing(self, lambda: (self.side_box, self.vel_bar, self.tempo_box.bar,
                                            self.tempo_box.row2, self.track_strip))

    def sync_toolbar_parts(self):
        """Shows the mask preview and its % box only while Mask is ticked or a shape is a mask (user 2026-10-23)."""
        hidden = set() if self.mask.get() or any(map(is_mask, self.shapes)) else set(self._mask_preview_parts)
        sync_onion(self)
        if hidden != self._hidden_parts or hidden and any(w.winfo_manager() for w in hidden):
            self._hidden_parts = hidden
            for w in hidden:
                w.pack_forget()
            if self._toolbar_wrap is not None:
                self._toolbar_rows = None  # re-laid out: the row count may change too
                self.fit_toolbar()

    def track_view(self, follow=False):
        """What the piano roll paints for the track highlighted in the list (user 2026-10-23); follow: the highlight
        follows new notes."""
        if getattr(self, "drawn_all", None) is None:
            return
        # slots = each note's real track; Channel per strip paints strips in their own colours
        d, slots = self.drawn_all, self.drawn_slots
        if follow:
            self.track_list.follow(d, slots, self.sels)
        self.drawn, self.behind_owner = self.track_list.filtered(d, slots, len(self.shapes))
        self.picture_owners = self.picture_owners_all if self.behind_owner is None else np.append(
            self.picture_owners_all, False)  # the tracks behind keep their own channel colours
        # shapes whose notes are all on hidden tracks are hidden too and can't be picked (user 2026-10-23); note-less
        # shapes stay
        hidden = set()
        if self.track_list.current is not None and len(d):
            shown = list(self.track_list.shown_slots())
            n = len(self.shapes) + 1
            some = np.bincount(d[:, 5], minlength=n) > 0
            # one channel highlighted: shapes with notes only on its other channels are hidden too
            see = (np.isin(slots, [s for s in shown if s != self.track_list.current])
                   | self.track_list.shown_mask(d, slots))
            seen = np.bincount(d[see, 5], minlength=n) > 0
            hidden = set(np.flatnonzero(some & ~seen).tolist())
        if self.companion is not None:  # drawing on Domino: only what's drawn or taken there shows; the project's own
            # shapes are hidden until back (user 2026-11-06)
            away = [i for i, sh in enumerate(self.shapes) if not sh.get("domino_send")]
            if away and len(self.drawn):
                self.drawn = self.drawn[~np.isin(self.drawn[:, 5], away)]
            hidden |= set(away)
        def shown_off(off):
            if len(off) and (hidden or self.track_list.current is not None):
                keep = ~np.isin(off[:, 5], list(hidden))
                if self.track_list.current is not None:  # by track (track_ids), not slot: a hand-made or loaded track
                # has another number
                    ids = track_ids(off[:, 4])
                    keep &= (np.isin(ids, list(self.track_list.shown_slots()))
                             | self.track_list.shown_mask(off, ids))
                off = off[keep]
            return off
        off = shown_off(self.off_all)
        masked = self.off_masked
        paint = None if masked is None else shown_off(masked)
        if (off is not self.off_drawn or paint is not self.off_paint) and (
                len(off) or len(self.off_drawn) or paint is not None or self.off_paint is not None):
            self.off_version += 1
        self.off_drawn = off
        self.off_paint = paint  # what the mask preview paints: faded outside the masks; None = off_drawn
        if self.export_held:  # W held: the export gets these; released, track_view runs again
            if self.wraps_offrange():
                self.export_drawn()
            else:
                self.export_held = False
        if hidden != self.hidden_shapes:
            self.hidden_shapes = hidden
            if self.sels & hidden:  # a hidden shape can't stay picked
                keep = self.sels - hidden
                self.select_many(keep, self.sel if self.sel in keep else max(keep, default=None))

    def shown_shapes(self):
        """The shape numbers the piano roll shows: not those on tracks the track list hides. Slice / Lasso cut only
        these (nothing changes out of sight)."""
        return [i for i in range(len(self.shapes)) if i not in self.hidden_shapes]

    def press_anywhere(self, e):
        w = str(e.widget)
        self.view_held = e.num in (1, 2) and any(w == str(p) or w.startswith(str(p) + ".")
                                                  for p in (self.panes, self.track_box))

    def tracks_shown(self):
        return bool(self.track_box.winfo_manager())

    def toggle_tracks(self):
        """Tab: swaps the piano roll and the track list (user 2026-10-23)."""
        if self.roll.draft is not None or self.roll.follow is not None:
            return
        if self.tracks_shown() and self.track_list.busy():  # a drag held in the list must end first
            return
        place = dict(side="left", fill="both", expand=True, padx=(6, 0), pady=(0, 6))
        if self.tracks_shown():
            self.track_box.pack_forget()
            self.panes.pack(**place)
            self.snap_picker.use(self.snap, tr("snap.tip"))
            self.roll.focus_set()
            r = self.roll
            r.update_idletasks()  # just packed: real width
            x = r.t2x(self.playhead) if r.sx else None
            if x is not None and (x < r.kb_w or x > r.winfo_width() - 6 * r.scale):  # playhead off screen: the view
            # jumps to the page holding it, counted from the song's start like Domino, in whole pixels
                page = max(1, r.winfo_width() - r.kb_w) / r.sx  # the roll works in pages (user 2026-10-24 / 2026-10-26)
                r.view_t = round(page * int(self.playhead // page) * r.sx) / r.sx
                r.clamp_view()
            r.request_redraw()
            if self.track_list.conductor_on:  # the Conductor row opens the Conductor pane, as Domino's Conductor track
            # does
                if not self.show_tempo.get():  # shows it if hidden (user 2026-11-05)
                    self.show_tempo.set(True)
                    self.toggle_tempo()
                    self.tempo_by_row = True  # hidden again when a track is picked (user 2026-12-05)
                self.key_pane = self.tempo_pane  # Delete, Ctrl+C and Ctrl+V act on the tempo pane, as after clicking it
            elif getattr(self, "key_pane", None) is self.tempo_pane:  # a track picked: keys go to its piano roll
                self.key_pane = None
        else:
            self.tips.show("tracks")
            # back from the Conductor pane: its row is highlighted again
            self.track_list.set_conductor(getattr(self, "key_pane", None) is self.tempo_pane)
            self.panes.pack_forget()
            self.track_box.pack(**place)
            self.snap_picker.use(self.track_list.snap, tr("tracks.snap_tip"))
            self.track_list.see_now()  # scrolls to the play line or the highlighted row (user 2026-10-26)
            self.track_list.focus_set()
            self.track_list.request_redraw()

    def show_vel_formula(self):
        self.vel_hint.config(text=tr("velocity.select_hint" if self.vel_tool.get() == "select"
                                     else "app.ctrl_flat_shift_snap_enter_done"))
        if self.vel_tool.get() == "formula":
            self.vel_formula_bar.fill_list()
            self.vel_formula_bar.pack(side="left", before=self.vel_hint)
        else:
            self.vel_formula_bar.pack_forget()

    def fit_toolbar(self):
        """The view settings and buttons go right of the tools if both fit, else below them; each part wraps when too
        narrow."""
        top = self.toolbar
        room = top.winfo_width() - 12
        if room <= 1:
            return
        if self._toolbar_wrap is None:
            again = lambda: self.winfo_exists() and self.fit_toolbar()  # noqa: E731  (a button grew / shrank)
            tp = self.tool_picker

            def tool_groups():  # pinned tools' buttons after the picker, each wrapping alone
                out = []  # room kept for the picker's longest name and the closed Circle / Polygon group
                for g in self._toolbar_wrap[0].groups:
                    if any(w in self._hidden_parts for w in g):  # hidden parts (Mask preview) are left out
                        continue
                    out.append((g, tp.label_room() if tp.frame in g else 0))
                    if tp.frame in g:
                        out += tp.parts()
                return out
            self._toolbar_wrap = (WrapRow(self.tool_bar, together=self._tools_together, changed=again,
                                          items=tool_groups, drop=(self._tools_line,)),
                                  WrapRow(self.option_bar, together=self._toolbar_together, changed=again))
        tools, options = self._toolbar_wrap
        corner = self.corner.winfo_reqwidth() + int(8 * self.scale)
        rows = 1 if tools.natural() + options.natural() + corner + int(24 * self.scale) <= room else 2
        tools.fit(10 ** 6 if rows == 1 else room - corner)
        options.fit(10 ** 6 if rows == 1 else room)
        if rows == self._toolbar_rows:
            return
        self._toolbar_rows = rows
        self.tool_bar.grid(row=0, column=0, sticky="w")
        # one row: the corner centred beside the buttons; wrapped: at the top, by the first tool line (user)
        self.corner.grid(sticky="e" if rows == 1 else "ne")
        if rows == 1:
            # columnspan and pady reset, or grid keeps the two-row values
            self.option_bar.grid(row=0, column=1, columnspan=1, sticky="e", pady=0)
        else:
            # row 1 spans all 3 columns; the corner sits on row 0 only
            self.option_bar.grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

    def _build_side(self):
        """The side panel: scrolls when its contents don't fit; otherwise the help text takes the room left."""
        side = self.make_side(int(lang_size("size.panel_width", 330) * self.scale), "side", shuts=True)  # panel width;
        # a translation may widen it
        self._side_wheel_at = 0.0
        set_glide(self.wheel_gliding)
        click_first(self)  # the wheel works on dropdowns, spin boxes and sliders only after a click
        fit_dropdowns(self)
        faster_text_drag(self)
        lists_close_away(self)  # an open dropdown list closes when another program comes to the front
        return side

    def wheel_gliding(self, e):
        """True if the wheel went to the scrolling side panel or synth tab, so a control under it keeps its value."""
        if self.side_gliding(e.widget):
            self.side_wheel(e, dropdown=True)
            return True
        synth = self.hz_window and self.hz_window.synth_win
        return bool(synth and synth.winfo_exists() and synth.gliding(e))

    def side_wheel(self, e, dropdown=False):
        """Mouse wheel over the side panel scrolls it; dropdowns and number boxes change only while it isn't
        scrolling."""
        if self.scroll_side(e, dropdown):
            self._side_wheel_at = time.monotonic()

    SIDE_GLIDE = 0.5  # seconds: a wheel turn this soon after a panel scroll keeps scrolling it (user)

    def side_gliding(self, widget):
        """True while the side panel is wheel-scrolled: controls under the mouse scroll on instead of changing (user:
        like web pages)."""
        return (str(widget).startswith(str(self.side_canvas)) and self.side_bar.winfo_ismapped()
                and time.monotonic() - self._side_wheel_at < self.SIDE_GLIDE)

    def _build_project(self, side):
        box = ttk.LabelFrame(side, text=tr("app.project"), padding=6)
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)
        r = 0
        boxes = []  # BPM box gone (user 2026-10-23): the tempo is the Conductor pane's, 120 before its first point;
        # beats per bar: its time signatures (user 2026-10-22)
        for label, key in ((tr("app.ppq"), "ppq"),):
            lb = ttk.Label(box, text=label)
            lb.grid(row=r, column=0, sticky="w", pady=1)
            if key == "ppq":
                row = ttk.Frame(box)
                row.grid(row=r, column=1, sticky="w", padx=5)
                self.ppq_box = ttk.Combobox(row, textvariable=self.pvar[key], values=PPQS, width=7, height=12)
                self.ppq_box.pack(side="left")
                self.ppq_tip = Tooltip(self.ppq_box, "")  # a loaded MIDI's PPQ is locked (sync_ppq_lock)
                self.hz_ppq = None  # the Hz bass Settings PPQ box and its tip while open
                # a typed PPQ applies on Enter, leaving the box or a pick (user: each key remade the notes); a wrong one
                # goes back to the last good
                for seq in ("<Return>", "<FocusOut>", "<<ComboboxSelected>>"):
                    self.ppq_box.bind(seq, lambda e: self.on_project_change(True, ppq_done=True) if self.ppq_ok()
                                      else self.pvar["ppq"].set(str(self.ppq)), add="+")
                # many MIDI programs can't open a PPQ of 32767 or more
                self.ppq_warning = ttk.Label(row, text=tr("app.many_programs_can_t_open_this"), foreground=look.ERROR,
                                             font=look.font(8))
                Tooltip(self.ppq_warning, tr("app.a_ppq_of_or_more_many", PPQ_WARN=PPQ_WARN))
            else:
                cell = ttk.Frame(box)
                cell.grid(row=r, column=1, sticky="w", padx=5)
                e = self.project_entries[key] = ttk.Entry(cell, textvariable=self.pvar[key], width=6)
                e.pack(fill="both", expand=True)
                watch_bad(e)
                boxes.append(e)
                Scrub(self, [(e, self.pvar[key], None)], (1, 10, 0.1), 4, 100000, label=lb)
            r += 1
        ttk.Label(box, text=tr("app.keys")).grid(row=r, column=0, sticky="w", pady=1)
        kf = ttk.Frame(box)
        kf.grid(row=r, column=1, sticky="w", padx=5)
        b = ttk.Combobox(kf, textvariable=self.keys_var, values=[str(k) for k in KEYS], state="readonly",
                         width=7)
        b.pack(side="left")
        b.bind("<<ComboboxSelected>>", lambda e: self.on_project_change())
        Tooltip(b, tr("app.128_the_standard_keys_0_127"))
        self.edo_ticks = ttk.Frame(kf)  # shown with 256 keys only
        t = ttk.Checkbutton(self.edo_ticks, text=tr("app.edo31"), variable=self.edo31, command=self.edo_ticked)
        t.pack(side="left", padx=(6, 0))
        Tooltip(t, tr("app.edo31_tip"))
        self.edo_audio_tick = ttk.Checkbutton(self.edo_ticks, text=tr("app.edo31_audio"), variable=self.edo31_audio,
                                              command=self.edo_ticked)
        self.edo_audio_tick.pack(side="left", padx=(4, 0))
        self.edo_audio_tip = Tooltip(self.edo_audio_tick, tr("app.edo31_audio_tip"))
        ttk.Style().configure("Warn.TCheckbutton", foreground=look.WARN)  # orange when Audio is on with another MIDI
        # out (edo_warn)
        box.update_idletasks()
        for e in boxes:
            e.master.config(width=b.winfo_reqwidth(), height=e.winfo_reqheight())
            e.master.pack_propagate(False)
        r += 1
        # own line under Keys, shown with the 31-EDO ticks: beside them it widened the panel
        self.edo_loaded_tick = ttk.Checkbutton(box, text=tr("app.edo31_loaded"), variable=self.edo31_loaded,
                                               command=self.edo_loaded_ticked)
        self.edo_loaded_tick.grid(row=r, column=1, sticky="w", padx=5, pady=1)
        self.edo_loaded_tick.grid_remove()
        Tooltip(self.edo_loaded_tick, tr("app.edo31_loaded_tip"))
        r += 1
        ttk.Label(box, text=tr("app.output_file")).grid(row=r, column=0, sticky="w", pady=1)
        out = ttk.Frame(box)
        out.grid(row=r, column=1, sticky="ew", padx=5)
        ttk.Entry(out, textvariable=self.pvar["output"]).pack(side="left", fill="x", expand=True)
        ttk.Button(out, text="…", width=3, command=self.browse_output).pack(side="left", padx=(3, 0))
        r += 1
        # folds the rows; folded = one grey line of short words (user 2026-10-18)
        # the arrow gets its own spot: ▶ and ▼ differ in width, so the word doesn't jump
        head = ttk.Frame(box)
        head.grid(row=r, column=0, sticky="nw", pady=(3, 0))
        self.channels_head = ttk.Label(head, width=2, cursor="hand2")
        self.channels_head.pack(side="left")
        name = ttk.Label(head, text=tr("app.channels"), cursor="hand2")
        name.pack(side="left")
        ch = self.channels_rows = ttk.Frame(box)
        ch.grid(row=r, column=1, sticky="w", padx=5, pady=(3, 0))
        self.channels_short = ttk.Label(box, foreground=look.HINT, cursor="hand2")
        self.channels_short.grid(row=r, column=1, sticky="w", padx=5, pady=(3, 0))
        for w in (self.channels_head, name, self.channels_short):
            Tooltip(w, tr("app.channels_fold_tip"))
            w.bind("<Button-1>", lambda e: self.channels_folded.set(not self.channels_folded.get()))
        # a long hint wraps instead of being cut at the panel's edge (side_panel.fit_hint)
        self.channels_short.config(wraplength=int(300 * self.scale))
        for var in (self.channel_mode, self.use_ch10, self.ch10_order, self.new_rounds, self.pad_rounds,
                    self.keep_colours, self.channels_folded, self.edo31_lanes):
            var.trace_add("write", lambda *a: self.sync_channels_fold())
        self.mode_buttons = {}
        for value, text, tip in CHANNEL_CHOICES:
            b = self.mode_buttons[value] = ttk.Radiobutton(ch, text=text, value=value, variable=self.channel_mode,
                                                           command=self.on_channel_mode)
            b.pack(anchor="w")
            Tooltip(b, tip)
        # shown only while Single channel is picked (user 2026-11-06)
        self.single_split_tick = ttk.Checkbutton(ch, text=tr("app.single_split"), variable=self.single_split,
                                                 command=self.on_channel_mode)
        Tooltip(self.single_split_tick, tr("app.single_split_tip"))
        # 31-EDO projects only; greyed unless Multi channel is picked (user 2026-11-10)
        self.edo_lanes_tick = ttk.Checkbutton(ch, text=tr("app.edo31_lanes"), variable=self.edo31_lanes,
                                              command=self.edo_lanes_ticked)
        Tooltip(self.edo_lanes_tick, tr("app.edo31_lanes_tip"))
        # who wins and the way: shown only once ticked (user 2026-11-06)
        self.multi_rows = ttk.Frame(ch)
        self.multi_cut_tick = ttk.Checkbutton(self.multi_rows, text=tr("app.multi_cut"), variable=self.multi_cut,
                                              command=self.on_channel_mode)
        self.multi_cut_tick.pack(anchor="w")
        Tooltip(self.multi_cut_tick, tr("app.multi_cut_tip"))
        self.multi_more = ttk.Frame(self.multi_rows)
        names = [tr("app.multi_earlier_win"), tr("app.multi_later_win")]
        self.multi_win_box = ttk.Combobox(self.multi_more, state="readonly", values=names, width=max(map(len, names)))
        self.multi_win_box.pack(anchor="w", pady=(1, 0))
        self.multi_win_box.current(0)
        self.multi_win_box.bind("<<ComboboxSelected>>", lambda e: (
            self.multi_later.set(self.multi_win_box.current() == 1), self.on_channel_mode()))
        Tooltip(self.multi_win_box, tr("app.multi_win_tip"))
        self.multi_later.trace_add("write", lambda *a: self.multi_win_box.current(int(self.multi_later.get())))
        self.multi_stretch_tick = ttk.Checkbutton(self.multi_more, text=tr("app.multi_stretch"),
                                                  variable=self.multi_stretch, command=self.on_channel_mode)
        self.multi_stretch_tick.pack(anchor="w", pady=(2, 0))
        Tooltip(self.multi_stretch_tick, tr("app.multi_stretch_tip"))
        for var in (self.single_split, self.multi_cut, self.multi_later, self.multi_stretch):
            var.trace_add("write", lambda *a: self.sync_channels_fold())
        names = [name for _, name in SPLIT_CHOICES]
        self.split_box = ttk.Combobox(ch, state="readonly", values=names, width=max(map(len, names)))
        # packed by shapes_changed, under Multi channel; with no autosave it never runs at start
        self.split_box.bind("<<ComboboxSelected>>", lambda e: (self.shapes_changed(), self.sync_channels_fold()))
        self.split_box.current(0)
        Tooltip(self.split_box, SPLIT_TIP)
        # also shown under Multi channel: most players play channel 10 as drums (user: some want only the 16th colour)
        self.ch10_tick = ttk.Checkbutton(ch, text=tr("app.use_ch10"), variable=self.use_ch10,
                                         command=self.on_use_ch10)
        self.ch10_tip = Tooltip(self.ch10_tick, tr("app.use_ch10_tip"))
        # shown only while Use channel 10 is ticked (user 2026-10-18); off = channel 10 last, so ticking changes no
        # colour
        self.order_tick = ttk.Checkbutton(ch, text=tr("app.ch10_order"), variable=self.ch10_order,
                                          command=self.on_channel_mode)
        self.order_tip = Tooltip(self.order_tick, tr("app.ch10_order_tip"))
        # each round's channels are never reused, so a round can be edited alone (user 2026-10-17)
        self.rounds_tick = ttk.Checkbutton(ch, text=tr("app.new_rounds"), variable=self.new_rounds,
                                           command=self.on_channel_mode)
        Tooltip(self.rounds_tick, tr("app.new_rounds_tip"))
        # saved with the project (user 2026-12-23)
        self.keep_tick = ttk.Checkbutton(ch, text=tr("app.keep_colours"), variable=self.keep_colours,
                                         command=self.on_channel_mode)
        Tooltip(self.keep_tick, tr("app.keep_colours_tip"))
        # shown only while ticked (user 2026-10-18); off = only tracks with notes are written, channels kept
        self.pad_tick = ttk.Checkbutton(ch, text=tr("app.pad_rounds"), variable=self.pad_rounds,
                                        command=self.on_pad_rounds)
        Tooltip(self.pad_tick, tr("app.pad_rounds_tip"))
        self.sync_channels_fold()
        self.sync_overlap_rows()  # the row is shown at start too
        r += 1
        # the MIDI out is in Settings > Sound now; the Overloaded warning sits by Play (user 2026-10-18)
        names = [name for _, name in DOMINO_STARTS]
        ttk.Label(box, text=tr("app.domino_start")).grid(row=r, column=0, sticky="w", pady=(6, 0))
        self.domino_box = ttk.Combobox(box, state="readonly", values=names)
        # fixed short choices: same size on a wider panel (user 2026-11-10)
        self.domino_box.grid(row=r, column=1, sticky="w", padx=5, pady=(6, 0))
        self.domino_box.current(0)
        self.domino_box.bind("<<ComboboxSelected>>", lambda e: self.schedule_autosave())
        Tooltip(self.domino_box, tr("app.where_copied_and_pasted_notes_start"))
        domino = ttk.Frame(box)
        domino.grid(row=r + 1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        ttk.Label(domino, text=tr("app.domino_row")).pack(side="left")
        for text, tip, command, gap in (("app.domino_export", "app.domino_export_tip", self.export_dms, 0),
                                        ("app.domino_copy", "app.ctrl_shift_c_copies_the_selected",
                                         self.copy_to_domino, 4),
                                        ("app.domino_paste", "app.domino_paste_tip",
                                         lambda: self.paste_from_domino(), 0)):  # (user: missed it)
            b = ttk.Button(domino, text=tr(text), command=command)
            b.pack(side="right", padx=gap)
            Tooltip(b, tr(tip))
        btns = ttk.Frame(box)
        btns.grid(row=r + 2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        # New, Open and Save are in the File menu: the row got too crammed (user 2026-10-22)
        ttk.Button(btns, text=tr("app.export_midi"), command=self.generate).pack(side="right")
        self.companion_button = self.make_companion_button(btns)

    def make_companion_button(self, parent):
        """The Draw on Domino button, or None unless real Windows (not Wine): gone, not greyed (user 2026-11-12)."""
        if not system.REAL_WINDOWS:
            return None
        b = ttk.Button(parent, text=tr("companion.button"), command=self.start_companion)
        b.pack(side="left")
        Tooltip(b, tr("companion.button_tip"))
        return b

    def _build_shape_list(self, side):
        box = self.shapes_box = ttk.LabelFrame(side, text=tr("app.shapes"), padding=6)
        box.pack(fill="x", pady=(8, 0))
        row = ttk.Frame(box)
        row.pack(fill="x")
        self.listbox = tk.Listbox(row, height=8, activestyle="none", exportselection=False, font=look.font(9),
                                  selectmode="extended")
        sb = ttk.Scrollbar(row, orient="vertical", command=self.listbox.yview)
        self.listbox.config(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="x", expand=True)
        sb.pack(side="left", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self.on_list_select)
        ListTip(self.listbox)
        # Space plays, not the list: focus goes back to the roll after a click.
        self.listbox.bind("<ButtonRelease-1>", lambda e: self.roll.focus_set(), add="+")
        names = self.list_names = ShapeListNames(self)
        # a third quick click after a double-click does nothing, no slow-click rename.
        bind_double(self.listbox, lambda e: (names.stop_slow(), self.on_list_double(e)), names.stop_slow)
        btns = ttk.Frame(box)
        btns.pack(fill="x", pady=(4, 0))
        ttk.Button(btns, text=tr("app.duplicate"), command=self.duplicate).pack(side="left")
        ttk.Button(btns, text=tr("app.delete"), command=self.delete_selected).pack(side="left", padx=4)
        ttk.Button(btns, text=tr("app.delete_all"), command=self.delete_all).pack(side="left")

    def _build_shape_settings(self, side):
        # a plain frame: Tk can lift only plain frames (Draw on Domino's Settings window lifts it out).
        home = self.settings_home = tk.Frame(side, bg=ttk.Style().lookup("TFrame", "background") or "SystemButtonFace")
        home.pack(fill="x", pady=(8, 0))
        self.settings = ttk.LabelFrame(home, text=tr("app.new_shape_defaults"), padding=6)
        self.settings.pack(fill="x")
        # Even steps: first row for drawn custom shapes; greyed until the Inside fill has a gate (sync_even).
        self.even_var = tk.BooleanVar(value=False)
        self.even_tick = ttk.Checkbutton(self.settings, text=tr("panel_custom.even"), variable=self.even_var,
                                         command=self.on_even)
        self.even_tip = Tooltip(self.even_tick, tr("panel_custom.even_tip"))
        v = self.vel_row = ttk.Frame(self.settings)
        v.pack(fill="x")
        lb = ttk.Label(v, text=tr("app.velocity"))
        lb.pack(side="left")
        arrow = None
        for i, key in enumerate(("vel0", "vel1")):
            if i:
                arrow = ttk.Label(v, text="→")
                arrow.pack(side="left", padx=3)
                Tooltip(arrow, tr("pair.grip_tip"))
            self.fentries[key] = ttk.Entry(v, textvariable=self.fvars[key], width=5)
            self.fentries[key].pack(side="left", padx=(5 if not i else 0, 0))
            watch_bad(self.fentries[key])
        # dragging the label or an arrow moves both ends together, gap kept.
        Scrub(self, [(self.fentries[k], self.fvars[k], None) for k in ("vel0", "vel1")], (1, 10, 1), 1, 127,
              label=[lb, arrow])
        ttk.Label(v, text=tr("app.start_end"), foreground=look.HINT).pack(side="left", padx=(5, 0))
        self.env_note = ttk.Label(self.settings, text=tr("app.velocity_drawn_in_the_velocity_pane"), foreground=look.HINT,
                                  font=look.font(8),
                                  wraplength=int(300 * self.scale), justify="left")
        self._build_colours()
        self._build_recolour()
        self._build_mask()
        last = self.last_row = ttk.Frame(self.settings)
        last.pack(fill="x", pady=(4, 0))
        top = ttk.Frame(last)
        top.pack(fill="x")
        self.last_parts = [ttk.Label(top, text=tr("app.last_note"))]
        self.last_parts[0].pack(side="left", anchor="n")
        opts = ttk.Frame(top)
        opts.pack(side="left", padx=(5, 0))
        for text, value in ((tr("app.ends_on_the_last_point"), False),
                            (tr("app.starts_exactly_on_the_last_point"), True)):
            b = ttk.Radiobutton(opts, text=text, value=value, variable=self.end_dot)
            b.pack(anchor="w")
            self.last_parts.append(b)
        self._build_by_snap(last)
        self._build_line_fill()
        self._build_freehand()
        self._build_gliss()
        self._build_tumour()
        self._build_pattern()
        self._build_text()
        self._build_custom()
        self._build_polygon()
        self._build_funnel()
        self.points_box = ttk.Frame(self.settings)
        self.points_box.pack(fill="x", pady=(6, 0))
        # One label width, so the rows line up: Colours' rows start under its dropdown, like Inside's.
        # not Last note: 7 px wider, it pushes Tiles' rows past the panel edge.
        widest = label_column([lb, self.colours_word, self.recolour_word, self.deform_word, self.shape_word, self.inside_word])
        self.funnel_box.columnconfigure(0, minsize=widest)
        self.cycle_rows_pad = widest + 5
        self.cycle_every_row.pack_configure(padx=(self.cycle_rows_pad, 0))
        label_column(self.cycle_words)

    def build_points(self):
        """Rebuild the tick and pitch boxes for the selected shape's points."""
        for w in self.points_box.winfo_children():
            w.destroy()
        self.points_box.configure(width=1, height=1)  # Tk keeps an emptied frame's old size (a blank gap otherwise).
        self.point_rows = []
        sh = self.selected()
        c = self.companion
        lifted = c is not None and getattr(c, "settings_out", False)  # Draw on Domino's Settings window lifts the panel
        # out: no points.
        names = point_names(sh) if sh and len(self.sels) == 1 and not lifted else None
        if not names:
            return
        if len(names) > MAX_POINT_BOXES:  # a fitted curve's hundreds of points froze the panel.
            ttk.Label(self.points_box, text=tr("app.too_many_points", n=f"{len(names):,}"), foreground=look.HINT,
                      wraplength=int(300 * self.scale), justify="left").grid(row=0, column=0, sticky="w")
            return
        for col, text in enumerate((tr("app.point"), tr("app.tick"), tr("app.pitch"))):
            ttk.Label(self.points_box, text=text, foreground=look.HINT).grid(row=0, column=col, sticky="w", padx=(0, 5))
        for i, name in enumerate(names):
            tv, pv = tk.StringVar(), tk.StringVar()
            ttk.Label(self.points_box, text=name).grid(row=i + 1, column=0, sticky="w", pady=1, padx=(0, 5))
            te = ttk.Entry(self.points_box, textvariable=tv, width=10)
            te.grid(row=i + 1, column=1, sticky="w", padx=(0, 5))
            pe = ttk.Entry(self.points_box, textvariable=pv, width=7)
            pe.grid(row=i + 1, column=2, sticky="w")
            self.point_rows.append((tv, pv, te, pe))
            watch_bad(te)
            watch_bad(pe)
            # ticks: a snap step (Ctrl = one tick); pitch: a key (Shift = an octave).
            # Space past the keys / before the start: as far as the mouse can place a point.
            Scrub(self, [(te, tv, None)], lambda: (self.snap_ticks(), 4 * self.snap_ticks(), 1),
                  lambda: self.point_limits()[0])
            Scrub(self, [(pe, pv, None)], (1, 12, 0.1), lambda: self.point_limits()[1],
                  lambda: self.point_limits()[2])
        self.sync_points()
        for i, (tv, pv, _, _) in enumerate(self.point_rows):
            tv.trace_add("write", lambda *_, i=i: self.on_point(i))
            pv.trace_add("write", lambda *_, i=i: self.on_point(i))

    # ------------------------------------------------------------ panel <-> shapes

    def selected(self):
        return self.shapes[self.sel] if self.sel is not None else None

    def target(self):
        """The shape the panel shows: the selection, else the defaults."""
        return self.selected() or self.defaults

    def targets(self):
        """Shapes the velocity and last-note settings change: the selection, else the defaults."""
        return [self.shapes[i] for i in sorted(self.sels)] or [self.defaults]

    def sync_title(self):
        sh = self.selected()
        title = tr("app.shape", sel=self.sel + 1,
                   shape_label=self.shape_label(sh)) if sh else tr("app.new_shape_defaults")
        part = self.between_part(sh) if sh else None
        if part:
            title += part
        if len(self.sels) > 1:
            title += tr("app.more_selected", n=len(self.sels) - 1)
        self.settings.config(text=title)

    def sync_ppq_lock(self):
        """Greys the PPQ boxes while a MIDI file is loaded (its notes are in its ticks); the tip says why."""
        locked = self.midi_link is not None
        for box, tip, free in ((self.ppq_box, self.ppq_tip, ""), self.hz_ppq or (None, None, "")):
            if box is None or not box.winfo_exists():
                continue  # also the Hz bass Settings box.
            if locked != box.instate(["disabled"]):
                box.state(["disabled" if locked else "!disabled"])
            tip.text = tr("load.ppq_locked") if locked else free
            tip.why = tr("load.ppq_locked")

    def typing_ppq(self, ppq_done=False):
        """True while the PPQ box (Project or Hz bass Settings) is being typed in; ppq_done = it is finished."""
        hz = self.hz_ppq[0] if self.hz_ppq and self.hz_ppq[0].winfo_exists() else None
        return not ppq_done and (self.typing_in(self.ppq_box) or hz is not None and self.typing_in(hz))

    def sync_panel(self):
        sh = self.selected()
        self.sync_title()
        self.sync_ppq_lock()
        if hasattr(self, "vel_steps"):
            self.vel_steps.sync()
        self.sync_edo_loaded()
        self._loading = True
        for key, var in self.fvars.items():
            var.set(fmt(self.target()[key]))
            self.fentries[key].config(style="TEntry")
        self.end_dot.set(bool(self.target().get("end_dot", False)))
        self._loading = False
        if sh and sh.get("vel_env"):
            self.env_note.pack(fill="x", after=self.vel_row, pady=(2, 0))
        else:
            self.env_note.pack_forget()
        self.build_points()
        self.sync_colours()
        self.sync_mask()
        self.sync_freehand()
        self.sync_gliss()
        self.sync_tumour()
        self.sync_pattern()
        self.sync_text()
        self.sync_custom()
        self.sync_funnel()
        self.sync_list_selection()
        self.sync_line_fill()
        self.sync_by_snap()
        for w in (self.claw_window, self.strum_window, self.chop_window, self.trim_window, self.path_window,
                  self.sustain_window, self.subtract_window, self.extend_window, self.merge_window, self.strips_window,
                  self.fill_window, self.lines_window):
            if w:
                w.sync()
        if self.hz_window:
            self.hz_window.sync()
        if self.properties_window:
            self.properties_window.sync()
        if self.sel is not None and self.row_of(self.sel) is not None:
            self.listbox.see(self.row_of(self.sel))
        # first selection of each kind shows its tip.
        kinds = {self.shapes[i]["kind"] for i in self.sels}
        for kind, topic in (("custom", "custom_edit"), ("funnel", "funnel_curves"), ("free", "straighten")):
            if kind in kinds:
                self.tips.show(topic)
                break

    def warm_menu(self):
        """Gate-flip answer for a pasted shape, worked out in a thread for the right-click menu; never while notes are
        being made (memory doubled at 20 M notes)."""
        from notes import gateflip
        sh = self.shapes[self.sel] if self.sel is not None and self.sel < len(self.shapes) else None
        coming, warming = self._coming, getattr(self, "_warming", None)
        if (sh is None or self._bg_notes or self._counting or (coming and not coming.get("done"))
                or (warming is not None and warming.is_alive())  # one warm-up at a time: two doubled the memory.
                or sh.get("gate_flip") or not gateflip.is_pasted(sh)):
            return
        got = self.notes_known(sh)
        if got is None or not 100_000 <= len(got[0]) <= WARM_MOST or gateflip._same[0] is got[0]:
            return
        self._warming = threading.Thread(target=gateflip.runs_same_both_ways, args=(got[0], got[1]), daemon=True,
                                         name="menu")
        self._warming.start()

    def sync_list_selection(self):
        self.warm_menu()
        rows = [r for r, row in enumerate(self.shape_rows()) if self.sels.intersection(row)]
        if list(self.listbox.curselection()) == rows:  # same rows: leave them (runs on every drag step).
            return
        self.listbox.selection_clear(0, "end")
        for r in rows:
            self.listbox.selection_set(r)
        r = None if self.sel is None else self.row_of(self.sel)
        if r is not None:
            self.listbox.see(r)

    def sync_points(self):
        sh = self.selected()
        if not sh:
            return
        self._loading = True
        for (tv, pv, te, pe), (b, p) in zip(self.point_rows, sh["pts"]):
            tv.set(fmt(b * self.ppq))
            pv.set(fmt(p))
            te.config(style="TEntry")
            pe.config(style="TEntry")
        self._loading = False

    def on_field(self, key):
        if self._loading:
            return
        try:
            value = calc_int(self.fvars[key].get(), 1, 127)
        except ValueError:
            bad(self.fentries[key], typing=True)  # red until Enter or leaving the box.
            return
        good(self.fentries[key])
        tgts = self.targets()
        if all(t[key] == value and not t.get("vel_env") for t in tgts):
            return
        if self.sels:
            self.begin_edit(("field", tuple(sorted(self.sels)), key))
        for t in tgts:
            t[key] = value
            t.pop("vel_env", None)
            t.pop("own_vel", None)  # drops pasted notes' own velocities.
            if t.get("fx"):  # fx of its note tool pages too; typed_velocity returns None when nothing is kept.
                t["fx"] = typed_velocity(t["fx"], t["vel0"], t["vel1"])
                if t["fx"] is None:
                    del t["fx"]
        self.env_note.pack_forget()
        self.shapes_changed()

    def on_end_dot(self):
        if self._loading:
            return
        tgts, value = self.targets(), self.end_dot.get()
        if all(t.get("end_dot", False) == value for t in tgts):
            return
        if self.sels:
            self.push_undo(name=tr("app.last_note"))
        for t in tgts:
            t["end_dot"] = value
            if t.get("kind") == "gliss":  # a Glissando's end snaps to the last note (gliss.py).
                t["pts"] = fit_gliss(t, self.ppq) or t["pts"]
        self.shapes_changed()
        self.sync_points()

    def point_limits(self):
        """(lowest tick, lowest key, highest key) a point box takes; the roll's room edges can widen them."""
        b0, lo, hi = self.roll.room_edges()
        return min(0, round(b0 * self.ppq)), min(0, lo), max(KEYS[1] - 1, hi)

    def on_point(self, i):
        if self._loading or not self.selected():
            return
        tv, pv, te, pe = self.point_rows[i]
        values = []
        # pitch 0-255 at 128 keys too (user); ticks reach only as far as a saved shape keeps them.
        t_lo, p_lo, p_hi = self.point_limits()
        for var, entry, lo, hi in ((tv, te, t_lo, max(BEATS_FAR * self.ppq, self.loaded.last_tick if self.loaded is not None else 0)), (pv, pe, p_lo, p_hi)):
            # far end of a loaded MIDI, Extracts' points too.
            value = read_number(var.get(), lo, hi)
            if value is None:
                bad(entry, typing=True)
            else:
                values.append(value)
                good(entry)
        if len(values) < 2:
            return
        sh = self.selected()
        new = [values[0] / self.ppq, values[1]]
        if sh["pts"][i] != new:
            trial = dict(sh, pts=[new if j == i else p for j, p in enumerate(sh["pts"])])
            if not self.point_ok(sh, trial):
                return bad(te, typing=True)  # a stray zero asks first when many notes come, like the Gate box.
            self.begin_edit(("point", self.sel, i))
            axis = self.roll.held_axis(sh)
            sh["pts"][i] = new
            if self.roll.keep_symmetric(sh, i, axis):
                self.sync_points()
            self.shapes_changed()

    def point_ok(self, sh, trial):
        """Asks first when a typed point makes a spam custom shape or funnel pass 1 M notes. Counts only up to 50 M
        (counting far past that took 12 s)."""
        if sh["kind"] not in ("custom", "funnel") or sh.get("merge") or trial.get("hz"):
            return True
        most = self.notes_most(trial)
        if most <= big_ask.BIG:
            return True
        if most > 50 * big_ask.BIG:
            return self.ask_notes(most)
        return self.note_count(trial) <= self.note_count(sh) or self.confirm_big([trial])

    def notes_most(self, sh):
        """Upper bound of notes a spam custom shape or funnel can make; a funnel's curves count too (user
        2026-11-14)."""
        pts = [p for s in funnel_strokes(sh) for p in s] if sh["kind"] == "funnel" else sh["pts"]
        beats, keys = [p[0] for p in pts], [p[1] for p in pts]
        gate = min(sh.get("gate", 1), (sh.get("range") or {}).get("to", math.inf))
        return (int((max(beats) - min(beats)) * self.ppq / max(1, round(gate * self.ppq))) + 3) * (
            int(max(keys) - min(keys)) + 2) * 2

    def too_many_to_drag(self, sh, held):
        """True when a dragged funnel handle may pass 1 M notes: only its lines follow until release. held: the press's
        most and count."""
        if sh["kind"] != "funnel" or sh.get("hz") or sh["fill"] != "spam":
            return False
        most = self.notes_most(sh)
        if most <= max(big_ask.BIG, held["most"]):
            return False
        if most > 50 * big_ask.BIG:
            return True
        if held["count"] is None:
            held["count"] = self.note_count(held["before"]) or 0
        return (self.note_count(sh) or 0) > max(big_ask.BIG, held["count"])

    def lines_only(self):
        """Drag step with too many notes to make now: lines and point boxes follow, notes wait for the release."""
        self.sync_points()
        if self._late_notes:
            self.after_cancel(self._late_notes)
            self._late_notes = None
        self.notes_late = True
        self.roll.request_redraw()

    def ppq_ok(self):
        try:
            return calc_int(self.pvar["ppq"].get(), 1, 65535) > 0
        except ValueError:
            return False

    def hz_tuned_before_ppq(self, typed, ppq_done):
        """Hz bass shapes in tune with the tempo under them when the PPQ box holds a new PPQ; [] while it is still being
        typed."""
        if typed and self.typing_ppq(ppq_done):
            return []
        try:
            if calc_int(self.pvar["ppq"].get(), 1, 65535) == self.ppq:
                return []
        except ValueError:
            return []
        return [sh for sh in self.shapes if sh.get("hz") and not self.hz_out_of_tune(sh)]

    def on_project_change(self, typed=False, ppq_done=False):
        """typed: a key was typed in the PPQ / BPM / Beats box. Notes are remade only for a new PPQ or Keys (BPM and
        beats change none, so typing stays fast). ppq_done: the PPQ box is final."""
        if self._opening:  # a project opening: load_file calls this once the boxes are filled.
            return
        before = (self.ppq, self.keys)
        tuned = self.hz_tuned_before_ppq(typed, ppq_done)
        for key, lo, hi in (("ppq", 1, 65535),):
            if key == "ppq" and typed and self.typing_ppq(ppq_done):
                continue
            try:
                setattr(self, key, calc_int(self.pvar[key].get(), lo, hi))
                if key in self.project_entries:
                    good(self.project_entries[key])
            except ValueError:
                if key in self.project_entries:  # red until Enter or leaving the box.
                    bad(self.project_entries[key], typing=True)
        if "bpm" in self.project_entries:
            try:
                ok = 4 <= calc(self.pvar["bpm"].get()) <= 100000
            except ValueError:
                ok = False
            (good if ok else lambda e: bad(e, typing=True))(self.project_entries["bpm"])
        self.keys = KEYS[1] if self.keys_var.get() == str(KEYS[1]) else KEYS[0]
        if typed and (self.ppq, self.keys) == before:
            self.play_changed()  # a new BPM is heard while playing.
            self.roll.request_redraw()
            self.tempo_changed()  # Tempo pane's BPM line and catch-ups.
            self.sync_custom()  # Hz bass "BPM changed" lines.
            self.sync_funnel()
            if self.hz_window:
                self.hz_window.show_stale()
                self.hz_window.show_cc()  # CC lines' run-on (the sound is in seconds).
                self.hz_window.redraw()
            self.schedule_autosave()
            return
        if self.ppq != before[0]:
            for sh in tuned:  # a glide's steps move with a new PPQ, still in tune.
                sh["hz"] = self.hz_retimed(sh, sh["hz"])
        set_key_top(self.keys)
        self.sync_edo()
        self.roll.clamp_view()
        if self.ppq != before[0]:  # zoom sizes follow the PPQ (Even tick columns).
            from roll.roll_shared import own_roll
            own_roll(self).cols_changed()
            if self.hz_window:
                self.hz_window.cols_changed()
        warn = self.ppq >= PPQ_WARN
        self.ppq_box.config(style="Bad.TCombobox" if warn else "TCombobox")
        pack_shown(self.ppq_warning, warn, side="left", padx=(5, 0))
        self.sync_points()
        self.shapes_changed()
        self.sync_custom()  # gates are shown in ticks.
        if self.hz_window:
            self.hz_window.show_stale()
        self.sync_funnel()
        self.sync_tumour()
        self.sync_text()
        self.sync_gliss()  # Auto (1/32) steps and grids follow the PPQ and Keys.
        from window.default_pin import editors
        for w in (self.claw_window, self.strum_window, self.chop_window, self.trim_window, self.path_window,
                  self.sustain_window, self.subtract_window, self.extend_window, self.merge_window, self.fill_window, self.melody_window,
                  *editors(self)):
            if w and hasattr(w, "ppq_changed"):
                w.ppq_changed()  # numbers in ticks; also the Settings default windows.
        if (self.ppq, self.keys) != before:  # Settings' User set defaults follow the PPQ.
            from window.default_pin import defaults_changed
            defaults_changed(self)
        if self.image_window and (self.ppq, self.keys) != before:
            self.image_window.show_settings()  # its Keys and One step follow the new PPQ and key range.
        if self.ppq != before[0] and getattr(self, "tempo_box", None) is not None:
            self.tempo_box.sync()  # catch-up result is in ticks.
        if self.ppq != before[0] and hasattr(self, "by_snap_entry"):
            self.sync_by_snap()  # a step typed in ticks follows the PPQ.

    def all16(self):
        """True when Multi channel also uses channel 10 ("Use channel 10")."""
        return self.use_ch10.get() and self.channel_mode.get() == "auto"

    def sync_channels_fold(self):
        """Fold state of the Channels header: rows shown, or a grey summary line."""
        if not hasattr(self, "channels_short"):  # a trace can fire before the panel exists.
            return
        folded = self.channels_folded.get()
        if self.channels_head.cget("text") != ("▶" if folded else "▼"):  # runs on every shapes_changed: set only on
        # change.
            self.channels_head.config(text="▶" if folded else "▼")
        mode = self.channel_mode.get()
        words = [tr("app.ch_short_" + mode)]
        if mode == "auto":
            words.append(tr("app.ch_short_" + SPLIT_CHOICES[max(self.split_box.current(), 0)][0]))
            lanes = self.edo_lanes_on()  # EDO lanes skip channel 10 and the order.
            if lanes:
                words.append(tr("app.ch_short_edo_lanes"))
            if self.all16() and not lanes:
                words.append(tr("app.ch_short_ch10"))
            if self.in_order() and not lanes:
                words.append(tr("app.ch_short_order"))
            if self.rounds_apart():
                words.append(tr("app.ch_short_rounds"))
            if self.rows_apart():
                words.append(tr("app.ch_short_keep"))
            if self.blocks_apart() and self.pad_rounds.get():
                words.append(tr("app.ch_short_pad"))
            if self.multi_cut.get():
                words.append(tr("app.ch_short_later" if self.multi_later.get() else "app.ch_short_earlier"))
                if self.multi_stretch.get():
                    words.append(tr("app.ch_short_stretch"))
        elif mode == "single" and self.single_split.get():
            words.append(tr("app.ch_short_split"))
        if self.channels_short.cget("text") != ", ".join(words):
            self.channels_short.config(text=", ".join(words))
        grid_shown(self.channels_rows, not folded)
        grid_shown(self.channels_short, folded)

    def overlap_rule(self):
        """How overlaps get fixed at render, or None: Single's split-around tick, or Multi's Remove overlaps (user
        2026-11-06)."""
        mode = self.channel_mode.get()
        if mode == "single" and self.single_split.get():
            return {"way": "split"}
        if mode == "auto" and self.multi_cut.get():  # own / files: the track list's order (track_ranks).
            own, files, _ = list_order(self)  # emptied tracks left out: worked out from these notes.
            return {"across": True, "way": "stretch" if self.multi_stretch.get() else "split",
                    "later": bool(self.multi_later.get()), "own": own, "files": files}
        return None

    def heard_rule(self):
        """overlap_rule's way and across only; asked for every shape's notes, so it must be quick."""
        mode = self.channel_mode.get()
        if mode == "single":
            return {"way": "split" if self.single_split.get() else "stretch"}
        if mode == "auto" and self.multi_cut.get():
            return {"across": True, "way": "stretch" if self.multi_stretch.get() else "split"}
        return None

    def heard_way_of(self, sh):
        """How the Channels mode fixes sh's own overlaps, or None."""
        return heard_way(sh, self.channel_mode.get(), self.heard_rule())

    def sync_overlap_rows(self):
        """Shows Single's split-around row only under Single channel; Multi's rows once Remove overlaps is ticked."""
        pack_shown(self.single_split_tick, self.channel_mode.get() == "single", anchor="w", padx=(18, 0), pady=(1, 0),
                   after=self.mode_buttons["single"])
        pack_shown(self.multi_more, self.multi_cut.get(), anchor="w", padx=(18, 0))

    def in_order(self):
        """True while Channels 1-16 in order is on and all16 holds."""
        return self.ch10_order.get() and self.all16()

    def rounds_apart(self):
        """True while each Colours round gets channels of its own (Multi channel only)."""
        return self.new_rounds.get() and self.channel_mode.get() == "auto"

    def colours_used(self):
        """Colours used per shape per repeat while rounds_apart is on, else None."""
        r = self.rendered
        if not self.rounds_apart() or not len(r):
            return None
        step = 16 if self.picture_use10 else 15
        owners, slots = self.slot_pairs(r)
        pairs = np.unique(owners * step + slots % step)
        return np.bincount(pairs // step, minlength=len(self.shapes)).tolist()

    def slot_pairs(self, notes=None):
        """note_pairs of these notes (default: the rendered ones), cached per notes array."""
        r = self.rendered if notes is None else np.asarray(notes)
        got = self._pairs
        if got is not None and got[0]() is r:
            return got[1], got[2]
        owners, slots = note_pairs(r)
        try:
            self._pairs = (weakref.ref(r), owners, slots)
        except TypeError:  # Lists can't be weakly referenced: not cached.
            pass
        return owners, slots

    def pad_tracks(self):
        """True if the saved MIDI / .dms gets a track for every channel up to the last used, empty ones too."""
        return not (self.blocks_apart() and not self.pad_rounds.get())

    def least_tracks(self):
        """Fewest tracks to write: 1 for a new project (0 with a loaded MIDI), at least past the last track Remove
        overlaps emptied."""
        least = int(self.start_track and self.loaded is None and self.midi_link is None)
        return max([least] + [s + 1 for s in self.cut_emptied])

    def filled_slots(self, notes):
        """Automatic tracks with notes for these notes, plus those Remove overlaps emptied (so the tick never moves your
        tracks)."""
        got = np.unique(self.slot_pairs(notes)[1]) if len(notes) else np.zeros(0, np.int64)
        return np.union1d(got, np.asarray(sorted(self.cut_emptied), np.int64)) if self.cut_emptied else got

    def rows_apart(self):
        """True while overlapping shapes go to the next row of channels (Multi channel only)."""
        return self.keep_colours.get() and self.channel_mode.get() == "auto"

    def blocks_apart(self):
        """True while channels go in blocks that can leave gaps: rounds, rows, or Channel per strip on a shape."""
        return self.rounds_apart() or self.rows_apart() or (
            self.channel_mode.get() == "auto" and any(has_strips(sh) for sh in self.shapes))

    def edo(self):
        """True while the piano roll is 256 keys with the 31-EDO tick on."""
        return self.keys == KEYS[1] and self.edo31.get()

    def edo_ticked(self):
        lanes = engine.edo_lanes
        self.sync_edo()
        if engine.edo_lanes != lanes:  # "Overlaps keep their pitch" changed: track list and export follow.
            self.shapes_changed()
        self.schedule_autosave()
        if self.edo31.get():
            self.tips.show("edo31", wait=True)  # Explains what the ticks do, the first time.

    def sync_edo(self):
        """Shows the 31-EDO ticks at 256 keys only; applies the tuned audio."""
        big = self.keys == KEYS[1]
        if big and not self.edo_ticks.winfo_manager():
            self.edo_ticks.pack(side="left")
            self.edo_loaded_tick.grid()
        elif not big and self.edo_ticks.winfo_manager():
            self.edo_ticks.pack_forget()
            self.edo_loaded_tick.grid_remove()
        self.edo_audio_tick.state(["!disabled" if self.edo31.get() else "disabled"])
        self.sync_edo_loaded()
        tuned = self.edo() and self.edo31_audio.get()
        if tuned != self.out.edo:  # Sounding notes end first, so their note-offs match their note-ons.
            playing = self.player.running
            if playing:
                self.stop_play()
            self.scrub_end()
            self.out.edo = tuned
            if playing:
                self.start_play(keep=True)
            elif getattr(self, "ahead_play", None) is not None:  # Rendered ahead was made while stopped: out of date.
                self.play_changed()
        self.edo_warn()
        self.edo_loaded_tidy()
        self.sync_edo_lanes()
        self.roll.request_redraw()

    def edo_lanes_on(self):
        """True while Multi channel's tracks use only the first channel of each 31-EDO group (Overlaps keep their pitch,
        user 2026-11-10)."""
        return self.edo() and self.channel_mode.get() == "auto" and self.edo31_lanes.get()

    def sync_edo_lanes(self):
        """Shows and greys the Overlaps keep their pitch tick; sets engine.edo_lanes. A change while playing restarts
        playback."""
        tick = getattr(self, "edo_lanes_tick", None)
        if tick is None:  # Side panel not made yet.
            return
        pack_shown(tick, self.edo(), anchor="w", padx=(18, 0), pady=(1, 0), after=self.mode_buttons["auto"])
        tick.state(["!disabled" if self.channel_mode.get() == "auto" else "disabled"])
        on = self.edo_lanes_on()
        self.sync_ch10_grey(on)
        if on == engine.edo_lanes:
            return
        if getattr(self, "_exporting", None):  # Export reads your tracks from its own thread while it writes.
            self._lanes_owed = True  # Applied once the export is done; the file keeps the channels it had.
            return
        engine.edo_lanes = on
        if self.player.running:
            self.stop_play()
            self.start_play(keep=True)
        elif getattr(self, "ahead_play", None) is not None:
            self.play_changed()

    def sync_ch10_grey(self, lanes):
        """Greys Use channel 10 and Channels 1-16 in order while Overlaps keep their pitch applies (user took A,
        2026-11-10): the ticks stay and the tip says why."""
        if not hasattr(self, "order_tip"):  # Channel rows not all made yet.
            return
        for w, tip, key in ((self.ch10_tick, self.ch10_tip, "app.use_ch10_tip"),
                            (self.order_tick, self.order_tip, "app.ch10_order_tip")):
            if w.instate(["disabled"]) != lanes:
                w.state(["disabled" if lanes else "!disabled"])
                tip.text = tr("app.edo31_lanes_grey_tip") if lanes else tr(key)
            tip.why = tr("app.edo31_lanes_grey_tip")

    def lanes_after_export(self):
        """After an export: applies a lanes change that waited for it."""
        if getattr(self, "_lanes_owed", False):
            self._lanes_owed = False
            self.shapes_changed()

    def edo_lanes_ticked(self):
        self.shapes_changed()  # Track list and export follow.
        self.schedule_autosave()

    def sync_edo_loaded(self):
        """Greys the Loaded MIDI tick unless 31-EDO, Audio and a loaded MIDI are all on."""
        tick = getattr(self, "edo_loaded_tick", None)
        if tick is not None:
            on = self.edo31.get() and self.edo31_audio.get() and self.loaded is not None
            tick.state(["!disabled" if on else "disabled"])

    def edo_heard(self, device=None):
        """True when the piano roll plays in 31-EDO on this MIDI out (None: the one picked). Works before the out is
        opened; out.tuned only knows the open one."""
        return self.edo() and self.edo31_audio.get() and (device or self.midi_device.get()) in (BUILTIN, KESTREL, AHEAD)

    def edo_loaded(self, device=None):
        """True when the loaded MIDI plays in 31-EDO on this device (user 2026-11-10; None: the picked out)."""
        return self.edo_loaded_wanted(device) and self.loaded.notes <= self.edo_most()

    def edo_loaded_wanted(self, device=None):
        """edo_loaded before the note count: tick on, MIDI loaded and unchanged, 31-EDO heard on device."""
        return (self.loaded is not None and self.edo31_loaded.get() and self.edo_heard(device)
                and not getattr(self.loaded, "changed", False))

    @staticmethod
    def edo_most():
        from notes.loaded import EDO_MOST
        return EDO_MOST

    def edo_loaded_rows(self, device=None):
        """The loaded MIDI's notes as rows while edo_loaded, else None."""
        if not self.edo_loaded(device):
            return None
        from notes.loaded import edo_rows
        try:
            return edo_rows(self.loaded, self.track_list.loaded_mutes(), self.ppq, self.loaded_map)
        except Exception:  # A changed or gone file: none of it plays; logged.
            errors.write_log(*sys.exc_info(), "(a loaded MIDI's notes for 31-EDO)")
            return None

    def edo_loaded_events(self, device=None):
        """The loaded MIDI's instrument, controller and bend changes as messages while edo_loaded; {} if none, None if
        not edo_loaded or too many."""
        if not self.edo_loaded(device):
            return None
        from notes.loaded import edo_events
        try:
            return edo_events(self.loaded, self.track_list.loaded_mutes(), self.ppq, self.loaded_map)
        except Exception:  # Logged; None.
            errors.write_log(*sys.exc_info(), "(a loaded MIDI's controllers for 31-EDO)")
            return None

    def edo_loaded_tidy(self):
        """Frees the loaded MIDI's 31-EDO copies while they can't be used; made again when needed."""
        if self.loaded is not None and not self.edo_loaded_wanted():
            from notes.loaded import edo_forget
            edo_forget(self.loaded)
            if getattr(self, "ahead_play", None) is not None:
                self.ahead_play._edo_part = None
            self._edo_cc_list = None  # Cached controller messages for play_parts.
            if getattr(self, "player", None) is not None and not self.player.running:
                self.player._fanned = None
            from files import ahead_pieces
            ahead_pieces._fanned = None

    def edo_loaded_ticked(self):
        """Loaded MIDI tick: heard from now on; playback restarts from where it is."""
        self.edo_loaded_tidy()
        self.schedule_autosave()
        if self.player.running:
            self.stop_play()
            self.start_play(keep=True)
        else:
            self.play_changed()

    def edo_warn(self):
        """Audio tick goes orange while on but the MIDI out can't play 31-EDO; its tip says why."""
        off = self.edo() and self.edo31_audio.get() and self.midi_device.get() not in (BUILTIN, KESTREL, AHEAD)
        self.edo_audio_tick.config(style="Warn.TCheckbutton" if off else "TCheckbutton")
        self.edo_audio_tip.text = tr("app.edo31_audio_needs_builtin" if off else "app.edo31_audio_tip")

    def sync_live_tick(self):
        """Live and Mask ticks tint purple and teal while on (user 2026-11-20: people leave them on by mistake)."""
        for name, var, style in (("live_tick", self.live, "Live"), ("mask_draw_tick", self.mask, "Mask")):
            tick = getattr(self, name, None)
            if tick is not None:
                tick.config(style=style + ".TCheckbutton" if var.get() else "TCheckbutton")

    def read_project(self):
        try:
            ppq = calc_int(self.pvar["ppq"].get(), 1, 65535)
        except ValueError:
            raise ValueError(tr("app.ppq_must_be_a_whole_number"))
        try:
            bpm = calc(self.pvar["bpm"].get())
            if not 4 <= bpm <= 100000:
                raise ValueError
        except ValueError:
            raise ValueError(tr("app.bpm_must_be_a_number_at"))
        return ppq, bpm, self.beats

    @property
    def tempo(self):
        """The Conductor pane's tempo line; setting it watches the new one."""
        return self._tempo

    @tempo.setter
    def tempo(self, line):
        self._tempo = line
        watch_tempo(line)

    @property
    def beats(self):
        """The first bar's length in beats (a whole number when it is one)."""
        v = first_bar_beats(getattr(self, "tempo", None))
        return int(v) if v == int(v) else v

    # ------------------------------------------------------------ shapes

    def notes_of(self, sh):
        return self.notes_tracks(sh)[0]

    def notes_tracks(self, sh, keys=None, edges=True):
        """Remembered notes and tracks of sh; keys: another key range; edges=False: not cut at edges."""
        own, started = sh, time.perf_counter()
        sh, keys, key = self.notes_cache_key(sh, keys, edges)
        cache, asked = self._notes_cache, self._notes_asked
        if asked:
            asked[-1].add(key)
        got = cache.pop(key, None)
        if got is None:
            top = not self._notes_depth
            self._notes_depth += 1
            asked.append(set())
            try:
                # Notes reaching past the keys or before beat 0 are made whole, then cut.
                got = edge_made(sh, self.ppq, keys, self.notes_tracks) if edges and keys == self.keys else None
                if got is None:
                    got = fx_notes(sh, self.ppq, keys, lambda s: self.notes_tracks(s, keys, False))
            finally:
                self._notes_depth -= 1
                deps = asked.pop()
            self._notes_deps[key] = deps
            got = shared_arrays(got, cache)
            self._notes_worked += 1
            if top:  # Remembers this shape's making time, for late_ok.
                self._shape_took[id(own)] = self._key_took[key] = time.perf_counter() - started
                self.note_bent_timed(own)
                if len(self._key_took) > 4000:  # Keeps timings for 4000 keys at most: the oldest half goes.
                    for k in list(itertools.islice(self._key_took, 2000)):
                        del self._key_took[k]
        elif not self._notes_depth and key in self._key_took:  # Same shape as a new object (after undo): keeps its
        # making time.
            self._shape_took[id(own)] = self._key_took[key]
        cache[key] = got  # Last = used most recently; trim_notes drops the oldest first.
        self._notes_used[key] = self.shapes_gen
        if not self._notes_depth:
            self._notes_top.add(key)
        self.trim_notes()
        return got

    def notes_cache_key(self, sh, keys=None, edges=True):
        """Returns (shape as made, keys, cache key) for notes_tracks."""
        if self.channel_mode.get() != "auto":  # Not Multi channel: one voice, Recolour too (it would only change
        # overlaps).
            sh = recolour_alone(one_voice(sh))  # A Domino paste keeps its Recolour.
        elif "recolour" in sh:  # A colour set holds 16 when channel 10 is used.
            sh = with_most(sh, self.all16())
        if "notes" in sh or "cut" in sh:  # Overlaps fixed as heard before any tool works; a cut piece's halves read as
            # heard.
            sh = as_heard(sh, self.channel_mode.get(), self.heard_rule(), self.keeps_offrange())
        keys = self.keys if keys is None else keys
        key = (shape_key(sh), self.ppq, keys)
        if not edges and keys == self.keys and past_edges(sh, keys, self.ppq) is not None:
            key += ("whole",)  # Uncut: not the finished shape's cut notes.
        return sh, keys, key

    def notes_known(self, sh):
        """notes_tracks(sh) if remembered, else None."""
        return self._notes_cache.get(self.notes_cache_key(sh)[2])

    def trim_notes(self):
        """Keeps notes for at most 500 shapes (or 3 per shape); the longest unused go first."""
        cache = self._notes_cache
        most = max(500, 3 * len(self.shapes))
        if len(cache) > most:
            for k in list(itertools.islice(cache, len(cache) - most // 2)):
                del cache[k]
                self._notes_used.pop(k, None)

    def forget_old_notes(self):
        """Forgets notes only used to make others; on Wine-like systems also old-version notes past OLD_NOTES_SHARE of
        memory (oldest first)."""
        cache, used, gen, top = self._notes_cache, self._notes_used, self.shapes_gen, self._notes_top
        deps = self._notes_deps
        for d in (used, deps):  # Drops bookkeeping for keys the cache no longer has (they hold big texts).
            for k in [k for k in d if k not in cache]:
                del d[k]
        for k in [k for k in top if k not in cache]:
            top.discard(k)
        need, todo = set(), [k for k in cache if used.get(k) == gen]
        while todo:
            for d in deps.get(todo.pop(), ()):
                if d not in need:
                    need.add(d)
                    todo.append(d)
        for k in [k for k in cache if k not in top and used.get(k) != gen and k not in need]:
            del cache[k]
            used.pop(k, None)
            deps.pop(k, None)
        most = old_notes_most()
        if most is None:
            return
        # Shared arrays count once; forgetting an entry frees only arrays no other entry holds.
        held, sizes, holders = {}, {}, {}
        for k, v in cache.items():
            ids = set()
            for a in (v if isinstance(v, (tuple, list)) else (v,)):
                if isinstance(a, np.ndarray):
                    b = a.base if isinstance(a.base, np.ndarray) else a
                    ids.add(id(b))
                    sizes[id(b)] = b.nbytes
            held[k] = ids
            for i in ids:
                holders[i] = holders.get(i, 0) + 1
        total = sum(sizes.values())
        if total <= most:
            return
        for k in [k for k in cache if used.get(k) != gen and k not in need]:  # Oldest first.
            if total <= most:
                break
            for i in held[k]:
                holders[i] -= 1
                if not holders[i]:
                    total -= sizes[i]
            del cache[k]
            used.pop(k, None)
            deps.pop(k, None)
            top.discard(k)

    def steps_noted(self, only_seen=False):
        """Keep each shape's step order up to date (notes/steps.py). only_seen: note the steps, change no order."""
        seen = getattr(self, "_step_sigs", None) or {}
        now = {}
        for sh in self.shapes:
            got = seen.get(id(sh))
            sig = steps_signature(sh)
            if got is not None and got[0] is sh and not only_seen:
                if got[1] != sig:
                    steps_after_change(sh, got[1])
                    sig = steps_signature(sh)
            now[id(sh)] = (sh, sig)
        self._step_sigs = now

    def shapes_changed(self, now=False, moving=False):
        """Recalculate all notes and redraw. Slow ones wait for a mouse rest or let go; now=True: at once."""
        self._changed_sync(now)
        if self._changed_late(now, moving):
            return
        started, worked = self._changed_layout()
        wanted, shown, stash = self._changed_make(now, started, worked)
        self._changed_pattern(shown)
        self._changed_finish(wanted)

    def _changed_sync(self, now):
        """shapes_changed's first part: groups, cuts, merges and lengths."""
        if now and now != "late":
            self._bg_notes = False  # Made now: nothing read on the way is waited for.
        self.shapes_gen += 1
        live_shapes(self.shapes)  # Only drawn shapes' keys are remembered by their bytes.
        self.rebar_watch()  # An edit inside a time signature change is asked about once done.
        if self._late_notes:
            self.after_cancel(self._late_notes)
            self._late_notes = None
        # The user's new steps are placed first, so Add between sees the order they keep.
        self.steps_noted()
        sync_cuts(self.shapes)  # Pieces of one cut shape share its cuts and rows.
        if sync_groups(self.shapes):  # Add between: steps follow their first and last shape.
            self.after_idle(self.sync_title)  # A step changed by hand is a key now.
            self.steps_noted(only_seen=True)
        if tidy_groups(self.shapes):  # Masks: a group of one stands alone (mask.py).
            self.after_idle(self.sync_mask)
        if self.loaded is not None:  # Extract: loaded notes the shapes took stay hidden.
            sync_extract(self)
            sync_channels(self)  # Track Properties' channels are shown and heard.
        if not now and self.scrubbing and self._merge_time > 0.03:  # A big merged shape waits for the mouse rest.
            self._merges_owed = True
        else:
            started = time.perf_counter()
            self.remake_merges()
            self._merge_time, self._merges_owed = time.perf_counter() - started, False
        for sh in self.shapes:  # "Shape length follows the notes" also after a change to its box.
            if (sh.get("hz") or {}).get("grow"):
                fit_length(sh)
        self.steps_noted()

    def _changed_late(self, now, moving):
        """Late part of shapes_changed: True when the notes are left for later."""
        busy = self._notes_time + self._mask_time  # Masks' preview is made after the notes.
        slow = busy > 0.15 or self._merges_owed
        # Other drags also repaint at every step: the repaint counts.
        slow = slow or not moving and busy + self.roll.paint_time > 0.15
        # A drag starting to bend a big shape (Liquify, Warp, Shape Stir) is slow the first time: in the background.
        slow = slow or not now and bool(self.roll.drag) and self.bend_untimed()
        # moving: also when the roll shows its notes as one picture.
        # Nested, Tiles and Ripples centre points follow in the background (user).
        # A Shares knob held too: the colours follow it (user 2026-10-25).
        follow = (self.roll.drag and self.roll.drag[0] == "handle" and isinstance(self.roll.drag[1], tuple)
                  and self.roll.drag[1][0] in ("centre", "ripple")) or self.scrubbing == "follow"
        if not now and (self.roll.drag or self.scrubbing) and (
                slow or follow and busy > 0.03 or moving and (busy > 0.03 or self.roll._img is not None)):
            self.notes_late = True
            if follow:  # One at a time: _coming_check starts the next spot.
                if not (self._coming and not self._coming["done"]):
                    self._late_notes = self.after_idle(self._make_coming, True, True)
                self.roll.request_redraw()
                return True
            # Made in the background once the mouse rests: real notes show if quick enough to paint, else at let go.
            self._late_notes = self.after(120 if moving else 250, self.notes_rested, not (moving and slow))
            self.roll.request_redraw()
            return True
        if now in (False, "late") and (self._counting and self.keep_shown() or self.late_ok()):
            if not self._bg_notes:  # The "Making notes" box, from the first edit of a run.
                self._bg_since = time.perf_counter()
                self.after(int(MAKING_SHOW_S * 1000) + 10, self.roll.request_redraw)
            self.notes_late = self._bg_notes = True
            self._bg_serial, self._bg_carry = notes_wait.last_event, None
            if self._counting:  # Held back until the "lots of notes" count is in.
                if self._coming:
                    self._coming["stop"] = True
                    self._coming = None
            else:
                self._make_coming(True)  # Already made at a mid-drag rest: shown at once.
            if self._bg_notes:
                self.roll.request_redraw()
                self.update_status()
            return True
        return False

    def _changed_layout(self):
        """Layout part of shapes_changed: pictures, rendered places, Multi channel rows."""
        self.notes_late = self._bg_notes = False
        self._made_shapes = list(self.shapes)
        if not self.roll.drag:
            self.remake_pictures()
        self.rendered_pts = [list(sh["pts"][0]) for sh in self.shapes]  # Where each shape is in these notes.
        self.rendered_boxes = [pts_box(sh) for sh in self.shapes]
        self.rendered_frames = [[list(p) for p in sh.get("pts") or ()] for sh in self.shapes]  # Turned or skewed since:
        # see roll_draw.carried.
        self.roll.copy_src = None  # Ctrl+drag copies get their own notes now.
        started, worked = time.perf_counter(), self._notes_worked
        self.channel_split = SPLIT_CHOICES[max(self.split_box.current(), 0)][0]
        multi = self.channel_mode.get() == "auto"
        self.split_box.config(state="readonly" if multi else "disabled")
        if multi != bool(self.split_box.winfo_manager()):  # Shown only under Multi channel (user).
            if multi:
                self.split_box.pack(anchor="w", padx=(18, 0), pady=(1, 0))
                self.ch10_tick.pack(anchor="w", padx=(18, 0), pady=(2, 0))
                self.rounds_tick.pack(anchor="w", padx=(18, 0), pady=(2, 0))
                self.keep_tick.pack(anchor="w", padx=(18, 0), pady=(2, 0), after=self.rounds_tick)
                self.multi_rows.pack(anchor="w", padx=(18, 0), pady=(2, 0), after=self.keep_tick)
            else:
                self.split_box.pack_forget()
                self.ch10_tick.pack_forget()
                self.rounds_tick.pack_forget()
                self.keep_tick.pack_forget()
                self.multi_rows.pack_forget()
        self.sync_overlap_rows()
        self.sync_edo_lanes()
        # Shown only with Use channel 10, the rounds tick or rows (user).
        pack_shown(self.order_tick, self.all16(), anchor="w", padx=(36, 0), pady=(2, 0), before=self.rounds_tick)
        pack_shown(self.pad_tick, self.blocks_apart(), anchor="w", padx=(36, 0), pady=(2, 0), after=self.keep_tick)
        self.sync_channels_fold()  # ", empty tracks" text comes and goes with Channel per strip.
        if any("into_ch" in sh for sh in self.shapes):  # A track whose channel went with its shapes takes a channel it
        # still holds.
            tidy_tracks(self)
        return started, worked

    def _changed_make(self, now, started, worked):
        """Making part of shapes_changed: takes in the notes, or the background ones."""
        made = self.notes_made(any_spot=now == "follow")
        for sh in self.shapes:  # A piece with a changed outline becomes its own shape (sliced.py).
            if "cut" in sh and moved_by(as_made(sh)) is None:
                completed(sh)  # Takes the whole's glue and note tool pages before its own.
        stash = (self._job_stash or {}) if made is not None else {}  # Background making: its all_notes stash.
        self._job_stash = None
        edited = self.edit_shapes()  # A colour step being edited: later steps are skipped (panel_recolour).
        shown = self.notes_shapes(edited)

        def make():
            stash.clear()
            return all_notes(shown, self.ppq, self.keys, self.channel_mode.get(), self.channel_split,
                             self.all16(), self.notes_tracks, rounds=self.rounds_apart(), order=self.in_order(),
                             keep=self.keep_colours.get(),
                             busy=self.cc_busy(self.channel_mode.get()), own=self.own_channels(), stash=stash,
                             overlaps=self.overlap_rule(), kept=self.keeps_offrange())
        if made is None:
            made = make()
            self._make_time = time.perf_counter() - started  # late_ok reads it: set on every make
            if self._notes_worked != worked:
                self._notes_time = self._make_time
        # Remembered notes: never more than these shapes need (a closed or deleted heavy one's time stayed).
        took = self._shape_took
        self._notes_time = min(self._notes_time, self._make_time + sum(took.get(id(sh), 0.0) for sh in self.shapes))
        if self.fit_into(made):  # more colours on a laid shape: lay again
            if any("into_ch" in sh for sh in self.shapes):  # undo / redo give the same tracks
                tidy_tracks(self)
            made = lay_again(made, stash, shown, self.own_channels()) or make()
        wanted, self.picture_use10, self.rendered, self.slot_count, self.voice_slots, _, self.cut_emptied = made
        self.edit_shown = edited is not self.shapes  # see App.outgoing
        self.forget_old_notes()
        # Read by App.outgoing, so set first. Channels as if inside the keys.
        self.off_all = self.offrange_rows(stash)
        # forgotten with the old notes: tool passes and kept notes
        self._multi_off = ()
        self._off_by_owner = self._own_off = None
        self.made_version += 1
        if getattr(self, "tempo_pane", None) is not None:
            self.tempo_pane.dense_now()
        return wanted, shown, stash

    def _changed_pattern(self, shown):
        """Sets the pattern, the mask view and the drawn notes from the rendered notes."""
        started = time.perf_counter()
        self.pattern, self.pattern_off = self.rendered, None
        if self.channel_mode.get() == "single" and any(is_mask(sh) and not silent(sh) for sh in self.shapes):
            # Single channel: the pattern as it sounds without the masks' notes (user); its kept ones too: pattern_off
            pst = {}
            self.pattern = all_notes(shown, self.ppq, self.keys, "single", self.channel_split, self.all16(),
                                     self.notes_tracks, quiet=True, own=self.own_channels(), stash=pst,
                                     overlaps=self.overlap_rule(), kept=self.keeps_offrange())[2]
            if self.keeps_offrange() and self.companion is None:
                self.pattern_off = pst.get("off")
        if self.mask_preview.get():
            self.drawn, self.mask_covered = mask_view(self.rendered, self.shapes, self.ppq, self.keys, self.notes_of,
                                                      self.pattern, GHOST_FADE[0] > 0)
            self.off_masked = self.masked_offrange()
        else:  # Preview off: the pattern drawn whole, masks as dashed lines only (user)
            self.drawn, self.mask_covered = self.rendered, set()
            self.off_masked = None
        self.drawn_slots = track_ids(self.drawn[:, 4])  # real track ids: the track list's one-track view uses them
        if self.strips_window:  # strips window open: each strip in its own colour
            self.drawn = strip_colours(self.drawn, self.strips_window.shown_owners())
        self._mask_time = time.perf_counter() - started

    def _changed_finish(self, wanted):
        """Updates the windows and lists that show the notes just made."""
        if wanted != self.colours_wanted or self.count_owed:
            self.colours_wanted, self.count_owed = wanted, False
            self.after_idle(self.sync_custom)
        self.play_changed()
        if self.hz_window:
            self.hz_window.show_cc()
            self.hz_window.show_count()
        # Picture notes take the first picture's colours
        self.picture_owners = np.array([picture_like(sh) for sh in self.shapes], bool)
        self.picture_pal = self.slots_pal()
        self.drawn_all, self.picture_owners_all = self.drawn, self.picture_owners
        self.track_view(follow=True)
        counts = self.note_counts = np.bincount(self.rendered[:, 5], minlength=len(self.shapes)).tolist()
        chans = [1] * len(self.shapes)  # channels each shape spreads over, in every mode
        if len(self.rendered):
            chans = np.bincount(self.slot_pairs()[0], minlength=len(self.shapes)).tolist()
        # an Add between group is one row
        self.fill_shape_list(counts, chans, most_colours(self.all16()), self.colours_used())
        if self.strips_window:
            self.strips_window.show()
        if self.fill_window:
            self.fill_window.sync()
        if self.lines_window:
            self.lines_window.sync()
        self.sync_list_selection()
        if self._recolour_owed:  # Recolour colours waited for these notes
            self.sync_recolour()
        self.roll.request_redraw()
        self.track_list.changed()
        self.sync_toolbar_parts()
        self.update_status()
        self.schedule_autosave()
        self.sync_history()
        self.sync_edit_lines()  # the Properties window reads these notes too
        if self._after_notes:
            todo, self._after_notes = self._after_notes, []
            for fn in todo:
                fn()

    def after_notes(self, fn):
        """Calls fn once the notes are made: now, or at the end of shapes_changed."""
        if self._bg_notes or self._counting:
            self._after_notes.append(fn)
        else:
            fn()

    def slots_pal(self):
        """Picture palette by slot: the first picture's, else the first copy's."""
        src = next((sh for sh in self.shapes if "picture" in sh), None) or next(
            (sh for sh in self.shapes if "picture_notes" in sh), None)
        if src is None:
            return None
        pal = src["picture"]["set"].get("pal") if "picture" in src else src["picture_notes"].get("pal")
        return slot_pal(pal, slot_rule(src), self.picture_use10)

    def notes_rested(self, show=True):
        """Makes the notes in a background thread once the mouse rests (thrown away if it moves); show: put on screen
        when made."""
        # mouse moves still waiting to be handled: a slow redraw can make the timer run out first
        if self._merges_owed:  # merges put off during a label drag: made now
            self.remake_merges()
            self._merges_owed = False
        self._late_notes = self.after_idle(self._make_coming, show)

    def notes_key(self):
        """Key of everything the notes are made from; a background result is used only if it matches."""
        mode, split = self.channel_mode.get(), SPLIT_CHOICES[max(self.split_box.current(), 0)][0]
        return (tuple(shape_key(sh) for sh in self.notes_shapes()), self.ppq, self.keys, mode, split, self.all16(),
                self.rounds_apart(), self.in_order(), self.keep_colours.get(), cc_texts(self.shapes, mode),
                tuple(json.dumps(sh.get("strips")) for sh in self.shapes),  # strip channels are not in shape_key
                tuple(sorted(self.own_channels().items())), tuple(sorted(self.own_channels().fixed)),
                tuple(sorted((self.overlap_rule() or {}).items())),
                self.keeps_offrange())

    def own_channels(self):
        """{track id: channel} for your tracks and the loaded MIDI's tracks that shapes are drawn into."""
        out = Channels((t["id"], t["ch"]) for t in self.own_tracks)
        files = self.file_tracks()
        for n in self.file_into():
            out[FILE0 + n] = files[n]["ch"]
        out.fixed = frozenset(FILE0 + n for n, p in self.file_props.items() if p.get("ch") is not None)
        return out

    def file_tracks(self):
        """{n: {name, ch, port}} of the loaded MIDI's tracks, or the copy saved with the project while it isn't
        loaded."""
        lm = self.loaded
        if lm is None:
            return self.file_saved
        got = getattr(self, "_file_tracks", None)
        if got is None or got[0] is not lm:
            ports = port_numbers(lm) % PORTS
            got = self._file_tracks = (lm, {n: with_port({"name": t.name or "",
                                                          "ch": t.channel if t.channel is not None else 0}, int(ports[n]))
                                            for n, t in enumerate(lm.tracks)})
        props = self.file_props
        if not props:
            return got[1]
        # Track Properties' new name, channel and port
        out = {}
        for n, d in got[1].items():
            p = props.get(n) or {}
            d = {k: v if p.get(k) is None else p[k] for k, v in d.items()}
            out[n] = d if p.get("port") is None else with_port(d, p["port"])
        return out

    def with_file_tracks(self):
        """Your written tracks, preceded by the loaded MIDI's tracks shapes use; for writing without the file."""
        files = self.file_tracks()
        return [with_port({"id": FILE0 + n, "name": files[n]["name"], "ch": files[n]["ch"], "after": 0},
                          files[n].get("port", 0)) for n in self.file_into()] + list(self.own_written())

    def file_rows(self):
        """The loaded MIDI's track numbers in list order; none while it isn't loaded."""
        return file_order(self.loaded, self.file_order, self.file_gone, self.file_props)

    def waiting_rows(self):
        """MIDI track numbers shapes use while it isn't loaded: listed first, by name."""
        return self.file_into() if self.loaded is None else []

    def file_into(self):
        """The loaded MIDI's track numbers shapes use (into / into_rest), smallest first."""
        files = self.file_tracks()
        if not files:
            return []
        return sorted({v - FILE0 for sh in self.shapes for v in into_ids(sh) + list(sh.get("into_rest") or [])
                       if type(v) is int and v >= FILE0 and v - FILE0 in files})

    def own_written(self, as_mode=None):
        """Your tracks as the channels mode shows them: out of Multi channel, tracks only for other colours are left
        out; tracks kept for a colour gone are left out in every mode (user 2026-10-26). as_mode: another mode, not
        cached."""
        own, mode = self.own_tracks, as_mode or self.channel_mode.get()
        # cached with the list: lists are never edited in place
        had = getattr(self, "_own_auto", None)
        if had is None or had[0] is not own:
            had = self._own_auto = (own, any(t.get("auto") for t in own))
        if not had[1]:
            return own
        chans = self.own_channels()
        # a Domino paste counts as Multi channel, gap tracks too (user 2026-11-01)
        shown = {v for sh in self.shapes if colours_apart(sh, mode) for k in ("into", "into_gap")
                 for v in (sh.get(k) or []) if type(v) is int}
        if mode != "auto":
            shown |= {p[0] for p in (placed_on(sh, chans) for sh in self.shapes if not colours_apart(sh, mode)) if p}
        # cache key is what is shown, not a change counter (that missed shapes)
        key = (id(own), mode, frozenset(shown))
        got = getattr(self, "_own_written", None)
        if got is not None and got[0] == key:
            return got[1]
        out = [t for t in own if not t.get("auto") or t["id"] in shown]
        out = own if len(out) == len(own) else out
        if as_mode is None:
            self._own_written = (key, out)
        return out

    def fit_into(self, made):
        """Lays new or pasted shapes on the highlighted track, one colour per row. Multi channel only: in Single / As
        drawn just copies and Domino pastes (user 2026-10-26: you get what you see). True if tracks changed."""
        need, rendered, use10 = made[5], made[2], made[1]
        mode = self.channel_mode.get()
        if mode != "auto":  # copies and Domino pastes keep their rows in every mode
            need = {i: n for i, n in need.items()
                    if self.shapes[i].get("cols") or colours_apart(self.shapes[i], mode)}
            if not need:
                return False
        own, changed = list(self.own_tracks), False
        by_id = {t["id"]: t for t in own}
        files, rows = self._fit_rows(made, rendered, own)
        channel, at_end, shown_hidden, multi_hidden, apart_now = self._fit_tools(own, by_id, files, rows, use10, mode)
        known = Known(by_id, files)  # your tracks, the ones added below, and the loaded MIDI's
        for i, n in need.items():
            sh = self.shapes[i]
            apart_now[0] = mode != "auto" and colours_apart(sh, mode)
            hidden = multi_hidden if apart_now[0] else shown_hidden
            sh.pop("into_new", False)
            if self._fit_shape(sh, n, known, rows, hidden, channel, at_end, use10):
                changed = True
        if self._fit_finish(own):
            changed = True
        return changed

    def _fit_rows(self, made, rendered, own):
        """The track list's rows as ids; returns (files, rows)."""
        self.cut_emptied = made[6] if len(made) > 6 else frozenset()  # this answer's cut tracks (before least / filled)
        slots, filled = track_slots(rendered, self.pad_tracks(), self.least_tracks()), self.filled_slots(rendered)
        # row ids: automatic slot s as -1 - s, yours by id, MIDI track n as FILE0 + n
        files = self.file_tracks()
        rows = [(-1 - r if r >= 0 else FILE0 + key_track(-1 - r)) if type(r) is int else r["id"]
                for r in full_plan(self.file_rows(), slots, own, filled)]
        return files, rows

    def _fit_tools(self, own, by_id, files, rows, use10, mode):
        """Helpers for fit_into; returns (channel, at_end, shown_hidden, multi_hidden, apart_now)."""
        def channel(v):
            if v >= FILE0:
                return files[v - FILE0]["ch"] if v - FILE0 in files else 0
            return by_id[v]["ch"] if v >= 0 else slot_track_channel(-1 - v, use10)[1]

        lays = collections.defaultdict(set)  # channels each of your tracks already has laid on
        for sh in self.shapes:
            for v, c in zip(sh.get("into") or [], sh.get("into_ch") or []):
                if type(v) is int and c >= 0:
                    lays[v].add(c)

        def plays_on(v):
            """Every channel row v plays on; a loaded track without notes plays on none."""
            lm, n = self.loaded, v - FILE0
            if v >= FILE0 and lm is not None and n < len(lm.tracks):
                if not lm.tracks[n].notes:
                    return ()
                moved = lm.rechannel
                if (moved is not None and n < len(moved) and moved[n] >= 0) or (self.file_props or {}).get(
                        n, {}).get("ch") is not None:
                    return (channel(v),)
                return tuple(np.flatnonzero(lm.tracks[n].chn).tolist())
            return (channel(v),) + tuple(lays.get(v, ()))

        # hidden tracks are not rows to fill, but their own shape still gets them back
        shown_hidden = {t["id"] for t in own} - {t["id"] for t in self.own_written()}
        # Domino pastes fill the rows Multi channel shows
        multi_hidden = shown_hidden if mode == "auto" else (
            {t["id"] for t in own} - {t["id"] for t in self.own_written("auto")})
        apart_now = [False]

        def port(v):  # a new tinted track takes the port above it
            if v >= FILE0:
                return files[v - FILE0].get("port", 0) if v - FILE0 in files else 0
            return by_id[v].get("port", 0) if v >= 0 else 0

        taken = []  # shown rows per channel, counted when the first track is added

        def new_channel(laid, start):
            """Channel for a new tinted track's next colour: first free from start; later repeats reuse their channel
            (user 2026-10-31)."""
            if not taken:
                taken.append(collections.Counter(c for r in rows if r not in shown_hidden for c in plays_on(r)))
                taken.append(collections.Counter(c for r in rows if r in shown_hidden and r not in multi_hidden
                                                 for c in plays_on(r)))  # rows shown in Multi channel only
            counts, k, step = taken[0], len(laid), 16 if use10 else 15
            if k >= step:
                ch = channel(laid[k - step])
            else:
                ch = free_channel(start, counts + taken[1] if apart_now[0] else counts, use10)
                if ch is None:
                    ch = free_channel(start, collections.Counter(c for v in laid for c in plays_on(v)), use10)
                if ch is None:
                    ch = start
            counts[ch] += 1
            return ch

        def at_end(kind_own, laid, start):
            """Adds a track at the end of the rows for the next colour; returns its row id."""
            if kind_own:
                v = new_id(own, self.own_next)
                self.own_next = v + 1
                t = with_port({"id": v, "name": "", "ch": new_channel(laid, start), "after": -1, "auto": True},
                              port(rows[-1]) if rows else 0)
                own.append(t)
                by_id[v] = t
            elif rows and 0 <= rows[-1] < FILE0:  # ends with one of yours: an automatic track would sort above it, so a
            # hand one is added
                return at_end(True, laid, start)  # would be listed above yours, not at the end (user 2026-11-01)
            else:
                v = -1 - (max([-1 - r for r in rows if r < 0] + [-1]) + 1)
            rows.append(v)
            return v
        return channel, at_end, shown_hidden, multi_hidden, apart_now

    def _fit_shape(self, sh, n, known, rows, hidden, channel, at_end, use10):
        """Fits one shape that needs n colours' tracks; True if anything changed."""
        have, cols = placed_on(sh, known), sh.get("cols")
        if n <= 0 or not have or (len(have) >= n and not cols):
            if have and len(have) > max(n, 1):  # colours gone: their tracks kept aside in into_rest
                cut = max(n, 1)  # their channels too (rest_ch)
                chs, homes = own_chs(sh)
                rchs, rhomes = rest_ch(sh)
                sh["into_rest"] = have[cut:] + list(sh.get("into_rest") or [])
                put_rest_ch(sh, chs[cut:len(have)] + rchs, homes[cut:len(have)] + rhomes)
                sh["into"] = have[:cut]
                return True
            return False
        rest = list(sh.get("into_rest") or []) if not cols else []
        rchs, rhomes = rest_ch(sh) if not cols else ([], [])
        chs, homes = own_chs(sh)
        chs, homes = chs[:len(have)], homes[:len(have)]
        while len(have) < n and rest and (rest[0] < 0 or rest[0] in known) and rest[0] not in have:
            have.append(rest.pop(0))  # a colour back: on its old track, while that track exists
            chs.append(rchs.pop(0))  # and on the channel it had
            homes.append(rhomes.pop(0))
        if not cols:
            if rest and len(have) < n:  # its track is gone: the rest are laid as new ones
                rest, rchs, rhomes = [], [], []
            if rest:
                sh["into_rest"] = rest
            else:
                sh.pop("into_rest", None)
            put_rest_ch(sh, rchs, rhomes)
            if len(have) >= n:
                sh["into"] = have
                if any(c >= 0 for c in chs):
                    sh["into_ch"], sh["into_home"] = chs, homes
                return True
        if have[0] not in rows:
            return False
        anchor = rows.index(have[0])
        if cols:
            return self._fit_lay_cols(sh, have, chs, n, cols, rows, hidden, at_end, channel, use10)
        return self._fit_lay_down(sh, have, chs, n, rows, anchor, hidden, at_end, channel, use10)

    def _fit_lay_cols(self, sh, have, chs, n, cols, rows, hidden, at_end, channel, use10):
        """Lays a copy's columns (or a Domino paste's tracks) from the highlighted row; always True."""
        # gaps kept; an open folder's Ch rows count as rows, a shut one as its first channel (user 2026-10-29)
        lanes = [p for p in self.paste_lanes(rows) if p[0] not in hidden or p[0] in have]
        start = (have[0], chs[0] if chs and chs[0] >= 0 else -1)
        at = lanes.index(start) if start in lanes else next(
            (k for k, (v, _) in enumerate(lanes) if v == have[0]), 0)
        laid, lchs, made_here = [], [], []
        for k in range(n):
            r = at + cols[k] if k < len(cols) else at + (cols[-1] if cols else 0) + k - len(cols) + 1
            while r >= len(lanes):
                v = at_end(laid[0] >= 0 if laid else have[0] >= 0, laid or have[:1],
                           lanes[at][1] if lanes[at][1] >= 0 else channel(lanes[at][0]))
                made_here.append(v)
                lanes.append((v, -1))
            laid.append(lanes[r][0])
            lchs.append(lanes[r][1])
        sh["into"] = laid
        sh.pop("cols", None)
        sh.pop("into_rest", None)
        if any(c >= 0 for c in lchs):
            sh["into_ch"], sh["into_home"] = lchs, list(laid)
        else:
            sh.pop("into_ch", None)
            sh.pop("into_home", None)
        gap = [v for v in made_here if v >= 0 and v not in laid]
        if gap:
            sh["into_gap"] = sorted(set(sh.get("into_gap", [])) | set(gap))
        if any(v < 0 for v in laid):
            sh["slots10"] = bool(use10) and any(channel(v) == 9 for v in laid if v < 0)
        return True

    def _fit_lay_down(self, sh, have, chs, n, rows, anchor, hidden, at_end, channel, use10):
        """Lays more colours down the rows below the first; always True."""
        made_here = []
        first_ch = chs[0] if chs and chs[0] >= 0 else channel(have[0])  # a folder's Ch row keeps its channel
        while len(have) < n:  # colours gained later go down the rows too, whatever track is there (user 2026-10-31)
            if have and have[-1] not in rows:  # its last track isn't listed: stop
                break
            r = rows.index(have[-1]) + 1 if have else anchor
            while r < len(rows) and (rows[r] in have or rows[r] in hidden):  # skip its own and hidden tracks
                r += 1
            while r >= len(rows):
                made_here.append(at_end(have[0] >= 0 if have else rows[anchor] >= 0, have, first_ch))
            have.append(rows[r])
        sh["into"] = have
        if sh.pop("cols", None) is not None:  # laid from its columns: nothing kept aside
            sh.pop("into_rest", None)
        gap =[v for v in made_here if v >= 0 and v not in have]
        if gap:
            sh["into_gap"] = sorted(set(sh.get("into_gap", [])) | set(gap))
        if any(v < 0 for v in have):  # channel-10 rule kept for automatic tracks
            sh["slots10"] = bool(use10) and any(channel(v) == 9 for v in have if v < 0)
        return True

    def _fit_finish(self, own):
        """Ends fit_into: drops unused tinted tracks; True if own_tracks changed."""
        changed = False
        for sh in self.shapes:  # each colour's channel kept beside its track
            if "into_ch" in sh:
                sh.update(aligned_ch(sh))
        # a colour gone keeps its tinted track (hidden while empty), so it comes back on it
        used ={v for sh in self.shapes for key in ("into", "into_gap", "into_rest") for v in (sh.get(key) or [])
                if type(v) is int}
        kept = [t for t in own if not t.get("auto") or t["id"] in used]
        if kept != self.own_tracks:
            self.own_tracks = kept
            changed = True
        return changed

    def copy_columns(self, idx):
        """Ctrl+C's columns: {shape number: each colour's row, counted from the first copied row} (Domino paste, user
        2026-10-26)."""
        mode = self.channel_mode.get()
        if not len(self.rendered):
            return {}
        idx = [i for i in idx if colours_apart(self.shapes[i], mode)]
        tl, r = self.track_list, self.rendered
        own = self.own_channels()
        rows = {}
        # notes sorted by shape once: a search per shape was too slow
        by = np.argsort(r[:, 5], kind="stable")
        owners = r[by, 5]
        for i in idx:
            sh = self.shapes[i]
            a, b = np.searchsorted(owners, [i, i + 1])
            mine = r[by[a:b]]
            if not len(mine):
                continue
            if placed_on(sh, own):  # laid on tracks: its own list, one per colour
                ids = track_ids(np.array(self.laid_slots(sh), np.int64)).tolist()
            else:
                ids = track_ids(np.array(self.colour_slots(sh, mine), np.int64)).tolist()
            at_rows = [tl.row_of_id(v) for v in ids]
            if None not in at_rows:
                rows[i] = at_rows
        if not rows:
            return {}
        first = min(min(v) for v in rows.values())
        return {i: [v - first for v in got] for i, got in rows.items()}

    def colour_slots(self, sh, mine):
        """Track slot per colour of a shape not laid on tracks: where most of its notes are. Repeated colours are
        colours of their own. Notes shared by several colours' slots are shared out; a colour whose best slot another
        took goes to its next best if close."""
        return colour_slots_of(sh, mine, self.notes_tracks, self.rounds_apart())

    def into_target(self):
        """Highlighted track's entry id (-1 - slot if automatic, FILE0 + n for MIDI), or None."""
        tl = self.track_list
        s = tl.current
        if s is None:
            return None
        own = tl.own_track(s)
        if own is not None:
            return own["id"]
        if s < 0:
            n, lm = tl.file_part(s)[0], self.loaded
            whole = lm is None or n >= len(lm.mf.tracks) or lm.mf.tracks[n].whole
            return FILE0 + n if whole and n in self.file_tracks() else None
        return -1 - s if s < HAND else None

    def paste_lanes(self, rows):
        """Places a paste's columns count, as (entry, channel) pairs (user 2026-10-29)."""
        tl, out = self.track_list, []
        chans = tl.row_chans()
        # a track with parts counts once per part row
        split = {}
        tl.tracks()
        for s in (int(v) for v in tl._all):
            if s < 0 and tl.file_part(s)[1] is not None:
                split.setdefault(tl.file_part(s)[0], []).append(s)
        seen = {}
        for v in rows:
            lid = -1 - (v - FILE0) if v >= FILE0 else HAND + v if v >= 0 else -1 - v
            own_ch = False
            if v >= FILE0 and v - FILE0 in split:
                k = seen[v] = seen.get(v, -1) + 1
                lid, own_ch = split[v - FILE0][min(k, len(split[v - FILE0]) - 1)], True
            row = tl.row_of_id(lid)
            mine = chans[row] if row is not None and row < len(chans) else ()
            if len(mine) > 1 and lid in tl.open:
                out += [(v, int(c)) for c in mine]
            else:
                out.append((v, int(mine[0]) if len(mine) > 1 or (own_ch and mine) else -1))
        return out

    def first_ch(self, target):
        """A mixed track's first channel, or None: where a shape goes when its row is highlighted (user 2026-10-29)."""
        if target is None or target < 0:
            return None
        tl = self.track_list
        row = tl.row_of_id(-1 - (target - FILE0) if target >= FILE0 else HAND + target)
        chans = tl.row_chans()
        mine = chans[row] if row is not None and row < len(chans) else ()
        return int(mine[0]) if len(mine) > 1 else None

    def put_into_current(self, sh, relay=True):
        """Lays sh on the highlighted track (none if relay is False or nothing is highlighted). True if it can't go
        in."""
        target = self.into_target() if relay else None
        # a paste from another project or a shared line: not these tracks
        foreign = relay and sh.pop("into_from", None) != self.project_token
        sh.pop("into_from", None)
        if target is None:
            if foreign or not self.in_own_track(sh):
                for key in ("into", "cols", "into_gap", "into_rest", "slots10", "into_new"):
                    sh.pop(key, None)
            sh.pop("cols", None)
            return False
        sh.pop("into_gap", None)
        sh.pop("into_rest", None)
        keep_home(sh)
        if not can_go_in(sh):
            for key in ("into", "cols", "slots10", "into_new"):
                sh.pop(key, None)
            return True
        sh["into"] = [target]
        sh["into_new"] = True  # colours go down the rows (fit_into)
        tl = self.track_list
        ch = tl.shown_ch()  # a folder's "Ch n" row: that channel
        if ch is None and tl.current is not None and tl.current < 0 and tl.file_part(tl.current)[1] is not None:
            ch = tl.part_channel(tl.current)  # a loaded track's part: its channel
        if ch is None:  # a mixed track's row: its first channel, open or shut (user 2026-10-29)
            ch = self.first_ch(target)
        if ch is not None and target >= 0:
            sh["into_ch"], sh["into_home"] = [ch], [target]
        return False

    def laid_slots(self, sh):
        """The colour slots of a shape laid on tracks, in order, as the notes have them now."""
        own = self.own_channels()
        return laid_slots_of(sh, placed_on(sh, own), own, self.picture_use10)

    def in_own_track(self, sh):
        """True if the shape is laid on tracks."""
        return bool(placed_on(sh, self.own_channels()))

    def cc_busy(self, mode, shapes=None):
        """cc_busy for these shapes (default: the project's own)."""
        return cc_busy(self.shapes if shapes is None else shapes, self.ppq, mode)

    def notes_shapes(self, edited=None):
        """The shapes the notes are made from; hidden Domino shapes stand in as HIDDEN_STANDIN: without them Single
        channel's overlay cuts notes Send doesn't (user 2026-12-07)."""
        shown = self.edit_shapes() if edited is None else edited
        if self.companion is None or all(sh.get("domino_send") for sh in shown):
            return shown
        return [sh if sh.get("domino_send") else HIDDEN_STANDIN for sh in shown]

    def thread_shapes(self, key):
        """A background job's own copy of the shapes for key."""
        wholes = {}  # keeps cut pieces' wholes: from_key would fail on them
        for sh in self.notes_shapes():
            cut = sh.get("cut")
            if isinstance(cut, dict) and isinstance(cut.get("whole"), dict):
                wholes[id(cut["whole"])] = cut["whole"]
        keep_wholes(list(wholes.values()))
        shapes = [from_key(s) for s in key[0]]
        for sh, st in zip(shapes, key[10]):
            if st != "null":  # channel per strip: not in shape_key
                sh["strips"] = json.loads(st)
        for sh in shapes:
            if "cut" in sh and moved_by(as_made(sh)) is None:
                completed(sh)
        return shapes

    @staticmethod
    def thread_job(key, **more):
        """The job's dict: own = its new notes, the rest as App.notes_tracks."""
        return dict({"key": key, "done": False, "got": None, "own": {}, "stop": False, "used": [], "top": [],
                     "depth": 0, "asked": [], "deps": {}}, **more)

    def thread_maker(self, job, key):
        """notes_tracks for a background job: reads the remembered notes, keeps its new ones in job["own"], stops at the
        next shape once job["stop"]."""
        known = self._notes_cache
        key_took = self._key_took
        voiced, wide = self.channel_mode.get() == "auto", self.all16()
        heard = (self.channel_mode.get(), self.heard_rule(), self.keeps_offrange())

        def notes_tracks(sh, keys=None, edges=True):
            if job["stop"]:
                raise Stopped
            own, started = sh, time.perf_counter()
            if not voiced:  # as App.notes_tracks, Recolour left out too
                sh = recolour_alone(one_voice(sh))
            elif "recolour" in sh:
                sh = with_most(sh, wide)
            if "notes" in sh or "cut" in sh:
                sh = as_heard(sh, *heard)
            keys = key[2] if keys is None else keys
            k = (shape_key(sh), key[1], keys)
            if not edges and keys == key[2] and past_edges(sh, keys, key[1]) is not None:
                k += ("whole",)  # the notes before a page are never cut
            if job["asked"]:
                job["asked"][-1].add(k)
            got = known.get(k) or job["own"].get(k)
            if got is None:
                top = not job["depth"]
                job["depth"] += 1
                job["asked"].append(set())
                try:
                    # past the edges: made whole, then cut (engine.edge_made)
                    got = edge_made(sh, key[1], keys, notes_tracks) if edges and keys == key[2] else None
                    if got is None:
                        got = fx_notes(sh, key[1], keys, lambda s: notes_tracks(s, keys, False))
                finally:
                    job["depth"] -= 1
                    deps = job["asked"].pop()
                job["deps"][k] = deps
                got = shared_arrays(got, job["own"])
                job["own"][k] = got
                if top:  # how long the shape took; notes_made hands it to the real shape
                    job.setdefault("took", {})[id(own)] = job.setdefault("key_took", {})[k] = \
                        time.perf_counter() - started
            elif not job["depth"] and k in key_took:  # remembered notes: the time they took before
                job.setdefault("took", {})[id(own)] = key_took[k]
            job["used"].append(k)
            if not job["depth"]:
                job["top"].append(k)
            return got
        return notes_tracks

    def _make_coming(self, show, follow=False):
        """follow: show these even if the shapes have moved on since."""
        self.stale_ok += 1  # what it reads of the notes on screen: as they are, never waited for
        try:
            self._start_coming(show, follow)
        finally:
            self.stale_ok -= 1

    def _start_coming(self, show, follow):
        self._late_notes = None
        show = show or not (self.roll.drag or self.scrubbing)  # no drag: nothing to wait for
        job, key = self._coming, self.notes_key()
        if job and job["key"] == key and (job["got"] is not None or not job["done"]):
            if not job["done"]:
                job["show"] = job["show"] or show
            elif show:
                self.shapes_changed(now=True)
            return
        if job:  # another spot's: stopped at its next shape
            job["stop"] = True
        shapes = self.thread_shapes(key)
        job = self._coming = self.thread_job(key, show=show, follow=follow, stash={})
        # stash: all_notes' own, for lay_again
        real = self.notes_shapes()
        job["real"] = {id(c): r for c, r in zip(shapes, real)} if len(real) == len(shapes) else {}
        sels, fast, rule = frozenset(self.sels), speed.loops(), stack_rule(self)
        notes_tracks = self.thread_maker(job, key)

        def work():
            started = time.perf_counter()
            try:
                busy = None if key[9] is None else cc_busy(  # done in the thread: slow for a long Arpeggio
                    [json.loads(t) if t else {} for t in key[9][1]], key[1], key[4])
                own = Channels(key[11])  # as own_channels: loaded tracks get a channel too
                own.fixed = frozenset(key[12])
                with stoppable(job):  # a newer job stops this one mid-shape too
                    got = all_notes(shapes, *key[1:6], notes_tracks, rounds=key[6], order=key[7], keep=key[8],
                                    busy=busy, own=own, overlaps=dict(key[13]) or None, stash=job["stash"],
                                    kept=key[14])
                # time of the notes only, not the orders below
                job["time"] = time.perf_counter() - started
                if job["stop"]:
                    raise Stopped
                # the piano roll's drawing orders (roll_draw)
                rendered, order = got[2], None
                start = np.argsort(np.ascontiguousarray(rendered[:, 0]), kind="stable")
                if fast:
                    pics = np.array([picture_like(sh) for sh in shapes], bool)
                    order = ((sels, pics.tobytes(), len(pics), bool(got[1]), None, rule),
                             painting_order(fast, rendered, start, sels, pics, key[2], got[1], None, rule))
                job["drawn"] = (start, order)
                job["pairs"] = note_pairs(rendered)  # the counts once taken in (App.slot_pairs)
                job["got"] = got
            except (Exception, MakingStopped):  # also MemoryError: made again the normal way, which reports it
                job["got"] = None
            job["done"] = True
        job["thread"] = threading.Thread(target=work, daemon=True, name="notes")
        job["thread"].start()
        self.after(15, self._coming_check, job)

    def _coming_check(self, job):
        if job is not self._coming:  # made the normal way meanwhile
            return
        if not job["done"]:
            self.after(15, self._coming_check, job)
            return
        if self._bg_notes:  # after an edit: taken in, or made again if it changed since
            self.stale_ok += 1  # notes_key reads the notes on screen as they are
            try:
                changed = job["got"] is not None and self.notes_key() != job["key"]
            finally:
                self.stale_ok -= 1
            if changed:
                self._make_coming(True)
            else:
                self.finish_notes()
            return
        held = self.roll.drag or self.scrubbing
        if not self.notes_late or not (job["show"] or not held):
            return
        if job["got"] is None:  # failed: made the normal way (reports it); held: done at let go
            if not held:
                self.shapes_changed(now=True)
        elif self.notes_key() == job["key"]:
            self.shapes_changed(now=True)
        elif job["follow"] and held:  # the centre moved on: show these, make the new spot's
            self.shapes_changed(now="follow")
            self.notes_late = True
            self._make_coming(True, True)

    def notes_for(self, shapes, sels):
        """Notes for shapes not on screen (Fold tracks preview), made in the background; returns the job. Taken in by
        shapes_changed(now=True) on these same shapes; never shown by itself."""
        old = self._coming
        if old:  # another spot's: stopped
            old["stop"] = True
        self._coming = None
        keep = self.shapes, self.sels
        self.shapes, self.sels = shapes, set(sels)  # read during this call only
        try:
            self._make_coming(False)
        finally:
            self.shapes, self.sels = keep
        return self._coming

    def notes_made(self, any_spot=False):
        """The background notes for the shapes as they are now (waited for), else None. any_spot: also a finished job's
        notes if the shapes changed."""
        job, self._coming = self._coming, None
        if job is None or job["key"] != self.notes_key() and not (any_spot and job["done"]):
            if job:  # another spot's: stopped, so it doesn't slow these down
                job["stop"] = True
            return None
        job["thread"].join()
        if job["got"] is None:
            return None
        cache = self._notes_cache
        for k, v in job["own"].items():  # equal remembered notes: kept once
            job["own"][k] = shared_arrays(v, cache)  # sharing saves ~60 MB at 2 M notes
        cache.update(job["own"])
        for k in job["used"]:  # kept by forget_old_notes
            self._notes_used[k] = self.shapes_gen
        self._notes_top.update(job["top"])
        self._notes_deps.update(job["deps"])
        self.trim_notes()
        if job["own"]:
            self._notes_time = job["time"]
        self._make_time = job["time"]
        self.roll.ready_order(job["got"][2], *job["drawn"])
        self._pairs = (weakref.ref(job["got"][2]), *job["pairs"])
        for c, took in job.get("took", {}).items():
            sh = job["real"].get(c)
            if sh is not None:
                self._shape_took[id(sh)] = took
                self.note_bent_timed(sh)
        self._key_took.update(job.get("key_took", {}))
        self._job_stash = job["stash"]
        return job["got"]

    def catch_up_notes(self, late=True):
        """Makes the notes left for later during a drag: now, or in the background when late."""
        if self._bg_notes:
            if not late:
                self.finish_notes()
            return
        if self._late_notes or self.notes_late:
            self.shapes_changed(now="late" if late else True)

    def late_ok(self):
        """True if the notes can be made in the background (the last making was slow); the notes on screen can stay
        meanwhile."""
        if self._merges_owed or self._make_time + self._mask_time <= LATE_S and not self.slow_shape_owed() and \
                not self.combine_big() and not self.bend_untimed():
            return False
        return self.keep_shown()

    def keep_shown(self):
        """Keeps the notes on screen while new ones are made; False with Draw on Domino or Fold tracks."""
        if self.companion is not None or getattr(self, "fold_window", None) or self._merges_owed:
            return False
        made = self._made_shapes
        if len(self.shapes) >= len(made) and all(a is b for a, b in zip(self.shapes, made)):
            return True
        self.renumber_shown()
        return True

    def combine_big(self):
        """True if the shapes' remembered notes add up to over COMBINE_BIG (slow to combine). Not counted past
        COMBINE_SHAPES shapes."""
        made = self._made_shapes
        if len(self.shapes) > COMBINE_SHAPES or len(self.shapes) == len(made) and all(
                a is b for a, b in zip(self.shapes, made)):  # an edit in place: slow_shape_owed covers it
            return False  # only a changed list (undo, paste) can jump this far
        n, cache = 0, self._notes_cache
        for sh in self.shapes:
            got = cache.get(self.notes_cache_key(sh)[2])
            if got is not None:
                n += len(got[0])
                if n > COMBINE_BIG:
                    return True
        return False

    def note_bent_timed(self, sh):
        """Remembers whether the shape's timed notes were bent (a Shape step)."""
        from notes.shape_bend import has_shape
        if has_shape(sh.get("recolour")):
            self._bent_timed.add(id(sh))
        else:
            self._bent_timed.discard(id(sh))

    def bend_untimed(self):
        """True if a bent shape never timed bent has BEND_GUESS_NOTES or more notes on the roll: its first bent making
        is slow."""
        drawn = self.__dict__.get("_notes_drawn")  # notes on screen now
        if drawn is None or not len(drawn):
            return False
        from notes.shape_bend import can_bend, has_shape
        timed = self._bent_timed
        if len(timed) > 2 * len(self.shapes) + 16:
            ids = {id(sh) for sh in self.shapes}
            timed &= ids
        for i, sh in enumerate(self.shapes):
            if id(sh) in timed or not can_bend(sh) or not has_shape(sh.get("recolour")):
                continue
            if self.notes_cache_key(sh)[2] in self._notes_cache:
                continue
            if np.count_nonzero(drawn[:, 5] == i) >= BEND_GUESS_NOTES:
                return True
        return False

    def slow_shape_owed(self):
        """True if a shape's notes took over LATE_S last time and aren't remembered now."""
        took = self._shape_took
        if len(took) > 2 * len(self.shapes) + 16:
            ids = {id(sh) for sh in self.shapes}
            self._shape_took = took = {k: v for k, v in took.items() if k in ids}
        for sh in self.shapes:
            if took.get(id(sh), 0.0) > LATE_S and self.notes_cache_key(sh)[2] not in self._notes_cache:
                return True
        return False

    def renumber_shown(self):
        """Renumbers the notes on screen to the new shape list: same object, else same settings (undo / redo make new
        objects); deleted shapes' notes are dropped."""
        made, shapes = self._made_shapes, self.shapes
        where = {id(sh): j for j, sh in enumerate(shapes)}
        m = np.full(len(made), -1, np.int64)
        left = []
        for i, sh in enumerate(made):
            j = where.pop(id(sh), None)
            if j is None:
                left.append(i)
            else:
                m[i] = j
        if left and where:
            by_key = {}
            for j in sorted(where.values()):
                by_key.setdefault(shape_key(shapes[j]), []).append(j)
            for i in left:
                js = by_key.get(shape_key(made[i]))
                if js:
                    m[i] = js.pop(0)
        self.stale_ok += 1
        try:
            self._renumber(m)
        finally:
            self.stale_ok -= 1
        self._made_shapes = list(shapes)

    def _renumber(self, m):
        shapes, done = self.shapes, {}
        old = self.rendered

        def moved(arr):
            if not isinstance(arr, np.ndarray) or arr.ndim != 2 or arr.shape[1] < 6 or not len(arr):
                return arr
            got = done.get(id(arr))
            if got is None:
                o = arr[:, 5].astype(np.int64)
                ok = (o >= 0) & (o < len(m))
                to = np.full(len(o), -1, np.int64)
                to[ok] = m[o[ok]]
                keep = to >= 0
                if keep.all() and np.array_equal(to, o):
                    got = arr
                else:
                    got = arr[keep]
                    got[:, 5] = to[keep]
                done[id(arr)] = got
                done[("keep", id(arr))] = keep
            return got

        drawn_all = self.drawn_all
        for name in ("rendered", "drawn", "drawn_all", "pattern"):
            setattr(self, name, moved(getattr(self, name)))
        kept = done.get(("keep", id(drawn_all)))
        slots = self.drawn_slots
        if kept is not None and len(slots) == len(kept) and not kept.all():
            self.drawn_slots = slots[kept]  # each note left keeps its track
        for name in ("off_all", "off_masked"):
            if getattr(self, name, None) is not None:
                setattr(self, name, moved(getattr(self, name)))
        new = self.rendered
        back = {int(j): i for i, j in enumerate(m.tolist()) if j >= 0}  # new shape -> old
        counts = [0] * len(shapes)
        for i, c in enumerate(self.note_counts):
            if i < len(m) and m[i] >= 0:
                counts[m[i]] = c
        self.note_counts = counts
        self.mask_covered = {int(m[i]) for i in self.mask_covered if 0 <= i < len(m) and m[i] >= 0}
        wanted = self.colours_wanted
        self.colours_wanted = [wanted[back[j]] if j in back and back[j] < len(wanted) else 0
                               for j in range(len(shapes))]
        pts = self.rendered_pts
        self.rendered_pts = [pts[back[j]] if j in back and back[j] < len(pts) else list(shapes[j]["pts"][0])
                             for j in range(len(shapes))]
        boxes = self.rendered_boxes
        self.rendered_boxes = [boxes[back[j]] if j in back and back[j] < len(boxes) else pts_box(shapes[j])
                               for j in range(len(shapes))]
        frames = self.rendered_frames
        self.rendered_frames = [frames[back[j]] if j in back and back[j] < len(frames) else
                                [list(p) for p in shapes[j].get("pts") or ()] for j in range(len(shapes))]
        self.picture_owners_all = np.array([picture_like(sh) for sh in shapes], bool)
        self.picture_owners = self.picture_owners_all if self.behind_owner is None else np.append(
            self.picture_owners_all, False)
        pairs = self._pairs  # the old pairs renumbered: no pass over the notes
        if pairs is not None and pairs[0]() is old and new is not old:
            o = pairs[1]
            ok = (o >= 0) & (o < len(m))
            to = np.full(len(o), -1, np.int64)
            to[ok] = m[o[ok]]
            keep = to >= 0
            self._pairs = (weakref.ref(new), to[keep], pairs[2][keep])
        got = self.roll._start_order  # keeps the piano roll's start order
        keep = done.get(("keep", id(old)))
        if got is not None and got[0] is old and new is not old and keep is not None:
            start = got[1]
            at = np.cumsum(keep) - 1
            self.roll._start_order = (new, at[start[keep[start]]])
        self.track_view()  # the one-track view, for the new list
        if len(new):
            chans = np.bincount(self.slot_pairs()[0], minlength=len(shapes)).tolist()
        else:
            chans = [1] * len(shapes)
        self.fill_shape_list(counts, chans, most_colours(self.all16()), self.colours_used())
        self.sync_list_selection()

    def finish_notes(self):
        """Waits for background notes and takes them in; False if the "lots of notes" question was answered No."""
        said = None
        if self._counting:
            self._counting["thread"].join()
            said = self.count_done(self._counting)
        if self._grid_finish:  # a resize's snap goes on first (roll.grid_soon)
            self._grid_finish()
        if self._bg_notes:
            self._bg_notes = False
            self.shapes_changed(now=True)
        return said

    def shape_edited(self, moving=False):
        """The selected shape was changed with the mouse; moving: it was dragged."""
        self.sync_points()
        if self._rows["gliss"]:  # a Glissando's steps / keys follow its ends
            self.sync_gliss()
        self.shapes_changed(moving=moving)

    def add_shape(self, sh, name=None):
        if self.mask.get() and not is_mask(sh) and can_mask(sh):  # drawn with Mask on: a mask
            sh["mask"] = self.new_mask()
        if sh.get("kind") == "custom" and even_on(sh):  # drawn with Even steps on: stored even
            sh["pts"], sh["strokes"] = snapped_shape(sh, self.ppq)
        self.push_undo(name=name or tr("app.draw", shape_label=self.shape_label(sh)))
        left_out = self.put_into_current(sh)
        self.shapes.append(sh)
        stir = getattr(self, "stir_window", None)
        if stir and stir.drawing and not stir.drawing["pick"]:  # a Stir area being drawn takes this stroke
            stir.took(sh)
            if self.companion is not None:  # shown on Domino while drawn, never sent: Stir uses it up
                sh["domino_send"] = 1
        elif self.companion is not None:  # drawn on Domino: sent to Domino once finished
            self.companion.drawn(sh)  # also with the Stir window open
        self.select(len(self.shapes) - 1)
        self.shapes_changed()
        if left_out:
            self.status.config(text=tr("tracks.not_into"))
        if sh["kind"] == "curve":
            self.tips.show("curves_pen", wait=True)
        self.tips.show("undo", wait=True)

    def on_use_ch10(self):
        """Use channel 10 unticked: colours over 15 go down to 15 (an undo step; user: not kept when ticked again).
        Drawn colours stay."""
        if not self.use_ch10.get():
            most = most_colours(False)
            if self.over_15(self.shapes, clamp=False):
                self.push_undo(name=tr("app.use_ch10_off"))
                state, name, sel, hz = self.undo_stack[-1]
                self.undo_stack[-1] = (state, name, tuple(sel) + (CH10_OFF,), hz)  # mark for _restore
                self.over_15(self.shapes)
            if (self.defaults.get("cycle") or {}).get("n", 0) > most:
                self.defaults["cycle"] = dict(self.defaults["cycle"], n=most)
            self.over_15([self.custom_defaults])  # new shapes' defaults
        w = getattr(self, "trim_window", None)  # an open Trim window follows
        if w:
            w.show()
        self.on_channel_mode()

    def on_channel_mode(self):
        self.shapes_changed()
        self.sync_custom()
        self.sync_colours()
        self.show_colour_limit()
        if self.hz_window:
            self.hz_window.show_clash(self.hz_window.target())  # Multi channel only
        self.path_follow()
        if self.channel_mode.get() == "auto":
            self.tips.show("channels", wait=True)

    def on_pad_rounds(self):
        """"Keep empty tracks" changed: updates the title's *, autosave and the track list."""
        self.update_status()
        self.schedule_autosave()
        tl = getattr(self, "track_list", None)
        if tl is not None and tl.winfo_ismapped():
            tl._sheet = tl._all_sheet = None
            tl.request_redraw()

    def show_colour_limit(self):
        """Refreshes the open drawer and Image window's colour limit."""
        d, im = getattr(self, "drawer", None), self.image_window
        try:
            if d is not None and d.winfo_exists():
                d.draw_swatches()
                d.show_colours_count()
            if im is not None and im.winfo_exists():
                im.show_settings()
        except tk.TclError:
            pass

    def select(self, i, toggle=False):
        """Select shape i (None = none); toggle adds it to the selection or takes it out."""
        if not toggle:
            self.select_many([] if i is None else [i], i)
        elif i in self.sels:
            rest = self.sels - {i}
            self.select_many(rest, self.sel if self.sel in rest else max(rest, default=None))
        else:
            self.select_many(self.sels | {i}, i)

    def select_many(self, indices, primary):
        self.commit_typing()  # first: the typing belongs to the shapes picked until now
        self._hz_ok = None
        ty = self.roll.typing
        self.sels = set(indices)  # first: ending the typing refreshes the panel, which reads the selection
        self.sel = primary
        if ty and (ty["i"] not in self.sels if ty["i"] is not None else bool(self.sels)):
            self.roll.end_typing()
        self.parts = set()
        self.stroke = self.ripple_pick = None
        self._edit_key = self._scrub = None
        if self.colour_edit is not None and frozenset(self.sels) != self.colour_edit[1]:
            self.colour_edit_leave()
        self.sync_panel()
        self.roll.request_redraw()
        self.update_status()

    def set_parts(self, parts, main=None):
        """Highlight these lines / curves of the selected funnel; main = the one clicked (None keeps the last)."""
        if main is not None or not parts:
            self.part_main = main
        if set(parts) != self.parts:
            self.parts = set(parts)
            self.sync_funnel()
        self.roll.request_redraw()

    def set_stroke(self, k):
        """Pick stroke k of the selected custom shape (None = none)."""
        self.stroke = k
        self.sync_custom()
        self.sync_freehand()
        self.roll.request_redraw()

    def delete_picked(self):
        """Edit menu's Delete: the Tempo pane's picks if it was clicked last, else the selected shapes."""
        if getattr(self, "key_pane", None) is self.tempo_pane:
            return self.tempo_pane.delete_picked()
        self.delete_selected()

    def select_all(self):
        """Ctrl+A: every shape, or the Tempo pane's whole line if it was clicked last."""
        if getattr(self, "key_pane", None) is self.tempo_pane:
            return self.tempo_pane.select_all()
        shown = [i for i in range(len(self.shapes)) if i not in self.hidden_shapes]
        if shown:
            self.select_many(shown, self.sel if self.sel in shown else shown[-1])
            self.picked_all = frozenset(self.sels)  # a copy for Domino takes the tempo along (copied_whole)

    def on_list_select(self, _):
        rows = self.shape_rows()  # an Add between group is one row: all its shapes
        cur = set(self.listbox.curselection())
        shown = {r for r, row in enumerate(rows) if self.sels.intersection(row)}
        if cur != shown:
            added = cur - shown
            picked = {i for r in cur if r < len(rows) for i in rows[r]}
            primary = (rows[max(added)][0] if added else self.sel if self.sel in picked else
                       max(picked, default=None))
            self.select_many(picked, primary)

    def on_list_double(self, e):
        """Double-click a Shapes row: the piano roll jumps to that shape (user 2026-10-26)."""
        rows = self.shape_rows()
        r = self.listbox.nearest(e.y)
        if not 0 <= r < len(rows):
            return
        if self.tracks_shown():
            self.toggle_tracks()
        self.show_shapes(rows[r])

    def show_shapes(self, idxs):
        """Move the piano roll view (zoom kept) so these shapes show: centred, or start at the left / top key when they
        don't fit."""
        r = self.roll
        if r.sx is None or r.sy is None:
            return
        bs, ps = [], []
        for i in idxs:
            if i < len(self.shapes):
                for b, p in cached_path(self.shapes[i]):
                    bs.append(b)
                    ps.append(p)
        notes = self.rendered
        if len(notes):
            mine = notes[np.isin(notes[:, 5], list(idxs))]
            if len(mine):
                bs += [mine[:, 0].min() / self.ppq, mine[:, 1].max() / self.ppq]
                ps += [mine[:, 2].min(), mine[:, 2].max()]
        if not bs:
            return
        lo, hi, k0, k1 = float(min(bs)), float(max(bs)), float(min(ps)), float(max(ps))
        wide = (r.winfo_width() - r.kb_w) / r.sx
        tall = (r.winfo_height() - r.ruler_h) / r.sy
        r.view_t = (lo + hi - wide) / 2 if hi - lo <= wide * 0.9 else lo - wide * 0.05
        r.view_top = (k0 + k1 + tall) / 2 if k1 - k0 + 1 <= tall else k1 + 1
        r.clamp_view()
        r.request_redraw()

    def delete_selected(self, only=None, name=None):
        """Delete the selected shapes (or only these); the rest stay selected."""
        gone = set(self.sels if only is None else only)
        if not gone:
            return
        self.roll.end_typing()  # first: the panel refresh must still see the old shapes
        self.push_undo(name=name or tr("app.delete"))
        for i in sorted(gone, reverse=True):
            del self.shapes[i]
        rest = [i - sum(j < i for j in gone) for i in sorted(self.sels - gone)]
        self.select_many(rest, max(rest, default=None))
        self.shapes_changed()

    def delete_all(self):
        if not self.shapes:
            return
        if not messagebox.askyesno(tr("app.spiderweb_2"), trn("app.are_you_sure_you_want_to", len(self.shapes), n=len(self.shapes)),
                                   icon="warning", parent=self):
            return
        self.roll.cancel_draft()  # first: the panel refresh must still see the old shapes
        self.push_undo(name=tr("app.delete_all"))
        self.shapes.clear()
        self.select(None)
        self.shapes_changed()

    def colour_window_open(self):
        """True while the Stir, Warp or Liquify window is open (their kept quick work stays then)."""
        return bool(self.stir_window or self.warp_window or self.liquify_window)

    def colour_window_closed(self):
        """Stir / Warp / Liquify window closed: with none open, their kept quick work goes to save memory (user
        2026-11-10)."""
        if not self.colour_window_open():
            from notes.recolour import forget_kept
            forget_kept()

    def new_project(self):
        """Project → New: a new MIDI. Shapes, tempo and undo steps go (user 2026-10-25); BPM back to 120 and 4/4; asks
        first. PPQ, keys, output file, channels and Domino start come from Settings → New projects (user 2026-11-18)."""
        from notes.recolour import forget_kept
        forget_kept()
        from notes.hzbass import forget_grids
        forget_grids()
        boxes =(self.pvar["bpm"].get(), self.project_file)
        try:
            usual = calc(boxes[0]) == 120
        except ValueError:
            usual = False
        plain = not any(self.tempo.get(k) for k in ("points", "catch", "keysigs")) and sigs_of(self.tempo) == [DEFAULT_SIG]
        plain = plain and not self.own_tracks and self.start_track
        if not self.shapes and plain and usual and not boxes[1] and self.loaded is None and self.midi_link is None:
            # nothing to lose: no question; new-project settings and Fit view still apply (user 2026-11-18); undo steps
            # stay
            self.use_new_defaults()
            if new_project_settings.fit_view():
                self.roll.fit_view()
            return
        ask = tr("app.new_ask") + ("\n\n" + tr("load.new_closes") if self.midi_link is not None else "")
        if self.saved_key() == self._saved_shapes or not self.shapes and plain:
            if not messagebox.askyesno(tr("app.spiderweb_2"), ask, icon="warning", parent=self):
                return
        else:  # unsaved work: one question, save first?
            answer = messagebox.askyesnocancel(tr("app.spiderweb_2"), ask + "\n\n" + tr("app.new_save_first"),
                                               icon="warning", default="yes", parent=self)
            if answer is None or answer and not self.save_project():
                return
        had_midi = self.loaded is not None
        if self.midi_link is not None:
            self.midi_link = None
            self.drop_finding()
            self.stop_loaded()
            self.drop_read_ahead()
            self.loaded = None
            self.roll.forget_loaded()
        self.roll.cancel_draft()  # first: the panel refresh must still see the old shapes
        self.roll.drop_lasso()  # a waiting lasso would cut the new one
        self.stop_play()
        self.undo_stack.clear()  # nothing of the old project comes back (like Open)
        self.roll.warp_drop_pick()
        self.redo_stack.clear()
        self._redo_kept = self._trimmed = None
        self._saved_shapes = self._saved_mark = None
        self.set_playhead(0.0)
        if hasattr(self, "track_list"):  # its mutes and picks belong to the old song
            self.track_list.forget()
        self.shapes.clear()
        self.forget_pool()
        self.project_file = None
        self.save_name = None
        self.written_files.clear()  # another project: exporting over the old MIDI asks again
        self._project_gen = getattr(self, "_project_gen", 0) + 1  # a save still being written leaves it be
        self.tempo = empty_tempo()
        self.own_tracks, self.own_next = [], 0
        self.start_track = True  # one empty Track 1, nothing highlighted (user 2026-10-26)
        self.deleted, self.file_order, self.file_saved, self.midi_missing = [], None, {}, False
        self.file_gone, self.file_props, self.loaded_map = [], {}, []
        from window.rebar_edit import EMPTY as NO_REBAR
        self.rebar = NO_REBAR
        self.project_token = os.urandom(8).hex()  # copies from before New are not laid on these tracks
        self.tempo_pane.forget()
        self.roll.box_kept = None
        self.roll.view_t = 0.0  # back to bar 1, zoom kept (user)
        self.select(None)
        self.use_new_defaults()  # from Settings → New projects (user 2026-11-18), not the open project's
        self.pvar["bpm"].set("120")  # remakes what hangs on it (on_project_change)
        self.tempo_changed()
        self.shapes_changed()
        if new_project_settings.fit_view():  # after the old notes go (Fit view on New)
            self.roll.fit_view()
        self.sync_ppq_lock()  # PPQ can be changed again: no MIDI loaded
        self.sync_history()
        self.sync_window_title()
        self.free_closed_project(had_midi)

    def free_closed_project(self, had_midi):
        """Project swapped (New, Open, Load MIDI): frees the kept graphics devices and the Rendered ahead pieces; with
        had_midi, runs Python's clean-up after the window settles (user 2026-11-29: 1.5 GB stayed after New). Soundfonts
        stay loaded (user)."""
        from files import kestrel
        if hasattr(self, "ahead_play"):  # Rendered ahead stops first (its parts hold ~130 MB)
            self.ahead_play.drop()
        kestrel.merlin_let_go()
        if had_midi:
            def collect():
                import gc
                gc.collect()
            self.after_idle(collect)

    def duplicate(self):
        if not self.sels:
            return
        shift = max(self.snap_beats(), 1 / self.ppq) if self.snap_beats() else 1.0  # a step under a tick: copy on top
        self.add_copies([self.without_cc(dict(self.shapes[i])) for i in sorted(self.sels)], shift,
                        tr("app.duplicate"), relay=False)

    def time_picked(self):
        """Picked by a ruler band? Then copies keep their CC events; a click or Select box copies notes only (user
        2026-10-29)."""
        kept = getattr(self.roll, "box_kept", None)
        areas = kept[0] if kept else []
        return bool(areas) and all(box_kind(a) == "ruler" for a in areas)

    def without_cc(self, sh):
        """sh without its CC events unless the shapes were picked by time"""
        if "cc" in sh and not self.time_picked():
            sh.pop("cc", None)
        return sh

    def add_copies(self, shapes, shift, name=tr("app.paste"), relay=True):
        """Add copies of shapes shift beats later and select them; returns how many had 16 colours cut to 15. relay:
        laid from the highlighted track (False: where they are)."""
        self.push_undo(name=name)
        first = len(self.shapes)
        left_out = 0
        # whole ticks only: a part of a tick rounds the notes' edges, so a copy made other notes
        shift = round(shift * self.ppq) / self.ppq
        for sh in shapes:
            new = copy.deepcopy(sh)
            new["pts"] = [[b + shift, p] for b, p in new["pts"]]
            # laid by columns from the highlighted track, like Domino's paste; none highlighted: stays where it is
            left_out += self.put_into_current(new, relay)
            self.shapes.append(new)
        fresh_marks(self.shapes[first:])
        between_copied(self.shapes, first)  # a whole Add between group becomes a new group; parts of one: plain shapes
        clamped = 0 if self.all16() else len(self.over_15(self.shapes[first:]))
        cut = self.fit_pasted_pictures(first)  # pictures follow the project's one channel-10 setting
        self.select_many(range(first, len(self.shapes)), len(self.shapes) - 1)
        self.shapes_changed()
        said = [trn("app.pasted_15", clamped, n=clamped)] if clamped else []
        said += [trn("app.pasted_picture_15", cut, n=cut)] if cut else []
        said += [tr("tracks.not_into")] if left_out else []
        if said:
            self.status.config(text="  ".join(said))
        return clamped

    def over_15(self, shapes, clamp=True):
        """The shapes whose Colours / Add between go over 15 channels, brought down to 15 (clamp); merged parts count
        too."""
        most = most_colours(False)
        found = []
        for sh in shapes:
            over = []
            for t in [sh] + merge_parts(sh):
                if (t.get("cycle") or {}).get("n", 0) > most:
                    over.append((t["cycle"], "n"))
                b = (t.get("between") or {}).get("set")
                if b and b.get("colours", 0) > most:
                    over.append((b, "colours"))
                # also Nested / Tiles / Ripples fills, shelved ones too
                for c in [t.get(k) for k in CENTRE_KEYS] + list((t.get("patterns_kept") or {}).values()):
                    if isinstance(c, dict) and c.get("colours", 0) > most:
                        over.append((c, "colours"))
                for st in t.get("fx") or ():  # Trim's Wrapped slice pages: their colours, and the 16 they go round
                    c = st.get("cfg") if st.get("tool") == "trim" else None
                    if isinstance(c, dict) and c.get("mode") == "wrap":
                        over += [(c, k) for k in ("colours", "most") if c.get(k, 0) > most]
            if over:
                found.append(sh)
            if clamp:
                for c, k in over:
                    c[k] = most
        return found

    def glue_selected(self):
        """Right-click → Glue notes: touching notes on a key become one, inside the kept Select boxes if any, else all
        their notes. The shapes remember it."""
        if not self.note_tool_sels():
            return
        areas = self.roll.kept_box()
        shapes = [self.shapes[i] for i in sorted(self.note_tool_sels())]
        before = sum(len(self.notes_of(sh)) for sh in shapes)
        self.push_undo(name=tr("app.glue"))
        for sh in shapes:
            was = copy.deepcopy(sh.get("glue"))
            if not areas:
                sh["glue"] = True
            else:
                box = glue_box(np.concatenate(cached_arrays(sh)))
                for area in areas:
                    shares = glue_shares(area, box)
                    if shares:  # this box's first pass: on what earlier glue left
                        sh["glue"] = glue_added(sh.get("glue"), shares, sh.get("glue") == was)
            # this glue goes after the Fx pages there now, as the last step; earlier glue keeps its place
            fx = glue_after(sh.get("fx"), sh.get("glue"), was, not areas)
            if was is True and fx == sh.get("fx"):  # a box on a shape glued all over, at the same place: nothing to add
                sh["glue"] = True
            if fx:
                sh["fx"] = fx
            else:
                sh.pop("fx", None)
        self.shapes_changed()

        def said():  # counted once the notes exist (background for big projects)
            after = sum(len(self.notes_of(sh)) for sh in shapes)
            self.status.config(text=tr("app.glued", notes=trn("n.notes", before, n=before), after=after))
        self.after_notes(said)

    def unglue_selected(self):
        """Right-click → Remove glue: the selected shapes' notes as they were before any glue."""
        shapes = [self.shapes[i] for i in sorted(self.sels) if self.shapes[i].get("glue")]
        if not shapes:
            return
        self.push_undo(name=tr("app.remove_glue"))
        for sh in shapes:
            del sh["glue"]
            tidy_glue(sh)
        self.shapes_changed()

    def picked(self):
        """(shape, stroke number) of the picked stroke of the selected custom shape, or None."""
        sh = self.selected()
        k = self.roll.picked_stroke(sh) if len(self.sels) == 1 else None
        return None if k is None else (sh, k)

    def gate_flip_state(self):
        """(shapes it switches, on: ticked, why: None or why it's greyed) for Gate aware flip; None when no selected
        shape takes it."""
        sel = [self.shapes[i] for i in sorted(self.sels) if i < len(self.shapes) and gate_offered(self.shapes[i])]
        if not sel:
            return None
        on = [sh for sh in sel if all_flipped(sh)]
        if on:  # switching off always works, even where it does nothing now
            return on, True, None
        kept = [sh for sh in sel if sh.get("gate_flip")]
        if kept:  # flipped, then Fill / Empty picked: does nothing now, still switchable off
            return kept, True, None
        shapes = [sh for sh in sel if not sh.get("gate_flip")]
        why = [gate_why_not(sh, *self.notes_tracks(sh)) for sh in shapes]
        ok = [sh for sh, w in zip(shapes, why) if w is None]
        if ok:
            return ok, False, None
        return [], False, next((w for w in ("one_gate", "no_gates") if w in why), "no_gates")

    def gate_flip(self):
        """Right-click Gate aware flip: the selected shapes' gates laid from the other side, or back; velocities turn
        with it."""
        got = self.gate_flip_state()
        if not got or not got[0]:
            return
        shapes, on, _ = got
        self.push_undo(name=tr("app.gate_flip"))
        for sh in shapes:
            if on:
                del sh["gate_flip"]
            else:
                sh["gate_flip"] = True
            turn_velocities(sh)
        self.sync_panel()
        self.shapes_changed()
        if not on:
            self.tips.show("gate_flip", wait=True)  # first time: show what it does

    def shape_label(self, sh, named=True):
        """A shape's name in lists / messages: its own name first (named=False: never)."""
        label = self.plain_label(sh)
        label = tr("mask.label", label=label) if is_mask(sh) else label
        return with_own_name(sh, label) if named else label

    def plain_label(self, sh):
        made = sh.get("made") if "notes" in sh else None  # named by what it is, the same in every language
        if made == "mask":
            return tr("mask.applied")
        if made == "leftovers":
            return tr("join_split.merge_leftovers")
        if made in ("path", "plain"):
            return sh.get("name") or "?"
        if ("picture" in sh or sh.get("merge") or sh.get("unmerge") or  # the picture's file name (user); merged notes
        # keep their name
                "notes" in sh and sh.get("name") in (tr("join_split.merge_leftovers"),  # plain notes with these names
                # (user)
                                                     tr("mask.applied"))):  # older saves, before the made key existed
            return sh.get("name") or "?"
        if sh.get("extract"):  # named by its bars, not Pasted notes (user 2026-10-26)
            from notes.loaded import extract_groups
            boxes = [b for g in extract_groups(sh["extract"]) for b in g["boxes"]]
            if boxes:
                sigs, ppq = sigs_of(self.tempo), self.ppq
                a = where(sigs, min(b[0] for b in boxes) / ppq)[0] + 1
                z = where(sigs, max(min(b[0] for b in boxes), max(b[1] for b in boxes) - 1) / ppq)[0] + 1
                return tr("app.extracted_bar", bar=a) if a == z else tr("app.extracted_bars", first=a, last=z)
        if "notes" in sh:
            return tr("app.pasted_notes")
        if sh.get("text"):
            return tr("app.text_2", value=sh.get('name') or '?')
        if is_joined(sh):
            pieces = len(sh.get("gaps", [])) + 1
            return (tr("app.joined_pieces", curve=KINDS['curve'], pieces=pieces) if pieces > 1 else
                    tr("app.joined", curve=KINDS['curve']))
        return tr("app.custom", value=sh.get('name') or '?') if sh["kind"] == "custom" else KINDS[sh["kind"]]

    def note_count(self, sh, ppq=None):
        """Notes a shape makes, counted quickly (no making for spam shapes); ppq: another than the project's."""
        ppq = ppq or self.ppq
        n = (None if sh.get("merge") else  # merged: made again from its parts (merge.py)
             custom_note_count(sh, ppq) if sh["kind"] == "custom" else
             funnel_note_count(sh, ppq) if sh["kind"] == "funnel" else None)
        if n is None and sh.get("by_snap") and sh["kind"] in LINE_KINDS:
            # by-snap lines: own notes + one per step, never made just to count (1-tick steps run to millions)
            plain = {k: v for k, v in sh.items() if k not in ("by_snap", "by_snap_name", "by_snap_end")}
            ts = np.concatenate(cached_arrays(sh))[:, 0] * ppq
            return len(self.notes_of(plain)) + int((ts.max() - ts.min()) / max(1.0, sh["by_snap"] * ppq)) + 2
        return len(self.notes_of(sh)) if n is None else n

    def notes_about(self, sh, ppq=None):
        """note_count, but a merged shape counts its parts (quick, never made for it)."""
        if sh.get("merge"):
            return sum(self.notes_about(p, ppq) for p in sh["merge"]["parts"])
        return self.note_count(sh, ppq)

    def quick_count(self, sh):
        """notes_about without making notes: None when they'd have to be made."""
        if sh.get("merge"):
            parts = [self.quick_count(p) for p in sh["merge"]["parts"]]
            return None if None in parts else sum(parts)
        n = (custom_note_count(sh, self.ppq) if sh["kind"] == "custom" else
             funnel_note_count(sh, self.ppq) if sh["kind"] == "funnel" else None)
        if n is not None:
            return n
        if sh.get("by_snap") and sh["kind"] in LINE_KINDS:
            plain = {k: v for k, v in sh.items() if k not in ("by_snap", "by_snap_name", "by_snap_end")}
            return None if self.remembered_count(plain) is None else self.note_count(sh)
        return self.remembered_count(sh)

    def remembered_count(self, sh):
        """Notes sh makes, if remembered (the notes cache), else None."""
        got = self._notes_cache.get(self.notes_cache_key(sh)[2])
        return None if got is None else len(got[0])

    def confirm_big(self, shapes, back=None):
        """True = go ahead with a change making these notes (asked past big_ask.BIG). Uncounted shapes are counted in
        the background when the known total is small enough and the project allows it, else counted here; No takes the
        change back (user 2026-11-17)."""
        counts = [self.quick_count(sh) for sh in shapes]
        if None in counts and not self._counting and self.count_later_ok():
            known = sum(c for c in counts if c is not None)
            if known <= big_ask.BIG:
                self.count_later([sh for sh, c in zip(shapes, counts) if c is None], known, back)
                return True
        return self.ask_notes(sum(self.notes_about(sh) if c is None else c for sh, c in zip(shapes, counts)))

    def count_later_ok(self):
        return (self.companion is None and not getattr(self, "fold_window", None) and not self._merges_owed
                and threading.current_thread() is threading.main_thread())

    def count_later(self, shapes, known, back):
        """confirm_big's count, made in a background thread; the notes are kept for the making after it."""
        key = (None, self.ppq, self.keys)
        job = self.thread_job(key, known=known, n=None, back=back, undo=self.last_step())  # No undoes the steps above
        # it
        make = self.thread_maker(job, key)
        trials = [copy.deepcopy(sh) for sh in shapes]

        def work():
            try:
                job["n"] = sum(len(make(s)[0]) for s in trials)
            except Exception:  # MemoryError too: the making afterwards reports it
                job["n"] = None
            job["done"] = True
        job["thread"] = threading.Thread(target=work, daemon=True, name="notes")
        self._counting = job
        job["thread"].start()
        self.after(15, self._count_check, job)

    def keep_job_notes(self, job):
        """Put a background job's new notes into the notes cache, as if made here."""
        cache = self._notes_cache
        for k, v in job["own"].items():
            cache[k] = shared_arrays(v, cache)
            self._notes_used[k] = self.shapes_gen
        self._notes_deps.update(job["deps"])
        self._notes_top.update(job["top"])
        self.trim_notes()

    def notes_soon(self, shapes, then, slot):
        """then() once these shapes' notes are remembered (a window's count or chart); a newer call for the same slot
        stops the older one, whose then() is not called."""
        jobs = self._soon_jobs
        old = jobs.pop(slot, None)
        if old is not None:
            old["stop"] = True
        need = [sh for sh in shapes if self.remembered_count(sh) is None]
        if not need or not self.count_later_ok():
            return then()
        key = (None, self.ppq, self.keys)
        job = jobs[slot] = self.thread_job(key)
        make = self.thread_maker(job, key)
        trials = [copy.deepcopy(sh) for sh in need]

        def work():
            try:
                with stoppable(job):  # stops mid-shape too (paths.stop_point)
                    for s in trials:
                        make(s)
            except (Exception, MakingStopped):  # stopped: then() is not called; MemoryError: then() makes them the
            # usual way, which tells.
                pass
            job["done"] = True

        def check():
            if jobs.get(slot) is not job:
                return
            if not job["done"]:
                self.after(15, check)
                return
            del jobs[slot]
            self.keep_job_notes(job)
            then()
        threading.Thread(target=work, daemon=True, name="notes").start()
        self.after(15, check)

    def stop_soon(self, slot):
        """Stops the slot's background notes job; its notes are never kept."""
        job = self._soon_jobs.pop(slot, None)
        if job is not None:
            job["stop"] = True

    def _count_check(self, job):
        if job is not self._counting:
            return
        if not job["done"]:
            self.after(15, self._count_check, job)
            return
        self.count_done(job)

    def count_done(self, job):
        """Background count done: asks about the notes; False = said No (change taken back)."""
        if job is not self._counting:
            return None
        self._counting = None
        self.keep_job_notes(job)  # the making after it reuses them
        bg, self._bg_notes = self._bg_notes, False  # the question's clicks do not wait for the making
        try:
            ok = self.ask_notes(job["known"] + (job["n"] or 0))
        finally:
            self._bg_notes = bg
        if not ok:
            if job["back"] is not None:
                job["back"]()
            else:
                steps = self.steps_since(job["undo"])
                aside = self.kept_aside()
                for _ in range(steps):
                    self.undo_roll()
                del self.redo_stack[len(self.redo_stack) - steps:]  # said No: never redone
                if steps == 1 and len(self.undo_stack) == aside[3] - 1:  # its Ctrl+Y steps + the oldest cut ones back
                    self.put_back_kept(aside)
                    self.sync_history()
        if self._bg_notes and not self._coming:
            self._make_coming(True)
            self.roll.request_redraw()
        return ok

    def steps_since(self, mark):
        """Undo steps after `mark` (None: all), counted by identity: a full history drops old steps."""
        stack = self.undo_stack
        for i in range(len(stack) - 1, -1, -1):
            if stack[i] is mark:
                return len(stack) - 1 - i
        return len(stack) if mark is None else 0  # mark gone = already undone: 0

    def ask_notes(self, n):
        """Asks before making n notes (only past big_ask.BIG); True = go ahead."""
        return big_ask.ask(self, "notes", n)

    def layout_rows(self):
        """Shows the optional panel rows in a fixed order above the point boxes."""
        rows = ((self.last_row, "last"), (self.line_fill_row, "line_fill"), (self.free_box, "free"),
                (self.pen_box, "pen"), (self.gliss_box, "gliss"), (self.tumour_box, "tumour"), (self.pattern_box, "pattern"),
                (self.text_box, "text"), (self.custom_box, "custom"), (self.funnel_box, "funnel"))
        shown = [key for _, key in rows if self._rows[key]]
        if shown == getattr(self, "_rows_shown", None):
            return  # skipped when unchanged: repacking makes the panel flash
        self._rows_shown = shown
        for w, _ in rows:
            w.pack_forget()
        for w, key in rows:
            if self._rows[key]:
                w.pack(fill="x", pady=(4, 0), before=self.points_box)

    def start_companion(self):
        """Starts drawing on Domino (window/domino_companion.py)."""
        if not system.REAL_WINDOWS:  # Windows only, quietly.
            return
        from window.domino_companion import start
        start(self)

    def snap_beats(self):
        # Domino's quantize box decides (user 2026-12-05); if unreadable, our snap steps from beat 0 (Domino restarts
        # them each bar).
        unit = self.companion.quantize() if self.companion is not None else None
        if unit is not None:
            return float(self.beats) if unit == "bar" else float(unit)
        return snap_beats(self.snap.get(), self.beats)

    def snap_ticks(self):
        """Snap step in ticks; 1 when off."""
        sb = self.snap_beats()
        return max(1, round(sb * self.ppq)) if sb else 1

    def tool_hotkey(self, key):
        for tool, _, hot in TOOLS + DRAW_TOOLS:
            if key == hot:
                self.tool.set(tool)

    def toggle_select_tool(self):
        """Toggles Select and the last drawing tool."""
        self.tool.set(self.draw_tool if self.tool.get() == "select" else "select")

    def on_tool_change(self):
        if self.tool.get() not in ("select", "slice", "lasso"):  # Slice and Lasso are not remembered as the draw tool
        # (user).
            self.draw_tool = self.tool.get()
        if self.tool.get() != "lasso":
            self.roll.drop_lasso()
        if self.tool.get() != "hz":
            self.hz_start = None  # the Hz bass window stops offering it
        if self.hz_window:
            self.hz_window.sync()
        self.roll.cancel_draft()
        self.roll.set_cursor(self.roll.custom_cursor(None))  # remembered, or the next pointer gets skipped
        self.tool_picker.tool_changed()
        self.sync_freehand()
        self.sync_gliss()
        self.sync_lasso()
        self.sync_text()
        self.sync_custom()
        self.sync_funnel()
        if self.tool.get() == "picture":
            self.after_idle(self.open_image)
        self.tips.show(TOOL_TOPICS.get(self.tool.get()))

    def remake_merges(self):
        """Remakes merged shapes whose settings or PPQ / key range changed (merge.refit); first-seen recipes stay as
        they are."""
        from notes.merge import refit, settings_key
        seen = {}
        for sh in self.shapes:
            m = sh.get("merge")
            if not m:
                continue
            key = settings_key(m)
            if (m["ppq"], m["keys"]) != (self.ppq, self.keys):  # gates kept in whole ticks of the project's PPQ
                m["ppq"], m["keys"] = self.ppq, self.keys
                refit(sh)
            elif self._merge_keys.get(id(m), key) != key:
                refit(sh)
            seen[id(m)] = key
        self._merge_keys = seen

    def home_end_key(self, e, end):
        """Home / End move the playhead anywhere in the main window, not while typing or in another window."""
        try:
            if (e.state & 0x4 or isinstance(e.widget, (tk.Entry, ttk.Entry, tk.Text, tk.Listbox))
                    or e.widget.winfo_toplevel() is not self or self.roll.holding()):
                return None
        except (tk.TclError, AttributeError):
            return None
        self.playhead_key(end)
        return "break"

    def liquify_size_key(self, e, bigger):
        """[ / ] set the Liquify brush Size while its window is open, from either window (user 2026-11-23)."""
        lq = getattr(self, "liquify_window", None)
        try:
            if (lq is None or not lq.winfo_exists() or e.state & 0x4 or isinstance(e.widget, (tk.Entry, ttk.Entry, tk.Text))
                    or e.widget.winfo_toplevel() not in (self, lq)):
                return None
        except (tk.TclError, AttributeError):
            return None
        lq.size_step(bigger)
        return "break"

    def note_tool_sels(self):
        """Selected shapes that take note tools (claw, strum, chop, glue), not pictures (user)."""
        return {i for i in self.sels if i < len(self.shapes) and "picture" not in self.shapes[i]}

    def tool_topic(self):
        return TOOL_TOPICS.get(self.tool.get(), "select")

    def open_help(self, topic_id=None):
        open_help(self, topic_id or self.tool_topic())

    def show_position(self, text):
        if text:
            self._position = text
        self.update_status()

    def show_offrange(self):
        """Red off-range count for the status line: notes kept past the keys / before beat 0; the note count leaves them
        out (user 2026-11-08). "" when none."""
        n = len(self.off_all)
        self.offrange_text = tr("app.offrange_count", n=n) if n else ""
        self.offrange_tip.set_text(tr("app.offrange_tip_wrap" if self.wraps_offrange() else "app.offrange_tip"))
        return self.offrange_text

    def update_status(self):
        off = self.show_offrange()
        parts = [self._position] if self._position else []
        if self._bg_notes:
            self.status.set_red(self.offrange_label, "")
            self.status.show("     ".join(parts + [tr("app.making_notes")]))
            return
        parts.append(tr("app.shapes_notes", shapes=trn("n.shapes", len(self.shapes), n=len(self.shapes)),
                        notes=trn("n.notes", len(self.rendered), n=len(self.rendered))) + (" " + off if off else ""))
        self.status.red_piece = off  # drawn red over the line by StatusLine.set_red
        self.status.red = self.offrange_label
        if self.slot_count:  # also in Single mode: pastes and your tracks make several
            if self.pad_tracks():
                tracks = self.slot_count
            else:  # counted once per notes made, not per mouse move
                if self._used_tracks[0] is not self.rendered:
                    self._used_tracks = (self.rendered, len(track_slots(self.rendered, False)))
                tracks = self._used_tracks[1]
            tracks += len(self.own_written()) + len(self.waiting_rows())
            # tracks holding several channels count as folders (user 2026-10-28)
            tl = getattr(self, "track_list", None)
            mixed = sum(len(c) > 1 for c in tl.row_chans()) if tl is not None else 0
            parts.append(trn("app.tracks_mixed", mixed, slot_count=tracks, mixed=mixed) if mixed else
                         tr("app.one_track") if tracks == 1 else
                         tr("app.tracks_one_channel_each", slot_count=tracks))
        if self.sels:
            shapes = tr("app.shapes_2", n=len(self.sels)) if len(self.sels) > 1 else ""
            n = sum(self.note_counts[i] for i in self.sels if i < len(self.note_counts))
            parts.append(tr("app.selected_notes", shapes=shapes, notes=trn("n.notes", n, n=n)))
        self.status.show("     ".join(parts))

    def rebar_watch(self, later=False):
        """Queues rebar_edit.check_edit once the window is idle (later: after 150 ms); no changes = nothing."""
        rb = getattr(self, "rebar", None)
        if getattr(self, "_rebar_job", None) is not None or rb is None or not rb.changes:
            return

        def run():
            from window import rebar_edit
            self._rebar_job = None
            rebar_edit.check_edit(self)
        self._rebar_job = self.after(150, run) if later else self.after_idle(run)

    def box_drawn(self):
        """True while a Select box is being drawn on the piano roll; shortcuts wait (user)."""
        return bool(self.roll.drag) and self.roll.drag[0] == "box"

    def velocity_height(self):
        if self.show_velocity.get() and self.vel_box.winfo_ismapped() and self.vel_box.winfo_height() > 1:
            self._vel_height = self.vel_box.winfo_height()
        return self._vel_height

    def tempo_height(self):
        if self.show_tempo.get() and self.tempo_box.winfo_ismapped() and self.tempo_box.winfo_height() > 1:
            self._tempo_height = self.tempo_box.winfo_height()
        return self._tempo_height

    def toggle_tempo(self, tip=True):
        self.tempo_by_row = False  # the user's own show / hide choice from now on
        shown = list(map(str, self.panes.panes()))
        if self.show_tempo.get():
            if str(self.tempo_box) not in shown:
                self.panes.add(self.tempo_box, stretch="never", height=self._tempo_height,
                               minsize=int(60 * self.scale))
            self.update_idletasks()
            self.tempo_box.sync()
            self.tempo_pane.redraw()
            if tip:
                self.tips.show("conductor")
        else:
            self.tempo_height()
            self.tempo_pane.close_typing(True)
            if self.tempo_pane.placing or getattr(self, "key_pane", None) is self.tempo_pane:
                self.tempo_pane.cancel_placing()  # Delete / Esc the piano roll's again; picks kept for later
                self.key_pane = None
            if str(self.tempo_box) in shown:
                self.panes.forget(self.tempo_box)
            self.tempo_pane.delete("all")
        self.schedule_autosave()

    def tempo_changed(self, restoring=False):
        """Tempo line changed: updates the pane, bar and Hz warnings. restoring = undo / redo half way: no Hz warnings
        yet (a redraw half way moves the synth's preset name), skips the edit-only steps."""
        if hasattr(self, "tempo_pane") and not restoring:
            self.tempo_pane.write_heard()  # saves the edited line into the Keep timing part
        tempo_edited()
        if not restoring:
            self.rebar_watch()  # asks about an edited time signature change once done
        self.tempo_count = getattr(self, "tempo_count", 0) + 1  # Fill with tempo jumps' preview is made again
        if not hasattr(self, "tempo_box"):
            return
        if not self.tempo_pane.drag:  # loose jump points dropped; during a drag, when let go
            drop_loose(self.tempo["points"])
        self.tempo_box.sync()
        self.tempo_pane.request_redraw()
        self.roll.draw_tempo_marks(self.roll.kept_box() or [])  # the ruler's tempo marks, even with the pane hidden
        if not restoring and not self.tempo_pane.drag and any(sh.get("hz") for sh in self.shapes):
            # a Hz bass made for another tempo shows its warning (user 2026-10-23)
            self.sync_hz_panels()
            if self.hz_window:
                self.hz_window.show_stale()
                self.hz_window.redraw()
        self.schedule_autosave()
        if self.player.running:  # playing: restart at the new tempo; during a drag, after 80 ms rest
            if getattr(self, "_tempo_play_job", None):
                self.after_cancel(self._tempo_play_job)
            self._tempo_play_job = self.after(80 if self.tempo_pane.drag else 0, self.play_tempo)
        else:  # stopped: the ahead render is redone at the new tempo
            self.ahead_play.mark_dirty()
            self.kick_ahead()

    def let_go(self):
        """Mouse let go: refreshes the Hz panels and the path window."""
        if any(sh.get("hz") for sh in self.shapes):
            self.sync_hz_panels()
            if self.hz_window:
                self.hz_window.show_stale()
        self.path_follow()

    def path_follow(self):
        """Refreshes an open Copy along a path window, unless a box is being typed in."""
        w = self.path_window
        if not w or not w.winfo_exists():
            return
        try:
            typing = self.focus_get() in w.entries.values()
        except (KeyError, tk.TclError):
            typing = True
        if not typing:
            w.show()

    def meter_changed(self):
        """Time or key signature changed: refreshes the bar lines and views that follow them."""
        self.tempo_changed()
        self.sync_title()  # an Extract's heading names its bars
        self.path_follow()
        self.roll.request_redraw()
        self.vel.request_redraw()
        if self.hz_window and hasattr(self.hz_window, "redraw"):
            self.hz_window.redraw()
        args = getattr(self, "_list_args", None)  # Extracts are named by their bars, so the list is refilled
        if args is not None and len(args[0]) == len(self.shapes) and any(sh.get("extract") for sh in self.shapes):
            self.fill_shape_list(*args)
            self.sync_list_selection()

    def bar_text(self, beat):
        """Beat as "bar N beat M" from the time signatures (6/8 counts eighths)."""
        bar, into, _, (top, bottom) = where(sigs_of(self.tempo), beat)
        return tr("tempo.where", bar=bar + 1, beat=fmt(round(into * bottom / 4 + 1, 3)))

    def toggle_velocity(self, tip=True):
        if self.show_velocity.get():
            if str(self.vel_box) not in map(str, self.panes.panes()):
                more = {"before": self.tempo_box} if str(self.tempo_box) in map(str, self.panes.panes()) else {}
                self.panes.add(self.vel_box, stretch="never", height=self._vel_height, minsize=int(50 * self.scale),
                               **more)
            self.update_idletasks()  # lay out now so it shows drawn
            self.vel.redraw()
            if tip:
                self.tips.show("velocity")
        else:
            if self.vel_box.winfo_ismapped() and self.vel_box.winfo_height() > 1:
                self._vel_height = self.vel_box.winfo_height()
            if str(self.vel_box) in map(str, self.panes.panes()):
                self.panes.forget(self.vel_box)
            self.vel.delete("all")  # hidden panes are not updated, so clear the old picture
            self.vel.forget_pictures()  # also frees the notes it showed
        self.schedule_autosave()

    def remember_geometry(self, e):
        if e.widget is self and self.wm_state() == "normal":
            self._normal_geometry = self.wm_geometry()

    def on_close(self):
        if getattr(self, "_closing", False):  # a second close while closing is ignored
            return
        self._closing = True
        try:
            self.close_steps()
        finally:
            self._closing = False

    def close_steps(self):
        if self.drawer and self.drawer.winfo_exists() and not self.drawer.may_quit():
            return
        if getattr(self, "fold_window", None):  # Fold tracks' preview is cancelled, never kept
            self.fold_window.cancel()
        if self.companion is not None:  # back to the project's own PPQ before saving
            self.companion.stop(now=True)
        if self.hz_window and self.hz_window.draft is not None:  # a drawn path is made first
            self.hz_window.make_draft()
        job = getattr(self, "_exporting", None)
        if job:  # a background export: asked, stopped, half-written file deleted
            if not messagebox.askyesno(tr("app.spiderweb_2"), tr("load.close_exporting"), icon="warning",
                                       default="no", parent=self):
                return
            job["cancel"] = True
            until = time.perf_counter() + 10
            while not job["finished"] and time.perf_counter() < until:
                self.update()
                time.sleep(0.02)
        if not self.close_autosave():
            return
        self.finish_copy()  # a Ctrl+C text still being made reaches the clipboard first
        from files import kestrel
        if kestrel.start_blocked():  # Kestrel stuck: ending now, else a wait could keep the lock
            self.end_hard()
        self.stop_play()
        self.close_ringing()  # cut the releases before BASS closes
        self.scrub_back()  # a hardware synth would keep the quiet volume
        self.out.close()  # Kestrel closed on a thread, never waited for
        # still running after the wait: end at once
        if not kestrel.apart_closed(1.0) or kestrel.start_blocked():
            self.end_hard()
        from files.playback import maestro_closed
        self.maestro_open_end(2.0)  # a Maestro still opening is closed on arrival
        maestro_closed(2.0)  # wait briefly for a Maestro closing on its thread
        errors.stop_freeze_watch()  # later BASS / Kestrel close waits are not a freeze
        self.destroy()

    after_end = None  # code run after closing (update, repair); end_hard runs it too

    def end_hard(self):
        """Ends Spiderweb at once, skipping BASS / Kestrel closing; only after everything is saved; writes the log's
        closing line first."""
        from files import errors
        errors.closing_line()
        if self.after_end is not None:  # on_close never reaches its tail, so it runs here
            try:
                self.after_end()
            except Exception as e:  # logged, then a plain message box; each step in its own try
                try:
                    errors.write_log(type(e), e, e.__traceback__, "(starting after closing)")
                except Exception:
                    pass
                try:  # cancel timers and hide the window before the box: the box runs Tk's timers, which could touch a
                # stuck Kestrel.
                    for job in self.tk.splitlist(self.tk.call("after", "info")):
                        self.after_cancel(job)
                    self.withdraw()
                except Exception:
                    pass
                try:
                    from files.system import error_box
                    error_box(tr("project.spiderweb"), tr("app.after_end_failed", why=str(e) or type(e).__name__))
                except Exception:
                    pass
        os._exit(0)


# reads wait for the background notes (notes_wait.py)
LATE_NOTES = ("rendered", "drawn", "drawn_all", "pattern", "note_counts", "slot_count", "voice_slots", "cut_emptied",
              "mask_covered", "colours_wanted", "picture_use10", "drawn_slots")
for _name in LATE_NOTES:
    setattr(App, _name, notes_wait.late_attr(_name))
