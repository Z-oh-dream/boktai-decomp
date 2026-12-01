# SPDX-License-Identifier: MPL-2.0

import argparse
import ctypes
import gzip
import hashlib
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory


ROM_HASH = "0918875a071382be3155be36de8a7cd34613eba250e0b32bc3be20b8998b550c"
SAVE_HASH = "aedd1a07bf708448c49afe8058e459e8117b5773b6cc5516ce6e9c2384a951e1"
HOST_HASH = "3d608e481d76cd55aedf3c6a7398498a9d51cbd482ddcdf99f802e5bea11144c"
GUEST_HASH = "8b6df91c36641701837d08610edc08f020bd392b25b743fd40d687ff31cba217"


def verify(path, expected):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise ValueError(f"{path.name} does not match the supported ALKJ 1.0 data")


def ds_crc(data, start, length, value, target):
    for byte in data[start : start + length]:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    data[target : target + 2] = value.to_bytes(2, "little")


def seat_guest(data, seat):
    state = bytearray(data)
    for address in (0x3FFD18, 0x1013664, 0x1013DDC, 0x1017988, 0x1260CB2):
        state[address + 5] = seat
    for address in (0x3FFCAA, 0x1017996):
        state[address + 6] = ord("0") + seat
    ds_crc(state, 0x3FFCA4, 0x70, 0xFFFF, 0x3FFD16)
    ds_crc(state, 0x1013DD2, 0x138, 0, 0x1013DD0)
    return state


def prepare(core, rom, battery, mode, seat, output):
    pixels = (ctypes.c_uint32 * (256 * 384))()
    samples = (ctypes.c_int16 * 4096)()

    def frames(count, keys=0):
        for _ in range(count):
            if core.gds_step(keys, -1, -1, pixels) != 1:
                raise RuntimeError("The DS core stopped during checkpoint generation")
            core.gds_audio(samples)

    if core.gds_open(rom, battery, mode, 4, seat) != 1:
        raise RuntimeError(f"Could not restore the seat {seat} source checkpoint")
    try:
        frames(120)
        frames(9, 128)
        frames(44)
        for wait in (105, 105, 180):
            frames(12, 1)
            frames(wait)
        # This menu input runs only in the offline asset build. The application
        # restores the validated wireless state before a live session begins.
        if seat == 1:
            if core.gds_ds_stage_host_wireless() != 1:
                raise RuntimeError("The original host wireless task did not initialize")
            frames(84)
        if core.gds_ds_write_wireless_checkpoint(output) != 1:
            raise RuntimeError(f"Seat {seat} did not reach the original wireless checkpoint")
    finally:
        core.gds_close()


def build(core_path, rom, assets):
    battery = assets / "boktaids.sav"
    host = assets / "boktaids.host.start.ml1"
    guest = assets / "boktaids.guest.start.ml1"
    for path, expected in ((rom, ROM_HASH), (battery, SAVE_HASH), (host, HOST_HASH), (guest, GUEST_HASH)):
        verify(path, expected)
    core = ctypes.CDLL(str(core_path))
    encode = lambda path: str(path).encode("utf-8")
    with TemporaryDirectory(dir=assets, prefix=".wireless-") as temp:
        working = Path(temp)
        guest_state = guest.read_bytes()
        start = working / "source.ml1"
        save = working / battery.name
        state = working / "checkpoint.ml1"
        prepared = []
        for seat in range(1, 5):
            if seat > 2:
                start.write_bytes(seat_guest(guest_state, seat))
            shutil.copyfile(battery, save)
            mode = host if seat == 1 else guest if seat == 2 else start
            prepare(core, encode(rom), encode(save), encode(mode), seat, encode(state))
            target = working / f"boktaids.wireless.{seat}.ml1.gz"
            with state.open("rb") as source, target.open("wb") as destination:
                with gzip.GzipFile(filename="", mode="wb", fileobj=destination, mtime=0) as compressed:
                    shutil.copyfileobj(source, compressed)
            prepared.append(target)
        for target in prepared:
            target.replace(assets / target.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build local wireless start states for the ALKJ 1.0 battle preset.")
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--rom", type=Path, required=True)
    parser.add_argument("--assets", type=Path, default=Path(__file__).resolve().parents[1] / "src" / "assets")
    args = parser.parse_args()
    build(args.core.resolve(strict=True), args.rom.resolve(strict=True), args.assets.resolve(strict=True))
