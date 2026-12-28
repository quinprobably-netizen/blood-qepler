"""Frozen facts. `check.py pin` prints these lines again.

Tools and sums made the values, not the Blood candidate: the code is what ptxas 11.4.3 (V11.4.152) wrote for
q8_panels{2,8}.ptx and, for the flushing pair, for the mutants m{2,8}_flush.ptx.
"""
CODE = {  # (kernel, flushes subnormals): digest of the instruction words, control words, digest of the image without its code section
    ("q8_panels2", False): ("b5197003d0951aba6974f64506fe2afda95555cc766a9515672700e25e306467",
        (0x08a0b0a0a08c10c0, 0x08808080fca08c10, 0x0800000000bc10a0),
        "8f5e57e25193374dbdc9401bc4934056ab7d0c611691a453d1aca8701a16970e"),
    ("q8_panels8", False): ("e733f9db197e3b7582ea0f8c1465ce2858d315a282737f8252f38948b295ce54",
        (0x0880bcb0a0a08cc0, 0x088c8c8c8c8ca0ac, 0x088080fcb0c88c8c, 0x0884981084109880, 0x089c1080109c8010, 0x088080109c801080, 0x08bc10a010841098),
        "93000b93b0c4ae02a381f4f0982abc70d7ad6e4b5e58e61dc0ea54812cc9a92a"),
    ("q8_panels2", True): ("fc44a35513cf2dfc11ec883f17204f9f5fdb9b4d99557a40a7d6faa15e7a8e84",
        (0x08a0b0a0a08c10c0, 0x08808080fca08c10, 0x0800000000bc10a0),
        "8f5e57e25193374dbdc9401bc4934056ab7d0c611691a453d1aca8701a16970e"),
    ("q8_panels8", True): ("cab534501bcb27b63a55a57d1d9325e14b3f96ebae106b3e44926c369a6cc817",
        (0x0880bcb0a0a08cc0, 0x088c8c8c8c8ca0ac, 0x088080fcb0c88c8c, 0x0884981084109880, 0x089c1080109c8010, 0x088080109c801080, 0x08bc10a010841098),
        "93000b93b0c4ae02a381f4f0982abc70d7ad6e4b5e58e61dc0ea54812cc9a92a"),
}
INPUTS = {  # (panels, input): digest of the panels, of the strict sums, of the flushed sums
    (2, "mixed 1"): ("c4e618ff780d045859f1838537adff700f9dac7099c9cd3373100bdbe12a9708",
        "91d62a5a7572c24ee2f224199fb2ec53eb7b98a8aec95462f961b51e9b325b0f",
        "47a8c8db1bd64459d92c25ddf4f25def1c2280994dafcb10e38aa9080c39b55a"),
    (2, "mixed 2"): ("cbb91e0d57410e3ef7995f3372d0fe6e1385763095d116e6877020c67f5c48d8",
        "8e571722694bd3fe3383d0b2cd56638e4d714607bbc05ef627370d43d357eab2",
        "8e571722694bd3fe3383d0b2cd56638e4d714607bbc05ef627370d43d357eab2"),
    (2, "edges"): ("d17d270ca0057373f5a9f421efda0298ae93074fe6e08472345a3f20944a60ac",
        "03b23d6056b2e71fc1d5d8f48e38e21527dcff6cf16c014e20b02ea5f8d82cf5",
        "107a41217b3efdac018d0b636e80920d294092e3c63d8c10afeacd2ceaf5e017"),
    (8, "mixed 1"): ("c92c2ec7062bb155f44b821c685ea0f4f09ad4a7ba7b536f8c031fd4e49d8494",
        "4dc98975abac660e1397c9a80daaf506649eee88517ff305bf158490a19110b2",
        "312077d45e99abc11fe21dab9acc9f696622e3c8f03b38b4489b866d047aadbe"),
    (8, "mixed 2"): ("9d228c58742508dc5a9ddb47800c1ffb6f05bb4fa45b9b8161fa5d8585596d79",
        "d49c843cd78a06b547fd2227ad916dc01d28b0fe2b9efbe15194973d4a10b765",
        "d49c843cd78a06b547fd2227ad916dc01d28b0fe2b9efbe15194973d4a10b765"),
    (8, "edges"): ("e0f90ef1350f4b795dd10a156219b16ce7154cc384d9c8dc9f33d8cbeef3b187",
        "4ba8651307d2853a4dc03d28175f092e597cce549e59ac25dcd3fe20f795a0ce",
        "8e9ea9e131643924b467fbd990b7cb5dd6ca0ada9f10d200bfb449ab96f444d8"),
}
