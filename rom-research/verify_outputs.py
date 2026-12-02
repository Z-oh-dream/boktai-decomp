# SPDX-License-Identifier: MPL-2.0
"""Check extracted files against their source ROMs and validate the three GoldenTrace runs."""

import argparse
import json
import struct
import wave
import zlib
from pathlib import Path

from analyze_assets import read_table
from golden_trace import open_trace
from record_battle import verify
from unpack import digest, get, json_file, lz10, require


def disk_file(root, row):
    path = root / row["path"]
    data = path.read_bytes()
    require(digest(data) == row["sha256"], f"Hash mismatch: {path}")
    return data


def verify_png(data, path):
    require(data[:8] == b"\x89PNG\r\n\x1a\n", f"Invalid PNG: {path}")
    cursor, pixels, header, tag = 8, [], None, None
    while cursor < len(data):
        size, tag = struct.unpack_from(">I4s", data, cursor)
        chunk = get(data, cursor + 8, size)
        crc, = struct.unpack_from(">I", data, cursor + 8 + size)
        require(crc == zlib.crc32(tag + chunk), f"Invalid {tag!r} PNG CRC: {path}")
        cursor += size + 12
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", chunk)
        elif tag == b"IDAT":
            pixels.append(chunk)
        elif tag == b"IEND":
            break
    require(tag == b"IEND" and cursor == len(data) and header is not None, f"Incomplete PNG: {path}")
    width, height, depth, color, _, _, interlace = header
    require(depth == 8 and color in (0, 6) and interlace == 0 and width and height, f"Unexpected PNG format: {path}")
    expected = height * (1 + width * (4 if color == 6 else 1))
    require(len(zlib.decompress(b"".join(pixels))) == expected, f"Wrong PNG payload size: {path}")


def images(root, indexes):
    paths = set()
    for name in indexes:
        for row in read_table(root / name):
            path = row["path"]
            if not path:
                continue
            require(path not in paths, f"Duplicate image path: {path}")
            paths.add(path)
            verify_png(disk_file(root, row), path)
    return len(paths)


def gba(root, rom, game):
    pngs = images(root, ("tile_previews.tsv", "sprite_frames.tsv"))
    for row in read_table(root / "mp2k_sections.tsv"):
        require(disk_file(root, row) == get(rom, int(row["rom_offset"], 0), int(row["bytes"])), "MP2K region mismatch")
    samples = read_table(root / "mp2k_samples.tsv")
    for row in samples:
        count = int(row["samples"])
        origin = int(row["wave_rom_offset"], 0) + 16
        data = get(rom, origin, count)
        with wave.open(str(root / row["path"])) as audio:
            require(audio.getnframes() == count and digest(data) == row["pcm_sha256"] and
                    bytes(value ^ 128 for value in audio.readframes(count)) == data, f"PCM mismatch at {origin:#x}")
    maps = read_table(root / "map_grids.tsv")
    for row in maps:
        payload = json.loads(disk_file(root, row))
        require(len(payload["layers"]) == int(row["layers"]) and
                all(len(layer["rows"]) == layer["height"] and all(len(line) == layer["width"] for line in layer["rows"])
                    for layer in payload["layers"]), f"Map shape mismatch: {row['map_id']}")
    if game == "U32J":
        require([int(row["id"]) for row in read_table(root / "weapons.tsv")] == list(range(66)), "Missing weapon IDs")
        for row in read_table(root / "weapon_affixes.tsv"):
            value, = struct.unpack_from("<I", rom, int(row["rom_offset"], 0))
            require(value == int(row["effect_id"]) + 256 * int(row["value"]), "Affix row disagrees with source ROM")
    else:
        parts = read_table(root / "bike_part_stats.tsv")
        require(len(parts) == len({(row["kind"], row["part_id"]) for row in parts}) == 48, "Incomplete bike stats")
    return {"png": pngs, "wav": len(samples), "maps": len(maps)}


def ds(root, rom):
    pngs = images(root, ("texture_previews.tsv",))
    waves = read_table(root / "swar_waves.tsv")
    for row in waves:
        data = disk_file(root, row)
        origin = int(row["rom_offset"], 0)
        require(data[:4] == b"SWAV" and data[24:] == get(rom, origin, len(data) - 24), f"SWAV mismatch: {row['path']}")
        payload = len(data) - 36
        samples = {"pcm8": payload, "pcm16": payload // 2, "adpcm": (payload - 4) * 2}[row["encoding"]]
        with wave.open(str(root / row["wav_path"])) as audio:
            require(audio.getnframes() == samples and audio.getframerate() == int(row["sample_rate"]),
                    f"Wrong WAV size or rate: {row['wav_path']}")
    maps = set()
    for row in read_table(root / "stage_payloads.tsv"):
        if row["path"] in maps:
            continue
        maps.add(row["path"])
        offset, size = int(row["rom_offset"], 0), int(row["lz10_bytes"])
        require(lz10(get(rom, offset, size)) == (disk_file(root, row), size), f"Stage mismatch: {row['stage']}")
    commands = read_table(root / "battle_stage_loadouts.tsv")
    slots = [int(row["observed_id"]) for row in read_table(root / "battle_loadout_slots.tsv")
             if row["selector"] == "item_slot" and row["observed_id"] not in ("", "-1")]
    require(slots and all([int(row["id"]) for row in commands if row["selector"] == "item" and row["stage"] == stage] == slots
                          for stage in ("L2", "M2")), "DS stage item IDs disagree with the captured controller")
    return {"png": pngs, "wav": len(waves), "maps": len(maps)}


def verify_results(root, game, source_hash):
    result_field = {"U32J": (0x130, "H"), "U33J": (0x24C, "I"), "ALKJ": (0xCAC, "H")}[game]
    report = verify(root, source_hash, 2)
    for seat in report["seats"]:
        with open_trace(root / seat["trace"]) as (header, records):
            result = None
            for number, (_, _, state, _, _) in enumerate(records, 1):
                if number == seat["result_frame"]:
                    offset, fmt = result_field
                    result = list(struct.unpack_from(f"<2{fmt}", state, offset))
            require(result == report["result"][2:] and header["rom_sha256"] == source_hash,
                    f"Raw result does not match {game} seat {seat['seat']}")
    return len(report["seats"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("u32j_rom", type=Path)
    parser.add_argument("u33j_rom", type=Path)
    parser.add_argument("alkj_rom", type=Path)
    args = parser.parse_args()
    assets = args.output / "assets-jp"
    expected = json.loads((assets / "summary.json").read_text(encoding="utf-8"))
    checks = {}
    for game, path in zip(("U32J", "U33J", "ALKJ"), (args.u32j_rom, args.u33j_rom, args.alkj_rom)):
        data = path.read_bytes()
        source_hash = digest(data)
        require(source_hash == expected[game]["rom_sha256"], f"Origin SHA-256 mismatch: {game}")
        checks[game] = ds(assets / game, data) if game == "ALKJ" else gba(assets / game, data, game)
        checks[game]["traces"] = verify_results(args.output / "golden" / game, game, source_hash)
    report = {"status": "passed", "verified_outputs": checks}
    json_file(args.output / "verification.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
