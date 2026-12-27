# SPDX-License-Identifier: MPL-2.0
"""Check the local MSVC Release build used in the ALKJ bank-removal experiment."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
import re


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def check_archive(data):
    """Read Microsoft's COFF library member list without executing the cached librarian."""
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("Invalid COFF archive")
    offset = 8
    names = {}
    members = []
    while offset < len(data):
        header = data[offset:offset + 60]
        if len(header) != 60 or header[-2:] != b"\x60\n" or not header[48:58].strip().isdigit():
            raise ValueError("Malformed library member header")
        name = header[:16].rstrip()
        size = int(header[48:58])
        start = offset + 60
        offset = start + size + size % 2
        if not size or offset > len(data):
            raise ValueError("Truncated library member")
        if name == b"/":
            continue
        if name == b"//":
            pos = 0
            for text in data[start:start + size].split(b"\0"):
                if text:
                    names[pos] = text
                pos += len(text) + 1
            continue
        if name.startswith(b"/"):
            name = names.get(int(name[1:]), b"")
        members.append(name.rstrip(b"/").replace(b"\\", b"/").split(b"/")[-1].decode("ascii").lower())
    expected = sorted(f"freebios_arm{cpu}{suffix}.obj" for cpu in (7, 9) for suffix in ("", "_dispatch"))
    if sorted(members) != expected:
        raise ValueError("Expected only the four FreeBIOS objects in nds_banks.lib")
    return expected


def check_dispatch_inputs(inputs, static_only):
    names = {p.name.lower() for p in inputs}
    legacy = {"tier3.obj", "nds_armv4t.lib"}
    if static_only:
        if "boksol_static.obj" not in names or (legacy | {"interpreter.obj"}) & names:
            raise ValueError("Expected static dispatch without ARM interpreter inputs")
    elif "boksol_static.obj" in names or not legacy <= names:
        raise ValueError("Expected reference dispatch with ARM interpreter inputs")


def clock_sources(commands):
    """Check actual MSVC command lines, including the optional timer migration."""
    sources = set()
    for line in commands.splitlines():
        if not line.startswith("^") and "/D BOKSOL_DS_RUST_CLOCK=1 " in line:
            sources.add(line.rstrip(' "').replace("\\", "/").rsplit("/", 1)[-1].lower())
    required = {"scheduler.cpp", "boksol_pipe.cpp", "wifi_net.cpp"}
    if not required <= sources:
        raise ValueError("Incomplete Rust clock compilation")
    return sorted(sources)


def check_build(build, static_only=False):
    build = build.resolve(strict=True)
    cache = dict(re.findall(r"^(\w+):\w+=(.*)$", (build / "CMakeCache.txt").read_text(encoding="utf-8"), re.M))
    for key in ("NDS_TITLE_BANK_DIR", "NDS_TITLE_BANK_DIRS", "NDS_SM64DS_BANK_DIR",
                "NDS_PREBUILT_BANK_ARCHIVE", "NDS_ARM9_DYNARMIC_ROOT"):
        if cache[key]:
            raise ValueError(f"Unexpected configuration for {key}")
    for key in ("NDS_ARM7_NATIVE", "NDS_OFFLINE_ARM7", "NDS_MKDS_PERFORMANCE", "NDS_MPH_PERFORMANCE"):
        if cache[key] != "OFF":
            raise ValueError(f"Expected {key}=OFF")
    if cache.get("BOKSOL_STATIC_ONLY", "OFF") != ("ON" if static_only else "OFF"):
        raise ValueError("Build mode differs from requested mode")
    if static_only:
        project = (build / "nds_runner.vcxproj").read_text(encoding="utf-8-sig").lower()
        if (cache.get("NDS_FREEBIOS_ONLY") != "ON" or "boksol_static.cpp" not in project
                or "boksol_static_only=1" not in project
                or any(token in project for token in ("tier3.cpp", "nds_armv4t", "interpreter.cpp"))):
            raise ValueError("Unexpected static runner project or FreeBIOS configuration")
    archive = build / "Release/nds_banks.lib"
    runner = build / "Release/nds_runner.exe"
    rust = Path(cache["BOKSOL_DS_OBJECT"]).resolve(strict=True)
    registry = build / "title_bank_registry.cpp"
    if "nds_register_dispatch" in registry.read_text(encoding="utf-8"):
        raise ValueError("Registry still contains a game dispatch table")
    members = check_archive(archive.read_bytes())
    folder = build / "nds_runner.dir/Release"

    def files(action):
        log, = folder.rglob(f"link.{action}.1.tlog")
        return {Path(s) for s in log.read_text(encoding="utf-16").splitlines() if s and not s.startswith("^")}

    inputs = files("read")
    check_dispatch_inputs(inputs, static_only)
    if archive not in inputs or rust not in inputs or runner not in files("write"):
        raise ValueError("No matching MSVC link inputs and output")
    if any("alkj_arm" in p.name.lower() or "dynarmic" in p.name.lower() for p in inputs):
        raise ValueError("Unexpected legacy title object or Dynarmic input")
    if runner.stat().st_mtime_ns < max(p.stat().st_mtime_ns for p in (rust, archive, registry)):
        raise ValueError("Runner predates its inputs")
    options = {}
    extra = {}
    if cache.get("BOKSOL_DS_CLOCK_OBJECT"):
        clock = Path(cache["BOKSOL_DS_CLOCK_OBJECT"]).resolve(strict=True)
        if (not static_only or "boksol_ds_rust_clock=1" not in project or clock == rust
                or clock not in inputs or runner.stat().st_mtime_ns < clock.stat().st_mtime_ns):
            raise ValueError("Missing or stale Rust clock input")
        commands, = folder.rglob("CL.command.1.tlog")
        options["clock_sources"] = clock_sources(commands.read_text(encoding="utf-16"))
        extra["clock"] = digest(clock)
    elif static_only and "boksol_ds_rust_clock=1" in project:
        raise ValueError("Undeclared Rust clock")
    return {**options, "archive_members": members, "interpreter_linked": any(p.name.lower() == "tier3.obj" for p in inputs),
            "sha256": {"runner": digest(runner), "object": digest(rust),
                       "archive": digest(archive), "registry": digest(registry), **extra}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--run", type=Path, action="append", default=[], help="match a boot or room inputs.json")
    parser.add_argument("--static-only", action="store_true")
    parser.add_argument("--reference-runner", type=Path)
    args = parser.parse_args()
    reference = digest(args.reference_runner) if args.reference_runner else None
    matched = False
    report = check_build(args.build, args.static_only)
    for directory in args.run:
        manifest = json.loads((directory / "inputs.json").read_text(encoding="ascii"))
        if manifest["sha256"]["runner"] != report["sha256"]["runner"]:
            parser.error(f"Different runner in {directory}")
        if "reference_runner" in manifest["sha256"]:
            actual = manifest["sha256"]["reference_runner"]
            if actual == report["sha256"]["runner"] or (reference and actual != reference):
                parser.error(f"Invalid reference runner in {directory}")
            matched = True
    if reference and not matched:
        parser.error("Expected a boot run with a separate reference runner")
    print(json.dumps(report, indent=2))
