// SPDX-License-Identifier: MPL-2.0

pub(super) const SUPERVISOR_BANK: usize = 3;

#[repr(C)]
pub(super) struct PsrBanks {
    pub(super) sp: *mut [u32; 6],
    pub(super) lr: *mut [u32; 6],
    pub(super) spsr: *mut [u32; 6],
    pub(super) user_hi: *mut [u32; 5],
    pub(super) fiq_hi: *mut [u32; 5],
}

impl PsrBanks {
    pub(super) unsafe fn switch(&self, registers: *mut u32, old_bank: usize, new_bank: usize) {
        if old_bank != new_bank {
            self.save(registers, old_bank);
            self.load(registers, new_bank);
        }
    }

    pub(super) unsafe fn save(&self, registers: *mut u32, bank: usize) {
        (*self.sp)[bank] = *registers.add(13);
        (*self.lr)[bank] = *registers.add(14);
        *self.high_registers(bank) = *registers.add(8).cast::<[u32; 5]>();
    }

    pub(super) unsafe fn load(&self, registers: *mut u32, bank: usize) {
        *registers.add(13) = (*self.sp)[bank];
        *registers.add(14) = (*self.lr)[bank];
        *registers.add(8).cast::<[u32; 5]>() = *self.high_registers(bank);
    }

    fn high_registers(&self, bank: usize) -> *mut [u32; 5] {
        if bank == 1 {
            self.fiq_hi
        } else {
            self.user_hi
        }
    }
}

pub(super) fn mode_bank(cpsr: u32) -> usize {
    match cpsr & 0x1f {
        0x11 => 1,
        0x12 => 2,
        0x13 => SUPERVISOR_BANK,
        0x17 => 4,
        0x1b => 5,
        _ => 0,
    }
}
