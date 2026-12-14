# SPDX-License-Identifier: MPL-2.0
"""Lower U33J ARM instructions to Rust."""

from dataclasses import dataclass
from pathlib import Path

OPS = ("and", "eor", "sub", "rsb", "add", "adc", "sbc", "rsc",
       "tst", "teq", "cmp", "cmn", "orr", "mov", "bic", "mvn")
TESTS = {"tst", "teq", "cmp", "cmn"}
LOGIC = {"and", "eor", "tst", "teq", "orr", "mov", "bic", "mvn"}


@dataclass(frozen=True)
class DataProcessing:
    condition: int
    operation: str
    sets_flags: bool
    rd: int
    rn: int
    operand: int
    immediate: bool

    @property
    def writes_register(self) -> bool:
        return self.operation not in TESTS

    @property
    def needs_lhs(self) -> bool:
        return self.operation not in {"mov", "mvn"}

    @property
    def needs_shift_carry(self) -> bool:
        return self.sets_flags and self.operation in LOGIC


@dataclass(frozen=True)
class SingleTransfer:
    condition: int
    load: bool
    kind: str
    rd: int
    rn: int
    operand: int
    immediate: bool
    add: bool
    pre_indexed: bool
    writeback: bool

    @property
    def width(self) -> int:
        return {"Byte": 1, "SignedByte": 1, "Half": 2, "SignedHalf": 2, "Word": 4}[self.kind]


@dataclass(frozen=True)
class DirectBranch:
    condition: int
    displacement: int
    link: bool


@dataclass(frozen=True)
class BranchExchange:
    condition: int
    source: int


@dataclass(frozen=True)
class BlockTransfer:
    condition: int
    base: int
    mask: int
    load: bool
    increment: bool
    before: bool
    writeback: bool


@dataclass(frozen=True)
class ExceptionReturn:
    subtract: int | None


@dataclass(frozen=True)
class Multiply:
    condition: int
    long: bool
    signed: bool
    accumulate: bool
    sets_flags: bool
    high: int
    low: int
    lhs: int
    rhs: int


@dataclass(frozen=True)
class ProgramStatus:
    condition: int
    saved: bool
    register: int
    write: bool = False
    field_mask: int = 0
    immediate: int | None = None


def decode_data(word: int) -> DataProcessing | None:
    condition = word >> 28
    op = OPS[(word >> 21) & 15]
    flags = bool(word & (1 << 20))
    rd = (word >> 12) & 15
    immediate = bool(word & (1 << 25))
    if condition == 15 or word & 0x0c000000 or (not immediate and word & 0x90 == 0x90):
        return None
    if (op in TESTS and (not flags or rd != 0)) or (op not in TESTS and rd == 15):
        return None
    return DataProcessing(condition, op, flags, rd, (word >> 16) & 15, word & 0xfff, immediate)


def decode_program_status(word: int) -> ProgramStatus | None:
    condition = word >> 28
    if condition == 15:
        return None
    saved = bool(word & (1 << 22))
    if (word & 0x0fbf0fff) == 0x010f0000:
        register = (word >> 12) & 15
        return ProgramStatus(condition, saved, register) if register != 15 else None
    mask = (word >> 16) & 15
    if (word & 0x0fb0fff0) == 0x0120f000:
        return ProgramStatus(condition, saved, word & 15, True, mask)
    if (word & 0x0fb0f000) == 0x0320f000:
        return ProgramStatus(condition, saved, 0, True, mask, immediate_value(word & 0xfff)[0])
    return None


def decode_arm(word: int) -> (
    DataProcessing | SingleTransfer | BlockTransfer | DirectBranch | BranchExchange | ExceptionReturn | ProgramStatus | Multiply | None
):
    # Unconditional SUBS PC, LR, #immediate, used by the BIOS IRQ return.
    if (word & 0xfffff000) == 0xe25ef000:
        return ExceptionReturn(immediate_value(word & 0xfff)[0])
    if word == 0xe1b0f00e:  # MOVS PC, LR, used by the BIOS SWI return.
        return ExceptionReturn(None)
    if psr := decode_program_status(word):
        return psr
    if (word & 0x0ffffff0) == 0x012fff10:
        condition = word >> 28
        return BranchExchange(condition, word & 15) if condition != 15 else None
    if (word & 0x0e000000) == 0x0a000000:
        condition = word >> 28
        if condition == 15:
            return None
        displacement = ((word & 0xffffff) - (0x1000000 if word & 0x800000 else 0)) * 4
        return DirectBranch(condition, displacement, bool(word & (1 << 24)))
    if (word & 0x0e000000) == 0x08000000:
        condition, base, mask = word >> 28, (word >> 16) & 15, word & 0xffff
        load = bool(word & (1 << 20))
        # User-bank transfers, empty lists and PC loads use distinct runtime paths.
        if condition == 15 or base == 15 or mask == 0 or word & (1 << 22) or (load and mask & 0x8000):
            return None
        return BlockTransfer(condition, base, mask, load, bool(word & (1 << 23)),
                             bool(word & (1 << 24)), bool(word & (1 << 21)))
    if word & 0x0fc000f0 == 0x90 or word & 0x0f8000f0 == 0x00800090:
        condition = word >> 28
        high, low, lhs, rhs = ((word >> shift) & 15 for shift in (16, 12, 0, 8))
        if condition == 15 or 15 in (high, low, lhs, rhs):
            return None
        return Multiply(condition, bool(word & (1 << 23)), bool(word & (1 << 22)),
                        bool(word & (1 << 21)), bool(word & (1 << 20)), high, low, lhs, rhs)
    ordinary = (word & 0x0c000000) == 0x04000000
    halfword = (word & 0x0e000090) == 0x00000090 and (word & 0x60) != 0
    if not (ordinary or halfword):
        return decode_data(word)
    condition = word >> 28
    pre_indexed = bool(word & (1 << 24))
    add = bool(word & (1 << 23))
    writeback = not pre_indexed or bool(word & (1 << 21))
    load = bool(word & (1 << 20))
    rd, rn = (word >> 12) & 15, (word >> 16) & 15
    # PC writes need a separate control-flow lowering. The post-indexed
    # W bit is reserved for halfwords and selects user access otherwise.
    # Lower unconditional immediate word loads to PC separately. They
    # refill the ARM pipeline without exchanging instruction sets.
    load_pc = (ordinary and load and rd == 15 and condition == 14 and not writeback
               and not word & (1 << 22))
    if (condition == 15 or ((load or halfword) and rd == 15 and not load_pc) or (writeback and rn == 15)
            or (not pre_indexed and word & (1 << 21))):
        return None
    if ordinary:
        immediate = not bool(word & (1 << 25))
        kind = "Byte" if word & (1 << 22) else "Word"
        operand = word & 0xfff
        if not immediate and (operand & 16):
            return None
    else:
        transfer_type = (word >> 5) & 3
        immediate = bool(word & (1 << 22))
        if not load and transfer_type != 1:
            return None
        kind = {1: "Half", 2: "SignedByte", 3: "SignedHalf"}[transfer_type]
        operand = word & 15
        if immediate:
            operand |= ((word >> 8) & 15) << 4
        elif word & 0xf00 or operand == 15:
            return None
    return SingleTransfer(condition, load, kind, rd, rn, operand,
                          immediate, add, pre_indexed, writeback)


def immediate_value(operand: int) -> tuple[int, int]:
    rotation = (operand >> 8) * 2
    byte = operand & 0xff
    return ((byte >> rotation) | (byte << (32 - rotation))) & 0xffffffff, rotation


def shifted_register(operand: int) -> tuple[int, str, int]:
    register = operand & 15
    kind = ("Lsl", "Lsr", "Asr", "Ror")[(operand >> 5) & 3]
    return register, kind, operand >> 7


def rust_reg(register: int, pc_offset: int = 8) -> str:
    return f"pc.wrapping_add({pc_offset})" if register == 15 else f"cpu.reg({register})"


def rust_shift(register: int, kind: str, count: int) -> str:
    return f"cpu.arm_shift({rust_reg(register)}, {count}, Shift::{kind})"


def rust_data(op: DataProcessing) -> str:
    lines = []
    if op.needs_lhs:
        lines.append(f"let lhs = {rust_reg(op.rn)};")
    if op.immediate:
        value, rotation = immediate_value(op.operand)
        lines.append(f"let rhs = {value:#010x}u32;")
        if op.needs_shift_carry:
            carry = str(value >> 31) if rotation else "cpu.carry()"
            lines.append(f"let shift_carry = {carry};")
    else:
        register, kind, count = shifted_register(op.operand)
        if op.operand & 16:
            amount = (op.operand >> 8) & 15
            expr = f"cpu.shift_operand({rust_reg(register, 12)}, {rust_reg(amount)} & 255, Shift::{kind})"
            lines.append(f"let (rhs, shift_carry) = {expr};" if op.needs_shift_carry else f"let rhs = {expr}.0;")
        elif kind == "Lsl" and count == 0:
            lines.append(f"let rhs = {rust_reg(register)};")
            if op.needs_shift_carry:
                lines.append("let shift_carry = cpu.carry();")
        else:
            expr = rust_shift(register, kind, count)
            lines.append(f"let (rhs, shift_carry) = {expr};" if op.needs_shift_carry else f"let rhs = {expr}.0;")

    simple = {"and": "lhs & rhs", "tst": "lhs & rhs", "eor": "lhs ^ rhs", "teq": "lhs ^ rhs",
              "orr": "lhs | rhs", "bic": "lhs & !rhs", "mov": "rhs", "mvn": "!rhs"}
    arithmetic = {"add": ("lhs", "rhs", "false"), "cmn": ("lhs", "rhs", "false"),
                  "sub": ("lhs", "!rhs", "true"), "cmp": ("lhs", "!rhs", "true"),
                  "rsb": ("rhs", "!lhs", "true"), "adc": ("lhs", "rhs", "cpu.carry() != 0"),
                  "sbc": ("lhs", "!rhs", "cpu.carry() != 0"), "rsc": ("rhs", "!lhs", "cpu.carry() != 0")}
    if op.operation in simple:
        expression = simple[op.operation]
    else:
        lhs, rhs, carry = arithmetic[op.operation]
        if op.sets_flags:
            expression = f"cpu.add_with_carry({lhs}, {rhs}, {carry})"
        else:
            expression = f"{lhs}.wrapping_add({rhs}).wrapping_add(u32::from({carry}))"
    if op.writes_register or op.needs_shift_carry:
        lines.append(f"let result = {expression};")
    else:
        lines.append(f"{expression};")
    if op.needs_shift_carry:
        lines.append("cpu.set_flags(N | Z | C, Cpu::nz(result) | (shift_carry * C));")
    if op.writes_register:
        lines.append(f"cpu.set_reg({op.rd}, result);")
    body = " ".join(lines)
    return body if op.condition == 14 else f"if cpu.condition({op.condition}) {{ {body} }}"


def rust_transfer(op: SingleTransfer) -> str:
    if op.immediate:
        offset = f"{op.operand:#x}u32"
    else:
        register, kind, count = shifted_register(op.operand)
        offset = rust_reg(register) if kind == "Lsl" and count == 0 else f"{rust_shift(register, kind, count)}.0"
    adjustment = "wrapping_add" if op.add else "wrapping_sub"
    lines = [f"let base = {rust_reg(op.rn)};", f"let adjusted = base.{adjustment}({offset});"]
    address = "adjusted" if op.pre_indexed else "base"
    if op.load and op.rd == 15:
        return " ".join([*lines, f"return cpu.arm_load_pc(pc, {address});"])
    if op.load:
        lines.append(f"let (value, cycles) = cpu.arm_load(pc, {address}, Load::{op.kind})?;")
    else:
        lines.append(f"let cycles = cpu.arm_store(pc, {address}, {op.width}, {rust_reg(op.rd, 12)})?;")
    if op.writeback and (not op.load or op.rn != op.rd):
        lines.append(f"cpu.set_reg({op.rn}, adjusted);")
    if op.load:
        lines.append(f"cpu.set_reg({op.rd}, value);")
    lines.append("cycles")
    body = " ".join(lines)
    if op.condition == 14:
        return body
    return f"if cpu.condition({op.condition}) {{ {body} }} else {{ cpu.arm_sequential_cycles(pc) }}"


def rust_block_transfer(op: BlockTransfer) -> str:
    return (
        f"cpu.arm_block_transfer(pc, {op.condition}, MultipleTransfer {{ base: {op.base}, mask: {op.mask:#06x}, "
        f"load: {str(op.load).lower()}, increment: {str(op.increment).lower()}, "
        f"before: {str(op.before).lower()}, writeback: {str(op.writeback).lower()} }})?"
    )


def rust_program_status(op: ProgramStatus) -> str:
    saved = str(op.saved).lower()
    if op.write:
        value = rust_reg(op.register) if op.immediate is None else f"{op.immediate:#x}"
        statement = f"cpu.arm_write_psr({value}, {op.field_mask}, {saved});"
    else:
        statement = f"cpu.set_reg({op.register}, cpu.arm_read_psr({saved}));"
    if op.condition != 14:
        statement = f"if cpu.condition({op.condition}) {{ {statement} }}"
    return f"{statement} cpu.arm_sequential_cycles(pc)"


def emit_arm(output: Path, sites: dict[int, int]) -> None:
    text = ["// Generated from local input images. Do not edit or commit.\n",
            f"// Rust ARM coverage: {len(sites)} instructions, {4 * len(sites)} bytes.\n"]
    text.extend(f"// ARM AOT PC {pc:#010x}\n" for pc in sites)
    text.extend((
        "// The native call site supplies a constant opcode after the RAM guard, if any.\n",
        "fn run_arm_instruction(cpu: &mut Cpu, word: u32, pc: u32, trace: bool) -> Option<u64> {\n",
        "    let cycles = match word {\n",
    ))
    for word in sorted(set(sites.values())):
        op = decode_arm(word)
        if isinstance(op, DirectBranch):
            if op.link:
                body = f"return cpu.arm_direct_call(pc, {op.displacement}, {op.condition}).map(u64::from);"
            else:
                body = f"return cpu.arm_direct_branch(pc, {op.displacement}, {op.condition}, trace).map(u64::from);"
        elif isinstance(op, BranchExchange):
            body = f"return cpu.arm_exchange(pc, {op.source}, {op.condition});"
        elif isinstance(op, ExceptionReturn):
            subtract = "None" if op.subtract is None else f"Some({op.subtract:#x})"
            body = f"return cpu.arm_exception_lr(pc, {subtract});"
        elif isinstance(op, SingleTransfer):
            body = rust_transfer(op)
        elif isinstance(op, BlockTransfer):
            body = rust_block_transfer(op)
        elif isinstance(op, ProgramStatus):
            body = rust_program_status(op)
        elif isinstance(op, Multiply):
            flags = ", ".join(str(value).lower() for value in
                              (op.long, op.signed, op.accumulate, op.sets_flags))
            body = (f"if cpu.condition({op.condition}) {{ cpu.arm_multiply(pc, "
                    f"[{op.high}, {op.low}, {op.lhs}, {op.rhs}], {flags}) }} "
                    "else { cpu.arm_sequential_cycles(pc) }")
        else:
            register_shift = not op.immediate and bool(op.operand & 16)
            if register_shift:
                data = rust_data(op)
                if op.condition == 14:
                    body = f"{data} cpu.arm_sequential_cycles(pc) + 1"
                else:
                    body = f"{data} cpu.arm_sequential_cycles(pc) + u32::from(shift_taken)"
                    body = f"let shift_taken = cpu.condition({op.condition}); {body}"
            else:
                body = f"{rust_data(op)} cpu.arm_sequential_cycles(pc)"
        text.append(f"        {word:#010x} => {{ {body} }}\n")
    text.extend(("        _ => return None,\n", "    };\n    cpu.finish_arm_instruction(pc, cycles).map(|()| 1)\n}\n"))
    output.write_text("".join(text), encoding="utf-8", newline="\n")
