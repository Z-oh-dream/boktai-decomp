# SPDX-License-Identifier: MPL-2.0

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from pathlib import Path
import runpy
import struct
import subprocess
from tempfile import TemporaryDirectory


TOOLS = Path(__file__).resolve().parent
BOOT = runpy.run_path(str(TOOLS / "verify-ds-recomp-boot.py"))
ALKJ = runpy.run_path(str(TOOLS / "prepare-ds-recomp.py"))["ALKJ"]


def sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def capture(runner, rom, battery, directory, seat, slot_delay=0):
    config = directory / f"seat-{seat}.toml"
    config.write_text('[cartridge]\nsave_type = "eeprom"\nsave_size = 65536\n'
                      f'[system]\nplayer_name = "GDS{seat}P"\ninstance_index = {seat - 1}\n',
                      encoding="ascii")
    session = directory / f"capture-{seat}"
    with BOOT["debug_session"](runner, rom, session, False, config, battery,
                               identity_mac=f"00:09:BF:00:00:{30 + seat:02X}", request_timeout=60) as request:
        def advance(frames):
            while frames:
                batch = min(frames, 60)
                reply = request("run_vblanks", count=batch)
                if reply["vblanks"] != batch or reply["terminal"]:
                    raise RuntimeError(f"Seat {seat} stopped before reaching original wireless: {reply}")
                frames -= batch

        def read(address, fmt):
            return struct.unpack(fmt, bytes.fromhex(request(
                "read_mem", cpu=9, addr=address, len=struct.calcsize(fmt))["hex"]))[0]

        # Share the exact input timeline with the forced-reference replay.
        # Only the wait on the original slot screen depends on the battery.
        count = 1594 + slot_delay
        events = BOOT["wireless_entry_inputs"](count, slot_delay)
        confirm = 1491 + slot_delay
        current = 0
        name = f"seat-{seat}.ndsstate"
        for frame in range(1, count + 1):
            if frame not in events and frame < confirm:
                continue
            advance(frame - current - 1)
            for action, options in events.get(frame, ()):
                request(action, **options)
            advance(1)
            current = frame
            if frame < confirm:
                continue
            # Save on the first frame with the wireless tasks, before power-on.
            if read(0x023138b8, "<I") != 0x021006D0 or read(0x02313908, "<I") != 0:
                continue
            battle, radio = read(0x020A65A0, "<I"), read(0x02119F70, "<I")
            if (not 0x02000000 < battle <= 0x023FF264 or not 0x02000000 < radio <= 0x023FFBF4
                    or read(battle + 0xC, "<I") != 0x2e or read(battle + 0xCBE, "<H") != 0):
                continue
            if not request("state_save", path=name).get("ok"):
                raise RuntimeError(f"Seat {seat} could not save its original wireless checkpoint.")
            return session / name
        raise RuntimeError(f"Seat {seat} did not reach the pre-radio state. Check the selected battle save.")


def main():
    parser = argparse.ArgumentParser(description="Prepare private ALKJ wireless starts for an installed DS room runner.")
    parser.add_argument("runner", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("rom", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("save", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--slot-delay", type=int, default=0,
                        help="extra VBlanks before confirming the save slot")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=1,
                        help="parallel runner processes, one independent work directory per seat")
    args = parser.parse_args()
    if args.slot_delay < 0:
        parser.error("--slot-delay must be nonnegative")
    if sha256(args.rom) != ALKJ or args.save.stat().st_size != 65536:
        parser.error("Expected the supported ALKJ 1.0 ROM and a 64 KiB EEPROM battle save.")
    if subprocess.check_output([args.runner, "--boksol-room-version"], timeout=5,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).strip() != b"BKSDS02":
        parser.error("Expected a runner built with the boksol room pipe patch.")

    identity = sha256(args.runner)
    destination = args.runner.parent / "wireless" / sha256(args.save)
    destination.mkdir(parents=True, exist_ok=True)
    # The runner's Windows CRT still uses ordinary paths for several files.
    # Keep the capture directory above the two SHA-256 directory names.
    with TemporaryDirectory(prefix="capture-", dir=args.runner.parent) as work:
        work = Path(work)
        with ThreadPoolExecutor(args.jobs) as pool:
            tasks = [pool.submit(capture, args.runner, args.rom, args.save, work, seat, args.slot_delay)
                     for seat in range(1, 5)]
            checkpoints = [task.result() for task in tasks]
        if sha256(args.runner) != identity:
            raise RuntimeError("The runner changed during checkpoint generation.")
        fingerprint = work / "runner.sha256"
        fingerprint.write_text(identity + "\n", encoding="ascii")
        for state in checkpoints:
            state.replace(destination / state.name)
        fingerprint.replace(destination / fingerprint.name)
    print(f"Installed four local wireless checkpoints in {destination}")


if __name__ == "__main__":
    main()
