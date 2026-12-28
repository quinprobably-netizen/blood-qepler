/* Evaluate only the address tape decoded from PTX. No knowledge of row or lane assignment. */
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__ || __FLT16_MANT_DIG__ != 11 || FLT_MANT_DIG != 24
#error "requires little-endian IEEE binary16 and binary32"
#endif
_Static_assert(sizeof(_Float16) == 2 && sizeof(float) == 4, "unexpected representation");

static int evaluate(uint32_t lanes, uint32_t nw, uint32_t nx) {
    uint32_t reads[1024][3];
    uint32_t (*base)[2] = calloc(lanes, sizeof *base);
    uint8_t *w = malloc(nw), *x = malloc(nx);
    float *slot = calloc(lanes, sizeof *slot);
    int rc = 2;
    if (!base || !w || !x || !slot) goto done;
    if (fread(reads, sizeof *reads, 1024, stdin) != 1024 ||
        fread(base, sizeof *base, lanes, stdin) != lanes ||
        fread(w, 1, nw, stdin) != nw || fread(x, 1, nx, stdin) != nx ||
        fgetc(stdin) != EOF || ferror(stdin)) goto done;
    for (int i = 0; i < 1024; ++i) {
        if (reads[i][0] > 1086 || reads[i][0] % 2 || reads[i][1] > 1087 ||
            reads[i][2] > 4092 || reads[i][2] % 4) goto done;
    }
    for (uint32_t t = 0; t < lanes; ++t) {
        const uint32_t a = base[t][0], b = base[t][1];
        if (a > nw-1088 || a % 2 || b > nx-4096 || b % 16) goto done;
        float sum = 0.0f;
        for (int i = 0; i < 1024; ++i) {
            _Float16 h;
            float v;
            memcpy(&h, w+a+reads[i][0], sizeof h);
            unsigned q = w[a+reads[i][1]];
            memcpy(&v, x+b+reads[i][2], sizeof v);
            float weight = (float)h * (q < 128 ? (int)q : (int)q-256);
            sum = fmaf(weight, v, sum);
        }
        if (!isfinite(sum)) goto done;
        slot[t] = sum;
    }
    rc = (fwrite(slot, sizeof *slot, lanes, stdout) == lanes && !fflush(stdout)) ? 0 : 1;
done:
    free(slot);
    free(w);
    free(x);
    free(base);
    return rc;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "2")) return evaluate(65536, 4456448, 106496);
    if (argc == 2 && !strcmp(argv[1], "8")) return evaluate(33280, 2263040, 425984);
    return 2;
}
