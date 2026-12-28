"""Make paired sm_37 references under distinct names. No Blood code is read."""
from pathlib import Path
import sys

Q8 = Path(__file__).resolve().parents[1] / "q8"
sys.path.insert(0, str(Q8/"slices/reference"))
import ptx

SHAPES = {"q8_panels2": (2, 6656), "q8_panels8": (8, 845),
          **{f"q8_slice{panels}_{count}": (panels, count) for panels, count in ptx.SLICES}}


def flushing(name, panels, original):
    """Require the unspecialized PTX operands before assigning a different rounding contract."""
    if (name not in SHAPES or SHAPES[name][0] != panels
            or original.count(".entry " + name + "(") != 1 or original.count(name) != 5
            or original.count("add.rn.f32 ") != 4*(panels-1) or ".ftz" in original):
        raise ValueError("unrecognized reduction")
    return original.replace(name, name+"_ftz").replace("add.rn.f32 ", "add.rn.ftz.f32 ")


def programs():
    for name, (panels, count) in SHAPES.items():
        if name.startswith("q8_panels"):
            original = (Q8/"oracle"/(name+".ptx")).read_text()
        else:
            original = ptx.ptx(panels, count)
        yield name, original
        yield name+"_ftz", flushing(name, panels, original)


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir()
    for name, program in programs():
        (dest / (name+".ptx")).write_text(program)
