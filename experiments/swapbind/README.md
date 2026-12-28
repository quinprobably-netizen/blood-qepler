# Running the exchange kernel on one die

One call runs the reviewed exchange kernel, `out[i] = in[i ^ 33]` in every block of 64 words, from opening the context to giving everything back. It joins [the emitter](../swap), [its launch contract](../swap/launch) and the frozen driver binding. **Everything ran against a fake library on the CPU. No driver has loaded this image and no card has run it. A pass here is no evidence about a GPU, a real driver or instruction timing.**

```blood
let output = swapbind.run_canonical(ordinal, move image, move input)?
let output = swapbind.run(swapbind.Request { ordinal, image, manifest, mask: 33, blocks, input })?
```

- `run_canonical` is the exchange that was reviewed: the frozen `swap.cubin`, two blocks of 64 lanes, 512 bytes. Nothing else gets in.
- `run` takes any image that the launch contract accepts and any number of blocks that two buffers on a die have room for. The caller says how many. The length of the input has to agree and never decides.

Both return the output or a `Fault`. No handle or address is a parameter or a result, so nobody outside can use one after its release.

As a program it is `swapworker ORDINAL IMAGE [BLOCKS] < input`, for the pinned `swap.cubin` only. Without BLOCKS it is `run_canonical`. BLOCKS goes up to 4,094, the most that the fake library holds.

## What happens in `run`

A good request is 31 driver calls.

| Step | Refuses |
|---|---|
| Request, **no driver call** | A latched process, a library that is not the fake, more blocks than a die can hold, an input of another length, any image that `check_image` refuses, another partner than the caller wants. Sizes come before anything is hashed or copied |
| Die, 10 calls | Anything but sm_37, a die that is too small for the blocks, a claim that no sm_37 die can make. No context yet |
| Context, module, function | Null handles |
| `cuFuncGetAttribute`, 4 calls | Any answer that doesn't fit the image and the die |
| Two allocations | Null, overlapping, or off a multiple of 16 |
| Copies, 4 calls | Either buffer, if reading it back whole does not give the same bytes. The output starts as the complement of the result |
| Launch, synchronize | Whatever `Session.plan` refuses. It is asked right before the launch |
| Read back, 2 calls | Changed input or guards, or any output but the exchange worked out on the host |
| Four releases | A result, if one of them fails |

### Too little, or impossible

[claims.blood](bind/claims.blood) keeps two kinds of answers apart. Every answer that is large enough and possible is accepted, so a die may say less than a K80 does.

| Asked | Too little, `Refused` | Impossible on sm_37, `Contradiction` |
|---|---|---|
| Lanes of a warp | | Not 32 |
| Threads per block, lanes along x | Under 64 | Over 1,024, or more lanes along x than threads |
| Shared bytes per block | Under 256 | Over 49,152 |
| Registers per block | Under what 64 lanes with 12 each occupy, 2,048 | Over 65,536 |
| Blocks along x | Fewer than wanted | |
| The function's threads | | Under 64, or more than the die's |
| The function's registers | | Under 12, over 255, or more than a block of the die has, for 64 lanes or for the function's own threads |
| The function's shared bytes, code version | | Not 256, not 37 |

What a block occupies, and the 65,536, are the lines of [limits.blood](../dispatch/limits.blood). `steps.sh` copies them at build time, and `borrowed.sha256` pins the files.

The attribute numbers and the 16 bytes come from the CUDA 11.4 headers. **The upper limits are those of the CUDA programming guide for sm_37, written down from memory**, because no copy of the guide was at hand. Look them up once before a card session. A limit that is too low would turn a good card down, and one that is too high lets a lie pass.

Not asked for, because no document asks for it: thread limits that are multiples of 32, shared limits that are multiples of 4, addresses that are multiples of 256.

## Three lifetimes

**The request is a transaction.** Everything it got is given back once, newest first. The first trouble is reported before anything else is tried, also when it is itself a release, since the next call can hang. After a launch that failed, or a stop right behind one, it synchronizes before it releases anything.

**What cannot be given back stays with the process.** After a synchronize that failed, the kernel may still be writing, so nothing is released and no further call is made. Each thing is listed as `Kept`. Only the end of the process returns it.

**A process can be used up.** `quarantined` is set, and every later request in that process is refused without a driver call, after

- a `Contradiction`: the driver reported success, and what it gave is missing or cannot be right. That includes a copy that did not arrive
- any error but 100 or 101 from `cuInit` or `cuDeviceGet`, when nothing is held yet
- a stop between the first copy and the comparison of the result, unless everything sent has been compared and nothing is launched yet. The comparison that would have shown a lost copy or a launch that did nothing never happens then

The latch is the binding's and belongs to the process, so others can set it in the middle of a request. `run` looks before every call, releases included, and makes none once it is set. Then a new process is the only way on. A library host has to be ready for that. For a worker it is the exit.

SIGTERM and SIGINT are asked about before every step forward, before `run` returns a result, and never while things are given back. A call that hangs is not cut short. That takes SIGKILL.

The worker writes to stdout only after the last release, and only exit status 0 comes with a complete result. After status 3, stderr has `failing: TROUBLE`, then `TROUBLE cleanup=N quarantined=BOOL`, then N lines.

## What the API cannot tell

- **A release that reports success and does nothing.** The result is published.
- **An acquisition that works and reports an error.** `run` has no handle to release, so it says `quarantined` and leaves the thing to the end of the process.
- **A synchronize that reports success too early.** The output is wrong then and gets refused, but the releases go ahead as if the kernel had ended.
- **Another process on the same die.** Who owns a die is for the supervisor to settle.
- **Corruption that undoes itself**, on the way to the device and back. What is published always equals the exchange worked out on the host, so it is never wrong. It only proves less about the device.
- **Stray writes** outside the two allocations and their guards of 256 bytes.

## Only with the fake library

`run` calls `k80_fake_driver`, which NVIDIA's driver doesn't have. The lock stops accidents, not somebody who means to. The programs bind every symbol at start, so with a library that lacks it the loader ends them with status 127 before a line of them runs, and before the library's own start-up code. If the symbol exists and says no, `run` stops before its first driver call. The library's start-up code has run by then, and nothing here can prevent that. The loader also maps whatever `libcuda.so.1` it finds before it notices, so [steps.sh](steps.sh) refuses to start where a real one is in reach.

[binary.py](binary.py) reads the finished programs, the emitter included, before any of them starts. Every import has to be one of the 16 driver names or a versioned one of libc, for the emitter only the latter, and the loader may be asked for nothing else: no search path, no other library, no `dlopen`. `dlsym` is there, because Blood's runtime looks up two optional names of libc with it. It finds only what is loaded already. Blood's optimized builds have packed relocations, which make the loader want glibc 2.36, and a development build wants 2.34. `binary.py` prints which.

`binary.py abi` compares the C functions of a program with [the table](own.txt), on both sides. It is told which ones each file has to have, so a missing one fails, and so does one too many. Blood gets a compiler that also writes LLVM IR with the same options, for each C file and each of Blood's own files that names a C function. So what is compared is what the program is made of, at the build's own level: `-O0` in a development build, `-O3` in a release. `blood build --emit ir` would not say. The program comes out with the same bytes as without that compiler, which has to be called `clang`, or Blood takes another linker.

`k80_launch_pointwise` is linked with the frozen binding's `launch.c`. Neither program names it, or `abi` would refuse it.

## Who checks it

[judge.py](judge.py) starts one process for each case and shares no code with the Blood side.

- **A model** predicts each run in full: every call with its arguments and status, stderr, the exit status and the bytes. It has the same author as the program, so it can share a misreading of the rules.
- **26 sequences** that an earlier version got wrong, with their answers written down. All of them fail there.
- **Rules** read only the log and the streams: nothing between launch and synchronize, nothing released twice or out of order, no output after any failed call, no process that counts as good with something left in it or after an odd status.
- **The frozen `check.py`** runs the image that the library was given, on the input the kernel found in "device" memory and the launch in the log. Its result has to equal the worker's.

[mutants.py](mutants.py) breaks 65 rules, one at a time, also in the launch contract, `binary.py` and `steps.sh`. Each has to fail the group named for it, and those outside the worker, the fake and the canonical request with the message named for it. The worker's own look for a stop, after `run` has returned, has no test: nothing here can send a signal in that moment.

## The fake library

It is the frozen one with [a patch](fake/fake.patch) and [a CPU interpreter](fake/exchange.h) that runs the code in the image. An image for partner 34 gives the exchange with 34. An instruction that names a register beyond the image's count, or a value nobody wrote, stops the kernel before any lane stores. Damaged images run in a build that dies at undefined behaviour.

Its own limits:

- No more than 1 MiB per allocation.
- It does not look at the control words, so a wrong schedule passes there. Only a card can judge it.
- Its handles and addresses are invented, and it has no notion of time.
- An injected status passes with its call, unless the mode is `stick`. Real fatal statuses stay.

A buffer of the launch contract carries a number that no other one in the process has. A freed one is refused after its address is in use again, and in a later session with the same context handle. A `Call` is still a copy of numbers and can be sent after its buffers are gone. `run` plans it right before it sends it.

## Run

```sh
experiments/swapbind/test.sh DIR                      # development build
MIB=2900 experiments/swapbind/test.sh DIR --release
experiments/swapbind/test.sh DIR --judge faults       # only the programs and one group
python3 -B experiments/swapbind/mutants.py DIR          # about half an hour
```

DIR has to be new and below `~/.cache/tmp`. Delete it afterwards. Without the workspace, the files that `tree.sh --list` names are enough:

```sh
bash experiments/swapbind/tree.sh NEWDIR
bash NEWDIR/experiments/swapbind/steps.sh --release   # with an empty HOME, without network and devices
```

A machine without `patch` needs a tree whose `driver/fake/fake_cuda.c` has the patch already, and no `fake/fake.patch`. [stage.sh](campaign/stage.sh) makes one. `steps.sh` checks the digest either way, and it needs no `awk`.
