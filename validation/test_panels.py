import struct
import unittest
from panels import geometry, reference


class Panels(unittest.TestCase):
    def test_order(self):
        # The first column differs from an FP64 sum. The second also
        # distinguishes left-to-right from pairwise FP32 accumulation.
        rows = [(16777216, 16777216, 1, -0.), (1, 1, 2, -0.),
                (-16777216, -16777216, 4, -0.), (1, -1, 8, -0.)]
        rows += [(0, 0, 0, -0.)] * 4
        raw = b"".join(struct.pack("<4f", *row) for row in rows)
        self.assertEqual(reference(raw, 1, 8), struct.pack("<4f", 1, -1, 15, -0.))
        for m, n, k, count, groups, blocks, tail in [
            (2048, 13, 2048, 2, 6656, 26, 256),
            (260, 13, 8192, 8, 845, 4, 77),
        ]:
            self.assertEqual(geometry(m, n, k), (count, groups, blocks, tail))
            inputs = b"".join(struct.pack("<f", i + j)
                              for j in range(count) for i in range(groups * 4))
            expected = b"".join(struct.pack("<f", count * i + count * (count - 1) // 2)
                                for i in range(groups * 4))
            self.assertEqual(reference(inputs, groups, count), expected)
        for data, groups, count in [(raw[:-1], 1, 8), (raw, 1, 3), (b"", 0, 2)]:
            with self.assertRaises(ValueError):
                reference(data, groups, count)
        with self.assertRaises(ValueError):
            geometry(260, 40, 8192)
