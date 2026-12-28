"""Distinguish a changed program from the one permitted arithmetic change."""
from dataclasses import replace
from pathlib import Path
import struct
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import modes


class Tests(unittest.TestCase):
    def setUp(self):
        refs = modes.PINNED
        self.strict = modes.read(refs/"q8_panels2.cubin", "q8_panels2", 2, False)
        self.flush = modes.read(refs/"m2_flush.cubin", "q8_panels2", 2, True)

    def test_same_symbol_is_not_a_mode_proof(self):
        self.assertEqual(modes.delta(self.strict, self.flush), 4)
        with self.assertRaisesRegex(ValueError, "mode"):
            modes.read(self.flush.path, "q8_panels2", 2, False)

    def test_reject_timing_or_operand_difference(self):
        for offset in [0, 8, self.strict.fadd_words[0][0]]:
            with self.subTest(offset=offset):
                b = bytearray(self.flush.text_bytes)
                b[offset+1] ^= 4
                with self.assertRaisesRegex(ValueError, "delta"):
                    modes.delta(self.strict, replace(self.flush, text_bytes=bytes(b)))

    def test_missing_flush_bit_and_truncated_schedule(self):
        offset = self.strict.fadd_words[-1][0]
        b = bytearray(self.flush.text_bytes)
        b[offset+5] ^= 0x80
        for code in [bytes(b), self.flush.text_bytes[:-8]]:
            with self.assertRaisesRegex(ValueError, "delta"):
                modes.delta(self.strict, replace(self.flush, text_bytes=code))

    def test_cut_preserves_each_panel(self):
        part = b"".join(bytes([i])*16 for i in range(12))
        want = b"".join(bytes([i])*16 for i in (4,5,10,11))
        self.assertEqual(modes.cut(part,2,6,4,2), want)
        for at, n in [(-1,3),(5,2),(2,0)]:
            with self.assertRaises(ValueError):
                modes.cut(part,2,6,at,n)
        with self.assertRaises(ValueError):
            modes.cut(part[:-1],2,6,4,2)

    def test_tiny_result_and_tiny_inputs_change(self):
        # minNormalPlusOne - minNormal, minus that same expression, two -ulp, -0 + -0.
        data = struct.pack("<8I", 0x00800001, 0x80800001, 0x80000001, 0x80000000,
                           0x80800000, 0x00800000, 0x80000001, 0x80000000)
        ref, altered = modes.expectations(data, 1, 2)
        self.assertEqual(struct.unpack("<4I",ref), (1,0x80000001,0x80000002,0x80000000))
        self.assertEqual(struct.unpack("<4I",altered), (0,0x80000000,0x80000000,0x80000000))
        self.assertEqual(modes.count_different(ref, altered), 3)


if __name__ == "__main__":
    unittest.main()
