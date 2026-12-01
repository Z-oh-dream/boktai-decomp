# SPDX-License-Identifier: MPL-2.0

import argparse
import ctypes as ct
import hashlib
from pathlib import Path


class SaveImage(ct.Structure):
    _fields_ = [("bytes", ct.c_char_p), ("size", ct.c_size_t)]


class BattleState(ct.Structure):
    _fields_ = [("phase", ct.c_uint32), ("players", ct.c_uint32), ("duration", ct.c_uint32),
                ("values", ct.c_uint32 * 4)]


def load_library(path):
    core = ct.CDLL(str(path.resolve()))
    address, size, u32 = ct.c_void_p, ct.c_size_t, ct.c_uint32
    signatures = {
        "open": (ct.c_int, (address, size, address, size, u32,
                           ct.POINTER(SaveImage), ct.c_int64, ct.c_uint8, ct.POINTER(address))),
        "close": (None, (address,)),
        "step": (ct.c_int, (address, ct.POINTER(ct.c_uint16), size)),
        "start_battle": (ct.c_int, (address, ct.POINTER(SaveImage), size, u32)),
        "video": (ct.c_int, (address, u32, ct.POINTER(u32), size)),
        "audio": (ct.c_int, (address, u32, ct.POINTER(ct.c_int16), size,
                            ct.POINTER(size), ct.POINTER(u32))),
        "battle": (ct.c_int, (address, u32, ct.POINTER(BattleState))),
        "save_state": (ct.c_int, (address, address, size, ct.POINTER(size))),
        "load_state": (ct.c_int, (address, address, size)),
    }
    functions = {}
    for name, (result, parameters) in signatures.items():
        function = getattr(core, f"boksol_gba_v1_{name}")
        function.restype, function.argtypes = result, parameters
        functions[name] = function
    return core, functions


def check(status, expected=0):
    if status != expected:
        raise RuntimeError(f"unexpected session status {status}, expected {expected}")


def checkpoint(call, session):
    size = ct.c_size_t()
    check(call["save_state"](session, None, 0, ct.byref(size)))
    short = ct.create_string_buffer(size.value - 1)
    check(call["save_state"](session, short, len(short), ct.byref(size)), 3)
    state = ct.create_string_buffer(size.value)
    check(call["save_state"](session, state, len(state), ct.byref(size)))
    return state.raw


def picture(call, session, seat, pixels):
    check(call["video"](session, seat, pixels, len(pixels)))
    rgb = bytearray(3 * len(pixels))
    for i, pixel in enumerate(pixels):
        if pixel >> 24 != 0xff:
            raise RuntimeError("invalid video alpha channel")
        rgb[3 * i:3 * i + 3] = bytes(((pixel >> 16) & 255, (pixel >> 8) & 255, pixel & 255))
    return bytes(rgb)


def audio(call, session, seat):
    samples = (ct.c_int16 * 8192)()
    written = ct.c_size_t()
    rate = ct.c_uint32()
    blocks = []
    while True:
        check(call["audio"](session, seat, samples, len(samples) // 2,
                            ct.byref(written), ct.byref(rate)))
        if not written.value:
            if rate.value:
                raise RuntimeError("sample rate reported for an empty audio block")
            return blocks
        blocks.append((rate.value, tuple(samples[:2 * written.value])))


def battle_state(call, session, seat):
    state = BattleState()
    status = call["battle"](session, seat, ct.byref(state))
    if status == 7:
        return None
    check(status)
    return (state.phase, state.players, state.duration, tuple(state.values))


def start_from_lobby(call, session, profiles):
    count = len(profiles)
    inputs = (SaveImage * count)(*[SaveImage(value, len(value)) for value in profiles])
    corrupt = b"\0" + profiles[0][1:]
    invalid = (SaveImage * count)(SaveImage(corrupt, len(corrupt)), *inputs[1:])
    initial = checkpoint(call, session)
    check(call["start_battle"](session, invalid, count, 1800), 1)
    if checkpoint(call, session) != initial:
        raise RuntimeError("invalid lobby profile changed the guest state")
    check(call["start_battle"](session, inputs, count, 1), 8)
    if checkpoint(call, session) != initial:
        raise RuntimeError("lobby timeout changed the guest checkpoint")
    check(call["start_battle"](session, inputs, count, 1800))
    if any(battle_state(call, session, seat) != (2, 0, 0, (0,) * 4) for seat in range(count)):
        raise RuntimeError("original launch did not reach the match on every seat")
    print(f"Original {count}-seat match started using the lobby profiles", flush=True)


def read_input_rows(path, seats, frames):
    rows = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        frame, *keys = (int(word, 0) for word in line.split())
        if (not 0 <= frame < frames or len(keys) != seats or any(not 0 <= key <= 0x3ff for key in keys)
                or (rows and frame <= next(reversed(rows)))):
            raise ValueError(f"invalid input row {line_number} in {path}")
        rows[frame] = keys
    return rows


def verify(call, rom, bios, save, seats, frames, reference_prefix, inputs,
           restored=None, expected_battle=None, profiles=None, after_start=0):
    saves = (SaveImage * seats)(*[SaveImage(save, len(save))] * seats)
    session = ct.c_void_p()
    rom_buffer = ct.create_string_buffer(rom, len(rom))
    bios_buffer = ct.create_string_buffer(bios, len(bios))

    def open_game(expected=0):
        check(call["open"](rom_buffer, len(rom), bios_buffer, len(bios), seats, saves,
                           1795996800, 0, ct.byref(session)), expected)
        if bool(session) != (expected == 0):
            raise RuntimeError("open returned an unexpected handle")

    rom_buffer[-1] = bytes([rom[-1] ^ 1])
    open_game(2)
    rom_buffer[-1] = rom[-1:]
    bios_buffer[-1] = bytes([bios[-1] ^ 1])
    open_game(2)
    bios_buffer[-1] = bios[-1:]
    saves[0].size -= 1
    open_game(1)
    saves[0].size += 1
    open_game()
    try:
        ct.memset(rom_buffer, 0, len(rom_buffer))
        ct.memset(bios_buffer, 0, len(bios_buffer))
        buttons = (ct.c_uint16 * seats)()
        pixels = (ct.c_uint32 * (240 * 160))()
        check(call["video"](session, 0, pixels, len(pixels)), 4)
        check(call["step"](session, buttons, seats - 1), 1)
        check(call["video"](session, seats, pixels, len(pixels)), 1)
        check(call["video"](session, 0, pixels, len(pixels) - 1), 3)
        check(call["battle"](session, seats, ct.byref(BattleState())), 1)
        for seat in range(seats):
            if battle_state(call, session, seat) not in (None, (0, 0, 0, (0,) * 4)):
                raise RuntimeError(f"seat {seat + 1} already reports a battle before boot")
        if restored is not None:
            check(call["load_state"](session, restored, len(restored)))

        for frame in range(frames):
            if frame in inputs:
                buttons[:] = inputs[frame]
            check(call["step"](session, buttons, seats))
        if profiles is not None:
            start_from_lobby(call, session, profiles)
            buttons[:] = [0] * seats
            for _ in range(after_start):
                check(call["step"](session, buttons, seats))
        initial = checkpoint(call, session)
        initial_video = [picture(call, session, seat, pixels) for seat in range(seats)]
        initial_battle = [battle_state(call, session, seat) for seat in range(seats)]
        if expected_battle is not None:
            duration, *values = expected_battle
            wanted = (3, seats, duration, tuple(values + [0] * (4 - seats)))
            if any(state != wanted for state in initial_battle):
                raise RuntimeError(f"original result expected {wanted}, observed {initial_battle}")
        if reference_prefix:
            for seat, rgb in enumerate(initial_video):
                reference = Path(f"{reference_prefix}{seat}.ppm").read_bytes()
                if reference != b"P6\n240 160\n255\n" + rgb:
                    raise RuntimeError(f"seat {seat + 1} differs from the standalone reference")

        for seat in range(seats):
            if not audio(call, session, seat) and (profiles is None or after_start):
                raise RuntimeError(f"seat {seat + 1} did not produce audio")

        def replay():
            for frame in range(12):
                for seat in range(seats):
                    buttons[seat] = 1 << (seat + 4) if frame % 2 == 0 else 0
                check(call["step"](session, buttons, seats))
            return (checkpoint(call, session),
                    [picture(call, session, seat, pixels) for seat in range(seats)],
                    [audio(call, session, seat) for seat in range(seats)],
                    [battle_state(call, session, seat) for seat in range(seats)])

        first = replay()
        check(call["load_state"](session, initial, len(initial) - 1), 5)
        if checkpoint(call, session) != first[0]:
            raise RuntimeError("rejected restore changed the live session")
        check(call["load_state"](session, initial, len(initial)))
        if checkpoint(call, session) != initial:
            raise RuntimeError("restore changed the checkpoint")
        for seat, rgb in enumerate(initial_video):
            if (picture(call, session, seat, pixels) != rgb or audio(call, session, seat)
                    or battle_state(call, session, seat) != initial_battle[seat]):
                raise RuntimeError("restore did not reset presentation to the checkpoint")
        if replay() != first:
            raise RuntimeError("replay diverged in state, video or audio")
        print(f"{seats} seats, {frames} session frames, 12 replay frames, "
              f"{len(first[0])} checkpoint bytes, SHA-256 {hashlib.sha256(first[0]).hexdigest()}",
              flush=True)
        if expected_battle is not None:
            print(f"Original result agreed in all seats: {expected_battle}", flush=True)
    finally:
        call["close"](session)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify a locally built Boksol GBA session library")
    for name in ("library", "rom", "bios", "save"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--seats", type=int, choices=(2, 3, 4), default=2)
    parser.add_argument("--frames", type=int, default=180)
    parser.add_argument("--inputs", type=Path, help="probe input script with frame and one key word per seat")
    parser.add_argument("--reference-prefix", type=Path)
    parser.add_argument("--restore", type=Path, help="checkpoint from the same session library and room setup")
    parser.add_argument("--lobby-profile", type=Path, nargs="+", metavar="FILE",
                        help="one profile per seat, or '-' for the original U33J garage")
    parser.add_argument("--after-start", type=int, default=0, help="neutral frames after lobby launch")
    parser.add_argument("--expect-battle", type=int, nargs="+", metavar="VALUE",
                        help="require a finished match with duration ticks followed by one value per seat")
    args = parser.parse_args()
    if args.frames < 0 or (args.frames == 0 and not (args.restore and args.lobby_profile)):
        parser.error("--frames must be positive unless launching from a waiting checkpoint")
    if args.lobby_profile and len(args.lobby_profile) != args.seats:
        parser.error("--lobby-profile needs one entry per seat")
    if args.after_start < 0 or (args.after_start and not args.lobby_profile):
        parser.error("--after-start needs lobby profiles and a nonnegative frame count")
    if args.expect_battle is not None and len(args.expect_battle) != args.seats + 1:
        parser.error("--expect-battle needs the duration and one value per seat")
    core, calls = load_library(args.library)
    inputs = read_input_rows(args.inputs, args.seats, args.frames) if args.inputs else {}
    verify(calls, args.rom.read_bytes(), args.bios.read_bytes(), args.save.read_bytes(),
           args.seats, args.frames, args.reference_prefix, inputs,
           args.restore.read_bytes() if args.restore else None, args.expect_battle,
           [path.read_bytes() if path != Path("-") else b"" for path in args.lobby_profile]
           if args.lobby_profile else None, args.after_start)
