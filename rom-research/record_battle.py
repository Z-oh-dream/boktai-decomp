# SPDX-License-Identifier: MPL-2.0
"""Run an original-game match through the boksol emulator backends and collect all seats."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from golden_trace import inspect
from unpack import ROM_HASHES, U32J_ORIGINAL


ORIGINAL_HASHES = {U32J_ORIGINAL,
                   "0b170fc99def2ca5bdebbfd642327e135304adba1e3e0bfd5d66cdd298adb90f",
                   *ROM_HASHES["ALKJ"]}


def log_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def wait_log(path, expression, process, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        match = re.search(expression, log_text(path), re.M)
        if match:
            return match
        if process.poll() is not None:
            break
        time.sleep(0.1)
    raise RuntimeError(f"Timed out or stopped before {expression!r} appeared in {path}")


def spawn(processes, executable, args, log, env):
    with log.open("x", encoding="utf-8") as stream:
        child = subprocess.Popen([executable, *args], stdout=stream, stderr=stream, env=env,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
    processes.append(child)
    return child


def initial_files(folder, header):
    game = {"U32J": "boktai2", "U33J": "boktai3", "ALKJ": "boktaids"}[header["game"]]
    save = folder / f"{game}.sav"
    checkpoint = folder / (game + (".ml1" if game == "boktaids" else "-01.sgm"))
    settings = [folder / (game + suffix) for suffix in (".b2loadout", ".b3garage", ".dsrules", ".dsloadout")]
    present = [path for path in settings if path.is_file()]
    checks = {"save_sha256": [save], "checkpoint_sha256": [checkpoint], "settings_sha256": present}
    for key, paths in checks.items():
        sha256 = hashlib.sha256()
        for path in paths:
            sha256.update(path.read_bytes())
        actual = sha256.hexdigest() if paths else "0" * 64
        if actual != header[key]:
            raise ValueError(f"Initial input hash mismatch for {key} in {folder}")
    return [path.relative_to(folder.parent.parent).as_posix() for path in (save, checkpoint, *present)]


def verify(out, rom_hash, count):
    manifest_path = out / "run.json"
    previous = json.loads(manifest_path.read_text(encoding="utf-8"))["seats"] if manifest_path.is_file() else []
    known_hashes = {seat["seat"]: seat.get("trace_sha256") for seat in previous}
    summaries, results = [], []
    for seat in range(1, count + 1):
        log, trace_dir = out / f"seat-{seat}.log", out / f"seat-{seat}"
        result = re.search(r"^Result ([0-9,]+)$", log_text(log), re.M)
        files = list(trace_dir.glob("*.bstrace"))
        if result is None or len(files) != 1:
            raise RuntimeError(f"Seat {seat} did not finish with one trace. See {log}")
        info = inspect(files[0])
        if (info["seat"] != seat or info["seats"] != count or info["rom_sha256"] != rom_hash or
                not info["result_frame"] or not info["input_transitions"] or info["missing_battle_snapshots"]):
            raise RuntimeError(f"Seat {seat} trace has no verified battle and result phases: {info}")
        results.append([int(value) for value in result[1].split(",")])
        inputs = initial_files(trace_dir / "initial", info)
        with files[0].open("rb") as stream:
            trace_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        if known_hashes.get(seat) not in (None, trace_sha256):
            raise ValueError(f"Trace file hash changed on seat {seat}")
        summaries.append({**info, "trace": files[0].relative_to(out).as_posix(), "trace_sha256": trace_sha256,
                          "initial": inputs})
    if len(results[0]) != count + 2 or results[0][0] != count or any(result != results[0] for result in results[1:]):
        raise RuntimeError(f"Invalid or inconsistent results: {results}")
    run = {"scenario": "original-local-room", "source_rom_sha256": rom_hash,
           "result": results[0], "seats": summaries}
    manifest_path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    return run


def record(tools, rom, out, count, verify_existing):
    with rom.open("rb") as stream:
        rom_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if rom_hash not in ORIGINAL_HASHES:
        raise ValueError("Use a supported Japanese original ROM")
    if verify_existing:
        return verify(out, rom_hash, count)
    if count > 2 and rom.suffix.lower() == ".gba":
        with rom.open("rb") as stream:
            stream.seek(0xAC)
            if stream.read(4) == b"U33J":
                raise ValueError("U33J motorcycle races require two seats")
    out.mkdir(parents=True, exist_ok=False)
    processes, clients = [], []
    env = {**os.environ, "BOKSOL_LISTEN": "127.0.0.1:0", "BOKSOL_ICE_SERVERS": "", "BOKSOL_TRACE_SNAPSHOTS": "1"}
    with tempfile.TemporaryDirectory(prefix="bstrace-") as temp:
        try:
            server_log = out / "server.log"
            server = spawn(processes, tools / "boksol-room.exe", [], server_log, env)
            port = wait_log(server_log, r"listening on 127[.]0[.]0[.]1:([0-9]+)", server, 15)[1]
            room = f"ws://127.0.0.1:{port}/v1/room"
            code = str(uuid.uuid4().int % 1_000_000).zfill(6)
            for seat in range(1, count + 1):
                log = out / f"seat-{seat}.log"
                trace_dir = out / f"seat-{seat}"
                child = spawn(processes, tools / "GoldenBattle.exe",
                              [rom, Path(temp) / str(seat), room, str(seat), str(count), code, tools],
                              log, {**env, "BOKSOL_TRACE_DIRECTORY": str(trace_dir)})
                clients.append(child)
                wait_log(log, rf"^Roster {seat} ", child, 30)
            deadline = time.monotonic() + 180
            while any(child.poll() is None for child in clients):
                if time.monotonic() >= deadline or any(child.poll() not in (None, 0) for child in clients):
                    raise RuntimeError(f"At least one seat failed to finish. See {out}")
                time.sleep(0.2)
            if any(child.returncode != 0 for child in clients):
                raise RuntimeError(f"At least one seat failed to finish. See {out}")
            return verify(out, rom_hash, count)
        finally:
            for child in reversed(processes):
                if child.poll() is None:
                    child.kill()
                child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path)
    parser.add_argument("--rom", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seats", choices=(2, 3, 4), default=2, type=int)
    parser.add_argument("--verify-existing", action="store_true")
    args = parser.parse_args()
    if args.tools is None and not args.verify_existing:
        parser.error("--tools is required to record a match")
    try:
        tools = args.tools.resolve(strict=True) if args.tools else None
        run = record(tools, args.rom.resolve(strict=True), args.out.resolve(), args.seats, args.verify_existing)
        print(json.dumps(run, indent=2))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
