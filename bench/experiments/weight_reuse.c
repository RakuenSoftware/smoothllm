// Build and run with weight_reuse.py. All inputs are small integers so the
// float sums are exact. Each variant must agree on every row of both outputs.
#include <omp.h>
#include <stdio.h>
#include <stdlib.h>

enum { rows = MATRIX_ROWS, cols = 4096, repeats = 12 };
static float w[rows][cols], x[cols], y[cols];
static float a[rows], b[rows], ax[rows], by[rows], cx[rows], cy[rows];

static void pass(const float *v, float *out) {
    #pragma omp for schedule(static)
    for (int i = 0; i < rows; ++i) {
        float s = 0;
        #pragma omp simd reduction(+:s)
        for (int j = 0; j < cols; ++j)
            s += w[i][j] * v[j];
        out[i] = s;
    }
}

static void single(const float *v, float *out) {
    #pragma omp parallel
    {
        pass(v, out);
    }
}

static void pair(void) {
    #pragma omp parallel for schedule(static)
    for (int i = 0; i < rows; ++i) {
        float s = 0, t = 0;
        #pragma omp simd reduction(+:s,t)
        for (int j = 0; j < cols; ++j) {
            s += w[i][j] * x[j];
            t += w[i][j] * y[j];
        }
        ax[i] = s;
        by[i] = t;
    }
}

static double measure(int variant) {
    double start = omp_get_wtime();
    if (variant == 2) {
        #pragma omp parallel
        {
            pass(x, cx);
            pass(y, cy);
        }
    } else if (variant == 1) {
        pair();
    } else {
        single(x, a);
        single(y, b);
    }
    return (omp_get_wtime() - start) * 1000;
}

int main(void) {
    unsigned state = 17;
    for (int j = 0; j < cols; ++j) {
        x[j] = j % 7 - 3;
        y[j] = j % 11 - 5;
    }
    for (int i = 0; i < rows; ++i)
        for (int j = 0; j < cols; ++j) {
            state = state * 1664525u + 1013904223u;
            w[i][j] = (int)(state >> 28) - 8;
        }
    #pragma omp parallel
    {
        if (omp_get_num_threads() != omp_get_max_threads())
            abort();
    }
    measure(0);
    measure(1);
    measure(2);
    // Balance position and order across all three ways of doing the same work.
    const int orders[6][3] = {{0,1,2},{2,1,0},{1,2,0},{0,2,1},{2,0,1},{1,0,2}};
    for (int r = 0; r < repeats; ++r) {
        double ms[3];
        for (int pos = 0; pos < 3; ++pos) {
            int variant = orders[r % 6][pos];
            ms[variant] = measure(variant);
        }
        for (int i = 0; i < rows; ++i)
            if (a[i] != ax[i] || b[i] != by[i] || a[i] != cx[i] || b[i] != cy[i])
                return 1;
        printf("%.6f %.6f %.6f\n", ms[0], ms[1], ms[2]);
    }
    return 0;
}
