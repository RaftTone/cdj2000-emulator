/* Host checks for emulator/qemu/cdj_stress.c: parsing, presets, draws. */
#include "cdj_stress.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(void)
{
    uint64_t a, b, v, stall;
    CdjStressRng r1, r2, r3;
    unsigned i, stalls = 0;
    const char *knob;

    /* Levels: unset and "off" are off; a typo is an error, not "off". */
    assert(cdj_stress_level(NULL) == 0);
    assert(cdj_stress_level("") == 0);
    assert(cdj_stress_level("off") == 0);
    assert(cdj_stress_level("0") == 0);
    assert(cdj_stress_level("light") == 1);
    assert(cdj_stress_level("heavy") == 2);
    assert(cdj_stress_level("Heavy") == -1);
    assert(cdj_stress_level("medium") == -1);

    /* Every preset value parses as its knob's consumer reads it. */
    for (i = 0; (knob = cdj_stress_knob(i)); i++) {
        int level;

        assert(cdj_stress_preset(0, knob) == NULL);
        for (level = 1; level <= 2; level++) {
            const char *p = cdj_stress_preset(level, knob);

            if (!p) {
                continue;
            }
            if (strstr(knob, "_STALL")) {
                assert(cdj_stress_pair(p, &a, &b) && a && b);
            } else {
                assert(cdj_stress_u64(p, &v) && v);
            }
        }
    }
    assert(i == 8);
    assert(cdj_stress_preset(2, "CDJ_SD_READ_BPS") == NULL);
    assert(!strcmp(cdj_stress_preset(2, "CDJ_MAIN_STALL"), "2000:1000"));
    assert(cdj_stress_preset(1, "CDJ_LINK_TX_US") == NULL);
    /* The slack must leave room for the lag (cdj_dsp_host.c raises it). */
    for (i = 1; i <= 2; i++) {
        uint64_t lag, slack;

        assert(cdj_stress_u64(cdj_stress_preset(i, "CDJ_C6727_LAG_US"), &lag));
        assert(cdj_stress_u64(cdj_stress_preset(i, "CDJ_C6727_SLACK_US"),
                              &slack));
        assert(slack >= lag + 1000);
    }

    /* Numbers: plain decimal only. */
    assert(cdj_stress_u64("0", &v) && v == 0);
    assert(cdj_stress_u64("18446744073709551609", &v));
    assert(!cdj_stress_u64("18446744073709551616", &v));
    assert(!cdj_stress_u64("", &v));
    assert(!cdj_stress_u64(NULL, &v));
    assert(!cdj_stress_u64("2M", &v));
    assert(!cdj_stress_u64("-1", &v));
    assert(!cdj_stress_u64("0x10", &v));
    assert(cdj_stress_pair("50:150", &a, &b) && a == 50 && b == 150);
    assert(!cdj_stress_pair("50", &a, &b));
    assert(!cdj_stress_pair("50:", &a, &b));
    assert(!cdj_stress_pair(":150", &a, &b));
    assert(!cdj_stress_pair("50:150:1", &a, &b));
    assert(!cdj_stress_pair("5 0:150", &a, &b));

    /* The same seed and stream repeat; another stream or seed does not. */
    cdj_stress_rng_init(&r1, 1, "sd");
    cdj_stress_rng_init(&r2, 1, "sd");
    cdj_stress_rng_init(&r3, 1, "usb");
    for (i = 0; i < 100; i++) {
        uint64_t x = cdj_stress_next(&r1);

        assert(x == cdj_stress_next(&r2));
        assert(x != cdj_stress_next(&r3));
    }
    cdj_stress_rng_init(&r1, 1, "main");
    cdj_stress_rng_init(&r2, 2, "main");
    assert(cdj_stress_next(&r1) != cdj_stress_next(&r2));
    /* Seed 0 is a seed like any other. */
    cdj_stress_rng_init(&r1, 0, "main");
    assert(cdj_stress_next(&r1) != cdj_stress_next(&r1));

    /* Ranges are inclusive and stay inside. */
    cdj_stress_rng_init(&r1, 7, "range");
    {
        unsigned seen[4] = {0};

        for (i = 0; i < 4000; i++) {
            v = cdj_stress_range(&r1, 10, 13);
            assert(v >= 10 && v <= 13);
            seen[v - 10]++;
        }
        for (i = 0; i < 4; i++) {
            assert(seen[i] > 800 && seen[i] < 1200);
        }
    }
    assert(cdj_stress_range(&r1, 5, 5) == 5);
    assert(cdj_stress_range(&r1, 5, 4) == 5);
    (void)cdj_stress_range(&r1, 0, UINT64_MAX);

    /* Reads: latency in 0..latency, a stall in 1 of `every`, within bounds. */
    cdj_stress_rng_init(&r1, 1, "sd");
    for (i = 0; i < 100000; i++) {
        v = cdj_stress_read_ns(&r1, 3000000, 50, 150000000, &stall);
        assert(stall <= 150000000);
        assert(v >= stall && v - stall <= 3000000);
        stalls += stall != 0;
    }
    assert(stalls > 1800 && stalls < 2200);     /* 2000 expected */
    /* Off parts draw nothing. */
    v = cdj_stress_read_ns(&r1, 0, 0, 0, &stall);
    assert(v == 0 && stall == 0);
    v = cdj_stress_read_ns(&r1, 0, 1, 5000000, &stall);
    assert(v == stall && stall >= 1 && stall <= 5000000);
    v = cdj_stress_read_ns(&r1, 0, 7, 0, &stall);
    assert(v == 0 && stall == 0);

    puts("stress ok");
    return 0;
}
