# Blood sm_37 image writer

This package writes a complete single-entry Kepler cubin to stdout. It handles one fixed schedule and four operations. It has no GPU access or driver imports.

```text
emit dequant|offset|unsigned_weight|unsigned_offset
emit NAME signed|unsigned mul|add
```

The second form takes a name of 1 to 63 lowercase letters or underscores, and the name never selects the operation. Any other request exits 2 with nothing on stdout. A failed write exits 1. `_` is refused because ptxas rejects it. `_param` is refused because ptxas shares that string with its own table entry and this writer would not match.

`compile(p: Program)` in [program.blood](program.blood) is the typed entry. [code.blood](code.blood) checks every operand by role, then checks the whole graph against the one operation order and register assignment whose control words were observed, and only then packs bits. Each field also refuses a value that is too wide for it.

Run `sm37/check.sh` from the project's root. It copies only Blood sources and expected hashes into the temporary build directory. It makes a native build, runs the test suite and compares the four resulting files with the frozen hashes. It removes temporary outputs on exit.

Run `sm37/compare-vm.sh` for an independent byte-for-byte reference check. This uses the cached CUDA 11.4.3 image with networking disabled to assemble four PTX fixtures. The generated VM test constructs a fresh image, then checks length and every byte.

The dequant PTX is [dequant.ptx](../evidence/sm37/dequant.ptx), written by LLVM from our own source. The offset control changes the final multiply to add. The unsigned control changes the byte load and the conversion to unsigned. The last case combines both edits. The new writer does not read any of those files. Registers, control words, exit offset and ABI records are specific to the observed instruction sequence. A new graph needs independent validation. All four images ran on one die of a K80, and each gave 513 of 513 right values.

Run `sm37/compare-names.sh` to compare `compile` with fresh ptxas output for all four operations at name lengths 1, 7, 15 and 63. An optional seed picks other names.

Run `sm37/check-cli.sh` to make a native build and check the real command line: the frozen hashes through both forms, 63 other names against the checker’s ptxas files, refused requests, and a full disk. Pass a program path to check that instead of building.

Run `validation/check-names.sh` from the project's root to test the internal Blood writer with 63 additional names. It uses the checker’s NVIDIA-assembled files. Set CHECKER_DIR to the directory containing names/ and refs/ if the [checker](../checker/README.md) moves. This test calls `image` directly rather than the command line.
