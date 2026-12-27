# SPDX-License-Identifier: MPL-2.0
"""Compare both IPC paths in trusted patched io.cpp using the linked Rust object."""
import argparse
from pathlib import Path
import subprocess


def fixture(source):
    start = source.index("uint32_t g_fifo[2][16]")
    trace = source.index("static void fifo_trace_send(", start)
    branch = source.index("#ifdef BOKSOL_DS_RUST_CLOCK", trace)
    end = source.index("// DMA0..3", branch)
    body = source[start:trace] + r"""
Event events[2]{};
unsigned used = 0;
void log_event(unsigned op, int cpu, uint32_t value) {
    if (used >= 2) std::abort();
    events[used++] = {op, unsigned(cpu), value, unsigned(g_fifo_cnt[0]), unsigned(g_fifo_cnt[1]),
                      unsigned(g_fifo_head[0]), unsigned(g_fifo_head[1]), g_fifocnt[0], g_fifocnt[1],
                      g_fifo_lastrx[0], g_fifo_lastrx[1]};
}
void fifo_trace_send(int c, uint32_t value) { log_event(0, c, value); }
void nds_raise_irq(int c, uint32_t bits) { log_event(1, c, bits); }
""" + source[branch:end] + r"""
uint32_t step(int cpu, unsigned op, uint32_t v) {
    used = 0;
    switch (op) {
        case 0: fifo_send(cpu, v); break;
        case 1: return fifo_recv(cpu);
        case 2: return fifocnt_read(cpu);
        case 3: fifocnt_write(cpu, uint16_t(v)); break;
    }
    return 0;
}
"""
    return r"""
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
struct Event { uint32_t fields[11]; };
#undef BOKSOL_DS_RUST_CLOCK
namespace original {
""" + body + r"""
}
#define BOKSOL_DS_RUST_CLOCK
namespace candidate {
""" + body + r"""
}
#define SAME(x) (std::memcmp(original::x, candidate::x, sizeof(original::x)) == 0)
int main() {
    unsigned i = 0;
    auto step = [&](int cpu, unsigned op, uint32_t value = 0) {
        ++i;
        auto expected = original::step(cpu, op, value);
        auto actual = candidate::step(cpu, op, value);
        if (expected != actual || !SAME(g_fifo) || !SAME(g_fifo_cnt) || !SAME(g_fifo_head)
            || !SAME(g_fifocnt) || !SAME(g_fifo_lastrx) || original::used != candidate::used
            || !SAME(events) || original::fifocnt_read(0) != candidate::fifocnt_read(0)
            || original::fifocnt_read(1) != candidate::fifocnt_read(1)) {
            std::fprintf(stderr, "IPC mismatch step %u cpu %d op %u value %08x\n", i, cpu, op, value);
            std::exit(1);
        }
    };
    for (int cpu : {0, 1}) {
        const int peer = cpu ^ 1;
        step(cpu, 3, 0x4008);
        step(peer, 3, 0x4008);
        step(cpu, 0, 1); // disabled
        step(cpu, 3, 0x8000);
        step(cpu, 0, 2);
        step(peer, 3, 0x840c); // simultaneous send-empty and receive-ready
        step(peer, 3, 0x8404); // repeated enable
        for (unsigned j = 0; j < 16; ++j) step(cpu, 0, j); // last overflows
        step(cpu, 3, 0xc004);
        for (unsigned j = 0; j < 33; ++j) {
            step(peer, 1);
            step(cpu, 0, 100 + j);
        }
        for (unsigned j = 0; j < 17; ++j) step(peer, 1); // last underflows
    }
    std::mt19937 rng(0x414c4b4a);
    while (i < 1000000) {
        unsigned pick = rng();
        step(pick & 1, (pick >> 1) & 3, rng());
    }
    std::puts("1000000 IPC operations matched (rings, controls, last reads, trace and IRQ order)");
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
    (work / "ipc.cpp").write_text(code, encoding="utf8")
    subprocess.run(["cl.exe", "/std:c++17", "/O2", "/EHsc", "/utf-8", "/nologo",
                    "ipc.cpp", obj], cwd=work, check=True)
    subprocess.run([work / "ipc.exe"], cwd=work, check=True)


if __name__ == "__main__":
    main()
