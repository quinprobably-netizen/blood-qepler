# Driver API binding for the K80 launcher

Blood calls for the 14 Driver API entries in [stub-symbols.txt](../evidence/sm37/stub-symbols.txt), tested against a fake `libcuda.so.1`. Every executable built by the checks in this tree imports `k80_fake_driver` and is built for the stand-in library, so none of them starts on a real GPU by accident. The lock stops accidents, not somebody who means to. On our K80 a separate live build (not included in this tree) ran all four pointwise images on one die, and each gave 513 of 513 right values. Nothing else here has run on a GPU.

| File | What it does |
|---|---|
| [cuda/cuda.blood](cuda/cuda.blood) | The binding. One function per call, `u64` handles and addresses, `fails { cuda.Refused }` with the `CUresult`. |
| [cuda/launch.c](cuda/launch.c), [cuda/cu_abi.h](cuda/cu_abi.h) | The parameter cells for `cuLaunchKernel`, and the C declarations. |
| [abi.txt](abi.txt), [abi.sh](abi.sh) | The 14 signatures as clang reads them from NVIDIA's CUDA 11.4 header, and the script that checks them. |
| [fake/fake_cuda.c](fake/fake_cuda.c) | The fake library. Checks arguments, computes on the CPU, logs calls, injects faults. |
| [smoke/smoke.blood](smoke/smoke.blood) | A Blood program that makes one request through the binding. |
| [seam/driver.blood](seam/driver.blood) | The adapter that puts the session in `runtime/` on the binding. |
| [check.sh](check.sh), [check.py](check.py) | The tests and their sandbox. |

## Run it

```sh
driver/check.sh             # the binding, about a minute
driver/check.sh --seam      # the session in runtime/ on top of it
driver/check.sh --mutants   # 13 deliberate mistakes, each of which must be noticed
driver/abi.sh               # abi.txt against cuda.h, needs the local CUDA 11.4 image
driver/check.sh --release
```

`CUBINS=dir` adds images of your own: `NAME.cubin`, with its operation in `NAME.op`.

## ABI

- **Widths.** The test compares Blood's LLVM IR with `abi.txt`. Handles are pointers in C and `u64` in Blood, which share a register on x86-64. Everything else must match exactly.
- **Names.** Six entries need `_v2`. The library also exports them without it, and those versions take 32-bit addresses. The link stub leaves them out, so using one stops the link.
- **Parameter cells.** `cuLaunchKernel` gets four host pointers, to cells of 8, 4, 8 and 8 bytes, with `extra` null. The driver copies them before it returns ("the region of memory from which the actual kernel parameter will be copied", `cuda.h`), so they live on the shim's stack.
- **Copies.** `[u8]` crosses as pointer and byte count. A `[f32]` would send the number of floats as the number of bytes, so the binding copies bytes only.
- **Thread.** A context is current on the thread that made it. The service is not `shareable`, so the compiler refuses it inside `fork`.
- **Images.** `cuModuleLoadData` gets no length and compiles text as PTX. `load_module` refuses anything but a CUDA ELF whose tables, sections, segments and section names all lie inside the slice. What the sections say is not checked, so the manifest check must come first.
- **Status codes.** -1 (`NOT_CALLED`) always means that no driver call was made. Should the library ever return a negative status, the binding reports 999 (`CUDA_ERROR_UNKNOWN`) instead.

## A missing symbol, and the real driver

The program links `libcuda.so.1` directly, and Blood binds every symbol before `main` (`-z now`). A library without one of the 14 ends the program with status 127 and no calls. With lazy binding, a library without `cuLaunchKernel` got 13 calls first and left a context, a module and three buffers behind. Blood does not let a package ask for `-z now`, so the test checks the behaviour of each build.

The alternative was `dlopen` and `dlsym`. It could name the missing symbol in a normal Blood error, but it would hide the imports from the dependency audit and add a failure path to test. I would switch if the launcher had to run its other commands on a machine without a driver.

Four things keep the tests away from the machine's own driver:

1. The compilers and tests run without a network or device nodes, and with every installed NVIDIA library masked.
2. Each test program gets its own root with the C library, the program and the fake.
3. The link library is called `k80_cuda_link`, a name that exists nowhere else. Without the generated stub the link stops, where `-lcuda` would have found the installed driver.
4. The test programs import `k80_fake_driver`, which the fake exports and NVIDIA's driver does not. The loader refuses them on a library without it, before that library's start-up code runs. The lock stops accidents, not somebody who means to. **Never add that symbol to a shipping build or its stub.**

## Joining it to runtime/

`check.sh --seam` does this in a scratch copy and runs `launch.run` over the binding.

1. Copy [seam/driver.blood](seam/driver.blood) to `runtime/driver.blood`. It implements `Driver` as `Driver.Native` and needs `cuda.Api`.
2. In `runtime/package.blood` add `ffi: Ffi { symbols: ["k80_fake_driver"] }` and `Dep { name: "cuda", source: .Path { path: "../driver/cuda" }, allow_ffi: true }`. Without the `ffi` field Blood refuses the layer. The program declares and calls `k80_fake_driver`, as [seam/main.blood](seam/main.blood) does. Add a `workspace.blood` above both packages.
3. In `main`, once: `provide { std.sys.Host, cuda.Api, Driver.Native } { ... }`. The quarantine latch is a C variable of the process, so a second or nested `provide` changes nothing. Once it is set, `Driver.call` makes no driver call and fails with `NOT_CALLED`. Only `Driver.quarantine` sets it, which the session does after its releases.
4. Before linking, generate `driver/cuda/link/libk80_cuda_link.so` with the 14 names and the SONAME `libcuda.so.1`, as `link_stub` in `check.py` does.

What each side decides:

| Binding | Session |
|---|---|
| Widths, lengths, C strings, cells | Order of calls, ownership, guards, plan, manifest |
| Turns a nonzero `CUresult` into `Refused { code }` | Records the step, unwinds, keeps the first fault |
| Passes on a null handle, -1 for an attribute or -2 (`CU_DEVICE_INVALID`) for a device, after a success that wrote nothing | Refuses a null handle and quarantines |
| Drops a handle that comes with an error | Decides whether something may still be held |
| `NOT_CALLED` (-1) when it made no call | Treats it as a refused step |

`CreateContext` carries no flags, so the adapter passes 0 (`CU_CTX_SCHED_AUTO`). Where the kernel pipes core dumps to a collector, a crashed test process can stay alive for a minute or more. With the collector skipped it ends in seconds. The test wrapper sets both core limits to exactly one byte with `prlimit --core=1:1` for its children. Bash counts blocks for `ulimit -c`. An inherited hard zero stays zero and cannot guarantee that a pipe collector is skipped. Check the host configuration separately before any device test.

## Limits

- The fake is my reading of `cuda.h`. It cannot show that driver 470 accepts these images, reports errors this way or runs the kernel. It knows the operation from the entry's name and never runs the code in the image.
- The fake refuses wrong threads, sizes, dies and handles, and can hang in a chosen call. It does not model a reset card or two processes on one die.
- The latch guards `Driver.Native`. Code that calls `cuda` itself, as `smoke` does, has to ask `cuda.quarantined()`.
- After a failed call that did create something, the handle is not trusted and stays unreleased until the process exits. The fault tests count those cases.
- `check.sh` prints which glibc versions its programs need.
