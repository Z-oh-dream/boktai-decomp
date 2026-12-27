# SPDX-License-Identifier: MPL-2.0
"""Compare DS DMA timing against the original branch in trusted patched io.cpp."""
import argparse
from pathlib import Path
import subprocess


def fixture(source):
    start = source.index("struct DmaChannel {")
    channel = source[start:source.index("DmaChannel g_dma[", start)]
    bridge = source.index("struct BoksolDmaUnit {")
    begin = source.rindex("#ifdef BOKSOL_DS_RUST_CLOCK", start, bridge)
    end = source.index("bool dma_any_running(", bridge)
    body = source[begin:end]
    if "enum class DmaRegion" not in body or "boksol_ds_dma_unit_cycles(" not in body:
        raise ValueError("Missing DMA timing comparison branch")
    return r"""
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <random>
uint16_t g_exmemcnt[2], g_powercontrol7, g_wifiwaitcnt;
""" + channel + r"""
#undef BOKSOL_DS_RUST_CLOCK
namespace original {
""" + body + r"""
}
#define BOKSOL_DS_RUST_CLOCK
namespace candidate {
""" + body + r"""
}

int main() {
    unsigned tests = 0;
    auto compare = [&](int cpu, unsigned width, unsigned src, unsigned dst,
                       int src_inc, int dst_inc, unsigned index, bool first) {
        ++tests;
        DmaChannel ref{};
        ref.cur_src = src;
        ref.cur_dst = dst;
        ref.src_inc = src_inc;
        ref.dst_inc = dst_inc;
        ref.burst_index = uint16_t(index);
        ref.burst_start = first;
        DmaChannel test = ref;
        auto expected = original::dma_unit_cycles(cpu, ref, width);
        auto actual = candidate::dma_unit_cycles(cpu, test, width);
        if (actual != expected || ref.burst_index != test.burst_index ||
            ref.burst_index != uint16_t(index + 1)) {
            std::fprintf(stderr,
                "DMA mismatch #%u cpu=%d width=%u src=%08x/%d dst=%08x/%d index=%u first=%d "
                "power=%04x wifi=%04x exmem=%04x/%04x expected=%u/%u actual=%u/%u\n",
                tests, cpu, width, src, src_inc, dst, dst_inc, index, int(first),
                unsigned(g_powercontrol7), unsigned(g_wifiwaitcnt), unsigned(g_exmemcnt[0]),
                unsigned(g_exmemcnt[1]), expected, unsigned(ref.burst_index), actual,
                unsigned(test.burst_index));
            std::exit(1);
        }
    };
    // Exercise every 16-bit burst position in each direction, including rollover.
    g_powercontrol7 = 2;
    g_wifiwaitcnt = 4;
    g_exmemcnt[0] = 0x80;
    g_exmemcnt[1] = 0x10;
    for (unsigned other : {0x03000000u, 0x06000000u, 0x04800000u, 0x04808000u, 0x08000000u}) {
        for (unsigned width : {2u, 4u}) {
            for (unsigned i = 0; i < 65536; ++i) {
                compare(1, width, 0x02000000, other, 1, 0, i, i == 0);
                compare(1, width, other, 0x02000000, 0, 1, i, i == 0);
            }
        }
    }
    // Vary every implemented Wi-Fi wait field on both sides of each window.
    for (int cpu : {0, 1}) for (unsigned power : {0u, 2u}) {
        g_powercontrol7 = uint16_t(power);
        for (unsigned wait = 0; wait < 64; ++wait) {
            g_wifiwaitcnt = uint16_t(wait);
            for (unsigned addr : {0x047ffffcu, 0x04800000u, 0x04807ffcu,
                                  0x04808000u, 0x0480fffcu, 0x04810000u})
                for (unsigned width : {2u, 4u}) for (bool first : {false, true}) {
                    compare(cpu, width, addr, 0x04000000, 1, 1, 0, first);
                    compare(cpu, width, 0x04000000, addr, 1, 1, 0, first);
                }
        }
    }
    std::mt19937 rng(0x444d4134);
    auto address = [&]() {
        unsigned bits = rng();
        switch (bits & 7) {
            case 0: return 0x04800000u | (rng() & 0xffffu);
            case 1: return 0x02000000u | (rng() & 0xffffu);
            case 2: return 0x0200001cu | (rng() & 2u);
            case 3: return rng();
            default: return (rng() % 12u) * 0x01000000u + (bits >> 8);
        }
    };
    for (unsigned i = 0; i < 1000000; ++i) {
        g_powercontrol7 = uint16_t(rng());
        g_wifiwaitcnt = uint16_t(rng());
        g_exmemcnt[0] = uint16_t(rng());
        g_exmemcnt[1] = uint16_t(rng());
        unsigned src = address();
        unsigned dst = address();
        unsigned flags = rng();
        compare(flags & 1u, flags & 2u ? 4u : 2u, src, dst, int(flags >> 3) % 3 - 1,
                int(flags >> 15) % 3 - 1, flags >> 16, (flags & 4) != 0);
    }
    std::printf("%u DMA timings and burst counters matched\n", tests);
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
    (work / "dma.cpp").write_text(code, encoding="utf8")
    subprocess.run(["cl.exe", "/std:c++17", "/O2", "/EHsc", "/utf-8", "/nologo",
                    "dma.cpp", obj], cwd=work, check=True)
    subprocess.run([work / "dma.exe"], cwd=work, check=True)


if __name__ == "__main__":
    main()
