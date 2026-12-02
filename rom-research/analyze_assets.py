"""Read asset headers and compare resource IDs across the extracted ROMs."""

import argparse
import csv
import struct
from collections import Counter
from pathlib import Path

from unpack import get, json_file, require, table, words


def read_table(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def gba_inventory(root, assets):
    maps, layers, terrain, sprites, library, procedures = [], [], [], [], [], []
    for row in assets:
        group, ident, offset = (row[k] for k in ("group", "name_id", "rom_offset"))
        if group not in ("map_mp", "terrain_hp", "sprite_package", "tileset_pool", "gcl",
                         "obj_palette_pool", "large_sprite_pool"):
            continue
        data = (root / (row["decoded_path"] or row["path"])).read_bytes()
        if row["decoded_path"]:
            data = data[4:]
        if group == "map_mp":
            layer_count, tile_count, metatile_count = struct.unpack_from("<3H", data, 4)
            layer_table, tile_offset, metatile_table = words(data, 12, 3)
            require(metatile_table + metatile_count * 8 <= len(data), f"Bad metatile table {ident}")
            maps.append({"id": ident, "rom_offset": offset, "layer_count": layer_count, "tile_count": tile_count,
                         "metatile_count": metatile_count, "internal_tile_offset": f"0x{tile_offset:X}"})
            for i, (w, h, key, start) in enumerate(struct.iter_unpack("<HHII", get(data, layer_table, layer_count * 12))):
                require(w > 0 and h > 0 and start + w * h * 2 <= len(data), f"Bad layer in map {ident}")
                layers.append({"map_id": ident, "layer": i, "width_metatiles": w, "height_metatiles": h,
                               "layer_key": f"{key:08X}", "metatile_indices_offset": f"0x{start:X}"})
        elif group == "terrain_hp":
            parts = words(data, 4, 4)
            require(all(part < len(data) for part in parts), f"Bad terrain section {ident}")
            terrain.append({"id": ident, "rom_offset": offset, **{f"section_{i}": f"0x{a:X}" for i, a in enumerate(parts)}})
        elif group == "sprite_package":
            palette, frames, animations, parts, keys, tiles = struct.unpack_from("<6H", data)
            starts = words(data, 12, 5)
            require(list(starts) == sorted(starts) and starts[-1] + 32 * tiles <= len(data), f"Bad OBJ package {ident}")
            sprites.append({"id": ident, "rom_offset": offset, "palette": palette, "frames": frames,
                            "animations": animations, "parts": parts, "keys": keys, "tiles_4bpp": tiles})
        elif group == "tileset_pool":
            count, = struct.unpack_from("<H", data)
            index_count, tile_count, records, indices, tiles = words(data, 4, 5)
            require(indices + 2 * index_count == tiles and tiles + 32 * tile_count <= len(data),
                    "Invalid tileset pool")
            for key, size, start in struct.iter_unpack("<HHI", get(data, records, count * 8)):
                library.append({"id": f"{key:04X}", "tile_count": size, "index_list_ref": f"0x{start:X}"})
            pool = {"tilesets": count, "indices": index_count, "tiles_4bpp": tile_count}
        elif group == "obj_palette_pool":
            palette_count, = struct.unpack_from("<H", data)
            require(4 + palette_count * 32 <= len(data), "Invalid OBJ palette pool")
        elif group == "large_sprite_pool":
            large_sprite_count, = words(data, 4, 1)
        elif group == "gcl":
            timestamp, = words(data, 0, 1)
            view = memoryview(data)
            entries = []
            for (word,) in struct.iter_unpack("<I", view[4:len(data) // 4 * 4]):
                if word == 0xFFFFFFFF:
                    break
                entries.append(word)
            section_base = 8 + 4 * len(entries)
            body, string_table, strings, section4 = (section_base + v for v in words(data, section_base, 4))
            body_size, = words(data, body, 1)
            script_start = body + 4
            require(0 < string_table < strings < body and script_start + body_size <= len(data), "Invalid GCL sections")
            for i, value in enumerate(entries):
                if value == 0:
                    continue
                relative = value & 0xFFFFFF
                require(relative < body_size, f"Procedure {i} outside GCL body")
                procedures.append({"procedure": i, "body_offset": f"0x{relative:X}", "flags": value >> 24,
                                   "rom_offset": f"0x{int(offset, 0) + script_start + relative:X}"})
            gcl = {"timestamp_word": f"0x{timestamp:08X}", "slots": len(entries), "active": len(procedures),
                   "body_size": body_size, "body_rom_offset": f"0x{int(offset, 0) + script_start:X}",
                   "string_index_offset_in_image": f"0x{string_table:X}",
                   "string_data_offset_in_image": f"0x{strings:X}", "fourth_section_offset_in_image": f"0x{section4:X}"}
    for name, rows in (("maps", maps), ("map_layers", layers), ("terrain", terrain), ("sprites", sprites),
                       ("tilesets", library), ("gcl_procedures", procedures)):
        table(root / f"{name}.tsv", rows)
    return {"maps": len(maps), "layers": len(layers), "maps_with_external_tiles": sum(r["internal_tile_offset"] == "0x0" for r in maps),
            "sprite_packages": len(sprites), "large_sprite_pool_count": large_sprite_count,
            "obj_palette_entries": palette_count, "gcl": gcl, "tileset_pool": pool}


def compare_gba(root, a, b):
    other = {(r["group"], r["name_id"]): r for r in b}
    rows = []
    for left in a:
        key = left["group"], left["name_id"]
        if key not in other or key[0] == "gcl":
            continue
        right = other[key]
        if left["sha256"] == right["sha256"]:
            relation = "same_stored_bytes"
        elif left["decoded_sha256"] and left["decoded_sha256"] == right["decoded_sha256"]:
            relation = "same_decoded_bytes"
        else:
            relation = "same_id_different_bytes"
        rows.append({"group": key[0], "id": key[1], "U32J_offset": left["rom_offset"],
                     "U33J_offset": right["rom_offset"], "relation": relation})
    table(root / "gba_shared_ids.tsv", rows)
    return {"matched_id_pairs": len(rows), "comparison": dict(Counter(r["relation"] for r in rows))}


def ds_inventory(root):
    textures, counts = [], Counter()
    entries = read_table(root / "filedata.tsv")
    packs = {int(row["key"], 16): row for row in entries if row["group"] == "dstx"}
    for row in packs.values():
        data = (root / row["path"]).read_bytes()
        pixel_start, pixel_bytes, palette_start, palette_bytes, surfaces = words(data, 4, 5)
        require(pixel_start >= 24 + surfaces * 20 and pixel_start + pixel_bytes == palette_start
                and palette_start + palette_bytes <= len(data), f"Bad DSTX bounds for {row['key']}")
        for i, (key, w, h, a, b, c) in enumerate(struct.iter_unpack("<IHHIII", get(data, 24, surfaces * 20))):
            counts[str(w) + "x" + str(h)] += 1
            textures.append({"archive_key": row["key"], "slot": i, "surface_id": f"{key:08X}", "width": w, "height": h,
                             "record_08": f"0x{a:08X}", "record_0c": f"0x{b:08X}", "record_10": f"0x{c:08X}",
                             "pixel_block": f"0x{pixel_start:X}", "pixel_bytes": pixel_bytes,
                             "palette_block": f"0x{palette_start:X}", "palette_bytes": palette_bytes})
    table(root / "textures.tsv", textures)
    by_low_24 = {key & 0xFFFFFF: key for key in packs}
    require(len(by_low_24) == len(packs), "Ambiguous DSTX low-24-bit keys")
    pack_refs = []
    for row in entries:
        if row["group"] != "dsg3":
            continue
        ref, = words((root / row["path"]).read_bytes(), 4, 1)
        match = ref if ref in packs else by_low_24.get(ref & 0xFFFFFF)
        require(match is not None, f"Missing matching DSTX key for {row['key']}")
        pack_refs.append({"dsg3_key": row["key"], "field_04": f"{ref:08X}", "dstx_key": f"{match:08X}",
                          "match": "exact" if ref == match else "low_24_bits"})
    table(root / "dsg3_dstx_links.tsv", pack_refs)

    files = {row["name"]: row for row in read_table(root / "nitrofs.tsv") if row["name"].startswith("st/")}
    cache = read_table(root / "stage_cache.tsv")
    require(cache[-1]["key"] == "00000000" and cache[-1]["value"] == "0", "Missing stage cache terminator")
    matches = []
    for row in cache[:-1]:
        token = int(row["value"]).to_bytes(4, "little").rstrip(b"\0").decode("ascii")
        name = f"st/{token}"
        file = files[name]
        matches.append({"cache_key": row["key"], "token": token, "nitro_path": name,
                        "file_id": file["file_id"], "rom_offset": file["rom_offset"], "bytes": file["bytes"]})
    require(len(matches) == len(files) and len({m["nitro_path"] for m in matches}) == len(files),
            "Stage cache coverage mismatch")
    table(root / "stage_files.tsv", matches)
    return {"texture_surfaces": len(textures), "dimensions": dict(counts), "stage_files": len(matches),
            "dsg3_to_dstx": dict(Counter(r["match"] for r in pack_refs))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research", type=Path, default=Path("outputs/rom-research"))
    root = parser.parse_args().research
    a, b = (read_table(root / code / "assets.tsv") for code in ("U32J", "U33J"))
    findings = {"U32J": gba_inventory(root / "U32J", a), "U33J": gba_inventory(root / "U33J", b),
                "ALKJ": ds_inventory(root / "ALKJ"), "gba_shared": compare_gba(root, a, b)}
    json_file(root / "asset-analysis.json", findings)


if __name__ == "__main__":
    main()
