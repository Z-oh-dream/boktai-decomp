// SPDX-License-Identifier: MPL-2.0
//! Timing for a single DS DMA transfer. The scheduler still owns the channel.
#[repr(C)]
#[derive(Default)]
pub struct DmaUnit {
    cpu: u32,
    src: u32,
    dst: u32,
    width: u32,
    src_inc: i32,
    dst_inc: i32,
    power7: u16,
    wifi_wait: u16,
    exmem9: u16,
    exmem7: u16,
    burst_index: u16,
    burst_start: u16,
}

const _: () = assert!(core::mem::size_of::<DmaUnit>() == 36);

#[derive(Clone, Copy, PartialEq, Eq)]
enum Region {
    Void,
    Main,
    Wram,
    Io,
    Palette,
    Vram,
    Oam,
    GbaRom,
    GbaRam,
    Wifi,
}

#[derive(Clone, Copy)]
struct Timing {
    region: Region,
    n: u32,
    s: u32,
}

impl DmaUnit {
    fn timing(&self, addr: u32) -> Timing {
        use Region::*;
        let arm7 = self.cpu == 1;
        let owner = (self.exmem9 & 0x80 != 0) == arm7;
        let ex = if arm7 { self.exmem7 } else { self.exmem9 };
        let wait = |value: u16| [10, 8, 6, 18][usize::from(value & 3)];
        let (region, n, s) = match addr >> 24 {
            2 => (Main, 8, 1),
            3 => (Wram, 1, 1),
            // Both wireless windows precede the generic I/O rule.
            4 if arm7 && self.power7 & 2 != 0 && addr >> 16 == 0x0480 => {
                let (bits, slow) = if addr & 0x8000 == 0 {
                    (self.wifi_wait, 6)
                } else {
                    (self.wifi_wait >> 3, 10)
                };
                (Wifi, wait(bits), if bits & 4 != 0 { 4 } else { slow })
            }
            4 => (Io, 1, 1),
            5 => (Palette, 1, 1),
            6 => (Vram, 1, 1),
            7 => (Oam, 1, 1),
            8 | 9 if owner => (GbaRom, wait(ex >> 2), if ex & 0x10 != 0 { 4 } else { 6 }),
            10 if owner => (GbaRam, wait(ex), wait(ex)),
            _ => (Void, 1, 1),
        };
        if self.width >= 4 && matches!(region, Main | Wifi | Palette | Vram | GbaRom) {
            Timing {
                region,
                n: n + s,
                s: 2 * s,
            }
        } else {
            Timing { region, n, s }
        }
    }
}

// The main-memory burst pattern depends on the opposite bus. Reads and
// writes restart at different periods, independently of the first-unit flag.
fn burst(other: Timing, wide: bool, write: bool, i: u32) -> u32 {
    let external = matches!(other.region, Region::Wifi | Region::GbaRom);
    if write {
        let (period, start, steady) = match (wide, external) {
            (false, false) => (120, 8, 2),
            (false, true) if other.s == 4 => (48, 10, 5),
            (false, true) => (35, 9, 7),
            (true, false) if other.n == 2 => (60, 9, 4),
            (true, false) => (80, 9, 3),
            (true, true) if other.s == 8 => (24, 15, 10),
            (true, true) => (18, 16, 14),
        };
        return if i.is_multiple_of(period) {
            start
        } else {
            steady
        };
    }
    match (wide, external) {
        (false, false) => match i % 240 {
            0 | 119 | 238 => 7,
            1 | 120 | 239 => 3,
            _ => 2,
        },
        (false, true) if other.s == 4 => match i % 96 {
            0 => 8,
            1 => 6,
            _ => 5,
        },
        (false, true) => match i % 240 {
            0 => 10,
            p => match p % 34 {
                0 => 12,
                1 => 8,
                _ => 7,
            },
        },
        (true, false) if other.n == 2 => match i % 80 {
            0 | 79 => 9,
            1 => 4,
            _ => 3,
        },
        (true, false) => match i % 118 {
            0 => 9,
            1 => 3,
            _ => 2,
        },
        (true, true) if other.s == 8 => match i % 136 {
            0 => 14,
            p => match p % 27 {
                0 => 13,
                1 => 10,
                _ => 9,
            },
        },
        (true, true) => match i % 96 {
            0 => 18,
            p => match p % 19 {
                0 => 17,
                1 => 14,
                _ => 13,
            },
        },
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_dma_unit_cycles(unit: &mut DmaUnit) -> u32 {
    let src = unit.timing(unit.src);
    let dst = unit.timing(unit.dst);
    let wide = unit.width >= 4;
    let i = u32::from(unit.burst_index);
    unit.burst_index = unit.burst_index.wrapping_add(1);
    let wait = |bus: Timing| if unit.burst_start != 0 { bus.n } else { bus.s };
    match (src.region, dst.region) {
        (Region::Main, Region::Main) => {
            if wide {
                18
            } else {
                16
            }
        }
        (_, Region::Main) if unit.dst_inc > 0 => burst(src, wide, true, i),
        (Region::Main, _) if unit.src_inc > 0 => burst(dst, wide, false, i),
        (Region::Main, _) => {
            let read = match (wide, unit.src & 31) {
                (true, 28) if dst.n == 2 => 7,
                (true, 28) => 8,
                (true, _) => 9,
                (false, 30) => 7,
                (false, _) => 8,
            };
            read + wait(dst)
        }
        (_, Region::Main) => wait(src) + if wide { 8 } else { 7 },
        (a, b) if a == b && a != Region::Void => src.n + dst.n + 1,
        _ => wait(src) + wait(dst),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wireless_windows_require_power_and_arm7() {
        let mut d = DmaUnit {
            width: 4,
            cpu: 1,
            power7: 2,
            wifi_wait: 0x1c,
            ..Default::default()
        };
        let timing = |d: &DmaUnit, addr| {
            let bus = d.timing(addr);
            (bus.n, bus.s)
        };
        assert_eq!(timing(&d, 0x0480_7ffc), (14, 8));
        assert_eq!(timing(&d, 0x0480_8000), (28, 20));
        assert_eq!(timing(&d, 0x0481_0000), (1, 1));
        d.power7 = 0;
        assert_eq!(timing(&d, 0x0480_0000), (1, 1));
        d.power7 = 2;
        d.cpu = 0;
        assert_eq!(timing(&d, 0x0480_0000), (1, 1));
    }

    #[test]
    fn back_to_back_burst_edges_and_index_rollover() {
        let mut d = DmaUnit {
            width: 4,
            src: 0x0200_0000,
            src_inc: 1,
            dst: 0x0600_0000,
            burst_index: 79,
            ..Default::default()
        };
        for expected in [9, 9, 4, 3] {
            assert_eq!(boksol_ds_dma_unit_cycles(&mut d), expected);
        }
        d.dst = d.src;
        d.burst_index = u16::MAX;
        assert_eq!(boksol_ds_dma_unit_cycles(&mut d), 18);
        assert_eq!(d.burst_index, 0);
    }
}
