// SPDX-License-Identifier: MPL-2.0
//! ARM banked registers and exception state, shared by both CPUs.
#[repr(C)]
#[derive(Clone, Default, Debug, PartialEq, Eq)]
pub struct Cpu {
    r: [u32; 16],
    cpsr: u32,
    sp: [u32; 6],
    lr: [u32; 6],
    spsr: [u32; 6],
    user: [u32; 5],
    fiq: [u32; 5],
}
const _: () = assert!(core::mem::size_of::<Cpu>() == 180);

fn bank(status: u32) -> usize {
    match status & 31 {
        0x11 => 1,
        0x12 => 2,
        0x13 => 3,
        0x17 => 4,
        0x1b => 5,
        _ => 0,
    }
}

impl Cpu {
    fn switch(&mut self, next: u32, restoring: bool) {
        let old = bank(self.cpsr);
        let new = bank(next);
        self.cpsr = next;
        // Exception return also synchronizes the saved slots for same-mode returns.
        if old == new && !restoring {
            return;
        }
        self.sp[old] = self.r[13];
        self.lr[old] = self.r[14];
        let out = if old == 1 {
            &mut self.fiq
        } else {
            &mut self.user
        };
        out.copy_from_slice(&self.r[8..13]);
        self.r[13] = self.sp[new];
        self.r[14] = self.lr[new];
        self.r[8..13].copy_from_slice(if new == 1 { &self.fiq } else { &self.user });
    }

    fn user_register(&mut self, reg: u32) -> &mut u32 {
        let i = (reg & 15) as usize;
        let mode = self.cpsr & 31;
        match i {
            8..=12 if mode == 0x11 => &mut self.user[i - 8],
            13 if mode != 0x10 && mode != 0x1f => &mut self.sp[0],
            14 if mode != 0x10 && mode != 0x1f => &mut self.lr[0],
            _ => &mut self.r[i],
        }
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_user_reg(cpu: &mut Cpu, reg: u32, write: u32, value: u32) -> u32 {
    let slot = cpu.user_register(reg);
    if write != 0 {
        *slot = value;
    }
    *slot
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_spsr(cpu: &Cpu) -> u32 {
    cpu.spsr[bank(cpu.cpsr)]
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_msr(cpu: &mut Cpu, saved: u32, value: u32, fields: u32) {
    let mut mask = 0;
    for byte in 0..4 {
        if fields & (1 << byte) != 0 {
            mask |= 0xff << (8 * byte);
        }
    }
    if saved != 0 {
        let index = bank(cpu.cpsr);
        if index != 0 {
            cpu.spsr[index] = (cpu.spsr[index] & !mask) | (value & mask);
        }
    } else {
        if cpu.cpsr & 31 == 0x10 {
            mask &= 0xff00_0000;
        }
        cpu.switch((cpu.cpsr & !mask) | (value & mask), false);
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_enter(cpu: &mut Cpu, irq: u32, base: u32, resume: u32) {
    let saved = cpu.cpsr;
    let (status, link, offset) = if irq != 0 {
        ((saved & !0xff) | 0xd2, resume.wrapping_add(4), 0x18)
    } else {
        ((saved & !0x3f) | 0x93, resume, 8)
    };
    cpu.switch(status, false);
    cpu.spsr[bank(status)] = saved;
    cpu.r[14] = link;
    cpu.r[15] = base.wrapping_add(offset);
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_restore(cpu: &mut Cpu, branch: u32, pc: u32) {
    if !matches!(cpu.cpsr & 31, 0x10 | 0x1f) {
        cpu.switch(boksol_ds_spsr(cpu), true);
    }
    if branch != 0 {
        cpu.r[15] = pc;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nested_swi_irq_returns_to_thumb() {
        let mut c = Cpu {
            cpsr: 0xa000_003f,
            ..Cpu::default()
        };
        c.r[13] = 42;
        c.sp[3] = 77;
        c.sp[2] = 99;
        boksol_ds_enter(&mut c, 0, 0xffff_0000, 0x2346);
        assert_eq!(&c.r[13..], &[77, 0x2346, 0xffff_0008]);
        assert_eq!(c.cpsr, 0xa000_0093);
        boksol_ds_enter(&mut c, 1, 0, 0xffff_fffc);
        assert_eq!(&c.r[13..], &[99, 0, 24]);
        assert_eq!(c.cpsr, 0xa000_00d2);
        boksol_ds_restore(&mut c, 1, 0x1234);
        assert_eq!(&c.r[13..], &[77, 0x2346, 0x1234]);
        boksol_ds_restore(&mut c, 1, 0x2346);
        assert_eq!(c.r[13], 42);
        assert_eq!(c.cpsr, 0xa000_003f);
    }

    #[test]
    fn user_permissions_and_fiq_shadow() {
        let mut c = Cpu {
            cpsr: 0x11,
            ..Cpu::default()
        };
        c.r[9] = 13;
        boksol_ds_user_reg(&mut c, 9, 1, 92);
        assert_eq!(c.r[9], 13);
        boksol_ds_msr(&mut c, 0, 0x10, 1);
        assert_eq!(c.r[9], 92);
        assert_eq!(c.fiq[1], 13);
        boksol_ds_msr(&mut c, 0, 0xf000_00d2, 15);
        assert_eq!(c.cpsr, 0xf000_0010);
        boksol_ds_msr(&mut c, 1, u32::MAX, 15);
        assert_eq!(boksol_ds_spsr(&c), 0);
    }
}
