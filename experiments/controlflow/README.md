# Branches and loops in GK210 code

This Blood package describes programs with branches as typed values, places SM37 instructions around control words, and proves that machine code does what a typed program says. It also writes its own code for a typed program and proves that too. It produces a finished code section only for exact word sequences that have been observed. The code that it writes itself has not run on a card. Nothing here says anything about timing.

It covers random programs with loops and two-way branches, and many short programs in the tests. `flow prove` knows no external kernel until you add one to [kernels.blood](kernels.blood). Earlier versions of the proof said yes to some wrong programs, see [state](../../docs/state.md).

| File | One job |
|---|---|
| [isa.blood](isa.blood) | Instruction forms, their operands and words. Literals, address offsets and constants with bits that no listing shows are refused |
| [text.blood](text.blood) | NVIDIA's text notation, both ways |
| [place.blood](place.blood) | Blocks to addresses, branch distances and words, and back |
| [graph.blood](graph.blood) | Reaching definitions, definite assignment, live registers per edge, open texture loads, lanes and warps that part |
| [front.blood](front.blood) | What machine code says about itself without a typed program: loads that no lane ever does, and stores in the code around a part |
| [typed.blood](typed.blood) | The typed programs: blocks with parameters, steps, edges that hand values over, and where each address comes from |
| [terms.blood](terms.blood) | Expressions in one normal form, so that equal values get equal numbers |
| [prove.blood](prove.blood) | `prove`: machine code against a typed program |
| [emit.blood](emit.blood) | `emit`: typed program to machine code, proven before it is returned |
| [run.blood](run.blood) | Runs a typed program on the CPU, straight from its definition |
| [kernels.blood](kernels.blood) | The small sum, the list of kernels for `flow prove`, and helpers |
| [sample.blood](sample.blood) | Random typed programs with loops and two-way branches |
| [seal.blood](seal.blood) | Digests of the 14 observed sections, and the gate that needs one |
| [image.blood](image.blood) | Reads an image: code, constant bank 2, data, and where the loader writes addresses |
| [listing.blood](listing.blood), [main.blood](main.blood) | Reading listings, and the command line |

```text
flow emit short-sum               our own code for a small sum: addresses, words, text
flow sample 1000 60 3             60 random programs with code, input and expected output
flow match|blocks|seal F          the same for local listings, which are not part of this package
flow prove F                      prove the kernels of an image or a listing that kernels.blood has
flow flips 0 1 F                  change every bit under a proof, list what is still proven
```

`prove` prints one line for the proof and one for each thing that it takes for granted, starting with `if`. A refused request exits 2 with nothing on stdout. A kernel that is not proven and a file without any kernel to look at are refused requests. A failed read or write exits 1.

## Use it from another package

```blood
let t = flow.Typed.new()
let start = t.block("start", [])
let turn = t.block("turn", [.Word, .Word])   // counter and sum, handed over on every edge
...
t.finish(turn, .Branch { on, yes: .Next { block: turn, args: [next, sum] }, no: .Next { block: end, args: [sum] } })
let draft = flow.emit(t)?                    // machine blocks, homes and the proof
let words = flow.place(draft.program)?       // address, word and instruction
let section = flow.seal(draft.program, control)?.words   // only for the 14 observed sections
```

The whole example, with the words read back and proven again, is in [use_tests.blood](use/app/use_tests.blood).

For code that exists already, `read_section(table(), words)` gives the blocks. `prove(program, typed, places)` then needs to know which machine block belongs to which typed block and where each parameter is kept. These are hints. A wrong one can lead to a refusal, never to a wrong yes. Every machine block that is to count has to be on a way from the first one. `Proven.assumes` names what this proof takes for granted.

Only `prove` makes a `Proven`, only `emit` a `Draft` and only `seal` a `Sealed`. Other packages can read their fields and can't make or change one: that doesn't build. A `Proven` doesn't say which program it is for. A `Draft` keeps the two together.

`Place { at: .None, .. }` for the first block and `.Outside` at the end cut a part out of a larger kernel. Such a proof is for the values that the parameters stand for, whatever they are, but not for any code in front. Open texture loads, unwritten registers and lanes that part are followed from the first instruction of the whole program, so the same part can be proven behind one start and refused behind another.

A typed program says with `never_written` that while it runs nobody writes where it loads by way of an address: a launch value, a parameter of the first block, or data. Nobody means no other kernel, no host, and no store of this kernel by way of any pointer. Loads from there may move freely and go through the texture cache. All other loads keep their place between stores and barriers.

`check_typed` refuses what it can see to be against that:

- a store by way of the same address, or of one that isn't clear on every way: a sum of two addresses, a plain number, or an address on one way and a number on another
- a `Setting` that holds half of an address, which is any that overlaps a `LongSetting` or a launch value under `never_written`. This holds for every typed program, also without `never_written`. Nothing else takes an address apart, so its words can't become an offset

It can't see where an offset leads that comes from a parameter or from memory, or that two launch values are the same address. The result says so.

`seal` needs the control words and returns the section, a `Sealed` with its name and words, only if its digest is one of the 14. For all other code it refuses with `TimingUnproven`. No other function that is open to other packages takes control words. `place` does give out the words of the instructions, so another package can still write its own control words between them. What it has then never went through `seal`.

## Branches

- **Addresses.** Every eighth word is a control word, so instruction `n` is at `8 × (n + n/7 + 1)`. A branch holds the signed distance in bytes from the word after it. A target that leads a group is named by the control word in front of it. All 754 branches in the local listings agree, 110 of them with such a target.
- **Predicates.** A guard has four bits at bit 18, three for the number and one for "not". The last predicate of `ISETP` and `SEL` has four at bit 42. There are seven predicates. `emit` refuses with `NoCapacity` if it needs more and does not move them to registers.
- **Both edges.** A branch is proven for the taken and the other way separately: same condition or its opposite, the right target, and every value in its register on that edge. Code may lie on an edge if it only moves values.
- **Guards.** A guarded write leaves the old value where the guard is false. A read counts as defined only under the same guard, as long as the predicate has not changed. A guarded store is a branch around it in the typed program: several typed blocks with the same `at` are proven against one machine block. The top of [prove.blood](prove.blood) says why that is right when lanes differ.
- **Texture loads.** A register of an open load may not be touched on any way. A wait with a guard counts for nothing, because no listing has one. A load that ends in `.T` needs another one right behind it. A load under `@!PT` never runs, so it is no wait and no partner. A load whose predicate is false for every lane is refused in every block that some way leads to, in the code around a part as well. This sees constants, `P && !P`, comparisons that can't hold such as `x <u 0`, and what the branch in front has asked. It doesn't know the ranges of special registers. The typed program has to do the same loads, for the same lanes.
- **Loads.** A load is the one the typed program does only if the same stores and barriers come before it in its block, and as many loads just like it. A load from memory that somebody may write to can't go through the texture cache.
- **Lanes and warps that part.** A shuffle needs all lanes of a warp, and a barrier all lanes of the block. Once the lanes of a warp may have gone different ways, both are refused, to the end of the program. Where whole warps may have, a barrier is refused up to the block where all their ways meet, or everywhere behind if one of them may never get there. A loop on the way there counts as such a way: nothing here knows whether it ends for every warp. So a barrier behind a loop whose number of turns depends on the warp is refused too, even if each warp does come out of it. The number of a warp is the same for its lanes and not for the block. `SSY` and `.S`, which bring lanes together again, are refused as well. In a typed program parted lanes are together again where all ways meet, so `emit` refuses one that needs this.

## What a proof takes for granted

What depends on the program stands in `Proven.assumes`, and `flow prove` prints it:

| `Assumed` | In words | When |
|---|---|---|
| `NeverWritten(area)` | While the kernel runs, no store of its own, by way of any pointer, and nobody else writes where it loads by way of this address | A load needed it |
| `StoresStayOut(area)` | Its stores by way of this address stay out of all those places, whatever their offsets are | The same, for each address that it stores to |
| `GuardedLoadsCount` | `TEXDEPBAR` and `.T` count a load whose predicate is false, even for all lanes | A guarded texture load is open at a wait, or is a partner |
| `WarpNumber` | `threadIdx.x / 32` is the same in all lanes of a warp: the width of a block is a multiple of 32, or the block has one dimension | The code uses that number so |
| `FullWarps` | Every warp has all 32 lanes | It shuffles |
| `CodeBefore(n)` | The code in front of instruction `n` isn't compared. It leaves in the registers what the parameters stand for, and what it does itself is not part of the proof | A part of a program |
| `CodeBehind(n)` | The same for the code from `n` on, of which nothing is asked | A part of a program |

The rest holds for every proof and is never repeated in a result:

1. Control words and timing are not checked.
2. Each form means what `inst_terms` in [prove.blood](prove.blood) says. The interpreter they were tried in was written separately, but from the same listings and by the same author.
3. Bank 0 has the same values for the whole block and doesn't change while the kernel runs. Bank 2 and the data are as in the image.
4. The typed program runs without getting stuck: its loads and stores are aligned and inside memory that exists, and its shifts are below 32. Loads that nobody uses may be left out.
5. Addresses of `LD`, `ST` and `LDG` lead to global memory, never into the windows for shared or local memory.
6. A sum, a product or an `FFMA` of several NaNs may give either one.
7. Texture loads end in their order, and `TEXDEPBAR n` waits until at most `n` are open.
8. Relocations of kind 13 and 14 write the low and high half of an address. The code only makes sense that way, but no second source here says so.
9. Loops end. A proof says that both sides do the same at every step, not that they stop.

## Checks

`check.sh` runs the release recipe: check, lint, 129 tests, the release program, its output against hashes of code that has been run in the interpreter, a small package that uses this one from outside, and nine that try to forge a proof, a draft or a section and must not build. [review_tests.blood](review_tests.blood) has the wrong programs from the review of the first version, [attack_tests.blood](attack_tests.blood) those for the third, [origin_tests.blood](origin_tests.blood) their relatives, [round4_tests.blood](round4_tests.blood) those for the fourth, and [together_tests.blood](together_tests.blood) what was found with the fused multiply and with a kernel that shuffles. `check.sh dev` also runs [changes.py](changes.py), which breaks the package in 124 places, one at a time. It needs no listing, device, driver or NVIDIA tool.

## Added last

- **Forms:** `FFMA`, `I2F` from a signed byte, `IMNMX.U32` and `LD.E.U16`, and more offsets of `LD.E` and `LDS`, all with bits that a listing has.
- **Typed programs:** steps for these forms.
- **`ending(count)`** is public: the branch to itself and the empty instructions behind the last `EXIT`.
- **`Proven.steady`** says which loads read what nobody can change.
- **Repaired:** warps that may go round for ever (above). `pick` with the same value on both sides could give another one, and `emit` then refused its own code. Two tests failed for rare seeds although the package was right: one read a value that isn't there, one wanted a rare case more often than some runs have it.
