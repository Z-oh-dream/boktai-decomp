# SPDX-License-Identifier: MPL-2.0
"""Negative controls for the DS comparison and room checks. No ROM required."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import json
import runpy
from struct import pack
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent
BOOT = runpy.run_path(str(TOOLS / "verify-ds-recomp-boot.py"))
ROOM = runpy.run_path(str(TOOLS / "verify-native-client-room.py"))


def sample(forced):
    def cpu_sample():
        return dict(cycles=[0, 0], registers={name: dict(r=[0] * 16) for name in ("arm9", "arm7")})

    return dict(frames=[["a" * 64, "b" * 64]], cpu_frames=[cpu_sample(), cpu_sample()], pcm=[(1, "c" * 64)],
                dispatch=dict(rust_insns9=int(not forced), rust_insns7=int(not forced),
                              unresolved9=0, unresolved7=0),
                coverage=dict(tier3_entries9=0, tier3_entries7=0, clean_ram_rejects9=0,
                              clean_ram_rejects7=0, tier3_insns9=int(forced), tier3_insns7=int(forced)))


class RoomTapeChecks(unittest.TestCase):
    def test_single_result_is_per_client_and_uses_first_settlement(self):
        check = runpy.run_path(str(TOOLS / "verify-ds-room-tape.py"))["check_settlement"]
        summary = dict(results=[[2, 3600, 0, 0, 0, 0]], instructions=[11, 17])
        log = "Seat 2: 2,3600,0,0,0,0\n"
        counters = "header\n1 0 3 2 11 17\n1 0 3 2 12 19\n"
        check(summary, log, 2, 1, False, counters)
        for bad_log, bad_rows in ((log * 2, counters), (log.replace("Seat 2", "Seat 1"), counters),
                                  (log, counters.replace("11 17", "12 18")), (log, "header\n2 0 3 2 11 17")):
            with self.assertRaises(ValueError):
                check(summary, bad_log, 2, 1, False, bad_rows)
        with self.assertRaises(ValueError):
            check(summary, log, 2, 1, True, counters)

    def test_radio_drain_has_to_supply_the_exact_missing_packet(self):
        tape = runpy.run_path(str(TOOLS / "verify-ds-room-tape.py"))
        match = tape["match_drain"]
        self.assertEqual(match([1], [1, 2], [2], [])["matched"], 2)
        self.assertEqual(match([1, 2], [1], [3], [2]),
                         dict(tx=2, rx=1, matched=2, tx_after_sender_result=1,
                              rx_after_receiver_result=1, unmatched_tx=1, unmatched_rx=0))
        self.assertEqual(match([1], [1, 2], [2], [3]),
                         dict(tx=1, rx=2, matched=2, tx_after_sender_result=1,
                              rx_after_receiver_result=1, unmatched_tx=0, unmatched_rx=1))
        for args in (([1], [1, 2], [], []), ([1, 2], [1], [], []),
                     ([1, 2], [1], [], [3]), ([1, 2], [2, 1], [], []),
                     ([1], [1], [2], [3])):
            with self.assertRaises(ValueError):
                match(*args)

    def test_radio_evidence_checks_all_legacy_and_directional_fields(self):
        tape = runpy.run_path(str(TOOLS / "verify-ds-room-tape.py"))
        check = tape["check_radio_evidence"]
        # One post-result send is received before the other replica seals.
        counts = tape["match_drain"]([1], [1, 2], [2, 3], [])
        legacy = dict(tx=1, rx=2, matched=2, late_tx=2, late_rx=0, unmatched_after_both_results=1)
        current = {"2/1": dict(tape="abc", drain="def", packets=counts)}
        for fields in (counts, legacy):
            entry = dict(tape="abc", drain="def", packets=fields)
            check(current, {"2/1": entry})
            for key in fields:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    check(current, {"2/1": dict(entry, packets={**fields, key: fields[key] + 1})})
            for bad in (dict(entry, tape="other"), dict(entry, drain="other"),
                        dict(entry, packets=dict(fields, extra=0))):
                with self.assertRaises(ValueError):
                    check(current, {"2/1": bad})

    def test_drain_framing(self):
        read = runpy.run_path(str(TOOLS / "verify-ds-room-tape.py"))["read_drain"]
        summary = dict(frames=33, rx=4, tx=7)
        header = pack("<4sIIII", b"BKD1", 1, 33, 4, 7)
        tx = b"T" + pack("<I", 28) + bytes(28)
        rx = b"D" + pack("<I", 28) + bytes(4) + pack("<I", 1) + bytes(20)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "qa-seat1.bkd"
            path.write_bytes(header + tx + rx)
            self.assertEqual([len(v) for v in read(path, 1, summary).values()], [1, 1])
            for data in (header[:-1], header + tx[:-1], header + b"D" + tx[1:],
                         header + b"T" + pack("<I", 0xffffffff), header + rx + b"?"):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    read(path, 1, summary)

    def test_clock_and_reference_modes_are_distinct(self):
        tape = runpy.run_path(str(TOOLS / "verify-ds-room-tape.py"))
        summary = dict(flags=17, frames=10, rx=1, tx=2, pcm=3)
        for clock in (False, True):
            with TemporaryDirectory() as tmp, patch.object(tape["subprocess"], "Popen") as launch:
                def start(command, **kwargs):
                    self.assertEqual("--force-tier3" in command, not clock)
                    self.assertEqual(kwargs["env"]["BOKSOL_QA_TAPE"], "check-clock" if clock else "replay")
                    wrong = "verified" if clock else "clock-checked"
                    kwargs["stderr"].write(f"BKT2 {wrong} frames=10 rx=1 tx=2 pcm=3\n".encode())
                    return process

                process = unittest.mock.MagicMock()
                process.__enter__.return_value = process
                process.wait.return_value = 0
                process.stdout.read.return_value = b""
                launch.side_effect = start
                with self.assertRaisesRegex(ValueError, "Failed replay"):
                    tape["playback"]("runner", Path(tmp), 1, summary, clock=clock)

    def test_framing_and_settlement(self):
        inspect = runpy.run_path(str(TOOLS / "verify-ds-room-tape.py"))["inspect_tape"]
        header = pack("<4sIII", b"BKT2", 1, 2, 31) + b"I" + bytes(9) + b"I" + bytes(4)
        command = b"I\x01" + bytes(11) + b"I" + bytes(32)
        packet = b"D" + pack("<I", 28) + bytes(28) + bytes(4) + b"W\x01"
        packet += b"T" + pack("<II", 1, 28) + bytes(28)
        sound = b"A" + pack("<I", 548) + bytes(32)

        def frame(result, retired):
            cpu = bytes(185) + pack("<Q", retired) + bytes(32)
            status = pack("<7I", 3, result, 3600, 0, 0, 0, 0)
            return command + packet + sound + b"F" + status + bytes(184) + cpu * 2

        first = frame(2, 1)
        menu = frame(0, 2)
        second = frame(2, 3)
        tape = header + first + menu + second + b"Z"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "record.bkt"
            single = header[:12] + pack("<I", 27) + header[16:]
            path.write_bytes(single + first + b"Z")
            self.assertEqual(inspect(path, 1, False)["frames"], 1)
            with self.assertRaises(ValueError):
                inspect(path, 1, True)
            path.write_bytes(single + first + menu + second + b"Z")
            with self.assertRaises(ValueError):
                inspect(path, 1, False)
            path.write_bytes(tape)
            opening = []
            report = inspect(path, 1, True, opening=opening)
            self.assertEqual(opening, [ROOM["sha256"](first).hexdigest()])
            for change in (packet, sound, command):
                altered = first.replace(change, change[:-1] + b"\x01", 1)
                path.write_bytes(header + altered + menu + second + b"Z")
                new = []
                inspect(path, 1, True, opening=new)
                self.assertNotEqual(opening, new)
            path.write_bytes(tape)
            self.assertEqual((report["frames"], report["pcm"], report["rx"], report["tx"]), (3, 1644, 3, 3))
            with self.assertRaises(ValueError):
                inspect(path, 2, True)
            for invalid in (tape[:-1], tape + b"x", tape[:80], header + first + b"Z",
                            header + first + second + b"Z", header + first + menu + first + b"Z",
                            tape.replace(packet, b"D" + bytes([255]) * 4, 1),
                            tape.replace(sound, b"A" + pack("<I", 2049) + bytes(32), 1),
                            tape.replace(b"W\x01", b"W\x02", 1)):
                path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    inspect(path, 1, True)


class StrictChecks(unittest.TestCase):
    def test_clock_compile_units(self):
        check = runpy.run_path(str(TOOLS / "verify-ds-bank-build.py"))["clock_sources"]
        flag = "/D BOKSOL_DS_RUST_CLOCK=1 "
        units = ["scheduler.cpp", "boksol_pipe.cpp", "wifi_net.cpp", "io.cpp"]
        commands = [flag + "D:\\SRC\\" + unit.upper() for unit in units]
        with self.assertRaises(ValueError):
            check("\n".join(commands[1:]))
        self.assertNotIn("io.cpp", check("\n".join(commands[:-1])))
        self.assertEqual(check("\n".join(commands)), sorted(units))

    def test_dispatch_link_inputs(self):
        check = runpy.run_path(str(TOOLS / "verify-ds-bank-build.py"))["check_dispatch_inputs"]
        static = {Path("BOKSOL_STATIC.OBJ")}
        legacy = {Path("Tier3.obj"), Path("nds_armv4t.lib")}
        check(static, True)
        check(legacy, False)
        for item in legacy | {Path("interpreter.obj")}:
            with self.assertRaises(ValueError):
                check(static | {item}, True)
        for inputs, mode in ((legacy, True), (static, False), (set(), True), (legacy | static, False)):
            with self.assertRaises(ValueError):
                check(inputs, mode)

    def test_split_reference(self):
        check = BOOT["check_split_reference"]
        a, b = sample(False), sample(True)
        a["dispatch"].update(forced_tier3=False, boksol_static_only=True)
        b["dispatch"].update(forced_tier3=True, forced_tier3_misses=0)
        hashes = dict(runner="a" * 64, reference_runner="b" * 64)
        check(a, b, hashes)
        for bad in ({}, dict(hashes, reference_runner=hashes["runner"])):
            with self.assertRaises(RuntimeError):
                check(a, b, bad)
        for fields, key, value in ((a["dispatch"], "boksol_static_only", False),
                                   (b["dispatch"], "boksol_static_only", True),
                                   (b["coverage"], "tier3_insns7", 2)):
            with patch.dict(fields, {key: value}), self.assertRaises(RuntimeError):
                check(a, b, hashes)


    def test_rust_only_reference(self):
        check = BOOT["rust_reference_counts"]
        a, b = sample(False), sample(True)
        a["dispatch"]["forced_tier3"] = False
        b["dispatch"].update(forced_tier3=True, forced_tier3_misses=0)
        self.assertTrue(check(a, b))
        for fields, key, bad in (
                (a["dispatch"], "forced_tier3", True), (b["dispatch"], "forced_tier3", False),
                (b["dispatch"], "forced_tier3_misses", 1), (a["dispatch"], "rust_insns7", 0),
                (b["dispatch"], "rust_insns9", 1), (a["dispatch"], "unresolved7", 1),
                (a["coverage"], "tier3_insns9", 1), (b["coverage"], "tier3_insns7", 2)):
            old, fields[key] = fields[key], bad
            self.assertFalse(check(a, b), key)
            fields[key] = old

    def test_freebios_archive(self):
        check = runpy.run_path(str(TOOLS / "verify-ds-bank-build.py"))["check_archive"]

        def member(name, payload):
            header = f"{name:<16}{'':32}{len(payload):<10}".encode("ascii") + b"\x60\n"
            return header + payload + b"\n" * (len(payload) % 2)

        names = b""
        objects = []
        for cpu in (7, 9):
            for suffix in ("", "_dispatch"):
                objects.append(member(f"/{len(names)}", b"sample"))
                names += f"Release/freebios_arm{cpu}{suffix}.obj".encode("ascii") + b"\0"
        prefix = b"!<arch>\n" + member("/", b"index") + member("//", names)
        valid = prefix + b"".join(objects)
        self.assertEqual(len(check(valid)), 4)
        for bad in (valid[:-1], valid + member("alkj_arm9.obj/", b"obj"), valid + objects[0],
                    valid.replace(b"freebios_arm7", b"alkj_old_arm7"), prefix + b"".join(objects[:-1])):
            with self.assertRaises(ValueError):
                check(bad)

    def test_wireless_entry(self):
        with self.assertRaises(ValueError):
            BOOT["wireless_entry_inputs"](1593)
        events = BOOT["wireless_entry_inputs"](1594)
        self.assertEqual(list(events)[-6:], [1281, 1285, 1385, 1391, 1491, 1495])
        self.assertEqual(events[1385], [("touch", dict(x=100, y=49, down=True))])
        self.assertFalse(events[1391][0][1]["down"])

    def test_delayed_save_slot(self):
        replay = BOOT["wireless_entry_inputs"]
        with self.assertRaises(ValueError):
            replay(1753, 160)
        with self.assertRaises(ValueError):
            replay(1594, -1)
        default = replay(1594)
        self.assertEqual(replay(1754, 160), {f + (160 if f >= 1491 else 0): buttons
                                            for f, buttons in default.items()})

    def test_audio_gap(self):
        for start, count, produced in [(1, 0, 1), (0, 0, 1), (0, 1, 1)]:
            def reply(*args, **kwargs):
                return dict(start=start, count=count, produced=produced, pcm_s16le="")
            with self.assertRaises(RuntimeError):
                BOOT["drain_audio"](reply, 0)

    def test_comparison(self):
        check = BOOT["check_aot"]
        a, b = sample(False), sample(True)
        self.assertIsNone(check(a, b, 1))
        b["pcm"] = [(1, "d" * 64)]
        self.assertEqual(check(a, b, 1), 1)
        for section, name in [("coverage", "tier3_entries7"), ("coverage", "tier3_insns9"),
                              ("dispatch", "unresolved9"), ("dispatch", "unresolved7")]:
            a = sample(False)
            a[section][name] = 1
            with self.assertRaises(RuntimeError):
                check(a, b, 1)
        with self.assertRaises(RuntimeError):
            check(sample(False), sample(True), 2)

    def test_incomplete_frame(self):
        for damage in (lambda s: s["cpu_frames"][0]["registers"].pop("arm7"),
                       lambda s: s["cpu_frames"][1]["registers"]["arm9"]["r"].pop(),
                       lambda s: s["cpu_frames"][1]["cycles"].pop(),
                       lambda s: s["frames"][0].pop(),
                       lambda s: s["pcm"].__setitem__(0, (1, ""))):
            run = sample(False)
            damage(run)
            with self.assertRaises(RuntimeError):
                BOOT["check_aot"](run, sample(True), 1)

    def test_missing_or_false_reference(self):
        check = BOOT["check_aot"]
        a, b = sample(False), sample(True)
        del a["dispatch"]["unresolved7"]
        with self.assertRaises(KeyError):
            check(a, b, 1)
        for section, key, value in [("coverage", "tier3_insns7", 0), ("dispatch", "rust_insns9", 1)]:
            b = sample(True)
            b[section][key] = value
            with self.assertRaises(RuntimeError):
                check(sample(False), b, 1)

    def test_installed_inputs(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            args = SimpleNamespace(client_root=root, rom=root / "rom", save=root / "save",
                                   client=root / "client", guest_client=None, seats=2, seat=None,
                                   ds_stage=0, ds_rounds=None, ds_seconds=None,
                                   ds_duel=False, ds_rematch=False, transport="WebRTC")
            for file in (args.rom, args.save, args.client):
                file.write_bytes(file.name.encode("ascii"))
            digest = BOOT["file_digest"]
            engine = root / "engines" / "ds-recomp" / digest(args.rom)
            folder = engine / "wireless" / digest(args.save)
            folder.mkdir(parents=True)
            runner = engine / "nds_runner.exe"
            runner.write_bytes(b"test runner")
            (folder / "runner.sha256").write_text(digest(runner), encoding="ascii")
            for seat in (1, 2):
                (folder / f"seat-{seat}.ndsstate").write_bytes(bytes([seat]))
            inputs = ROOM["ds_run_inputs"](args)
            self.assertEqual(inputs["sha256"]["runner"], digest(runner))
            self.assertEqual(inputs["stage"], 0)
            (folder / "seat-2.ndsstate").write_bytes(b"changed")
            self.assertNotEqual(inputs, ROOM["ds_run_inputs"](args))
            runner.write_bytes(b"new runner")
            with self.assertRaises(RuntimeError):
                ROOM["ds_run_inputs"](args)

    def test_trace_manifest(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            folders = {i: root / str(i) for i in (1, 2)}
            for folder in folders.values():
                folder.mkdir()
                for seat in (1, 2):
                    for kind in ("match", "aot"):
                        (folder / f"qa-{kind}-seat{seat}.tsv").write_bytes(b"evidence")
            inputs = dict(seats=2, stage=0, rounds=1, seconds=60, local_seat=None)
            (root / "inputs.json").write_text(json.dumps(inputs), encoding="ascii")
            ROOM["write_ds_evidence"](root, inputs, folders)
            report = json.loads((root / "verified.json").read_text(encoding="ascii"))
            self.assertEqual(len(report["traces"]), 8)
            self.assertEqual(report["traces"]["2/qa-aot-seat1.tsv"],
                             BOOT["file_digest"](folders[2] / "qa-aot-seat1.tsv"))

            args = SimpleNamespace(seats=2, ds_stage=0, ds_rounds=1, ds_seconds=60)
            check = ROOM["check_saved_inputs"]
            self.assertEqual(check(root, folders, args), inputs)
            with self.assertRaises(RuntimeError):
                check(root, {1: folders[1]}, args)
            args.ds_stage = 2
            with self.assertRaises(RuntimeError):
                check(root, folders, args)
            args.ds_stage = 0
            (folders[2] / "qa-aot-seat1.tsv").write_bytes(b"changed")
            with self.assertRaises(RuntimeError):
                check(root, folders, args)

    def test_wrong_boot_build(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            hashes = dict(runner="a", rom="b", save="c")
            (root / "inputs.json").write_text(json.dumps({"sha256": hashes}), encoding="ascii")
            for key in hashes:
                with self.assertRaisesRegex(RuntimeError, key):
                    ROOM["check_boot_reference"](root, {**hashes, key: "changed"})

    def test_duel_digest_includes_round(self):
        timeline = {(0, 18): (0, 0, 4), (0, 12): (0, 0, 0), (0, 6): (0, 0, 4)}
        live = ROOM["verify_ds_duel"]
        with patch.dict(live.__globals__, verify_ds_timed=lambda *a, **kw: timeline):
            with redirect_stdout(StringIO()) as summary:
                live({1: None, 2: None}, 1)
        with redirect_stdout(StringIO()) as offline:
            ROOM["report_ds_actor_digest"](timeline)
        self.assertTrue(summary.getvalue().endswith(offline.getvalue()))

    def test_lobby_reopen_lifecycle(self):
        prefix = "Lobby seat=1 client=347 "
        ready = "Roster seat 1 ready.\n"
        first = prefix + "first\n" + ready + prefix + "disposed\n"
        second = prefix + "reopen\n" + ready + prefix + "done\n"
        split = ROOM["split_lobby_log"]
        self.assertEqual(split(first + second, 1, 347), (first, second))
        for invalid in (first, second, second + first, first + first + second,
                        first + second.replace("347", "453"), first + second.replace(ready, ""),
                        first.replace(prefix + "disposed\n", "") + second):
            with self.assertRaises(RuntimeError):
                split(invalid, 1, 347)

    def test_rematch_evidence(self):
        with TemporaryDirectory() as root:
            folder = Path(root) / "seat-1"
            folder.mkdir()
            for i in (1, 2):
                for kind in ("match", "aot"):
                    (folder / f"qa-{kind}-seat{i}.tsv").write_bytes(b"sample")
            digest = ROOM["ds_trace_hashes"]
            inputs = dict(seats=2, rematch=True)
            log = folder.with_suffix(".log")
            log.write_bytes(b"pid=1")
            saved = digest(inputs, {1: folder})
            log.write_bytes(b"pid=2")
            self.assertNotEqual(saved, digest(inputs, {1: folder}))

    def test_rematch_identity(self):
        with TemporaryDirectory() as root, redirect_stdout(StringIO()):
            logs = {seat: Path(root) / f"seat-{seat}.log" for seat in (1, 2)}
            for seat, path in logs.items():
                rows = []
                for runner in (1, 2):
                    prefix = f"Rematch runner={runner} pid={seat}{runner} "
                    rows.extend(prefix + event for event in (
                        "start", "match=1 result=2,3600,0,0,0,0", "reset=706", "match=2 result=2,3600,1,0,0,0"))
                rows.append(f"Seat {seat}: 2,3600,1,0,0,0")
                path.write_text("\n".join(rows), encoding="ascii")
            check = ROOM["verify_rematch_clients"]
            check(logs)
            text = logs[2].read_text(encoding="ascii")
            for bad in (text.replace("pid=21", "pid=11"), text.replace("pid=21 reset", "pid=80 reset"),
                        text.replace("reset=706", "reset=0"), text.replace("3600,1", "3600,0"),
                        text.replace("Seat 2: 2,3600,1", "Seat 2: 2,3600,0"),
                        text.replace("match=2", "match=1")):
                logs[2].write_text(bad, encoding="ascii")
                with self.assertRaises(RuntimeError):
                    check(logs)

    def test_two_countdowns(self):
        with TemporaryDirectory() as root, redirect_stdout(StringIO()):
            folder = Path(root)
            header = "round remaining phase result rust9 rust7 miss9 miss7 entries9 entries7 tier3_9 tier3_7"
            rows = [header]
            for match in (0, 1):
                for tick in (2, 1, 0):
                    rows.append(f"{match} {tick} 3 0 {len(rows)} 1 0 0 0 0 0 0")
                rows.append(f"{match + 1} 0 3 2 {len(rows)} 1 0 0 0 0 0 0")

            def check(lines):
                for replica in (1, 2):
                    (folder / f"qa-aot-seat{replica}.tsv").write_text(
                        "\n".join(lines).replace(" ", "\t"), encoding="ascii")
                ROOM["verify_ds_aot"]({1: folder}, 2, duel_ticks=2, rematch=True)

            check(rows)
            for missing in range(1, len(rows)):
                with self.assertRaises(RuntimeError):
                    check(rows[:missing] + rows[missing + 1:])

    def test_duel_clock(self):
        header = "round remaining phase result rust9 rust7 miss9 miss7 entries9 entries7 tier3_9 tier3_7"
        with TemporaryDirectory() as root, redirect_stdout(StringIO()):
            folder = Path(root)

            def check(clocks):
                rows = [header, *(f"0 {t} 3 0 5 4 0 0 0 0 0 0" for t in clocks),
                        "1 0 3 2 6 5 0 0 0 0 0 0"]
                for replica in (1, 2):
                    (folder / f"qa-aot-seat{replica}.tsv").write_text(
                        "\n".join(rows).replace(" ", "\t"), encoding="ascii")
                ROOM["verify_ds_aot"]({1: folder}, 2, duel_ticks=2)

            check([2, 2, 1, 0])
            for clocks in ([1, 0], [2, 0], [2, 1], [2, 1, 2, 1, 0]):
                with self.assertRaises(RuntimeError):
                    check(clocks)

    def test_replica_evidence(self):
        header = "round remaining phase result rust9 rust7 miss9 miss7 entries9 entries7 tier3_9 tier3_7"
        playing = "0 3000 3 0 10 2 0 0 0 0 0 0"
        end = "1 0 3 2 20 4 0 0 0 0 0 0"
        with TemporaryDirectory() as root, redirect_stdout(StringIO()):
            folder = Path(root)
            def check():
                ROOM["verify_ds_aot"]({1: folder}, 2)
            def write(replica, final):
                text = "\n".join((header, playing, final)).replace(" ", "\t")
                (folder / f"qa-aot-seat{replica}.tsv").write_text(text, encoding="ascii")
            write(1, end)
            with self.assertRaises(RuntimeError):
                check()
            write(2, end)
            check()
            for bad in [playing, end[:-2], end[:-1] + "1", end.replace("20", "1")]:
                write(2, bad)
                with self.assertRaises(RuntimeError):
                    check()
            write(2, end)
            (folder / "qa-aot-miss-123.log").touch()
            with self.assertRaises(RuntimeError):
                check()


if __name__ == "__main__":
    unittest.main()
