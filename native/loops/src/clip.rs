//! Domino's clipboard data, one copied track's items (files/domino_clip.py read_notes): clip_walk. The same walk as
//! the Python (6-byte head: u16 tag + u32 length, stops at an item that doesn't fit), notes in the usual layout
//! (domino_clip.NOTE) read straight off, every other item handed back by its place for the Python to read.
//! NumPy twin: read_notes' own Python walk (notes runs read by note_run).
use crate::pyext::{Out, Outs};
use crate::{room, NdMut};

const NOTE_LEN: usize = 34; // (domino_clip.NOTE.itemsize - 6)

#[inline(always)]
fn u16_at(b: &[u8], i: usize) -> u16 {
    u16::from_le_bytes([b[i], b[i + 1]])
}
#[inline(always)]
fn u32_at(b: &[u8], i: usize) -> u32 {
    u32::from_le_bytes([b[i], b[i + 1], b[i + 2], b[i + 3]])
}

/// A note in the usual layout at i (its 40 bytes are there).
#[inline(always)]
fn usual_note(b: &[u8], i: usize) -> bool {
    u16_at(b, i) == 2001 && u32_at(b, i + 2) == NOTE_LEN as u32 && u16_at(b, i + 6) == 1001 && u32_at(b, i + 8) == 4
        && u16_at(b, i + 16) == 2001 && u32_at(b, i + 18) == 1 && u16_at(b, i + 23) == 2002
        && u32_at(b, i + 25) == 1 && u16_at(b, i + 30) == 2003 && u32_at(b, i + 32) == 4
}

/// Walks body's items: f(place, tag, length, a usual note) for each that fits.
#[inline(always)]
fn walk(body: &[u8], mut f: impl FnMut(usize, u16, usize, bool)) {
    let mut i = 0usize;
    while i + 6 <= body.len() {
        let (t, n) = (u16_at(body, i), u32_at(body, i + 2) as usize);
        if n > body.len() - i - 6 {
            return;
        }
        f(i, t, n, t == 2001 && n == NOTE_LEN && usual_note(body, i));
        i += 6 + n;
    }
}

/// fastloops.byte_runs: runs of src (start, length) one after another into out (Copy to Domino's notes with their
/// CCs among them: domino_clip.with_cc) -> bytes written; a run outside src / out too small = FAILED.
pub fn byte_runs(src: &[u8], start: &[i64], len: &[i64], out: &mut [u8]) -> i64 {
    if len.len() < start.len() {
        return crate::FAILED;
    }
    let mut o = 0usize;
    for (&s, &n) in start.iter().zip(len) {
        if s < 0 || n < 0 || s as u64 + n as u64 > src.len() as u64 || n as usize > out.len() - o {
            return crate::FAILED;
        }
        let (s, n) = (s as usize, n as usize);
        out[o..o + n].copy_from_slice(&src[s..s + n]);
        o += n;
    }
    o as i64
}

/// fastloops.rides_walk: notes/passengers.py's packed CCs (pack_cc after unzipping: 18-byte heads "<qIHI" = tick,
/// track, tag, body length, then the body) -> how many; the first out.sh[0] of them written into out as rows (tick,
/// track, tag, body start, body length) in order (called once with no room to count, then with room made in Python:
/// hunt 2026-12-18, room for every possible head + a copy peaked ~50 % over the old walk). A cut-off head or body =
/// FAILED (the Python walk then raises).
pub fn rides_walk(raw: &[u8], out: NdMut<i64, 2>) -> i64 {
    let rows = out.sh[0];
    if out.sh[1] != 5 || out.d.len() < rows * 5 {
        return crate::FAILED;
    }
    let (mut i, mut k) = (0usize, 0usize);
    while i < raw.len() {
        if raw.len() - i < 18 {
            return crate::FAILED;
        }
        let n = u32_at(raw, i + 14) as usize;
        if n > raw.len() - i - 18 {
            return crate::FAILED;
        }
        if k < rows {
            let mut tick = [0u8; 8];
            tick.copy_from_slice(&raw[i..i + 8]);
            out.d[k * 5..k * 5 + 5].copy_from_slice(&[i64::from_le_bytes(tick), u32_at(raw, i + 8) as i64,
                                                      u16_at(raw, i + 12) as i64, (i + 18) as i64, n as i64]);
        }
        k += 1;
        i += 18 + n;
    }
    k as i64
}

/// fastloops.clip_walk: one track item's body -> (notes in the usual layout as rows (tick, gate, key, velocity,
/// place), every other item as rows (tag, place, length)), both in the body's order.
pub fn clip_walk(body: &[u8]) -> Outs {
    // (one pass: a usual note takes 40 bytes, so their room is known; other items grow as met)
    let mut notes: Vec<i64> = room(body.len() / 40 * 5)?;
    let mut other: Vec<i64> = room(64)?;
    let mut fail = 0i64;
    walk(body, |i, t, n, note| {
        if note {
            notes.extend_from_slice(&[u32_at(body, i + 12) as i64, u32_at(body, i + 36) as i64, body[i + 22] as i64,
                                      body[i + 29] as i64, i as i64]);
        } else if fail == 0 {
            if other.len() + 3 > other.capacity() && other.try_reserve(other.capacity().max(64)).is_err() {
                fail = crate::NO_MEMORY;
                return;
            }
            other.extend_from_slice(&[t as i64, i as i64, n as i64]);
        }
    });
    if fail != 0 {
        return Err(fail);
    }
    Ok(vec![Out::I64(notes, 5), Out::I64(other, 3)])
}
