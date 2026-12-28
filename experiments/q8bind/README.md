# Running a Q8 slice on one die

One call sums one slice of a Q8 reduction on one die of a K80, from opening the context to giving everything back. The admission rules in [q8](../q8/slices/README.md) stand right in front of the real `cuLaunchKernel`. **Everything ran against [a fake library](fake/fake_q8.c). No driver has loaded one of these images, and none of these kernels has run on a card.**

```blood
provide { q8bind.Partner.Absent } {
    let sums = q8bind.run(0, q8.Slice { count: 8, from: 0, fours: 845 }, whole.view_of())?
}
```

`run(ordinal, slice, whole)` takes the number of a die, a slice and every panel of the complete reduction. It returns the slice's result or a `Fault`. **No handle or address goes in or comes out,** so none can be stale, swapped, copied, freed twice or used after its release.

If the slice is half of a cut, `run` stops once after staging and before the launch, and asks `Partner` for the other half. [PROTOCOL.md](PROTOCOL.md) has that exchange for two processes, and [two.sh](two.sh) shows it. That script is a demonstration: it starts nothing without the fake library.

## What happens in `run`

| | Refuses, and what was made by then |
|---|---|
| The latch | Everything, in a process that is quarantined. No driver call |
| Request | A slice without an image, any buffer that is not the whole reduction, a negative ordinal. No driver call |
| Image | Anything but the nine pinned SHA-256. Entry, block, parameters, registers and shared memory are read from the image and compared with the launch that q8 plans. Whatever an image says twice, in another form or for another entry is refused. No driver call: `prepare` has no way to make one |
| Die | Anything but sm_37, too small a limit for block, grid or registers (counted [as CUDA does](#registers)), or a PCI address that cannot be. No context yet |
| Context, module, function, two allocations | Null handles. Allocations that overlap, guards included, or wrap around |
| Copies | Either buffer, if reading it back whole does not give the same bytes |
| **The other half** | No answer, the same PCI address or one that cannot be, another input or no digest, or a slice that is not the other half |
| Launch | Whatever `q8.admit` refuses, on the very values that are sent |
| Result | Changed rows or guards, a lane nobody wrote, two reads that differ. The second one starts from the opposite of what the first left, so [it has brought every byte](#the-two-reads) |

A good request is 29 driver calls, with the 14 functions the binding already had.

## After a failure

- **Everything held is given back once, newest first,** before `run` returns. `first` is never replaced by what a release ran into. `Partner.failing` hears it before anything more is released, since that can hang. If a release is the first to fail, it hears that before the next one.
- **After a failed launch it synchronizes first.** The driver was handed the kernel, so it may run whatever the driver answered.
- **After a failed synchronize it releases nothing.** Each thing is listed in `cleanup`, and only the end of the process returns it.
- **`quarantined`** means that something may still be held or running, or that the status was 700, 702, 714 to 719 or 911. `run` then latches the process with `cuda.quarantine()`, after the releases. Every later request gets the same answer without a driver call, and `serve` gives it before it reads a byte.
- **If something else latches the process,** also `Partner.failing` between two releases, the driver hears nothing more. What is left is listed, and the fault says `quarantined`.

## The two reads

The driver says that a copy succeeded, not how much of it arrived. Every other copy is read back over the opposite of what has to be there. Nobody knows what the result has to be, so it is read twice.

| | Shown, if a read brings what the die holds or leaves the old byte |
|---|---|
| Second read | It is complete. Its copy starts as the opposite of the first one, so a byte that is left out differs, whatever its value |
| The result | Every byte is what the die holds, and so are both guards |
| First read | Both guards are complete, and something of every lane came. Its copy starts with a signaling NaN in every lane, which no result has |

**A byte that the first read left out goes unnoticed if the die holds just what the copy started with.** Then it is right all the same. More can't be known before the value is, and by then the second read has shown it. This also takes for granted that nothing writes to the die between the two reads.

## Registers

`cuda_occupancy.h` gives a warp its registers in steps of 256 and counts warps in fours. The nine images take 4,096 or 10,240 for a block of 256 threads, and a K80 allows 65,536. 37 registers × 256 threads would be 9,472, which is too few. The rule gives the header's verdict for all 258,048 pairs of block and register count.

## Why one call

Version 1 had `bind`, `pack`, `stage`, `launch` and `unload`, with tokens between them. A caller could copy a token, use one after its release, and pass raw handles around the checks. Blood lets other packages read private fields and clone any value that is not linear, so more checks on tokens would not have closed that. Linear tokens would have stopped the copies, but not the reading, and each caller would still have had to get the cleanup right.

The price: a context and a module live for one request. If loading turns out to dominate, a worker that serves several requests is the next step. That would still not need handles outside.

Two dies need two processes. One context per process also makes `cuCtxSetCurrent` and `cuCtxGetDevice` unnecessary, which the real link stub does not have.

## Files

| | |
|---|---|
| [bind](bind) | The package. [run.blood](bind/run.blood) is the transaction, [meet.blood](bind/meet.blood) the two halves, [serve.blood](bind/serve.blood) the worker program |
| [worker](worker) | `q8worker`, a root that starts only with the fake library |
| [link](link) | The same root without that lock. The tests link it against the 14 names, look at its imports and never start it |
| [fake](fake) | The fake library, and inputs and digests from [q8/independent](../q8/independent) |
| [forge](forge) | The public surface, and what other packages must not be able to do |

## Run

```sh
MIB=2900 experiments/q8bind/test.sh DIR --release   # everything
experiments/q8bind/test.sh DIR blood test experiments/q8bind/bind/run_tests.blood -k cuts
MIB=1000 experiments/q8bind/test.sh DIR experiments/q8bind/steps.sh --widths   # what each C function is called with, or --widths --release
experiments/q8bind/mutants.py [A B]                 # break one rule at a time, 161 of them, 10 to 60 s each
```

`DIR` has to be new and stays. `MIB=2900` leaves room for an optimized build. The image tests take 492 MiB, and `mutants.py` allows 1,000 by itself. [tree.sh](tree.sh) names all 41 build inputs, and [borrowed.sha256](borrowed.sha256) pins the 13 that come from q8 and the binding.

## Not shown

- **What a K80 answers for the attributes.** All nine numbers are those of CUDA 11.4's `cuda.h`. Five of them, 5, 12, 33, 34 and 50, still stand here instead of in the binding, and `driver/abi.sh` doesn't check them.
- **A real driver.** The fake checks calls, handles, bounds and parameters, and adds panels in order. It does not run the image's code or model timing. What a real driver answers to a mistake is a guess.
- **A real root.** Nothing here starts without the fake. A program for a card needs the guard, the approvals and a deadline of its own.
- **A release that lies.** If `cuMemFree` reports success and frees nothing, nobody can tell. The end of the process returns the memory.
