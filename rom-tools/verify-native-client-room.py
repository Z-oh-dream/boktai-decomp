# SPDX-License-Identifier: MPL-2.0

import argparse
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy
import secrets
from statistics import median
import subprocess
import sys
from time import monotonic, sleep
from urllib.parse import urlsplit


def relay_target(value):
    if value.lower().startswith(("ws://", "wss://")):
        try:
            if urlsplit(value).hostname:
                return value
        except ValueError:
            pass
        raise argparse.ArgumentTypeError("expected a ws:// or wss:// room URI with a host")
    try:
        return Path(value).resolve(strict=True)
    except OSError as error:
        raise argparse.ArgumentTypeError("expected a local relay executable or a room URI") from error


def stop_process(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def wait_for_seat(process, log, seat):
    marker = f"Roster seat {seat} ready."
    deadline = monotonic() + 45
    while monotonic() < deadline:
        if marker in log.read_text(encoding="utf-8-sig", errors="replace"):
            return
        if process.poll() is not None:
            break
        sleep(0.10)
    raise RuntimeError(f"Seat {seat} did not join the room. Read {log}.")


def read_ds_timed_trace(trace, seats, seconds, rounds, stage, world_positions=False, *, last_clock=0):
    frames, opened_stages, finishes = {}, {}, set()
    positions = {}
    first_clock = seconds * 60 - 60
    for row in trace.read_text(encoding="ascii").splitlines():
        record, round_no, clock, *fields = row.split("\t")
        point = (int(round_no), int(clock))
        if last_clock and point[1] < last_clock:
            continue
        if record == "P":
            if point in frames or len(fields) != 5 * seats:
                raise RuntimeError(f"Invalid original actor sample at {point} in {trace}.")
            frames[point] = tuple(map(int, fields))
        elif record == "S" and world_positions:
            if point in positions or len(fields) != 3 * seats:
                raise RuntimeError(f"Invalid original world positions at {point} in {trace}.")
            positions[point] = tuple(map(int, fields))
        elif record == "M":
            if point[1] != first_clock or point[0] in opened_stages or len(fields) != 1:
                raise RuntimeError(f"Invalid original stage sample in {trace}.")
            opened_stages[point[0]] = int(fields[0])
        elif record == "E":
            callback, outgoing, incoming = (int(value, 16) for value in fields)
            if (outgoing | incoming) & 4:
                raise RuntimeError(f"Original early-finish flag at {point} in {trace}.")
            if callback == 0x020FCA88:
                finishes.add(point)
    expected = {(r, clock) for r in range(rounds) for clock in range(first_clock, last_clock - 1, -6)}
    expected_finishes = set() if last_clock else {(r, 0) for r in range(rounds)}
    if frames.keys() != expected or finishes != expected_finishes:
        if last_clock:
            raise RuntimeError(f"Expected every original sample from {first_clock} through {last_clock} in {trace}.")
        raise RuntimeError(f"Expected {rounds} complete original countdowns and timed finishes in {trace}.")
    if stage is not None and opened_stages != dict.fromkeys(range(rounds), stage):
        raise RuntimeError(f"Expected original stage {stage} for all rounds in {trace}. Saw {opened_stages}.")
    if world_positions:
        if positions.keys() != expected:
            raise RuntimeError(f"Expected original world positions at every clock sample in {trace}.")
        return {point: actors + positions[point] for point, actors in frames.items()}
    return frames


def verify_ds_timed(seat_folders, seats, seconds, rounds, stage=None, world_positions=False, *, last_clock=0):
    reference = None
    for seat, folder in sorted(seat_folders.items()):
        for runner in range(1, seats + 1):
            traces = list(folder.rglob(f"qa-match-seat{runner}.tsv"))
            if len(traces) != 1:
                raise RuntimeError(f"Expected one original trace on client seat {seat} for runner {runner}.")
            frames = read_ds_timed_trace(traces[0], seats, seconds, rounds, stage, world_positions,
                                         last_clock=last_clock)
            if reference is None:
                reference = frames
            elif reference != frames:
                round_no, clock = next(point for point, actors in reference.items() if frames[point] != actors)
                raise RuntimeError(f"Original DS actor state differs in {traces[0]}, round {round_no + 1}, tick {clock}.")
    return reference


def ds_run_inputs(args):
    """Fingerprint the installed DS runner and every local replica's starting state."""
    digest = runpy.run_path(str(Path(__file__).with_name("verify-ds-recomp-boot.py")))["file_digest"]
    rom = digest(args.rom)
    save = digest(args.save)
    engine = args.client_root / "engines" / "ds-recomp" / rom
    runner = digest(engine / "nds_runner.exe")
    start = engine / "wireless" / save
    if (start / "runner.sha256").read_text(encoding="ascii").strip() != runner:
        raise RuntimeError("DS checkpoints do not match the installed runner")
    checkpoints = {str(i): digest(start / f"seat-{i}.ndsstate") for i in range(1, args.seats + 1)}
    return {
        "sha256": {"rom": rom, "save": save, "runner": runner, "checkpoints": checkpoints,
                   "client": digest(args.client), "guest_client": digest(args.guest_client),
                   "verifier": digest(__file__)},
        "seats": args.seats, "local_seat": args.seat, "stage": args.ds_stage,
        "rounds": args.ds_rounds or 1, "seconds": args.ds_seconds or 60,
        "duel": args.ds_duel, "rematch": args.ds_rematch, "transport": args.transport,
    }


def ds_trace_hashes(inputs, seat_folders):
    traces = {}
    for seat, folder in sorted(seat_folders.items()):
        if inputs.get("rematch"):
            # Only the client log contains PID continuity and the original reset.
            traces[f"{seat}/client"] = sha256(folder.with_suffix(".log").read_bytes()).hexdigest()
        for replica in range(1, inputs["seats"] + 1):
            for kind in ("match", "aot"):
                name = f"qa-{kind}-seat{replica}.tsv"
                path, = folder.rglob(name)
                traces[f"{seat}/{name}"] = sha256(path.read_bytes()).hexdigest()
    return traces


def write_ds_evidence(output, inputs, seat_folders):
    """Only called after the match, actor samples and strict counters have passed."""
    report = {"inputs": inputs, "traces": ds_trace_hashes(inputs, seat_folders)}
    (output / "verified.json").write_text(json.dumps(report, indent=2) + "\n", encoding="ascii")


def split_lobby_log(text, seat, client):
    markers = [line for line in text.splitlines() if line.startswith("Lobby ")]
    prefix = f"Lobby seat={seat} client={client} "
    if markers != [prefix + step for step in ("first", "disposed", "reopen", "done")]:
        raise RuntimeError(f"Missing session disposal or changed lobby process for seat {seat}")
    first, second = text.split(prefix + "reopen\n")
    second = prefix + "reopen\n" + second
    for part, start, end in ((first, "first", "disposed"), (second, "reopen", "done")):
        if (not part.startswith(prefix + start + "\n") or not part.endswith(prefix + end + "\n")
                or part.splitlines().count(f"Roster seat {seat} ready.") != 1):
            raise RuntimeError(f"Incomplete lobby lifecycle for seat {seat}")
    return first, second


def verify_reopen(output, inputs, clients):
    """Require both complete rematches before certifying either session."""
    if set(clients) != {1, 2} or len(set(clients.values())) != 2:
        raise RuntimeError("Two independent client processes required")
    directories = (output, output / "reopen")
    for seat, pid in clients.items():
        original = (output / f"lobby-{seat}.log").read_text("utf-8-sig")
        for folder, text in zip(directories, split_lobby_log(original, seat, pid)):
            (folder / f"seat-{seat}.log").write_text(text, encoding="utf-8")
    check = runpy.run_path(str(Path(__file__).with_name("verify-ds-room-tape.py")))["lobby_tapes"]
    recordings = []
    seen = set()
    for folder in directories:
        seats = {seat: folder / f"seat-{seat}" for seat in clients}
        logs = {seat: path.with_suffix(".log") for seat, path in seats.items()}
        verify_rematch_clients(logs)
        for seat, log in logs.items():
            if read_ds_match_log(log, seat, 2, 60, 1)[0] != inputs["transport"]:
                raise RuntimeError("Transport changed after returning to lobby")
            for pid in re.findall(r"^Rematch runner=\d+ pid=(\d+) start$", log.read_text("utf-8"), re.M):
                if int(pid) in seen or int(pid) in clients.values():
                    raise RuntimeError(f"Repeated runner PID across sessions: {pid}")
                seen.add(int(pid))
        verify_ds_aot(seats, 2, duel_ticks=3600, rematch=True)
        report_ds_actor_digest(verify_ds_timed(seats, 2, 60, 2, inputs["stage"]))
        recordings.append(check(folder))
    if recordings[0][0] != recordings[1][0]:
        raise RuntimeError("Profile or first VBlank changed on reopen")
    if len(seen) != 8:
        raise RuntimeError("Expected eight separate runner processes")
    for folder in directories:
        write_ds_evidence(folder, inputs, {seat: folder / f"seat-{seat}" for seat in clients})
    report = {"clients": clients, "runners": sorted(seen), "openings": recordings[0][0],
              "radio": [item[1] for item in recordings]}
    (output / "lobby.json").write_text(json.dumps(report, indent=2) + "\n", encoding="ascii")
    print("Same two clients reopened a room with fresh runners after disposal.")


def verify_rematch_clients(logs):
    # An original single-round match must end twice on the very same runners.
    seen = set()
    expected = {}
    for seat, log in sorted(logs.items()):
        lines = log.read_text(encoding="utf-8-sig").splitlines()
        for runner in (1, 2):
            rows = [line for line in lines if line.startswith(f"Rematch runner={runner} ")]
            events = [re.fullmatch(r"Rematch runner=\d+ pid=([1-9]\d*) (.+)", line) for line in rows]
            if len(events) != 4 or not all(events):
                raise RuntimeError(f"Missing rematch evidence for {seat}/{runner}")
            pid = events[0][1]
            if pid in seen or any(e[1] != pid for e in events):
                raise RuntimeError(f"Changed or reused runner PID for {seat}/{runner}")
            seen.add(pid)
            if events[0][2] != "start" or not re.fullmatch(r"reset=[1-9]\d*", events[2][2]):
                raise RuntimeError(f"Missing original round reset for {seat}/{runner}")
            for game, event in enumerate((events[1], events[3]), 1):
                result = re.fullmatch(rf"match={game} result=(2,3600,[01],[01],0,0)", event[2])
                if not result or result[1] == "2,3600,1,1,0,0" or expected.setdefault(game, result[1]) != result[1]:
                    raise RuntimeError(f"Invalid or inconsistent result in match {game} for {seat}/{runner}")
        final = [line for line in lines if line.startswith(f"Seat {seat}: ")]
        if final != [f"Seat {seat}: {expected[2]}"]:
            raise RuntimeError(f"Published result differs from the rematch on seat {seat}")
    if len(seen) != 4:
        raise RuntimeError("The rematch requires both clients and all four runners")
    print(f"Same four runners through two matches: {expected[1]} then {expected[2]}.")


def verify_ds_aot(seat_folders, seats, *, duel_ticks=None, rematch=False):
    """Check every local replica through delivery of the original result."""
    header = ("round remaining phase result rust9 rust7 miss9 miss7 "
              "entries9 entries7 tier3_9 tier3_7").split()
    for seat, folder in sorted(seat_folders.items()):
        miss = next(folder.rglob("qa-aot-miss-*.log"), None)
        if miss is not None:
            raise RuntimeError(f"Strict dispatch stopped on client {seat}: {miss}")
        for replica in range(1, seats + 1):
            logs = list(folder.rglob(f"qa-aot-seat{replica}.tsv"))
            if len(logs) != 1:
                raise RuntimeError(f"Missing or duplicate AOT log for client {seat}, replica {replica}")
            path = logs[0]
            rows = path.read_text(encoding="ascii").splitlines()
            if not rows or rows[0].split("\t") != header:
                raise RuntimeError(f"Invalid AOT header in {path}")
            previous = (0, 0)
            playing = finished = False
            last_clock = None
            game = 0
            for line, row in enumerate(rows[1:], 2):
                fields = row.split("\t")
                if len(fields) != len(header) or not all(field.isdecimal() for field in fields):
                    raise RuntimeError(f"Invalid AOT sample at {path}:{line}")
                round_no, remaining, phase, result, nine, seven, *faults = map(int, fields)
                if rematch and phase == 3 and result == seats and round_no == game + 1:
                    if last_clock != 0 or game >= 2:
                        raise RuntimeError(f"Premature rematch result at {path}:{line}")
                    game += 1
                    last_clock = None
                if (duel_ticks is not None and round_no == game and phase == 3 and result == 0
                        and not (rematch and game and last_clock is None and remaining == 0)):
                    # Multiple audit callbacks may observe the same game clock.
                    if last_clock is None:
                        valid = remaining == duel_ticks
                    else:
                        valid = remaining in (last_clock, last_clock - 1)
                    if not valid:
                        raise RuntimeError(f"Discontinuous duel clock at {path}:{line}")
                    last_clock = remaining
                if any(faults):
                    raise RuntimeError(f"Unresolved dispatch or Tier 3 use at {path}:{line}")
                if nine < previous[0] or seven < previous[1]:
                    raise RuntimeError(f"AOT counter reset at {path}:{line}")
                previous = nine, seven
                playing |= phase == 3 and remaining > 0 and result == 0
                finished = phase == 3 and result == seats
            if rematch and (game != 2 or round_no != 2):
                raise RuntimeError(f"Missing either original rematch result in {path}")
            if duel_ticks is not None and not rematch and last_clock != 0:
                raise RuntimeError(f"Missing duel clock through zero in {path}")
            if not playing or not finished or min(previous) == 0:
                raise RuntimeError(f"Incomplete strict DS run in {path}")
            print(f"Client {seat}, replica {replica}: ARM9 {previous[0]}, ARM7 {previous[1]} Rust "
                  "instructions, no Tier 3 or unresolved dispatch through the result.")


def report_ds_actor_digest(frames):
    evidence = json.dumps(sorted(frames.items()), separators=(",", ":")).encode("ascii")
    print(f"DS original actor state SHA-256: {sha256(evidence).hexdigest()}")


def verify_ds_duel(seat_folders, stage=None):
    timeline = verify_ds_timed(seat_folders, 2, 60, 1, stage, world_positions=stage == 2)
    frames = {clock: actors for (_, clock), actors in timeline.items()}
    knockout = max(clock for clock, actors in frames.items() if actors[2] == 0)
    respawn = max(clock for clock, actors in frames.items() if clock < knockout and actors[2] > 0)
    print(f"Verified {len(frames)} original clock samples for seats {', '.join(map(str, seat_folders))}, "
          f"with knockout at {knockout}, respawn at {respawn}, and timed finish at 0.")
    report_ds_actor_digest(timeline)


def read_ds_match_log(log, seat, seats, seconds, rounds):
    transcript = log.read_text(encoding="utf-8-sig", errors="replace")
    prefix = rf"^Seat {seat} "
    if not re.search(prefix + r"entered the original match with local DS replicas\.$", transcript, re.MULTILINE):
        raise RuntimeError(f"Seat {seat} did not record a synchronized DS match in {log}.")
    values = []
    for pattern in (r"opened the game session over (WebRTC|WebSocket)\.", r"started in ([0-9]+[.,][0-9]+) seconds\.",
                    r"ran the match in ([0-9]+[.,][0-9]+) seconds\."):
        matches = re.findall(prefix + pattern + "$", transcript, re.MULTILINE)
        if len(matches) != 1:
            raise RuntimeError(f"Missing or repeated transport or timing in {log}.")
        values.append(matches[0])
    results = re.findall(rf"^Seat {seat}: (\d+(?:,\d+){{5}})$", transcript, re.MULTILINE)
    if len(results) != 1:
        raise RuntimeError(f"Expected one original DS result for seat {seat} in {log}.")
    result = tuple(map(int, results[0].split(",")))
    if (result[:2] != (seats, seconds * rounds * 60)
            or sum(result[2:2 + seats]) > rounds or any(result[2 + seats:])):
        raise RuntimeError(f"Invalid timed DS result for seat {seat} in {log}: {result}.")
    return (*values, result)


def check_saved_inputs(output, seats, args):
    inputs = json.loads((output / "inputs.json").read_text(encoding="ascii"))
    report = json.loads((output / "verified.json").read_text(encoding="ascii"))
    if inputs != report["inputs"]:
        raise RuntimeError(f"Changed DS input manifest in {output}")
    actual = (inputs["seats"], inputs["stage"], inputs["rounds"], inputs["seconds"])
    expected = (args.seats, args.ds_stage, args.ds_rounds, args.ds_seconds)
    if actual != expected:
        raise RuntimeError(f"DS match rules differ in {output}: {actual} versus {expected}")
    local = inputs["local_seat"]
    if set(seats) != (set(range(1, args.seats + 1)) if local is None else {local}):
        raise RuntimeError(f"Unexpected DS seat ownership in {output}")
    if report["traces"] != ds_trace_hashes(inputs, seats):
        raise RuntimeError(f"Changed DS trace in {output}")
    return inputs


def check_boot_reference(directory, hashes):
    """Recheck the original captures so a stale comparison.json cannot pass by itself."""
    boot = runpy.run_path(str(Path(__file__).with_name("verify-ds-recomp-boot.py")))

    def read(path):
        return json.loads((directory / path).read_text(encoding="ascii"))

    inputs = read("inputs.json")
    for name in ("runner", "rom", "save"):
        if not hashes[name] or inputs["sha256"][name] != hashes[name]:
            raise RuntimeError(f"DS {name} differs between boot and room")
    count = inputs["expected_frames"]
    # Runs may include extra frames after the slot confirmation.
    confirms = [int(frame) for frame, events in inputs["inputs"].items()
                if int(frame) >= 1491 and ["keys", {"mask": 0xffe}] in events]
    if len(confirms) != 1:
        raise RuntimeError("Missing or repeated wireless slot confirmation")
    timeline = json.loads(json.dumps(boot["wireless_entry_inputs"](count, confirms[0] - 1491)))
    if inputs["inputs"] != timeline:
        raise RuntimeError("Expected the ALKJ wireless entry replay")
    compiled = read("compiled/boot.json")
    interpreted = read("interpreted/boot.json")
    boot["check_split_reference"](compiled, interpreted, inputs["sha256"])
    pcm = boot["check_aot"](compiled, interpreted, count)
    result = boot["compare"](compiled, interpreted)
    saved = read("comparison.json")
    rust_counts = boot["rust_reference_counts"](compiled, interpreted)
    if "rust_reference_counts_match" in saved and saved["rust_reference_counts_match"] != rust_counts:
        raise RuntimeError("Stale Rust/reference instruction counts")
    counters = {k: v for k, v in compiled["dispatch"].items() if k.startswith(("rust_insns", "unresolved"))}
    if (saved["coverage"] != compiled["coverage"] or saved["aot"] != counters
            or pcm is not None or not (result["native_path_exercised"] or rust_counts) or not result["registers_match"]
            or result["first_screen_difference"] is not None or result["first_cycle_difference"] is not None
            or any(saved[k] != v for k, v in result.items())
            or saved["first_pcm_difference"] is not None or saved["stereo_samples"] != compiled["pcm"][-1][0]
            or saved["final_screen_hashes"] != compiled["frames"][-1]
            or saved.get("expected_final_screen_hashes", compiled["frames"][-1]) != compiled["frames"][-1]):
        raise RuntimeError("DS wireless boot comparison failed or is stale")
    reference = "separate reference" if inputs["sha256"].get("reference_runner") else "same runner"
    print(f"Verified {count} boot frames against forced interpretation ({reference}, same ROM and save).")


def compare_ds_outputs(argv):
    parser = argparse.ArgumentParser(description="Compare saved output from one timed DS match across devices.")
    parser.add_argument("--ds-strict-aot", action="store_true",
                        help="recheck recorded strict manifests, traces and replica counters")
    parser.add_argument("--ds-boot-reference", type=Path,
                        help="also recheck a strict --wireless-entry capture on the same build")
    parser.add_argument("outputs", nargs="+", type=Path, help="output roots from the same match")
    parser.add_argument("--seats", type=int, choices=range(2, 5), required=True)
    parser.add_argument("--ds-rounds", type=int, choices=(1, 3, 5), default=1)
    parser.add_argument("--ds-seconds", type=int, choices=(60, 120, 180), default=60)
    parser.add_argument("--ds-stage", type=int, choices=range(3), required=True)
    parser.add_argument("--ds-world-positions", action="store_true", help="also compare the recorded world coordinates")
    parser.add_argument("--ds-cost-profile", action="store_true", help="also report per-device timing from the first round")
    args = parser.parse_args(argv)
    if args.ds_cost_profile and args.ds_seconds != 60:
        parser.error("--ds-cost-profile requires a 60-second round")
    logs = {}
    for output in args.outputs:
        candidates = sorted(output.glob("seat-*.log"))
        if not candidates:
            raise RuntimeError(f"No seat logs found in {output}. Supply the verification output root.")
        for candidate in candidates:
            match = re.fullmatch(r"seat-([1-4])\.log", candidate.name)
            if match is None:
                raise RuntimeError(f"Unexpected seat log name: {candidate}.")
            seat = int(match[1])
            if seat in logs:
                raise RuntimeError(f"Duplicate output for seat {seat}: {logs[seat]} and {candidate}.")
            logs[seat] = candidate
    expected = set(range(1, args.seats + 1))
    if logs.keys() != expected:
        raise RuntimeError(f"Expected seats {sorted(expected)}, found {sorted(logs)}.")
    strict = args.ds_strict_aot or args.ds_boot_reference is not None
    rematch = False
    if strict:
        common = None
        for output in args.outputs:
            folders = {i: log.with_suffix("") for i, log in logs.items() if log.parent == output}
            inputs = check_saved_inputs(output, folders, args)
            rematch = inputs.get("rematch", False)
            hashes = inputs["sha256"]
            identity = (hashes["runner"], hashes["rom"], hashes["save"], hashes["checkpoints"],
                        inputs["duel"], inputs["transport"], rematch)
            if common is not None and identity != common:
                raise RuntimeError("DS strict runs have different inputs or transports")
            common = identity
        if args.ds_boot_reference is not None:
            check_boot_reference(args.ds_boot_reference, hashes)
        verify_ds_aot({i: log.with_suffix("") for i, log in logs.items()}, args.seats,
                      duel_ticks=3600 if inputs["duel"] or rematch else None, rematch=rematch)
        if rematch:
            verify_rematch_clients(logs)
        if inputs["duel"] and args.ds_stage == 2:
            args.ds_world_positions = True
    reference = None
    for seat, log in sorted(logs.items()):
        transport, opening, gameplay, result = read_ds_match_log(log, seat, args.seats, args.ds_seconds, args.ds_rounds)
        if strict and transport != inputs["transport"]:
            raise RuntimeError(f"DS seat {seat} used a different transport")
        if reference is None:
            reference = transport, result
        elif reference != (transport, result):
            raise RuntimeError(f"Transport or original DS result differs on seat {seat}: {transport}, {result}.")
        print(f"Seat {seat}: {transport}, original result {result}, start {opening}s, match {gameplay}s.")
    frames = verify_ds_timed({seat: log.with_suffix("") for seat, log in logs.items()},
                            args.seats, args.ds_seconds, 2 if rematch else args.ds_rounds, args.ds_stage, args.ds_world_positions)
    print(f"All {args.seats} seats agree on the result and {len(frames)} original clock samples "
          f"across {args.seats ** 2} DS runners.")
    report_ds_actor_digest(frames)
    if args.ds_cost_profile:
        for seat, log in sorted(logs.items()):
            report_ds_seat_timing(log, args.seats)


def udp_profile(value):
    parts = value.split(",")
    if len(parts) not in (3, 4):
        raise argparse.ArgumentTypeError("expected EVERY,DELAY_MS,JITTER_MS[,BURST]")
    try:
        every, delay, jitter = map(int, parts[:3])
        burst = int(parts[3]) if len(parts) == 4 else 1
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected EVERY,DELAY_MS,JITTER_MS[,BURST]") from error
    if every < 0 or every == 1 or every >= 2**64 or not 0 <= jitter <= delay <= 1000:
        raise argparse.ArgumentTypeError("use EVERY=0 or >=2 and 0 <= JITTER_MS <= DELAY_MS <= 1000")
    if burst < 1 or (every == 0 and burst != 1) or (every and burst >= every):
        raise argparse.ArgumentTypeError("use 1 <= BURST < EVERY, or BURST=1 with no loss")
    return (every, delay, jitter) if burst == 1 else (every, delay, jitter, burst)


def verify_udp_profile(transcript, seat, profile):
    every, delay, jitter, *burst_size = profile
    burst = burst_size[0] if burst_size else 1
    _, _, gameplay = transcript.partition(f"Seat {seat} started in ")
    sockets = {}
    for address, attempted, dropped, delay_seen, jitter_seen, burst_seen in re.findall(
            r"^BOKSOL UDP QA (\S+) attempted=(\d+) dropped=(\d+) delay_ms=(\d+) jitter_ms=(\d+)(?: burst=(\d+))?$",
            gameplay, re.MULTILINE):
        attempts, losses = int(attempted), int(dropped)
        if (int(delay_seen), int(jitter_seen), int(burst_seen or 1)) != (delay, jitter, burst):
            raise RuntimeError(f"Unexpected UDP test profile on seat {seat}.")
        if attempts > sockets.get(address, (0, 0))[0]:
            sockets[address] = attempts, losses
    attempted = sum(stats[0] for stats in sockets.values())
    dropped = sum(stats[1] for stats in sockets.values())
    if not attempted or (every and not dropped):
        raise RuntimeError(f"No applied UDP test profile in gameplay on seat {seat}. Check the verifier's transport DLL.")
    for attempts, losses in sockets.values():
        expected = 0
        if every:
            complete, remainder = divmod(attempts, every)
            expected = complete * burst + max(0, remainder - (every - burst))
        if losses != expected:
            raise RuntimeError(f"Unexpected UDP loss counters on seat {seat}.")
    print(f"Seat {seat} UDP profile accounted for {dropped}/{attempted} datagrams dropped.")


def read_arm7_dispatch_cost(before, after, frames, trace):
    if before is None and after is None:
        return None
    if before is None or after is None or after["modulus"] != before["modulus"]:
        raise RuntimeError(f"Inconsistent DS dispatch sampling in {trace}.")
    if not after["modulus"]:
        return None

    start, finish = (next(cpu["classes"] for cpu in snapshot["cpus"] if cpu["cpu"] == "arm7")
                     for snapshot in (before, after))
    estimated_ns = events_measured = events_total = 0
    for name, counters in finish.items():
        elapsed, samples, events = (counters[key] - start[name][key] for key in ("ns", "samples", "events"))
        if not 0 <= samples <= events or elapsed < 0:
            raise RuntimeError(f"Invalid ARM7 dispatch counters for {name} in {trace}.")
        events_total += events
        if samples:
            estimated_ns += elapsed * events / samples
            events_measured += events
    if not events_measured:
        return None
    return estimated_ns / frames / 1e6, events_measured / events_total


def read_ds_native_cost(trace):
    snapshots = []
    for row in trace.read_text(encoding="ascii").splitlines():
        *counters, profiles = row.split("\t", 5)
        profile, _, dispatch = profiles.partition("\t")
        snapshots.append((tuple(map(int, counters)), json.loads(profile), json.loads(dispatch) if dispatch else None))
    if len(snapshots) != 2 or [counters[0] for counters, _, _ in snapshots] != [3540, 2940]:
        raise RuntimeError(f"Expected the two first-round clock samples in {trace}.")

    (start, before, dispatch_start), (finish, after, dispatch_finish) = snapshots
    frames, scheduler_ns, wireless_us, timeouts = (b - a for a, b in zip(start[1:], finish[1:]))
    rounds = after["rounds"] - before["rounds"]
    sampled = after["sampled_rounds"] - before["sampled_rounds"]
    if frames <= 0 or scheduler_ns <= 0 or wireless_us < 0 or timeouts < 0 or not 0 < sampled <= rounds:
        raise RuntimeError(f"Invalid DS native cost counters in {trace}.")

    costs = []
    for name in ("exec_arm7", "tier3_arm7", "raster2d"):
        bucket = after["buckets"][name]
        elapsed = bucket["ns"] - before["buckets"][name]["ns"]
        if elapsed < 0:
            raise RuntimeError(f"Invalid DS native cost bucket {name} in {trace}.")
        scale = 1 if bucket["exact"] else rounds / sampled
        costs.append(elapsed * scale / frames / 1e6)
    dispatch = read_arm7_dispatch_cost(dispatch_start, dispatch_finish, frames, trace)
    return (frames, scheduler_ns / frames / 1e6, wireless_us / frames / 1e3, *costs, timeouts), dispatch


def report_ds_seat_timing(log, seats):
    text = log.read_text(encoding="utf-8-sig", errors="replace")
    rows = re.findall(r"^DS input wait runner=(\d+) count=(\d+) ticks=(\d+) frequency=(\d+)$", text, re.MULTILINE)
    if sorted(int(row[0]) for row in rows) != list(range(1, seats + 1)):
        raise RuntimeError(f"Expected one input wait sample per runner in {log}.")
    for runner, count, ticks, frequency in sorted(tuple(map(int, row)) for row in rows):
        traces = list(log.with_suffix("").rglob(f"qa-native-cost-seat{runner}.tsv"))
        if len(traces) != 1 or frequency <= 0 or bool(count) != bool(ticks):
            raise RuntimeError(f"Invalid cost or input wait counters for runner {runner} in {log}.")
        costs, _ = read_ds_native_cost(traces[0])
        frames, scheduler, wireless = costs[:3]
        timeouts = costs[-1]
        if wireless > scheduler:
            raise RuntimeError(f"Wireless receive time exceeds scheduler time in {traces[0]}.")
        input_ms = ticks * 1000 / frequency
        print(f"{log.stem} runner {runner}: {frames} VBlanks, native scheduler excluding local wireless "
              f"{scheduler - wireless:.3f} ms/VBlank, local wireless receive {wireless:.3f} ms/VBlank "
              f"({timeouts} timeouts), input wait {input_ms:.3f} ms across {count} waits "
              f"({input_ms / frames:.3f} ms/VBlank).")


def read_ds_arm7_pcs(trace):
    if not trace.is_file():
        raise RuntimeError(f"Missing {trace}. Install the DS runner with ARM7 PC sampling.")
    counts = Counter()
    for row in trace.read_text(encoding="ascii").splitlines():
        address, thumb, hits = row.split("\t")
        pc, mode, count = int(address, 16), int(thumb), int(hits)
        if mode not in (0, 1) or pc % (2 if mode else 4) or count <= 0 or (pc, mode) in counts:
            raise RuntimeError(f"Invalid ARM7 instruction sample in {trace}.")
        counts[pc, mode] = count
    return counts


def report_ds_native_cost(output, seats, player_seats=None, *, arm7_pcs=False):
    visible, background = [], []
    sampled_pcs = Counter()
    players = range(1, seats + 1) if player_seats is None else player_seats
    for player in players:
        for runner in range(1, seats + 1):
            traces = list((output / f"seat-{player}").rglob(f"qa-native-cost-seat{runner}.tsv"))
            if len(traces) != 1:
                raise RuntimeError(f"Expected one cost trace for runner {runner} on seat {player}. "
                                   "Install the DS cost-profiling runner and matching checkpoints.")
            group = visible if player == runner else background
            group.append(read_ds_native_cost(traces[0]))
            if arm7_pcs:
                sampled_pcs.update(read_ds_arm7_pcs(traces[0].with_name(f"qa-arm7-pcs-seat{runner}.tsv")))

    for label, group in (("Visible", visible), ("Background", background)):
        frames, scheduler, wireless, arm7, interpreter, raster, timeouts = map(
            median, zip(*(cost for cost, _ in group)))
        print(f"{label} native medians over {len(group)} runners. {frames:.1f} VBlanks, scheduler {scheduler:.2f} ms/VBlank, "
              f"including {wireless:.2f} ms/VBlank in local wireless receive. ARM7 execution outside the interpreter {arm7:.2f}, "
              f"ARM7 interpreter {interpreter:.2f}, 2D raster {raster:.2f} ms/VBlank. "
              f"Local wireless receive timeouts per runner {timeouts:.1f}.")
        dispatch_costs = [dispatch for _, dispatch in group if dispatch is not None]
        if dispatch_costs:
            dispatch_ms, coverage = map(median, zip(*dispatch_costs))
            print(f"{label} ARM7 dispatcher estimate over {len(dispatch_costs)} runners: "
                  f"{dispatch_ms:.2f} ms/VBlank from classes covering {coverage:.1%} of dispatch events.")
    if arm7_pcs:
        total = sum(sampled_pcs.values())
        print(f"ARM7 interpreter: {total} samples over {len(visible) + len(background)} runners.")
        for (pc, mode), hits in sampled_pcs.most_common(10):
            print(f"  0x{pc:08x} {'Thumb' if mode else 'ARM'} {hits} samples ({hits / total:.2%}).")


def main():
    parser = argparse.ArgumentParser(
        description="Verify an original boksol match with each client in its own process.",
        epilog="Use --compare-ds-outputs --help to compare saved DS output across devices.")
    parser.add_argument("server", type=relay_target, help="local relay executable or an existing ws:// or wss:// room URI")
    for name in ("client", "client_root", "rom", "save"):
        parser.add_argument(name, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("output", type=lambda value: Path(value).resolve())
    parser.add_argument("--guest-client", type=lambda value: Path(value).resolve(strict=True),
                        help="use another executable for the guest seats to check mixed clients")
    parser.add_argument("--seats", type=int, choices=range(2, 5), required=True)
    parser.add_argument("--seat", type=int, choices=range(1, 5), help="launch only this seat in an existing relay room")
    parser.add_argument("--code", help="shared room code when connecting to an existing relay")
    parser.add_argument("--transport", choices=("WebRTC", "WebSocket"), default="WebRTC")
    parser.add_argument("--relay-delay-ms", type=int, default=0,
                        help="delay traffic in each direction between a client and the local WebSocket relay")
    parser.add_argument("--rtc-udp-profile", type=udp_profile, metavar="EVERY,DELAY_MS,JITTER_MS[,BURST]",
                        help="apply the test transport's consecutive UDP losses per interval and egress delay")
    parser.add_argument("--ds-cost-profile", action="store_true",
                        help="report original DS native costs from first-round clock 3540 through 2940")
    parser.add_argument("--ds-strict-aot", action="store_true",
                        help="require Rust execution and zero misses on all local replicas through settlement")
    parser.add_argument("--ds-arm7-pcs", action="store_true", help="report interpreted ARM7 PCs in the DS cost window")
    mode_options = parser.add_mutually_exclusive_group()
    mode_options.add_argument("--ready", action="store_true", help="require the GBA checkpoint that starts inside the match")
    mode_options.add_argument("--gba-active", action="store_true", help="require a ready Japanese U32J match and verify scripted four-seat input")
    mode_options.add_argument("--compatible-ds", action="store_true", help="require the installed compatible DS core")
    mode_options.add_argument("--ds-seed-pipe", action="store_true", help="exercise original DS seed writes over BKSDS03")
    mode_options.add_argument("--ds-replicas", action="store_true", help="require the synchronized local DS rooms")
    mode_options.add_argument("--ds-duel", action="store_true", help="verify an ordinary synchronized DS duel with a winner")
    mode_options.add_argument("--ds-cost-window", action="store_true",
                              help="sample the first DS countdown window and close the test room")
    parser.add_argument("--ds-rounds", type=int, choices=(1, 3, 5), help="set the DS host's number of rounds")
    parser.add_argument("--ds-seconds", type=int, choices=(60, 120, 180), help="set the DS host's time per round")
    parser.add_argument("--ds-reopen", action="store_true",
                        help="dispose and open another synchronized DS room in the same clients")
    parser.add_argument("--ds-rematch", action="store_true",
                        help="play two 60-second single-round matches without closing the local DS room")
    parser.add_argument("--ds-audit-timed", action="store_true",
                        help="verify original replica actor samples in full timed rounds or the cost window")
    parser.add_argument("--ds-stage", type=int, choices=range(3), help="verify original DS stage 0, 1 or 2")
    args = parser.parse_args()
    external = isinstance(args.server, str)
    if external:
        if args.seat is None or args.seat > args.seats or not args.code:
            parser.error("an existing relay URI requires --code and --seat within --seats")
        if args.relay_delay_ms:
            parser.error("--relay-delay-ms requires a local relay executable")
    elif args.seat is not None or args.code is not None:
        parser.error("--seat and --code require an existing relay URI")
    if args.gba_active and args.seats != 4:
        parser.error("--gba-active requires --seats 4")
    if (args.ready or args.gba_active) and (args.ds_rounds is not None or args.ds_seconds is not None):
        parser.error("--ds-rounds and --ds-seconds apply to a DS room")
    if args.ds_reopen and (not args.ds_rematch or not args.ds_strict_aot):
        parser.error("--ds-reopen requires --ds-rematch and --ds-strict-aot")
    if args.ds_rematch and (external or not args.ds_replicas or not args.ds_audit_timed
                            or args.seats != 2 or args.ds_rounds not in (None, 1)
                            or args.ds_seconds not in (None, 60) or args.ds_cost_profile
                            or args.ds_cost_window or args.ds_duel):
        parser.error("--ds-rematch requires local --ds-replicas --ds-audit-timed, two seats, 1 round, 60s")
    if args.ds_duel and (args.seats != 2 or args.ds_rounds not in (None, 1) or args.ds_seconds not in (None, 60)):
        parser.error("--ds-duel requires two seats and one 60-second round")
    if args.ds_cost_window and (args.ds_rounds not in (None, 1) or args.ds_seconds not in (None, 60)):
        parser.error("--ds-cost-window requires one 60-second round")
    if args.ds_audit_timed and not (args.ds_replicas or args.ds_cost_window):
        parser.error("--ds-audit-timed requires --ds-replicas or --ds-cost-window")
    if args.ds_stage is not None and not (args.ds_audit_timed or args.ds_duel):
        parser.error("--ds-stage requires --ds-audit-timed or --ds-duel")
    if args.ds_duel and args.ds_stage == 0:
        parser.error("--ds-duel supports stage 1 (woodland) or 2 (factory)")
    if args.ds_cost_profile and (not (args.ds_replicas or args.ds_duel or args.ds_cost_window) or
                                 args.ds_seconds not in (None, 60)):
        parser.error("--ds-cost-profile requires a synchronized DS mode and a 60-second time limit")
    if args.ds_strict_aot and not (args.ds_duel or (args.ds_audit_timed and args.ds_replicas)):
        parser.error("--ds-strict-aot requires --ds-duel or --ds-replicas --ds-audit-timed")
    if args.ds_arm7_pcs and not (args.ds_cost_profile or args.ds_cost_window):
        parser.error("--ds-arm7-pcs requires --ds-cost-profile or --ds-cost-window")
    if args.relay_delay_ms < 0 or (args.relay_delay_ms and args.transport != "WebSocket"):
        parser.error("--relay-delay-ms must be nonnegative and requires --transport WebSocket")
    if args.rtc_udp_profile and args.transport != "WebRTC":
        parser.error("--rtc-udp-profile requires --transport WebRTC")
    args.output.mkdir(parents=True)
    if args.ds_strict_aot:
        if args.ds_stage is None:
            args.ds_stage = 1 if args.ds_duel else 0
        inputs = ds_run_inputs(args)
        (args.output / "inputs.json").write_text(json.dumps(inputs, indent=2) + "\n", encoding="ascii")
    environment = os.environ.copy()
    environment.pop("BOKSOL_TEST_DS_REMATCH", None)
    if args.ds_rematch:
        environment["BOKSOL_TEST_DS_REMATCH"] = "1"
    if not external:
        environment["BOKSOL_LISTEN"] = "127.0.0.1:0"
        environment.pop("BOKSOL_ICE_SERVERS", None)
    if args.rtc_udp_profile:
        environment["BOKSOL_TEST_UDP_PROFILE"] = ",".join(map(str, args.rtc_udp_profile))
    if args.ds_cost_profile or args.ds_cost_window:
        environment["BOKSOL_TEST_DS_NATIVE_COST"] = "1"
        environment["NDS_PROFILE_EMU"] = "31"
        environment.setdefault("NDS_PROFILE_DISPATCH", "1009")
    if args.ds_arm7_pcs:
        environment["BOKSOL_TEST_DS_ARM7_PC"] = "1"
    if args.ds_strict_aot:
        environment["BOKSOL_DS_STRICT"] = "1"
        environment.pop("BOKSOL_DS_COLLECT", None)
        environment.pop("NDS_FORCE_TIER3", None)
    if args.ds_duel or args.ds_audit_timed:
        environment["BOKSOL_TEST_DS_ROUND_AUDIT"] = "1"
    if args.ds_duel and args.ds_stage == 2:
        environment["BOKSOL_TEST_DS_ACTOR_POSITIONS"] = "1"
    if args.transport == "WebSocket":
        environment["BOKSOL_ICE_SERVERS"] = "invalid relay test"
    code = args.code if external else secrets.token_hex(5).upper()
    environment.pop("BOKSOL_TEST_DS_REOPEN", None)
    if args.ds_reopen:
        environment["BOKSOL_QA_TAPE"] = "record"
        environment["BOKSOL_TEST_DS_REOPEN"] = secrets.token_hex(5).upper()
        reopened = args.output / "reopen"
        reopened.mkdir()
        (reopened / "inputs.json").write_bytes((args.output / "inputs.json").read_bytes())
    player_seats = (args.seat,) if external else tuple(range(1, args.seats + 1))

    with ExitStack() as stack:
        uri = args.server
        if not external:
            start_process = runpy.run_path(str(Path(__file__).with_name("verify-ds-recomp-relay.py")))["start_process"]
            server = stack.enter_context(start_process([args.server], args.output / "server.log", environment))
            endpoint = server("boksol relay listening on ").rsplit(" ", 1)[1]
            if args.relay_delay_ms:
                proxy = stack.enter_context(start_process(
                    [sys.executable, Path(__file__).with_name("delay-websocket.py"),
                     endpoint.rsplit(":", 1)[1], str(args.relay_delay_ms)],
                    args.output / "relay-delay.log", environment))
                endpoint = proxy("Delayed relay listening on ").rsplit(" ", 1)[1]
            uri = f"ws://{endpoint}/v1/room"
        mode = next((name for enabled, name in (
            (args.compatible_ds, "compatible"), (args.ready, "ready"), (args.gba_active, "gba-active"),
            (args.ds_seed_pipe, "seed-pipe"),
            (args.ds_replicas, "replicas"), (args.ds_duel, "ds-duel"), (args.ds_cost_window, "ds-cost-window"),
        ) if enabled), "direct")
        rules = [] if args.ds_rounds is None else [str(args.ds_rounds)]
        if args.ds_seconds is not None:
            rules = [str(args.ds_rounds or 1), str(args.ds_seconds)]
        if args.ds_stage is not None:
            rules = [str(args.ds_rounds or 1), str(args.ds_seconds or 60), str(args.ds_stage)]
        players = []
        deadline = monotonic() + max(480, 3 * (args.ds_seconds or 60) * (args.ds_rounds or 1) + 60)
        if args.ds_reopen:
            deadline += 480
        for seat in player_seats:
            client = args.guest_client if seat != 1 and args.guest_client else args.client
            folder = args.output / f"seat-{seat}"
            log = args.output / f"seat-{seat}.log"
            if args.ds_reopen:
                folder = reopened / folder.name
                log = args.output / f"lobby-{seat}.log"
            with log.open("wb") as output:
                process = subprocess.Popen(
                    [client, uri, args.client_root, args.rom, args.save,
                     folder, str(args.seats), mode, args.transport, str(seat), code, *rules],
                    env=environment, stdout=output, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            stack.callback(stop_process, process)
            players.append((seat, process, log))
            wait_for_seat(process, log, seat)
            if external:
                print(f"Roster seat {seat} ready. Match log: {log}", flush=True)

        for seat, process, log in players:
            try:
                result = process.wait(timeout=max(0, deadline - monotonic()))
            except subprocess.TimeoutExpired as error:
                raise RuntimeError(f"Seat {seat} did not finish the verification. Read {log}.") from error
            transcript = log.read_text(encoding="utf-8-sig", errors="replace")
            print(transcript, end="")
            if result != 0:
                raise RuntimeError(f"Seat {seat} failed. Read {log}.")
            if args.rtc_udp_profile:
                verify_udp_profile(transcript, seat, args.rtc_udp_profile)

    if args.ds_reopen:
        if ds_run_inputs(args) != inputs:
            raise RuntimeError("DS input files changed during verification")
        verify_reopen(args.output, inputs, {seat: process.pid for seat, process, _ in players})
        return
    seat_folders = {seat: args.output / f"seat-{seat}" for seat in player_seats}
    if args.ds_strict_aot:
        verify_ds_aot(seat_folders, args.seats, duel_ticks=3600 if args.ds_duel or args.ds_rematch else None,
                      rematch=args.ds_rematch)
    if args.ds_duel:
        verify_ds_duel(seat_folders, args.ds_stage)
    if args.ds_rematch:
        verify_rematch_clients({i: args.output / f"seat-{i}.log" for i in player_seats})
    if args.ds_audit_timed:
        frames = verify_ds_timed(seat_folders, args.seats, args.ds_seconds or 60,
                                 2 if args.ds_rematch else args.ds_rounds or 1, args.ds_stage,
                                 last_clock=2940 if args.ds_cost_window else 0)
        scope = "from 3540 through 2940" if args.ds_cost_window else "and the timed finish of every round"
        print(f"Verified {len(frames)} original clock samples on {len(player_seats) * args.seats} DS runners {scope}.")
        report_ds_actor_digest(frames)
    if args.ds_cost_profile or args.ds_cost_window:
        report_ds_native_cost(args.output, args.seats, player_seats, arm7_pcs=args.ds_arm7_pcs)
    if args.ds_strict_aot:
        if ds_run_inputs(args) != inputs:
            raise RuntimeError("DS input files changed during verification")
        write_ds_evidence(args.output, inputs, seat_folders)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--compare-ds-outputs"]:
        compare_ds_outputs(sys.argv[2:])
    else:
        main()
