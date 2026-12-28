# Q8 panel sums for one die at a time

Seven sm_37 images, one for each half of four ways to split a panel sum between the two dies. They extend [the two whole reductions](../README.md), whose bytes are unchanged. **Nothing here has been loaded by a driver or run on a card.**

| Image | Used for | Blocks | Vectors in the last block | Bytes from panel to panel | Code |
|---|---|---:|---:|---:|---|
| `q8_slice2_3328` | both halves of 3328 + 3328 | 13 | 256 | 53,248 | 19 instructions, 16 registers |
| `q8_slice2_3405` | die 0 of 3405 + 3251 | 14 | 77 | 54,480 | same |
| `q8_slice2_3251` | die 1 | 13 | 179 | 52,016 | same |
| `q8_slice8_512` | die 0 of 512 + 333 | 2 | 256 | 8,192 | 49 instructions, 37 registers |
| `q8_slice8_333` | die 1 | 2 | 77 | 5,328 | same |
| `q8_slice8_423` | die 0 of 423 + 422 | 2 | 167 | 6,768 | same |
| `q8_slice8_422` | die 1 | 2 | 166 | 6,752 | same |

## The contract

- **Stride.** Each die gets its rows closed up: panel k starts at k × 16 × its own vector count. The distance is a constant in the code. There is no argument for it, so the distance in the whole buffer cannot be passed by mistake.
- **Bound.** Every image leaves when the vector index reaches its own count, also the two whose last block is full. An exact launch would not need that. One block too many would.
- **Launch.** `admit` accepts one grid, one block size, one entry and two 8-byte addresses for each slice. Too few blocks are refused as well, since they leave vectors unwritten. It also covers `q8_panels2`, which has no bound in its code: 27 blocks are refused.
- **Buffers.** Exactly the slice, not at least the slice. On the open rows of the whole buffer the 512 image stays in bounds and adds the wrong vectors, so nothing but the length would show it.

```text
cut(count, first) -> [Slice; 2]                       the four listed cuts, die 0 first
slice_image(slice) -> std.bytes.Bytes                 cubin, or Unsupported
plan_slice(device, slice, part, out) -> Launch        what to launch
admit(device, slice, part, out, call)                 fails unless `call` is that launch
emit q8_slice8_512                                    cubin on stdout. Other requests: status 2, no bytes
```

I chose one image per slice over one image that reads the vector count. A wrong count would then be a wrong address on the card, and the extra code would need its own control words. A wrong image is refused by name. Switch if cuts have to vary at run time.

## Joining it to a launcher

This package makes no driver call. Whoever connects it, to [the pair](../../dual/README.md) or [the binding](../../../driver/README.md), has to do five things.

1. **Choose the image by panels and local vectors.** `dual` has one `Kernel.Panels` for all sizes, which cannot name seven images.
2. **Send two arguments.** `dual` sends four, with the vector and panel counts after the addresses, as the four-argument interface requires. `admit` refuses that.
3. **Pass `cuLaunchKernel` two host pointers,** each to an 8-byte cell that lives until the call returns, and null for `extra`. The binding only has the pointwise form. Fill `Call` from those cells, then call `admit` last.
4. **Give `Span` the data without the guards around it,** and a session number of your own. Two dies can return the same context.
5. **Compare the image with its SHA-256 before loading.** `admit` checks the entry name, never the code. The hashes are in [reference.sha256](reference/reference.sha256).

`dual` splits into 512 + 333 and 3328 + 3328. Its split never makes the other two cuts.

## Which file comes from where

| Origin | Files |
|---|---|
| Blood only | [slice.blood](slice.blood), [admit.blood](admit.blood), [main.blood](main.blood). Lowering, proof and ELF writer are the package's own, one folder up |
| NVIDIA tools only | [reference/](reference). [ptx.py](reference/ptx.py) writes the PTX, ptxas in the pinned 11.4.3 container assembles it. The same generator reproduces the existing `q8_panels8` |
| Neither | [verify.py](verify.py) decodes the machine words in the file and runs every thread, with a separate [decoder, inputs and expected digests](../independent), pinned by hash |

Control words were copied from ptxas. Each set works only with the exact instructions it was seen with.

## Run

```sh
experiments/q8/slices/test.sh [-k "admit"]      # VM tests, 15 s, at most 1 GB
experiments/q8/slices/check.sh                  # with ptxas, one native test and both verifiers, 1 minute
experiments/q8/slices/check.sh --release
```

`verify.py` does not model control words, so timing is as untested as before. NaN inputs are not covered.
