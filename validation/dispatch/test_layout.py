"""Check Mesa's input domain separately from our own stricter launch policy."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "experiments/dispatch/reference"))
import layout


class Domain(unittest.TestCase):
    # Boundary tests of the adapter. The full run parses these from the pinned sources.
    limits = dict(grid=[2**31 - 1, 65535, 65535], block=[1024, 1024, 64], threads=1024,
                  fewest=4, most=255, file=65536, shared=49152,
                  private=524288, warp=32, stack=2**20)

    def test_field_width_and_negative_values(self):
        for field in ("barriers", "shared", "local", "uniform"):
            with self.subTest(field=field):
                self.assertFalse(layout.allowed(layout.but(**{field: -1}), self.limits))
        for value in (32, 1 << 30, False, 3.0):
            with self.subTest(barriers=value):
                self.assertFalse(layout.allowed(layout.but(barriers=value), self.limits))
        self.assertFalse(layout.allowed(layout.but(), self.limits, call_stack=-1))
        self.assertFalse(layout.allowed(layout.but()[:-1], self.limits))
        self.assertFalse(layout.allowed(layout.but() + [0], self.limits))

    def test_encoder_limits_and_policy_are_separate(self):
        for count in (0, 16, 17, 31):
            self.assertTrue(layout.allowed(layout.but(barriers=count), self.limits))
        self.assertTrue(layout.allowed(layout.but(offset=2**32-128), self.limits))
        self.assertTrue(layout.allowed(layout.but(uniform=2**40-0xb0000-0x700), self.limits))
        self.assertFalse(layout.allowed(layout.but(uniform=2**40-0xb0000), self.limits))

    def test_pinned_mesa_vectors(self):
        # An earlier run fixes both the inputs and their decisions.
        cases = [a for kind, a in layout.requests() if kind == "mesa"]
        for a, expected in (*layout.edges(self.limits), *layout.sensible(self.limits)):
            self.assertEqual(layout.allowed(a, self.limits), expected, a)
            cases.append(a)
        decisions = [(a, layout.allowed(a, self.limits)) for a in cases]
        self.assertEqual(len(decisions), 200)
        self.assertEqual(sum(ok for _, ok in decisions), 118)
        for i in (62, 64, 103):
            self.assertTrue(decisions[i][1])
        encoded = json.dumps(decisions, separators=(",", ":")).encode("ascii")
        self.assertEqual(hashlib.sha256(encoded).hexdigest(),
                         "fefc1db4397b4308ecf4060982b920d69372167d95386880e4458d7506c87da7")


if __name__ == "__main__":
    unittest.main()
