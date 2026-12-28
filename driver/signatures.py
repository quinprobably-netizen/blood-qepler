"""Print the C signature of every cu* function that LLVM IR files declare or define."""
import re
import sys


def signatures(text):
    found = {}
    for line in re.findall(r"^(?:declare|define) .*$", text, re.M):
        match = re.match(r"(?:declare|define)\s+(?:[a-z_]+\s+)*?(i\d+|void|ptr|float)\s+@(cu[A-Z]\w*)\((.*?)\)", line)
        if match:
            result, name, args = match.groups()
            found[name] = [result] + [a.split()[0] for a in args.split(",") if a.strip()]
    return found


if __name__ == "__main__":
    for path in sys.argv[1:]:
        with open(path) as f:
            for name, types in signatures(f.read()).items():
                print(name, *types)
