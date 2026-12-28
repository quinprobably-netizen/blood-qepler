"""Digests of what `code`, `q`, `x` and `blocks` have to print. No Blood involved: the kernels come from
the listings of NVIDIA's compiler in evidence/sm37, the rest from its definition.

    python3 -IB parts.py DIR > lines for parts.sha256      DIR is anywhere below the project
"""
import hashlib
import pathlib
import re
import struct
import sys


def words(listing):
    """Every 8-byte word of a listing, scheduling words included, in order."""
    return b"".join(struct.pack("<Q", int(word, 16)) for word in re.findall(r"/\* 0x([0-9a-f]{16}) \*/", listing))


def line(data, name):
    print(hashlib.sha256(data).hexdigest(), name, sep="  ")


root = pathlib.Path(sys.argv[1]).resolve()
while not (root / "evidence/sm37").is_dir():
    root = root.parent
code = bytearray(4096)
for i, kernel in enumerate(["dequant", "offset", "unsigned_weight", "unsigned_offset"]):
    body = words((root / f"evidence/sm37/{kernel}.sass").read_text())
    assert len(body) == 192
    code[0x80 + 0x100 * i:0x140 + 0x100 * i] = body
line(code, "code")
for lanes in [1, 33, 257, 1024]:
    line(bytes((7 * i + 3) % 256 for i in range(lanes)), f"q-{lanes}")
    line(struct.pack(f"<{lanes}f", *(i % 17 / 4 - 2 for i in range(lanes))), f"x-{lanes}")
    rows = [
        ("Code", 0x1240000000, 4096), ("Bank", 0x3456789A00, 512), ("Descriptor", 0x56789ABC00, 256), ("Q", 0x7800000101, lanes),
        ("X", 0x9A00001004, 4 * lanes), ("Out", 0xBCFFFFFE00, 4 * lanes), ("Stack", 0xDE00020000, 13 * 64 * 2048),
        ("Commands", 0xE100000000, 408), ("Fence", 0xE200000040, 16),
    ]
    text = "block\taddress\tbytes\tplace\tcard\n"
    for role, at, size in rows:
        place = "Video" if role == "Stack" else "System"
        text += f"Role.{role}\t{at:#x}\t{size}\tPlace.{place}\t{'writes' if role in ('Out', 'Stack', 'Fence') else 'reads'}\n"
    line(text.encode(), f"blocks-{lanes}")
