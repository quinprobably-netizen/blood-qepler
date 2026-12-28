# A Q8 multiply and panel sum in one block

Take one Q8 matrix product. Each weight row is a stream of Q8_0 blocks, each activation column is a stream of FP32 numbers. Compute the same panel dot products as a general four-row loop, then the [ordered sum](../q8/README.md). The block keeps the partial sums in shared memory.

The tradeoff is less global traffic for partials against a different weight and activation access pattern, one block barrier and idle lanes. A tiled engine reuses values across more outputs. Count input requests and occupancy before considering any device trial. A reduction in scratch space alone says nothing about throughput.

## Frozen interface for the first experiment

| Entry | M | N | K | Panels | Grid x | Block x | Shared bytes | Global scratch bytes removed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `q8_fused2` | 2048 | 13 | 2048 | 2 | 1024 | 64 | 256 | 212992 |
| `q8_fused8` | 260 | 13 | 8192 | 8 | 130 | 256 | 1024 | 108160 |

Launch dimensions y and z are 1. The three parameters in order are 64-bit base pointers to weights, activations and output. Each allocation is 16-byte aligned, has exactly the specified extent and does not overlap another. The image targets sm_37. Each entry takes its dimensions from the program. Supply no dynamic shared memory.

* Each row occupies `34 * (K / 32)` bytes. A block holds an IEEE binary16 scale in the first two little-endian bytes and 32 signed bytes in order. Within the row, blocks are consecutive without padding. A group whose start is 2 modulo 4 does not permit aligned 32-bit loads from that address.
* Each column of X holds K little-endian FP32 numbers. The output is N columns of M little-endian FP32 numbers. Column `c`, row `r` lives at byte offset `4*(c*M+r)`.
* For thread `t` and block `b`, the panel is `t >> 5`, the row is `2*b + ((t >> 4) & 1)`, and the column is `t & 15`. Column slots 13 through 15 may read the last valid column for uniform control flow. They cannot read a fourteenth column, write an output or skip the block barrier. Every thread writes its accumulator to shared slot `t` exactly once. After the barrier, only the 26 valid lanes of panel zero read the matching slots at offsets of 32 and publish.
* Each panel starts at +0.0. In order, for k from `1024*panel` through `1024*(panel+1)-1`, compute `w = RN32(binary16_scale * signed_byte)`, then `acc = RN32(w * X[c,k] + acc)` with one fused multiply-add. Begin with the first panel value and round every addition of each later panel in ascending order. Preserve subnormals, including subnormal inputs. The reference domain is finite scales and activations with finite intermediates. Retain the sign of zero. Flush-to-zero would require its own entry and contract.

## What would justify keeping it

First establish packing, stride, FMA and panel order independently with CPU calculations. Exercise both full shapes and all tail lanes. Check every address bound, the barrier, one writer per output and the absence of intermediate global stores. Compare the Blood-generated program with an independent reference and inspect the assembled instructions, control flow, register count and spills. An offline assembly step using ptxas establishes a reference. Record any dependence on it separately from the independent Blood cubin writer.

This experiment is outside the pointwise release, the Q8 sum ABI and all driver paths. Nothing here authorizes a card run.
