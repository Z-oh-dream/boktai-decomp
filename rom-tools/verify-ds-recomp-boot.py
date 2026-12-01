# SPDX-License-Identifier: MPL-2.0

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
from shutil import copyfile
import socket
import subprocess
import time


@contextlib.contextmanager
def debug_session(runner, rom, directory, force_interpreter, config, save,
                  *, identity_mac="00:09:BF:00:00:11", request_timeout=10):
    directory.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [
        runner, "bios", "--rom", rom, "--serve", "--port", str(port), "--freebios",
        "--generated-firmware", "--boot", "direct",
        "--identity-mac", identity_mac, "--no-coverage-manifest",
    ]
    if config is not None:
        copyfile(config, directory / "runner.toml")
        command.extend(("--config", "runner.toml"))
    if save is None:
        command.append("--no-save")
    else:
        copyfile(save, directory / "battery.sav")
        command.extend(("--save-path", "battery.sav"))
    if force_interpreter:
        command.append("--force-tier3")
    environment = os.environ.copy()
    environment.pop("NDS_FORCE_TIER3", None)
    with (directory / "runner.log").open("wb") as log:
        process = subprocess.Popen(command, cwd=directory, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    connection = socket.create_connection(("127.0.0.1", port), timeout=10)
                    break
                except ConnectionRefusedError:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError(f"Could not start the runner. Read {directory / 'runner.log'}") from None
                    time.sleep(0.1)
            connection.settimeout(request_timeout)
            with connection, connection.makefile("rwb") as stream:
                def request(action, **parameters):
                    stream.write((json.dumps({"cmd": action, **parameters}) + "\n").encode("ascii"))
                    stream.flush()
                    reply = json.loads(stream.readline())
                    if "error" in reply:
                        raise RuntimeError(f"{action}: {reply['error']}")
                    return reply
                yield request
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def cpu_sample(request):
    return {
        "cycles": request("run_rounds", count=0)["cycles"],
        "registers": {"arm9": request("regs", cpu=9), "arm7": request("regs", cpu=7)},
    }


def load_inputs(path, count):
    events = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(events, list):
        raise ValueError("Input script must be a JSON array")
    frames = {}
    for event in events:
        if not isinstance(event, dict) or not event.keys() <= {"frame", "keys", "touch"}:
            raise ValueError("Each input event takes frame, keys and/or touch")
        frame = event.get("frame")
        if type(frame) is not int or not 1 <= frame <= count or frame in frames:
            raise ValueError(f"Input frame must be unique and within 1..{count}: {frame}")
        updates = []
        if "keys" in event:
            keys = event["keys"]
            if type(keys) is not int or not 0 <= keys <= 0xFFF:
                raise ValueError(f"Expected a 12-bit pressed-key mask at frame {frame}")
            updates.append(("keys", {"mask": 0xFFF ^ keys}))
        if "touch" in event:
            touch = event["touch"]
            if touch is None:
                updates.append(("touch", {"down": False}))
            elif (isinstance(touch, list) and len(touch) == 2
                  and all(type(coordinate) is int and 0 <= coordinate < limit
                          for coordinate, limit in zip(touch, (256, 192)))):
                updates.append(("touch", {"x": touch[0], "y": touch[1], "down": True}))
            else:
                raise ValueError(f"Expected DS touch coordinates or null at frame {frame}")
        if not updates:
            raise ValueError(f"No input at frame {frame}")
        frames[frame] = updates
    return frames


def capture(runner, rom, directory, count, force_interpreter, config, save, inputs):
    result = {"frames": [], "cpu_frames": []}
    with debug_session(runner, rom, directory, force_interpreter, config, save) as request:
        result["cpu_frames"].append(cpu_sample(request))
        for frame in range(1, count + 1):
            for action, parameters in inputs.get(frame, ()):
                request(action, **parameters)
            status = request("run_vblanks", count=1)
            if status["vblanks"] != 1 or status["terminal"]:
                raise RuntimeError(f"Could not complete frame {frame}: {status}")
            pair = []
            for engine in ("A", "B"):
                screen = request("framebuffer", engine=engine)
                pixels = bytes.fromhex(screen["rgb"])
                if (screen["w"], screen["h"]) != (256, 192) or len(pixels) != 256 * 192 * 3:
                    raise ValueError(f"Unexpected RGB screen size at frame {frame}")
                pair.append(hashlib.sha256(pixels).hexdigest())
            result["frames"].append(pair)
            result["cpu_frames"].append(cpu_sample(request))
        result["registers"] = result["cpu_frames"][-1]["registers"]
        result["dispatch"] = request("dispatch_stats")
    (directory / "boot.json").write_text(json.dumps(result, indent=2) + "\n", encoding="ascii")
    return result


def register_values(registers):
    values = {f"r{index}": value for index, value in enumerate(registers["r"])}
    values.update({name: registers[name] for name in ("cpsr", "spsr", "mode")})
    return values


def compare(compiled, interpreted):
    screen_difference = next((frame for frame, (left, right) in
                              enumerate(zip(compiled["frames"], interpreted["frames"]), 1) if left != right), None)
    register_difference = None
    cycle_difference = None
    differing_cpus = set()
    for frame, (left, right) in enumerate(zip(compiled["cpu_frames"], interpreted["cpu_frames"])):
        if left["cycles"] != right["cycles"] and cycle_difference is None:
            cycle_difference = {"frame": frame, "compiled": left["cycles"], "interpreted": right["cycles"]}
        cpus = {}
        for cpu, registers in left["registers"].items():
            left_values = register_values(registers)
            right_values = register_values(right["registers"][cpu])
            changed = {name: {"compiled": hex(value), "interpreted": hex(right_values[name])}
                       for name, value in left_values.items() if value != right_values[name]}
            if changed:
                cpus[cpu] = changed
        differing_cpus.update(cpus)
        if cpus and register_difference is None:
            register_difference = {"frame": frame, "compiled_cycles": left["cycles"],
                                   "interpreted_cycles": right["cycles"], "registers": cpus}
    forced_lookups = interpreted["dispatch"].get("forced_tier3_misses", 0)
    native_exercised = (compiled["dispatch"].get("forced_tier3") is False and
                        interpreted["dispatch"].get("forced_tier3") is True and forced_lookups > 0)
    return {"frames": len(compiled["frames"]), "first_screen_difference": screen_difference,
            "first_register_difference": register_difference, "first_cycle_difference": cycle_difference,
            "registers_match": register_difference is None, "differing_cpus": sorted(differing_cpus),
            "native_path_exercised": native_exercised, "forced_interpreter_lookups": forced_lookups}


def verify(runner, rom, output, count, config, save, inputs, expected_final):
    output.mkdir()
    compiled = capture(runner, rom, output / "compiled", count, False, config, save, inputs)
    interpreted = capture(runner, rom, output / "interpreted", count, True, config, save, inputs)
    result = compare(compiled, interpreted)
    result["final_screen_hashes"] = compiled["frames"][-1]
    if expected_final is not None:
        result["expected_final_screen_hashes"] = expected_final
        result["final_screens_match_expected"] = result["final_screen_hashes"] == expected_final
    report = json.dumps(result, indent=2)
    (output / "comparison.json").write_text(report + "\n", encoding="ascii")
    print(report)
    passed = (result["first_screen_difference"] is None
              and result["first_cycle_difference"] is None
              and result["registers_match"]
              and result["native_path_exercised"]
              and result.get("final_screens_match_expected", True))
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare DS frames with and without ndsrecomp banks.")
    parser.add_argument("runner", type=Path)
    parser.add_argument("rom", type=Path)
    parser.add_argument("output", type=Path, help="new directory for the two local logs and frame hashes")
    parser.add_argument("--frames", type=int, default=72)
    parser.add_argument("--config", type=Path, help="runner TOML, for example the prepared runner.toml")
    parser.add_argument("--save", type=Path, help="optional battery save copied separately for both runs")
    parser.add_argument("--inputs", type=Path, help="JSON array of key or touch changes at one-based frames")
    parser.add_argument("--expect-final", nargs=2, metavar=("SHA256_A", "SHA256_B"),
                        help="require known engine A and B screen hashes at the final frame")
    args = parser.parse_args()
    if args.frames < 1:
        parser.error("--frames must be positive")
    if args.expect_final:
        args.expect_final = [digest.lower() for digest in args.expect_final]
        if any(len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
               for digest in args.expect_final):
            parser.error("--expect-final requires two SHA-256 hex digests")
    try:
        inputs = load_inputs(args.inputs, args.frames) if args.inputs else {}
    except (OSError, ValueError) as error:
        parser.error(str(error))
    raise SystemExit(verify(args.runner.resolve(strict=True), args.rom.resolve(strict=True),
                            args.output.resolve(), args.frames, args.config, args.save, inputs,
                            args.expect_final))
