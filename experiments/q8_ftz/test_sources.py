import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sources


class Sources(unittest.TestCase):
    def test_all_eighteen(self):
        pairs = list(sources.programs())
        self.assertEqual(len(pairs), 18)
        self.assertEqual(len({name for name, _ in pairs}), 18)
        for name, program in pairs:
            panels = 2 if "slice2" in name or "panels2" in name else 8
            self.assertEqual(program.count(".entry "), 1)
            self.assertIn(".entry "+name+"(", program)
            self.assertEqual(program.count(name), 5)
            self.assertEqual(program.count("add.rn."), (panels-1)*4)
            self.assertEqual(program.count("add.rn.ftz.f32"), (panels-1)*4 if name.endswith("_ftz") else 0)

    def test_missing_arithmetic_is_rejected(self):
        name, short = next(sources.programs())
        with self.assertRaises(ValueError):
            sources.flushing(name, 2, short.replace("add.rn.f32", "sub.rn.f32", 1))

    def test_wrong_symbol_is_rejected(self):
        name, original = next(sources.programs())
        with self.assertRaises(ValueError):
            sources.flushing(name+"_typo", 2, original)

    def test_preexisting_ftz_is_rejected(self):
        name, original = next(sources.programs())
        with self.assertRaises(ValueError):
            sources.flushing(name, 2, original.replace("add.rn.f32","add.rn.ftz.f32"))


if __name__ == "__main__":
    unittest.main()
