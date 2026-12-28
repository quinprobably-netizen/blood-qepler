# What didn't work, and why

Sixteen mistakes we made while building compilers, launchers, and safety harnesses for the Tesla K80, written for someone who knows C but has never worked on Kepler.

## 1. Treating control-word cycle counts as kernel speed

- **We thought:** Adding up the stall-cycle fields along a kernel's slowest path would predict run time on the card and rank versions offline.
- **What happened:** On a real K80 die, two sum loops expected to differ by 44 µs actually differed by 1 µs, and our loop took less time than the CUDA version of it despite counting more stall cycles. Memory waits dominated the loop, so paper cycles missed the gap by a wide margin and got the winner backward.
- **Do this instead:** Use paper cycle counts only as a rough filter. Focus on memory paths and how many loads are in flight, and decide speed only by timing on the card.

## 2. Timing across the L2 cache boundary and assuming one fixed clock

- **We thought:** Subtracting a larger single-warp sum from a smaller one at one assumed clock would isolate loop cycles, and dropping the warm-up round from an even count stayed fair.
- **What happened:** The K80's L2 cache is 1.5 MiB, so the larger sum spilled to main memory while the smaller stayed in cache. The card's clock also swings from idle to boost between calls, and an odd count of kept rounds broke position balance.
- **Do this instead:** Pair two sizes on the same side of the 1.5 MiB L2 limit, poll GPU clocks during every call, and choose round counts that stay balanced after dropping round 0.

## 3. Dividing "% faster" by the faster kernel's time

- **We thought:** Dividing the time difference by the reference kernel's time always gave "% faster" in a timing report.
- **What happened:** Whenever the reference kernel took less time, dividing by its smaller denominator inflated the percentage and could even exceed 100%.
- **Do this instead:** Always report time saved as a share of the slower kernel's time, alongside raw microsecond differences and a 99% interval.

## 4. Letting a control-flow prover trust warp checks, dead code, and public structs

- **We thought:** Checking that all threads in a warp took the same branch, checking reachable blocks from entry, and hashing finished sections was enough to reject broken programs.
- **What happened:** Independent reviews broke earlier provers in four ways: branching by warp number deadlocked block-wide barriers, unreachable code skipped every check, splitting a 64-bit pointer into two 32-bit reads bypassed alias checks, and public struct fields let callers forge a "proven" result.
- **Do this instead:** Separate warp-wide uniformity from block-wide uniformity, check every reached block from entry, forbid mixing 32-bit and 64-bit reads of the same parameter, and keep proof constructors private.

## 5. Dropping load waits across branches and register overwrites

- **We thought:** Merging loaded-register sets at branch joins and replacing a register's ready time on each new write kept stall waits safe across loops.
- **What happened:** Reviews built two-path programs where using one path's load dropped the 32-cycle wait directly before the other path's first use (even though an earlier instruction still waited), and where a quick `MOV` into a loaded register pulled its ready time backward. Visiting unreached blocks also made wait lengths depend on block order.
- **Do this instead:** Track loaded registers per incoming path, only ever move a register's ready time forward, and leave unreached blocks empty until an edge reaches them.

## 6. Confusing registers per SMX with registers per thread block

- **We thought:** GK210's 131,072 registers per multiprocessor was also the limit for one thread block, and multiplying threads by registers checked whether a launch fit.
- **What happened:** Both CUDA's occupancy header and the real driver enforce a per-block limit of 65,536 registers, allocated in warp-and-partition chunks. The naive formula admitted thousands of impossible launches.
- **Do this instead:** Enforce 65,536 registers per block separately from the multiprocessor total, rounding warps up in fours and registers up in eights per thread.

## 7. Forgiving "plain" driver errors everywhere and checking signals before readback

- **We thought:** Several ordinary CUDA error codes could safely skip process quarantine at any step, and checking for `SIGTERM` before verifying read-back bytes was clean.
- **What happened:** Seeing errors like `NO_DEVICE` or `OUT_OF_MEMORY` mid-request means driver state is already broken, not safe to reuse. Checking `SIGTERM` first also masked a silent zero-byte readback and left the process unquarantined.
- **Do this instead:** Quarantine and exit the process on every driver error except narrowly expected pre-context failures, and verify read-back buffers before yielding to non-fatal stop signals.

## 8. Letting verifiers share builder code or pass empty loops

- **We thought:** Green test suites proved our binary splicers, driver bindings, and session scripts were sound.
- **What happened:** One verifier imported the builder's own splice code (hiding any shared splice bug), and its module-check helper missed 9 of 10 injected binary bugs. Elsewhere, loops over empty fixture tables passed all tests, and deleting five core safety gates still left the offline suite green.
- **Do this instead:** Write checkers with zero shared code, assert exact iteration counts, and run mutation suites that remove one rule at a time and require its named test to fail.

## 9. Shipping a kernel that drew too much power and misguessing chunk rests

- **We thought:** A wider kernel doing 15% less work would speed up paced runs, and adding extra rest after another hot kernel would match a single-segment forecast.
- **What happened:** The wider kernel raised power up to 18% above idle and pushed die 1 past our peak limit, wiping out its gain at equal power. Meanwhile extra rest cost more than twice our forecast because the runtime drained two segments per chunk instead of one.
- **Do this instead:** Measure watts alongside time, reject kernels whose power jump erases their speedup under a cap, and check actual chunk drain counts in logs before forecasting rest cost.

## 10. Trusting file hashes and standard archive parsers to catch bad records

- **We thought:** Checking SHA-256 digests and parsing tarballs or JSON logs with standard libraries would catch corrupted evidence and packages.
- **What happened:** Reviews slipped 30-second runs past a 10-second run limit, out-of-order logs past timestamp checks, tab-separated `git` replace refs past repository checks, truncated `.deb` tarballs past Python's `tarfile` (which treats a corrupt second header as normal EOF), and damaged session records past a verdict script.
- **Do this instead:** Check exact event counts and causal timestamp order, read compressed streams all the way to EOF rejecting trailing garbage, and test every checker against deliberate record corruptions.

## 11. Running fault-injection tests with network and real drivers in reach

- **We thought:** In-code mocks and an approval file were enough to keep automated tests off a real GPU.
- **What happened:** A mutation test intentionally deleted the preflight check and wrote its own approval file, opening an unapproved session on a live card.
- **Do this instead:** Run every test, fault drill, and mutation suite inside a network-isolated sandbox (`bwrap --unshare-net`) with SSH agents unset and real driver libraries masked, and never let a test create a live approval.

## 12. Putting guard leases on a busy local disk and relying on one watchdog

- **We thought:** Writing leases and sensor logs to a local disk and running one watchdog process enforced a 500 ms telemetry timeout.
- **What happened:** Under heavy load, disk writes stalled for over 3 seconds—triggering false timeouts and expiring leases during clean shutdowns—and killing the watchdog left the worker running until its own timeout.
- **Do this instead:** Keep leases and stop files in RAM (`$XDG_RUNTIME_DIR` or tmpfs), and pair the watchdog with a kernel death signal (`PR_SET_PDEATHSIG`) plus an independent hard wall-clock timer.

## 13. Assuming open-source `nouveau` could drive GK210 without `libcuda`

- **We thought:** A thin `nouveau` ioctl adapter could submit work directly to the K80 without NVIDIA's closed `libcuda.so.1`.
- **What happened:** Linux 7.4-rc7 `nouveau` rejects GK210 (`0xf2`) outright and silently unstalls compute faults without killing the channel. Our offline mock also hid overlapping virtual-memory binds that produced stale outputs.
- **Do this instead:** Stay on NVIDIA driver 470 and `libcuda.so.1` unless a read-only `ioctl` trace of driver 470 justifies building a direct `/dev/nvidiactl` client.

## 14. Cleaning up before fetching the logs, and reloading after faults

- **We thought:** A recovery script could delete the scratch directory first and then check health by running the workload again, and early runners automatically reloaded the workload after a guard trip.
- **What happened:** Deleting the directory first destroyed `abort.json` and sensor logs after a real trip and could still exit `0`, while a watchdog lock bug on fewer than two sensor readings (or a pre-launch limit hit) left orphaned polling processes running.
- **Do this instead:** Always fetch every log before removing any folder, treat any present or unreadable abort file as a hard failure that skips post-checks, and never restart a workload automatically after a fault.

## 15. Leaving out a barrier that two simulators couldn't see

- **We thought:** Two independent interpreters gave the same result for a test kernel, so that result was right and the card had to match it.
- **What happened:** In Session 7, 512 of 1,024 numbers from the card differed from our file, and the card was right (measured). Each warp read its neighbor's numbers from bytes 0 to 2,047 of shared memory and then wrote its sums to bytes 0 to 1,023, with no barrier in between. On the card, every warp had read before the first one wrote. Both interpreters ran one warp after another, so the first two warps overwrote what the last one still had to read. They took the same order, so they agreed on the same wrong numbers.
- **Do this instead:** Put a barrier between the two, or give the sums their own bytes. The card's right result was luck of timing, not proof that the kernel is sound. Then check in three ways that don't share the mistake: stop the simulator at any **clash**, where one warp writes bytes that another reads or writes without a barrier in between; run the warps in a **second order**, last to first, and compare; and work out the **right results by hand** from the input and the task, without running the kernel.

## 16. Predicting a kernel's time from its issue slots alone

- **We thought:** On a full SMX the schedulers are the limit, so the kernel with fewer issue slots takes less time.
- **What happened:** Slots are only the least time a kernel can take. In Session 7b a loop with conversions from bytes took 215.3 µs where its slots need 146.7 µs, because the converter was the limit (measured; slots counted). Whole kernels miss their slots for another reason as well: too few warps are resident to fill each other's waits (guess, from our models). A fuller count didn't save us either. It added up instructions, second register reads, and waits as if nothing overlapped. For two kernels of our own it came close to the measured time, but for a compiled kernel with the same job it was about 45% too slow (measured against counted). On paper ours won clearly. On the card they lost by a little. That comparison isn't in [sessions.md](sessions.md), because its kernels aren't part of this release.
- **Do this instead:** Work out how many blocks fit by registers, shared memory, warp slots, and block slots ([card.md](card.md), "Warps in flight"). Time one block alone and divide its cycles by the slots of one warp, which says about how many warps a scheduler needs. If fewer fit, make room for more or shorten the waits before you save slots, and let a full-die timing decide. A lead on paper says little about who wins, because the same count can be right for one kernel and far off for the other.
