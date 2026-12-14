// SPDX-License-Identifier: MPL-2.0

use std::ffi::c_void;
use std::sync::atomic::{AtomicU64, Ordering};

mod arm_aot;
mod arm_banks;
mod full_aot;

const N: u32 = 1 << 31;
const Z: u32 = 1 << 30;
const C: u32 = 1 << 29;
const V: u32 = 1 << 28;
const T: u32 = 1 << 5;

static THUMB_INSTRUCTIONS: AtomicU64 = AtomicU64::new(0);

extern "C" {
    fn boksol_aot_begin(context: *mut c_void, pc: u32) -> bool;
    fn boksol_aot_step(context: *mut c_void, cycles: u32) -> bool;
    fn boksol_aot_fetch_wait(pc: u32, thumb: bool, sequential: bool) -> u32;
    fn boksol_aot_mem_wait(address: u32, width: u32, sequential: bool) -> u32;
    fn boksol_aot_prefetch(wait: u32, address: u32, pc: u32) -> u32;
    fn boksol_aot_read(context: *mut c_void, address: u32, width: u32, out: *mut u32) -> bool;
    fn boksol_aot_write(context: *mut c_void, pc: u32, address: u32, width: u32, value: u32) -> bool;
    fn boksol_aot_call(context: *mut c_void, target: u32, resume: u32, next: u32, cycles: u32) -> i32;
    fn boksol_aot_trace_branch(pc: u32, target: u32);
}

// Native callbacks can switch CPU state or write memory, so no Rust borrow
// into the active register file is carried across a callback.
struct Cpu {
    context: *mut c_void,
    registers: *mut u32,
    cpsr: *mut u32,
}

struct MultipleTransfer {
    base: usize,
    mask: u16,
    load: bool,
    increment: bool,
    before: bool,
    writeback: bool,
}

#[derive(Clone, Copy)]
enum Shift {
    Lsl,
    Lsr,
    Asr,
    Ror,
}

#[derive(Clone, Copy)]
enum Load {
    Byte,
    Half,
    Word,
    SignedByte,
    SignedHalf,
}

impl Load {
    fn width(self) -> u32 {
        match self {
            Self::Byte | Self::SignedByte => 1,
            Self::Half | Self::SignedHalf => 2,
            Self::Word => 4,
        }
    }

    fn read_width(self, address: u32) -> u32 {
        match self {
            Self::SignedHalf if address & 1 != 0 => 1,
            _ => self.width(),
        }
    }

    fn extend(self, value: u32, byte_offset: u32, read_width: u32) -> u32 {
        match self {
            Self::SignedByte => value as i8 as i32 as u32,
            Self::SignedHalf if read_width == 1 => value as i8 as i32 as u32,
            Self::SignedHalf => value as i16 as i32 as u32,
            _ => value.rotate_right(byte_offset * 8),
        }
    }
}

impl Cpu {
    fn reg(&self, index: usize) -> u32 {
        unsafe { *self.registers.add(index) }
    }

    fn set_reg(&mut self, index: usize, value: u32) {
        unsafe { *self.registers.add(index) = value }
    }

    fn flags(&self) -> u32 {
        unsafe { *self.cpsr }
    }

    fn set_flags(&mut self, mask: u32, bits: u32) {
        unsafe { *self.cpsr = (*self.cpsr & !mask) | bits }
    }

    fn begin(&mut self, pc: u32) -> Option<()> {
        self.set_reg(15, pc);
        if !unsafe { boksol_aot_begin(self.context, pc) } {
            return None;
        }
        THUMB_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        Some(())
    }

    fn advance(&mut self, pc: u32, cycles: u32) -> Option<()> {
        self.set_reg(15, pc);
        unsafe { boksol_aot_step(self.context, cycles) }.then_some(())
    }

    fn finish_linear(&mut self, next: u32, cycles: u32) -> Option<()> {
        THUMB_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.advance(next, cycles)
    }

    fn fetch_wait(&self, pc: u32, sequential: bool) -> u32 {
        1 + unsafe { boksol_aot_fetch_wait(pc, true, sequential) }
    }

    fn refill_cycles(&self, pc: u32, thumb: bool) -> u32 {
        2 + unsafe { boksol_aot_fetch_wait(pc, thumb, false) + boksol_aot_fetch_wait(pc, thumb, true) }
    }

    fn nz(value: u32) -> u32 {
        (value & N) | if value == 0 { Z } else { 0 }
    }

    fn movs(&mut self, dest: usize, value: u32) {
        self.test(value);
        self.set_reg(dest, value);
    }

    fn test(&mut self, value: u32) {
        self.set_flags(N | Z, Self::nz(value));
    }

    fn add_with_carry(&mut self, lhs: u32, rhs: u32, carry_in: bool) -> u32 {
        let wide = u64::from(lhs) + u64::from(rhs) + u64::from(carry_in);
        let result = wide as u32;
        let carry = wide >> 32 != 0;
        let overflow = (!(lhs ^ rhs) & (lhs ^ result)) & N != 0;
        self.set_flags(N | Z | C | V, Self::nz(result) | (u32::from(carry) * C) | (u32::from(overflow) * V));
        result
    }

    fn add(&mut self, dest: usize, lhs: u32, rhs: u32) {
        let result = self.add_with_carry(lhs, rhs, false);
        self.set_reg(dest, result);
    }

    fn cmn(&mut self, lhs: u32, rhs: u32) {
        self.add_with_carry(lhs, rhs, false);
    }

    fn sub(&mut self, dest: usize, lhs: u32, rhs: u32) {
        let result = self.add_with_carry(lhs, !rhs, true);
        self.set_reg(dest, result);
    }

    fn compare(&mut self, lhs: u32, rhs: u32) {
        self.add_with_carry(lhs, !rhs, true);
    }

    fn adc(&mut self, dest: usize, rhs: u32) {
        let result = self.add_with_carry(self.reg(dest), rhs, self.flags() & C != 0);
        self.set_reg(dest, result);
    }

    fn shift(&mut self, dest: usize, source: usize, count: u32, kind: Shift) {
        let count = if matches!(kind, Shift::Lsr | Shift::Asr) && count == 0 { 32 } else { count };
        self.apply_shift(dest, self.reg(source), count, kind);
    }

    fn shift_register(&mut self, pc: u32, dest: usize, count_reg: usize, kind: Shift) -> u32 {
        self.apply_shift(dest, self.reg(dest), self.reg(count_reg) & 0xff, kind);
        self.fetch_wait(pc, true) + 1
    }

    fn apply_shift(&mut self, dest: usize, operand: u32, count: u32, kind: Shift) {
        let (value, carry) = self.shift_operand(operand, count, kind);
        self.set_flags(N | Z | C, Self::nz(value) | (carry * C));
        self.set_reg(dest, value);
    }

    fn shift_operand(&self, operand: u32, count: u32, kind: Shift) -> (u32, u32) {
        match (kind, count) {
            (_, 0) => (operand, u32::from(self.flags() & C != 0)),
            (Shift::Lsl, 1..=31) => (operand << count, (operand >> (32 - count)) & 1),
            (Shift::Lsl, 32) => (0, operand & 1),
            (Shift::Lsr, 1..=31) => (operand >> count, (operand >> (count - 1)) & 1),
            (Shift::Lsr, 32) => (0, operand >> 31),
            (Shift::Lsl | Shift::Lsr, _) => (0, 0),
            (Shift::Asr, 1..=31) => (((operand as i32) >> count) as u32, (operand >> (count - 1)) & 1),
            (Shift::Asr, _) => (((operand as i32) >> 31) as u32, operand >> 31),
            (Shift::Ror, _) => {
                let rotated = operand.rotate_right(count);
                (rotated, rotated >> 31)
            }
        }
    }

    fn multiply(&mut self, pc: u32, dest: usize, source: usize) -> u32 {
        // Thumb MUL early termination is timed from the original destination.
        let lhs = self.reg(dest);
        let significant = if lhs & N != 0 { !lhs } else { lhs };
        let wait = (32 - significant.leading_zeros()).div_ceil(8).max(1);
        let cycles = self.fetch_wait(pc, false) + wait;
        let stall = unsafe { boksol_aot_prefetch(wait, 0, pc) };
        self.movs(dest, lhs.wrapping_mul(self.reg(source)));
        cycles.wrapping_add(stall)
    }

    fn load(&mut self, pc: u32, dest: usize, address: u32, kind: Load) -> Option<u32> {
        let cycles = self.fetch_wait(pc, false) + 1;
        let wait = unsafe { boksol_aot_mem_wait(address, kind.width(), false) };
        let stall = unsafe { boksol_aot_prefetch(wait + 1, address, pc) };
        let value = self.read_transfer(address, kind)?;
        self.set_reg(dest, value);
        Some((cycles + wait).wrapping_add(stall))
    }

    fn read_transfer(&self, address: u32, kind: Load) -> Option<u32> {
        // An odd LDRSH reads one signed byte but still charges the halfword bus wait.
        let width = kind.read_width(address);
        let aligned = address & !(width - 1);
        let mut value = 0;
        unsafe { boksol_aot_read(self.context, aligned, width, &mut value) }.then_some(())?;
        Some(kind.extend(value, address - aligned, width))
    }

    fn store(&mut self, pc: u32, source: usize, address: u32, width: u32) -> Option<u32> {
        let cycles = self.fetch_wait(pc, false);
        let wait = unsafe { boksol_aot_mem_wait(address, width, false) };
        let stall = unsafe { boksol_aot_prefetch(wait, address, pc) };
        self.write_transfer(pc, address, width, self.reg(source))?;
        Some((cycles + wait).wrapping_add(stall))
    }

    fn write_transfer(&self, pc: u32, address: u32, width: u32, value: u32) -> Option<()> {
        let address = address & !(width - 1);
        unsafe { boksol_aot_write(self.context, pc, address, width, value) }.then_some(())
    }

    fn transfer_multiple(
        &mut self,
        pc: u32,
        base: usize,
        mask: u16,
        load: bool,
        descending: bool,
    ) -> Option<u32> {
        self.transfer_registers(pc, MultipleTransfer {
            base, mask, load, increment: !descending, before: descending, writeback: true,
        }, true)
    }

    fn transfer_registers(&mut self, pc: u32, transfer: MultipleTransfer, thumb: bool) -> Option<u32> {
        let MultipleTransfer { base, mask, load, increment, before, writeback } = transfer;
        let original = self.reg(base);
        // ARM7 transfers only PC for an empty list, but updates the base by 16 words.
        let (mut remaining, stride) = if mask == 0 {
            (1u16 << 15, 0x40)
        } else {
            (mask, 4 * mask.count_ones())
        };
        let updated_base = if increment { original.wrapping_add(stride) } else { original.wrapping_sub(stride) };
        let first_address = match (increment, before) {
            (true, false) => original,
            (true, true) => original.wrapping_add(4),
            (false, false) => updated_base.wrapping_add(4),
            (false, true) => updated_base,
        };
        let mut address = first_address;
        let writes_pc = load && remaining & (1 << 15) != 0;
        let mut cycles = 1 + u32::from(load) + unsafe { boksol_aot_fetch_wait(pc, thumb, false) };
        let mut wait = 0;
        let mut sequential = false;
        while remaining != 0 {
            let register = remaining.trailing_zeros() as usize;
            remaining &= remaining - 1;
            let aligned = address & !3;
            wait += unsafe { boksol_aot_mem_wait(aligned, 4, sequential) };
            if remaining == 0 {
                cycles += wait;
                if thumb {
                    let stall = unsafe { boksol_aot_prefetch(wait + u32::from(load), first_address, pc) };
                    cycles = cycles.wrapping_add(stall);
                }
            }
            if load {
                let mut value = 0;
                unsafe { boksol_aot_read(self.context, aligned, 4, &mut value) }.then_some(())?;
                self.set_reg(register, if register == 15 { value & !1 } else { value });
            } else {
                let value = match register {
                    15 if thumb => ((pc + 4) & !2) + 4,
                    15 => pc.wrapping_add(12),
                    _ if writeback && register == base && sequential => updated_base,
                    _ => self.reg(register),
                };
                unsafe { boksol_aot_write(self.context, pc, aligned, 4, value) }.then_some(())?;
            }
            sequential = true;
            address = address.wrapping_add(4);
        }
        if writeback && (!load || mask & (1 << base) == 0) {
            self.set_reg(base, updated_base);
        }
        if writes_pc {
            let target = self.reg(15);
            cycles += self.refill_cycles(target, thumb);
        }
        Some(cycles)
    }

    fn condition(&self, condition: u32) -> bool {
        let flags = self.flags();
        let [n, z, c, v] = [N, Z, C, V].map(|bit| flags & bit != 0);
        match condition {
            0 => z,
            1 => !z,
            2 => c,
            3 => !c,
            4 => n,
            5 => !n,
            6 => v,
            7 => !v,
            8 => c && !z,
            9 => !c || z,
            10 => n == v,
            11 => n != v,
            12 => !z && n == v,
            13 => z || n != v,
            14 => true,
            _ => false,
        }
    }

    fn branch(&mut self, pc: u32, target: u32, condition: u32, inside: bool) -> Option<u32> {
        let fallthrough = pc + 2;
        let taken = self.step_branch(pc, target, condition, fallthrough, inside)?;
        Some(if taken { target } else { fallthrough })
    }

    fn finish_branch(&mut self, pc: u32, target: u32, condition: u32, fallthrough: u32, trace: bool) -> Option<u32> {
        THUMB_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.step_branch(pc, target, condition, fallthrough, trace).map(u32::from)
    }

    fn step_branch(&mut self, pc: u32, target: u32, condition: u32, fallthrough: u32, trace: bool) -> Option<bool> {
        let taken = self.condition(condition);
        let mut cycles = self.fetch_wait(pc, true);
        let next = if taken {
            cycles += self.refill_cycles(target, true);
            self.set_reg(15, target);
            if trace {
                unsafe { boksol_aot_trace_branch(pc, target) };
            }
            target
        } else {
            fallthrough
        };
        self.advance(next, cycles)?;
        // The tick can change PC or flags. The continuation uses the decision made above.
        Some(taken)
    }

    fn finish_exchange(&mut self, pc: u32, source: usize) -> Option<u32> {
        let target = if source == 15 { pc.wrapping_add(4) } else { self.reg(source) };
        THUMB_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.exchange_to(target, self.fetch_wait(pc, true))
    }

    fn exchange_to(&mut self, target: u32, fetch_cycles: u32) -> Option<u32> {
        let aligned = target & !1;
        let thumb = target & 1 != 0;
        let cycles = fetch_cycles + self.refill_cycles(aligned, thumb);
        self.set_flags(T, u32::from(thumb) * T);
        self.advance(aligned, cycles)?;
        // Dispatch needs the original mode bit, even when the tick changes PC or CPSR.
        Some(target)
    }

    fn finish_pc_write(&mut self, pc: u32, value: u32) -> Option<u32> {
        THUMB_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.write_pc(pc, value)
    }

    fn prepare_swi(&mut self, pc: u32, immediate: u32) -> u32 {
        THUMB_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        // The BIOS runtime saves CPSR and enters the exception after this boundary.
        self.set_reg(15, pc.wrapping_add(2));
        immediate
    }

    fn write_pc(&mut self, pc: u32, value: u32) -> Option<u32> {
        let target = value & !1;
        let cycles = self.fetch_wait(pc, true) + self.refill_cycles(target, true);
        self.advance(target, cycles)?;
        Some(target)
    }

    fn finish_call(&mut self, pc: u32, displacement: u32, next: u32) -> Option<u32> {
        THUMB_INSTRUCTIONS.fetch_add(1, Ordering::Relaxed);
        self.call(pc, displacement, next).map(u32::from)
    }

    fn call(&mut self, pc: u32, displacement: u32, next: u32) -> Option<bool> {
        let target = self.reg(14).wrapping_add(displacement) & !1;
        let resume = pc + 2;
        self.set_reg(14, resume | 1);
        self.set_reg(15, target);
        let cycles = self.fetch_wait(pc, true) + self.refill_cycles(target, true);
        self.dispatch_call(target, resume, next, cycles)
    }

    fn dispatch_call(&self, target: u32, resume: u32, next: u32, cycles: u32) -> Option<bool> {
        match unsafe { boksol_aot_call(self.context, target, resume, next, cycles) } {
            0 => Some(false),
            1 => Some(true),
            _ => None,
        }
    }
}

include!(env!("BOKSOL_GENERATED_THUMB"));

#[no_mangle]
pub unsafe extern "C" fn boksol_rust_thumb_block(
    context: *mut c_void,
    registers: *mut u32,
    cpsr: *mut u32,
    entry: u32,
) -> u32 {
    run_generated(&mut Cpu { context, registers, cpsr }, entry).unwrap_or(0)
}

#[no_mangle]
pub unsafe extern "C" fn boksol_rust_thumb_instruction(
    context: *mut c_void,
    registers: *mut u32,
    cpsr: *mut u32,
    pc: u32,
    next: u32,
    trace_branch: bool,
) -> i64 {
    run_observed_instruction(&mut Cpu { context, registers, cpsr }, pc, next, trace_branch)
        .map_or(-1, i64::from)
}

#[no_mangle]
pub extern "C" fn boksol_rust_thumb_instruction_count() -> u64 {
    THUMB_INSTRUCTIONS.load(Ordering::Relaxed)
}
