// SPDX-License-Identifier: MPL-2.0

use super::{boksol_aot_fetch_wait, boksol_aot_mem_wait, boksol_aot_trace_branch, Cpu, Load, MultipleTransfer, Shift, C, N, T, Z};
use super::arm_banks::{mode_bank, PsrBanks};
use std::ffi::c_void;
use std::mem::MaybeUninit;
use std::sync::atomic::{AtomicU64, Ordering};

static ARM_INSTRUCTIONS: AtomicU64 = AtomicU64::new(0);

// A skipped BX or a completed exception return needs no native dispatch.
const NO_DISPATCH_TARGET: u64 = u32::MAX as u64 + 1;

extern "C" {
    fn boksol_aot_exception_return(context: *mut c_void, target: u32, cycles: u32) -> bool;
    fn boksol_aot_psr_banks(banks: *mut PsrBanks);
}

impl PsrBanks {
    fn live() -> Self {
        let mut banks = MaybeUninit::uninit();
        unsafe {
            boksol_aot_psr_banks(banks.as_mut_ptr());
            banks.assume_init()
        }
    }
}

impl Cpu {
    fn carry(&self) -> u32 {
        u32::from(self.flags() & C != 0)
    }

    fn arm_shift(&self, operand: u32, count: u32, kind: Shift) -> (u32, u32) {
        match (kind, count) {
            (Shift::Ror, 0) => ((operand >> 1) | (self.carry() << 31), operand & 1),
            (Shift::Lsr | Shift::Asr, 0) => self.shift_operand(operand, 32, kind),
            _ => self.shift_operand(operand, count, kind),
        }
    }

    fn arm_sequential_cycles(&self, pc: u32) -> u32 {
        1 + unsafe { boksol_aot_fetch_wait(pc, false, true) }
    }

    fn arm_transfer_cycles(&self, pc: u32, address: u32, width: u32, load: bool) -> u32 {
        // The verified instructions execute in RAM, where the GamePak
        // prefetch buffer does not adjust the data access stall.
        let fetch = unsafe { boksol_aot_fetch_wait(pc, false, false) };
        let data = unsafe { boksol_aot_mem_wait(address, width, false) };
        1 + u32::from(load) + fetch + data
    }

    fn arm_load(&self, pc: u32, address: u32, kind: Load) -> Option<(u32, u32)> {
        let cycles = self.arm_transfer_cycles(pc, address, kind.width(), true);
        Some((self.read_transfer(address, kind)?, cycles))
    }

    #[allow(dead_code)]
    fn arm_multiply(&mut self, pc: u32, registers: [usize; 4],
                    long: bool, signed: bool, accumulate: bool, flags: bool) -> u32 {
        let [hi, lo, lhs, rhs] = registers;
        let rhs = self.reg(rhs);
        let lhs = self.reg(lhs);
        let sign_extend = signed || !long;
        let significant = if sign_extend && rhs & N != 0 { !rhs } else { rhs };
        let cycles = self.arm_sequential_cycles(pc)
            + (32 - significant.leading_zeros()).div_ceil(8).max(1)
            + u32::from(long) + u32::from(accumulate);
        if long {
            let product = if signed {
                (i64::from(lhs as i32) * i64::from(rhs as i32)) as u64
            } else {
                u64::from(lhs) * u64::from(rhs)
            };
            let acc = (u64::from(self.reg(hi)) << 32) | u64::from(self.reg(lo));
            let result = if accumulate { product.wrapping_add(acc) } else { product };
            self.set_reg(lo, result as u32);
            self.set_reg(hi, (result >> 32) as u32);
            if flags {
                self.set_flags(N | Z, ((result >> 32) as u32 & N) | (u32::from(result == 0) * Z));
            }
        } else {
            let product = lhs.wrapping_mul(rhs);
            let result = if accumulate { product.wrapping_add(self.reg(lo)) } else { product };
            self.set_reg(hi, result);
            if flags {
                self.set_flags(N | Z, Self::nz(result));
            }
        }
        cycles
    }

    fn arm_load_pc(&mut self, pc: u32, address: u32) -> Option<u64> {
        let (value, cycles) = self.arm_load(pc, address, Load::Word)?;
        let target = value & !1;
        ARM_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.advance(target, cycles + self.refill_cycles(target, false))?;
        // A tick can deliver another IRQ. Dispatch the value loaded before it.
        Some(u64::from(target))
    }

    fn arm_store(&self, pc: u32, address: u32, width: u32, value: u32) -> Option<u32> {
        let cycles = self.arm_transfer_cycles(pc, address, width, false);
        self.write_transfer(pc, address, width, value)?;
        Some(cycles)
    }

    fn arm_block_transfer(&mut self, pc: u32, condition: u32, transfer: MultipleTransfer) -> Option<u32> {
        if self.condition(condition) {
            self.transfer_registers(pc, transfer, false)
        } else {
            Some(self.arm_sequential_cycles(pc))
        }
    }

    fn finish_arm_instruction(&mut self, pc: u32, cycles: u32) -> Option<()> {
        ARM_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.advance(pc.wrapping_add(4), cycles)
    }

    fn arm_direct_branch(&mut self, pc: u32, displacement: i32, condition: u32, trace: bool) -> Option<bool> {
        let cycles = self.arm_sequential_cycles(pc);
        if !self.condition(condition) {
            return self.finish_arm_instruction(pc, cycles).map(|()| false);
        }
        let target = arm_branch_target(pc, displacement);
        let cycles = cycles + self.refill_cycles(target, false);
        ARM_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.set_reg(15, target);
        if trace {
            unsafe { boksol_aot_trace_branch(pc, target) };
        }
        self.advance(target, cycles)?;
        // The tick may deliver an IRQ. The native continuation uses the
        // decision made before that boundary.
        Some(true)
    }

    fn arm_direct_call(&mut self, pc: u32, displacement: i32, condition: u32) -> Option<bool> {
        let cycles = self.arm_sequential_cycles(pc);
        if !self.condition(condition) {
            return self.finish_arm_instruction(pc, cycles).map(|()| true);
        }
        let target = arm_branch_target(pc, displacement);
        let resume = pc.wrapping_add(4);
        let cycles = cycles + self.refill_cycles(target, false);
        self.set_reg(14, resume);
        self.set_reg(15, target);
        ARM_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.dispatch_call(target, resume, resume, cycles)
    }

    fn arm_exchange(&mut self, pc: u32, source: usize, condition: u32) -> Option<u64> {
        let cycles = self.arm_sequential_cycles(pc);
        if !self.condition(condition) {
            return self.finish_arm_instruction(pc, cycles).map(|()| NO_DISPATCH_TARGET);
        }
        let target = if source == 15 { pc.wrapping_add(8) } else { self.reg(source) };
        ARM_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.exchange_to(target, cycles).map(u64::from)
    }

    fn arm_read_psr(&self, saved: bool) -> u32 {
        let cpsr = self.flags();
        if saved {
            unsafe { (*PsrBanks::live().spsr)[mode_bank(cpsr)] }
        } else {
            cpsr
        }
    }

    fn arm_write_psr(&mut self, value: u32, field_mask: u32, saved: bool) {
        self.write_program_status(PsrBanks::live(), value, field_mask, saved);
    }

    fn write_program_status(&mut self, banks: PsrBanks, value: u32, field_mask: u32, saved: bool) {
        let old = self.flags();
        let old_bank = mode_bank(old);
        let mut byte_mask = 0;
        for byte in 0..4 {
            if field_mask & (1 << byte) != 0 {
                byte_mask |= 0xff << (8 * byte);
            }
        }
        if saved {
            if old_bank != 0 {
                let spsr = unsafe { &mut *banks.spsr };
                spsr[old_bank] = (spsr[old_bank] & !byte_mask) | (value & byte_mask);
            }
            return;
        }
        if old & 0x1f == 0x10 {
            byte_mask &= 0xff00_0000;
        }
        self.set_flags(byte_mask, value & byte_mask);
        unsafe { banks.switch(self.registers, old_bank, mode_bank(self.flags())) };
    }

    fn arm_exception_lr(&mut self, pc: u32, subtract: Option<u32>) -> Option<u64> {
        let lr = self.reg(14);
        let target = lr.wrapping_sub(subtract.unwrap_or(0));
        let fetch = self.arm_sequential_cycles(pc);
        ARM_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        if !matches!(self.flags() & 0x1f, 0x10 | 0x1f) {
            let returned = unsafe { boksol_aot_exception_return(self.context, target, fetch + 2) };
            return returned.then_some(NO_DISPATCH_TARGET);
        }
        if let Some(subtract) = subtract {
            self.add_with_carry(lr, !subtract, true);
        } else {
            self.set_flags(N | Z, Self::nz(target));
        }
        let aligned = target & !3;
        self.advance(aligned, fetch + self.refill_cycles(aligned, false))?;
        Some(u64::from(aligned))
    }
}

fn arm_branch_target(pc: u32, displacement: i32) -> u32 {
    pc.wrapping_add(8).wrapping_add_signed(displacement)
}

include!(env!("BOKSOL_GENERATED_ARM"));

pub(super) fn dispatch_instruction(cpu: &mut Cpu, word: u32, pc: u32) -> Option<u64> {
    run_arm_instruction(cpu, word, pc, false)
}

#[no_mangle]
pub unsafe extern "C" fn boksol_rust_arm_instruction(
    context: *mut c_void,
    registers: *mut u32,
    cpsr: *mut u32,
    word: u32,
    trace: bool,
) -> i64 {
    let mut cpu = Cpu { context, registers, cpsr };
    if cpu.flags() & T != 0 {
        return -1;
    }
    run_arm_instruction(&mut cpu, word, *registers.add(15), trace).map_or(-1, |result| result as i64)
}

#[no_mangle]
pub extern "C" fn boksol_rust_arm_instruction_count() -> u64 {
    ARM_INSTRUCTIONS.load(Ordering::Relaxed)
}
