# SPDX-License-Identifier: MPL-2.0
"""Differential interrupt checks for trusted patched io.cpp and the Rust clock object."""
import argparse
from pathlib import Path
import subprocess


def fixture(source):
    def section(start, end):
        i = source.index(start)
        return source[i:source.index(end, i)]

    registers = section("uint32_t g_ime[2]", "uint16_t g_exmemcnt[2]")
    writes = section("#ifdef BOKSOL_DS_RUST_CLOCK\nstatic void boksol_irq_update", "void nds_dump_irq()")
    pending = section("uint32_t nds_irq_pending(int cpu)", "bool nds_cpu_halted")
    wake = section("bool nds_halt_wake_pending(int cpu)", "void nds_cpu_wake")
    mmio = section("#ifdef BOKSOL_DS_RUST_CLOCK\n        case 0x04000208:", "        case 0x04000204:")
    body = r"""
uint32_t g_nds_irq_pending_cache[2]{};
unsigned invalidations = 0, fifo_checks = 0;
bool high = false;
void runtime_clear_fast_limit() { ++invalidations; }
void nds_gpu3d_check_fifo_irq();
""" + registers + writes + pending + wake + r"""
void nds_gpu3d_check_fifo_irq() {
    ++fifo_checks;
    if (high) nds_raise_irq(0, 1u << 21);
}
void change(int cpu, uint32_t addr, uint32_t value) {
    switch (addr) {
        case 0: nds_raise_irq(cpu, value); return;
        case 1: nds_clear_irq(cpu, value); return;
""" + mmio + r"""
    }
}
"""
    return r"""
#include <cstdint>
#include <cstdio>
#include <random>
#undef BOKSOL_DS_RUST_CLOCK
namespace reference {
""" + body + r"""
}
#define BOKSOL_DS_RUST_CLOCK 1
namespace candidate {
""" + body + r"""
}
int main() {
    std::mt19937 rng(391);
    const uint32_t ops[]{0, 1, 0x04000208, 0x04000210, 0x04000214, 0x04000216};
    for (int i = 0; i < 1000000; ++i) {
        unsigned cpu = rng() & 1, op = ops[rng() % 6], value = rng();
        reference::high = candidate::high = (rng() & 1) != 0;
        reference::change(cpu, op, value);
        candidate::change(cpu, op, value);
        for (int c = 0; c < 2; ++c) {
            if (reference::g_ime[c] != candidate::g_ime[c] ||
                reference::g_ie[c] != candidate::g_ie[c] ||
                reference::g_if[c] != candidate::g_if[c] ||
                reference::nds_irq_pending(c) != candidate::nds_irq_pending(c) ||
                reference::nds_halt_wake_pending(c) != candidate::nds_halt_wake_pending(c) ||
                reference::g_nds_irq_pending_cache[c] != candidate::g_nds_irq_pending_cache[c] ||
                reference::invalidations != candidate::invalidations ||
                reference::fifo_checks != candidate::fifo_checks) {
                std::printf("IRQ mismatch at step %d, CPU %d, operation %08x\n", i, c, op);
                return 1;
            }
        }
    }
    std::puts("1000000 C++ vs Rust interrupt transitions matched");
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("io_cpp", "clock_object", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    code = fixture(args.io_cpp.read_text("utf-8-sig"))
    obj = args.clock_object.resolve(strict=True)
    work = args.output.resolve()
    work.mkdir()
    (work / "irq.cpp").write_text(code, encoding="utf8")
    subprocess.run(["cl.exe", "/std:c++17", "/O2", "/EHsc", "/utf-8", "/nologo",
                    "irq.cpp", obj], cwd=work, check=True)
    subprocess.run([work / "irq.exe"], cwd=work, check=True)


if __name__ == "__main__":
    main()
