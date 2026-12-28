"""Run with the read-only directory produced by references.sh as the sole argument."""
import runpy
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check
import mutants


class OracleRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = (REFS / "q8_panels2.cubin").read_bytes()
        cls.sections, _, _ = check.sections(cls.image)

    def test_writer_runs_once(self):
        script = str(HERE / "mutants.py")
        with patch.object(Path, "write_text", autospec=True) as write, \
             patch.object(sys, "argv", [script, "write", str(REFS)]):
            runpy.run_path(script, run_name="__main__")
        names = [call.args[0].name for call in write.call_args_list]
        self.assertCountEqual(names, [f"m{count}_{label}.ptx" for label, count, _, _ in mutants.PTX])

    def test_padding_cannot_be_the_first_bundle(self):
        words = [0x12007FFFFC1C003C] + [0x85800000001C3C02] * 7
        with self.assertRaisesRegex(check.Bad, "no control word"):
            check.decode(struct.pack("<8Q", *words))

    def test_register_quad_excludes_the_zero_register(self):
        for reg in ("RZ", "R252", "R254"):
            for op, args in (("LD.E.128", [reg, "[R2]"]), ("ST.E.128", ["[R2]", reg])):
                with self.subTest(op=op, reg=reg), self.assertRaisesRegex(check.Bad, "register quad"):
                    program = {8: (None, True, "MOV", ["R2", "RZ"]),
                               16: (None, True, "MOV", ["R3", "RZ"]),
                               24: (None, True, op, args)}
                    check.thread(program, {}, 0, 0, check.Memory(), {})

    def test_metadata_payload_must_be_complete_words(self):
        check.abi(self.image, "q8_panels2")
        pos, size = self.sections[".nv.info"][1][4:6]
        self.assertEqual(struct.unpack_from("<H", self.image, pos + size - 10)[0], 8)
        for length in (9, 10, 11, 12):
            image = bytearray(self.image)
            struct.pack_into("<H", image, pos + size - 10, length)
            with self.subTest(length=length), self.assertRaisesRegex(check.Bad, "metadata length"):
                check.abi(bytes(image), "q8_panels2")


if __name__ == "__main__":
    REFS = Path(sys.argv.pop(1))
    unittest.main()
