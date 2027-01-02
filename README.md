# Spiderweb

**Spiderweb turns drawings into MIDI notes.** Instead of placing notes one by one, you draw on a piano roll (it looks
and works much like Domino's) and every key your drawing crosses gets a note: a slanted line becomes a smooth
staircase of notes, a filled circle becomes a round block of notes.

**It's not a MIDI sequencer.** It isn't made for writing a song note by note: there are no tools for placing or
editing single notes, no controller (CC) editing outside the Hz bass, and no instruments or plugins. Make your
shapes here, then finish the song in a sequencer like Domino.

![Spiderweb's main window: a star, an oval, a funnel, curves and the word "Spiderweb" made of coloured notes, with the tempo drawn in the Conductor pane below](pictures/hero_dark.png)

### [Download the newest Spiderweb (zip)](https://github.com/UnPrioritized/Spiderweb/releases/latest)

Windows: unzip it and run Spiderweb.exe, nothing to install. Linux and Windows users can also [run it from source](#running-from-source).

## What it can do

- **Draw** lines, polylines, freehand strokes, curves, arcs, circles, polygons (twisted, uneven or star-shaped),
  stars, funnels, glissando runs, text (any font; Arabic, Hebrew and the like right to left, joined scripts joined),
  and shapes you draw yourself. Lines can be drawn with a wide pen (round or flat ends, tapered, thinner where
  drawn fast) that fills the band around them with long notes.
- **Fill** shapes with notes: one long note per key, or chopped into notes of any length (spam), with Even steps
  for perfectly even staircases. Inside fills can be smaller copies of the shape (Nested), another shape
  repeated like wallpaper (Tiles), or rings growing out from shapes drawn inside (Ripples).
- **Shape the notes:** add bumps along lines (tumours) or patterns from formulas (paste one from a website or
  graphing site, and let its numbers change along the line with a graph; repeat one slice of a flower or gear
  round its centre and edit that slice by hand), shape the velocities, and put overlapping
  shapes on different channels (or remove the overlaps, track by track).
- **Hz bass:** spam so fast it sounds like a tone, with a synth window (knobs, effects, layers) and a preview you
  can hear right away. Sketch its pitch with curved bends (with handles) and wobbles, or draw your own wobble wave
  in the LFO window.
- **Image to notes:** turn an image into notes in up to 15 colours (16 with channel 10).
- **Note tools:** Claw machine, Strum and Chop pages that change the notes of a shape, Add between (shapes that step
  from one shape to another), Copy along a path (copies that grow, shrink and turn as they go), Recolour, Stir, Warp and Liquify (swirl, bend with a grid, or brush the colours you
  drew, or the shape itself), Trim shape (with Wrapped slices), Gate extend, Fill gaps, Fold tracks (many tracks
  onto fewer), slicing (with a line, a Lasso loop or another shape) and merging. The Properties window lists every step done to a shape: drag to change their order.
- **Draw on Domino** (Experimental, Windows): Spiderweb's drawing tools right on Domino's piano roll; each finished
  shape goes into Domino's current track by itself. Take brings Domino's selected notes (several tracks, and with a
  tick in Settings the tracks onion skin shows) into Spiderweb to change, and Send puts them back into their
  own tracks. Snapping follows Domino's Quantize box. Real Windows only: the
  button isn't there on Linux or macOS, or under Wine / Bottles / Proton.
- **Load MIDI:** open a MIDI file, even a huge dense one, draw on top of it, change its tempo or time signature,
  reorder or draw into its tracks; the export changes only what you changed.
- **Big projects:** after a change, the notes are made in the background on several processor cores while you keep
  working.
- **Track list and Conductor pane:** see and arrange the tracks your MIDI will have (Tab), and draw the tempo as a
  line with jumps, glides and catch-ups, plus time and key signatures. Change visual time signature turns bars into
  another signature (4/4 into 7/8...) and stretches the tempo to match, so it sounds the same.
- **Share shapes** with others as one line of text.
- **Play it as you go** (Built-in BASSMIDI, Kestrel on the graphics card, or Rendered ahead: the sound made a little
  ahead of the play line, so even the densest walls play without dropping notes), then write a .mid file, or copy
  the notes straight into Domino (and paste notes from Domino, or save a Domino song file).
- **Settings:** light or dark look, your own note colours, size, font and language.

| Every key a line crosses gets a note | Nested fill: copies inside copies | Hz bass synth window |
|---|---|---|
| ![A straight line and a curve turning into stairs of notes](pictures/lines.png) | ![A circle filled with rings of notes in four colours, beside a star filled with tiles](pictures/nested.png) | ![The Hz bass synth window with knobs, tabs and a keyboard](pictures/synth.png) |

| Stir: the colours you drew, swirled | Draw on Domino: Spiderweb's tools on Domino's piano roll |
|---|---|
| ![A round shape whose five colour bands are swirled round its middle](pictures/stir.png) | ![Domino with Spiderweb's floating bar: a line already sent into Domino and a glissando run still waiting](pictures/domino.png) |

## Running the Windows version

Unzip **Spiderweb-&lt;version&gt;.zip** anywhere you like (Desktop, Documents, a USB stick...) and run
**Spiderweb.exe** in the `Spiderweb` folder it makes. Nothing to install. Nothing is unpacked or written when it starts
either: the program sits ready in its `data` folder, so it starts quickly, even from a hard drive. Keep Spiderweb.exe
and the `data` folder together. Needs Windows 10 or newer.

> **"Windows protected your PC"?** Spiderweb.exe isn't signed (a signing certificate costs money every year), so
> Windows doesn't know it yet. Click **More info**, then **Run anyway**. Some virus scanners may also wrongly flag it.
> If you'd rather not run the .exe, [run it from source](#running-from-source) instead: the code is all there to read.

- Exported MIDI goes in the Spiderweb folder's `output` folder. Your autosave, settings, presets and saved shapes go
  in its `user` folder.
- **To update**, press "Update and restart" when Spiderweb says a new version is out: the new version is unpacked
  beside the old one, Spiderweb switches over as it closes and deletes the old version once the new one has been open
  for a minute (if the new one can't start, Spiderweb offers to start the old one instead). Or unzip the
  new zip into the same place, so its `Spiderweb` folder lands on yours. Your `user` and `output` folders stay either
  way.
- **Coming from 1.7.x** (a single Spiderweb.exe)? Its "Update and restart" moves you over by itself: it fetches the
  small Spiderweb.exe from the release page, which sets up the new layout in the same folder and starts it. Your files
  stay. That small Spiderweb.exe can also be run on its own: it sets Spiderweb up where it is (asking first when the
  folder holds other things).
- **Damaged program files:** Spiderweb.exe checks its program files at every start and offers to repair them (it
  downloads the same version again and puts back only what's damaged). Help → About → **Check program files** checks
  every file's fingerprint by hand.
- **Crash while starting:** Spiderweb.exe says so at once and can also start without your last session (set aside in
  the user folder, never deleted), for a session that crashes Spiderweb every time.
- **Update check:** Spiderweb can look on GitHub for a new version when it starts. It asks you once how often (every
  start, once a day, week or month, or never); change it later in File → Settings (Ctrl+,), General page. It only
  asks GitHub for the list of versions: nothing about you or your work is sent, and nothing is downloaded by itself.
- **Signed updates:** every release is signed with a key that is kept offline, never on GitHub. "Update and restart"
  (and the repair) checks that signature before using the download, so files changed by anyone else are refused.

## Getting started

Pick a tool at the top and draw on the piano roll: every key a line crosses gets notes. The first time you use a
tool, a short tip explains it. **Help (F1)** has every tip in one searchable list, including all the keyboard and
mouse shortcuts. Its pages link to each other, many with pictures and short clips; ◀ ▶ (or the mouse's back /
forward buttons) go back and forth.

| Key / mouse | What it does |
|---|---|
| Draw | Drag a shape out, or click where it starts and where it ends |
| Select (V) | Click a shape, drag it or its points; right-click = its menu |
| Space | Play / stop |
| Right-drag | Listen to the notes under the mouse |
| Wheel | Scroll (Shift = sideways, Ctrl+Shift = zoom time, Alt = zoom keys, Ctrl+Alt = zoom both; middle-drag = scroll) |
| Ctrl+Z / Ctrl+Y | Undo / redo |
| Tab | Track list ↔ piano roll |
| Ctrl+E | Export MIDI (File menu): writes the .mid file |

## Good to know

**Copying to Domino**
- **Copy to Domino** (Ctrl+Shift+C) puts the notes on the clipboard: in Domino, double-click a bar line in a track
  to paste there.
- With Multi channel, each channel goes into its own track, from that track down.
- Use the same PPQ in both: the ticks are copied as they are.
- **Pasting** works the other way too: notes copied in Domino (Ctrl+C there) and pasted in Spiderweb (Ctrl+V) become
  one shape, starting at the play line. The tempo, signatures, CC, pitch bend and program changes come along too.

**Copying to other programs (Spiderweb Notes)**
- With Settings → Copying and Domino → "Ctrl+C also copies as Spiderweb Notes" ticked, Ctrl+C also puts the finished music on
  the clipboard in a format any program can read. If you make a MIDI program and want to paste from Spiderweb,
  [SPIDERWEB-NOTES-FORMAT.md](SPIDERWEB-NOTES-FORMAT.md) describes it (free to use).

**PPQ and keys**
- Domino can't open MIDI files with a PPQ of 32767 or higher. Spiderweb warns you (the PPQ turns red) but still
  writes them.
- **Keys: 256** (under Project) takes the piano roll up to key 255, for players that read 256-key MIDI (handy for
  tunings like 31edo). Most MIDI programs, Domino included, only read keys 0-127, and Spiderweb's own playback skips
  the keys above 127 (except in 31-EDO, below).
- **31-EDO** (with Keys: 256): the piano roll shows 31 keys an octave, and with Audio ticked Spiderweb plays them
  tuned, every key up to 255, pitch bends and instruments too (Built-in BASSMIDI, Kestrel or Rendered ahead). It can
  play a loaded MIDI in 31-EDO as well.

**Limits**
- Shapes make their notes as a whole: you can't move a single note or change its gate on its own. Change the shape
  instead (its points, box, fill and note settings).
- Editing the notes in Domino and pasting them back works, but it can change which channels they are on. To keep the
  colours (channels), right-click the shape and pick **Turn into plain notes** instead: the notes stay on their
  channels, and you can cut them with the Slice or Lasso tool.
- Domino can't hold notes longer than 65,535 ticks. Copy and Export to Domino cut them to that length and tell you.
- MIDI notes sit on whole keys and whole ticks, so slopes and bends (Stir, Warp, Liquify) come out as steps, never
  perfectly smooth. A higher PPQ makes the steps in time finer.

**Saving and problems**
- Projects save as .spwb files (packed; older .json projects still open). Drop a project or a MIDI onto the window
  or onto Spiderweb's icon to open it. Settings → General can make .spwb files open with a double-click (Windows).
- Everything you do is saved on its own (`user/autosave.json`; it waits while a song plays). Each time Spiderweb starts, the previous session is
  also kept as `autosave-backup.json`: open it with File → Open… if something went wrong. The first time a new
  version starts, it packs the older version's settings, palettes, shapes and presets into a zip in `user/backups/settings/`
  first.
- If Spiderweb runs into an error, the details go to `spiderweb-error.log` next to it. If it closes by itself,
  `spiderweb-crash.log` there says where (it's written the next time Spiderweb starts). If it stops answering
  for 10 seconds or more, that file records where it got stuck. Please include these files when you
  [report a problem](https://github.com/UnPrioritized/Spiderweb/issues).

## Running from source

<details>
<summary>Windows or Linux, Python 3.10 or newer</summary>

You need:
- **Windows or Linux.** A Linux user reports it works; copying notes to and from Domino and Draw on Domino work on
  Windows only.
  macOS is untested: start it with `python3 spiderweb.py` (Python from python.org, not Apple's: its Tk is old). If
  macOS blocks the sound files, run `xattr -d com.apple.quarantine scripts/bass/mac/*.dylib` once.
- **Python 3.10 or newer** ([python.org](https://www.python.org); tested with 3.14; Tkinter comes with it).
- **NumPy** (fast maths for millions of notes).

Then:
1. Double-click **Spiderweb.bat**.
2. If NumPy isn't installed yet, Spiderweb offers to install it for you. Or type this in a command prompt:
   ```
   pip install numpy
   ```

The fast code for lots of notes comes with Spiderweb (`scripts/loops`, built from `native/loops`; 64-bit Windows and
Linux), nothing to install. One more package is optional: **Pillow** (images shown faster; the Image tool opens JPG,
WebP, BMP and TIFF too, not just PNG and GIF). Spiderweb works without it, just slower. It offers to install it
once; to do it yourself later, type
```
pip install pillow
```
Two more are optional for the Text tool: **uharfbuzz** and **python-bidi** (letters joined, and right-to-left
writing, for Arabic, Persian, Hebrew, Hindi, Thai and more). Spiderweb offers them once too; by hand:
`pip install uharfbuzz "python-bidi>=0.6,<0.7"` (python-bidi stays on its 0.6 line: Spiderweb reads a part of it
that newer versions may change).
When Spiderweb installs a package for you, it skips versions released in the last 14 days (a safety wait against
tampered uploads); you can always update one yourself with pip.
On a Mac, or a Linux too old for the included fast code, `pip install numba` gets you that speed back (the first
start then can take about half a minute while it gets ready).

Which fast code runs, best first (Spiderweb picks by itself; results are the same either way, only the speed differs):
1. **The included fast code** (`scripts/loops`): 64-bit Windows and Linux. The Windows download always uses this.
2. **Numba**, if you installed it: used when the included code can't load (Mac, older Linux). Spiderweb offers to
   install it once in that case.
3. **NumPy alone**: works everywhere, slowest on huge projects.
With **PyNaCl** installed (`pip install pynacl`), the update popup can also download the new source zip and check its
signature for you.

Tested with Python 3.14.7, NumPy 2.5.5, Pillow 13.0.0, uharfbuzz 0.57.0, python-bidi 0.6.12 and Numba 0.68.1. If
something misbehaves with other versions, these are known to work:
```
pip install numpy==2.5.5 pillow==13.0.0 uharfbuzz==0.57.0 python-bidi==0.6.12
```

**Playback** goes to the MIDI out picked in Settings → Sound: Windows' MIDI output, Built-in BASSMIDI (Spiderweb's
own synth, with a soundfont you pick; the default on Linux), Kestrel (GPU, Experimental: the same soundfonts played
on the graphics card, 64-bit Windows and Linux, a card with Vulkan or DirectX 12), Rendered ahead (the sound made
ahead of the play line with Merlin or Kestrel on the graphics card, or BASSMIDI), OmniMIDI (KDMAPI) when OmniMIDI is
installed, or Maestro (API) when Maestro is installed. The Hz bass window's Preview needs no MIDI device: it plays
with BASSMIDI, or Merlin / Kestrel on the graphics card. With Kestrel (or Rendered ahead's Kestrel engine), a
**Realtime simulation** tick makes the song sound as if a realtime player played it, frame by frame; the notes stay the
same.

**Building the Windows version yourself:** install [Rust](https://rustup.rs) and Visual Studio's C++ build tools
once, then double-click **build.bat**. The result is in the `dist` folder: the `Spiderweb` folder, its zip and the
small Spiderweb.exe for the release page.

</details>

## About this program

All of the code was written by AI models (several Claude models, by Anthropic). Kanade Tachibana directed the project:
decided what it should do, tested it and asked for changes. Released under the [MIT License](LICENSE).

Ideas borrowed from osu! mapping: arcs through three points work like osu!'s "perfect curve" sliders, and tumours
are the idea of the Tumour Generator in [Mapping Tools](https://github.com/OliBomby/Mapping_Tools) by OliBomby,
written anew here for the piano roll.

The Hz bass preview and the Built-in BASSMIDI playback use **BASS, BASSMIDI and BASSmix** by Un4seen Developments
([un4seen.com](https://www.un4seen.com); the DLLs, Linux .so and macOS .dylib files in `scripts/bass`, the DLLs also in the
Windows version's `data` folder). They are **not** covered by Spiderweb's MIT License: they are free for non-commercial use only. Anyone selling
or otherwise making money from a copy of Spiderweb needs a BASS licence from Un4seen.

Kestrel (GPU) playback uses **Kestrel**, the GPU MIDI synth by thtstickyboi
([thtstickyboi/kestrel-midi](https://github.com/thtstickyboi/kestrel-midi)), with the live playing interface by mbms
(mbms0, [mbms0/kestrel-midi](https://github.com/mbms0/kestrel-midi)). It's under the Mozilla Public License 2.0.
Spiderweb talks to it through its own small connector (source in `native/kestrel_bridge`; the built files in
`scripts/kestrel`, the Windows one also in the Windows version; they aren't in this git repository: take them from a
release's source zip, or build the connector with `python native/kestrel_bridge/build_release.py`). Rendered ahead
also uses **Merlin**, Kestrel's second renderer that drops no note. Spiderweb's copy of Kestrel has small changes of
its own; their source and what they do are at [UnPrioritized/kestrel-midi](https://github.com/UnPrioritized/kestrel-midi)
(branch `spiderweb`). Its licence and those of the libraries it carries are at the end of
[THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).

Maestro (API) playback talks to **Maestro** by dimms0 ([dimms0/maestro](https://github.com/dimms0/maestro)) when you
have it installed; no part of Maestro comes with Spiderweb.

The fast loops for lots of notes are Spiderweb's own, written in Rust (source in `native/loops`, the built files in
`scripts/loops`, the Windows one also in the Windows version; rebuild them with `python native/loops/build_release.py`).
They carry the Rust libraries rayon and its helpers; their licences are in
[THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).

The Windows version also carries Python, Tcl/Tk, NumPy, Pillow, PyNaCl (with libsodium, cffi and pycparser),
uharfbuzz (with HarfBuzz) and python-bidi (LGPL-3: its files sit as they are in the `data` folder's `packages`
folder, so you can swap in your own copy). The small Spiderweb.exe that sets up the Windows version from the release
page is built with the Rust libraries ed25519-compact and miniz_oxide. Their licences are in
[THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).
