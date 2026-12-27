// SPDX-License-Identifier: MPL-2.0
// Preamble copied into the private generated crate. The host passes a local
// copy of the visible registers, never a borrow of the memory-mapped bus.
#![no_std]
#![allow(dead_code, unused_variables)]
unsafe extern "C" {
    fn boksol_ds_read(address: u32, width: u32, sequential: u32) -> u32;
    fn boksol_ds_write(address: u32, width: u32, sequential: u32, value: u32);
}
const N: u32 = 1 << 31;
const Z: u32 = 1 << 30;
const C: u32 = 1 << 29;
const V: u32 = 1 << 28;
const T: u32 = 1 << 5;
const NORMAL: u32 = 1;
const BRANCH: u32 = 2;
const CALL: u32 = 3;
const LOAD: u32 = 4;
const POP_PC: u32 = 5;
const MUL: u32 = 6;

fn nz(value: u32) -> u32 {
    (value & N) | if value == 0 { Z } else { 0 }
}

fn add_flags(a: u32, b: u32, carry: u32, p: &mut u32) -> u32 {
    let sum = u64::from(a) + u64::from(b) + u64::from(carry);
    let value = sum as u32;
    let overflow = (!(a ^ b) & (a ^ value) & N) >> 3;
    *p = (*p & !(N | Z | C | V)) | nz(value) | overflow | (((sum >> 32) as u32) << 29);
    value
}

fn exchange(target: u32, p: &mut u32) -> u32 {
    *p = (*p & !T) | ((target & 1) << 5);
    target & !1
}

fn read(address: u32, width: u32, seq: u32) -> u32 {
    // SAFETY: The DS bus adapter accepts all guest addresses for widths 1, 2 and 4.
    unsafe { boksol_ds_read(address, width, seq) }
}
fn write(address: u32, width: u32, seq: u32, value: u32) {
    // SAFETY: Same guest bus interface as read.
    unsafe { boksol_ds_write(address, width, seq, value) }
}
const SHIFT: u32 = 7;
const ALU_PC: u32 = 8;
const MUL_S: u32 = 9;
const PSR: u32 = 10;
// These steps switch banked registers in the host before fetching again.
const SWI: u32 = 11;
const EXCEPTION_RETURN: u32 = 12;
const MCR: u32 = 13;
const MRC: u32 = 14;

unsafe extern "C" {
    fn runtime_coproc_read(cp: u32, op1: u32, crn: u32, crm: u32, op2: u32) -> u32;
    fn runtime_coproc_write(cp: u32, op1: u32, crn: u32, crm: u32, op2: u32, value: u32);
    fn runtime_read_user_reg(reg: u32) -> u32;
    fn runtime_write_user_reg(reg: u32, value: u32);
    fn runtime_msr_spsr(value: u32, mask: u32);
    fn runtime_mrs_spsr() -> u32;
    fn runtime_msr_cpsr(value: u32, mask: u32);
}
fn user_get(reg: u32) -> u32 {
    unsafe { runtime_read_user_reg(reg) }
}
fn user_set(reg: u32, v: u32) {
    unsafe { runtime_write_user_reg(reg, v) }
}

fn lsl(v: u32, n: u32, c: u32, _: bool) -> (u32, u32) {
    match n {
        0 => (v, c),
        1..=31 => (v << n, ((v >> (32 - n)) & 1) << 29),
        32 => (0, (v & 1) << 29),
        _ => (0, 0),
    }
}
fn lsr(v: u32, n: u32, c: u32, reg: bool) -> (u32, u32) {
    match n {
        0 if reg => (v, c),
        0 | 32 => (0, (v & N) >> 2),
        1..=31 => (v >> n, ((v >> (n - 1)) & 1) << 29),
        _ => (0, 0),
    }
}
fn asr(v: u32, n: u32, c: u32, reg: bool) -> (u32, u32) {
    match n {
        0 if reg => (v, c),
        1..=31 => (((v as i32) >> n) as u32, ((v >> (n - 1)) & 1) << 29),
        _ => (((v as i32) >> 31) as u32, (v & N) >> 2),
    }
}
fn ror(v: u32, n: u32, c: u32, reg: bool) -> (u32, u32) {
    match n {
        0 if reg => (v, c),
        0 => ((c << 2) | (v >> 1), (v & 1) << 29),
        _ => {
            let x = v.rotate_right(n);
            (x, (x & N) >> 2)
        }
    }
}
