// SPDX-License-Identifier: MPL-2.0
//! Follow ARM control flow in a single verified image. Never infer a new
//! overlay or instruction set from a PC shared by multiple images.
use super::arm;
use std::collections::{BTreeSet, VecDeque};

type Site = (u8, u8, u32, u32);

// ALKJ wireless overlay only. A pair of literal loads supplies the task
// callbacks to the registration routine. Require all three ARM instructions
// in this image's reachable set, not just a pointer-looking word.
pub fn wireless_callbacks(sites: &mut BTreeSet<Site>, base: u32, code: &[u8]) -> usize {
    let fetch = |pc: u32| -> Option<u32> {
        if pc & 3 != 0 {
            return None;
        }
        let offset = pc.checked_sub(base)? as usize;
        Some(u32::from_le_bytes(
            code.get(offset..)?.get(..4)?.try_into().ok()?,
        ))
    };
    let mut pending = BTreeSet::new();
    for &(cpu, mode, pc, raw) in sites.iter() {
        if (cpu, mode) != (0, 0) || raw >> 24 != 0xeb || fetch(pc) != Some(raw) {
            continue;
        }
        let delta = (((raw << 8) as i32) >> 6) as u32;
        if pc.wrapping_add(8).wrapping_add(delta) != 0x020102e0 {
            continue;
        }
        let callback = |back, reg| -> Option<Site> {
            let at = pc.checked_sub(back)?;
            let load = fetch(at)?;
            if load >> 12 != (0xe59f0 | reg) || !sites.contains(&(0, 0, at, load)) {
                return None;
            }
            let ptr = fetch(at.checked_add(8 + (load & 4095))?)?;
            Some((0, 0, ptr, fetch(ptr)?))
        };
        if let (Some(first), Some(second)) = (callback(8, 1u32), callback(4, 2u32)) {
            pending.extend([first, second]);
        }
    }
    let before = sites.len();
    sites.append(&mut pending);
    sites.len() - before
}

// ARM9 wireless overlay switch idiom: CMP Rn,#limit; ADDLS PC,PC,Rn,LSL #2;
// B default; B case0; ...; B caseN. The PC operand points past the default.
// Only accept a complete in-image table after a reachable guard and dispatch.
pub fn wireless_switches(sites: &mut BTreeSet<Site>, base: u32, code: &[u8]) -> usize {
    let fetch = |pc: u32| -> Option<u32> {
        let offset = pc.checked_sub(base)? as usize;
        Some(u32::from_le_bytes(
            code.get(offset..)?.get(..4)?.try_into().ok()?,
        ))
    };
    let mut pending = BTreeSet::new();
    for &(cpu, mode, pc, cmp) in sites.iter() {
        if (cpu, mode) != (0, 0)
            || pc & 3 != 0
            || cmp & 0xfff0_ff00 != 0xe350_0000
            || fetch(pc) != Some(cmp)
        {
            continue;
        }
        let reg = (cmp >> 16) & 15;
        let add = 0x908f_f100 | reg;
        let Some(dispatch) = pc.checked_add(4) else {
            continue;
        };
        if reg == 15 || !sites.contains(&(0, 0, dispatch, add)) || fetch(dispatch) != Some(add) {
            continue;
        }
        let entry = |index: u32| -> Option<Site> {
            let at = pc.checked_add(8 + index * 4)?;
            let branch = fetch(at)?;
            if branch >> 24 != 0xea {
                return None;
            }
            let offset = (((branch << 8) as i32) >> 6) as u32;
            fetch(at.wrapping_add(8).wrapping_add(offset))?;
            Some((0, 0, at, branch))
        };
        // Index zero here is the default branch. Do not infer partial tables.
        if let Some(table) = (0..=(cmp & 255) + 1).map(entry).collect::<Option<Vec<_>>>() {
            pending.extend(table);
        }
    }
    let before = sites.len();
    sites.append(&mut pending);
    sites.len() - before
}

pub fn expand(
    sites: &mut BTreeSet<Site>,
    cpu: u8,
    base: u32,
    code: &[u8],
    start: u32,
    end: u32,
) -> (usize, usize) {
    let fetch = |pc: u32| -> Option<u32> {
        if !(start..end).contains(&pc) || pc & 3 != 0 {
            return None;
        }
        let offset = pc.checked_sub(base)? as usize;
        Some(u32::from_le_bytes(
            code.get(offset..)?.get(..4)?.try_into().ok()?,
        ))
    };
    let mut queue = VecDeque::new();
    for &(id, mode, pc, raw) in sites.iter() {
        if cpu == id && mode == 0 && fetch(pc) == Some(raw) {
            queue.push_back(pc);
        }
    }
    let mut visited = BTreeSet::new();
    let mut boundaries = 0;
    let before = sites.len();
    while let Some(pc) = queue.pop_front() {
        if !visited.insert(pc) {
            continue;
        }
        let Some(raw) = fetch(pc) else {
            boundaries += 1;
            continue;
        };
        if arm::lower(cpu, pc, raw).is_err() {
            boundaries += 1;
            continue;
        }
        sites.insert((cpu, 0, pc, raw));
        let w = raw & 0x0fff_ffff;
        let cond = raw >> 28;
        let next = pc.wrapping_add(4);
        if w >> 25 == 5 {
            // BLX switches state. Only its ARM continuation is known here.
            if cond != 15 {
                let delta = (((w << 8) as i32) >> 6) as u32;
                queue.push_back(pc.wrapping_add(8).wrapping_add(delta));
            } else {
                boundaries += 1;
            }
            if cond != 14 || w & (1 << 24) != 0 {
                queue.push_back(next);
            }
            continue;
        }
        let branch = w & 0x0fff_fff0 == 0x012f_ff10;
        let call = w & 0x0fff_fff0 == 0x012f_ff30;
        let writes_pc = match w >> 25 {
            4 => w & (1 << 20) != 0 && w & 0x8000 != 0,
            2 | 3 => w & (1 << 20) != 0 && w & 0xf000 == 0xf000,
            _ => w & 0xf000 == 0xf000 && w & 0x0db0_fff0 != 0x0120_f000,
        };
        if branch || call || writes_pc {
            boundaries += 1;
        }
        if call || cond != 14 || (!branch && !writes_pc) {
            queue.push_back(next);
        }
    }
    (sites.len() - before, boundaries)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn wireless_registration_requires_both_literals_in_the_same_image() {
        let base = 0x02010300u32;
        // BL at base+8 targets base-32. The two literals follow the return.
        let words = [
            0xe59f1008,
            0xe59f2008,
            0xebfffff4,
            0xe12fff1e,
            base + 24,
            base + 28,
            0xe12fff1e,
            0xe12fff1e,
        ];
        let run = |words: [u32; 8], count, cpu, mode| {
            let code: Vec<_> = words.iter().flat_map(|w| w.to_le_bytes()).collect();
            let mut sites: BTreeSet<_> = words
                .iter()
                .take(count)
                .enumerate()
                .map(|(i, &raw)| (cpu, mode, base + i as u32 * 4, raw))
                .collect();
            let n = wireless_callbacks(&mut sites, base, &code);
            assert_eq!(wireless_callbacks(&mut sites, base, &code), 0);
            n
        };
        assert_eq!(run(words, 3, 0, 0), 2);
        assert_eq!(run(words, 2, 0, 0), 0);
        assert_eq!(run(words, 3, 1, 0), 0);
        assert_eq!(run(words, 3, 0, 1), 0);
        for (index, value) in [
            (0, 0xe59f2008),
            (1, 0x159f2008),
            (2, 0xebfffff5),
            (2, 0xeafffff4),
            (4, base - 4),
            (5, base + 32),
            (5, base + 29),
        ] {
            let mut bad = words;
            bad[index] = value;
            assert_eq!(run(bad, 3, 0, 0), 0);
        }
    }

    #[test]
    fn switch_requires_reachable_guard_and_complete_local_branches() {
        let base = 0x0200_1000;
        let words = [
            0xe3530003u32,
            0x908ff103,
            0xea000003,
            0xea000002,
            0xea000001,
            0xea000000,
            0xeaffffff,
            0xe12fff1e,
        ];
        let run = |image: &[u32], count| {
            let code: Vec<_> = image.iter().flat_map(|w| w.to_le_bytes()).collect();
            let mut sites = image
                .iter()
                .take(count)
                .enumerate()
                .map(|(i, &w)| (0, 0, base + 4 * i as u32, w))
                .collect();
            let n = wireless_switches(&mut sites, base, &code);
            assert_eq!(wireless_switches(&mut sites, base, &code), 0);
            n
        };
        assert_eq!(run(&words, 2), 5);
        assert_eq!(run(&words, 1), 0);
        assert_eq!(run(&words[..7], 2), 0);
        for (i, value) in [
            (0, 0xe3530103),
            (1, 0x908ff102),
            (1, 0x808ff103),
            (2, 0xe12fff1e),
            (4, 0xeb000001),
            (6, 0xea000000),
        ] {
            let mut altered = words;
            altered[i] = value;
            assert_eq!(run(&altered, 2), 0);
        }
    }

    #[test]
    fn conditional_branch_and_back_edge() {
        let words = [
            0x1a000001u32,
            0xe12fff1e,
            0xe3a000ff,
            0xe3a01007,
            0xeafffffa,
        ];
        let bytes: Vec<_> = words.iter().flat_map(|w| w.to_le_bytes()).collect();
        let mut sites = BTreeSet::from([(0, 0, 0, words[0])]);
        assert_eq!(expand(&mut sites, 0, 0, &bytes, 0, 20), (3, 1));
        assert!(!sites.iter().any(|site| site.2 == 8));
        assert_eq!(expand(&mut sites, 0, 0, &bytes, 0, 20), (0, 1));
    }
    #[test]
    fn no_seed_from_another_mode_or_image() {
        let bytes = 0xe3a000ffu32.to_le_bytes();
        let mut sites = BTreeSet::from([
            (0, 0, 0, 0xe3a000fe),
            (0, 1, 0, 0xff),
            (1, 0, 0, 0xe3a000ff),
        ]);
        assert_eq!(expand(&mut sites, 0, 0, &bytes, 0, 4), (0, 0));
    }
}
