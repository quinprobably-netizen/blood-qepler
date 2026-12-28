# Compiler from typed kernels to placed GK210 code

This Blood package takes a kernel written as typed operations, lowers it to machine instructions, chooses registers under stated limits and checks instruction order. It produces a finished code section for exactly 14 instruction sequences: four pointwise kernels, the shared-memory swap, and nine sums of finished Q8 panels. For anything else it can show a checked draft and nothing runnable, because no offline test here can prove hardware timing. The code of the four pointwise kernels ran on one die of a K80, and each gave 513 of 513 right values. Its bytes equal NVIDIA's. Nothing else from this package has run on a card.

| File | One job |
|---|---|
| [source.blood](source.blood) | Typed operations, checks on types, shared bounds, shared races and shared words nobody stored, argument layout |
| [kernels.blood](kernels.blood) | The pointwise family, the panel sums and the swap, as source |
| [lower.blood](lower.blood) | Source to instructions on unnamed values: address pairs, carry chains, shared stride constants, loads of four floats that share an address, scalar arguments read from the constant bank |
| [machine.blood](machine.blood) | What each instruction form reads, writes and does to memory. Every later step uses this one description |
| [live.blood](live.blood) | Live ranges and live counts |
| [allocate.blood](allocate.blood) | Register search and two separate checkers |
| [order.blood](order.blood) | Dependencies, order checks, order counts |
| [recognise.blood](recognise.blood) | Decide whether given machine code is a legal order and register assignment of a lowered kernel |
| [room.blood](room.blood) | Whether loose groups of several sorts find room at once. `recognise.blood` asks it |
| [encode.blood](encode.blood) | 64-bit words both ways, and NVIDIA's text notation |
| [timing.blood](timing.blood) | The 14 observed sequences with their control words, and the gate that guards them |
| [compile.blood](compile.blood) | `compile` for a finished section, `draft` for our own order and registers |
| [launch.blood](launch.blood) | `check_launch` for bounds and stores in one launch, and `compile_for`, which asks it first |
| [sum.blood](sum.blood) | `PanelSum`, the way to code for a panel sum. It decides its launch |

```text
gpuc section swap       24 words, equal to NVIDIA's listing
gpuc listing swap       live register count and instruction, line by line
gpuc draft swap 6       our own registers, as text only
gpuc facts              the table below, for the nine kernels of up to 22 instructions
```

A refused request exits 2 with nothing on stdout. A failed write exits 1.

## How a kernel becomes a section

`compile` lowers the kernel without looking at any listing. It then decodes each observed sequence and asks whether that sequence is this kernel's code in some legal order with some legal registers. [How it finds the answer](#how-a-sequence-is-recognised) is below. The answer is checked again by the order and register checkers, and the code it stands for must equal the given code field by field. Only then does `seal` attach the control words, and only if every instruction word equals the observed one.

Each observed sequence also carries the launch it was compiled for, which is the argument list, the shared words and the fewest lanes. `compile` refuses a kernel that asks for another launch, even if its instructions are the same. The swap needs 64 lanes and 64 shared words exactly. The pointwise kernels take 1 to 1,024 lanes and the panel sums exactly 256. The lowering knows no reference register or order. Those exist only in the observed words, and they are checked against the lowered code every time.

## How a sequence is recognised

Registers and order only hide which instruction is which. So both sides become a graph in which every instruction names the writer of each thing it reads.

1. **Sort into kinds.** An instruction starts as its form, its constants and its place among the memory accesses. Then the kinds of what it reads and of what reads it are added, again and again, until nothing splits. Partners always end in the same kind. A kind with more slots than instructions is a proof that nothing fits.
2. **Match what has no choice.** A kind with one member on each side is settled at once, with everything it reads.
3. **Search the rest, part by part.** Only equal instructions remain, nearly always results that nobody uses. What is open splits into parts that share no open value. A part can only become a whole part, and no part limits another. So every two parts are compared once at most, and finding each part its own partner is an assignment, not a search. Inside a part the search starts where the fewest instructions come into question, and what is left splits again.
4. **Place loose groups.** A pair or four that nothing reads as one ties parts together that are separate otherwise. For these the first register is decided, never slot by slot. The open slots that write each register are counted first, and too few of them are a proof. If groups of several forms want the same registers, [room.blood](room.blood) decides whether they fit together. It gives every sort of group a price. If all registers, filled as dearly as possible, are worth less than the groups, nothing fits, and that is a proof at any price. If no price settles it, it fills the registers in turn.

A step is one slot tried with one instruction, or one round over all groups. After 100,000 the search ends in `SearchLimit`, which means that it gave up. Any other refusal means that nothing fits. The three inputs on which an earlier matcher gave up take 31 steps or fewer. Two things can still reach the limit. Whether groups of many sorts fit together is a hard question in general, so one search looks at 400,000 ways to fill registers at most. After that a flow in which the sorts can pass for each other has to do, and it misses some proofs. The other is code where there is room for all groups, but pins or values wanted at the end rule out what the room allows. With 24 groups and a tenth of the steps, none of 200 valid placements and 1 of 172 damaged ones ended there. Lowering makes no such code, because every pair it makes is an address that something reads.

## Panel sums

`panel_sum(count, fours, guarded)` adds finished Q8 panels in ascending order, four floats at a time. The nine shapes NVIDIA's assembler was given come out word for word: 2 × 6,656, 8 × 845 and the seven slices for one die. What they needed beyond the other kernels:

- **Four registers at once.** A load or store of 16 bytes takes four registers in a row, the first divisible by four. The allocator, both checkers and the matcher treat pairs and fours as one kind of group.
- **An offset in the load.** All panels share one address, so the kernel has one address and `count` loads.
- **Lanes that end early.** `LeaveFrom` ends a lane past the last vector. Every other instruction stays on its side of that place, although some could cross it. The test sets the predicate P0, which the checks keep apart from the carry flag, so it may stand inside a carry chain. A value that has to last must be written before the first lane ends.

The two-panel sum of 6,656 has no bound in its code. A block past its 26 reads and writes past both buffers. The others have one, and yet from block 2^24 on their index wraps and they store over the first vectors again. The code cannot prevent either, so a sum is compiled for its launch:

- **`PanelSum { count, fours, guarded }`** takes 2 to 8 panels of 1 to 2^24 - 1 vectors, and whole blocks if there is no bound. Everything else is `WrongSize` before a kernel exists.
- **`panel_launch`** gives its one launch: blocks, lanes and the number of elements behind each argument. `compile_panel_sum` refuses any other.
- **[q8compile](../q8compile)** joins this to the containers in `experiments/q8`, through public names of both packages.

## Static checks are not timing

A **static check** answers whether the results come out right if each instruction finishes before the next one starts. It covers registers, the carry flag, memory order and the barrier. `depends`, `check_order`, `check_allocation` and `replay_allocation` do this.

**Hardware timing** is whether an instruction's inputs are ready when the card issues it. The control words hold the scheduling data, one eight-bit field per instruction. The local evidence confirms where the fields sit, not what their values promise. Nothing here derives, adjusts or moves a field. An order that passes every static check is refused by `seal` with `TimingUnproven` unless its exact words were observed. The 14 we have come from NVIDIA's assembler, so trusting them means trusting that tool. They have not been measured on a GK210 either.

## What the source check and the lowering refuse

- **Shared races** · Between two barriers, a shared word may be loaded by any lane, or used by one lane alone. Anything else is a `Race`. The check knows that an index differs per lane only for the lane number itself, through XOR with a constant and through the shuffle. Other indexes that would be safe are refused too.
- **Shared words nobody stored** · A load may only reach words that some lane stored before the last barrier, or the same lane since then. Anything else is `Unwritten`. A shared index depends on the lane alone, so this is worked out for every lane. `check` does it for `lanes`, and `check_launch` again for the lanes of the launch. Lanes that end count as still there unless their number is known here and surely fits in 32 bits. So some right kernels are refused: those whose lanes end by the block's number, by a loaded value, or by a product whose upper bound is too large.
- **More than 4 KiB of arguments** · Arguments lie in constant bank 0 from 0x140 to 0x1140, and more is `WrongSize`. The number is the limit CUDA documents for kernel arguments on cards of this age. It is quoted from memory, since no copy of that guide is in this project. [The swap's container](../swap) stops at the same size. Nobody read it from a card.
- **Missing partners** · A shuffle needs an even number of lanes.
- **Too much shared memory** · 48 KiB per block at most. That figure comes from the swap launcher's test device and was not read from a card. A launcher has to compare with the real limit.
- **Constants without an encoding** · XOR takes 32 and multiply-add takes 64 or 256. The field for argument offsets ends at 0x7ffc, far past the arguments. A load offset may be any multiple of 16 below 0x20000 and a bound anything below 4,096, because the listings have every one of those bits set somewhere. Lowering asks the encoder, so every draft can be encoded.
- **Barriers and shuffles after lanes have ended** · A shuffle could miss its partner, and no listing shows what a barrier does then.
- **Well typed, but no observed form** · A scalar argument in an add, a store or a shuffle, a product of two scalar arguments, and a byte load with a signed index. All end in `Unsupported`.

`check` and `compile` know nothing about blocks and buffer lengths. `check_launch` takes both. It refuses an access that could pass the end of a buffer, and a store to an element that another lane also touches. It works from the largest value and the origin of each index, so it refuses some safe launches and allows no unsafe one. `Built.launch` says whether it was asked.

## Rules the allocator enforces

- A 64-bit address sits in an even register and the next one. Four words that are loaded or stored together start at a multiple of four.
- R1 holds the stack pointer from the first instruction to the last. Reserved registers accept only values pinned to them.
- The register count is a hard limit, and R254 is the last register however many are asked for. `NoCapacity` means every assignment was ruled out. `SearchLimit` means the search gave up, and is never reported as proof.
- The two checkers use different methods. One compares live ranges. The other walks the code and remembers what each register holds.

## What was measured

The judge is a separate small simulator in [lanes_tests.blood](../compiler_check/frozen/lanes_tests.blood). It decodes the final words by its own masks and runs whole blocks of lanes. It models data and order, never cycles.

| Kernel and order | Most live | Fewest registers | Used | Orders proven sound with those registers |
|---|---:|---:|---:|---:|
| Pointwise, NVIDIA's order and registers | 6 | 7 | 9 | 28,710 |
| Pointwise, NVIDIA's order, our registers | 6 | 7 | 7 | 300 |
| Pointwise, source order | 6 | 6 | 6 | 600 |
| Swap, NVIDIA's order and registers | 7 | 7 | 12 | 856,080 |
| Swap, NVIDIA's order, our registers | 7 | 7 | 7 | 133,920 |
| Swap, source order | 6 | 6 | 6 | 18,540 |
| Two panels of 6,656, NVIDIA's order and registers | 12 | 12 | 16 | 215,040 |
| Two panels of 6,656, source order | 11 | 12 | 12 | 5,760 |

The last column counts orders in which every register keeps its values in the same sequence and no carry chain is broken. It is a lower limit, because two values that share a register could sometimes change places. An earlier count also fixed the sequence of the carry chains and so counted 23,580, 255 and 848,736 where the table now has 28,710, 300 and 856,080. The first and the last agree with a separate program.

Before registers are chosen there are 35,280 legal orders for pointwise and 1,726,380 for swap. The eight-panel sum needs 36 registers in source order, one more than are ever live, and NVIDIA used 37. Packing registers tightly removes most of that freedom. So the fewest registers is not automatically the best choice once a scheduler exists. No speed claim follows from this.

| Change to the reference | Tried | Allowed | Refused | Allowed but wrong | Refused but harmless |
|---|---:|---:|---:|---:|---:|
| Pointwise, one value to another register | 154 | 40 | 114 | 0 | 0 |
| Swap, one value to another register | 165 | 50 | 115 | 0 | 0 |
| Pointwise, two instructions exchanged | 120 | 9 | 111 | 0 | 0 |
| Pointwise, one instruction moved | 240 | 42 | 198 | 0 | 0 |
| Swap, two instructions exchanged | 171 | 14 | 157 | 0 | 0 |
| Swap, one instruction moved | 342 | 63 | 279 | 0 | 0 |

These changes move one or two instructions, so they never move a whole carry chain. `depends` sees slots without values and keeps the chains in their given sequence. `check_order` with it therefore refuses 5,130 of the 28,710 pointwise orders and 7,344 of the 856,080 swap orders above, although they are sound. `gpuc facts` prints both counts. `placed_edges` with `carry_chains` allows them when the lowered code is at hand. The judge accepted 200 random ones of each kernel.

- **Two values forced into one register** · pointwise 78 pairs, 41 refused. Swap 91 pairs, 45 refused. Every refusal is a real overlap or a broken address pair.
- **Damaged reference words** · all 2,240 single-bit changes to the dequant and swap instructions are refused.
- **Random kernels** · 200 kernels with 8,280 instructions, each in source order and in a random legal order. Final words give the same output as evaluating the source directly. The allocator settled the exact minimum for all 200 here, and for 586 of 600 with three other seeds. The rest ended in `SearchLimit`.
- **Varied kernels** · 100 more with 6,190 instructions, arguments in any order, 2 to 64 lanes, far and negative block numbers, two buffers loaded and stored in any order and several shared phases. All outputs are right. Each of their 183 barriers is needed, and the source check refuses the kernel without it. `recognise` finds all 200 placed versions again.
- **Kernels on vectors** · 60 more with 2,706 instructions that mix vectors and floats, 35 of them with lanes that end somewhere. All outputs are right. For 46 of their 120 orders the search for the fewest registers ended in `SearchLimit`, and they were checked with 120 registers instead. Another 40 run in blocks from 2^24 and from 2.5 × 2^24 on, where the high half of the address counts and a signed index is negative.
- **Recogniser against every order** · 5,634 small placements, valid or damaged: 3,379 of plain code, 1,376 with vectors, 308 with address halves around the place where lanes end, 289 with loose pairs, 342 with loose pairs and fours of several forms, and 240 where every result looks like the next. It agrees with trying every order each time and never gives up. For 36 placements of up to 120 unused results that hang together, and 36 near misses, 240 steps were enough.
- **Allocator against brute force** · 1,200 small capacity questions, 516 fit and 684 do not. With groups of four another 1,200, 247 and 953. No disagreement.

## Seam for other encoders

The handover is a list of `Slot { op, d, a, b, c }` in issue order. A field is `Absent`, `Reg(n)` with RZ as 255, `Bank(byte offset)` or `Imm(value)`. `d` is the destination, or the stored value of a store. `a`, `b` and `c` are the fields at bits 10, 23 and 42. An address is written as its even register.

- **Using this compiler with another encoder** · map `Op` to your own names and copy the four fields. [compiler_bridge](../compiler_bridge) does this for `sm37/`, `experiments/swap` and `experiments/q8` in about 40 lines each. A shuffle carries its partner mask in the form here, so the swap adapter adds `Imm(1)`.
- **Using another lowering with these checks** · build `Slot`s, then call `depends` and `check_order` for a new order, or `recognise` to compare against a typed kernel.
- **Container** · `Built` gives registers, the fewest and most lanes, shared bytes, argument bytes, the offset of every exit and of every read of the block's number, and the launch it was checked for. `code_offset` gives the place of any instruction. This package writes no cubin.
- **Input that is not code** · The public functions refuse it and do not trap. `place`, `recognise` and `check_order` fail with a reason, `legal_orders` gives `None` if the edges name instructions that do not exist or the count needs more than 64 bits, `code_offset` stops at the largest number, and `depends` and `placed_edges` keep in place whatever they cannot read.
- **Adding a form** · add the `Op`, its `shape`, its fixed bits and its text. Add its sequence to `timing.blood` only from an observed listing.

[compiler_bridge/test.sh](../compiler_bridge/test.sh) checks the seam against all three neighbours. Their encoders agree with this one on 996, 8,159 and 8,220 instruction words across register numbers, and the swap encoder stops at the same argument offset. Their containers, filled from `Built`, reproduce all 14 NVIDIA cubins by SHA-256. The flow checks of the swap and Q8 lanes, written separately, accept our own drafts. All three schedule checks refuse them.

## Running it

- `experiments/compiler/check.sh` is the full check with `--release`, in an offline box that holds the tools it needs and its own copy. `check.sh path`, `check.sh bridge` and `check.sh large` are the other release jobs. [compiler_check](../compiler_check) has the staging, the steps, the box and its test, the larger tests, and what they have to produce: the hashes of NVIDIA's 14 listings and nine Q8 cubins, the fact table and the scores. `MODE= experiments/compiler/check.sh` runs development tests (the program itself is built with `--release`), which is much quicker.
- `experiments/compiler_bridge/test.sh NAME...` runs seam tests one at a time as a development build in the same box. They need the private parts of four packages in one build, so they have a directory of their own.
- [changes.py](../compiler_check/changes.py) breaks one line at a time in the staged tree and expects the named test to fail for the named reason. To run it, write that tree with `stage.sh DIR` and call `changes.py control` or `changes.py 0 1` in there, inside `box.sh`. `box_changes.sh` changes the box itself.

Release builds drop what `dbg` prints. The larger tests therefore write one `SCORE` line each through the host, and `steps.sh` fails if one is missing.
