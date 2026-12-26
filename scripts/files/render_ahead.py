"""Rendered ahead (MIDI out playback.AHEAD): the sound is made into audio ahead of the play line, in pieces, by one
of three engines (Merlin and Kestrel on the graphics card through the Kestrel connector, BASSMIDI on the
processor), and played from there. The part not made yet shows a very faint grey in the piano roll.

This file: its settings (Settings → Sound while it's the MIDI out; saved in user/settings.ini [sound]). Pieces:
files/ahead_pieces.py. Player, grey, lowering: files/ahead_play.py. Help page: lang/en/help/ahead.txt."""

ENGINES = ("merlin", "kestrel", "bassmidi")  # (saved by these names; the list shows them in this order)
SECONDS = (5, 300)  # Render ahead: how far ahead of the play line the sound is made (user 2026-11-02: up to 300)
DEFAULT_SECONDS = 30  # (user 2026-11-02: "sounds right")

# R1b (user 2026-11-02): its own engine settings, apart from Kestrel live play's (nothing has to sound at once
# here), EXCEPT the graphics card (shared: App.kestrel_opts["card"]). Exact copies stay merged (pieces: Kestrel's
# coalescing on, Merlin folds them itself; user: never lose that speed).
# R1c "lower" (user 2026-11-03, OFF by default; Kestrel + BASSMIDI, Merlin has no voice limit): the sound made
# ahead of the play line running low (< LOW_SHARE of Render ahead, at least LOW_LEAST s) = the next pieces made
# with the voice limit x LOWER_STEP (like live play's); back above RISE_SHARE = climbs back slowly. Pieces made
# lowered are marked and made again at the full limit once calm, while still ahead of the play line (R5). With
# Slow down on: lowering first, waiting only if the play line still reaches the grey. Works from R3.
LOW_SHARE, LOW_LEAST, RISE_SHARE, LOWER_STEP = 0.25, 3.0, 0.5, 0.85
# App.ahead_opts keys:
BLOCKS = (512, 1024, 2048, 4096, 8192)  # (bigger = easier on a weak graphics card; pieces were checked at 4096)
BASS_VOICES = (1, 100000)  # (BASSMIDI's voice limit, as Built-in's)
DEFAULTS = {"voices": 1 << 20,  # (Kestrel's own default: making ahead can afford more than live play's 300k)
            "block": 4096, "interpolation": 1, "min_velocity": 0,
            "limiter": 2, "ceiling_db": 0.0,  # (Spiderweb's own limiter over the joined pieces: Balanced first)
            # (user 2026-11-04, ON: a 15 Hz high-pass ahead of that limiter, as Kestrel's: a dense wall's end was nearly
            # all DC, the limiter pulled the music down with it)
            "dc_blocker": True,
            "bass_voices": 1000, "lower": False,
            # (M2, user 2026-11-03, ON at first: stopped, the play line rested REST_S = made from there, so a heavy
            # song can be waited out before Play)
            "while_stopped": True,
            "omni_linked": False,  # (user 2026-11-30: OmniMIDI's two sides together; off = as the original)
            # (user 2026-12-26: Realtime simulation = Kestrel's --rts, Kestrel engine only, its own defaults)
            "rts": False, "rts_hz": 60, "rts_tol": 50, "rts_hitch": 0, "rts_seed": 0}
BOOLS = ("lower", "while_stopped", "dc_blocker", "omni_linked", "rts")  # (ticks: True / False)
RTS_HZ = (30, 60, 120, 240)  # Frames a second's list (user 2026-12-26); any whole number in RTS_RANGES can be typed
RTS_RANGES = {"rts_hz": (1, 1000), "rts_tol": (0, 200), "rts_hitch": (0, 120), "rts_seed": (0, 999999)}
REST_S = 0.5  # seconds the play line / notes rest before making starts while stopped
# rows shown for each engine ("card" = the shared one; Merlin reads neither Max voices nor Interpolation, and
# can't skip quiet notes yet: those pieces would go to Kestrel; "fonts_note" = a line, no setting)
ROWS = {"merlin": ("fonts_note", "rts", "card", "block", "limiter", "ceiling_db", "omni_linked", "dc_blocker"),
        "kestrel": ("rts", "card", "voices", "lower", "block", "interpolation", "min_velocity", "limiter", "ceiling_db",
                    "omni_linked", "dc_blocker"),
        "bassmidi": ("rts", "bass_voices", "lower", "limiter", "ceiling_db", "omni_linked", "dc_blocker")}


def check_opt(key, value):
    """A setting typed / saved / picked, as stored (whole numbers, ceiling to tenths), or ValueError."""
    from files.kestrel import CHOICES, DECIMALS, RANGES, VOICES_RANGE, read_voices
    from files.mathexpr import calc
    if key in BOOLS:
        if isinstance(value, bool):
            return value
        raise ValueError(value)
    if isinstance(value, bool):
        raise ValueError(value)
    try:
        if key == "voices" and isinstance(value, str):
            try:
                v = read_voices(value)  # ("300k", "1m")
            except ValueError:
                v = int(round(float(calc(value))))
        elif key == "ceiling_db":
            v = round(float(calc(value) if isinstance(value, str) else value), 1) + 0.0
        else:
            v = int(round(float(calc(value) if isinstance(value, str) else value)))
    except (ZeroDivisionError, OverflowError, TypeError):
        raise ValueError(value)
    lo, hi = {"voices": VOICES_RANGE, "bass_voices": BASS_VOICES, "min_velocity": RANGES["min_velocity"],
              "ceiling_db": DECIMALS["ceiling_db"], "interpolation": (0, CHOICES["interpolation"] - 1),
              "limiter": (0, CHOICES["limiter"] - 1), "block": (BLOCKS[0], BLOCKS[-1]), **RTS_RANGES}[key]
    if not lo <= v <= hi or key == "block" and v not in BLOCKS:
        raise ValueError(value)
    return v


def take_opts(saved):
    """Saved settings (settings.ini / autosave: {key: value}), each checked; wrong / missing = DEFAULTS."""
    out = {}
    for k, d in DEFAULTS.items():
        try:
            v = saved.get(k)
            out[k] = d if v is None or isinstance(v, str) else check_opt(k, v)
        except ValueError:
            out[k] = d
    return out


def rts_late(opts):
    """Seconds Realtime simulation can hold an event back: the longest frame, + freezes (0.25 s each; two in a row)."""
    return (1 + opts["rts_tol"] / 200) / opts["rts_hz"] + (0.5 if opts["rts_hitch"] else 0.0) if opts["rts"] else 0.0


def engines():
    """The engines that work here: Merlin and Kestrel need the Kestrel connector (64-bit Windows / Linux)."""
    from files import kestrel
    return ENGINES if kestrel.available() is None else ("bassmidi",)


def engine_used(saved):
    """The engine a saved name plays with here: itself when it works here, else the first that does (the saved
    name is kept, so the settings file brought to another PC still picks it there)."""
    here = engines()
    return saved if saved in here else here[0]


def read_seconds(text):
    """Render ahead typed (whole seconds in SECONDS), or ValueError."""
    from files.mathexpr import calc
    try:
        v = int(round(float(calc(text))))
    except (ZeroDivisionError, OverflowError):
        raise ValueError(text)
    if not SECONDS[0] <= v <= SECONDS[1]:
        raise ValueError(text)
    return v
