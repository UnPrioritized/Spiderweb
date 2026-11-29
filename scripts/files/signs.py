"""Signs the fonts can't draw (only under WINE, e.g. a phone with very few fonts): drawn as plain stand-ins instead
of an empty box or nothing ("→" -> "->", "▶" -> ">").

Each place that draws text is checked with its own font, by drawing every sign off screen the system's way (a sign
the system borrows from a linked font counts as drawn) and comparing it with the "missing" picture / nothing:
- message boxes: the system's message font (BOX); menus: its menu font (MENU);
- Tk's own widgets: the panels' font (WIDGETS; under Wine look.apply_size gives Tk's own named fonts that family
  too, so every Tk widget draws with it; Tk's default was the message font, which lacks far more: user 2026-11-29,
  a "→" the panel font draws had become "->"). Tk borrows signs from other fonts too, but not reliably (under Wine
  it took "▾" from a font that only draws a box there), so a sign this font can't draw is swapped even when Tk might
  have found it elsewhere: always readable.
Once at start. Real Windows / Linux / Mac: nothing here runs. SPIDERWEB_SIGNS_MISSING (signs, e.g. "→▶") pretends
those are missing everywhere (checks)."""

import ctypes
import os

from files.system import WINE, WINDOWS, wintypes

# The signs the program's texts and buttons use, with a plain stand-in each (ASCII only: no Tcl-special signs).
STAND_INS = {
    "→": "->", "←": "<-", "↔": "<->", "↕": "^v", "↑": "^", "↓": "v", "↗": "/", "↘": "v", "↵": "<-'",
    "▶": ">", "▸": ">", "◀": "<", "▾": "v", "▼": "v", "◇": "<>", "■": "#", "✓": "v", "✕": "x",
    "×": "x", "÷": "/", "±": "+/-", "−": "-", "–": "-", "—": "-", "…": "...", "•": "*", "·": "-", "⋅": "-",
    "∙": "-", "°": " deg", "≤": "<=", "≥": ">=", "⩽": "<=", "√": "sqrt", "∛": "cbrt", "⁻": "-", "⁺": "+",
    "∈": "in", "≡": "=", "♯": "#", "⚙": "*", "⠿": ":", "“": '"', "”": '"', "─": "-",
}
MISSING = "￿"  # (never in any font: drawn as the "missing" picture, a box or nothing)
TK_FACES = ("Segoe UI",)  # (the panels' font, look.SANS; install(faces) = Settings → Look's Font when picked)

WIDGETS, BOX, MENU = {}, {}, {}  # str.translate tables: {ord(sign): stand-in} (empty = nothing swapped)
TEXT_OPTIONS = ("-text",)  # (Tk widgets, canvas texts, tabs, headings)
BOX_OPTIONS = ("-message", "-detail")  # (message boxes)
MENU_OPTIONS = ("-label", "-accelerator")  # (menu items)


class LOGFONTW(ctypes.Structure):
    _fields_ = [("lfHeight", wintypes.LONG), ("lfWidth", wintypes.LONG), ("lfEscapement", wintypes.LONG),
                ("lfOrientation", wintypes.LONG), ("lfWeight", wintypes.LONG), ("lfItalic", wintypes.BYTE),
                ("lfUnderline", wintypes.BYTE), ("lfStrikeOut", wintypes.BYTE), ("lfCharSet", wintypes.BYTE),
                ("lfOutPrecision", wintypes.BYTE), ("lfClipPrecision", wintypes.BYTE),
                ("lfQuality", wintypes.BYTE), ("lfPitchAndFamily", wintypes.BYTE),
                ("lfFaceName", ctypes.c_wchar * 32)]


class NONCLIENTMETRICSW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("iBorderWidth", ctypes.c_int), ("iScrollWidth", ctypes.c_int),
                ("iScrollHeight", ctypes.c_int), ("iCaptionWidth", ctypes.c_int), ("iCaptionHeight", ctypes.c_int),
                ("lfCaptionFont", LOGFONTW), ("iSmCaptionWidth", ctypes.c_int), ("iSmCaptionHeight", ctypes.c_int),
                ("lfSmCaptionFont", LOGFONTW), ("iMenuWidth", ctypes.c_int), ("iMenuHeight", ctypes.c_int),
                ("lfMenuFont", LOGFONTW), ("lfStatusFont", LOGFONTW), ("lfMessageFont", LOGFONTW),
                ("iPaddedBorderWidth", ctypes.c_int)]


def _face(name):
    lf = LOGFONTW()
    lf.lfCharSet, lf.lfFaceName = 1, name[:31]  # (DEFAULT_CHARSET)
    return lf


def _not_drawn(lf, signs):
    """The signs font lf draws as the "missing" picture or as nothing (each drawn off screen with TextOutW, the
    way message boxes / menus are drawn)."""
    g = ctypes.windll.gdi32
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateBitmap.restype = wintypes.HBITMAP
    g.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    g.CreateFontIndirectW.restype = wintypes.HFONT
    g.CreateFontIndirectW.argtypes = [ctypes.POINTER(LOGFONTW)]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.PatBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    g.TextOutW.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int]
    g.GetBitmapBits.argtypes = [wintypes.HBITMAP, wintypes.LONG, ctypes.c_void_p]
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteDC.argtypes = [wintypes.HDC]
    lf = LOGFONTW.from_buffer_copy(lf)
    lf.lfHeight, lf.lfWidth, lf.lfQuality = -24, 0, 3  # (big enough to tell apart; NONANTIALIASED: 1-bit picture)
    size = 48
    dc = g.CreateCompatibleDC(None)
    bmp = g.CreateBitmap(size, size, 1, 1, None) if dc else None
    f = g.CreateFontIndirectW(ctypes.byref(lf)) if bmp else None
    if not f:
        if bmp:
            g.DeleteObject(bmp)
        if dc:
            g.DeleteDC(dc)
        raise OSError("no drawing")
    old_b, old_f = g.SelectObject(dc, bmp), g.SelectObject(dc, f)
    buf = ctypes.create_string_buffer(size * size // 8)

    def picture(s):
        g.PatBlt(dc, 0, 0, size, size, 0x00FF0062)  # (WHITENESS)
        g.TextOutW(dc, 4, 4, s, len(s))
        g.GetBitmapBits(bmp, len(buf), buf)
        return buf.raw
    try:
        nothing, missing = picture(""), picture(MISSING)
        return "".join(s for s in signs if picture(s) in (nothing, missing))
    finally:
        g.SelectObject(dc, old_f)
        g.SelectObject(dc, old_b)
        g.DeleteObject(f)
        g.DeleteObject(bmp)
        g.DeleteDC(dc)


def _system_fonts():
    """(menu font, message font) the system draws menus / message boxes with."""
    u = ctypes.windll.user32
    u.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    m = NONCLIENTMETRICSW()
    m.cbSize = ctypes.sizeof(m)
    if not u.SystemParametersInfoW(0x29, m.cbSize, ctypes.byref(m), 0):  # (SPI_GETNONCLIENTMETRICS)
        raise OSError("no system fonts")
    return m.lfMenuFont, m.lfMessageFont


def _once(text):
    return "".join(dict.fromkeys(text))


def find_missing(faces=TK_FACES):
    """(widgets, box, menu): the signs Tk's widgets (drawn with faces) / the message boxes / the menus can't draw
    (strs). A text swapped for a widget may also show in a box or menu: their own lists include the widgets'."""
    signs = "".join(STAND_INS)
    menu_font, box_font = _system_fonts()
    widgets = _once("".join(_not_drawn(_face(face), signs) for face in faces))
    return widgets, _once(_not_drawn(box_font, signs) + widgets), _once(_not_drawn(menu_font, signs) + widgets)


def _table(signs):
    return {ord(s): STAND_INS[s] for s in signs if s in STAND_INS}


def _swapped(res, both):
    """An options list ('-name', value, ...) with the signs swapped in the values of the options named."""
    out = list(res)
    for i in range(0, len(out) - 1, 2):
        if isinstance(out[i + 1], str):
            for names, table in both:
                if out[i] in names and table:
                    out[i + 1] = out[i + 1].translate(table)
    return tuple(out) if isinstance(res, tuple) else out


def _hook_tk():
    """Tk's option lists (every widget's text, menu items, message boxes) go through the swap."""
    import tkinter
    from tkinter import ttk
    both = ((TEXT_OPTIONS, WIDGETS), (BOX_OPTIONS, BOX), (MENU_OPTIONS, MENU))
    plain = tkinter.Misc._options
    tkinter.Misc._options = lambda self, cnf, kw=None: _swapped(plain(self, cnf, kw), both)
    formatted = ttk._format_optdict
    ttk._format_optdict = lambda optdict, script=False, ignore=None: _swapped(
        formatted(optdict, script, ignore), ((TEXT_OPTIONS, WIDGETS),))


def install(faces=TK_FACES):
    """Under WINE: finds the signs that can't be drawn and swaps them from now on (texts from tr too); faces = the
    font families Tk's widgets draw with. Returns the note for the logs ("" = nothing missing / not WINE). Never
    raises."""
    pretend = os.environ.get("SPIDERWEB_SIGNS_MISSING", "")
    if not pretend and not (WINE and WINDOWS):
        return ""
    try:
        widgets, box, menu = (pretend,) * 3 if pretend else find_missing(faces)
    except Exception as e:  # noqa: BLE001 (a check that fails: signs shown as before)
        return f"not checked ({type(e).__name__})"
    WIDGETS.update(_table(widgets))
    BOX.update(_table(box))
    MENU.update(_table(menu))
    if not (WIDGETS or BOX or MENU):
        return ""
    _hook_tk()
    shown = lambda t: "".join(chr(k) for k in t) or "-"  # noqa: E731
    return f"stand-ins: {shown(WIDGETS)} | message boxes {shown(BOX)} | menus {shown(MENU)}"
