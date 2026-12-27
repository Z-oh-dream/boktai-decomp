# SPDX-License-Identifier: MPL-2.0
"""Compare original ALKJ controls at the round clock in isolated local rooms."""
import argparse
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import ExitStack, suppress
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import socket
import struct
import subprocess
from threading import Condition, Event, Thread
from time import monotonic, sleep

CHECKPOINTS = runpy.run_path(str(Path(__file__).with_name("build-ds-native-checkpoints.py")))
HELLO = struct.Struct("<IBBI")
REQUEST = struct.Struct("<6H")
REPLY = struct.Struct("<32I")
SEED_REQUEST = struct.Struct("<II")
SEED_REPLY = struct.Struct("<36I")
MATCH_SEED_REQUEST = struct.Struct("<8I")
MATCH_SEED_REPLY = struct.Struct("<41I")
MATCH_ROUND_REPLY = struct.Struct("<42I")
HELLO_MAGIC, PACKET_MAGIC = 0x31534B42, 0x3246494E
SAMPLE_TICKS = set(range(2700, 3541, 6))
FIRST_TICK, LAST_TICK = max(SAMPLE_TICKS), min(SAMPLE_TICKS)
VBLANK_SECONDS = 0.016716
# The keys are sampled against the original round clock, in descending order.
MOVEMENT = ((3270, 3162, 0x90), (3402, 3294, 0x60), (3162, 3054, 0x50), (3054, 2946, 0xa0))


class RunnerClosed(RuntimeError):
    pass


class LocalRadio:
    def __init__(self, count):
        self.count = count
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.addresses = [None] * count
        self.tokens = [secrets.randbelow(2**32 - 1) + 1 for _ in range(count)]
        self.forwarded = [0] * 4
        self.stop = Event()
        self.thread = Thread(target=self.relay, daemon=True)
        self.thread.start()

    def relay(self):
        while not self.stop.is_set():
            try:
                raw, address = self.socket.recvfrom(16384)
            except (socket.timeout, ConnectionResetError):
                continue
            if len(raw) == HELLO.size:
                self.register(raw, address)
                continue
            if len(raw) < 29:
                continue
            target, magic, origin, kind, length = struct.unpack_from("<BIIII", raw)
            kind &= 0xffff
            if (not 1 <= target <= self.count or origin >= self.count or
                magic != PACKET_MAGIC or length != len(raw) - 29 or
                address != self.addresses[origin] or kind > 3):
                continue
            destination = self.addresses[target - 1]
            if destination is not None:
                self.socket.sendto(raw[1:], destination)
                self.forwarded[kind] += 1

    def register(self, packet, address):
        magic, seat, count, token = HELLO.unpack(packet)
        if (magic == HELLO_MAGIC and count == self.count and 1 <= seat <= count and
            token == self.tokens[seat - 1]):
            self.addresses[seat - 1] = address

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2)
        self.socket.close()


class NativeSeat:
    def __init__(self, args, state, radio, index, directory, stack):
        self.index = index
        self.frame = 0
        self.revival_seed = getattr(args, "authoritative_revival_seed", False)
        self.match_seeds = getattr(args, "opening_seeds", False) or getattr(args, "match_seeds", False)
        self.round_count = getattr(args, "rounds", 1)
        self.round_index = 0
        self.seed_event = None
        self.match_seed_records = ()
        directory.mkdir()
        shutil.copyfile(args.rom, directory / "game.nds")
        shutil.copyfile(args.save, directory / "game.sav")
        shutil.copyfile(state, directory / "start.ndsstate")
        seat = index + 1
        (directory / "room.toml").write_text(
            f'[cartridge]\nsave_type = "eeprom"\nsave_size = 65536\n'
            f'[system]\nplayer_name = "GDS{seat}P"\ninstance_index = {index}\n'
            f'[local_wireless]\nenabled = true\ninstance_count = {radio.count}\n'
            f'relay_port = {radio.port}\nrelay_token = {radio.tokens[index]}\n', encoding="ascii")
        env = os.environ.copy()
        env.update(NDS_HOSTPROF="off", BOKSOL_DS_INPUT_OBSERVER="1")
        if self.revival_seed:
            env["BOKSOL_DS_REVIVAL_SEED"] = "1"
        else:
            env.pop("BOKSOL_DS_REVIVAL_SEED", None)
        if self.match_seeds:
            env["BOKSOL_DS_MATCH_SEEDS"] = "1"
        else:
            env.pop("BOKSOL_DS_MATCH_SEEDS", None)
        if self.round_count > 1:
            env["BOKSOL_DS_MATCH_ROUNDS"] = "1"
        else:
            env.pop("BOKSOL_DS_MATCH_ROUNDS", None)
        env.pop("NDS_FORCE_TIER3", None)
        log = stack.enter_context((directory / "runner.log").open("wb"))
        self.proc = subprocess.Popen([
            args.runner, "--boksol-pipe-room", "bios", "--freebios", "--generated-firmware",
            "--boot", "direct", "--no-coverage-manifest", "--config", "room.toml",
            "--rom", "game.nds", "--save-path", "game.sav", "--boksol-room-start", "start.ndsstate",
            "--identity-mac", f"00:09:BF:00:00:{30 + seat:02X}"],
            cwd=directory, env=env, stdout=subprocess.PIPE, stdin=subprocess.PIPE, stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stack.callback(self.close)
        time_rule = getattr(args, "round_seconds", 60) // 60 - 1
        self.proc.stdin.write(bytes([1, int(index == 0), time_rule, self.round_count // 2, 1, 1, index % 2, 0, 0]))
        self.proc.stdin.flush()

    def check_header(self):
        header = self.proc.stdout.read(12)
        expected = b"BKSDS0M\0" if self.round_count > 1 else (
            b"BKSDS0S\0" if self.match_seeds else b"BKSDS0R\0" if self.revival_seed else b"BKSDS0T\0")
        if len(header) != 12 or header[:8] != expected:
            raise RuntimeError(f"Unexpected input observer protocol at seat {self.index + 1}")

    def step(self, keys, gate, seed=None, match_seed_pairs=()):
        command = REQUEST.pack(1, keys, 0xffff, 0xffff, 0, gate)
        layout = REPLY
        if self.revival_seed:
            command += SEED_REQUEST.pack(seed is not None, seed or 0)
            layout = SEED_REPLY
        if self.match_seeds:
            command += MATCH_SEED_REQUEST.pack(*match_seed_pairs, *([0] * (8 - len(match_seed_pairs))))
            layout = MATCH_ROUND_REPLY if self.round_count > 1 else MATCH_SEED_REPLY
        self.proc.stdin.write(command)
        self.proc.stdin.flush()
        reply = self.proc.stdout.read(layout.size)
        if len(reply) != layout.size:
            raise RunnerClosed(f"Seat {self.index + 1} stopped after {self.frame} VBlanks")
        self.frame += 1
        data = layout.unpack(reply)
        if data[:3] != (1, 0, 0) or data[3] > 3:
            raise RuntimeError(f"Unexpected room reply at seat {self.index + 1}")
        if self.match_seeds:
            if data[32] > 2:
                raise RuntimeError(f"Too many seed records in one response at seat {self.index + 1}")
            self.match_seed_records = tuple(data[33 + 4 * i:37 + 4 * i] for i in range(data[32]))
        if self.round_count > 1 and data[41] != 0xffffffff and self.round_index < self.round_count:
            if data[41] not in (self.round_index, self.round_index + 1):
                raise RuntimeError(f"Unexpected original round index {data[41]} for seat {self.index + 1}")
            self.round_index = data[41]
        self.seed_event = data[33:36] if self.revival_seed and data[32] else None
        return data[3], data[10], data[11], data[12:32], data[4:10]

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write(bytes(REQUEST.size))
                self.proc.stdin.flush()
                self.proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait()
        with suppress(OSError):
            self.proc.stdin.close()
        self.proc.stdout.close()


def run_room(args, states, directory, skew):
    directory.mkdir()
    with ExitStack() as stack:
        radio = LocalRadio(args.seats)
        stack.callback(radio.close)
        seats = [NativeSeat(args, states / f"seat-{index + 1}.ndsstate", radio, index,
                            directory / str(index + 1), stack) for index in range(args.seats)]
        phases = [0] * args.seats
        samples = [{} for _ in seats]
        clocks = [0] * args.seats
        masks = [0] * args.seats
        progress = Condition()
        stop = Event()
        start = monotonic()
        full = (1 << args.seats) - 1

        def advance(seat):
            seat.check_header()
            index = seat.index
            if args.ordered_join and index > 1:
                # A guest at phase 1 has joined the original wireless group.
                with progress:
                    progress.wait_for(lambda: phases[index - 1] >= 1 or stop.is_set())
            due = monotonic()
            clock = 0
            input_clock = 0
            first, last, movement = MOVEMENT[index]
            while not stop.is_set():
                with progress:
                    minimum = min(phases)
                    gate = 2 if minimum >= 2 or (index == 0 and phases[0] >= 2) else min(1, minimum)
                keys = movement if last < input_clock <= first else 0
                phase, clock, mask, actors, _ = seat.step(keys, gate)
                if mask == full and clock in SAMPLE_TICKS:
                    samples[index].setdefault(str(clock), actors[:5 * args.seats])
                    input_clock = clock
                with progress:
                    if phase != phases[index] or (clock >= FIRST_TICK and not clocks[index]):
                        print(f"{directory.name} seat {index + 1}: phase {phase}, clock {clock}, "
                              f"VBlank {seat.frame}", flush=True)
                    if phase != phases[index]:
                        progress.notify_all()
                    phases[index] = phase
                    clocks[index] = clock
                    masks[index] = mask
                    if all(str(LAST_TICK) in row for row in samples):
                        stop.set()
                period = VBLANK_SECONDS * (1.08 if skew and index == args.seats - 1 and phase == 3 else 1)
                due = max(due + period, monotonic() - period)
                if (delay := due - monotonic()) > 0:
                    sleep(delay)

        try:
            with ThreadPoolExecutor(args.seats) as workers:
                jobs = [workers.submit(advance, seat) for seat in seats]
                done, pending = wait(jobs, timeout=args.timeout, return_when=FIRST_EXCEPTION)
                if pending:
                    with progress:
                        stop.set()
                        progress.notify_all()
                    for seat in seats:
                        if seat.proc.poll() is None:
                            seat.proc.kill()
                for job in done:
                    job.result()
                if pending:
                    raise TimeoutError(f"The room did not reach every sample. Read {directory}.")
        finally:
            trace = dict(seconds=monotonic() - start, phases=phases, clocks=clocks, masks=masks,
                         vblanks=[seat.frame for seat in seats], forwarded=radio.forwarded,
                         observations=samples)
            (directory / "input-clock.json").write_text(json.dumps(trace, indent=2), encoding="utf-8")
        print(f"{directory.name}: {trace['vblanks']} VBlanks, {trace['seconds']:.2f}s", flush=True)
        return samples


def compare(trials, seats):
    expected = {str(tick) for tick in SAMPLE_TICKS}
    reference = trials[0][0]
    for trial_index, rows in enumerate(trials, 1):
        for seat, sample in enumerate(rows, 1):
            if set(sample) != expected:
                raise RuntimeError(f"Trial {trial_index}, seat {seat} missed {len(expected-set(sample))} ticks")
            difference = next((tick for tick in sorted(expected, key=int, reverse=True)
                               if sample[tick] != reference[tick]), None)
            if difference is not None:
                raise RuntimeError(f"Trial {trial_index}, seat {seat} diverged at clock {difference}")
    for index in range(seats):
        position = slice(5*index, 5*index+2)
        if reference[str(FIRST_TICK)][position] == reference[str(LAST_TICK)][position]:
            raise RuntimeError(f"Seat {index + 1} did not move")
    print(f"{len(trials)} original rooms agree at {len(expected)} clock samples for each of {seats} seats.")


def matching_checkpoints(args):
    sha256 = CHECKPOINTS["sha256"]
    if sha256(args.rom) != CHECKPOINTS["ALKJ"] or args.save.stat().st_size != 65536:
        raise ValueError("Expected ALKJ 1.0 and a 64 KiB EEPROM battle save")
    states = args.runner.parent / "wireless" / sha256(args.save)
    manifest = states / "runner.sha256"
    if not manifest.is_file() or manifest.read_text(encoding="ascii").strip() != sha256(args.runner):
        raise ValueError("The observer runner needs matching local wireless checkpoints")
    return states


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("runner", "rom", "save"):
        parser.add_argument(name, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("output", type=lambda value: Path(value).resolve())
    parser.add_argument("--seats", type=int, choices=(2, 3, 4), default=2)
    parser.add_argument("--ordered-join", action="store_true", help="Join the original radio group in seat order")
    parser.add_argument("--timeout", type=int, default=420, help="Per-room deadline in seconds")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("The room deadline must be positive")
    try:
        states = matching_checkpoints(args)
    except ValueError as error:
        parser.error(str(error))
    args.output.mkdir(parents=True)
    compare([run_room(args, states, args.output / name, skew)
             for name, skew in (("reference", False), ("slower-peer", True))], args.seats)


if __name__ == "__main__":
    main()
