"""Directed witnesses plus a full geometry check. No assembled kernel needed."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oracle
import vectors


class Inputs(unittest.TestCase):
    def test_announced_shapes(self):
        self.assertEqual(vectors.SIZES, {2: (2048, 2048), 8: (260, 8192)})
        for invalid in (False, 2.0, 4, 13, 8192):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                vectors.make(invalid)

    def test_witnesses(self):
        for panels, (m, k) in vectors.SIZES.items():
            w, x = vectors.make(panels)
            self.assertEqual(len(w), 34*m*k//32)
            self.assertEqual(len(x), 4*13*k)
            with self.subTest(panels=panels):
                self.assertEqual(oracle.position(w, x, m, k, 0, 0)[1], 0x34002000)
                self.assertEqual(oracle.position(w, x, m, k, 1, 1)[1], 0x3f800000)
                self.assertEqual(oracle.position(w, x, m, k, 2, 2)[1], 1)
                self.assertEqual(oracle.position(w, x, m, k, 3, 3)[1], 0x80000000)
                self.assertEqual(oracle.position(w, x, m, k, m-1, 12)[1], 0xc3000000)
                self.assertEqual(oracle.position(w, x, m, k, m-2, 11)[1], 0x42fe0000)
                for wt, xt, r, c in [(w[:-1],x,0,0), (w,x[:-1],0,0), (w,x,-1,0),
                                      (w,x,m,0), (w,x,0,13), (w,x,0,False)]:
                    with self.assertRaises(ValueError):
                        oracle.position(wt, xt, m, k, r, c)

    def test_panel_order(self):
        w, x = vectors.make(8)
        partials, folded = oracle.position(w, x, 260, 8192, 4, 4)
        self.assertEqual(partials[:3], [0x4b800000, 0x3f800000, 0xcb800000])
        self.assertEqual(folded, 0)
        self.assertEqual(oracle.fold(sorted(partials)), 0)
        self.assertEqual(oracle.fold([partials[2], partials[0], partials[1], *partials[3:]]), 0x3f800000)

    def test_mappings(self):
        for count, (m,k) in vectors.SIZES.items():
            stats = vectors.coverage(count)
            self.assertEqual(stats["stores"], 13*m)
            self.assertEqual(stats["panel_terms"], 13*m*count)
            self.assertEqual(stats["barrier_arrivals"], m//2*count*32)
            self.assertEqual(stats["inactive_stores"], 0)
            self.assertEqual(stats["shared_bytes"], 128*count)
            self.assertEqual(stats["old_global_scratch"], 4*count*m*13)
            self.assertEqual(stats["issued_fmas"], 16*m*k)


if __name__ == "__main__":
    unittest.main()
