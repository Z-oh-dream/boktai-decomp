# SPDX-License-Identifier: MPL-2.0

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory


FRAME = re.compile(r"^boksol_vblank (\d+) ([0-9a-f]{40})$", re.MULTILINE)
U32J_SRAM_SHA1 = "f7e6ae3c9503a1590effccf81ecc592499918d56"


def battery_data(save, uses_sram):
    if save is None:
        return None
    data = save.read_bytes()
    if uses_sram:
        if len(data) != 32768:
            raise ValueError("Expected a 32 KiB SRAM save for this U32J translation")
        return data
    if len(data) not in (8192, 32768) or any(value != 0xff for value in data[8192:]):
        raise ValueError("Expected an 8 KiB EEPROM save or a 32 KiB save padded with FF")
    return data[:8192]


def frame_hashes(log, count, force_interp):
    backend = "interpreter (GBARECOMP_FORCE_INTERP)" if force_interp else "static-recompiled"
    if f"cpu_backend={backend}" not in log.splitlines():
        raise ValueError(f"The runner did not start with {backend}")
    frames = FRAME.findall(log)
    if [int(index) for index, _ in frames] != list(range(1, len(frames) + 1)):
        raise ValueError("Runner skipped or repeated a VBlank sample")
    if len(frames) < count:
        raise ValueError(f"Runner recorded {len(frames)} VBlanks, expected at least {count}")
    return [digest for _, digest in frames[:count]]


def capture(runner, directory, log_path, bios_sha1, count, battery, save_config,
            force_interp, timeout, scripted):
    directory.mkdir()
    if battery is not None:
        (directory / "battery.sav").write_bytes(battery)
    (directory / "game.toml").write_text(save_config, encoding="ascii")
    environment = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith(("GBARECOMP_", "GBA_COSIM_", "RECOMP_RTC_", "RECOMP_SOLAR_"))}
    environment.update(BOKSOL_GBA_TRACE_VBLANK="1", RECOMP_RTC_EPOCH="1795996800",
                       RECOMP_SOLAR_FIXED="0",
                       GBARECOMP_SELFHEAL_RECOMPILE="0", GBARECOMP_IDLE_ELISION="0",
                       GBA_COSIM_PORT="0", GBA_COSIM_START_CYCLE="18446744073709551615")
    if force_interp:
        environment["GBARECOMP_FORCE_INTERP"] = "1"
    command = [
        runner, "--rom", "../input.gba", "--bios", "../bios.bin", "--bios-sha1", bios_sha1,
        "--config", "game.toml", "--save-path", "battery.sav", "--bios-skip-intro",
        "--frames", str(count), "--quiet",
    ]
    if scripted:
        command.extend(("--input-script", "../inputs.txt", "--no-window"))
    with log_path.open("wb") as log:
        result = subprocess.run(command, cwd=directory, env=environment, stdout=log,
                                stderr=subprocess.STDOUT, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0:
        raise RuntimeError(f"Runner exited with status {result.returncode}. Read {log_path}")
    try:
        return frame_hashes(log_path.read_text(encoding="utf-8", errors="replace"), count, force_interp)
    except ValueError as error:
        raise ValueError(f"{error}. Read {log_path}") from error


def verify(runner, rom, bios, output, count, save, timeout, expected_final, inputs):
    with rom.open("rb") as cartridge:
        uses_sram = hashlib.file_digest(cartridge, "sha1").hexdigest() == U32J_SRAM_SHA1
    battery = battery_data(save, uses_sram)
    save_type, save_size = ("sram", 32768) if uses_sram else ("eeprom", 8192)
    save_config = f'[save]\ntype = "{save_type}"\nsize = {save_size}\n'
    with bios.open("rb") as firmware:
        bios_sha1 = hashlib.file_digest(firmware, "sha1").hexdigest()
    output.mkdir()
    with TemporaryDirectory(prefix="boksol-gba-recomp-") as work:
        root = Path(work)
        shutil.copyfile(rom, root / "input.gba")
        shutil.copyfile(bios, root / "bios.bin")
        if inputs is not None:
            shutil.copyfile(inputs, root / "inputs.txt")
        compiled = capture(runner, root / "recompiled", output / "recompiled.log", bios_sha1,
                           count, battery, save_config, False, timeout, inputs is not None)
        interpreted = capture(runner, root / "interpreted", output / "interpreted.log", bios_sha1,
                              count, battery, save_config, True, timeout, inputs is not None)
    first = next(({"frame": frame, "recompiled": left, "interpreted": right}
                  for frame, (left, right) in enumerate(zip(compiled, interpreted), 1)
                  if left != right), None)
    report = {"frames": count, "save_type": save_type, "first_screen_difference": first,
              "last_screen_sha1": {"recompiled": compiled[-1], "interpreted": interpreted[-1]}}
    if expected_final is not None:
        report["last_screen_matches_expected"] = compiled[-1] == interpreted[-1] == expected_final
    data = json.dumps(report, indent=2)
    (output / "comparison.json").write_text(data + "\n", encoding="ascii")
    print(data)
    return 0 if first is None and report.get("last_screen_matches_expected", True) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare the exact latched VBlank frames of a Boksol GBA probe.")
    parser.add_argument("runner", type=Path)
    parser.add_argument("rom", type=Path, help="same ROM used to build the probe")
    parser.add_argument("bios", type=Path)
    parser.add_argument("output", type=Path, help="new directory for the two logs and report")
    parser.add_argument("--frames", type=int, default=220)
    parser.add_argument("--save", type=Path, help="optional battery save, copied separately for both runs")
    parser.add_argument("--inputs", type=Path, help="optional GBARecomp frame-and-buttons input script")
    parser.add_argument("--timeout", type=int, default=120, help="maximum seconds per runner")
    parser.add_argument("--expect-final", type=str.lower, metavar="SHA1")
    args = parser.parse_args()
    if args.frames < 1 or args.timeout < 1:
        parser.error("--frames and --timeout must be positive")
    if args.expect_final is not None and re.fullmatch("[0-9a-f]{40}", args.expect_final) is None:
        parser.error("--expect-final requires a SHA-1 hex digest")
    try:
        status = verify(args.runner.resolve(strict=True), args.rom.resolve(strict=True),
                        args.bios.resolve(strict=True), args.output.resolve(), args.frames,
                        args.save, args.timeout, args.expect_final, args.inputs)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"{error}\n")
    raise SystemExit(status)
