"""Slow down to keep the sound going (13f, user 2026-10-29; Settings → Sound, a tick for Kestrel and one for Built-in
BASSMIDI, off at first): when the synth can't make the sound as fast as the song plays, the song plays slower
instead, the pitch unchanged (fewer note starts a real second = the synth catches up), and creeps back to its own
speed once there's room. Notes are left out ("Lower it by itself") only once it's at the slowest.

SlowDown is the brain only: the window's play tick hands it the synth's load (time it takes to make the sound / the
time that sound lasts: 1 = just keeping up) and gets the speed to play at (Player.set_speed)."""

import time

SLOWEST = 0.1  # user 2026-10-29: 10 % at the slowest; past it notes are left out
HIGH = 0.8  # load over this = slower; under Lower it by itself's 0.9, so slowing comes first
TARGET = 0.65  # load a cut aims at
LOW = 0.5  # load under this counts as calm
CALM_S = 0.5
RISE = 1.15  # speed factor per climb step; few big steps, since each resends the blocks sent ahead
RISE_S = 0.4
SETTLE_S = 1.0  # wait after a cut: ringing notes keep the load up; a cut every 0.15 s fell straight to 10 %
# ceiling: the speed that broke up; climbs stay just under it, raised after calm, forgotten once there's room (user
# 2026-10-29: BASSMIDI looped up and down)
UNDER = 0.95
CEIL_S = 4.0
CEIL_RISE = 1.1
NEAR = 0.85  # a break-up this close to the ceiling: ceiling and cut both drop to this share
# slowing that doesn't help: ringing voices don't thin out when slower (user 2026-10-29: 1 M voices stuttered at 15 %);
# if the work didn't drop by HELPED of its share, no slower from here
HELPED = 0.5
FIT = 0.7  # share of the time the synth's work may take at a faster speed
FIT_CPU = 0.9  # BASSMIDI's CPU share: fine means no stuttering (user 2026-10-29)
FIT_S = 0.6  # seconds for the last change to show in the work
# work says no room but the sound is fine: careful tries, each failed one waiting twice as long (up to TRY_MOST_S)
FALLBACK_S = 3.0
TRY_MOST_S = 32.0
NEXT_S = SETTLE_S + 0.5
SMOOTH = 0.3  # weight of the newest reading
WARM_S = 0.5  # first moments of a play: never judged (the synth's start-up is slow)
LEAST_STEP = 0.03  # changes smaller than this wait; each change resends the blocks sent ahead


def queue_load(ready, ahead):
    """Load from ready blocks of `ahead` (Kestrel), not block time (user 2026-10-29: blocks stay long at slow speeds).
    0.3 all ready, 1.5 none. Read at any moment, not right after a block is made. ahead - 2 counts as all (one block is
    handed out, the sound card takes one more)."""
    full = max(1.0, ahead - 2.0)
    empty = 1.0 - min(1.0, max(0.0, ready) / full)
    return 0.3 + 1.2 * empty


class SlowDown:
    def __init__(self):
        self.reset()

    def reset(self):
        """Start of a play: speed back to 1x, everything learned forgotten."""
        self.speed = 1.0
        self.load = None
        self.began = time.perf_counter()
        self._down = self._rise = self._lift = float("-inf")
        self._calm = None  # time the load first went under LOW
        self.ceiling = 1.0  # speed that last broke up; 1 = none
        self._lifts = 0  # tries faster in a row that held
        self.floor = SLOWEST  # no slower than this; raised where slowing stopped helping
        self.effort = None  # synth's work, smoothed; None = unknown
        self._ref = None  # (speed, effort) at the last cut, while still in trouble
        self._fails = 0  # tries faster that broke up, since last back at 1x

    def free_floor(self):
        """Lower it by itself changed: slowing may go down to 10 % again."""
        self.floor, self._ref = SLOWEST, None

    def step(self, load, now=None, behind=False, easy=False, hold=False, effort=None, can_lower=True, fit=FIT):
        """One load reading in; returns the new speed if it changes, else None. load: synth load (None = none). behind:
        sound already broke up. easy: room to spare. hold: not faster yet (undo in reverse order). effort: synth's work
        (None = unknown). can_lower: Lower it by itself ticked (off = slow to 10 %, user 2026-10-29). fit: share of time
        work may take."""
        now = time.perf_counter() if now is None else now
        if now - self.began < WARM_S:
            return None
        if load is not None:
            self.load = load if self.load is None else self.load + SMOOTH * (load - self.load)
        if effort is not None:
            self.effort = effort if self.effort is None else self.effort + SMOOTH * (effort - self.effort)
        if behind:
            self.load = max(self.load or 0.0, 1.2)
        if self.load is None:
            return None
        v = self.speed
        if self.load > HIGH:
            self._calm = None
            # work known: a cut shows at once, so the next can come sooner
            settle = SETTLE_S / 2 if self.effort is not None else SETTLE_S
            if now - self._down < settle or v <= self.floor:
                return None
            if can_lower and self._ref is not None and now - self._down <= NEXT_S and self.effort is not None:
                v0, e0 = self._ref
                if self.effort > e0 * (1 - HELPED * (1 - v / v0)):  # slowing isn't helping: Lower it by itself's turn
                    self.floor = v  # from this speed
                    return None
            self._ref = (v, self.effort) if self.effort is not None else None
            self._down = now
            self._lifts = 0
            if self.ceiling < 1.0 and v >= self.ceiling * NEAR:  # mark was a little too fast: lower it gently
                self.ceiling = max(SLOWEST, min(v, self.ceiling) * NEAR)
                self._fails += 1  # a try that broke up: the next waits longer
                new = max(self.floor, v * NEAR)
            else:
                self.ceiling = v
                new = max(self.floor, v * max(0.5, TARGET / self.load))
            self.load = TARGET  # load as it will be once the slower speed shows
            return self._set(new, force=True)
        if self.load < LOW:
            if self._calm is None:
                self._calm = now
            self._ref = None  # calm: the last cut helped
            if fit and self.effort is not None and self.effort > 0.01:
                # work known (Kestrel's block time): climb straight to the fitting speed, no trial steps (user
                # 2026-10-29: its tries stuttered)
                top = min(1.0, v * fit / self.effort)
                if top > v * 1.03:
                    if not hold and now - self._calm >= CALM_S and now - self._rise >= FIT_S:
                        self._rise = now
                        self.ceiling = 1.0
                        return self._set(top, force=True)
                    return None
                if hold or now - self._calm < FALLBACK_S:
                    return None
                if self.ceiling >= 1.0:  # no room by the work, but the sound is fine: careful tries
                    self.ceiling = v
            if easy:  # busy part over: straight back to 1x (user 2026-10-29: climbing back was slow)
                self.ceiling = 1.0
                if v < 1.0 and not hold and now - self._calm >= CALM_S:
                    self._rise = now
                    return self._set(1.0)
                return None
            if self.ceiling < 1.0 and now - max(self._calm, self._lift) >= min(TRY_MOST_S, CEIL_S * 2 ** self._fails):
                # tries faster: 10 % first, higher each time it holds; a failure starts again at 10 % (BASSMIDI's note
                # budget can cap it)
                self._lift = now
                self.ceiling = min(1.0, self.ceiling * CEIL_RISE ** (1 + self._lifts))
                self._lifts += 1
            top = 1.0 if self.ceiling >= 1.0 else max(SLOWEST, self.ceiling * UNDER)
            if v < top and not hold and now - self._calm >= CALM_S and now - self._rise >= RISE_S:
                self._rise = now
                return self._set(min(top, v * RISE), force=min(top, v * RISE) == top)
            return None
        self._calm = None
        return None

    @property
    def floored(self):
        """True when at the floor: 10 %, or where slowing stopped helping."""
        return self.speed <= self.floor

    def _set(self, new, force=False):
        new = round(new, 3)
        if new >= 1.0:  # back at 1x: slowing gets its chance again
            self.floor, self._ref, self._fails = SLOWEST, None, 0
        if new != 1.0 and new != SLOWEST and abs(new - self.speed) < LEAST_STEP * self.speed and not force:
            return None
        if new == self.speed:
            return None
        self.speed = new
        return new
