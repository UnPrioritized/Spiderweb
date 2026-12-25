"""Mixed into App: Copy / Cut / Paste of shapes (the program's clipboard, shared text, Domino)."""

import copy
from files.domino_clip import FORMAT as DOMINO_FORMAT, on_clipboard
from files.share import FIND, LONG_LINE, ShareError, made_by, read_shapes, shapes_line, unpack
from files.clipboard import RAW, copy_count, get_text, put_text_and, registered
from window import big_ask
from roll.roll_shared import cached_path
from files import clipboard, errors, notes_clip
from notes.engine import merges_unmade
from tkinter import messagebox
from files.lang import tr, trn


class AppClip:
    def copy_selected(self, whole=False, cut=False):
        """Ctrl+C: shapes, curve, stroke or Tempo pane, whichever was picked. CC events kept only when picked by time;
        cut keeps them all."""
        if not whole and getattr(self, "key_pane", None) is self.tempo_pane:
            return self.tempo_pane.copy()
        if not whole and self.roll.curve_parts():
            return self.roll.copy_curve()
        if not whole and self.picked():
            return self.roll.copy_stroke(*self.picked())
        if self.sels:
            self.colour_edit_leave()  # a colour step open for editing: its rows come from the whole result
            shapes = [sh if cut else self.without_cc(sh)
                      for sh in copy.deepcopy([self.shapes[i] for i in sorted(self.sels)])]
            cols = self.copy_columns(sorted(self.sels))  # each colour's row, pasted as in Domino
            for i, sh in zip(sorted(self.sels), shapes):
                sh.pop("cols", None)
                if i in cols:
                    sh["cols"] = cols[i]
            self.put_clipboard(shapes)

    def put_clipboard(self, shapes, loaded=False, tempo=None):
        """shapes: what Ctrl+V pastes next. loaded: its boxes held a loaded MIDI's notes, which never go into a copy for
        other programs (said). tempo: Conductor changes copied with them."""
        self.cancel_copy()
        for sh in shapes:
            sh["into_from"] = self.project_token  # tracks belong to this project
        self.clipboard = shapes
        self.clip_kind = "shapes"
        self.shapes_stamp = self.copy_stamp()
        self.remember_clip()  # clipboard now older than this copy, even while its text is made
        if tempo is not None:
            tempo["with"], tempo["n"] = shapes, self.shapes_stamp
            self.tempo_clip = tempo
        msg = trn("app.copied_shape_s_ctrl_v_pastes", len(self.clipboard), n=len(self.clipboard))
        if tempo is not None:
            from window.track_tempo import count
            msg += trn("app.copied_tempo_too", count(tempo), n=count(tempo))
        also, domino, notes, why = [], None, None, ""
        # worked out once for both extras
        got = self.copy_music() if RAW and (self.copy_domino.get() or self.copy_notes.get()) else False
        if self.copy_domino.get():  # Settings → General: copies Domino notes beside it, never asks
            domino = self.domino_copy(quiet=True, got=got)
            if isinstance(domino, tuple):
                also.append((registered(DOMINO_FORMAT), domino[0]))
        if self.copy_notes.get():  # Spiderweb Notes for other programs (files/notes_clip.py)
            try:
                notes, why = self.notes_copy(got=got)
            except Exception as e:  # a failed notes copy still leaves the copy on the clipboard
                errors.write_log(type(e), e, e.__traceback__, "notes_copy")
                notes, why = None, "error"
            if notes:
                also.append((registered(notes_clip.NAME), notes))
            elif loaded and not why:
                why = "loaded"
        # shared text made on a thread (~1 s at millions of notes); a quick one is finished here
        from window.copy_wait import CopyJob
        job = CopyJob(self, lambda: shapes_line(shapes),
                      lambda j: self._copy_made(j, also, msg, domino, notes, why, loaded))
        if not job.quick():
            self._copy_job = job
            self.status.config(text=tr("app.copying_clip"))

    def _copy_made(self, job, also, msg, domino, notes, why, loaded):
        """Shared text made: onto the Windows clipboard with the extras, unless something newer went on it since the
        copy."""
        if getattr(self, "_copy_job", None) is job:
            self._copy_job = None
        if job.error is not None and not isinstance(job.error, MemoryError):
            raise job.error
        line = job.line
        if copy_count() != self.seen_clip:
            return self.status.config(text=msg)
        try:
            shared, extra = put_text_and(line, also) if line is not None else (False, False)
        except MemoryError:
            shared, extra = False, False
        self.remember_clip()
        if shared:
            if len(line) > LONG_LINE:
                msg += tr("app.too_long", chars=len(line))
        else:
            msg += tr("app.couldn_t_share_stuck" if clipboard.stuck() else "app.couldn_t_share")
        if isinstance(domino, tuple) and extra:
            self.own_domino_copy = self.seen_clip  # pasted straight back: its tempo isn't asked about
            msg += tr("app.copied_for_domino_too")
        elif domino:  # no room on the clipboard, or it would have asked or failed
            msg += tr("app.not_copied_for_domino")
        if notes and extra:
            msg += tr("app.copied_as_notes_too") + (tr("load.domino_short") if loaded else "")
        elif notes:  # made, but no room on the clipboard
            msg += tr("app.not_copied_as_notes_room")
        elif why:  # reasons: off Windows, too far apart, out of memory, error, loaded notes only
            msg += tr("app.not_copied_as_notes_" + why)
        self.status.config(text=msg)

    def cut_selected(self, whole=False):
        """Ctrl+X: copy what Ctrl+C takes, then delete it. whole: always the shapes (the menu's Cut)."""
        if not whole and getattr(self, "key_pane", None) is self.tempo_pane:
            return self.tempo_pane.cut()
        if not whole and self.roll.curve_parts():
            self.roll.copy_curve()
            return self.roll.delete_parts()
        if not whole and self.picked():
            self.roll.copy_stroke(*self.picked())
            return self.roll.delete_stroke(*self.picked())
        if self.sels:
            self.copy_selected(whole=True, cut=True)
            self.delete_selected(name=tr("app.cut"))

    def finish_copy(self):
        """Waits for a copy's shared text still being made, so paste never runs beside half a copy; closing keeps the
        copy too."""
        job = getattr(self, "_copy_job", None)
        if job is not None:
            job.finish()

    def cancel_copy(self):
        """Drops a copy still being made: something newer goes on the clipboard."""
        job = getattr(self, "_copy_job", None)
        self._copy_job = None
        if job is not None:
            job.drop()

    def copy_stamp(self):
        """Counts each copy up; the newer one wins in the track list's Ctrl+V."""
        self._copy_n = getattr(self, "_copy_n", 0) + 1
        return self._copy_n

    def remember_clip(self):
        """Marks the Windows clipboard as older than Spiderweb's last copy."""
        self.seen_clip = copy_count()

    def remember_own_copy(self):
        """Copy only Spiderweb keeps (stroke, curve): with "Ctrl+C also copies…" ticked, empties the Windows clipboard
        if it still holds our last copy (user 2026-10-20). Something copied elsewhere since stays."""
        self.drop_own_copy()
        self.remember_clip()

    def drop_own_copy(self):
        """The emptying alone, for Hz window and Conductor pane copies; piano roll paste unchanged."""
        self.cancel_copy()
        if RAW and (self.copy_domino.get() or self.copy_notes.get()) and copy_count() == self.seen_clip:
            clipboard.put_many([])  # through the module, so tests' pretend clipboard applies

    def shared_clip(self, shapes_only=False, quick=False):
        """Windows clipboard's shared line if put there after Spiderweb's last copy (by copy count, so the same line
        again counts); "" if busy or not answering; else None. shapes_only: pasteable shapes only. quick: remembers per
        copy count (menus)."""
        now = copy_count()
        if now == self.seen_clip:
            return None
        key = (now, shapes_only)
        memo = getattr(self, "_clip_memo", None)
        if quick and memo is not None and memo[0] == key:
            return memo[1]
        text = get_text()
        if text is None:
            self._clip_memo = (key, "") if clipboard.stuck() else None  # busy: not remembered; stuck: remembered
            return ""
        got = self._shared_answer(text, shapes_only)
        self._clip_memo = (key, got)
        return got

    def _shared_answer(self, text, shapes_only):
        """the line if it is a pasteable shared line, else None"""
        if not FIND.search(text):
            return None
        if shapes_only:
            try:
                got = unpack(text)
                if got["kind"] != "shapes":
                    return None
                with merges_unmade():  # only checks it can be pasted
                    read_shapes(got)
            except ShareError:
                return None
        return text

    def domino_newer(self):
        """True when Domino notes on the clipboard are newer than Spiderweb's last copy."""
        return RAW and copy_count() != self.seen_clip and on_clipboard()

    def paste_shared(self, text, at=None):
        """Pastes shapes shared as text (share.py); they become the copied shapes. Shapes left out or another version's
        line: a warning after pasting."""
        try:
            got = unpack(text)
            if got["kind"] == "drawing":
                messagebox.showinfo(tr("app.spiderweb_2"), tr("app.shared_drawing"), parent=self)
                return
            with merges_unmade():  # merged shapes' notes made only after the count is OK'd (can be millions)
                shapes, left = read_shapes(got)
        except ShareError as e:
            messagebox.showerror(tr("app.spiderweb_2"), tr("app.shared_newer") if e.why == "newer" else
                                 tr("app.shared_broken"), parent=self)
            return
        except MemoryError:
            messagebox.showerror(tr("app.spiderweb_2"), tr("big_ask.out_of_memory"), parent=self)
            return
        if not big_ask.ask_shapes(self, len(shapes)):
            return
        top = self.last_step()
        try:
            if not self.confirm_big(shapes):
                return
            if any("merge" in sh for sh in shapes):
                try:
                    shapes, left = read_shapes(got)
                except ShareError:
                    messagebox.showerror(tr("app.spiderweb_2"), tr("app.shared_broken"), parent=self)
                    return
            clip = self.clipboard, self.clip_kind, self.seen_clip
            self.remember_clip()
            self.clipboard, self.clip_kind = shapes, "shapes"
            self.shapes_stamp = self.copy_stamp()  # newer than a tempo copy (track list's Ctrl+V)
            clamped = self.paste(whole=True, at=at)
        except Exception as e:  # any error: shapes never stay half pasted (user)
            if self.last_step() is not top:  # the paste's step is taken back, not kept for Ctrl+Y
                self.forget_newest_step()
            if self.clipboard is shapes:  # Ctrl+V again retries the line, not an older copy
                self.clipboard, self.clip_kind, self.seen_clip = clip
            if not isinstance(e, MemoryError):
                raise
            messagebox.showerror(tr("app.spiderweb_2"), tr("big_ask.out_of_memory"), parent=self)
            return
        made = made_by(got)
        notes = ([trn("app.shared_left_out", left, n=left)] if left else []) + (
            [tr(f"share.made_{made[0]}", version=made[1])] if made else [])
        msg = trn("app.pasted_shared", len(shapes), n=len(shapes))
        if left:
            msg += tr("app.shared_left_out_short", n=left)
        if made:
            msg += tr("app.shared_made_short", version=made[1])
        if clamped:
            msg += " " + trn("app.pasted_15", clamped, n=clamped)
        self.status.config(text=msg)
        if notes:
            messagebox.showwarning(tr("app.spiderweb_2"), "\n\n".join(notes), parent=self)

    def paste(self, whole=False, at=None):
        """Pastes copied shapes at the play line (snapped), or at beat `at`. Text-shared shapes and newer Domino notes
        come first. Tempo pane clicked last: its tempo at the play line."""
        self.finish_copy()
        if not whole and at is None and getattr(self, "key_pane", None) is self.tempo_pane:
            return self.tempo_pane.paste()
        if getattr(getattr(self, "stir_window", None), "drawing", None):  # no paste while a Stir area is being drawn
            # (it would be left behind)
            self.status.config(text=tr("stir.draw_no_paste"))
            return
        text = self.shared_clip()
        if text == "":  # busy: can't tell what's on it, so nothing older is pasted instead
            self.status.config(text=tr("app.clipboard_not_answering" if clipboard.stuck() else "app.clipboard_busy"))
            return
        self._clip_memo = None
        if text is not None:
            return self.paste_shared(text, at)
        if self.domino_newer():
            return self.paste_from_domino(at)
        if not whole and self.roll.curve_parts() and self.roll.curve_clip:
            return self.roll.paste_curve()
        if not whole and self.clip_kind == "stroke":
            return self.roll.paste_stroke()
        if not self.clipboard:
            return
        start = min(b for sh in self.clipboard for b, _ in cached_path(sh))
        if at is None:
            at, sb = self.playhead, self.snap_beats()
            if sb:
                at = round(at / sb) * sb
        return self.add_copies(self.clipboard, at - start)
