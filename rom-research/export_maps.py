# SPDX-License-Identifier: MPL-2.0
"""Export GBA metatile grids and the ALKJ NitroFS stage payloads."""

import argparse
import struct
from pathlib import Path

from analyze_assets import read_table
from unpack import digest, get, json_file, lz10, require, save, table, words


def gba_rows(indices, width, height):
    if width % 16 or height % 16:
        return [list(indices[y:y + width]) for y in range(0, width * height, width)]
    rows = []
    for y in range(height):
        line = []
        for x in range(0, width, 16):
            start = (y // 16 * (width // 16) + x // 16) * 256 + y % 16 * 16
            line.extend(indices[start:start + 16])
        rows.append(line)
    return rows


def gba_maps(root):
    maps = []
    for row in read_table(root / "assets.tsv"):
        if row["group"] != "map_mp":
            continue
        data = (root / (row["decoded_path"] or row["path"])).read_bytes()
        source_sha256 = row["decoded_sha256"] or row["sha256"]
        require(digest(data) == source_sha256, f"GBA map hash mismatch: {row['name_id']}")
        if row["decoded_path"]:
            data = data[4:]
        count, tiles, metatiles = struct.unpack_from("<3H", data, 4)
        layer_table, tile_data, metatile_table = words(data, 12, 3)
        layers = []
        for width, height, key, start in struct.iter_unpack("<HHII", get(data, layer_table, count * 12)):
            indices = struct.unpack(f"<{width * height}H", get(data, start, width * height * 2))
            layers.append({"key": f"{key:08X}", "width": width, "height": height, "data_offset": start,
                           "block_order": width % 16 == height % 16 == 0, "rows": gba_rows(indices, width, height)})
        identifier = row["name_id"]
        path = f"maps/{identifier}.json"
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        json_file(dest, {"id": identifier, "source_sha256": source_sha256, "layers": layers,
                         "metatiles_tl_tr_bl_br": list(struct.iter_unpack("<4H", get(data, metatile_table, metatiles * 8))),
                         "internal_tile_offset": tile_data or None, "tile_count": tiles})
        maps.append({"map_id": identifier, "rom_offset": row["rom_offset"], "layers": count,
                     "sha256": digest(dest.read_bytes()), "path": path})
    table(root / "map_grids.tsv", maps)
    return len(maps)


def ds_maps(root):
    assets = {int(row["key"], 16): row for row in read_table(root / "filedata.tsv")}
    rows, refs = [], []
    for stage in read_table(root / "stage_files.tsv"):
        name = stage["token"]
        source = root / "nitrofs" / stage["nitro_path"]
        data = source.read_bytes()
        offset, length, *directory = words(data, 0, 12)
        require(offset == 48 and length % 8 == 0, f"Invalid stage header: {name}")
        variants = list(zip(directory[::2], directory[1::2]))
        for index, (key, flags) in enumerate(struct.iter_unpack("<II", get(data, offset, length))):
            asset = assets.get(key)
            refs.append({"stage": name, "index": index, "key": f"{key:08X}", "flags_raw": hex(flags),
                         "filedata_path": asset["path"] if asset else ""})
        found = {}
        for slot, (start, size) in enumerate(variants):
            require(offset + length <= start < len(data), f"Invalid stage section offset: {name}")
            if (start, size) not in found:
                decoded, consumed = lz10(data[start:])
                require(size == len(decoded) and decoded[:4] == b"S\x20\x0aE", f"Stage payload mismatch: {name}")
                path = f"maps/stages/{name}/{start:06X}.bin"
                found[start, size] = path, consumed, save(root, path, decoded)
            path, consumed, sha256 = found[start, size]
            rows.append({"stage": name, "slot": slot, "rom_offset": hex(int(stage["rom_offset"], 0) + start),
                         "lz10_bytes": consumed, "decoded_bytes": size, "sha256": sha256, "path": path})
    table(root / "stage_payloads.tsv", rows)
    table(root / "stage_resources.tsv", refs)
    return len({row["path"] for row in rows})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("research", type=Path)
    root = parser.parse_args().research
    info = {code: {"map_grids": gba_maps(root / code)} for code in ("U32J", "U33J")}
    info["ALKJ"] = {"stage_payloads": ds_maps(root / "ALKJ")}
    json_file(root / "maps.json", info)


if __name__ == "__main__":
    main()
