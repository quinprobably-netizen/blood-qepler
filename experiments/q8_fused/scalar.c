/* Independent host reference. Evaluate a row at a time, without CTA or lane arithmetic.
 * Input is the packed Q8 matrix followed by the FP32 activation columns. The normal
 * result includes the partial panels and the completed product. The five deliberate
 * variations only write the completed product. No correctness check relies on timing. */
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__ || __FLT16_MANT_DIG__ != 11 || FLT_MANT_DIG != 24
#error "requires little-endian IEEE binary16 and binary32"
#endif

_Static_assert(sizeof(float) == 4 && sizeof(_Float16) == 2, "unexpected float size");

enum mode { REFERENCE, SPLIT, CONTINUOUS, FLUSH, UNSIGNED, REVERSE };

static float flushed(float x) {
    return fabsf(x) < FLT_MIN ? copysignf(0.0f, x) : x;
}

static float step(float w, float x, float acc, enum mode mode) {
    if (mode == SPLIT) {
        volatile float product = w*x;
        return product + acc;
    }
    if (mode == FLUSH) return flushed(fmaf(w, flushed(x), flushed(acc)));
    return fmaf(w, x, acc);
}

static int product(int m, int count, enum mode mode) {
    const int k = count*1024, n = 13, width = m*n;
    const size_t size = (size_t)m*(k/32)*34;
    uint8_t *packed = malloc(size);
    float *x = malloc(n*k*sizeof(float));
    float *row = malloc(k*sizeof(float));
    float *part = malloc(width*count*sizeof(float));
    float *out = malloc(width*sizeof(float));
    int rc = 2;
    if (!packed || !x || !row || !part || !out) goto done;
    if (fread(packed, 1, size, stdin) != size ||
        fread(x, sizeof(float), n*k, stdin) != (size_t)(n*k) ||
        fgetc(stdin) != EOF || ferror(stdin)) goto done;
    for (int i = 0; i < n*k; ++i) if (!isfinite(x[i])) goto done;
    const uint8_t *cursor = packed;
    for (int r = 0; r < m; ++r) {
        for (int block = 0; block < k/32; ++block) {
            _Float16 half;
            memcpy(&half, cursor, 2);
            cursor += 2;
            float scale = (float)half;
            if (!isfinite(scale)) goto done;
            for (int j = 0; j < 32; ++j) {
                int value = *cursor++;
                if (mode != UNSIGNED && value > 127) value -= 256;
                row[32*block+j] = scale*value;
            }
        }
        for (int c = 0; c < n; ++c) {
            int index = c*m+r;
            float acc = 0.0f;
            for (int p = 0; p < count; ++p) {
                if (mode != CONTINUOUS) acc = 0.0f;
                for (int i = p*1024; i < (p+1)*1024; ++i)
                    acc = step(row[i], x[c*k+i], acc, mode);
                if (!isfinite(acc)) goto done;
                part[p*width+index] = acc;
            }
        }
    }
    if (cursor != packed+size) goto done;
    for (int i = 0; i < width; ++i) {
        int start = mode == REVERSE || mode == CONTINUOUS ? count-1 : 0;
        float total = part[start*width+i];
        if (mode != CONTINUOUS) {
            for (int p = 1; p < count; ++p) {
                float addend = part[(mode == REVERSE ? count-1-p : p)*width+i];
                if (mode == FLUSH) total = flushed(flushed(total)+flushed(addend));
                else total += addend;
                if (!isfinite(total)) goto done;
            }
        }
        out[i] = total;
    }
    rc = 1;
    if (mode == REFERENCE && fwrite(part, sizeof(float), count*width, stdout) != (size_t)(count*width)) goto done;
    if (fwrite(out, sizeof(float), width, stdout) != (size_t)width || fflush(stdout)) goto done;
    rc = 0;
done:
    free(out);
    free(part);
    free(row);
    free(x);
    free(packed);
    return rc;
}

int main(int argc, char **argv) {
    if (argc != 2 && argc != 3) return 2;
    enum mode mode = REFERENCE;
    if (argc == 3) {
        if (!strcmp(argv[2], "split")) mode = SPLIT;
        else if (!strcmp(argv[2], "continuous")) mode = CONTINUOUS;
        else if (!strcmp(argv[2], "flush")) mode = FLUSH;
        else if (!strcmp(argv[2], "unsigned")) mode = UNSIGNED;
        else if (!strcmp(argv[2], "reverse")) mode = REVERSE;
        else return 2;
    }
    if (!strcmp(argv[1], "2")) return product(2048, 2, mode);
    if (!strcmp(argv[1], "8")) return product(260, 8, mode);
    return 2;
}
