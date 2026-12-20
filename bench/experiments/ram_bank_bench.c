/*
 * ram_bank_bench.c -- Controlled N-bank RAM bandwidth & CCX-spread benchmark.
 *
 * Measures 2 GiB (>> L3) 2 MiB-aligned N-bank read, NTA-prefetched read, and
 * non-temporal copy throughput in GB/s across configurable bank counts
 * (default 16) and thread counts.
 *
 * Build:
 *   gcc -O3 -march=native -fopenmp -o ram_bank_bench bench/experiments/ram_bank_bench.c -lm
 * Run:
 *   OMP_PROC_BIND=spread OMP_PLACES=cores ./ram_bank_bench 16 8 1024 read
 */
#define _GNU_SOURCE
#include <immintrin.h>
#include <math.h>
#include <omp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int cmp_d(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

static double run_read(uint8_t **banks, int nbanks, size_t bbytes, int nthreads, int pf_dist) {
    volatile uint64_t sink = 0;
    double t0 = now_s();
    uint64_t tot = 0;
    #pragma omp parallel num_threads(nthreads) reduction(+:tot)
    {
        int tid = omp_get_thread_num();
        int nt  = omp_get_num_threads();
        __m256i s0 = _mm256_setzero_si256(), s1 = s0, s2 = s0, s3 = s0;
        __m256i s4 = s0, s5 = s0, s6 = s0, s7 = s0;
        if (nbanks >= nt) {
            for (int b = tid; b < nbanks; b += nt) {
                const uint8_t *p = banks[b];
                for (size_t i = 0; i < bbytes; i += 256) {
                    if (pf_dist > 0) {
                        _mm_prefetch((const char *)(p + i + pf_dist), _MM_HINT_NTA);
                        _mm_prefetch((const char *)(p + i + pf_dist + 64), _MM_HINT_NTA);
                        _mm_prefetch((const char *)(p + i + pf_dist + 128), _MM_HINT_NTA);
                        _mm_prefetch((const char *)(p + i + pf_dist + 192), _MM_HINT_NTA);
                    }
                    s0 = _mm256_xor_si256(s0, _mm256_load_si256((const __m256i *)(p + i)));
                    s1 = _mm256_xor_si256(s1, _mm256_load_si256((const __m256i *)(p + i + 32)));
                    s2 = _mm256_xor_si256(s2, _mm256_load_si256((const __m256i *)(p + i + 64)));
                    s3 = _mm256_xor_si256(s3, _mm256_load_si256((const __m256i *)(p + i + 96)));
                    s4 = _mm256_xor_si256(s4, _mm256_load_si256((const __m256i *)(p + i + 128)));
                    s5 = _mm256_xor_si256(s5, _mm256_load_si256((const __m256i *)(p + i + 160)));
                    s6 = _mm256_xor_si256(s6, _mm256_load_si256((const __m256i *)(p + i + 192)));
                    s7 = _mm256_xor_si256(s7, _mm256_load_si256((const __m256i *)(p + i + 224)));
                }
            }
        } else {
            int b = tid % nbanks;
            int sub_id = tid / nbanks;
            int sub_nt = (nt + nbanks - 1 - b) / nbanks;
            size_t chunk = (bbytes / (size_t)sub_nt) & ~(size_t)255;
            size_t start = (size_t)sub_id * chunk;
            size_t end   = (sub_id == sub_nt - 1) ? bbytes : start + chunk;
            const uint8_t *p = banks[b];
            for (size_t i = start; i < end; i += 256) {
                if (pf_dist > 0) {
                    _mm_prefetch((const char *)(p + i + pf_dist), _MM_HINT_NTA);
                    _mm_prefetch((const char *)(p + i + pf_dist + 64), _MM_HINT_NTA);
                    _mm_prefetch((const char *)(p + i + pf_dist + 128), _MM_HINT_NTA);
                    _mm_prefetch((const char *)(p + i + pf_dist + 192), _MM_HINT_NTA);
                }
                s0 = _mm256_xor_si256(s0, _mm256_load_si256((const __m256i *)(p + i)));
                s1 = _mm256_xor_si256(s1, _mm256_load_si256((const __m256i *)(p + i + 32)));
                s2 = _mm256_xor_si256(s2, _mm256_load_si256((const __m256i *)(p + i + 64)));
                s3 = _mm256_xor_si256(s3, _mm256_load_si256((const __m256i *)(p + i + 96)));
                s4 = _mm256_xor_si256(s4, _mm256_load_si256((const __m256i *)(p + i + 128)));
                s5 = _mm256_xor_si256(s5, _mm256_load_si256((const __m256i *)(p + i + 160)));
                s6 = _mm256_xor_si256(s6, _mm256_load_si256((const __m256i *)(p + i + 192)));
                s7 = _mm256_xor_si256(s7, _mm256_load_si256((const __m256i *)(p + i + 224)));
            }
        }
        __m256i x = _mm256_xor_si256(
            _mm256_xor_si256(_mm256_xor_si256(s0, s1), _mm256_xor_si256(s2, s3)),
            _mm256_xor_si256(_mm256_xor_si256(s4, s5), _mm256_xor_si256(s6, s7)));
        tot += (uint64_t)_mm256_extract_epi64(x, 0);
    }
    double dt = now_s() - t0;
    sink = tot;
    (void)sink;
    return ((double)nbanks * (double)bbytes) / (dt * 1e9);
}

int main(int argc, char **argv) {
    int nbanks   = argc > 1 ? atoi(argv[1]) : 16;
    int nthreads = argc > 2 ? atoi(argv[2]) : 8;
    int pf_dist  = argc > 3 ? atoi(argv[3]) : 1024;
    size_t total  = 2ULL * 1024 * 1024 * 1024;
    size_t bbytes = ((total / (size_t)nbanks) + 2097151ULL) & ~2097151ULL;

    uint8_t **banks = calloc((size_t)nbanks, sizeof(uint8_t *));
    for (int b = 0; b < nbanks; b++) {
        banks[b] = mmap(NULL, bbytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (banks[b] == MAP_FAILED) { perror("mmap"); return 1; }
        madvise(banks[b], bbytes, MADV_HUGEPAGE);
    }
    #pragma omp parallel for num_threads(nthreads) schedule(static)
    for (int b = 0; b < nbanks; b++) memset(banks[b], (b & 0x7f) + 1, bbytes);

    double res[5];
    for (int r = -1; r < 5; r++) {
        double g = run_read(banks, nbanks, bbytes, nthreads, pf_dist);
        if (r >= 0) res[r] = g;
    }
    qsort(res, 5, sizeof(double), cmp_d);
    printf("{\"banks\":%d,\"threads\":%d,\"pf_dist\":%d,\"med_gbps\":%.2f,\"max_gbps\":%.2f}\n",
           nbanks, nthreads, pf_dist, res[2], res[4]);
    for (int b = 0; b < nbanks; b++) munmap(banks[b], bbytes);
    free(banks);
    return 0;
}
