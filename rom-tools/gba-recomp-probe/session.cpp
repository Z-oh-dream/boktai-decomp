// SPDX-License-Identifier: MPL-2.0

#include "session.h"

#include "gba-battle-state.h"
#include "gba_bios.h"
#include "gba-lobby-profile.h"
#include "multiplayer_session.h"
#include "runtime.h"
#include "sha1.h"

#include <algorithm>
#include <memory>
#include <mutex>
#include <string_view>
#include <vector>

struct BoksolGbaSession {
    gba::GbaBios bios;
    std::vector<uint8_t> rom;
    std::unique_ptr<gbarecomp::GbaMultiplayerSession> game;
    bool failed = false;
};

namespace {
// The guest CPU dispatch and active device bindings are process-global.
std::mutex runtime_lock;
constexpr size_t kMaxRomSize = 32 * 1024 * 1024;
constexpr size_t kBiosSize = 16 * 1024;
constexpr size_t kMaxCheckpointSize = 18 * 1024 * 1024;
constexpr size_t kPixels = gba::GbaPpu::kScreenWidth * gba::GbaPpu::kScreenHeight;
constexpr std::string_view kSramRom = "f7e6ae3c9503a1590effccf81ecc592499918d56";
constexpr std::string_view kRomSha1 = BOKSOL_GBA_ROM_SHA1;
constexpr bool kUsesSram = kSramRom == kRomSha1;
constexpr size_t kSaveSize = kUsesSram ? 32 * 1024 : 8 * 1024;
constexpr bool kBoktai2Layout = kUsesSram || kRomSha1 == "1a81843c3070decea4cbca20c4563541400b2437";
constexpr bool kBoktai3Layout = kRomSha1 == "46ff28e9c49f51bbc7fe7c157f2471467da16c5f" ||
    kRomSha1 == "2651c5e6875ac60abff734510d152166d211c87c";

bool valid_seat(const BoksolGbaSession* session, uint32_t seat) {
    return session && seat < session->game->machine_count();
}

using Game = gbarecomp::GbaMultiplayerSession;
using Buttons = std::array<uint16_t, 4>;
using namespace boksol::gba_battle;

template<class Start>
int run_lobby_start(BoksolGbaSession& session, Start start) {
    const auto checkpoint = session.game->save_state();
    int status = BOKSOL_GBA_START_TIMEOUT;
    try {
        if (start()) status = BOKSOL_GBA_OK;
    } catch (...) {
        status = BOKSOL_GBA_RUNTIME_ERROR;
    }
    if (status != BOKSOL_GBA_OK) {
        session.failed = true;
        if (!session.game->load_state(checkpoint, nullptr)) return BOKSOL_GBA_RUNTIME_ERROR;
        session.failed = false;
    }
    session.game->discard_audio_output();
    return status;
}

template<class Profile>
bool copy_profile(const BoksolGbaLobbyProfile& input, Profile& profile) {
    if (!input.bytes || input.size != profile.size()) return false;
    std::copy_n(input.bytes, input.size, profile.begin());
    return true;
}

int start_cable_battle(BoksolGbaSession& session, const BoksolGbaLobbyProfile* profiles,
                       uint32_t max_frames) {
    auto& game = *session.game;
    const auto count = static_cast<uint32_t>(game.machine_count());
    const auto* weapons = weapon_table(session.rom.data(), session.rom.size());
    if (!weapons) return BOKSOL_GBA_UNSUPPORTED_LAYOUT;
    std::array<CableLoadout, 4> loadouts;
    for (uint32_t seat = 0; seat < count; ++seat) {
        if (!copy_profile(profiles[seat], loadouts[seat]) || !valid_loadout(loadouts[seat], weapons))
            return BOKSOL_GBA_INVALID_ARGUMENT;
        auto& bus = game.machine(seat).bus;
        const auto* battle = boktai2_session(bus.ewram_ptr(), bus.iwram_ptr());
        if (!battle || battle[0x1c] != 4 || halfword(battle + 0x1a) != count ||
            !boktai2_stats(bus.ewram_ptr(), bus.iwram_ptr()))
            return BOKSOL_GBA_INVALID_STATE;
    }
    return run_lobby_start(session, [&] {
        const Buttons idle{};
        for (uint32_t frames = 0; ; ++frames) {
            bool playing = true;
            for (uint32_t seat = 0; seat < count; ++seat) {
                auto& bus = game.machine(seat).bus;
                auto* battle = boktai2_session(bus.ewram_ptr(), bus.iwram_ptr());
                if (!battle || halfword(battle + 0x1a) != count) return false;
                playing &= battle[0x1c] == 12;
                auto* stats = boktai2_stats(bus.ewram_ptr(), bus.iwram_ptr());
                apply_cable_loadout(battle, stats, loadouts[seat], weapons, seat == 0);
            }
            if (playing) return true;
            if (frames == max_frames) return false;
            game.run_frame({idle.data(), count});
        }
    });
}

int start_bike_race(BoksolGbaSession& session, const BoksolGbaLobbyProfile* profiles,
                    uint32_t max_frames) {
    auto& game = *session.game;
    std::array<RaceGarage, 2> garages;
    for (uint32_t seat = 0; seat < garages.size(); ++seat) {
        auto* ram = game.machine(seat).bus.ewram_ptr();
        const auto* race = boktai3_session(ram);
        if (!boktai3_link_race(race) || race[0x1c] != 4) return BOKSOL_GBA_INVALID_STATE;
        if (profiles[seat].size && (!copy_profile(profiles[seat], garages[seat]) ||
            !valid_garage(garages[seat], boktai3_profile(ram))))
            return BOKSOL_GBA_INVALID_ARGUMENT;
    }
    const int course = profiles[0].size ? garages[0][8] : -1;
    return run_lobby_start(session, [&] {
        for (uint32_t seat = 0; seat < garages.size(); ++seat)
            if (profiles[seat].size) apply_garage(garages[seat], boktai3_profile(game.machine(seat).bus.ewram_ptr()));
        auto* host_ram = game.machine(0).bus.ewram_ptr();
        auto phase_reached = [&](uint8_t phase, uint32_t menu_frames = 0) {
            for (uint32_t seat = 0; seat < garages.size(); ++seat) {
                const auto* race = boktai3_session(game.machine(seat).bus.ewram_ptr());
                if (!boktai3_link_race(race) || race[0x1c] != phase || word(race + 0x30) < menu_frames)
                    return false;
            }
            return true;
        };
        auto advance = [&](const std::array<uint16_t, 2>& buttons, uint32_t frames) {
            if (frames > max_frames) return false;
            max_frames -= frames;
            while (frames-- != 0) game.run_frame(buttons);
            return true;
        };
        auto wait_for = [&](auto reached) {
            while (!reached()) {
                if (!advance({}, 1)) return false;
            }
            return true;
        };
        // Wait for the original menu counters to pass the input-blocking fades.
        constexpr uint32_t course_input_frame = 117, garage_input_frame = 182;
        if (!wait_for([&] {
                auto* race = boktai3_session(host_ram);
                if (race_ready_for_setup(race) && race[0x1d] == 0) race[0x28] = 1;
                return race && race[0x1c] == 7 && word(race + 0x30) >= course_input_frame &&
                    select_race_course(host_ram, course);
            })) return false;
        // Confirm the host's course, then confirm both original bike menus.
        if (!advance({1, 0}, 8) || !wait_for([&] { return phase_reached(0x0b, garage_input_frame); }) ||
            !advance({8, 8}, 8) || !advance({}, 122) || !advance({1, 1}, 8))
            return false;
        return wait_for([&] { return phase_reached(0x11); });
    });
}
}

int boksol_gba_v1_open(const uint8_t* rom, size_t rom_size, const uint8_t* bios,
                       size_t bios_size, uint32_t seats, const BoksolGbaSaveImage* saves,
                       int64_t rtc_epoch, uint8_t sunlight, BoksolGbaSession** out) {
    if (!out) return BOKSOL_GBA_INVALID_ARGUMENT;
    *out = nullptr;
    if (!rom || rom_size < 0xb0 || rom_size > kMaxRomSize || !bios ||
        bios_size != kBiosSize || seats < 2 || seats > 4)
        return BOKSOL_GBA_INVALID_ARGUMENT;

    try {
        const std::string_view game_code(reinterpret_cast<const char*>(rom + 0xac), 4);
        if (game_code == "U33J" && seats != 2) return BOKSOL_GBA_INVALID_ARGUMENT;
        if (gba::sha1(rom, rom_size).hex() != BOKSOL_GBA_ROM_SHA1)
            return BOKSOL_GBA_WRONG_IMAGE;
        if (saves && std::any_of(saves, saves + seats, [](const BoksolGbaSaveImage& save) {
                return save.size != 0 && (!save.bytes || save.size != kSaveSize);
            }))
            return BOKSOL_GBA_INVALID_ARGUMENT;

        std::lock_guard lock(runtime_lock);
        auto session = std::make_unique<BoksolGbaSession>();
        if (!session->bios.load_from_bytes(bios, bios_size, BOKSOL_GBA_BIOS_SHA1, nullptr))
            return BOKSOL_GBA_WRONG_IMAGE;
        session->rom.assign(rom, rom + rom_size);

        using namespace gbarecomp;
        GbaSessionConfig config;
        config.links = {{GbaLinkMedium::Cable, {}}};
        for (uint32_t seat = 0; seat < seats; ++seat) {
            config.machines.push_back({seat, "boksol-gba-v1/" BOKSOL_GBA_BIOS_SHA1,
                                      BOKSOL_GBA_ROM_SHA1});
            config.links[0].machines.push_back(seat);
            config.input_machines.push_back(seat);
        }
        session->game = std::make_unique<GbaMultiplayerSession>(std::move(config));
        session->game->set_native_slices(true);
        for (uint32_t seat = 0; seat < seats; ++seat) {
            auto& machine = session->game->machine(seat);
            machine.bus.set_bios(&session->bios);
            machine.bus.set_solar_enabled(true);
            machine.bus.set_rom(session->rom.data(), session->rom.size());
            machine.bus.solar().set_session_brightness(sunlight);
            machine.bus.rtc().set_emulated_clock(rtc_epoch);
            machine.execution.session_interp_step = [](uint32_t pc) {
                if (!runtime_session_defer_interp_step(pc)) runtime_force_interp_step();
            };

            auto& save = machine.bus.save();
            if (kUsesSram) save.configure_sram(kSaveSize);
            else save.configure_eeprom(kSaveSize);
            if (saves && saves[seat].size != 0) {
                const auto [bytes, size] = saves[seat];
                const auto loaded = kUsesSram ? save.load_sram_bytes(bytes, size)
                                              : save.load_eeprom_bytes(bytes, size);
                if (!loaded) return BOKSOL_GBA_INVALID_ARGUMENT;
                save.clear_dirty();
            }
        }
        *out = session.release();
        return BOKSOL_GBA_OK;
    } catch (...) {
        return BOKSOL_GBA_RUNTIME_ERROR;
    }
}

void boksol_gba_v1_close(BoksolGbaSession* session) {
    std::lock_guard lock(runtime_lock);
    delete session;
}

int boksol_gba_v1_step(BoksolGbaSession* session, const uint16_t* buttons, size_t count) {
    if (!session || !buttons) return BOKSOL_GBA_INVALID_ARGUMENT;
    std::lock_guard lock(runtime_lock);
    if (count != session->game->input_count() ||
        std::any_of(buttons, buttons + count, [](uint16_t value) { return value > 0x03ff; }))
        return BOKSOL_GBA_INVALID_ARGUMENT;
    if (session->failed) return BOKSOL_GBA_RUNTIME_ERROR;
    try {
        session->game->run_frame({buttons, count});
        return BOKSOL_GBA_OK;
    } catch (...) {
        // A failed step may have changed guest state. Only an explicit restore
        // of a known checkpoint can make the session usable again.
        session->failed = true;
        return BOKSOL_GBA_RUNTIME_ERROR;
    }
}

int boksol_gba_v1_start_battle(BoksolGbaSession* session, const BoksolGbaLobbyProfile* profiles,
                              size_t count, uint32_t max_frames) {
    if (!session || !profiles || max_frames == 0 || max_frames > 1800) return BOKSOL_GBA_INVALID_ARGUMENT;
    std::lock_guard lock(runtime_lock);
    if (count != session->game->machine_count()) return BOKSOL_GBA_INVALID_ARGUMENT;
    if (session->failed) return BOKSOL_GBA_RUNTIME_ERROR;
    try {
        if constexpr (kBoktai2Layout) return start_cable_battle(*session, profiles, max_frames);
        if constexpr (kBoktai3Layout) return start_bike_race(*session, profiles, max_frames);
        return BOKSOL_GBA_UNSUPPORTED_LAYOUT;
    } catch (...) {
        return BOKSOL_GBA_RUNTIME_ERROR;
    }
}

int boksol_gba_v1_video(BoksolGbaSession* session, uint32_t seat, uint32_t* argb, size_t pixels) {
    std::lock_guard lock(runtime_lock);
    if (!valid_seat(session, seat) || !argb) return BOKSOL_GBA_INVALID_ARGUMENT;
    if (pixels < kPixels) return BOKSOL_GBA_BUFFER_TOO_SMALL;
    if (session->failed) return BOKSOL_GBA_RUNTIME_ERROR;
    const auto& ppu = session->game->machine(seat).ppu;
    if (!ppu.has_latched_framebuffer()) return BOKSOL_GBA_NO_FRAME;
    const auto* rgb = ppu.latched_framebuffer();
    for (size_t i = 0; i < kPixels; ++i, rgb += 3)
        argb[i] = 0xff000000u | (uint32_t{rgb[0]} << 16) | (uint32_t{rgb[1]} << 8) | rgb[2];
    return BOKSOL_GBA_OK;
}

int boksol_gba_v1_audio(BoksolGbaSession* session, uint32_t seat, int16_t* samples,
                        size_t capacity, size_t* written, uint32_t* rate) {
    std::lock_guard lock(runtime_lock);
    if (!valid_seat(session, seat) || !samples || capacity == 0 || !written || !rate)
        return BOKSOL_GBA_INVALID_ARGUMENT;
    *written = 0;
    *rate = 0;
    if (session->failed) return BOKSOL_GBA_RUNTIME_ERROR;
    auto& audio = session->game->machine(seat).bus.audio();
    *written = audio.drain_stereo_sample_block(samples, capacity, *rate);
    if (*written == 0) *rate = 0;
    return BOKSOL_GBA_OK;
}

int boksol_gba_v1_battle(BoksolGbaSession* session, uint32_t seat, BoksolGbaBattleState* state) {
    std::lock_guard lock(runtime_lock);
    if (!valid_seat(session, seat) || !state) return BOKSOL_GBA_INVALID_ARGUMENT;
    *state = {};
    if (session->failed) return BOKSOL_GBA_RUNTIME_ERROR;
    const auto& bus = session->game->machine(seat).bus;
    using namespace boksol::gba_battle;
    uint32_t result[6] = {};
    bool finished = false;
    if constexpr (kBoktai2Layout) {
        const auto* battle = boktai2_session(bus.ewram_ptr(), bus.iwram_ptr());
        if (battle && halfword(battle + 0x1a) == session->game->machine_count()) {
            const auto phase = battle[0x1c];
            if (phase >= 2 && phase <= 14)
                state->phase = phase < 12 ? BOKSOL_GBA_BATTLE_PREPARING : BOKSOL_GBA_BATTLE_PLAYING;
            finished = boktai2_result(battle, result);
        }
    } else if constexpr (kBoktai3Layout) {
        const auto* race = boktai3_session(bus.ewram_ptr());
        if (boktai3_link_race(race)) {
            const auto phase = race[0x1c];
            if (phase >= 4 && phase <= 0x14)
                state->phase = phase < 0x11 ? BOKSOL_GBA_BATTLE_PREPARING : BOKSOL_GBA_BATTLE_PLAYING;
            // The original result handler identifies the settled race after a restore.
            finished = phase == 0x14 && word(race + 0xb0) == 0x0810b239 && boktai3_result(race, result);
        }
    } else {
        return BOKSOL_GBA_UNSUPPORTED_LAYOUT;
    }
    if (finished) {
        state->phase = BOKSOL_GBA_BATTLE_FINISHED;
        state->player_count = result[0];
        state->duration_ticks = result[1];
        std::copy_n(result + 2, result[0], state->player_values);
    }
    return BOKSOL_GBA_OK;
}

int boksol_gba_v1_save_state(BoksolGbaSession* session, uint8_t* bytes, size_t capacity,
                             size_t* written) {
    if (!session || !written || (!bytes && capacity != 0)) return BOKSOL_GBA_INVALID_ARGUMENT;
    *written = 0;
    std::lock_guard lock(runtime_lock);
    if (session->failed) return BOKSOL_GBA_RUNTIME_ERROR;
    try {
        const auto saved = session->game->save_state();
        *written = saved.size();
        if (!bytes) return BOKSOL_GBA_OK;
        if (capacity < saved.size()) return BOKSOL_GBA_BUFFER_TOO_SMALL;
        std::copy(saved.begin(), saved.end(), bytes);
        return BOKSOL_GBA_OK;
    } catch (...) {
        return BOKSOL_GBA_RUNTIME_ERROR;
    }
}

int boksol_gba_v1_load_state(BoksolGbaSession* session, const uint8_t* bytes, size_t size) {
    if (!session || !bytes || size == 0 || size > kMaxCheckpointSize)
        return BOKSOL_GBA_INVALID_ARGUMENT;
    std::lock_guard lock(runtime_lock);
    try {
        if (!session->game->load_state({bytes, size}, nullptr)) return BOKSOL_GBA_INVALID_STATE;
        session->game->discard_audio_output();
        session->failed = false;
        return BOKSOL_GBA_OK;
    } catch (...) {
        return BOKSOL_GBA_RUNTIME_ERROR;
    }
}
