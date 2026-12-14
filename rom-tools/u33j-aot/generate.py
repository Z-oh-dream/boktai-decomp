# SPDX-License-Identifier: MPL-2.0
"""Rebuild the U33J JP cartridge portion of the Rust AOT dispatch locally."""

import argparse
import csv
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

import gen_arm_rust as arm
import gen_thumb_rust as thumb
from gen_full_aot import arm_flow_tag, emit_table, thumb_flow_tag, thumb_instruction

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "titles/u33j/jp-aot"
WIDTH = {"thumb": 2, "arm": 4}
FILES = {mode: f"u33j_{mode}_generated.rs" for mode in (*WIDTH, "dispatch")}


def digest(path):
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def read_tsv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream, delimiter="\t")


def lower(rom):
    tables = {mode: {} for mode in WIDTH}
    for row in read_tsv(DATA / "ranges.tsv"):
        mode = row["mode"]
        width = WIDTH[mode]
        start, end, offset = (int(row[k], 0) for k in ("start", "end_exclusive", "rom_offset"))
        if (not 0 <= offset < offset + end - start <= len(rom)
                or start % width or end % width or offset % width
                or end - start != int(row["sites"]) * width
                or not (0x03000000 <= start < end <= 0x03008000
                        or start == thumb.ROM_BASE + offset)):
            raise ValueError(f"invalid range at {start:#010x}")
        for pc in range(start, end, width):
            index = offset + pc - start
            word = int.from_bytes(rom[index:index + width], "little")
            op = thumb_instruction(pc, word) if mode == "thumb" else arm.decode_arm(word)
            if op is None or pc in tables[mode]:
                raise ValueError(f"unsupported or duplicate {mode} site at {pc:#010x}")
            tables[mode][pc] = op, word
    return tables


def calls(tables):
    yield "mode\tcall_start\ttarget\ttarget_in_aot\n"
    for mode, sites in tables.items():
        for pc, (op, _) in sites.items():
            if isinstance(op, thumb.LinkHalf) and op.suffix:
                prefix, _ = sites.get(pc - 2, (None, None))
                if not isinstance(prefix, thumb.LinkHalf) or prefix.suffix:
                    continue
                start, target = pc - 2, (prefix.value + op.value) & 0xffffffff
            elif isinstance(op, arm.DirectBranch) and op.link:
                start, target = pc, (pc + 8 + op.displacement) & 0xffffffff
            else:
                continue
            yield f"{mode}\t{start:#010x}\t{target:#010x}\t{int(target in sites)}\n"


def coverage(tables):
    yield "name\tmode\tentry\tentry_in_aot\tcompiled_slots\twindow_slots\n"
    for row in read_tsv(DATA.parent / "targets.tsv"):
        mode, addr = row["mode"], row["entry"]
        start = int(addr, 0)
        window = range(start, start + int(row["window_bytes"], 0), WIDTH[mode])
        sites = tables[mode]
        count = sum(pc in sites for pc in window)
        yield (f"{row['name']}\t{mode}\t{addr}\t{int(start in sites)}\t"
               f"{count}\t{len(window)}\n")


def emit(rom, tables, out):
    ts, ars = tables["thumb"], tables["arm"]
    thumb.emit(rom, out / FILES["thumb"], {pc: op for pc, (op, _) in ts.items()})
    arm.emit_arm(out / FILES["arm"], {pc: word for pc, (_, word) in ars.items()})
    with (out / FILES["dispatch"]).open("w", encoding="utf-8", newline="\n") as stream:
        stream.write("// Generated from local input images. Do not edit or commit.\n")
        stream.writelines(emit_table("THUMB_SITES", ts, thumb_flow_tag))
        stream.writelines(emit_table("ARM_SITES", ars, arm_flow_tag))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path)
    parser.add_argument("--compile", action="store_true", help="compile the generated code into a Rust rlib")
    args = parser.parse_args()
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    rom = args.rom.read_bytes()
    if len(rom) != manifest["rom_size"] or hashlib.sha256(rom).hexdigest() != manifest["rom_sha256"]:
        parser.error("expected the pinned Japanese U33J ROM")
    if digest(DATA / "ranges.tsv") != manifest["ranges_sha256_lf"]:
        parser.error("ranges.tsv checksum mismatch")
    tables = lower(rom)
    for name, rows in [("direct-calls.tsv", calls(tables)), ("target-coverage.tsv", coverage(tables))]:
        if "".join(rows) != (DATA / name).read_text(encoding="utf-8"):
            parser.error(f"{name} does not match the cartridge dispatch")
    dest = ROOT / "target/u33j-jp-aot"
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        out = Path(tmp)
        emit(rom, tables, out)
        for name in FILES.values():
            if digest(out / name) != manifest["rust_sha256_lf"][name]:
                parser.error(f"{name} checksum mismatch")
        if args.compile:
            env = os.environ.copy()
            for mode, name in FILES.items():
                env[f"BOKSOL_GENERATED_{mode.upper()}"] = str(out / name)
            subprocess.run([
                "rustc", "--edition=2021", "--crate-type=rlib", "--crate-name=u33j_jp_cart",
                "--out-dir", str(out), str(Path(__file__).with_name("rust") / "thumb_aot.rs"),
            ], check=True, env=env)
        for path in out.iterdir():
            path.replace(dest / path.name)
    print(f"Verified {len(tables['thumb'])} Thumb and {len(tables['arm'])} ARM sites in {dest}")


if __name__ == "__main__":
    main()
