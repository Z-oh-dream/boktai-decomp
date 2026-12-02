# SPDX-License-Identifier: MPL-2.0
"""Export GBA tile previews and MP2K samples, plus DS textures and SWAV samples."""

import argparse
import json
import struct
import wave
import zlib
from collections import defaultdict
from pathlib import Path

from analyze_assets import read_table
from unpack import GBA_BASE, ROM_HASHES, digest, get, json_file, require, save, table, words


SONG_TABLES = {"U32J": (0x25E56C, 1000, 0x2604B0), "U33J": (0x26456C, 1483, 0x2673C8)}
TEX_FORMATS = {
    1: (8, 32, 5), 2: (2, 4, 0), 3: (4, 16, 0), 4: (8, 256, 0), 6: (8, 8, 3),
}
SIGNED_PCM8 = bytes(value ^ 0x80 for value in range(256))
IMA_STEPS = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50,
    55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279,
    307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282,
    1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428,
    4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289,
    16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)
IMA_INDEX = (-1, -1, -1, -1, 2, 4, 6, 8)


def png(root, path, width, height, pixels, color_type):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    stride = width * (4 if color_type == 6 else 1)
    data = b"".join(b"\0" + pixels[i:i + stride] for i in range(0, len(pixels), stride))
    image = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
    image += chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b"")
    return save(root, path, image)


def gba_tiles(root):
    rows = []
    for entry in read_table(root / "assets.tsv"):
        group = entry["group"]
        if group not in ("sprite_package", "tileset_pool"):
            continue
        data = (root / entry["path"]).read_bytes()
        if group == "sprite_package":
            count, = struct.unpack_from("<H", data, 10)
            start, = words(data, 28, 1)
        else:
            count, _, _, start = words(data, 8, 4)
        tiles = get(data, start, count * 32)
        columns = 16 if group == "sprite_package" else 64
        width, height = columns * 8, (count + columns - 1) // columns * 8
        pixels = bytearray(width * height)
        for index in range(count):
            x, y = index % columns * 8, index // columns * 8
            tile = tiles[index * 32:index * 32 + 32]
            for row in range(8):
                target = (y + row) * width + x
                pixels[target:target + 8] = bytes(shade * 17 for packed in tile[row * 4:row * 4 + 4]
                                                for shade in (packed & 15, packed >> 4))
        path = f"previews/{group}/{entry['name_id']}.png"
        rows.append({"group": group, "resource_id": entry["name_id"], "source": entry["path"],
                     "rom_offset": entry["rom_offset"], "tiles": count, "path": path,
                     "sha256": png(root, path, width, height, pixels, 0)})
    table(root / "tile_previews.tsv", rows)
    return len(rows)


def rgba555(color, alpha):
    return bytes([((color >> shift) & 31) * 255 // 31 for shift in (0, 5, 10)] + [alpha])


def texture_pixels(data, surface, palette_count, palette_start):
    param = int(surface["record_0c"], 0)
    kind = (param >> 26) & 7
    bits, _, index_bits = TEX_FORMATS[kind]
    image_width, image_height = (int(surface[name]) for name in ("width", "height"))
    width, height = 8 << ((param >> 20) & 7), 8 << ((param >> 23) & 7)
    origin = int(surface["record_08"], 0)
    left, top = origin & 0xFFFF, origin >> 16
    start = (param & 0xFFFF) * 8
    size = width * height * bits // 8
    require(left + image_width <= width and top + image_height <= height and start + size <= int(surface["pixel_bytes"]),
            f"Texture exceeds DSTX surface bounds: {surface['surface_id']}")
    texels = get(data, int(surface["pixel_block"], 0) + start, size)
    palette = struct.unpack(f"<{palette_count}H", get(data, palette_start, palette_count * 2))
    color_mask = (1 << (index_bits or bits)) - 1
    colors = {}
    for packed in range(256 if bits == 8 else 1 << bits):
        color = packed & color_mask
        if color >= palette_count:
            continue
        alpha = ((packed >> index_bits) * 255 // (255 >> index_bits) if index_bits
                 else 0 if color == 0 and param & (1 << 29) else 255)
        colors[packed] = rgba555(palette[color], alpha)
    pixels = bytearray()
    for y in range(top, top + image_height):
        for x in range(left, left + image_width):
            bit = (y * width + x) * bits
            value = (texels[bit >> 3] >> (bit & 7)) & ((1 << bits) - 1)
            if value not in colors:
                return None
            pixels.extend(colors[value])
    return pixels


def ds_textures(root):
    assets = {entry["key"]: entry for entry in read_table(root / "filedata.tsv") if entry["group"] == "dstx"}
    banks = defaultdict(list)
    for surface in read_table(root / "textures.tsv"):
        banks[surface["archive_key"]].append(surface)
    rows = []
    for key, surfaces in banks.items():
        asset = assets[key]
        data = (root / asset["path"]).read_bytes()
        palette_base = int(surfaces[0]["palette_block"], 0)
        palette_bytes = int(surfaces[0]["palette_bytes"])
        slots = [int(surface["record_10"], 0) for surface in surfaces]
        kinds = [(int(surface["record_0c"], 0) >> 26) & 7 for surface in surfaces]
        # Nitro TEXPLTT_BASE uses 8-byte units for four-color textures and
        # 16-byte units for the other indexed formats. Multiple surfaces may
        # share a base. A packed palette can omit unreferenced trailing colors.
        offsets = [slot * (8 if kind == 2 else 16) for slot, kind in zip(slots, kinds)]
        distinct = sorted(set(offsets))
        require(distinct[-1] < palette_bytes, f"DSTX palette address outside {key}")
        ends = dict(zip(distinct, distinct[1:] + [palette_bytes]))
        for surface, slot, kind, offset in zip(surfaces, slots, kinds, offsets):
            path, sha256 = "", ""
            if kind in TEX_FORMATS:
                count = min(TEX_FORMATS[kind][1], (ends[offset] - offset) // 2)
                pixels = texture_pixels(data, surface, count, palette_base + offset)
                if pixels is not None:
                    path = f"previews/dstx/{key}/{int(surface['slot']):03d}.png"
                    sha256 = png(root, path, int(surface["width"]), int(surface["height"]), pixels, 6)
            rows.append({"archive_key": key, "slot": surface["slot"], "surface_id": surface["surface_id"],
                         "format": kind, "palette_slot": slot, "palette_offset": hex(offset),
                         "source": asset["path"], "path": path,
                         "sha256": sha256, "status": "preview" if path else "palette_unresolved"})
    table(root / "texture_previews.tsv", rows)
    return sum(bool(row["path"]) for row in rows)


def wav(root, path, audio, rate, width):
    dest = root / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dest), "wb") as stream:
        stream.setparams((1, width, rate, 0, "NONE", "not compressed"))
        stream.writeframes(audio)


def ds_adpcm(data):
    sample, raw_index = struct.unpack_from("<hH", data)
    index = min(raw_index & 0x7F, 88)
    result = bytearray(4 * (len(data) - 4))
    offset = 0
    for packed in data[4:]:
        for code in (packed & 15, packed >> 4):
            step = IMA_STEPS[index]
            delta = (step >> 3) + ((step >> 2) if code & 1 else 0)
            delta += ((step >> 1) if code & 2 else 0) + (step if code & 4 else 0)
            sample = max(-32767, min(32767, sample + (-delta if code & 8 else delta)))
            index = max(0, min(88, index + IMA_INDEX[code & 7]))
            struct.pack_into("<h", result, offset, sample)
            offset += 2
    return result


def gba_audio(root, rom, code):
    origin, count, sample_start = SONG_TABLES[code]
    songs, banks = [], set()
    track_starts, sequence_end = [], 0
    for key, (pointer, group_a, group_b) in enumerate(struct.iter_unpack("<IHH", get(rom, origin, count * 8))):
        start = pointer - GBA_BASE
        tracks, blocks, priority, reverb, bank = struct.unpack("<4BI", get(rom, start, 8))
        require(tracks <= 16 and group_a == group_b and group_a <= 31, f"Invalid MP2K entry {key}")
        track_offsets = words(rom, start + 8, tracks)
        require(all(GBA_BASE <= track < GBA_BASE + len(rom) for track in track_offsets), f"Bad tracks at song {key}")
        if tracks:
            require(GBA_BASE < bank < GBA_BASE + origin, f"Unexpected voicegroup for song {key}")
            banks.add(bank - GBA_BASE)
            track_starts.extend(track - GBA_BASE for track in track_offsets)
            sequence_end = max(sequence_end, start + 8 + 4 * tracks)
        songs.append({"song_id": key, "table_rom_offset": hex(origin + key * 8), "header_rom_offset": hex(start),
                      "track_count": tracks, "block_count": blocks, "priority": priority, "reverb": reverb,
                      "player": group_a, "voicegroup_rom_offset": hex(bank - GBA_BASE) if tracks else "",
                      "track_rom_offsets": ",".join(hex(v - GBA_BASE) for v in track_offsets)})
    table(root / "mp2k_songs.tsv", songs)
    sequence_start = min(track_starts)
    require(max(track_starts) < sequence_end and origin + count * 8 <= sample_start < sequence_start,
            "Overlapping MP2K regions")
    sections = []
    for kind, start, end in (("voicegroups", min(banks), origin), ("song_table", origin, origin + count * 8),
                             ("sample_bank", sample_start, sequence_start), ("sequence_bank", sequence_start, sequence_end)):
        path = f"audio/mp2k/{kind}.bin"
        sections.append({"region": kind, "rom_offset": hex(start), "bytes": end - start, "path": path,
                         "sha256": save(root, path, get(rom, start, end - start))})
    table(root / "mp2k_sections.tsv", sections)

    def sample_header(offset):
        if offset + 16 > sequence_start:
            return None
        encoding, flags, frequency, loop, size = struct.unpack_from("<HHIII", rom, offset)
        if (encoding == 0 and flags in (0, 0x4000) and 1000 * 1024 <= frequency <= 96000 * 1024 and
                0 <= loop < size <= sequence_start - offset - 16):
            return frequency, flags, loop, size
        return None

    rows = []
    offset = sample_start
    while offset < sequence_start:
        header = sample_header(offset)
        if header is None:
            # The producer can add one extra aligned word after a sample.
            offset += 4
            header = sample_header(offset)
        require(header is not None, f"Invalid MP2K wave at {offset:#x}")
        frequency, flags, loop, size = header
        path = f"audio/pcm/{offset:06X}.wav"
        pcm = get(rom, offset + 16, size)
        wav(root, path, pcm.translate(SIGNED_PCM8), round(frequency / 1024), 1)
        rows.append({"wave_rom_offset": hex(offset), "frequency_q10": frequency, "samples": size,
                     "loop_sample": loop if flags else "", "pcm_sha256": digest(pcm), "path": path})
        offset = (offset + 16 + size + 3) & ~3
    require(offset == sequence_start, "MP2K sample bank has trailing bytes")
    table(root / "mp2k_samples.tsv", rows)
    return {"mp2k_entries": len(songs), "pcm_samples": len(rows)}


def ds_audio(root):
    rows = []
    for bank in read_table(root / "sdat.tsv"):
        if bank["group"] != "SWAR":
            continue
        data = (root / bank["path"]).read_bytes()
        size, = words(data, 8, 1)
        count, = words(data, 0x38, 1)
        require(data[:4] == b"SWAR" and data[0x10:0x14] == b"DATA" and size <= len(data), "Invalid SWAR header")
        starts = words(data, 0x3C, count)
        for slot, (start, end) in enumerate(zip(starts, starts[1:] + (size,))):
            require(0x3C + count * 4 <= start and start + 12 <= end <= size, f"Invalid SWAR wave {slot}")
            encoding, loop, rate, _, loop_start, tail = struct.unpack_from("<BBHHHI", data, start)
            wave_bytes = 4 * (loop_start + tail)
            require(encoding <= 2 and loop <= 1 and rate and (encoding != 2 or wave_bytes >= 4) and
                    start + 12 + wave_bytes <= end,
                    f"Invalid wave header for SWAR {bank['file_id']} / {slot}")
            payload = get(data, start, 12 + wave_bytes)
            path = f"audio/swav/{int(bank['file_id']):04d}/{slot:04d}.swav"
            header = struct.pack("<4sHHIHH4sI", b"SWAV", 0xFEFF, 0x100, 24 + len(payload), 16, 1,
                                 b"DATA", 8 + len(payload))
            sha256 = save(root, path, header + payload)
            audio = payload[12:]
            if encoding == 0:
                audio = audio.translate(SIGNED_PCM8)
            elif encoding == 2:
                audio = ds_adpcm(audio)
            playable = f"audio/wav/{int(bank['file_id']):04d}/{slot:04d}.wav"
            wav(root, playable, audio, rate, 1 if encoding == 0 else 2)
            rows.append({"file_id": bank["file_id"], "wave_id": slot, "encoding": ("pcm8", "pcm16", "adpcm")[encoding],
                         "rom_offset": hex(int(bank["rom_offset"], 0) + start), "sample_rate": rate,
                         "loop_words": loop_start if loop else "", "path": path, "sha256": sha256,
                         "wav_path": playable})
    table(root / "swar_waves.tsv", rows)
    return {"waves": len(rows), "pcm_wav": len(rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research", type=Path, required=True)
    parser.add_argument("gba_roms", nargs=2, type=Path)
    args = parser.parse_args()
    root = args.research
    hashes = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    output = {}
    for path in args.gba_roms:
        rom = path.read_bytes()
        revision = digest(rom)
        code = rom[0xAC:0xB0].decode("ascii")
        require(code in SONG_TABLES and code not in output and revision in ROM_HASHES[code] and
                revision == hashes[code]["rom_sha256"], f"Mismatched GBA ROM {path.name}")
        output[code] = {"tile_previews": gba_tiles(root / code), **gba_audio(root / code, rom, code)}
    output["ALKJ"] = {"texture_previews": ds_textures(root / "ALKJ"), **ds_audio(root / "ALKJ")}
    json_file(root / "media.json", output)


if __name__ == "__main__":
    main()
