// SPDX-License-Identifier: MPL-2.0

#include "gba_ppu.h"
#include "runtime.h"
#include "runtime_bus_bridge.h"
#include "sha1.h"

#include <cstdio>
#include <cstdlib>
#include <exception>
#include <functional>
#include <stdexcept>

void runtime_set_vblank_input_hook(std::function<void()> hook);

int main(int argc, char** argv) {
    try {
        if (std::getenv("BOKSOL_GBA_TRACE_VBLANK")) {
            runtime_set_vblank_input_hook([] {
                const auto* ppu = gbarecomp::active_ppu();
                if (!ppu || !ppu->has_latched_framebuffer())
                    throw std::runtime_error("VBlank framebuffer unavailable");
                const auto digest = gba::sha1(ppu->latched_framebuffer(), ppu->render_bytes()).hex();
                std::fprintf(stderr, "boksol_vblank %llu %s\n", g_runtime_vblank_starts, digest.c_str());
            });
        }
        gbarecomp::RunOptions options;
        options.config_dir = ".";
        options.builtin_rom_sha1 = BOKSOL_GBA_ROM_SHA1;
        options.has_solar_sensor = true;
        return gbarecomp::run_game(argc, argv, options);
    } catch (const std::exception& error) {
        std::fprintf(stderr, "[boksol_gba_probe] %s\n", error.what());
        return 1;
    }
}
