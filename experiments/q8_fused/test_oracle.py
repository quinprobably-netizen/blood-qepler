"""Bit-exact controls independent of the GPU instruction stream."""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oracle

ONE = 0x3f800000
MINUS = 1 << 31


class Arithmetic(unittest.TestCase):
    def test_fma_single_round(self):
        a = oracle.weight(0x3c01, 1)
        self.assertEqual(a, 0x3f802000)
        self.assertEqual(oracle.fma(a, ONE+1, a | MINUS), 0x34002000)
        self.assertEqual(oracle.add(oracle.fma(a, ONE+1, 0), a | MINUS), 0x34000000)

    def test_round_nearest_even(self):
        self.assertEqual(oracle.add(ONE, 0x33800000), ONE)
        self.assertEqual(oracle.add(ONE+1, 0x33800000), ONE+2)
        self.assertEqual(oracle.add(ONE-1, 0x33000000), ONE)

    def test_subnormals(self):
        self.assertEqual(oracle.add(1, 2), 3)
        self.assertEqual(oracle.add(0x007fffff, 1), 0x00800000)
        self.assertEqual(oracle.fma(ONE, 0x00800000, MINUS | 1), 0x007fffff)
        self.assertEqual(oracle.fma(0x3f000000, 1, MINUS | 1), MINUS)
        self.assertEqual(oracle.fma(0x3f000000, 3, 0), 2)
        self.assertEqual(oracle.fma(0x3f000000, 1, 0x007fffff), 0x00800000)

    def test_zero_sign(self):
        self.assertEqual(oracle.weight(0x8000, 0), MINUS)
        self.assertEqual(oracle.weight(0x8000, -128), 0)
        self.assertEqual(oracle.add(MINUS, MINUS), MINUS)
        self.assertEqual(oracle.add(MINUS, 0), 0)
        self.assertEqual(oracle.fma(ONE, MINUS, MINUS), MINUS)
        self.assertEqual(oracle.fma(ONE, ONE, ONE | MINUS), 0)

    def test_quantized_endpoints(self):
        self.assertEqual(oracle.weight(0x0001, -128), 0xb7000000)
        self.assertEqual(oracle.weight(0xbc00, -128), 0x43000000)
        self.assertEqual(oracle.weight(0x3c00, 127), 0x42fe0000)
        for d, q in [(0x7c00, 0), (0x7c01, 1), (0xfc00, -1), (0x10000, 1),
                     (1, -129), (0, 128), (True, 1), (0, False)]:
            with self.assertRaises(ValueError):
                oracle.weight(d, q)

    def test_non_finite(self):
        for value in [0x7f800000, 0xff800000, 0x7fffffff, -1, 1 << 32, False]:
            with self.assertRaises(ValueError):
                oracle.fma(value, 0, ONE)
        with self.assertRaises(OverflowError):
            oracle.fma(0x7f7fffff, 0x40000000, 0)
        # Overflow of an intermediate rounded product alone must not reject an exact fused operation.
        self.assertEqual(oracle.fma(0x7f7fffff, 0x40000000, 0xff7fffff), 0x7f7fffff)

    def test_block_stride(self):
        raw = struct.pack("<H32bH32b", 0x3c00, -128, *range(30), 127, 0x3800, 3, *range(31))
        self.assertEqual([oracle.at(raw, k) for k in (0, 31, 32, 63)],
                         [0xc3000000, 0x42fe0000, 0x3fc00000, 0x41700000])
        for index in (-1, 64):
            with self.assertRaises(ValueError):
                oracle.at(raw, index)

    def test_strict_order(self):
        values = [0x4b800000, ONE, 0xcb800000, 0, 0, 0, 0, 0]
        self.assertEqual(oracle.fold(values), 0)
        self.assertEqual(oracle.fold([values[0], values[2], values[1]] + [0]*5), ONE)
        self.assertEqual(oracle.fold([MINUS, MINUS]), MINUS)
        for wrong in ([], [0], [0]*3, [0]*9):
            with self.assertRaises(ValueError):
                oracle.fold(wrong)


if __name__ == "__main__":
    unittest.main()
