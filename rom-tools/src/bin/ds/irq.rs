// SPDX-License-Identifier: MPL-2.0
//! Shared interrupt register semantics for the two DS CPUs.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Irq {
    master: u32,
    enabled: u32,
    flags: u32,
}

const RECHECK: u32 = 1;
const CHECK_FIFO: u32 = 2;

/// Return the vector mask in the low word and the HALT wake mask in the high
/// word. ARM7 can wake even when interrupt delivery is masked by IME.
#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_irq_lines(cpu: u32, master: u32, enabled: u32, flags: u32) -> u64 {
    let source = enabled & flags;
    let pending = if master & 1 != 0 { source } else { 0 };
    let wake = if cpu == 1 { source } else { pending };
    (u64::from(wake) << 32) | u64::from(pending)
}

/// Device set/clear use operations 0 and 1. CPU writes use the register
/// address. Only a CPU acknowledgement rechecks the level-sensitive FIFO.
#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_irq_write(irq: &mut Irq, cpu: u32, op: u32, value: u32) -> u32 {
    match op {
        0 => irq.flags |= value,
        1 => irq.flags &= !value,
        0x0400_0208 => irq.master = value & 1,
        0x0400_0210 => irq.enabled = value,
        0x0400_0214 => irq.flags &= !value,
        0x0400_0216 if cpu == 0 => irq.flags &= !(value << 16),
        _ => return 0,
    }
    if cpu == 0 && matches!(op, 0x0400_0214 | 0x0400_0216) {
        RECHECK | CHECK_FIFO
    } else {
        RECHECK
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wake_is_distinct_from_delivery() {
        for bit in 0..32 {
            let flag = 1u32 << bit;
            for cpu in 0..=1 {
                for master in 0..=3 {
                    for mask in [flag, !flag] {
                        let lines = boksol_ds_irq_lines(cpu, master, mask, flag);
                        let active = mask == flag;
                        assert_eq!(lines as u32 != 0, active && master & 1 == 1);
                        assert_eq!(lines >> 32 != 0, active && (cpu == 1 || master & 1 == 1));
                    }
                }
            }
        }
    }

    #[test]
    fn acknowledge_preserves_other_bits_and_allows_fifo_reassertion() {
        let mut irq = Irq::default();
        let fifo = 1 << 21;
        assert_eq!(boksol_ds_irq_write(&mut irq, 0, 0, fifo | 8), RECHECK);
        assert_eq!(boksol_ds_irq_write(&mut irq, 1, 0x0400_0216, 32), 0);
        assert_eq!(irq.flags, fifo | 8);
        assert_eq!(boksol_ds_irq_write(&mut irq, 0, 0x0400_0216, 32), 3);
        assert_eq!(irq.flags, 8);
        boksol_ds_irq_write(&mut irq, 0, 0, fifo);
        assert_eq!(boksol_ds_irq_write(&mut irq, 0, 1, 8), RECHECK);
        assert_eq!(irq.flags, fifo);
        assert_eq!(boksol_ds_irq_write(&mut irq, 0, 0x0400_0214, 0), 3);
        assert_eq!(irq.flags, fifo);
    }
}
