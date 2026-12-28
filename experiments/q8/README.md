# Ordered Q8 panel sum in Blood

Two sm_37 images that add finished FP32 panels in ascending order, `((p0 + p1) + p2) + ...`, rounding after each addition. This is the reduction that follows a Q8 multiplication, with the panel count and stride fixed so that no loop is left. **Nothing here has been loaded by a driver or run on a card.**

| Image | M × N × K | Panels | Vectors | Launch | Code |
|---|---|---:|---:|---|---|
| `q8_panels2` | 2048 × 13 × 2048 | 2 | 6,656 | 26 × 256 threads | 17 instructions, 16 registers |
| `q8_panels8` | 260 × 13 × 8192 | 8 | 845 | 4 × 256, the last block writes 77 | 49 instructions, 37 registers |

```text
emit q8_panels2|q8_panels8     cubin on stdout. Any other request: status 2, no bytes. Failed write: 1
panels_image(count: u32) -> std.bytes.Bytes fails { Unsupported }
plan(device, m, n, k, part, out) -> Launch fails { InvalidLaunch }
```

## ABI

Two 8-byte pointers at c[0][0x140], panels first, result second. It is not the dequant ABI. The image declares both pointers as 16-byte aligned and requires blocks of 256 × 1 × 1. It cannot declare the grid. **The two-panel code has no bound check,** so a launch of more than 26 blocks reads and writes past both buffers. `plan` is where that is fixed, together with alignment, extents, overlap and session.

## Which file comes from where

| Origin | Files |
|---|---|
| Blood only | `*.blood`. [graph](graph.blood) lowers a shape, [prove](prove.blood) checks its meaning, [schedule](schedule.blood) releases the control words, [image](image.blood) writes the ELF |
| NVIDIA tools only | [oracle/](oracle): PTX fixtures, `ptxas`, `cuobjdump`, all in the pinned 11.4.3 container |
| Neither | [check.py](oracle/check.py) reads the ABI itself, runs cuobjdump's listing for every thread and compares with [panels.py](../../validation/panels.py). [mutants.py](oracle/mutants.py) shows that it can fail |

The writer never reads a fixture. The register plan, instruction order and control words were copied from ptxas' output, so equal bytes show a correct writer, not an independent schedule. `schedule` holds a digest of the one instruction stream each set of control words was seen with and refuses any other.

## Run

```sh
experiments/q8/test.sh                 # package tests in the VM, 15 s. `-k "panel order"` for one part
experiments/q8/compare.sh              # every byte against ptxas, in the VM
experiments/q8/check.sh --dev          # development build, the comparison and all mutants
experiments/q8/check.sh                # optimized build with the same comparison
```

## Not shown

- **Timing on the card.** The interpreter ignores control words, and no speed was measured.
- **Flushing.** These images keep subnormals. A CUDA kernel built with `-use_fast_math` flushes them. [q8_ftz](../q8_ftz) looks at that difference.
- **NaN.** A NaN input or result stops the check. Infinities, signed zeros and subnormals are covered.
- **Any other shape.** Each one needs its own reference, digest and control words.
