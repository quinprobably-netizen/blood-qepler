# One request, two processes, one result

One 513-lane pointwise request is cut into 257 + 256 lanes. Each half runs in a process of its own, against a fake CUDA library, and the joined result is published only if both halves finished cleanly and every bit agrees with an independent CPU calculation.

**This is a simulation.** "Die" means a process with [the fake library](fake.patch) loaded as `libcuda.so.1`. The fake checks calls, arguments and memory, and computes the kernel's result in C. It never executes the image. No GPU, NVIDIA library, device node or network is reachable from any process here. Nothing below says how a K80, its driver or its timing behaves.

## Run it

`DIR` and `OUT` have to be new and below `~/.cache/tmp`. Delete them afterwards.

```sh
./pairrun.sh build ~/.cache/tmp/pair                                  # 15 to 45 s, development build
./pairrun.sh run   ~/.cache/tmp/pair dequant ~/.cache/tmp/pair-out    # also offset, unsigned_weight, unsigned_offset
./pairrun.sh drill ~/.cache/tmp/pair publish oracle twins             # some groups, `drill DIR list` names all
./pairrun.sh tests ~/.cache/tmp/pair                                  # check, lint and Blood unit tests, 22 s
./pairrun.sh mutants ~/.cache/tmp/pair plan                           # or parent, worker, or single names
```

`run` ends with 0 if a result was published, 1 if the request was refused, 2 if it was stopped or late, 3 if a process could not be killed, and 64 if nothing was started. `OUT` holds `joined.f32` (only after success), `record.json` and each die's driver log. SIGTERM, SIGINT and SIGHUP stop the request, and the record is still written.

On a busy machine the whole drill took 102 s and an earlier set of 70 mutants about 9 minutes, both with a development build. Every process has 512 MiB of data at most, and one compiler runs at a time. The drill needs room for about 2,500 processes, because as PID 1 it leaves the ended ones in the table. With a limit of 1,024 it stops with `Can't fork`. The sources that belong to other folders are pinned in [frozen.sha256](frozen.sha256), checked before every use.

## How a request runs

| | Parent ([parent.py](parent.py)) | Each worker ([worker.blood](blood/worker/worker.blood)) |
|---|---|---|
| Split | asks the Blood planner for two halves, then the CPU oracle for the answer. What the oracle cannot check is not run | |
| PREPARE | starts both workers, sends each its half and the bytes that its output holds before the launch | checks the image's digest, asks for the PCI address, opens the context, loads, allocates, copies in, reads **every staged byte** back and compares, guards included |
| READY | believes none that comes before the worker has taken all of its request. Compares each digest with the request's own bytes, refuses equal PCI addresses | has sent its PCI address and the digest of its staged inputs, and waits |
| GO | for each die in turn: looks for faults, a stop and the time once more, and whether **every die without GO** could still use one. Then sends this die's GO. The first one that cannot go out ends the request | checks the run and the die, and last of all the time, then launches and waits |
| DONE | waits for both results **and** both exits with 0 | copies the output back twice, checks guards and output, gives everything back, then sends the result |
| Join | asks the planner to join, compares all 16,416 bits with the oracle's, waits until no process of the request is left, looks at the stop and the clock once more, publishes | |

There is one clock and one deadline. Every time is `CLOCK_BOOTTIME`, which counts while the machine sleeps, and PREPARE carries the deadline as a point on it. A slow start of a worker does not move it.

Any fault, stop or missed deadline ends every process, the planner too, and publishes nothing. A worker without GO gets ABORT and cleans up. One with GO gets 0.3 s to finish, because a launch cannot be taken back. Whoever is left is killed together with its namespace, and the parent waits for what that leaves behind. `joined.f32` appears whole and never replaces a file.

Blood decides where to cut ([plan.blood](blood/plan/plan.blood), on the signed-off `split`), what the messages look like ([wire.blood](blood/wire/wire.blood)), and everything a worker does, through the unmodified [session](../../runtime/session.blood). Python starts and kills processes, watches the clock and pipes, and compares with [validation/pointwise.py](../../validation/pointwise.py).

### Ready for GO

READY was true when it was sent. So right before each GO the parent looks at every die that has none yet: its process still runs, nothing of the request is left unread in its input, its input still has a reader, and it has said nothing, not even half a line, and closed nothing since READY. If one of them fails this, no further GO goes out.

**One GO can still be alone.** Two writes to two pipes are not one step. Die 1 can end between its last look and its own GO, and then die 0 has launched for nothing. The record says so: `go` is `none`, `partial` or `both`, and each die has its own `go`. Nothing is published unless both have it.

### What happened first

The deadline is exactly `until`. A worker dates its own faults. The parent dates what it sees for itself, the end of a process and a stop, when it is **first seen**: a second thread does nothing but wait for those, so a parent that is busy or asleep does not date them late. That holds for a worker found dead at its GO too. What the parent finds wrong counts from then.

The verdict is the earliest of all these, settled after both pipes were read to the end. A fault from before the deadline or the stop gives `refused`, a stop from before the deadline `stopped`. The deadline wins a tie. Once `joined.f32` has its name, nothing changes the verdict any more.

### The output and its two copies

Before the launch each byte of the output differs from the right one in 2 to 6 bits, and so does its opposite. The parent chooses these bytes anew for each request. The worker reads them back before READY.

Afterwards it copies the whole allocation back twice, both guards included. The first copy goes over the opposite of what was sent, the second over the opposite of the first. A byte that the first copy leaves out is then no right answer and no right guard. One that the second leaves out differs from the first. The drill leaves out each of 1,536 bytes, guards and data, in each of the two copies.

### Held back, or perhaps launched

The session counts a kernel as running from the moment it asks for the launch, since after the call nobody can tell. The worker waits for GO between the two. So [worker.blood](blood/worker/worker.blood) keeps them apart:

| What happened | Synchronize | Releases | Quarantined |
|---|---|---|---|
| Held back before `cuLaunchKernel`: ABORT, too late, wrong order, nobody reads | none, nothing runs | all five | no |
| The look at the PCI address or at the staged bytes got a driver error | none | all that is held | if CUDA wants a new process (700, 702, 714 to 719, 911) |
| `cuLaunchKernel` was called, whatever it answered | always | all five if it succeeds, none if it fails | if it fails, or after one of those codes |

`withdraw` does the first by setting the session's own state back to "never launched". It is the only place where the worker writes to it.

### Why one process per die

This is the coarse design. The alternative sends every driver call through the parent. That would put handles of two processes into one table, although both may be given the same number, and would still need a parent that can kill a hanging call. The coarse design would be the wrong one if a request had to move work between dies after it started.

### In a larger program

`Run` takes over whatever its processes leave behind and ends it. To do that it adopts orphans, and an orphan does not say whose it was. So it **refuses to start** in a process that has another thread or any child, or that handles SIGCHLD. When it ends, the subreaper setting, the signal mask and every descriptor are as they were. It never closes or reads the caller's stop descriptor.

`apart` is for every other caller. It starts one new process for one request, waits for that one and touches nothing else. If the caller ends or is interrupted, the request is stopped and cleaned up. That process is PID 1 of its own namespace, so if it is killed, the kernel ends every worker with it. The caller may have its descriptors 0, 1 and 2 closed. The record is written to `OUT` there too.

`OUT` is opened once and used by its descriptor. If the directory is moved meanwhile, the result and the record are in the moved one, nothing goes to whatever has the old name, and `moved` is true. A listener (`tap`) that raises is not called again and changes nothing. An error in the parent itself gives `refused`, with the traceback in `error`.

## What the record proves

`record.json` starts with `"simulated": true`. Its times are `CLOCK_BOOTTIME` nanoseconds, the same clock as the driver logs, so the two can be compared.

- **Staging.** `ready` carries the SHA-256 of `q`, `x` and the blank output as read back from the die, and the number of bytes compared. The parent checks both.
- **Time.** Each phase, READY, GO, DONE, exit and kill has a time. The event `go` is the decision, `ordered` the GO of one die. `seen` in `exit` is when the end was first seen, `t` when the parent took it in. The drill checks in every attempt that no kernel started before GO and both READYs.
- **First fault.** `first`, see [above](#what-happened-first). The event `halt` keeps what had been heard when the parent stopped. A worker reports its fault before it cleans up, so a release that hangs cannot hide it. `later` has the rest, `cleanup` what the releases came to, or `null` if nobody said.
- **Right bits.** `compared` with `wrong_bits` 0 says that the joined bytes equal the oracle's, and nothing about how they got there.
- **Nothing left over.** The staged output differed from the right one in every byte, the digest in `ready` shows that it lay on the simulated die, and the two copies show that the result was read from there. So no byte of a published result was there before the launch, and none comes from host memory. `replaced` says the same as a number. **With `wrong_bits` 0 it has to equal `bytes`, so it is no second proof.**
- **Not who wrote it.** None of this shows that the kernel ran, that it wrote each byte once, or that it wrote whole words. A stray write of the right value passes. It also needs the right answer *before* the launch, so it does not carry over to a request without an oracle.
- **Same handle, same die.** Both processes get identical context, module and memory addresses from the fake by default. That means nothing, and handles never leave a worker. Equal PCI addresses mean that two ordinals are one die, and the request is refused at the barrier.
- **Nothing stale.** Every request has a new random number, and a line with another number is a fault. So is a line that names a key twice, comes out of order, or has a time that lies in the future, before the line that preceded it, or after GO with a time from before GO. A line of the planner with a key twice is refused too. Processes are never reused. An old answer left in device memory with correct guards looks right even to the oracle, so the worker's read-back before READY has to catch it, and does.

## The images fit both halves

I read the launch layout out of all four pinned images. They take 32 bytes of parameters at offsets 0, 8, 16 and 24, no length, no fixed block and no thread limit, and the only special register they read is `SR_TID.X`. So a half needs only another block width. **All four images are used unchanged**, and the build compares them with [reference.sha256](../../evidence/sm37/reference.sha256).

The limits that follow: a die runs one block, since the code never reads its block number. So a half has at most 1,024 lanes and a request 2,048. The oracle takes at most 1,024 for the whole request, which is the limit here. The code also cannot check its own length: a wrong block width would write past the output, and only the guards could show it, afterwards.

## What this does not cover

- **GO is not atomic.** See [Ready for GO](#ready-for-go). `partial` is honest, and not a repair.
- **What happens inside a box.** The parent sees the box, `bwrap`, and the pipes. `bwrap` holds the same pipes as its worker. A worker that closed its input and runs on, or one that has died while its box has not ended yet, still looks ready. GO then seems to arrive, and the end of the box or the deadline ends the request.
- **A release that lies.** If a call to free, unload or destroy reports success and does nothing, nobody can tell. The result is still right and is published. The end of the process returns the memory.
- **A process that cannot be killed.** A real driver call can block in the kernel. The parent then reports `stuck` after a second. Nothing here can show what a card needs after that.
- **Killing during a kernel.** 0.3 s after a fault or a stop, a worker that has GO is killed. What a real driver and card make of that is unknown. For a card, a worker with GO should get until the deadline.
- **Real PCI addresses.** They are configured here. The attribute numbers 33, 34 and 50 come from CUDA 11.4 and were not checked against a driver.
- **Kernel overlap or speed.** Both simulated kernels run at once, and that says nothing about two dies.
- **The dual coordinator's tagged guards** ([side.blood](../dual/side.blood)). The session's guards are the same for each request. The full read-back before READY, the request number and the oracle take their place.
- **What a store did.** See "Not who wrote it" above. The fake can leave out any bytes of a lane or of a copy, and all of those are noticed. That shows that the checks work, and not that a K80 stores whole words. Without an oracle there are no such bytes to fill the output with, and a check for signaling NaNs as in `side.blood` would have to do.
- **The moment between the last look and the launch.** The worker looks at the clock right before `cuLaunchKernel`. If the system stops it exactly there, the kernel still starts late. The result is then not published.
- **A machine that really sleeps.** The drill runs with `CLOCK_BOOTTIME` 1000 s ahead of `CLOCK_MONOTONIC`, so a mix-up shows. No test puts the machine to sleep during a request.
- **A worker that lies within reason.** Its times are its own. It can place a fault anywhere between its last line, or its GO, and the moment it is heard. A fault from before READY can reach back to the start of its process.
- **A parent that stood still.** If the system stops the whole parent, both of its threads sleep, and an exit or a stop is dated when they wake.
- **A parent killed during publication** can leave a hidden `.joined.f32.HEX.part`. It is never a result.
- **A parent killed while a box starts.** With SIGKILL nobody is left to clean up. Then `bwrap` can leave the first process of its namespace behind. In the sandbox of `pairrun.sh` that ends with the sandbox, and below `apart` with its namespace.
- **The moment between the last look and the name.** The parent looks at the clock and the stop after the file is written and synced, right before `link`. If the system stops it exactly there, the result appears late.
- **A parent that is stopped, not killed.** A worker waiting for GO has no timer. It holds its context until the parent goes on or ends.
- **A slow disk delays the fake.** It logs every call, and on a busy disk one small append can take over a second, which looks like a hanging die. The drill therefore keeps its logs in memory. `run` writes to `OUT`, so give it a generous `LIMIT`.
- **Q8 and swap.** Only the four pointwise kernels run here.

## Q8 has its own coordinator

[experiments/pairq8](../pairq8/README.md) runs Q8 on two simulated dies, in Blood. **This one does not replace it.** The lines here end at 64 KiB, GO carries no peer, the planner knows two of Q8's four cuts, the oracle knows no panels, and a worker with GO is killed after 0.3 s, which the Q8 protocol forbids.

## Tests

`drill.py` runs as PID 1 of an empty namespace and compares the parent's record with the fake's own log, which the parent never reads. Among the groups are

- every one of the 32 driver calls failing before and after its work, doing nothing, or never returning, on each die, and every code after which CUDA wants a new process,
- bytes left out by the kernel, by the read-back and by each copy of the output, guards too, and every single wrong bit in all four results,
- faults, exits, stops and the deadline in every order, with a parent that sleeps through them (`order`),
- dies that end, close a pipe, go deaf or say more between READY and GO (`ready`),
- full disks, moved directories, listeners that raise and interruptions at each stage, with the record and the directory compared each time (`ends`), and a caller with children, threads and signals of its own (`apart`).

Each of 83 mutants takes one rule out of the parent, the worker or the planner, and names the group that has to notice. It counts only if a check of that group fails, not if the drill breaks off. What ran, and with which result, is in the notes of the version that you have.
