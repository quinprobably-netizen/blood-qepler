#!/usr/bin/env python3
"""What a finished program asks of the loader, and whether both sides of the C ABI agree. Reads files, runs nothing of them.

  binary.py program FILE LIBRARY WANT...   an executable that imports exactly the driver names WANT, and gets them from LIBRARY
  binary.py alone FILE                     an executable that imports no driver name and needs no library but libc
  binary.py library FILE WANT...           a library that exports all of WANT, and besides them only names of its own kind
  binary.py abi TABLE IR WANT...           LLVM IR with exactly the C functions WANT, each with its signature in TABLE. IR is a
                                           file or a directory of .ll files
  binary.py level LEVEL IR                 whether clang made the IR of a C file for this level, O0 or another one

WANT may not be empty: a check with nothing to look for would let everything pass. This finds a mix-up, not a disguise. It trusts readelf and nm. Which glibc the target has is another question, so the one
that a file wants is only printed.
"""
import re, subprocess, sys
from pathlib import Path

DRIVER = re.compile(r"cu[A-Z]\w*|k80_\w+")
LOADER = "/lib64/ld-linux-x86-64.so.2"
# Everything else is refused, so also RPATH, RUNPATH, AUDIT, DEPAUDIT, FILTER, AUXILIARY, CONFIG, TEXTREL and SYMBOLIC.
TAGS = set("""NEEDED SONAME FLAGS FLAGS_1 DEBUG NULL HASH GNU_HASH STRTAB STRSZ SYMTAB SYMENT PLTGOT PLTREL PLTRELSZ JMPREL RELA RELASZ RELAENT
RELACOUNT RELR RELRSZ RELRENT INIT INIT_ARRAY INIT_ARRAYSZ FINI FINI_ARRAY FINI_ARRAYSZ VERSYM VERNEED VERNEEDNUM""".split())
# Start-up files of every C toolchain mention these weakly. Nobody has to define them.
OPTIONAL = {"__gmon_start__", "_ITM_deregisterTMCloneTable", "_ITM_registerTMCloneTable"}
# Blood's runtime looks up mallopt and __libc_single_threaded with dlsym, in what is loaded already. Without the others
# nothing can be loaded later.
LOADS = re.compile(r"_*(dl(?!sym$)\w*|libc_dl\w*)")


def need(ok, text):
    if not ok: sys.exit(f"FAILED  {text}")


def tool(*command): return subprocess.run(command, check=True, capture_output=True, text=True, env={"PATH": "/usr/bin", "LC_ALL": "C"}).stdout


def dynamic(path):
    """-> {tag: [values]}"""
    tags = {}
    for tag, value in re.findall(r"^ 0x[0-9a-f]+ \((\w+)\)\s+(.*)$", tool("readelf", "-dW", path), re.M): tags.setdefault(tag, []).append(value.strip())
    need(tags, f"{path} has no dynamic table")
    need(set(tags) <= TAGS, f"{path} asks the loader for {sorted(set(tags) - TAGS)}")
    need(all(len(v) == 1 for t, v in tags.items() if t != "NEEDED"), f"{path} has a tag twice")
    return tags


def packed(path, tags):
    """Whether the relocations are packed, as in Blood's optimized builds. A loader from before glibc 2.36 would leave them
    undone, so the file has to ask for a version that only a newer one has."""
    asks = "GLIBC_ABI_DT_RELR" in re.findall(r"Name: (\S+)", tool("readelf", "-VW", path))
    need(("RELR" in tags) == asks, f"{path}: packed relocations and the version for them do not go together")
    return asks


def bracketed(values): return [re.fullmatch(r"[^\[]*\[(.*)\]", v)[1] for v in values]


def symbols(path, which):
    """-> {name: (type letter, version or None)}"""
    out = {}
    for line in tool("nm", "-D", which, path).splitlines():
        letter, name = line.split()[-2:]
        name, _, version = name.replace("@@", "@").partition("@")
        need(name not in out, f"{path} has {name} twice")
        out[name] = (letter, version or None)
    return out


def segments(path):
    text = tool("readelf", "-lW", path)
    flags = re.findall(r"^  (\w+) +0x\w+ 0x\w+ 0x\w+ 0x\w+ 0x\w+ ([RWE ]{3})", text, re.M)
    need(not any("W" in f and "E" in f for _, f in flags), f"{path} has memory to write and execute")
    need([f for n, f in flags if n == "GNU_STACK"] == ["RW "] and any(n == "GNU_RELRO" for n, _ in flags), f"{path}: stack or relocations stay open")
    return text


def program(path, library, *want):
    need(want, f"{path}: no driver names to look for")
    executable(path, [library, "libc.so.6"], set(want))


def alone(path): executable(path, ["libc.so.6"], set())


def executable(path, libraries, want):
    tags, imports = dynamic(path), symbols(path, "--undefined-only")
    need("DYN (Position-Independent Executable file)" in tool("readelf", "-hW", path), f"{path} is no position-independent executable")
    need(re.findall(r"program interpreter: (.*)\]", segments(path)) == [LOADER], f"{path} wants another loader")
    need(bracketed(tags.get("NEEDED", [])) == libraries, f"{path} needs {tags.get('NEEDED')}")
    # Every name is bound before the first instruction, or the loader ends the program.
    need(tags.get("FLAGS") == ["BIND_NOW"] and tags.get("FLAGS_1") == ["Flags: NOW PIE"], f"{path} binds lazily or has odd flags")
    kinds = {"driver": set(), "libc": set(), "optional": set()}
    for name, (letter, version) in imports.items():
        if version is None and letter == "U" and DRIVER.fullmatch(name): kinds["driver"].add(name)
        elif version and version.startswith("GLIBC_") and not DRIVER.fullmatch(name): kinds["libc"].add(name)
        elif letter == "w" and name in OPTIONAL: kinds["optional"].add(name)
        else: need(False, f"{path} imports {name}, which nobody expects")
    need(kinds["driver"] == want, f"{path}: driver names differ by {sorted(kinds['driver'] ^ want)}")
    need(not any(map(LOADS.fullmatch, imports)), f"{path} can load libraries: {[n for n in imports if LOADS.fullmatch(n)]}")
    ours = [n for n in symbols(path, "--defined-only") if DRIVER.fullmatch(n)]
    need(not ours, f"{path} exports {ours}, which would come before the library's")
    versions = [[int(n) for n in v.removeprefix("GLIBC_").split(".")] for _, v in imports.values() if v] + ([[2, 36]] if packed(path, tags) else [])
    print(f"{Path(path).name}: all {len(imports)} imports are known, {len(kinds['driver'])} of the driver and {len(kinds['libc'])} of libc. Wants glibc {'.'.join(map(str, max(versions, default=['nothing'])))}. Bound at start, nothing loaded later")
    print("  libc:", *sorted(kinds["libc"]))


def library(path, *want):
    need(want, f"{path}: no driver names to look for")
    tags, exports = dynamic(path), symbols(path, "--defined-only")
    segments(path)
    packed(path, tags)
    need(bracketed(tags["SONAME"]) == ["libcuda.so.1"] and set(bracketed(tags.get("NEEDED", []))) <= {"libc.so.6"}, f"{path} has another name or needs more than libc")
    need(set(want) <= set(exports), f"{path} lacks {sorted(set(want) - set(exports))}")
    # A mallopt or malloc in here would come before libc's.
    odd = [n for n in exports if not DRIVER.fullmatch(n)]
    need(not odd, f"{path} exports {odd}")
    need(not any(DRIVER.fullmatch(n) or LOADS.fullmatch(n) for n in symbols(path, "--undefined-only")), f"{path} reaches for a driver")
    print(f"{path}: {len(exports)} names, with the {len(want)} wanted ones. Imports no driver name")


# --- THE ABI ----------------------------------------------------------------------------------------------------------

def parameters(text):
    """The types between the parenthesis at the start of `text` and its partner. Attributes can have parentheses too."""
    out, depth = [""], 0
    for c in text:
        depth += (c == "(") - (c == ")")
        if depth == 0: break
        if c == "," and depth == 1: out.append("")
        elif (c, depth) != ("(", 1): out[-1] += c
    return tuple(p.split()[0] for p in out if p.strip())


def signatures(where):
    """-> {name: set of (result, parameters...)} for each driver name and each C function of ours"""
    out, files = {}, sorted(Path(where).glob("*.ll")) if Path(where).is_dir() else [Path(where)]
    need(files, f"no IR in {where}")
    for file in files:
        for line in re.findall(r"^(?:declare|define) .*$", file.read_text(), re.M):
            m = re.search(r"@((?:cu[A-Z]|k80_|swap_|swapprobe_)\w*)\(", line)
            if m: out.setdefault(m[1], set()).add((re.findall(r"\b(?:void|ptr|float|i\d+)\b", line[:m.start()])[-1], *parameters(line[m.end() - 1:])))
    return out


def abi(table, place, *expected):
    want = {name: tuple(types) for name, *types in (line.split() for line in Path(table).read_text().splitlines() if line and line[0] != "#")}
    # A handle is a pointer in C and a u64 in Blood. Both travel in the same register on x86-64.
    same = lambda got, wanted: len(got) == len(wanted) and all(g == w or (g, w) == ("i64", "ptr") for g, w in zip(got, wanted))
    need(expected, f"{place}: no C functions to look for")
    need(set(expected) <= set(want), f"{table} lacks {sorted(set(expected) - set(want))}")
    found = signatures(place)
    need(set(found) <= set(want), f"{place}: {sorted(set(found) - set(want))} are not in the table")
    for name in sorted(found):
        for got in sorted(found[name]): need(same(got, want[name]), f"{place}: {name} is {' '.join(got)}, the table has {' '.join(want[name])}")
    need(set(expected) <= set(found), f"{place} lacks {sorted(set(expected) - set(found))}")
    need(set(found) <= set(expected), f"{place} also has {sorted(set(found) - set(expected))}")
    print(f"{place}: {len(found)} C functions as in the table")


def level(wanted, place):
    """At -O0 clang marks every function of a C file with `optnone`, and at any other level none."""
    text = Path(place).read_text()
    groups = dict(re.findall(r"^attributes (#\d+) = \{(.*)\}$", text, re.M))
    made = [re.search(r"\) [^)]*?(#\d+)", line) for line in re.findall(r"^define .*$", text, re.M)]
    need(made and all(made), f"{place}: no C function to look at, or one without attributes")
    marks = {"optnone" in groups[m[1]].split() for m in made}
    need(marks == {wanted == "O0"}, f"{place} was {'' if True in marks else 'not '}compiled at -O0, and the build takes -{wanted}")
    print(f"{place}: {len(made)} functions compiled as for -{wanted}")


if __name__ == "__main__": {"program": program, "alone": alone, "library": library, "abi": abi, "level": level}[sys.argv[1]](*sys.argv[2:])
