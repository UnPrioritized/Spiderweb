"""Tracks the user added by hand (track list right-click: Add Track, Add Tracks…; user 2026-10-24, like Domino's).
app.own_tracks = [{"id", "name", "ch" 0-15, "after"}] in the order they show (+ "port" 1-15 = B-P; none = A). "after" = how many of Spiderweb's
automatic tracks WITH NOTES (the slots, midi_out.track_slots; empty ones kept between channels don't count:
counted) come before it; -1 = after all of them (so is a number past them). The automatic tracks keep their slot
order around them. With a loaded MIDI (group D) a track may sit among the file's tracks: "file" = how many of the
file's tracks come before it (missing: after them all, among Spiderweb's by "after"). Saved in the project, undone
with the shapes."""

NAME_MOST = 100
HAND = 1 << 40  # the track list's id of own track n: HAND + n; slots are >= 0, a loaded MIDI's tracks < 0
COUNT_MOST = 65534  # own tracks at most (a MIDI file's track limit)
ID_MOST = 1 << 20  # ids below this: shapes' "into" and notes' slots
INTO_MOST = COUNT_MOST
# a loaded MIDI's track n as a shape's "into": FILE0 + n; its track list id stays -1 - n
FILE0 = ID_MOST
FILE_MOST = FILE0 + COUNT_MOST
# a part of loaded track n (channels pulled out, user 2026-10-28): file_order key n + PART * (part id + 1), track list
# id -1 - key
PART = 1 << 20
PARTS_MOST = 16  # parts per track at most (16 channels; the own row may keep none)
PORT_MOST = 15  # a track's port at most: 0 = A .. 15 = P


def clean_port(p):
    """Saved port kept as 0..PORT_MOST, else 0 (A)."""
    return p if type(p) is int and 0 <= p <= PORT_MOST else 0


def port_letter(p):
    return chr(ord("A") + p)


def with_port(t, port):
    """t (a dict) on port; a copy, port A drops the "port" key so old saves stay the same."""
    t = {k: v for k, v in t.items() if k != "port"}
    if port:
        t["port"] = port
    return t


def clean_name(text):
    """Name without hidden characters, cut to NAME_MOST."""
    return "".join(c for c in str(text) if c.isprintable())[:NAME_MOST]


def clean_own_tracks(raw):
    """Project's own_tracks as read: bad entries dropped, ids unique."""
    out, seen = [], set()
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict) or len(out) >= COUNT_MOST:
            continue
        i, ch, after = t.get("id"), t.get("ch"), t.get("after", -1)
        if (type(i) is not int or not 0 <= i < ID_MOST or i in seen or type(ch) is not int or not 0 <= ch <= 15
                or type(after) is not int or after < -1 or after > 1 << 30):
            continue
        seen.add(i)
        out.append({"id": i, "name": clean_name(t.get("name", "")) if isinstance(t.get("name", ""), str) else "",
                    "ch": ch, "after": after})
        if clean_port(t.get("port")):
            out[-1]["port"] = t["port"]
        if t.get("auto") is True:  # added by Spiderweb for a shape's colours (App.fit_into)
            out[-1]["auto"] = True
        if type(t.get("file")) is int and 0 <= t["file"] <= COUNT_MOST:  # how many of the loaded MIDI's tracks come
        # before it
            out[-1]["file"] = t["file"]
        order = t.get("order")  # the sub-rows' channel order as dragged
        if isinstance(order, list) and all(type(c) is int and 0 <= c <= 15 for c in order) \
                and len(set(order)) == len(order) > 1:
            out[-1]["order"] = list(order)
    return out


def ordered(order, chans):
    """Channels (a set) in the saved order first, the rest by number; order kept in the save only."""
    order = [c for c in order or () if c in chans]
    return order + sorted(set(chans) - set(order))


def clean_file_tracks(raw):
    """Project's file_tracks as read: {track number: {name, ch, port}}; bad entries dropped."""
    out = {}
    for k, t in (raw.items() if isinstance(raw, dict) else ()):
        if (isinstance(k, str) and k.isdigit() and int(k) < COUNT_MOST and isinstance(t, dict)
                and type(t.get("ch")) is int and 0 <= t["ch"] <= 15):
            name = t.get("name", "")
            out[int(k)] = with_port({"name": clean_name(name) if isinstance(name, str) else "", "ch": t["ch"]},
                                    clean_port(t.get("port")))
    return out


def into_ids(sh):
    """A shape's "into" as track ids: hand-added (>= 0) or -1 - an automatic track's slot."""
    v = sh.get("into")
    return [v] if type(v) is int else list(v) if isinstance(v, list) else []


def next_channel(ch, use10):
    """Channel after ch; wraps 15 -> 0; index 9 (channel 10) skipped unless use10."""
    ch = (ch + 1) % 16
    return ch + 1 if ch == 9 and not use10 else ch


def free_channel(start, used, use10):
    """First free channel after start, going up as next_channel (user 2026-10-31); None = all used."""
    ch = start
    for _ in range(16):
        ch = next_channel(ch, use10)
        if not used.get(ch):
            return ch
    return None


def placed(own, autos):
    """[(own track, automatic tracks before it)] in show order."""
    at = [(t, autos if t["after"] < 0 else min(t["after"], autos)) for t in own]
    return sorted(at, key=lambda p: p[1])  # stable: equal places keep the list's order


def counted(slots, filled):
    """Slots an own track's "after" counts: the ones with notes (filled; None = all); empty kept ones don't count."""
    if filled is None:
        return list(range(len(slots)))
    filled = {int(s) for s in filled}
    return [k for k, s in enumerate(slots) if s in filled]


def plan(slots, own, filled=None):
    """Tracks in write/list order: slot ints and own-track dicts; "after" counts automatic tracks with notes, -1 =
    last."""
    slots = [int(s) for s in slots]
    cuts = [0] + [k + 1 for k in counted(slots, filled)]
    out, k = [], 0
    for t, before in placed(own, len(cuts) - 1):
        at = len(slots) if t["after"] < 0 else cuts[before]
        out += slots[k:at]
        k = max(k, at)
        out.append(t)
    return out + slots[k:]


def clean_file_order(raw):
    """Project's file_order as read: each track number once (+ part keys), else None (the file's order)."""
    if (not isinstance(raw, list) or not 0 < len(raw) <= COUNT_MOST * 2 or any(type(n) is not int or n < 0
                                                                             for n in raw)
            or len(set(raw)) != len(raw)):
        return None
    plain = [n for n in raw if n < PART]
    if sorted(plain) != list(range(len(plain))) or any(key_track(n) >= len(plain) for n in raw):
        return None
    return None if raw == list(range(len(raw))) else list(raw)


def clean_file_gone(raw):
    """Project's file_gone as read: sorted unique track numbers, else []."""
    if not isinstance(raw, list) or len(raw) > COUNT_MOST or any(type(n) is not int or n < 0 for n in raw):
        return []
    return sorted(set(raw))


def clean_file_props(raw):
    """Project's file_props as read: {track number: {name, ch, port, parts, order}}; unchanged ones left out."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for k, v in list(raw.items())[:COUNT_MOST]:
        try:
            n = int(k)
        except (TypeError, ValueError):
            continue
        if n < 0 or not isinstance(v, dict):
            continue
        name = v.get("name") if isinstance(v.get("name"), str) else None
        ch = v.get("ch") if type(v.get("ch")) is int and 0 <= v["ch"] <= 15 else None
        parts = clean_parts(v.get("parts")) if n < PART else []
        # Ch rows' order as dragged (a MIDI has no order inside a track).
        order = [c for c in dict.fromkeys(v.get("order") if isinstance(v.get("order"), list) else [])
                 if type(c) is int and 0 <= c <= 15]
        port = v.get("port") if type(v.get("port")) is int and 0 <= v["port"] <= PORT_MOST else None
        if name is not None or ch is not None or port is not None or parts or len(order) > 1:
            out[n] = {"name": name[:NAME_MOST] if name is not None else None, "ch": ch,
                      **({"port": port} if port is not None else {}), **({"parts": parts} if parts else {}), **({"order": order} if len(order) > 1 else {})}
    return out


def clean_parts(raw):
    """Parts as read: [{id, chs}], ids and channels each once; bad ones dropped."""
    out, ids, used = [], set(), set()
    for p in raw if isinstance(raw, list) else []:
        if not isinstance(p, dict) or type(p.get("id")) is not int or not 0 <= p["id"] < PART // 2 \
                or p["id"] in ids or not isinstance(p.get("chs"), list):
            continue
        chs = [c for c in dict.fromkeys(p["chs"]) if type(c) is int and 0 <= c <= 15 and c not in used]
        if chs and len(out) < PARTS_MOST:
            ids.add(p["id"])
            used |= set(chs)
            out.append({"id": p["id"], "chs": chs})
    return out


def part_key(n, j):
    """Loaded track n's part j as a file_order entry; its track list id is -1 - this."""
    return n + PART * (j + 1)


def key_track(k):
    """Track number of a file_order entry (a part's = its track's)."""
    return k % PART


def key_part(k):
    """Part id of a file_order entry; -1 = the track's own row."""
    return k // PART - 1


def part_keys(props, n_tracks):
    """Every part's file_order entry, by track then row order (props = app.file_props)."""
    return [part_key(n, p["id"]) for n in sorted(props) if n < n_tracks for p in props[n].get("parts", ())]


def file_order(lm, order=None, gone=(), props=None):
    """Loaded MIDI's track numbers in list order: order if it fits the file, else the file's own; gone left out; none
    loaded = []. Piano roll keeps the file's order (user 2026-10-26)."""
    if lm is None:
        return []
    n = len(lm.tracks)
    parts = part_keys(props or {}, n)
    plain = [k for k in order if k < PART] if order is not None else []
    rows = [k for k in order if k < PART or k in parts] if order is not None and len(plain) == n \
        else list(range(n))
    for k in parts:
        if k not in rows:
            at = rows.index(key_track(k)) + 1
            while at < len(rows) and rows[at] >= PART and key_track(rows[at]) == key_track(k):
                at += 1
            rows.insert(at, k)
    # a removed track's parts go too
    return [k for k in rows if k not in gone and key_track(k) not in gone] if gone else rows


def among_file(own, files):
    """Own tracks placed among the loaded MIDI's tracks (file < files), and the rest."""
    head = [t for t in own if t.get("file", files) < files]
    ids = {t["id"] for t in head}
    return head, [t for t in own if t["id"] not in ids]


def full_plan(files, slots, own, filled=None):
    """Every track in list/write order: the loaded MIDI's tracks (-1 - number) with own tracks placed among them, then
    plan's."""
    head, rest = among_file(own, len(files))
    head = sorted(head, key=lambda t: t["file"])  # stable: equal places keep the list's order
    out, j = [], 0
    for k, n in enumerate(files):
        while j < len(head) and head[j]["file"] <= k:
            out.append(head[j])
            j += 1
        out.append(-1 - n)
    return out + head[j:] + plan(slots, rest, filled)


def new_id(own, floor=0):
    """Next track id: past every own track, never below floor (callers pass app.own_next, so a removed track's id is
    never reused)."""
    return max(max((t["id"] for t in own), default=-1) + 1, floor)


def add_tracks(own, slots, row, chs, floor=0, filled=None, files=(), port=0):
    """own + one new track per channel in chs after row (None = end, -1 = first); returns (list, new ids)."""
    rows = full_plan(files, slots, own, filled)
    at = len(rows) if row is None else 0 if row < 0 else row + 1
    first = new_id(own, floor)
    new = [with_port({"id": first + k, "name": "", "ch": ch, "after": -1}, port) for k, ch in enumerate(chs)]
    return from_rows(rows[:at] + new + rows[at:], slots, own + new, filled), [t["id"] for t in new]


def move_rows(rows, moved, gap):
    """Rows with the places in moved taken out and put back at gap, in order (the track list drag)."""
    keep = [r for k, r in enumerate(rows) if k not in moved]
    at = sum(1 for k in range(gap) if k not in moved)
    return keep[:at] + [rows[k] for k in sorted(moved)] + keep[at:]


def from_rows(rows, slots, own, filled=None):
    """Own tracks in rows' order with "after" recomputed; "file" too when rows hold the loaded MIDI's tracks (none
    there, e.g. MIDI missing: "file" kept as it was); unlisted ones go last."""
    live, by_id = {int(s) for s in slots}, {t["id"]: t for t in own}
    count = live if filled is None else live & {int(s) for s in filled}
    out, seen, files, listed = [], 0, 0, set()
    any_file = any(type(r) is int and r < 0 for r in rows)
    later = [False] * len(rows)
    later_file = [False] * len(rows)
    for k in range(len(rows) - 2, -1, -1):
        later[k] = later[k + 1] or (type(rows[k + 1]) is int and rows[k + 1] in live)
        later_file[k] = later_file[k + 1] or (type(rows[k + 1]) is int and rows[k + 1] < 0)
    for k, r in enumerate(rows):
        if type(r) is int:
            seen += r in count
            files += r < 0
        elif r["id"] in by_id and r["id"] not in listed:
            listed.add(r["id"])
            t = dict(by_id[r["id"]], after=seen if later[k] else -1)
            if any_file:
                t.pop("file", None)
                if later_file[k]:
                    t["file"] = files
            out.append(t)
    return out + [t for t in own if t["id"] not in listed]

