# Q8 images from typed panel sums

This package has one way from a panel sum to a cubin, for all nine shapes. It uses public names of [gpuc](../compiler) and [q8](../q8) and nothing else.

```text
q8compile image SYMBOL       the cubin
q8compile section SYMBOL     its code section, one hexadecimal word per line
```

SYMBOL is one of the nine entry names, such as `q8_slice2_3405`. Any other request exits 2 with nothing on stdout. A failed write exits 1.

1. `q8.shape_of` gives the shape of a slice, and `q8.blocks` its grid.
2. `gpuc.compile_panel_sum` compiles that sum for that grid, 256 lanes and exactly these buffers. Any other launch is refused.
3. `q8.image_of_section` takes only the words. It decodes each one, follows the registers with `prove`, compares instructions and control words with the frozen listing, and writes the container from what it found itself.

So `Built`, registers and offsets never cross the seam, and neither package trusts the other. A draft with our own registers computes the same sums and gets no container.

The cubin fits the one launch that `q8.plan_slice` gives. Check the call with `q8.admit` before it goes to a driver. The control words are NVIDIA's for these nine sequences. Nothing here has run on a card.
