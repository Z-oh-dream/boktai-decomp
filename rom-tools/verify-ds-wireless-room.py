# SPDX-License-Identifier: MPL-2.0

import argparse
import ctypes as ct
import gzip
import multiprocessing as mp
from pathlib import Path
from queue import Empty
import runpy
import socket
import tempfile
import time

CHECKPOINT_SIZE = 19301495


def bind_core(path):
    core = ct.CDLL(str(path))
    text = ct.c_char_p
    core.gds_open.argtypes = [text, text, text, ct.c_int, ct.c_int]
    core.gds_link.argtypes = [ct.c_int, text, ct.c_int]
    core.gds_step.argtypes = [ct.c_uint32, ct.c_int, ct.c_int, ct.POINTER(ct.c_uint32)]
    core.gds_audio.argtypes = [ct.POINTER(ct.c_int16)]
    core.gds_ds_allow_launch_phase.argtypes = [ct.c_int]
    core.gds_ds_allow_launch_phase.restype = None
    core.gds_battle_result.argtypes = [ct.POINTER(ct.c_int32)]
    core.gds_close.restype = None
    return core


def run_seat(library, rom, folder, count, seat, port, phases, connected, results, finished):
    core = bind_core(library)
    paths = [str(path).encode("utf-8") for path in (rom, folder / "game.sav", folder / "wireless.ml1")]
    if core.gds_open(*paths, 4, seat) != 1:
        raise RuntimeError(f"Seat {seat} could not open its checkpoint")
    try:
        if core.gds_link(count - 1 if seat == 1 else 0, b"127.0.0.1", port) != 0:
            raise RuntimeError(f"Seat {seat} could not start the local link")
        deadline = time.monotonic() + 20
        state = core.gds_poll_link()
        while state == 0 and time.monotonic() < deadline:
            time.sleep(0.003)
            state = core.gds_poll_link()
        if state != 1:
            raise RuntimeError(f"Seat {seat} could not enroll all core peers")
        connected.wait(timeout=20)
        if core.gds_ds_begin_direct_launch() != 1:
            raise RuntimeError(f"Seat {seat} could not enter the original wireless startup")

        pixels = (ct.c_uint32 * (256 * 384))()
        audio = (ct.c_int16 * 4096)()
        result = (ct.c_int32 * 6)()
        next_frame = time.monotonic()
        allowed = 0
        announced = 0
        reported = False
        while not finished.is_set():
            if core.gds_step(0, -1, -1, pixels) < 0:
                raise RuntimeError(f"Seat {seat} stopped running the original game")
            core.gds_audio(audio)
            current = core.gds_battle_status()
            if current != announced:
                print(f"Seat {seat}: original wireless phase {current}", flush=True)
                phases[seat - 1] = announced = current
            ready = min(phases)
            if allowed < ready <= 2:
                core.gds_ds_allow_launch_phase(ready)
                allowed = ready
            if not reported and current == 3 and core.gds_battle_result(result) == 1:
                results.put((seat, list(result)))
                reported = True
            next_frame = max(next_frame + 0.016716, time.monotonic())
            time.sleep(max(0, next_frame - time.monotonic()))
    finally:
        core.gds_close()


def compare_room(library, rom, assets, count, timeout):
    context = mp.get_context("spawn")
    connected = context.Barrier(count)
    finished = context.Event()
    phases = context.Array("i", count)
    results = context.Queue()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as test_port:
        test_port.bind(("127.0.0.1", 0))
        port = test_port.getsockname()[1]

    battery = (assets / "boktaids.sav").read_bytes()
    with tempfile.TemporaryDirectory(prefix="boksol-wireless-") as temp:
        children = []
        try:
            for seat in range(1, count + 1):
                folder = Path(temp) / str(seat)
                folder.mkdir()
                (folder / "game.sav").write_bytes(battery)
                checkpoint = assets / f"boktaids.wireless.{seat}.ml1.gz"
                with gzip.open(checkpoint, "rb") as compressed:
                    state = compressed.read(CHECKPOINT_SIZE + 1)
                if len(state) != CHECKPOINT_SIZE:
                    raise ValueError(f"Invalid size for the seat {seat} checkpoint")
                (folder / "wireless.ml1").write_bytes(state)
                (folder / "game.dsloadout").write_bytes(b"DSL1" + bytes((seat % 2, 0, 0)))
                if seat == 1:
                    (folder / "game.dsrules").write_bytes(b"DSR1" + bytes(3))
                arguments = (library, rom, folder, count, seat, port, phases, connected, results, finished)
                child = context.Process(target=run_seat, args=arguments)
                child.start()
                children.append(child)

            observed = {}
            deadline = time.monotonic() + timeout
            while len(observed) < count:
                if any(child.exitcode not in (None, 0) for child in children):
                    raise RuntimeError(f"A {count}-seat test process failed at phases {list(phases)}")
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"{count} seats timed out at phases {list(phases)}")
                try:
                    seat, result = results.get(timeout=0.25)
                except Empty:
                    continue
                observed[seat] = result

            expected = observed[1]
            if expected[:2] != [count, 3600] or any(values != expected for values in observed.values()):
                raise RuntimeError(f"Original results did not agree for {count} seats: {observed}")
            print(f"{count} seats reached the original arena and agreed on {expected}", flush=True)
        finally:
            finished.set()
            for child in children:
                child.join(timeout=3)
                if child.is_alive():
                    child.terminate()
                    child.join()
            results.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test original ALKJ wireless startup and results over local loopback.")
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--rom", required=True, type=Path)
    parser.add_argument("--assets", type=Path, default=Path(__file__).resolve().parents[1] / "src" / "assets")
    parser.add_argument("--seats", type=int, nargs="+", choices=(2, 3, 4), default=(2, 3, 4))
    parser.add_argument("--timeout", type=int, default=180, help="seconds per room")
    args = parser.parse_args()

    checkpoint_tool = Path(__file__).with_name("build-ds-wireless-checkpoints.py")
    validation = runpy.run_path(str(checkpoint_tool))
    validation["verify"](args.rom, validation["ROM_HASH"])
    validation["verify"](args.assets / "boktaids.sav", validation["SAVE_HASH"])
    for seat_count in args.seats:
        compare_room(args.core.resolve(), args.rom.resolve(), args.assets, seat_count, args.timeout)
