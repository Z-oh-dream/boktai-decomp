# SPDX-License-Identifier: MPL-2.0

import argparse
import ctypes
import hashlib
import multiprocessing as mp
from pathlib import Path
import shutil
import socket
from tempfile import TemporaryDirectory
import time
import zipfile


U33J = "0b170fc99def2ca5bdebbfd642327e135304adba1e3e0bfd5d66cdd298adb90f"
BR5J = "fa6808a5c63c2cc09430ec7ad74c6e02f4f35928448e6ff5f8dbdec0795160cf"
U33J_SAVE = "5fbcb935c9003c58df9f6b6a08520f1c996f3e7b1e4fa48034a5f28c69364fc6"
WIDTH, HEIGHT = 240, 160
A, SELECT, START, RIGHT, DOWN, R, L = 1, 4, 8, 16, 128, 256, 512

# These regions omit changing RFU IDs and cursor animation. The EXE6 row
# contains the name and comment advertised by the matching Boktai preset.
BOKTAI_ENTRY = ((10, 0, 227, 16), "d80b18b8d4d268833f87d343c8222755cb82e1633ddf8f07d4d2752c8ad7534c")
EXE6_PEER = ((26, 34, 184, 48), "623404b92ccd1710fb8b620279c1fd155bf003d00376c2f8611a0bcfc5fc9d98")
BOKTAI_INVITATION = ((0, 127, 232, 160), "ee7aeab936f43ba207cabc7e1f75704e66ca2622765578a3366130c9c4a0d4f2")
BOKTAI_BATTLE = ((0, 15, 105, 23), "61d007f691a942579f10fa569f6dea25a47685ccf0d497057be360e4b6fcc29e")
# The chip preview changes the panel palette. Check a static part of the
# custom gauge and the lower row of the crossover boss's battlefield.
EXE6_BATTLE = (
    ((88, 28, 115, 97), "3377df27907304ea750e21315aff82b1fc613227dda45fd4535a5a499c1f6b87"),
    ((122, 123, 240, 139), "1e0606f8b6e7a8899cf66bbf8c28270ccde93d7bc67c3e3f78c00eca9ed7527e"),
)


def verified(data, expected, name):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Use the verified {name} revision")
    return data


def read_exe6(source):
    if source.suffix.lower() == ".dat":
        with zipfile.ZipFile(source) as archive:
            member = archive.getinfo("exe6/rom.srl")
            if member.file_size != 0x800000:
                raise ValueError("Unexpected Japanese EXE6 entry size")
            data = archive.read(member)
    else:
        if source.stat().st_size != 0x800000:
            raise ValueError("Unexpected Japanese EXE6 ROM size")
        data = source.read_bytes()
    return verified(data, BR5J, "Legacy Collection BR5J")


def matches_region(pixels, reference):
    (x1, y1, x2, y2), expected = reference
    rgb = bytearray()
    for row in range(y1, y2):
        for pixel in pixels[row * WIDTH + x1 : row * WIDTH + x2]:
            rgb.extend(((pixel >> 16) & 255, (pixel >> 8) & 255, pixel & 255))
    return hashlib.sha256(rgb).hexdigest() == expected


def exercise(core_path, rom, save, is_host, port, listening, connected, entry, in_battle):
    core = ctypes.CDLL(str(core_path))
    text = ctypes.c_char_p
    core.gds_open.argtypes = [text, text, text, ctypes.c_int, ctypes.c_int]
    core.gds_link_rfu.argtypes = [ctypes.c_int, text, ctypes.c_int]
    core.gds_step.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)]
    core.gds_audio.argtypes = [ctypes.POINTER(ctypes.c_uint16)]
    core.gds_close.restype = None
    pixels = (ctypes.c_uint32 * (WIDTH * HEIGHT))()
    audio = (ctypes.c_uint16 * 4096)()
    frame_deadline = None

    def frames(count, keys=0):
        nonlocal frame_deadline
        for _ in range(count):
            if core.gds_step(keys, 0, -1, pixels) != 1:
                raise RuntimeError("GBA core stopped advancing")
            core.gds_audio(audio)
            if frame_deadline is not None:
                now = time.monotonic()
                frame_deadline = max(frame_deadline + 0.016743, now)
                time.sleep(frame_deadline - now)

    def press(steps):
        for keys, wait in steps:
            frames(8, keys)
            frames(wait)

    def wait_for(condition, message, batch=1):
        deadline = time.monotonic() + 45
        while not condition():
            if time.monotonic() >= deadline:
                raise TimeoutError(message)
            # RFU expects both cores to keep processing adapter messages.
            frames(batch)

    name = "U33J" if is_host else "BR5J"
    if core.gds_open(str(rom).encode("utf-8"), str(save).encode("utf-8"), None, 0, 1 if is_host else 2) != 1:
        raise RuntimeError(f"Could not start {name}")
    try:
        if not is_host and not listening.wait(15):
            raise TimeoutError("The RFU host did not open a socket")
        state = core.gds_link_rfu(int(is_host), b"127.0.0.1", port)
        if is_host and state >= 0:
            listening.set()
        deadline = time.monotonic() + 20
        while state == 0 and time.monotonic() < deadline:
            state = core.gds_poll_link()
            time.sleep(0.005)
        if state != 1:
            raise RuntimeError(f"{name} did not establish its native RFU socket")
        connected.wait(timeout=15)

        if is_host:
            frames(2200)
            press(((START, 120), (RIGHT, 45), (RIGHT, 50), (A, 110)))
            unlock = [L] * 5 + [R] * 5 + [L, R, L, R, SELECT]
            press((key, 8) for key in unlock)
            press(((START, 110), (DOWN, 50), (DOWN, 50), (A, 150), (A, 150), (A, 190), (A, 170)))
            if not matches_region(pixels, BOKTAI_ENTRY):
                raise RuntimeError("U33J did not reach its original Crossover Battle 2 entry screen")
            print("U33J entered the original Crossover Battle 2 lobby", flush=True)
            frame_deadline = time.monotonic()
            entry.set()
            wait_for(lambda: matches_region(pixels, BOKTAI_INVITATION), "U33J did not receive the EXE6 invitation", 3)
            print("U33J received the original EXE6 invitation", flush=True)
            frames(90)
            press(((A, 50),))
            battle_screen = (BOKTAI_BATTLE,)
        else:
            frames(1000)
            press(((START, 100), (DOWN, 75), (A, 160), (A, 150)))
            # The temporary blank EXE6 profile needs a name and a comment.
            press(((A, 100), (START, 100), (A, 100), (START, 100), (A, 150), (A, 150),
                   (A, 100), (START, 100), (A, 120), (A, 120), (A, 130)))
            frames(200)
            wait_for(entry.is_set, "U33J did not prepare its original entry screen")
            frame_deadline = time.monotonic()
            press(((A, 240),))
            wait_for(lambda: matches_region(pixels, EXE6_PEER), "U33J did not appear in the original EXE6 entry list", 12)
            print("BR5J displayed the original U33J player's RFU name and comment", flush=True)
            press(((A, 180), (A, 220)))
            battle_screen = EXE6_BATTLE

        wait_for(lambda: all(matches_region(pixels, region) for region in battle_screen),
                 f"{name} did not reach its original battle screen", 3)
        print(f"{name} reached its original Crossover Battle 2 battle screen", flush=True)
        in_battle[0 if is_host else 1] = 1
        wait_for(lambda: all(in_battle), "The other original game did not enter battle")
    finally:
        core.gds_close()


def verify(core, boktai, exe6_source, save):
    with boktai.open("rb") as stream:
        verified(stream.read(0x1000001), U33J, "Japanese U33J")
    with save.open("rb") as stream:
        verified(stream.read(8193), U33J_SAVE, "U33J battle save")
    exe6 = read_exe6(exe6_source)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    context = mp.get_context("spawn")
    listening, entry = context.Event(), context.Event()
    in_battle = context.Array("b", 2)
    connected = context.Barrier(2)
    with TemporaryDirectory(prefix="boksol-crossover-") as directory:
        test = Path(directory)
        exe6_rom, boktai_save = test / "BR5J.gba", test / "U33J.sav"
        exe6_rom.write_bytes(exe6)
        shutil.copyfile(save, boktai_save)
        participants = ((boktai, boktai_save, True), (exe6_rom, test / "BR5J.sav", False))
        processes = []
        try:
            for rom, battery, host in participants:
                arguments = (core, rom, battery, host, port, listening, connected, entry, in_battle)
                process = context.Process(target=exercise, args=arguments)
                process.start()
                processes.append(process)
            deadline = time.monotonic() + 135
            for process in processes:
                process.join(timeout=max(0, deadline - time.monotonic()))
            if not all(in_battle) or any(process.exitcode != 0 for process in processes):
                raise RuntimeError("The original cross-title RFU battle startup check did not finish")
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify original U33J and EXE6 battle startup over a local GBA RFU connection.")
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--boktai", required=True, type=Path)
    parser.add_argument("--exe6", required=True, type=Path, help="Legacy Collection exe6.dat or its local BR5J ROM")
    parser.add_argument("--save", type=Path, default=Path(__file__).resolve().parents[1] / "src/assets/boktai3.sav")
    args = parser.parse_args()
    verify(args.core.resolve(strict=True), args.boktai.resolve(strict=True),
           args.exe6.resolve(strict=True), args.save.resolve(strict=True))
