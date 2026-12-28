# Swap · a second Kepler graph in Blood

This package writes a complete sm_37 cubin for `out[i] = in[i ^ 33]` on blocks of 64 lanes. It uses shared memory, one barrier and one shuffle. It calls no NVIDIA tool and contains no stored image. Nothing here has been loaded by a driver.

```text
emit swap                  the reference, mask 33
emit NAME exchange MASK    masks 32 to 63, names as in sm37
```

Any other request exits 2 with nothing on stdout. A failed write exits 1.

| File | One job |
|---|---|
| [isa.blood](isa.blood) | Sixteen instruction forms. Each operand names its field, and a value that does not fit is refused. A 64-bit address needs an even register. |
| [graph.blood](graph.blood) | Lower a program, follow registers, carry, shared addresses and the barrier, then match the one schedule we know. |
| [image.blood](image.blood) | Write the ELF from a `Layout`. It refuses code made of unknown words and metadata that contradicts the code. |
| [program.blood](program.blood) | `compile(p: Program)`, the typed entry. |
| [launch/](launch/session.blood) | The launch contract, a separate package for the process that owns the driver session. |

Register count, barrier count and the exit, shuffle and block index offsets are derived from the graph. The issue bytes are not. They are copied from ptxas for one exact dependency graph, and any change to an operation, register or argument slot is refused. Only the shuffle partner is free, because ptxas kept the same issue bytes for all 32 values. A mask below 32 drops an instruction and needs another schedule.

`check_flow` accepts straight-line code only. Loads go through the first pointer and stores through the second. Shared addresses are worked out for every lane of the block, so it knows which cells are stored. No cell may be stored twice, and a load may reach only cells stored before the barrier. An address that depends on the block, the stack or memory is refused, even if it would be fine. The answer holds for the number of lanes it was given and no other. It does not show that the result is right or that the timing is safe. The independent checker covers the first by running every lane.

`container` also wraps the pointwise kernels of `sm37/`. It claims only what ptxas 11.4.152 was seen to write:

- Parameters of 4 or 8 bytes that end on 8, up to 4,096 bytes in all. The code may read those words and the stack top from the constant bank, but no padding.
- One shared variable of 128 to 4,096 bytes with one barrier. Its symbol is `$__NAME__NUMBER` with 1 to 63 letters, digits or underscores and a number up to three digits. ptxas names a variable declared outside the entry differently, and that is refused.
- Code that ends with the 64 bytes that hold the branch behind the exit. If the exit is the last instruction of a group, the branch stands where a control word would be, and that last group has none.

## Launching

`swap_launch` has no driver calls. The process with the driver hands over each reply and asks for the next step.

1. `check_image` compares the size and SHA-256 with the manifest. It then writes the whole file again from the entry name and the partner in the shuffle, and every byte has to agree. This writer shares no code with the emitter. Nothing but an exchange image passes, even under a manifest that describes another file truthfully. `Image.mask` says which exchange it is, so compare it with the one you want.
2. `Session.open` takes the context and the device attributes, among them warps of 32 lanes.
3. `Session.load` takes the module, the function and three answers of `cuFuncGetAttribute`: threads per block, static shared bytes and binary version. A session has one module.
4. `Session.adopt` takes each allocation. A buffer remembers its die and context, because two dies can return the same address, and a number that no other buffer of the process has, because a driver returns an address again after its release. So a copy of a released buffer is refused, also in a later session with the same context handle. A reply that cannot be right, such as an address off a word, closes the session.
5. `Session.plan` returns the one `Call` that may follow, with whole blocks of 64 threads. Its `sharedMemBytes` is 0. That argument is dynamic shared memory, and the image already reserves its own 256 bytes.
6. `k80_launch_swap` in [launch/abi/launch.c](launch/abi/launch.c) turns a `Call` into `cuLaunchKernel`, with one host cell for each pointer. It checks nothing itself.
7. `Session.release` gives up a buffer before the address is freed, and `Session.unload` the module before it is unloaded.

What the types do not enforce:

- A `Call` is a copy of numbers. Launch it before the next release, unload or close, and plan again after one.
- The session does not know whether a kernel is still running. The process has to synchronize before it releases anything, and to decide what to do when that fails, as `runtime/session.blood` does for the pointwise kernel.
- `cuFuncGetAttribute` is not among the fourteen functions in [cu_abi.h](../../driver/cuda/cu_abi.h). The driver binding needs it before it can use this package.
- 2^25 blocks are the most the index in the code can count. They would need 16 GiB, more than a die has. The allocation fails first.

`runtime/` keeps its own session for the pointwise ABI and does not look at the ABI of an image, so it takes one of these under a truthful manifest. Do not hand it one.

## Checks

Run from the project's root. All are offline and use disposable copies.

```sh
experiments/swap/check.sh          # optimized tests and build, then the independent checker
experiments/swap/check.sh --dev    # the same with a development build
experiments/swap/launch/abi/check.sh                         # the C call, native, into a recorder
experiments/compiler_bridge/test.sh "bridge swap cubin"      # the compiler's output through this encoder and container
python3 -IB experiments/swap/reference/check.py selftest experiments/swap/reference/swap.cubin
```

[check.py](reference/check.py) was written and frozen before the emitter. It decodes the image, runs 64 lanes in blocks 0, 1 and 2^25 − 1 and rejects a 63-lane launch, because lane 31 then reads a shared cell nobody wrote. It cannot judge control words beyond their shape. Equal bytes inherit ptxas' schedule.

The CPU fake in [launch/fake_tests.blood](launch/fake_tests.blood) runs the loaded image, so a wrong launch gives a wrong result. It stops at unaligned addresses, values nobody wrote, and shared or global cells whose content would depend on which lane comes first. Of a control word it checks the shape only. It was written from NVIDIA's listing and `cuda.h`. It says nothing about the driver, timing or a GK210.
