# SPDX-License-Identifier: MPL-2.0

import argparse
import contextlib
from hashlib import file_digest
from itertools import count
import json
import os
from pathlib import Path
from queue import Empty, Queue
import runpy
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
import time


TOOLS = Path(__file__).resolve().parent
BOOT = runpy.run_path(str(TOOLS / "verify-ds-recomp-boot.py"))


@contextlib.contextmanager
def start_process(command, log, env, *, with_input=False):
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    encoding = "utf-8" if with_input else "utf-8-sig"
    with log.open("w", encoding="utf-8") as transcript, subprocess.Popen(
            command, env=env, creationflags=hidden, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding=encoding, errors="replace") as process:
        lines = Queue()

        def capture():
            for line in process.stdout:
                transcript.write(line)
                transcript.flush()
                lines.put(line.strip().lstrip("\ufeff"))
            lines.put(None)

        reader = Thread(target=capture, daemon=True)
        reader.start()

        def expect(prefix, timeout=65):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    line = lines.get(timeout=max(0, deadline - time.monotonic()))
                except Empty:
                    break
                if line is None:
                    break
                if line.startswith(prefix):
                    return line
            raise RuntimeError(f"Expected {prefix!r} from {command[0]}. Read {log}")

        try:
            yield (expect, process.stdin) if with_input else expect
        finally:
            if process.poll() is None:
                process.terminate()
            with contextlib.suppress(OSError):
                process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            reader.join(timeout=2)


def battle_result(request):
    def read(addr, fmt):
        return struct.unpack(fmt, bytes.fromhex(request(
            "read_mem", cpu=9, addr=addr, len=struct.calcsize(fmt))["hex"]))

    address, = read(0x020A65A0, "<I")
    if not 0x02000000 <= address <= 0x023FF000:
        return None
    phase, = read(address + 0x0C, "<I")
    completed, mask, limit, rounds = read(address + 0xCBC, "<4H")
    wins = list(read(address + 0xCAC, "<4H"))
    return dict(phase=phase, completed=completed, mask=mask, limit=limit, rounds=rounds, wins=wins)


def test(args, stack):
    out = args.output
    out.mkdir(parents=True)
    env = os.environ.copy()
    env["BOKSOL_LISTEN"] = "127.0.0.1:0"
    env["NDS_HOSTPROF"] = "off"
    env.pop("BOKSOL_ICE_SERVERS", None)
    if args.transport == "WebSocket":
        env["BOKSOL_ICE_SERVERS"] = "invalid relay test"
    server = stack.enter_context(start_process([args.server], out / "server.log", env))
    address = server("boksol relay listening on ").rsplit(" ", 1)[1]
    bridges = []
    for index in range(args.seats):
        seat = index + 1
        bridge = stack.enter_context(start_process(
            [args.bridge, f"ws://{address}/v1/room", "D73104", str(seat), str(args.seats)],
            out / f"bridge-{seat}.log", env))
        bridge(f"Roster {seat} ")
        bridges.append(bridge)
    requests = []
    for index, bridge in enumerate(bridges):
        _, port, token, chosen = bridge("Relay ").split()
        if chosen != args.transport:
            raise RuntimeError(f"Expected {args.transport} at seat {index + 1}, got {chosen}")
        config = out / f"seat-{index + 1}.toml"
        config.write_text(
            f'[cartridge]\nsave_type = "eeprom"\nsave_size = 65536\n'
            f"[system]\ninstance_index = {index}\n"
            f"[local_wireless]\nenabled = true\ninstance_count = {args.seats}\n"
            f"relay_port = {port}\nrelay_token = {token}\n", encoding="ascii")
        requests.append(stack.enter_context(BOOT["debug_session"](
            args.runner, args.rom, out / str(index + 1), False, config, args.save,
            identity_mac=f"00:09:BF:00:00:{31 + index:02X}", request_timeout=60)))
    print(f"{args.seats} original DS runners connected to {args.transport} bridges.", flush=True)
    workers = stack.enter_context(ThreadPoolExecutor(args.seats))
    group_active = False

    def across(action, **params):
        return list(workers.map(lambda request: request(action, **params), requests))

    def advance(frames):
        if frames < 0:
            raise ValueError("Frame count must be nonnegative.")
        while frames:
            batch = min(frames, 3 if group_active else 10)
            for reply in across("run_vblanks", count=batch):
                if reply["vblanks"] != batch or reply["terminal"]:
                    raise RuntimeError(f"Runner stopped advancing frames: {reply}")
            frames -= batch

    def capture(label):
        for seat, request in enumerate(requests, 1):
            for engine in "AB":
                data = request("framebuffer", engine=engine)
                (out / f"{label}-{seat}-{engine}.ppm").write_bytes(
                    b"P6\n256 192\n255\n" + bytes.fromhex(data["rgb"]))
        (out / f"{label}-mp.json").write_text(
            json.dumps(across("local_mp_stats"), indent=2), encoding="utf-8")

    frame = 0
    for target, events in BOOT["load_inputs"](TOOLS / "alkj-wireless-inputs.json", 1280).items():
        advance(target - frame - 1)
        for event, params in events:
            across(event, **params)
        advance(1)
        frame = target
    advance(1280 - frame)
    capture("00")
    print("Original wireless entry reached.", flush=True)

    for number in count(1):
        try:
            parts = input(f"phase {number}> ").split()
        except EOFError:
            raise RuntimeError("Verification stopped before checking a result.") from None
        if not parts or parts[0].startswith("#"):
            continue
        action, *values = parts
        if action == "result":
            remaining = int(values[0]) if values else 0
            while True:
                results = list(workers.map(battle_result, requests))
                if not remaining or all(result and result["phase"] == 0x33 for result in results):
                    break
                frames = min(remaining, 120)
                advance(frames)
                remaining -= frames
            capture(f"{number:02}-result")
            (out / "result.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
            expected = dict(phase=0x33, completed=1, mask=(1 << args.seats) - 1,
                            limit=3600, rounds=1, wins=[0] * 4)
            if any(result != expected for result in results):
                raise RuntimeError(f"Expected a 60-second one-round tie at every seat: {results}")
            print(f"All {args.seats} original result screens agree.", flush=True)
            return
        if action == "wireless":
            group_active = True
        elif action == "frames":
            advance(int(values[0]))
        elif action in ("keys", "touch"):
            seats, *controls = values
            selected = requests if seats == "all" else requests[1:] if seats == "guests" else [requests[int(seats) - 1]]
            if action == "keys":
                mask, duration = map(int, controls)
                for request in selected:
                    request("keys", mask=0xfff ^ mask)
                advance(duration)
                for request in selected:
                    request("keys", mask=0xfff)
            else:
                x, y = map(int, controls)
                for request in selected:
                    request("touch", x=x, y=y, down=True)
                advance(6)
                for request in selected:
                    request("touch", x=x, y=y, down=False)
            advance(100)
        else:
            raise ValueError(f"Unknown action: {action}")
        capture(f"{number:02}")


def main():
    parser = argparse.ArgumentParser(description="Verify the ALKJ original wireless battle over a boksol relay room.")
    for arg in ("server", "bridge", "runner", "rom", "save", "output"):
        parser.add_argument(arg, type=lambda value: Path(value).resolve())
    parser.add_argument("--seats", type=int, choices=range(2, 5), default=4)
    parser.add_argument("--transport", choices=("WebRTC", "WebSocket"), default="WebRTC")
    args = parser.parse_args()
    with args.rom.open("rb") as rom:
        expected = runpy.run_path(str(TOOLS / "prepare-ds-recomp.py"))["ALKJ"]
        if file_digest(rom, "sha256").hexdigest() != expected:
            parser.error("The relay script requires the supported ALKJ 1.0 ROM.")
    if args.save.stat().st_size != 65536:
        parser.error("The relay script requires a 64 KiB ALKJ battle save.")
    with contextlib.ExitStack() as stack:
        test(args, stack)


if __name__ == "__main__":
    main()
