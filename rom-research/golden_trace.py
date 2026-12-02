# SPDX-License-Identifier: MPL-2.0
"""Inspect and compare boksol frame traces."""

import argparse
import json
import struct
from contextlib import contextmanager
from itertools import zip_longest
from pathlib import Path


GAMES = ("U32J", "U33J", "ALKJ")
SNAPSHOT_BYTES = (756, 0x254, 0xD88)
FRAME = struct.Struct("<IiiiQ32s")
EXTENSION = struct.Struct("<BBBH")
HASH_FIELDS = ("rom_sha256", "save_sha256", "checkpoint_sha256", "settings_sha256", "core_sha256")


def read(stream, count):
    data = stream.read(count)
    if len(data) != count:
        raise ValueError(f"Truncated trace at byte {stream.tell()}")
    return data


def frames(stream, game, version):
    frame = 0
    while True:
        marker = read(stream, 1)
        if marker == b"\0":
            if struct.unpack("<I", read(stream, 4))[0] != frame or stream.read(1) or not frame:
                raise ValueError("Invalid frame count or trailing data")
            return
        if marker != b"\1":
            raise ValueError(f"Unknown record after frame {frame}")
        frame += 1
        number, keys, x, y, memory, image = FRAME.unpack(read(stream, FRAME.size))
        if number != frame:
            raise ValueError(f"Expected frame {frame}, found {number}")
        phase, gate, race_setup, snapshot = None, None, None, b""
        if version == 3:
            phase, gate, race_setup, size = EXTENSION.unpack(read(stream, EXTENSION.size))
            if gate > 2 or race_setup > 1 or size not in (0, SNAPSHOT_BYTES[game]):
                raise ValueError(f"Invalid state record at frame {frame}")
            snapshot = read(stream, size)
        yield (keys, x, y), (phase, gate, race_setup), snapshot, memory, image


@contextmanager
def open_trace(path):
    with path.open("rb") as stream:
        magic, version, game, seat, count, reserved = struct.unpack("<8sHBBBB", read(stream, 14))
        if (magic != b"BOKTRACE" or version not in (2, 3) or game >= len(GAMES) or reserved or
                not 1 <= count <= 4 or not (1 <= seat <= count or (seat == 0 and count == 1))):
            raise ValueError(f"Unsupported trace header in {path}")
        header = {"version": version, "game": GAMES[game], "seat": seat, "seats": count}
        header.update({name: read(stream, 32).hex() for name in HASH_FIELDS})
        yield header, frames(stream, game, version)


def inspect(path):
    with open_trace(path) as (header, records):
        previous = None
        changes, snapshots, count, gaps = 0, 0, 0, 0
        start, finish = None, None
        for count, (controls, launch, state, _, _) in enumerate(records, 1):
            changes += previous is not None and previous != controls
            previous = controls
            if not state:
                if start is not None and finish is None:
                    gaps += 1
                continue
            snapshots += 1
            if header["game"] == "ALKJ":
                phase = struct.unpack_from("<I", state, 0xC)[0]
                live, result = launch[0] == 3 and phase == 0x31, phase == 0x33
            else:
                phase = state[0x1C]
                live, result = (phase == 12, phase == 14) if header["game"] == "U32J" else (
                    phase == 0x11 and state[0x23] == 1, phase == 0x14 and state[0x23] == 4)
            if start is None and live:
                start = count
            if finish is None and result and start is not None:
                finish = count
        return {**header, "frames": count, "input_transitions": changes, "snapshots": snapshots,
                "battle_frame": start, "result_frame": finish, "missing_battle_snapshots": gaps}


def compare(reference, candidate):
    with open_trace(reference) as (expected, left), open_trace(candidate) as (actual, right):
        for key in expected:
            if key != "core_sha256" and expected[key] != actual[key]:
                raise ValueError(f"Different {key}")
        for number, (a, b) in enumerate(zip_longest(left, right), 1):
            if a is None or b is None:
                raise ValueError(f"Different lengths at frame {number}")
            for label, x, y in zip(("input", "launch controls", "battle snapshot", "RAM fingerprint", "image"), a, b):
                if x != y:
                    if label == "battle snapshot" and len(x) == len(y):
                        offset = next(i for i, (m, n) in enumerate(zip(x, y)) if m != n)
                        label += f" at offset {offset:#x} ({x[offset]:02x} != {y[offset]:02x})"
                    raise ValueError(f"Different {label} at frame {number}")
        return number


def dump_jsonl(path):
    with open_trace(path) as (header, records):
        print(json.dumps({"type": "header", **header}, separators=(",", ":")))
        for frame, (controls, launch, state, memory, image) in enumerate(records, 1):
            keys, x, y = controls
            phase, gate, race = launch
            row = {"type": "frame", "frame": frame, "keys": keys, "x": x, "y": y,
                   "phase": phase, "wireless_gate": gate, "race_setup": race,
                   "ram_fingerprint": f"{memory:016x}", "image_sha256": image.hex(),
                   "battle_snapshot_hex": state.hex()}
            print(json.dumps(row, separators=(",", ":")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path, nargs="?")
    parser.add_argument("--dump-jsonl", action="store_true")
    args = parser.parse_args()
    if args.dump_jsonl and args.candidate:
        parser.error("--dump-jsonl accepts only one trace")
    try:
        if args.dump_jsonl:
            dump_jsonl(args.reference)
        elif args.candidate is None:
            print(json.dumps(inspect(args.reference), indent=2))
        else:
            print(f"{compare(args.reference, args.candidate)} matching frames")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
