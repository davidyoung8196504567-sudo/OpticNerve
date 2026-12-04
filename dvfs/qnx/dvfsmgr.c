/* dvfsmgr-rpi5: sets the Raspberry Pi 5's ARM clock among a table of levels, and serves QNX's DVFS requests
 * (<hw/dvfs_api.h>) on /dev/dvfs, with a key-value status on /dev/dvfs_ext.
 *
 *   dvfsmgr-rpi5 [-l 2400,1500] [-t off_c,on_c] [-p prio] [-v]
 *   dvfsmgr-rpi5 -r      the restore: ends this manager's firmware calls still running (abandoned or orphaned), sets
 *                        1500 MHz and reads it back twice, 1 s apart; exit status 0 only when both read 1500 MHz
 *
 * Runs as root (it reads the CPU idle times of process 1 and attaches under /dev). The firmware is reached through
 * /system/bin/vcmailbox, one child per transaction with a 1 s limit. It runs FIFO at -p (default 64, the first
 * privileged priority), above every unprivileged thread, so that no load at priority 63 or below can starve the
 * temperature cap. At its end, by SIGTERM, SIGINT, SIGHUP or SIGQUIT,
 * it sets 1500 MHz; so does dvfsmgr.sh after any end. With the firmware stalled (three failed calls in a row) and the
 * rate not known to be 1500 MHz, it ends itself, so that dvfsmgr.sh's restore runs. */
#include <devctl.h>
#include <sys/types.h>

#include <hw/dvfs_api.h>

struct dvfs_ocb;
#define IOFUNC_OCB_T struct dvfs_ocb
#define RESMGR_OCB_T struct dvfs_ocb
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/neutrino.h>
#include <sys/procfs.h>
#include <sys/syspage.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "dvfs_core.h"

_Static_assert(sizeof(dvfs_data_t) == 12, "dvfs_data_t");
_Static_assert(sizeof(dvfs_status_t) == 152, "dvfs_status_t");
_Static_assert((unsigned)DVFS_DEVCTL_SET_MIN == 0x800C0600u && (unsigned)DVFS_DEVCTL_UNSET_MIN == 0x800C0601u &&
                   (unsigned)DVFS_DEVCTL_SET_MODE == 0x800C0602u && (unsigned)DVFS_DEVCTL_SET_PWR_LVL == 0x800C0603u &&
                   (unsigned)DVFS_DEVCTL_GETSTATUS == 0x40980604u && (unsigned)DVFS_DEVCTL_RUN_MAX == 0x800C0605u &&
                   (unsigned)DVFS_DEVCTL_RUN_MIN == 0x800C0606u,
               "DVFS request values");

#define VCMAILBOX "/system/bin/vcmailbox"
#define TAG_GET_RATE 0x00030002
#define TAG_GET_MEASURED 0x00030047
#define TAG_GET_VOLT 0x00030003
#define TAG_GET_TEMP 0x00030006
#define TAG_GET_THROTTLED 0x00030046
#define TAG_SET_RATE 0x00038002
#define CLK_ARM 3
#define VOLT_CORE 1
#define TICK_CODE (_PULSE_CODE_MINAVAIL + 1)
#define STOP_CODE (_PULSE_CODE_MINAVAIL + 2)

struct dvfs_ocb {
    iofunc_ocb_t hdr;
    int id;     /* client id in the core, 0 for /dev/dvfs_ext */
    int held;   /* 1 once a request took a client slot in the core (not at open: a reader takes none) */
    char *text; /* the status text this open file is reading */
    int len;
};

static dc_state S;
static iofunc_attr_t attr_dvfs, attr_ext;
static int next_id = 1;
static int verbose;
static volatile sig_atomic_t stopping;
static int stop_coid = -1; /* the signal handler's pulse wakes the receive, so that a signal is not left waiting */

/* The firmware calls in flight or abandoned, by process ID, also in KIDS_FILE: a set that lands late would undo a
 * restore, so the restore (-r, and the manager's own end) kills them first. */
#define KIDS_FILE "/dev/shmem/dvfsmgr-rpi5.calls"
#define MAX_KIDS 16
static pid_t kids[MAX_KIDS];

static void kids_save(void)
{
    FILE *f = fopen(KIDS_FILE, "w");
    if (!f)
        return;
    for (int i = 0; i < MAX_KIDS; i++)
        if (kids[i])
            fprintf(f, "%d\n", kids[i]);
    fclose(f);
}

static void kids_set(pid_t old, pid_t now)
{
    for (int i = 0; i < MAX_KIDS; i++)
        if (kids[i] == old) {
            kids[i] = now;
            break;
        }
    kids_save();
}

/* 1 while the process is a vcmailbox (a process ID can be reused). */
static int is_call(pid_t pid)
{
    char path[64], exe[256] = {0};
    snprintf(path, sizeof path, "/proc/%d/exefile", pid);
    int fd = open(path, O_RDONLY);
    if (fd < 0)
        return 0;
    ssize_t n = read(fd, exe, sizeof exe - 1);
    close(fd);
    return n > 0 && strstr(exe, "vcmailbox") != NULL;
}

/* Kills every recorded call (each process ID once), then waits up to 1 s in all for them to go; keeps only the
 * survivors in the record and returns how many there are. */
static int add_pid(pid_t *all, int n, pid_t pid)
{
    for (int k = 0; k < n; k++)
        if (all[k] == pid)
            return n;
    if (pid > 0 && n < 2 * MAX_KIDS)
        all[n++] = pid;
    return n;
}

static int kill_calls(void)
{
    pid_t all[2 * MAX_KIDS];
    int n = 0, pid;
    FILE *f = fopen(KIDS_FILE, "r");
    if (f) {
        while (fscanf(f, "%d", &pid) == 1)
            n = add_pid(all, n, pid);
        fclose(f);
    }
    for (int i = 0; i < MAX_KIDS; i++)
        n = add_pid(all, n, kids[i]);
    memset(kids, 0, sizeof kids);
    for (int i = 0; i < n; i++)
        if (is_call(all[i]))
            kill(all[i], SIGKILL);
    int left = 0;
    for (int t = 0; t < 100; t++) {
        left = 0;
        for (int i = 0; i < n; i++)
            if (all[i] && is_call(all[i]))
                left++;
            else
                all[i] = 0;
        if (!left)
            break;
        usleep(10000);
    }
    left = 0;
    for (int i = 0; i < n; i++)
        if (all[i] && left < MAX_KIDS)
            kids[left++] = all[i];
    if (left)
        kids_save();
    else
        unlink(KIDS_FILE);
    return left;
}

/* ---- firmware, through vcmailbox ---- */

/* Runs vcmailbox with the words given; on success fills out[] with the tag's value words and returns their count,
 * else -1. vcmailbox's arguments: tag, buffer bytes, request bytes, values. */
static int fw_call(unsigned tag, int bufbytes, int reqbytes, const unsigned *vals, int nvals, unsigned *out, int maxout)
{
    char argbuf[8][16];
    char *argv[12];
    int a = 0;
    argv[a++] = VCMAILBOX;
    snprintf(argbuf[0], sizeof argbuf[0], "0x%08x", tag);
    snprintf(argbuf[1], sizeof argbuf[1], "%d", bufbytes);
    snprintf(argbuf[2], sizeof argbuf[2], "%d", reqbytes);
    argv[a++] = argbuf[0];
    argv[a++] = argbuf[1];
    argv[a++] = argbuf[2];
    for (int i = 0; i < nvals && i < 5; i++) {
        snprintf(argbuf[3 + i], sizeof argbuf[3 + i], "%u", vals[i]);
        argv[a++] = argbuf[3 + i];
    }
    argv[a] = NULL;

    int p[2];
    if (pipe(p) < 0)
        return -1;
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_adddup2(&fa, p[1], 1);
    posix_spawn_file_actions_adddup2(&fa, p[1], 2);
    posix_spawn_file_actions_addclose(&fa, p[0]);
    pid_t pid;
    int rc = posix_spawn(&pid, VCMAILBOX, &fa, NULL, argv, NULL);
    posix_spawn_file_actions_destroy(&fa);
    close(p[1]);
    if (rc != 0) {
        close(p[0]);
        return -1;
    }
    kids_set(0, pid);
    char buf[512];
    int len = 0, timed_out = 0;
    struct timespec t0, t;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (;;) {
        clock_gettime(CLOCK_MONOTONIC, &t);
        int left = 1000 - (int)((t.tv_sec - t0.tv_sec) * 1000 + (t.tv_nsec - t0.tv_nsec) / 1000000);
        if (left <= 0) {
            timed_out = 1;
            break;
        }
        struct pollfd pf = {p[0], POLLIN, 0};
        int pr = poll(&pf, 1, left);
        if (pr < 0 && errno == EINTR)
            continue;
        if (pr <= 0) {
            timed_out = 1;
            break;
        }
        ssize_t r = read(p[0], buf + len, sizeof buf - 1 - (size_t)len);
        if (r < 0 && errno == EINTR)
            continue;
        if (r <= 0)
            break;
        len += (int)r;
        if (len >= (int)sizeof buf - 1)
            break;
    }
    close(p[0]);
    if (timed_out)
        kill(pid, SIGKILL);
    /* Reaped within 2 s or abandoned: a child stuck in a driver that does not let it go must not stop the manager. */
    int st = 0, reaped = 0;
    for (int i = 0; i < 200 && !reaped; i++) {
        if (waitpid(pid, &st, WNOHANG) == pid) {
            reaped = 1;
        } else {
            if (i == 100)
                kill(pid, SIGKILL);
            usleep(10000);
        }
    }
    if (!reaped) {
        fprintf(stderr, "dvfsmgr: vcmailbox %d did not end; abandoned (kept in %s)\n", pid, KIDS_FILE);
        return -1;
    }
    kids_set(pid, 0);
    buf[len] = 0;
    if (verbose > 1)
        fprintf(stderr, "vcmailbox 0x%08x -> %s", tag, buf);
    if (timed_out || !WIFEXITED(st) || WEXITSTATUS(st) != 0)
        return -1;

    /* The output is the property buffer as words; find the tag and take the values after its three header words. */
    unsigned w[64];
    int nw = 0;
    char *s = buf;
    while (*s && nw < 64) {
        char *end;
        unsigned long v = strtoul(s, &end, 0);
        if (end == s) {
            s++;
            continue;
        }
        w[nw++] = (unsigned)v;
        s = end;
    }
    for (int i = 0; i + 2 < nw; i++)
        if (w[i] == tag && (w[i + 2] & 0x80000000u)) {
            int n = (int)((w[i + 2] & 0x7fffffffu) / 4);
            if (n > maxout)
                n = maxout;
            if (i + 3 + n > nw)
                return -1;
            memcpy(out, &w[i + 3], sizeof(unsigned) * (size_t)n);
            return n;
        }
    return -1;
}

/* A read of one value for an id (clock, voltage, sensor): returns 0 and the value, else -1. */
static int fw_get(unsigned tag, unsigned id, unsigned *val)
{
    unsigned in[2] = {id, 0}, out[2];
    int n = fw_call(tag, 8, 8, in, 2, out, 2);
    /* The measured-rate tag answers with id 0 on this firmware, so only the value is taken from it. */
    int ok = n == 2 && (out[0] == id || tag == TAG_GET_MEASURED);
    dc_fw_result(&S, ok);
    if (!ok)
        return -1;
    *val = out[1];
    return 0;
}

static int fw_set_rate(long hz)
{
    unsigned in[3] = {CLK_ARM, (unsigned)hz, 0}, out[2];
    int n = fw_call(TAG_SET_RATE, 12, 8, in, 3, out, 2);
    unsigned got = n >= 2 ? out[1] : 0;
    if (n >= 2 && got != (unsigned)hz)
        n = -1; /* answered with another rate: a failure, for the stall count too */
    dc_fw_result(&S, n >= 2);
    if (verbose)
        fprintf(stderr, "dvfsmgr: set %ld Hz -> %s %u\n", hz, n >= 2 ? "answer" : "failed", got);
    return n >= 2 ? 0 : -1;
}

/* ---- CPU load, from the idle threads of process 1 (priority 0, one for each CPU) ---- */

static int ncpu;
static clockid_t idle_clock[DC_MAX_CPUS];
static uint64_t idle_prev[DC_MAX_CPUS];
static uint64_t wall_prev;

static int load_init(void)
{
    ncpu = _syspage_ptr->num_cpu;
    if (ncpu > DC_MAX_CPUS)
        ncpu = DC_MAX_CPUS;
    int fd = open("/proc/1/ctl", O_RDONLY);
    if (fd < 0)
        return -1;
    int found[DC_MAX_CPUS] = {0}, nfound = 0;
    procfs_status st;
    for (int tid = 1;; tid = st.tid + 1) {
        memset(&st, 0, sizeof st);
        st.tid = tid;
        if (devctl(fd, DCMD_PROC_TIDSTATUS, &st, sizeof st, 0) != EOK || st.tid < tid)
            break;
        if (st.priority == 0 && st.last_cpu < (unsigned)ncpu && !found[st.last_cpu]) {
            found[st.last_cpu] = 1;
            idle_clock[st.last_cpu] = ClockId(1, st.tid);
            nfound++;
        }
    }
    close(fd);
    if (nfound != ncpu) {
        ncpu = 0;
        return -1;
    }
    return 0;
}

static void load_sample(dc_sample *o)
{
    o->ncpu = 0;
    if (ncpu == 0)
        return;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    uint64_t wall = (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
    for (int i = 0; i < ncpu; i++) {
        uint64_t ns = 0;
        if (ClockTime(idle_clock[i], NULL, &ns) == -1) {
            o->ncpu = 0;
            return;
        }
        if (wall_prev && wall > wall_prev) {
            uint64_t busy = 100 - (ns - idle_prev[i]) * 100 / (wall - wall_prev);
            o->load[i] = busy > 100 ? 0 : (int)busy;
        } else {
            o->load[i] = -1;
        }
        idle_prev[i] = ns;
    }
    wall_prev = wall;
    o->ncpu = wall_prev ? ncpu : 0;
}

/* ---- the fan, read in a thread of its own: /dev/fan has no time limit, and a driver that stops replying must not
 * stop the tick (and with it the temperature cap) ---- */

static pthread_mutex_t fan_lock = PTHREAD_MUTEX_INITIALIZER;
static int fan_rpm = -1;
static time_t fan_at = -100; /* CLOCK_MONOTONIC seconds of the last good read */

static void *fan_thread(void *arg)
{
    (void)arg;
    for (;;) {
        int fd = open("/dev/fan", O_RDONLY);
        if (fd >= 0) {
            char b[16] = {0};
            if (read(fd, b, sizeof b - 1) > 0) {
                struct timespec now;
                clock_gettime(CLOCK_MONOTONIC, &now);
                pthread_mutex_lock(&fan_lock);
                fan_rpm = atoi(b);
                fan_at = now.tv_sec;
                pthread_mutex_unlock(&fan_lock);
            }
            close(fd);
        }
        sleep(1);
    }
    return NULL;
}

/* ---- the tick: sample, decide, apply ---- */

static void tick(void)
{
    dc_sample in;
    memset(&in, 0, sizeof in);
    in.seq = S.last.seq + 1;
    unsigned v;
    in.rate_hz = fw_get(TAG_GET_RATE, CLK_ARM, &v) == 0 ? (long)v : -1;
    in.measured_hz = fw_get(TAG_GET_MEASURED, CLK_ARM, &v) == 0 ? (long)v : -1;
    in.volt_uv = fw_get(TAG_GET_VOLT, VOLT_CORE, &v) == 0 ? (int)v : -1;
    in.temp_mc = fw_get(TAG_GET_TEMP, 0, &v) == 0 ? (int)v : -1;
    unsigned thr[1], zero[1] = {0};
    int n = fw_call(TAG_GET_THROTTLED, 4, 4, zero, 1, thr, 1);
    dc_fw_result(&S, n == 1);
    in.throttled = n == 1 ? (int)(thr[0] & 0x7fffffff) : -1;
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    pthread_mutex_lock(&fan_lock);
    in.fan = now.tv_sec - fan_at <= 3 ? fan_rpm : -1;
    pthread_mutex_unlock(&fan_lock);
    load_sample(&in);

    if (S.fw == DC_FW_STALLED && in.rate_hz != (long)DC_SAFE_MHZ * 1000000L) {
        fprintf(stderr, "dvfsmgr: firmware not answering, rate not known to be %d MHz: ending for the restore\n",
                DC_SAFE_MHZ);
        exit(3);
    }
    int level = dc_tick(&S, &in);
    long want = (long)S.mhz[level] * 1000000L;
    if (in.rate_hz < 0 || labs(in.rate_hz - want) > 1000000L)
        fw_set_rate(want);
    if (verbose)
        fprintf(stderr, "dvfsmgr: sample %d %ld Hz %d mC throttled 0x%x level %d\n", in.seq, in.rate_hz, in.temp_mc,
                (unsigned)in.throttled, level);
}

/* ---- the resource manager ---- */

static struct dvfs_ocb *ocb_calloc(resmgr_context_t *ctp, iofunc_attr_t *attr)
{
    struct dvfs_ocb *o = calloc(1, sizeof *o);
    if (!o)
        return NULL;
    (void)ctp;
    if (attr == &attr_dvfs)
        o->id = next_id++;
    return o;
}

static void ocb_free(struct dvfs_ocb *o)
{
    if (o->held) {
        dc_close(&S, o->id);
        long want = (long)S.mhz[S.level] * 1000000L;
        if (S.last.rate_hz < 0 || labs(S.last.rate_hz - want) > 1000000L)
            fw_set_rate(want), S.last.rate_hz = -1;
    }
    free(o->text);
    free(o);
}

static int io_read(resmgr_context_t *ctp, io_read_t *msg, struct dvfs_ocb *o)
{
    int e = iofunc_read_verify(ctp, msg, &o->hdr, NULL);
    if (e != EOK)
        return e;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;
    if (!o->text || o->hdr.offset == 0) {
        free(o->text);
        o->text = malloc(4096);
        if (!o->text)
            return ENOMEM;
        o->len = o->id ? dc_text(&S, o->text, 4096) : dc_text_ext(&S, o->text, 4096, getpid());
    }
    off_t off = o->hdr.offset;
    size_t avail = off >= 0 && off < (off_t)o->len ? (size_t)(o->len - off) : 0;
    int n = (int)(avail < (size_t)msg->i.nbytes ? avail : (size_t)msg->i.nbytes); /* both at most 4096 here */
    _IO_SET_READ_NBYTES(ctp, n);
    o->hdr.offset += n;
    if (n == 0)
        return _RESMGR_NPARTS(0);
    SETIOV(ctp->iov, o->text + off, n);
    return _RESMGR_NPARTS(1);
}

static int io_devctl(resmgr_context_t *ctp, io_devctl_t *msg, struct dvfs_ocb *o)
{
    if (ctp->rcvid == 0)
        return ENOSYS; /* part of a combine message */
    unsigned cmd = (unsigned)msg->i.dcmd;
    int is_get = cmd == (unsigned)DVFS_DEVCTL_GETSTATUS;
    int is_set = cmd == (unsigned)DVFS_DEVCTL_SET_MIN || cmd == (unsigned)DVFS_DEVCTL_UNSET_MIN ||
                 cmd == (unsigned)DVFS_DEVCTL_SET_MODE || cmd == (unsigned)DVFS_DEVCTL_SET_PWR_LVL ||
                 cmd == (unsigned)DVFS_DEVCTL_RUN_MAX || cmd == (unsigned)DVFS_DEVCTL_RUN_MIN;
    if ((!is_get && !is_set) || !o->id)
        return iofunc_devctl_default(ctp, msg, &o->hdr);
    if (is_set && !(o->hdr.ioflag & _IO_FLAG_WR))
        return EPERM;
    if (is_get && !(o->hdr.ioflag & _IO_FLAG_RD))
        return EPERM;

    dvfs_data_t d;
    if (is_set) {
        if (ctp->size < (int)(sizeof msg->i + sizeof d) || msg->i.nbytes < sizeof d)
            return EBADMSG;
        memcpy(&d, _DEVCTL_DATA(msg->i), sizeof d);
        if (!o->held) {
            int e = dc_open(&S, o->id, ctp->info.pid);
            if (e)
                return e;
            o->held = 1;
        }
    }
    memset(&msg->o, 0, sizeof msg->o);
    void *data = _DEVCTL_DATA(msg->o);
    if (is_get) {
        if (ctp->info.dstmsglen < (_Ssize64t)(sizeof msg->o + sizeof(dvfs_status_t)))
            return EINVAL;
        dvfs_status_t st;
        memset(&st, 0, sizeof st);
        for (int i = 0; i < 32; i++)
            st.cpuload[i] = i < S.last.ncpu ? S.last.load[i] : -1;
        st.temperature = S.last.temp_mc >= 0 ? S.last.temp_mc / 1000 : -1;
        st.pwrlevl = S.level;
        st.mode = S.mode;
        st.total_pwrlvl = S.nlevels;
        st.freq = S.last.rate_hz >= 0 ? (int)(S.last.rate_hz / 1000) : -1;
        st.volt = S.last.volt_uv;
        memcpy(data, &st, sizeof st);
        msg->o.nbytes = sizeof st;
        return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o + sizeof st);
    }
    int e;
    switch (cmd) {
    case (unsigned)DVFS_DEVCTL_SET_MIN:
        e = dc_set_min(&S, o->id, d.reql);
        break;
    case (unsigned)DVFS_DEVCTL_UNSET_MIN:
        e = dc_unset_min(&S, o->id);
        break;
    case (unsigned)DVFS_DEVCTL_SET_MODE:
        e = dc_set_mode(&S, o->id, d.reql);
        break;
    case (unsigned)DVFS_DEVCTL_SET_PWR_LVL:
        e = dc_set_level(&S, o->id, d.reql);
        break;
    case (unsigned)DVFS_DEVCTL_RUN_MAX:
        e = dc_run_max(&S, o->id);
        break;
    default:
        e = dc_run_min(&S, o->id);
        break;
    }
    if (e)
        return e;
    /* Apply at once, so that a client sees its level in the next status. */
    long want = (long)S.mhz[S.level] * 1000000L;
    if (S.last.rate_hz < 0 || labs(S.last.rate_hz - want) > 1000000L)
        if (fw_set_rate(want) == 0)
            S.last.rate_hz = -1; /* unknown until the next sample reads it */
    return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o);
}

/* -r: the restore, for dvfsmgr.sh. */
static int restore(void)
{
    int stuck = kill_calls();
    if (stuck) /* a set still in the driver could land after ours: set anyway, but not confirmed, so that the
                * guardian sets again every 5 s until none is left */
        fprintf(stderr, "dvfsmgr: %d firmware call(s) did not end (%s): restore not confirmable\n", stuck, KIDS_FILE);
    unsigned v;
    int ok = fw_set_rate((long)DC_SAFE_MHZ * 1000000L) == 0;
    for (int i = 0; ok && i < 2; i++) {
        sleep(1);
        ok = fw_get(TAG_GET_RATE, CLK_ARM, &v) == 0 && v == (unsigned)DC_SAFE_MHZ * 1000000u;
    }
    if (kill_calls() || stuck) /* this restore's own calls, all ended (and the record removed), and none before */
        ok = 0;
    fprintf(stderr, "dvfsmgr: restore %s\n", ok ? "confirmed 1500 MHz" : "NOT confirmed");
    return ok ? 0 : 1;
}

static int on_tick(message_context_t *ctp, int code, unsigned flags, void *handle)
{
    (void)ctp, (void)code, (void)flags, (void)handle;
    tick();
    return 0;
}

static int on_stop(message_context_t *ctp, int code, unsigned flags, void *handle)
{
    (void)ctp, (void)code, (void)flags, (void)handle;
    return 0; /* the loop sees stopping */
}

static void on_signal(int sig)
{
    (void)sig;
    stopping = 1;
    /* a signal that lands after the loop's check but before the receive blocks would wait for the next tick */
    if (stop_coid != -1)
        MsgSendPulse(stop_coid, -1, STOP_CODE, 0);
}

int main(int argc, char **argv)
{
    int mhz[DC_MAX_LEVELS] = {2400, 1500}, n = 2, off_c = 70, on_c = 65, prio = 64, c;
    if (argc == 2 && !strcmp(argv[1], "-r"))
        return restore();
    while ((c = getopt(argc, argv, "l:t:p:v")) != -1) {
        switch (c) {
        case 'l':
            n = dc_parse_levels(optarg, mhz);
            if (n < 0) {
                fprintf(stderr, "dvfsmgr: -l wants MHz, highest first, at most %d, the lowest %d\n",
                        DC_MAX_MHZ, DC_SAFE_MHZ);
                return 2;
            }
            break;
        case 't':
            if (sscanf(optarg, "%d,%d", &off_c, &on_c) != 2 || on_c >= off_c || off_c > 75) {
                fprintf(stderr, "dvfsmgr: -t wants off,on in C, on below off, off at most 75\n");
                return 2;
            }
            break;
        case 'p':
            prio = atoi(optarg);
            if (prio < 11 || prio > 64) {
                fprintf(stderr, "dvfsmgr: -p wants a priority from 11 to 64 (dvfsmgr.sh's guardian runs at 65)\n");
                return 2;
            }
            break;
        case 'v':
            verbose++;
            break;
        default:
            fprintf(stderr, "usage: dvfsmgr-rpi5 [-l 2400,1500] [-t 70,65] [-p 64] [-v] | -r\n");
            return 2;
        }
    }
    struct sched_param sp = {.sched_priority = prio};
    if (pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp) != 0)
        fprintf(stderr, "dvfsmgr: could not run at priority %d FIFO\n", prio);
    dc_init(&S, mhz, n);
    S.off_mc = off_c * 1000;
    S.on_mc = on_c * 1000;
    if (load_init() != 0)
        fprintf(stderr, "dvfsmgr: idle threads not found; no load input, Auto holds the lowest level\n");

    if (access("/dev/dvfs", F_OK) == 0) {
        fprintf(stderr, "dvfsmgr: /dev/dvfs exists: another manager is running\n");
        return 1;
    }
    /* A channel of fixed priority: requests are served at the manager's priority, not the client's, so a client of
     * low priority under load cannot hold up the tick, nor one of high priority run before it. */
    int chid = ChannelCreate(_NTO_CHF_FIXED_PRIORITY | _NTO_CHF_UNBLOCK | _NTO_CHF_DISCONNECT);
    dispatch_t *dpp = chid == -1 ? NULL : dispatch_create_channel(chid, 0);
    if (!dpp) {
        perror("dvfsmgr: channel");
        return 1;
    }
    static resmgr_connect_funcs_t cf;
    static resmgr_io_funcs_t iof;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cf, _RESMGR_IO_NFUNCS, &iof);
    iof.read = io_read;
    iof.devctl = io_devctl;
    static iofunc_funcs_t ocb_funcs = {.nfuncs = _IOFUNC_NFUNCS, .ocb_calloc = ocb_calloc, .ocb_free = ocb_free};
    static iofunc_mount_t mount = {.funcs = &ocb_funcs};
    iofunc_attr_init(&attr_dvfs, S_IFCHR | 0664, NULL, NULL);
    iofunc_attr_init(&attr_ext, S_IFCHR | 0444, NULL, NULL);
    attr_dvfs.gid = 523; /* the mbox group: who can already reach the firmware */
    attr_dvfs.mount = attr_ext.mount = &mount;
    /* a receive buffer that holds a GETSTATUS reply */
    resmgr_attr_t ra;
    memset(&ra, 0, sizeof ra);
    ra.nparts_max = 1;
    ra.msg_max_size = 2048;
    _Static_assert(sizeof(struct _io_devctl_reply) + sizeof(dvfs_status_t) <= 2048, "reply size");
    if (resmgr_attach(dpp, &ra, "/dev/dvfs", _FTYPE_ANY, 0, &cf, &iof, &attr_dvfs) == -1 ||
        resmgr_attach(dpp, &ra, "/dev/dvfs_ext", _FTYPE_ANY, 0, &cf, &iof, &attr_ext) == -1) {
        perror("dvfsmgr: resmgr_attach");
        return 1;
    }
    if (pulse_attach(dpp, 0, TICK_CODE, on_tick, NULL) == -1 || pulse_attach(dpp, 0, STOP_CODE, on_stop, NULL) == -1) {
        perror("dvfsmgr: pulse_attach");
        return 1;
    }
    int coid = message_connect(dpp, MSG_FLAG_SIDE_CHANNEL);
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, coid, prio, TICK_CODE, 0); /* at 64, queued ahead of any unprivileged client's request */
    timer_t tid;
    struct itimerspec its = {.it_value = {0, 100000000}, .it_interval = {1, 0}};
    if (coid == -1 || timer_create(CLOCK_MONOTONIC, &ev, &tid) == -1 || timer_settime(tid, 0, &its, NULL) == -1) {
        perror("dvfsmgr: timer");
        return 1;
    }
    stop_coid = coid;
    struct sigaction sa = {0};
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    struct sigaction old;
    sigaction(SIGHUP, NULL, &old);
    if (old.sa_handler != SIG_IGN) /* dvfsmgr.sh ignores hangups: so does the manager it starts */
        sigaction(SIGHUP, &sa, NULL);
    sigaction(SIGQUIT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    /* the fan thread at priority 10, round robin, like an application: it only feeds the status */
    pthread_attr_t fa;
    struct sched_param fsp = {.sched_priority = 10};
    pthread_attr_init(&fa);
    pthread_attr_setinheritsched(&fa, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&fa, SCHED_RR);
    pthread_attr_setschedparam(&fa, &fsp);
    pthread_attr_setdetachstate(&fa, PTHREAD_CREATE_DETACHED);
    pthread_t ft;
    if (pthread_create(&ft, &fa, fan_thread, NULL) != 0)
        fprintf(stderr, "dvfsmgr: no fan thread; the fan reads as unknown\n");
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    fprintf(stderr, "dvfsmgr: serving /dev/dvfs and /dev/dvfs_ext, %d levels\n", n);
    while (!stopping) {
        dispatch_context_t *r = dispatch_block(ctp);
        if (r)
            dispatch_handler(r);
        else if (errno != EINTR)
            break;
    }
    /* The end: this manager's calls in flight ended, then 1500 MHz, tried three times and read back. */
    int stuck = kill_calls();
    for (int i = 0; i < 3; i++) {
        unsigned v;
        if (fw_set_rate((long)DC_SAFE_MHZ * 1000000L) == 0 && fw_get(TAG_GET_RATE, CLK_ARM, &v) == 0 &&
            v == (unsigned)DC_SAFE_MHZ * 1000000u) {
            if (stuck || kill_calls()) { /* a stuck set could still land: the guardian's restore keeps watch */
                fprintf(stderr, "dvfsmgr: ended, rate %d MHz, but firmware calls did not end\n", DC_SAFE_MHZ);
                return 1;
            }
            fprintf(stderr, "dvfsmgr: ended, rate %d MHz\n", DC_SAFE_MHZ);
            return 0;
        }
        sleep(1);
    }
    fprintf(stderr, "dvfsmgr: ended, rate NOT confirmed at %d MHz\n", DC_SAFE_MHZ);
    return 1;
}
