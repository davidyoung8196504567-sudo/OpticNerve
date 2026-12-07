#include "dvfs_core.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef ENOTSUP
#define ENOTSUP 48
#endif

void dc_init(dc_state *s, const int *mhz, int n)
{
    memset(s, 0, sizeof *s);
    s->nlevels = n;
    memcpy(s->mhz, mhz, sizeof(int) * (size_t)n);
    s->off_mc = 70000;
    s->on_mc = 65000;
    s->up_pct = 80;
    s->down_pct = 30;
    s->down_ticks = 2;
    s->mode = DC_AUTO;
    s->level = s->auto_level = n - 1;
    s->low_reasons = DC_LOW_TEMP_UNKNOWN; /* nothing measured yet */
    s->last.temp_mc = s->last.throttled = s->last.fan = s->last.volt_uv = -1;
    s->last.rate_hz = s->last.measured_hz = -1;
    for (int i = 0; i < DC_MAX_CLIENTS; i++)
        s->clients[i].min = -1;
}

int dc_parse_levels(const char *text, int *mhz)
{
    int n = 0;
    const char *p = text;
    while (*p) {
        char *end;
        long v = strtol(p, &end, 10);
        if (end == p || v < 100 || v > DC_MAX_MHZ || n == DC_MAX_LEVELS)
            return -1;
        if (n > 0 && v >= mhz[n - 1])
            return -1; /* highest first, no repeats */
        mhz[n++] = (int)v;
        p = end;
        if (*p == ',' && p[1])
            p++;
        else if (*p)
            return -1;
    }
    return n > 0 && mhz[n - 1] == DC_SAFE_MHZ ? n : -1;
}

int dc_highest_allowed(const dc_state *s)
{
    if (s->low_reasons || s->fw == DC_FW_STALLED || s->thermal_off)
        return s->nlevels - 1;
    return 0;
}

static dc_client *find(dc_state *s, int id)
{
    for (int i = 0; i < DC_MAX_CLIENTS; i++)
        if (s->clients[i].id == id && id != 0)
            return &s->clients[i];
    return NULL;
}

/* The highest-rate (lowest index) minimum any client holds, or the lowest level when none does. */
static int floor_level(const dc_state *s)
{
    int f = s->nlevels - 1;
    for (int i = 0; i < DC_MAX_CLIENTS; i++)
        if (s->clients[i].id && s->clients[i].min >= 0 && s->clients[i].min < f)
            f = s->clients[i].min;
    return f;
}

int dc_choose(dc_state *s)
{
    int hi = dc_highest_allowed(s);
    int lvl;
    if (s->mode == DC_SEMI) {
        lvl = s->semi_level;
    } else {
        lvl = s->auto_level;
        int f = floor_level(s);
        if (lvl > f)
            lvl = f;
    }
    if (lvl < hi)
        lvl = hi;
    return lvl;
}

int dc_tick(dc_state *s, const dc_sample *in)
{
    s->last = *in;

    s->low_reasons &= ~(DC_LOW_TEMP_UNKNOWN | DC_LOW_THROTTLED);
    if (in->temp_mc < 0)
        s->low_reasons |= DC_LOW_TEMP_UNKNOWN;
    /* Raspberry Pi's throttle word: bits 0-3 are the conditions now (under-voltage, ARM capped, throttled, soft
     * temperature limit) */
    if (in->throttled < 0 || (in->throttled & 0xf))
        s->low_reasons |= DC_LOW_THROTTLED;

    if (in->temp_mc >= s->off_mc)
        s->thermal_off = 1;
    else if (in->temp_mc >= 0 && in->temp_mc < s->on_mc)
        s->thermal_off = 0;

    /* Automatic mode by load: the busiest CPU. With no load known it stays where it is (the lowest at start). */
    int busiest = -1;
    for (int i = 0; i < in->ncpu && i < DC_MAX_CPUS; i++)
        if (in->load[i] > busiest)
            busiest = in->load[i];
    /* auto_level moves in every mode, so that Auto resumes from the load's own level and not a held one */
    if (busiest < 0) {
        s->auto_level = s->nlevels - 1;
        s->below = 0;
    } else if (busiest > s->up_pct) {
        s->auto_level = 0;
        s->below = 0;
    } else if (busiest < s->down_pct) {
        if (++s->below >= s->down_ticks && s->auto_level < s->nlevels - 1) {
            s->auto_level++;
            s->below = 0;
        }
    } else {
        s->below = 0;
    }
    /* Never sit above what is allowed, so that a step down starts from the level in force. */
    int hi = dc_highest_allowed(s);
    if (s->auto_level < hi)
        s->auto_level = hi;
    s->level = dc_choose(s);
    return s->level;
}

void dc_fw_result(dc_state *s, int ok)
{
    if (ok) {
        s->fw_fails = 0;
        s->fw = DC_FW_OK;
    } else if (++s->fw_fails >= 3) {
        s->fw = DC_FW_STALLED;
    }
}

int dc_open(dc_state *s, int id, int pid)
{
    for (int i = 0; i < DC_MAX_CLIENTS; i++)
        if (s->clients[i].id == 0) {
            s->clients[i].id = id;
            s->clients[i].pid = pid;
            s->clients[i].min = -1;
            return 0;
        }
    return ENFILE;
}

void dc_close(dc_state *s, int id)
{
    dc_client *c = find(s, id);
    if (!c)
        return;
    if (s->controller == id) {
        s->controller = 0;
        s->mode = DC_AUTO;
    }
    c->id = 0;
    c->min = -1;
    s->level = dc_choose(s);
}

static int semi_check(dc_state *s, int id)
{
    if (s->controller && s->controller != id)
        return EBUSY;
    if (s->mode != DC_SEMI)
        return EACCES;
    return 0;
}

int dc_set_mode(dc_state *s, int id, int mode)
{
    if (mode < 0 || mode > DC_MAN)
        return EINVAL;
    if (mode == DC_MAN)
        return ENOTSUP;
    if (s->controller && s->controller != id)
        return EBUSY;
    if (mode == DC_SEMI) {
        if (s->mode == DC_AUTO) {
            s->controller = id;
            s->mode = DC_SEMI;
            s->semi_level = s->level; /* the level in force stays until the controller sets one */
        }
    } else {
        s->controller = 0;
        s->mode = DC_AUTO;
    }
    s->level = dc_choose(s);
    return 0;
}

int dc_set_level(dc_state *s, int id, int level)
{
    if (level < 0 || level >= s->nlevels)
        return EINVAL;
    int e = semi_check(s, id);
    if (e)
        return e;
    s->semi_level = level;
    s->level = dc_choose(s);
    return 0;
}

int dc_run_max(dc_state *s, int id)
{
    int e = semi_check(s, id);
    if (e)
        return e;
    s->semi_level = 0;
    s->level = dc_choose(s);
    return 0;
}

int dc_run_min(dc_state *s, int id)
{
    int e = semi_check(s, id);
    if (e)
        return e;
    s->semi_level = s->nlevels - 1;
    s->level = dc_choose(s);
    return 0;
}

int dc_set_min(dc_state *s, int id, int level)
{
    if (level < 0 || level >= s->nlevels)
        return EINVAL;
    dc_client *c = find(s, id);
    if (!c)
        return EBADF;
    if (s->mode != DC_AUTO)
        return EACCES;
    c->min = level;
    s->level = dc_choose(s);
    return 0;
}

int dc_unset_min(dc_state *s, int id)
{
    dc_client *c = find(s, id);
    if (!c)
        return EBADF;
    if (s->mode != DC_AUTO)
        return EACCES;
    c->min = -1;
    s->level = dc_choose(s);
    return 0;
}

static const char *mode_name(int m)
{
    return m == DC_AUTO ? "Auto" : m == DC_SEMI ? "Semi" : "Manual";
}

int dc_safe_miss(int *misses, long want_hz, long rate_hz, long last_set_hz)
{
    long safe = (long)DC_SAFE_MHZ * 1000000L;
    if (want_hz == safe && (rate_hz < 0 || rate_hz > safe + 1000000L) && (*misses == 0 || last_set_hz == safe))
        (*misses)++;
    else
        *misses = 0;
    return *misses > 3;
}

int dc_text(const dc_state *s, char *buf, int size)
{
    int n = 0;
#define OUT(...)                                                                                                      \
    do {                                                                                                              \
        if (n < size)                                                                                                 \
            n += snprintf(buf + n, (size_t)(size - n), __VA_ARGS__);                                                  \
    } while (0)
    const dc_sample *l = &s->last;
    if (l->temp_mc >= 0)
        OUT("Core Temp = %d\n", l->temp_mc / 1000);
    else
        OUT("Core Temp = -1\n");
    for (int i = 0; i < l->ncpu; i++)
        OUT("CPU%d Load = %d\n", i, l->load[i]);
    OUT("Mode = %s (%d)\n", mode_name(s->mode), s->mode);
    int f = floor_level(s), hi = dc_highest_allowed(s);
    for (int i = 0; i < s->nlevels; i++)
        OUT("%c Level %d: %d MHz%s%s\n", i == s->level ? '*' : ' ', i, s->mhz[i],
            s->mode == DC_AUTO && f == i && f < s->nlevels - 1 ? " [app min]" : "", i < hi ? " [thermal]" : "");
    OUT("freq %ld kHz\n", l->rate_hz >= 0 ? l->rate_hz / 1000 : -1L);
    OUT("volt %d uV\n", l->volt_uv);
    OUT("sample %d\n", l->seq);
    if (n >= size)
        n = size - 1;
    return n;
}

int dc_text_ext(const dc_state *s, char *buf, int size, int mgr_pid)
{
    int n = 0;
    const dc_sample *l = &s->last;
    int hi = dc_highest_allowed(s);
    OUT("version 0.1\n");
    OUT("manager_pid %d\n", mgr_pid);
    OUT("sample %d\n", l->seq);
    OUT("firmware %s\n", s->fw == DC_FW_OK ? "ok" : "stalled");
    OUT("mode %s\n", s->mode == DC_AUTO ? "auto" : "semi");
    int cpid = 0;
    for (int i = 0; i < DC_MAX_CLIENTS; i++)
        if (s->clients[i].id && s->clients[i].id == s->controller)
            cpid = s->clients[i].pid;
    OUT("controller_pid %d\n", cpid);
    OUT("level %d\n", s->level);
    OUT("semi_level %d\n", s->mode == DC_SEMI ? s->semi_level : -1); /* the controller's level, -1 in Auto */
    OUT("levels");
    for (int i = 0; i < s->nlevels; i++)
        OUT("%c%d", i ? ',' : ' ', s->mhz[i]);
    OUT("\nallowed_from %d\n", hi);
    OUT("lowest_only");
    if (!s->low_reasons && s->fw == DC_FW_OK && !s->thermal_off)
        OUT(" none");
    if (s->low_reasons & DC_LOW_TEMP_UNKNOWN)
        OUT(" temperature_unknown");
    if (s->low_reasons & DC_LOW_THROTTLED)
        OUT(" throttled");
    if (s->fw == DC_FW_STALLED)
        OUT(" firmware");
    if (s->thermal_off)
        OUT(" temperature");
    OUT("\ncap_off_mc %d\ncap_on_mc %d\n", s->off_mc, s->on_mc);
    OUT("temp_mc %d\nthrottled 0x%x\nfan %d\n", l->temp_mc, l->throttled < 0 ? 0xffffffffu : (unsigned)l->throttled,
        l->fan);
    OUT("rate_hz %ld\nmeasured_hz %ld\nvolt_uv %d\n", l->rate_hz, l->measured_hz, l->volt_uv);
    OUT("load");
    if (l->ncpu == 0)
        OUT(" -1");
    for (int i = 0; i < l->ncpu; i++)
        OUT("%c%d", i ? ',' : ' ', l->load[i]);
    OUT("\nclients");
    int any = 0;
    for (int i = 0; i < DC_MAX_CLIENTS; i++)
        if (s->clients[i].id) {
            OUT(" %d:%d", s->clients[i].pid, s->clients[i].min);
            any = 1;
        }
    if (!any)
        OUT(" none");
    OUT("\n");
#undef OUT
    if (n >= size)
        n = size - 1;
    return n;
}
