"""The track list's pictures and strips (moved out of track_list.py): a loaded MIDI's rows read exactly (row_mask,
small_mask, RowJob), the squares painted, shapes' tracks (shape_ids, moved_to), the main toolbar's Multiple tracks
toggle (build_onion, sync_onion), the strip under the list (build_strip), its picker (BehindWindow), cut_text."""
from collections import deque
import os
import threading
import time
import tkinter as tk
from tkinter import ttk

import numpy as np

from files.lang import tr
from roll import roll_loaded as RL
from roll.roll_draw import GHOST_BASE
from window import look
from window.widgets import Scrub, Tooltip, good, remember_place
from window.widgets_tips import greyed_why

TILE = 512  # px: block width a loaded MIDI's rows are read in; kept while the zoom stays
# the next blocks are read ahead in the background (user 2026-10-24: each new picture re-read every row, ~100 ms stops)
SQUARE = 256  # px: painting square size (rows, All tracks, Conductor)


def row_mask(lm, r, ax, bx, W, ch=None, chain=None, stop=lambda: False):
    """Track r's exact note colour groups (keys x W px; -1 none, False if unreadable or stopped). ch: one channel;
    chain: moved ticks."""
    t = lm.tracks[r]
    try:
        tab, _ = RL.exact_tab(lm, ax, bx, W, t.klo, t.khi - t.klo + 1, stop, tracks=(r,),
                              only=None if ch is None else {r: ch}, chain=chain)
    except Exception:  # a changed or gone file: keep the small picture
        RL.write_log_now()
        return False
    return False if tab is None else np.where(tab >= 0, tab // 32, -1).astype(np.int8)


def squares(o, n):
    """Square indexes showing pixels o..o+n-1, plus one more on each side (ready for scrolling)."""
    a, b = max(0, o) // SQUARE, max(0, o + n - 1) // SQUARE + 1
    return range(a, b), range(max(0, a - 1), b + 1)


def small_mask(lm, t, cx, aw, sx, chain=None):
    """row_mask from the small picture (or None). chain: moved ticks."""
    if not t.pic_cols:
        return None
    tpp = lm.ppq / sx  # ticks per pixel
    ta = (np.arange(aw) + cx) * tpp
    step = lm.G * t.pic_pf
    if chain:  # shown ticks -> where each column starts in the file
        from notes import loaded_view as LV
        edge = LV.file_edges(chain, np.concatenate([ta, [ta[-1] + tpp]]))
        ta, tb = edge[:-1], edge[1:]
        joined = bool(((tb - ta) >= step).all())
    else:
        tb = ta + tpp
        joined = tpp >= step
    c0 = np.floor((ta - t.pic_glo * lm.G) / step).astype(np.int64)
    c1 = np.maximum(np.ceil((tb - t.pic_glo * lm.G) / step).astype(np.int64), c0 + 1)
    on = np.flatnonzero((c1 > 0) & (c0 < t.pic_cols))
    if not len(on):
        return None
    a = np.clip(c0[on], 0, t.pic_cols - 1)
    end = int(np.clip(c1[on[-1]], 1, t.pic_cols)) if joined else int(a[-1]) + 1
    # unpack only the shown columns: whole tracks took most of the All tracks time at 2788 tracks (2026-10-28)
    a0 = int(a[0])
    b0 = a0 >> 3
    bits = np.unpackbits(t.pic[:, b0:(end + 7) >> 3], axis=1)[:, a0 - (b0 << 3):end - (b0 << 3)].astype(bool)
    a = a - a0
    got = np.logical_or.reduceat(bits, a, axis=1) if joined else bits[:, a]
    out = np.zeros((t.khi - t.klo + 1, aw), bool)
    out[t.pic_klo - t.klo:t.pic_klo - t.klo + len(got), on] = got
    return out


def strip_rows(mask, klo, span, inner):
    """row_mask squeezed to the pixel rows of a line (top key first, the highest colour group where keys share one);
    a line taller than the keys: a row per key."""
    k0, k1 = max(klo, 0), min(klo + len(mask), span)
    full = np.full((span, mask.shape[1]), -1, np.int8)
    if k1 > k0:
        full[k0:k1] = mask[k0 - klo:k1 - klo]
    top = full[::-1]
    if span <= inner:
        return top.copy()
    at = (np.arange(inner + 1) * span // inner).tolist()  # row by row: 9x faster than reduceat down the columns
    return np.stack([top[a:b].max(axis=0) for a, b in zip(at, at[1:])])


READERS = min(8, max(1, (os.cpu_count() or 2) // 2))  # threads reading rows (a dense view: 1.2 s on 1, 0.23 s on 8)
TIMED_BYTES = 1 << 20  # smaller blocks don't time the reading: fixed costs would skew it
HOLD_S = 0.1  # longest a redraw holds up the reading


class RowJob:
    """Reads blocks (track, block, channel or None) on background threads, the first asked first. want() swaps what is
    still to read (a scroll step loses nothing being read); stop gives up."""

    def __init__(self, lm, place, ax, look, chain=None):
        self.lm, self.place, self.ax, self.chain = lm, place, ax, chain  # chain: moved ticks (loaded_view)
        self.look = look  # (keys, pixel rows) strip_rows squeezes to
        self.lock = threading.Condition()
        self.todo, self.shown, self.wanted = deque(), set(), set()  # shown = the blocks on screen; wanted = + ahead
        self.busy, self.threads = set(), 0  # busy: the blocks being read
        self.stop = False
        self.held = 0.0  # no new block before this time: the window is drawing (its Python and theirs take turns)
        self.out = deque()  # ((track, block, channel), mask, look, its strip) read by TrackList.take_rows

    @property
    def done(self):
        return not self.threads

    def want(self, shown, ahead=()):
        with self.lock:
            got = {o[0] for o in self.out}
            self.shown = set(shown)
            self.wanted = self.shown.union(ahead)  # a block no longer in it stops being read
            self.todo = deque(k for k in (*shown, *ahead) if k not in self.busy and k not in got)
            most = READERS if RL.speed.loops() else 1  # plain Python only takes turns
            while self.threads < min(most, len(self.todo) + len(self.busy)):
                self.threads += 1
                threading.Thread(target=self.run, daemon=True, name="track rows").start()
            self.lock.notify_all()

    def run(self):
        while True:
            with self.lock:
                while self.todo and not self.stop:
                    rest = self.held - time.perf_counter()
                    if rest > 0:
                        self.lock.wait(rest)
                        continue
                    r, j, c = key = self.todo[0]
                    if key in self.shown or len(self.busy) < max(1, READERS // 2):  # ahead: half the threads
                        break
                    self.lock.wait()
                if self.stop or not self.todo:
                    self.threads -= 1
                    self.lock.notify_all()
                    return
                self.todo.popleft()
                self.busy.add(key)
            mask, look, strip, began = False, self.look, None, time.perf_counter()
            left = []  # filled once the reading was given up part way

            def stop():
                if self.stop or key not in self.wanted:
                    left.append(True)
                return bool(left)
            try:
                mask = row_mask(self.lm, r, self.ax, -float(j * TILE), TILE, c, self.chain, stop)
                if mask is not False:
                    strip = strip_rows(mask, self.lm.tracks[r].klo, *look)
                    size = RL.view_bytes(self.lm, (r,), self.ax, -float(j * TILE), TILE, self.chain)
                    if size >= TIMED_BYTES:  # one reader's speed beside the others, on this PC
                        rate, was = size / (time.perf_counter() - began), getattr(self.lm, "row_rate", None)
                        self.lm.row_rate = rate if was is None else was * 0.8 + rate * 0.2
            except Exception:  # (out of memory): the small picture stays, this reader goes on
                RL.write_log_now()
                mask = False
            finally:
                with self.lock:
                    self.busy.remove(key)
                    if not left:
                        self.out.append((key, mask, look, strip))
                    elif key in self.wanted:  # scrolled back meanwhile
                        self.todo.appendleft(key)
                    self.lock.notify_all()

    def hold(self, on):
        with self.lock:
            self.held = time.perf_counter() + HOLD_S if on else 0.0
            if not on:
                self.lock.notify_all()

    def wait_for(self, keys, seconds):
        """Waits until these blocks are read, at most so long."""
        keys, until = set(keys), time.perf_counter() + seconds
        with self.lock:
            while keys - {o[0] for o in self.out} and self.threads:
                left = until - time.perf_counter()
                if left <= 0:
                    return
                self.lock.wait(left)


MUTED_CODE = 1 << 12  # all_codes: a muted track's note (drawn faint, under the others)


def all_codes(lm, ax, bx, W, nk, order, faint, chain=None, stop=lambda: False):
    """Exact All tracks picture (keys 0..nk-1 x W px; MUTED_CODE for muted, -1 none, None if unreadable or
    stopped). order: tracks, top first."""
    try:
        tab, _ = RL.exact_tab(lm, ax, bx, W, 0, nk, stop, tracks=order, faint=faint, chain=chain)
    except Exception:  # a changed or gone file: keep the small pictures
        RL.write_log_now()
        return None
    if tab is None:
        return None
    group = tab // 32
    return np.where(tab < 0, -1, np.where(group >= GHOST_BASE, MUTED_CODE, group)).astype(np.int16)


class AllJob:
    """all_codes for blocks j0..j1 (SQUARE px each), read on a background thread."""

    def __init__(self, lm, place, ax, j0, j1, nk, order, faint, chain=None):
        self.lm, self.place, self.ax, self.j0, self.j1, self.nk = lm, place, ax, j0, j1, nk
        self.order, self.faint, self.chain = order, faint, chain
        self.out, self.done, self.stop = None, False, False

    def run(self):
        self.out = all_codes(self.lm, self.ax, -float(self.j0 * SQUARE), (self.j1 - self.j0 + 1) * SQUARE, self.nk,
                             self.order, self.faint, self.chain, lambda: self.stop)
        self.done = True


def shape_ids(shapes, owners):
    """id() of the shapes numbered in owners (numbers shift on delete)."""
    return {id(shapes[i]) for i in np.unique(owners).tolist() if 0 <= i < len(shapes)}


def moved_to(shapes, owners, slots, ids, slot):
    """Track to highlight: slot while it holds any of the shapes' notes, else the one with most, None if none (user
    2026-10-26: the highlight jumped at every edit)."""
    return moved_on(notes_on(shapes, owners, slots, ids), slot)


def notes_on(shapes, owners, slots, ids):
    """(tracks, note counts) of these shapes, done once for all tracks asking."""
    known = [i for i, sh in enumerate(shapes) if id(sh) in ids]
    on = slots[np.isin(owners, known)] if known else slots[:0]
    return np.unique(on, return_counts=True)


def moved_on(got, slot):
    """moved_to's answer from notes_on's (tracks, counts)."""
    where, counts = got
    if not len(where):
        return None
    if slot in set(where.tolist()):
        return slot
    return int(where[counts.argmax()])


def old_owners(old, muted, behind):
    """{track: shape numbers with notes on it}, for muted or picked automatic tracks. old: rows, track in column 4,
    shape in 5."""
    want = {m[0] if isinstance(m, tuple) else m for m in muted}
    for k, v in behind.items():
        want |= set(v) | ({k} if k is not None else set())
    want = sorted(s for s in want if 0 <= s < (1 << 32))  # automatic tracks only (ids handed out again)
    if not want or not len(old):
        return {}
    sub = old[np.isin(old[:, 4], want)]
    if not len(sub):
        return {}
    key = np.unique(sub[:, 4].astype(np.int64) * (1 << 31) + sub[:, 5])  # shape numbers stay below 2^31
    out = {}
    for s, i in zip((key >> 31).tolist(), (key & ((1 << 31) - 1)).tolist()):
        out.setdefault(s, []).append(i)
    return out


def build_onion(app, parent):
    """Toolbar Multiple tracks toggle + ▾ list (user 2026-10-23: on = picked tracks show faintly behind the highlighted
    one, off = that track alone). Greyed with no highlighted track."""
    b = ttk.Checkbutton(parent, text=tr("tracks.onion"), variable=app.onion, style="Toolbutton")
    Tooltip(b, tr("tracks.onion_tip"))
    from window.tool_picker import arrow_picture  # drawn arrow (the ▾ letter sat left and low)
    pics = arrow_picture(app.scale), arrow_picture(app.scale, look.ICON_OFF)
    more = ttk.Menubutton(parent, image=(pics[0], "disabled", pics[1]), style="Toolbutton")
    more.pics = pics  # keep the pictures, or Tk drops them
    menu = tk.Menu(more, tearoff=False)
    tl = lambda: app.track_list  # noqa: E731  (made after the toolbar)
    # All tracks first (user 2026-10-26: the list's All tracks row does the same)
    menu.add_command(label=tr("tracks.onion_all"), command=lambda: tl().show_all())
    menu.add_separator()
    menu.add_command(label=tr("tracks.onion_previous"), command=lambda: tl().behind_near(-1))
    menu.add_command(label=tr("tracks.onion_next"), command=lambda: tl().behind_near(1))
    menu.add_command(label=tr("tracks.onion_pick"), command=lambda: tl().open_picker())
    menu.add_command(label=tr("tracks.onion_alike"), command=lambda: tl().behind_alike())
    more.config(menu=menu)
    Tooltip(more, tr("tracks.onion_more_tip"))
    return b, more


def sync_onion(app):
    on = getattr(app, "track_list", None) is not None and app.track_list.current is not None
    # also the strip's Show multiple tracks (picks belong to a track, 2026-10-26)
    for w in tuple(getattr(app, "onion_parts", ())) + tuple(getattr(app, "strip_parts", ())):
        w.state(["!disabled"] if on else ["disabled"])
        greyed_why(w, tr("tracks.why_onion"))  # greyed controls say why
    tl = getattr(app, "track_list", None)
    if tl is not None and tl.picker:
        tl.picker.fill()


def build_strip(app, parent, tl):
    """Strip above the track list: Show multiple tracks + Faint [n] % (snap is the toolbar's, user 2026-10-23)."""
    strip = ttk.Frame(parent, padding=(2, 2))
    b = ttk.Button(strip, text=tr("tracks.show_multiple"), command=tl.open_picker)
    b.pack(side="left")
    Tooltip(b, tr("tracks.show_multiple_tip"))
    app.strip_parts = (b,)
    sync_onion(app)
    lb = ttk.Label(strip, text=tr("tracks.faint"))
    lb.pack(side="left", padx=(10, 4))
    e = ttk.Entry(strip, textvariable=tl.faint_var, width=4, justify="center")
    e.pack(side="left")
    pc = ttk.Label(strip, text="%")
    pc.pack(side="left", padx=(2, 0))
    e.bind("<Return>", lambda ev: (tl.on_faint(e), "break")[1])
    e.bind("<FocusOut>", lambda ev: tl.on_faint(e))
    Scrub(app, [(e, tl.faint_var, lambda: tl.on_faint(e))], (5, 20, 1), 0, 100, label=lb,
          no_undo=True)
    for w in (lb, e, pc):
        Tooltip(w, tr("tracks.faint_tip"))
    good(e)
    return strip


class BehindWindow(tk.Toplevel):
    """Show multiple tracks picker: which tracks show faintly behind the current one. Not modal: changes apply at
    once."""

    def __init__(self, tl):
        app = tl.app
        super().__init__(app)
        self.tl = tl
        self.title(tr("tracks.picker_title"))
        self.transient(app)
        box = ttk.Frame(self, padding=8)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=tr("tracks.picker_hint"), foreground=look.HINT, wraplength=round(260 * app.scale),
                  justify="left").pack(anchor="w", pady=(0, 6))
        row = ttk.Frame(box)
        row.pack(fill="both", expand=True)
        self.list = tk.Listbox(row, selectmode="multiple", exportselection=False, activestyle="none", height=14,
                               width=26)
        sb = ttk.Scrollbar(row, orient="vertical", command=self.list.yview)
        self._drag = None
        self._drag_y = 0
        # Scrolled under a still mouse (held past the edge): the rows going by are crossed too.
        self.list.config(yscrollcommand=lambda *a: (sb.set(*a), self.sweep(self._drag_y)))
        self.list.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.list.bind("<ButtonPress-1>", self.press)
        self.list.bind("<B1-Motion>", self.drag)
        self.list.bind("<ButtonRelease-1>", self.let_go)
        self.list.bind("<Double-Button-1>", self.press)  # a quick second click toggles again
        btns = ttk.Frame(box)
        btns.pack(fill="x", pady=(8, 0))
        ttk.Button(btns, text=tr("tracks.picker_all"), command=lambda: self.set_all(True)).pack(side="left")
        ttk.Button(btns, text=tr("tracks.picker_none"), command=lambda: self.set_all(False)).pack(side="left",
                                                                                                 padx=(4, 0))
        ttk.Button(btns, text=tr("tracks.picker_close"), command=self.close).pack(side="right")
        self.bind("<Escape>", lambda e: self.close())
        # Ctrl+A = All, Ctrl+/ too, Ctrl+\ = None (user 2026-10-31: Tk's own key only highlighted rows). "break": not
        # the main window's Select all.
        for keys, on in (("<Control-a> <Control-A> <Control-slash>", True), ("<Control-backslash>", False)):
            for k in keys.split():
                self.bind(k, lambda e, on=on: (self.set_all(on), "break")[1])
                self.list.bind(k, lambda e, on=on: (self.set_all(on), "break")[1])
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.slots = []
        self.fill()
        remember_place(self, "tracks_picker")

    def fill(self):
        """Refill the rows, keeping the picks selected."""
        tl, lb = self.tl, self.list
        slots = [int(s) for s in tl.tracks()]
        top = lb.yview()[0]
        lb.config(state="normal")
        lb.delete(0, "end")
        for row, slot in enumerate(slots):
            text = f"{tl.name_of(row)}  ·  {tl.channel_of(slot)}"
            lb.insert("end", tr("tracks.picker_current", name=text) if slot == tl.current else text)
            if slot == tl.current:
                lb.itemconfig(row, foreground=look.HINT)
            if slot in tl.behind:
                lb.selection_set(row)
        self.slots = slots
        lb.yview_moveto(top)
        lb.config(state="normal" if tl.current is not None else "disabled")  # All tracks has nothing to pick for

    def press(self, e):
        """A click toggles a row; dragging sets every row crossed (user 2026-10-23: one by one was tedious)."""
        lb = self.list
        lb.focus_set()
        i = lb.nearest(e.y)
        if i < 0 or i >= len(self.slots):
            return "break"
        on = not lb.selection_includes(i)
        (lb.selection_set if on else lb.selection_clear)(i)
        self._drag, self._drag_y = (on, i), e.y
        self.picked()
        return "break"

    def drag(self, e):
        if self._drag is None:
            return "break"
        self._drag_y = e.y
        lb = self.list
        if e.y < 0:  # past the top / bottom: scroll
            lb.yview_scroll(-1, "units")
        elif e.y > lb.winfo_height():
            lb.yview_scroll(1, "units")
        self.sweep(e.y)
        return "break"

    def sweep(self, y):
        """While dragging: every row from the last one to the one at height y set like the first."""
        if self._drag is None:
            return
        on, last = self._drag
        lb = self.list
        i = lb.nearest(y)
        if i == last or i < 0:
            return
        a, b = sorted((last, i))
        for k in range(a, b + 1):
            (lb.selection_set if on else lb.selection_clear)(k)
        self._drag = (on, i)
        self.picked()

    def let_go(self, e):
        """No "break": Tk's own let-go stops its scrolling past the edge."""
        self.sweep(e.y)
        self._drag = None

    def picked(self):
        self.tl.set_behind({self.slots[i] for i in self.list.curselection() if i < len(self.slots)})

    def set_all(self, on):
        self.tl.set_behind(set(self.slots) if on else set())

    def close(self):
        self.tl.picker = None
        self.destroy()


def cut_text(text, room, measure):
    """Text cut to fit room px, followed by "…"."""
    if measure(text) <= room:
        return text
    def fits(k):
        return measure(text[:k] + "…") <= room
    # guess the cut from letter widths (each measured once), then check exactly, halving if off
    w, k = measure("…"), 0
    for c in text[:-1]:
        w += measure(c)
        if w > room:
            break
        k += 1
    if fits(k) and (k + 1 >= len(text) or not fits(k + 1)):
        return text[:k] + "…"
    lo, hi = 0, len(text) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure(text[:mid] + "…") <= room:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "…"
