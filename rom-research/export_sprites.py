# SPDX-License-Identifier: MPL-2.0
"""Reassemble GBA sprite frames from tiles, parts and default OBJ palettes."""

import argparse
import struct
from collections import Counter
from pathlib import Path

from analyze_assets import read_table
from export_media import png, rgba555
from unpack import digest, get, json_file, require, table, words


OBJ = (((8, 8), (16, 16), (32, 32), (64, 64)),
       ((16, 8), (32, 8), (32, 16), (64, 32)),
       ((8, 16), (8, 32), (16, 32), (32, 64)))


def payload(root, entry):
    data = (root / entry["path"]).read_bytes()
    require(digest(data) == entry["sha256"], f"GBA sprite hash mismatch: {entry['path']}")
    return data


def package_frames(data):
    palette, count, _, part_count, _, tile_count = struct.unpack_from("<6H", data)
    frame_start, _, part_start, _, pixel_start = words(data, 12, 5)
    frames = get(data, frame_start, count * 20)
    pieces = get(data, part_start, part_count * 8)
    pixels = get(data, pixel_start, tile_count * 32)
    for index, (frame_id, n, _, x, y, w, h, offset) in enumerate(struct.iter_unpack("<HHIhhHHI", frames)):
        parts = []
        for attr, px, py, packed in struct.iter_unpack("<HhhH", get(pieces, offset, n * 8)):
            width, height = OBJ[(attr >> 8) & 3][(attr >> 10) & 3]
            tile, bank = packed & 0xFFF, packed >> 12
            require(tile + (height // 8 - 1) * 16 + width // 8 <= tile_count, "Package tile outside sheet")
            parts.append((px, py, width, height, tile, 16, palette + bank, attr & 4, attr & 8))
        yield index, frame_id, (x, y, w, h), pixels, parts


def large_frames(data):
    count, = words(data, 4, 1)
    pixel_start, frame_start, part_start = words(data, 12, 3)
    items = list(struct.iter_unpack("<IBBBBI", get(data, 24, count * 12)))
    names = Counter(item[0] for item in items)
    frames = get(data, frame_start, part_start - frame_start)
    pixels = get(data, pixel_start, frame_start - pixel_start)
    for i, (identifier, w, h, center_x, center_y, start) in enumerate(items):
        ident = f"{identifier:04X}"
        folder = f"{ident}-{i:03d}" if names[identifier] > 1 else ident
        end = items[i + 1][-1] if i + 1 < count else len(frames)
        for index, (n, tiles, palette, pixel, part) in enumerate(struct.iter_unpack("<BBHII", get(frames, start, end - start))):
            tile = 0
            parts = []
            for attr, flags, x, y in struct.iter_unpack("<BBbb", get(data, part_start + part, n * 4)):
                width, height = OBJ[attr & 3][(attr >> 2) & 3]
                require(flags == 0, f"Unknown large sprite part flags: {identifier:04X}")
                parts.append((x, y, width, height, tile, width // 8, palette, 0, 0))
                tile += width * height // 64
            require(tile == tiles, f"Wrong large sprite tile count: {identifier:04X}")
            yield ident, folder, i, index, index, (center_x, center_y, w, h), get(pixels, pixel, tiles * 32), parts


def render(data, parts, palettes):
    x0, y0 = min(part[0] for part in parts), min(part[1] for part in parts)
    width = max(part[0] + part[2] for part in parts) - x0
    height = max(part[1] + part[3] for part in parts) - y0
    pixels = bytearray(width * height * 4)
    for x, y, w, h, base, stride, palette, flip_x, flip_y in reversed(parts):
        colors = palettes[palette]
        for row in range(h):
            y_dest = y - y0 + (h - 1 - row if flip_y else row)
            for col in range(w):
                tile = base + row // 8 * stride + col // 8
                packed = data[tile * 32 + (row % 8) * 4 + (col % 8) // 2]
                shade = (packed >> (4 * (col & 1))) & 15
                if shade:
                    x_dest = x - x0 + (w - 1 - col if flip_x else col)
                    offset = (y_dest * width + x_dest) * 4
                    pixels[offset:offset + 4] = colors[shade]
    return x0, y0, width, height, pixels


def indexed_frames(root):
    entries = read_table(root / "assets.tsv")
    pool = payload(root, next(row for row in entries if row["group"] == "obj_palette_pool"))
    count, = struct.unpack_from("<H", pool)
    palettes = [tuple(rgba555(color, 255) for color in palette)
                for palette in struct.iter_unpack("<16H", get(pool, 4, count * 32))]
    rows = []
    for entry in entries:
        group = entry["group"]
        if group == "sprite_package":
            ident = entry["name_id"]
            frames = ((ident, ident, "", *frame) for frame in package_frames(payload(root, entry)))
        elif group == "large_sprite_pool":
            frames = large_frames(payload(root, entry))
        else:
            continue
        for ident, folder, pool_index, index, frame_id, header, pixels, parts in frames:
            path, sha256 = "", ""
            x = y = width = height = 0
            if parts:
                path = f"sprites/{group}/{folder}/{index:04d}.png"
                x, y, width, height, rgba = render(pixels, parts, palettes)
                sha256 = png(root, path, width, height, rgba, 6)
            rows.append({"group": group, "sprite_id": ident, "pool_index": pool_index,
                         "frame_index": index, "frame_id": frame_id,
                         "source": entry["path"], "rom_offset": entry["rom_offset"],
                         "header_xywh": ",".join(map(str, header)), "x": x, "y": y, "width": width, "height": height,
                         "path": path, "sha256": sha256})
    table(root / "sprite_frames.tsv", rows)
    return {"frame_records": len(rows), "png_frames": sum(bool(row["path"]) for row in rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("research", type=Path)
    root = parser.parse_args().research
    json_file(root / "sprites.json", {code: indexed_frames(root / code) for code in ("U32J", "U33J")})
