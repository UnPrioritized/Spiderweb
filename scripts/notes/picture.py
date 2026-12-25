"""Pictures -> a grid of colour slots (the maths behind "image to notes"; no window, no notes yet).

load() reads a picture file (Pillow: PNG, JPG, WebP...; without it Tk: PNG / GIF) into linear-light colours + how see-through
each pixel is. cells() averages it down to the note grid (keys x steps), adjust() is brightness / contrast /
saturation, fit_palette() picks up to 16 colours for one or more pictures (several starts, detail-weighted,
locked colours kept), quantise() gives every cell a slot: spread blending (the error of each cell passed on to
its neighbours; cells unlike their surroundings keep their own colour = "keep details"), pattern blending or
none. Colours are matched by how the eye sees them (OKLab) and averaged the way light mixes (linear light).
Grids are rows x cols with row 0 = the picture's top; -1 = empty (see-through)."""

import base64
import hashlib
import os

import numpy as np

from files import speed

MOST_SAMPLES = 20_000_000  # cap on key rows x steps; past it the steps get coarser
MAX_SIDE = 2400  # bigger pictures are averaged down first (memory)

SUGGESTED = {  # Back to suggested: every value is a slider (user)
    "keys": 128, "steps": 8,  # steps: the most detail (user)
    "view": "fall", "colours": 15, "focus": 1.0, "blend": "spread", "strength": 1.0,
    "keep": 0.6, "sharpen": 0.0, "brightness": 0.0, "contrast": 0.0, "saturation": 0.0,
    "empty": True,  # see-through parts make no notes (False: keep the colour under them)
    "step": 1 / 48,  # one grid step, in beats
    "look": "flat", "outline": 1, "shade": True, "join": True,  # join also makes the notes
    # player window size and keys shown; outline px look thicker / thinner in the preview (user)
    "player_w": 1920, "player_h": 1080, "player_keys": 128,
    "by": "channel", "fmt": "",  # {n} = channel number or order; the format's name (empty = first)
    "use10": False,  # colour 10 on channel 10; pictures only (user)
}


# ------------------------------------------------------------------ reading a picture

def fingerprint(path):
    """File path -> SHA-1 hex digest of its bytes (same for a copy)."""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class Picture:
    """Picture: lin (linear colours), alpha (0..1, None = none), size (the file's width, height), path, sig."""

    def __init__(self, lin, alpha, size, path=None, sig=None):
        self.lin, self.alpha, self.size, self.path, self.sig = lin, alpha, size, path, sig

    @property
    def aspect(self):
        return self.size[0] / self.size[1]


def _ppm_pixels(data):
    """Tk's P6 image bytes (or base64 text, Tk 8.6) -> rows x cols x 3 uint8."""
    if isinstance(data, str):
        data = base64.b64decode(data)
    parts, pos = [], 0
    while len(parts) < 4:  # magic, width, height, maxval; Tk writes no # comments
        while data[pos:pos + 1].isspace():
            pos += 1
        end = pos
        while not data[end:end + 1].isspace():
            end += 1
        parts.append(data[pos:end])
        pos = end
    w, h = int(parts[1]), int(parts[2])
    raw = np.frombuffer(data, np.uint8, w * h * 3, pos + 1)
    return raw.reshape(h, w, 3)


def readable(path):
    """Can load() read this file here? Without Pillow only PNG / GIF; unopenable files count as readable."""
    if speed.pillow():
        return True
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return True
    return head == b"\x89PNG\r\n\x1a\n" or head[:3] == b"GIF"


def _has_alpha(path):
    """file may have see-through pixels: PNG with alpha or tRNS, or a GIF"""
    try:
        with open(path, "rb") as f:
            head = f.read(1 << 16)
    except OSError:
        return False
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return head[25] in (4, 6) or b"tRNS" in head
    return head[:3] == b"GIF"


def file_patterns():
    """file-picker patterns for what load() reads (Pillow's kinds, else Tk's)"""
    if speed.pillow():
        return "*.png *.jpg *.jpeg *.gif *.webp *.bmp *.tif *.tiff"
    return "*.png *.gif"


def load(path, tk_root):
    """Picture file path -> Picture; raises tk.TclError / OSError / ValueError if unreadable."""
    rgb, alpha = pixels(path, tk_root)
    h, w = rgb.shape[:2]
    # k x k blocks; a thin side stays as it is (a 1-pixel strip stays 1 wide)
    k = max(1, -(-max(w, h) // MAX_SIDE))
    ky, kx = min(k, h), min(k, w)
    lin = _shrink(rgb, ky, kx, to_lin(np.arange(256) / 255).astype(np.float32))
    if alpha is not None:
        alpha = _shrink(alpha, ky, kx)
    return Picture(lin, alpha, (w, h), path, fingerprint(path))


def pixels(path, tk_root):
    """Picture file -> (rows x cols x 3 uint8, alpha 0..1 or None); raises on unreadable files."""
    if speed.pillow():
        return _pillow_pixels(path)
    import tkinter as tk
    img = tk.PhotoImage(master=tk_root, file=path)
    try:
        w, h = img.width(), img.height()
        rgb = _ppm_pixels(tk_root.tk.call(img, "data", "-format", "ppm"))
        return rgb, (_alpha(img, tk_root, w, h) if _has_alpha(path) else None)
    finally:
        img = None


def _box_weights(n, m):
    """m x n averaging matrix; partly covered pixels count by their share"""
    edges = np.arange(m + 1) * (n / m)
    lo, hi = edges[:-1, None], edges[1:, None]
    i = np.arange(n)[None, :]
    wt = np.clip(np.minimum(hi, i + 1) - np.maximum(lo, i), 0, None)
    return wt / wt.sum(axis=1, keepdims=True)


def resized(rgb, alpha, w, h, under):
    """rgb + alpha (arrays) -> h x w x 3 uint8, averaged in linear light; see-through parts show the colour under (r, g,
    b 0..255)."""
    lin = to_lin(rgb.astype(np.float32) / 255)
    if alpha is not None:
        a = alpha[..., None].astype(np.float32)
        lin = lin * a + to_lin(np.array(under, np.float32) / 255) * (1 - a)
    ry, rx = _box_weights(lin.shape[0], h), _box_weights(lin.shape[1], w)
    out = np.einsum("yr,rcz,xc->yxz", ry, lin, rx, optimize=True)
    return np.clip(np.round(to_srgb(out) * 255), 0, 255).astype(np.uint8)


def _shrink(a, ky, kx, lut=None):
    """ky x kx block averages (edge leftovers cut); a strip at a time (memory); lut: uint8 -> linear light first"""
    h, w = a.shape[0] // ky * ky, a.shape[1] // kx * kx
    out = np.empty((h // ky, w // kx) + a.shape[2:], np.float32)
    band = max(1, (1 << 22) // (w * ky))  # rows made at once: about 4 M values
    for r in range(0, h // ky, band):
        part = a[r * ky:(r + band) * ky, :w]
        part = lut[part] if lut is not None else part.astype(np.float32)
        out[r:r + band] = part.reshape((-1, ky, w // kx, kx) + a.shape[2:]).mean(axis=(1, 3))
    return out


def _pillow_pixels(path):
    """First frame -> (rows x cols x 3 uint8, alpha 0..1 or None); 16-bit greys keep their top 8 bits."""
    from PIL import Image, ImageOps
    try:
        with Image.open(path) as im:
            kind = im.format
            im = ImageOps.exif_transpose(im)  # turn photos the way they're shown
            if im.mode.startswith("I") or im.mode == "F":
                raw = np.asarray(im)
                g = raw.astype(np.float64)
                g = np.clip(g // 256 if g.max() > 255 else g, 0, 255).astype(np.uint8)
                alpha, see = None, im.info.get("transparency")
                if isinstance(see, int) and (raw == see).any():  # the transparency is one grey value
                    alpha = (raw != see).astype(np.float32)
                return np.repeat(g[..., None], 3, axis=2), alpha
            if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
                a = np.array(im.convert("RGBA"))
                alpha = a[..., 3].astype(np.float32) / 255
                if kind == "GIF":  # GIF see-through colour becomes black (as Tk gave)
                    a[a[..., 3] == 0, :3] = 0
                return np.ascontiguousarray(a[..., :3]), (alpha if alpha.min() < 1 else None)
            return np.asarray(im.convert("RGB")), None
    except Image.DecompressionBombError as e:  # too big for Pillow: an OSError
        raise OSError(str(e))


def _alpha(img, tk_root, w, h):
    """Per-pixel see-through 0..1 (Tk 8.6: on a smaller copy, pixel by pixel)."""
    import tkinter as tk
    try:
        rows = tk_root.tk.call(img, "data", "-format", "default -colorformat argb")
        if isinstance(rows, str):
            text = rows.replace("{", " ").replace("}", " ")
        else:
            text = " ".join(r if isinstance(r, str) else " ".join(r) for r in rows)
        argb = np.frombuffer(bytes.fromhex(text.replace("#", "")), np.uint8)
        if argb.size == w * h * 4:
            a = argb.reshape(h, w, 4)[..., 0].astype(np.float32) / 255
            return a if a.min() < 1 else None
    except (tk.TclError, ValueError):
        pass
    k = max(1, -(-max(w, h) // 512))
    small = tk.PhotoImage(master=tk_root)
    tk_root.tk.call(small, "copy", img, "-subsample", k, k)
    sw, sh = small.width(), small.height()
    a = np.ones((sh, sw), np.float32)
    for y in range(sh):
        for x in range(sw):
            if small.transparency_get(x, y):
                a[y, x] = 0
    if a.min() == 1:
        return None
    return np.repeat(np.repeat(a, k, 0), k, 1)[:h, :w]


# ------------------------------------------------------------------ colour maths

def to_lin(c):
    """sRGB 0..1 -> linear light."""
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def to_srgb(c):
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                [0.0883024619, 0.2817188376, 0.6299787005]])
_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                [0.0259040371, 0.7827717662, -0.8086757660]])


def oklab(lin):
    """linear light -> OKLab (distances match how different colours look)."""
    return np.cbrt(np.clip(lin, 0, None) @ _M1.T) @ _M2.T


def hex_of(lin):
    """one linear colour -> "RRGGBB"."""
    return "%02X%02X%02X" % tuple(int(v * 255 + 0.5) for v in to_srgb(np.asarray(lin, float)))


def lin_of(hexs):
    """"RRGGBB" -> one linear colour."""
    return to_lin(np.array([int(hexs[i:i + 2], 16) for i in (0, 2, 4)], float) / 255)


def blur(a, r):
    """Box blur of radius r (edges repeat), any number of channels."""
    k = 2 * r + 1
    pad = ((r, r), (r, r)) + ((0, 0),) * (a.ndim - 2)
    c = np.pad(a, pad, mode="edge").cumsum(0).cumsum(1)
    c = np.pad(c, ((1, 0), (1, 0)) + ((0, 0),) * (a.ndim - 2))
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


# ------------------------------------------------------------------ the note grid

def grid_size(pic, keys, steps, view):
    """(rows, cols) for keys and steps; keeps the picture's shape."""
    if view == "roll":
        return keys, max(1, round(keys * pic.aspect)) * steps
    return max(1, round(keys / pic.aspect)) * steps, keys


def _edges(n, m):
    return np.linspace(0, n, m + 1).round().astype(int)


def cells(pic, rows, cols):
    """Picture -> rows x cols (linear colours, alpha or None); a finer grid repeats pixels."""
    a = pic.lin
    if rows > a.shape[0] or cols > a.shape[1]:
        ys = np.minimum((np.arange(rows) + 0.5) * a.shape[0] / rows, a.shape[0] - 1).astype(int)
        xs = np.minimum((np.arange(cols) + 0.5) * a.shape[1] / cols, a.shape[1] - 1).astype(int)
        al = None if pic.alpha is None else pic.alpha[ys][:, xs]
        return a[ys][:, xs].astype(float), al
    ys, xs = _edges(a.shape[0], rows), _edges(a.shape[1], cols)
    n = np.diff(ys)[:, None] * np.diff(xs)[None, :]
    s = np.add.reduceat(np.add.reduceat(a.astype(float), ys[:-1], 0), xs[:-1], 1)
    al = None
    if pic.alpha is not None:
        al = np.add.reduceat(np.add.reduceat(pic.alpha.astype(float), ys[:-1], 0), xs[:-1], 1) / n
    return s / n[..., None], al


def adjust(cl, brightness=0.0, contrast=0.0, saturation=0.0, sharpen=0.0):
    """Brightness / contrast / saturation -1..1 (in sRGB, like image editors), sharpen 0..1; all 0 = unchanged."""
    if not (brightness or contrast or saturation or sharpen):
        return cl
    c = to_srgb(cl)
    if brightness:
        c = c + brightness * 0.5
    if contrast:
        c = (c - 0.5) * (1 + contrast) ** 2 + 0.5 if contrast > 0 else (c - 0.5) * (1 + contrast) + 0.5
    if saturation:
        grey = c @ np.array([0.299, 0.587, 0.114])
        c = grey[..., None] + (c - grey[..., None]) * (1 + saturation)
    out = to_lin(np.clip(c, 0, 1))
    if sharpen:
        out = np.clip(out + sharpen * 1.6 * (out - blur(out, 1)), 0, 1)
    return out


def detail(cl, L=None):
    """How far each cell differs from its neighbours, relative to the average, capped at 3 (so one streak can't take
    colours from faces)."""
    L = oklab(cl) if L is None else L
    g = np.zeros(cl.shape[:2])
    g[1:] += np.sqrt(((L[1:] - L[:-1]) ** 2).sum(-1))
    g[:, 1:] += np.sqrt(((L[:, 1:] - L[:, :-1]) ** 2).sum(-1))
    m = g.mean()
    return np.minimum(g / m, 3.0) if m > 0 else np.ones_like(g)


def fit_palette(pictures, k, locked=(), tries=4, seed=1, samples=12000, init="spread", pick="look", start=(),
                tick=None):
    """pictures: [(cells, alpha, share, focus)] -> k linear colours; tick may raise Cancelled. share 1 = normal; focus
    0..1 = how much details count. locked: [(slot, colour)] kept. Pick "look" (how it looks), not "error" (picked worse
    colours)."""
    tick = tick or (lambda f: None)
    labs, lins, wts, whole = [], [], [], []
    for cl, al, share, focus in pictures:
        whole.append(oklab(cl))
        lab = whole[-1].reshape(-1, 3)
        w = (1 - focus) + focus * (0.2 + detail(cl, whole[-1]).reshape(-1))
        if al is not None:
            keep = al.reshape(-1) >= 0.5
            lab, w, lin = lab[keep], w[keep], cl.reshape(-1, 3)[keep]
        else:
            lin = cl.reshape(-1, 3)
        if len(w):
            labs.append(lab)
            lins.append(lin)
            wts.append(w / w.sum() * share)
    locked = [(s, np.asarray(c, float)) for s, c in locked if 0 <= s < k]
    if not labs:
        pal = np.zeros((k, 3))
        for s, c in locked:
            pal[s] = c
        return pal
    tick(0.05)
    lab, lin, wt = np.concatenate(labs), np.concatenate(lins), np.concatenate(wts)
    rng = np.random.default_rng(seed)
    look = None
    if pick == "look":  # judge tries by how the picture looks (blurred), not the group error
        look = [(L, oklab(blur(c, 2)), a) for L, (c, a, _, _) in zip(whole, pictures)]
    lab_all, lin_all = lab, lin
    if len(lab) > samples:
        sel = rng.choice(len(lab), samples, replace=False, p=None)
        lab, lin, wt = lab[sel], lin[sel], wt[sel]
    fixed = {s: oklab(c[None])[0] for s, c in locked}
    free = [s for s in range(k) if s not in fixed]
    p = wt / wt.sum()
    first = {s: oklab(np.asarray(c, float)[None])[0] for s, c in start if s in free}  # pasted starting point
    best, best_err = None, None
    for t in range(max(1, tries)):
        tick(0.1 + 0.7 * t / max(1, tries))
        cen = np.zeros((k, 3))
        for s, c in fixed.items():
            cen[s] = c
        if t == 0:
            for s, c in first.items():
                cen[s] = c
        have = list(fixed.values()) + (list(first.values()) if t == 0 else [])
        near = _dist2(lab, np.array(have)).min(1) if have else None
        for s in free:  # first guesses far from the ones taken
            if t == 0 and s in first:
                continue
            if near is not None and init == "spread":
                d = near * wt
                d = d / d.sum() if d.sum() > 0 else p
            else:
                d = p
            cen[s] = lab[rng.choice(len(lab), p=d)]
            have.append(cen[s])
            new = _dist2(lab, cen[s][None])[:, 0]
            near = new if near is None else np.minimum(near, new)
        free_a = np.array(free, int)
        for _ in range(25):
            grp = _argnearest(lab, cen)
            tot = np.bincount(grp, wt, k)[free_a]
            has = tot > 0
            if not has.any():
                break
            new = np.column_stack([np.bincount(grp, wt * lab[:, c], k)[free_a] for c in range(3)])[has] / tot[has, None]
            moved = float(np.abs(new - cen[free_a[has]]).max())
            cen[free_a[has]] = new
            if moved < 1e-4:
                break
        grp = _argnearest(lab, cen)
        if look is None:
            err = (((lab - cen[grp]) ** 2).sum(1) * wt).sum()
        else:
            err = 0.0
            for L, Lb, _a in look:
                tick(0.1 + 0.7 * (t + 0.5) / max(1, tries))
                g_ = _nearest(L, cen)
                err += float(np.sqrt(((blur(cen[g_], 2) - Lb) ** 2).sum(-1)).mean())
        if best_err is None or err < best_err:
            best, best_err = (cen.copy(), grp), err
    cen = best[0]
    grp = _nearest(lab_all, cen, lambda f: tick(0.8 + 0.2 * f))
    pal = np.zeros((k, 3))
    # each free colour = the plain average (linear light) of its cells; detail weights drift it to outline tones
    for s in range(k):
        if s in fixed:
            pal[s] = dict(locked)[s]
        elif (grp == s).any():
            pal[s] = lin_all[grp == s].mean(0)
        else:
            pal[s] = lin_all[rng.integers(len(lin_all))]
    return pal


def _dist2(lab, cen):
    """n x 3 colours, k x 3 centres -> n x k squared distances (no n x k x 3 array: memory)."""
    d = (lab[:, 0, None] - cen[None, :, 0]) ** 2
    for c in (1, 2):
        d += (lab[:, c, None] - cen[None, :, c]) ** 2
    return d


def _argnearest(lab, cen):
    """n x 3 colours -> index of each one's nearest centre (first of equal ones)."""
    fast = speed.loops()
    if fast:  # compiled loop: same numbers
        return fast.nearest(np.ascontiguousarray(lab, float), np.ascontiguousarray(cen, float))
    return _dist2(lab, cen).argmin(1)


def _nearest(lab, pal_lab, tick=None):
    """Nearest palette colour for each colour, in pieces (memory)."""
    flat = lab.reshape(-1, 3)
    out = np.empty(len(flat), np.int64)
    for i in range(0, len(flat), 65536):
        if tick:
            tick(i / len(flat))
        out[i:i + 65536] = _argnearest(flat[i:i + 65536], pal_lab)
    return out.reshape(lab.shape[:-1])


class Cancelled(Exception):
    """Raised by a tick when making a picture is cancelled."""


_BAYER = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) + 0.5) / 16 - 0.5


def quantise(cl, pal, blend="spread", strength=1.0, keep=0.6, alpha=None, empty=True, tick=None):
    """Every cell -> a palette slot index (-1 = see-through). blend: spread (error spread, Floyd-Steinberg), pattern
    (4x4), or none. strength 0..1. keep 0..1: how readily small details keep their own colour. tick(0..1) may raise
    Cancelled."""
    rows, cols = cl.shape[:2]
    pal_lab = oklab(pal)
    if blend == "pattern" and strength > 0:
        c = to_srgb(cl)
        b = _BAYER[np.arange(rows)[:, None] % 4, np.arange(cols)[None] % 4][..., None]
        step = np.sort(to_srgb(pal), 0)
        spread = float(np.median(np.diff(step, axis=0).max(1))) if len(pal) > 1 else 0.2
        idx = _nearest(oklab(to_lin(np.clip(c + b * strength * max(spread, 0.05), 0, 1))), pal_lab, tick)
    elif blend == "spread" and strength > 0:
        free = np.ones((rows, cols))
        if keep > 0:
            d = np.sqrt(((oklab(cl) - oklab(blur(cl, 2))) ** 2).sum(-1))
            free = 1 - np.clip((d - 0.075 * (1 - keep)) / 0.05, 0, 1)
        if alpha is not None and empty:
            free = free * (alpha >= 0.5)
        idx = _spread(cl, pal, pal_lab, strength, free, tick)
    else:
        idx = _nearest(oklab(cl), pal_lab, tick)
    if alpha is not None and empty:
        idx = np.where(alpha >= 0.5, idx, -1)
    return idx


def _spread(cl, pal, pal_lab, strength, free, tick=None):
    """Error spreading; cells on one slanted line (x + 2y the same) go together. A cell needs its left neighbour and the
    three above it done, so spread targets must stay on later lines."""
    rows, cols = cl.shape[:2]
    fast = speed.loops()
    lines = cols + 2 * (rows - 1)
    if fast:  # compiled loop: same lines, sums and picks; OKLab stays NumPy's
        a0, free = np.ascontiguousarray(cl, float), np.ascontiguousarray(free, float)
        pal, pal_lab = np.ascontiguousarray(pal, float), np.ascontiguousarray(pal_lab, float)
        idx, err = np.zeros((rows, cols), np.int64), np.zeros((rows, cols, 3))
        vals, clipped = np.zeros((min(rows, cols // 2 + 1), 3)), np.zeros((min(rows, cols // 2 + 1), 3))
        lab = np.zeros((0, 3))
        for line in range(lines + 1):  # one more line to finish the last one
            if tick and not line % 64:
                tick(line / lines)
            n = fast.spread_line(a0, free, pal, pal_lab, float(strength), idx, err, line, lab, vals, clipped)
            lab = oklab(clipped[:n])
        return idx
    a = cl.astype(float).copy()
    idx = np.zeros((rows, cols), int)
    for line in range(lines):
        if tick and not line % 64:
            tick(line / lines)
        ys = np.arange(max(0, (line - cols + 2) // 2), min(rows - 1, line // 2) + 1)  # x = line - 2y must stay inside
        # the grid
        if not len(ys):
            continue
        xs = line - 2 * ys
        c = np.clip(a[ys, xs], 0, 1)
        i = _nearest(oklab(c), pal_lab)
        idx[ys, xs] = i
        e = (a[ys, xs] - pal[i]) * (strength * free[ys, xs])[:, None]
        for dy, dx, f in ((0, 1, 7 / 16), (1, -1, 3 / 16), (1, 0, 5 / 16), (1, 1, 1 / 16)):
            yy, xx = ys + dy, xs + dx
            ok = (yy < rows) & (xx >= 0) & (xx < cols)
            if ok.any():
                a[yy[ok], xx[ok]] += e[ok] * f * free[yy[ok], xx[ok]][:, None]
    return idx


# ------------------------------------------------------------------ the placed picture (a custom shape)
# custom shape: notes as in custom.py (track = colour slot) + sh["picture"]: source and settings, so it opens without
# the file.

_RANGES = {"keys": (1, 256), "steps": (1, 8), "colours": (2, 16), "focus": (0, 1), "strength": (0, 1),
           "keep": (0, 1), "sharpen": (0, 1), "brightness": (-1, 1), "contrast": (-1, 1), "saturation": (-1, 1),
           "share": (0.1, 10), "step": (1 / 65536, 64), "outline": (0, 8), "player_w": (100, 20000),
           "player_h": (100, 20000), "player_keys": (1, 256)}
_CHOICES = {"view": ("fall", "roll"), "blend": ("spread", "pattern", "none"), "look": ("flat", "outlined"),
            "by": ("channel", "order")}
_FLAGS = ("empty", "shade", "join", "use10")


def clean_settings(s):
    """Saved settings -> all SUGGESTED keys; a broken value falls back to its suggested one."""
    out = dict(SUGGESTED, share=1.0)
    s = s if isinstance(s, dict) else {}
    for k, v in s.items():
        if k in _CHOICES and v in _CHOICES[k]:
            out[k] = v
        elif k in _FLAGS and isinstance(v, bool):
            out[k] = v
        elif k in _RANGES and isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v):
            lo, hi = _RANGES[k]
            out[k] = max(lo, min(hi, int(v) if isinstance(SUGGESTED.get(k), int) else float(v)))
    if isinstance(s.get("fmt"), str):
        out["fmt"] = s["fmt"][:100]
    pal = s.get("pal")
    if isinstance(pal, list) and 0 < len(pal) <= 16 and all(
            isinstance(h, str) and len(h) == 6 and all(c in "0123456789ABCDEFabcdef" for c in h) for h in pal):
        out["pal"] = [h.upper() for h in pal]
        lk = s.get("locked")
        if isinstance(lk, list):
            out["locked"] = sorted({k for k in lk if type(k) is int and 0 <= k < len(pal)})
    return out


def clean_picture(p):
    """sh["picture"] from a file -> cleaned copy, or None if invalid. file: path, relative when near the project; sig:
    fingerprint; size: width, height; grid: [steps, keys]; set: settings; id: name (copies share it)"""
    if not isinstance(p, dict) or not isinstance(p.get("file"), str) or not p["file"] or len(p["file"]) > 4096:
        return None
    try:
        steps, keys = (int(n) for n in p["grid"])
        w, h = (int(n) for n in p["size"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0 < steps <= 10 ** 7 and 0 < keys <= 256 and w > 0 and h > 0):
        return None
    sig = p.get("sig") if isinstance(p.get("sig"), str) and len(p.get("sig")) <= 64 else ""
    out = {"file": p["file"], "sig": sig, "size": [w, h], "grid": [steps, keys], "set": clean_settings(p.get("set"))}
    if isinstance(p.get("id"), str) and 0 < len(p["id"]) <= 32:  # which placed picture the image window changes
        out["id"] = p["id"]
    return out


def paths_for_file(shapes, folder, relative):
    """Shapes with picture paths made relative to folder (True: only pictures inside it, so a project moves with them)
    or whole again (False). Changed shapes are copies."""
    out = []
    for sh in shapes:
        p = sh.get("picture") if isinstance(sh, dict) else None
        if not p or not isinstance(p.get("file"), str):
            out.append(sh)
            continue
        f = p["file"]
        if relative and os.path.isabs(f):
            try:
                rel = os.path.relpath(f, folder)
            except ValueError:  # (another drive)
                rel = None
            if rel and not rel.startswith(".."):
                f = rel
        elif not relative and not os.path.isabs(f):
            f = os.path.normpath(os.path.join(folder, f))
        out.append(dict(sh, picture=dict(p, file=f)) if f != p["file"] else sh)
    return out


def grid_notes(grid, view, join=True):
    """Colour grid -> (rows, steps, keys). rows: (start, end, key row, velocity, slot) in grid steps, one per colour run
    on a key (join=False: one per cell); empty = -1, no note. Falling: steps bottom row first; piano roll: keys up."""
    a = grid[::-1].T if view == "fall" else grid[::-1]
    keys, steps = a.shape
    change = np.ones(a.shape, bool)
    if join:
        change[:, 1:] = a[:, 1:] != a[:, :-1]
    ks, ts = np.nonzero(change)  # (key by key, in time order)
    ends = np.full(len(ts), steps)
    same = ks[1:] == ks[:-1]
    ends[:-1] = np.where(same, ts[1:], steps)
    val = a[ks, ts]
    on = val >= 0
    rows = np.column_stack([ts, ends, ks, np.full(len(ts), 100), val])[on].astype(np.int64)
    return rows, steps, keys


def picture_shape(grid, info, b0, k0, step_beats, vel=127):
    """New placed picture from a colour grid: box from beat b0 and lowest key k0 up (step_beats: beats per grid step);
    info: sh["picture"] without grid. None if the grid has no colour."""
    from notes.custom import BOX_STROKE, box_frame, pack_notes
    rows, steps, keys = grid_notes(grid, info["set"]["view"], info["set"]["join"])
    if not len(rows):
        return None
    name = os.path.basename(info["file"])
    return dict(kind="custom", name=name, strokes=[dict(BOX_STROKE)], fill="empty", notes=pack_notes(rows),
                picture=dict(info, grid=[steps, keys]), vel0=vel, vel1=vel,
                pts=box_frame(b0, k0 - 0.5, b0 + steps * step_beats, k0 - 0.5 + keys))


def stored_grid(sh):
    """Colour grid back from the notes: keys x steps (key 0 = lowest), -1 = empty."""
    from notes.custom import unpack_notes
    steps, keys = sh["picture"]["grid"]
    rows = unpack_notes(sh["notes"])
    out = np.full((keys, steps), -1, np.int64)
    s, e = np.clip(rows[:, 0], 0, steps), np.clip(rows[:, 1], 0, steps)
    n = np.maximum(e - s, 0)
    if n.sum():
        at = np.repeat(np.cumsum(n) - n, n)
        ts = np.arange(n.sum()) - at + np.repeat(s, n)
        ks = np.repeat(np.clip(rows[:, 2], 0, keys - 1), n)
        out[ks, ts] = np.repeat(rows[:, 4], n)
    return out


def turned_notes(sh, ppq):
    """Notes of a turned / skewed picture: (start, end, pitch, velocity, slot) rows, kept flat (tilted notes would
    staircase). Key rows are sampled across the box one grid step at a time."""
    grid = stored_grid(sh)
    keys, steps = grid.shape
    (b0, p0), (b1, p1), (b2, p2) = sh["pts"]
    ub, up, vb, vp = b1 - b0, p1 - p0, b2 - b0, p2 - p0
    det = ub * vp - up * vb
    if abs(det) < 1e-12:
        return np.zeros((0, 5), np.int64)
    cb, cp = [b0, b1, b2, b1 + b2 - b0], [p0, p1, p2, p1 + p2 - p0]
    step = sh["picture"]["set"]["step"]
    lo_k, hi_k = int(np.ceil(min(cp))), int(np.floor(max(cp)))
    t0, n = min(cb), int(np.ceil((max(cb) - min(cb)) / step))
    if hi_k < lo_k or n < 1:
        return np.zeros((0, 5), np.int64)
    if (hi_k - lo_k + 1) * n > MOST_SAMPLES:  # coarser steps, so no notes get lost
        n = max(1, MOST_SAMPLES // (hi_k - lo_k + 1))
        step = (max(cb) - min(cb)) / n
    kk = np.arange(lo_k, hi_k + 1, dtype=float)[:, None]
    bb = t0 + (np.arange(n) + 0.5)[None, :] * step
    u = ((bb - b0) * vp - (kk - p0) * vb) / det
    v = (ub * (kk - p0) - up * (bb - b0)) / det
    inside = (u >= 0) & (u < 1) & (v >= 0) & (v < 1)
    col = np.clip((u * steps).astype(np.int64), 0, steps - 1)
    row = np.clip((v * keys).astype(np.int64), 0, keys - 1)
    a = np.where(inside, grid[row, col], -1)
    change = np.ones(a.shape, bool)
    change[:, 1:] = a[:, 1:] != a[:, :-1]
    ks, ts = np.nonzero(change)
    ends = np.full(len(ts), n)
    ends[:-1] = np.where(ks[1:] == ks[:-1], ts[1:], n)
    val = a[ks, ts]
    on = val >= 0
    start = np.round((t0 + ts * step) * ppq).astype(np.int64)
    end = np.round((t0 + ends * step) * ppq).astype(np.int64)
    out = np.column_stack([start, end, ks + lo_k, np.full(len(ts), 100), val])[on]
    return out[out[:, 1] > out[:, 0]]


def make(pic, s, pal=None):
    """One picture with settings s (SUGGESTED's keys) -> (grid, palette, cells). pal: the project's shared colours (None
    = fit to this picture alone)."""
    rows, cols = grid_size(pic, s["keys"], s["steps"], s["view"])
    cl, al = cells(pic, rows, cols)
    cl = adjust(cl, s["brightness"], s["contrast"], s["saturation"], s["sharpen"])
    if pal is None:
        pal = fit_palette([(cl, al, 1.0, s["focus"])], s["colours"])
    grid = quantise(cl, pal, s["blend"], s["strength"], s["keep"], al)
    return grid, pal, cl
