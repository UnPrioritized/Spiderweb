"""Updating Spiderweb from the update popup (window/updates.py). A release's file is used only when its signed list
(files/signing.py) checks out: signed with our key, holding that release's own version (newer than this one), and the
file's SHA-256 matching. Anything else = refused, the half download deleted, the popup's download page still there.

The folder version (Spiderweb.exe + data/<version>/): the checked Spiderweb-<version>.zip is saved in data/ and
unpacked there under a name of its own (data/<version>.part-<random>/), renamed data/<version>/ only once whole (its
files' sizes checked against its checksum.txt), its starter saved beside the running one as <exe>.new. Nothing the
running program uses is touched until then. On closing, ONE switch: the starter swapped (Windows lets a running exe be
renamed: <exe> -> <exe>.old, .new -> <exe>) and data/version.txt names the new version; Spiderweb closes as usual,
then the new one starts with --updated (it waits for this one's lock, spiderweb.py). Closing cancelled / failing =
undo() (old starter + version.txt back). At a later start, once the new one is up (CLEAN_AFTER_S), clean_leftovers()
deletes <exe>.old and the old data/<version>/ folders: only the files each one's own checksum.txt lists, then folders
left empty (anything else put there stays).
From the scripts the checked source zip is only saved in Downloads and shown: running scripts are never overwritten.
ONE download at a time (_busy); each writes its own "<target>.<random>.part" (never two writers on one file)."""

import glob
import hashlib
import http.client
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.request

from files import folder_zip, signing, system, web
from files.about import BUNDLE, HERE, VERSION
from files.folder_zip import EXE, Refused, listed, remove, remove_listed  # noqa: F401 (tests + updates.py use them here)
from files.update_check import TIMEOUT, version_tuple

ZIP = "Spiderweb-source.zip"
FOLDER_ZIP = "Spiderweb-%s.zip"  # folder version's download: Spiderweb.exe + data/<version>/
DATA = os.path.join(HERE, "data")  # version folders + version.txt
VERSION_TXT = os.path.join(DATA, "version.txt")
CLEAN_AFTER_S = 60  # seconds before old version folders go (a failed start keeps them)
STAGE = re.compile(r"[0-9A-Za-z._-]+\.part-[0-9a-f]{8}")  # an unpacking's own folder name: data/<version>.part-<random>
SMALL_MOST = 64 * 1024  # bytes: the list and its signature (a few hundred)
BIG_MOST = 1 << 30  # bytes: the exe / zip (~90 MB)
UPDATED = "--updated"
OPEN = urllib.request.urlopen  # tests swap in a fake GitHub
STALE_PART_S = 3600  # seconds: an older Downloads part file = a dropped download
_busy = threading.Lock()  # a younger part may be another Spiderweb's live download


def exe_mode():
    """True when running as the exe (it can swap itself); False from the scripts."""
    from files.about import FROZEN
    return FROZEN and sys.platform == "win32"


def exe_path():
    """The running exe (tests point it at a throwaway file)."""
    return sys.executable


def wanted(version=None):
    """The release file this one takes: folder zip or source zip."""
    return FOLDER_ZIP % version if exe_mode() else ZIP


def downloads_folder():
    return system.downloads_folder()


def _writable(folder):
    probe = os.path.join(folder, ".spiderweb-write-check")
    try:
        with open(probe, "wb"):
            pass
        os.remove(probe)
        return True
    except OSError:
        return False


def possible(release):
    """None if this release can be updated from here, else why not: no_check, unsigned, not_writable."""
    if not signing.PUBLIC_KEY or not signing.have_nacl():
        return "no_check"
    assets = release.get("assets") or {}
    if any(n not in assets for n in (signing.LIST_NAME, signing.SIG_NAME, wanted(release.get("version")))):
        return "unsigned"
    if exe_mode():
        if not (_writable(os.path.dirname(exe_path())) and _writable(DATA)):
            return "not_writable"
    elif not _writable(downloads_folder()):
        return "not_writable"
    return None


def _fetch(url, most, path=None, progress=None, cancel=None):
    """Downloads url: bytes, or into path (returns its SHA-256). Raises Refused (too big, cancelled, disk) or OSError
    (network)."""
    web.ready()
    req = urllib.request.Request(url, headers={"User-Agent": "Spiderweb/" + VERSION})
    h = hashlib.sha256()
    got = bytearray()
    out = None
    try:
        if path:
            try:
                out = open(path, "wb")
            except OSError:
                raise Refused("disk") from None
        with OPEN(req, timeout=TIMEOUT * 4) as r:
            size = int(r.headers.get("Content-Length") or 0)
            if size > most:
                raise Refused("too_big")
            done = 0
            while True:
                if cancel is not None and cancel.is_set():
                    raise Refused("cancelled")
                try:
                    block = r.read(1 << 16)
                except http.client.HTTPException as e:
                    raise ConnectionError(str(e)) from None
                if not block:
                    break
                done += len(block)
                if done > most:
                    raise Refused("too_big")
                h.update(block)
                if out:
                    try:
                        out.write(block)
                    except OSError:
                        raise Refused("disk") from None
                else:
                    got += block
                if progress:
                    progress(done, size)
            if size and done != size:  # cut short = connection trouble, not a bad file
                raise ConnectionError("download cut short")
        if cancel is not None and cancel.is_set():
            raise Refused("cancelled")
        if out:
            try:
                out.close()
            except OSError:
                raise Refused("disk") from None
            out = None
    except BaseException:
        if out:
            try:
                out.close()
            except OSError:
                pass
            out = None
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
        raise
    return h.hexdigest() if path else bytes(got)


def target(version):
    """Where the checked file goes: data/ (folder version) or Downloads (scripts)."""
    if exe_mode():
        return os.path.join(DATA, FOLDER_ZIP % version)
    return os.path.join(downloads_folder(), "Spiderweb-%s-source.zip" % version)


def download(release, progress=None, cancel=None):
    """Runs on a thread; returns the checked file's path. Raises Refused or OSError (no connection)."""
    if not _busy.acquire(blocking=False):
        raise Refused("busy")
    try:
        return _download(release, progress, cancel)
    finally:
        _busy.release()


def _download(release, progress, cancel):
    assets = release.get("assets") or {}
    why = possible(release)
    if why:
        raise Refused(why)
    listed = _fetch(assets[signing.LIST_NAME]["url"], SMALL_MOST, cancel=cancel)
    sig = _fetch(assets[signing.SIG_NAME]["url"], SMALL_MOST, cancel=cancel)
    try:
        version, hashes = signing.check(listed, sig.decode("ascii", "replace"))
    except signing.Unreadable:  # a list from a newer format: not an alarm
        raise Refused("newer_list") from None
    except ValueError:
        raise Refused("bad_signature") from None
    mine, theirs = version_tuple(VERSION), version_tuple(version)
    if theirs is None or theirs != version_tuple(release.get("version", "")) or theirs <= mine:
        raise Refused("wrong_version")  # an older list on a newer release: never goes backwards
    name = wanted(version)
    if name not in hashes or name not in assets:
        raise Refused("unsigned")
    dest = target(version)
    part = "%s.%s.part" % (dest, secrets.token_hex(4))
    got = _fetch(assets[name]["url"], BIG_MOST, part, progress, cancel)
    if got != hashes[name]:
        try:
            os.remove(part)
        except OSError:
            pass
        raise Refused("bad_file")
    if exe_mode():
        try:
            if progress:
                progress(-1, 0)  # -1 = the popup says Unpacking...
            return unpack(part, version, cancel, (lambda n, total: progress(-1, total, n)) if progress else None)
        finally:
            try:
                os.remove(part)
            except OSError:
                pass
    try:
        os.replace(part, dest)
    except OSError:
        try:
            os.remove(part)
        except OSError:
            pass
        raise Refused("disk") from None
    return dest


def unpack(zip_path, version, cancel=None, progress=None):
    """Unpacks the checked zip into data/<version>/; its exe goes to <exe>.new, which is returned. Raises Refused
    (nothing left behind)."""
    new_exe = folder_zip.unpack(zip_path, version, DATA, exe_path() + ".new", cancel, keep=BUNDLE,
                                top_to=os.path.dirname(exe_path()), progress=progress)
    UNPACKED[new_exe] = version
    return new_exe


UNPACKED = {}  # <exe>.new -> its version (swap_in switches version.txt to it)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _put_version(text):
    """data/version.txt = text (None: removed). Raises OSError."""
    from files.safefile import write_text
    if text is None:
        if os.path.exists(VERSION_TXT):
            remove(VERSION_TXT)
    else:
        write_text(VERSION_TXT, text)


NOT_SWITCHED = object()
_was_version = [NOT_SWITCHED]  # version.txt before the switch; None = there was none


def _retry(job, tries=25):
    """Runs job() until it works (antivirus or cloud sync may hold a file); True if it did."""
    for n in range(tries):
        try:
            job()
            return True
        except OSError:
            if n + 1 < tries:
                time.sleep(0.2)
    return False


def swap_in(new_path, exe=None):
    """Puts the checked starter in place of the running one (it becomes .old) and names the new version in version.txt.
    Returns undo(). Raises OSError with nothing changed."""
    exe = exe or exe_path()
    old = exe + ".old"
    version = UNPACKED.get(new_path)
    was = _read(VERSION_TXT) if version else None
    if os.path.exists(old):
        remove(old)  # left over from an earlier update's cleanup
    os.replace(exe, old)

    def back():  # old starter back, failing that the new one: never a folder without an exe
        if not _retry(lambda: os.replace(old, exe)):
            _retry(lambda: os.replace(new_path, exe))
    if not _retry(lambda: os.replace(new_path, exe)):
        back()
        raise OSError("the new starter couldn't be put in place")
    if version:
        if not _retry(lambda: _put_version(version + "\n")):  # starter back, nothing switched
            if _retry(lambda: os.replace(exe, new_path)):
                back()
            raise OSError("version.txt couldn't be written")
        _was_version[0] = was

    def undo():
        if version and not _retry(lambda: _put_version(was)):
            return False  # new version stays named: whole and checked, used at next start
        if os.path.exists(exe) and not _retry(lambda: os.replace(exe, new_path)):
            return False  # new exe stays: checked, used at next start
        if _retry(lambda: os.replace(old, exe)):
            try:
                remove(new_path)
            except OSError:
                pass
            return True
        if os.path.exists(new_path):
            _retry(lambda: os.replace(new_path, exe))
        return False
    return undo


def new_ready(new_size, exe=None):
    """True if the swapped-in exe is still there, whole (antivirus may remove it)."""
    exe = exe or exe_path()
    try:
        return os.path.getsize(exe) == new_size
    except OSError:
        return False


def start_new(exe=None):
    """Starts the new exe on its own, told to wait for our lock. Raises OSError when Windows refuses."""
    exe = exe or exe_path()
    subprocess.Popen([exe, UPDATED], cwd=os.path.dirname(exe), close_fds=True)


def give_back(exe=None):
    """Puts the old exe back after the new one failed to start; True if it is back."""
    exe = exe or exe_path()
    old = exe + ".old"
    if not os.path.exists(old):
        return False
    if os.path.exists(exe) and not _retry(lambda: remove(exe)):
        return False
    if not _retry(lambda: os.replace(old, exe)):
        return False
    if exe_mode() and _was_version[0] is not NOT_SWITCHED:  # the old version named again (none: removed); its folder is
        # untouched
        return _retry(lambda: _put_version(_was_version[0]))
    return True


def clean_leftovers():
    """At start: removes update leftovers: exe.old (retried on a thread while the old program may still be ending),
    exe.new and part files (exe); scripts: old source-zip parts."""
    if exe_mode():
        exe = exe_path()
        for p in glob.glob(glob.escape(exe) + ".new*"):  # now only: a later download uses these names
            try:
                remove(p)
            except OSError:
                pass
        old = exe + ".old"

        def work():
            for _ in range(60):
                try:
                    remove(old)
                except OSError:
                    pass
                if not os.path.exists(old):
                    break
                time.sleep(1)
        threading.Thread(target=work, daemon=True).start()
        return
    _source_parts()


def clean_after_start(app):
    """(Folder version) Old version folders go CLEAN_AFTER_S after the main window is up (keeps a failing new one's
    fallback)."""
    if exe_mode():
        app.after(int(CLEAN_AFTER_S * 1000), lambda: threading.Thread(target=clean_old_versions, daemon=True,
                                                                 name="old versions").start())


def clean_old_versions(now=None):
    """Deletes older version folders in data/ (by their checksum.txt) and stale unpack parts; returns the count of
    folders."""
    if not exe_mode() or not os.path.isdir(DATA):
        return 0
    now = now or time.time()
    mine = version_tuple(VERSION)
    gone = 0
    for name in os.listdir(DATA):
        p = os.path.join(DATA, name)
        try:
            if os.path.isdir(p):
                if STAGE.fullmatch(name):
                    if now - os.path.getmtime(p) > STALE_PART_S:  # set-aside version folder: only the files its list
                    # names
                        if os.path.isfile(os.path.join(p, folder_zip.LIST)):  # no list = an unpacking's own folder:
                        # dropped whole
                            remove_listed(p)
                        else:
                            folder_zip.drop(p)
                    continue
                v = version_tuple(name)
                if (v is None or mine is None or v >= mine
                        or os.path.normcase(p) == os.path.normcase(BUNDLE or "")):
                    continue
                if remove_listed(p):
                    gone += 1
            elif re.fullmatch(r"Spiderweb-[0-9A-Za-z._-]+\.zip\.[0-9a-f]{8}\.part", name):
                if now - os.path.getmtime(p) > STALE_PART_S:
                    remove(p)
        except OSError:
            continue
    if BUNDLE:  # repair leftovers, free now that Windows let go
        for d, _, names in os.walk(BUNDLE):
            for n in names:
                if ".repair-old-" in n:
                    try:
                        remove(os.path.join(d, n))
                    except OSError:
                        pass
    return gone


def _source_parts():
    def parts():  # on a thread: finding Downloads can run a system program on Linux
        try:
            found = glob.glob(os.path.join(glob.escape(downloads_folder()), "Spiderweb-*-source.zip.*.part"))
        except OSError:
            return
        for p in found:
            try:
                if time.time() - os.path.getmtime(p) > STALE_PART_S:
                    os.remove(p)
            except OSError:
                pass
    threading.Thread(target=parts, daemon=True).start()
