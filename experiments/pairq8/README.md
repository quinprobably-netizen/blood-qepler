# pairq8

One Q8 reduction on two dies: a coordinator, two [q8bind](../q8bind) workers, and either the whole result or none.

**Everything here is a simulation on the CPU.** The workers are the real `q8worker` of that folder, but the driver under them is q8bind's fake. No kernel code runs, and neither a result nor a time says anything about a K80. `q8worker` refuses any other library, so this can't touch a card by accident.

```
pairq8 WORKER INPUT COUNT FIRST DIE LIMIT RESERVE OUT
```

INPUT holds every panel. The first FIRST vectors go to ordinal DIE, the rest to the other one. OUT is made by the run and gets one file, `result`, or none. One line of JSON says what happened. Exit status 0: committed. 1: no result. 2: nothing was started, for example because the clock can't be read. 3: a process outlived SIGKILL, and `alive` has its number.

## What it does

| Step | Rule |
|---|---|
| Before anything starts | The cut must be one of `q8.cut`'s four. The file must have exactly 212,992 or 108,160 bytes. It is read once, and both workers and the digest get those bytes. The reference result is worked out, and a request that it can't judge (a sum that isn't finite) is refused |
| PREPARE | Both workers start, each with three pipes of its own and nothing else. The input goes out in as many writes as the pipes need (65,536 bytes fit at once), so a worker that doesn't read holds up nobody |
| READY | One line in the protocol's exact spelling, with a PCI address that can exist and a digest of 64 lowercase hex digits. It must be about this half and this coordinator's own digest, come after the whole input, and have nothing behind it |
| GO | Only when both lines are good and name different PCI addresses. Before each of the two writes comes a look at stop signals, the clock and every worker that has no GO yet. One that has closed its stdin or stdout, or still has input in its pipe, gets none, and then neither does the other. If the first one fails, or time runs out between them, the second isn't made |
| Result | Named length, named digest, end of file, exit status 0 and an empty stderr, from both |
| Commit | Only after both have been waited for and their process groups are gone. The joined bits must equal the reference. They go to `.part`, are flushed, and after a last look at signals and clock `.part` becomes `result` |

## Time

There is one deadline: LIMIT after the start, on CLOCK_BOOTTIME, which goes on while the machine sleeps. What differs is what may still happen before it:

| Who | Has until | Why |
|---|---|---|
| The two GOs | LIMIT − RESERVE | A kernel can't be taken back, so none starts without the time to finish |
| A worker without GO, once the run is lost | 1 s more, but not past LIMIT | It has launched nothing. It sees the end of its stdin and gives everything back |
| A worker with GO | LIMIT, also when the result is lost already or a stop has come | Its die may be in the middle of a kernel |
| What a worker leaves behind, in another session too | 1 s after the end of that worker was seen | The coordinator adopts it and kills it. It holds the pipes and nothing else |
| The result | LIMIT | |
| The kernel, to finish a SIGKILL | 1 s | Then the verdict is `stuck` and says which process |

So the coordinator is over by LIMIT + 1 s. Choose RESERVE for one launch, copy and release, and at least 1 s so that a call-off just before it still has its second.

## Faults

`faults` has the first fault of each worker and the pair's own, in the order in which they happened. A thread of its own dates pipes, ends of workers and stop signals, also while the coordinator is busy or stopped. A fault wasn't there at `after`, and it was at `by`. The earliest upper bound gives the verdict. When two faults compete on one worker, its interval covers the earliest possible start and the earliest proven fault. A single pipe read can include later bytes than the ones that first made the pipe readable. Later ones may be its consequences: a worker that is called off says so on stderr and ends with 3. `ordered` is false if the first two overlap, which means "not known". Deadlines have their exact time.

SIGTERM, SIGINT and SIGHUP stop a run at any point. One that arrives after the last look changes nothing.

## Why it has its own reference

A digest only shows that a result wasn't damaged after it was named. A worker, or anything between it and the coordinator, that changes a bit and names the result again passes every check of the protocol. [two.sh](../q8bind/two.sh) commits such a result, and also one from two workers that were given the same wrong input. The reference costs one CPU sum of the whole input. With real cards that defeats their purpose, so there it would have to be a sample or a second run, and rehashed errors would get through in between.

## Try it

Everything runs in bwrap, without network or devices, in a disposable copy.

```bash
./check.sh drill --dev 0          # check, lint, unit tests and the first part of the drill
./check.sh drill --dev all        # with the second part, which waits for hangs. 758 attempts. `--release` optimizes
./check.sh control                # a development build, and every group that the mutants need
./check.sh mutants any-input      # break one rule and see that the drill notices. `0 1` takes all 56
```

[test/drill.py](test/drill.py) compares each attempt with things the coordinator never sees: the fake driver's logs, the processes left, and a result worked out twice, by `validation/panels.py` and in whole numbers without an FPU. [test/stand_in.py](test/stand_in.py) sits between the coordinator and a real worker and changes, delays or ends things. [test/trip.c](test/trip.c) is preloaded into the coordinator alone, to hit a moment such as the one between the two GOs. [campaign.py](campaign.py) runs all of it and takes out one rule at a time.

## What it can't do

- **GO isn't atomic.** One die can run alone if the other fails right then. That costs time and nothing else.
- **q8worker has no clock.** GO is sent in time, but a worker that is stopped with it in its pipe launches when it goes on, if it isn't killed first.
- **PCI addresses are the workers' own word.** Two different ones that are both wrong are believed. The three attribute numbers behind them haven't been compared with CUDA 11.4's `cuda.h`.
- **A release that lies isn't noticed.** The end of the worker returns the memory.
- **If the coordinator itself is killed, a helper that hangs stays.** Its workers see the end of stdin and end, unless they hang too. Only the PID namespace covers this, so run it in one.
- **Nobody can tell whose an orphan was.** When one worker's second is over, an orphan of the one that still runs dies too. `q8worker` starts nothing.
- **It relies on the order in which Blood 0.0.19 opens its pipes** to tell stdout from stderr. The group `order` goes red if that changes.
- **No test reaches the path for a second worker that can't be started.**
- **`result` may be lost in a power cut** after the exit status, since the directory isn't flushed. It can't be there in part.
- **A coordinator killed right before the rename leaves `.part`** and no `result`.

The earlier 742-attempt drill and its 56 planted changes passed on 25 December 2026. Sixteen additional attempts check competing faults, including a stop between two writes that arrive in a single read.
