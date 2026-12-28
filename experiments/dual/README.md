# One request on both K80 dies

`Pair.run(job)` splits a request, runs one half on each die and returns the joined bytes. It returns nothing else: a result exists only if both halves finished and were checked before the deadline, every guard and input was intact, and both dies gave back all they held. Everything here ran against [a fake driver](fake_tests.blood). No GPU, CUDA library or cubin was involved. Both kernels are launched before either is waited for. Whether two real dies then work at the same time has not been measured.

```blood
let pair = Pair.new(2_000_000_000)          // nanoseconds for the request, up to its result
let y = pair.run(Job.Panels { part, fours: 845, panels: 8 })?
```

| File | Job |
|---|---|
| [pair.blood](pair.blood) | Runs both halves, unwinds, joins, and refuses work after a fault |
| [side.blood](side.blood) | One die's context, buffers, guards and cleanup |
| [work.blood](work.blood) | Checks a request and cuts it in two |
| [driver.blood](driver.blood) | The two services a real launcher has to provide |

## How requests are cut

| Request | Cut | Largest and smallest |
|---|---|---|
| Four pointwise kernels | Any lane. An odd one goes to die 0 | 2 to 2,048 lanes, one block of up to 1,024 a die |
| Swap | Whole blocks of 64 words, since word i needs word i XOR 33 | 2 blocks and up |
| Q8 panel sum, 2 or 8 panels | Whole blocks of 256 output groups. 845 becomes 512 + 333, so the 77-thread last block stays on die 1 | 257 groups and up |

No sum is ever split between dies. Each output adds all its panels front to back on one die.

The panel sum uses `fours` both as its bound and as the distance between panels. A die therefore gets its rows **closed up**, with `fours` set to its own count. Keeping the full buffer would need a second stride argument, which means a new kernel and ABI. A contiguous slice of `part` would mix panels, and the suite checks that this shows. A Q8 image specialized for 6,656 or 845 groups cannot run these halves. They need 3,328 + 3,328 and 512 + 333, or an image that reads `fours`.

## What happens when something goes wrong

- **A driver call fails.** Neither die starts anything new. If kernels are running, both dies are polled in turn until they end or the deadline passes, because CUDA cannot cancel one. Then each die frees its buffers in reverse, unloads and closes, trying each once. `Failed` lists the first fault, then those from cleanup. Each names its die, its step and its cause: `Driver(code)`, or one of the coordinator's own. No driver number can pass for a stop or a timeout.
- **A launch fails.** The kernel may run all the same, so that die is polled like any other before it gives anything back.
- **The caller stops.** Same path. `Cancelled` means both dies are clean and the pair can be used again. After the last read a stop has no effect.
- **The deadline passes.** From then on nothing is opened, loaded, allocated, copied or launched, and no result comes out, even if it was complete. The fault is `Late` at the step that was due. Giving back is not bounded by the deadline. With a limit of 0, no driver is called.
- **A kernel outlives the deadline, or the driver cannot say whether it ended.** That die gets no further call, since freeing memory a kernel may write to is worse than leaking it. A `Withheld` names each thing it kept. The other die is released. A die that was late but ended in time to be released has a `Late` and no `Withheld`.
- **The driver returns something that cannot be new.** A null, a context or module the request already holds on either die, or an address inside one of the die's buffers is refused. It is not used or given back, so nothing is released twice. If something real was behind it, closing the context or ending the process returns it. A context and a module may share a number.
- **A copy comes back short.** Each host copy starts out wrong in every byte, so inputs and guards show any byte the driver left out. The output is read twice over opposite copies, and a byte left out both times differs between them.
- **The kernel leaves part of the output out.** The output buffer starts out as words that cannot be a right answer. It is read back once before the launch, because otherwise a failed write could leave an earlier answer there. In a swap every byte left over is noticed. In an FP32 word the upper half is.
- **An input is not finite.** A pointwise `scale` or `x` that is infinite or NaN is refused before any driver call, as in [the runtime's session](../../runtime/session.blood).
- **After any fault** the pair answers `Quarantined`, and so does every other pair of the process, through `Driver.quarantine()`. That comes after the last release. Start a new process. This is stricter than [the runtime](../../runtime/README.md), which keeps going after some faults.

Two dies can return the same address. A buffer is only usable by the side that allocated it, matched on die, request, address and size, before the driver hears of it. No driver call names two dies, so there is nothing that could copy between them.

## Connecting a real driver

I chose one thread that polls two contexts. The strongest alternative is one worker process per die. That isolates a crash, but needs shared memory, a second supervisor and a commit step between processes. One thread keeps every interleaving replayable, and a fault ends the process anyway. Switch if a blocking copy on one die is measured to hold up the other, or if one die can hang calls to both.

A layer over [the launcher's binding](../../driver/cuda/cuda.blood) has to do this. Nothing below has been built.

| Service call | Driver API | In the binding today |
|---|---|---|
| every call with a `Place` | `cuCtxSetCurrent` first. Creating the second context makes it current | **missing** |
| `traits` | `cuDeviceGetAttribute`: capability, block and grid limits, PCI domain, bus and device | attribute call yes, PCI and grid constants missing |
| `open`, `close` | `cuCtxCreate_v2`, `cuCtxDestroy_v2` | yes |
| `load`, `unload` | check the image against its manifest, then `cuModuleLoadData`, `cuModuleGetFunction`, `cuModuleUnload`. `Module` may be the `CUmodule`, or any number of the layer's own that is not 0 and never repeats across dies | calls yes, manifest no |
| `alloc`, `free`, `write`, `read` | `cuMemAlloc_v2`, `cuMemFree_v2`, `cuMemcpyHtoD_v2`, `cuMemcpyDtoH_v2` | yes |
| `launch` | `cuLaunchKernel` with one pointer per `Cell`, stable until it returns | pointwise only |
| `finished` | `cuStreamQuery(0)`: success is `true`, not ready (600) is `false`, anything else is refused. Refusing "not ready" would leak a healthy die | **missing** |
| `quarantine`, `quarantined` | the binding's own latch. The layer must not latch by itself in the middle of a request, since that would refuse the releases | yes |

A layer that turns a call down without making it says −1, as the runtime does. That is safe for `launch` too: the coordinator asks `finished`, hears that the context is idle, and releases.

`Watch` is the supervisor's stop signal, a monotonic clock and a short sleep. The coordinator cannot bound a driver call that never returns, so the supervisor still has to be able to kill the process.

## Checking it

`experiments/dual/check.sh` compares the expected results with those of [golden.py](golden.py), then checks, lints and tests on a disposable copy with no network. Home, cache and store start empty each time, because Blood 0.0.19 can return the binary of another source when builds share a cache.

**Not shown here:** speed, real timing or real error behavior, that any image loads, or that both dies accept these launches. The fake runs a kernel's memory accesses at the moment it finishes, so a race inside a kernel would not show, and nothing in it runs in parallel.

**Known limits:**

- A kernel that writes only the upper half of an FP32 word is not noticed. The K80's store instructions write whole words.
- A launch that failed counts as ended once `finished` says the context is idle. That a real driver answers so only when the kernel cannot start any more is an assumption.
- After a refused `write`, buffers are freed without asking whether an earlier copy still runs, as in the runtime.
- The checks cost two extra reads of the output for each die. A clean pointwise request makes 42 driver calls. Nobody has measured what they take.
- One thread serves both dies, so a blocking read on one delays the next look at the other.
