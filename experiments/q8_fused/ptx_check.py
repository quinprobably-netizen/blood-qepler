"""Check the two printed sm_37 PTX loop layouts, independently of the Blood IR.

This recognizes a restricted straight-line language with one back edge and one
barrier. A new instruction, layout or relocation requires an explicit decision.
No PTX is executed. The address interpreter enumerates threads and tracks the
ordered byte origins of each operand of every loop FMA.
"""
from dataclasses import dataclass
import re

SIZES = {2: (2048, 2048), 8: (260, 8192)}
BASES = (0x1fffffff0, 0x4fffffff0, 0x6fffffff0)
MASK64 = (1 << 64) - 1
MASK32 = (1 << 32) - 1
ADDR = re.compile(r"\[(%d[0-9]+)(?:\+([1-9][0-9]{0,8}))?\]")
ARGUMENTS = ("weights", "activations", "output")


def need(valid, message):
    if not valid:
        raise ValueError(message)


@dataclass(frozen=True)
class Plan:
    m: int
    k: int
    width: int
    trips: int
    products: tuple  # byte offsets (scale, signed weight, activation) relative to one iteration
    weight_loads: int
    activation_loads: int
    wptr: str
    xptr: str
    prefix: tuple
    publish: tuple
    reduce: tuple


@dataclass(frozen=True)
class Block:
    inputs: tuple  # pairs of byte offsets, by shared-memory slot
    stores: dict   # output element number -> ordered contributing slots


def address(text):
    m = ADDR.fullmatch(text)
    need(m, "invalid address: "+text)
    return m[1], int(m[2] or 0)


def parse(text, panels):
    need(type(panels) is int and panels in SIZES, "shape")
    need(type(text) is str and len(text) <= 65536 and text.isascii() and
         not re.search(r"[^\t\n -~]", text), "invalid text")
    rows = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("//")]
    name = f"q8_fused{panels}"
    header = [".version 7.4", ".target sm_37", ".address_size 64", f".visible .entry {name}("]
    for i, arg in enumerate(ARGUMENTS):
        header.append(f".param .u64 .ptr .global .align 16 {name}_{arg}" + ("," if i != 2 else ""))
    header.extend([")", f".reqntid {32*panels}, 1, 1", "{", f".shared .align 4 .b8 slots[{128*panels}];"])
    need(len(rows) > len(header)+12 and rows[:len(header)] == header, "entry, parameter or shape declaration")
    regs = set()
    for typ, group in zip(("pred", "b16", "b32", "b64", "f32"), "phrdf"):
        decl = rows[len(header)]
        match = re.fullmatch(fr"\.reg \.{typ} %{group}<([1-9][0-9]{{0,2}})>;", decl)
        need(match, "register declaration: "+decl)
        regs.update(f"%{group}{j}" for j in range(int(match[1])))
        header.append(decl)
    need(rows[-3:] == ["done:", "ret;", "}"], "exit")
    body = rows[len(header):-3]
    for label in ("groups:", '.pragma "nounroll";', "bar.sync 0;"):
        need(body.count(label) == 1, "expected one "+label)
    start, barrier = body.index("groups:"), body.index("bar.sync 0;")
    need(body[start+1:start+2] == ['.pragma "nounroll";'] and 3 <= start < barrier-6, "loop")
    return body, start, barrier, regs


def instruction(line, registers):
    need(line.endswith(";") and line.count(";") == 1, "statement: "+line)
    operation, sep, args = line[:-1].partition(" ")
    need(sep and args, "operands: "+line)
    if operation.startswith("@"):
        need(args in ("bra groups", "bra done"), "unexpected jump")
        operation, args = args, operation[1:]
    elif operation == "ld.global.v4.f32":
        vec = re.fullmatch(r"\{(%f[0-9]+(?:, %f[0-9]+){3})\}, (\[.*\])", args)
        need(vec, "invalid vector")
        args = vec[1]+", "+vec[2]
    for register in re.findall(r"%[A-Za-z]+\d+", args):
        need(register in registers, "undeclared register "+register)
    return operation, tuple(args.split(", "))


def number(token):
    need(re.fullmatch(r"0|[1-9][0-9]{0,8}", token), "expected a decimal immediate: "+token)
    return int(token)


def typed(args, types):
    need(len(args) == len(types), "operand count")
    for token, typ in zip(args, types):
        if typ in "dhrfp":
            need(re.fullmatch(fr"%{typ}[0-9]+", token), "operand type: "+token)
        elif typ == "i":
            number(token)
        elif typ == "a":
            address(token)


def dot(instructions, acc, wptr, xptr, steps, live):
    """Follow each read back to its byte in memory. Substrings represent little-endian data."""
    origins = {}
    packed, floats, terms = [], [], []
    width = 1088 // steps // 17
    need(width in (2, 4) and steps in (16, 32), "group size")

    def pick(reg, kind):
        item = origins.get(reg)
        need(item and item[0] == kind, f"{reg} is not a {kind}")
        return item[1]

    for op, args in instructions:
        dst = args[0]
        need(dst not in live or (dst == acc and op == "fma.rn.f32"), "clobbered live register")
        if op in ("ld.global.u16", "ld.global.u32"):
            typed(args, "ha" if op.endswith("16") else "ra")
            base, off = address(args[1])
            need(base == wptr and op == f"ld.global.u{width*8}" and off % width == 0, "packed read")
            origins[dst] = ("raw", tuple(range(off,off+width)))
            packed.append(off)
        elif op == "ld.global.v4.f32":
            typed(args, "ffffa")
            base, off = address(args[-1])
            need(base == xptr and off % 16 == 0 and len(set(args[:4])) == 4, "activation read")
            floats.append(off)
            for j, reg in enumerate(args[:4]):
                need(reg not in live, "activation read clobbers accumulator")
                origins[reg] = ("x", off + 4*j)
        elif op == "shr.u32":
            typed(args, "rri")
            need(number(args[2]) == 16, "high half")
            origins[dst] = ("raw", pick(args[1], "raw")[2:])
        elif op == "cvt.u16.u32":
            typed(args, "hr")
            origins[dst] = ("raw", pick(args[1], "raw")[:2])
        elif op == "cvt.f32.f16":
            typed(args, "fh")
            pair = pick(args[1], "raw")
            need(len(pair) == 2 and pair[1] == pair[0]+1, "invalid binary16")
            origins[dst] = ("scale", pair[0])
        elif op in ("cvt.s16.s8", "shr.s16", "bfe.s32"):
            typed(args, {"cvt.s16.s8":"hh", "shr.s16":"hhi", "bfe.s32":"rrii"}[op])
            data = pick(args[1], "raw")
            bit = number(args[2]) if len(args) >= 3 else 0
            need(bit in (0,8,16,24) and bit//8 < len(data), "byte shift")
            if op == "shr.s16":
                need(bit == 8 and len(data) == 2, "signed high byte")
            if op == "bfe.s32":
                need(number(args[3]) == 8 and len(data) == 4, "signed bit field")
            origins[dst] = ("signed", data[bit//8])
        elif op in ("cvt.rn.f32.s16", "cvt.rn.f32.s32"):
            typed(args, "fh" if op.endswith("16") else "fr")
            origins[dst] = ("q", pick(args[1], "signed"))
        elif op == "mul.rn.f32":
            typed(args, "fff")
            origins[dst] = ("w", (pick(args[1], "scale"), pick(args[2], "q")))
        elif op == "fma.rn.f32":
            typed(args, "ffff")
            need(dst == args[-1] == acc, "unfused or wrong accumulator")
            terms.append((*pick(args[1], "w"), pick(args[2], "x")))
        else:
            raise ValueError("unsupported dot operation: "+op)
    need(sorted(packed) == list(range(0,1088//steps,width)), "missing or duplicate packed read")
    need(sorted(floats) == list(range(0,4096//steps,16)), "missing or duplicate vector read")
    expected = [(34*(j//32), 34*(j//32)+2+j%32, j*4) for j in range(1024//steps)]
    need(terms == expected, "incorrect scale, weight, activation or FMA order")
    return tuple(terms), width, steps*len(packed), steps*len(floats)


# Operand letters denote the register file, a decimal immediate, an address or a symbol.
ADDR_OPS = {"shr.u32":"rri", "and.b32":"rri", "mad.lo.u32":"rrir", "min.u32":"rri",
            "ld.param.u64":"d_", "mul.lo.u32":"rri", "cvt.u64.u32":"dr", "add.u64":"ddd"}
POST = {"setp.ge.u32":"pri", "bra done":"p", "ld.shared.f32":"fa",
        "add.rn.f32":"fff", "st.global.f32":"af"}


def controls(instructions, extra, panels, bound):
    code = []
    allowed = ADDR_OPS | extra
    for op, args in instructions:
        need(op in allowed, "operation outside its region: "+op)
        typed(args, allowed[op])
        args = list(args)
        for i, typ in enumerate(allowed[op]):
            if typ == "i":
                args[i] = number(args[i])
            if typ == "a":
                args[i] = address(args[i])
            if typ == "_" and op == "ld.param.u64":
                names = [f"[q8_fused{panels}_{n}]" for n in ARGUMENTS]
                need(args[i] in names, "parameter")
                args[i] = names.index(args[i])
            if typ == "_" and op == "mov.u32":
                need(args[i] in ("%tid.x", "%ctaid.x"), "special register")
            if typ == "_" and op == "mov.u64":
                need(args[i] == "slots", "shared symbol")
        if op not in ("bra done", "st.global.f32", "st.shared.f32"):
            need(args[0] not in bound or (op == "add.rn.f32" and args[0] == args[1]), "register redefinition")
            bound.add(args[0])
        code.append((op,*args))
    return tuple(code)


def decode(text, panels):
    lines, start, barrier, regs = parse(text, panels)
    pre = [instruction(line, regs) for line in lines[:start]]
    middle = [instruction(line, regs) for line in lines[start+2:barrier]]
    post = [instruction(line, regs) for line in lines[barrier+1:]]
    need(len(middle) > 8 and len(post) >= 5 and len(pre) > 2, "missing section")
    zero, reset = pre[-2:]
    need(zero[0] == "mov.f32" and reset[0] == "mov.u32", "accumulator initializers")
    typed(zero[1], "f_")
    typed(reset[1], "ri")
    acc, count = zero[1][0], reset[1][0]
    need(zero[1][1] == "0f00000000" and reset[1][1] == "0", "nonzero initializer")
    live = {acc, count}
    prefix = controls(pre[:-2], {"mov.u32":"r_"}, panels, live)
    stops = [i for i,row in enumerate(middle) if row[0] == "bra groups"]
    need(len(stops) == 1 and 5 <= stops[0] < len(middle)-1, "back edge")
    j = stops[0]
    loop = middle[j-4:j+1]
    need([op for op,args in loop] == ["add.u64","add.u64","add.u32","setp.lt.u32","bra groups"], "loop control")
    for (_, args), signature in zip(loop, ("ddi","ddi","rri","pri","p")):
        typed(args,signature)
    w, x, inc, test, flag = [args for _,args in loop]
    trips = number(test[2])
    need(trips in (16,32) and inc == (count,count,"1") and test[:2] == (flag[0],count), "trip count")
    need(w[0] == w[1] and x[0] == x[1] and w[0] != x[0] and {w[0],x[0]} <= live
         and number(w[2])*trips == 1088 and number(x[2])*trips == 4096, "panel increment")
    terms, width, wloads, xloads = dot(middle[:j-4], acc, w[0], x[0], trips, live)
    # Keep loop-carried pointers and counter out of all computation after the last iteration.
    for op, args in [*middle[j+1:], *post]:
        need(not ({w[0], x[0], count, flag[0]} & set(re.findall(r"%[drp][0-9]+", " ".join(args)))),
             "loop state escapes")
    pub = controls(middle[j+1:], {"mov.u64":"d_", "st.shared.f32":"af"}, panels, live)
    tail = controls(post, POST, panels, live)
    need([s[0] for s in pub].count("st.shared.f32") == 1 and
         pub[-1][0] == "st.shared.f32" and pub[-1][2] == acc, "expected one shared store")
    need([s[0] for s in tail].count("st.global.f32") == 1 and
         tail[-1][0] == "st.global.f32", "expected one global store")
    need([s[0] for s in tail[:4]] == ["setp.ge.u32","bra done"]*2 and
         not any(s[0] == "bra done" for s in tail[4:]), "writer guards")
    need(sum(s[0] == "ld.shared.f32" for s in tail) == panels and
         sum(s[0] == "add.rn.f32" for s in tail) == panels-1, "reduction size")
    return Plan(*SIZES[panels], width, trips, terms, wloads, xloads, w[0], x[0], prefix, pub, tail)


def walk(ops, regs, bases):
    """Evaluate integer operations. Shared values are the ordered list of their originating slots."""
    for op, dst, *args in ops:
        a = args[0] if args else None
        if op == "mov.u32":
            value = regs[a]
        elif op == "mov.u64":
            value = 0
        elif op == "shr.u32":
            value = regs[a] >> min(32,args[1])
        elif op == "and.b32":
            value = regs[a] & args[1]
        elif op == "min.u32":
            value = min(regs[a],args[1])
        elif op == "mul.lo.u32":
            value = (regs[a]*args[1]) & MASK32
        elif op == "mad.lo.u32":
            value = (regs[a]*args[1] + regs[args[2]]) & MASK32
        elif op == "cvt.u64.u32":
            value = regs[a]
        elif op == "add.u64":
            value = (regs[a]+regs[args[1]]) & MASK64
        elif op == "ld.param.u64":
            value = bases[a]
        elif op == "setp.ge.u32":
            value = regs[a] >= args[1]
        elif op == "bra done":
            if regs[dst]:
                return None
            continue
        elif op == "ld.shared.f32":
            pointer = regs[a[0]] + a[1]
            need(pointer % 4 == 0, "misaligned shared read")
            value = (pointer//4,)
        elif op == "add.rn.f32":
            need(len(regs[args[1]]) == 1, "right-associated panel sum")
            value = regs[a]+regs[args[1]]
        elif op == "st.shared.f32":
            return regs[dst[0]] + dst[1]
        elif op == "st.global.f32":
            return (regs[dst[0]] + dst[1]) & MASK64, regs[a]
        else:
            raise ValueError(op)
        regs[dst] = value


def trace(plan, block, bases=BASES):
    """Test every warp against row-major weights and column-major inputs and outputs."""
    m, k = plan.m, plan.k
    panels = k//1024
    need(type(block) is int and 0 <= block < m//2, "block")
    need(len(bases) == 3 and all(type(x) is int and 0 < x <= MASK64 and x%16 == 0 for x in bases),
         "invalid base")
    spans = sorted((x,x+n) for x,n in zip(bases,(m*k//32*34,13*k*4,m*13*4)))
    need(spans[-1][1] <= MASK64+1 and all(u[1]<=v[0] for u,v in zip(spans,spans[1:])), "invalid allocation")
    slots = []
    stores = {}
    try:
        for thread in range(panels*32):
            panel, lane = divmod(thread,32)
            row, c = 2*block+lane//16, lane%16
            regs = {"%tid.x":thread,"%ctaid.x":block}
            walk(plan.prefix, regs, bases)
            w, x = regs[plan.wptr]-bases[0], regs[plan.xptr]-bases[1]
            need(w == (row*k//32+32*panel)*34 and x == 4*(min(c,12)*k + panel*1024), "input mapping")
            need(w % plan.width == 0 and x % 16 == 0 and 0 <= w <= m*k//32*34-1088
                 and 0 <= x <= 13*k*4-4096, "panel outside allocation")
            need(walk(plan.publish, regs, bases) == thread*4, "wrong slot")
            slots.append(((w,x), regs))
        # Every thread has reached the single unconditional barrier.
        for t, (_, regs) in enumerate(slots):
            store = walk(plan.reduce, regs, bases)
            owned = t < 32 and t%16 < 13
            need(owned == (store is not None), "output owner")
            if owned:
                pointer, terms = store
                index = m*(t%16)+2*block+t//16
                need(pointer == bases[2]+4*index and index not in stores, "output address")
                need(terms == tuple(range(t,len(slots),32)), "panel order")
                stores[index] = terms
    except (KeyError, TypeError) as e:
        raise ValueError("invalid register use") from e
    need(len(stores) == 26, "output count")
    return Block(tuple(pair for pair,regs in slots), stores)
