# SPDX-License-Identifier: MPL-2.0
"""Compare original ALKJ rooms using delayed player controls and seeds."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from heapq import heappop, heappush
import json
import os
from pathlib import Path
import runpy
import secrets
import socket
import struct
from threading import Condition, Event, Thread
from time import monotonic, sleep


NATIVE = runpy.run_path(str(Path(__file__).with_name("verify-ds-input-clock.py")))
ROUND = 3600
INTERVAL = 6
SEED_FLAG = 0x4000
# Leave the original seed flag and all single-round timestamps in place.
ROUND_BITS = (0, 0x1000, 0x2000, 0x3000, 0x8000)
DOWN, UP, LEFT, RIGHT = 1 << 7, 1 << 6, 1 << 5, 1 << 4
LOCK, ATTACK, CHARGE = 1 << 8, 1 << 11, 1


class MatchClock:
    def __init__(self, round_ticks):
        self.limit = round_ticks
        self.first = round_ticks - 60
        self.opening = tuple(range(self.first, self.first - 3, -1))
        self.extended = round_ticks > ROUND
        self.timer_mask = 0x3fff if self.extended else 0x0fff

    def stamp(self, round_index, tick):
        return ((round_index << 16) if self.extended else ROUND_BITS[round_index]) | tick

    def describe(self, stamp):
        round_index = stamp >> 16 if self.extended else ROUND_BITS.index(stamp & 0xb000)
        return f"round {round_index + 1}, timer {stamp & self.timer_mask}"


class MissingInput(RuntimeError):
    def __init__(self, room, seat, tick, published, timing):
        self.room, self.seat, self.tick = room, seat, tick
        self.published = published
        super().__init__(f"Room {room + 1} reached {timing.describe(tick)} before seat {seat + 1}'s input arrived")


class MissingRevivalSeed(RuntimeError):
    def __init__(self, tick):
        self.tick = tick
        super().__init__(f"Room 2 reached the original revival at {tick} without its authoritative seed")


class InputWire:
    def __init__(self, delay, bridges, timeout, last_guest, late_revival_seed, recovery_seconds, timing):
        self.delay = delay
        self.late_tick = None
        self.last_guest = last_guest
        self.late_revival_seed = late_revival_seed
        self.recovery_seconds = recovery_seconds
        self.timing = timing
        stamp_type = "I" if timing.extended else "H"
        self.input_packet = struct.Struct(f"<B{stamp_type}H")
        self.seed_packet = struct.Struct(f"<B{stamp_type}I")
        self.bridges = bridges
        self.sockets = () if bridges else socket.socketpair()
        for connection in self.sockets:
            connection.settimeout(2)
        self.changed = Condition()
        self.pending = []
        self.published = {}
        self.arrived = [{}, {}]
        self.transit = []
        self.link_transit = {} if bridges else None
        self.recovered = {}
        self.seed_arrival = None
        self.stopping = False
        self.error = None
        self.worker = Thread(target=self.deliver, daemon=True)
        self.worker.start()
        self.readers = [Thread(target=self.read_bridge, args=(seat, expect, timeout), daemon=True)
                        for seat, (expect, _) in enumerate(bridges)]
        for reader in self.readers:
            reader.start()

    def publish(self, seat, tick, keys):
        with self.changed:
            if (seat, tick) in self.published:
                raise RuntimeError(f"Seat {seat + 1} published tick {tick} twice")
            start = monotonic()
            self.published[seat, tick] = (keys, start)
            self.arrived[seat % 2][seat, tick] = (keys, start)
            delay = self.delay
            if (seat == self.last_guest and tick == self.late_tick) or (tick & SEED_FLAG and self.late_revival_seed):
                delay += 15
            heappush(self.pending, (start + delay, seat, tick, keys))
            self.changed.notify_all()

    def get(self, room, seat, tick):
        with self.changed:
            if self.error is not None:
                raise self.error
            row = self.arrived[room].get((seat, tick))
            if row is None:
                raise MissingInput(room, seat, tick, (seat, tick) in self.published, self.timing)
            return row

    def deliver(self):
        try:
            while True:
                with self.changed:
                    self.changed.wait_for(lambda: self.pending or self.stopping)
                    if self.stopping:
                        return
                    remaining = self.pending[0][0] - monotonic()
                    if remaining > 0:
                        self.changed.wait(remaining)
                        continue
                    _, sender, tick, keys = heappop(self.pending)
                if self.bridges:
                    _, send = self.bridges[sender]
                    send.write(f"{tick} {keys}\n")
                    send.flush()
                    continue
                origin = sender % 2
                receiver = 1 - origin
                layout = self.seed_packet if tick & SEED_FLAG else self.input_packet
                self.sockets[origin].sendall(layout.pack(sender, tick, keys))
                received = bytearray()
                while len(received) != layout.size:
                    part = self.sockets[receiver].recv(layout.size - len(received))
                    if not part:
                        raise OSError("The input socket closed")
                    received.extend(part)
                packet = layout.unpack(received)
                if packet != (sender, tick, keys):
                    raise RuntimeError(f"Unexpected input packet {packet}")
                self.accept(receiver, sender, tick, keys)
        except Exception as error:
            with self.changed:
                self.error = error
                self.changed.notify_all()

    def read_bridge(self, receiver, expect, timeout):
        try:
            while not self.stopping:
                fields = expect("Input ", timeout=timeout).split()
                if len(self.bridges) == 2:
                    _, tick, keys = fields
                    sender = 1 - receiver
                else:
                    _, source, tick, keys = fields
                    sender = int(source) - 1
                self.accept(receiver % 2, sender, int(tick), int(keys), receiver_seat=receiver)
        except Exception as error:
            with self.changed:
                if not self.stopping:
                    self.error = error
                    self.changed.notify_all()

    def accept(self, receiver, sender, tick, keys, *, receiver_seat=None):
        with self.changed:
            expected, started = self.published[sender, tick]
            if expected != keys:
                raise RuntimeError(f"Invalid input for seat {sender + 1} at {tick}")
            arrival = monotonic()
            latency = round(1000 * (arrival - started), 2)
            if receiver_seat is not None:
                link = (sender + 1, receiver_seat + 1, tick)
                if receiver_seat == sender or link in self.link_transit:
                    raise RuntimeError(f"Unexpected duplicate or looped input {link}")
                self.link_transit[link] = latency
            if (sender, tick) in self.arrived[receiver]:
                return
            self.arrived[receiver][sender, tick] = (keys, arrival)
            self.transit.append((sender + 1, tick, latency))
            if tick & SEED_FLAG:
                self.seed_arrival = (tick & ~SEED_FLAG, keys, arrival)
            self.changed.notify_all()

    def wait_for_messages(self, room, expected, stamp, kind, stop):
        with self.changed:
            def ready():
                return all(key in self.arrived[room] for key in expected)

            if ready():
                return True
            started = monotonic()
            self.changed.wait_for(lambda: stop.is_set() or self.error is not None or ready(), self.recovery_seconds)
            if stop.is_set():
                return False
            if self.error is not None:
                raise self.error
            if not ready():
                raise TimeoutError(f"Room {room + 1} did not recover {kind} at {self.timing.describe(stamp)}")
            sample = (room, stamp, kind)
            self.recovered[sample] = max(self.recovered.get(sample, 0), round(monotonic() - started, 3))
            return True

    def revival_seed(self):
        with self.changed:
            if self.error is not None:
                raise self.error
            return self.seed_arrival

    def seed_pairs(self, round_index, ticks):
        with self.changed:
            if self.error is not None:
                raise self.error
            records = self.arrived[1]
            supplied = ((tick, records.get((0, SEED_FLAG | self.timing.stamp(round_index, tick)))) for tick in ticks)
            return tuple(word for tick, record in supplied if record is not None
                         for word in ((round_index << 16) | tick, record[0]))

    def close(self):
        with self.changed:
            self.stopping = True
            self.changed.notify_all()
        self.worker.join(timeout=3)
        for connection in self.sockets:
            connection.close()


def open_bridges(args, stack, timing):
    if args.relay_server is None:
        return []
    start_process = runpy.run_path(str(Path(__file__).with_name("verify-ds-recomp-relay.py")))["start_process"]
    env = os.environ.copy()
    env["BOKSOL_LISTEN"] = "127.0.0.1:0"
    if args.transport == "WebSocket":
        env["BOKSOL_ICE_SERVERS"] = "invalid relay test"
    else:
        env.pop("BOKSOL_ICE_SERVERS", None)
    server = stack.enter_context(start_process([args.relay_server], args.output / "server.log", env))
    address = server("boksol relay listening on ").rsplit(" ", 1)[1]
    code = secrets.token_hex(4).upper()
    bridges = []
    bridge_mode = "inputs-extended" if timing.extended else "inputs"
    for seat in range(1, args.seats + 1):
        bridges.append(stack.enter_context(start_process(
            [args.relay_bridge, f"ws://{address}/v1/room", code, str(seat), str(args.seats), bridge_mode],
            args.output / f"bridge-{seat}.log", env, with_input=True)))
        bridges[-1][0](f"Roster {seat} ")
    for seat, (expect, _) in enumerate(bridges, 1):
        _, mode = expect("Inputs ").split()
        if mode != args.transport:
            raise RuntimeError(f"Expected {args.transport} at seat {seat}, got {mode}")
    data = "controls"
    if args.authoritative_revival_seed:
        data += " and the revival seed"
    if args.opening_seeds:
        data += " and the original opening seeds"
    if args.match_seeds:
        data += " and the original seeds throughout the match"
    print(f"Original rooms exchange {data} over {args.transport}.", flush=True)
    return bridges


def direction(dx, dz):
    return ((LEFT if dx < -2 else RIGHT if dx > 2 else 0) |
            (UP if dz < -2 else DOWN if dz > 2 else 0))


def controls(seat, elapsed, actors, knocked_out):
    if seat >= 2:
        first, last, keys = NATIVE["MOVEMENT"][seat]
        start = NATIVE["FIRST_TICK"]
        return keys if start - first <= elapsed < start - last else 0
    x, z = actors[seat * 5:seat * 5 + 2]
    target_x, target_z = actors[(1 - seat) * 5:(1 - seat) * 5 + 2]
    dx, dz = target_x - x, target_z - z
    distance = dx * dx + dz * dz
    approach = direction(dx, dz)
    if elapsed < 720:
        mover = 1 if elapsed < 468 else 0
        return approach if seat == mover and elapsed % 36 < 12 else 0
    if seat == 0 or knocked_out:
        return 0
    pulse = (elapsed - 720) % 48
    if pulse < 12:
        return direction(-dx - 3, -dz - 3) if distance < 9 else approach
    if pulse < 18:
        return LOCK
    if pulse < 36:
        return LOCK | (CHARGE if actors[8] < 30 else ATTACK)
    return 0


def play(args, states):
    with ExitStack() as stack:
        count = args.seats
        full_mask = (1 << count) - 1
        receive_seeds = args.opening_seeds or args.match_seeds
        timing = MatchClock(args.round_seconds * 60)
        bridges = open_bridges(args, stack, timing)
        wire = InputWire(args.delay_ms / 1000, bridges, args.timeout, count - 1, args.late_revival_seed,
                         args.recovery_ms / 1000, timing)
        stack.callback(wire.close)
        radios, seats = [], []
        for room in range(2):
            directory = args.output / f"room-{room + 1}"
            directory.mkdir()
            radio = NATIVE["LocalRadio"](count)
            stack.callback(radio.close)
            radios.append(radio)
            seats.append([NATIVE["NativeSeat"](args, states / f"seat-{seat + 1}.ndsstate", radio, seat,
                                              directory / str(seat + 1), stack) for seat in range(count)])

        clocks, phases = [[0] * count for _ in seats], [[0] * count for _ in seats]
        active_rounds = [[0] * count for _ in seats]
        results = [[None] * count for _ in seats]
        observations = [[{} for _ in row] for row in seats]
        started = [[0] * count for _ in seats]
        lead_samples = [[{} for _ in row] for row in seats]
        input_starts = [0] * args.rounds
        start_clocks = [None] * args.rounds
        seed_events = [[None] * count for _ in seats]
        seed_records = [[{} for _ in row] for row in seats]
        opening_release = [None] * args.rounds
        revival_pending = False
        authority_lead = min(24, max(0, args.lead - 24))
        starting_skew = max(6, args.lead - 12)
        if args.authoritative_revival_seed:
            starting_skew = min(12, starting_skew)
        if args.opening_seeds:
            starting_skew = min(18, max(6, args.lead - 24))
            authority_lead = min(18, max(0, args.lead - 26))
        if args.match_seeds:
            authority_lead = args.lead // 2
            starting_skew = max(6, (args.lead + authority_lead) // 2)
        stop = Event()
        finished = Event()
        sync = Condition()
        start = monotonic()

        def run_seat(room, seat):
            nonlocal revival_pending
            native = seats[room][seat]
            native.check_header()
            if seat > 1:
                with sync:
                    sync.wait_for(lambda: phases[room][seat - 1] >= 1 or stop.is_set())
            input_keys = 0
            previous_clock = 0
            knocked_out = False
            due = monotonic()
            while not stop.is_set():
                with sync:
                    minimum = min(phases[room])
                    gate = 2 if minimum >= 2 or (seat == 0 and phases[room][0] >= 2) else min(1, minimum)
                available = wire.revival_seed() if args.authoritative_revival_seed and room == 1 else None
                seeds = ()
                round_index = native.round_index
                if receive_seeds and room == 1 and round_index < args.rounds:
                    if not previous_clock:
                        seeds = wire.seed_pairs(round_index, timing.opening)
                        if gate == 2 and len(seeds) != 2 * len(timing.opening):
                            gate = 1
                        elif gate == 2 and opening_release[round_index] is None:
                            with sync:
                                if opening_release[round_index] is None:
                                    elapsed = round(monotonic() - start, 2)
                                    opening_release[round_index] = elapsed
                                    print(f"Room 2 received round {round_index + 1}'s opening seeds at {elapsed:.2f}s.",
                                          flush=True)
                    elif args.match_seeds:
                        ticks = range(min(previous_clock + 1, timing.first), max(0, previous_clock - 3), -1)
                        if args.recovery_ms and previous_clock > 1:
                            need = timing.stamp(round_index, previous_clock - 1)
                            if not wire.wait_for_messages(room, ((0, SEED_FLAG | need),), need, "seed", stop):
                                return
                        seeds = wire.seed_pairs(round_index, ticks)
                    elif previous_clock >= timing.opening[-1]:
                        seeds = wire.seed_pairs(round_index, timing.opening)
                try:
                    phase, clock, mask, actors, result = native.step(input_keys, gate, available[1] if available else None,
                                                                    seeds)
                except (BrokenPipeError, NATIVE["RunnerClosed"]):
                    if finished.is_set():
                        return
                    raise
                if round_index != native.round_index:
                    round_index = native.round_index
                    previous_clock, input_keys, knocked_out = 0, 0, False
                if round_index == args.rounds:
                    clock = 0
                if clock:
                    previous_clock = clock
                for key, local, applied, supplied in native.match_seed_records:
                    seed_round, tick = divmod(key, 1 << 16)
                    if tick > timing.first:
                        continue
                    records = seed_records[room][seat]
                    if seed_round >= args.rounds:
                        raise RuntimeError(f"Unexpected seed from round {seed_round + 1}")
                    stamp = timing.stamp(seed_round, tick)
                    if stamp in records:
                        raise RuntimeError(f"Duplicate seed at {timing.describe(stamp)} in room {room + 1}, seat {seat + 1}")
                    records[stamp] = (local, applied, supplied)
                    authoritative = args.match_seeds or tick in timing.opening
                    if (room, seat) == (0, 0) and authoritative:
                        wire.publish(0, SEED_FLAG | stamp, applied)
                    if room == 1 and authoritative and not supplied:
                        raise RuntimeError(f"Room 2 reached {timing.describe(stamp)} before it could use the original seed")
                if native.seed_event:
                    original, applied, supplied = native.seed_event
                    if seed_events[room][seat] is not None:
                        raise RuntimeError(f"Unexpected second revival observation at room {room + 1}, seat {seat + 1}")
                    seed_events[room][seat] = (clock, original, applied, supplied)
                    if (room, seat) == (0, 0):
                        wire.publish(0, SEED_FLAG | clock, applied)
                    if room == 1 and not supplied:
                        raise MissingRevivalSeed(clock)
                    if room == 1 and available[0] != clock:
                        raise RuntimeError(f"Room 2 applied the seed for {available[0]} at {clock}")
                    print(f"Room {room + 1}, seat {seat + 1} used seed {applied:08x} at {clock} "
                          f"(original local {original:08x}).", flush=True)
                with sync:
                    if phase != phases[room][seat]:
                        print(f"Room {room + 1}, seat {seat + 1} reached phase {phase} at VBlank {native.frame}.",
                              flush=True)
                        sync.notify_all()
                    phases[room][seat] = phase
                    if args.authoritative_revival_seed and mask == full_mask and actors[2] == 0:
                        revival_pending = True
                    if native.seed_event and all(event for row in seed_events for event in row):
                        revival_pending = False
                    if clock:
                        clocks[room][seat] = clock
                        active_rounds[room][seat] = round_index
                        if not started[room][seat]:
                            started[room][seat] = round(monotonic() - start, 2)
                            print(f"Room {room + 1}, seat {seat + 1} started at timer {clock}.", flush=True)
                    if result[0] and not results[room][seat]:
                        results[room][seat] = result
                        print(f"Room {room + 1}, seat {seat + 1} result {result}.", flush=True)
                        if all(result for row in results for result in row):
                            finished.set()
                            stop.set()
                    all_clocks = clocks[0] + clocks[1]
                    floor = min(all_clocks)
                    same_round = all(index == round_index for row in active_rounds for index in row)
                    if clock and same_round and not input_starts[round_index] and floor and max(all_clocks) - floor <= starting_skew:
                        # Begin from a shared future timer after both rooms have active wireless battles.
                        input_start = (floor - args.lead - 2 * INTERVAL) // INTERVAL * INTERVAL
                        late_after = args.late_after if round_index + 1 == args.late_round else None
                        if input_start <= (late_after or 0):
                            raise RuntimeError("The rooms reached the input deadline before their clocks aligned")
                        input_starts[round_index] = input_start
                        start_clocks[round_index] = all_clocks
                        if late_after is not None:
                            wire.late_tick = timing.stamp(round_index, input_start - late_after)
                        print(f"First scheduled input at {timing.describe(timing.stamp(round_index, input_start))}, "
                              f"room clocks {all_clocks}.", flush=True)
                    first_input = input_starts[round_index] if clock else 0
                    remaining = [[(value or timing.first) - timing.limit * index for value, index in zip(row, indices)]
                                 for row, indices in zip(clocks, active_rounds)]
                    difference = max(remaining[1 - room]) - min(remaining[room])
                    if revival_pending or args.match_seeds or (args.opening_seeds and not min(clocks[1])):
                        difference += authority_lead if room == 1 else -authority_lead
                stamp = timing.stamp(round_index, clock) if clock else None
                if mask == full_mask and clock and clock % INTERVAL == 0 and stamp not in observations[room][seat]:
                    observations[room][seat][stamp] = actors[:count * 5]
                    target = clock - args.lead
                    knocked_out |= actors[2] == 0
                    if room == seat % 2 and 0 < target <= first_input:
                        wire.publish(seat, timing.stamp(round_index, target),
                                     controls(seat, first_input - target, actors, knocked_out))
                    if clock <= first_input:
                        if args.recovery_ms:
                            needed = tuple((player, stamp) for player in range(count))
                            if not wire.wait_for_messages(room, needed, stamp, "input", stop):
                                return
                        input_keys, arrival = wire.get(room, seat, stamp)
                        lead_samples[room][seat][stamp] = round(1000 * (monotonic() - arrival), 2)
                period = NATIVE["VBLANK_SECONDS"] * (1.08 if room == 1 else 1)
                if clock:
                    # Keep the original local wireless running while pacing the room ahead of its peer.
                    period += min(0.12, 0.004 * max(0, difference - 6))
                due = max(due + period, monotonic() - period)
                if (remaining := due - monotonic()) > 0:
                    sleep(remaining)

        try:
            with ThreadPoolExecutor(2 * count) as workers:
                jobs = {workers.submit(run_seat, room, seat): native
                        for room, row in enumerate(seats) for seat, native in enumerate(row)}
                done, pending = wait(jobs, timeout=args.timeout, return_when=FIRST_COMPLETED)
                try:
                    for job in done:
                        job.result()
                    if not finished.is_set():
                        raise TimeoutError(f"Rooms stopped at clocks {clocks}, results {results}")
                    _, pending = wait(pending, timeout=2)
                finally:
                    with sync:
                        stop.set()
                        sync.notify_all()
                    with wire.changed:
                        wire.changed.notify_all()
                    for job in pending:
                        if jobs[job].proc.poll() is None:
                            jobs[job].proc.kill()
                for job in jobs:
                    job.result()
        finally:
            with wire.changed:
                transit = list(wire.transit)
                links = None if wire.link_transit is None else [(*key, value) for key, value in wire.link_transit.items()]
                recovered = [(*key, value) for key, value in wire.recovered.items()]
            report = dict(seconds=round(monotonic() - start, 2), clocks=clocks, started=started, results=results,
                          rounds=args.rounds, round_ticks=timing.limit, active_rounds=active_rounds,
                          first_input=input_starts[0],
                          input_starts=input_starts, start_clocks=start_clocks[0], round_start_clocks=start_clocks,
                          withheld_tick=wire.late_tick,
                          vblanks=[[native.frame for native in room] for room in seats],
                          radio=[radio.forwarded for radio in radios], observations=observations,
                          received=[row for row in transit if not row[1] & SEED_FLAG], applied_lead=lead_samples,
                          received_seeds=[(seat, tick & ~SEED_FLAG, latency) for seat, tick, latency in transit
                                          if tick & SEED_FLAG], seed_events=seed_events, seed_records=seed_records,
                          opening_release=opening_release[0], round_opening_releases=opening_release,
                          received_links=links, recovered=recovered)
            (args.output / "replicas.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report


def compare(report):
    seats = len(report["results"][0])
    rounds = report.get("rounds", 1)
    timing = MatchClock(report.get("round_ticks", ROUND))
    expected = [[timing.stamp(index, tick) for tick in range(timing.first, 0, -INTERVAL)] for index in range(rounds)]
    starts = report.get("input_starts", [report["first_input"]])
    input_ticks = [timing.stamp(index, tick) for index, start in enumerate(starts)
                   for tick in range(INTERVAL, start + 1, INTERVAL)]
    all_packets = {(seat, tick) for seat in range(1, seats + 1) for tick in input_ticks}
    received = report["received"]
    if len(received) != len(all_packets) or {(seat, tick) for seat, tick, _ in received} != all_packets:
        raise RuntimeError("The wire did not deliver every input exactly once")
    links = report["received_links"]
    if links is not None:
        messages = all_packets | {(seat, tick | SEED_FLAG) for seat, tick, _ in report["received_seeds"]}
        expected_links = {(sender, receiver, tick) for sender, tick in messages
                          for receiver in range(1, seats + 1) if receiver != sender}
        if len(links) != len(expected_links) or {row[:3] for row in links} != expected_links:
            raise RuntimeError("The relay did not deliver every message to all other players exactly once")
    reference = report["observations"][0][0]
    samples = [stamp for row in expected for stamp in row]
    if set(reference) != set(samples):
        raise RuntimeError("The reference room missed an original clock sample")
    for room, observations in enumerate(report["observations"], 1):
        for seat, observation in enumerate(observations, 1):
            difference = next((stamp for stamp in samples if observation.get(stamp) != reference[stamp]), None)
            if difference is not None:
                raise RuntimeError(f"Room {room}, seat {seat} diverged in {timing.describe(difference)}. "
                                   f"Expected {reference[difference]}, observed {observation.get(difference)}")
    first_result = report["results"][0][0]
    if not all(result == first_result for row in report["results"] for result in row):
        raise RuntimeError(f"Original rooms disagreed on the result: {report['results']}")
    minimum = min(min(values.values()) for room, row in enumerate(report["applied_lead"])
                  for seat, values in enumerate(row) if seat % 2 != room)
    print(f"{len(samples)} clock samples and the original result agree: {first_result}. "
          f"Inputs arrived at least {minimum:.2f} ms before use.", flush=True)
    for index, stamps in enumerate(expected, 1):
        hp = [reference[stamp][2] for stamp in stamps]
        damage = any(0 < health < hp[0] for health in hp)
        knockout = next((stamp for stamp in stamps if reference[stamp][2] == 0), None)
        revived = knockout is not None and any(reference[stamp][2] == hp[0] for stamp in stamps if stamp < knockout)
        for seat in range(seats):
            position = slice(5 * seat, 5 * seat + 2)
            if all(reference[stamp][position] == reference[stamps[0]][position] for stamp in stamps):
                raise RuntimeError(f"Seat {seat + 1} did not move in round {index}")
        if not (damage and knockout is not None and revived):
            raise RuntimeError(f"Round {index} did not produce the required damage, knockout and revival")
        print(f"Round {index} damage, knockout at timer {knockout & timing.timer_mask}, and revival agree.", flush=True)
    if first_result != (seats, timing.limit * rounds, 0, rounds, 0, 0):
        raise RuntimeError(f"Unexpected official result {first_result} for {rounds} rounds")


def compare_revival_seed(report):
    events = report["seed_events"]
    authority = events[0][0]
    if authority is None or len(report["received_seeds"]) != 1:
        raise RuntimeError("The wire did not deliver the original revival seed exactly once")
    tick, _, seed, _ = authority
    if report["received_seeds"][0][:2] != (1, tick):
        raise RuntimeError("The wire delivered a seed for a different revival")
    for room, seats in enumerate(events):
        for event in seats:
            if event is None or event[0] != tick or event[2:] != (seed, room):
                raise RuntimeError(f"The original revival did not consume the agreed seed: {events}")
    latency = report["received_seeds"][0][2]
    print(f"The original revival seed {seed:08x} arrived in {latency:.2f} ms and was used at timer {tick}.")


def compare_seeds(report, full_round):
    rounds = report.get("rounds", 1)
    timing = MatchClock(report.get("round_ticks", ROUND))
    times = [timing.stamp(index, tick) for index in range(rounds) for tick in range(timing.first, 0, -1)]
    delivered = set(times if full_round else timing.opening)
    expected_messages = {(1, tick) for tick in delivered}
    arrivals = report["received_seeds"]
    if len(arrivals) != len(expected_messages) or {row[:2] for row in arrivals} != expected_messages:
        raise RuntimeError(f"Unexpected seed delivery count or timers: {len(arrivals)}")
    reference = report["seed_records"][0][0]
    for room, seats in enumerate(report["seed_records"]):
        for seat, records in enumerate(seats):
            for tick in times:
                sample = records.get(tick)
                expected = reference.get(tick)
                used_authoritative_seed = room == 1 and tick in delivered
                if sample is None or expected is None or sample[1:] != (expected[1], used_authoritative_seed):
                    raise RuntimeError(f"Seed mismatch in {timing.describe(tick)} for room {room + 1}, "
                                       f"seat {seat + 1}: {sample}")
    distinct = len({sample[1] for sample in reference.values()})
    print(f"All {len(times)} original seeds per runner agreed after {len(arrivals)} deliveries, "
          f"with {distinct} distinct values.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("runner", "rom", "save"):
        parser.add_argument(name, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("output", type=lambda value: Path(value).resolve())
    parser.add_argument("--seats", type=int, choices=(2, 3, 4), default=2)
    parser.add_argument("--rounds", type=int, choices=(1, 3, 5), default=1)
    parser.add_argument("--round-seconds", type=int, choices=(60, 120, 180), default=60)
    parser.add_argument("--delay-ms", type=int, default=50)
    parser.add_argument("--lead", choices=range(INTERVAL, 61, INTERVAL),
                        type=int, default=60)
    parser.add_argument("--late-after", type=int,
                        help="Delay the last guest's input this many ticks after controls begin")
    parser.add_argument("--late-round", type=int, default=1, help="Round for the input delayed by --late-after")
    parser.add_argument("--recovery-ms", type=int, default=0,
                        help="Allow all local runners to wait this long for a late input or seed")
    parser.add_argument("--timeout", type=int, help="Match deadline in seconds, default 12 times the native match duration")
    parser.add_argument("--relay-server", type=Path)
    parser.add_argument("--relay-bridge", type=Path)
    parser.add_argument("--transport", choices=("WebSocket", "WebRTC"), default="WebSocket")
    seed_modes = parser.add_mutually_exclusive_group()
    seed_modes.add_argument("--authoritative-revival-seed", action="store_true",
                            help="Use the native room 1 seed for the first host revival in room 2")
    seed_modes.add_argument("--opening-seeds", action="store_true",
                            help="Verify the original seed stream after delivering three opening seeds")
    seed_modes.add_argument("--match-seeds", action="store_true",
                            help="Deliver the authoritative seed at every original timer of each round")
    parser.add_argument("--late-revival-seed", action="store_true", help="Delay the authoritative revival seed")
    args = parser.parse_args()
    if args.timeout is None:
        args.timeout = 12 * args.round_seconds * args.rounds
    if min(args.delay_ms, args.recovery_ms) < 0 or args.timeout < 1:
        parser.error("Enter a nonnegative delay and a positive room deadline")
    if args.rounds > 1 and not args.match_seeds:
        parser.error("Use --match-seeds to synchronize the original rounds in a multi-round match")
    if args.late_after is not None and (args.late_after < 0 or args.late_after % INTERVAL):
        parser.error("The late-input offset must be a nonnegative multiple of six")
    if not 1 <= args.late_round <= args.rounds or (args.late_round != 1 and args.late_after is None):
        parser.error("Select an available --late-round together with --late-after")
    if args.late_revival_seed and (not args.authoritative_revival_seed or args.late_after is not None):
        parser.error("The delayed revival seed requires seed synchronization and no delayed controller input")
    if (args.relay_server is None) != (args.relay_bridge is None):
        parser.error("Provide both the relay server and the compiled DS relay bridge")
    try:
        states = NATIVE["matching_checkpoints"](args)
    except ValueError as error:
        parser.error(str(error))
    args.output.mkdir(parents=True)
    try:
        report = play(args, states)
    except MissingInput as error:
        result = json.loads((args.output / "replicas.json").read_text(encoding="utf-8"))
        guest = args.seats - 1
        expected = (1 - guest % 2, guest, result["withheld_tick"])
        if args.recovery_ms or not error.published or (error.room, error.seat, error.tick) != expected:
            raise
        print(f"Injected late input rejected before advancing: {error}.", flush=True)
        return
    except MissingRevivalSeed as error:
        result = json.loads((args.output / "replicas.json").read_text(encoding="utf-8"))
        authority = result["seed_events"][0][0]
        if not args.late_revival_seed or authority is None or authority[0] != error.tick or result["received_seeds"]:
            raise
        print(f"Injected late revival seed rejected: {error}.", flush=True)
        return
    if args.late_revival_seed or (args.late_after is not None and not args.recovery_ms):
        raise RuntimeError("The injected late input was not detected")
    if args.late_after is not None:
        receiver = 1 - (args.seats - 1) % 2
        key = (receiver, report["withheld_tick"], "input")
        late = next((row for row in report["recovered"] if row[:3] == key), None)
        if late is None:
            raise RuntimeError("No local room waited for the intentionally late input")
        timing = MatchClock(report["round_ticks"])
        print(f"Room {receiver + 1} resumed at {timing.describe(late[1])} after waiting {late[3]:.3f}s.",
              flush=True)
    compare(report)
    if args.authoritative_revival_seed:
        compare_revival_seed(report)
    if args.opening_seeds or args.match_seeds:
        compare_seeds(report, args.match_seeds)


if __name__ == "__main__":
    main()
