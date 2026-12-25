"""Joined letters + right-to-left order for the text tool (Arabic, Persian, Urdu, Hebrew; Hindi, Thai... joined).
Two optional packages: uharfbuzz (joins letters, reads font files) and python-bidi (Unicode's right-to-left rules).
Without them the text tool draws as before: letters one by one, left to right (available() is False).
Loaded only when first asked for (never at start).

Only lines that need it go through here (needs_shaping): a line of Latin / Chinese / Japanese / emoji keeps the
text tool's own letter-by-letter layout, exactly as before."""
import bisect
import re
import unicodedata

_state = {}

# Scripts that join, reorder or stack: (first, last, name). Right-to-left letters are found by direction too.
_SCRIPTS = sorted([
    (0x0590, 0x05FF, "Hebr"), (0xFB1D, 0xFB4F, "Hebr"), (0x0600, 0x06FF, "Arab"), (0x0750, 0x077F, "Arab"),
    (0x0870, 0x08FF, "Arab"), (0xFB50, 0xFDFF, "Arab"), (0xFE70, 0xFEFF, "Arab"), (0x0700, 0x074F, "Syrc"),
    (0x0860, 0x086F, "Syrc"), (0x0780, 0x07BF, "Thaa"), (0x07C0, 0x07FF, "Nkoo"), (0x0800, 0x083F, "Samr"),
    (0x0840, 0x085F, "Mand"), (0x0900, 0x097F, "Deva"), (0xA8E0, 0xA8FF, "Deva"), (0x0980, 0x09FF, "Beng"),
    (0x0A00, 0x0A7F, "Guru"), (0x0A80, 0x0AFF, "Gujr"), (0x0B00, 0x0B7F, "Orya"), (0x0B80, 0x0BFF, "Taml"),
    (0x0C00, 0x0C7F, "Telu"), (0x0C80, 0x0CFF, "Knda"), (0x0D00, 0x0D7F, "Mlym"), (0x0D80, 0x0DFF, "Sinh"),
    (0x0E00, 0x0E7F, "Thai"), (0x0E80, 0x0EFF, "Laoo"), (0x0F00, 0x0FFF, "Tibt"), (0x1000, 0x109F, "Mymr"),
    (0xA9E0, 0xA9FF, "Mymr"), (0xAA60, 0xAA7F, "Mymr"), (0x1780, 0x17FF, "Khmr"), (0x19E0, 0x19FF, "Khmr"),
    (0x1800, 0x18AF, "Mong"), (0x1900, 0x194F, "Limb"), (0x1950, 0x197F, "Tale"), (0x1980, 0x19DF, "Talu"),
    (0x1A00, 0x1A1F, "Bugi"), (0x1A20, 0x1AAF, "Lana"), (0x1B00, 0x1B7F, "Bali"), (0x1B80, 0x1BBF, "Sund"),
    (0x1BC0, 0x1BFF, "Batk"), (0x1C00, 0x1C4F, "Lepc"), (0xA800, 0xA82F, "Sylo"), (0xA840, 0xA87F, "Phag"),
    (0xA880, 0xA8DF, "Saur"), (0xA900, 0xA92F, "Kali"), (0xA930, 0xA95F, "Rjng"), (0xA980, 0xA9DF, "Java"),
    (0xAA00, 0xAA5F, "Cham"), (0xAA80, 0xAADF, "Tavt"), (0xAAE0, 0xAAFF, "Mtei"), (0xABC0, 0xABFF, "Mtei"),
    (0x10A00, 0x10A5F, "Khar"), (0x11000, 0x11FFF, "Brah"), (0x1E900, 0x1E95F, "Adlm")])
_FIRSTS = [s[0] for s in _SCRIPTS]
_RTL = {"R", "AL", "AN"}
# Letter turn / Flip turn each on its own spot (user 2026-11-12). Cursive scripts join letters; headline scripts hang
# whole words on one line; other scripts: one letter group each.
_CURSIVE = {"Arab", "Syrc", "Nkoo", "Mong", "Mand", "Adlm"}
_HEADLINE = {"Deva", "Beng", "Guru"}


def _load():
    if "ok" not in _state:
        try:
            import uharfbuzz
            from bidi.bidi import get_display_inner
            _state.update(ok=True, hb=uharfbuzz, display=get_display_inner)
        except Exception:
            _state["ok"] = False
    return _state["ok"]


def available():
    """True when both packages load."""
    return _load()


# Oldest versions the text tool works with (spiderweb.py PIP_SPEC asks for these).
LOWEST = (("uharfbuzz", (0, 57)), ("python-bidi", (0, 6)))


def too_old():
    """pip names of installed packages older than LOWEST (only versions are read, nothing is loaded; an old python-bidi
    looks installed but lacks the parts used here, so the check is by version, not presence)."""
    import importlib.metadata as md
    out = []
    for pip, lowest in LOWEST:
        try:
            got = tuple(int(n) for n in re.findall(r"\d+", md.version(pip))[:2])
        except (md.PackageNotFoundError, ValueError):
            continue
        if got < lowest:
            out.append(pip)
    return out


_LEVEL = re.compile(r"Level\(\s*(\d+),?\s*\)")


def levels(text, base=None):
    """Each letter's direction level (even = left to right, odd = right to left); base "L" / "R" forces the line's
    direction."""
    if not text or not _load():
        return [0] * len(text)
    out = rust_levels(text, base)
    return out if out is not None else _python_levels(text, base)


def rust_levels(text, base=None):
    """Levels from python-bidi's debug text; None when that text's shape changed."""
    try:
        info = _state["display"](text, base, True)
        part = info[info.index("levels:"):info.index("paragraphs:")]
        per_byte = [int(n) for n in _LEVEL.findall(part)]
        out, at = [], 0
        for ch in text:
            out.append(per_byte[at])
            at += len(ch.encode("utf-8"))
        return out if at == len(per_byte) else None
    except (ValueError, IndexError, TypeError):
        return None


def _python_levels(text, base):
    from bidi import algorithm as alg
    st = alg.get_empty_storage()
    lv = alg.get_base_level(text) if base is None else alg.PARAGRAPH_LEVELS[base]
    st["base_level"], st["base_dir"] = lv, ("L", "R")[lv]
    alg.get_embedding_levels(text, st)
    for step in (alg.explicit_embed_and_overrides, alg.resolve_weak_types, alg.resolve_neutral_types,
                 alg.resolve_implicit_levels):
        step(st, False)
    return [c["level"] for c in st["chars"]]


def visual_order(lv):
    """Typed-order indexes in display order (Unicode rule L2)."""
    order = list(range(len(lv)))
    odd = [n for n in lv if n % 2]
    if not odd:
        return order
    for level in range(max(lv), min(odd) - 1, -1):
        i = 0
        while i < len(order):
            if lv[order[i]] < level:
                i += 1
                continue
            j = i
            while j < len(order) and lv[order[j]] >= level:
                j += 1
            order[i:j] = order[i:j][::-1]
            i = j
    return order


def script_of(ch):
    """Script name of ch (from _SCRIPTS), or None."""
    o = ord(ch)
    i = bisect.bisect_right(_FIRSTS, o) - 1
    return _SCRIPTS[i][2] if i >= 0 and o <= _SCRIPTS[i][1] else None


def needs_shaping(line):
    """True if the line has a right-to-left letter or a letter of a joining script."""
    return any(unicodedata.bidirectional(ch) in _RTL or script_of(ch) for ch in line)


def caret_stops(line):
    """Caret stops (0 .. len) as in Windows' text boxes: none inside a mark, conjunct, skin tone or ZWJ sequence."""
    out = [0]
    for i in range(1, len(line)):
        ch, before = line[i], line[i - 1]
        if (unicodedata.category(ch)[0] == "M" or ch == "‍" or before == "‍"
                or 0x1F3FB <= ord(ch) <= 0x1F3FF
                or (unicodedata.combining(before) == 9 and unicodedata.category(ch) == "Lo"
                    and script_of(ch) is not None and script_of(ch) == script_of(before))):
            continue
        out.append(i)
    if line:
        out.append(len(line))
    return out


def line_rtl(line):
    """True if the line's first strong letter is right to left."""
    for ch in line:
        b = unicodedata.bidirectional(ch)
        if b == "L":
            return False
        if b in ("R", "AL"):
            return True
    return False


def _hb_font(font):
    """Joining-package font for a Font (kept on it); None when its file can't be read."""
    hf = getattr(font, "_hb", 0)
    if hf == 0:
        hf = None
        try:
            blob, index = font.hb_blob()
            if blob:
                hb = _state["hb"]
                face = hb.Face(blob, index & 0xFFFF)
                hf = hb.Font(face)
                if "fvar" in face.table_tags:  # variable font: dials set to the style the system draws.
                    hf.set_variations(_style_dials(face, font, index >> 16))
                hf = (hf, face.upem)
        except Exception:
            hf = None
        font._hb = hf
    return hf


def _style_dials(face, font, instance=0):
    """Dial settings (weight, width...) of the named style the system draws for this Font; no match: its weight."""
    insts = face.named_instances
    pick = insts[instance - 1] if 0 < instance <= len(insts) else None
    if pick is None:
        base = (face.get_name(16) or face.get_name(1) or "").casefold()
        want = font.family.casefold()
        for ni in insts:
            sub = (face.get_name(ni.subfamily_name_id) or "").casefold()
            if want == (base if sub == "regular" else f"{base} {sub}"):
                pick = ni
                break
    dials = {"wght": float(font.weight)}
    if pick is not None:
        dials = {ax.tag: float(v) for ax, v in zip(face.axis_infos, pick.design_coords)}
        if font.weight != 400 and "wght" in dials:  # bold asked: the weight wins.
            dials["wght"] = float(font.weight)
    return dials


def _kind(ch):
    """Run kind: a script name, "L" for other letters, None for marks, spaces, numbers, signs."""
    s = script_of(ch)
    if s:
        return s
    if unicodedata.category(ch)[0] == "M":
        return None
    return "L" if unicodedata.bidirectional(ch) in ("L", "R", "AL") else None


def shape_line(font, line, track=0.0, context=("", "")):
    """One line shaped in em units from x = 0; each run is shaped with the whole line around it, so letters join across
    a font change. Returns a dict: glyphs: (x, advance, contours, cluster), left to right; cells: (x0, x1, rtl) per
    character; rtl: line runs right to left; pieces: joined piece number per glyph; src: (font, glyph number or None,
    dx, dy) per glyph."""
    from notes.fonts import backup_font, no_width
    n = len(line)
    base = "R" if line_rtl(line) else "L"
    lv = levels(line, base)
    fonts, kinds = [], []
    for i, ch in enumerate(line):
        if i and (unicodedata.category(ch)[0] == "M" or no_width(ch)):
            f = fonts[-1]
        elif font.symbol or ch.isspace() or no_width(ch) or font.has(ch):
            f = font
        else:
            f = backup_font(font, ch) or font
        fonts.append(f)
        kinds.append(_kind(ch))
    first = next((k for k in kinds if k), "L")
    for i in range(n):
        kinds[i] = kinds[i] or (kinds[i - 1] if i else first)
    runs, start = [], 0
    for i in range(1, n + 1):
        if i == n or (lv[i], fonts[i], kinds[i]) != (lv[start], fonts[start], kinds[start]):
            runs.append((start, i))
            start = i
    run_of = [0] * n
    for r, (a, b) in enumerate(runs):
        run_of[a:b] = [r] * (b - a)
    shown = []
    for i in visual_order(lv):
        if not shown or shown[-1] != run_of[i]:
            shown.append(run_of[i])
    hb = _state["hb"]
    pre, post = context
    cps = [ord(ch) for ch in pre + line + post]
    off = len(pre)
    glyphs, x, prev = [], 0.0, None
    src, joins, run_at = [], [], []  # per glyph: source, joined to its left, run.
    for r in shown:
        a, b = runs[r]
        f, rtl = fonts[a], lv[a] % 2 == 1
        hf = _hb_font(f)
        if hf is None:
            items = [(i, f.glyph(line[i])[0], f.glyph(line[i])[1], 0.0, 0.0, None, 0) for i in
                     (range(b - 1, a - 1, -1) if rtl else range(a, b))]
        else:
            buf = hb.Buffer()
            buf.add_codepoints(cps, a + off, b - a)
            buf.guess_segment_properties()
            buf.direction = "rtl" if rtl else "ltr"
            hb.shape(hf[0], buf)
            u = hf[1]
            items = [(info.cluster - off, pos.x_advance / u, f.glyph_at(info.codepoint), pos.x_offset / u,
                      pos.y_offset / u, info.codepoint, int(info.flags) & 1)
                     for info, pos in zip(buf.glyph_infos, buf.glyph_positions)]
        flags = [it[6] for it in items]
        for k, (c, adv, conts, dx, dy, gid, _) in enumerate(items):
            joined = False
            if k and c == items[k - 1][0]:
                joined = True
            elif k and kinds[c] in _CURSIVE:  # the package's join flag: this glyph joins the letter before it.
                joined = bool(flags[k - 1] if rtl else flags[k])  # in right-to-left runs the flag sits on the glyph on
                # its right.
            elif k and kinds[c] in _HEADLINE:  # headline scripts: a word hangs together up to a space or sign.
                joined = _word(line[c]) and _word(line[items[k - 1][0]])
            if prev is not None and c != prev and not joined:  # no tracking between joined shapes.
                x += track  # Hebrew, Thai, spaces, numbers, signs: tracked like Latin (user 2026-11-12).
            src.append((f, gid, dx, dy))
            joins.append(joined)
            run_at.append(r)
            if dx or dy:
                conts = [[[px + dx, py + dy] for px, py in cont] for cont in conts]
            glyphs.append((x, adv, conts, c))
            x += adv
            prev = c
    pieces, p = [], -1
    for k in range(len(glyphs)):
        if not (k and joins[k] and run_at[k] == run_at[k - 1]):
            p += 1
        pieces.append(p)
    room = {}
    for gx, adv, _, c in glyphs:
        lo, hi = room.get(c, (gx, gx))
        room[c] = (min(lo, gx), max(hi, gx + adv))
    starts = sorted(room)
    cells = [None] * n
    for k, c in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else n
        x0, x1 = room[c]
        m = end - c
        for j in range(m):
            p0, p1 = x0 + (x1 - x0) * j / m, x0 + (x1 - x0) * (j + 1) / m
            cells[c + j] = (x0 + x1 - p1, x0 + x1 - p0, True) if lv[c] % 2 else (p0, p1, False)
    for i in range(n):
        if cells[i] is None:
            cells[i] = (0.0, 0.0, lv[i] % 2 == 1)
    return {"glyphs": glyphs, "cells": cells, "width": x, "rtl": base == "R", "pieces": pieces, "src": src}


def _word(ch):
    """Letter or mark (not a space, number or sign)."""
    return unicodedata.category(ch)[0] in "LM"


def cluster_parts(sl, n):
    """Letter groups as (first character, end, glyph numbers) in typed order; n = line length."""
    by = {}
    for k, g in enumerate(sl["glyphs"]):
        by.setdefault(g[3], []).append(k)
    starts = sorted(by)
    return [(c, starts[i + 1] if i + 1 < len(starts) else n, by[c]) for i, c in enumerate(starts)]


def piece_of(sl, line_len):
    """Joined piece number per character."""
    out = [0] * line_len
    for c, e, ks in cluster_parts(sl, line_len):
        out[c:e] = [sl["pieces"][ks[0]]] * (e - c)
    return out


def keep_form(font, line, sl, c, e, ks):
    """What a split letter group keeps (user: its joined shape); None if a glyph has no number. of: its characters;
    font: [family, weight, italic]; glyphs: [[family, number, x from left, dx, dy, advance]]; cells: rooms from its
    left; width; rtl"""
    x0 = min(sl["glyphs"][k][0] for k in ks)
    x1 = max(sl["glyphs"][k][0] + sl["glyphs"][k][1] for k in ks)
    gl = []
    for k in ks:
        f, gid, dx, dy = sl["src"][k]
        if gid is None:
            return None
        gx, adv, _, _ = sl["glyphs"][k]
        gl.append([f.family, int(gid), gx - x0, dx, dy, adv])
    cells = [[a - x0, b - x0, bool(r)] for a, b, r in sl["cells"][c:e]]
    return {"of": line[c:e], "font": [font.family, int(font.weight), bool(font.italic)], "glyphs": gl,
            "cells": cells, "width": x1 - x0, "rtl": bool(sl["cells"][c][2]),
            "pre": line[max(0, c - 5):c], "post": line[e:e + 5]}  # joining looks at 5 letters either side.


def kept_line(font, form):
    """shape_line's answer for a kept letter group (keep_form); None if the font settings changed since."""
    from notes.fonts import get_font
    if [font.family, int(font.weight), bool(font.italic)] != form["font"]:
        return None
    glyphs, src = [], []
    for fam, gid, gx, dx, dy, adv in form["glyphs"]:
        f = font if fam == font.family else get_font(fam, font.weight, font.italic)
        conts = f.glyph_at(gid)
        if dx or dy:
            conts = [[[px + dx, py + dy] for px, py in cont] for cont in conts]
        glyphs.append((gx, adv, conts, 0))
        src.append((f, gid, dx, dy))
    return {"glyphs": glyphs, "cells": [tuple(c) for c in form["cells"]], "width": form["width"],
            "rtl": form["rtl"], "pieces": [0] * len(glyphs), "src": src}
