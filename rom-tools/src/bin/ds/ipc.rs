// SPDX-License-Identifier: MPL-2.0
//! One 16-word send ring per core. Keep storage in the runner's snapshot arrays.
const SYNC_OUT: u16 = 0x4f00;
const SYNC_IRQ: u16 = 0x4000;
const SYNC_PULSE: u16 = 0x2000;

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_sync_read(local: u16, peer: u16) -> u16 {
    (local & SYNC_OUT) | ((peer >> 8) & 15)
}

/// The strobe is a pulse, not a latch. Publish output before delivering IF16.
#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_sync_write(local: &mut u16, peer: u16, value: u16) -> u32 {
    *local = (*local & !SYNC_OUT) | (value & SYNC_OUT);
    if value & SYNC_PULSE != 0 && peer & SYNC_IRQ != 0 {
        1 << 16
    } else {
        0
    }
}

const ENABLE: u16 = 1 << 15;
const ERROR: u16 = 1 << 14;
const SEND_EMPTY: u16 = 1 << 2;
const RECV_READY: u16 = 1 << 10;
const CLEAR: u16 = 1 << 3;
const WRITABLE: u16 = ENABLE | SEND_EMPTY | RECV_READY;

#[repr(C)]
pub struct Fifo {
    words: *mut [u32; 16],
    count: *mut i32,
    head: *mut i32,
    control: *mut u16,
    last: *mut u32,
    trace: extern "C" fn(i32, u32),
    raise: extern "C" fn(i32, u32),
}

fn flags(count: i32) -> u16 {
    u16::from(count == 0) | (u16::from(count >= 16) << 1)
}

/// # Safety
/// The descriptor points to five live arrays with two elements each. The
/// scheduler serializes access. Callbacks may inspect the arrays, so do not
/// keep references to their contents across a trace or interrupt.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn boksol_ds_fifo(f: &Fifo, cpu: u32, op: u32, value: u32) -> u32 {
    let c = (cpu & 1) as usize;
    let peer = c ^ 1;
    unsafe {
        let control = f.control.add(c);
        let local = f.count.add(c);
        let remote = f.count.add(peer);
        match op {
            0 => {
                if *control & ENABLE == 0 {
                    return 0;
                }
                if *local >= 16 {
                    *control |= ERROR;
                    return 0;
                }
                (f.trace)(c as i32, value);
                let tail = (*f.head.add(c) as usize).wrapping_add(*local as usize) & 15;
                (*f.words.add(c))[tail] = value;
                *local += 1;
                if *local == 1 && *f.control.add(peer) & RECV_READY != 0 {
                    (f.raise)(peer as i32, 1 << 18);
                }
            }
            1 => {
                let last = f.last.add(c);
                if *remote == 0 {
                    *control |= ERROR;
                    return *last;
                }
                let head = f.head.add(peer);
                let index = *head as usize & 15;
                let word = (*f.words.add(peer))[index];
                *head = ((index + 1) & 15) as i32;
                *remote -= 1;
                *last = word;
                if *remote == 0 && *f.control.add(peer) & SEND_EMPTY != 0 {
                    (f.raise)(peer as i32, 1 << 17);
                }
                return word;
            }
            2 => {
                return u32::from(
                    (*control & (WRITABLE | ERROR)) | flags(*local) | (flags(*remote) << 8),
                );
            }
            3 => {
                let next = value as u16;
                if next & CLEAR != 0 {
                    *local = 0;
                    *f.head.add(c) = 0;
                }
                // Both IRQs see the old enables, but the cleared send ring.
                let rising = next & !*control;
                if rising & SEND_EMPTY != 0 && *local == 0 {
                    (f.raise)(c as i32, 1 << 17);
                }
                if rising & RECV_READY != 0 && *remote != 0 {
                    (f.raise)(c as i32, 1 << 18);
                }
                *control = (*control & ERROR & !next) | (next & WRITABLE);
            }
            _ => {}
        }
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn handshake_repeats_pulse_without_latching() {
        let mut local = 0;
        for _ in 0..2 {
            assert_eq!(boksol_ds_sync_write(&mut local, 0x4700, 0x2300), 1 << 16);
            assert_eq!(boksol_ds_sync_read(local, 0x4700), 0x0307);
            assert_eq!(boksol_ds_sync_read(0x4700, local), 0x4703);
        }
        assert_eq!(boksol_ds_sync_write(&mut local, 0x0700, 0x6300), 0);
        assert_eq!(local, 0x4300);
    }

    extern "C" fn ignore(_: i32, _: u32) {}

    fn run(test: impl FnOnce(&Fifo)) {
        let mut words = [[0u32; 16]; 2];
        let mut count = [0; 2];
        let mut head = [0; 2];
        let mut control = [0; 2];
        let mut last = [0; 2];
        test(&Fifo {
            words: words.as_mut_ptr(),
            count: count.as_mut_ptr(),
            head: head.as_mut_ptr(),
            control: control.as_mut_ptr(),
            last: last.as_mut_ptr(),
            trace: ignore,
            raise: ignore,
        });
    }

    #[test]
    fn full_ring_wraps_without_overwriting() {
        run(|fifo| {
            let op = |cpu, kind, value| unsafe { boksol_ds_fifo(fifo, cpu, kind, value) };
            op(0, 0, 99); // disabled
            assert_eq!(op(1, 2, 0), 0x101);
            op(0, 3, 0x8000);
            for word in 1..=17 {
                op(0, 0, word);
            }
            assert_eq!(op(0, 2, 0), 0xc102);
            assert_eq!(op(1, 2, 0), 0x201);
            assert_eq!(op(1, 1, 0), 1);
            op(0, 0, 18);
            for word in 2..=16 {
                assert_eq!(op(1, 1, 0), word);
            }
            assert_eq!(op(1, 1, 0), 18);
            assert_eq!(op(1, 1, 0), 18);
            assert_eq!(op(1, 2, 0), 0x4101);
            op(1, 3, 0x4000);
            assert_eq!(op(1, 2, 0), 0x101);
        });
    }

    #[test]
    fn clear_only_affects_local_send_ring() {
        run(|fifo| {
            let op = |cpu, kind, value| unsafe { boksol_ds_fifo(fifo, cpu, kind, value) };
            for cpu in 0..2 {
                op(cpu, 3, 0x8000);
                op(cpu, 0, 42 + cpu);
            }
            op(1, 3, 8);
            assert_eq!(op(0, 1, 0), 0);
            assert_eq!(op(1, 1, 0), 42);
            assert_eq!(op(0, 2, 0), 0xc101);
        });
    }
}
