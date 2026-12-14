# SPDX-License-Identifier: MPL-2.0
"""Lower U33J Thumb instructions to Rust."""

from dataclasses import dataclass
from pathlib import Path
import struct

ROM_BASE = 0x08000000
START = 0x0810AD50
END = 0x0810ADD4
LINEAR_OPS = (
    "cpu.add(", "cpu.adc(", "cpu.sub(", "cpu.compare(", "cpu.cmn(", "cpu.shift(",
    "cpu.movs(", "cpu.test(", "cpu.set_reg(",
)


@dataclass(frozen=True)
class Transfer:
    register: int
    address: str
    width: int
    load: str | None

    def action(self) -> str:
        if self.load is not None:
            return f"cpu.load(pc, {self.register}, {self.address}, Load::{self.load})?"
        return f"cpu.store(pc, {self.register}, {self.address}, {self.width})?"


@dataclass(frozen=True)
class BlockTransfer:
    base: int
    mask: int
    load: bool
    descending: bool = False

    @property
    def jumps(self) -> bool:
        return self.load and (self.mask == 0 or bool(self.mask & 0x8000))

    def action(self) -> str:
        return (f"cpu.transfer_multiple(pc, {self.base}, 0x{self.mask:04x}, "
                f"{str(self.load).lower()}, {str(self.descending).lower()})?")


def block_transfer(word: int) -> BlockTransfer | None:
    if word & 0xf000 == 0xc000:
        return BlockTransfer((word >> 8) & 7, word & 0xff, bool(word & 0x0800))
    if word & 0xf600 == 0xb400:
        load = bool(word & 0x0800)
        high = (1 << (15 if load else 14)) if word & 0x0100 else 0
        return BlockTransfer(13, (word & 0xff) | high, load, not load)
    return None


def single_transfer(pc: int, word: int) -> Transfer | None:
    dest, base = word & 7, (word >> 3) & 7
    if word & 0xf800 == 0x4800:
        address = ((pc + 4) & ~3) + 4 * (word & 0xff)
        return Transfer((word >> 8) & 7, number(address), 4, "Word")
    if word & 0xf000 == 0x5000:
        width, load = ((4, None), (2, None), (1, None), (1, "SignedByte"),
                       (4, "Word"), (2, "Half"), (1, "Byte"), (2, "SignedHalf"))[(word >> 9) & 7]
        address = f"cpu.reg({base}).wrapping_add(cpu.reg({(word >> 6) & 7}))"
        return Transfer(dest, address, width, load)
    immediate = {0x6000: (4, None), 0x6800: (4, "Word"), 0x7000: (1, None),
                 0x7800: (1, "Byte"), 0x8000: (2, None), 0x8800: (2, "Half")}
    if (kind := immediate.get(word & 0xf800)) is not None:
        width, load = kind
        address = f"cpu.reg({base}).wrapping_add({((word >> 6) & 31) * width})"
        return Transfer(dest, address, width, load)
    if word & 0xf000 == 0x9000:
        address = f"cpu.reg(13).wrapping_add({4 * (word & 0xff)})"
        return Transfer((word >> 8) & 7, address, 4, "Word" if word & 0x0800 else None)
    return None


def signed(value: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


def number(value: int) -> str:
    return f"0x{value:08x}"


@dataclass(frozen=True)
class DirectBranch:
    target: int
    condition: int


@dataclass(frozen=True)
class LinkHalf:
    value: int
    suffix: bool


@dataclass(frozen=True)
class BranchExchange:
    source: int


@dataclass(frozen=True)
class SoftwareInterrupt:
    immediate: int


def software_interrupt(word: int) -> SoftwareInterrupt | None:
    if word & 0xff00 == 0xdf00:
        return SoftwareInterrupt(word & 0xff)
    return None


@dataclass(frozen=True)
class HighRegister:
    operation: str
    dest: int
    source: int

    @property
    def writes_pc(self) -> bool:
        return self.dest == 15 and self.operation != "Cmp"

    def operand(self, pc: int, register: int) -> str:
        return f"{number((pc + 4) & 0xffffffff)}u32" if register == 15 else f"cpu.reg({register})"

    def value(self, pc: int) -> str:
        rhs = self.operand(pc, self.source)
        if self.operation == "Add":
            return f"{self.operand(pc, self.dest)}.wrapping_add({rhs})"
        return rhs


def high_register(word: int) -> HighRegister | None:
    kind = {0x4400: "Add", 0x4500: "Cmp", 0x4600: "Mov"}.get(word & 0xff00)
    if kind:
        return HighRegister(kind, (word & 7) | ((word >> 4) & 8), (word >> 3) & 15)
    return None


@dataclass(frozen=True)
class TimedAlu:
    operation: str
    dest: int
    source: int

    def action(self) -> str:
        if self.operation == "Mul":
            return f"cpu.multiply(pc, {self.dest}, {self.source})"
        return f"cpu.shift_register(pc, {self.dest}, {self.source}, Shift::{self.operation})"


def timed_register_alu(word: int) -> TimedAlu | None:
    if word & 0xfc00 == 0x4000:
        kind = {2: "Lsl", 3: "Lsr", 4: "Asr", 7: "Ror", 13: "Mul"}.get((word >> 6) & 15)
        if kind:
            return TimedAlu(kind, word & 7, (word >> 3) & 7)
    return None


def branch_exchange(word: int) -> BranchExchange | None:
    if word & 0xff87 == 0x4700:
        return BranchExchange((word >> 3) & 15)
    return None


def link_half(pc: int, word: int) -> LinkHalf | None:
    if word & 0xf800 == 0xf000:
        return LinkHalf((pc + 4 + 4096 * signed(word & 0x7ff, 11)) & 0xffffffff, False)
    if word & 0xf800 == 0xf800:
        return LinkHalf(2 * (word & 0x7ff), True)
    return None


def direct_branch(pc: int, word: int) -> DirectBranch | None:
    if 0xd000 <= word < 0xde00:
        return DirectBranch(pc + 4 + 2 * signed(word & 0xff, 8), (word >> 8) & 15)
    if word & 0xf800 == 0xe000:
        return DirectBranch(pc + 4 + 2 * signed(word & 0x7ff, 11), 14)
    return None


def decode(pc: int, word: int) -> tuple[str, int | None]:
    """Lower supported Thumb-1 encodings to typed Rust operations at build time."""
    d, s = word & 7, (word >> 3) & 7
    byte_imm = word & 0xff
    reg_imm = (word >> 8) & 7
    if transfer := block_transfer(word):
        return transfer.action(), None
    if word & 0xff00 == 0xb000:
        delta = (word & 0x7f) * 4
        if word & 0x80:
            return f"cpu.set_reg(13, cpu.reg(13).wrapping_sub({delta}))", None
        return f"cpu.set_reg(13, cpu.reg(13).wrapping_add({delta}))", None
    if word & 0xf800 in (0x0000, 0x0800, 0x1000):
        kind = ("Lsl", "Lsr", "Asr")[word >> 11]
        shift = (word >> 6) & 31
        return f"cpu.shift({d}, {s}, {shift}, Shift::{kind})", None
    if word & 0xf800 == 0x1800:
        operand = (word >> 6) & 7
        rhs = str(operand) if word & 0x0400 else f"cpu.reg({operand})"
        operation = "sub" if word & 0x0200 else "add"
        return f"cpu.{operation}({d}, cpu.reg({s}), {rhs})", None
    if word & 0xf800 == 0x2000:
        return f"cpu.movs({reg_imm}, {byte_imm})", None
    if word & 0xf800 == 0x2800:
        return f"cpu.compare(cpu.reg({reg_imm}), {byte_imm})", None
    if word & 0xf800 == 0x3000:
        return f"cpu.add({reg_imm}, cpu.reg({reg_imm}), {byte_imm})", None
    if word & 0xf800 == 0x3800:
        return f"cpu.sub({reg_imm}, cpu.reg({reg_imm}), {byte_imm})", None
    if word & 0xfc00 == 0x4000:
        if alu := timed_register_alu(word):
            return alu.action(), None
        lhs, rhs = f"cpu.reg({d})", f"cpu.reg({s})"
        operation = (word >> 6) & 15
        logic = {0: f"{lhs} & {rhs}", 1: f"{lhs} ^ {rhs}", 12: f"{lhs} | {rhs}",
                 14: f"{lhs} & !{rhs}", 15: f"!{rhs}"}
        if operation in logic:
            return f"cpu.movs({d}, {logic[operation]})", None
        fixed = {5: f"cpu.adc({d}, {rhs})", 6: f"cpu.adc({d}, !{rhs})",
                 8: f"cpu.test({lhs} & {rhs})", 9: f"cpu.sub({d}, 0, {rhs})",
                 10: f"cpu.compare({lhs}, {rhs})", 11: f"cpu.cmn({lhs}, {rhs})"}
        if operation in fixed:
            return fixed[operation], None
    if high := high_register(word):
        if high.operation == "Cmp":
            return f"cpu.compare({high.operand(pc, high.dest)}, {high.operand(pc, high.source)})", None
        if high.writes_pc:
            return f"cpu.write_pc(pc, {high.value(pc)})?", None
        return f"cpu.set_reg({high.dest}, {high.value(pc)})", None
    if word & 0xf000 == 0xa000:
        base = "cpu.reg(13)" if word & 0x0800 else f"{number((pc + 4) & ~3)}u32"
        return f"cpu.set_reg({reg_imm}, {base}.wrapping_add({4 * byte_imm}))", None
    if transfer := single_transfer(pc, word):
        return transfer.action(), None
    if branch := direct_branch(pc, word):
        inside = str(START <= branch.target < END).lower()
        return f"cpu.branch(pc, {number(branch.target)}, {branch.condition}, {inside})?", branch.target
    if half := link_half(pc, word):
        if half.suffix:
            return f"cpu.call(pc, {half.value}, pc + 2)?", None
        return f"cpu.set_reg(14, {number(half.value)})", None
    raise ValueError(f"Unsupported Thumb opcode 0x{word:04x} at {number(pc)}")


def opcode(source: bytes, pc: int) -> int:
    return struct.unpack_from("<H", source, pc - ROM_BASE)[0]


@dataclass(frozen=True)
class Linear:
    action: str
    transfer: Transfer | BlockTransfer | None = None
ObservedInstruction = Linear | DirectBranch | LinkHalf | BranchExchange | TimedAlu | HighRegister | SoftwareInterrupt


def emit(source: bytes, output: Path, observed: dict[int, ObservedInstruction]) -> None:
    addresses = set(range(START, END, 2)) | observed.keys()
    spans = sum(pc - 2 not in addresses for pc in addresses)
    text = ["// Generated from the local cartridge. Do not edit or commit.\n",
            f"// Rust Thumb coverage: {spans} spans, {len(addresses)} instructions, {2 * len(addresses)} bytes.\n",
            "fn run_generated(cpu: &mut Cpu, mut pc: u32) -> Option<u32> {\n",
            f"    while ({number(START)}..{number(END)}).contains(&pc) {{\n",
            "        cpu.begin(pc)?;\n        pc = match pc {\n"]
    for pc in range(START, END, 2):
        word = opcode(source, pc)
        action, target = decode(pc, word)
        block = block_transfer(word)
        text.append(f"            {number(pc)} => {{\n")
        if target is not None or action.startswith("cpu.write_pc("):
            text.append(f"                {action}\n")
        elif block or single_transfer(pc, word) or timed_register_alu(word):
            next_pc = "cpu.reg(15)" if block and block.jumps else number(pc + 2)
            text.append(f"                let cycles = {action};\n")
            text.append(f"                let next = {next_pc};\n")
            text.append("                cpu.advance(next, cycles)?;\n")
            text.append("                next\n")
        else:
            if action.startswith("cpu.call("):
                text.append(f"                if !{action} {{ return None; }}\n")
            elif action.startswith(LINEAR_OPS):
                text.append(f"                {action};\n")
                text.append("                cpu.advance(pc + 2, cpu.fetch_wait(pc, true))?;\n")
            else:
                raise ValueError(f"Missing timing policy at {number(pc)}")
            text.append(f"                {number(pc + 2)}\n")
        text.append("            }\n")
    text.append("            _ => return None,\n        };\n    }\n    Some(pc)\n}\n")
    # Keep the generated function bodies small for rustc while avoiding a runtime opcode decoder.
    pages = {}
    for pc, instruction in sorted(observed.items()):
        pages.setdefault(pc >> 8, []).append((pc, instruction))
    branch_pages = {pc >> 8 for pc, ins in observed.items() if isinstance(ins, DirectBranch)}
    text.append("fn run_observed_instruction(cpu: &mut Cpu, pc: u32, next: u32, trace_branch: bool) -> Option<u32> {\n"
                "    match pc >> 8 {\n")
    for page in pages:
        trace_arg = ", trace_branch" if page in branch_pages else ""
        text.append(f"        0x{page:x} => thumb_{page:x}(cpu, pc, next{trace_arg}),\n")
    text.append("        _ => None,\n    }\n}\n")
    no_fallthrough = (BranchExchange, HighRegister, SoftwareInterrupt)
    control_types = (DirectBranch, *no_fallthrough)
    for page, instructions in pages.items():
        trace_arg = ", trace_branch: bool" if page in branch_pages else ""
        control_only = all(isinstance(ins, control_types)
                           or isinstance(ins, LinkHalf) and ins.suffix
                           for _, ins in instructions)
        next_arg = "_next" if all(isinstance(ins, no_fallthrough) for _, ins in instructions) else "next"
        text.append(f"fn thumb_{page:x}(cpu: &mut Cpu, pc: u32, {next_arg}: u32{trace_arg}) -> Option<u32> {{\n"
                    + ("    match pc {\n" if control_only else "    let cycles = match pc {\n"))
        return_expr = "" if control_only else "return "
        for pc, instruction in instructions:
            if isinstance(instruction, DirectBranch):
                text.append(f"        {number(pc)} => {return_expr}cpu.finish_branch("
                            f"pc, {number(instruction.target)}, {instruction.condition}, next, trace_branch),\n")
            elif isinstance(instruction, BranchExchange):
                text.append(f"        {number(pc)} => {return_expr}cpu.finish_exchange(pc, {instruction.source}),\n")
            elif isinstance(instruction, HighRegister):
                text.append(f"        {number(pc)} => {return_expr}cpu.finish_pc_write(pc, {instruction.value(pc)}),\n")
            elif isinstance(instruction, SoftwareInterrupt):
                text.append(f"        {number(pc)} => {return_expr}Some(cpu.prepare_swi(pc, {instruction.immediate})),\n")
            elif isinstance(instruction, LinkHalf):
                if instruction.suffix:
                    text.append(f"        {number(pc)} => {return_expr}cpu.finish_call(pc, {instruction.value}, next),\n")
                else:
                    text.append(f"        {number(pc)} => {{ cpu.set_reg(14, {number(instruction.value)});"
                                " cpu.fetch_wait(pc, true) },\n")
            elif isinstance(instruction, TimedAlu):
                text.append(f"        {number(pc)} => {instruction.action()},\n")
            elif isinstance(instruction.transfer, BlockTransfer) and instruction.transfer.jumps:
                text.append(f"        {number(pc)} => {{\n"
                            f"            let cycles = {instruction.action};\n"
                            "            return cpu.finish_linear(cpu.reg(15), cycles).map(|()| 0);\n        }\n")
            elif instruction.transfer:
                text.append(f"        {number(pc)} => {instruction.action},\n")
            else:
                text.append(f"        {number(pc)} => {{ {instruction.action}; cpu.fetch_wait(pc, true) }},\n")
        if control_only:
            text.append("        _ => None,\n    }\n}\n")
        else:
            text.append("        _ => return None,\n    };\n    cpu.finish_linear(next, cycles).map(|()| 0)\n}\n")
    output.write_text("".join(text), encoding="utf-8", newline="\n")
