/* Tests of the policy core with a simulated firmware: no Pi, no resource manager. Exit status 0 when all pass.
 * Built for QNX by the Makefile; it uses only the C library, so it also builds with any host C compiler:
 *   cc -std=c11 -Icore -o core_test tests/core_test.c core/dvfs_core.c */
#include <errno.h>
#include <stdio.h>
#include <string.h>

#include "dvfs_core.h"

#ifndef ENOTSUP
#define ENOTSUP 48
#endif

static int fails, checks;
#define CHECK(c)                                                                                                      \
    do {                                                                                                              \
        checks++;                                                                                                     \
        if (!(c)) {                                                                                                   \
            fails++;                                                                                                  \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c);                                                       \
        }                                                                                                             \
    } while (0)

/* The simulated firmware: a rate that follows the last set, a temperature, a throttle word. */
static dc_sample sim(int seq, int temp_c, int throttled, int load)
{
    dc_sample s;
    memset(&s, 0, sizeof s);
    s.seq = seq;
    s.temp_mc = temp_c < 0 ? -1 : temp_c * 1000;
    s.throttled = throttled;
    s.fan = 0;
    s.rate_hz = 1500000000L;
    s.measured_hz = 1500000000L;
    s.volt_uv = 750000;
    s.ncpu = load < 0 ? 0 : 4;
    for (int i = 0; i < s.ncpu; i++)
        s.load[i] = i == 0 ? load : 0;
    return s;
}

int main(void)
{
    int mhz[DC_MAX_LEVELS];
    dc_state s;
    char buf[2048];

    /* DH01 the level table */
    CHECK(dc_parse_levels("2400,1500", mhz) == 2 && mhz[0] == 2400 && mhz[1] == 1500);
    CHECK(dc_parse_levels("2400,2000,1800,1500", mhz) == 4);
    CHECK(dc_parse_levels("1500,2400", mhz) == -1);
    CHECK(dc_parse_levels("2400,,1500", mhz) == -1);
    CHECK(dc_parse_levels("2400,2200,2000,1800,1600,1500", mhz) == -1);
    CHECK(dc_parse_levels("", mhz) == -1);

    int two[2] = {2400, 1500};
    dc_init(&s, two, 2);

    /* DH02 before any sample: lowest only, temperature unknown */
    CHECK(s.level == 1 && dc_highest_allowed(&s) == 1);
    dc_sample in = sim(1, 50, 0, -1);
    CHECK(dc_tick(&s, &in) == 1); /* Auto with no load input holds the lowest */

    /* DH03 Auto by load: busy goes straight to the highest; idle steps down after down_ticks */
    in = sim(2, 50, 0, 95);
    CHECK(dc_tick(&s, &in) == 0);
    in = sim(3, 50, 0, 10);
    CHECK(dc_tick(&s, &in) == 0);
    in = sim(4, 50, 0, 10);
    CHECK(dc_tick(&s, &in) == 1);

    /* DH04 the temperature cap with hysteresis */
    in = sim(5, 71, 0, 95);
    CHECK(dc_tick(&s, &in) == 1 && s.thermal_off);
    in = sim(6, 67, 0, 95);
    CHECK(dc_tick(&s, &in) == 1); /* still off between on and off */
    in = sim(7, 64, 0, 95);
    CHECK(dc_tick(&s, &in) == 0 && !s.thermal_off);
    /* unknown temperature and throttle bits leave only the lowest */
    in = sim(8, -1, 0, 95);
    CHECK(dc_tick(&s, &in) == 1);
    in = sim(9, 50, 0x4, 95);
    CHECK(dc_tick(&s, &in) == 1);
    in = sim(10, 50, 0x40000, 95); /* a bit that happened before, not now */
    CHECK(dc_tick(&s, &in) == 0);

    /* DH05 the firmware's state: three failures in a row stall it, one success clears it */
    dc_fw_result(&s, 0);
    dc_fw_result(&s, 0);
    CHECK(s.fw == DC_FW_OK);
    dc_fw_result(&s, 0);
    CHECK(s.fw == DC_FW_STALLED);
    in = sim(11, 50, 0, 95);
    CHECK(dc_tick(&s, &in) == 1);
    dc_fw_result(&s, 1);
    in = sim(12, 50, 0, 95);
    CHECK(dc_tick(&s, &in) == 0);

    /* DH06 modes and who holds them */
    dc_init(&s, two, 2);
    in = sim(1, 50, 0, 5);
    dc_tick(&s, &in);
    CHECK(dc_open(&s, 1, 100) == 0 && dc_open(&s, 2, 200) == 0);
    CHECK(dc_set_level(&s, 1, 0) == EACCES); /* a level needs semi-automatic mode */
    CHECK(dc_set_mode(&s, 1, DC_MAN) == ENOTSUP);
    CHECK(dc_set_mode(&s, 1, 3) == EINVAL);
    CHECK(dc_set_mode(&s, 1, DC_SEMI) == 0);
    CHECK(dc_set_mode(&s, 2, DC_SEMI) == EBUSY);
    CHECK(dc_set_level(&s, 2, 0) == EBUSY);
    CHECK(dc_set_level(&s, 1, 2) == EINVAL);
    CHECK(dc_set_level(&s, 1, 0) == 0 && s.level == 0);
    CHECK(dc_set_min(&s, 2, 0) == EACCES); /* minimums are for automatic mode */
    in = sim(2, 50, 0, 5);
    CHECK(dc_tick(&s, &in) == 0); /* a fixed level ignores load */
    in = sim(3, 72, 0, 5);
    CHECK(dc_tick(&s, &in) == 1); /* but not the cap */
    in = sim(4, 60, 0, 5);
    CHECK(dc_tick(&s, &in) == 0); /* and comes back after it */
    CHECK(dc_run_min(&s, 1) == 0 && s.level == 1);
    CHECK(dc_run_max(&s, 1) == 0 && s.level == 0);
    dc_close(&s, 1); /* the controller's end returns to Auto */
    CHECK(s.mode == DC_AUTO && s.controller == 0);

    /* DH07 a minimum held in Auto, released by unset or by close */
    in = sim(5, 50, 0, 5);
    dc_tick(&s, &in);
    in = sim(6, 50, 0, 5);
    CHECK(dc_tick(&s, &in) == 1);
    CHECK(dc_set_min(&s, 2, 0) == 0 && s.level == 0);
    in = sim(7, 50, 0, 5);
    CHECK(dc_tick(&s, &in) == 0);
    in = sim(8, 72, 0, 5);
    CHECK(dc_tick(&s, &in) == 1); /* the cap beats a minimum */
    CHECK(dc_unset_min(&s, 2) == 0);
    CHECK(dc_set_min(&s, 2, 0) == 0);
    dc_close(&s, 2);
    in = sim(9, 50, 0, 5);
    dc_tick(&s, &in);
    in = sim(10, 50, 0, 5);
    CHECK(dc_tick(&s, &in) == 1);

    /* DH09 (review C-11) a released hold does not leave Auto at the held level under a middling load */
    int four[4] = {2400, 2000, 1800, 1500};
    dc_init(&s, four, 4);
    in = sim(1, 50, 0, 50);
    dc_tick(&s, &in);
    CHECK(dc_open(&s, 1, 100) == 0 && dc_set_mode(&s, 1, DC_SEMI) == 0 && dc_set_level(&s, 1, 0) == 0);
    in = sim(2, 50, 0, 50);
    CHECK(dc_tick(&s, &in) == 0);
    dc_close(&s, 1);
    for (int i = 3; i < 6; i++) {
        in = sim(i, 50, 0, 50);
        dc_tick(&s, &in);
    }
    CHECK(s.level == 3); /* Auto's own level at 50 % load: where it was before the hold */
    /* the controller setting Auto itself, under a middling load: the same */
    CHECK(dc_open(&s, 2, 200) == 0 && dc_set_mode(&s, 2, DC_SEMI) == 0 && dc_set_level(&s, 2, 0) == 0);
    CHECK(dc_set_mode(&s, 2, DC_AUTO) == 0 && s.level == 3);
    /* a non-controller's close in semi-automatic mode changes nothing */
    CHECK(dc_open(&s, 3, 300) == 0 && dc_set_mode(&s, 2, DC_SEMI) == 0 && dc_set_level(&s, 2, 1) == 0);
    dc_close(&s, 3);
    CHECK(s.mode == DC_SEMI && s.level == 1);
    dc_text_ext(&s, buf, sizeof buf, 1);
    CHECK(strstr(buf, "\nlevel 1\nsemi_level 1\n"));
    in = sim(6, 72, 0, 50); /* above the cap: the level in force drops to the lowest, the asked one stays */
    dc_tick(&s, &in);
    dc_text_ext(&s, buf, sizeof buf, 1);
    CHECK(strstr(buf, "\nlevel 3\nsemi_level 1\n"));
    dc_close(&s, 2);

    /* DH10 (C-12) the cap's edges, the table's limits, a full client table, a stalled firmware's text */
    dc_init(&s, two, 2);
    in = sim(1, 70, 0, 95);
    CHECK(dc_tick(&s, &in) == 1 && s.thermal_off); /* off at exactly 70 C */
    in = sim(2, 65, 0, 95);
    CHECK(dc_tick(&s, &in) == 1); /* still off at exactly 65 C */
    in = sim(3, 64, 0, 95);
    CHECK(dc_tick(&s, &in) == 0);
    CHECK(dc_parse_levels("2400,1500,", mhz) == -1 && dc_parse_levels("2400,1500x", mhz) == -1);
    CHECK(dc_parse_levels("2400,2000", mhz) == -1); /* the lowest must be at most 1500, the fallback */
    CHECK(dc_parse_levels("3000,1500", mhz) == -1); /* above the firmware's maximum */
    CHECK(dc_parse_levels("2400,1200", mhz) == -1); /* below the firmware's minimum */
    for (int i = 1; i <= DC_MAX_CLIENTS; i++)
        CHECK(dc_open(&s, i, i) == 0);
    CHECK(dc_open(&s, 99, 99) == ENFILE);
    for (int i = 1; i <= DC_MAX_CLIENTS; i++)
        dc_close(&s, i);
    dc_fw_result(&s, 0);
    dc_fw_result(&s, 0);
    dc_fw_result(&s, 0);
    dc_text_ext(&s, buf, sizeof buf, 1);
    CHECK(strstr(buf, "firmware stalled\n") && strstr(buf, "lowest_only firmware") && s.level == 0);
    in = sim(4, 50, 0, 95);
    CHECK(dc_tick(&s, &in) == 1);

    /* DH08 the texts carry the sample number and the keys the panel reads */
    dc_init(&s, two, 2);
    for (int i = 1; i <= 10; i++) {
        in = sim(i, 50, 0, 5);
        dc_tick(&s, &in);
    }
    dc_text(&s, buf, sizeof buf);
    CHECK(strstr(buf, "Mode = Auto (0)") && strstr(buf, "sample 10") && strstr(buf, "* Level 1: 1500 MHz"));
    dc_text_ext(&s, buf, sizeof buf, 42);
    CHECK(strstr(buf, "manager_pid 42\n") && strstr(buf, "levels 2400,1500\n") && strstr(buf, "temp_mc 50000\n") &&
          strstr(buf, "lowest_only none\n") && strstr(buf, "clients none\n") && strstr(buf, "semi_level -1\n"));
    CHECK(dc_text(&s, buf, 16) == 15 && buf[15] == 0); /* truncation stays inside the buffer */

    /* DH11 1500 MHz wanted and not reached: the fourth miss in a row ends; a set of another rate in between, a
     * reading of 1500 MHz or another rate wanted starts the count again; the first miss after that counts */
    {
        const long lo = 1500000000L, hi = 2400000000L;
        int m = 0;
        CHECK(!dc_safe_miss(&m, lo, hi, hi) && m == 1); /* the first counts whatever was set last */
        CHECK(!dc_safe_miss(&m, lo, hi, lo) && !dc_safe_miss(&m, lo, -1, lo) && m == 3); /* a failed read counts */
        CHECK(dc_safe_miss(&m, lo, hi, lo) && m == 4);
        m = 3;
        CHECK(!dc_safe_miss(&m, lo, hi, hi) && m == 0); /* a client's 2400 set in between */
        CHECK(!dc_safe_miss(&m, lo, hi, hi) && m == 1);
        CHECK(!dc_safe_miss(&m, lo, lo, lo) && m == 0); /* reached */
        m = 3;
        CHECK(!dc_safe_miss(&m, hi, hi, lo) && m == 0); /* another rate wanted */
        m = 3;
        CHECK(!dc_safe_miss(&m, lo, lo + 1000000L, lo) && m == 0); /* within 1 MHz is reached */
    }

    printf("%s: %d of %d checks passed\n", fails ? "FAIL" : "PASS", checks - fails, checks);
    return fails != 0;
}
