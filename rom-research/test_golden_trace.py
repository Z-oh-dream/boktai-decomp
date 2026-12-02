# SPDX-License-Identifier: MPL-2.0
import struct
import tempfile
import unittest
from pathlib import Path

from golden_trace import EXTENSION, FRAME, SNAPSHOT_BYTES, compare, inspect


def trace(game, phases, version=3):
    data = bytearray(struct.pack("<8sHBBBB", b"BOKTRACE", version, game, 1, 2, 0) + b"\0" * 160)
    for i, phase in enumerate(phases, 1):
        data.extend(b"\x01" + FRAME.pack(i, i - 1, 0, -1, 42, bytes(32)))
        if version == 3:
            state = bytearray(SNAPSHOT_BYTES[game] if phase is not None else 0)
            if state:
                if game == 2:
                    struct.pack_into("<I", state, 0xC, phase)
                else:
                    state[0x1C] = phase
                    state[0x23] = 1 if phase == 0x11 else 4
            data.extend(EXTENSION.pack(3 if game == 2 else 1, 0, 0, len(state)) + state)
    data.extend(struct.pack("<BI", 0, len(phases)))
    return data


class GoldenTraceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, data, name="trace"):
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_original_phase_markers(self):
        for game, phases in enumerate(((12, 14), (0x11, 0x14), (0x31, 0x33))):
            with self.subTest(game=game):
                result = inspect(self.write(trace(game, (None, *phases))))
                self.assertEqual((result["battle_frame"], result["result_frame"], result["snapshots"]), (2, 3, 2))

    def test_legacy_trace_and_core_hash_exclusion(self):
        data = trace(0, (None,), 2)
        original = self.write(data)
        data[142] ^= 1
        self.assertEqual(compare(original, self.write(data, "candidate")), 1)

    def test_reports_first_state_difference(self):
        data = trace(0, (12, 14))
        original = self.write(data)
        data[174 + 1 + FRAME.size + EXTENSION.size + 3] = 7
        with self.assertRaisesRegex(ValueError, "battle snapshot at offset 0x3.*frame 1"):
            compare(original, self.write(data, "candidate"))

    def test_rejects_truncated_and_trailing_data(self):
        data = trace(0, (12, 14))
        for invalid in (data[:-1], data + b"\xff"):
            with self.assertRaises(ValueError):
                inspect(self.write(invalid))


if __name__ == "__main__":
    unittest.main()
