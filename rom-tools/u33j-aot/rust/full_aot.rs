// SPDX-License-Identifier: MPL-2.0

use super::{arm_aot, boksol_aot_begin, c_void, run_observed_instruction, Cpu, T};

#[derive(Clone, Copy)]
enum Flow {
    Continue,
    Exchange,
    Jump,
    Return,
    PopReturn,
    Call,
    Swi,
    ExceptionReturn,
}

include!(env!("BOKSOL_GENERATED_DISPATCH"));

extern "C" {
    fn boksol_aot_ram_matches(pc: u32, word: u32, width: u32) -> bool;
    fn boksol_aot_return_to_caller(pc: u32) -> bool;
    fn boksol_aot_swi(context: *mut c_void, service: u32);
}

fn lookup(pc: u32, thumb: bool) -> Option<(u32, Flow)> {
    let table = if thumb { THUMB_SITES } else { ARM_SITES };
    let (_, word, flow) = table[table.binary_search_by_key(&pc, |entry| entry.0).ok()?];
    Some((word, flow))
}

fn verified(pc: u32, word: u32, thumb: bool) -> bool {
    !(0x0200_0000..0x0400_0000).contains(&pc)
        || unsafe { boksol_aot_ram_matches(pc, word, if thumb { 2 } else { 4 }) }
}

#[no_mangle]
extern "C" fn boksol_full_aot_contains(pc: u32, thumb: bool) -> bool {
    lookup(pc, thumb).is_some_and(|(word, _)| verified(pc, word, thumb))
}

// False reports that native coverage ended at the live PC. The caller
// handles that address through the same strict miss path as other programs.
#[no_mangle]
unsafe extern "C" fn boksol_full_aot_run(
    context: *mut c_void,
    registers: *mut u32,
    cpsr: *mut u32,
) -> bool {
    let mut cpu = Cpu { context, registers, cpsr };
    loop {
        let pc = cpu.reg(15);
        let thumb = cpu.flags() & T != 0;
        let Some((word, flow)) = lookup(pc, thumb) else { return false };
        if !verified(pc, word, thumb) {
            return false;
        }
        if !boksol_aot_begin(context, pc) {
            return true;
        }
        let result = if thumb {
            run_observed_instruction(&mut cpu, pc, pc + 2, false).map(u64::from)
        } else {
            arm_aot::dispatch_instruction(&mut cpu, word, pc)
        };
        let Some(result) = result else { return true };
        match flow {
            Flow::Call if result == 0 => return true,
            Flow::Swi => {
                boksol_aot_swi(context, result as u32);
                return true;
            }
            Flow::ExceptionReturn => return true,
            Flow::Exchange if result <= u64::from(u32::MAX) => {
                if boksol_aot_return_to_caller(cpu.reg(15)) {
                    return true;
                }
                cpu.set_flags(T, (result as u32 & 1) * T);
                cpu.set_reg(15, (result as u32) & !1);
            }
            Flow::Return | Flow::PopReturn => {
                if boksol_aot_return_to_caller(cpu.reg(15)) {
                    return true;
                }
            }
            _ => {}
        }
    }
}
