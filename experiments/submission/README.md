# One submission, from memory to published output

Plans everything around the six launch words of [dispatch](../dispatch/README.md), follows one submission until its output may be published, and tries both against a simulated card. All of it is numbers. There is no channel, driver call, device or mapped memory, and nothing here shows that a K80 accepts a word of it.

    submission code|bank|descriptor|q|x|commands KERNEL LANES
    submission blocks KERNEL LANES
    submission rehearse KERNEL LANES
    submission lose KERNEL LANES

| File | Holds |
|---|---|
| [plan.blood](plan.blood), [methods.blood](methods.blood) | `plan`: checks nine blocks of memory and writes the 102 command words: 90 of setup, the frozen 6, a fence of 6 |
| [host.blood](host.blood) | `Host`: which submission may publish, and which memory is free. It performs nothing, the caller reports |
| [card.blood](card.blood) | A card made of the assumptions below. It gets only bytes: commands, descriptor, bank, code, inputs |
| [rehearsal.blood](rehearsal.blood) | Wires the two together, with the launch that `dispatch` serializes |

## The connection to the existing bytes

`rehearse dequant 257` calls `dispatch.dispatch` for the bank, the descriptor and the launch words. Bank and descriptor go into memory as they are, the launch words become words 90 to 95. The card fetches its commands from memory, finds the descriptor by the address in word 91, reads it with `dispatch.read`, takes the arguments from the bank, compares the 192 bytes at the entry with the kernels of [sm37](../../sm37), computes, waits, and writes the fence. The CPU sees the fence, reads the output and gets the same bits as [a separate calculation](reference/outputs.py).

For all four kernels at 1, 33, 257 and 1,024 lanes, descriptor, bank and launch words have the digests of [the launcher](../dispatch/expected.sha256).

## Idle is not complete

`SERIALIZE` makes the card's front end wait. No memory changes, so the CPU cannot know. The fence is a separate command behind it that writes the submission's number to host memory. The tests take each away:

| Commands | What happens in the model |
|---|---|
| Both | The fence arrives after the output |
| No fence | The engine goes idle and nobody ever hears of it |
| No `SERIALIZE` | Nothing changes: the fence waits for idle by itself (`RELEASE_WFI`) |
| No `LAUNCH` | The fence arrives all the same. It says that the card came past, not that a kernel ran |
| No `SERIALIZE`, and a fence told not to wait | The fence overtakes the kernel, wrong bytes would be published |

The row without `LAUNCH`, and kernels that trap, are why `publish` also asks whether the card faulted. "Nobody asked" is a refusal. A fault of this context ends the submission, whatever else is wrong with the reading: a short or misplaced read is no way back to a second try.

## What the host insists on

- A ticket is die, context, generation and submission number. Every report names where the CPU looked: context, address and allocation. Any difference is a refusal. Without the allocation, output from before a reuse would pass for new output at the same address.
- A number is used once per process, across dies and contexts. It never starts over. 0 means "not yet" and has to read back before the doorbell. The number has to match exactly. "At least" would accept a stale one.
- `launch` hands out the doorbell and counts the submission as running in one step. A CPU that dies in between leaves nothing that looks free.
- Only an attached context moves on. What was filled or armed when it went away can be released, never armed or launched. `attach` knows one generation of each die and context at a time and never repeats one, and `admit` lets each have one submission on its way. So at most one submission for each die and context counts as at the card.
- Before the doorbell the host asks for each written block once and compares it.
- `publish` runs the read itself, after the fence, so bytes from before cannot get in. It succeeds once.
- Memory comes back before the doorbell, or after fence and readback. Otherwise it is quarantined for the life of the process: unclear doorbell, deadline, interruption, lost context, foreign number, fault. A late fence changes nothing.
- No two submissions hold the same allocation, whatever the address, role or die. Within a context, blocks do not share a page either. A published submission holds its memory until it is released, and the next one can already run beside it.

After quarantine a context takes no more work. `detach` and `attach` give a new generation, which needs other memory.

## Where the requirements come from

Mesa 22.3.6 below `src/gallium/drivers/nouveau/nvc0`, pinned by [these hashes](../dispatch/reference/upstream.sha256). "Mesa does it" is no proof that GK210 needs or takes it.

| Requirement | Source |
|---|---|
| Class `0xa1c0` on subchannel 1 | `nve4_compute.c:61-64,90-91`, `../nv_object.xml.h:207,226` |
| Stack address, then size and mask twice | `nve4_compute.c:93-109`, `nve4_compute.xml.h:172-192` |
| Stack for 64 warps in every unit, in steps of 0x8000, all of it in steps of and on 0x20000 | `nvc0_screen.c:910-923`. The size per thread and the call stack come from the descriptor's own words 45 to 47 |
| Share of one unit: that total divided by the units, rounded down to 0x8000 | `nve4_compute.c:101-102,106-107`. For one, two or three units it can be more than the size before the last rounding |
| Less than 1 MiB for the local memory of 32 threads and their call stack | `nvc0_screen.c:910-915`. A limit of Mesa's software, `StackTooLarge` here |
| Units reported by the kernel driver | `nvc0_screen.c:1334-1346`. We refuse more than 16, what Mesa assumes where the driver cannot say (`:1342`) |
| 256 mapped bytes behind the code | `nvc0_screen.c:963-966`. A workaround against page faults |
| Windows at 0xff000000 and 0xfe000000 | `nve4_compute.c:117-120` |
| Code base, which `PROGRAM_OFFSET` counts from | `nve4_compute.c:122-124` |
| `0x310` = 0x400, 64 writes to `0x248`, `SERIALIZE` | `nve4_compute.c:134-135,147-156`. Meaning unknown |
| Flush constants | `nve4_compute.c:213-214,565-566` |
| Flush code. Ours: Mesa sends this on the compute subchannel only after evicting programs, otherwise a barrier through the 3D class | `nve4_compute.xml.h:254-257`, `nvc0_program.c:937-941,955-956` |
| Fence: address, number, release, interrupt, on subchannel 0 | nouveau in Linux 7.4-rc7, `nvc0_fence.c:35-55`, which `nouveau_drm.c:507-512` picks for Kepler's channels. Each field: `nvhw/class/cl906f.h`, `RELEASE_WFI_EN` and `RELEASE_SIZE_16BYTE` are 0 |
| Fence in mapped, coherent host memory | `nvc0_screen.c:1112-1120`, read at `:878`. nouveau puts its own on the card and falls back to this (`nv84_fence.c:214-222`) |
| Descriptor in host memory | `nve4_compute.c:857` |
| Every block referenced until the card is done, old ones too | `nve4_compute.c:857,928`, `nvc0_screen.c:928-933,951-956` |

[setup.sh](reference/setup.sh) compiles Mesa's own setup and launch lines and compares words 0 to 95, and compiles nouveau's own fence function for the last six. Only the added code flush differs. [stack.sh](reference/stack.sh) does the same for the stack sizes, the share of each unit from 1 to 16 units and the limit, also for kernels with local memory that we do not have. [commands_tests.blood](commands_tests.blood) spells the words out once more by hand, for two sets of addresses, and shares no number with `methods.blood`.

Left out of Mesa's setup: texture tables, the texture bank index and sample positions (`nve4_compute.c:137-145,158-193`). These kernels use none.

## Assumptions nobody has checked

The first is the one that matters most. With it switched off, the same host publishes wrong bytes. Two tests go all the way there. "late output" also shows the old output landing in the next submission's input, after that was read back and armed. "straight road without order" tries every order and reaches four broken rules: completion too early, a card that writes to memory nobody keeps for it, bytes that no submission computed, and the output of the submission before.

1. **The fence becomes visible to the CPU after everything the kernel wrote.** The descriptor asks for both system barriers (`cla0c0qmd.h:100-105`), which is a name, not a promise.
2. The channel's release does in host memory what nouveau's does on the card, and `RELEASE_WFI` waits for compute as it does for everything else. nouveau gives buffers back on the strength of the same six words.
3. The card drops the caches that the descriptor names. Our flush command names code and constants, like Mesa's two. New inputs at old addresses rest on the descriptor's bit 253 alone, see the test "flush without the descriptor".
4. GK210 takes class `0xa1c0` and this setup, and takes it again with every submission. Mesa sends it once.
5. Code, bank and inputs may lie in host memory. Mesa puts code and constants on the card.
6. The number is the first of the 16 bytes that the fence writes. nouveau reads that word too (`nv84_fence.c:106-111`). Nothing we have says what the other 12 hold, and nobody reads them.
7. Something can tell whether the card faulted, after the fence. Mesa's lines name only a debug trap handler (`nve4_compute.c:195-211`).
8. A doorbell reply of `NotCalled` is true, and the caller reports the die, context, generation and allocation it really used. A doorbell is a plain value, and nobody rings one twice. The host cannot see any of this.
9. A die has 13 units. From memory, not from a file here. The caller has to ask the driver.
10. After the process ends, the kernel driver does not hand its memory on while the card may still write.
11. Every `detach` and `attach` gives a new address space and a new channel. The host may give the next generation the addresses of the one before, while that one is quarantined and perhaps still running.
12. A trap or a hang stays in its own channel and doesn't reset or poison another context on the same die.
13. When memory is released and its addresses are used again, the driver has already dropped the old translations from the card. We send no command for that.
14. Pages of 4 KiB are fine enough to keep two allocations apart. Kepler also maps in 64 and 128 KiB, and the kernel driver may round sizes up.
15. What the CPU wrote and read back has reached memory in the order in which the card may read it. We model no write combining and no PCIe ordering.

A first submission of our own on the card has to measure 11 to 15 as well. The three facts taken over with `dispatch/` and `sm37/` (SASS version `0x30`, bank size in steps of 512 bytes, unit mask `0xff`) belong on that list too.

Not modelled: the ring and doorbell formats, a queue of several doorbells (a second one stops the simulated card), real cache lines (ours are 128 bytes, a guess), page tables, interrupts, other clients on the card, resets, clock or power.

## Two choices

**Fence by the channel's own release, not by the compute class or the descriptor.** Until now the fence was the compute class's `QUERY_GET`. Its flag `SHORT` is known only from the 3D class, and Mesa sends that class's fence with two more fields that the compute header does not name. The channel's release needs no class, every field of it has a name, and the kernel driver relies on it for every buffer. The descriptor can release a semaphore itself (`cla0c0qmd.h:62-67,157-179`), but that changes the 256 frozen bytes and `dispatch.read` would refuse them. If assumption 1 or 2 fails on a card, this is the next thing to try.

**Host memory for all but the stack.** One way to make bytes visible in each direction, and no copy commands that need their own ordering. It is slower than Mesa's uploads. If the card refuses to fetch code from there, upload code and bank through `UPLOAD_EXEC` before the flush.

## Checks

    experiments/submission/check.sh                 # a minute or so, unoptimized. MESA=dir and KERNEL=dir compare with Mesa and nouveau
    experiments/submission/check.sh --inputs DIR    # also collect what release.sh needs

Every step runs in [box.sh](box.sh), without network or devices.

[interleavings_tests.blood](interleavings_tests.blood) goes through every order of two submissions, one lost context, lost and unclear doorbells, a half-finished fill and a card that takes its time: 7,294 states, and 3,603 with a kernel that traps. It calls the real `Host`. Old tickets go on trying everything beside their successors. The test also asserts that it came across ten ends, so its rules are not empty: the first output, a second one in reused, inherited, other or still occupied memory, a doorbell refused to a lost context, a fence that arrives in quarantine and so on. The bounds are at the top of the file. It is a search within them, not a proof for all sizes. One of its rules is that memory the card has heard of comes back only after its output was handed out. It keeps its own record of both and does not ask the host. Others are that nothing goes straight from `Complete` to `Released`, that every write still on its way goes to memory which an unreleased submission of its context holds, and that `publish` answers with the ticket it was asked for.

"every wrong bit" turns over each of the 3,264 bits of the commands once. 14 change nothing at a first launch: which of three empty caches to flush, the difference between two header forms for a single data word, one that makes another command of `SERIALIZE`, and in the fence not to wait a second time or to write 4 bytes of 16. For all others the fence stays away, comes early or holds another number, the card reports a fault, or the output is wrong.

[release.sh](release.sh) runs the optimized tests and program and needs only Blood, Clang, coreutils and grep. It compares every line of `rehearse` and `lose`. [campaign.py](campaign.py) has 133 broken variants and the test that has to notice each. [parts.py](reference/parts.py) computes what `code`, `q`, `x` and `blocks` have to print, from NVIDIA's listings and the definition.
