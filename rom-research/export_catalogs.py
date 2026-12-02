# SPDX-License-Identifier: MPL-2.0
"""Export verified GBA weapons, affixes, bike part IDs, and equipment labels."""

import argparse
import csv
import json
import struct
import subprocess
from pathlib import Path

from analyze_assets import read_table
from golden_trace import open_trace
from unpack import U32J_ORIGINAL, digest, json_file, require, table, words


def glyphs(path, index, value, hexadecimal=False):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader((line for line in stream if not line.startswith("#")), delimiter="\t")
        return {int(row[index], 16): chr(int(row[value], 16)) if hexadecimal else row[value] for row in reader}


def text_entry(rom, index, data, entry, mapping):
    raw, = words(rom, index + entry * 4, 1)
    address = data + (raw & 0x7FFFFFFF)
    row = {"text_id": entry, "text_rom_offset": "", "label": "", "glyphs_complete": False}
    if not raw & 0x80000000 or address >= len(rom):
        return row
    row["text_rom_offset"] = hex(address)
    output = []
    cursor = address
    complete = True
    end = min(cursor + 160, len(rom))
    while cursor < end:
        code = rom[cursor]
        cursor += 1
        if code in (0, 0x3C):
            row.update(label="".join(output), glyphs_complete=complete)
            return row
        if code < 0x80:
            output.append(chr(code))
        elif cursor < end:
            value = ((code & 0x7F) << 8) | rom[cursor]
            cursor += 1
            character = mapping.get(value)
            if character is None:
                complete = False
                character = f"{{{value:04X}}}"
            output.append(character)
    return row


def gcl_scalar(data, at):
    tag = data[at]
    if tag >= 0xC0:
        return (tag & 0x3F) - 1, at + 1
    if tag == 2:
        return data[at + 1], at + 2
    if tag == 1:
        return struct.unpack_from("<h", data, at + 1)[0], at + 3
    raise ValueError(f"Unexpected GCL scalar tag {tag:#x} at {at:#x}")


def bike_stats(rom, parts):
    # COMMAND 0xB745 dispatches registry key 0xF3A3 to Modifier_CreateTableTask.
    require(words(rom, 0x6048A8, 2) == (0xF3A3, 0x0811E331), "Wrong U33J modifier constructor")
    prefix = b"\x45\xB7\x03\x06\xA3\xF3"
    sources = (("o", "attachment", ("stat_kind", "amount", "mode")),
               ("t", "wheels", ("parameter_a", "parameter_b", "parameter_c", "value")),
               ("w", "head", ("value", "parameter_a", "parameter_b", "parameter_c", "parameter_d", "parameter_e")),
               ("s", "special", ("value", "parameter_a", "parameter_b", "parameter_c", "parameter_d")),
               ("b", "body", ("category", "parameter_a", "capacity", "value")))
    body_start, body_end = 0xDD6BA0, 0xDD6BA0 + 0x884A4
    start = rom.find(prefix, body_start, body_end)
    require(start >= 0, "U33J modifier table script is missing")
    options = rom[start + len(prefix):start + len(prefix) + 50]
    duplicate = rom.find(prefix, start + len(prefix), body_end)
    while duplicate >= 0:
        require(rom.startswith(options, duplicate + len(prefix)), "Conflicting U33J modifier table script")
        duplicate = rom.find(prefix, duplicate + len(prefix), body_end)
    rows = []
    for group, (keyword, kind, fields) in enumerate(sources):
        packet = options[group * 10:group * 10 + 5]
        require(packet[:3] == bytes((0x54, ord(keyword), 0x0E)), f"Invalid U33J modifier option {keyword}")
        index = int.from_bytes(packet[3:5], "little")
        raw, tail = words(rom, 0xD6B1F8 + index * 4, 2)
        require(not raw & 0x80000000, "Expected a binary GCL string-bank entry")
        offset, end = 0xD74DDC + raw, 0xD74DDC + (tail & 0x7FFFFFFF)
        category_rows = []
        while offset < end:
            record_start = offset
            part_id, offset = gcl_scalar(rom, offset)
            if part_id == -1:
                break
            record = {}
            for field in fields:
                record[field], offset = gcl_scalar(rom, offset)
            category_rows.append({"kind": kind, "part_id": part_id, "gcl_string_id": index,
                                  "rom_offset": hex(record_start), "values": json.dumps(record, separators=(",", ":"))})
        require(offset <= end and [row["part_id"] for row in category_rows] ==
                [row["part_id"] for row in parts if row["kind"] == kind], f"U33J modifier IDs mismatch: {kind}")
        rows.extend(category_rows)
    return rows


def extract(executable, path, wanted, root):
    rom = path.read_bytes()
    revision = digest(rom)
    require(rom[0xAC:0xB0] == wanted.encode("ascii"), f"Expected a {wanted} cartridge")
    manifest = json.loads(subprocess.run([executable, path], check=True, capture_output=True).stdout)
    require(manifest["source_sha256"] == revision, f"Catalog source mismatch: {path.name}")
    root.mkdir(parents=True, exist_ok=True)
    json_file(root / "battle_catalog.json", manifest)
    return rom, revision, manifest


def u32j(root, path, executable, mapping):
    rom, revision, catalog = extract(executable, path, "U32J", root)
    start = 0xDA9E68 if revision == U32J_ORIGINAL else 0xDA9DBC
    text = (0xCD1640, 0x170D) if revision == U32J_ORIGINAL else (0xCD1594, 0x16E2)
    weapons, traits = [], []
    for weapon in catalog["weapons"]:
        entry = weapon["id"]
        offset = start + entry * 36
        label = text_entry(rom, 0xCCA6AC, text[0], text[1] + entry, mapping)
        metadata = {key: value for key, value in weapon.items() if key != "default_effects"}
        weapons.append({**metadata, "rom_offset": hex(offset), **label})
        for slot, effect in enumerate(weapon["default_effects"]):
            effect_id = effect["id"]
            if effect_id == 0:
                continue
            label = text_entry(rom, 0xCCA6AC, text[0], text[1] + 132 + effect_id, mapping)
            traits.append({"weapon_id": entry, "slot": slot, "effect_id": effect_id, "value": effect["value"],
                           "rom_offset": hex(offset + 24 + slot * 4), **label})
    table(root / "weapons.tsv", weapons)
    table(root / "weapon_affixes.tsv", traits)
    labels = [{"effect_id": id, **text_entry(rom, 0xCCA6AC, text[0], text[1] + 132 + id, mapping)}
              for id in range(37)]
    table(root / "affix_labels.tsv", labels)
    armor = []
    start += 66 * 36
    for id in range(37):
        offset = start + id * 8
        raw_id, a, b, c, d, e = struct.unpack_from("<4B2H", rom, offset)
        require(raw_id == id, f"Unexpected U32J armor ID at {offset:#x}")
        armor.append({"id": id, "rom_offset": hex(offset), "field_01": a, "field_02": b,
                      "field_03": c, "field_04": d, "field_06": e,
                      **text_entry(rom, 0xCCA6AC, text[0], text[1] + 170 + id, mapping)})
    table(root / "armor.tsv", armor)
    return {"weapon_records": len(weapons), "default_affix_records": len(traits),
            "default_affix_ids": len({row["effect_id"] for row in traits}), "affix_label_slots": len(labels),
            "armor_records": len(armor)}


def u33j(root, path, executable, mapping):
    rom, _, catalog = extract(executable, path, "U33J", root)
    parts = [{"kind": category["kind"], "part_id": entry, "count_rom_offset": hex(0x6058D0 + i * 4)}
             for i, category in enumerate(catalog["categories"]) for entry in category["ids"]]
    table(root / "bike_parts.tsv", parts)
    stats = bike_stats(rom, parts)
    table(root / "bike_part_stats.tsv", stats)
    labels = []
    for category, first, count in (("sword", 817, 49), ("accessory", 1107, 48)):
        for entry in range(count):
            label = text_entry(rom, 0xD6B1F8, 0xD74DDC, first + entry, mapping)
            labels.append({"kind": category, "id": entry, **label})
    table(root / "equipment_labels.tsv", labels)
    return {"bike_part_ids": len(parts), "bike_part_stat_records": len(stats), "equipment_label_records": len(labels)}


def alkj_stage_loadouts(root):
    # Stage command key 0x5FB605 enters the mode-specific menu setup/ID loader.
    signature = b"\xC9\x2B\x08\x04\x06\x05\xB6\x5F"
    selectors = {ord("w"): "sabata_weapon", ord("g"): "django_weapon", ord("i"): "item"}
    visited, rows = set(), []
    for stage in read_table(root / "stage_payloads.tsv"):
        path = stage["path"]
        if path in visited:
            continue
        visited.add(path)
        data = (root / path).read_bytes()
        require(digest(data) == stage["sha256"], f"ALKJ stage hash mismatch: {path}")
        at = data.find(signature)
        while at >= 0:
            cursor = at + len(signature)
            while data[cursor] >> 4 == 5:
                length, letter = data[cursor] & 15, data[cursor + 1]
                require(letter in selectors and length > 1, f"Unexpected ALKJ loadout option: {path}")
                end = cursor + 1 + length
                cursor += 2
                slot = 0
                while cursor < end:
                    start = cursor
                    value, cursor = gcl_scalar(data, cursor)
                    rows.append({"stage": stage["stage"], "selector": selectors[letter], "slot": slot, "id": value,
                                 "decoded_offset": hex(start), "compressed_rom_offset": stage["rom_offset"], "source": path})
                    slot += 1
                require(cursor == end, f"Truncated ALKJ loadout option: {path}")
            require(data[cursor] == 0, f"Missing ALKJ loadout command terminator: {path}")
            at = data.find(signature, cursor + 1)
    return rows


def alkj(root, trace):
    overlay = next(row for row in read_table(root / "overlays.tsv") if row["cpu"] == "arm9" and row["id"] == "65")
    data = (root / overlay["path"]).read_bytes()
    require(digest(data) == overlay["sha256"], "ALKJ wireless overlay hash mismatch")
    base = int(overlay["load"], 0)
    require(words(data, 0x120, 2) == (0x5FB605, 0x020FAC50), "Wrong ALKJ loadout actor")
    commands = alkj_stage_loadouts(root)
    table(root / "battle_stage_loadouts.tsv", commands)
    # The ARM9 menu iterates these bounds and copies enabled IDs to the controller.
    selectors = (("sabata_weapon", 0x20FADD8, 0xE3560003, 0, 0xCC8),
                 ("django_weapon", 0x20FAE10, 0xE3550006, 1, 0xCD0),
                 ("item_slot", 0x20FAB0C, 0xE3530008, 0, 0xCE0))
    observed = b""
    if trace is not None:
        revision = json.loads((root / "summary.json").read_text(encoding="utf-8"))["rom_sha256"]
        with open_trace(trace) as (header, records):
            require(header["game"] == "ALKJ" and header["rom_sha256"] == revision,
                    "ALKJ trace and asset ROM hashes differ")
            observed = next((state for _, _, state, _, _ in records if state), b"")
        require(bool(observed), "ALKJ trace does not contain a wireless controller snapshot")
    rows = []
    for selector, address, word, first, offset in selectors:
        actual, = words(data, address - base, 1)
        require(actual == word, f"Unexpected instruction at {address:#x}")
        count = (actual & 0xFF) - first
        for slot in range(count):
            runtime_id = struct.unpack_from("<h", observed, offset + slot * 2)[0] if observed else ""
            default_id = first + slot if selector != "item_slot" else ""
            rows.append({"selector": selector, "slot": slot, "candidate_id": default_id, "observed_id": runtime_id,
                         "arm9_address": hex(address), "overlay_offset": hex(address - base),
                         "controller_offset": hex(offset + slot * 2)})
    table(root / "battle_loadout_slots.tsv", rows)
    return {"weapon_candidate_ids": 8, "item_slots": 8,
            "stage_loadout_records": len(commands), "stage_loadout_sources": len({row["stage"] for row in commands}),
            "observed_item_ids": sum(row["selector"] == "item_slot" and row["observed_id"] not in ("", -1)
                                     for row in rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-tool", required=True, type=Path)
    parser.add_argument("--u32j-glyphs", required=True, type=Path)
    parser.add_argument("--u33j-glyphs", type=Path)
    parser.add_argument("--alkj-trace", type=Path)
    parser.add_argument("--research", required=True, type=Path)
    parser.add_argument("u32j_rom", type=Path)
    parser.add_argument("u33j_rom", type=Path)
    args = parser.parse_args()
    executable = args.catalog_tool.resolve(strict=True)
    base = args.research
    for code, path in (("U32J", args.u32j_rom), ("U33J", args.u33j_rom)):
        summary = json.loads((base / code / "summary.json").read_text(encoding="utf-8"))
        require(summary["rom_sha256"] == digest(path.read_bytes()), f"{code} catalog and assets use different ROMs")
    glyphs2 = glyphs(args.u32j_glyphs, "glyph", "utf16", hexadecimal=True)
    glyphs3 = glyphs(args.u33j_glyphs, "index", "char") if args.u33j_glyphs else {}
    results = {"U32J": u32j(base / "U32J", args.u32j_rom, executable, glyphs2),
               "U33J": u33j(base / "U33J", args.u33j_rom, executable, glyphs3),
               "ALKJ": alkj(base / "ALKJ", args.alkj_trace)}
    json_file(base / "catalogs.json", results)


if __name__ == "__main__":
    main()
