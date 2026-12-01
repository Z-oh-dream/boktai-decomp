# SPDX-License-Identifier: MPL-2.0

import argparse
import ctypes
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory


ROM_HASH = "65856f9d2eff795ae2aa5c3162e6a5f093dad40bedcb148be5a7d72c8d8ee7e3"
BOKTAI2_SAVE_HASH = "8515522f4c4793ce43b94e24437ff5d5c866f78e054506bf0bfc4bbdffe1be84"


def build(core_path, rom, save, output):
    if rom.stat().st_size != 0x1000000 or hashlib.sha256(rom.read_bytes()).hexdigest() != ROM_HASH:
        raise ValueError("Use the verified U32J Japanese ROM revision")
    if save.stat().st_size not in (8192, 32768):
        raise ValueError("Use the matching 8 KiB EEPROM or 32 KiB padded battle save")
    battery = save.read_bytes()
    if any(byte != 0xff for byte in battery[8192:]) or hashlib.sha256(battery[:8192]).hexdigest() != BOKTAI2_SAVE_HASH:
        raise ValueError("The battery does not contain the verified off-line battle profile")
    if output.suffix.lower() != ".sgm" or output in (rom, save):
        raise ValueError("Choose a separate .sgm output path")

    core = ctypes.CDLL(str(core_path))
    text = ctypes.c_char_p
    prepare = core.gds_gba_build_boktai2_checkpoint
    prepare.argtypes = [text, text, text]

    with TemporaryDirectory(prefix=".boktai2-checkpoint-", dir=output.parent) as folder:
        temporary = Path(folder)
        save_copy = temporary / "boktai2.sav"
        save_copy.write_bytes(battery[:8192])
        checkpoint = temporary / "boktai2.sgm"
        if prepare(*(str(path).encode("utf-8") for path in (rom, save_copy, checkpoint))) != 1:
            raise RuntimeError("The original game did not reach the cable waiting state")
        checkpoint.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build a local original U32J cable waiting checkpoint.")
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--rom", required=True, type=Path)
    parser.add_argument("--save", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    build(args.core.resolve(strict=True), args.rom.resolve(strict=True), args.save.resolve(strict=True), args.out.resolve())
