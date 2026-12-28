import hashlib
import struct
import unittest

import pointwise as p


class Pointwise(unittest.TestCase):
    def test_oracle(self):
        variants = ("dequant", "offset", "unsigned_weight", "unsigned_offset")
        for entry, result in zip(variants, (-3.0, 0.5, 253.0, 128.5)):
            self.assertEqual(p.expected(entry, b"\xfd", 0.5, struct.pack("<f", 2.0)),
                             struct.pack("<f", result))
        # Multiplication preserves the sign of a zero result.
        self.assertEqual(p.expected("dequant", b"\x00", 0.5, struct.pack("<f", -1)),
                         bytes.fromhex("00000080"))
        q, scale, x = p.inputs()
        self.assertEqual(len(q), 513)
        self.assertEqual(len(x), 4 * len(q))
        for half in (q[:257], q[257:]):
            self.assertEqual(set(half), set(range(256)))
        hashes = set()
        for entry in variants:
            full = p.expected(entry, q, scale, x)
            left = p.expected(entry, q[:257], scale, x[:1028])
            right = p.expected(entry, q[257:], scale, x[1028:])
            self.assertEqual(full, left + right)
            for bad in (right + left, left, b"", bytes(len(full)), full[:-1]):
                self.assertFalse(p.matches(entry, bad))
            self.assertTrue(p.matches(entry, full))
            hashes.add(hashlib.sha256(full).hexdigest())
        self.assertEqual(len(hashes), 4)
        for args in (("unknown", q, scale, x), ("offset", q, scale, x[:-1]),
                     ("offset", b"", scale, b""), ("offset", q, float("inf"), x)):
            with self.assertRaises(ValueError):
                p.expected(*args)
