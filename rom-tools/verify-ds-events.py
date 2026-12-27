# SPDX-License-Identifier: MPL-2.0
"""Compare five DS event slots in patched io.cpp against the linked Rust object."""
import argparse
from pathlib import Path
import subprocess


def fixture(source):
    def section(marker, end):
        start = source.index("#ifdef BOKSOL_DS_RUST_CLOCK\n// Rust " + marker)
        return source[start:source.index(end, start)]

    body = r"""
uint64_t g_auxspi_deadline, g_spi_deadline, g_card_deadline, g_div_deadline, g_sqrt_deadline;
bool g_div_native_owned, g_sqrt_native_owned, g_card_end_event;
uint16_t g_auxspicnt, g_spicnt;
uint32_t g_romctrl, g_card_transfer_pos, g_card_data_mode;
int g_card_irq_cpu;
uint8_t g_card_command[8]{};
CardCommandMode g_card_mode = CardCommandMode::Normal;
unsigned mutation;
uint64_t now;

State snapshot() {
    return {g_auxspi_deadline, g_spi_deadline, g_card_deadline, g_div_deadline, g_sqrt_deadline,
            g_div_native_owned, g_sqrt_native_owned, g_auxspicnt, g_spicnt, g_romctrl};
}
std::vector<Event> events;
void observe(unsigned kind, uint32_t cpu = 0, uint32_t value = 0) {
    events.push_back({kind, cpu, value, snapshot()});
}
void nds_raise_irq(int cpu, uint32_t bits) {
    observe(IRQ, cpu, bits);
    // A callback may make a later slot due, or cancel it before its turn.
    if (bits == 0x00800000u && (mutation & 1)) g_card_deadline = now;
    if (bits == 0x00800000u && (mutation & 2)) g_card_deadline = UINT64_MAX;
}
void nds_dma_trigger(int cpu, uint32_t mode) {
    observe(DMA, cpu, mode);
    if (mutation & 4) {
        // Same and earlier slots must wait until the next poll.
        g_card_deadline = now;
        g_auxspi_deadline = now;
        g_auxspicnt |= 0x80;
        g_div_deadline = now;
        g_sqrt_deadline = UINT64_MAX;
    }
}
void finish_div() {
    observe(DIV);
    g_div_native_owned = false;
    if (mutation & 8) g_sqrt_deadline = now;
    if (mutation & 16) g_sqrt_native_owned = !g_sqrt_native_owned;
}
void finish_sqrt() {
    observe(SQRT);
    g_sqrt_native_owned = false;
}
uint32_t card_response_word(uint32_t pos) {
    return pos ^ 0x1a2b3c4du;
}
void card_trace_push(uint8_t kind, int owner, const uint8_t* cmd, uint32_t ctrl,
                     uint32_t aux, uint32_t word, uint32_t before, uint32_t after,
                     uint32_t data_before, uint32_t data_after, bool start) {
    if (cmd != g_card_command || ctrl != g_romctrl || aux != g_auxspicnt || start ||
        before != uint32_t(g_card_mode) || after != before ||
        data_before != g_card_data_mode || data_after != data_before) std::abort();
    observe(kind, owner, word);
}
""" + section("math event entry", "uint32_t math_reg_read32(") + section(
        "system deadlines", "uint64_t nds_next_timer_overflow_time()"
    ) + section("system callbacks", "void nds_note_insn_retired(") + r"""
void load(const Slots& slots, uint32_t flags) {
    g_auxspi_deadline = slots[0];
    g_spi_deadline = slots[1];
    g_card_deadline = slots[2];
    g_div_deadline = slots[3];
    g_sqrt_deadline = slots[4];
    g_auxspicnt = uint16_t(flags >> 16);
    g_spicnt = uint16_t(flags);
    g_romctrl = flags;
    g_card_irq_cpu = flags & 1;
    g_card_end_event = (flags & 2) != 0;
    g_div_native_owned = (flags & 4) != 0;
    g_sqrt_native_owned = (flags & 8) != 0;
    g_card_transfer_pos = flags & 0xfffc;
    g_card_data_mode = (flags >> 12) & 3;
}
void step(uint64_t timestamp, unsigned mode, unsigned changes) {
    now = timestamp;
    mutation = changes;
    events.clear();
    if (mode == 0) nds_run_system_events(now);
    else finish_math_at(now, mode == 2);
}
"""
    return r"""
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <vector>

enum : unsigned { NDS_EMU_SYSEV, IRQ, NDS_CARD_TRACE_DATA_READY, NDS_CARD_TRACE_COMPLETE, DMA, DIV, SQRT };
struct NdsEmuScope { explicit NdsEmuScope(unsigned) {} };
enum class CardCommandMode : uint8_t { Raw, Key1, Normal };
using Slots = std::array<uint64_t, 5>;
using State = std::array<uint64_t, 10>;
struct Event {
    unsigned kind, cpu, value;
    State state;
    bool operator==(const Event& other) const {
        return kind == other.kind && cpu == other.cpu && value == other.value && state == other.state;
    }
};
#undef BOKSOL_DS_RUST_CLOCK
namespace original {
""" + body + r"""
}
#define BOKSOL_DS_RUST_CLOCK 1
namespace candidate {
""" + body + r"""
}
int main() {
    unsigned count = 0;
    auto load = [](Slots slots, uint32_t flags) {
        original::load(slots, flags);
        candidate::load(slots, flags);
    };
    auto step = [&](uint64_t now, unsigned mode = 0, unsigned mutation = 0) {
        ++count;
        auto fail = [&](const char* what) {
            std::fprintf(stderr, "Event mismatch step %u time %llu mode %u mutation %u: %s\n",
                         count, static_cast<unsigned long long>(now), mode, mutation, what);
            std::exit(1);
        };
        if (original::nds_next_system_event_time() != candidate::nds_next_system_event_time())
            fail("next deadline before");
        original::step(now, mode, mutation);
        candidate::step(now, mode, mutation);
        if (original::events != candidate::events) fail("callback order, arguments or state");
        if (original::snapshot() != candidate::snapshot()) fail("final state");
        if (original::nds_next_system_event_time() != candidate::nds_next_system_event_time())
            fail("next deadline after");
    };
    constexpr uint64_t never = UINT64_MAX;
    for (uint32_t flags = 0; flags < 16; ++flags) {
        auto busy = flags | 0xc0804080u;
        load({5,4,3,2,1}, busy); // fixed device priority even when deadlines are reversed
        step(5);
        load({7,7,7,7,7}, busy);
        step(6);
        step(7);
        step(8);
        load({never,never,never,2,1}, busy);
        step(2, 2); // native-owned only
        step(2, 1); // explicit register access
        load({never,never,never,2,2}, busy);
        step(2, 2, 16); // re-read lazy ownership after a callback
        load({never,6,never,never,6}, busy);
        step(6, 0, 5); // SPI schedules card, DMA re-arms itself and changes math deadlines
        step(6);
        load({never,6,6,6,never}, busy);
        step(6, 0, 10); // cancel card, DIV schedules SQRT
        load({never,never,never,never,never}, busy);
        step(never - 1);
        step(never); // retain exact reference comparison at the sentinel
    }
    std::mt19937_64 rng(0x414c4b4a);
    while (count < 1000000) {
        const uint64_t now = rng();
        Slots slots{};
        for (auto& slot : slots) {
            uint64_t pick = rng() & 7;
            slot = pick == 0 ? never : pick == 1 ? rng() : now + pick - 5;
        }
        load(slots, uint32_t(rng()));
        const unsigned mode = unsigned(rng() % 3);
        const unsigned changes = unsigned(rng() & 31);
        step(now, mode, changes);
    }
    std::puts("1000000 system event polls matched (deadlines, controls, callbacks, rescheduling)");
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
    (work / "events.cpp").write_text(code, encoding="utf-8")
    subprocess.run(["cl.exe", "/std:c++17", "/O2", "/EHsc", "/utf-8", "/nologo",
                    "events.cpp", obj], cwd=work, check=True)
    subprocess.run([work / "events.exe"], cwd=work, check=True)


if __name__ == "__main__":
    main()
