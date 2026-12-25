"""The program's colours and fonts, all in one place (user, 2026-10-07: for dark mode and the planned Look settings
window). Each colour is pick(light, dark): the light one is the look as it always was; dark None = not picked yet
(the light one is used). DARK is fixed as this file is first read, before any window is made: the look picked in
Settings → Look is saved in user/settings.ini and put on at the next start (user).

Not here: the note colours (roll_shared.SLOT_COLORS: the same in both looks), colours a user picks, and the synth
window, which has its own dark look (synth_look.py, user: keep it as it is)."""

import json
import os

from files import settings
from files.about import USER
from files.colours import hex_of, lighter, rgb  # other parts import rgb from here
from files.system import WINDOWS, WINE, dark_system

LOOKS = ("light", "dark", "windows")  # windows = follow the system's dark setting
LOOK_FILE = os.path.join(USER, "look.json")  # older versions' file: moved into settings.ini once, then renamed -old


def read_look():
    """The look picked in Settings → Look; "light" when none was saved or the file won't read."""
    how = settings.get("look", "look")
    if how is None and os.path.exists(LOOK_FILE):
        try:
            with open(LOOK_FILE, encoding="utf-8") as f:
                how = json.load(f).get("look")
        except (OSError, ValueError, AttributeError):
            how = None
        if how in LOOKS:
            try:
                save_look(how)
                os.replace(LOOK_FILE, os.path.splitext(LOOK_FILE)[0] + "-old.json")
            except OSError:
                pass
    return how if how in LOOKS else "light"


def save_look(how):
    settings.put("look", "look", how)


def is_dark(how):
    return how == "dark" or (how == "windows" and dark_system())


# SPIDERWEB_LOOK env var wins: saved tests run in the light look whatever the user picked
DARK = is_dark(os.environ.get("SPIDERWEB_LOOK") or read_look())


def pick(light, dark=None):
    """Light or dark colour for the look in use; light when no dark one is given."""
    return dark if DARK and dark else light


# --- Fonts (sizes stay where they're used; the families are set here)
SANS = "Segoe UI"
MONO = "Consolas"
TK = "TkDefaultFont"  # Tk's widget font; some piano roll texts match it

# Look settings: size = "system" or a percent; font = "" or a family; text = a step name. Put on at the next start
# (user, 2026-10-11).
SIZES = ("system", 75, 100, 125, 150, 175, 200)
TEXT_STEPS = {"small": -1, "normal": 0, "large": 2}  # points added to every text
STEP = 0
RUNNING = ("system", "", "normal")  # Size, Font and Text size put on this start
USUAL_FAMILY = SANS  # Tk's widget font before a picked Font replaced it
USUAL_SIZE, SCREEN_DPI = 9, 96.0  # default size in points; screen pixels an inch
WIDE = 1.0  # how many times wider texts get (never under 1); sets the side panel's width
TK_FONTS = ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont", "TkSmallCaptionFont",
            "TkIconFont", "TkTooltipFont")


def whole_number(value):
    """Saved number as int ("150.0" and "150 %" ok); None when not whole."""
    try:
        number = float(str(value).strip().rstrip("%").strip())
    except ValueError:
        return None
    return int(number) if number.is_integer() else None


def read_size():
    """Size: "system" or an int percent."""
    size = whole_number(settings.get("look", "size", "system"))
    return size if size in SIZES else "system"


def read_font():
    return settings.get("look", "font", "") or ""


def read_text():
    text = str(settings.get("look", "text", "normal")).strip().lower()
    return text if text in TEXT_STEPS else "normal"


LINE_WIDTHS = (1, 2, 3, 4)


def read_lines():
    """Shape line width in piano roll pixels; a selected shape's is one more."""
    width = whole_number(settings.get("look", "lines") or 1)
    return width if width in LINE_WIDTHS else 1


LINES = read_lines()  # changed live from Settings


def font(size, *style, family=None, fit=False):
    """A font tuple for a widget or canvas text; fit=True ignores the Text size."""
    return (family or SANS, size if fit else max(6, size + STEP), *style)


def mono(size, *style):
    """Monospace font tuple."""
    return (MONO, max(6, size + STEP), *style)


# --- Texts on the window
HINT = pick("#777", "#a0a0a4")
LABEL_OFF = pick("#a0a0a0", "#7c7c80")  # light ttk labels don't grey by themselves
INFO = pick("#555", "#b4b4b8")
SOFT_TEXT = pick("#666", "#a8a8ac")
FAINT_TEXT = pick("#999", "#808084")
FAINTER_TEXT = pick("#aaa", "#6c6c70")
DARK_TEXT = pick("#222", "#e2e2e4")  # values in a number list
LABEL = pick("#333", "#e2e2e4")  # small canvas texts: graph edge numbers, bar numbers
ERROR = pick("#d00000", "#ff6b6b")  # a wrong value, a blocking warning
ERROR_DARK = pick("#c00000", "#ff6b6b")  # pattern window's error red
ERROR_BG = pick("#f6c0c0", "#6a3434")  # box holding an unusable value
BAD_MARK_TEXT, BAD_MARK = pick("white"), pick("#d33", "#c43c3c")  # wrong letter in a text box
GOOD = pick("#1d6b1d", "#6fd16f")
PIN_OFF = pick("#000000", "#e2e2e4")  # pin with no saved default (user: black)
PIN_ON = pick("#18a048", "#3fcf6f")  # pin with a saved default (user: green)
WARN = pick("#c06000", "#ffa040")  # orange warning: a gap closed, a limit reached
WARN_DARK = pick("#9a4b00", "#e8913a")
FILE_OK, FILE_WARN = pick("#2a7", "#4fd18f"), pick("#c60", "#ffa040")  # picture file found / missing or changed
LINK = pick("#1a5fb4", "#7ab4ff")
VALUE = pick("#0a50e0", "#7ab4ff")  # value under the mouse on a graph; a setting a graph drives
TIP_BG = pick("#ffffe8", "#505054")
SASH = pick("#c8c8c8", "#2a2a2c")  # bar between side panel and piano roll
SIDE_LINE = pick("#c8c8c8", "#57575b")  # line to drag the side panel's width
SIDE_LINE_HOT = pick("#7a7a7e", "#9a9aa0")  # ... under the mouse or being dragged
SIDE_STRIP = pick("#e2e2e4", "#47474a")  # shut side panel's strip
SIDE_STRIP_HOT = pick("#cfd8e8", "#55575e")  # ... under the mouse
SIDE_STRIP_ARROW = pick("#333", "#e2e2e4")  # its ◀ arrow
FIELD_SOFT = pick("#fafafa", "#333336")  # text boxes that are only read
FIELD = pick("white", "#2f2f31")  # text boxes typed in
WHITE_BOX = pick("#ffffff", "#2f2f31")  # plain white box, font preview
CLOSE, CLOSE_HOT = pick("#888", "#9a9a9e"), pick("#d00", "#ff6b6b")  # the × closing a tab
GAP_PICKED = pick("#ffd9b0")  # picked list row in the warning colour
FUTURE, FUTURE_PICKED = pick("#a0a0a0", "#77777b"), pick("#ffffff")  # undone steps in History
MISSING_SHAPE = pick("#808080", "#8a8a8e")  # name of a placed shape the library lacks
LIST_AWAY = pick("#d9d9d9", "#55555a")  # picked list row while the keyboard is elsewhere
LIST_AWAY_TEXT = pick("black", "#e2e2e4")
LIST_HERE = pick("SystemHighlight" if WINDOWS else "#3874d8", "#2f6fd0")  # picked row while the list has the keyboard
LIST_HERE_TEXT = pick("SystemHighlightText" if WINDOWS else "#ffffff", "#ffffff")
DROP_ROW = pick("#cfe3ff", "#2d4a73")  # folder row a dragged row lands on (drop = move in)
ICON = pick("#000000", "#e2e2e4")  # small drawn button pictures
ICON_OFF = pick("#b0b0b0", "#6c6c70")  # unpinned tool's pin
SEARCH_HIT = pick("#fff08a", "#6b6420")  # Help: searched words
HELP_FLASH = pick("#9cc4ff", "#2f5d9e")  # Help: pulse on the spot a link opened; fades out
OUTLINE_SOFT = pick("#555", "#8a8a8e")

# --- Piano roll
ROLL_BG = pick("#ffffff", "#3c3c3f")  # white-key rows; quiet notes fade toward it
ROW_BLACK = pick("#e7eefa", "#353538")
ROW_LINE = pick("#dfe6f2", "#353538")
# 31-EDO rows: half sharp / flat, and sharp / flat rows a bit darker than ROW_BLACK
ROW_HALF, ROW_BLACK_EDO = pick("#eef2fa", "#373739"), pick("#dce4f4", "#303033")
OCTAVE_LINE = pick("#606060", "#7a7a7c")  # under each C
OUTSIDE_KEYS = pick("#ececec", "#2f2f31")  # past the lowest / highest key
# Space past the edges (Settings → General; user 2026-11-06): grid colours darker there; key rows kept (user: darker,
# not stripes)
SPACE_DIM = pick(0.86, 0.74)
_space = {}


def space_shade(colour):
    """Space colour for a "#rrggbb" colour (cached); a shade of one stays itself."""
    got = _space.get(colour)
    if got is None:
        got = _space[colour] = hex_of(round(v * SPACE_DIM) for v in rgb(colour))
        _space[got] = got
    return got
GRID_SNAP, GRID_BEAT, GRID_BAR = pick("#eef1f6", "#464649"), pick("#bcc4d2", "#57575a"), pick("#3a3a3a", "#8a8a8c")
GRID_TICK = pick("#eef1f6", "#464649")  # tick lines when zoomed far in; fade in toward this
KEY_WHITE = pick("#ffffff", "#b5b5b6")
KEY_OUTSIDE = pick("#e2e2e2", "#9a9a9b")  # keys outside an 88-key piano; faintly grey
KEY_BLACK, KEY_BLACK_OUTSIDE = pick("#222222", "#212123"), pick("#6a6a6a", "#4a4a4c")
KEY_HALF, KEY_HALF_OUTSIDE = pick("#8c8c8c", "#6a6a6c"), pick("#b4b4b4", "#58585a")  # 31-EDO's half sharps / flats
KEY_EDGE_C, KEY_EDGE_F = pick("#606060", "#5a5a5c"), pick("#b0b0b0", "#8a8a8c")  # under C, under F
KEY_TEXT = pick("#333", "#363637")
KEY_HELD = pick("#f2b35c", "#d99a45")  # held key while picking Glissando keys
# held key's row: a bit darker (dark look: lighter; user 2026-11-21). Draw on Domino: shade_row in
# window/domino_overlay.py uses this colour and strength.
ROW_HELD_TINT, ROW_HELD_STRENGTH = pick("#000000", "#ffffff"), pick(0.08, 0.1)
ROW_HELD_DOMINO = pick(0.16, 0.18)  # Domino's strength: 0.08 was hard to see (user 2026-11-22)
_held = {}


def held_row(colour):
    """held row colour for a "#rrggbb" colour (cached)."""
    got = _held.get(colour)
    if got is None:
        f = ROW_HELD_STRENGTH
        got = _held[colour] = hex_of(round(v + (t - v) * f) for v, t in zip(rgb(colour), rgb(ROW_HELD_TINT)))
    return got
GLISS_COPY = pick("#5b8fd6", "#8ab4f0")  # outermost copy of a thick Glissando run (dashed)
KEY_PICKED, KEY_PICKED_BLACK = pick("#8cbcf4", "#7aa6e0"), pick("#2a64b4", "#3d6fb8")  # lit picked keys for Glissando
ROLL_EDGE = pick("#808080", "#656567")  # beside the keys, under the ruler
RULER_BG, RULER_TICK, RULER_TEXT = pick("#f0f0f0", "#434346"), pick("#555", "#a0a0a4"), pick("#333", "#e2e2e4")
RULER_TEMPO = pick("#8a8a8a", "#a0a0a4")  # tempo changes above the bar numbers
RULER_TEMPO_LINE = pick("#d2d2d2", "#5a5a5e")  # line to the next tempo change
# the ruler under a Select box over every key (dark: turned)
RULER_PICK, RULER_PICK_TEXT =pick("#141414", "#e2e2e4"), pick("#ffffff", "#2f2f31")
PLAY_LINE = pick("#0a50e0", "#d6e8ff")  # dark: pale blue (the bright notes' blue hid a stronger one, user)
# Track list colours (window/track_list.py).
TRACK_ROW, TRACK_ROW_ALT = pick("#ffffff", "#3c3c3f"), pick("#eef3fb", "#38383b")
TRACK_PICKED, TRACK_EMPTY = pick("#d6e4fa", "#444a56"), pick("#f0f0f0", "#2f2f31")
TRACK_LOADING = pick("#c8c8cc", "#5a5a60")  # a folder's Ch row still being read: grey
TRACK_LINE, TRACK_BAR = pick("#dfe6f2", "#333336"), pick("#c4ccd8", "#55555a")
TRACK_CONDUCTOR = pick("#8a8a8a", "#a0a0a4")
TRACK_MUTED = pick("#b8b8b8", "#6c6c70")  # muted track's notes
TRACK_TEMPO = pick("#3874d8", "#7fa8f0")  # the Conductor row's BPM bars
TRACK_NAME_BG, TRACK_TEXT = pick("#fafafa", "#3a3a3c"), pick("#222", "#e2e2e4")
CC_MARK = pick("#16808f", "#5cc8d6")  # the CC mark in the track list and the ruler's CC row
TRACK_ADDED = pick("#e6f4e3", "#33443a")  # track Spiderweb added for a shape's colours; faint green (user)
TRACK_PICK, TRACK_PICK_TEXT = pick("#3874d8", "#2f6fd0"), pick("#ffffff", "#ffffff")
# tracks Ctrl+clicked with the highlighted one: fainter blue, like Domino's
TRACK_SELECT, TRACK_SELECT_TEXT = pick("#a9c4f0", "#3d4b63"), pick("#10203a", "#e2e2e4")
TRACK_SELECTED = pick("#e9f0fb", "#3c4049")
# track list Select box: fill and its see-through strength, 0..255
TRACK_BOX_FILL, TRACK_BOX_ALPHA = pick("#3874d8", "#7fa8f0"), 48
# Dark-look (fill, edge) per channel slot, user's pick "B warm"; light ones in roll_shared.SLOT_COLORS.
NOTES_DARK = [("#a3bef1", "#19449b"), ("#f7a39e", "#a51610"), ("#a6f4a0", "#36842b"), ("#f5e1a0", "#9c7b18"),
              ("#cea4ef", "#611b95"), ("#a6f4ef", "#328983"), ("#f7c59e", "#a54f10"), ("#ceccc7", "#605b55"),
              ("#f6a3ce", "#a31762"), ("#dff4a0", "#79931d"), ("#a5a9f0", "#1c2098"), ("#f5caa0", "#89592b"),
              ("#a6f4cc", "#35865a"), ("#f5a4ef", "#922887"), ("#a6d2ef", "#36617e"), ("#5fc4b4", "#1d6b60")]
SELECTED_DARK, DRAFT_DARK = ("#ffd196", "#b26402"), ("#a6f4a0", "#318926")
HANDLE = pick("#0050d0", "#5b9bff")  # shape points and handles
HANDLE_FILL = pick("#ffffff")  # inside handles, and the white edge round handle lines
HANDLE_FIXED = pick("#c00000", "#ff4d4d")  # fixed corner, points of a shape being drawn
STROKE_POINT = pick("#7a1fe0", "#b37aff")  # points of a custom shape's strokes
PART = pick("#7a1fe0", "#b37aff")  # highlighted funnel line / clicked curve
TWIN = pick("#00a39a", "#2fd6cb")  # linked curves
LIVE_LINE = pick("#7a1fe0", "#b37aff")  # a live shape's stroke being drawn
LIVE_ON = pick("#a066f2", "#c9a6ff")  # toolbar's "Live shape (G)" text while ticked (user: often left on by mistake)
MASK_ON = pick("#1aa5a5", "#7ae6e6")  # toolbar's "Mask (M)" text while ticked (user 2026-11-20)
RING = pick("#b40000", "#f4f4f6")  # round the selected shapes' notes (user: #e00000 looked pink; dark: white, red was
# harsh)
PREVIEW_LINE, PREVIEW_HALO = pick("#ff1f1f"), pick("#ffa8a8", "#7a3030")  # the outline gate's preview line
SHAPE_LINE = pick("#c0392b", "#a4a4a8")  # shape line; arrow for a shape above the top key
SHAPE_LINE_PICKED = pick("#ff1f1f", "#dcdce0")  # selected shape line (dark: greyish white, user)
EVEN_LANDING = pick("#ff9c9c", "#85858b")  # Even steps: where a dragged shape's corners land
STROKE = pick("#c0392b", "#dcdce0")  # drawer's strokes and Empty cross (dark: greyish white, user)
ABOVE_EDGE = pick("#ffffff")  # edge round that arrow
# "Show wrapped notes" (user 2026-11-08): red = a landing note on a real note (a clash); dashed box = a selected shape's
# landing area
WRAP_CLASH, WRAP_CLASH_FILL = pick("#e01010", "#ff4a4a"), pick("#ff9c9c", "#a83a3a")
WRAP_BOX = pick("#2f6fd0", "#8ab4ff")
ORIGIN, ORIGIN_PICKED = pick("#efc0c0", "#7a5656"), pick("#e89a9a", "#a86a6a")  # a line as drawn under its tumours
DRAFT_LINE = pick("#0a8f0a", "#3fcf3f")  # the shape being drawn
MASK_LINE, MASK_LINE_PICKED = pick("#008c8c", "#3fc9c9"), pick("#00b3b3", "#7ae6e6")  # mask's dashed line
MASK_GROUPS = [  # mask group's dashed line, (line, picked); never red or the plain mask's teal
    (pick("#d97a00", "#f0a040"), pick("#ff9a20", "#ffc580")),  # orange
    (pick("#7b3fb8", "#b58ae6"), pick("#9a5ce0", "#d4b8f5")),  # purple
    (pick("#c2338a", "#ec7fc0"), pick("#e04fa8", "#f6b3dc")),  # pink
    (pick("#2563c9", "#7aa8f0"), pick("#3d7ef0", "#b3cdf8")),  # blue
    (pick("#5f8a1c", "#a2cc5c"), pick("#78aa28", "#c8e69a")),  # green
    (pick("#8a5a2b", "#c99b6c"), pick("#a8703a", "#e0c09c")),  # brown
]
MASKED_LINE = pick("#f0c8c8", "#6a5a5a")  # line of a shape a mask covers; faint
CUT, CUT_UNDER = pick("#d00000", "#ff5050"), pick("#ffffff")  # Slice line, cut marks, scissors; white under a mark
PATH_LINE = pick("#0d8f46", "#62d996")  # Copy along a path: the path line and its points A / middle / B
STIR_RING = pick("#1f1f22", "#f2f2f4")  # Stir's Only-inside circle dashes; over a ROLL_BG band (busy colours, 11-03)
LIQUIFY_BRUSH = pick("#1f1f22", "#f2f2f4")  # Liquify's brush circle; over a ROLL_BG band
WARP_GRID = pick("#1f1f22", "#f2f2f4")  # Warp's grid lines and points; over a ROLL_BG band
WARP_MIRROR = pick("#ff3cc8", "#ff6ed4")  # Warp's mirror accent (mirror lines, Half turn marker, lit twin points): own
# colour, since mirror lines sit on the grid's middle line (user 2026-11-09)
WARP_MIRROR_EDGE = pick("#1f1f22", "#1f1f22")  # dark edge round the mirror accent; shows on busy colours
LIQUIFY_FREEZE = pick("#e01e1e", "#ff4a4a")  # Liquify's freeze mask: see-through red tint
STIR_BOX = pick("#0d8f46", "#62d996")  # Stir area's box: solid line, filled handles; Centre point's green
# band under the dashes (light look white; a dark band blurred into gate-1 spam, user 2026-11-04)
STIR_BOX_BAND = pick("#ffffff", "#3c3c3f")  # under the dashes
STIR_BOX_FILL = STIR_BOX  # inside the handles
STIR_BOX_DASH = None  # None = solid line
MELODY_LIT = pick("#111111", "#ffffff")  # Fill with tempo jumps: outline round the notes it follows
MELODY_PREVIEW = pick("#f0a070", "#9a5a36")  # faint line of what Fill would lay
MELODY_EDGE = pick("#c2410c", "#fb923c")  # Jump areas: clicked edges and "Area n" words
SUSTAIN_STOP = pick("#b0179a", "#f07ae0")  # Sustain stops put by hand: lines on the piano roll
FAINT_CUT = pick("#f0c8c8", "#8a5a5a")  # very faint line from a cut end to the other piece's (user)
LABEL_BG, LABEL_EDGE = pick("#fffbe6"), pick("#c9b26b")  # a placed picture's name above it; dark text stays light
SELECT_BOX = pick("#000000", "#e8e8ea")
TEXT_BOX = pick("#3a7bd5", "#5b9bff")  # the Text tool's box and selected letters
TEXT_CARET = pick("#000000", "#ffffff")
TROUGH, THUMB = pick("#e4e4e4", "#39393b"), pick("#b4b4b4", "#6c6c6f")  # scrollbars
THUMB_HOT, GRIP = pick("#9a9a9a", "#808083"), pick("#707070", "#a0a0a4")

# --- Graphs (velocity pane, tumour graph, Range…, pattern window)
CHART_BG = pick("#ffffff", "#3c3c3f")
CHART_BORDER = pick("#a0a0a0", "#5c5c5f")
CHART_FRAME = pick("#808080", "#808083")
CHART_GRID, CHART_GRID_STRONG = pick("#d3dff0", "#4f4f52"), pick("#9fb2cf", "#6a6a6d")  # strong: 0 and 100 %
CHART_BAND = pick("#e4e4e4", "#4a4a4d")  # a greyed stretch / faint lines
CHART_LINE = pick("#d00000", "#dcdce0")  # line you draw (dark: greyish white, user)
CHART_LINE_FAINT = pick("#f0b0b0", "#6a6a6e")
PUSH_PICKED = pick("#fde7a8", "#9a8640")  # pale band under the shape the Add between push pad pushes
CHART_OFF = pick("#b0b0b0", "#707074")  # the line while it's switched off
CHART_POINT = pick("#ffffff", "#3c3c3f")  # inside the line's points
# Tempo pane: line and points; catch-up teal; the drawn part it pays back amber; red = can't
TEMPO_LINE, TEMPO_PICKED = pick("#2f6fdb", "#7ab0ff"), pick("#1d4fb0", "#b8d4ff")
TEMPO_CATCH, TEMPO_CATCH_BG = pick("#12a08a", "#3cc9b0"), pick("#d6f2ec", "#2f4a46")
TEMPO_DRAWN_BG = pick("#fbefd9", "#4a4234")
TEMPO_DRAWN_EDGE = pick("#d9a54a", "#b08a4a")  # catch-up area's left edge (draggable)
TEMPO_BAD_BG = pick("#fadcdc", "#553636")
TEMPO_KEEP, TEMPO_KEEP_BG = pick("#8a4fc8", "#c39cf0"), pick("#ece2f8", "#3e3550")  # Keep timing parts
TEMPO_FADED = pick("#b4c6ea", "#3f5068")  # the drawn tempo line while the heard one is edited
TEMPO_OUT_BG = pick("#ececec", "#1c1c1f")  # outside the Keep timing parts while the heard line is edited
TEMPO_LIMIT = pick("#e89a9a", "#9a5050")  # slowest / fastest tempo a MIDI file holds
TEMPO_BASE = pick("#8fa6c8", "#7a7a80")  # the project's BPM across the pane
SIG_MARK = pick("#5a5a5a", "#b8b8bc")  # time / key signature marks in the Conductor pane
# time signature change (user 2026-11-14): darker purple than Keep timing's; its marks, bars and original tempo (dotted)
REBAR_MARK = pick("#55248f", "#dcc2ff")
REBAR_EDGE = pick("#a585d6", "#7d5fae")
REBAR_TINT = pick("#55248f", "#b896ec")
REBAR_WAS = REBAR_MARK  # original tempo, dotted in the change's purple (user 2026-11-15)
RANGE_BAR, RANGE_BAR_HOT = pick("#4a90e2"), pick("#1f5fb0", "#7ab4ff")  # Range…: notes per gate; the one pointed at
RANGE_NONE = pick("#e0503c")  # gates with no notes
PAT_BORDER = pick("#c0c0c0", "#5c5c5f")  # Pattern window: round the drawing
PAT_ORIGIN, PAT_AB = pick("#e0a0a0", "#6a6a6e"), pick("#a05050", "#b0b0b4")  # the curve it goes along, its ends' letters
PAT_NEIGHBOUR = pick("#d8d8e8", "#55556a")  # loops before and after; faint
PAT_FORMULA = pick("#d0d0d0", "#5a5a5d")  # the formula it came from, under it
PAT_LINE, PAT_ARM = pick("#d01010", "#dcdce0"), pick("#6080c0", "#7a9ae0")  # the loop, its handle lines
PAT_GRID, PAT_GRID_STRONG = pick("#eeeeee", "#444447"), pick("#d4d4d4", "#545457")
PAT_GRID_TEXT = pick("#aaaaaa", "#808084")
PAT_OWN = pick("#8a2be2", "#c39bff")  # slice unlinked by hand, Whole view

# --- Drawer
DRAWER_BG = pick("#f4f4f4", "#333336")  # around the board
BOARD = pick("#ffffff", "#3c3c3f")
AREA_NORMAL, AREA_EMPTY = pick("#d4d4d4", "#5a5a5e"), pick("#fbe4e4", "#5a3c3c")  # area colours: plain / left empty
AREA_HOVER = pick("#e8eef8", "#4a5060")  # the area under the mouse (when it has no colour)
BOARD_MIDDLE = pick("#7f8fb0")
BOARD_GRID_MAJOR, BOARD_GRID = pick("#9aa4b4", "#66707e"), pick("#dde3ec", "#48484c")
BOARD_EDGE = pick("#606060", "#8a8a8c")
PEEK_TEXT = pick("#000000", "#e2e2e4")  # shape name under its picture in a shape list
SWATCH_EDGE, SWATCH_EDGE_ON = pick("#909090", "#8a8a8e"), pick("#000000", "#ffffff")  # area colour boxes (picked)
STROKE_PICKED, POINT_PICKED = pick("#ff8c1a"), pick("#c05a00", "#ff8c1a")
OPEN_END, OPEN_END_EDGE = pick("#ff2020"), pick("#800000")  # red dots at a stroke's open ends
ERASE_BOX = pick("#d02020", "#ff5050")
STICK = pick("#d000d0", "#ff4dff")  # the mark where a point sticks
STICK_LINE = pick("#c070e0", "#d08cff")  # parts ending at that point; lighter so the mark stands out
STICK_GUIDE = pick("#dcb4ee", "#7a5a90")  # drawer's Circle guide: faint dotted copy of the touched stroke
LIST_LINE = pick("#e6e6e6", "#4a4a4e")  # the faint line under each row of the drawer's Layers list
MIRROR_SIDE = pick("#f0f0f2", "#36363a")  # Mirror: side that gets the copy
MIRROR_LINE = pick("#0097a7", "#26c6da")  # Mirror: the line it's mirrored across
TRACE_EDGE = pick("#e07000", "#ffa040")  # tracing picture's edge and corners while Move / size is on

# --- Small windows
TOOL_ROW, TOOL_HOVER = pick("#ffffff", "#2f2f31"), pick("#e5f3ff", "#3d4a5c")  # the drawing tools list
TOOL_PICKED = pick("#cce4f7", "#2f5a8a")
COMPANION_EDGE = pick("#8a8a8a", "#1e1e20")  # Draw on Domino: floating bar's thin edge
# Draw on Domino: remembered shapes = white line with orange dashes (blue blended with Domino's bar lines; user
# 2026-11-06)
COMPANION_OUTLINE = "#ff6a00"
COMPANION_OUTLINE_BACK = "#ffffff"
KNOB_ORANGE, KNOB_GREEN = pick("#f5a623"), pick("#7cc21b")  # Claw / Strum / Chop knobs
# Stir's Turn past a whole turn: each further turn's ring colour, then round again (user 2026-11-04)
KNOB_LAPS = (KNOB_GREEN, pick("#3d9be9", "#5aa9ef"), pick("#a15be0", "#b47ce8"), KNOB_ORANGE)
# the same turns backwards: darker shades, so -360 and +360 look apart
KNOB_LAPS_BACK = (pick("#4a7a0c", "#5c9412"), pick("#1d5f9c", "#2f78bd"), pick("#6a2fa3", "#8148bd"),
                  pick("#b06d00", "#c98410"))
KNOB_RING, KNOB_RING_FOCUS, KNOB_RING_OFF = pick("#bbb", "#6c6c70"), pick("#888", "#a0a0a4"), pick("#ccc", "#4f4f52")
KNOB_BODY, KNOB_BODY_OFF, KNOB_POINTER = pick("#555", "#252527"), pick("#aaa", "#4a4a4d"), pick("white", "#e2e2e4")
LOCK_ON, LOCK_OFF = pick("#333", "#e2e2e4"), pick("#aaa", "#6c6c70")  # Shares window's padlocks
TAB_TROUGH, TAB_THUMB = pick("#e2e2e2", "#333336"), pick("#a6a6a6", "#6c6c6f")  # the tab row's scrollbar
TAB_THUMB_HELD = pick("#7a7a7a", "#8a8a8e")
CHOP_BORDER, CHOP_GRID = pick("#bbb", "#5c5c5f"), pick("#e8e8e8", "#48484b")
CHOP_GRID_STRONG, CHOP_MIDDLE = pick("#bbb", "#6c6c70"), pick("#ddd", "#555558")
CHOP_MARK = pick("#b06d00", "#ffa040")  # where a note is cut
FMT_TAG, FMT_PLAIN = pick("#1060c0", "#7ab4ff"), pick("#888", "#9a9a9e")  # Format window: a code / plain text
FMT_PLAIN_BG = pick("#eee", "#45454a")
FMT_SPACE = pick("#cfe2ff", "#2f4a6a")  # spaces at the ends of a line
FMT_RETURN = pick("#8aa8d0", "#6a88b0")  # the ↵ at a line's end
FMT_BAD = pick("#c33", "#ff6b6b")
PASTE_USE, PASTE_OTHER = pick("#bfe0ff", "#2f4a6a"), pick("#e6e6e6", "#45454a")  # Paste from…: lines used / not used
PASTE_EMPTY = pick("#f0f0f0", "#3a3a3c")
IMG_PREVIEW_BG, IMG_BORDER = pick("black"), pick("#999", "#5c5c5f")  # Image window: behind the picture
IMG_HANDLE = pick("#dfe8f5", "#3d4a5c")  # the box to drag onto the piano roll
IMG_MARK, IMG_MARK_EDGE = pick("white"), pick("black")  # the corner mark on a picked colour
IMG_KEYS, IMG_KEY_BLACK = pick("#e8e8e8", "#b5b5b6"), pick("#222", "#212123")  # the small keyboards round the preview
IMG_DRAG = pick("#e02020", "#ff5050")  # the picture's box while dragged

# --- Hz bass window
HZ_BG = pick("white", "#3c3c3f")
HZ_ROW_BLACK = pick("#eef1f8", "#353538")
HZ_OCTAVE_LINE, HZ_ROW_LINE = pick("#c9c9c9", "#5a5a5d"), pick("#ececec", "#424245")
HZ_GRID_BAR, HZ_GRID_BEAT, HZ_GRID = pick("#707070", "#8a8a8c"), pick("#bdbdbd", "#57575a"), pick("#ececec", "#464649")
HZ_SHADE, HZ_SHADE_EDGE = pick("#d8d8d8", "#2a2a2c"), pick("#909090", "#707074")  # past the shape's end
HZ_KEYS, HZ_KEY_BLACK = pick("#fafafa", "#b5b5b6"), pick("#303030", "#212123")
HZ_KEY_LINE, HZ_KEY_TEXT = pick("#d0d0d0", "#8a8a8c"), pick("#222", "#363637")
HZ_EDGE = pick("#707070", "#656567")  # beside the keys, under the bar numbers
HZ_RULER = pick("#f3f3f3", "#434346")
HZ_DOT = pick("white")  # inside a slide's dot
HZ_RED = pick("#e02020", "#ff5050")  # the red tune line
HZ_FAINT = pick("#f0a0a0", "#8a5050")  # behind the red line: each repeat's own pitch
HZ_GREEN = pick("#18a048", "#3fcf6f")  # a note's exact tone, where each repeat would start
HZ_NOTE_BAR = pick("#bfe5cb", "#3d5e47")  # Hz shape window: each key's note, faint, from its hit to its end
HZ_NOTE_BAR_EDGE = pick("#7fc496", "#5f8a6b")  # its edge; touching notes stay apart
HZ_BEND = pick("#7a3cff", "#b08cff")  # the Bend tool: a note's own bend line and its points
HZ_WOBBLE = pick("#e08a00", "#ffb340")  # Sketch tool: wobble depth line of a picked piece
HZ_LABEL_BOX = pick("white", "#2f2f31")  # Sketch tool: box under a drag's label
HZ_SPEED = pick("#2f6fdc", "#5b9bff")  # Sketch tool: a wobble's speed strip (speed line and locks)
HZ_RAIL = pick("#0d8f80", "#3fd0bf")  # Quick detune's depth rail over the copies
HZ_UNMADE = pick("#8a8a8a", "#1f1f21")  # over what the preview hasn't made yet
AHEAD_UNMADE = pick("#8a8a8a", "#1f1f21")  # Rendered ahead: same grey, sparser dots
HZ_BAND_FIXED = (pick("#8ee0a4"), pick("#18a048"))
HZ_BAND_MIXED = (pick("#ffc27a"), pick("#c06000"))
HZ_LAYER_BG, HZ_LAYER_PICKED = pick("#f7f7f7", "#38383b"), pick("#dbe6fb", "#2f4466")  # layers strip; picked row
HZ_LAYER_MUTE, HZ_LAYER_SOLO = pick("#f0a030", "#d98a20"), pick("#e8d040", "#c9b230")  # M / S switched on
HZ_LAYER_OFF, HZ_LAYER_ON_TEXT = pick("#ececec", "#46464a"), pick("#000000", "#000000")
HZ_LAYER_SEP = pick("#a8a8ac", "#242426")  # the line between the layers list and the piano roll's keys
HZ_LAYER_DROP = pick("#2f6fd8", "#5b9bff")  # where a dragged layer row goes
# effect panes; the synth window has its own (synth_look.py)
FX_BG, FX_GRID = pick("white", "#3c3c3f"), pick("#e4e4e4", "#4a4a4d")
FX_OUTSIDE, FX_NOTES = pick("#f1f1f1", "#333336"), pick("#c8d6f5", "#3d4a66")
FX_REPEAT, FX_NAMES, FX_TEXT = pick("#dcdcdc", "#555558"), pick("#fafafa", "#434346"), pick("#999", "#a0a0a4")
FX_EDGE, FX_BOX, FX_POINT = pick("#707070", "#656567"), pick("#555", "#a0a0a4"), pick("white", "#3c3c3f")

# --- The window itself in the dark look (the light look keeps the system's own buttons and boxes)
WINDOW_BG, TEXT, TEXT_OFF = "#3a3a3c", "#e2e2e4", "#7c7c80"
FIELD_BG, TROUGH_BG = "#2f2f31", "#333336"
BUTTON_BG, BUTTON_HOT, BUTTON_DOWN = "#4a4a4d", "#57575a", "#424245"
EDGE, PICK_BG = "#5c5c5f", "#2f6fd0"
# light look for Tk's own buttons: Windows' colours (button_look.py)
LIGHT_PARTS = dict(window="#f0f0f0", text="#000000", text_off="#8c8c8c", field="#ffffff", trough="#e6e6e6",
                   button="#e1e1e1", hot="#e5f1fb", down="#cce4f7", edge="#adadad", pick="#0078d7", focus="#0078d7",
                   tick_hot="#e5f1fb", outline="#707070", hi="#ffffff", lo="#a0a0a0", lo2="#696969", tab="#e1e1e1")


def parts():
    """Window colours for the look in use."""
    if not DARK:
        return LIGHT_PARTS
    return dict(window=WINDOW_BG, text=TEXT, text_off=TEXT_OFF, field=FIELD_BG, trough=TROUGH_BG, button=BUTTON_BG,
                hot=BUTTON_HOT, down=BUTTON_DOWN, edge=EDGE, pick=PICK_BG, focus="#6d8fc7", tick_hot="#424245",
                outline="#9a9a9e", hi="#6a6a6e", lo="#2c2c2e", lo2="#1e1e20", tab=BUTTON_DOWN)


TITLED = set()  # open windows whose title bar is dark


def readable(colour):
    """Lightens a colour for the dark look (hue kept); light look: unchanged."""
    return lighter(colour) if DARK else colour


def apply_size(root):
    """Applies Settings → Look's Size, Font and Text size, once before any widget is made."""
    import tkinter
    from tkinter import font as tkfont
    global SANS, STEP, RUNNING, USUAL_FAMILY, USUAL_SIZE, SCREEN_DPI, WIDE
    size, family, text = RUNNING = read_size(), read_font(), read_text()
    STEP, WIDE = TEXT_STEPS[text], 1.0
    dpi = SCREEN_DPI = root.winfo_fpixels("1i")  # screen's dpi, before Size changes it
    try:
        usual = tkfont.nametofont("TkDefaultFont", root=root)
        USUAL_FAMILY, USUAL_SIZE = usual.actual("family"), usual.cget("size")
        if USUAL_SIZE < 0:
            USUAL_SIZE = round(-USUAL_SIZE * 72 / dpi)
    except tkinter.TclError:
        pass
    if family:
        SANS = family
    # Under Wine Tk's own fonts get the panels' family: the default there lacks signs like "→" (files/signs.py checks
    # only that family; user 2026-11-29).
    tk_family = family or (SANS if WINE else "")
    if tk_family or STEP or size != "system":
        for name in TK_FONTS:
            try:
                f = tkfont.nametofont(name, root=root)
            except tkinter.TclError:
                continue
            points = f.cget("size")
            if points < 0:  # some Linux setups give pixels: convert to points
                points = round(-points * 72 / dpi)
            f.configure(size=max(6, points + STEP), **({"family": tk_family} if tk_family else {}))
    if size != "system":
        root.tk.call("tk", "scaling", size / 100 * 96 / 72)
    WIDE = text_wider(root)


def text_wider(root):
    """How many times wider texts are than the Segoe UI 9 layout (never under 1)."""
    import tkinter
    from tkinter import font as tkfont
    sample = "Domino start  First note at tick 0  Output file  Generate"
    try:
        made = tkfont.Font(root=root, family="Segoe UI", size=9)
        if made.actual("family") == "Segoe UI":
            usual = made.measure(sample)
        else:  # Segoe UI missing: its width at 9 points, scaled to this screen
            usual = 284 * root.winfo_fpixels("1i") / 96
        return max(1.0, tkfont.nametofont("TkDefaultFont", root=root).measure(sample) / usual)
    except (tkinter.TclError, ZeroDivisionError):
        return 1.0


def apply(root):
    """Applies the dark look (or a button style) to every window once, before any widget; then apply_size. Plain Tk clam
    buttons: Windows' own can't be coloured."""
    from window import button_look
    apply_size(root)
    from tkinter import ttk
    st = ttk.Style(root)
    button_look.start(st)
    style = button_look.RUNNING
    if style == "system":
        return
    if not DARK:  # window grey = the system's own; plain Tk widgets keep it
        try:
            LIGHT_PARTS["window"] = "#%02x%02x%02x" % tuple(v >> 8 for v in root.winfo_rgb(root.cget("background")))
        except (ttk.tkinter.TclError, ValueError):
            pass
    p = parts()
    st.theme_use("clam")
    st.configure(".", background=p["window"], foreground=p["text"], fieldbackground=p["field"], bordercolor=p["edge"],
                 lightcolor=p["window"], darkcolor=p["window"], troughcolor=p["trough"], selectbackground=p["pick"],
                 selectforeground="#ffffff", insertcolor=p["text"], arrowcolor=p["text"], focuscolor=p["edge"])
    st.map(".", foreground=[("disabled", p["text_off"])], background=[("disabled", p["window"])])
    button_look.dress(st, "", style, p)
    for name in ("TCheckbutton", "TRadiobutton"):
        st.configure(name, indicatorbackground=p["field"], indicatorforeground=p["text"], upperbordercolor=p["edge"],
                     lowerbordercolor=p["edge"])
        st.map(name, background=[("active", p["tick_hot"])], indicatorbackground=[("pressed", p["button"]),
                                                                                   ("disabled", p["window"])])
    # half ticked = filled blue square (clam's own shows as a full ✕ with these colours)
    st.map("TCheckbutton", indicatorbackground=[("alternate", p["pick"]), ("pressed", p["button"]),
                                                ("disabled", p["window"])], indicatorforeground=[("alternate", p["pick"])])
    st.configure("TScrollbar", background=p["button"], lightcolor=p["button"], darkcolor=p["button"],
                 bordercolor=p["window"], gripcount=0)
    st.map("TScrollbar", background=[("active", p["hot"])])
    st.configure("TNotebook", background=p["window"])
    st.configure("TNotebook.Tab", background=p["tab"], lightcolor=p["tab"])
    st.map("TNotebook.Tab", background=[("selected", p["window"])], lightcolor=[("selected", p["window"])])
    st.configure("Treeview", background=p["field"], fieldbackground=p["field"], foreground=p["text"])
    st.map("Treeview", background=[("selected", p["pick"])], foreground=[("selected", "#ffffff")])
    st.configure("Treeview.Heading", background=p["button"])
    st.configure("TProgressbar", background=p["pick"], lightcolor=p["pick"], darkcolor=p["pick"])
    st.configure("TScale", background=p["button"])
    st.configure("TSeparator", background=p["edge"])
    if style != "plain" or button_look.RUNNING_EDGE != 1:
        button_look.put_on(root, st, "", style, p, t=button_look.RUNNING_EDGE)
    if not DARK:  # light look keeps the system's colours on plain Tk widgets
        return
    for key, value in (("*Background", WINDOW_BG), ("*Foreground", TEXT), ("*activeBackground", BUTTON_HOT),
                       ("*activeForeground", TEXT), ("*disabledForeground", TEXT_OFF), ("*selectBackground", PICK_BG),
                       ("*selectForeground", "#ffffff"), ("*insertBackground", TEXT), ("*highlightBackground", WINDOW_BG),
                       ("*highlightColor", EDGE), ("*troughColor", TROUGH_BG), ("*selectColor", FIELD_BG),
                       ("*Listbox.background", FIELD_BG), ("*Text.background", FIELD_BG),
                       ("*Entry.background", FIELD_BG), ("*TCombobox*Listbox.background", FIELD_BG),
                       ("*Menu.background", FIELD_BG), ("*Menu.activeBackground", PICK_BG)):
        root.option_add(key, value)
    root.configure(background=WINDOW_BG)  # the root was made before the defaults above: shows round the panes
    from window.synth_look import dark_title

    def title(e):
        w = e.widget
        if w not in TITLED and not w.wm_overrideredirect():
            TITLED.add(w)  # also a moment later: some windows kept a light title bar after the call at once
            w.bind("<Destroy>", lambda e: TITLED.discard(w) if e.widget is w else None, add="+")
            dark_title(w)  # at once too: a shorter white flash
            w.after(20, lambda: w.winfo_exists() and dark_title(w))
    for cls in (root.winfo_class(), "Toplevel"):  # the main window's class is the program's name, not Tk
        root.bind_class(cls, "<Map>", title, add="+")
