"""Read the emitted PTX. No Blood bindings, toolkit or image loader."""
from pathlib import Path
import os
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ptx_check as ptx

REF = Path(os.environ["FUSED_PTX"])


def change(text, before, after):
    if before not in text:
        raise AssertionError(f"fixture lacks {before}")
    return text.replace(before, after, 1)


class PrintedProgram(unittest.TestCase):
    def setUp(self):
        self.units = {p:(REF/f"q8_fused{p}.ptx").read_text("ascii") for p in (2, 8)}

    def test_requests(self):
        for p, last, elements in ((2,1023,26624), (8,129,3380)):
            plan = ptx.decode(self.units[p], p)
            self.assertEqual(len(plan.products)*plan.trips, 1024)
            self.assertIn((plan.width, plan.trips, len(plan.products)), [(2,32,32), (4,16,64)])
            self.assertEqual(plan.weight_loads, 17*plan.trips)
            self.assertEqual(plan.activation_loads, 256)
            self.assertEqual(plan.m * 13, elements)
            for b in (0, 1, last):
                block = ptx.trace(plan, b)
                self.assertEqual(len(block.stores), 26)
                self.assertEqual(len(block.inputs), 32*p)
                self.assertEqual(block.stores[plan.m*12 + 2*b + 1], tuple(28+32*j for j in range(p)))
                self.assertEqual(block.inputs[-1], ((2*b+2)*plan.k*34//32-1088, 13*plan.k*4-4096))
            for bad in (-1, last+1, False):
                with self.assertRaises(ValueError):
                    ptx.trace(plan, bad)

    def test_carry_and_tail(self):
        for p in (2,8):
            plan = ptx.decode(self.units[p], p)
            max64 = 1 << 64
            # The last output word ends immediately before the 64-bit boundary.
            pointers = (0x1fffffff0, 0xafffffff0, max64 - ((plan.m*13*4+15)//16)*16)
            self.assertEqual(ptx.trace(plan, plan.m//2-1, pointers), ptx.trace(plan, plan.m//2-1))
            for bases in ((0, *pointers[1:]), (0x101, *pointers[1:]), (16,32,48),
                          (*pointers[:2], pointers[-1]+16), (*pointers[:2], max64), pointers[:2]):
                with self.assertRaises(ValueError):
                    ptx.trace(plan, 0, bases)

    def test_bad_control_or_layout(self):
        text = self.units[8]
        for before, after in (
            (".target sm_37", ".target sm_35"), ("_weights,", "_activations,"),
            (".align 16", ".align 4"), (".reqntid 256", ".reqntid 255"),
            ("slots[1024]", "slots[1020]"), ("%p<3>", "%p<2>"),
            ("%tid.x", "%tid.y"), ("%ctaid.x", "%ctaid.z"),
            ("%r3, 4;", "%r3, 3;"), ("%r1, 2,", "%r1, 4,"),
            ("min.u32 %r7, %r6, 12;", "min.u32 %r7, %r6, 13;"),
            ("%r5, 8704;", "%r5, 8700;"), ("%r2, 1088,", "%r2, 1084,"),
            ("%r7, 32768;", "%r7, 32752;"), ("%r2, 4096,", "%r2, 4080,"),
            ("0f00000000", "0f80000000"), ("mov.u32 %r12, 0;", "mov.u32 %r12, 1;"),
            ("add.u32 %r12, %r12, 1;", "add.u32 %r12, %r12, 2;"),
            ("bra groups;", "bra done;"), ("st.shared.f32", "st.global.f32"),
            ("[%d8], %f0;", "[%d8], %f1;"), ("bar.sync 0;", ""), ("bar.sync 0;", "bar.sync 1;"),
            ("bar.sync 0;", "@%p0 bra done;\n    bar.sync 0;"),
            ("bar.sync 0;", "bar.sync 0;\n    bar.sync 0;"), ("%r0, 32;", "%r0, 64;"),
            ("%r6, 13;", "%r6, 12;"), ("%r6, 13;", "%r6, 14;"),
            ("[%d8+128]", "[%d8+256]"), ("[%d8+896]", "[%d8+1024]"),
            ("add.rn.f32", "add.rn.ftz.f32"), ("%r6, 1040;", "%r6, 1036;"),
            ("%r5, 4, %r", "%r5, 8, %r"), ("st.global.f32", "st.shared.f32"),
            ("done:", "bar.sync 0;\ndone:"), ("ret;", "ret;\n    ret;"),
            ("ret;", "ret; /*"), ("ret;", "ret;\x00"), ("ret;", "trap;"),
        ):
            self.rejected(change(text, before, after))

    def test_wrong_math(self):
        text = self.units[8]
        for before, after in (
            ("cvt.f32.f16", "cvt.ftz.f32.f16"), ("mul.rn.f32", "mul.rz.f32"),
            ("fma.rn.f32", "mad.rn.f32"), ("fma.rn.f32", "fma.rn.ftz.f32"),
            ("ld.global.v4.f32", "ld.global.v2.f32"), ("[%d5+16]", "[%d5+12]"),
            ("[%d5+16]", "[%d5+32]"), ("[%d5]", "[%d2]"),
            (", %f0;\n", ", %f1;\n"), ("[%d8+384]", "[%d8+256]"),
        ):
            self.rejected(change(text, before, after))
        if "ld.global.u16" in text:
            cases = (
                ("cvt.s16.s8", "cvt.u16.u8"), ("shr.s16", "shr.u16"),
                ("%h3, %h1, 8", "%h3, %h1, 7"), ("[%d2+32]", "[%d2+30]"),
                ("%d2, 34;", "%d2, 32;"), ("%d5, 128;", "%d5, 112;"),
                ("%r12, 32;", "%r12, 31;"), ("%f7, %f2,", "%f7, %f3,"),
                ("[%d2+2]", "[%d2+3]"), ("%h0, [%d2]", "%h0, [%d2+2]"),
            )
        else:
            cases = (
                ("bfe.s32", "bfe.u32"), (", 24, 8;", ", 16, 8;"), (", 16, 8;", ", 15, 8;"),
                ("[%d2+64]", "[%d2+62]"), ("[%d2+32]", "[%d2+36]"),
                ("%d2, 68;", "%d2, 64;"), ("%d5, 256;", "%d5, 128;"),
                ("%r12, 16;", "%r12, 17;"), ("cvt.u16.u32", "cvt.u16.s32"),
                ("cvt.rn.f32.s32", "cvt.rn.f32.u32"),
            )
        for before, after in cases:
            self.rejected(change(text, before, after))

    def rejected(self, text):
        with self.subTest(change=next(((old, new) for old, new in zip(
                self.units[8].splitlines(), text.splitlines()) if old != new), "length")):
            with self.assertRaises(ValueError):
                plan = ptx.decode(text, 8)
                for block in (0,1,129):
                    ptx.trace(plan, block)

    def test_no_shape_inference(self):
        for p in (2, 8):
            for other in (10-p, 2.0, True, None):
                with self.assertRaises(ValueError):
                    ptx.decode(self.units[p], other)

    def test_comments_have_no_authority(self):
        for p in (2,8):
            text = self.units[p]
            clean = "\n".join(x for x in text.splitlines() if not x.strip().startswith("//"))
            self.assertEqual(ptx.decode(text,p), ptx.decode(clean,p))


if __name__ == "__main__":
    unittest.main()
