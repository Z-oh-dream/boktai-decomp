# SPDX-License-Identifier: MPL-2.0

import argparse
import hashlib
import json
from pathlib import Path
from shutil import copyfile
import struct
from tempfile import TemporaryDirectory


ALKJ = "0918875a071382be3155be36de8a7cd34613eba250e0b32bc3be20b8998b550c"
MODULE_MARKER = bytes.fromhex("2106c0dedec00621")
# These ARM9 callbacks matched overlay 65 in captured room, loadout and
# arena frames. Its Nitro SDK initializer list contains only a null word.
WIRELESS_ENTRY_POINTS = (
    0x020F9378, 0x020F9C48, 0x02100234, 0x021006D0, 0x02101314,
)


def words(data, at, count):
    return struct.unpack_from(f"<{count}I", data, at)


def section(data, offset, length):
    if not (0 <= offset <= len(data) and 0 <= length <= len(data) - offset):
        raise ValueError("An ALKJ ROM section is outside the cartridge")
    return data[offset : offset + length]


def blz(data):
    """Decode the backwards Nitro SDK format used for ALKJ code banks."""
    descriptor, extra = words(data, len(data) - 8, 2)
    header, packed = descriptor >> 24, descriptor & 0xFFFFFF
    if not 8 <= header <= packed <= len(data) or not 0 < extra <= 4 * 1024 * 1024:
        raise ValueError("Invalid ALKJ code bank footer")
    stop = len(data) - packed
    source, destination = len(data) - header, len(data) + extra
    result = bytearray(data) + bytearray(extra)
    while destination > stop:
        if source <= stop:
            raise ValueError("Truncated ALKJ code bank flags")
        source -= 1
        flags = data[source]
        for bit in range(7, -1, -1):
            if destination == stop:
                break
            compressed = flags & (1 << bit)
            width = 2 if compressed else 1
            source -= width
            if source < stop:
                raise ValueError("Truncated ALKJ code bank token")
            if not compressed:
                destination -= 1
                result[destination] = data[source]
                continue
            token = int.from_bytes(data[source : source + 2], "little")
            length, distance = (token >> 12) + 3, (token & 0xFFF) + 3
            if length > destination - stop or destination + distance > len(result):
                raise ValueError("Invalid ALKJ code bank backreference")
            for _ in range(length):
                destination -= 1
                result[destination] = result[destination + distance]
    if source != stop:
        raise ValueError("ALKJ code bank has unread compressed bytes")
    return bytes(result)


def title_bank(rom, cpu, descriptor):
    offset, entry, load, size = words(rom, descriptor, 4)
    stored = section(rom, offset, size)
    cpu_data = stored
    if cpu == "arm9":
        marker = stored.find(MODULE_MARKER)
        if marker < 28:
            raise ValueError("ALKJ ARM9 module parameters are missing")
        compressed_end, = words(stored, marker - 8, 1)
        if compressed_end - load != size:
            raise ValueError("Unexpected ALKJ ARM9 compressed range")
        cpu_data = blz(stored)
    return {"bank": f"alkj_{cpu}_main", "cpu": cpu, "load_address": load,
            "entry_points": [entry], "rom_offset": offset, "stored_size": size}, cpu_data


def overlays(rom):
    fat, fat_size = words(rom, 0x48, 2)
    records, table_size = words(rom, 0x50, 2)
    table = section(rom, records, table_size)
    if table_size % 32 or fat_size % 8:
        raise ValueError("Invalid ALKJ overlay or file table length")
    seen = set()
    for record in struct.iter_unpack("<8I", table):
        index, load, size, bss, init, init_end, file_id, flags = record
        if index in seen or file_id >= fat_size // 8 or flags >> 24 != 1:
            raise ValueError("Invalid ALKJ overlay entry")
        seen.add(index)
        start, end = words(rom, fat + file_id * 8, 2)
        stored_size = flags & 0xFFFFFF
        if stored_size != end - start:
            raise ValueError("ALKJ overlay sizes do not agree")
        data = blz(section(rom, start, stored_size))
        if len(data) != size or not load <= init <= init_end <= load + size:
            raise ValueError("Malformed ALKJ overlay load range")
        constructors = section(data, init - load, init_end - init)
        entries = sorted({address for (address,) in struct.iter_unpack("<I", constructors)
                          if load <= (address & ~1) < load + size})
        if index == 65:
            if any(not load <= address <= load + size - 4 for address in WIRELESS_ENTRY_POINTS):
                raise ValueError("ALKJ wireless callback outside its overlay")
            entries = sorted(set(entries).union(WIRELESS_ENTRY_POINTS))
        yield ({"bank": f"alkj_arm9_ov{index:02}", "cpu": "arm9", "load_address": load,
                "entry_points": entries, "rom_offset": start, "stored_size": stored_size,
                "overlay": index, "bss_size": bss}, data)


def write_bank(directory, record, data):
    name, cpu = record["bank"], record["cpu"]
    load, entries = record["load_address"], record["entry_points"]
    sha = hashlib.sha1(data).hexdigest()
    record.update(decoded_size=len(data), sha1=sha, sha256=hashlib.sha256(data).hexdigest())
    (directory / (name + ".bin")).write_bytes(data)
    if entries:
        mode = "armv5te" if cpu == "arm9" else "armv4t"
        config = (f'[program]\nname = "{name}"\nid = "{name}"\ncpu = "{cpu}"\nisa = "{mode}"\n'
                  f"load_address = {load:#010x}\nsize = {len(data):#x}\nentry_pc = {entries[0] & ~1:#010x}\n"
                  f'\n[identity]\nsha1 = "{sha}"\n')
        for entry in entries:
            thumb = "thumb" if entry & 1 else "arm"
            config += f'\n[[entry_point]]\naddr = {entry & ~1:#010x}\nmode = "{thumb}"\n'
        (directory / (name + ".toml")).write_text(config, encoding="ascii")


def write_coverage_layout(directory, manifest):
    """Lay out images for ndsrecomp's coverage-ingestion tool."""
    inputs = directory / "coverage-inputs"
    overlay_root = inputs / "overlays"
    overlay_root.mkdir(parents=True)
    overlays = []
    for bank in manifest:
        name = bank["bank"]
        image = directory / (name + ".bin")
        if "overlay" in bank:
            filename = f"overlay_{bank['overlay']:03}.bin"
            copyfile(image, overlay_root / filename)
            overlays.append({"file": filename, "load_address": f"{bank['load_address']:#010x}"})
        else:
            cpu = bank["cpu"]
            copyfile(image, inputs / (cpu + ".bin"))
            copyfile(directory / (name + ".toml"), inputs / (cpu + ".toml"))
    (inputs / "overlays.json").write_text(json.dumps(overlays, indent=2) + "\n", encoding="ascii")


def prepare(rom_path, output, coverage_layout=False):
    if rom_path.stat().st_size != 128 * 1024 * 1024:
        raise ValueError("Input must be the supported ALKJ 1.0 cartridge dump")
    rom = rom_path.read_bytes()
    if rom[0x0C:0x10] != b"ALKJ" or hashlib.sha256(rom).hexdigest() != ALKJ:
        raise ValueError("Input must be the supported ALKJ 1.0 cartridge dump")
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent, prefix=".alkj-recomp-") as temp:
        files = Path(temp) / "banks"
        files.mkdir()
        manifest = []
        for record, data in (title_bank(rom, "arm9", 0x20), title_bank(rom, "arm7", 0x30)):
            write_bank(files, record, data)
            manifest.append(record)
        for record, data in overlays(rom):
            write_bank(files, record, data)
            manifest.append(record)
        identity = {"rom_sha256": ALKJ, "rom_sha1": hashlib.sha1(rom).hexdigest(), "banks": manifest}
        (files / "banks.json").write_text(json.dumps(identity, indent=2) + "\n", encoding="ascii")
        (files / "runner.toml").write_text(
            '[cartridge]\nsave_type = "eeprom"\nsave_size = 65536\n', encoding="ascii"
        )
        if coverage_layout:
            write_coverage_layout(files, manifest)
        files.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Prepare local ALKJ code banks for ndsrecomp.")
    parser.add_argument("rom", type=Path)
    parser.add_argument("output", type=Path, help="new directory for extracted local code and seed configurations")
    parser.add_argument("--coverage-layout", action="store_true",
                        help="also prepare images for ndsrecomp coverage ingestion")
    args = parser.parse_args()
    prepare(args.rom, args.output.resolve(), args.coverage_layout)
