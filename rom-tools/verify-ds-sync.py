# SPDX-License-Identifier: MPL-2.0
"""Check both IPCSYNC paths from trusted patched io.cpp, including bus widths."""
import argparse
from pathlib import Path
import subprocess


def fixture(source):
    def section(start, end):
        i = source.index(start)
        return source[i:source.index(end, i)]

    sync = section("#ifdef BOKSOL_DS_RUST_CLOCK\n// Rust IPCSYNC", "// Width-mask helpers")
    read = section("        case 0x04000180: case 0x04000181:", "        case 0x04000208:")
    write = section("        case 0x04000180:\n", "#ifdef BOKSOL_DS_RUST_CLOCK")
    body = r"""
uint16_t g_ipcsync_out[2]{};
struct { unsigned ipcsync_w; } g_counts{};
Trace trace{};
uint32_t view() {
    return g_ipcsync_out[0] | (uint32_t(g_ipcsync_out[1]) << 16);
}
void brk_check() {
    trace.before = view();
    trace.ordinal = g_counts.ipcsync_w;
}
void nds_raise_irq(int cpu, uint32_t bits) {
    ++trace.pulses;
    trace.cpu = cpu;
    trace.bits = bits;
    trace.after = view();
}
""" + sync + r"""
uint32_t load(int cpu, uint32_t addr, uint32_t width) {
    const uint32_t m = width == 1 ? 255u : width == 2 ? 65535u : UINT32_MAX;
    switch (addr) {
""" + read + r"""
    }
    std::abort();
}
void store(int cpu, uint32_t addr, uint32_t width, uint32_t value) {
    switch (addr) {
""" + write + r"""
    }
    std::abort();
}
"""
    return r"""
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
struct Trace { uint32_t before, ordinal, pulses, cpu, bits, after; };
#undef BOKSOL_DS_RUST_CLOCK
namespace ref {
""" + body + r"""
}
#define BOKSOL_DS_RUST_CLOCK
namespace test {
""" + body + r"""
}
int main() {
    constexpr uint32_t reg = 0x04000180;
    unsigned n = 0;
    auto step = [&](int c, uint32_t addr, uint32_t width, uint32_t value) {
        ++n;
        ref::store(c, addr, width, value);
        test::store(c, addr, width, value);
        bool ok = ref::view() == test::view() && ref::g_counts.ipcsync_w == test::g_counts.ipcsync_w
            && std::memcmp(&ref::trace, &test::trace, sizeof(Trace)) == 0;
        for (int cpu : {0, 1}) {
            for (auto size : {1u, 2u, 4u})
                ok &= ref::load(cpu, reg, size) == test::load(cpu, reg, size);
            ok &= ref::load(cpu, reg+1, 1) == test::load(cpu, reg+1, 1);
        }
        if (!ok) {
            std::fprintf(stderr, "IPCSYNC mismatch step %u cpu %d addr %08x width %u value %08x\n",
                         n, c, addr, width, value);
            std::exit(1);
        }
    };
    for (int c : {0, 1}) {
        for (unsigned enable : {0u, 0x4000u}) {
            step(c ^ 1, reg, 2, enable | 0x0700);
            for (unsigned v = 0; v < 65536; ++v)
                step(c, reg, 2, v);
        }
    }
    std::mt19937 rng(0x414c4b4a);
    while (n < 1000000) {
        const unsigned pick = rng();
        step(pick & 1, reg + ((pick >> 1) & 1), 1u << ((pick >> 2) % 3), rng());
    }
    std::puts("1000000 IPCSYNC writes matched (readback, traces, interrupt destination and timing)");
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
    (work / "sync.cpp").write_text(code, encoding="utf8")
    subprocess.run(["cl.exe", "/std:c++17", "/O2", "/EHsc", "/utf-8", "/nologo",
                    "sync.cpp", obj], cwd=work, check=True)
    subprocess.run([work / "sync.exe"], cwd=work, check=True)


if __name__ == "__main__":
    main()
