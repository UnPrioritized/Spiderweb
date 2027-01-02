"""Mixed into App: Kestrel (GPU) starting + its Settings → Sound rows, and the soundfont picker (shared by
Built-in BASSMIDI, Kestrel and the Hz bass preview)."""

import math
import os
import threading
import time
from tkinter import filedialog, messagebox

from files import errors
from files.lang import tr, trn
from files.mathexpr import calc
from files.playback import BUILTIN, KESTREL
from files.synth import FONT_TYPES, Synth, SynthError, silent_list
from notes.hz_cc import set_auto_ring, typed_ring
from notes.hzbass import RING_MOST, has_cc
from window.app_playback import _same_opts, fonts_sig, kestrel_voices_top
from window.hz_preview import font_list
from window.widgets import bad, centre_over, good, read_number

RING_KEYS = (24, 36, 48, 60, 72, 84)  # keys measured for Auto's CC run-on (the longest counts)
SLOW_START_S = 15.0  # Use Built-in / Keep waiting offered after this (user 2026-10-28: 60 s nobody waits for; a normal
# start is 6-11 s with two soundfonts)
STUCK_START_S = 60.0  # start given up after this, with no answer
SHOW_START_MS = 300  # "Starting" window shows only after this; kept soundfonts start in ~20 ms
AGAIN_WAIT_MS = 400  # Kestrel number-box steps: restart once they stop this long


class KestrelSetup:
    """Kestrel (GPU) start and settings; mixed into App."""

    def make_kestrel(self):
        """Kestrel (GPU) out on the shared soundfonts, on BASS's sound device. Raises SynthError."""
        from files import kestrel
        from files.kestrel import KestrelOut
        self.font_failed = None
        fonts = font_list(self.hz_preview)
        if not fonts:
            raise SynthError("synth.no_font")
        made, self._kestrel_made = self._kestrel_made, None
        if made is not None:
            out, err, for_fonts = made
            if for_fonts == fonts and (out is None or _same_opts(out.opts, self.kestrel_opts)):
                if err is not None:
                    raise err
                errors.note("Kestrel (GPU)", f"{len(fonts)} soundfont(s)")
                # Lower it by itself may have changed while it started
                out.k.set_lower(self.kestrel_opts["lower"])
                out.opts["lower"] = self.kestrel_opts["lower"]
                return out
            if out is not None:  # soundfonts or settings changed meanwhile: started again
                out.close()
        if kestrel.start_blocked():  # stuck in the drivers: opening would wait forever. Play shows a box; an Hz note
            # only the status line.
            self.status.config(text=tr("ks.blocked_status"))
            raise SynthError("ks.blocked_status")
        loaded = kestrel.kept_for(fonts, self.kestrel_opts["card"])
        if loaded is None:  # reading takes seconds: never on the window's thread
            if self._kestrel_job is None:
                self.kestrel_first(False, play=False)
            raise SynthError("ks.still_starting")
        self.busy(tr("app.opening_kestrel"))
        try:
            if self.synth is None:
                self.synth = Synth()
            top = loaded.voices_top(self.kestrel_opts["block"])
            if top is not None and top < self.kestrel_opts["voices"]:
                self.kestrel_lowered(top)  # before opening: never a refused open first
            try:
                out = KestrelOut(self.synth, fonts, loaded=loaded, **self.kestrel_opts)
            except SynthError as e:
                top = kestrel_voices_top(e)
                if top is None or top >= self.kestrel_opts["voices"]:
                    raise
                self.kestrel_lowered(top)
                out = KestrelOut(self.synth, fonts, loaded=loaded, **self.kestrel_opts)
            errors.note("Kestrel (GPU)", f"{len(fonts)} soundfont(s)")
            self.kestrel_ok = True  # it works here: read-ahead may start
            return out
        except kestrel.QueueBusy:  # a card check or piece holds the queue: never waited for here
            if self._kestrel_job is None:
                self.kestrel_first(False, play=False)
            raise SynthError("ks.still_starting") from None
        finally:
            self.busy(None)

    def card_news(self, job):
        """Start played on Kestrel's own card: missing = setting back to Automatic; failed = kept, said on the status
        line."""
        if job.get("card_gone") and self.kestrel_opts["card"] == job["card_gone"]:
            self.kestrel_card_gone(job["card_gone"])
        elif job.get("card_failed") and self.kestrel_opts["card"] == job["card_failed"]:
            self.status.config(text=tr("ks.card_failed", card=job["card_failed"].partition(":")[2]))

    def kestrel_card_gone(self, card):
        """The picked graphics card is gone: setting back to Automatic, said on the status line."""
        self.kestrel_opts["card"] = ""
        self.kestrel_vars["card"].set("")
        self.kestrel_top = None
        self.status.config(text=tr("ks.card_gone", card=card.partition(":")[2]))
        self.schedule_autosave()

    def kestrel_lowered(self, top):
        """Max voices above what this card takes: lowered to its top, with a message."""
        self.kestrel_top = top
        self.kestrel_vars["voices"].set(str(top))
        self.on_kestrel_opt("voices")
        messagebox.showinfo(tr("app.spiderweb_2"), tr("ks.voices_lowered", n=f"{top:,}"), parent=self)

    def kestrel_first(self, keep, play=True):
        """Start Kestrel on a thread, playing when ready (play False: only open). Small window meanwhile (user
        2026-10-27: the first Play froze the window for seconds)."""
        import tkinter as tk
        from tkinter import ttk
        from files import kestrel
        from files.kestrel import KestrelOut
        job = self._kestrel_job
        if job is not None:
            if play and not job["play"]:  # started for an Hz note: this Play takes it over
                job["play"] = True
            else:  # Play again while it starts = its X: no play, start given up
                job["close"]()
            return
        if kestrel.start_blocked():  # stuck in the drivers: waiting can't help (user 2026-11-29)
            self.kestrel_blocked(play, keep)
            return
        fonts = font_list(self.hz_preview)
        opts = dict(self.kestrel_opts)
        try:
            if self.synth is None:
                self.synth = Synth()
        except SynthError as e:
            messagebox.showerror(tr("app.spiderweb_2"), str(e))
            return
        synth = self.synth
        win = tk.Toplevel(self)
        win.withdraw()
        win.title(tr("app.spiderweb_2"))
        win.transient(self)
        win.resizable(False, False)
        box = ttk.Frame(win, padding=16)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=tr("app.opening_kestrel")).pack(anchor="w")
        bar = ttk.Progressbar(box, mode="indeterminate", length=280)
        bar.pack(fill="x", pady=(10, 0))
        bar.start(15)
        job = self._kestrel_job = {"play": play, "win": win, "out": None, "err": None, "gone": False,
                                   "began": time.perf_counter()}

        def closed():  # X = this start given up; Play starts another
            job["play"] = False
            job["gone"] = True
            if self._kestrel_job is job:
                self._kestrel_job = None
            if win.winfo_exists():
                win.destroy()
        job["close"] = closed
        win.protocol("WM_DELETE_WINDOW", closed)
        slow = ttk.Frame(box)  # shown after SLOW_START_S: the user picks, never waits on a limit
        ttk.Label(slow, text=tr("ks.slow_start")).pack(anchor="w", pady=(10, 4))
        buttons = ttk.Frame(slow)
        buttons.pack(anchor="e")

        def use_builtin():
            closed()
            self.midi_device.set(BUILTIN)
            self.start_play(keep)
        ttk.Button(buttons, text=tr("ks.use_builtin"), command=use_builtin).pack(side="left", padx=(0, 6))
        def keep_waiting():  # an answer given: no "timed out" later
            job["waiting"] = True
            slow.pack_forget()
        ttk.Button(buttons, text=tr("ks.keep_waiting"), command=keep_waiting).pack(side="left")
        centre_over(win, self)

        def show():  # shown only when it takes a while (no flash on kept soundfonts)
            if not job["gone"] and self._kestrel_job is job and win.winfo_exists():
                win.deiconify()
        self.after(SHOW_START_MS, show)

        def work():
            try:
                # kept soundfonts are not read again; a broken one is named by its reading
                loaded = kestrel.loaded_for(fonts, opts["card"])
                if loaded.card_why == "missing":  # picked card gone: Kestrel's own pick
                    job["card_gone"] = opts["card"]
                    opts["card"] = loaded.card
                elif loaded.card_why == "failed" and loaded.card_wanted == opts["card"]:  # the card can't start:
                # Kestrel's own pick this run, the setting kept, said once
                    job["card_failed"] = opts["card"]
                top = loaded.voices_top(opts["block"])
                if top is not None and top < opts["voices"]:  # lowered first: never a refused open
                    job["top"] = top
                    return
                job["out"] = KestrelOut(synth, fonts, loaded=loaded, **opts)
            except SynthError as e:
                job["err"] = e
            except Exception as e:  # anything else: said like a failed start
                job["err"] = SynthError("playback.kestrel_failed", err=e)
        thread = threading.Thread(target=work, daemon=True)
        thread.start()

        def done():
            waited = time.perf_counter() - job["began"]
            if thread.is_alive() and not job["gone"]:
                if kestrel.start_blocked():  # this start or an earlier one stuck in the drivers
                    play_was = job["play"]
                    closed()
                    self.kestrel_blocked(play_was, keep)
                    self.after(500, done)  # its synth closed if it comes later
                    return
                if waited > SLOW_START_S and not job.get("slow") and win.winfo_exists():
                    job["slow"] = True
                    slow.pack(fill="x")
                if waited > STUCK_START_S and not job.get("waiting"):  # backstop: nobody answered, given up
                    play_was = job["play"]
                    closed()
                    self.kestrel_failed(SynthError("playback.kestrel_failed", err="timed out"), quiet=not play_was)
                    self.after(500, done)  # its synth closed when it comes
                    return
                self.after(30, done)
                return
            if job["gone"]:  # given up: a start still on its way is closed when it ends
                if thread.is_alive():
                    self.after(500, done)
                    return
                if job["out"] is not None:
                    job["out"].close()
                if self.midi_device.get() != KESTREL:  # another out picked: frees what Kestrel loaded
                    kestrel.let_go()
                self.card_news(job)  # said anyway: else the next start sends the soundfonts again
                return
            self._kestrel_job = None
            if win.winfo_exists():
                win.destroy()
            self.card_news(job)
            if self.midi_device.get() != KESTREL or not self.winfo_exists():
                if job["out"] is not None:
                    job["out"].close()
                kestrel.let_go()
                return
            if job["err"] is not None and (getattr(job["err"], "cancelled", False)
                                           or font_list(self.hz_preview) != fonts):
                # soundfonts changed while it started: started again with the new ones
                if job["play"]:
                    self.kestrel_first(keep)
                return
            if job["out"] is not None and self.out.handle is not None and self.out.name == KESTREL:
                job["out"].close()  # opened another way meanwhile: only one Kestrel may stay open
                if job["play"] and not self.player.running:
                    self.start_play(keep)
                return
            top = job.get("top") or kestrel_voices_top(job["err"])
            if top is not None and top < self.kestrel_opts["voices"]:
                self.kestrel_lowered(top)  # started again on the kept soundfonts
                if job["play"]:
                    self.kestrel_first(keep)
                return
            if job["err"] is not None:  # said in plain words, with a way on
                self.kestrel_failed(job["err"], play=job["play"], keep=keep, quiet=not job["play"])
                return
            self.kestrel_ok = True  # it works here: read-ahead may start
            self.read_ahead()
            self._kestrel_made = (job["out"], job["err"], fonts)
            if job["play"] and not self.player.running:
                self.start_play(keep)
            elif job["err"] is None:  # no play: opened as after one, so the next Play starts at once
                self.out.open(KESTREL)
        self.after(30, done)

    def kestrel_blocked(self, play, keep):
        """Kestrel stuck in the drivers: a Play gets the restart box; a note without a Play only the status line."""
        from files import kestrel
        if play:
            self.kestrel_failed(SynthError("playback.kestrel_failed", err=kestrel.BLOCKED_ERR), play=True, keep=keep)
        else:
            self.status.config(text=tr("ks.blocked_status"))

    def ask_room(self, parent, title, err, builtin, again):
        """Soundfonts that may not fit in the PC's memory (user 2027-01-02: asked, the need is only a guess): builtin()
        or, after Load anyway, again()."""
        from files.kestrel import load_anyway
        from window.load_midi import ask_choice
        answer = ask_choice(parent, title, str(err),
                            [("builtin", tr("ks.use_builtin")), ("anyway", tr("ks.load_anyway")),
                             ("cancel", tr("ks.cancel"))], icon="warning")
        if answer == "builtin":
            builtin()
        elif answer == "anyway":
            load_anyway(err.fonts)
            again()

    def play_builtin(self, keep=False):
        self.midi_device.set(BUILTIN)
        self.start_play(keep)

    def kestrel_failed(self, err, play=False, keep=False, during=False, quiet=False):
        """Kestrel failed or stopped: plain reason and the ways on (user 2026-10-28: old graphics cards and drivers are
        common, never fail silently). quiet: opened for an Hz note, not a Play: only the status line (user 2027-01-02:
        a box at every note touched dropped the drag)."""
        from files.kestrel import drop_loaded_soon, plain_reason
        from window.load_midi import ask_choice
        # card part made again at the next try; soundfonts stay read. Never waits.
        drop_loaded_soon()
        why = plain_reason(err)
        errors.note("Kestrel (GPU)", f"{'stopped' if during else 'failed'}: {err}")
        self.kestrel_ok = False  # nothing read ahead for a Kestrel that doesn't play, until it opens again
        self.drop_read_ahead()
        if quiet:
            self.status.config(text=tr("ks.silent_status"))
            return
        path = getattr(err, "path", None)
        if why == "ks.why_font" and path and not during:
            text = tr("ks.why_font") + "\n" + os.path.basename(path) + "\n\n" + tr("synth.pick_other")
            if messagebox.askyesno(tr("ks.fail_title"), text, parent=self) and self.pick_soundfont(path) and play:
                self.start_play(keep)
            return
        if getattr(err, "low_memory", False):
            self.ask_room(self, tr("ks.fail_title"), err, lambda: self.play_builtin(keep), lambda: self.kestrel_first(keep))
            return
        head = tr("ks.fail_during" if during else "ks.fail_start")
        reason = tr(why) if why.startswith("ks.") else str(err)
        text = f"{head}\n\n{reason}\n\n" + tr("ks.fail_details", err=str(err))
        answer = ask_choice(self, tr("ks.fail_title"), text,
                            [("builtin", tr("ks.use_builtin")), ("pick", tr("ks.pick_out")),
                             ("cancel", tr("ks.cancel"))], icon="warning")
        if answer == "builtin":
            self.midi_device.set(BUILTIN)
            if play or during:
                self.start_play(keep)
        elif answer == "pick":
            from window.settings_window import open_settings
            open_settings(self, "sound")

    def ask_soundfont(self, parent, title, replace=None):
        """Soundfont file picker over parent; the one picked replaces replace (else the top one). True = one picked."""
        cfg = self.hz_preview
        fonts = font_list(cfg)
        at = fonts.index(replace) if replace in fonts else 0
        path = filedialog.askopenfilename(
            parent=parent, title=tr(title),
            initialdir=os.path.dirname(fonts[at]) if fonts else None,
            filetypes=[(tr("hz.preview_fonts"), FONT_TYPES), (tr("hz.preview_all"), "*.*")])
        if not path:
            return False
        path = os.path.normpath(path)
        fonts[at:at + 1] = [path]
        self.set_soundfonts(fonts, again=True, added=[path], remake=False)
        return True

    def set_soundfonts(self, paths, again=False, added=(), remake=True):
        """Soundfont list changed: saves it and applies it. again: reopen all; added: new files (.sfz checked); remake:
        remake the Hz preview."""
        cfg = self.hz_preview
        paths = font_list({"font": "", "more_fonts": list(paths)})  # each file once, whatever its spelling
        cfg["font"], cfg["more_fonts"] = (paths[0] if paths else ""), paths[1:]
        self.schedule_autosave()
        self.soundfont_changed(again, added)  # Settings → Sound shows the new names
        if remake:
            self.remake_preview()
        if not self.player.running:  # stopped: Rendered ahead is redone with the new soundfonts
            self.ahead_play.mark_dirty()
            self.kick_ahead()

    def pick_soundfont(self, replace=None):
        """Pick a soundfont in place of replace (else the top one). True = one picked."""
        if not self.ask_soundfont(self, "app.pick_soundfont_title", replace):
            return False
        self.remake_preview()
        return True

    def remake_preview(self):
        """Hz preview remade with the soundfonts now set; none left = it goes off quietly."""
        hz = self.hz_window
        if hz is not None and not font_list(self.hz_preview):
            if hz.preview_on.get():
                hz.preview_on.set(False)
                hz.on_preview()
            return
        if hz is not None:
            if hz.settings_window and hz.settings_window.winfo_exists():
                hz.settings_window.remake()
            elif hz.preview_on.get():
                err = hz.preview.remake()
                if err:
                    hz.preview_failed(err)

    def ring_check(self, quiet=False):
        """Set Auto's CC run-on for the picked soundfont: remembered time, else measured in the background; 3 s until
        known. quiet: set only (settings read at start)."""
        cfg = self.hz_preview
        fonts = font_list(cfg)
        sig = fonts_sig(fonts)
        if sig is not None and cfg.get("ring_font") == sig:
            self.auto_ring_is(cfg["ring"], quiet)
            return
        self.auto_ring_is(None, quiet)
        synth = getattr(self, "synth", None)  # none yet while the settings are read at the start
        if (sig is None or synth is None or not synth.font_paths
                or [os.path.normpath(p) for p in synth.font_paths] != [os.path.normpath(p) for p in fonts]
                or synth.stale or getattr(self, "_ring_job", None) == sig):
            return
        self._ring_job, result = sig, []

        def work():
            try:
                result.append(synth.ring_after(RING_KEYS, RING_MOST))
            except SynthError:
                pass
        job = threading.Thread(target=work, daemon=True)
        job.start()

        def done():
            if job.is_alive():
                self.after(200, done)
                return
            self._ring_job = None
            if result and fonts_sig(font_list(cfg)) == sig and self.winfo_exists():
                cfg["ring"], cfg["ring_font"] = math.ceil(result[0] * 10 - 1e-9) / 10, sig  # rounded up to a tenth
                self.schedule_autosave()
                self.auto_ring_is(cfg["ring"])
        self.after(200, done)

    def auto_ring_is(self, seconds, quiet=False):
        """Auto's CC run-on is now this (None: unknown); Hz basses sending CC on Auto are remade."""
        if not set_auto_ring(seconds) or quiet:
            return
        if any(has_cc(sh.get("hz") or {}) and typed_ring(sh["hz"]) is None for sh in self.shapes):
            self.shapes_changed()  # also the Hz window's CC warning
        win = getattr(self, "hz_window", None)
        if win and win.settings_window:  # only its run-on box: a full sync mid-drag put the dragged note back
            win.settings_window.show_ring(win.target())

    def check_samples(self, paths):
        """Checks the sound files of picked .sfz fonts in the background; one warning per font with missing or
        unreadable samples. Only the newest pick speaks."""
        self._sample_check = getattr(self, "_sample_check", 0) + 1
        paths = [p for p in paths if p and p.lower().endswith(".sfz")]
        if not paths:
            return
        try:
            if self.synth is None:
                self.synth = Synth()
        except SynthError:
            return  # said when the synth is used
        synth, result, me = self.synth, [], self._sample_check

        def work():
            for path in paths:
                try:
                    result.append((path, synth.silent_samples(path, cancel=lambda: self._sample_check != me)))
                except OSError:
                    pass  # soundfont itself unreadable: the synth says so on opening
        job = threading.Thread(target=work, daemon=True)
        job.start()

        def done():
            if job.is_alive():
                self.after(200, done)
                return
            for path, (_, bad, refused) in result:
                if not bad or refused or self._sample_check != me or not self.winfo_exists():
                    continue
                try:
                    focus = self.focus_get()
                except KeyError:
                    focus = None  # a dropdown's list open: a Tk widget, unknown here
                messagebox.showwarning(
                    tr("synth.silent_title"),
                    trn("synth.silent", len(bad), name=os.path.basename(path), n=f"{len(bad):,}")
                    + "\n\n" + silent_list(path, bad),
                    parent=focus.winfo_toplevel() if focus else self)
        self.after(200, done)

    def on_kestrel_opt(self, key):
        """A Kestrel row in Settings → Sound changed: checked and saved; Lower it by itself applies at once, the rest at
        the next Play."""
        from files.kestrel import BLOCKS, CHOICES, DECIMALS, RANGES, VOICES_RANGE, read_voices
        var = self.kestrel_vars[key]
        if key == "voices":
            e = getattr(self, "kestrel_voices_entry", None)
            try:
                try:
                    v = read_voices(var.get())  # e.g. "300k", "1m"
                except ValueError:
                    v = int(round(float(calc(var.get()))))
                # not past the card's top once known
                if not VOICES_RANGE[0] <= v <= min(VOICES_RANGE[1], getattr(self, "kestrel_top", None) or 1 << 62):
                    raise ValueError
            except (ValueError, ZeroDivisionError, OverflowError):  # overflow: a huge pasted number
                if e is not None and e.winfo_exists():
                    bad(e)
                return
            if e is not None and e.winfo_exists():
                good(e)
            var.set(str(v))
        elif key == "block":
            v = BLOCKS[max(0, min(len(BLOCKS) - 1, int(var.get())))]
        elif key in RANGES:  # number boxes: whole numbers in range, else back to the one in use
            e = getattr(self, "kestrel_entries", {}).get(key)
            lo, hi = RANGES[key]
            v = read_number(var.get(), lo, hi, whole=True)
            if v is None:
                if e is not None and e.winfo_exists():
                    bad(e)
                return
            if e is not None and e.winfo_exists():
                good(e)
            var.set(str(v))
        elif key in DECIMALS:  # tenths, minus allowed ("-1", "-0.5"); else back to the one in use
            e = getattr(self, "kestrel_entries", {}).get(key)
            lo, hi = DECIMALS[key]
            try:
                v = round(float(calc(var.get())), 1) + 0.0  # + 0.0: -0.0 shown as 0
                if not lo <= v <= hi:
                    raise ValueError
            except (ValueError, ZeroDivisionError, OverflowError):
                if e is not None and e.winfo_exists():
                    bad(e)
                return
            if e is not None and e.winfo_exists():
                good(e)
            var.set(f"{v:g}")
        elif key in CHOICES:
            v = max(0, min(CHOICES[key] - 1, int(var.get())))
        elif key == "card":
            v = var.get()
        else:
            v = bool(var.get())
        if v == self.kestrel_opts[key]:
            return
        self.kestrel_opts[key] = v
        if key == "card":  # the old card's top doesn't hold for this one: learned again
            self.kestrel_top = None
        if key == "lower":
            self.lower_changed()
        if key == "lower" and self.out.name == KESTREL and self.out.handle:
            self.out.handle.k.set_lower(v)
        elif self.out.name == KESTREL and self.player.running:
            self.kestrel_again(wait=key == "voices" or key in RANGES or key in DECIMALS)
        errors.note("Kestrel (GPU)", ", ".join(f"{k} {v}" for k, v in self.kestrel_opts.items()))
        self.schedule_autosave()

    def kestrel_again(self, wait=False):
        """A Kestrel row changed while playing restarts playing with the new settings (user 2026-10-28: they never took
        effect until the next Play)."""
        job = getattr(self, "_again_job", None)
        if job is not None:
            self.after_cancel(job)
        self._again_job = None
        if getattr(self, "scrubbing", False) or getattr(self, "held_scrub", None) is not None:
            self._again_job = self.after(150, self.kestrel_again)
            return
        if wait:  # a number box's Up / Down / wheel steps: wait until they stop
            self._again_job = self.after(AGAIN_WAIT_MS, self.kestrel_again)
            return
        if self.out.name != KESTREL or not self.player.running:
            return
        live = self.out.handle
        if live is not None and _same_opts(live.opts, self.kestrel_opts):
            return
        self.stop_play()
        self.status.config(text=tr("ks.restarting"))
        self.start_play(keep=True)

    def take_kestrel_opts(self, opts):
        """The saved Kestrel settings, each checked; wrong ones = defaults."""
        from files.kestrel import BLOCKS, CHOICES, DECIMALS, KESTREL_DEFAULTS, RANGES, VOICES_RANGE
        for k, d in KESTREL_DEFAULTS.items():
            v = opts.get(k)
            if k == "limiter" and isinstance(v, bool):  # old on/off tick saved before 1.4.0: on = Balanced, off stays
            # off
                v = 2 if v else 0
            whole = isinstance(v, int) and not isinstance(v, bool)
            if k in DECIMALS:
                ok = isinstance(v, (int, float)) and not isinstance(v, bool) and DECIMALS[k][0] <= v <= DECIMALS[k][1]
                v = round(float(v), 1) + 0.0 if ok else v
            elif k == "voices":
                ok = whole and VOICES_RANGE[0] <= v <= VOICES_RANGE[1]
            elif k == "block":
                ok = v in BLOCKS and not isinstance(v, bool)
            elif k in RANGES:
                ok = whole and RANGES[k][0] <= v <= RANGES[k][1]
            elif k in CHOICES:
                ok = whole and 0 <= v < CHOICES[k]
            elif k == "card":
                ok = isinstance(v, str) and len(v) < 300
            else:
                ok = isinstance(v, bool)
            self.kestrel_opts[k] = v if ok else d
        for k, v in self.kestrel_opts.items():
            self.kestrel_vars[k].set(str(v) if k == "voices" or k in RANGES else f"{v:g}" if k in DECIMALS
                                     else BLOCKS.index(v) if k == "block" else v)
