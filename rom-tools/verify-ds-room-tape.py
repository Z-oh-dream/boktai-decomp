# SPDX-License-Identifier: MPL-2.0
"""Replay both ALKJ local radios of each client against a forced interpreter."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import runpy
import shutil
from struct import unpack
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inspect_tape(path, seat, rematch, radio=None, *, opening=None):
    """Independent framing check. Never trust a trace-supplied size for a read."""
    with path.open("rb") as f:
        first_frame = None

        def take(n):
            data = f.read(n)
            require(len(data) == n, f"Truncated tape at {f.tell()}")
            if first_frame is not None:
                first_frame.update(data)
            return data

        def expect(data):
            require(take(len(data)) == data, f"Unexpected event at {f.tell()}")

        magic, index, count, flags = unpack("<4sIII", take(16))
        require((magic, index, count) == (b"BKT2", seat, 2), "Wrong tape or replica")
        require(flags & ~31 == 0 and flags & 1 and bool(flags & 4) == rematch, "Wrong room mode")
        expect(b"I")
        take(9)
        if flags & 16:
            expect(b"I")
            take(4)
        frames = pcm = sent = received = 0
        results = []
        in_result = False
        previous = [0, 0]
        while True:
            if frames == 0 and opening is not None:
                first_frame = sha256()
            event = take(1)
            if event == b"Z":
                require(not f.read(1), "Trailing data")
                break
            require(event == b"I", "Expected input")
            request = take(12)
            require(request[:2] == b"\x01\x00", "Expected one VBlank")
            expect(b"I")
            take(32)
            tag = take(1)
            while tag != b"A":
                if tag == b"D":
                    while size := int.from_bytes(take(4), "little"):
                        require(28 <= size <= 28 + 0x948, "Invalid radio datagram")
                        data = take(size)
                        if radio is not None:
                            radio["rx"].append(sha256(data).digest())
                        received += 1
                elif tag == b"W":
                    require(take(1) in (b"\x00", b"\x01"), "Invalid wait flag")
                elif tag == b"T":
                    peer, size = unpack("<II", take(8))
                    require(peer == 2 - seat and 28 <= size <= 29 + 0x948, "Invalid transmission")
                    data = take(size)
                    if radio is not None:
                        radio["tx"].append(sha256(data).digest())
                    sent += 1
                else:
                    raise ValueError(f"Invalid event {tag} at frame {frames + 1}")
                tag = take(1)
            while tag == b"A":
                count = int.from_bytes(take(4), "little")
                require(count <= 2048, "Invalid PCM length")
                pcm += count
                take(32)
                tag = take(1)
            require(tag == b"F", "Missing frame state")
            state = unpack("<7I", take(28))
            if state[1] and not in_result:
                results.append(list(state[1:]))
            in_result = bool(state[1])
            take(36 + 4 + 18 * 8)  # seeds, original round, scheduler + device counters
            for cpu in range(2):
                take(45 * 4 + 5)  # ArmCpuState and scheduler flags
                retired = int.from_bytes(take(8), "little")
                require(retired > 0 and retired >= previous[cpu], "Invalid CPU counter")
                previous[cpu] = retired
                take(32)
            if frames == 0 and opening is not None:
                # Include the input, radio polls, PCM and all state observations.
                # Skip the per-session relay registration before the first VBlank.
                opening.append(first_frame.hexdigest())
                first_frame = None
            frames += 1
        require(all((frames, sent, received, pcm)), "Empty recording")
        require(len(results) == 1 + int(rematch) and in_result, "Missing original settlement")
        return dict(flags=flags, frames=frames, pcm=pcm, rx=received, tx=sent,
                    results=results, instructions=previous)


def read_drain(path, seat, summary):
    """Only validated post-result radio, separate from BKT2 replay inputs."""
    result = {"tx": [], "rx": []}
    with path.open("rb") as f:
        header = f.read(20)
        require(len(header) == 20 and unpack("<4sIIII", header) ==
                (b"BKD1", seat, summary["frames"], summary["rx"], summary["tx"]), "Wrong drain header")
        while direction := f.read(1):
            size = f.read(4)
            require(direction in (b"T", b"D") and len(size) == 4, "Invalid drain record")
            length = int.from_bytes(size, "little")
            require(28 <= length <= 28 + 0x948, "Invalid drain packet length")
            data = f.read(length)
            sender = seat - 1 if direction == b"T" else 2 - seat
            require(len(data) == length and int.from_bytes(data[4:8], "little") == sender
                    and int.from_bytes(data[12:16], "little") == length - 28, "Invalid drain packet")
            result["tx" if direction == b"T" else "rx"].append(sha256(data).digest())
    return result


def match_drain(sent, received, late_sent, late_received):
    # Neither side may drop an observation through its own result. Compare
    # the entire shared prefix, including any packets observed by both drains.
    tx, rx = sent + late_sent, received + late_received
    common = min(len(tx), len(rx))
    require(common >= max(len(sent), len(received)), "Missing settlement packet")
    require(tx[:common] == rx[:common], "Radio content or order differs")
    # Each BKD1 begins at its own replica's settlement. There is no shared
    # timestamp establishing the order of a send and the peer's settlement.
    return dict(tx=len(sent), rx=len(received), matched=common,
                tx_after_sender_result=len(late_sent), rx_after_receiver_result=len(late_received),
                unmatched_tx=len(tx) - common, unmatched_rx=len(rx) - common)


def check_radio_evidence(current, saved):
    """Compare full lobby evidence, including the original lobby.json counts."""
    if current == saved:
        return
    # Project the newly computed facts into the old schema. Never discard or
    # overwrite fields supplied by the archive, including tape and drain hashes.
    legacy = {}
    for key, evidence in current.items():
        c = evidence["packets"]
        counts = dict(tx=c["tx"], rx=c["rx"], late_tx=c["tx_after_sender_result"],
                      late_rx=c["rx_after_receiver_result"], matched=c["matched"],
                      unmatched_after_both_results=c["unmatched_tx"] + c["unmatched_rx"])
        legacy[key] = dict(evidence, packets=counts)
    require(legacy == saved, "Changed radio evidence")


def lobby_tapes(folder):
    openings, evidence = {}, {}
    for client in (1, 2):
        pair, drain = {}, {}
        for seat in (1, 2):
            key = f"{client}/{seat}"
            path, = (folder / f"seat-{client}").rglob(f"qa-seat{seat}.bkt")
            opening = []
            pair[seat] = {"rx": [], "tx": []}
            summary = inspect_tape(path, seat, True, pair[seat], opening=opening)
            require(summary["flags"] & 16, "Direct radio required")
            # BKT2 header and nine-byte profile precede the two local UDP ports.
            with path.open("rb") as stream:
                profile = stream.read(26)
            openings[key] = dict(frame=opening[0], profile=sha256(profile).hexdigest())
            log = (folder / f"seat-{client}.log").read_text("utf8")
            results = re.findall(rf"^Rematch runner={seat} pid=\d+ match=\d+ result=([\d,]+)$", log, re.M)
            require(summary["results"] == [list(map(int, r.split(","))) for r in results],
                    f"Result differs for {key}")
            tail = path.with_suffix(".bkd")
            drain[seat] = read_drain(tail, seat, summary)
            evidence[key] = dict(tape=digest(path), drain=digest(tail))
        for src in (1, 2):
            counts = match_drain(pair[src]["tx"], pair[3 - src]["rx"],
                                 drain[src]["tx"], drain[3 - src]["rx"])
            evidence[f"{client}/{src}"]["packets"] = counts
            print(f"{folder.name} client {client} sender {src}: {counts}")
    return openings, evidence


def review_lobby(output):
    """Check both room archives against the unsplit client transcripts."""
    verifier = runpy.run_path(str(HERE / "verify-native-client-room.py"))
    report = json.loads((output / "lobby.json").read_text("ascii"))
    clients = report["clients"]
    require(set(clients) == {"1", "2"} and len(set(clients.values())) == 2, "Wrong clients")
    sessions = (output, output / "reopen")
    runners = []
    for client, pid in clients.items():
        transcript = (output / f"lobby-{client}.log").read_text("utf-8-sig")
        parts = verifier["split_lobby_log"](transcript, int(client), pid)
        for folder, part in zip(sessions, parts):
            require((folder / f"seat-{client}.log").read_text("utf8") == part, "Split log changed")
            runners.extend(map(int, re.findall(r"^Rematch runner=\d+ pid=(\d+) start$", part, re.M)))
    require(len(set(runners)) == 8 and sorted(runners) == report["runners"]
            and not set(runners).intersection(clients.values()), "Invalid lobby runner identities")
    original = (output / "inputs.json").read_bytes()
    inputs = json.loads(original)
    require(inputs["rematch"] and inputs["seats"] == 2 and inputs["local_seat"] is None, "Wrong room")
    for index, folder in enumerate(sessions):
        require((folder / "inputs.json").read_bytes() == original, "Room inputs changed")
        verifier["compare_ds_outputs"]([str(folder), "--seats", "2", "--ds-stage",
                                        str(inputs["stage"]), "--ds-strict-aot"])
        openings, evidence = lobby_tapes(folder)
        require(openings == report["openings"], "Changed profile or opening")
        check_radio_evidence(evidence, report["radio"][index])
    print("Both rooms matched profiles and opening VBlanks with distinct runners.")


def review_radio(output):
    """Re-read a completed replay. Compare direct radio datagrams per direction."""
    report = json.loads((output / "verified.json").read_text("ascii"))
    for client in (1, 2):
        pair, drain = {}, {}
        for seat in (1, 2):
            key = f"client-{client}-seat-{seat}"
            directory = output / key
            tape = directory / f"qa-seat{seat}.bkt"
            pair[seat] = {"rx": [], "tx": []}
            current = inspect_tape(tape, seat, report["room"]["rematch"], pair[seat])
            current.update(tape=digest(tape), reference_log=digest(directory / "reference.log"))
            tail = tape.with_suffix(".bkd")
            if tail.exists():
                drain[seat] = read_drain(tail, seat, current)
                current["drain"] = digest(tail)
            require(current == report["replays"][key], f"Changed replay: {key}")
            require(current["flags"] & 16, "Direct radio required")
        for source in (1, 2):
            sent = pair[source]["tx"]
            received = pair[3 - source]["rx"]
            if drain:
                require(len(drain) == 2, "Missing peer drain")
                counts = match_drain(sent, received, drain[source]["tx"], drain[3 - source]["rx"])
                print(f"Client {client}, {source} -> {3 - source}: {counts}")
                continue
            require(sent == received, f"Loss, reordering or changed data: client {client}, sender {source}")
            print(f"Client {client}, {source} -> {3 - source}: {len(sent)} identical datagrams in order")


def playback(reference, directory, seat, summary, *, clock=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BOKSOL_", "NDS_"))}
    env.update(BOKSOL_QA_TAPE="check-clock" if clock else "replay", NDS_HOSTPROF="off")
    for bit, key in enumerate(("DS_SYNC_ROOM", "DS_ORDERED_JOIN", "TEST_DS_REMATCH",
                               "DS_EARLY_FINISH", "DS_DIRECT_RADIO")):
        if summary["flags"] & (1 << bit):
            env["BOKSOL_" + key] = "1"
    # Local radio replay bypasses socket registration. Keep a syntactically
    # valid room profile so loading the original pre-radio state still works.
    config = (f'[cartridge]\nsave_type = "eeprom"\nsave_size = 65536\n[system]\n'
              f'player_name = "GDS{seat}P"\ninstance_index = {seat-1}\n'
              '[local_wireless]\nenabled = true\ninstance_count = 2\nrelay_port = 40000\nrelay_token = 1\n')
    (directory / "runner.toml").write_text(config, encoding="ascii")
    cmd = [reference, "--boksol-pipe-room", "bios", "--freebios", "--generated-firmware", "--boot",
           "direct", "--no-coverage-manifest", "--config", "runner.toml", "--rom", "../game.nds",
           "--save-path", "game.sav", "--identity-mac", f"00:09:BF:00:00:{30+seat:02X}",
           "--boksol-room-start", "start.ndsstate"]
    if not clock:
        cmd.append("--force-tier3")
    log = directory / ("clock.log" if clock else "reference.log")
    with log.open("xb") as errors, subprocess.Popen(
            cmd, cwd=directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors) as proc:
        proc.stdin.close()
        while proc.stdout.read(65536):
            pass
        code = proc.wait()
    text = log.read_text("utf8", errors="replace")
    status = "clock-checked" if clock else "verified"
    marker = ("BKT2 {status} frames={frames} rx={rx} tx={tx} pcm={pcm}").format(status=status, **summary)
    require(code == 0 and text.splitlines().count(marker) == 1, f"Failed replay, see {log}")
    return digest(log)


def check_clock():
    """Replay a previously verified two-seat room with the strict Rust clock."""
    parser = argparse.ArgumentParser(description=check_clock.__doc__)
    for name in ("build", "source", "save", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=4)
    args = parser.parse_args(sys.argv[2:])
    check = runpy.run_path(str(HERE / "verify-ds-bank-build.py"))["check_build"]
    candidate = check(args.build, True)
    runner = (args.build / "Release/nds_runner.exe").resolve(strict=True)
    source = args.source
    manifest = source / "verified.json"
    original = digest(manifest)
    baseline = json.loads(manifest.read_text("ascii"))
    recorded, reference = baseline["recording"], baseline["reference"]
    hashes = baseline["room"]["sha256"]
    require("clock" in candidate["sha256"] and not candidate["interpreter_linked"]
            and not recorded["interpreter_linked"] and reference["interpreter_linked"]
            and hashes["runner"] == recorded["sha256"]["runner"]
            and candidate["sha256"]["object"] == recorded["sha256"]["object"] == reference["sha256"]["object"],
            "Expected strict Rust clock and matching game code with independent reference")
    require(digest(args.save) == hashes["save"], "Save differs from recorded room")
    review_radio(source)
    output = args.output
    output.mkdir()
    jobs, inputs = {}, {}

    def copy(src, dest, expected):
        shutil.copyfile(src, dest)
        require(digest(dest) == expected, f"Changed input: {src}")
        inputs[dest] = expected

    copy(source / "game.nds", output / "game.nds", hashes["rom"])
    for client in (1, 2):
        for seat in (1, 2):
            key = f"client-{client}-seat-{seat}"
            summary = baseline["replays"][key]
            log = (source / key / "reference.log").read_text("utf8", errors="replace")
            marker = "BKT2 verified frames={frames} rx={rx} tx={tx} pcm={pcm}".format(**summary)
            require(log.splitlines().count(marker) == 1, f"Missing reference completion in {key}")
            directory = output / key
            directory.mkdir()
            tape = f"qa-seat{seat}.bkt"
            copy(source / key / tape, directory / tape, summary["tape"])
            copy(source / key / "start.ndsstate", directory / "start.ndsstate", hashes["checkpoints"][str(seat)])
            copy(args.save, directory / "game.sav", hashes["save"])
            jobs[key] = directory, seat, summary
    with ThreadPoolExecutor(args.jobs) as pool:
        tasks = {k: pool.submit(playback, runner, *v, clock=True) for k, v in jobs.items()}
        logs = {key: task.result() for key, task in tasks.items()}
    require(check(args.build, True) == candidate and digest(manifest) == original
            and all(digest(path) == value for path, value in inputs.items()), "Clock inputs changed")
    frames = sum(job[2]["frames"] for job in jobs.values())
    report = {"baseline": original, "candidate": candidate, "frames": frames, "logs": logs}
    (output / "clock.json").write_text(json.dumps(report, indent=2) + "\n", encoding="ascii")
    print(f"Strict Rust clock matched {frames} recorded frames across four runners")



def check_settlement(summary, log, client, seat, rematch, counters):
    # Single matches log a common result per client. Rematches log each replica.
    if rematch:
        results = re.findall(rf"^Rematch runner={seat} pid=\d+ match=\d+ result=([\d,]+)$", log, re.M)
    else:
        results = re.findall(rf"^Seat {client}: ([\d,]+)$", log, re.M)
    require(summary["results"] == [list(map(int, row.split(","))) for row in results], "Result mismatch")
    # The client may step one runner while waiting for its peer. Stop before draining.
    rows = (line.split() for line in counters.splitlines()[1:])
    target = ["2" if rematch else "1", "0", "3", "2"]
    final = next((row for row in rows if row[:4] == target), None)
    require(final and summary["instructions"] == list(map(int, final[4:6])), "Final CPU counters differ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--single", action="store_true", help="one timed match instead of a rematch pair")
    for name in ("build", "reference_build", "room", "client_root", "rom", "save", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=4)
    args = parser.parse_args()
    check = runpy.run_path(str(HERE / "verify-ds-bank-build.py"))["check_build"]
    strict = check(args.build, True)
    ref = check(args.reference_build)
    reference = (args.reference_build / "Release/nds_runner.exe").resolve(strict=True)
    require(ref["sha256"]["runner"] != strict["sha256"]["runner"], "Same runner")
    require(ref["sha256"]["object"] == strict["sha256"]["object"], "Different Rust inputs")
    room = args.room
    manifest = json.loads((room / "inputs.json").read_text("ascii"))
    rematch = not args.single
    require(manifest["seats"] == 2 and manifest["local_seat"] is None and manifest["rematch"] is rematch
            and manifest["rounds"] == 1 and manifest["seconds"] == 60, "Wrong local two-seat match mode")
    hashes = manifest["sha256"]
    require(hashes["runner"] == strict["sha256"]["runner"] and
            hashes["rom"] == digest(args.rom) and hashes["save"] == digest(args.save), "Wrong room inputs")
    start = args.client_root / "engines" / "ds-recomp" / hashes["rom"] / "wireless" / hashes["save"]
    require((start / "runner.sha256").read_text("ascii").strip() == hashes["runner"], "Wrong checkpoint build")
    verifier = HERE / "verify-native-client-room.py"
    subprocess.run([sys.executable, "-B", "-X", "utf8", verifier, "--compare-ds-outputs", room,
                    "--seats", "2", "--ds-stage", str(manifest["stage"]), "--ds-strict-aot"], check=True)
    output = args.output
    output.mkdir()
    shutil.copyfile(args.rom, output / "game.nds")
    require(digest(output / "game.nds") == hashes["rom"], "ROM changed")
    jobs = {}
    evidence = {}
    for client in (1, 2):
        folder = room / f"seat-{client}"
        log = folder.with_suffix(".log").read_text("utf-8-sig")
        for seat in (1, 2):
            key = f"client-{client}-seat-{seat}"
            directory = output / key
            directory.mkdir()
            tape, = folder.rglob(f"qa-seat{seat}.bkt")
            counters, = folder.rglob(f"qa-aot-seat{seat}.tsv")
            checkpoint = start / f"seat-{seat}.ndsstate"
            for src, name, expected in ((args.save, "game.sav", hashes["save"]),
                                        (checkpoint, "start.ndsstate", hashes["checkpoints"][str(seat)]),
                                        (tape, tape.name, digest(tape))):
                shutil.copyfile(src, directory / name)
                require(digest(directory / name) == expected, f"Changed {src}")
            summary = inspect_tape(directory / tape.name, seat, rematch)
            check_settlement(summary, log, client, seat, rematch, counters.read_text("ascii"))
            tail = tape.with_suffix(".bkd")
            if tail.exists():
                shutil.copyfile(tail, directory / tail.name)
                summary["drain"] = digest(directory / tail.name)
                require(summary["drain"] == digest(tail), "Drain changed during validation")
                read_drain(directory / tail.name, seat, summary)
            summary["tape"] = digest(directory / tape.name)
            require(summary["tape"] == digest(tape), "Tape changed during validation")
            evidence[key] = summary
            jobs[key] = directory, seat, summary
    with ThreadPoolExecutor(args.jobs) as pool:
        tasks = {k: pool.submit(playback, reference, *v) for k, v in jobs.items()}
        for key, task in tasks.items():
            evidence[key]["reference_log"] = task.result()
            print(f"{key} verified {evidence[key]['frames']} frames", flush=True)
    require(digest(reference) == ref["sha256"]["runner"] and digest(output / "game.nds") == hashes["rom"],
            "Replay inputs changed")
    for key, (directory, seat, summary) in jobs.items():
        if "drain" in summary:
            require(digest(directory / f"qa-seat{seat}.bkd") == summary["drain"], "Changed drain")
        require(digest(directory / f"qa-seat{seat}.bkt") == summary["tape"] and
                digest(directory / "start.ndsstate") == hashes["checkpoints"][str(seat)],
                f"Replay inputs changed in {key}")
    report = {"recording": strict, "reference": ref, "room": manifest, "replays": evidence}
    (output / "verified.json").write_text(json.dumps(report, indent=2) + "\n", encoding="ascii")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--check-clock"]:
        check_clock()
    elif len(sys.argv) == 3 and sys.argv[1] == "--review-lobby":
        review_lobby(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--review-radio":
        review_radio(Path(sys.argv[2]))
    else:
        main()
