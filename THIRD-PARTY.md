# Work of others

No source file of another project is copied here. Some of our files hold numbers, field positions and rules that we took from the sources below, or answers that their code gave. Those files are listed with the notices of their origin. Everything else is ours, under the [MIT license](LICENSE).

## Mesa 22.3.6

The Nouveau driver, from Debian's source package `mesa 22.3.6-1+deb12u2`, `mesa_22.3.6.orig.tar.gz` with SHA-256 `737cb8e5d380ce1a0ad01fb8b74db7f27303435c353e753d2302e8cf3927bad2`. License: MIT.

| Our files | What comes from Mesa | Its files |
|---|---|---|
| `experiments/dispatch/{descriptor,address,limits,methods,pointwise}.blood` | Fields of the launch descriptor, launch words, limits | `nve4_compute.c`, `nvc0_compute.c`, `nvc0_program.c`, `nvc0_screen.c`, `qmda0c0.c`, `drf.h` |
| `experiments/dispatch/reference/made/*.blood` | Answers of Mesa's own code for our requests | The same |
| `experiments/submission/{card,methods,plan}.blood` and their tests | Order of the setup words, size of the call stack | `nvc0_screen.c`, `nve4_compute.c` |
| `experiments/dispatch/reference/layout.py` | Positions of descriptor fields, read from the header text of a Mesa tree that you supply | `drf.h`, `qmda0c0.c`, `cla0c0qmd.h` |

`dispatch/reference/{cut,run}.sh` and `submission/reference/{setup,stack}.sh` cut lines out of a Mesa tree that you supply, check them by hash and compile them in a temporary folder. The C files and headers next to those scripts are ours.

Notices: Copyright 2010, 2011 and 2012 Christoph Bumiller. Copyright 2012 and 2013 Nouveau Project. Copyright 2019 and 2020 Red Hat Inc.

```
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to
whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE COPYRIGHT HOLDER(S) OR AUTHOR(S)
BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## envytools

The register descriptions that Mesa ships as `nve4_compute.xml.h` and `nv_object.xml.h`, made from [envytools](https://github.com/envytools/envytools), and `gk110.c` of its disassembler envydis. License: MIT.

| Our files | What comes from envytools |
|---|---|
| `experiments/dispatch/{descriptor,methods}.blood`, `experiments/submission/methods.blood` | Names and numbers of the compute class's commands, positions of descriptor fields |
| `checker/check.py` | Nothing copied. `gk110.c` confirmed the fields of the control word |

Notice: Copyright (C) 2006-2014 by the following authors, here without their addresses: Artur Huillet, Ben Skeggs, B. R., Carlos Martin, Christoph Bumiller, Dawid Gajownik, Dmitry Baryshkov, Dmitry Eremin-Solenikov, EdB, Erik Waling, Francisco Jerez, Ilia Mirkin, jb17bsome, Jeremy Kolb, Laurent Carlier, Luca Barbieri, Maarten Maathuis, Marcin Kościelnicki, Mark Carey, Matthieu Castet, nvidiaman, Patrice Mandin, Pekka Paalanen, Peter Popov, Richard Hughes, Rudi Cilibrasi, Serge Martin, Simon Raffeiner, Stephane Loeuillet, Stephane Marchesin, sturmflut, Sylvain Munaut, Victor Stinner, Wladmir van der Laan, Younes Manton.

```
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to
whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice (including the next paragraph) shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE COPYRIGHT OWNER(S) AND/OR ITS SUPPLIERS
BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## NVIDIA's class header

`cla0c0qmd.h`, from NVIDIA's [open-gpu-doc](https://github.com/NVIDIA/open-gpu-doc), in the copy that Mesa 22.3.6 ships. License: MIT. `experiments/dispatch/descriptor.blood` has positions and widths of descriptor fields from it, and `reference/made` answers computed with it.

Notice: Copyright (c) 2016 NVIDIA Corporation.

```
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to
whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS
BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## nouveau, the kernel driver

From Linux 7.4-rc7, `drivers/gpu/drm/nouveau`. License of the files used: MIT.

| Our files | What comes from it | Its files |
|---|---|---|
| `experiments/submission/{methods,plan,card}.blood` and their tests | The six words of the fence, their order and field names | `nvc0_fence.c`, `include/nvhw/class/cl906f.h` |

`submission/reference/setup.sh` cuts one function out of a kernel tree that you supply, checks it by hash and compiles it in a temporary folder. `fence.c` next to it is ours.

Notices: Copyright 2012 and 2019 Red Hat Inc. Copyright (c) 2020 NVIDIA CORPORATION. All rights reserved.

```
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to
whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE COPYRIGHT HOLDER(S) OR AUTHOR(S)
BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## Outputs of NVIDIA's tools

CUDA 11.4.3's `ptxas` made these images from PTX that we wrote or compiled from our own sources, and `cuobjdump` made the listings. They are kept as references for the byte comparisons. No file of the CUDA toolkit, the driver or its headers is included.

- `evidence/sm37/*.elf`, `*.sass` and `evidence/q8/*.cubin`, `*.sass`
- `experiments/swap/reference/swap.cubin`, `swap.sass`
- `experiments/globals/fixtures`: `*.cubin`, `*.sass`, and `relocation-types.txt`, a few lines of `cuobjdump` and `nvdisasm` output
- `checker/refs`, `checker/names`, `checker/beyond`: `*.cubin`, `*.sass`
- `evidence/sm37/stub-symbols.txt`: names and addresses of the 14 driver functions that we call, as `nm` prints them for the stub `libcuda.so` of the CUDA toolkit. `driver/check.sh` builds its own link stub from the names

These files of ours take instruction words, instruction order, registers or control words from what `ptxas` wrote for the same kernels:

- `sm37/{code,image}.blood`
- `experiments/q8/schedule.blood`, `experiments/q8/{graph,image}.blood`
- `experiments/swap/{graph,image,isa}.blood`
- `experiments/compiler/{encode,timing}.blood`
- `experiments/globals/{isa,image}.blood`, with the layout of the file

These take what `ptxas` showed them, without copying its code for a kernel:

- `experiments/controlflow/isa.blood`: instruction forms derived from listings
- `experiments/controlflow/seal.blood`: SHA-256 digests of 14 code sections that `ptxas` made

## NVIDIA's CUDA headers and programming guide

From CUDA 11.4.3. None of these headers is included.

| Our files | What comes from them |
|---|---|
| `driver/cuda/cu_abi.h` | Declarations of the driver functions that we call, in our own words, after `cuda.h`. `driver/abi.sh` compares them with the header in the reader's own copy of the container image |
| `driver/abi.txt`, `experiments/swapbind/abi.txt` | Signatures of driver functions, as clang reads them from `cuda.h` |
| `driver/cuda/cuda.blood`, `experiments/q8bind/bind/run.blood`, `experiments/pairrun/blood/worker/worker.blood`, `experiments/swapbind/bind/run.blood`, `validation/dispatch/attributes.py` | Numbers of device attributes (`CUdevice_attribute`), and in `swapbind` of function attributes (`CUfunction_attribute`) |
| `experiments/swapbind/bind/claims.blood` | Limits of a die, from `cuda.h` and the CUDA C++ Programming Guide |
| `experiments/dispatch/limits.blood`, `validation/dispatch/policy.py` | How the registers of a block are counted, after the formula in `cuda_occupancy.h` |
| `validation/dispatch/occupancy.cpp` | Calls the functions of `cuda_occupancy.h` in your copy of the container image |

## Debian

`driver/adapter/bullseye.txt` lists names and hashes of five Debian 11 packages that `sysroot.sh` reads from a folder you fill. None of them is included.
