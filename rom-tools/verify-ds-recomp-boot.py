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
                  *, identity_mac="00:09:BF:00:00:11", request_timeout=10, strict_aot=False, collect_reference=False):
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
    if force_interpreter or strict_aot:
        environment.pop("BOKSOL_DS_COLLECT", None)
        environment.pop("BOKSOL_DS_STRICT", None)
    if collect_reference:
        if not force_interpreter or strict_aot:
            raise ValueError("Site collection requires a separate forced reference process")
        environment["BOKSOL_DS_COLLECT"] = "1"
    if strict_aot and not force_interpreter:
        environment["BOKSOL_DS_STRICT"] = "1"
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


def wireless_entry_inputs(count, slot_delay=0):
    """Replay the original slot selection used by build-ds-native-checkpoints.py."""
    if type(slot_delay) is not int or slot_delay < 0:
        raise ValueError("Slot delay must be a nonnegative frame count")
    if count < 1594 + slot_delay:
        raise ValueError(f"Wireless entry needs at least {1594 + slot_delay} frames")
    events = load_inputs(Path(__file__).with_name("alkj-wireless-inputs.json"), 1280)
    for frame in (1281, 1491 + slot_delay):
        events[frame] = [("keys", {"mask": 0xffe})]
        events[frame + 4] = [("keys", {"mask": 0xfff})]
    for frame, down in ((1385, True), (1391, False)):
        events[frame] = [("touch", {"x": 100, "y": 49, "down": down})]
    return dict(sorted(events.items()))


def file_digest(path):
    if path is None:
        return None
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def drain_audio(request, start):
    """Hash every stereo sample produced since the previous VBlank."""
    digest = hashlib.sha256()
    while True:
        chunk = request("audio_samples", start=start, count=4096)
        samples = bytes.fromhex(chunk["pcm_s16le"])
        count = chunk["count"]
        if (chunk["start"] != start or not 0 <= count <= 4096 or len(samples) != count * 4
                or start + count > chunk["produced"]):
            raise RuntimeError(f"Missing, malformed or dropped PCM at stereo sample {start}")
        digest.update(samples)
        start += count
        if start == chunk["produced"]:
            return start, digest.hexdigest()
        if not count:
            raise RuntimeError(f"Audio stream stopped advancing at stereo sample {start}")


def check_aot(compiled, interpreted, count):
    for capture_result in (compiled, interpreted):
        if (len(capture_result["frames"]) != count or len(capture_result["cpu_frames"]) != count + 1
                or len(capture_result["pcm"]) != count or capture_result["pcm"][-1][0] <= 0):
            raise RuntimeError("Missing frames, CPU samples or audio in DS comparison")
        for frame, sample in enumerate(capture_result["cpu_frames"]):
            registers = sample["registers"]
            if (set(registers) != {"arm9", "arm7"} or len(sample["cycles"]) != 2
                    or any(len(cpu["r"]) != 16 for cpu in registers.values())):
                raise RuntimeError(f"Incomplete DS CPU sample at frame {frame}")
        previous = 0
        for frame, (screens, audio) in enumerate(zip(capture_result["frames"], capture_result["pcm"]), 1):
            produced, digest = audio
            if (len(screens) != 2 or produced <= previous
                    or any(len(h) != 64 or any(c not in "0123456789abcdef" for c in h)
                           for h in (*screens, digest))):
                raise RuntimeError(f"Incomplete DS screen or PCM evidence at frame {frame}")
            previous = produced
    stats = compiled["dispatch"]
    for cpu in (9, 7):
        if stats[f"rust_insns{cpu}"] <= 0 or stats[f"unresolved{cpu}"] != 0:
            raise RuntimeError(f"ARM{cpu} did not exercise Rust or hit an unresolved dispatch")
        for key in ("tier3_entries", "tier3_insns", "clean_ram_rejects"):
            if compiled["coverage"][f"{key}{cpu}"] != 0:
                raise RuntimeError(f"ARM{cpu} reported {key} during strict execution")
        if interpreted["dispatch"][f"rust_insns{cpu}"] != 0 or interpreted["coverage"][f"tier3_insns{cpu}"] <= 0:
            raise RuntimeError(f"ARM{cpu} did not exercise the independent interpreter path")
    return next((n for n, (a, b) in enumerate(zip(compiled["pcm"], interpreted["pcm"]), 1) if a != b), None)


def capture(runner, rom, directory, count, force_interpreter, config, save, inputs, strict_aot=False):
    result = {"frames": [], "cpu_frames": []}
    if strict_aot:
        result["pcm"] = []
        start = 0
    with debug_session(runner, rom, directory, force_interpreter, config, save, strict_aot=strict_aot) as request:
        result["cpu_frames"].append(cpu_sample(request))
        for frame in range(1, count + 1):
            for action, parameters in inputs.get(frame, ()):
                request(action, **parameters)
            status = request("run_vblanks", count=1)
            if status["vblanks"] != 1 or status["terminal"]:
                raise RuntimeError(f"Could not complete frame {frame}: {status}")
            if strict_aot:
                start, pcm_hash = drain_audio(request, start)
                result["pcm"].append((start, pcm_hash))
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
        if strict_aot:
            result["coverage"] = request("static_coverage")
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


def rust_reference_counts(compiled, interpreted):
    # With no title banks there is no legacy lookup for --force-tier3 to
    # discard. Require a positive, exact retirement count for EACH CPU.
    a, b = compiled["dispatch"], interpreted["dispatch"]
    return (a.get("forced_tier3") is False and b.get("forced_tier3") is True
            and b.get("forced_tier3_misses") == 0
            and all(a[f"rust_insns{cpu}"] > 0 and b[f"rust_insns{cpu}"] == 0
                    and a[f"rust_insns{cpu}"] == interpreted["coverage"][f"tier3_insns{cpu}"]
                    and compiled["coverage"][f"tier3_insns{cpu}"] == 0
                    and a[f"unresolved{cpu}"] == 0 for cpu in (9, 7)))


def collect_sites(runner, rom, output, count, config, save, inputs):
    # Do not collect in a comparison process or generate a passing comparison report.
    with debug_session(runner, rom, output, True, config, save, request_timeout=60,
                       collect_reference=True) as request:
        current = 0
        for frame in sorted(set(inputs) | {count + 1}):
            while current < frame - 1:
                steps = min(50, frame - 1 - current)
                reply = request("run_vblanks", count=steps)
                if reply["vblanks"] != steps or reply["terminal"]:
                    raise RuntimeError(f"Reference stopped after {current} VBlanks")
                current += steps
            for action, params in inputs.get(frame, ()):
                request(action, **params)
        stats = request("dispatch_stats")
        coverage = request("static_coverage")
        if stats.get("forced_tier3") is not True or any(
                stats[f"rust_insns{cpu}"] or not coverage[f"tier3_insns{cpu}"] for cpu in (9, 7)):
            raise RuntimeError("Expected forced interpretation on both CPUs")
    sites = output / "ds-sites.jsonl"
    if not sites.stat().st_size:
        raise RuntimeError("Empty site trace")
    print(f"Collected {count} reference frames, trace SHA-256 {file_digest(sites)}")


def check_split_reference(compiled, interpreted, hashes):
    if not hashes.get("reference_runner"):
        if compiled["dispatch"].get("boksol_static_only"):
            raise RuntimeError("Static-only boot requires a separate reference runner")
        return
    if (hashes["reference_runner"] == hashes["runner"]
            or compiled["dispatch"].get("boksol_static_only") is not True
            or interpreted["dispatch"].get("boksol_static_only")
            or not rust_reference_counts(compiled, interpreted)):
        raise RuntimeError("Expected distinct static-only and forced reference runners with matching CPU counts")


def verify(runner, rom, output, count, config, save, inputs, expected_final, strict_aot=False,
           reference_runner=None):
    output.mkdir()
    if strict_aot:
        files = {"runner": runner, "rom": rom, "config": config, "save": save, "verifier": __file__}
        if reference_runner:
            files["reference_runner"] = reference_runner
        manifest = {"expected_frames": count, "inputs": inputs,
                    "sha256": {name: file_digest(path) for name, path in files.items()}}
        (output / "inputs.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="ascii")
    compiled = capture(runner, rom, output / "compiled", count, False, config, save, inputs, strict_aot)
    interpreted = capture(reference_runner or runner, rom, output / "interpreted", count, True, config, save, inputs, strict_aot)
    result = compare(compiled, interpreted)
    if strict_aot:
        if any(file_digest(path) != manifest["sha256"][key] for key, path in files.items()):
            raise RuntimeError("Boot inputs changed during comparison")
        check_split_reference(compiled, interpreted, manifest["sha256"])
        result["first_pcm_difference"] = check_aot(compiled, interpreted, count)
        result["rust_reference_counts_match"] = rust_reference_counts(compiled, interpreted)
        result["stereo_samples"] = compiled["pcm"][-1][0]
        result["coverage"] = compiled["coverage"]
        result["aot"] = {k: v for k, v in compiled["dispatch"].items()
                         if k.startswith(("rust_insns", "unresolved"))}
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
              and result.get("first_pcm_difference") is None
              and (result["native_path_exercised"] or result.get("rust_reference_counts_match", False))
              and result.get("final_screens_match_expected", True))
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare DS frames with and without ndsrecomp banks.")
    parser.add_argument("runner", type=Path)
    parser.add_argument("rom", type=Path)
    parser.add_argument("output", type=Path, help="new directory for the two local logs and frame hashes")
    parser.add_argument("--collect-reference-sites", action="store_true",
                        help="collect only forced interpreter sites for generation, without verification")
    parser.add_argument("--reference-runner", type=lambda p: Path(p).resolve(strict=True),
                        help="separate reference executable for the static-only build with --strict-aot")
    parser.add_argument("--strict-aot", action="store_true",
                        help="require Rust on both CPUs, zero misses and exact PCM against forced Tier 3")
    parser.add_argument("--frames", type=int, default=72)
    parser.add_argument("--config", type=Path, help="runner TOML, for example the prepared runner.toml")
    parser.add_argument("--save", type=Path, help="optional battery save copied separately for both runs")
    scripts = parser.add_mutually_exclusive_group()
    parser.add_argument("--slot-delay", type=int, default=0,
                        help="extra VBlanks before confirming the save slot with --wireless-entry")
    scripts.add_argument("--wireless-entry", action="store_true",
                         help="replay ALKJ menu and slot selection through frame 1594")
    scripts.add_argument("--inputs", type=Path, help="JSON array of key or touch changes at one-based frames")
    parser.add_argument("--expect-final", nargs=2, metavar=("SHA256_A", "SHA256_B"),
                        help="require known engine A and B screen hashes at the final frame")
    args = parser.parse_args()
    if args.reference_runner and not args.strict_aot:
        parser.error("--reference-runner requires --strict-aot")
    if args.frames < 1:
        parser.error("--frames must be positive")
    if args.expect_final:
        args.expect_final = [digest.lower() for digest in args.expect_final]
        if any(len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
               for digest in args.expect_final):
            parser.error("--expect-final requires two SHA-256 hex digests")
    try:
        if args.slot_delay and not args.wireless_entry:
            parser.error("--slot-delay requires --wireless-entry")
        if args.wireless_entry:
            inputs = wireless_entry_inputs(args.frames, args.slot_delay)
        else:
            inputs = load_inputs(args.inputs, args.frames) if args.inputs else {}
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.collect_reference_sites:
        if args.strict_aot or args.expect_final:
            parser.error("Reference collection cannot be combined with verification")
        collect_sites(args.runner.resolve(strict=True), args.rom.resolve(strict=True),
                      args.output.resolve(), args.frames, args.config, args.save, inputs)
        raise SystemExit(0)
    raise SystemExit(verify(args.runner.resolve(strict=True), args.rom.resolve(strict=True),
                            args.output.resolve(), args.frames, args.config, args.save, inputs,
                            args.expect_final, args.strict_aot, args.reference_runner))
