/* The policy of dvfsmgr-rpi5, with no QNX calls: levels, modes, clients' holds, the temperature caps and the
 * firmware's state. The resource manager (qnx/dvfsmgr.c) feeds it samples and requests and applies the level it
 * chooses; tests (tests/core_test.c) feed it the same with a simulated firmware. */
#ifndef DVFS_CORE_H
#define DVFS_CORE_H

#define DC_MAX_LEVELS 5
#define DC_MAX_CLIENTS 16
#define DC_MAX_CPUS 32
#define DC_SAFE_MHZ 1500 /* the firmware's minimum: the lowest level is this, and every end sets it */
#define DC_MAX_MHZ 2400  /* the firmware's maximum on this board */

enum dc_mode { DC_AUTO = 0, DC_SEMI = 1, DC_MAN = 2 };
enum dc_fw { DC_FW_OK, DC_FW_STALLED };

/* Reasons that leave only the lowest level allowed (bits). */
#define DC_LOW_TEMP_UNKNOWN 0x1
#define DC_LOW_THROTTLED 0x2

typedef struct {
    int seq;          /* sample number, from 1 */
    int temp_mc;      /* millidegrees C; < 0 when unknown */
    int throttled;    /* the firmware's throttle word; < 0 when unknown */
    int fan;          /* 0 to 255; < 0 when unknown */
    long rate_hz;     /* ARM rate as set; < 0 when unknown */
    long measured_hz; /* ARM rate as measured; < 0 when unknown */
    int volt_uv;      /* core voltage; < 0 when unknown */
    int ncpu;
    int load[DC_MAX_CPUS]; /* percent; < 0 when unknown */
} dc_sample;

typedef struct {
    int id;       /* the open file's number, 0 for a free slot */
    int pid;
    int min;      /* a minimum level held in automatic mode, -1 for none */
} dc_client;

typedef struct {
    int nlevels;
    int mhz[DC_MAX_LEVELS]; /* level 0 the highest */
    int off_mc, on_mc;      /* a level above the lowest is off at off_mc and on again below on_mc */
    int up_pct, down_pct;   /* automatic mode: busiest CPU above up_pct goes to the highest, below down_pct one down */
    int down_ticks;         /* ticks below down_pct before a step down */

    enum dc_mode mode;
    int controller;         /* client id holding semi-automatic mode, 0 for none */
    int semi_level;         /* the level that client asked for */
    int auto_level;         /* automatic mode's own level, moved only by the load in dc_tick */
    int level;              /* the level applied now: auto_level or the fixed level, with minimums and caps */
    int thermal_off;        /* 1 while the levels above the lowest are off for temperature */
    int low_reasons;        /* DC_LOW_* */
    enum dc_fw fw;
    int fw_fails;           /* firmware transactions failed in a row */
    int below;              /* ticks the load has been below down_pct */
    dc_sample last;
    dc_client clients[DC_MAX_CLIENTS];
} dc_state;

void dc_init(dc_state *s, const int *mhz, int n);
/* Parses "2400,2000,1500" into mhz[] (highest first, at most DC_MAX_MHZ, the lowest DC_SAFE_MHZ); returns
 * the count, or -1. */
int dc_parse_levels(const char *text, int *mhz);

/* A new sample; returns the level to apply. */
int dc_tick(dc_state *s, const dc_sample *in);
/* A firmware transaction ended; ok 0 counts towards stalled. */
void dc_fw_result(dc_state *s, int ok);
/* A tick wanting want_hz read rate_hz (-1 when unknown), the last set having been last_set_hz. *misses counts the
 * ticks in a row that want DC_SAFE_MHZ and read it unknown or above: the first of them always, each later one only
 * when the last set was DC_SAFE_MHZ (a client's set in between starts the count again); any other tick clears it.
 * Returns 1 when the count is over three: three sets of DC_SAFE_MHZ that did not take. */
int dc_safe_miss(int *misses, long want_hz, long rate_hz, long last_set_hz);

/* Requests, as QNX's DVFS devctls carry them; each returns 0 or an errno value. */
int dc_open(dc_state *s, int id, int pid);
void dc_close(dc_state *s, int id);
int dc_set_mode(dc_state *s, int id, int mode);
int dc_set_level(dc_state *s, int id, int level);
int dc_run_max(dc_state *s, int id);
int dc_run_min(dc_state *s, int id);
int dc_set_min(dc_state *s, int id, int level);
int dc_unset_min(dc_state *s, int id);

/* The lowest index (highest rate) allowed now. */
int dc_highest_allowed(const dc_state *s);
/* The level chosen from the present state, without a new sample. */
int dc_choose(dc_state *s);

/* The two status texts; return the length written (always NUL-terminated within size). */
int dc_text(const dc_state *s, char *buf, int size);
int dc_text_ext(const dc_state *s, char *buf, int size, int mgr_pid);

#endif
