"""Export ROM-addressed byte windows for Ghidra, plus optional Capstone listings."""

import argparse
import csv
import json
from pathlib import Path

from unpack import GBA_BASE, ROM_HASHES, digest, get, json_file, require, save


def sources(research_root, paths):
    images = {}
    for path in paths:
        data = path.read_bytes()
        code = data[172:176].decode("ascii")
        source_hash = digest(data)
        require(code in ("U32J", "U33J") and source_hash in ROM_HASHES[code], f"Unexpected GBA ROM {path.name}")
        revision = json.loads((research_root / code / "summary.json").read_text(encoding="utf-8"))
        require(revision["rom_sha256"] == source_hash, f"{code} assets belong to a different ROM")
        require((code, "cartridge") not in images, f"Duplicate GBA ROM {path.name}")
        images[code, "cartridge"] = (data, GBA_BASE, 0, source_hash)
    nds = research_root / "ALKJ"
    summary = json.loads((nds / "summary.json").read_text(encoding="utf-8"))
    require(summary["rom_sha256"] in ROM_HASHES["ALKJ"], "ARM images belong to a different ROM")
    for cpu in summary["programs"]:
        decoded = cpu["cpu"] == "arm9"
        image = (nds / cpu["decoded_path" if decoded else "path"]).read_bytes()
        require(digest(image) == cpu["decoded_sha256" if decoded else "sha256"], "ARM image hash mismatch")
        images["ALKJ", cpu["cpu"]] = (image, int(cpu["load"], 0), None if decoded else int(cpu["rom_offset"], 0),
                                     summary["rom_sha256"])
    return images


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("gba_roms", nargs=2, type=Path)
    cli.add_argument("--research", type=Path, default=Path("outputs/rom-research"))
    cli.add_argument("--asm", action="store_true", help="also export linear disassembly using Capstone")
    args = cli.parse_args()
    images = sources(args.research, args.gba_roms)
    with Path(__file__).with_name("targets.tsv").open(encoding="utf-8", newline="") as stream:
        targets = list(csv.DictReader(stream, delimiter="\t"))
    output = args.research / "decompilation"
    windows = []
    for row in targets:
        game, image, name, mode = (row[k] for k in ("game", "image", "name", "mode"))
        entry, count = int(row["entry"], 0), int(row["window_bytes"], 0)
        data, load, rom_start, source_hash = images[game, image]
        offset = entry - load
        blob = get(data, offset, count)
        stem = f"{game}/{name}"
        window = {
            "game": game, "image": image, "mode": mode, "name": name,
            "image_offset": f"0x{offset:X}", "rom_sha256": source_hash,
            "entry_address": entry, "base_address": entry, "bytes": count,
            "rom_offset": None if rom_start is None else f"0x{rom_start + offset:X}",
            "path": f"{stem}.bin", "sha256": save(output, f"{stem}.bin", blob),
        }
        windows.append(window)
        if args.asm:
            from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB
            md = Cs(CS_ARCH_ARM, CS_MODE_THUMB if mode == "thumb" else CS_MODE_ARM)
            md.skipdata = True
            lines = [f"; {game} {mode} {entry:#010x}", "; Linear listing includes literal pools and data."]
            lines.extend(f"{ins.address:08X}  {ins.bytes.hex():8}  {ins.mnemonic:8} {ins.op_str}"
                         for ins in md.disasm(blob, entry))
            (output / f"{stem}.asm").write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_file(output / "inputs.json", windows)


if __name__ == "__main__":
    main()
