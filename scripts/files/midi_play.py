"""The byte loops for playing a loaded MIDI (Load MIDI group D). Plain Python here; our own loops (native/loops) do
the very same in Rust (play_read / play_order / play_hist / play_emit), so both give identical results.

read   many tracks' channel events from their bytes, up to a tick (what playing needs)
programs  a track's program / bank state at a byte place (where playing starts: the instruments in effect there)
order  events of many tracks put in tick order (counting sort: each track's own order kept, earlier tracks first)
order_count / order_place  the same in halves, for a window read on several threads
stamp  Kestrel (GPU): events with the frame each sounds at, exact copies on a tick sent once
condense / stamp_pre  Kestrel (GPU): a part too dense to read live, read ahead with its copies collapsed / played
hist   how many note-ons each synth gets in one step, by velocity (the note budget's thinning)
emit   one step's events as raw MIDI bytes for each synth: thinned, muted and late notes left out together with
       their note-offs (a key's counter of offs still to skip), controllers to every synth of their channel"""

import numpy as np

def read(b, at, size, t1, tick, run, nxt, used, kn, out_t, out_m, out_k, n, base, sk, sk_i, sk_end, count, opened,
         slot):
    """Channel events of many tracks before tick t1 into out_t / out_m / out_k; returns the count. Program and bank
    changes kept (user 2026-10-25: the file's instruments play). A track stops at its first event at or after t1, or at
    one cut by its bytes. count: notes only tallied into opened, none kept."""
    for j in range(len(at)):
        p = at[j]
        end = at[j] + size[j]
        tk = tick[j]
        rn = run[j]
        nxt[j] = -1
        si = sk_i[j]
        while p < end:
            pos = base[j] + p - at[j]
            while si < sk_end[j] and sk[si] < pos:
                si += 1
            hid = si < sk_end[j] and sk[si] == pos
            q = p
            d = 0
            whole = True
            while True:
                if q >= end:
                    whole = False
                    break
                c = np.int64(b[q])
                q += 1
                d = (d << 7) | (c & 127)
                if c < 128:
                    break
            if whole and q >= end:
                whole = False
            if not whole:
                break
            t = tk + d
            if t >= t1:
                nxt[j] = t
                break
            s = np.int64(b[q])
            if s >= 128:
                q += 1
            else:
                s = rn
            if s < 0xF0:
                hi = s >> 4
                need = 1 if hi == 0xC or hi == 0xD else 2
                if q + need > end:
                    break
                if s >= 128:
                    rn = s
                a = np.int64(b[q])
                v = np.int64(b[q + 1]) if need == 2 else np.int64(0)
                keep = True
                if (hi == 0x8 or hi == 0x9 or hi == 0xA) and a >= 128:
                    keep = False
                if hid and (hi == 0x8 or hi == 0x9):
                    keep = False
                if count and keep and (hi == 0x8 or hi == 0x9 or hi == 0xA):
                    if hi != 0xA:
                        ln = slot[j] * 2048 + (s & 15) * 128 + (a & 127)
                        if hi == 0x9 and v > 0:
                            opened[ln] += 1
                        elif opened[ln] > 0:
                            opened[ln] -= 1
                    keep = False
                if keep:
                    out_t[n] = t
                    out_m[n] = s | (a & 127) << 8 | (v & 127) << 16
                    out_k[n] = kn[j]
                    n += 1
                q += need
            else:
                if s == 0xFF:
                    if q >= end:
                        break
                    q += 1
                ln = 0
                whole = True
                while True:
                    if q >= end:
                        whole = False
                        break
                    c = np.int64(b[q])
                    q += 1
                    ln = (ln << 7) | (c & 127)
                    if c < 128:
                        break
                q += ln
                if not whole or q > end:
                    break
            tk = t
            p = q
        tick[j] = tk
        run[j] = rn
        used[j] = p - at[j]
        sk_i[j] = si
    return n


PS_TICK, PS_RUN, PS_BANK, PS_PTICK, PS_PVAL, PS_BTICK = 0, 1, 2, 18, 34, 50  # st slots: as midi_scan's
PS_SIZE = 66  # st size: tick, run, then four 16-channel arrays (bank, program tick, program value, bank tick)


def programs(b, p, end, st):
    """Walks the events in b[p:end] for each channel's bank and last program change, into st (tick + 1 stored, so 0 =
    none); returns where it stopped (an event cut at end: call again with more)."""
    tk = st[PS_TICK]
    rn = st[PS_RUN]
    while p < end:
        q = p
        d = 0
        whole = True
        while True:
            if q >= end:
                whole = False
                break
            c = np.int64(b[q])
            q += 1
            d = (d << 7) | (c & 127)
            if c < 128:
                break
        if not whole or q >= end:
            break
        s = np.int64(b[q])
        if s >= 128:
            q += 1
        else:
            s = rn
        if s < 0xF0:
            hi = s >> 4
            need = 1 if hi == 0xC or hi == 0xD else 2
            if q + need > end:
                break
            if s >= 128:
                rn = s
            ch = s & 15
            a = np.int64(b[q]) & 127
            if hi == 0xB and need == 2:
                v = np.int64(b[q + 1]) & 127
                if a == 0:
                    st[PS_BANK + ch] = (st[PS_BANK + ch] & ~np.int64(127)) | v
                    st[PS_BTICK + ch] = tk + d + 1
                elif a == 32:
                    st[PS_BANK + ch] = (st[PS_BANK + ch] & 127) | (v << 7)
                    st[PS_BTICK + ch] = tk + d + 1
            elif hi == 0xC:
                st[PS_PTICK + ch] = tk + d + 1
                st[PS_PVAL + ch] = a | (st[PS_BANK + ch] << 7)
            q += need
        else:
            if s == 0xFF:
                if q >= end:
                    break
                q += 1
            ln = 0
            whole = True
            while True:
                if q >= end:
                    whole = False
                    break
                c = np.int64(b[q])
                q += 1
                ln = (ln << 7) | (c & 127)
                if c < 128:
                    break
            q += ln
            if not whole or q > end:
                break
        tk += d
        p = q
    st[PS_TICK] = tk
    st[PS_RUN] = rn
    return p


def order(ticks, ms, ks, base, span, out_t, out_m, out_k):
    """Events with ticks base .. base + span - 1 into out_* in tick order (counting sort; earlier tracks first on a
    tick)."""
    count = np.zeros(span + 1, np.int64)
    for i in range(len(ticks)):
        count[ticks[i] - base + 1] += 1
    for k in range(span):
        count[k + 1] += count[k]
    for i in range(len(ticks)):
        k = ticks[i] - base
        j = count[k]
        out_t[j] = ticks[i]
        out_m[j] = ms[i]
        out_k[j] = ks[i]
        count[k] = j + 1


def order_count(ticks, base, count):
    """order's first half for one part: counts each tick's events into count."""
    for i in range(len(ticks)):
        count[ticks[i] - base] += 1


def order_place(ticks, ms, ks, base, at, out_t, out_m, out_k):
    """order's second half for one part: each event to its place in out_* (at, from order_count)."""
    for i in range(len(ticks)):
        k = ticks[i] - base
        j = at[k]
        out_t[j] = ticks[i]
        out_m[j] = ms[i]
        out_k[j] = ks[i]
        at[k] = j + 1


def hist(ms, trk, i0, i1, ticks, t_late, muted, tport, ports, synths, h):
    """Adds the note-ons of events i0..i1 that would play (not muted, not late) to h[synth, velocity]. muted[track]: one
    bit per channel, all bits = whole track. ports < 0: each port its own synth (Maestro's ports)."""
    exact = ports < 0
    per = 1 if exact or ports >= synths else synths // ports
    for i in range(i0, i1):
        m = ms[i]
        if (m & 0xF0) != 0x90:
            continue
        v = (m >> 16) & 127
        if v == 0 or (muted[trk[i]] >> (m & 15)) & 1 or ticks[i] < t_late:
            continue
        port = tport[trk[i]]
        ch = m & 15
        if exact:
            r = port
        else:
            r = (port + ch) % synths if ports >= synths else port % ports * per + ((m >> 8) & 127) * 5 % per
        h[r, v] += 1


COPY_TABLE = 1 << 20  # stamp's copy table size: a power of two (hash masked with size - 1)
COPY_PROBES = 64  # places probed per key; none free = sent on its own


def stamp(ms, trk, i0, i1, ticks, muted, tport, mt, ms_, mspt, base, rate, least, fr, out, tr, counts, cp,
          tab_key, tab_gen, tab_at, head, tail, val, nxt, st):
    """Kestrel (GPU): events i0..i1 into fr / out / tr (frame, message with port, note-budget share: channel + port);
    returns the count. Exact copies sent once (cp = how many); the sent note ends at its last copy's off (user
    2026-11-05). Muted and late note-ons left out with their offs. counts[0] / [1] += wanted / sent. Needs room for a
    node per note-on (Line.room)."""
    n = 0
    j = 0
    while 0 <= i0 < len(ticks) and j + 1 < len(mt) and mt[j + 1] <= ticks[i0]:
        j += 1
    last_t = -1
    for i in range(i0, i1):
        t = ticks[i]
        if t != last_t:
            last_t = t
            counts[2] += 1  # new tick: copy table starts empty (new generation)
        while j + 1 < len(mt) and mt[j + 1] <= t:
            j += 1
        f = base + rate * (ms_[j] + (t - mt[j]) * mspt[j])
        f = 0.0 if f < 0.0 else f
        m = ms[i]
        hi = (m & 0xFF) >> 4
        port = tport[trk[i]]
        if hi == 0x8 or hi == 0x9:
            # port % 16 as Kestrel: past 16 ports, read-ahead and live reading must count the same port
            q = ((port % 16) * 16 + (m & 15)) * 128 + ((m >> 8) & 127)
            if hi == 0x9 and (m >> 16) & 127 > 0:
                d = 1  # 1 = left out, -1 = sent
                hh = -1  # its copy-table slot, -1 = none
                # muted = not wanted: not counted as thinned, or it shows Overloaded
                if not (muted[trk[i]] >> (m & 15)) & 1:
                    counts[0] += 1
                    if f >= least:
                        counts[1] += 1
                        key = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
                        h = (int(key) * 2654435761) & (COPY_TABLE - 1)
                        found = -1
                        for _ in range(COPY_PROBES):
                            if tab_gen[h] != counts[2]:
                                tab_gen[h] = counts[2]
                                tab_key[h] = key
                                hh = h
                                break
                            if tab_key[h] == key:
                                found = tab_at[h]
                                hh = h
                                break
                            h = (h + 1) & (COPY_TABLE - 1)
                        # join the sent group still on this key's line (an off this tick may have ended it); else a note
                        # of its own
                        if found >= 0 and val[found >> 32] < 0:
                            w = found >> 32
                            for _ in range(COPY_PROBES):
                                if w == tail[q] or w < 0:
                                    break
                                w = nxt[w]
                            if w >= 0 and w == tail[q]:
                                cp[found & 0xFFFFFFFF] += 1  # one more copy of the sent note: its off waits
                                val[found >> 32] -= 1
                                continue
                        d = -1
                # at the back of its key's line (Line); a sent note starts a group
                b = tail[q]
                if b >= 0 and d > 0 and val[b] > 0:
                    val[b] += d
                else:
                    k = st[0]
                    if k >= 0:
                        st[0] = nxt[k]
                    else:
                        k = st[2]
                        st[2] += 1
                    val[k] = d
                    nxt[k] = -1
                    if b >= 0:
                        nxt[b] = k
                    else:
                        head[q] = k
                    tail[q] = k
                    if d < 0 and hh >= 0:
                        tab_at[hh] = np.int64(n) | (np.int64(k) << 32)
                if d > 0:
                    continue
                st[3] += 1
            else:
                # ends the key's oldest note; an off of a left-out note is left out too; none there = goes on, ending
                # nothing
                k = head[q]
                if k >= 0:
                    v = val[k]
                    val[k] = v - 1 if v > 0 else v + 1
                    if val[k] == 0:
                        head[q] = nxt[k]
                        if nxt[k] < 0:
                            tail[q] = -1
                        nxt[k] = st[0]
                        st[0] = k
                    if v > 0 or v < -1:
                        continue
                    st[3] -= 1
        # late note-offs / controllers go at least (first block not made yet); a frame already made would break that
        # block's ranking
        fr[n] = np.uint64((least if f < least else f) + 0.5)
        out[n] = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
        # note budget shares by channel + port, not by track (user 2026-10-27 took my pick: per track, stacked lines
        # lost their loudness)
        tr[n] = (m & 15) | (port % 16) << 4
        cp[n] = 1
        n += 1
    return n


def condense(ts, ms, ks, tport, n, out_t, out_m, out_tr, out_cp, tab_key, tab_gen, tab_at, counts, last_on):
    """Kestrel (GPU) read-ahead of a dense part: events in tick order into out_*, exact copies collapsed (cp = how
    many); returns the count. Called piece after piece: counts[2] / [3] carry over, don't reset. counts: [0] note-ons
    read, [2] copy generation, [3] last tick."""
    for i in range(len(ts)):
        t = ts[i]
        if t != counts[3]:
            counts[3] = t
            counts[2] += 1
        m = ms[i]
        hi = (m & 0xFF) >> 4
        port = tport[ks[i]]
        if hi == 0x8 or hi == 0x9:
            q = ((port % 16) * 16 + (m & 15)) * 128 + ((m >> 8) & 127)
            if hi == 0x9 and (m >> 16) & 127 > 0:
                counts[0] += 1
                key = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
                h = (int(key) * 2654435761) & (COPY_TABLE - 1)
                found = -1
                for _ in range(COPY_PROBES):
                    if tab_gen[h] != counts[2]:
                        tab_gen[h] = counts[2]
                        tab_key[h] = key
                        tab_at[h] = n
                        break
                    if tab_key[h] == key:
                        found = tab_at[h]
                        break
                    h = (h + 1) & (COPY_TABLE - 1)
                if found >= 0:
                    out_cp[found] += 1
                    continue
                last_on[q] = n
            else:  # offs collapse too, never past a note-on of their key
                key = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
                h = (int(key) * 2654435761) & (COPY_TABLE - 1)
                found = -1
                for _ in range(COPY_PROBES):
                    if tab_gen[h] != counts[2]:
                        tab_gen[h] = counts[2]
                        tab_key[h] = key
                        tab_at[h] = n
                        break
                    if tab_key[h] == key:
                        found = tab_at[h]
                        break
                    h = (h + 1) & (COPY_TABLE - 1)
                if found >= 0 and found > last_on[q]:
                    out_cp[found] += 1
                    continue
                if found >= 0:  # a note-on came between: this off starts a new run
                    tab_at[h] = n
        out_t[n] = t
        out_m[n] = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
        out_tr[n] = (m & 15) | (port % 16) << 4
        out_cp[n] = 1
        n += 1
    return n


def condense_times(ts, ms, ks, tport, times, n, out_t, out_m, out_tr, out_cp, tab_key, tab_gen, tab_at, counts,
                   last_on):
    """condense with exact track copies read once: times[track] = how often each of its notes counts. The same notes
    start and end on each tick as with every copy read (only the order inside a tick can differ)."""
    for i in range(len(ts)):
        t = ts[i]
        if t != counts[3]:
            counts[3] = t
            counts[2] += 1
        m = ms[i]
        hi = (m & 0xFF) >> 4
        port = tport[ks[i]]
        many = times[ks[i]]
        if hi == 0x8 or hi == 0x9:
            q = ((port % 16) * 16 + (m & 15)) * 128 + ((m >> 8) & 127)
            if hi == 0x9 and (m >> 16) & 127 > 0:
                counts[0] += many
                key = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
                h = (int(key) * 2654435761) & (COPY_TABLE - 1)
                found = -1
                for _ in range(COPY_PROBES):
                    if tab_gen[h] != counts[2]:
                        tab_gen[h] = counts[2]
                        tab_key[h] = key
                        tab_at[h] = n
                        break
                    if tab_key[h] == key:
                        found = tab_at[h]
                        break
                    h = (h + 1) & (COPY_TABLE - 1)
                if found >= 0:
                    out_cp[found] += many
                    continue
                last_on[q] = n
            else:  # offs collapse too, never past a note-on of their key
                key = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
                h = (int(key) * 2654435761) & (COPY_TABLE - 1)
                found = -1
                for _ in range(COPY_PROBES):
                    if tab_gen[h] != counts[2]:
                        tab_gen[h] = counts[2]
                        tab_key[h] = key
                        tab_at[h] = n
                        break
                    if tab_key[h] == key:
                        found = tab_at[h]
                        break
                    h = (h + 1) & (COPY_TABLE - 1)
                if found >= 0 and found > last_on[q]:
                    out_cp[found] += many
                    continue
                if found >= 0:  # a note-on came between: this off starts a new run
                    tab_at[h] = n
        out_t[n] = t
        out_m[n] = np.uint32(m & 0xFFFFFF) | np.uint32(port % 16) << np.uint32(24)
        out_tr[n] = (m & 15) | (port % 16) << 4
        out_cp[n] = many
        n += 1
    return n


def stamp_pre(ts, ms, trs, cps, t0, i0, i1, mt, ms_, mspt, base, rate, least, fr, out, tr, cp, counts, dry,
              head, tail, val, nxt, st):
    """stamp for a read-ahead part (condense's arrays, ticks from t0); returns how many (room: pre_room). dry: no
    output, but the line takes every note-on. counts[0] / [1] += wanted / sent. cps[i] offs end that many oldest
    notes."""
    n = 0
    j = 0
    # int(): ts may be int32, and int32 + t0 past 2^31 would wrap
    while 0 <= i0 < len(ts) and j + 1 < len(mt) and mt[j + 1] <= int(ts[i0]) + t0:
        j += 1
    for i in range(i0, i1):
        t = int(ts[i]) + t0
        while j + 1 < len(mt) and mt[j + 1] <= t:
            j += 1
        f = base + rate * (ms_[j] + (t - mt[j]) * mspt[j])
        f = 0.0 if f < 0.0 else f
        m = ms[i]
        hi = (m & 0xFF) >> 4
        if hi == 0x8 or hi == 0x9:
            q = (((m >> 24) & 15) * 16 + (m & 15)) * 128 + ((m >> 8) & 127)
            c = np.int64(cps[i])
            if hi == 0x9 and (m >> 16) & 127 > 0:
                counts[0] += c
                sent = not dry and f >= least
                if sent:
                    counts[1] += c
                    st[3] += 1
                # at the back of its key's line (Line); sent = one group of c copies, off at the last
                d = -c if sent else c
                b = tail[q]
                if b >= 0 and d > 0 and val[b] > 0:
                    val[b] += d
                else:
                    k = st[0]
                    if k >= 0:
                        st[0] = nxt[k]
                    else:
                        k = st[2]
                        st[2] += 1
                    val[k] = d
                    nxt[k] = -1
                    if b >= 0:
                        nxt[b] = k
                    else:
                        head[q] = k
                    tail[q] = k
                if not sent:
                    continue
            else:  # c offs: each ends the key's oldest note; one off goes out per sent group ended
                s = 0
                while c > 0 and head[q] >= 0:
                    k = head[q]
                    v = val[k]
                    if v > 0:
                        take = v if v < c else c
                        val[k] = v - take
                    else:
                        take = -v if -v < c else c
                        val[k] = v + take
                        if val[k] == 0:
                            s += 1
                    c -= take
                    if val[k] == 0:
                        head[q] = nxt[k]
                        if nxt[k] < 0:
                            tail[q] = -1
                        nxt[k] = st[0]
                        st[0] = k
                st[3] -= s
                if s == 0 or dry:
                    continue
                g = np.uint64((least if f < least else f) + 0.5)
                for _ in range(s):
                    fr[n] = g
                    out[n] = m
                    tr[n] = trs[i]
                    cp[n] = 1
                    n += 1
                continue
        if dry:
            continue
        fr[n] = np.uint64((least if f < least else f) + 0.5)
        out[n] = m
        tr[n] = trs[i]
        cp[n] = cps[i]
        n += 1
    return n


OPEN = 16 * 16 * 128  # the line's places: port % 16 x channel x key


class Line:
    """Note-off line for Kestrel (GPU): each key place (port % 16 x channel x key) keeps its notes in order, so a
    left-out note's off goes too (user 2026-11-05: a sent group ends at its longest copy). val > 0: left out; val < 0:
    one sent note + copies, -val in all (stamp), or -val notes sent (emit). head / tail per place, nxt per node, st =
    [free node, -, next unused, sent not ended]."""

    def __init__(self, nodes=1 << 16, places=OPEN):
        """places: OPEN for Kestrel; Built-in BASSMIDI's emit = SKIP's (port % 64 x channel x key)."""
        self.places = places
        self.head = np.full(places, -1, np.int64)
        self.tail = np.full(places, -1, np.int64)
        self.val = np.zeros(nodes, np.int64)
        self.nxt = np.full(nodes, -1, np.int64)
        self.st = np.array([-1, 0, 0, 0], np.int64)

    def arrays(self):
        return self.head, self.tail, self.val, self.nxt, self.st

    def room(self, more):
        if self.st[2] + more > len(self.val):
            size = max(2 * len(self.val), int(self.st[2] + more))
            self.val = np.concatenate([self.val, np.zeros(size - len(self.val), np.int64)])
            self.nxt = np.concatenate([self.nxt, np.full(size - len(self.nxt), -1, np.int64)])

    def reset(self, skip=None):
        """Empty every line (every sound stopped); then add the skip counts."""
        self.head[:] = -1
        self.tail[:] = -1
        self.st[:] = (-1, 0, 0, 0)
        if skip is not None:
            self.add(skip)

    def add(self, skip):
        """Add skip[port x channel x key] notes left out, at the back of their lines."""
        c = np.asarray(skip, np.int64).reshape(-1, self.places).sum(0)
        qs = np.flatnonzero(c > 0)
        self.room(len(qs))
        head, tail, val, nxt, st = self.arrays()
        for q in qs.tolist():
            b = int(tail[q])
            if b >= 0 and val[b] > 0:
                val[b] += c[q]
                continue
            k = int(st[2])
            st[2] += 1
            val[k], nxt[k] = c[q], -1
            if b >= 0:
                nxt[b] = k
            else:
                head[q] = k
            tail[q] = k

    def left_out(self):
        """Waiting left-out note count per SKIP place (port x channel x key)."""
        out = np.zeros(OPEN * 4, np.int64)
        for q in np.flatnonzero(self.head >= 0).tolist():
            k = int(self.head[q])
            while k >= 0:
                if self.val[k] > 0:
                    out[q] += self.val[k]
                k = int(self.nxt[k])
        return out


def pre_room(ms, cps, i0, i1, st):
    """Room stamp_pre needs for events i0..i1: each, plus extra offs, capped by notes sounding (st[3]); uncapped, a play
    started after a wall would ask for room for its billion note ends."""
    m = ms[i0:i1]
    hi = (m & 0xF0) >> 4
    off = (hi == 0x8) | ((hi == 0x9) & (((m >> 16) & 127) == 0))
    on = (hi == 0x9) & ~off
    return int(i1 - i0 + min(np.int64(cps[i0:i1][off].astype(np.int64).sum()), int(st[3]) + int(on.sum())))


def ons_in(ms, i0, i1):
    """Note-ons among events i0..i1."""
    m = ms[i0:i1]
    return int((((m & 0xF0) == 0x90) & (((m >> 16) & 127) > 0)).sum())


def pre_nodes(ms, i0, i1):
    """Nodes stamp_pre needs over events i0..i1: two per note-on (one short wrote past the line's end)."""
    return 2 * ons_in(ms, i0, i1)


def emit(ms, trk, i0, i1, ticks, t_late, muted, tport, ports, synths, thr, room, out, lens, three,
         head, tail, val, nxt, st):
    """Write events i0..i1 as raw MIDI bytes into out; returns the event it stopped before (no room). Needs room for a
    node per note-on (Line.room). Keeps a queue per key, not a counter: a counter let kept notes ring past their own
    off."""
    cap = out.shape[1]
    exact = ports < 0
    per = 1 if exact or ports >= synths else synths // ports
    for i in range(i0, i1):
        m = ms[i]
        s = m & 0xFF
        hi = s >> 4
        ch = s & 15
        port = tport[trk[i]]
        size = 2 if (hi == 0xC or hi == 0xD) and not three else 3
        if hi == 0x8 or hi == 0x9 or hi == 0xA:
            key = (m >> 8) & 127
            # Fewer ports than synths: a key always goes to the same synth of its port's block (user 2026-11-18: copies
            # on two synths sounded phased, so one synth plays them together). Otherwise by port + channel.
            if exact:
                r = port
            else:
                r = (port + ch) % synths if ports >= synths else port % ports * per + key * 5 % per
            if lens[r] + 3 > cap:
                return i
            q = ((port % 64) * 16 + ch) * 128 + key
            v = (m >> 16) & 127
            if hi == 0x9 and v > 0:
                go = not (muted[trk[i]] >> ch) & 1 and ticks[i] >= t_late
                if go and v < thr[r]:
                    go = v == thr[r] - 1 and room[r] > 0
                    if go:
                        room[r] -= 1
                d = -1 if go else 1
                b = tail[q]
                if b >= 0 and (val[b] > 0) == (d > 0):
                    val[b] += d
                else:
                    k = st[0]
                    if k >= 0:
                        st[0] = nxt[k]
                    else:
                        k = st[2]
                        st[2] += 1
                    val[k] = d
                    nxt[k] = -1
                    if b >= 0:
                        nxt[b] = k
                    else:
                        head[q] = k
                    tail[q] = k
                if not go:
                    continue
            elif hi != 0xA:
                # ends the key's oldest note; a left-out note's off is left out too
                k = head[q]
                if k >= 0:
                    v = val[k]
                    val[k] = v - 1 if v > 0 else v + 1
                    if val[k] == 0:
                        head[q] = nxt[k]
                        if nxt[k] < 0:
                            tail[q] = -1
                        nxt[k] = st[0]
                        st[0] = k
                    if v > 0:
                        continue
            o = lens[r]
            out[r, o] = s
            out[r, o + 1] = (m >> 8) & 127
            out[r, o + 2] = (m >> 16) & 127
            lens[r] = o + 3
        else:
            if exact:
                first = port
            else:
                first = port % ports * per if ports < synths else (port + ch) % synths
            for r in range(first, first + per):
                if lens[r] + size > cap:
                    return i
            for r in range(first, first + per):
                o = lens[r]
                out[r, o] = s
                out[r, o + 1] = (m >> 8) & 127
                if size == 3:
                    out[r, o + 2] = (m >> 16) & 127
                lens[r] = o + size
    return i1
