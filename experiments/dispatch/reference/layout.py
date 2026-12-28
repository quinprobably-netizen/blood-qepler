"""Second reference. Reads bit positions from the header text and kernel facts from the reference listings.

It shares no table with the Blood sources. Only the standard library is used.
  layout.py facts    NOUVEAU EVIDENCE                      check both layouts and the kernels, print a summary
  layout.py requests                                       print the requests for upstream.c
  layout.py vectors  NOUVEAU EVIDENCE REQUESTS ANSWERS OUT check upstream's answers, write a Blood test file
  layout.py more     NOUVEAU EVIDENCE                      print requests for launches Mesa's tables allow
  layout.py launches NOUVEAU EVIDENCE REQUESTS ANSWERS OUT the same for those, with launches the tables refuse
  layout.py emitted  NOUVEAU EVIDENCE DIR                  check the files the Blood command wrote
"""
import math
import random
import re
import struct
import sys
from pathlib import Path

KERNELS = ["dequant", "offset", "unsigned_weight", "unsigned_offset"]
LANES = [1, 33, 257, 1024]
# The synthetic addresses, written out again rather than read from Blood.
CODE, BANK, DESCRIPTOR, Q, X, OUT = 0x1240000000, 0x3456789A00, 0x56789ABC00, 0x7800000101, 0x9A00001004, 0xBCFFFFFE00


def need(ok, what):
    if not ok:
        raise SystemExit(f"FAILED: {what}")


# ---- NVIDIA's header

def nvidia(nouveau, version):
    """name -> (low, width). An indexed field gets one entry per index."""
    fields, values = {}, {}
    text = (nouveau / "nvc0/cla0c0qmd.h").read_text()
    for name, index, body in re.findall(rf"^#define NVA0C0_QMDV{version}_(\w+)(\(i\))?\s+(MW\(.*\)|0x[0-9a-fA-F]+)$", text, re.M):
        if not body.startswith("MW"):
            values[name] = int(body, 16)
        elif not index:
            high, low = map(int, re.fullmatch(r"MW\((\d+):(\d+)\)", body).groups())
            fields[name] = (low, high - low + 1)
        else:
            m = re.fullmatch(r"MW\(\((\d+)\+\(i\)\*(\d+)\):\((\d+)\+\(i\)\*(\d+)\)\)", body)
            high, step, low, step2 = map(int, m.groups())
            need(step == step2, name)
            for i in range(8):
                fields[f"{name}({i})"] = (low + i * step, high - low + 1)
    return fields, values


def spare(name):
    return name.startswith(("QMD_RESERVED", "QMD_SPARE")) or "RESERVED_ADDR" in name


def bits(field):
    return range(field[0], field[0] + field[1])


# ---- the older description, by the Nouveau authors in 2014. NVIDIA's header carries a 2016 copyright

SAME = {
    "6_NOTIFY": "SEMAPHORE_RELEASE_ENABLE0+SEMAPHORE_RELEASE_ENABLE1", "PROG_START": "PROGRAM_OFFSET",
    "12_GRIDDIM_X": "CTA_RASTER_WIDTH", "GRIDDIM_YZ_Y": "CTA_RASTER_HEIGHT", "GRIDDIM_YZ_Z": "CTA_RASTER_DEPTH",
    "17_SHARED_ALLOC": "SHARED_MEMORY_SIZE", "18_BLOCKDIM_X": "CTA_THREAD_DIMENSION0",
    "BLOCKDIM_YZ_Y": "CTA_THREAD_DIMENSION1", "BLOCKDIM_YZ_Z": "CTA_THREAD_DIMENSION2",
    "20_CB_VALID": "+".join(f"CONSTANT_BUFFER_VALID({i})" for i in range(8)), "20_CACHE_SPLIT": "L1_CONFIGURATION",
    "45_LOCAL_POS_ALLOC": "SHADER_LOCAL_MEMORY_LOW_SIZE", "45_BARRIER_ALLOC": "BARRIER_COUNT",
    "46_LOCAL_NEG_ALLOC": "SHADER_LOCAL_MEMORY_HIGH_SIZE", "46_GPR_ALLOC": "REGISTER_COUNT",
    "47_WARP_CSTACK_SIZE": "SHADER_LOCAL_MEMORY_CRS_SIZE",
}
SAME |= {f"CB_CONFIG_0({i})_ADDRESS_LOW": f"CONSTANT_BUFFER_ADDR_LOWER({i})" for i in range(8)}
SAME |= {f"CB_CONFIG_1({i})_ADDRESS_HIGH": f"CONSTANT_BUFFER_ADDR_UPPER({i})" for i in range(8)}
SAME |= {f"CB_CONFIG_1({i})_SIZE": f"CONSTANT_BUFFER_SIZE({i})" for i in range(8)}


def methods(nouveau):
    text = (nouveau / "nvc0/nve4_compute.xml.h").read_text() + (nouveau / "nv_object.xml.h").read_text()
    return {n: int(v, 0) for n, v in re.findall(r"^#define (\w+)\s+(0x[0-9a-fA-F]+|\d+)$", text, re.M)}, text


def envytools(nouveau):
    plain, text = methods(nouveau)
    p = "NVE4_COMPUTE_LAUNCH_DESC_"
    found = {}
    for key in SAME:
        word = re.match(r"(6|12|17|18|20|45|46|47|GRIDDIM_YZ|BLOCKDIM_YZ|PROG_START|CB_CONFIG_[01]\((\d)\))", key)
        name, index = word[1], word[2]
        if index:
            base, step = re.search(rf"^#define {p}{name[:11]}\(i0\)\s+\((0x\w+) \+ (0x\w+)\*\(i0\)\)$", text, re.M).groups()
            at = int(base, 16) + int(step, 16) * int(index)
        else:
            at = plain[p + name]
        part = p + re.sub(r"\(\d\)", "", key)
        mask = plain.get(part + "__MASK", 0xFFFFFFFF)
        low = plain.get(part + "__SHIFT", 0)
        width = (mask >> low).bit_length()
        need(mask == ((1 << width) - 1) << low, f"{key} mask")
        found[key] = (at * 8 + low, width)
    return found, plain


# ---- our kernels, from NVIDIA's listings of the reference images

def kernel(evidence, name):
    elf = (evidence / f"{name}.elf").read_text()
    sass = (evidence / f"{name}.sass").read_text()
    size = {m[2]: int(m[1], 16) for m in re.finditer(r"^ +\d+ +\w+ +(\w+) .* \.(\S+)$", elf, re.M)}
    top = {k: int(v) for k, v in re.search(r"bar = (?P<bar>\d+)\treg = (?P<reg>\d+)\tlmem=(?P<lmem>\d+)\tsmem=(?P<smem>\d+)", elf).groupdict().items()}
    words = [int(w, 16) for w in re.findall(r"^(?:0x\w{8} ?){4}$", elf.split(f".text.{name}\nbar")[1], re.M) for w in w.split()]
    code = [words[i] | words[i + 1] << 32 for i in range(0, len(words), 2)]
    listed = [int(w, 16) for w in re.findall(r"/\* (0x\w{16}) \*/", sass)]
    need(code == listed, f"{name}: the two listings hold the same code")
    params = {int(o, 16): (int(at, 16), int(n, 16)) for o, at, n in
              re.findall(r"Ordinal : (\w+)\tOffset  : (\w+)\tSize    : (\w+)", elf)}
    cbank = int(re.search(r"EIATTR_PARAM_CBANK\n.*\n\tValue:\t0x2 (0x\w+)", elf)[1], 16)
    reads = sorted({(int(b, 16), int(o, 16)) for b, o in re.findall(r"c\[(0x\w+)\]\[(0x\w+)\]", sass)})
    written = {int(r) for r in re.findall(r"R(\d+)", sass)}
    r1 = [line for line in sass.splitlines() if re.search(r"\bR1\b", line)]
    need(len(r1) == 1 and "MOV R1, c[0x0][0x44]" in r1[0], f"{name}: R1 is loaded once and never read")
    need(not re.search(r"\bBAR\b|\bCAL\b|\bSSY\b|\bPBK\b|\bLDL\b|\bSTL\b|\bLDS\b|\bSTS\b|\bTEX\b|\bSU\w+\b", sass), f"{name}: no other resources")
    stack = re.findall(r"(?:min stack size|frame size): (0x\w+)", elf)
    need(stack == ["0x0", "0x0"], f"{name}: no stack")
    return dict(top, code=size["text." + name], bank=size["nv.constant0." + name], params=params, start=cbank & 0xFFFF,
                length=cbank >> 16, reads=reads, highest=max(written))


def facts(nouveau, evidence, say=False):
    fields, values = nvidia(nouveau, "00_06")
    owner = {}
    for name, f in fields.items():
        need(f[0] // 32 == (f[0] + f[1] - 1) // 32, f"{name} stays inside one word")
        for b in bits(f):
            need(b not in owner, f"{name} overlaps {owner.get(b)}")
            owner[b] = name
    unnamed = [b for b in range(2048) if b not in owner]
    free = {b for b, n in owner.items() if spare(n)} | set(unnamed)
    other, plain = envytools(nouveau)
    narrow = []
    for key, names in SAME.items():
        low = min(fields[n][0] for n in names.split("+"))
        width = sum(fields[n][1] for n in names.split("+"))
        need(other[key][0] == low and other[key][1] <= width, f"{key} at {other[key]} against {names} at {(low, width)}")
        if other[key][1] < width:
            narrow.append(f"{names.lower()} {width} against {other[key][1]}")
    for size, code in (("16K_SHARED_48K_L1", "16KB"), ("32K_SHARED_32K_L1", "32KB"), ("48K_SHARED_16K_L1", "48KB")):
        need(plain[f"NVE4_COMPUTE_LAUNCH_DESC_20_CACHE_SPLIT_{size}"] >> 29 ==
             values[f"L1_CONFIGURATION_DIRECTLY_ADDRESSABLE_MEMORY_SIZE_{code}"], f"L1 setting {code}")
    need(plain["NVE4_COMPUTE_LAUNCH_DESC__SIZE"] == 256, "descriptor size")
    need((plain["NVE4_COMPUTE_CLASS"], plain["NVF0_COMPUTE_CLASS"]) == (0xA0C0, 0xA1C0), "class numbers")
    kernels = [kernel(evidence, k) for k in KERNELS]
    need(all(k == kernels[0] for k in kernels), "the four kernels need the same resources")
    k = kernels[0]
    need(k["highest"] + 1 == k["reg"], "register count is one more than the highest register")
    need({b for b, _ in k["reads"]} == {0}, "only bank 0 is read")
    need(max(o for _, o in k["reads"]) + 4 == k["bank"] == k["start"] + k["length"], "the bank ends with the last argument")
    if say:
        used = [n for n in fields if not spare(n)]
        print(f"NVIDIA 00_06: {len(fields)} fields, {len(used)} with a meaning, none crosses a word, none overlaps")
        print(f"bits nobody may set: {len(free)}, of which {len(unnamed)} have no name at all: {unnamed}")
        print(f"envytools: {len(SAME)} fields, same first bit as NVIDIA's in every case")
        print(f"  narrower there: {'; '.join(n for n in narrow if '(' not in n)}")
        for v in ("01_06", "01_07"):
            later, _ = nvidia(nouveau, v)
            moved = [n for n in used if later.get(n) != fields[n]]
            print(f"NVIDIA {v}: {len(used) - len(moved)} of {len(used)} meaningful 00_06 fields at the same bits, moved or gone: {moved}")
        print(f"kernels: {k}")
    return fields, values, free, k, plain


# ---- expected bytes

def pack(fields, chosen):
    """Refuses what Mesa's macros would cut off."""
    whole = 0
    for name, value in chosen.items():
        low, width = fields[name]
        need(0 <= value < 1 << width, f"{name} = {value:#x} fits {width} bits")
        whole |= value << low
    return whole


def words(whole):
    return [whole >> 32 * i & 0xFFFFFFFF for i in range(64)]


def common(v):
    """What Mesa always writes for this generation. V is the header's own table of named values."""
    out = {f"INVALIDATE_{c}_CACHE": v[f"INVALIDATE_{c}_CACHE_TRUE"] for c in
           ("TEXTURE_HEADER", "TEXTURE_SAMPLER", "TEXTURE_DATA", "SHADER_DATA", "SHADER_CONSTANT")}
    return out | {"RELEASE_MEMBAR_TYPE": v["RELEASE_MEMBAR_TYPE_FE_SYSMEMBAR"], "CWD_MEMBAR_TYPE": v["CWD_MEMBAR_TYPE_L1_SYSMEMBAR"],
                  "API_VISIBLE_CALL_LIMIT": v["API_VISIBLE_CALL_LIMIT_NO_CHECK"], "SASS_VERSION": 0x30,
                  "SHADER_LOCAL_MEMORY_CRS_SIZE": 0x800}


# Rows of the table that have to be marked as taken over from Mesa: all of `common`, and four it leaves at zero or picks itself.
ASSUMED = {"INVALIDATE_INSTRUCTION_CACHE", "QMD_VERSION", "QMD_MAJOR_VERSION", "L1_CONFIGURATION"}


def bank(slot, at, size):
    return {f"CONSTANT_BUFFER_ADDR_LOWER({slot})": at & 0xFFFFFFFF, f"CONSTANT_BUFFER_ADDR_UPPER({slot})": at >> 32,
            f"CONSTANT_BUFFER_SIZE({slot})": size, f"CONSTANT_BUFFER_VALID({slot})": 1}


def shape(offset, grid, block, registers, shared, local, barriers, values):
    room = 48 if shared > 32 << 10 else 32 if shared > 16 << 10 else 16
    return common(values) | {
        "PROGRAM_OFFSET": offset, "CTA_RASTER_WIDTH": grid[0], "CTA_RASTER_HEIGHT": grid[1], "CTA_RASTER_DEPTH": grid[2],
        **{f"CTA_THREAD_DIMENSION{i}": block[i] for i in range(3)}, "REGISTER_COUNT": registers, "BARRIER_COUNT": barriers,
        "SHARED_MEMORY_SIZE": -(-shared // 256) * 256, "SHADER_LOCAL_MEMORY_LOW_SIZE": -(-local // 16) * 16,
        "L1_CONFIGURATION": values[f"L1_CONFIGURATION_DIRECTLY_ADDRESSABLE_MEMORY_SIZE_{room}KB"]}


def answer(request, fields, values, plain):
    kind, *a = request.split()
    a = [int(x, 16) for x in a]
    if kind == "mesa":
        s = shape(a[0], a[1:4], a[4:7], a[7], a[8], a[9], a[10], values)
        return words(pack(fields, s | bank(0, a[11] + 0x50000, 1 << 16) | bank(7, a[11] + 0xB0000, 1 << 11)))
    if kind == "named":
        return words(pack(fields, shape(a[0], (1, 1, 1), (a[1], 1, 1), a[2], 0, 0, 0, values) | bank(0, a[3], a[4])))
    if kind == "bank":
        return words(pack(fields, bank(*a)))
    if kind == "launch":
        out = []
        for name, data in (("NVE4_COMPUTE_LAUNCH_DESC_ADDRESS", a[0] >> 8), ("NVE4_COMPUTE_LAUNCH", 3), ("NV50_GRAPH_SERIALIZE", 0)):
            out += [1 << 29 | 1 << 16 | 1 << 13 | plain[name] >> 2, data]
        return out


def requests():
    r = random.Random(20261224)
    pick = lambda *xs: r.choice(xs)
    for _ in range(48):
        grid = [r.randint(1, 2**pick(1, 31, 32) - 1), r.randint(1, 2**pick(1, 16) - 1), r.randint(1, 2**pick(1, 16) - 1)]
        block = [r.randint(1, 2**pick(3, 16) - 1) for _ in range(3)]
        shared = pick(0, 1, 256, 257, 16384, 16385, 32768, 32769, 49152, r.randint(0, 49152))
        local = pick(0, 0, 1, 16, 17, r.randint(0, 0xFFFFF0))
        uniform = pick(0, 0xFFF40000, 0xFFFB0000, 2**40 - 13 * 65536, r.randint(0, 2**32 - 13) << 8)
        yield "mesa", [r.randint(0, 2**25 - 1) << 7, *grid, *block, r.randint(4, 255), shared, local, r.randint(0, 31), uniform]
    for lanes in [1, 2, 33, 256, 257, 512, 1023, 1024] + [r.randint(1, 1024) for _ in range(24)]:
        yield "named", [r.randint(0, 2**25 - 1) << 7, lanes, 9, r.randint(2**24, 2**32 - 2) << 8, 512]
    for at in [2**32, 2**40 - 256, DESCRIPTOR] + [r.randint(2**24, 2**32 - 1) << 8 for _ in range(9)]:
        yield "launch", [at]
    for wide in ([0x80, 65536 + 33, 9, BANK, 512], [0x80, 33, 256 + 9, BANK, 512], [0x80, 33, 9, 2**40 + BANK, 512], [0x80, 33, 9, BANK, 2**17 + 512]):
        yield "named", wide
    yield "launch", [2**40 + DESCRIPTOR]
    for at in (0x5000000000, 0x5000000001, 0x50000000FF):
        yield "place", [at]


def arguments(lanes, k, scale=0.5, q=Q, x=X, out=OUT):
    """The constant bank, from the offsets in NVIDIA's listing."""
    b = bytearray(512)
    for i, raw in enumerate((struct.pack("<Q", q), struct.pack("<f", scale), struct.pack("<Q", x), struct.pack("<Q", out))):
        at, size = k["params"][i]
        need(size == len(raw), "argument size")
        b[k["start"] + at:k["start"] + at + size] = raw
    return bytes(b)


def vectors(nouveau, evidence, asked, answered, out):
    fields, values, free, k, plain = facts(nouveau, evidence)
    asked, answered = asked.read_text().splitlines(), answered.read_text().splitlines()
    need(len(asked) == len(answered), "one answer per request")
    same, cut, text = 0, [], ["namespace dispatch", "", "// Made by reference/layout.py from the answers of Mesa's own code. Do not edit.", ""]
    count = {}
    for q, a in zip(asked, answered):
        kind, *n = q.split()
        n = [int(x, 16) for x in n]
        if kind == "place":
            at, skipped, zeros = a.split()
            need((int(at, 16), int(skipped), int(zeros)) == (-(-n[0] // 256) * 256, -n[0] % 256, 256), "Mesa rounds the address up and clears 256 bytes")
            continue
        got = [int(x, 16) for x in a.split()]
        if (kind == "named" and (n[1] > 65535 or n[2] > 255 or n[3] >> 40 or n[4] >> 17)) or (kind == "launch" and n[0] >> 40):
            small = [n[0], n[1] & 0xFFFF, n[2] & 0xFF, n[3] & 2**40 - 1, n[4] & 2**17 - 1] if kind == "named" else [n[0] & 2**40 - 1]
            need(got == answer(f"{kind} " + " ".join(f"{x:x}" for x in small), fields, values, plain), "Mesa's macros drop the high bits")
            cut.append(q)
            continue
        need(got == answer(q, fields, values, plain), f"both references agree on {q}")
        need(kind == "launch" or not any(got[b // 32] >> b % 32 & 1 for b in free), "no free bit set")
        same += 1
        i = count[kind] = count.get(kind, -1) + 1
        text.append(f'test "vector {kind} {i}" {{ assert_{kind}([{", ".join(map(str, n))}], [{", ".join(map(str, got))}])? }}')
    free_words = [sum(1 << b - 32 * w for b in free if b // 32 == w) for w in range(64)]
    text += ["", "/// Reserved, spare and unnamed bits of each word.", f"const FREE: [u32; 64] = [{', '.join(map(str, free_words))}]", ""]
    out.write_text("\n".join(text) + "\n")
    print(f"{same} answers of Mesa's code equal the header reading: {', '.join(f'{n + 1} {kind}' for kind, n in count.items())}")
    print(f"{len(cut)} requests too wide for a field: Mesa's macros silently answer for a different, smaller number")
    # What our choice changes against Mesa's, for one launch of our kernel.
    ours = pack(fields, shape(0x80, (1, 1, 1), (257, 1, 1), 9, 0, 0, 0, values) | bank(0, BANK, 512))
    base = BANK - 0x50000
    mesa = pack(fields, shape(0x80, (1, 1, 1), (257, 1, 1), 9, 0, 0, 0, values) | bank(0, BANK, 1 << 16) | bank(7, base + 0xB0000, 1 << 11))
    differ = sorted({n for n, f in fields.items() for b in bits(f) if (ours ^ mesa) >> b & 1})
    print(f"our descriptor differs from Mesa's only in {differ}")
    need(differ == sorted(["CONSTANT_BUFFER_SIZE(0)", "CONSTANT_BUFFER_VALID(7)", "CONSTANT_BUFFER_ADDR_LOWER(7)", "CONSTANT_BUFFER_ADDR_UPPER(7)", "CONSTANT_BUFFER_SIZE(7)"]), "difference")


# ---- launches Mesa's tables allow, and some that go one step too far
#
# This reference checks what can be encoded and what Mesa's tables say.
# The launcher separately checks the full code and bank ranges, a lower
# address bound, barrier counts and rounded register allocation.

def limits(nouveau):
    """What Mesa says this generation can do, read from its text. It has no limit for barriers."""
    screen = (nouveau / "nvc0/nvc0_screen.c").read_text()
    target = (nouveau.parents[2] / "nouveau/codegen/nv50_ir_target_nvc0.cpp").read_text()
    program = (nouveau / "nvc0/nvc0_program.c").read_text()

    def cap(name, which):
        body = re.search(rf"case PIPE_COMPUTE_CAP_{name}:(.*?)case PIPE_", screen, re.S)[1]
        parts = [n.partition("<<") for n in re.findall(r"\{ ([\w <,]+) \}", body)[which].split(",")]
        return [int(n.strip(), 0) << int(power or 0) for n, _, power in parts]

    warp, power = re.search(r"size = \(lpos \+ lneg\) \* (\d+) \+ cstack;\s+if \(size >= \(1 << (\d+)\)\)", screen).groups()
    return dict(grid=cap("MAX_GRID_SIZE", 0), block=cap("MAX_BLOCK_SIZE", 0), threads=cap("MAX_THREADS_PER_BLOCK", 0)[0],
                 shared=cap("MAX_LOCAL_SIZE", -1)[0], private=cap("MAX_PRIVATE_SIZE", 0)[0], warp=int(warp), stack=1 << int(power),
                 fewest=int(re.search(r"num_gprs = MAX2\((\d+), ", program)[1]),
                 most=int(re.search(r"gprs = \(chipset >= NVISA_GK20A_CHIPSET\) \? (\d+)", target)[1]),
                 file=int(re.search(r"smregs = \(chipset >= NVISA_GK104_CHIPSET\) \? (\d+)", target)[1]))


def allowed(a, m, call_stack=0x800):
    """Check representability and Mesa's preparation rules before applying local launch policy."""
    if len(a) != 12 or any(type(n) is not int or n < 0 for n in (*a, call_stack)):
        return False
    offset, grid, block, (registers, shared, local, barriers, uniform) = a[0], a[1:4], a[4:7], a[7:]
    threads, local = math.prod(block), -(-local // 16) * 16
    return all((
        offset < 2**32, offset % 128 == 0, barriers < 2**5,
        all(1 <= n <= most for n, most in zip(grid, m["grid"])), all(1 <= n <= most for n, most in zip(block, m["block"])),
        threads <= m["threads"], m["fewest"] <= registers <= m["most"], registers * threads <= m["file"], shared <= m["shared"],
        local <= m["private"], local * m["warp"] + call_stack < m["stack"],
        all(at % 256 == 0 and 0 <= at < 2**40 for at in (uniform + 0x50000, uniform + 0xB0000))))


# Offset, grid, block, registers, shared, local, barriers, and the buffer with both constant banks.
PLAIN = [0x80, 1, 1, 1, 257, 1, 1, 9, 0, 0, 0, 0x3456700000]


def but(**changes):
    where = dict(offset=0, gx=1, gy=2, gz=3, bx=4, by=5, bz=6, registers=7, shared=8, local=9, barriers=10, uniform=11)
    a = list(PLAIN)
    for name, value in changes.items():
        a[where[name]] = value
    return a


def edges(m):
    """Mesa can represent both sides of our barrier, code padding and bank end limits."""
    yield but(), True
    last_local = (m["stack"] - 0x800 - 1) // m["warp"] // 16 * 16
    for name, most, step in (("gx", m["grid"][0], 1), ("gy", m["grid"][1], 1), ("gz", m["grid"][2], 1), ("shared", m["shared"], 1), ("local", last_local, 1),
                             ("barriers", 16, 1), ("offset", 2**32 - 512, 128), ("uniform", 2**40 - 0xB0000 - 0x800, 256)):
        yield but(**{name: most}), True
        yield but(**{name: most + step}), name in ("barriers", "offset", "uniform")
    for shared in (1, 256, 257, 16384, 16385, 32768, 32769):
        yield but(shared=shared), True
    yield but(uniform=2**32 - 0x50000), True
    yield but(uniform=2**32 - 0x50100), True
    for block in ([m["block"][0], 1, 1], [1, m["block"][1], 1], [m["threads"] // m["block"][2], 1, m["block"][2]], [32, 32, 1], [8, 8, 8]):
        yield but(bx=block[0], by=block[1], bz=block[2]), True
        yield but(bx=block[0] + m["threads"], by=block[1], bz=block[2]), False
        yield but(bx=block[0], by=block[1], bz=block[2], registers=m["file"] // m["threads"]), True
    yield but(bx=1, by=1, bz=m["block"][2] + 1), False
    yield but(bx=1, by=m["block"][1] + 1, bz=1), False
    yield but(bx=m["threads"], registers=m["file"] // m["threads"] + 1), False
    yield but(bx=m["file"] // m["most"], registers=m["most"]), True
    yield but(bx=m["file"] // m["most"] + 1, registers=m["most"]), False
    yield but(registers=m["fewest"]), True
    yield but(registers=m["fewest"] - 1), False
    for name in ("gx", "gy", "gz", "bx", "by", "bz"):
        yield but(**{name: 0}), False
    yield but(offset=0x40), False
    yield but(offset=2**32 - 128), True


def sensible(m):
    """Random launches, about half of them within the limits."""
    r = random.Random(20261225)
    for _ in range(96):
        a = [r.randint(0, 2**25 - 4) << 7, r.randint(1, 2**r.choice((1, 10, 31)) - 1), r.randint(1, 2**r.choice((1, 16)) - 1), r.randint(1, 2**r.choice((1, 16)) - 1),
             *r.choice(([r.randint(1, 1024), 1, 1], [r.randint(1, 32), r.randint(1, 32), 1], [r.randint(1, 16), r.randint(1, 8), r.randint(1, 10)])),
             r.choice((9, r.randint(4, 63), r.randint(4, 255))), r.choice((0, 0, r.randint(1, 49152))), r.choice((0, 0, r.randint(1, 0x7FB0), r.randint(1, 0x10000))),
             r.choice((0, 1, r.randint(0, 20))), r.randint(2**24, 2**32 - 4096) << 8]
        yield a, allowed(a, m)


def images():
    """Five launches of each of our four images. Every address is made up. The code, bank and buffers of a case never touch."""
    r = random.Random(20261226)
    page = lambda low, high: r.randint(low >> 12, high >> 12) << 12
    for index, name in enumerate(KERNELS):
        # The way a driver might lay it out: one segment with all four images, whole pages, bank and descriptor side by side.
        yield dict(name=name, lanes=1024, scale=0x3C000000, q=0x2000000000, x=0x2000001000, out=0x2000002000, code=0x2000020000, room=0x20000,
                   entry=0x100 * index, bank=0x2000010000, descriptor=0x2000010200)
        # As low as it goes, one lane, a denormal scale. The code has to start on a multiple of 0x20000.
        yield dict(name=name, lanes=1, scale=1, q=0x100000301, x=0x100000304, out=0x100000308, code=0x100020000, room=448, entry=0,
                   bank=0x100000000, descriptor=0x100000200)
        # As high as it goes, with the last entry the field can hold, and the largest finite scale.
        yield dict(name=name, lanes=1024, scale=0x7F7FFFFF, q=0x4000000FFF, x=0x4000002004, out=0x40FFFFF800, code=0x5000000000, room=2**32,
                   entry=2**32 - 512, bank=2**40 - 768, descriptor=2**40 - 256)
        # Ranges that touch without a gap, and a scale of minus zero.
        yield dict(name=name, lanes=256, scale=0x80000000, q=0x7000000000, x=0x7000000100, out=0x7000000500, code=0x7000020000, room=0x20000,
                   entry=0x1FE00 - 0x80 * index, bank=0x7000000900, descriptor=0x7000000B00)
        yield dict(name=name, lanes=r.randint(2, 1023), scale=r.randint(0, 1) << 31 | r.randint(1, 254) << 23 | r.randint(0, 2**23 - 1),
                   q=page(0x1000000000, 0x1FFFFFF000) + r.randint(0, 4095), x=page(0x2000000000, 0x2FFFFFF000) + 4 * r.randint(0, 1023),
                   out=page(0x3000000000, 0x3FFFFFF000) + 4 * r.randint(0, 1023), code=r.randint(0x200000, 0x27FFFF) << 17, room=0x100000,
                   entry=r.randint(0, 0x1FF0) << 7, bank=r.randint(0x60000000, 0x6FFFFFFF) << 8, descriptor=r.randint(0x70000000, 0x7FFFFFFF) << 8)


def more(nouveau, evidence):
    m = limits(nouveau)
    k = kernel(evidence, KERNELS[0])
    for c in images():
        yield "named", [c["entry"], c["lanes"], k["reg"], c["bank"], 512]
        yield "launch", [c["descriptor"]]
    for a, fine in [*edges(m), *sensible(m)]:
        if fine:
            yield "mesa", a
    for slot in range(8):
        yield "bank", [slot, 0x9000000000 + 0x1234500 * slot, 256 * (slot + 1)]
        yield "bank", [slot, 2**40 - (1 << 16), 1 << 16]


def launches(nouveau, evidence, asked, answered, out):
    fields, values, free, k, plain = facts(nouveau, evidence)
    m = limits(nouveau)
    pairs = list(zip(asked.read_text().splitlines(), answered.read_text().splitlines(), strict=True))
    need([q for q, _ in pairs] == [" ".join([kind, *(f"{n:x}" for n in a)]) for kind, a in more(nouveau, evidence)], "the answers belong to these requests")
    text = ["namespace dispatch", "", "// Made by reference/layout.py from Mesa's code, Mesa's tables and NVIDIA's listings. Do not edit.", ""]
    numbers = lambda xs: "[" + ", ".join(map(str, xs)) + "]"
    said = iter(pairs)

    def answer_to(kind):
        q, a = next(said)
        need(q.split()[0] == kind, "order")
        got = [int(x, 16) for x in a.split()]
        need(got == answer(q, fields, values, plain), f"both references agree on {q}")
        need(kind == "launch" or not any(got[b // 32] >> b % 32 & 1 for b in free), "no free bit set")
        return [int(x, 16) for x in q.split()[1:]], got

    count = {}
    for c in images():
        spans = sorted([(c["q"], c["lanes"]), (c["x"], 4 * c["lanes"]), (c["out"], 4 * c["lanes"]), (c["code"], c["room"]), (c["bank"], 512), (c["descriptor"], 256)])
        need(all(a + n <= b for (a, n), (b, _) in zip(spans, spans[1:])) and spans[0][0] >= 2**32 and sum(spans[-1]) <= 2**40, "the ranges of a case are apart")
        need(c["entry"] % 128 == 0 and c["entry"] + k["code"] + 256 <= c["room"], "the code fits its segment")
        _, words_ = answer_to("named")
        _, sent = answer_to("launch")
        mine = kernel(evidence, c["name"])
        need(mine["reg"] == k["reg"] and mine["smem"] == mine["lmem"] == mine["bar"] == 0, "resources")
        area = arguments(c["lanes"], mine, struct.unpack("<f", struct.pack("<I", c["scale"]))[0], c["q"], c["x"], c["out"])
        need(not any(area[:mine["start"]]) and not any(area[mine["bank"]:]), "only the arguments are set")
        loaded = struct.unpack("<8I", area[mine["start"]:mine["bank"]])
        i = count[c["name"]] = count.get(c["name"], -1) + 1
        order = [c[n] for n in ("lanes", "scale", "q", "x", "out", "code", "room", "entry", "bank", "descriptor")]
        text.append(f'test "image {c["name"]} {i}" {{ assert_image({numbers(order)}, {numbers(words_)}, {numbers(loaded)}, {numbers(sent)})? }}')
    judged = [*edges(m), *sensible(m)]
    need(all(allowed(a, m) == fine for a, fine in judged), "the edges are where the tables say")
    for n, (a, fine) in enumerate(x for x in judged if x[1]):
        q, words_ = answer_to("mesa")
        need(q == a, "order")
        text.append(f'test "mesa launch {n}" {{ assert_mesa({numbers(a)}, {numbers(words_)})? }}')
    for n in range(16):
        q, words_ = answer_to("bank")
        text.append(f'test "bank slot {q[0]} {n % 2}" {{ assert_bank({numbers(q)}, {numbers(words_)})? }}')
    need(next(said, None) is None, "nothing left over")
    old = [(a, allowed(a, m)) for kind, a in requests() if kind == "mesa"]
    every = old + judged
    text += ["", "/// Requests of `as_mesa`. First the 48 vectors, then the launches above, between others that Mesa's tables refuse.",
             f"const ASKED: [[u64; 12]; {len(every)}] = [{', '.join(numbers(a) for a, _ in every)}]", "",
             "/// Which of them Mesa's tables allow. Says nothing about the rules of our own.", f"const ALLOWED: [bool; {len(every)}] = [{', '.join(str(f).lower() for _, f in every)}]", ""]
    out.write_text("\n".join(text))
    print(f"limits from Mesa's text: {m}")
    print(f"{sum(count.values()) + len(count)} launches of our {len(count)} images, {sum(f for _, f in judged)} of Mesa's own shape, 16 single banks: both references agree")
    print(f"launches the tables allow: {sum(f for _, f in old)} of the 48 vectors, {sum(f for _, f in judged)} of {len(judged)} others")


def emitted(nouveau, evidence, made):
    fields, values, free, k, plain = facts(nouveau, evidence)
    checked = 0
    for index, name in enumerate(KERNELS):
        for lanes in LANES:
            offset = 0x80 + 0x100 * index
            chosen = shape(offset, (1, 1, 1), (lanes, 1, 1), k["reg"], k["smem"], k["lmem"], k["bar"], values) | bank(0, BANK, 512)
            whole = pack(fields, chosen)
            stem = made / f"{name}-{lanes}"
            need(stem.with_suffix(".descriptor").read_bytes() == struct.pack("<64I", *words(whole)), f"{stem} descriptor")
            need(stem.with_suffix(".bank").read_bytes() == arguments(lanes, k), f"{stem} bank")
            launch = answer(f"launch {DESCRIPTOR:x}", fields, values, plain)
            need(stem.with_suffix(".methods").read_bytes() == struct.pack("<6I", *launch), f"{stem} methods")
            table, covered = 0, set()
            head, *rows = stem.with_suffix(".fields").read_text().splitlines()
            need(head == "bits\tfield\tvalue\tvalue_from", "table head")
            for row in rows:
                where, field, value, origin = row.split("\t")
                high, low = map(int, where.split(":"))
                need(fields[field.upper()] == (low, high - low + 1), f"{field} at {where}")
                need(not covered & set(range(low, high + 1)) and not free & set(range(low, high + 1)), f"{field} covers new, usable bits")
                need(origin in ("image", "request", "mesa"), f"{field} says where its value comes from")
                need((origin == "mesa") == (field.upper() in ASSUMED | set(common(values))), f"{field} is marked {origin}")
                covered |= set(range(low, high + 1))
                table |= int(value, 16) << low
            listed = sorted(row.split("\t")[1].upper() for row in rows)
            need(listed == sorted(set(chosen) | ASSUMED | {"SHADER_LOCAL_MEMORY_HIGH_SIZE"}), f"{stem}: the table names every field once, zeros too")
            need(table == whole, f"{stem}: the table adds up to the descriptor")
            checked += 4
    need(len(list(made.iterdir())) == checked, "no other files")
    print(f"{checked} emitted files equal the header reading, {len(rows)} fields per table")


if __name__ == "__main__":
    what, *paths = sys.argv[1:]
    paths = [Path(p) for p in paths]
    if what in ("requests", "more"):
        for kind, numbers in requests() if what == "requests" else more(*paths):
            print(kind, *(f"{n:x}" for n in numbers))
    elif what == "facts":
        facts(*paths, say=True)
    else:
        {"vectors": vectors, "launches": launches, "emitted": emitted}[what](*paths)
