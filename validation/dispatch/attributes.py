"""Compare the Blood Q8 device attribute numbers to a local CUDA 11.4.3 header.

The header stays inside the pinned, disconnected image. Only C declarations
and integer assertions go into the compiler. No linking or device calls.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess


IMAGE = "docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04"
CORE = ("MAX_THREADS_PER_BLOCK", "MAX_BLOCK_DIM_X", "COMPUTE_CAPABILITY_MAJOR", "COMPUTE_CAPABILITY_MINOR")
PANELS = ("MAX_GRID_DIM_X", "MAX_REGISTERS_PER_BLOCK", "PCI_BUS_ID", "PCI_DEVICE_ID", "PCI_DOMAIN_ID")


def read_numbers(text, names):
    numbers = {}
    for name in names:
        lines = re.findall(r"(?m)^[ \t]*(?:pub|priv) const " + re.escape(name) + r"\b(.*)$", text)
        if len(lines) != 1:
            raise ValueError(f"missing or repeated declaration of {name}")
        match = re.fullmatch(r":\s*i32\s*=\s*([0-9]+)\s*(?://.*)?", lines[0])
        if not match:
            raise ValueError(f"expected a literal i32 for {name}")
        numbers[name] = int(match[1])
    return numbers


def probe(numbers):
    header = """#include <cuda.h>
_Static_assert(CUDA_VERSION == 11040, "toolkit version");
_Static_assert(sizeof(CUdevice_attribute) == 4 && sizeof(CUdevice) == 4, "device types");
_Static_assert(sizeof(CUfunction) == 8 && sizeof(CUdeviceptr) == 8, "64-bit device pointers");
_Static_assert(sizeof(CUresult) == 4 && sizeof(unsigned) == 4, "result and dimension widths");
CUresult (CUDAAPI *attribute)(int *, CUdevice_attribute, CUdevice) = cuDeviceGetAttribute;
CUresult (CUDAAPI *launch)(CUfunction, unsigned, unsigned, unsigned, unsigned, unsigned,
                           unsigned, unsigned, CUstream, void **, void **) = cuLaunchKernel;
"""
    return header + "".join(
        f'_Static_assert(CU_DEVICE_ATTRIBUTE_{name} == {value} + DELTA, "check {name}");\n'
        for name, value in numbers.items()
    )


SCRIPT = """
test ! -e /dev/nvidiactl && test ! -e /dev/dri || exit 2
echo 'deb15013ce354e204edf03c7704cd1a78122070ae89205317a06375b47390698  /usr/local/cuda/include/cuda.h' | sha256sum -c -
code=$(cat)
compile() {
    printf '%s\\n' "$code" | gcc -std=c11 -Werror -I/usr/local/cuda/include -x c -fsyntax-only -DDELTA="$1" -
}
compile 0
if errors=$(compile 1 2>&1); then echo 'changed attributes passed' >&2; exit 1; fi
printf '%s\\n' "$errors"
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="root of the frozen Q8 binding source")
    root = parser.parse_args().root
    numbers = read_numbers((root/"driver/cuda/cuda.blood").read_text(), CORE)
    numbers.update(read_numbers((root/"experiments/q8bind/bind/run.blood").read_text(), PANELS))
    command = ["podman","run","--rm","-i","--pull=never","--network=none","--read-only","--cap-drop=all",
               "--security-opt=no-new-privileges","--memory=384m","--entrypoint","/bin/bash",IMAGE,
               "-euo","pipefail","-c",SCRIPT]
    result = subprocess.run(command, input=probe(numbers), stdout=subprocess.PIPE, text=True,
                            env={k:v for k,v in os.environ.items() if k != "SSH_AUTH_SOCK"},
                            timeout=60, check=True)
    failures = [line for line in result.stdout.splitlines() if "static assertion failed" in line]
    if len(failures) != len(numbers) or not all(any("check "+key in line for line in failures) for key in numbers):
        raise ValueError("changed-number controls failed:\n" + result.stdout)
    for name, value in numbers.items():
        print(name, value, "agrees, off-by-one rejected")
    print(f"PASS {len(numbers)} attributes, 2 function signatures, syntax only")


if __name__ == "__main__":
    main()
