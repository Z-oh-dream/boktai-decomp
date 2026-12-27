// SPDX-License-Identifier: MPL-2.0
//! One-shot system events. Slot order is also the hardware service order.
const DIV: usize = 3;
const SQRT: usize = 4;

#[repr(C)]
pub struct Events {
    // AUXSPI, SPI, cartridge, division, square root. The host snapshots these.
    deadlines: [*mut u64; 5],
    lazy_math: [*const bool; 2],
}

impl Events {
    unsafe fn lazy(&self, slot: usize) -> bool {
        slot >= DIV && unsafe { *self.lazy_math[slot - DIV] }
    }
}

/// # Safety
/// Pointers refer to the live scheduler variables for this runner. Access
/// from the two simulated CPUs is serialized.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn boksol_ds_system_deadline(events: &Events) -> u64 {
    let mut next = u64::MAX;
    for (slot, &deadline) in events.deadlines.iter().enumerate() {
        if !unsafe { events.lazy(slot) } {
            next = next.min(unsafe { *deadline });
        }
    }
    next
}

/// # Safety
/// Same storage as boksol_ds_system_deadline. The immutable descriptor must
/// survive callbacks; only the pointed-to device state may change.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn boksol_ds_system_run(
    events: &Events,
    now: u64,
    mode: u32,
    finish: extern "C" fn(u32),
) {
    // Mode 0 services the system. Register reads can also request only math
    // (1), or only native-owned math (2) without advancing SPI or the card.
    let start = if mode == 0 { 0 } else { DIV };
    for slot in start..=SQRT {
        // An earlier handler may move a later deadline or change ownership.
        // Consume each slot once, before the callback can schedule it again.
        unsafe {
            if mode == 2 && !events.lazy(slot) {
                continue;
            }
            let deadline = events.deadlines[slot];
            if *deadline <= now {
                *deadline = u64::MAX;
                finish(slot as u32);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    extern "C" fn done(_: u32) {}

    #[test]
    fn lazy_math_does_not_pull_forward_the_system_deadline() {
        let mut deadlines = [40, 20, 50, 5, 35];
        let lazy = [true, false];
        let events = Events {
            deadlines: deadlines.each_mut().map(|d| d as *mut u64),
            lazy_math: lazy.each_ref().map(|v| v as *const bool),
        };
        unsafe {
            assert_eq!(boksol_ds_system_deadline(&events), 20);
            boksol_ds_system_run(&events, 40, 2, done);
            assert_eq!(deadlines, [40, 20, 50, u64::MAX, 35]);
            boksol_ds_system_run(&events, 40, 1, done);
            assert_eq!(deadlines, [40, 20, 50, u64::MAX, u64::MAX]);
            boksol_ds_system_run(&events, 40, 0, done);
            assert_eq!(boksol_ds_system_deadline(&events), 50);
        }
    }
}
