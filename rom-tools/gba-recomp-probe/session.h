// SPDX-License-Identifier: MPL-2.0

#ifndef BOKSOL_GBA_SESSION_H
#define BOKSOL_GBA_SESSION_H

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32) && defined(BOKSOL_GBA_SESSION_EXPORTS)
#define BOKSOL_GBA_API __declspec(dllexport)
#elif defined(__GNUC__)
#define BOKSOL_GBA_API __attribute__((visibility("default")))
#else
#define BOKSOL_GBA_API
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct BoksolGbaSession BoksolGbaSession;

typedef struct BoksolGbaSaveImage {
    const uint8_t* bytes;
    size_t size;
} BoksolGbaSaveImage;

typedef struct BoksolGbaLobbyProfile {
    const uint8_t* bytes;
    size_t size;
} BoksolGbaLobbyProfile;

enum BoksolGbaStatus {
    BOKSOL_GBA_OK = 0,
    BOKSOL_GBA_INVALID_ARGUMENT = 1,
    BOKSOL_GBA_WRONG_IMAGE = 2,
    BOKSOL_GBA_BUFFER_TOO_SMALL = 3,
    BOKSOL_GBA_NO_FRAME = 4,
    BOKSOL_GBA_INVALID_STATE = 5,
    BOKSOL_GBA_RUNTIME_ERROR = 6,
    BOKSOL_GBA_UNSUPPORTED_LAYOUT = 7,
    BOKSOL_GBA_START_TIMEOUT = 8
};

enum BoksolGbaBattlePhase {
    BOKSOL_GBA_BATTLE_NONE = 0,
    BOKSOL_GBA_BATTLE_PREPARING = 1,
    BOKSOL_GBA_BATTLE_PLAYING = 2,
    BOKSOL_GBA_BATTLE_FINISHED = 3
};

typedef struct BoksolGbaBattleState {
    uint32_t phase;
    uint32_t player_count;
    uint32_t duration_ticks;
    uint32_t player_values[4];
} BoksolGbaBattleState;

// ROM, BIOS, and saves are copied. Pass NULL for saves or a zero-sized entry
// to start with blank battery data. When supplied, saves has one entry per seat.
BOKSOL_GBA_API int boksol_gba_v1_open(
    const uint8_t* rom, size_t rom_size, const uint8_t* bios, size_t bios_size,
    uint32_t seats, const BoksolGbaSaveImage* saves, int64_t rtc_epoch,
    uint8_t sunlight, BoksolGbaSession** out);

// Calls are serialized inside each library. The caller owns handle lifetime
// and must finish all calls using a handle before closing it.
BOKSOL_GBA_API void boksol_gba_v1_close(BoksolGbaSession* session);

// Advance one emulated frame. Each seat uses active-high GBA KEYINPUT bits
// A B Select Start Right Left Up Down R L, in that order from bit 0.
BOKSOL_GBA_API int boksol_gba_v1_step(
    BoksolGbaSession* session, const uint16_t* buttons, size_t count);

// Advance an original cable room from the waiting screen into the match.
// Provide one B2L1 loadout (U32J) or B3G3 garage (U33J) per seat. An empty
// garage uses the original console's equipment. Seat zero supplies the rules
// or course. Use 1..1800 frames. On timeout the guest checkpoint is restored.
// This synchronous operation drains audio on success and on guest rollback.
BOKSOL_GBA_API int boksol_gba_v1_start_battle(
    BoksolGbaSession* session, const BoksolGbaLobbyProfile* profiles, size_t count,
    uint32_t max_frames);

// Copy the last latched 240x160 frame as native-endian 0xAARRGGBB words.
BOKSOL_GBA_API int boksol_gba_v1_video(
    BoksolGbaSession* session, uint32_t seat, uint32_t* argb, size_t pixels);

// Read interleaved signed S16 stereo at a single sample rate per block.
// capacity and written count stereo frames. A zero-length block has rate 0.
BOKSOL_GBA_API int boksol_gba_v1_audio(
    BoksolGbaSession* session, uint32_t seat, int16_t* samples, size_t capacity,
    size_t* written, uint32_t* rate);

// Read the original cable battle from one console without advancing it.
// Result fields are set only at FINISHED. Duration is in guest ticks, and
// values (U32J points or U33J finish ticks) are ordered by original cable seat.
BOKSOL_GBA_API int boksol_gba_v1_battle(
    BoksolGbaSession* session, uint32_t seat, BoksolGbaBattleState* state);

// Capture a local checkpoint of all seats and the link, excluding queued audio.
// Pass NULL and zero capacity to query its size. The payload is private to
// this build. Restore only checkpoints produced locally with the same setup.
BOKSOL_GBA_API int boksol_gba_v1_save_state(
    BoksolGbaSession* session, uint8_t* bytes, size_t capacity, size_t* written);
BOKSOL_GBA_API int boksol_gba_v1_load_state(
    BoksolGbaSession* session, const uint8_t* bytes, size_t size);

#ifdef __cplusplus
}
#endif

#endif
