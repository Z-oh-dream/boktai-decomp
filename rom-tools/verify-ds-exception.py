# SPDX-License-Identifier: MPL-2.0
"""Compare the patched ARM exception paths using MSVC x64 and a trusted runner source."""
import argparse
from pathlib import Path
import subprocess


def fixture(source):
    start = source.index("#ifdef BOKSOL_DS_RUST_CLOCK\n#include <cstddef>")
    end = source.index("// ── Fallback / lifecycle", start)
    body = source[start:end]
    if body.count("boksol_ds_enter(") != 3:
        raise ValueError("Expected IRQ and SWI calls in patched runtime_arm.cpp")
    # Give the reference functions C++ linkage to keep both paths in one executable.
    reference = body.replace('extern "C" ', '')
    return r"""
#include <cstddef>
#include <cstdio>
#include <cstring>
#include <random>
#include "runtime_arm_types.h"
constexpr unsigned NDS_ARM9 = 0, NDS_DISPATCH_CLASS_EXCEPTION = 1;
unsigned g_nds_active;
struct { uint32_t exc_base; } g_ctx[2];
struct { unsigned exception_dispatch; } g_nds_dispatch_stats[2];
void runtime_trace_event(unsigned, unsigned, unsigned, unsigned, unsigned) {}
void nds_note_irq_accept(unsigned, unsigned) {}
void nds_dispatch_tag(unsigned) {}
uint32_t arm9_refill_cycles(uint32_t) { return 6; }
uint32_t arm7_refill_cycles(uint32_t) { return 3; }
struct Host {
    ArmCpuState cpu;
    uint32_t deferred, elapsed, target;
};
#define g_cpu state.cpu
#define g_deferred_cycles state.deferred
#define runtime_tick(n) (state.elapsed += (n))
#define runtime_dispatch(pc) (state.target = (pc))
#undef BOKSOL_DS_RUST_CLOCK
namespace ref {
Host state{};
""" + reference + r"""
}
#define BOKSOL_DS_RUST_CLOCK 1
namespace dut {
Host state{};
""" + body + r"""
}
#define BOTH(call) do { ref::call; dut::call; } while (0)
int main() {
    std::mt19937 rand(40);
    for (int i = 0; i < 1000000; ++i) {
        if (!(i % 16)) {
            uint32_t words[45];
            for (auto& w : words) w = rand();
            std::memcpy(&ref::state.cpu, words, sizeof(words));
            ref::state.deferred = (i & 16) ? rand() : 0;
            dut::state = ref::state;
        }
        g_nds_active = rand() & 1;
        g_ctx[g_nds_active].exc_base = g_nds_active ? 0 : 0xffff0000;
        unsigned v = rand(), reg = rand(), op = rand() % 7;
        switch (op) {
            case 0: BOTH(runtime_irq(v)); break;
            case 1: BOTH(runtime_swi(v)); break;
            case 2: BOTH(runtime_exception_return(v)); break;
            case 3: BOTH(runtime_restore_cpsr_from_spsr()); break;
            case 4: BOTH(runtime_write_user_reg(reg, v)); break;
            case 5: BOTH(runtime_msr_cpsr(v, reg)); break;
            case 6: BOTH(runtime_msr_spsr(v, reg)); break;
        }
        if (std::memcmp(&ref::state, &dut::state, sizeof(Host)) ||
            ref::runtime_mrs_spsr() != dut::runtime_mrs_spsr() ||
            ref::runtime_read_user_reg(reg) != dut::runtime_read_user_reg(reg)) {
            std::printf("Exception mismatch at step %d, operation %u\n", i, op);
            return 1;
        }
    }
    std::puts("1000000 exception and bank operations matched");
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("runner", "clock_object", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    src = args.runner.resolve(strict=True)
    code = fixture((src / "src/runtime_arm.cpp").read_text("utf-8-sig"))
    obj = args.clock_object.resolve(strict=True)
    work = args.output.resolve()
    work.mkdir()
    (work / "exceptions.cpp").write_text(code, encoding="utf8")
    include = src.parent / "external/arm-recomp-core/common"
    subprocess.run(["cl.exe", "/std:c++17", "/O2", "/EHsc", "/utf-8", "/nologo",
                    f"/I{include}", "exceptions.cpp", obj], cwd=work, check=True)
    subprocess.run([work / "exceptions.exe"], cwd=work, check=True)


if __name__ == "__main__":
    main()
