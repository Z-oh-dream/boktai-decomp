"""Extract and index the three ROM revisions in boksol's supported-game table."""

import argparse
import csv
import hashlib
import json
import re
import struct
from collections import Counter
from pathlib import Path


ROM_HASHES = {
    "U32J": frozenset(("65856f9d2eff795ae2aa5c3162e6a5f093dad40bedcb148be5a7d72c8d8ee7e3",
                       "f555858d6e3b70c8b4a86e5fa10d9385bca1e6bb5a67581863114756790665a3")),
    "U33J": frozenset(("0b170fc99def2ca5bdebbfd642327e135304adba1e3e0bfd5d66cdd298adb90f",
                       "9b1ca6a6007c3278dd265d42a3a91ed1380fda155b6692958fae66f9c9b9d3aa")),
    "ALKJ": frozenset(("0918875a071382be3155be36de8a7cd34613eba250e0b32bc3be20b8998b550c",)),
}
GBA_BASE = 0x08000000
GBA_DIRECTORIES = {"U32J": 0x5B0CE4, "U33J": 0x614D6C}
U32J_ORIGINAL = "65856f9d2eff795ae2aa5c3162e6a5f093dad40bedcb148be5a7d72c8d8ee7e3"
GBA_GROUPS = {
    0x92255130: "animation",
    0x9305D710: "palette",
    0x9A654679: "obj_palette_pool",
    0x9B052117: "large_sprite_pool",
    0xA7056D24: "font",
    0xA8D9A41E: "gcl",
    0xA8D949BC: "gcl",
    0xAF05AC2C: "terrain_hp",
    0xC305E53E: "map_mp",
    0xC8E55F29: "sprite_package",
    0xCEE54F2D: "tileset_pool",
    0xCF050A4D: "unknown_CF050A4D",
}
DS_TAGS = {b"xtsd": "dstx", b"3gsd": "dsg3", b"fesd": "dsef",
           b"tmsd": "dsmt", b"cgsd": "dsgc", b"HP\0\0": "terrain_hp"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def get(data, start, size):
    require(0 <= start <= len(data) and 0 <= size <= len(data) - start,
            f"Invalid range {start:#x}+{size:#x} in {len(data):#x} bytes")
    return data[start:start + size]


def words(data, start, count):
    return struct.unpack_from(f"<{count}I", data, start)


def json_file(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def table(path, rows):
    require(rows, f"Empty table {path.name}")
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def save(root, name, data):
    dest = root / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return digest(data)


def lz10(data):
    """BIOS LZ10. Return the decoded bytes and the consumed stream length."""
    require(len(data) >= 4 and data[0] == 0x10, "Missing LZ10 header")
    size = int.from_bytes(data[1:4], "little")
    require(size > 0, "Empty LZ10 payload")
    offset, output = 4, bytearray()
    while len(output) < size:
        flags = get(data, offset, 1)[0]
        offset += 1
        for bit in range(7, -1, -1):
            if len(output) == size:
                break
            if flags & (1 << bit):
                first, second = get(data, offset, 2)
                length = 3 + (first >> 4)
                distance = 1 + ((first & 15) << 8) + second
                require(distance <= len(output) and length <= size - len(output), "Invalid LZ10 reference")
                for _ in range(length):
                    output.append(output[-distance])
                offset += 2
            else:
                output.append(get(data, offset, 1)[0])
                offset += 1
    return bytes(output), offset


def blz(data):
    """Nintendo DS executable LZ, whose references are decoded from end to start."""
    word, added = words(data, len(data) - 8, 2)
    header, packed = word >> 24, word & 0xFFFFFF
    require(8 <= header <= packed <= len(data) and 0 < added < 0x01000000, "Invalid BLZ footer")
    first = len(data) - packed
    cursor, position = len(data) - header, len(data) + added
    output = bytearray(data[:first]) + bytearray(position - first)
    while position > first:
        cursor -= 1
        require(cursor >= first, "Truncated BLZ flags")
        flags = data[cursor]
        for bit in range(7, -1, -1):
            if position == first:
                break
            if flags & (1 << bit):
                cursor -= 2
                require(cursor >= first, "Truncated BLZ reference")
                hi, lo = data[cursor + 1], data[cursor]
                length = (hi >> 4) + 3
                distance = ((hi & 15) << 8) + lo + 3
                require(position + distance <= len(output) and position - length >= first,
                        "Invalid BLZ reference")
                for _ in range(length):
                    position -= 1
                    output[position] = output[position + distance]
            else:
                cursor -= 1
                require(cursor >= first, "Truncated BLZ literal")
                position -= 1
                output[position] = data[cursor]
    return bytes(output)


def gba_extract(data, code, root, sha256):
    directory = 0x5B0D90 if sha256 == U32J_ORIGINAL else GBA_DIRECTORIES[code]
    directory_pairs = [words(data, directory + j * 8, 2) for j in range(11)]
    require(words(data, directory + 88, 2) == (0, 0), "GBA directory terminator mismatch")
    require([k for k, _ in directory_pairs] == sorted(k for k, _ in directory_pairs),
            "GBA directory keys are unsorted")
    pairs = sorted((addr - GBA_BASE, key) for key, addr in directory_pairs)
    rows, groups = [], []
    for (start, key), end in zip(pairs, [p[0] for p in pairs[1:]] + [len(data)]):
        group = GBA_GROUPS[key]
        extent = get(data, start, end - start)
        if group == "gcl":
            # The image uses a header size pair. Keep the remaining cart range visible in the index.
            count = 1
            ids = [None]
            starts = [0]
        else:
            count, names, offsets, body = words(extent, 0, 4)
            require(0 < count <= 2048 and names == 16 and names + 2 * count <= offsets
                    and offsets + 4 * count <= body < len(extent), f"Invalid GBA archive {group}")
            ids = struct.unpack_from(f"<{count}H", extent, names)
            starts = words(extent, offsets, count)
            require(list(ids) == sorted(set(ids)) and list(starts) == sorted(set(starts))
                    and starts[0] == body and starts[-1] < len(extent), f"Invalid GBA index {group}")
        groups.append({"key": f"{key:08X}", "group": group, "offset": f"0x{start:X}",
                       "boundary": f"0x{end:X}", "entries": count})
        for idx, (ident, entry, next_entry) in enumerate(zip(ids, starts, list(starts[1:]) + [len(extent)])):
            offset = start + entry
            entry_data = extent[entry:next_entry]
            tag = f"{ident:04X}" if ident is not None else "image"
            path = f"assets/{group}/{idx:04d}-{tag}.bin"
            codec, decoded, consumed = "raw", None, None
            if group in ("map_mp", "terrain_hp") and entry_data[0] == 0x10:
                decoded, consumed = lz10(entry_data)
                signature = b"MP\0\0" if group == "map_mp" else b"HP\0\0"
                require(decoded[4:8] == signature and words(decoded, 0, 1)[0] >> 8 == len(decoded),
                        f"Wrong decoded header at {offset:#x}")
                codec = "lz10"
            elif group == "map_mp":
                require(entry_data[:4] == b"MP\0\0", f"Unexpected map at {offset:#x}")
            elif group == "palette":
                require(len(entry_data) == 532, f"Unexpected palette length at {offset:#x}")
            decoded_path = path.replace("assets/", "decoded/", 1)
            rows.append({"group": group, "key": f"{key:08X}", "name_id": tag, "rom_offset": f"0x{offset:X}",
                         "address": f"0x{GBA_BASE + offset:08X}", "extent_bytes": len(entry_data),
                         "boundary_basis": "next_entry" if idx + 1 < count else "next_segment_or_rom_end",
                         "codec": codec, "stream_bytes": consumed or "", "decoded_bytes": len(decoded) if decoded else "",
                         "path": path, "sha256": save(root, path, entry_data),
                         "decoded_path": decoded_path if decoded else "",
                         "decoded_sha256": save(root, decoded_path, decoded) if decoded else ""})
    table(root / "assets.tsv", rows)
    table(root / "archives.tsv", groups)
    return {"resource_directory_offset": f"0x{directory:X}", "entry_count": len(rows),
            "groups": dict(Counter(row["group"] for row in rows)),
            "lz10_decoded": sum(row["codec"] == "lz10" for row in rows),
            "boot_instruction_le": f"0x{words(data, 0, 1)[0]:08X}"}


def nitro_names(fnt, file_count):
    dir_count = struct.unpack_from("<H", fnt, 6)[0]
    require(0 < dir_count <= 4096 and 8 * dir_count <= len(fnt), "Invalid Nitro FNT")
    names, visited = {}, set()

    def visit(index, folder, expected_parent):
        require(0 <= index < dir_count and index not in visited, "Invalid or repeated Nitro directory")
        visited.add(index)
        cursor, file_id, parent = struct.unpack_from("<IHH", fnt, index * 8)
        require(parent == expected_parent and dir_count * 8 <= cursor < len(fnt), "Invalid Nitro directory header")
        while True:
            kind = get(fnt, cursor, 1)[0]
            cursor += 1
            if not kind:
                return
            size = kind & 127
            name = get(fnt, cursor, size).decode("ascii")
            require(name not in ("", ".", "..") and re.fullmatch(r"[a-zA-Z0-9_. +@!()-]+", name),
                    f"Unexpected Nitro path segment {name!r}")
            cursor += size
            if kind & 128:
                child = struct.unpack("<H", get(fnt, cursor, 2))[0]
                cursor += 2
                visit(child - 0xF000, folder + name + "/", index + 0xF000)
            else:
                require(0 <= file_id < file_count and file_id not in names, "Invalid or repeated Nitro file ID")
                names[file_id] = folder + name
                file_id += 1

    visit(0, "", dir_count)
    require(len(visited) == dir_count and len(set(names.values())) == len(names), "Incomplete or ambiguous Nitro FNT")
    return names


def nitro_fat(data, offset, size):
    return list(struct.iter_unpack("<II", get(data, offset, size)))


def blob_row(root, path, offset, blob, **fields):
    return {**fields, "rom_offset": f"0x{offset:X}", "bytes": len(blob),
            "magic": blob[:8].hex(" "), "path": path, "sha256": save(root, path, blob)}


def ds_executable(data, root, cpu, header):
    offset, entry, base, size = words(data, header, 4)
    raw = get(data, offset, size)
    name = f"program/{cpu}.bin"
    result = blob_row(root, name, offset, raw, cpu=cpu, entry=f"0x{entry:08X}", load=f"0x{base:08X}")
    if cpu == "arm9":
        raw = blz(raw)
        result.update(decoded_path="program/arm9.dec.bin", decoded_size=len(raw),
                      decoded_sha256=save(root, "program/arm9.dec.bin", raw))
    return result


def ds_custom(root, base):
    table_offset, file_table = base["filetbl.tbl"]
    data_offset, file_data = base["data/filedata.dat"]
    rows, previous_key, previous_end = [], -1, 0
    for j, (key, offset, size, raw_size) in enumerate(struct.iter_unpack("<4I", file_table)):
        require(key > previous_key and offset >= previous_end and offset % 512 == 0 and size > 0,
                f"Unsorted or overlapping ALKJ file table row {j}")
        packed = get(file_data, offset, size)
        previous_key, previous_end = key, offset + size
        decoded = None
        if raw_size != size:
            require(packed[:4] == b"\x1d\xdaB\x00", f"Unknown ALKJ compression wrapper at row {j}")
            decoded, consumed = lz10(packed[4:])
            require(len(decoded) == raw_size and consumed + 4 == size, f"Wrong ALKJ unpacked extent at row {j}")
        payload = decoded if decoded is not None else packed
        group = DS_TAGS.get(payload[:4], "unidentified")
        path = f"filedata/{group}/{key:08X}.bin"
        packed_path = f"filedata-packed/{key:08X}.bin"
        rows.append(blob_row(root, path, data_offset + offset, payload, row=j, key=f"{key:08X}",
                             table_rom_offset=f"0x{table_offset + j * 16:X}", relative_offset=f"0x{offset:X}",
                             group=group, codec="wrapper_lz10" if decoded else "raw", stored_bytes=size,
                             packed_path=packed_path if decoded else "",
                             packed_sha256=save(root, packed_path, packed) if decoded else ""))
    table(root / "filedata.tsv", rows)
    return rows


def ds_utility(root, base):
    origin, data = base["dwc/utility.bin"]
    fnt, fnt_size, fat, fat_size = words(data, 0, 4)
    spans = nitro_fat(data, fat, fat_size)
    names = nitro_names(get(data, fnt, fnt_size), len(spans))
    rows = []
    for j, (start, end) in enumerate(spans):
        path = names.get(j, f"file-{j:04d}.bin")
        require(start >= fat + fat_size, "Utility file overlaps metadata")
        rows.append(blob_row(root, f"utility/{path}", origin + start, get(data, start, end - start), file_id=j))
    table(root / "utility.tsv", rows)
    return rows


def ds_sound(root, base):
    origin, data = base["sound/sound_data.sdat"]
    require(data[:4] == b"SDAT" and words(data, 8, 1)[0] == len(data), "Invalid SDAT header")
    fat, fat_size, file_start, file_size = words(data, 0x20, 4)
    require(get(data, fat, 4) == b"FAT " and get(data, file_start, 4) == b"FILE", "Invalid SDAT blocks")
    count, = words(data, fat + 8, 1)
    require(12 + count * 16 <= fat_size, "Unbounded SDAT entry table")
    rows = []
    for i in range(count):
        start, size = words(data, fat + 12 + i * 16, 2)
        require(start >= file_start and start + size <= file_start + file_size, "SDAT member outside FILE")
        blob = get(data, start, size)
        tag = blob[:4].decode("ascii", "replace")
        category = tag if re.fullmatch("[A-Z0-9]{4}", tag) else "unknown"
        rows.append(blob_row(root, f"sdat/{category}/{i:04d}.bin", origin + start, blob, file_id=i, group=category))
    table(root / "sdat.tsv", rows)
    return rows


def ds_extract(data, root):
    fnt, fnt_size, fat, fat_size, arm9_table, arm9_size, arm7_table, arm7_size = words(data, 0x40, 8)
    spans = nitro_fat(data, fat, fat_size)
    names = nitro_names(get(data, fnt, fnt_size), len(spans))
    formats, overlays = {}, {}
    for cpu, offset, size in (("arm9", arm9_table, arm9_size), ("arm7", arm7_table, arm7_size)):
        for ident, address, length, bss, init, init_end, file_id, flags in struct.iter_unpack("<8I", get(data, offset, size)):
            require(file_id < len(spans) and file_id not in overlays, "Invalid overlay FAT mapping")
            overlays[file_id] = (cpu, ident, address, length, bss, init, init_end, flags)
    rows, named_data, overlay_rows = [], {}, []
    for file_id, (start, end) in enumerate(spans):
        path = names.get(file_id, f"file-{file_id:04d}.bin")
        blob = get(data, start, end - start)
        if file_id in overlays:
            cpu, ident, address, length, bss, init, init_end, flags = overlays[file_id]
            decoded = blz(blob) if flags & 0x01000000 else blob
            require(len(decoded) == length, f"Wrong overlay size for {cpu}:{ident}")
            path = f"program/overlays/{cpu}-{ident:03d}"
            rows.append(blob_row(root, path + ".bin", start, blob, file_id=file_id, name=""))
            overlay_rows.append({
                "cpu": cpu, "id": ident, "file_id": file_id, "load": f"0x{address:08X}", "ram_bytes": length,
                "bss_bytes": bss, "init_start": f"0x{init:08X}", "init_end": f"0x{init_end:08X}",
                "flags": f"0x{flags:08X}", "rom_offset": f"0x{start:X}", "stored_bytes": len(blob),
                "path": path + ".dec.bin", "sha256": save(root, path + ".dec.bin", decoded)})
        else:
            rows.append(blob_row(root, f"nitrofs/{path}", start, blob, file_id=file_id, name=names.get(file_id, "")))
            if file_id in names:
                named_data[path] = (start, blob)
                suffix = Path(path).suffix.lower() or path.split("/")[0] + "/"
                formats[suffix] = formats.get(suffix, 0) + 1
    table(root / "nitrofs.tsv", rows)
    table(root / "overlays.tsv", overlay_rows)
    custom = ds_custom(root, named_data)
    utility = ds_utility(root, named_data)
    sound = ds_sound(root, named_data)
    executables = [ds_executable(data, root, cpu, hdr) for cpu, hdr in (("arm9", 0x20), ("arm7", 0x30))]
    child_origin, child = named_data["srl/mb_battle_test01.srl"]
    child_root = root / "download-play"
    child_root.mkdir(exist_ok=True)
    child_program = []
    for cpu, header in (("arm9", 0x20), ("arm7", 0x30)):
        offset, entry, base, size = words(child, header, 4)
        child_program.append(blob_row(child_root, f"{cpu}.bin", child_origin + offset, get(child, offset, size),
                                      cpu=cpu, load=f"0x{base:08X}", entry=f"0x{entry:08X}"))
    child_fnt, child_fnt_size, child_fat, child_fat_size = words(child, 0x40, 4)
    child_spans = nitro_fat(child, child_fat, child_fat_size)
    child_names = nitro_names(get(child, child_fnt, child_fnt_size), len(child_spans))
    if child_spans:
        table(child_root / "nitrofs.tsv", [
            blob_row(child_root, f"nitrofs/{child_names.get(i, f'file-{i:04d}.bin')}",
                     child_origin + start, get(child, start, end - start), file_id=i)
            for i, (start, end) in enumerate(child_spans)])
    json_file(child_root / "program.json", child_program)
    cache_offset, cache = named_data["stage_cache.dat"]
    cache_rows = [{"row": i, "rom_offset": f"0x{cache_offset + i * 8:X}", "key": f"{key:08X}", "value": value}
                  for i, (key, value) in enumerate(struct.iter_unpack("<2I", cache))]
    table(root / "stage_cache.tsv", cache_rows)
    return {"nitrofs_named": len(names), "fat_entries": len(rows), "named_by_extension": formats,
            "programs": executables, "overlays": len(overlays), "filedata_entries": len(custom),
            "filedata_lz10": sum(row["codec"] == "wrapper_lz10" for row in custom),
            "filedata_groups": dict(Counter(row["group"] for row in custom)), "utility_files": len(utility),
            "sdat_files": len(sound), "sdat_groups": dict(Counter(row["group"] for row in sound)),
            "stage_cache_rows": len(cache_rows), "download_play": child_program}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roms", nargs=3, type=Path)
    parser.add_argument("--out", type=Path, default=Path("outputs/rom-research"))
    args = parser.parse_args()
    identified = {}
    for path in args.roms:
        ds = path.suffix.lower() == ".nds"
        data = path.read_bytes()
        code = (data[12:16] if ds else data[172:176]).decode("ascii")
        require(code in ROM_HASHES and code not in identified and (code == "ALKJ") == ds,
                f"Unexpected or duplicate ROM code {code}")
        hash_value = digest(data)
        require(hash_value in ROM_HASHES[code], f"{code} has SHA-256 {hash_value}; offsets are revision-specific")
        identified[code] = (path, data, hash_value)
    results = {}
    for code, (path, data, hash_value) in sorted(identified.items()):
        root = args.out / code
        root.mkdir(parents=True, exist_ok=True)
        summary = {"game_code": code, "rom_name": path.name, "rom_sha256": hash_value, "rom_bytes": len(data)}
        summary.update(ds_extract(data, root) if code == "ALKJ" else gba_extract(data, code, root, hash_value))
        json_file(root / "summary.json", summary)
        results[code] = summary
    json_file(args.out / "summary.json", results)


if __name__ == "__main__":
    main()
