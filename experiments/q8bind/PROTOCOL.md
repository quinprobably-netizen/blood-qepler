# One Q8 sum on two dies, by two workers

A worker is one process that sums one slice on one die and ends. Two of them make a whole reduction. They never talk to each other: a coordinator holds the pipes of both. [two.sh](two.sh) shows the exchange and is not for a card, and [faults.sh](faults.sh) breaks both sides of it in 80 cases. **All of this has only run against [a fake library](fake/fake_q8.c).**

## A worker

```
worker ORDINAL COUNT FROM FOURS
```

| | |
|---|---|
| `ORDINAL` | The die, as `cuDeviceGet` counts. The `CUdevice` it returns stays inside the worker. All four are plain decimals: no sign, no zeros in front |
| `COUNT FROM FOURS` | The slice: panels of the reduction (2 or 8), first vector, number of vectors. One of the ten in the table below |
| stdin | Every panel of the **whole** reduction, 212,992 or 108,160 bytes. Then, for a half, one line: GO. For a whole reduction, the end: close the pipe, since the worker waits for that |
| stdout | For a half, one line: READY. Then one line about the result, and the result, 16 × `FOURS` bytes |
| stderr | Nothing if all went well. Otherwise see below |

| Exit | Meaning | On stdout |
|---|---|---|
| 0 | The result is complete, and the driver has taken everything back | READY, line, result |
| 1 | The result could not be written. Everything was given back | Whatever got through |
| 2 | A bad request, too few bytes, or anything at all behind a whole reduction. No driver call was made | Nothing |
| 3 | A fault. Also at once and without reading stdin, if the process was quarantined before | READY at most |
| 5 | `q8worker` only: the library is not the fake | Nothing |

| Reduction | Halves (`FROM FOURS`) | Whole |
|---|---|---|
| 2 × 6,656 vectors | `0 3328` and `3328 3328`, or `0 3405` and `3405 3251` | `0 6656` |
| 8 × 845 vectors | `0 512` and `512 333`, or `0 423` and `423 422` | `0 845` |

## The exchange

| Phase | Coordinator | Each worker |
|---|---|---|
| **PREPARE** | Starts both, sends each the whole input | Takes its own rows. Checks image, die and limits. Opens the context, loads, allocates, copies both buffers in with their guards, **reads every byte back** and compares |
| **READY** | Reads one line from each | Writes its line and waits. Nothing has been launched |
| **GO** | Sends each worker **the other one's line**, unchanged | Checks that line against its own. Launches only if both are the two halves of one reduction on two dies |
| **Result** | Reads line and result from both, then waits for both exits | Synchronizes, checks rows, guards and result, gives everything back, and only then writes |
| **Join** | Uses the result only if both ended with 0 and both lengths and digests fit. The half with `from` 0 comes first | |

A whole reduction has no other half: no READY, no GO.

READY is one line of JSON, in exactly this spelling and order. Pass it on as it is. A worker compares the bytes, so a line that was parsed and written again may be refused:

```json
{"domain":0,"bus":131,"device":0,"count":8,"from":0,"fours":512,"input":"<SHA-256 of the whole reduction>"}
```

The first three are the die's PCI address, at most 65535, 255 and 31. A virtual machine can put both dies at bus 0 and device 0, in two domains. `input` is 64 lowercase hex digits. A worker ends before it opens a context if its own address is outside of that, and takes no such line for GO. The line before the result is `{"bytes":8192,"sha256":"<of the result>"}`.

## Rules for the coordinator

1. **Send GO only after both READY lines, and only if both are right.** Each worker can check the line it gets, but not what became of its own. If one line was changed on the way, the worker that gets the good one starts alone. To call it off, close both workers' stdin. Anything that is not the right line counts as "no".
2. **Hold each worker's stdin alone.** If the second worker inherits the first one's, the first never sees the end of its input when the coordinator dies. Have both ends of every pipe before you start a worker: opening a FIFO waits for the other side, forever if that worker has already ended.
3. **Send exactly the bytes of the reduction, and compare `input` with their digest.** Input and GO share one stream, so what is too much in the first is read as the second: a file with the other half's line behind it starts a worker that nobody gave GO. Settle the length and the digest before a worker starts, on a copy that nobody else writes to.
4. **Do not kill a worker after GO to save time.** Its die may be in the middle of a kernel. Let it finish and drop the result.
5. **A supervisor has to own the coordinator and both workers together,** and has the only deadline for a worker with GO. A driver call that hangs ends only with the process. A worker has no clock.
   Before GO the coordinator has to have a deadline too, for every write as well as every read: a worker that doesn't read stops the input, and one that didn't read all of it can leave no room for GO. After the first thing that goes wrong, send nothing more and close both stdins. A worker without GO can't start a kernel then, so nobody has to wait for it.
6. **Start a new process for every request.** A worker is used once, and one that ended with 3 and `quarantined=true` has left something that only its end returns.

## When something breaks

| What | What is left |
|---|---|
| One worker fails before READY | The other gets no GO, launches nothing and gives everything back |
| Both ordinals are the same die, the inputs differ, or the halves do not fit | Both refuse GO by themselves. 0 launches |
| The coordinator dies before GO | Both see the end of stdin. 0 launches |
| The coordinator dies after GO | The kernels finish, everything is given back, exit 1 |
| One worker fails after GO | The other finishes normally. No result |
| A worker stops before GO | The other gets none, launches nothing and gives everything back. two.sh ends and names the process that is left |
| A call hangs after GO | The supervisor ends the group |
| Only one worker gets GO | It runs alone and its result is dropped. Neither kernel needs the other, so this costs time and nothing else |

On stderr the first fault comes **before** anything more is given back, since a release can hang. That includes a release that is the first thing to fail. Then the summary, in the form of [the seam](../../driver/seam/main.blood), and one line for each release that went wrong:

```
failing: Trouble { step: Step.Wait, cause: Cause.Driver { 0: 999 } }
Trouble { step: Step.Wait, cause: Cause.Driver { 0: 999 } } cleanup=4 quarantined=true
Trouble { step: Step.Free { 0: Role.Out }, cause: Cause.Refused { 0: not released, the device may still be using it } }
...
```

There is one `failing:` line for each fault, except in a process that was quarantined before the request.

## Where Q8 differs from the pointwise pair

[pairrun](../pairrun/README.md) has the same phases for the pointwise kernels. What Q8 needs differently:

| | Pointwise | Q8 |
|---|---|---|
| Where to cut | Any length, one image | Only the four cuts of `q8.cut`, each half with an image of its own. `dual`'s `split` knows two of them, 3328 + 3328 and 512 + 333 |
| What a worker is sent | Its half | The whole reduction. A half is a strip out of every panel, so a contiguous part of the buffer is wrong. The worker cuts it itself |
| Kernel parameters | 32 bytes | Two addresses, 16 bytes. No length: the image has it built in |
| GO | A word, with run and die | The other half's READY. Both halves of 3328 + 3328 have the same size and image, and equal results look plausible, so each worker checks who the other one is |
| What ties the halves together | A random number for the request | The digest of the whole input and the cut. Each worker has pipes of its own and one request, so no older line can arrive. A coordinator that shares a channel needs a number as well |
| Messages | Lines | Counted bytes, up to 212,992 |

## In a program of your own

`q8bind.serve(args)` is the whole worker, and [worker/main.blood](worker/main.blood) shows the root around it. With another way of talking, call `q8bind.run(ordinal, slice, whole)` and provide `q8bind.Partner`:

```blood
priv layer Mine: q8bind.Partner needs { ... } {
    // Everything is staged and nothing runs. Send `mine`, return the other worker's. .None gives everything back.
    fn meet(mine: q8bind.Ready) -> Option<q8bind.Ready> { ... }
    // The first fault, before the next release. cuda.quarantine() here keeps everything that is still held.
    fn failing(first: q8bind.Trouble) { ... }
}
```

A deadline belongs into `meet`: look at the clock after GO has arrived and return `.None` if it is too late. Neither function may call the driver.
