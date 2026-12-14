# SPDX-License-Identifier: MPL-2.0
"""Classify and emit the cartridge dispatch tables."""

import gen_arm_rust as arm
import gen_thumb_rust as thumb


def thumb_instruction(pc, word):
    control = (thumb.direct_branch(pc, word) or thumb.link_half(pc, word)
               or thumb.branch_exchange(word) or thumb.software_interrupt(word)
               or thumb.timed_register_alu(word))
    if control:
        return control
    high = thumb.high_register(word)
    if high and high.writes_pc:
        return high
    action, _ = thumb.decode(pc, word)
    transfer = thumb.block_transfer(word) or thumb.single_transfer(pc, word)
    return thumb.Linear(action, transfer)


def thumb_flow_tag(instruction):
    if isinstance(instruction, thumb.BranchExchange):
        return "Exchange"
    if isinstance(instruction, thumb.HighRegister):
        return "Return" if instruction.source == 14 and instruction.operation == "Mov" else "Jump"
    if isinstance(instruction, thumb.SoftwareInterrupt):
        return "Swi"
    if isinstance(instruction, thumb.LinkHalf) and instruction.suffix:
        return "Call"
    if isinstance(instruction, thumb.Linear) and isinstance(instruction.transfer, thumb.BlockTransfer):
        if instruction.transfer.jumps and instruction.transfer.base == 13 and instruction.transfer.mask:
            return "PopReturn"
    return "Continue"


def arm_flow_tag(instruction):
    if isinstance(instruction, arm.BranchExchange):
        return "Exchange"
    if isinstance(instruction, arm.DirectBranch) and instruction.link:
        return "Call"
    if isinstance(instruction, arm.ExceptionReturn):
        return "ExceptionReturn"
    return "Continue"


def emit_table(name, sites, classify):
    # Keep lookup data separate from instruction bodies. Only selected PCs
    # can enter these bodies. A data word in RAM never selects a new opcode.
    yield f"static {name}: &[(u32, u32, Flow)] = &[\n"
    for pc, (ins, word) in sorted(sites.items()):
        yield f"    ({pc:#010x}, {word:#010x}, Flow::{classify(ins)}),\n"
    yield "];\n"
