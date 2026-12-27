# SPDX-License-Identifier: MPL-2.0
"""Compare both timer branches of a trusted patched io.cpp using MSVC x64."""
import argparse
from pathlib import Path
import subprocess


def fixture(source):
    def section(start, end):
        if source.count(start) != 1:
            raise ValueError(f"Expected exactly one timer section starting at {start}")
        i = source.index(start)
        return source[i:source.index(end, i)]

    bank = section("struct Timer {", "const uint32_t kPrescaler")
    start = source.index("const uint32_t kPrescaler")
    bank += source[start:source.index(";", start) + 1]
    deadlines = section("uint64_t nds_next_timer_overflow_time() {", "void nds_timer_debug_state")
    tick = section("void nds_tick_timers(int cpu,", "uint32_t nds_io_read(")
    if "boksol_ds_timer_step(" not in tick or "boksol_ds_timer_deadline(" not in deadlines:
        raise ValueError("Apply the Rust timer patch first")
    # Both versions get the same shim. Record IRQ order and overflow counts
    # without invoking the rest of the host or reading cartridge data.
    body = bank + r"""
struct { uint64_t timer_ovf; } g_counts{};
unsigned irq[4], n;
void nds_raise_irq(int cpu, unsigned mask) { irq[n++] = cpu * 256 + mask; }
void brk_check() {}
uint64_t nds_next_timer_overflow_time_for_cpu(int);
""" + deadlines + tick
    return r"""
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <random>
struct NdsEmuScope { explicit NdsEmuScope(int) {} };
constexpr int NDS_EMU_TIMERS_ARM9 = 0, NDS_EMU_TIMERS_ARM7 = 1;
#undef BOKSOL_DS_RUST_CLOCK
namespace reference {
""" + body + r"""
}
#define BOKSOL_DS_RUST_CLOCK 1
namespace candidate {
""" + body + r"""
}
int main() {
    std::mt19937_64 random(12345);
    for (int i = 0; i < 1000000; ++i) {
        int cpu = i & 1;
        uint64_t now = random() >> 16;
        for (int c = 0; c < 2; ++c) {
            reference::g_timer_last[c] = candidate::g_timer_last[c] = now;
            for (int t = 0; t < 4; ++t) {
                auto& a = reference::g_timer[c][t];
                a.reload = uint16_t(random());
                a.counter = uint16_t(random());
                a.ctrl = uint16_t(random() & 0xc7);
                a.accum = random() % 1024;
                if (i % 3 == 0) {
                    a.ctrl = uint16_t(0xc0 | (t == 0 ? i % 4 : 4));
                    a.reload = uint16_t(65535 - i % 7);
                }
                std::memcpy(&candidate::g_timer[c][t], &a, sizeof(a));
            }
        }
        reference::n = candidate::n = 0;
        uint64_t stamp = ((now + (random() & 0xffffff)) << (1 - cpu)) + (i % 2 == 0);
        reference::nds_tick_timers(cpu, stamp);
        candidate::nds_tick_timers(cpu, stamp);
        if (reference::n != candidate::n ||
            std::memcmp(reference::irq, candidate::irq, reference::n * sizeof(unsigned)) ||
            reference::g_counts.timer_ovf != candidate::g_counts.timer_ovf ||
            std::memcmp(reference::g_timer, candidate::g_timer, sizeof(reference::g_timer)) ||
            reference::nds_next_timer_overflow_time() != candidate::nds_next_timer_overflow_time() ||
            reference::nds_next_timer_overflow_time_for_cpu(cpu) !=
                candidate::nds_next_timer_overflow_time_for_cpu(cpu)) {
            std::printf("Mismatch at sample %d, CPU %d\n", i, cpu);
            return 1;
        }
    }
    std::puts("1000000 C++ vs Rust timer banks matched");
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
    (work / "timers.cpp").write_text(code, encoding="utf8")
    subprocess.run(["cl.exe", "/std:c++17", "/O2", "/EHsc", "/utf-8", "/nologo",
                    "timers.cpp", obj], cwd=work, check=True)
    subprocess.run([work / "timers.exe"], cwd=work, check=True)


if __name__ == "__main__":
    main()
